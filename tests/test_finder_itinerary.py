"""The itinerary finder: its checks, searches, timetable and web routes. No network."""
import json
import os
import secrets
import unittest
from datetime import date
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from evaluation import finder_fixtures, travel_fixtures
from evaluation.plan_fixtures import Script
from finders.itinerary import ItineraryForm, day_hours, find_itinerary, itinerary_errors, plan_days
from main import create_app
from providers.provider import ProviderError, searches_left
from schemas.planner import ActivityOption
from trip_agent.search import Cache

TODAY = date(2026, 12, 25)
MONDAY = "2027-01-11"
PLACE = {"label": "Testpur, Practice State", "lat": 20.0, "lon": 84.0, "country": "in"}


def form(**changes):
    return {"place": PLACE, "first_day": "2027-01-12", "last_day": "2027-01-14", **changes}


def sight(name, hours=None, located=True, monday=None):
    week = {day: monday if monday and day == "monday" else hours for day in finder_fixtures.WEEKDAYS}
    return ActivityOption(id=name, title=name, currency="INR", source_url="https://example.com/" + name,
                          operating_hours={day: value for day, value in week.items() if value},
                          coordinates=(20.01, 84.01) if located else None)


class Offline(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "PYTHON_DOTENV_DISABLED": "1", "RENDER": "", "RENDER_EXTERNAL_URL": "", "VOYAGER_PROVIDER": "openai",
            "OPENAI_BASE_URL": "", "VOYAGER_ENGINE": "legacy", "LANGCHAIN_TRACING_V2": "false", "ORS_API_KEY": "",
            "LANGSMITH_TRACING": "false", "VOYAGER_OWNER_CODE": secrets.token_urlsafe(32)}))
        self.enterContext(travel_fixtures.simulated_travel())
        self.calls = self.enterContext(finder_fixtures.simulated_finder())


class Checks(unittest.TestCase):
    def errors(self, **changes):
        return list(itinerary_errors(ItineraryForm(**form(**changes)), TODAY))

    def test_each_field(self):
        self.assertEqual(self.errors(), [])
        self.assertEqual(self.errors(last_day="2027-01-12"), [])  # one day
        self.assertEqual(self.errors(last_day="2027-01-21"), [])  # ten days
        self.assertEqual(self.errors(last_day="2027-01-22"), ["last_day"])
        self.assertEqual(self.errors(last_day="2027-01-11"), ["last_day"])
        self.assertEqual(self.errors(first_day="2026-12-24", last_day="2026-12-25"), ["first_day"])

    def test_types(self):
        for wrong in ({"pace": "fast"}, {"interests": ["a", "b", "c"]}, {"interests": ["x" * 61]}, {"budget": 1}):
            with self.assertRaises(ValueError, msg=wrong):
                ItineraryForm(**form(**wrong))


class Timetable(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"ORS_API_KEY": ""}))

    def plan(self, places, **changes):
        changes = {"first_day": MONDAY, "last_day": MONDAY, "pace": "packed", **changes}
        return plan_days(ItineraryForm(**form(**changes)), places)

    def test_hours_are_rewritten(self):
        self.assertEqual(day_hours("6 AM–12 PM, 3–9 PM"), "06:00–12:00, 15:00–21:00")
        self.assertEqual(day_hours("5 PM–1 AM"), "17:00–00:00")
        self.assertEqual(day_hours("Open 24 hours"), "Open 24 hours")
        self.assertEqual(day_hours("Closed"), "Closed")
        self.assertIsNone(day_hours("Sunrise to sunset"))
        self.assertIsNone(day_hours(None))

    def test_closed_day_is_left_out(self):
        days, left_out, _ = self.plan([sight("fort", "9 AM–5 PM", monday="Closed")])
        self.assertEqual((days[0].visits, left_out), ([], ["fort"]))

    def test_split_hours_and_the_providers_own_words(self):
        stop = self.plan([sight("temple", "6–9 AM, 3–9 PM")])[0][0].visits[0]
        self.assertEqual((stop.start, stop.hours, stop.hours_unknown), ("15:00", "6–9 AM, 3–9 PM", False))
        self.assertTrue(stop.estimated)

    def test_past_midnight(self):
        stop = self.plan([sight("market", "5 PM–1 AM")])[0][0].visits[0]
        self.assertEqual((stop.start, stop.end), ("17:00", "18:30"))

    def test_unknown_hours_are_marked(self):
        for hours in (None, "Sunrise to sunset"):
            stop = self.plan([sight("hill", hours)])[0][0].visits[0]
            self.assertEqual((stop.hours, stop.hours_unknown), (hours, True))

    def test_too_few_places_and_no_location(self):
        days, left_out, unlocated = self.plan([sight("a", "9 AM–5 PM"), sight("b", located=False)],
                                              last_day="2027-01-12")
        self.assertEqual([len(day.visits) for day in days], [1, 0])
        self.assertEqual((left_out, unlocated), ([], ["b"]))
        self.assertEqual([len(day.visits) for day in self.plan([], last_day="2027-01-12")[0]], [0, 0])


