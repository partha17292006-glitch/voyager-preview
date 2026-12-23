import json
import secrets
import unittest
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import requests
from fastapi.testclient import TestClient

from agents.flight_agent import Airports, resolve_airports
from main import create_app
from schemas.planner import Trip, TurnUpdate
from providers.provider import ProviderError, request_json, serp_search
from providers.serp_activity import serp_activity
from providers.serp_flight import serp_flight
from providers.tavily import _tavily_search


DEPARTURE = date.today() + timedelta(days=40)
ARRIVAL = DEPARTURE + timedelta(days=1)
RETURN = DEPARTURE + timedelta(days=6)


def flight_group(origin="BOM", destination="DXB", start=DEPARTURE, end=ARRIVAL, price=450, number="XY 101"):
    return {
        "price": price,
        "total_duration": 200,
        "flights": [{
            "airline": "Example Air",
            "flight_number": number,
            "travel_class": "Economy",
            "departure_airport": {"id": origin, "time": f"{start} 22:00"},
            "arrival_airport": {"id": destination, "time": f"{end} 01:20"},
        }],
    }


class TestPlanner(unittest.TestCase):
    def setUp(self):
        self.model = Mock()
        self.model.with_structured_output.side_effect = self.structured_model
        self.updates = {}
        self.contexts = []
        self.client = self.enterContext(TestClient(create_app(model=self.model, database=":memory:", engine="legacy")))
        self.thread = str(uuid4())
        self.headers = self.new_session_headers()
        self.flight_api = self.enterContext(patch("providers.serp_flight.serp_search"))
        self.hotel_api = self.enterContext(patch("providers.serp_hotel.serp_search"))
        self.activity_api = self.enterContext(patch("providers.serp_activity.serp_search"))
        self.flight_api.return_value = {"best_flights": [{"flights": []}, flight_group()]}
        self.hotel_api.return_value = {"properties": [
            {"name": "Example Hotel", "overall_rating": 4.5, "total_rate": {"extracted_after_taxes_fees": 700}},
        ]}
        self.activity_api.return_value = {"top_sights": {"sights": [
            {"title": "Example Park", "rating": 4.7, "price": "Free"},
        ]}}

    @staticmethod
    def new_session_headers():
        return {"Authorization": f"Bearer {secrets.token_urlsafe(32)}"}

    def structured_model(self, schema, *, method):
        self.assertIs(schema, TurnUpdate)
        self.assertEqual(method, "json_schema")
        return SimpleNamespace(invoke=self.interpret)

    def interpret(self, messages):
        self.contexts.append(json.loads(messages[1].content))
        return TurnUpdate.model_validate({"sections": [], **self.updates[messages[-1].content]})

    def post(self, *, prompt=None, retry=None, turn_id=None, headers=None):
        payload = {"thread_id": self.thread, "turn_id": turn_id or str(uuid4())}
        if prompt is not None:
            payload["prompt"] = prompt
        if retry is not None:
            payload["retry_sections"] = retry
        response = self.client.post("/chat", json=payload, headers=headers or self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def full_trip(self):
        self.updates["Trip"] = {
            "action": "search", "sections": ["flight", "hotel", "activity", "flight"],
            "changes": {
                "origin": "BOM", "destination": "DXB", "adults": 3,
                "departure_date": DEPARTURE.isoformat(), "days": 4,
            },
        }
        return self.post(prompt="Trip")

    def test_multi_turn_correction_persists_fields_and_deduplicates_sections(self):
        initial = self.full_trip()
        self.assertEqual([item["section"] for item in initial["sections"]], ["flight", "hotel", "activity"])
        self.assertEqual(self.flight_api.call_count, 1)
        self.assertEqual(self.flight_api.call_args.args[0]["adults"], 3)
        self.assertEqual(self.hotel_api.call_args.args[0]["adults"], 3)
        self.assertNotIn("messages", initial)

        self.updates["Five days"] = {"action": "search", "changes": {"days": 5}}
        updated = self.post(prompt="Five days")
        self.assertEqual(self.contexts[-1]["trip"]["adults"], 3)
        self.assertEqual(self.contexts[-1]["trip"]["destination"], "DXB")
        self.assertEqual(self.flight_api.call_args.args[0]["adults"], 3)
        self.assertEqual(self.hotel_api.call_args.args[0]["check_out_date"], str(DEPARTURE + timedelta(days=4)))
        self.assertEqual(len(updated["sections"][2]["days"]), 5)

    def test_hotel_only_validates_dates_and_can_resume_pending_intent(self):
        self.updates["Find hotels"] = {
            "action": "search", "sections": ["hotel"],
            "changes": {"destination": "Dubai", "check_in_date": "2099-02-30", "nights": 3},
        }
        result = self.post(prompt="Find hotels")
        self.assertIn("valid hotel check-in date", result["reply"])
        self.hotel_api.assert_not_called()

        self.updates["Check in"] = {"action": "search", "changes": {"check_in_date": str(DEPARTURE)}}
        result = self.post(prompt="Check in")
        self.assertEqual([item["section"] for item in result["sections"]], ["hotel"])
        self.assertEqual(self.hotel_api.call_args.args[0]["check_out_date"], str(DEPARTURE + timedelta(days=3)))
        self.assertEqual(self.contexts[-1]["trip"]["destination"], "Dubai")
        self.flight_api.assert_not_called()

    def test_shared_duration_and_flight_only_airport_clarification(self):
        self.updates["Plan a trip"] = {
            "action": "search", "sections": ["flight", "hotel", "activity"],
            "changes": {"origin": "AAA", "destination": "Highland Province", "departure_date": str(DEPARTURE)},
        }
        result = self.post(prompt="Plan a trip")
        self.assertEqual(result["reply"], "How many days is your trip? I’ll use that to plan your stay and activities.")

        self.updates["Only flights"] = {"action": "search", "sections": ["flight"]}
        with patch("agents.flight_agent.resolve_airports", return_value=Airports(origin="AAA", destination=None)):
            result = self.post(prompt="Only flights")
        self.assertEqual(result["sections"][0]["status"], "needs_input")
        self.assertIn("Which city or airport in Highland Province", result["reply"])
        self.flight_api.assert_not_called()
        self.hotel_api.assert_not_called()
        self.activity_api.assert_not_called()

        self.updates["BBB"] = {"action": "search", "changes": {"destination": "BBB"}}
        url = "https://www.google.com/travel/flights?tfs=synthetic-route"
        self.flight_api.return_value = {"search_metadata": {"google_flights_url": url}}
        result = self.post(prompt="BBB")
        self.assertEqual(self.contexts[-1]["pending_sections"], ["flight"])
        self.assertEqual(result["sections"][0]["status"], "empty")
        self.assertIn("no fares for AAA to BBB", result["reply"])
        self.assertEqual(result["sections"][0]["source_url"], url)
        self.assertEqual(self.flight_api.call_args.args[0]["outbound_date"], str(DEPARTURE))
        self.hotel_api.assert_not_called()
        self.activity_api.assert_not_called()

    def test_partial_failure_and_targeted_retry_without_model_call(self):
        hotels = self.hotel_api.return_value
        self.hotel_api.side_effect = ProviderError("test hotel provider", retryable=True)
        result = self.full_trip()
        self.assertEqual([item["status"] for item in result["sections"]], ["ok", "error", "ok"])
        self.assertEqual(result["retryable_sections"], ["hotel"])

        self.hotel_api.side_effect = None
        self.hotel_api.return_value = hotels
        recovered = self.post(retry=["hotel", "flight", "hotel"])
        self.assertEqual([item["section"] for item in recovered["sections"]], ["hotel"])
        self.assertEqual(recovered["retryable_sections"], [])
        self.assertEqual(self.hotel_api.call_count, 2)
        self.assertEqual(self.flight_api.call_count, 1)
        self.assertEqual(len(self.contexts), 1)

    def test_selection_updates_hotel_and_activity_dates_without_searching_flights_again(self):
        first = self.full_trip()
        chosen = first["sections"][0]["options"][0]
        self.updates["Use that flight"] = {"action": "select_flight", "selected_flight_id": chosen["id"]}
        result = self.post(prompt="Use that flight")
        self.assertEqual([item["section"] for item in result["sections"]], ["hotel", "activity"])
        self.assertIn(str(ARRIVAL), result["reply"])
        self.assertEqual(self.hotel_api.call_args.args[0]["check_in_date"], str(ARRIVAL))
        self.assertEqual(result["sections"][1]["days"][0]["on_date"], str(ARRIVAL))
        self.assertEqual(self.flight_api.call_count, 1)

    def test_compare_previous_results_replays_without_duplicate_calls_and_isolates_sessions(self):
        self.full_trip()
        self.updates["Which flight?"] = {"action": "answer", "reply": "Example Air."}
        turn_id = str(uuid4())
        comparison = self.post(prompt="Which flight?", turn_id=turn_id)
        self.assertEqual(comparison, self.post(prompt="Which flight?", turn_id=turn_id))
        self.assertTrue(self.contexts[-1]["saved_options"]["flight"]["options"])
        self.assertEqual(len(self.contexts), 2)
        self.assertEqual(self.flight_api.call_count, 1)
        self.updates["Thanks"] = {"action": "chat", "reply": "You're welcome."}
        self.post(prompt="Thanks")
        self.assertEqual(comparison, self.post(prompt="Which flight?", turn_id=turn_id))
        self.assertEqual(len(self.contexts), 3)
        self.post(prompt="Which flight?", headers=self.new_session_headers())
        self.assertEqual(self.contexts[-1]["saved_options"], {})
        unauthenticated = self.client.post("/chat", json={
            "thread_id": self.thread, "turn_id": str(uuid4()), "prompt": "Which flight?",
        })
        self.assertEqual(unauthenticated.status_code, 401)


    def manual(self, sections, **changes):
        payload = {"thread_id": self.thread, "turn_id": str(uuid4()),
                   "search": {"sections": sections, "changes": changes}}
        response = self.client.post("/chat", json=payload, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_manual_full_trip_no_model_and_budget(self):
        self.flight_api.return_value = {"best_flights": [flight_group("BOM", "GOI")]}
        data = self.manual(["flight", "hotel", "activity"], origin="Mumbai", destination="Goa",
                           departure_airport="BOM", arrival_airport="GOI", days=5, adults=2,
                           departure_date=str(DEPARTURE), child_ages=[6, 14], domestic_india=True,
                           budget=12500, budget_basis="person", pace="relaxed")
        self.assertEqual(data["budget_summary"], {"target_minor": 5000000, "ceiling_minor": 5500000, "currency": "INR"})
        self.assertEqual(self.flight_api.call_args.args[0]["children"], 1)
        self.assertEqual(self.flight_api.call_args.args[0]["adults"], 3)
        self.assertEqual(self.hotel_api.call_args.args[0]["children_ages"], "6,14")
        self.assertEqual(self.hotel_api.call_args.args[0]["check_out_date"], str(DEPARTURE + timedelta(days=4)))
        self.assertEqual(len(data["sections"][2]["days"]), 5)
        self.model.with_structured_output.assert_not_called()
        choice = data["sections"][0]["options"][0]["id"]
        response = self.client.post("/chat", json={"thread_id": self.thread, "turn_id": str(uuid4()),
                                                   "select_flight_id": choice}, headers=self.headers)
        self.assertEqual(len(response.json()["sections"][1]["days"]), 4)
        self.assertEqual(self.hotel_api.call_args.args[0]["check_in_date"], str(ARRIVAL))
        self.assertEqual(self.hotel_api.call_args.args[0]["check_out_date"], str(DEPARTURE + timedelta(days=4)))
        self.model.with_structured_output.assert_not_called()

    def test_no_groq_key_and_exclusive_inputs(self):
        with patch.dict("os.environ", {"GROQ_API_KEY": "", "OPENAI_API_KEY": ""}), TestClient(create_app(database=":memory:")) as client:
            payload = {"thread_id": self.thread, "turn_id": str(uuid4()),
                       "search": {"sections": ["activity"], "changes": {"destination": "Goa", "days": 2}}}
            result = client.post("/chat", json=payload, headers=self.headers)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()["sections"][0]["status"], "ok")
            payload["prompt"] = "hello"
            self.assertEqual(client.post("/chat", json=payload, headers=self.headers).status_code, 422)
            payload.pop("search")
            self.assertEqual(client.post("/chat", json=payload, headers=self.headers).status_code, 503)

    def test_ambiguous_budget_then_strict_limit_and_chat_resume(self):
        result = self.manual(["hotel"], destination="Goa", check_in_date=str(DEPARTURE),
                             nights=4, adults=2, budget=650, domestic_india=True)
        self.assertIn("per person", result["reply"])
        self.hotel_api.assert_not_called()
        self.updates["group"] = {"action": "search", "changes": {"budget_basis": "group", "budget_mode": "strict"}}
        result = self.post(prompt="group")
        self.assertEqual(result["budget_summary"]["ceiling_minor"], 65000)
        self.assertEqual(result["sections"][0]["status"], "empty")
        self.assertEqual(self.hotel_api.call_args.args[0]["check_out_date"], str(DEPARTURE + timedelta(days=4)))

    def test_room_totals_and_mandatory_amenities(self):
        self.hotel_api.return_value["properties"][0]["description"] = "No pool"
        result = self.manual(["hotel"], destination="Goa", nights=3, adults=2, rooms=2,
                             check_in_date=str(DEPARTURE), hotel_requirements=["pool"])
        self.assertFalse(result["sections"][0]["options"])
        self.hotel_api.return_value["properties"][0]["amenities"] = ["Outdoor pool"]
        result = self.manual(["hotel"])
        self.assertIsNone(result["sections"][0]["options"][0]["price"])
        self.assertIn("cannot quote", result["sections"][0]["message"])
        self.flight_api.assert_not_called()

    def test_automatic_airports_and_car_rate(self):
        def flights(params):
            origin, dest = params["departure_id"], params["arrival_id"]
            return {"best_flights": [flight_group(origin, dest, price=5000)]}
        self.flight_api.side_effect = flights
        with patch.dict("os.environ", {"ORS_API_KEY": ""}):
            result = self.manual(["flight"], origin="Mumbai", destination="Goa",
                                 departure_date=str(DEPARTURE), transfer_rate=20)
        section = result["sections"][0]
        self.assertEqual(self.flight_api.call_count, 3)
        self.assertIn("BOM to GOI", section["message"])
        self.assertIn("BOM to GOX", section["message"])
        self.assertIn("35 km/h", section["message"])
        journey = section["options"][0]["journey"]
        self.assertIn("Best overall", journey["labels"])
        self.assertEqual(journey["total"], 5000 + journey["transfer_cost"])
        self.assertGreater(journey["minutes"], 350)
        self.model.with_structured_output.assert_not_called()

    def test_surface_route_survives_empty_flights(self):
        self.flight_api.return_value = {}
        with patch.dict("os.environ", {"ORS_API_KEY": ""}):
            result = self.manual(["flight"], origin="Guwahati", destination="Shillong",
                                 departure_date=str(DEPARTURE))
        section = result["sections"][0]
        self.assertEqual(section["status"], "empty")
        self.assertIn("Direct road alternative", section["road_note"])
        self.assertIn("google.com/maps/dir", section["road_url"])
        self.assertEqual(self.flight_api.call_count, 1)
        self.assertEqual(self.flight_api.call_args.args[0]["departure_id"], "GAU")

    def test_partial_route_failure_preserves_results(self):
        self.flight_api.side_effect = [ProviderError("timeout", retryable=True),
                                       {"best_flights": [flight_group("BOM", "GOX")]}, {}]
        with patch.dict("os.environ", {"ORS_API_KEY": ""}):
            result = self.manual(["flight"], origin="Mumbai", destination="Goa", departure_date=str(DEPARTURE))
        self.assertIn("Unavailable", result["sections"][0]["message"])
        self.assertEqual(result["sections"][0]["status"], "ok")
        self.assertEqual(result["retryable_sections"], ["flight"])

    def test_required_cabin_and_form_airports(self):
        data = self.manual(["flight"], origin="Unindexed Town", destination="Goa", departure_date=str(DEPARTURE))
        self.assertEqual(data["sections"][0]["status"], "needs_input")
        self.flight_api.assert_not_called()
        data = self.manual(["flight"], departure_airport="BOM", arrival_airport="GOI", cabin="business")
        self.assertFalse(data["sections"][0]["options"])
        self.model.with_structured_output.assert_not_called()

    def test_itinerary_pace_and_invalid_ages(self):
        self.activity_api.return_value = {"top_sights": {"sights": [{"title": str(i)} for i in range(10)]}}
        for pace, count in (("relaxed", 2), ("balanced", 4), ("packed", 8)):
            result = self.manual(["activity"], destination="Goa", days=2, pace=pace)
            self.assertEqual(len(result["sections"][0]["options"]), count)
        result = self.manual(["activity"], child_ages=[18])
        self.assertEqual(result["sections"], [])

    def test_domestic_default_and_explicit_override(self):
        prompt = "Our budget is 50000 for Goa"
        self.updates[prompt] = {"action": "search", "sections": ["hotel"],
                                "changes": {"destination": "Goa", "currency": "USD",
                                            "budget": 50000, "budget_mode": "strict"}}
        result = self.post(prompt=prompt)
        self.assertEqual(result["trip"]["currency"], "INR")
        self.assertEqual(result["budget_summary"]["ceiling_minor"], 5500000)
        self.updates["Maximum 500 USD"] = {"action": "search", "changes": {
            "currency": "USD", "budget": 500, "budget_mode": "strict"}}
        updated = self.post(prompt="Maximum 500 USD")
        self.assertEqual(updated["budget_summary"], {"currency": "USD", "target_minor": 50000, "ceiling_minor": 50000})

    def test_hotel_comparison_and_reschedule_without_provider_search(self):
        self.hotel_api.return_value = {"properties": [
            {"name": name, "gps_coordinates": {"latitude": lat, "longitude": 75.82},
             "check_in_time": "12:00 PM", "check_out_time": "12:00 PM",
             "total_rate": {"extracted_after_taxes_fees": price}}
            for name, lat, price in [("Central", 26.9, 2100), ("Remote", 27.0, 2000)]
        ]}
        self.activity_api.return_value = {"local_results": [
            {"title": "Palace", "gps_coordinates": {"latitude": 26.91, "longitude": 75.82},
             "operating_hours": {DEPARTURE.strftime("%A").lower(): "10 AM–6 PM"}}
        ]}
        with patch.dict("os.environ", {"ORS_API_KEY": ""}):
            result = self.manual(["hotel", "activity"], destination="Jaipur", check_in_date=str(DEPARTURE),
                                 nights=2, currency="INR")
            hotels, activities = result["sections"]
            best, other = hotels["options"]
            self.assertEqual(best["title"], "Central")
            self.assertLess(best["effective_cost"], other["effective_cost"])
            self.assertEqual(activities["base_name"], "Central")
            self.assertEqual(activities["days"][0]["local_cost"], best["local_cost"])
            self.assertEqual(activities["days"][0]["visits"][0]["hours"], "10 AM–6 PM")
            payload = {"thread_id": self.thread, "turn_id": str(uuid4()), "select_hotel_id": other["id"]}
            revised = self.client.post("/chat", json=payload, headers=self.headers).json()
            self.assertEqual(revised["sections"][1]["base_name"], "Remote")
            self.assertGreater(revised["sections"][1]["days"][0]["travel_minutes"], activities["days"][0]["travel_minutes"])
            self.assertEqual(self.hotel_api.call_count, 1)
            self.assertEqual(self.activity_api.call_count, 1)
            self.model.with_structured_output.assert_not_called()
            self.assertEqual(self.client.post("/chat", json=payload, headers=self.headers).json(), revised)
            denied = self.client.post("/chat", json=payload, headers=self.new_session_headers()).json()
            self.assertFalse(denied["sections"])

    def test_closed_and_unknown_hours(self):
        weekday = DEPARTURE.strftime("%A").lower()
        self.activity_api.return_value = {"local_results": [
            {"title": "Closed museum", "operating_hours": {weekday: "Closed"}},
            {"title": "Too short", "operating_hours": {weekday: "9 AM–9:30 AM"}},
            {"title": "Open park", "operating_hours": {weekday: "9 AM–12 PM"}},
            {"title": "Unknown"},
        ]}
        result = self.manual(["activity"], destination="Jaipur", check_in_date=str(DEPARTURE), days=1)
        section = result["sections"][0]
        self.assertEqual([o["title"] for o in section["options"]], ["Open park", "Unknown"])
        visits = section["days"][0]["visits"]
        self.assertEqual(visits[0]["start"], "09:00")
        self.assertTrue(visits[1]["provisional"])
        self.assertIsNone(section["days"][0]["local_cost"])
        self.hotel_api.assert_not_called()

    def test_full_plan_selection_replay_and_budget_changes(self):
        self.flight_api.return_value = {"best_flights": [
            flight_group("BOM", "JAI", DEPARTURE, DEPARTURE, 3400)
        ]}
        self.flight_api.return_value["best_flights"][0]["flights"][0]["departure_airport"]["time"] = f"{DEPARTURE} 06:00"
        self.flight_api.return_value["best_flights"][0]["flights"][0]["arrival_airport"]["time"] = f"{DEPARTURE} 08:00"
        self.hotel_api.return_value["properties"][0]["gps_coordinates"] = {"latitude": 26.9, "longitude": 75.82}
        self.activity_api.return_value["top_sights"]["sights"][0]["gps_coordinates"] = {"latitude": 26.91, "longitude": 75.82}
        sections = ["flight", "hotel", "activity"]
        with patch.dict("os.environ", {"ORS_API_KEY": ""}):
            result = self.manual(sections, origin="Mumbai", destination="Jaipur", departure_date=str(DEPARTURE),
                                 departure_airport="BOM", arrival_airport="JAI", currency="INR", days=4,
                                 budget=25000, budget_basis="group", budget_mode="strict")
            plan = result["comparison"]["plans"][0]
            self.assertEqual(plan["quoted_minor"], 410000)
            self.assertTrue(plan["coordinates"])
            self.assertEqual(self.client.post("/itinerary.pdf", json=plan).status_code, 401)
            exported = self.client.post("/itinerary.pdf", json=plan, headers=self.headers)
            self.assertEqual(exported.headers["content-type"], "application/pdf")
            self.assertTrue(exported.content.startswith(b"%PDF-"))
            self.assertFalse(plan["unknowns"])
            payload = {"thread_id": self.thread, "turn_id": str(uuid4()), "select_plan_id": plan["id"]}
            selected = self.client.post("/chat", json=payload, headers=self.headers).json()
            self.assertEqual(selected["comparison"]["locked"], ["Flight", "Hotel"])
            self.assertEqual(selected["comparison"]["plans"], [plan])
            self.assertEqual(self.client.post("/chat", json=payload, headers=self.headers).json(), selected)
            denied = self.client.post("/chat", json=payload, headers=self.new_session_headers()).json()
            self.assertIsNone(denied["comparison"])
            self.assertEqual([self.flight_api.call_count, self.hotel_api.call_count, self.activity_api.call_count], [1, 1, 1])
            revised = self.manual(sections, food_per_day=5000)
            self.assertEqual(revised["comparison"]["locked"], ["Flight", "Hotel"])
            self.assertFalse(revised["comparison"]["plans"])
            self.assertIn("above the limit", revised["comparison"]["message"])
            released = self.client.post("/chat", json={"thread_id": self.thread, "turn_id": str(uuid4()),
                "search": {"sections": sections, "reset_choices": True, "changes": {"food_per_day": 200}}},
                headers=self.headers).json()
            self.assertFalse(released["comparison"]["locked"])
            self.assertTrue(released["comparison"]["plans"])

    def test_comparison_requires_all_services(self):
        result = self.manual(["activity"], destination="Goa", days=2)
        self.assertIsNone(result["comparison"])
        self.flight_api.assert_not_called()
        self.hotel_api.assert_not_called()

    def test_typo_followup_uses_saved_route_without_model(self):
        self.updates["Fly"] = {"action": "search", "sections": ["flight"],
                               "changes": {"origin": "BOM", "destination": "DXB"}}
        self.post(prompt="Fly")
        result = self.post(prompt="aftr 10 days")
        expected = date.fromisoformat(self.contexts[0]["today"]) + timedelta(days=10)
        self.assertEqual(result["trip"]["departure_date"], str(expected))
        self.assertEqual(self.flight_api.call_args.args[0]["outbound_date"], str(expected))
        self.assertEqual(len(self.contexts), 1)

    def test_no_key_date_followup_to_form(self):
        with patch.dict("os.environ", {"GROQ_API_KEY": "", "OPENAI_API_KEY": ""}), TestClient(create_app(database=":memory:")) as client:
            payload = {"thread_id": self.thread, "turn_id": str(uuid4()),
                       "search": {"sections": ["hotel"], "changes": {"destination": "Goa", "nights": 3}}}
            client.post("/chat", json=payload, headers=self.headers)
            payload.pop("search")
            payload.update(turn_id=str(uuid4()), prompt="aftr 10 dys")
            result = client.post("/chat", json=payload, headers=self.headers)
            self.assertEqual(result.status_code, 200, result.text)
            hotel = self.hotel_api.call_args.args[0]
            self.assertEqual(date.fromisoformat(hotel["check_out_date"]) - date.fromisoformat(hotel["check_in_date"]), timedelta(days=3))

    def test_cached_reply_survives_model_becoming_unavailable(self):
        self.updates["Hello"] = {"action": "chat", "reply": "Hello traveler"}
        turn = str(uuid4())
        reply = self.post(prompt="Hello", turn_id=turn)
        with patch.object(self.client.app.state, "chat_enabled", False):
            self.assertEqual(self.post(prompt="Hello", turn_id=turn), reply)
        self.assertEqual(len(self.contexts), 1)

    def test_ambiguous_date_waits_for_clarification(self):
        self.updates["Either date"] = {"action": "search", "sections": ["flight"],
            "changes": {"origin": "BOM", "destination": "DXB", "departure_date": str(DEPARTURE)},
            "date_question": "Which day would you prefer?"}
        result = self.post(prompt="Either date")
        self.assertEqual(result["reply"], "Which day would you prefer?")
        self.assertIsNone(result["trip"]["departure_date"])
        self.flight_api.assert_not_called()
        self.assertEqual(self.post(prompt="aftr ten dys")["trip"]["destination"], "DXB")
        self.flight_api.assert_called_once()

    def test_relative_date_rollover(self):
        from agents.followups import apply_dates
        for today, expected in (("2026-12-19", "2026-12-29"), ("2026-12-28", "2027-01-07")):
            turn = TurnUpdate(action="search", sections=["flight"])
            apply_dates(turn, {"today": today}, "after 10 days. give me the most affordable flights")
            self.assertEqual(turn.changes.departure_date, expected)
            self.assertTrue(turn.changes.lowest_fare)

    def test_offset_gateway_and_alternatives_without_duplicate_searches(self):
        self.updates["Find flights"] = {"action": "search", "sections": ["flight"],
                                        "changes": {"origin": "Delhi", "destination": "Meghalaya"}}
        self.post(prompt="Find flights")
        prompt = "after 10 days. give me the most affordable flights"
        self.updates[prompt] = {"action": "search", "changes": {"departure_date": "2099-01-29", "days": 10}}
        def quotes(params):
            if params["arrival_id"] != "GAU":
                return {}
            start = date.fromisoformat(params["outbound_date"])
            return {"best_flights": [flight_group("DEL", "GAU", start, start + timedelta(days=1), p, str(p))
                                     for p in (600,500,400,300)]}
        self.flight_api.side_effect = quotes
        with patch.dict("os.environ", {"ORS_API_KEY": ""}):
            result = self.post(prompt=prompt)
        expected = date.fromisoformat(self.contexts[-1]["today"]) + timedelta(days=10)
        self.assertEqual(result["trip"]["departure_date"], str(expected))
        self.assertIsNone(result["trip"]["days"])
        pairs = {(c.args[0]["departure_id"],c.args[0]["arrival_id"]) for c in self.flight_api.call_args_list}
        self.assertTrue({("DEL","SHL"), ("DEL","GAU")} <= pairs)
        self.assertEqual([o["price"] for o in result["sections"][0]["options"]], [300,400,500])
        more = self.post(prompt="any other options")
        self.assertEqual([o["price"] for o in more["sections"][0]["options"]], [600])
        self.assertIn("No additional flights", self.post(prompt="any other options")["reply"])
        self.assertEqual(len(self.contexts), 2)
        self.assertEqual(self.flight_api.call_count, 3)

    def test_single_result_followup(self):
        self.manual(["flight"], origin="BOM", destination="DXB", departure_date=str(DEPARTURE))
        self.assertIn("Only one matching itinerary", self.post(prompt="only one flights")["reply"])
        self.assertFalse(self.post(prompt="any other options")["sections"])
        self.flight_api.assert_called_once()

    def test_old_checkpoint_keeps_original_dates(self):
        from agents.router import coordinate
        state = {"trip": {"origin": "BOM", "destination": "DXB", "days": 4,
                          "trip_type": "round_trip", "departure_date": str(DEPARTURE), "currency": "USD"},
                 "today": str(date.today()), "form_search": {"sections": ["flight", "hotel"], "changes": {}, "clear": []}}
        result = coordinate(state, None)
        self.assertEqual(result["work"]["return_on"], str(DEPARTURE + timedelta(days=4)))
        self.assertEqual(result["work"]["check_out"], result["work"]["return_on"])
        self.assertEqual(result["trip"]["currency"], "USD")
        self.assertEqual(Trip(days=5, departure_date=DEPARTURE).return_on(), DEPARTURE + timedelta(days=4))


class TestProviders(unittest.TestCase):
    def test_higher_fare_wins_after_transfers_and_return_buffers(self):
        from agents.routes import Drive, enrich, rank_journeys
        from providers.serp_flight import normalize
        trip = Trip(currency="INR", transfer_rate=20, trip_type="round_trip")
        cheap = normalize(flight_group(price=5000), "INR", "")
        faster = normalize(flight_group(price=6000, number="XY 110"), "INR", "")
        for option, km in ((cheap, 40), (faster, 10)):
            option.return_minutes = 210
            enrich(option, trip, "BOM", "GOI", [Drive(km, km, False)] * 4)
        result = rank_journeys([cheap, faster], trip)
        self.assertIs(result[0], faster)
        self.assertEqual(faster.journey.total, 6800)
        self.assertEqual(faster.journey.minutes, 750)
        self.assertIn("Lowest journey cost", faster.journey.labels)

    def test_routing_matrix_and_fallback(self):
        from agents.routes import road_matrix
        points = {"a": [10, 12], "b": [11, 13]}
        with patch.dict("os.environ", {"ORS_API_KEY": "test"}), patch("agents.routes.request_json") as lookup:
            lookup.return_value = {"distances": [[0, 5000], [6000, 0]], "durations": [[0, 610], [720, 0]]}
            result = road_matrix(points)
            self.assertEqual(result["a", "b"].minutes, 11)
            self.assertEqual(result["b", "a"].km, 6)
            self.assertFalse(result["a", "b"].modeled)
            lookup.side_effect = ProviderError("matrix", retryable=True)
            self.assertTrue(road_matrix(points)["a", "b"].modeled)

    def test_fare_cache_and_attempt_limit(self):
        from providers.provider import searches_left, oldest_fare, _flight_cache
        params = {"engine": "google_flights", "departure_id": "AAA", "arrival_id": "BBB"}
        response = Mock(ok=True, status_code=200, headers={})
        response.json.return_value = {"best_flights": [flight_group()]}
        with patch.dict("os.environ", {"SERP_API_KEY": "test"}), patch.dict(_flight_cache, {}, clear=True), patch(
            "providers.provider.requests.request", return_value=response
        ) as request:
            token = searches_left.set(1)
            try:
                self.assertEqual(serp_search(params), serp_search(params))
                self.assertIsNotNone(oldest_fare.get())
                with self.assertRaises(ProviderError):
                    serp_search({**params, "arrival_id": "CCC"})
                self.assertEqual(request.call_count, 1)
            finally:
                searches_left.reset(token)

    def test_airport_codes_need_evidence_from_the_correct_side(self):
        def search(query, _):
            if query.startswith("Marina City"):
                return [{"title": "Marina City (AAA)", "snippet": "Marina City airport IATA code AAA."}]
            return [{"title": "Highland Airport (BBB)", "snippet": "BBB serves Highland Province."}]

        model = Mock()
        invoke = model.with_structured_output.return_value.invoke
        invoke.side_effect = [
            Airports(origin="AAA", destination="BBB"),
            Airports(origin="AAA", destination="AAA"),
        ]
        with patch("agents.flight_agent._tavily_search", side_effect=search) as lookup:
            trip = Trip(origin="Marina City", destination="Highland Province")
            self.assertEqual(resolve_airports(trip, model), Airports(origin="AAA", destination="BBB"))
            self.assertEqual(resolve_airports(trip, model), Airports(origin="AAA", destination=None))
        self.assertEqual(lookup.call_count, 4)
        evidence = json.loads(invoke.call_args.args[0][-1].content)["evidence_by_side"]
        self.assertIn("AAA", evidence["origin"][0]["title"])
        self.assertIn("BBB", evidence["destination"][0]["title"])

    def test_round_trip_fetches_actual_return_and_passes_search_filters(self):
        outgoing = {**flight_group(), "departure_token": "outbound"}
        returning = flight_group("DXB", "BOM", RETURN, RETURN, 600, "XY 102")
        for group in (outgoing, returning):
            group["flights"][0]["travel_class"] = "Business"
        trip = Trip(departure_date=DEPARTURE, adults=3, trip_type="round_trip", cabin="business", nonstop=True)
        with patch("providers.serp_flight.serp_search", side_effect=[
            {"best_flights": [outgoing]}, {"best_flights": [returning]},
        ]) as search:
            flights, _, _ = serp_flight("BOM", "DXB", trip, RETURN)
        first, second = (call.args[0] for call in search.call_args_list)
        self.assertEqual((first["type"], first["adults"], first["travel_class"], first["stops"]), (1, 3, 3, 1))
        self.assertEqual(first["return_date"], str(RETURN))
        self.assertEqual(second["departure_token"], "outbound")
        self.assertEqual(flights[0].return_departure.date(), RETURN)
        self.assertEqual(flights[0].price, 600)

    def test_round_trip_rejects_wrong_airport_date_and_impossible_return(self):
        outbound = {**flight_group(), "departure_token": "out"}
        for day, inbound in (
            (RETURN, flight_group("DXB", "DEL", RETURN, RETURN)),
            (RETURN, flight_group("DXB", "BOM", ARRIVAL, ARRIVAL)),
            (ARRIVAL, flight_group("DXB", "BOM", ARRIVAL, ARRIVAL)),
        ):
            if day == ARRIVAL:
                inbound["flights"][0]["departure_airport"]["time"] = f"{day} 01:00"
            with self.subTest(day=day, inbound=inbound), patch("providers.serp_flight.serp_search", side_effect=[
                {"best_flights": [outbound]}, {"best_flights": [inbound]},
            ]):
                options, _, _ = serp_flight("BOM", "DXB", Trip(departure_date=DEPARTURE), day)
                self.assertEqual(options, [])

    def test_no_sights_or_malformed_flights_return_empty(self):
        with patch("providers.serp_activity.serp_search", return_value={}), patch(
            "providers.serp_flight.serp_search", return_value={"best_flights": [{"flights": []}]},
        ):
            self.assertEqual(serp_activity(Trip(destination="Dubai")), [])
            options, _, _ = serp_flight("BOM", "DXB", Trip(departure_date=DEPARTURE), None)
            self.assertEqual(options, [])

    def test_serpapi_no_results_preserves_link_metadata(self):
        metadata = {"google_flights_url": "https://www.google.com/travel/flights?tfs=synthetic-route"}
        with patch.dict("os.environ", {"SERP_API_KEY": "test"}), patch(
            "providers.provider.request_json", return_value={
                "search_metadata": metadata, "error": "Google Flights hasn't returned any results for this query.",
            },
        ):
            self.assertEqual(serp_search({"engine": "google_flights"}), {"search_metadata": metadata})

    def test_tavily_preserves_source_url(self):
        with patch.dict("os.environ", {"TAVILY_API_KEY": "test"}), patch(
            "providers.tavily.request_json", return_value={"results": [
                {"title": "Airport", "content": "Airport code", "url": "https://example.com/airport"},
            ]},
        ):
            results = _tavily_search("airport", 4)
        self.assertEqual(results[0]["url"], "https://example.com/airport")

    def test_maps_and_hotel_read_timeout(self):
        response = Mock(ok=True, status_code=200, headers={})
        response.json.return_value = {}
        with patch("providers.provider.requests.request", return_value=response) as request:
            for engine in ("google_maps", "google_hotels"):
                request_json("SerpApi", "GET", "https://example.com", params={"engine": engine})
                self.assertEqual(request.call_args.kwargs["timeout"], (3, 20))

    def test_retries_timeout_once_and_respects_retry_after(self):
        response = Mock(ok=True, status_code=200, headers={})
        response.json.return_value = {"ok": True}
        with patch("providers.provider.requests.request", side_effect=[requests.Timeout, response]) as request, patch(
            "providers.provider.time.sleep",
        ):
            self.assertEqual(request_json("test", "GET", "https://example.com"), {"ok": True})
            self.assertEqual(request.call_count, 2)
            self.assertEqual(request.call_args.kwargs["timeout"], (3, 8))
        rate_limited = Mock(ok=False, status_code=429, headers={"Retry-After": "30"})
        with patch("providers.provider.requests.request", return_value=rate_limited) as request:
            with self.assertRaises(ProviderError) as exc:
                request_json("test", "GET", "https://example.com")
            self.assertTrue(exc.exception.retryable)
            self.assertEqual(request.call_count, 1)


if __name__ == "__main__":
    unittest.main()
