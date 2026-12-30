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
from fastapi.responses import FileResponse, Response, StreamingResponse, HTMLResponse, JSONResponse
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from langchain_core.exceptions import OutputParserException
from langchain_core.messages import HumanMessage
from pydantic import ValidationError

from core import tracing as workflow
from core.graph import build_supervisor
from core.planner import Planner
from core.supervisor import is_tool_rejection
from tools.travel import production_registry
from memory.storage import migrate, storage, transaction
from core import accounts as users
from core.capacity import MeteredModel, charge, setting, DAY, UNLIMITED
from agents.date_resolver import local_dates
from agents.router import build_graph
from config.models import make_model, provider_name
from config.model_errors import AUTH_ERRORS, BAD_REQUESTS, CONNECTION_ERRORS, RATE_LIMITS, STATUS_ERRORS, insufficient_quota, limit_message
from schemas.planner import ChatRequest, ChatResponse, TripPlan
from itinerary_pdf import render_pdf
from trip_agent.api import add_plan_routes
from trips.api import router as trips_router
from travel.api import add_travel_routes
from finders.web import add_finder_routes

bearer = HTTPBearer(auto_error=False)
session_key_format = re.compile(r"[A-Za-z0-9_-]{43}")
web_directory = Path(__file__).resolve().parent / "web"


