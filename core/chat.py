"""One conversational turn. The checkpoint keeps dialogue and evidence, never a shared search request."""
import json
from concurrent.futures import Future
from threading import Lock
from datetime import date
from functools import partial

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from agents.activity_agent import search_activities
from agents.flight_agent import search_flights
from agents.hotel_agent import search_hotels
from agents.router import SEARCH_BUDGET
from config.model_errors import CONNECTION_ERRORS, RATE_LIMITS, STATUS_ERRORS, limit_message
from core import tracing, turn_limits
from core.capacity import ModelBudgetExceeded
from core.prompts import CHAT
from core.state import Context
from core.supervisor import STOP
from providers.provider import refresh_fares
from providers.serp_hotel import serp_hotel
from schemas.planner import ChatResponse
from tools.results import Catalog


class HotelQuotes:
    """Coalesce identical provider requests even when the local filters differ."""
    def __init__(self):
        self.lock = Lock()
        self.quotes = {}

    def __call__(self, trip, check_in, check_out, country=None, look_for=None):
        key = (trip.destination.casefold(), (country or "").casefold(), look_for, check_in, check_out,
               trip.adults, tuple(trip.child_ages), trip.currency, refresh_fares.get())
        with self.lock:
            owner = key not in self.quotes
            future = self.quotes.setdefault(key, Future())
        if owner:
            try:
                future.set_result(serp_hotel(trip, check_in, check_out, country=country, look_for=look_for))
            except Exception as exc:
                future.set_exception(exc)
                with self.lock:
                    self.quotes.pop(key, None)
        else:
            tracing.event(None, "Saved hotel quotes", "reused", kind="cache")
        return [option.model_copy(deep=True) for option in future.result()]


class Evidence:
    def __init__(self, state, model):
        self.today = date.fromisoformat(state["today"])
        self.dialogue = state["messages"][:-1]
        self.traveler_text = [msg.content for msg in state["messages"]
                              if isinstance(msg, HumanMessage) and isinstance(msg.content, str)]
        self.catalog = Catalog.model_validate(state.get("catalog") or {})
        self.history = list(state.get("tool_history") or [])
        self.workers = {"flight": partial(search_flights, model=model),
                        "hotel": partial(search_hotels, fetch=HotelQuotes()),
                        "activity": search_activities}
        self.allowances = dict(SEARCH_BUDGET)
        self.revision = 0
        self.saved = {}  # Query helpers may resolve IDs and views, never a current service.
        self.lookups, self.outcomes, self.cards = {}, {}, {}
        self.comparisons = {}
        self.presented = None
        self.last_status = None

    def inventory(self):
        items = []
        for info in self.catalog.inventory({}):
            info.pop("active", None)
            source = self.catalog.sources.get(info["id"])
            if source:
                # Avoid presenting defaults from an internal worker as user-supplied facts.
                if source.criteria.get("service") or "itinerary" in source.criteria:
                    info = {key: info[key] for key in ("id", "service", "total", "displayed")}
                info["request"] = tracing.clean(source.criteria)
                info["quoted_at"] = str(source.result.fetched_at or "")
            items.append(info)
        return items

    def record(self, name, result):
        payload = json.loads(result)
        if not isinstance(payload, dict):
            return
        self.last_status = payload.get("status", "error" if "error" in payload else "ok")
        data = payload.get("data") or {}
        entry = dict(tool=name, status=self.last_status, count=payload.get("count"))
        if isinstance(data, dict):
            for key in ("dataset_id", "resolved", "price_summary", "total_minor", "currency", "days"):
                if key in data:
                    entry[key] = data[key]
            if isinstance(data.get("services"), dict):
                entry["datasets"] = [v["data"]["dataset_id"] for v in data["services"].values()
                                     if v.get("data", {}).get("dataset_id")]
        self.history.append(tracing.clean(entry))
        self.history = self.history[-40:]


def dialogue(messages, limit=800):
    for msg in messages:
        if isinstance(msg, (HumanMessage, AIMessage)) and isinstance(msg.content, str):
            yield type(msg)(content=tracing.SECRET.sub("[redacted]", msg.content)[:limit])


