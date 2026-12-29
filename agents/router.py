import re
from datetime import date, timedelta
from functools import partial
from typing import Annotated, TypedDict

from langchain_core.messages import AIMessage, AnyMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import Send
from pydantic import ValidationError

from config.models import provider_name
from config.model_errors import CONNECTION_ERRORS, STATUS_ERRORS, RATE_LIMITS, limit_message
from core import tracing as workflow
from core.prompts import EXTRACTOR, traveler_messages
from core.state import Context
from core.supervisor import conversation
from memory.repository import History
from agents.activity_agent import search_activities
from agents.budget import compare
from agents.date_resolver import local_dates, resolve_dates
from agents.followups import apply_dates, flight_followup
from agents.flight_agent import search_flights
from agents.hotel_agent import search_hotels
from agents.worker import run_worker
from agents.routes import AIRPORTS, city
from agents.schedule import coordinate_stays
from providers.provider import searches_left
from schemas.planner import Comparison, ChatResponse, FlightOption, SECTION_NAMES, Section, SectionResult, Trip, TurnUpdate

RESULT_KEYS = {section: f"{section}_result" for section in SECTION_NAMES}
SHARED_FIELDS = {"destination", "currency"}
PRICE_FIELDS = {"budget", "budget_mode", "budget_basis"}
FLIGHT_FIELDS = SHARED_FIELDS | {
    "origin", "lowest_fare", "adults", "departure_date", "return_date", "trip_type", "days",
    "departure_window", "transfer_rate", "departure_airport", "arrival_airport", "child_ages", "cabin", "nonstop", "flight_max_price", "flight_preferences",
}
HOTEL_FIELDS = SHARED_FIELDS | {
    "adults", "departure_date", "check_in_date", "check_out_date", "days",
    "transfer_rate", "rooms", "nights", "return_date", "child_ages", "hotel_requirements", "hotel_max_total", "hotel_preferences",
}
ACTIVITY_FIELDS = SHARED_FIELDS | {
    "adults", "child_ages", "transfer_rate", "departure_date", "check_in_date", "check_out_date", "return_date", "nights", "pace", "days", "activity_preferences",
}
FIELDS_BY_SECTION = {"flight": FLIGHT_FIELDS, "hotel": HOTEL_FIELDS, "activity": ACTIVITY_FIELDS}
DATE_FIELDS = {"departure_date", "return_date", "check_in_date", "check_out_date"}
FIELD_LABELS = {
    "days": "trip length as a number from 1 to 30",
    "adults": "number of adults from 1 to 9",
    "flight_max_price": "flight budget as a positive amount",
    "hotel_max_total": "total hotel budget as a positive amount",
    "currency": "three-letter currency code",
    "departure_date": "flight departure date",
    "return_date": "return flight date",
    "check_in_date": "hotel check-in date",
    "check_out_date": "hotel check-out date",
}


class ParentState(TypedDict, total=False):
    assistant_memory: dict
    trip_plan: dict
    traveler_intent: str | None
    comparison_dates: list[str]
    catalog: dict
    tool_history: list[dict]
    chat_response: dict | None
    agent_cards: list[dict]
    objective: dict | None
    completion: dict | None
    objective_progress: dict | None
    evidence_scope: str
    form_search: dict | None
    flight_choice: str | None
    flight_pool: list[dict]
    more_results: dict | None
    hotel_choice: str | None
    plan_choice: str | None
    selected_comparison: dict | None
    comparison_turn: str | None
    locked_hotel: str | None
    last_comparison: dict | None
    discoveries: dict
    messages: Annotated[list[AnyMessage], add_messages]
    trip: dict
    pending: list[Section]
    last_requested: list[Section]
    saved_results: dict
    selected_flight_id: str | None
    selected_flight: dict | None
    turn_id: str
    today: str
    retry_requested: bool
    retry_sections: list[Section]
    sections: list[Section]
    work: dict
    reply: str
    flight_result: dict | None
    hotel_result: dict | None
    activity_result: dict | None
    completed_turns: dict
    response: dict


# Local fallback for common domestic searches when the extractor omits the country hint.
INDIA_PLACES = set("""
india goa gauhati guwahati shillong meghalaya delhi mumbai pune bengaluru bangalore
chennai hyderabad kolkata jaipur udaipur assam kerala kochi shimla manali darjeeling
sikkim varanasi agra chandigarh ahmedabad gangtok ladakh kashmir srinagar lucknow
gau shl del bom goi gox blr maa hyd ccu cok pnq jai
""".split()) | {"new delhi", "north goa", "south goa", "west bengal"}


