"""Exercise native travel calls with the configured model and simulated providers. Consumes model quota only."""
import argparse
import json
import os
import secrets
from contextlib import ExitStack
from datetime import datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from evaluation.fixtures import Provider
from evaluation.scenarios import FULL
from main import create_app


def check_alternatives(client, provider, headers, thread):
    """Real model, fixed calendar, no live travel requests."""
    with patch("main.datetime") as clock:
        clock.now.return_value = datetime(2026, 12, 20)
        for text in ("i wanna go from bomby to bhubaneshwar . recommend cheap flights for one adult, show cards for each date",
                     "4 to 6 days later from now", "all these 3"):
            response = client.post("/chat/stream", headers=headers,
                                   json=dict(thread_id=thread, turn_id=str(uuid4()), prompt=text))
            events = [json.loads(line) for line in response.iter_lines()]
            if events[-1]["type"] != "result" or any(e.get("kind") == "model" and e["status"] == "failed"
                                                      for e in events):
                raise SystemExit("Model or stream error. Stopping the sample.")
            data = events[-1]["response"]
            print(text, ascii(data["reply"][:240]))
            if provider.calls:
                break
        expected = {"2026-12-24", "2026-12-25", "2026-12-26"}
        requests = [params for service, params in provider.calls if service == "flight"]
        if (len(requests) != len(provider.calls) or {p["outbound_date"] for p in requests} != expected
                or (data["trip"] or {}).get("departure_date") or (data.get("completion") or {}).get("status") != "complete"):
            raise SystemExit("Expected three dates, flights only and no committed departure.")
        dates = {o["departure"][:10] for section in data["sections"] for o in section["options"]}
        if dates != expected:
            raise SystemExit("Not all three dates were displayed.")
        print("Verified three departure dates without selecting one.")