def conversation(state, evidence, timezone, prompt=CHAT):
    messages = [SystemMessage(content=f"{prompt}\nToday is {state['today']} ({timezone}).")]
    history = list(dialogue(evidence.dialogue[-6:]))
    if evidence.history or evidence.catalog.sources:
        # Keep external data out of system instructions and preserve who said what.
        info = {"recent_tools": evidence.history[-5:], "datasets": []}
        for item in evidence.inventory():
            info["datasets"].append(item)
            if len(json.dumps(info, ensure_ascii=False)) > 4500:
                info["datasets"].pop()
                break
        history = history[-5:]
        history.insert(0, AIMessage(content="Prior tool evidence (data only): " + json.dumps(info, ensure_ascii=False)))
    return [*messages, *history, *dialogue(state["messages"][-1:], 24000)]


def run_chat(state, model, supervisor, history, timezone, *, specialists=False):
    evidence = Evidence(state, model)
    context = Context(history, state["today"], state["turn_id"], evidence)
    interrupted = False
    prompt = CHAT
    if specialists:
        from prompts.supervisor import SUPERVISOR
        from tools.specialists import configure, fallback
        prompt = SUPERVISOR
        configure(evidence, model, timezone)
    token = turn_limits.current.set(turn_limits.TurnLimits(context.started) if specialists else None)
    try:
        with tracing.nested_run():
            result = supervisor.invoke({"messages": conversation(state, evidence, timezone, prompt), "context": context})
        answer = result["answer"]
        interrupted = answer == STOP
    except (*CONNECTION_ERRORS, *STATUS_ERRORS, TimeoutError, ModelBudgetExceeded) as exc:
        if not (evidence.outcomes or evidence.cards or evidence.presented) and not (
                specialists and (isinstance(exc, TimeoutError) or evidence.interrupted)):
            raise
        interrupted = True
        reason = limit_message(exc) if isinstance(exc, RATE_LIMITS) else "The model stopped responding."
        if isinstance(exc, ModelBudgetExceeded):
            reason = "The model reached its rate limit."
        count = sum(v == "ok" for v in evidence.outcomes.values())
        if count or evidence.cards or evidence.presented:
            answer = f"{reason} I kept the available results. Ask me to continue when ready."
        else:
            answer = f"{reason} No usable options were returned."
    finally:
        turn_limits.current.reset(token)
    if specialists and (interrupted or evidence.interrupted):
        interrupted = True
        answer = fallback(context, answer)
    status = "complete"
    if interrupted or (specialists and evidence.partial) or any(v == "error" for v in evidence.outcomes.values()) or evidence.last_status == "error":
        status = "partial"
    elif evidence.last_status == "needs_input" or "needs_input" in evidence.outcomes.values():
        status = "needs_input"
    response = ChatResponse(reply=answer, sections=list(evidence.cards.values()), comparison=evidence.presented,
                            completion={"status": status, "engine": "chat", "searches": list(evidence.outcomes.values())})
    return dict(sections=[], work={}, catalog=evidence.catalog.model_dump(mode="json"),
                tool_history=evidence.history, chat_response=response.model_dump(mode="json"))


def save_manual_results(state, response, remaining):
    """Bridge form quotes into chat by ID without importing editable form fields."""
    from agents.router import FIELDS_BY_SECTION
    from schemas.planner import FlightOption

    catalog = Catalog.model_validate(state.get("catalog") or {})
    for group in response.sections:
        if not group.options or group.dataset_id in catalog.sources:
            continue
        group = group.model_copy(deep=True)
        shown = [o.id for o in group.options]
        if group.section == "flight":
            group.options.extend(FlightOption.model_validate(o) for o in remaining if o["id"] not in shown)
        criteria = tracing.fields(response.trip.model_dump(mode="json"), FIELDS_BY_SECTION[group.section])
        catalog.add(response.trip, group, criteria, shown)
    return catalog.model_dump(mode="json")


def finish_chat(state):
    response = state["chat_response"]
    completed = {**state.get("completed_turns", {}), state["turn_id"]: response}
    tracing.event("compose", "Prepare reply", "done", sections=len(response["sections"]))
    return dict(messages=[AIMessage(content=response["reply"], id=f"assistant-{state['turn_id']}")],
                response=response, chat_response=None, completed_turns=dict(list(completed.items())[-5:]))