class Search(Offline):
    def find(self, cache=None, **changes):
        events = []
        return find_itinerary(ItineraryForm(**form(**changes)), cache or Cache(), events.append), events

    def test_search_counts_and_cache(self):
        cache = Cache()
        result, events = self.find(cache, interests=["old temples", "lakes"])
        self.assertEqual((result.requests, len(self.calls), result.status), (3, 3, "plan"))
        self.assertEqual(self.calls[1]["q"], "old temples in Testpur, Practice State, India")
        names = [stop.title for day in result.days for stop in day.visits] + result.left_out
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(result.no_location, ["Practice Lost Shrine"])
        self.assertEqual([(e["kind"], e["status"]) for e in events],
                         [("activity", "running"), ("activity", "done"), ("schedule", "running"), ("schedule", "done")])
        again, _ = self.find(cache, interests=["lakes"], pace="relaxed")
        self.assertEqual((again.requests, len(self.calls)), (0, 3))

    def test_a_failed_interest_keeps_the_rest(self):
        def broken(params):
            searches_left.set(searches_left.get() - 1)
            raise ProviderError("secret words", retryable=True)

        with patch("providers.serp_maps.serp_search", broken):
            result, _ = self.find(interests=["lakes"])
        self.assertEqual((result.status, result.requests), ("plan", 2))
        self.assertIn("could not search for “lakes”", " ".join(result.notes))


class Web(Offline):
    def test_page_stream_and_bad_fields(self):
        client = TestClient(create_app(model=Script(), database=":memory:", accounts=False),
                            base_url="https://testserver")
        client.headers["x-voyager"] = "1"
        with client as c:
            self.assertIn("<h1>Itinerary</h1>", c.get("/itinerary").text)
            payload = {"run_id": str(uuid4()), "form": form()}
            self.assertEqual(c.post("/itinerary/stream", json=payload).status_code, 401)
            who = {"Authorization": "Bearer " + secrets.token_urlsafe(32)}
            frames = [json.loads(line) for line in
                      c.post("/itinerary/stream", json=payload, headers=who).text.splitlines() if line]
            self.assertEqual(frames[-1]["response"]["status"], "plan", frames[-1])
            bad = c.post("/itinerary/stream", json={"run_id": str(uuid4()), "form": form(last_day="2027-01-11")},
                         headers=who)
            self.assertEqual(bad.json()["detail"][0]["loc"], ["body", "form", "last_day"])
            with patch("providers.serp_activity.serp_search", side_effect=ProviderError("secret", retryable=True)):
                payload = {"run_id": str(uuid4()), "form": form(place={**PLACE, "label": "Testpur Other"})}
                last = json.loads(c.post("/itinerary/stream", json=payload, headers=who).text.splitlines()[-1])
            self.assertEqual((last["type"], last["code"]), ("error", 503))


if __name__ == "__main__":
    unittest.main()
