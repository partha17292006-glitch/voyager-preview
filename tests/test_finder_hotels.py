"""The hotel search: its checks, what it does with prices, and its web routes. No network."""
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
from finders.hotels import HotelForm, find_hotels, hotel_errors
from main import create_app
from providers.provider import ProviderError
from trip_agent.search import Cache

TODAY = date(2026, 12, 25)
PLACE = {"label": "Testpur, Practice State", "lat": 20.0, "lon": 84.0, "country": "in"}


def form(**changes):
    return {"place": PLACE, "check_in": "2027-01-08", "check_out": "2027-01-10", **changes}


class Offline(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "PYTHON_DOTENV_DISABLED": "1", "RENDER": "", "RENDER_EXTERNAL_URL": "", "VOYAGER_PROVIDER": "openai",
            "OPENAI_BASE_URL": "", "VOYAGER_ENGINE": "legacy", "LANGCHAIN_TRACING_V2": "false",
            "LANGSMITH_TRACING": "false", "VOYAGER_OWNER_CODE": secrets.token_urlsafe(32)}))
        self.enterContext(travel_fixtures.simulated_travel())
        self.calls = self.enterContext(finder_fixtures.simulated_finder())


class Checks(unittest.TestCase):
    def errors(self, **changes):
        return list(hotel_errors(HotelForm(**form(**changes)), TODAY))

    def test_each_field(self):
        self.assertEqual(self.errors(), [])
        self.assertEqual(self.errors(check_in="2026-12-24", check_out="2026-12-26"), ["check_in"])
        self.assertEqual(self.errors(check_in="2028-01-08", check_out="2028-01-09"), ["check_in"])
        self.assertEqual(self.errors(check_out="2027-01-08"), ["check_out"])
        self.assertEqual(self.errors(check_out="2027-02-06"), [])  # 29 nights
        self.assertEqual(self.errors(check_out="2027-02-07"), ["check_out"])
        self.assertEqual(self.errors(adults=5, child_ages=[4] * 5), ["child_ages"])

    def test_types(self):
        for wrong in ({"adults": 0}, {"child_ages": [1]}, {"child_ages": [18]}, {"budget": 0},
                      {"facilities": ["moat"]}, {"rooms": 2}):
            with self.assertRaises(ValueError, msg=wrong):
                HotelForm(**form(**wrong))


class Search(Offline):
    def find(self, cache=None, **changes):
        events = []
        return find_hotels(HotelForm(**form(**changes)), cache or Cache(), events.append), events

    def test_unknown_price_is_never_within_budget(self):
        result, events = self.find(budget=4200)
        self.assertEqual([h.title for h in result.options], ["Practice Station Lodge", "Practice Garden Hotel"])
        self.assertEqual([h.title for h in result.unpriced], ["Practice Quiet Homestay"])
        self.assertIn("1 hotel left out: the price is more than your budget.", result.notes)
        self.assertEqual([(e["kind"], e["status"]) for e in events],
                         [("hotel", "running"), ("hotel", "done"), ("compare", "running"), ("compare", "done")])

    def test_nothing_matches(self):
        result, _ = self.find(facilities=["pets"])
        self.assertEqual((result.status, result.options, result.unpriced), ("nothing", [], []))
        self.assertIn("4 hotels left out: not all your must-haves are listed.", result.notes)

    def test_repeat_uses_the_cache_after_changing_budget_or_must_haves(self):
        cache = Cache()
        self.assertEqual(self.find(cache)[0].requests, 1)
        again, _ = self.find(cache, budget=9000, facilities=["pool"])
        self.assertEqual((again.requests, len(self.calls)), (0, 1))
        self.assertEqual([h.title for h in again.options], ["Practice Palm Resort"])

    def test_query(self):
        self.find(hotel_type="resort", order="price", adults=2, child_ages=[5])
        sent = self.calls[-1]
        self.assertEqual(sent["q"], "resorts in Testpur, Practice State, India")
        self.assertEqual((sent["sort_by"], sent["adults"], sent["children_ages"]), (3, 2, "5"))


class Web(Offline):
    def running(self, accounts=False):
        client = TestClient(create_app(model=Script(), database=":memory:", accounts=accounts),
                            base_url="https://testserver")
        client.headers["x-voyager"] = "1"
        self.enterContext(client)
        return client

    def person(self):
        return {"Authorization": "Bearer " + secrets.token_urlsafe(32)}

    def send(self, c, **changes):
        response = c.post("/hotels/stream", json={"run_id": str(uuid4()), "form": form(**changes)},
                          headers=self.person())
        self.assertEqual(response.status_code, 200, response.text[:300])
        return [json.loads(line) for line in response.text.splitlines() if line]

    def test_page_and_identity(self):
        c = self.running()
        self.assertIn("<h1>Hotels</h1>", c.get("/hotels").text)
        for response in (c.post("/hotels/check", json=form()),
                         c.post("/hotels/stream", json={"run_id": str(uuid4()), "form": form()})):
            self.assertEqual(response.status_code, 401)

    def test_stream_and_bad_fields(self):
        c = self.running()
        frames = self.send(c)
        self.assertEqual(frames[-1]["type"], "result", frames[-1])
        self.assertEqual(frames[-1]["response"]["status"], "options")
        bad = c.post("/hotels/stream", json={"run_id": str(uuid4()), "form": form(check_out="2027-01-08")},
                     headers=self.person())
        self.assertEqual(bad.status_code, 422)
        self.assertEqual(bad.json()["detail"][0]["loc"], ["body", "form", "check_out"])
        self.assertEqual(c.post("/hotels/check", json=form(), headers=self.person()).json(), {"errors": {}})

    def test_provider_failure(self):
        c = self.running()
        with patch("providers.serp_hotel.serp_search", side_effect=ProviderError("secret words", retryable=True)):
            last = self.send(c)[-1]
        self.assertEqual((last["type"], last["code"]), ("error", 503))
        self.assertNotIn("secret", json.dumps(last))

    def test_account_limits(self):
        c = self.running(accounts=True)
        signed = c.post("/account/access/signup", json={
            "username": "alice", "email": "alice@example.com", "password": secrets.token_urlsafe(18), "code": os.environ["VOYAGER_OWNER_CODE"]})
        self.assertEqual(signed.status_code, 200, signed.text)
        account = c.get("/hotels").text.split('data-account="')[1].split('"')[0]
        payload = {"run_id": str(uuid4()), "form": form()}
        self.assertEqual(c.post("/hotels/stream", json=payload).status_code, 403)
        who = {"X-Voyager-Account": account}
        with patch.dict(os.environ, {"VOYAGER_USER_TURNS_DAILY": "1"}):
            self.assertIn('"type": "result"', c.post("/hotels/stream", json=payload, headers=who).text)
            self.assertIn('"code": 429', c.post("/hotels/stream", json=payload, headers=who).text)
        for _ in range(12):
            limited = c.post("/hotels/stream", json=payload, headers=who)
        self.assertEqual(limited.status_code, 429)


if __name__ == "__main__":
    unittest.main()