def indian_place(value: str | None) -> bool:
    name = (value or "").casefold().strip()
    return name in INDIA_PLACES or name.endswith(", india") or name.upper() in AIRPORTS or city(name) is not None


def merge_trip(previous: Trip, turn: TurnUpdate, clear=()) -> tuple[Trip, set[str], list[str]]:
    if turn.new_trip:
        previous = Trip()
    current = previous.model_dump()
    changes = turn.changes.model_dump(exclude_none=True)
    for field, value in changes.items():
        if isinstance(value, str):
            changes[field] = value.strip()
    for field in clear:
        changes.setdefault(field, None)
    for place, airport in (("origin", "departure_airport"), ("destination", "arrival_airport")):
        if place in changes and changes[place] != current[place]:
            changes.setdefault(airport, None)
    if changes.get("budget") and not changes.get("budget_basis") and changes.get("adults", previous.adults) == 1 and not changes.get("child_ages", previous.child_ages):
        changes["budget_basis"] = previous.budget_basis or "group"
    origin = changes.get("origin", previous.origin)
    domestic = changes.get("domestic_india")
    if domestic is None:
        domestic = indian_place(changes.get("destination")) and (not origin or indian_place(origin))
    if not previous.destination and domestic and "currency" not in changes and not previous.budget:
        changes["currency"] = "INR"
    if changes.get("currency"):
        changes["currency"] = changes["currency"].upper()
    if changes.get("return_date") and "trip_type" not in changes:
        changes["trip_type"] = "round_trip"
    if changes.get("trip_type") == "one_way":
        changes["return_date"] = None

    issues = []
    # Bound date arithmetic used for a derived stay and activity plan.
    for field in DATE_FIELDS.intersection(changes):
        value = changes[field]
        if value is not None:
            try:
                parsed = date.fromisoformat(value)
                if parsed.isoformat() != value or not 1900 <= parsed.year <= 9998:
                    raise ValueError
            except ValueError:
                issues.append(f"Please give a valid {FIELD_LABELS[field]}.")
                changes.pop(field)
    try:
        updated = Trip.model_validate({**current, **changes})
    except ValidationError as exc:
        for error in exc.errors():
            field = error["loc"][0]
            issues.append(f"Please give a valid {FIELD_LABELS.get(field, str(field))}.")
            changes.pop(field, None)
        updated = Trip.model_validate({**current, **changes})
    actual_changes = {key for key, value in updated.model_dump().items() if value != current[key]}
    return updated, actual_changes, issues


