import os
import re
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from scripts.run_local import guest_app


class OfflineModel:
    def bind_tools(self, tools, **kwargs):
        return self

    def invoke(self, messages):
        return AIMessage(content="Ready to explore.")


class LocalGuest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "PYTHON_DOTENV_DISABLED": "1", "RENDER": "", "RENDER_EXTERNAL_URL": "",
            "VOYAGER_OWNER_CODE": "", "VOYAGER_ASSISTANT_ACCOUNTS": "*",
            "LANGSMITH_TRACING": "false", "LANGCHAIN_TRACING_V2": "false",
        }))

    def client(self, host="127.0.0.1"):
        return TestClient(guest_app("assistant", model=OfflineModel()),
                          base_url="http://127.0.0.1", client=(host, 50000))

    def test_guest_uses_temporary_workspace_with_real_account_checks(self):
        with self.client() as c:
            page = c.get("/")
            self.assertIn('data-assistant="true"', page.text)
            account = re.search('data-account="([^"]+)"', page.text)[1]
            self.assertNotIn("set-cookie", page.headers)
            self.assertEqual(c.get("/api/trips").status_code, 403)
            c.headers.update({"X-Voyager": "1", "X-Voyager-Account": account})
            self.assertFalse(c.get("/account/workspace").json()["owner"])
            self.assertEqual(c.get("/account/members").status_code, 403)
            trip = dict(title="Local trip", destinations=["Delhi"], start="2027-01-01", end="2027-01-02")
            self.assertEqual(c.post("/api/trips", json=dict(id=str(uuid4()), trip=trip)).status_code, 200)
            self.assertEqual(len(c.get("/api/trips").json()), 1)
            turn = dict(thread_id=str(uuid4()), turn_id=str(uuid4()), prompt="Hello")
            self.assertEqual(c.post("/chat", json=turn).json()["reply"], "Ready to explore.")
            self.assertEqual(c.get("/", headers={"host": "external.example"}).status_code, 400)
        with self.client() as c:
            new = re.search('data-account="([^"]+)"', c.get("/").text)[1]
            self.assertNotEqual(new, account)
            self.assertEqual(c.get("/api/trips", headers={"X-Voyager-Account": new}).json(), [])

    def test_guest_is_local_only(self):
        with self.client("192.0.2.1") as c:
            self.assertEqual(c.get("/").status_code, 403)
        with patch.dict(os.environ, {"RENDER": "true"}), self.assertRaises(RuntimeError):
            guest_app("assistant")
