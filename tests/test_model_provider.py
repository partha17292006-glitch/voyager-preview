"""Run the installed OpenAI adapter against a local HTTP stub, without using API credits."""
import json
import os
import secrets
import unittest
from unittest.mock import patch
from uuid import uuid4

import groq
import httpx
from fastapi.testclient import TestClient
from pydantic import BaseModel
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_groq import ChatGroq
from langchain_openai import ChatOpenAI

from config.models import DEFAULT_OPENAI_MODEL, FallbackModel, make_model
from core.supervisor import invoke_model
from main import create_app


class ModelProviderTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "VOYAGER_PROVIDER": "openai", "OPENAI_API_KEY": "synthetic-openai",
            "GROQ_API_KEY": "synthetic-groq", "OPENAI_MODEL": "",
            "NVIDIA_API_KEY": "", "NVIDIA_MODEL": "", "GROQ_FALLBACK_MODEL": "openai/gpt-oss-20b",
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


NVIDIA_HOST = "integrate.api.nvidia.com"
NVIDIA_MODEL = "nvidia/nemotron-3.5-super-vl-120b-a12b"
TOOL = {"type": "function", "function": {"name": "lookup", "description": "Look up.",
                                         "parameters": {"type": "object", "properties": {}}}}


class Answer(BaseModel):
    city: str


def completion(request, content="Welcome", tool=None):
    message = {"role": "assistant", "content": None if tool else content}
    if tool:
        message["tool_calls"] = [dict(id="call1", type="function",
                                      function=dict(name=tool[0], arguments=json.dumps(tool[1])))]
    return httpx.Response(200, request=request, json=dict(id="chatcmpl-offline", created=1,
        object="chat.completion", model=json.loads(request.content)["model"],
        choices=[dict(index=0, message=message, finish_reason="tool_calls" if tool else "stop")]))


def failed(request, status, code="private-code", **headers):
    return httpx.Response(status, request=request, headers=headers,
                          json={"error": {"code": code, "message": "private diagnostic"}})