def prepare(trip: Trip, sections: list[Section], today: date, include_flight: bool, selected: FlightOption | None):
    arrival = selected.arrival.date() if selected else None
    return_on = trip.return_on() if trip.trip_type == "round_trip" else None
    check_in, check_out = trip.hotel_dates(arrival, include_flight)
    if include_flight and selected and selected.return_departure and not trip.check_out_date and not trip.nights:
        check_out = selected.return_departure.date()
    start = (arrival or trip.departure_date or trip.check_in_date) if include_flight else (trip.check_in_date or trip.departure_date)
    travel_end = selected.return_departure.date() if selected and selected.return_departure else return_on
    end = travel_end if include_flight else None
    if not end and include_flight and trip.days and trip.departure_date:
        end = trip.departure_date + timedelta(days=trip.days - 1)
    if not end and not trip.days:
        end = check_out
    duration = (end - start).days + 1 if start and end else trip.days or (trip.nights + 1 if trip.nights else None)
    work = {
        "trip": trip.model_dump(mode="json"),
        "return_on": return_on.isoformat() if return_on else None,
        "check_in": check_in.isoformat() if check_in else None,
        "check_out": check_out.isoformat() if check_out else None,
        "provisional_check_in": include_flight and not (trip.check_in_date or arrival),
        "activity_start": start.isoformat() if start else None,
        "activity_days": duration,
        "activity_end": travel_end.isoformat() if travel_end and include_flight else None,
        "selected": selected.model_dump(mode="json") if selected else None,
        "late_arrival": bool(selected and selected.arrival.hour >= 18),
    }
    questions = []
    if trip.budget and not trip.budget_basis:
        questions.append("Is the trip budget for everyone together or per person?")
    if ("flight" in sections and trip.return_date and trip.departure_date and trip.days
            and (trip.return_date - trip.departure_date).days + 1 != trip.days
            and not (trip.nights == trip.days and (trip.return_date - trip.departure_date).days == trip.days)):
        questions.append("The return date and calendar days disagree. Please correct one or clear the day count.")
    if "hotel" in sections and trip.rooms > trip.adults:
        questions.append("How many rooms do you need? Allow at least one adult per room.")
    if "flight" in sections and (trip.adults + len(trip.child_ages) > 9 or any(age < 2 for age in trip.child_ages)):
        questions.append("Flight search supports up to nine travelers aged two or older. Adjust the party or search stays and activities only.")
    if "activity" in sections and duration is not None and not 1 <= duration <= 30:
        questions.append("Please choose a trip of 1 to 30 calendar days with arrival before the end.")
    if "hotel" in sections and include_flight and not travel_end and end and check_out and check_out > end:
        questions.append(f"Your trip ends on {end}, but checkout is {check_out}. Which date should I use?")
    if "hotel" in sections and include_flight and travel_end and check_out and check_out > travel_end:
        questions.append("Your stay extends beyond the return flight. Which date should change?")
    if "hotel" in sections and trip.nights and trip.check_out_date and check_in and (trip.check_out_date - check_in).days != trip.nights:
        questions.append("The stay dates and night count disagree. Please correct one or clear the night count.")
    if "hotel" in sections and arrival and check_in and check_in < arrival:
        questions.append("Your hotel check-in precedes arrival. Please update the stay or flight.")
    if not trip.destination:
        questions.append("Where would you like to go?")
    if "flight" in sections:
        if not trip.origin:
            questions.append("Where are you flying from?")
        elif trip.destination and trip.origin.casefold() == trip.destination.casefold():
            questions.append("What is your departure city or airport? It should differ from the destination.")
        if not trip.departure_date:
            questions.append("What date would you like to fly out?")
        elif trip.departure_date < today:
            questions.append("What new departure date would you like? Your previous date has passed.")
        if trip.trip_type == "round_trip" and (
            (not return_on and not trip.days)
            or (return_on and trip.departure_date and return_on < trip.departure_date)
        ):
            questions.append("What date would you like to fly back?")
    shared_duration = "hotel" in sections and "activity" in sections and not duration and not trip.check_out_date
    if "hotel" in sections:
        if not check_in or check_in < today:
            if not (include_flight and not trip.check_in_date and "flight" in sections):
                questions.append("What is your hotel check-in date? Use today or a future date.")
        elif (not check_out or check_out <= check_in) and not shared_duration:
            questions.append("What is your hotel check-out date or how many nights will you stay?")
    if "activity" in sections and not duration:
        questions.append(
            "How many days is your trip? I’ll use that to plan your stay and activities."
            if shared_duration else "How many days should the activity plan cover?"
        )
    # A flight gateway can serve many places. A bare IATA code is ambiguous in a local search.
    if ("hotel" in sections or "activity" in sections) and trip.destination in AIRPORTS:
        questions.append("Please specify the destination city for local results. Keep the airport code in arrival_airport.")
    return work, questions


def interpret(state: ParentState, model) -> TurnUpdate:
    options = {
        section: {
            "options": [
                {**option, "details": option.get("details", [])[:5]}
                for option in result.get("options", [])[:8]
            ],
            "message": result.get("message"),
        }
        for section, result in state.get("saved_results", {}).items()
    }
    context = {
        "today": state["today"],
        "trip": workflow.model_trip(state.get("trip", {})),
        "pending_sections": state.get("pending", []),
        "last_requested_sections": state.get("last_requested", []),
        "selected_flight_id": state.get("selected_flight_id"),
        "saved_options": options,
        "trip_comparison": state.get("last_comparison"),
    }
    turn = model.with_structured_output(TurnUpdate, method="json_schema").invoke(
        traveler_messages(EXTRACTOR, state, context)
    )
    # Do not let an inferred USD or strict ceiling override the app defaults.
    prompt = state["messages"][-1].content
    if turn.action == "search" and isinstance(prompt, str):
        apply_dates(turn, state, prompt)
        if turn.changes.currency == "USD" and not re.search(r"\b(?:usd|dollars?)\b|\$", prompt, re.I):
            turn.changes.currency = None
        if (turn.changes.budget_mode == "strict" and turn.changes.budget
                and re.search(r"\bbudget (is|of) ", prompt, re.I) and not re.search(
            r"\b(strict\w*|max\w*|cap\w*|limit\w*|under|below|within|only|hard|exceed|over|above|more than|at most|up to|fixed|firm|ceiling|absolute)\b|<", prompt, re.I
        )):
            turn.changes.budget_mode = None
    if turn.reply:
        turn.reply = re.sub(r"\bflight-[0-9a-f]{10}\b", "listed flight", turn.reply)
    return turn


