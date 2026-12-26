"""Plan My Trip's routes and saved plans. Set TEST_PG_URL to a disposable local PostgreSQL URL."""
import asyncio
import json
import os
import re
import secrets
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from evaluation.plan_demo import TODAY, TRIPS, form
from evaluation.plan_fixtures import Script, simulated
from main import create_app
from memory.storage import transaction
from trip_agent import api
from trip_agent.api import plan_title
from trip_agent.models import PlanResponse


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime(TODAY.year, TODAY.month, TODAY.day, 12, tzinfo=tz)


class Held(Script):
    """Waits in its first call until the test lets it go."""
    def __init__(self):
        super().__init__()
        self.started, self.release = Event(), Event()

    def invoke(self, messages):
        self.started.set()
        assert self.release.wait(20)
        return super().invoke(messages)


def body(trip="jaipur", run_id=None, **changes):
    return {"run_id": run_id or str(uuid4()), "form": TRIPS[trip].model_dump(mode="json") | changes}


def made(model, cache, payload, *args):
    """Stands in for run_plan where only saving is tested."""
    return PlanResponse(run_id=str(payload.run_id), status="plans")


class Routes:
    """The behaviour shared by both access modes. Each subclass says who a person is."""
    accounts = False

    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "PYTHON_DOTENV_DISABLED": "1", "RENDER": "", "RENDER_EXTERNAL_URL": "", "VOYAGER_PROVIDER": "openai",
            "OPENAI_BASE_URL": "", "VOYAGER_ENGINE": "legacy", "VOYAGER_OWNER_CODE": secrets.token_urlsafe(32)}))
        self.provider = self.enterContext(simulated())
        self.enterContext(patch("trip_agent.api.datetime", Clock))
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = str(self.folder / "plans.db")
        self.password = secrets.token_urlsafe(18)
        self.people, self.model = {}, Script()

    @contextmanager
    def running(self, model=None):
        app = create_app(model=model or self.model, database=self.path, accounts=self.accounts)
        with TestClient(app, base_url="https://testserver") as c:
            c.headers["x-voyager"] = "1"
            yield c

    def send(self, c, who, payload):
        response = c.post("/plan/stream", json=payload, headers=who)
        self.assertEqual(response.status_code, 200, response.text[:200])
        return [json.loads(line) for line in response.text.splitlines()]

    def result(self, c, who, payload):
        last = self.send(c, who, payload)[-1]
        self.assertEqual(last["type"], "result", last)
        return last["response"]

    def error(self, c, who, payload):
        last = self.send(c, who, payload)[-1]
        self.assertEqual(last["type"], "error", last)
        return last["code"], last["detail"]

    def used(self):
        return len(self.provider.calls), len(self.model.payloads)

    def saved(self, c, who):
        return c.get("/plan/saved", headers=who).json()

    def test_every_route_needs_an_identity(self):
        with self.running() as c:
            self.person(c, "alice")
            c.cookies.clear()
            for who in ({}, {"Authorization": "Bearer short"}):
                for response in (c.post("/plan/check", json=body()["form"], headers=who),
                                 c.post("/plan/stream", json=body(), headers=who),
                                 c.get("/plan/saved", headers=who),
                                 c.get(f"/plan/saved/{uuid4()}", headers=who)):
                    self.assertEqual(response.status_code, 401, response.text)
        self.assertEqual(self.used(), (0, 0))

    def test_form_check_searches_nothing(self):
        with self.running() as c:
            who = self.person(c, "alice")
            good = c.post("/plan/check", json=body()["form"], headers=who).json()
            self.assertEqual((good["errors"], good["route"]["destination_code"]), ({}, "JAI"))
            self.assertEqual(good["budget"][0]["limit_minor"], 4_000_000)
            bad = c.post("/plan/check", json=body(back="2027-01-09")["form"], headers=who).json()
            self.assertIn("back", bad["errors"])
            past = c.post("/plan/check", json=body(leave="2026-12-23")["form"], headers=who).json()
            self.assertIn("leave", past["errors"])
            self.assertEqual(c.post("/plan/check", json={"origin": "Delhi"}, headers=who).status_code, 422)
        self.assertEqual(self.used(), (0, 0))

    def test_browsers_ask_for_newer_styles_and_scripts(self):
        with self.running() as c:
            for name in ("voyager.css", "plan.css", "shared.js"):
                found = c.get("/assets/" + name)
                self.assertEqual((found.status_code, found.headers["cache-control"]), (200, "no-cache"), name)
                again = c.get("/assets/" + name, headers={"if-none-match": found.headers["etag"]})
                self.assertEqual(again.status_code, 304, name)
            self.assertNotIn("cache-control", c.get("/assets/amalfi-coast.webp").headers)

    def test_stream_saves_replays_and_refuses_a_changed_form(self):
        with self.running() as c:
            who = self.person(c, "alice")
            payload = body()
            response = c.post("/plan/stream", json=payload, headers=who)
            self.assertTrue(response.headers["content-type"].startswith("application/x-ndjson"))
            self.assertEqual(response.headers["x-accel-buffering"], "no")
            self.assertEqual(response.headers["cache-control"], "no-store")
            frames = [json.loads(line) for line in response.text.splitlines()]
            self.assertEqual((frames[0]["type"], frames[-1]["type"]), ("start", "result"), frames[-1])
            self.assertIn("Searching hotels", [f.get("title") for f in frames if f["type"] == "step"])
            self.assertEqual({f["turn_id"] for f in frames}, {payload["run_id"]})
            first = frames[-1]["response"]
            self.assertEqual(first["status"], "plans", first["message"])
            used = self.used()
            self.assertTrue(all(used))

            again = self.send(c, who, payload)
            self.assertEqual([f["type"] for f in again], ["start", "step", "result"])
            self.assertEqual((again[1]["title"], again[1]["status"]), ("Saved response", "reused"))
            self.assertEqual(again[-1]["response"], first)
            code, detail = self.error(c, who, body(run_id=payload["run_id"], adults=3))
            self.assertEqual(code, 409, detail)
            self.assertEqual(self.used(), used)

            listed = self.saved(c, who)
            self.assertEqual([(p["run"], p["title"]) for p in listed],
                             [(payload["run_id"], "Delhi to Jaipur, 10 to 14 Jan 2027")])
            self.assertIsInstance(listed[0]["created"], int)
            self.assertEqual(c.get("/plan/saved/" + payload["run_id"], headers=who).json(), first)
            self.assertEqual(c.get(f"/plan/saved/{uuid4()}", headers=who).status_code, 404)

    def test_no_model_stops_before_any_search(self):
        with patch("main.make_model", return_value=None), \
                TestClient(create_app(database=self.path, accounts=self.accounts), base_url="https://testserver") as c:
            c.headers["x-voyager"] = "1"
            who = self.person(c, "alice")
            self.assertEqual(c.post("/plan/check", json=body()["form"], headers=who).status_code, 200)
            code, detail = self.error(c, who, body())
            self.assertEqual(code, 503, detail)
            self.assertNotIn("KEY", detail.upper())
            self.assertEqual(self.saved(c, who), [])
        self.assertEqual(self.used(), (0, 0))

    def test_a_saved_plan_card_downloads_as_a_pdf(self):
        with self.running() as c:
            who, payload = self.person(c, "alice"), body()
            card = self.result(c, who, payload)["plans"][0]
            response = c.post("/plan/pdf", json=card, headers=who)
            self.assertEqual(response.status_code, 200, response.text[:200])
            self.assertTrue(response.content.startswith(b"%PDF-"))
            c.cookies.clear()
            self.assertEqual(c.post("/plan/pdf", json=card).status_code, 401)

    def test_only_plans_are_saved(self):
        with self.running() as c:
            who = self.person(c, "alice")
            wrong = self.result(c, who, body(back="2027-01-09"))
            self.assertEqual((wrong["status"], wrong["searches"]), ("check_form", 0))
            self.assertEqual(self.used(), (0, 0))
            payload = body("impossible")
            self.assertEqual(self.result(c, who, payload)["status"], "nothing_fits")
            self.assertEqual(self.saved(c, who), [])
            self.assertEqual(c.get("/plan/saved/" + payload["run_id"], headers=who).status_code, 404)
            fixed = self.result(c, who, body(run_id=payload["run_id"]))  # the same ID may be tried again
            self.assertEqual(fixed["status"], "plans", fixed["message"])

    def test_two_runs_share_the_search_cache(self):
        with self.running() as c:
            first = self.result(c, self.person(c, "alice"), body())
            calls = len(self.provider.calls)
            second = self.result(c, self.person(c, "bob"), body())
        self.assertGreater(first["searches"], 0)
        self.assertEqual((second["status"], second["searches"]), ("plans", 0))
        self.assertEqual(len(self.provider.calls), calls)

    def test_people_see_only_their_own_plans(self):
        with self.running() as c:
            alice, bob = self.person(c, "alice"), self.person(c, "bob")
            mine = body()
            self.result(c, alice, mine)
            self.assertEqual(self.saved(c, bob), [])
            self.assertEqual(c.get("/plan/saved/" + mine["run_id"], headers=bob).status_code, 404)
            theirs = self.result(c, bob, body("goa", run_id=mine["run_id"]))  # the same ID is not shared
            self.assertEqual(theirs["status"], "plans", theirs["message"])
            self.assertEqual([p["title"] for p in self.saved(c, alice)], ["Delhi to Jaipur, 10 to 14 Jan 2027"])
            self.assertEqual([p["title"] for p in self.saved(c, bob)], ["Delhi to Goa, 17 to 21 Jan 2027"])

    def test_only_the_newest_twenty_are_kept(self):
        with self.running() as c, patch("trip_agent.api.run_plan", made):
            alice, bob = self.person(c, "alice"), self.person(c, "bob")
            self.result(c, bob, body())
            runs = [str(uuid4()) for _ in range(21)]
            for run in runs:
                self.forget_usage(c)
                self.result(c, alice, body(run_id=run))
            self.assertEqual([p["run"] for p in self.saved(c, alice)], runs[:0:-1])
            self.assertEqual(c.get("/plan/saved/" + runs[0], headers=alice).status_code, 404)
            self.assertEqual(len(self.saved(c, bob)), 1)

    def forget_usage(self, c):
        pass

    def test_unexpected_failure_is_plain(self):
        with self.running() as c:
            who = self.person(c, "alice")
            with patch("trip_agent.api.run_plan", side_effect=RuntimeError("private detail")):
                payload = body()
                self.assertEqual(self.error(c, who, payload), (500, "The planner could not complete this request."))
            self.assertEqual(self.result(c, who, payload)["status"], "plans")  # nothing is left locked

    def test_page(self):
        for name in ("plan", "login", "setup"):
            (self.folder / f"{name}.html").write_text(f'<html lang="en"><p>{name}</p></html>', encoding="utf-8")
        with patch("trip_agent.api.web_directory", self.folder), self.running() as c:
            self.check_page(c)


