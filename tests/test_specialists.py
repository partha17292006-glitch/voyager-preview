"""Exercise real delegation, providers and streaming with offline model transcripts."""
import json
import os
import secrets
import unittest
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

import httpx
from groq import RateLimitError
from langchain_core.messages import AIMessage, ToolMessage
from pydantic import ValidationError

from evaluation.benchmark import offline
from tools.specialists import TravelTask, specialist_registry


def call(*pairs):
    return AIMessage(content="", tool_calls=[dict(name=name, id=str(uuid4()), args=args) for name, args in pairs])


FLIGHT = dict(origin="DEL", destination="JAI", adults=1, departure_date="2027-01-09", cabin="economy")
HOTEL = dict(city="Jaipur", adults=1, check_in="2027-01-09", nights=3)
ACTIVITY = dict(destination="Jaipur", days=4, start_date="2027-01-09", preferences="Art")
TASKS = dict(flight_task="Find Delhi to Jaipur economy for one on 9 January 2027.",
             hotel_task="Choose a Jaipur stay for one for three nights from 9 January 2027.",
             itinerary_task="Four days of art in Jaipur from 9 January 2027.")


def limited():
    response = httpx.Response(429, request=httpx.Request("POST", "https://example.com"))
    raise RateLimitError("Quota", response=response, body={})


class Script:
    def __init__(self):
        self.calls = []
        self.outputs = {}
        self.tasks = TASKS.copy()
        self.search = {"flight": FLIGHT, "hotel": HOTEL, "activity": ACTIVITY}
        self.fail = None
        self.barrier = None
        self.show = False
        self.overlap = False

    def bind_tools(self, definitions):
        return self

    def invoke(self, messages):
        text = messages[0].content
        role = next((k for k, label in [("flight", "flight specialist"), ("hotel", "accommodation specialist"),
                    ("activity", "activity and itinerary specialist")] if label in text.splitlines()[0]), "supervisor")
        self.calls.append((role, list(messages)))
        results = [json.loads(m.content) for m in messages if isinstance(m, ToolMessage)]
        if not results:
            if role == "supervisor":
                return call(("travel_tool", self.tasks))
            if self.barrier:
                self.barrier.wait(timeout=4)
            if self.search[role] is None:
                return AIMessage(content="Which date?")
            name = {"flight": "search_flights", "hotel": "search_hotels", "activity": "search_activities"}[role]
            if self.overlap and role == "flight":
                return call((name, dict(self.search[role], nonstop=True)), (name, self.search[role]))
            return call((name, self.search[role]))
        self.outputs[role] = results[0]
        if self.fail == role:
            limited()
        if role == "supervisor" and self.show and len(results) == 1:
            return call(("present_results", {"dataset_id": results[0]["data"]["coordination"]["data"]["dataset_id"]}))
        return AIMessage(content="Verified results.")


