"""The travel routes: the same access rules as Plan My Trip, and nothing about a place is kept or logged."""
import json
import os
import re
import secrets
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from evaluation import travel_fixtures as fixtures
from evaluation.plan_fixtures import Script
from main import create_app
from providers.provider import ProviderError


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 12, 25, 9, tzinfo=tz)


def place(name="Testpur", label=None, lat=None, lon=None):
    point = fixtures.POINTS[name]
    return {"label": label or name, "lat": lat or point[0], "lon": lon or point[1], "country": "in"}


def form(**changes):
    return {"start": place(fixtures.START), "end": place(), "date": "2027-01-08", **changes}


def body(**changes):
    return {"run_id": str(uuid4()), "form": form(**changes)}


class Routes:
    accounts = False

    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "PYTHON_DOTENV_DISABLED": "1", "RENDER": "", "RENDER_EXTERNAL_URL": "", "VOYAGER_PROVIDER": "openai",
            "OPENAI_BASE_URL": "", "VOYAGER_ENGINE": "legacy", "LANGCHAIN_TRACING_V2": "false",
            "LANGSMITH_TRACING": "false", "VOYAGER_OWNER_CODE": secrets.token_urlsafe(32)}))
        self.enterContext(fixtures.simulated_travel())
        self.enterContext(patch("travel.api.datetime", Clock))
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.password = secrets.token_urlsafe(18)
        self.people = {}

    @contextmanager
    def running(self):
        app = create_app(model=Script(), database=str(self.folder / "travel.db"), accounts=self.accounts)
        with TestClient(app, base_url="https://testserver") as c:
            c.headers["x-voyager"] = "1"
            yield c

    def send(self, c, who, payload):
        response = c.post("/travel/stream", json=payload, headers=who)
        self.assertEqual(response.status_code, 200, response.text[:300])
        self.assertTrue(response.headers["content-type"].startswith("application/x-ndjson"))
        return [json.loads(line) for line in response.text.splitlines() if line]

    def test_every_route_needs_an_identity(self):
        with self.running() as c:
            self.person(c, "alice")
            c.cookies.clear()
            for who in ({}, {"Authorization": "Bearer short"}):
                for response in (c.post("/travel/places", json={"text": "Testpur"}, headers=who),
                                 c.post("/travel/check", json=form(), headers=who),
                                 c.post("/travel/stream", json=body(), headers=who)):
                    self.assertEqual(response.status_code, 401, response.text)

    def test_places(self):
        with self.running() as c:
            who = self.person(c, "alice")

            def ask(text):
                return c.post("/travel/places", json={"text": text}, headers=who)
            found = ask("Rampura").json()
            self.assertEqual(len(found), 3)
            self.assertEqual(found[0], {"label": "Rampura, North District, Practice State",
                                        "lat": 21.0, "lon": 75.5, "country": "in"})
            self.assertEqual(ask("zz").json(), [])
            for text in ("a", " a ", "x" * 201):
                self.assertEqual(ask(text).status_code, 422, text)
            with patch("travel.places.geocode", side_effect=ProviderError("Geoapify", retryable=True)):
                down = ask("221 Hidden Lane")
            self.assertEqual(down.status_code, 503)
            self.assertNotIn("Hidden", down.text)

    def test_stream_then_the_cache(self):
        with self.running() as c:
            who, payload = self.person(c, "alice"), body()
            frames = self.send(c, who, payload)
            self.assertEqual((frames[0]["type"], frames[-1]["type"]), ("start", "result"), frames[-1])
            self.assertEqual({f["turn_id"] for f in frames}, {payload["run_id"]})
            self.assertEqual([f["seq"] for f in frames], list(range(1, len(frames) + 1)))
            self.assertIn("Checking trains from Sample City Junction to Testpur", [f.get("title") for f in frames])
            top = [f for f in frames if f["type"] == "step" and not f["parent"]]
            self.assertLessEqual({f["kind"] for f in top}, {"road", "paths", "train", "flight", "compare", "provider"})
            self.assertLessEqual({"road", "paths", "train", "flight", "compare"}, {f["kind"] for f in top})
            asked = {f["node"]: f["data"] for f in top if f["kind"] in ("train", "flight") and f["status"] == "running"}
            checked = [f for f in top if f["node"] in asked and f["status"] == "done"]
            self.assertEqual(len(checked), len(asked))
            for f in checked:
                self.assertEqual((set(asked[f["node"]]), set(f["data"])), ({"start", "end", "day"}, {"found"}), f)
            self.assertIn(("Sample City Junction", "Testpur"), [(d["start"], d["end"]) for d in asked.values()])
            first = frames[-1]["response"]
            self.assertEqual(first["status"], "options")
            second = self.send(c, who, body())[-1]["response"]
            self.assertEqual((second["requests"]["trains"], second["requests"]["flights"]), (0, 0))
            self.assertEqual(len(second["options"]), len(first["options"]))

    def test_bad_form_fields(self):
        with self.running() as c:
            who = self.person(c, "alice")
            for changes, field in (({"date": "2026-12-24"}, "date"), ({"end": place(fixtures.START)}, "end"),
                                   ({"adults": 9, "child_ages": [5]}, "child_ages")):
                checked = c.post("/travel/check", json=form(**changes), headers=who).json()
                self.assertEqual(list(checked["errors"]), [field])
                refused = c.post("/travel/stream", json=body(**changes), headers=who)
                self.assertEqual(refused.status_code, 422)
                self.assertEqual([e["loc"][-1] for e in refused.json()["detail"]], [field])
                self.forget_usage(c)
            self.assertEqual(c.post("/travel/check", json=form(), headers=who).json(), {"errors": {}})
            for wrong in ({"adults": 0}, {"end": place(lat=50.0)}, {"extra": 1}):
                self.assertEqual(c.post("/travel/stream", json=body(**wrong), headers=who).status_code, 422, wrong)

    def forget_usage(self, c):
        pass

    def test_no_address_or_coordinates_in_the_database_or_logs(self):
        secret = place(label="221 Hidden Lane, Testpur", lat=20.0123456, lon=84.0123456)
        with self.assertLogs(level="DEBUG") as logs, self.running() as c:
            who = self.person(c, "alice")
            c.post("/travel/places", json={"text": "221 Hidden Lane, Testpur"}, headers=who)
            frames = self.send(c, who, body(end=secret))
            self.assertEqual(frames[-1]["response"]["status"], "options")
            with patch("providers.railcore.trains", side_effect=RuntimeError("221 Hidden Lane")):
                self.send(c, who, body(end=secret, date="2027-01-09"))
        steps = json.dumps([f for f in frames if f["type"] != "result"])
        stored = b"".join(path.read_bytes() for path in self.folder.glob("travel.db*"))
        self.assertTrue(stored)
        for private in ("Hidden", "20.012", "84.012"):
            self.assertNotIn(private, steps)
            self.assertNotIn(private, "\n".join(logs.output))
            self.assertNotIn(private.encode(), stored)

    def test_page(self):
        for name in ("travel", "login", "setup"):
            (self.folder / f"{name}.html").write_text(f'<html lang="en"><p>{name}</p></html>', encoding="utf-8")
        with patch("travel.api.web_directory", self.folder), self.running() as c:
            self.check_page(c)