def create_app(*, model=None, database: str | None = None, engine=None, registry=None, accounts=None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        load_dotenv()
        hosted = bool(os.getenv("RENDER") or os.getenv("RENDER_EXTERNAL_URL"))
        location = database or os.getenv("DATABASE_URL") or os.getenv("PLANNER_DB", "chatbot.db")
        # VOYAGER_ACCOUNTS=off gives a single-user local app without sign-in. Hosting always requires accounts.
        local_accounts = os.getenv("VOYAGER_ACCOUNTS", "on").strip().lower() not in ("off", "0", "false", "no")
        app.state.accounts = hosted or (database != ":memory:" and local_accounts if accounts is None else accounts)
        app.state.secure = hosted or os.getenv("VOYAGER_HTTPS") == "1" or location.startswith(("postgresql://","postgres://"))
        app.state.ready = False
        if hosted and not location.startswith(("postgresql://","postgres://")):
            # Never create real accounts on Render's ephemeral filesystem.
            app.state.engine = engine or os.getenv("VOYAGER_ENGINE", "agent")
            app.state.chat_enabled = False
            yield
            return
        if hosted:
            from psycopg.conninfo import conninfo_to_dict
            if conninfo_to_dict(location).get("sslmode") not in ("require","verify-ca","verify-full"):
                raise RuntimeError("Use an encrypted PostgreSQL connection on Render.")
        app.state.timezone = ZoneInfo(os.getenv("PLANNER_TIMEZONE", "Asia/Kolkata"))
        app.state.locks = [Lock() for _ in range(64)]
        mode = engine or os.getenv("VOYAGER_ENGINE", "agent")
        app.state.provider = provider_name()
        chat_model = model if model is not None else make_model(agent=mode != "legacy")
        if chat_model is not None and app.state.accounts:
            chat_model = MeteredModel(chat_model)
        app.state.model = chat_model
        app.state.chat_enabled = chat_model is not None
        if mode not in ("legacy", "classic", "agent", "planner", "specialists", "v5", "assistant"):
            raise ValueError("Unknown VOYAGER_ENGINE")
        app.state.engine = mode
        # Local development is available to test accounts. Hosted pilots start with the owner.
        audience = os.getenv("VOYAGER_ASSISTANT_ACCOUNTS", "" if hosted else "*")
        pilot = {value.strip() for value in audience.split(",") if value.strip()}
        app.state.assistant_for = lambda user: mode == "assistant" and (
            "*" in pilot or bool(user and (not user.limited or user.account in pilot)))
        supervisor = None
        if mode != "legacy" and chat_model is not None:
            build = Planner if mode == "planner" else build_supervisor
            from tools.chat import chat_registry
            factory = chat_registry if mode == "agent" else production_registry
            if mode == "specialists":
                from tools.specialists import specialist_registry
                factory = specialist_registry
            if mode == "v5":
                from voyager.tools import registry as factory
            if mode == "assistant":
                from assistant.engine import Supervisor
                supervisor = Supervisor(chat_model, registry)
            else:
                supervisor = build(chat_model, registry if registry is not None else factory())
        with storage(location) as checkpointer:
            app.state.db = checkpointer
            if app.state.accounts:
                migrate(checkpointer)
                with transaction(checkpointer, write=False) as q:
                    app.state.ready = bool(q.execute("SELECT 1 FROM voyager_users WHERE owner=1").fetchone()
                                           or len(os.getenv("VOYAGER_OWNER_CODE","")) >= 32)
            else:
                app.state.ready = True
            app.state.graph = build_graph(chat_model, checkpointer, supervisor=supervisor, planner=mode == "planner",
                                          chat=mode in ("agent", "specialists"), specialists=mode == "specialists", v5=mode == "v5",
                                          assistant=mode == "assistant", timezone=str(app.state.timezone))
            if mode=="assistant" and "*" not in pilot:
                from voyager.tools import registry as v5_registry
                fallback = build_supervisor(chat_model, v5_registry()) if chat_model else None
                app.state.v5_graph = build_graph(chat_model,checkpointer,supervisor=fallback,v5=True,
                                                timezone=str(app.state.timezone))
            yield

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.include_router(users.router)
    app.include_router(trips_router)
    from assistant.edits import router as assistant_router
    app.include_router(assistant_router)

    @app.exception_handler(RequestValidationError)
    async def validation(request, exc):
        if request.url.path.startswith("/account/"):
            return JSONResponse({"detail":"Check the form fields and try again."}, 422)
        return await request_validation_exception_handler(request, exc)

    @app.middleware("http")
    async def protect(request: Request, call_next):
        path = request.url.path
        if not app.state.accounts and path.startswith("/account/"):
            return Response(status_code=404)
        if app.state.accounts and path not in ("/", "/health") and not path.startswith("/assets/"):
            if not app.state.ready:
                return JSONResponse({"detail":"Account setup is pending."}, 503)
            if request.method not in ("GET", "HEAD"):
                # Custom headers require a successful CORS preflight. No cross-origin clients allowed.
                if request.headers.get("x-voyager") != "1" or request.headers.get("sec-fetch-site") == "cross-site":
                    return JSONResponse({"detail":"Please reload Voyager."}, 403)
                length = request.headers.get("content-length", "0")
                if not length.isdecimal() or int(length)>600000 or "transfer-encoding" in request.headers:
                    return JSONResponse({"detail":"Request too large."}, 413)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = ("default-src 'self'; img-src 'self' data: https:; "
            "style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if not path.startswith("/assets/"):
            response.headers["Cache-Control"] = "no-store"
        elif path.endswith((".css", ".js")):  # ask for a newer file each time, or a new page can run with old styles
            response.headers["Cache-Control"] = "no-cache"
        return response
    app.mount("/assets", StaticFiles(directory=web_directory / "assets"), name="assets")

    @app.get("/health", include_in_schema=False)
    def health():
        status = {"engine": app.state.engine, "chat_enabled": app.state.chat_enabled and app.state.ready}
        if app.state.accounts:
            status["accounts"] = "ready" if app.state.ready else "setup_required"
        return status

    @app.get("/privacy", include_in_schema=False)
    def privacy():
        return FileResponse(web_directory / "privacy.html", media_type="text/html")

    @app.get("/", include_in_schema=False)
    def web_frontend(request: Request):
        if not app.state.accounts:
            return FileResponse(web_directory / "index.html", media_type="text/html")
        identity = users.resolve(request)
        if not identity:
            return FileResponse(web_directory / ("login.html" if app.state.ready else "setup.html"))
        page = (web_directory / "index.html").read_text(encoding="utf-8")
        mode = ' data-assistant="true"' if app.state.assistant_for(identity[0]) else ''
        return HTMLResponse(page.replace('<html lang="en">', f'<html lang="en" data-account="{identity[0].account}"{mode}>'))

    @app.post("/itinerary.pdf")
    def export_plan(payload: TripPlan, auth: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
                    user=Depends(users.planner_user)):
        if user:
            charge(user.db, "pdf", user.account, [(user.account, 60, 5), (None, 60, 30)])
        elif not auth or not session_key_format.fullmatch(auth.credentials):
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
        user=Depends(users.planner_user),
    ):
        if not user and (not auth or not session_key_format.fullmatch(auth.credentials)):
            raise HTTPException(
                status_code=401, detail="A chat session token is required.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if sum(map(bool, (payload.prompt, payload.retry_sections, payload.search, payload.select_flight_id, payload.select_hotel_id, payload.select_plan_id))) != 1:
            raise HTTPException(status_code=422, detail="Send exactly one prompt, search, selection or retry.")
        if payload.attachment or payload.discussion:
            if not user or not payload.prompt or not app.state.assistant_for(user):
                raise HTTPException(422, "Choose a signed-in assistant conversation.")

        if user:
            charge(user.db,"requests",user.account,[(user.account,60,12),(None,60,100)])
            thread_key = users.thread_key(user.account, payload.thread_id)
        else:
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
        def run(emit=None):
            if not user:
                return execute(request.app, config, graph_input, payload, lock, emit)
            with user.slot(emit):
                users.signed_in(request)
                with transaction(user.db, write=False) as q:
                    saved = q.execute("SELECT result,fingerprint FROM voyager_turns WHERE account=? AND trip=? AND turn=?",
                                      (user.account,str(payload.thread_id),turn_id)).fetchone()
                if saved:
                    if saved[1] != users.digest(payload.model_dump_json()):
                        raise HTTPException(409, "This request ID was already used. Send a new message.")
                    return ChatResponse.model_validate_json(saved[0])
                charge(user.db,"turn",user.account,[(user.account,60,setting("USER_TURNS_RPM",UNLIMITED)),
                                                    (user.account,DAY,setting("USER_TURNS_DAILY",UNLIMITED))])
                if request.app.state.assistant_for(user):
                    from assistant.context import sharing
                    with sharing(user, payload):
                        result = execute(request.app, config, graph_input, payload, lock, emit)
                else:
                    fallback = getattr(request.app.state,"v5_graph",None)
                    result = execute(request.app, config, graph_input, payload, lock, emit, graph=fallback)
                users.remember(user, payload, result)
                return result

        if request.url.path.endswith("/stream"):
            return StreamingResponse(
                live_turn(run, turn_id),
                media_type="application/x-ndjson", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
        return run()

    add_plan_routes(app, live_turn)
    add_travel_routes(app, live_turn)
    add_finder_routes(app, live_turn)
    return app


def execute(app, config, graph_input, payload, lock, emit=None, *, graph=None):
    provider = app.state.provider
    graph = graph or app.state.graph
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
                return ChatResponse.model_validate(graph.invoke(graph_input, config=config, durability="exit")["response"])
            result = None
            token = workflow.enabled.set(True)
            try:
                for mode, update in graph.stream(graph_input, config=config, stream_mode=["custom", "updates"], durability="exit"):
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