class SpecialistTests(unittest.TestCase):
    def setUp(self):
        self.model = Script()
        self.client, self.provider = self.enterContext(offline(model=self.model, engine="specialists"))
        self.headers = {"Authorization": "Bearer " + secrets.token_urlsafe(32)}
        self.thread = str(uuid4())

    def turn(self, prompt="Plan a trip"):
        response = self.client.post("/chat/stream", json=dict(thread_id=self.thread, turn_id=str(uuid4()), prompt=prompt),
                                    headers=self.headers)
        self.frames = [json.loads(line) for line in response.iter_lines()]
        self.assertEqual(self.frames[-1]["type"], "result", self.frames[-1])
        return self.frames[-1]["response"]

    def test_registry(self):
        self.assertEqual(self.client.get("/health").json()["engine"], "specialists")
        self.assertEqual({s["function"]["name"] for s in specialist_registry().definitions},
                         {"travel_tool", "resolve_dates", "resolve_locations", "query_results",
                          "calculate_budget", "present_results", "retrieve_memory"})
        for args in ({}, {"hotel_task": "  "}, {"extra": "x"}):
            with self.assertRaises(ValidationError):
                TravelTask.model_validate(args, extra="forbid")

    def test_four_dates_overlap_and_boundary(self):
        brief = "BBI to DEL for two adults Dec 29 through Jan 1. Prefer nonstop unless saving over INR 2000 each."
        self.model.tasks = dict(flight_task=brief)
        dates = ["2026-12-29", "2026-12-30", "2026-12-31", "2027-01-01"]
        self.model.search["flight"] = dict(origin="BBI", destination="DEL", adults=2, departure_dates=dates,
                                           cabin="economy", savings_per_person=2000, nonstop=False)
        self.model.overlap = True
        gate = Barrier(4)
        def search(params):
            gate.wait(timeout=4)
            result = self.provider.search(params)
            result["best_flights"][0]["price"] = 7500 + dates.index(params["outbound_date"])
            return result
        with patch("providers.serp_flight.serp_search", search):
            data = self.turn("bhubneshwar se delhi jaana hai with my friend, prefer direct unless saving over 2000")
        self.assertEqual(data["completion"]["status"], "complete", self.model.outputs)
        self.assertEqual(len(self.provider.calls), 4)
        self.assertEqual({p["outbound_date"] for _,p in self.provider.calls}, set(dates))
        self.assertFalse(any("stops" in p for _,p in self.provider.calls))
        self.assertEqual([k for k,_ in self.model.calls], ["supervisor","flight","flight","supervisor"])
        self.assertEqual(self.model.calls[1][1][-1].content, brief)
        rows = self.model.outputs["supervisor"]["data"]["services"]["flight"]["data"]["coverage"]
        self.assertEqual([r["qualifies"] for r in rows], [False, True, True, True])
        self.assertEqual(rows[0]["saving_per_person"], 2000)
        self.assertEqual(len([e for e in self.frames if e.get("kind") == "model_attempt" and e["status"]=="done"]),4)

    def test_all_three_concurrent_and_comparison(self):
        self.model.barrier = Barrier(3)
        self.model.show = True
        data = self.turn()
        self.assertEqual(data["completion"]["status"], "complete", self.model.outputs)
        self.assertTrue(data["comparison"]["plans"])
        self.assertEqual(len(self.provider.calls), 3)
        branches = [e for e in self.frames if e.get("kind")=="specialist" and e["status"]=="running"]
        self.assertEqual(len({e["node"] for e in branches}), 3)
        self.assertEqual(len({e["parent"] for e in branches}), 1)
        self.assertEqual(len([e for e in self.frames if e.get("kind")=="model" and e["status"]=="done"]),9)

    def test_two_services_and_provider_failure(self):
        self.model.tasks.pop("itinerary_task")
        self.provider.fault = "hotel"
        data = self.turn("Flight and hotel only")
        self.assertEqual(data["completion"]["status"], "partial")
        self.assertEqual({k for k,_ in self.provider.calls}, {"flight","hotel"})
        self.assertNotIn("activity", self.model.outputs)
        self.assertIn("dataset_id", self.model.outputs["supervisor"]["data"]["services"]["flight"]["data"])

    def test_itinerary_alone_and_reuse(self):
        self.model.tasks = dict(itinerary_task=TASKS["itinerary_task"])
        for text in ("plan my jaipur days", "wahi itinerary dobara dikhao"):
            self.assertEqual(self.turn(text)["completion"]["status"], "complete")
        self.assertEqual(len(self.provider.calls), 1)
        self.assertEqual(self.model.outputs["activity"]["data"]["draft"]["days"], 4)

    def test_missing_information_stops_batch(self):
        self.model.search["hotel"] = None
        data = self.turn()
        self.assertEqual(self.provider.calls, [])
        self.assertEqual(data["completion"]["status"], "needs_input")

    def test_fallback_and_isolation(self):
        self.model.tasks = dict(hotel_task=TASKS["hotel_task"])
        self.model.fail = "supervisor"
        data = self.turn("luxirious hotels")
        self.assertEqual(data["completion"]["status"], "partial")
        self.assertTrue(data["sections"][0]["options"])
        self.assertIn("rate limit", data["reply"])
        self.model.fail = None
        self.turn("same again")
        self.assertEqual(len(self.provider.calls),1)
        self.headers = {"Authorization":"Bearer " + secrets.token_urlsafe(32)}
        self.turn("same request, different user")
        self.assertEqual(len(self.provider.calls),2)

    def test_specialist_limited_and_strict_nonstop(self):
        self.model.tasks = dict(flight_task="Direct flights only from DEL to JAI for one, Jan 9 2027")
        self.model.search["flight"] = dict(FLIGHT, nonstop=True)
        self.model.fail = "flight"
        data = self.turn()
        self.assertEqual(data["completion"]["status"], "partial")
        self.assertTrue(data["sections"][0]["options"])
        self.assertTrue(all(o["stops"]==0 for o in data["sections"][0]["options"]))
        self.assertEqual(self.provider.calls[0][1]["stops"],1)

    def test_allowance_and_redaction(self):
        self.model.tasks = dict(flight_task="Look for flights. token=neverprintme")
        self.model.search["flight"] = dict(origin="DEL", destination="JAI", adults=1, departure_dates=[3,4,5])
        with patch.dict(os.environ, {"FLIGHT_SEARCH_LIMIT":"2"}):
            data = self.turn()
        self.assertEqual(data["completion"]["status"], "partial")
        self.assertEqual(len(self.provider.calls),2)
        self.assertNotIn("neverprintme",str(self.frames))
        self.assertIn("resource_limit",str(self.model.outputs["supervisor"]))

    def test_previous_quotes_plus_new_activity(self):
        self.model.tasks.pop("itinerary_task")
        self.turn("DEL to Jaipur 9 January, hotel for three nights, solo")
        sources = self.model.outputs["supervisor"]["data"]["services"]
        refs = {k + "_dataset": v["data"]["dataset_id"] for k,v in sources.items()}
        self.model.tasks = dict(itinerary_task=TASKS["itinerary_task"] + str(refs))
        self.model.search["activity"] = dict(ACTIVITY, **refs, budget=50000, budget_basis="group", budget_mode="strict")
        self.model.show = True
        data = self.turn("Now make it a full plan with art and a firm 50k total cap")
        self.assertTrue(data["comparison"]["plans"])
        self.assertTrue(all(p["high_minor"] <= 5000000 for p in data["comparison"]["plans"]))
        self.assertEqual(len(self.provider.calls),3)

    def test_invalid_sibling_blocks_provider_work(self):
        self.model.search["hotel"] = dict(HOTEL, check_in="2027-02-30")
        self.assertEqual(self.turn()["completion"]["status"], "needs_input")
        self.assertFalse(self.provider.calls)

    def test_separate_date_calls_are_coalesced(self):
        from tools.specialists import search_calls
        pairs = [("search_flights", dict(FLIGHT, departure_date=i)) for i in [7,8,9,10]]
        original = call(*pairs).tool_calls
        merged = search_calls(original, "flight")
        self.assertEqual([c["id"] for c in merged],[c["id"] for c in original])
        self.assertEqual([c["args"]["departure_dates"] for c in merged], [[7,8,9,10]]*4)
        self.assertIn("departure_date",original[0]["args"])

    def test_small_model_preview_keeps_evidence(self):
        self.model.tasks = dict(flight_task="Compare four economy fares from DEL to JAI.")
        self.model.search["flight"] = dict(origin="DEL", destination="JAI", adults=1, departure_dates=[3,4,5,6])
        self.provider.fault = "many"
        with patch.dict(os.environ, {"TOOL_RESULT_CHARS":"1200", "TOOL_RESULT_LIMIT":"1"}):
            self.turn()
        report = self.model.outputs["supervisor"]["data"]["services"]["flight"]
        self.assertEqual(len(report["data"]["dataset_ids"]),4)
        self.assertEqual(report["count"],192)
        self.assertNotIn("error", self.model.outputs["flight"])

    def test_round_limit_uses_saved_evidence(self):
        self.model.tasks = dict(hotel_task=TASKS["hotel_task"])
        original = self.model.invoke
        def repeat(messages):
            reply = original(messages)
            if "accommodation specialist" in messages[0].content:
                return call(("search_hotels", HOTEL))
            return reply
        self.model.invoke = repeat
        data = self.turn()
        self.assertEqual(data["completion"]["status"],"partial")
        self.assertEqual(sum(k=="hotel" for k,_ in self.model.calls),3)
        self.assertEqual(len(self.provider.calls),1)
        self.assertTrue(data["sections"][0]["options"])
