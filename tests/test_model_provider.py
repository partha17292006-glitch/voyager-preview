"""Run the installed OpenAI adapter against a local HTTP stub, without using API credits."""
import json
import os
import secrets
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from langchain_groq import ChatGroq
from langchain_openai import ChatOpenAI

from config.models import DEFAULT_OPENAI_MODEL, FallbackModel, make_model
from main import create_app


class ModelProviderTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "VOYAGER_PROVIDER": "openai", "OPENAI_API_KEY": "synthetic-openai",
            "GROQ_API_KEY": "synthetic-groq", "OPENAI_MODEL": "",
            "LANGSMITH_TRACING": "false", "LANGCHAIN_TRACING_V2": "false",
        }))
        self.headers = {"Authorization": "Bearer " + secrets.token_urlsafe(32)}
        self.payload = dict(thread_id=str(uuid4()), turn_id=str(uuid4()), prompt="Hi")
        self.send = self.enterContext(patch.object(httpx.HTTPTransport, "handle_request"))

    def test_provider_selection_and_missing_key_never_mix_credentials(self):
        self.assertIsInstance(make_model(), ChatOpenAI)
        with patch.dict(os.environ, OPENAI_MODEL="custom"):
            self.assertEqual(make_model().model_name, "custom")
        with patch.dict(os.environ, OPENAI_API_KEY=""):
            self.assertIsNone(make_model())
            with TestClient(create_app(database=":memory:")) as client:
                r = client.post("/chat", headers=self.headers, json=self.payload)
                self.assertEqual(r.status_code, 503)
                self.assertIn("OPENAI_API_KEY", r.text)
        with patch.dict(os.environ, VOYAGER_PROVIDER="groq", GROQ_MODEL="", GROQ_REASONING_EFFORT="low",
                        GROQ_FALLBACK_MODEL="openai/gpt-oss-20b"):
            model = make_model(agent=True)
            # Groq limits each model separately, so the smaller one takes over when the main one is limited.
            self.assertIsInstance(model, FallbackModel)
            self.assertEqual((model.primary.model_name, model.fallback.model_name),
                             ("openai/gpt-oss-120b", "openai/gpt-oss-20b"))
            self.assertEqual(model.model_name, "openai/gpt-oss-120b")
            self.assertEqual((model.primary.reasoning_effort, model.fallback.reasoning_effort), ("low", "low"))
            with patch.dict(os.environ, GROQ_REASONING_EFFORT="medium"):
                self.assertEqual(make_model(agent=True).reasoning_effort, "medium")
            with patch.dict(os.environ, GROQ_MODEL="openai/gpt-oss-20b"):
                self.assertIsInstance(make_model(agent=True), ChatGroq)  # nothing to fall back to
                self.assertEqual(make_model(agent=True).model_name, "openai/gpt-oss-20b")
            with patch.dict(os.environ, GROQ_FALLBACK_MODEL="off"):
                self.assertIsInstance(make_model(agent=True), ChatGroq)
        with patch.dict(os.environ, VOYAGER_PROVIDER="", OPENAI_API_KEY=""):
            self.assertIsInstance(make_model(), FallbackModel)
        with patch.dict(os.environ, VOYAGER_PROVIDER="invalid"):
            with self.assertRaises(ValueError):
                make_model()
        self.send.assert_not_called()

    def test_openai_wire_format_for_all_engines(self):
        def respond(request, **kwargs):
            self.assertEqual(request.url.path, "/v1/chat/completions")
            self.assertEqual(request.headers["authorization"], "Bearer synthetic-openai")
            body = json.loads(request.content)
            self.assertEqual(body["model"], DEFAULT_OPENAI_MODEL)
            self.assertFalse(body["store"])
            self.assertNotIn("synthetic-groq", str(body))
            message = {"role": "assistant", "content": "Welcome"}
            if engine in ("agent", "classic"):
                names = [t["function"]["name"] for t in body["tools"]]
                self.assertIn("search_travel", names)
                if self.send.call_count == 1:
                    message.update(content=None, tool_calls=[dict(id="edit", type="function",
                        function=(dict(name="resolve_dates", arguments=json.dumps({"value": 2})) if engine == "agent"
                                  else dict(name="update_trip", arguments=json.dumps({"destination": "Lisbon"}))))])
                else:
                    self.assertEqual(body["messages"][-1]["role"], "tool")
                    self.assertEqual(body["messages"][-1]["tool_call_id"], "edit")
            elif engine == "planner":
                schema = body["response_format"]["json_schema"]
                self.assertTrue(schema["strict"])
                self.assertEqual(schema["name"], "execution_plan")
                data = dict.fromkeys(schema["schema"]["properties"])
                data.update(objective="answer", reply="Welcome")
                message["content"] = json.dumps(data)
            else:
                self.assertEqual(body["response_format"]["type"], "json_schema")
                message["content"] = json.dumps(dict(action="chat", sections=[], reply="Welcome"))
            return httpx.Response(200, request=request, json=dict(id="chatcmpl-offline", created=1,
                object="chat.completion", model=body["model"], choices=[dict(index=0, message=message,
                finish_reason="tool_calls" if "tool_calls" in message else "stop")]))

        self.send.side_effect = respond
        for engine in ("agent", "classic", "legacy", "planner"):
            self.send.reset_mock()
            with self.subTest(engine=engine), TestClient(create_app(engine=engine, database=":memory:")) as client:
                r = client.post("/chat", headers=self.headers, json=self.payload)
                self.assertEqual(r.status_code, 200, r.text)
                self.assertIn("Welcome", r.json()["reply"])
                if engine == "agent":
                    self.assertIsNone(r.json()["trip"])
                    self.assertIn("resolved", json.loads(self.send.call_args.args[0].content)["messages"][-1]["content"])
                if engine == "classic":
                    self.assertEqual(r.json()["trip"]["destination"], "Lisbon")

    def test_openai_errors_do_not_leak_credentials_or_retry_empty_credit(self):
        for status, code, result, expected in (
                (429, "credit_balance_exhausted", 402, "credits"),
                (429, "insufficient_quota", 402, "credits"),
                (429, "rate_limit_exceeded", 429, "rate limit"),
                (401, "invalid_api_key", 502, "OPENAI_API_KEY"),
                (404, "model_not_found", 502, "OpenAI model")):
            def fail(request, **kwargs):
                return httpx.Response(status, request=request,
                    headers={"Retry-After": "1"} if result == 402 else {},
                    json={"error": {"code": code, "message": "private diagnostic"}})
            self.send.reset_mock()
            self.send.side_effect = fail
            with self.subTest(code=code), TestClient(create_app(engine="agent", database=":memory:")) as client:
                r = client.post("/chat", headers=self.headers, json=self.payload)
                self.assertEqual(r.status_code, result, r.text)
                self.assertIn(expected, r.text)
                self.assertNotIn("private diagnostic", r.text)
                self.send.assert_called_once()

    def test_groq_specialist_wire_format(self):
        from evaluation.benchmark import offline
        bodies = []
        brief = "DEL to JAI, one adult, economy on 2027-01-09"
        def respond(request, **kwargs):
            body = json.loads(request.content)
            bodies.append(body)
            message = {"role": "assistant", "content": "Verified fares."}
            steps = [("travel_tool", {"flight_task": brief}), ("search_flights", {
                "adults": 1, "origin": "DEL", "destination": "JAI", "departure_date": "2027-01-09"})]
            if len(bodies) <= 2:
                name, args = steps[len(bodies)-1]
                message.update(content=None, tool_calls=[dict(id="call" + str(len(bodies)), type="function",
                               function=dict(name=name, arguments=json.dumps(args)))])
            return httpx.Response(200, request=request, json=dict(id="chatcmpl-offline", created=1,
                object="chat.completion", model=body["model"], choices=[dict(index=0, message=message,
                finish_reason="tool_calls" if "tool_calls" in message else "stop")]))
        self.send.side_effect = respond
        with patch.dict(os.environ, VOYAGER_PROVIDER="groq"), offline(
                model=make_model(agent=True), engine="specialists") as (client, provider):
            response = client.post("/chat", headers=self.headers, json=dict(self.payload, prompt="Only a flight please"))
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["completion"]["status"], "complete", response.text)
            self.assertEqual(len(provider.calls), 1)
        self.assertEqual(len(bodies), 4)
        self.assertEqual(bodies[1]["messages"][-1]["content"], brief)
        self.assertNotIn("Only a flight please", str(bodies[1]))
        self.assertEqual(bodies[2]["messages"][-1]["tool_call_id"], "call2")
        self.assertEqual(bodies[3]["messages"][-1]["tool_call_id"], "call1")
        self.assertEqual({t["function"]["name"] for t in bodies[1]["tools"]},
                         {"resolve_locations", "calculate_budget", "query_results", "resolve_dates", "search_flights"})
        self.assertNotIn("search_flights", str(bodies[0]["tools"]))
