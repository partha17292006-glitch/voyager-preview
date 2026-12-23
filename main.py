import asyncio
import hashlib
import hmac
import json
import os
import re
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from threading import Lock
from time import perf_counter
from typing import Annotated
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from langchain_core.exceptions import OutputParserException
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.sqlite import SqliteSaver
from pydantic import ValidationError

from core import tracing as workflow
from core.graph import build_supervisor
from core.planner import Planner
from core.supervisor import is_tool_rejection
from tools.travel import production_registry
from memory.database import initialize
from agents.date_resolver import local_dates
from agents.router import build_graph
from config.models import make_model, provider_name
from config.model_errors import AUTH_ERRORS, BAD_REQUESTS, CONNECTION_ERRORS, RATE_LIMITS, STATUS_ERRORS, insufficient_quota, limit_message
from schemas.planner import ChatRequest, ChatResponse, TripPlan
from itinerary_pdf import render_pdf

bearer = HTTPBearer(auto_error=False)
session_key_format = re.compile(r"[A-Za-z0-9_-]{43}")
web_directory = Path(__file__).resolve().parent / "web"


def create_app(*, model=None, database: str | None = None, engine=None, registry=None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        load_dotenv()
        app.state.timezone = ZoneInfo(os.getenv("PLANNER_TIMEZONE", "Asia/Kolkata"))
        app.state.locks = [Lock() for _ in range(64)]
        mode = engine or os.getenv("VOYAGER_ENGINE", "agent")
        app.state.provider = provider_name()
        chat_model = model if model is not None else make_model(agent=mode != "legacy")
        app.state.chat_enabled = chat_model is not None
        if mode not in ("legacy", "classic", "agent", "planner", "specialists"):
            raise ValueError("Unknown VOYAGER_ENGINE")
        app.state.engine = mode
        supervisor = None
        if mode != "legacy" and chat_model is not None:
            build = Planner if mode == "planner" else build_supervisor
            from tools.chat import chat_registry
            factory = chat_registry if mode == "agent" else production_registry
            if mode == "specialists":
                from tools.specialists import specialist_registry
                factory = specialist_registry
            supervisor = build(chat_model, registry if registry is not None else factory())
        with SqliteSaver.from_conn_string(database or os.getenv("PLANNER_DB", "chatbot.db")) as checkpointer:
            initialize(checkpointer)
            app.state.graph = build_graph(chat_model, checkpointer, supervisor=supervisor, planner=mode == "planner",
                                          chat=mode in ("agent", "specialists"), specialists=mode == "specialists",
                                          timezone=str(app.state.timezone))
            yield

    app = FastAPI(lifespan=lifespan)
    app.mount("/assets", StaticFiles(directory=web_directory / "assets"), name="assets")

    @app.get("/health", include_in_schema=False)
    def health():
        return {"engine": app.state.engine, "chat_enabled": app.state.chat_enabled}

    @app.get("/", include_in_schema=False)
    def web_frontend():
        return FileResponse(web_directory / "index.html", media_type="text/html")

    @app.post("/itinerary.pdf")
    def export_plan(payload: TripPlan, auth: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]):
        if not auth or not session_key_format.fullmatch(auth.credentials):
            raise HTTPException(status_code=401, detail="A chat session token is required.")
        if len(payload.days) > 30 or len(payload.expenses) > 40 or len(payload.model_dump_json()) > 160000:
            raise HTTPException(status_code=422, detail="Plan is too large for export.")
        return Response(render_pdf(payload), media_type="application/pdf", headers={
            "Content-Disposition": 'attachment; filename="Voyager-itinerary.pdf"', "Cache-Control": "no-store"
        })

    @app.post("/chat/stream", response_class=StreamingResponse, response_model=None)
    @app.post("/chat", response_model=ChatResponse)
    def chat(
        payload: ChatRequest,
        request: Request,
        auth: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ):
        if not auth or not session_key_format.fullmatch(auth.credentials):
            raise HTTPException(
                status_code=401, detail="A chat session token is required.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if sum(map(bool, (payload.prompt, payload.retry_sections, payload.search, payload.select_flight_id, payload.select_hotel_id, payload.select_plan_id))) != 1:
            raise HTTPException(status_code=422, detail="Send exactly one prompt, search, selection or retry.")

        thread_key = hmac.new(auth.credentials.encode(), payload.thread_id.bytes, hashlib.sha256).hexdigest()
        config = {"configurable": {"thread_id": thread_key}}
        turn_id = str(payload.turn_id)
        graph_input = {
            "agent_cards": [],
            "turn_id": turn_id,
            "today": datetime.now(request.app.state.timezone).date().isoformat(),
            "retry_sections": payload.retry_sections,
            "form_search": payload.search.model_dump(mode="json") if payload.search else None,
            "flight_choice": payload.select_flight_id,
            "hotel_choice": payload.select_hotel_id,
            "plan_choice": payload.select_plan_id,
        }
        if payload.prompt:
            graph_input["messages"] = [HumanMessage(content=payload.prompt, id=turn_id)]
        lock = request.app.state.locks[int(thread_key[:2], 16) % len(request.app.state.locks)]
        if request.url.path.endswith("/stream"):
            return StreamingResponse(
                live_turn(lambda emit: execute(request.app, config, graph_input, payload, lock, emit), turn_id),
                media_type="application/x-ndjson", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
        return execute(request.app, config, graph_input, payload, lock)

    return app


def execute(app, config, graph_input, payload, lock, emit=None):
    provider = app.state.provider
    graph = app.state.graph
    turn_id = graph_input["turn_id"]
    try:
        with lock:
            checkpoint = graph.get_state(config).values
            messages = checkpoint.get("messages", [])
            cached = checkpoint.get("completed_turns", {}).get(turn_id)
            if cached and (not payload.prompt or any(
                message.id == turn_id and message.content == payload.prompt for message in reversed(messages)
            )):
                if emit:
                    emit(dict(type="step", node="replay", title="Saved response", status="reused",
                              kind="cache", parent=None, data={"reason": "This turn was already completed."}))
                return ChatResponse.model_validate(cached)
            if payload.prompt and not app.state.chat_enabled:
                scope = checkpoint.get("pending") or checkpoint.get("last_requested", [])
                if not local_dates(payload.prompt, checkpoint, scope):
                    raise HTTPException(status_code=503, detail=f"Chat needs {provider.upper()}_API_KEY. Use Trip details to search without chat.")
            prior_ids = {message.id for message in messages}
            if f"assistant-{turn_id}" in prior_ids or (
                turn_id in prior_ids and messages[-1].id != turn_id
            ):
                raise HTTPException(status_code=409, detail="This turn is too old to retry. Send a new request.")
            if not emit:
                return ChatResponse.model_validate(graph.invoke(graph_input, config=config)["response"])
            result = None
            token = workflow.enabled.set(True)
            try:
                for mode, update in graph.stream(graph_input, config=config, stream_mode=["custom", "updates"]):
                    if mode == "custom" and isinstance(update, dict) and update.get("type") == "step":
                        emit(update)
                    elif mode == "updates" and "compose" in update:
                        result = update["compose"]["response"]
            finally:
                workflow.enabled.reset(token)
            return ChatResponse.model_validate(result)
    except RATE_LIMITS as exc:
        if insufficient_quota(exc):
            raise HTTPException(status_code=402, detail=limit_message(exc)) from exc
        retry_after = exc.response.headers.get("Retry-After")
        headers = {"Retry-After": retry_after} if retry_after else None
        raise HTTPException(
            status_code=429, detail=limit_message(exc), headers=headers,
        ) from exc
    except AUTH_ERRORS as exc:
        raise HTTPException(
            status_code=502,
            detail=f"{provider} rejected the API key. Update {provider.upper()}_API_KEY in .env and restart the backend.",
        ) from exc
    except CONNECTION_ERRORS as exc:
        raise HTTPException(status_code=503, detail=f"The backend could not connect to {provider}. Check its internet access and retry.") from exc
    except BAD_REQUESTS as exc:
        if is_tool_rejection(exc):
            detail = f"{provider} rejected the format of a planning tool request. Retry or use Trip details."
        else:
            detail = f"{provider} rejected the model request. Check the configured model and request size."
        raise HTTPException(status_code=502, detail=detail) from exc
    except (*STATUS_ERRORS, OutputParserException, ValidationError) as exc:
        raise HTTPException(
            status_code=502, detail=f"The model could not process this turn. Check the configured {provider} model and access or retry.",
        ) from exc


async def live_turn(run, turn_id):
    # A single worker owns the graph and lock through checkpoint completion, even
    # if the browser disconnects. A same-ID retry can safely replay the result.
    loop = asyncio.get_running_loop()
    queue = asyncio.Queue()
    started = perf_counter()

    def produce():
        seq = 0

        def emit(item):
            nonlocal seq
            seq += 1
            elapsed = round((item.pop("at", perf_counter()) - started) * 1000, 1)
            frame = dict(item, turn_id=turn_id, seq=seq, elapsed_ms=elapsed)
            loop.call_soon_threadsafe(queue.put_nowait, json.dumps(frame, ensure_ascii=False) + "\n")

        try:
            emit(dict(type="start"))
            response = run(emit)
            emit(dict(type="result", response=response.model_dump(mode="json")))
        except HTTPException as exc:
            emit(dict(type="error", code=exc.status_code, detail=exc.detail,
                      retry_after=(exc.headers or {}).get("Retry-After")))
        except Exception:
            emit(dict(type="error", code=500, detail="The planner could not complete this request."))
        finally:
            loop.call_soon_threadsafe(queue.put_nowait, None)

    task = loop.run_in_executor(None, produce)
    while (line := await queue.get()) is not None:
        yield line
    await task


app = create_app()