class NvidiaFallbackTests(unittest.TestCase):
    """Groq and NVIDIA are both faked at the HTTP transport, so no request leaves the computer."""

    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "VOYAGER_PROVIDER": "groq", "GROQ_API_KEY": "synthetic-groq", "OPENAI_API_KEY": "",
            "NVIDIA_API_KEY": "synthetic-nvidia", "NVIDIA_MODEL": "", "GROQ_MODEL": "",
            "GROQ_REASONING_EFFORT": "low", "GROQ_FALLBACK_MODEL": "openai/gpt-oss-20b",
            "LANGSMITH_TRACING": "false", "LANGCHAIN_TRACING_V2": "false",
        }))
        self.headers = {"Authorization": "Bearer " + secrets.token_urlsafe(32)}
        self.payload = dict(thread_id=str(uuid4()), turn_id=str(uuid4()), prompt="Hi")
        self.send = self.enterContext(patch.object(httpx.HTTPTransport, "handle_request"))
        self.sent = []
        self.groq = lambda request: failed(request, 429, **{"Retry-After": "1800"})
        self.nvidia = completion

        def respond(request, **kwargs):
            self.sent.append(request)
            return (self.nvidia if request.url.host == NVIDIA_HOST else self.groq)(request)
        self.send.side_effect = respond

    def hosts(self):
        return ["nvidia" if r.url.host == NVIDIA_HOST else "groq" for r in self.sent]

    def test_a_groq_limit_sends_the_same_request_to_nvidia_and_later_returns(self):
        clock = self.enterContext(patch("config.models.monotonic", return_value=1000.0))
        model = make_model(agent=True)
        bound = model.bind_tools([TOOL], tool_choice="none")
        self.assertEqual(bound.invoke("Hi").content, "Welcome")
        self.assertEqual(self.hosts(), ["groq", "nvidia"])
        groq_body, body = (json.loads(r.content) for r in self.sent)
        self.assertEqual(str(self.sent[1].url), "https://integrate.api.nvidia.com/v1/chat/completions")
        self.assertEqual(self.sent[1].headers["authorization"], "Bearer synthetic-nvidia")
        self.assertEqual((body["model"], body["temperature"]), (NVIDIA_MODEL, 0))
        for key in ("messages", "tools", "tool_choice"):
            self.assertEqual(body[key], groq_body[key], key)
        self.assertEqual(body["tool_choice"], "none")
        self.assertNotIn("reasoning_effort", body)
        model.invoke("Again")  # another binding shares the switch
        self.assertEqual(self.hosts()[2:], ["nvidia"])
        clock.return_value += 1801
        self.groq = completion
        bound.invoke("Later")
        self.assertEqual(self.hosts()[3:], ["groq"])

    def test_selection_of_the_fallback(self):
        model = make_model(agent=True)
        self.assertEqual(model.fallback.model_name, NVIDIA_MODEL)
        self.assertEqual((model.fallback.max_retries, model.fallback.use_responses_api), (0, False))
        with patch.dict(os.environ, NVIDIA_MODEL="nvidia/newer"):
            self.assertEqual(make_model().fallback.model_name, "nvidia/newer")
        with patch.dict(os.environ, GROQ_MODEL="openai/gpt-oss-20b"):
            self.assertEqual(make_model().fallback.model_name, NVIDIA_MODEL)
        with patch.dict(os.environ, NVIDIA_API_KEY=""):
            self.assertEqual(make_model().fallback.model_name, "openai/gpt-oss-20b")
        for off in ("off", "none", ""):
            with self.subTest(off=off), patch.dict(os.environ, GROQ_FALLBACK_MODEL=off):
                self.assertIsInstance(make_model(), ChatGroq)
        with patch.dict(os.environ, VOYAGER_PROVIDER="openai", OPENAI_API_KEY="synthetic-openai"):
            self.assertIsInstance(make_model(), ChatOpenAI)
            self.assertEqual(make_model().model_name, DEFAULT_OPENAI_MODEL)

    def test_openai_environment_never_reaches_nvidia(self):
        leaks = {name: "https://leak.invalid/v1" for name in ("OPENAI_BASE_URL", "OPENAI_API_BASE")}
        leaks.update({name: "leak" for name in ("OPENAI_API_KEY", "OPENAI_ADMIN_KEY", "OPENAI_ORG_ID",
                      "OPENAI_ORGANIZATION", "OPENAI_PROJECT", "OPENAI_PROJECT_ID")})
        leaks["OPENAI_CUSTOM_HEADERS"] = "X-Private: leak"
        with patch.dict(os.environ, leaks):
            make_model().invoke("Hi")
        request = self.sent[-1]
        self.assertEqual(request.url.host, NVIDIA_HOST)
        self.assertEqual(request.headers["authorization"], "Bearer synthetic-nvidia")
        self.assertNotIn("leak", str(dict(request.headers)) + request.content.decode())
        for name in ("openai-organization", "openai-project"):
            self.assertNotIn(name, request.headers)

    def test_structured_output_and_bound_timeouts_reach_nvidia(self):
        self.nvidia = lambda request: completion(request, json.dumps({"city": "Delhi"}))
        model = make_model()
        structured = model.with_structured_output(Answer, method="json_schema")
        self.assertEqual(structured.invoke("Where?"), Answer(city="Delhi"))
        self.assertEqual(json.loads(self.sent[-1].content)["response_format"]["type"], "json_schema")
        self.assertEqual(self.sent[-1].extensions["timeout"]["read"], 30)
        model.bind(timeout=5).invoke("Hi")
        self.assertEqual(self.sent[-1].extensions["timeout"]["read"], 5)
        model.bind(response_format={"type": "json_object"}).invoke("Hi")
        self.assertEqual(json.loads(self.sent[-1].content)["response_format"], {"type": "json_object"})

    def test_an_nvidia_failure_reads_as_the_groq_limit(self):
        def stall(request):
            raise httpx.ReadTimeout("private diagnostic", request=request)
        failures = {
            "quota": lambda r: failed(r, 429, "insufficient_quota"),
            "key": lambda r: failed(r, 401),
            "credits": lambda r: failed(r, 402),
            "request": lambda r: failed(r, 400),
            "server": lambda r: failed(r, 500),
            "timeout": stall,
        }
        for engine in ("agent", "assistant"):
            for name, failure in failures.items():
                self.nvidia = failure
                self.sent.clear()
                with self.subTest(engine=engine, failure=name), self.assertLogs("config.models") as logs, \
                        TestClient(create_app(engine=engine, database=":memory:")) as client:
                    r = client.post("/chat", headers=self.headers, json=dict(self.payload, turn_id=str(uuid4()),
                                                                             thread_id=str(uuid4())))
                    self.assertEqual(r.status_code, 429, r.text)
                    self.assertIn("Groq rate limit reached", r.json()["detail"])
                    for private in ("OpenAI", "billing", "synthetic-nvidia", "private"):
                        self.assertNotIn(private, r.text)
                        self.assertNotIn(private, str(logs.output))
                    self.assertEqual(self.hosts(), ["groq", "nvidia", "groq"])

    def test_the_small_groq_model_answers_when_nvidia_fails(self):
        def groq_api(request):
            small = json.loads(request.content)["model"] == "openai/gpt-oss-20b"
            return completion(request) if small else failed(request, 429, **{"Retry-After": "1800"})

        self.groq, self.nvidia = groq_api, lambda request: failed(request, 500)
        bound = make_model().bind_tools([TOOL])
        with self.assertLogs("config.models"):
            self.assertEqual(bound.invoke("Hi").content, "Welcome")
        self.assertIn("tools", json.loads(self.sent[-1].content))
        self.assertEqual(self.hosts(), ["groq", "nvidia", "groq"])

    def test_a_short_limit_is_still_waited_for_when_nvidia_fails(self):
        clock = self.enterContext(patch("config.models.monotonic", return_value=1000.0))
        self.groq = lambda request: failed(request, 429, **{"Retry-After": "2"})
        self.nvidia = lambda request: failed(request, 500)
        model = make_model()
        for _ in range(2):  # the second call skips Groq, and still reports its limit
            with self.assertLogs("config.models"), self.assertRaises(groq.RateLimitError) as caught:
                model.invoke("Hi")
            self.assertEqual(caught.exception.response.headers["Retry-After"], "2")
        clock.return_value += 3
        self.groq = completion
        self.assertEqual(model.invoke("Hi").content, "Welcome")
        self.assertEqual(self.hosts(), ["groq", "nvidia", "groq", "nvidia", "groq", "groq"])

    def test_a_rejected_tool_request_is_corrected_once(self):
        def reject_once(request):
            if self.hosts().count("nvidia") == 1:
                return failed(request, 400, "tool_use_failed")
            return completion(request)
        self.nvidia = reject_once
        bound = make_model().bind_tools([TOOL])
        self.assertEqual(invoke_model(bound, [SystemMessage("rules"), HumanMessage("Hi")]).content, "Welcome")
        self.assertIn("Tool request rejected", json.loads(self.sent[-1].content)["messages"][0]["content"])

    def test_a_whole_assistant_turn_completes_on_nvidia(self):
        from evaluation.benchmark import offline

        def answer(request):
            if self.hosts().count("nvidia") == 1:
                return completion(request, tool=("assist", {"calls": []}))
            return completion(request, "A stop between flights.")
        self.nvidia = answer
        with patch("assistant.dispatch.Turn.batch", return_value={"results": []}) as batch, \
                offline(model=make_model(agent=True), engine="assistant") as (client, _):
            r = client.post("/chat", headers=self.headers, json=self.payload)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["reply"], "A stop between flights.")
        batch.assert_called_once()
        self.assertEqual(self.hosts(), ["groq", "nvidia", "nvidia"])
        self.assertEqual(json.loads(self.sent[-1].content)["messages"][-1]["tool_call_id"], "call1")
