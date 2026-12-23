# Compatibility suite for the classic supervisor. The default agent uses tests/test_chat.py and travel_smoke.
"""Opt-in model intent checks. Only local trip updates and date calculations can run."""
import argparse
import os
from datetime import timedelta
from unittest.mock import patch

from dotenv import load_dotenv
from config.model_errors import BAD_REQUESTS
from langchain_core.messages import AIMessage, HumanMessage

from config.models import make_model
from core.state import Context
from core.supervisor import conversation, correction_hint, invoke_model, is_tool_rejection
from evaluation.scenarios import TODAY
from schemas.planner import TripChanges
from tools.session import TravelSession
from tools.travel import production_registry


def cases():
    yield "complete", {
        "messages": [HumanMessage(content=(
            "Organise my whole trip from Banglore to Jaipurr. Leave in six days, stay for four days. "
            "I love forts and markets. Balance comfort and cost."))]
    }
    yield "partial", {
        "messages": [HumanMessage(content=(
            "Sirf flight aur hotel chahiye. Pune to Goa, 9 January 2027, three nights. "
            "I'll arrange sightseeing myself."))]
    }
    yield "correction", {
        "trip": {"destination": "Lisbon", "origin": "Paris", "nights": 2,
                 "hotel_preferences": "Quiet and central", "activity_preferences": "Live music"},
        "last_requested": ["hotel", "activity"], "pending": ["hotel", "activity"],
        "messages": [HumanMessage(content="I want a quiet central stay and a music itinerary."),
                     AIMessage(content="When do you arrive?"),
                     HumanMessage(content="Make it three nights instead. Still deciding on dates. No searches yet.")]
    }


def check(name, session, calls):
    trip = session.trip
    services = set(session.services)
    if name == "correction":
        return (trip.nights == 3 and trip.destination == "Lisbon" and not trip.check_in_date
                and trip.hotel_preferences == "Quiet and central" and trip.activity_preferences == "Live music"
                and not any(c["name"] == "search_travel" for c in calls))
    expected = {"flight", "hotel", "activity"} if name == "complete" else {"flight", "hotel"}
    if services != expected or any(not set(c["args"].get("services", [])) <= expected
                                   for c in calls if c["name"] == "search_travel"):
        return False
    if trip.budget or trip.flight_max_price or trip.hotel_max_total or trip.cabin or trip.return_date:
        return False
    if name == "partial":
        return (trip.nights == 3 and str(trip.departure_date) == "2027-01-09"
                and (trip.origin or "").casefold() == "pune" and (trip.destination or "").casefold() == "goa")
    return (trip.days == 4 and not trip.nights and not trip.lowest_fare and not trip.return_date
            and (trip.origin or "").casefold() in ("bangalore", "bengaluru")
            and (trip.destination or "").casefold() == "jaipur" and bool(trip.activity_preferences)
            and trip.departure_date == TODAY + timedelta(days=6))


def evaluate(model, registry, name, state):
    # Observe the trip at the search boundary. A date calculation may precede or follow an edit.
    state = {"today": str(TODAY), **state}
    session = TravelSession(state, model=None)
    context = Context(None, state["today"], "synthetic", session)
    messages, cache, calls = conversation(state), {}, []
    tokens = 0
    for step in range(1, 4):
        response = invoke_model(model, messages)
        tokens += (response.usage_metadata or {}).get("total_tokens", 0)
        if response.invalid_tool_calls or not response.tool_calls:
            print(name, "Stopped before search", ascii(response.content[:260]), flush=True)
            break
        local = []
        for call in response.tool_calls:
            calls.append(call)
            if call["name"] == "search_travel":
                # Validate the inline search and evaluate its facts without any external lookup.
                args = registry.validate("search_travel", call["args"])
                if args.alternatives or args.departures:
                    return False
                fields = args.model_dump(include=set(TripChanges.model_fields) | {"services"}, exclude_none=True)
                local.append({**call, "name": "update_trip", "args": fields})
                break
            if call["name"] not in {"update_trip", "resolve_dates"}:
                break
            local.append(call)
        results, cache = registry.execute(local, context, cache, step)
        if calls[-1]["name"] == "search_travel" or len(local) != len(response.tool_calls) or check(name, session, calls):
            break
        messages.extend([AIMessage(content="", tool_calls=local), *results])
    print(name, "rounds", step, "tokens", tokens, ascii([(c["name"], c["args"]) for c in calls]), flush=True)
    return check(name, session, calls)


def run(only=None, effort=None):
    load_dotenv()
    settings = {"LANGSMITH_TRACING": "false", "LANGCHAIN_TRACING_V2": "false"}
    if effort:
        settings["GROQ_REASONING_EFFORT"] = effort
    with patch.dict(os.environ, settings):
        registry = production_registry()
        model = make_model(agent=True)
        if model is None:
            raise SystemExit("Configure a model API key first.")
        model = model.bind_tools(registry.definitions_for(has_results=False))
        failed = []
        for name, state in cases():
            if only and name != only:
                continue
            try:
                passed = evaluate(model, registry, name, state)
            except BAD_REQUESTS as exc:
                if not is_tool_rejection(exc):
                    raise SystemExit(f"{name}: Provider rejected the request (400)") from None
                print(name, correction_hint(model, exc))
                passed = False
            except Exception as exc:
                raise SystemExit(f"{name}: {type(exc).__name__}, status {getattr(exc, 'status_code', 'unknown')}") from None
            if not passed:
                failed.append(name)
        if failed:
            raise SystemExit("Review failed decisions: " + ", ".join(failed))
        print("Selected synthetic intent checks passed.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=[name for name, _ in cases()])
    parser.add_argument("--effort", choices=["low", "medium", "high"], help="Temporary Groq GPT-OSS override")
    args = parser.parse_args()
    run(args.case, args.effort)