def coordinate(state: ParentState, model) -> dict:
    source = next((k for k in ("form_search", "retry_sections", "flight_choice", "hotel_choice", "plan_choice")
                   if state.get(k)), "message")
    if workflow.enabled.get():
        titles = {"message": "User message", "form_search": "Trip form", "retry_sections": "Retry request",
                  "flight_choice": "Flight selection", "hotel_choice": "Hotel selection", "plan_choice": "Plan selection"}
        workflow.event("input", titles[source], "done", source=source, saved_fields=workflow.fields(state.get("trip", {})),
                       requested=(state.get("form_search") or {}).get("sections") or state.get("retry_sections"))
    with workflow.step("supervisor", "Supervisor", source=source, today=state["today"],
                       active_request=state.get("pending") or state.get("last_requested")) as outcome:
        result = _coordinate(state, model)
        if result.get("pending") and not result.get("work"):
            outcome["status"] = "clarify"
        outcome.update(requested=result.get("last_requested"), pending=result.get("pending"))
    if workflow.enabled.get():
        work = result.get("work", {})
        reuse = work.get("reuse_quotes")
        sections = result.get("sections", [])
        reason = ("Recalculate with existing quotes" if reuse else "Retry failed searches" if result.get("retry_requested")
                  else "Run requested services" if sections else "Waiting for trip details" if result.get("pending")
                  else "No new searches needed")
        workflow.event("route", "Route request", "done", services=sections, decision=reason)
        for key, label in SECTION_NAMES.items():
            if key not in sections or reuse:
                reused = reuse or (key in state.get("saved_results", {}) and
                                   (result.get("retry_requested") or result.get("more_results") or
                                    result.get("selected_comparison") or state.get("hotel_choice")))
                workflow.event(key, label.title(), "reused" if reused else "skipped", kind="agent",
                               reason="Saved results available" if reused else "No search dispatched")
    return result


