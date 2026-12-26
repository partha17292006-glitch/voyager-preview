import base64
import json
import os
import secrets
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlparse

from fastapi import HTTPException
from fastapi.testclient import TestClient

from core.capacity import Customer
from main import create_app
from memory.storage import transaction

KEYS = {"GOOGLE_CLIENT_ID": "client", "GOOGLE_CLIENT_SECRET": "hidden", "VOYAGER_URL": "", "RENDER_EXTERNAL_URL": "",
        "RENDER": "", "VOYAGER_HTTPS": "", "VOYAGER_OWNER_CODE": secrets.token_urlsafe(40)}


class GoogleTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        env = patch.dict(os.environ, KEYS)
        env.start()
        self.addCleanup(env.stop)
        client = TestClient(create_app(model=Mock(), database=str(Path(folder.name) / "a.db"), accounts=True),
                            base_url="https://testserver", follow_redirects=False)
        self.c = client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        self.c.headers["x-voyager"] = "1"

    def owner(self):
        reply = self.c.post("/account/access/signup", json={
            "username": "boss", "email": "boss@example.com", "password": secrets.token_urlsafe(16),
            "code": KEYS["VOYAGER_OWNER_CODE"]})
        self.assertEqual(reply.status_code, 200, reply.text)
        self.c.cookies.clear()

    def google(self, person="42", state=None, status=200, **changes):
        start = self.c.get("/account/google")
        self.assertEqual(start.status_code, 303)
        query = {key: value[0] for key, value in parse_qs(urlparse(start.headers["location"]).query).items()}
        self.assertEqual(query["redirect_uri"], "https://testserver/account/google/callback")
        self.assertNotIn("hidden", start.headers["location"])
        claims = {"iss": "https://accounts.google.com", "aud": "client", "exp": time.time() + 60, "sub": person,
                  "nonce": query["nonce"], **changes}
        body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
        reply = Mock(status_code=status, json=lambda: {"id_token": f"a.{body}.c"})
        with patch("core.google.requests.post", return_value=reply):
            return self.c.get("/account/google/callback", params={"state": state or query["state"], "code": "x"})

    def join(self, name):
        return self.c.post("/account/google/join", json={"username": name})

    def signed_in(self):
        return "data-account" in self.c.get("/").text

    def test_new_person_chooses_a_name_then_returns(self):
        self.owner()
        self.assertEqual(self.google().headers["location"], "/?google=new")
        self.assertFalse(self.signed_in())
        self.assertEqual(self.join("boss").status_code, 409)
        self.assertEqual(self.join("a@b").status_code, 422)
        self.assertEqual(self.join("maya").status_code, 200)
        self.assertTrue(self.signed_in())
        self.c.cookies.clear()
        self.assertEqual(self.join("again").status_code, 401)
        self.assertEqual(self.google().headers["location"], "/")
        self.assertTrue(self.signed_in())
        self.c.cookies.clear()
        with transaction(self.c.app.state.db) as q:
            q.execute("UPDATE voyager_users SET enabled=0 WHERE name='maya'")
        self.assertEqual(self.google().headers["location"], "/?google=off")
        self.assertFalse(self.signed_in())

    def test_false_answers_are_refused(self):
        self.owner()
        for wrong in ({"state": "other"}, {"aud": "someone"}, {"nonce": "old"}, {"exp": 1}, {"iss": "https://x.test"},
                      {"status": 400}):
            self.assertEqual(self.google(**wrong).headers["location"], "/?google=failed", wrong)
            self.assertFalse(self.signed_in())

    def test_google_cannot_make_the_first_account(self):
        self.google()
        self.assertEqual(self.join("maya").status_code, 403)

    def test_privacy_page_is_public(self):
        page = self.c.get("/privacy")
        self.assertEqual(page.status_code, 200)
        self.assertIn("never see your Google password", page.text)

    def test_hidden_without_keys(self):
        self.assertTrue(self.c.get("/account/options").json()["google"])
        with patch.dict(os.environ, {"GOOGLE_CLIENT_SECRET": ""}):
            self.assertFalse(self.c.get("/account/options").json()["google"])
            self.assertEqual(self.c.get("/account/google").status_code, 404)

    def test_email_rules(self):
        body = {"username": "maya", "password": secrets.token_urlsafe(16)}
        self.assertEqual(self.c.post("/account/access/signup", json={**body, "email": "maya"}).status_code, 422)
        self.assertEqual(self.c.post("/account/access/signup", json={**body, "email": "m@x.in"}).status_code, 403)
        self.owner()
        self.assertEqual(self.c.post("/account/access/signup", json={**body, "email": "M@x.in"}).status_code, 200)
        self.c.cookies.clear()
        same = {**body, "username": "other", "email": "m@x.in"}
        self.assertEqual(self.c.post("/account/access/signup", json=same).status_code, 409)
        login = {"username": "m@X.in", "password": body["password"]}
        self.assertEqual(self.c.post("/account/access/login", json=login).status_code, 200)

    def test_daily_searches_stop_new_runs_but_not_a_started_one(self):
        db = self.c.app.state.db
        first = Customer(db, "u", "s", limited=True)
        with first.slot():
            for _ in range(7):
                first.provider("SerpApi")
        later = Customer(db, "u", "s", limited=True)
        with later.slot():
            later.provider("Geoapify")
            with self.assertRaises(HTTPException) as caught:
                later.provider("SerpApi")
        self.assertIn("tomorrow", caught.exception.detail)
        for free in (Customer(db, "u", "s"), Customer(db, "v", "s", limited=True)):
            with free.slot():
                free.provider("SerpApi")


if __name__ == "__main__":
    unittest.main()