class WithoutAccounts(Routes, unittest.TestCase):
    def person(self, c, name):
        return self.people.setdefault(name, {"Authorization": "Bearer " + secrets.token_urlsafe(32)})

    def check_page(self, c):
        self.assertEqual(c.get("/travel").text, '<html lang="en"><p>travel</p></html>')


class WithAccounts(Routes, unittest.TestCase):
    accounts = True

    def person(self, c, name):
        response = c.post("/account/access/signup", headers={"Cookie": ""}, json={
            "username": name, "email": name + "@example.com", "password": self.password, "code": os.environ["VOYAGER_OWNER_CODE"]})
        self.assertEqual(response.status_code, 200, response.text)
        session = response.headers["set-cookie"].split(";")[0]
        page = c.get("/", headers={"Cookie": session}).text
        return {"Cookie": session, "X-Voyager-Account": re.search('data-account="([^"]+)"', page)[1]}

    def forget_usage(self, c):
        from memory.storage import transaction
        with transaction(c.app.state.db) as q:
            q.execute("DELETE FROM voyager_usage")

    def check_page(self, c):
        self.assertIn("<p>login</p>", c.get("/travel").text)
        who = self.person(c, "alice")
        self.assertEqual(c.get("/travel", headers=who).text,
                         f'<html lang="en" data-account="{who["X-Voyager-Account"]}"><p>travel</p></html>')

    def test_account_and_csrf_headers_and_limits(self):
        with self.running() as c:
            who = self.person(c, "alice")
            for wrong in (who | {"X-Voyager-Account": str(uuid4())}, who | {"x-voyager": ""}):
                for response in (c.post("/travel/places", json={"text": "Testpur"}, headers=wrong),
                                 c.post("/travel/stream", json=body(), headers=wrong)):
                    self.assertEqual(response.status_code, 403, response.text)
            with patch.dict(os.environ, {"VOYAGER_USER_TURNS_DAILY": "1"}):
                self.assertEqual(self.send(c, who, body())[-1]["type"], "result")
                self.assertEqual(self.send(c, who, body())[-1]["code"], 429)
            for _ in range(10):
                c.post("/travel/places", json={"text": "Testpur"}, headers=who)
            limited = c.post("/travel/stream", json=body(), headers=who)
            self.assertEqual(limited.status_code, 429)
            self.assertIn("retry-after", limited.headers)


if __name__ == "__main__":
    unittest.main()