def _coordinate(state: ParentState, model) -> dict:
    prior = dict(state.get("trip", {}))
    # Historical checkpoints counted the duration as nights and as the return offset.
    if prior.get("days") and "nights" not in prior:
        legacy = Trip.model_validate(prior)
        prior["nights"] = legacy.days
        if legacy.trip_type == "round_trip" and not legacy.return_date and legacy.departure_date:
            prior["return_date"] = legacy.departure_date + timedelta(days=legacy.days)
    trip = Trip.model_validate(prior)
    saved = dict(state.get("saved_results", {}))
    pending = state.get("pending", [])
    last_requested = state.get("last_requested", [])
    selected = FlightOption.model_validate(state["selected_flight"]) if state.get("selected_flight") else None
    ready = dict.fromkeys(RESULT_KEYS.values())
    ready.update(reply="", sections=[], work={}, retry_sections=[], selected_comparison=None, more_results=None)
    if state.get("plan_choice"):
        previous = state.get("completed_turns", {}).get(state.get("comparison_turn"), {})
        comparison = previous.get("comparison") or {}
        match = next((p for p in comparison.get("plans", []) if p["id"] == state["plan_choice"]), None)
        if not match:
            return {**ready, "reply": "Choose a plan from the latest comparison or run a fresh full search."}
        if match["flight"]["departure"][:10] < state["today"]:
            return {**ready, "reply": "The flight date has passed. Update your trip dates first."}
        picked = {**comparison, "plans": [match], "locked": ["Flight", "Hotel"],
                  "message": "Flight and hotel fixed for further comparisons. No reservation has been made."}
        return {**ready, "selected_comparison": picked, "selected_flight": match["flight"],
                "selected_flight_id": match["flight"]["id"], "locked_hotel": match["hotel"]["id"],
                "reply": f"Selected {match['label']} with {match['hotel']['title']}."}

    retry = list(dict.fromkeys(state.get("retry_sections", [])))
    ready["retry_requested"] = bool(retry)
    date_question = None
    reuse = False
    if state.get("hotel_choice"):
        choices = saved.get("hotel", {}).get("options", [])
        if (not any(h["id"] == state["hotel_choice"] for h in choices)
                or not saved.get("hotel", {}).get("base_name")
                or not {"hotel", "activity"}.issubset(state.get("discoveries", {}))):
            return {**ready, "reply": "Choose a stay from the latest combined hotel and itinerary search."}
        work, questions = prepare(trip, ["hotel", "activity"], date.fromisoformat(state["today"]),
                                  "flight" in last_requested or selected is not None, selected)
        if questions:
            return {**ready, "reply": " ".join(questions)}
        return {**ready, "work": work, "locked_hotel": state["hotel_choice"],
                "reply": "I updated the itinerary for your chosen stay."}
    if retry:
        sections = [section for section in retry if saved.get(section, {}).get("retryable")]
        if not sections:
            return {**ready, "reply": "There are no failed searches to retry in this chat."}
        issues = []
    else:
        form = state.get("form_search")
        if form:
            turn = TurnUpdate(action="search", sections=form["sections"], changes=form["changes"])
        elif state.get("flight_choice"):
            turn = TurnUpdate(action="select_flight", sections=[], selected_flight_id=state["flight_choice"])
        else:
            if last_requested == ["flight"] and not pending:
                followup = flight_followup(state, saved, trip)
                if followup:
                    return {**ready, **followup}
            prompt = state["messages"][-1].content
            instructions = local_dates(prompt, state, pending or last_requested)
            if instructions:
                turn = TurnUpdate(action="search", sections=[], relative_dates=instructions)
                resolve_dates(turn, state)
            else:
                with workflow.step("extract", "Interpret message", kind="model", model_provider=provider_name()) as output:
                    turn = interpret(state, model)
                    output.update(action=turn.action, services=turn.sections,
                                  interpreted_fields=workflow.fields(turn.changes.model_dump()))
        if turn.relative_dates or turn.date_question:
            workflow.event("dates", "Resolve dates", "clarify" if turn.date_question else "done",
                           today=state["today"], instructions=[r.model_dump() for r in turn.relative_dates],
                           calculation="Local calendar arithmetic" if not turn.date_question else "Needs clarification",
                           resolved=workflow.fields(turn.changes.model_dump(), DATE_FIELDS))
        if turn.action in {"answer", "chat"}:
            return {**ready, "reply": turn.reply or (
                "Tell me where you would like to go, and I can look for flights, hotels or activities."
            )}
        with workflow.step("merge", "Update trip details") as output:
            trip, changed, issues = merge_trip(trip, turn, form["clear"] if form else ())
            if workflow.enabled.get():
                values = trip.model_dump(mode="json")
                supplied = set(turn.changes.model_dump(exclude_none=True))
                previous = {} if turn.new_trip else prior
                computed = {r.target for r in turn.relative_dates}
                output.update(provided=workflow.fields(values, supplied - computed),
                              calculated_dates=workflow.fields(values, supplied & computed),
                              inherited=workflow.fields(values, previous.keys() - supplied - changed),
                              defaults_or_derived=workflow.fields(values, (values.keys() - previous.keys() | changed) - supplied),
                              previous=workflow.fields(previous, changed), changed=sorted(changed))
                if issues:
                    output["status"] = "clarify"
        date_question = turn.date_question
        # A local schedule or allowance edit can use the same quotes and raw
        # discoveries. An unchanged request remains an explicit refresh.
        reuse = bool(
            turn.action == "search" and not turn.new_trip and not pending
            and not (form and form.get("reset_choices"))
            and changed and changed <= {"pace", "food_per_day", "ticket_per_visit", "extra_costs"}
            and set(turn.sections or last_requested) == set(last_requested) == set(SECTION_NAMES)
            and all(saved.get(k, {}).get("status") == "ok" for k in SECTION_NAMES)
            and all(state.get("discoveries", {}).get(k, {}).get("status") == "ok" for k in ("hotel", "activity"))
        )
        if turn.new_trip or (form and form.get("reset_choices")):
            ready["locked_hotel"] = None
            selected = None
        if turn.new_trip:
            ready["evidence_scope"] = state["turn_id"]
            ready["catalog"] = {}
            saved, pending, last_requested, selected = {}, [], [], None
        if "destination" in changed:
            ready["locked_hotel"] = None
        if changed & (FLIGHT_FIELDS - {"days"}) or ("days" in changed and trip.trip_type == "round_trip" and not trip.return_date):
            if selected:
                saved.pop("hotel", None)
                saved.pop("activity", None)
            selected = None
        for section, fields in FIELDS_BY_SECTION.items():
            relevant_changes = changed & fields
            if section in {"hotel", "flight"} and changed & PRICE_FIELDS:
                saved.pop(section, None)
            if section == "flight" and relevant_changes == {"days"} and (
                trip.trip_type == "one_way" or trip.return_date
            ):
                continue
            if relevant_changes and not reuse:
                saved.pop(section, None)
        if turn.action == "select_flight":
            matches = [
                option for option in saved.get("flight", {}).get("options", [])
                if option["id"] == turn.selected_flight_id
            ]
            if not matches:
                return {**ready, "reply": "Which currently listed flight should I use? You can give its option ID."}
            selected = FlightOption.model_validate(matches[0])
            sections = [part for part in last_requested if part in {"hotel", "activity"}]
            ready["reply"] = f"Selected {selected.title}, arriving {selected.arrival:%Y-%m-%d at %H:%M} local time."
        else:
            sections = list(dict.fromkeys(turn.sections or pending or last_requested))
            if turn.sections or not pending or not last_requested:
                last_requested = sections

    ready["discoveries"] = {k: v for k, v in state.get("discoveries", {}).items() if k in saved}
    ready.update(
        trip=trip.model_dump(mode="json"),
        last_requested=last_requested,
        saved_results=saved,
        selected_flight_id=selected.id if selected else None,
        selected_flight=selected.model_dump(mode="json") if selected else None,
    )
    if date_question:
        return {**ready, "comparison_turn": None, "pending": sections, "reply": "\n\n".join([*issues, date_question])}
    if not sections:
        if not ready["reply"]:
            workflow.event("scope", "Identify services", "clarify", reason="Choose the services to search.")
        return {**ready, "pending": [], "reply": ready["reply"] or "Would you like flights, hotels, activities or a full trip?"}

    include_flight = "flight" in last_requested or selected is not None
    with workflow.step("validate", "Validate dates and budget", services=sections) as output:
        work, questions = prepare(trip, sections, date.fromisoformat(state["today"]), include_flight, selected)
        output.update({key: work.get(key) for key in ("check_in", "check_out", "activity_days", "return_on")})
        if budget := trip.budget_summary():
            output["group_budget"] = dict(currency=budget.currency, target=budget.target_minor / 100,
                                          ceiling=budget.ceiling_minor / 100)
        if selected and not trip.within_ceiling(selected.journey.total if selected.journey and selected.journey.total is not None else selected.price):
            issues.append("Your selected flight exceeds the revised budget. Choose a different flight or change the limit.")
        if questions or issues:
            output.update(status="clarify", questions=questions + issues)
    work["flight_only"] = last_requested == ["flight"]
    work["manual"] = bool(state.get("form_search")) or model is None or bool(
        trip.departure_airport and trip.arrival_airport
    )
    if issues or questions:
        return {**ready, "comparison_turn": None, "pending": sections, "reply": "\n\n".join(dict.fromkeys([*issues, *questions]))}
    if reuse:
        work["reuse_quotes"] = True
        ready["flight_result"] = saved["flight"]
        ready["hotel_result"] = ready["discoveries"]["hotel"]
        ready["activity_result"] = ready["discoveries"]["activity"]
        ready["reply"] = "I recalculated your plan using the previous quotes. Refresh to check current prices."
    return {**ready, "pending": pending if retry else [], "sections": sections, "work": work}


