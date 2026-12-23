import asyncio
import json
import secrets
import unittest
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from evaluation.benchmark import offline
from evaluation.scenarios import FULL, scenarios
from main import create_app, live_turn
from schemas.planner import ChatResponse, TurnUpdate
from providers.provider import _flight_cache


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.headers = {"Authorization": "Bearer " + secrets.token_urlsafe(32)}
        self.thread = str(uuid4())
        self.cases = {case.name: case for case in scenarios()}
        self.client, self.provider = self.enterContext(offline())

    def payload(self, name=None, **fields):
        if name:
            case = self.cases[name]
            fields["search"] = {"sections": case.sections, "changes": case.changes}
        return dict(thread_id=self.thread, turn_id=str(uuid4()), **fields)

    def stream(self, payload, client=None, headers=None):
        response = (client or self.client).post("/chat/stream", json=payload, headers=headers or self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertIn("application/x-ndjson", response.headers["content-type"])
        frames = [json.loads(line) for line in response.iter_lines()]
        self.assertEqual(frames[0]["type"], "start")
        self.assertEqual([e["seq"] for e in frames], list(range(1, len(frames)+1)))
        self.assertEqual({e["turn_id"] for e in frames}, {payload["turn_id"]})
        self.assertTrue(all(e["type"] == "step" for e in frames[1:-1]))
        return frames[1:-1], frames[-1]

    def test_auth_and_invalid_payloads_fail_before_streaming(self):
        payload = self.payload("strict")
        self.assertEqual(self.client.post("/chat/stream", json=payload).status_code, 401)
        self.assertEqual(self.client.post("/chat/stream", headers=self.headers,
                                          json=dict(payload, prompt="extra")).status_code, 422)
        self.assertFalse(self.provider.calls)

    def test_stream_full_search_replay_and_session_isolation(self):
        payload = self.payload("strict")
        steps, result = self.stream(payload)
        self.assertEqual(result["type"], "result")
        self.assertEqual({s["node"] for s in steps if s["kind"] == "agent" and s["status"] == "done"}, set(FULL))
        self.assertTrue({"schedule", "budget", "compare", "route", "reply"} <= {s["node"] for s in steps})
        calls = len(self.provider.calls)
        self.assertEqual(self.client.post("/chat", headers=self.headers, json=payload).json(), result["response"])
        replay, again = self.stream(payload)
        self.assertEqual(again["response"], result["response"])
        self.assertEqual([s["node"] for s in replay], ["replay"])
        self.assertEqual(len(self.provider.calls), calls)
        fresh, _ = self.stream(payload, headers={"Authorization":"Bearer "+secrets.token_urlsafe(32)})
        self.assertNotIn("replay", {s["node"] for s in fresh})
        self.assertEqual(len(self.provider.calls), 2*calls)

    def test_missing_date_and_local_followup(self):
        steps, result = self.stream(self.payload("typo"))
        self.assertIn("clarify", {s["status"] for s in steps})
        self.assertFalse(self.provider.calls)
        follow, result = self.stream(self.payload(prompt="aftr 10 dys"))
        dates = next(e["data"] for e in follow if e["node"] == "dates")
        self.assertEqual(dates["resolved"]["departure_date"], "2026-12-29")
        self.assertEqual({s["node"] for s in follow if s["status"] == "skipped"}, {"hotel", "activity"})
        self.assertFalse(any(e["kind"] == "model" for e in follow))
        self.assertEqual(result["response"]["trip"]["origin"], "DEL")

    def test_partial_failure_retry_and_recalculation(self):
        self.provider.fault = "hotel"
        steps, first = self.stream(self.payload("strict"))
        self.assertIn(("hotel","failed"), {(e["node"],e["status"]) for e in steps})
        self.assertEqual(first["response"]["retryable_sections"], ["hotel"])
        self.provider.fault = ""
        before = len(self.provider.calls)
        retry, second = self.stream(self.payload(retry_sections=["hotel"]))
        self.assertEqual([name for name, _ in self.provider.calls[before:]], ["hotel"])
        self.assertTrue(second["response"]["comparison"]["plans"])
        self.assertEqual({e["node"] for e in retry if e["status"] == "reused"}, {"flight","activity"})
        edit, _ = self.stream(self.payload(search=dict(sections=FULL, changes=dict(pace="relaxed"))))
        self.assertEqual({e["node"] for e in edit if e["status"] == "reused"}, set(FULL))
        self.assertEqual(len(self.provider.calls), before + 1)

    def test_safe_error_and_credential_sanitizing(self):
        with patch.object(self.client.app.state, "chat_enabled", False):
            steps, result = self.stream(self.payload(prompt="private"))
            self.assertEqual(result["code"], 503)
            self.assertEqual(steps, [])
        model = SimpleNamespace(with_structured_output=lambda *a, **k: SimpleNamespace(
            invoke=lambda messages: TurnUpdate(action="search", sections=["flight"],
                changes=dict(origin="Delhi", flight_preferences=["Bearer abc123", "x@example.com"]))))
        with TestClient(create_app(model=model, database=":memory:", engine="legacy")) as client:
            steps, result = self.stream(self.payload(prompt="my private message"), client=client)
            self.assertEqual(result["type"], "result")
            self.assertEqual(sum(e["kind"] == "model" and e["status"] == "running" for e in steps), 1)
            for private in ("abc123", "x@example.com", "my private message", self.headers["Authorization"]):
                self.assertNotIn(private, json.dumps(steps))

    def test_actual_provider_attempt_and_cache_hit(self):
        # Restore the real adapter for this test. The HTTP boundary stays mocked.
        from providers.provider import serp_search
        def answer(*args, **kwargs):
            return SimpleNamespace(ok=True, status_code=200, headers={},
                                   json=lambda: self.provider.search(kwargs["params"]))
        with patch("providers.serp_flight.serp_search", serp_search), patch.dict(_flight_cache, {}, clear=True), \
                patch.dict("os.environ", {"SERP_API_KEY":"private-test-key"}), \
                patch("providers.provider.requests.request", side_effect=answer) as http:
            steps, first = self.stream(self.payload("business"))
            second, _ = self.stream(self.payload("business"))
        self.assertEqual(http.call_count, 1)
        self.assertEqual(first["type"], "result")
        self.assertNotIn("private-test-key", json.dumps(steps))
        self.assertEqual([s["parent"] for s in steps if s["kind"] == "provider"], ["flight", "flight"])
        self.assertEqual(sum(s["kind"] == "cache" for s in second), 1)


class TransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_step_arrives_before_worker_finishes(self):
        release = Event()

        def work(send):
            send({"type":"step", "node":"hotel", "status":"running"})
            if not release.wait(3):
                raise TimeoutError()
            return ChatResponse(reply="Done")

        stream = live_turn(work, "turn")
        try:
            self.assertEqual(json.loads(await anext(stream))["type"], "start")
            step = json.loads(await asyncio.wait_for(anext(stream), timeout=2))
            self.assertEqual(step["status"], "running")
        finally:
            release.set()
        self.assertEqual(json.loads(await anext(stream))["type"], "result")
        self.assertEqual([line async for line in stream], [])