class WithoutAccounts(Routes, unittest.TestCase):
    def person(self, c, name):
        return self.people.setdefault(name, {"Authorization": "Bearer " + secrets.token_urlsafe(32)})

    def check_page(self, c):
        self.assertEqual(c.get("/plan").text, '<html lang="en"><p>plan</p></html>')

    def test_one_token_runs_one_plan_at_a_time(self):
        model = Held()
        with self.running(model) as c, ThreadPoolExecutor(2) as pool:
            who, payload = self.person(c, "alice"), body()
            first = pool.submit(self.result, c, who, payload)
            self.assertTrue(model.started.wait(20))
            second = pool.submit(self.result, c, who, payload)
            with self.assertRaises(TimeoutError):
                second.result(timeout=0.5)
            model.release.set()
            self.assertEqual(second.result(timeout=30), first.result(timeout=30))
        self.assertEqual(len(model.payloads), 3)  # suggest, write and choose, once


class WithAccounts(Routes, unittest.TestCase):
    accounts = True

    def person(self, c, name):
        action = "login" if name in self.people else "signup"
        code = ""
        if action == "signup":
            code = os.environ["VOYAGER_OWNER_CODE"] if not self.people else ""
        response = c.post("/account/access/" + action,
                          json={"username": name, "password": self.password, "code": code,
                                "email": name + "@example.com"}, headers={"Cookie": ""})
        self.assertEqual(response.status_code, 200, response.text)
        session = response.headers["set-cookie"].split(";")[0]
        page = c.get("/", headers={"Cookie": session}).text
        self.people[name] = {"Cookie": session, "X-Voyager-Account": re.search('data-account="([^"]+)"', page)[1]}
        return self.people[name]

    def forget_usage(self, c):
        with transaction(c.app.state.db) as q:
            q.execute("DELETE FROM voyager_usage")

    def check_page(self, c):
        self.assertIn("<p>login</p>", c.get("/plan").text)
        who = self.person(c, "alice")
        page = c.get("/plan", headers=who).text
        self.assertEqual(page, f'<html lang="en" data-account="{who["X-Voyager-Account"]}"><p>plan</p></html>')

    def test_account_header_and_csrf_header(self):
        with self.running() as c:
            who = self.person(c, "alice")
            wrong = who | {"X-Voyager-Account": str(uuid4())}
            for response in (c.post("/plan/check", json=body()["form"], headers=wrong),
                             c.post("/plan/stream", json=body(), headers=wrong),
                             c.get("/plan/saved", headers=wrong),
                             c.get(f"/plan/saved/{uuid4()}", headers=wrong),
                             c.post("/plan/check", json=body()["form"], headers=who | {"x-voyager": ""}),
                             c.post("/plan/stream", json=body(), headers=who | {"x-voyager": ""})):
                self.assertEqual(response.status_code, 403, response.text)
        self.assertEqual(self.used(), (0, 0))

    def test_requests_and_turns_are_charged_as_in_chat(self):
        with self.running() as c, patch("trip_agent.api.run_plan", made):
            who, payload = self.person(c, "alice"), body()
            with patch.dict(os.environ, {"VOYAGER_USER_TURNS_DAILY": "1"}):
                self.result(c, who, payload)
                self.result(c, who, payload)  # a saved answer is not a new turn
                self.assertEqual(self.error(c, who, body())[0], 429)
            for _ in range(9):
                self.result(c, who, payload)
            limited = c.post("/plan/stream", json=payload, headers=who)
            self.assertEqual(limited.status_code, 429, limited.text)
            self.assertIn("retry-after", limited.headers)

    def test_pdfs_are_charged_as_in_chat_and_need_the_csrf_header(self):
        card = json.loads((Path(__file__).parent / "data" / "plan_saved_v1.json").read_text(encoding="utf-8"))
        card = card["plans"][0]
        with self.running() as c:
            who = self.person(c, "alice")
            without = {**who, "x-voyager": ""}
            self.assertEqual(c.post("/plan/pdf", json=card, headers=without).status_code, 403)
            for _ in range(5):
                self.assertEqual(c.post("/plan/pdf", json=card, headers=who).status_code, 200)
            self.assertEqual(c.post("/plan/pdf", json=card, headers=who).status_code, 429)

    def test_one_account_runs_one_request_at_a_time(self):
        model = Held()
        with self.running(model) as c, ThreadPoolExecutor(1) as pool:
            who, payload = self.person(c, "alice"), body()
            first = pool.submit(self.result, c, who, payload)
            self.assertTrue(model.started.wait(20))
            self.assertEqual(self.error(c, who, payload), (429, "One of your requests is still running."))
            model.release.set()
            self.assertEqual(first.result(timeout=30)["status"], "plans")

    def test_saved_plan_survives_a_restart(self):
        with self.running() as c:
            payload = body()
            first = self.result(c, self.person(c, "alice"), payload)
        used = self.used()
        with self.running() as c:
            who = self.person(c, "alice")
            self.assertEqual(c.get("/plan/saved/" + payload["run_id"], headers=who).json(), first)
            self.assertEqual(self.result(c, who, payload), first)
        self.assertEqual(self.used(), used)

    def test_deleting_a_user_removes_their_plans(self):
        with self.running() as c, patch("trip_agent.api.run_plan", made):
            who = self.person(c, "alice")
            self.result(c, who, body())
            db = c.app.state.db
            with transaction(db, write=False) as q:
                postgres = q.postgres
            if not postgres:  # SQLite follows ON DELETE CASCADE only on a connection that asks for it
                db.conn.execute("PRAGMA foreign_keys=ON")
            with transaction(db) as q:
                q.execute("DELETE FROM voyager_users WHERE id=?", (who["X-Voyager-Account"],))
                self.assertEqual(q.execute("SELECT COUNT(*) FROM voyager_plans").fetchone()[0], 0)