def dispatch(state: ParentState):
    if state["work"].get("reuse_quotes"):
        return "compose"
    return [Send(section, {"work": state["work"]}) for section in state["sections"]] or "compose"


SEARCH_BUDGET = {"flight": 6, "hotel": 2, "activity": 2}


def worker_node(state: ParentState, *, section: Section, worker, allowances=None, node=None) -> dict:
    cap = SEARCH_BUDGET[section]
    token = searches_left.set(allowances.get(section, cap) if allowances is not None else cap)
    try:
        with workflow.step(node or section, SECTION_NAMES[section].title(), kind="agent",
                           inputs=workflow.fields(state["work"]["trip"], FIELDS_BY_SECTION[section])) as output:
            result = run_worker(section, worker, state["work"])
            output.update(status={"error": "failed", "needs_input": "clarify"}.get(result["status"], "done"),
                          outcome=result["status"], options=len(result.get("options", [])), retryable=result["retryable"])
            return {RESULT_KEYS[section]: result}
    finally:
        if allowances is not None:
            allowances[section] = searches_left.get()
        searches_left.reset(token)


def compose(state: ParentState) -> dict:
    saved = dict(state.get("saved_results", {}))
    results = [SectionResult.model_validate(state["more_results"])] if state.get("more_results") else []
    pool = state.get("flight_pool", []) if "flight" in saved else []
    for section in state["sections"]:
        data = state.get(RESULT_KEYS[section])
        if data:
            if section == "flight":
                data = dict(data)
                pool = data.pop("more_flights", [])
            saved[section] = data
            results.append(SectionResult.model_validate(data))
    discoveries = dict(state.get("discoveries", {}))
    current = {result.section: result for result in results}
    for name in ("hotel", "activity"):
        if name in current:
            discoveries[name] = current[name].model_dump(mode="json")
    choice = state.get("hotel_choice") if state.get("work") else None
    full_trip = set(state.get("last_requested", [])) == set(SECTION_NAMES)
    matrix = {}
    if choice or (state.get("retry_requested") and {"hotel", "activity"}.issubset(state.get("last_requested", []))
                  and (full_trip or current.keys() & {"hotel", "activity"})):
        for name in ("hotel", "activity"):
            if name not in current and discoveries.get(name, {}).get("status") == "ok":
                current[name] = SectionResult.model_validate(discoveries[name])
    if "hotel" in current or "activity" in current:
        with workflow.step("schedule", "Build daily routes" if "activity" in current else "Rank stays",
                           selected_stay=bool(choice or state.get("locked_hotel"))) as output:
            matrix = coordinate_stays(state["work"], current.get("hotel"), current.get("activity"),
                                      choice or state.get("locked_hotel"))
            if "activity" in current:
                days = current["activity"].days
                output.update(days=len(days), visits=sum(len(day.visits) for day in days),
                              travel_minutes=sum(day.travel_minutes for day in days))
            if "hotel" in current:
                output["stays"] = len(current["hotel"].options)
        for name, result in current.items():
            updated = result.model_dump(mode="json")
            if name not in state["sections"] and (choice or (
                updated != saved.get(name) and "hotel" in current and any(h.coordinates for h in current["hotel"].options)
            )):
                results.append(result)
            saved[name] = updated
    results.extend(SectionResult.model_validate(data) for data in state.get("agent_cards", []))
    reply = state["reply"]
    needs_input = [result.section for result in results if result.status == "needs_input"]
    if not reply:
        if any(result.status == "ok" for result in results):
            reply = f"Here are the results for {state['trip']['destination']}."
        elif len(results) == 1 and results[0].status in {"empty", "needs_input"}:
            reply = results[0].message
        elif needs_input:
            reply = "I need a few more details to complete these searches."
        elif any(result.status == "error" for result in results):
            reply = "Some searches could not be completed. See the details below."
        else:
            reply = "I found no matching options for these searches."
    trip = Trip.model_validate(state["trip"]) if state.get("trip") else None
    comparison = Comparison.model_validate(state["selected_comparison"]) if state.get("selected_comparison") else None
    if full_trip and state.get("work") and (current or choice):
        available = {k: SectionResult.model_validate(v) for k, v in saved.items()}
        raw = discoveries.get("activity")
        places = SectionResult.model_validate(raw).options if raw else []
        with workflow.step("budget", "Calculate trip costs", currency=trip.currency, target=trip.budget,
                           mode=trip.budget_mode, basis=trip.budget_basis) as output:
            comparison = compare(trip, state["work"], available, places, matrix,
                                 state.get("selected_flight_id"), state.get("locked_hotel"))
            output.update(combinations_checked=comparison.checked, locked=comparison.locked,
                          estimates=[dict(label=p.label, low=p.low_minor/100, high=p.high_minor/100,
                                          missing=p.unknowns) for p in comparison.plans])
        workflow.event("compare", "Compare plans", "done", plans=len(comparison.plans), summary=comparison.message)
    requested = state.get("last_requested", [])
    if (state.get("completion") or {}).get("alternatives"):
        requested = list(dict.fromkeys(r.section for r in results))
    response = ChatResponse(
        comparison=comparison, trip=trip, requested_sections=requested,
        completion=state.get("completion"),
        budget_summary=trip.budget_summary() if trip else None,
        reply=reply, sections=results,
        retryable_sections=[section for section, result in saved.items() if result.get("retryable")],
    ).model_dump(mode="json")
    workflow.event("reply", "Prepare reply", "done", sections=[r.section for r in results],
                   retryable=response["retryable_sections"], awaiting_input=bool(state.get("pending") or needs_input))
    summary = state.get("last_comparison")
    if comparison:
        summary = {"message": comparison.message, "plans": [
            {"label": p.label, "flight": p.flight.title, "hotel": p.hotel.title, "currency": p.currency,
             "low": p.low_minor / 100, "high": p.high_minor / 100, "unknowns": p.unknowns,
             "warnings": p.warnings} for p in comparison.plans
        ]}
    elif state["sections"] or state.get("pending") or any(not r.historical for r in results):
        summary = None
    completed = {**state.get("completed_turns", {}), state["turn_id"]: response}
    return {
        "saved_results": saved,
        "flight_pool": pool,
        "discoveries": discoveries,
        "pending": list(dict.fromkeys([*state.get("pending", []), *needs_input])),
        "response": response,
        "comparison_turn": state["turn_id"] if comparison else (state.get("comparison_turn") if summary else None),
        "last_comparison": summary,
        "completed_turns": dict(list(completed.items())[-5:]),
        "messages": [AIMessage(content=reply, id=f"assistant-{state['turn_id']}")],
    }


