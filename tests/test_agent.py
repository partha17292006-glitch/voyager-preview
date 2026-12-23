import json
import secrets
import tempfile
import unittest
from pathlib import Path
from threading import Barrier
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.checkpoint.sqlite import SqliteSaver

from core.graph import build_supervisor
from core.registry import Registry, Tool
from core.supervisor import MAX_ROUNDS, STOP
from evaluation.agent_demo import ScriptedModel, SignalInput, SignalOutput, demo_registry
from evaluation.benchmark import offline
from evaluation.scenarios import scenarios
from main import create_app
from memory.database import initialize
from memory.repository import History
from schemas.planner import ChatResponse


def call(ident, channel="north", name="read_test_signal", **extra):
    return {"name":name, "id":ident, "args":{"channel":channel, **extra}}


def registry(handler):
    return Registry([Tool("read_test_signal", "Test only", SignalInput, SignalOutput, handler, parallel_safe=True)])


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.headers = {"Authorization":"Bearer "+secrets.token_urlsafe(32)}
        self.payload = {"prompt":"Try the test tools", "thread_id":str(uuid4()), "turn_id":str(uuid4())}

    def test_dynamic_graph_stream_replay_and_form(self):
        model = ScriptedModel()
        app = create_app(model=model, database=":memory:", engine="agent", registry=demo_registry())
        with TestClient(app) as client:
            r = client.post("/chat/stream", headers=self.headers, json=self.payload)
            events = [json.loads(line) for line in r.iter_lines()]
            self.assertEqual(events[-1]["type"], "result")
            self.assertIn("47", events[-1]["response"]["reply"])
            self.assertEqual(sum(e.get("kind")=="model" and e["status"]=="done" for e in events), 2)
            self.assertEqual(sum(e.get("kind")=="tool" and e["status"]=="done" for e in events), 2)
            self.assertFalse(any(e.get("kind")=="agent" for e in events))
            replay = client.post("/chat", json=self.payload, headers=self.headers)
            self.assertEqual(replay.json(), events[-1]["response"])
            form = {"thread_id":self.payload["thread_id"], "turn_id":str(uuid4()),
                    "search":{"sections":["flight"],"changes":{"origin":"Delhi"}}}
            reply = client.post("/chat", json=form, headers=self.headers).json()
            self.assertIn("Where would you like to go", reply["reply"])

    def test_context_is_bounded_and_direct_answers_use_no_tools(self):
        model = Mock()
        model.invoke.return_value = AIMessage(content="Tell me more.")
        with TestClient(create_app(model=model, database=":memory:", engine="agent", registry=Registry())) as client:
            for _ in range(6):
                response = client.post("/chat", headers=self.headers,json=dict(self.payload,turn_id=str(uuid4())))
                self.assertEqual(response.json()["reply"], "Tell me more.")
            self.assertLessEqual(len(model.invoke.call_args.args[0]), 8)
            model.bind_tools.assert_not_called()

    def test_parallel_reads_preserve_correspondence(self):
        barrier = Barrier(2)
        def handler(args, context):
            barrier.wait(timeout=3)
            return SignalOutput(reading=10 if args.channel=="north" else 20)
        replies, _ = registry(handler).execute([call("a"),call("b","south")], None, {}, 1)
        self.assertEqual([(m.tool_call_id,json.loads(m.content)["reading"]) for m in replies],[("a",10),("b",20)])

    def test_invalid_extra_unknown_and_duplicates(self):
        handler = Mock(return_value=SignalOutput(reading=7))
        tools = registry(handler)
        results, cache = tools.execute([call("1","bad"),call("2",thread_key="other"),call("3",name="unknown")],None,{},1)
        self.assertTrue(all("error" in json.loads(m.content) for m in results))
        handler.assert_not_called()
        duplicates, cache = tools.execute([call("4"),call("5")],None,cache,2)
        third, _ = tools.execute([call("6")],None,cache,3)
        self.assertEqual(duplicates[1].content,third[0].content)
        handler.assert_called_once()

    def test_failure_is_safe_and_model_can_recover(self):
        handler = Mock(side_effect=RuntimeError("private debugging information"))
        model = Mock()
        model.bind_tools.return_value = model
        model.invoke.side_effect = [AIMessage(content="",tool_calls=[call("a")]), AIMessage(content="Unable to check.")]
        result = build_supervisor(model, registry(handler)).invoke({"messages":[], "context":None})
        self.assertEqual(result["answer"],"Unable to check.")
        message = model.invoke.call_args.args[0][-1]
        self.assertIsInstance(message,ToolMessage)
        self.assertIn("error",message.content)
        self.assertNotIn("private",message.content)

    def test_round_limit_bounds_repeated_calls(self):
        model = Mock()
        model.bind_tools.return_value = model
        model.invoke.side_effect = [AIMessage(content="",tool_calls=[call(str(i))]) for i in range(MAX_ROUNDS)]
        result = build_supervisor(model,demo_registry()).invoke({"messages":[], "context":None})
        self.assertEqual(result["answer"],STOP)
        self.assertEqual(model.invoke.call_count,MAX_ROUNDS)
        self.assertEqual(len(result["cache"]),1)

    def test_invalid_engine_does_not_silently_change_planner(self):
        with self.assertRaises(ValueError), TestClient(create_app(model=Mock(),engine="invalid",database=":memory:")):
            pass


class HistoryTests(unittest.TestCase):
    def test_storage_survives_reopen_and_restricts_scope(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory)/"test.sqlite")
            with SqliteSaver.from_conn_string(path) as db:
                initialize(db)
                scope = History(db,"first","trip")
                for i in range(8):
                    scope.append(str(i),ChatResponse(reply="not stored"),flight="selected")
                scope.append("7",ChatResponse(reply="duplicate"),flight="replacement")
            with SqliteSaver.from_conn_string(path) as db:
                initialize(db)
                first = History(db,"first","trip")
                newest = first.page(limit=3)
                self.assertEqual([r.turn_id for r in newest],["7","6","5"])
                self.assertEqual(newest[0].evidence.selected_flight_id,"selected")
                self.assertEqual(len(first.page(before=newest[-1].seq)),5)
                self.assertEqual(History(db,"second","trip").page(),[])
                self.assertEqual(History(db,"first","different").page(),[])

    def test_search_snapshots_keep_cabin_changes_and_remaining_results(self):
        cases = {x.name:x for x in scenarios()}
        thread = str(uuid4())
        headers = {"Authorization":"Bearer "+secrets.token_urlsafe(32)}
        captured = []
        append = History.append
        def observe(history,*args):
            append(history,*args)
            captured.append(history)
        with offline() as (client,provider), patch.object(History,"append",observe):
            for name in ("gateways","business","economy"):
                case = cases[name]
                payload = {"thread_id":thread,"turn_id":str(uuid4()),"search":{"sections":case.sections,"changes":case.changes}}
                self.assertEqual(client.post("/chat",headers=headers,json=payload).status_code,200)
                client.post("/chat",headers=headers,json=payload)
            records = captured[-1].page()
            self.assertEqual(len(records),3)
            self.assertEqual([r.evidence.trip.cabin for r in records[:2]],["economy","business"])
            self.assertEqual(len(records[-1].evidence.shown[0].options),3)
            self.assertGreater(len(records[-1].evidence.remaining_flights),0)
            self.assertTrue(records[-1].evidence.shown[0].fetched_at)