@unittest.skipUnless(os.getenv("TEST_PG_URL"), "requires isolated PostgreSQL")
class PostgreSQL(WithAccounts):
    def setUp(self):
        super().setUp()
        import psycopg
        from urllib.parse import urlsplit
        url = os.environ["TEST_PG_URL"]
        assert urlsplit(url).hostname in ("localhost", "127.0.0.1")
        schema = "test_" + uuid4().hex
        conn = self.enterContext(psycopg.connect(url, autocommit=True))
        conn.execute("CREATE SCHEMA " + schema)
        self.addCleanup(conn.execute, "DROP SCHEMA " + schema + " CASCADE")
        self.path = url + ("?options=-csearch_path%3D" + schema)


class SavedBeforeFullDays(unittest.TestCase):
    def test_an_older_saved_plan_still_opens(self):
        saved = (Path(__file__).parent / "data" / "plan_saved_v1.json").read_text(encoding="utf-8")
        self.assertNotIn('"removed"', saved)
        response = PlanResponse.model_validate_json(saved)
        self.assertEqual(([], [[], [], []]), (response.removed, [card.days for card in response.plans]))


class KeptOpen(unittest.TestCase):
    def test_a_long_silence_sends_empty_lines_and_loses_nothing(self):
        async def lines():
            yield "a\n"
            await asyncio.sleep(0.2)
            yield "b\n"

        async def read():
            return [line async for line in api.kept_open(lines())]

        with patch.object(api, "QUIET", 0.05):
            said = asyncio.run(read())
        self.assertEqual(["a\n", "b\n"], [line for line in said if line != "\n"])
        self.assertIn("\n", said[1:-1])
        self.assertEqual("b\n", said[-1])
        self.assertEqual(["a\n", "b\n"], asyncio.run(read()))  # nothing is added when there is no long silence


class Titles(unittest.TestCase):
    def test_dates_name_both_months_and_years_only_when_they_differ(self):
        for leave, back, dates in (
                (date(2027, 1, 10), date(2027, 1, 14), "10 to 14 Jan 2027"),
                (date(2027, 1, 30), date(2027, 2, 2), "30 Jan to 2 Feb 2027"),
                (date(2026, 12, 28), date(2027, 1, 2), "28 Dec 2026 to 2 Jan 2027")):
            self.assertEqual(plan_title(form("Jaipur", leave=leave, back=back)), "Delhi to Jaipur, " + dates)


if __name__ == "__main__":
    unittest.main()