def run(follow_up=False, preferences=False, complete=False, relative_trip=False, alternatives=False, engine="agent"):
    with ExitStack() as stack:
        provider = Provider()
        stack.enter_context(patch.dict(os.environ, {"ORS_API_KEY": "", "LANGSMITH_TRACING": "false",
                                                   "LANGCHAIN_TRACING_V2": "false"}))
        for section in FULL:
            stack.enter_context(patch(f"providers.serp_{section}.serp_search", provider.search))
        stack.enter_context(patch("agents.flight_agent.airport_evidence", return_value=[]))
        stack.enter_context(patch("requests.sessions.Session.request", side_effect=AssertionError("unexpected provider")))
        client = stack.enter_context(TestClient(create_app(engine=engine, database=":memory:")))
        if not client.app.state.chat_enabled:
            raise SystemExit("Configure a model API key to run this test.")
        prompt = "Find me affordable economy flights from Mumbai to Delhi aftr 10 days for one adult."
        headers = {"Authorization": "Bearer " + secrets.token_urlsafe(32)}
        thread = str(uuid4())
        if alternatives:
            return check_alternatives(client, provider, headers, thread)
        target = str(datetime.now(client.app.state.timezone).date() + timedelta(days=10))
        if relative_trip:
            prompt = ("Plan my entire four-day holiday from Mumbai to Delhi aftr seven days. "
                      "I enjoy historic sites and prefer luxury hotels.")
            target = str(datetime.now(client.app.state.timezone).date() + timedelta(days=7))
        elif complete:
            prompt = ("Put together my entire four-day holiday from Delhi (DEL) to Jaipur (JAI), "
                      "leaving 9 January 2027. I enjoy art and would prefer a hotel with a pool. "
                      "Show me a recommended plan.")
        elif preferences:
            prompt = ("Plan my whole trip from Bengaluru to Jaipur leaving in eight days, "
                      "including flights, hotel and sightseeing. I enjoy museums and want comfort at a good price.")
        elif follow_up:
            provider.fault = "many"
            seed = client.post("/chat", headers=headers, json=dict(thread_id=thread, turn_id=str(uuid4()),
                search=dict(sections=["flight"], changes=dict(origin="Mumbai", destination="Delhi",
                    departure_airport="BOM", arrival_airport="DEL", departure_date=target, cabin="business"))))
            assert len(seed.json()["sections"][0]["options"]) == 3
            provider.calls.clear()
            prompt = "Show me all 15 business flights from the last results, not only the first three."
        if engine == "agent" and (complete or relative_trip):
            prompt = prompt.replace("Mumbai to Delhi", "Delhi to Jaipur") + " This is for one adult."
        response = client.post("/chat/stream", headers=headers,
                               json={"turn_id": str(uuid4()), "thread_id": thread, "prompt": prompt})
        events = [json.loads(line) for line in response.iter_lines()]
        for event in events:
            if event.get("kind") in ("model", "tool", "preflight", "plan") or event.get("title", "").startswith("Waiting for "):
                print(event["title"], event["status"], event["data"])
        if events[-1]["type"] != "result":
            raise SystemExit(events[-1].get("detail", "Failed"))
        answer = events[-1]["response"]
        print(ascii(answer["reply"][:400]))
        print("Simulated provider attempts", len(provider.calls))
        if engine == "agent":
            if answer["trip"] is not None or not answer["reply"].strip():
                raise SystemExit("Expected a conversational reply with no shared trip.")
            if preferences:
                if provider.calls:
                    raise SystemExit("Lookups ran before the trip duration was specified.")
                return
            if follow_up:
                if provider.calls or not any(len(s["options"]) == 15 for s in answer["sections"]):
                    raise SystemExit("Expected all 15 previously quoted fares, without a search.")
                return
            flights = [p for s, p in provider.calls if s == "flight"]
            expected = "2027-01-09" if complete else target
            if not flights or any(p["outbound_date"] != expected for p in flights):
                raise SystemExit("Expected flight quotes on the requested date.")
            if complete or relative_trip:
                if set(s for s, p in provider.calls) != set(FULL):
                    raise SystemExit("The full trip is missing provider evidence.")
                if not any(e.get("title") in ("build_itinerary", "compare_plans", "optimize_routes")
                           and e["status"] == "done" for e in events):
                    raise SystemExit("The daily schedule was not calculated.")
            elif any(p.get("travel_class") != 1 for p in flights):
                raise SystemExit("Unexpected cabin.")
            if answer["completion"]["status"] != "complete":
                raise SystemExit("Chat interrupted before completion.")
            return
        if complete or relative_trip:
            outcome = answer.get("completion") or {}
            print("Checked outcome", outcome)
            if (outcome.get("status") != "complete" or set(outcome.get("displayed", [])) != set(FULL)
                    or outcome.get("itinerary_days") != 4 or answer["trip"]["departure_date"] != (target if relative_trip else "2027-01-09")):
                raise SystemExit("Full objective was not satisfied.")
            if any(e.get("kind") == "model" and e.get("status") == "failed" for e in events):
                raise SystemExit("Plan preserved but model review failed.")
            return
        if preferences:
            trip = answer["trip"]
            if provider.calls or any(trip.get(k) for k in ("return_date", "days", "nights", "check_out_date")):
                raise SystemExit("Searched or assumed the duration without asking.")
            if any(e.get("kind") == "model" and e.get("status") == "failed" for e in events):
                raise SystemExit("The model failed before asking for missing details.")
            if not answer["reply"].strip():
                raise SystemExit("Missing reply")
            follow = client.post("/chat", headers=headers, json=dict(
                thread_id=thread, turn_id=str(uuid4()),
                prompt="Length undecided. Save my updated interests. I love historic palaces but want to skip museums. No searches yet."))
            if follow.status_code != 200:
                raise SystemExit(follow.json().get("detail", "Preference update failed"))
            saved = follow.json()["trip"]
            interests = saved.get("activity_preferences")
            print("Follow-up", ascii(follow.json()["reply"][:400]))
            print("Saved sightseeing preferences", ascii(interests))
            if not isinstance(interests, str) or not all(word in interests.casefold() for word in ("palace", "museum")):
                raise SystemExit("Expected text preserving both palaces and the museum exception.")
            if provider.calls or any(saved.get(k) for k in ("return_date", "days", "nights", "check_out_date")):
                raise SystemExit("Follow-up searched or assumed the duration.")
            return
        if not any(s["section"] == "flight" and s["options"] for s in answer["sections"]):
            raise SystemExit("No flight cards")
        trip = answer["trip"]
        if trip["departure_date"] != target or trip["cabin"] != ("business" if follow_up else "economy"):
            raise SystemExit("Wrong date or cabin")
        if any(e.get("kind") == "model" and e.get("status") == "failed" for e in events):
            raise SystemExit("Cards survived a model failure, but the live check is incomplete.")
        if follow_up and (provider.calls or len(answer["sections"][0]["options"]) != 15):
            raise SystemExit("Saved results did not render correctly.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--follow-up", action="store_true")
    mode.add_argument("--preferences", action="store_true")
    mode.add_argument("--complete", action="store_true")
    mode.add_argument("--relative-trip", action="store_true")
    mode.add_argument("--alternatives", action="store_true")
    parser.add_argument("--engine", choices=("planner", "classic", "agent"), default="agent")
    run(**vars(parser.parse_args()))