def build_graph(model, checkpointer, *, supervisor=None, planner=False, chat=False, specialists=False, v5=False, assistant=False,
                timezone="Asia/Kolkata"):
    def history(state, config):
        return History(checkpointer, config["configurable"]["thread_id"], state.get("evidence_scope", "initial"))

    def start_turn(state: ParentState, config: RunnableConfig):
        manual = any(state.get(k) for k in ("form_search", "retry_sections", "flight_choice", "hotel_choice", "plan_choice"))
        if supervisor is None or manual:
            result = coordinate(state, model)
            result["completion"] = result["objective_progress"] = None
            if state.get("form_search"):
                result["objective"] = None
                if set(state["form_search"].get("changes", {})) & {"origin", "destination", "departure_date", "departure_airport", "arrival_airport"}:
                    result["comparison_dates"] = []
            if supervisor is not None and result.get("work"):
                result["work"]["retain_all"] = True
            return result
        workflow.event("input", "User message", "done", engine="Agent")
        if assistant:
            from assistant.engine import run_turn
            return run_turn(state, supervisor, history(state, config), timezone)
        if v5:
            from voyager.engine import run_turn
            return run_turn(state, model, supervisor, history(state, config), timezone)
        if chat:
            from core.chat import run_chat
            return run_chat(state, model, supervisor, history(state, config), timezone, specialists=specialists)
        from tools.session import TravelSession

        travel = TravelSession(state, model, planner=planner)
        context = Context(history(state, config), state["today"], state["turn_id"], travel)
        try:
            with workflow.nested_run():
                messages = conversation(state, travel.inventory(), planner=planner)
                result = supervisor.invoke({"messages": messages, "context": context})
            return travel.finish(result["answer"])
        except (*CONNECTION_ERRORS, *STATUS_ERRORS, TimeoutError) as exc:
            if not (travel.revision or travel.cards or travel.archive or travel.comparison):
                raise
            return travel.interrupted(limit_message(exc) if isinstance(exc, RATE_LIMITS) else None)

    def finish_turn(state: ParentState, config: RunnableConfig):
        if (chat or v5 or assistant) and state.get("chat_response"):
            from core.chat import finish_chat
            return finish_chat(state)
        result = compose(state)
        response = result["response"]
        shown = [r for r in response["sections"] if not r.get("historical")]
        if shown or response["comparison"] or state.get("flight_choice"):
            remaining = result["flight_pool"] if any(r["section"] == "flight" for r in shown) else []
            evidence = ChatResponse.model_validate({**response, "sections": shown})
            if (chat or v5) and shown and evidence.trip:
                from core.chat import save_manual_results
                result["catalog"] = save_manual_results(state, evidence, remaining)
            history(state, config).append(state["turn_id"], evidence, remaining,
                                          state.get("selected_flight_id"), state.get("locked_hotel"))
        return result

    graph = StateGraph(ParentState)
    graph.add_node("coordinate", start_turn)
    workers = {
        "flight": partial(search_flights, model=model),
        "hotel": search_hotels,
        "activity": search_activities,
    }
    for section, worker in workers.items():
        graph.add_node(section, partial(worker_node, section=section, worker=worker))
        graph.add_edge(section, "compose")
    graph.add_node("compose", finish_turn)
    graph.add_edge(START, "coordinate")
    graph.add_conditional_edges("coordinate", dispatch, [*workers, "compose"])
    graph.add_edge("compose", END)
    return graph.compile(checkpointer=checkpointer)
