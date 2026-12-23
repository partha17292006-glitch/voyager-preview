"""Offline HTTP regressions using the production registry and simulated travel providers."""
import json
import secrets
import unittest
from threading import Barrier
from unittest.mock import Mock, patch
from uuid import uuid4

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from core.prompts import CHAT
from evaluation.benchmark import offline
from tools.chat import chat_registry

FLIGHT = dict(service="flight", origin="DEL", destination="JAI", adults=1, departure_date="2027-01-09")
HOTEL = dict(service="hotel", city="Jaipur", adults=1, check_in="2027-01-09", nights=3)
VISITS = dict(service="activity", destination="Jaipur", start_date="2027-01-09", days=4, preferences="Art")


def calls(*specs):
    return AIMessage(content="", tool_calls=[dict(id=str(uuid4()), name=name, args=args) for name, args in specs])


def search(*requests):
    return calls(("search_travel", dict(requests=list(requests))))


def report(messages):
    return json.loads(messages[-1].content)


def datasets(messages):
    return {p["data"]["section"]: p["data"]["dataset_id"]
            for p in report(messages)["data"]["services"].values()}


class ChatTests(unittest.TestCase):
    def setUp(self):
        self.model = Mock()
        self.model.bind_tools.return_value = self.model
        self.client, self.provider = self.enterContext(offline(model=self.model, engine="agent"))
        self.headers = {"Authorization": "Bearer " + secrets.token_urlsafe(32)}
        self.thread = str(uuid4())

    def turn(self, prompt, *responses):
        self.provider.calls.clear()
        self.model.invoke.reset_mock()
        replies = iter(responses)
        def respond(messages):
            value = next(replies)
            if callable(value):
                return value(messages)
            return AIMessage(content=value) if isinstance(value, str) else value
        self.model.invoke.side_effect = respond
        response = self.client.post("/chat/stream", headers=self.headers,
            json=dict(thread_id=self.thread, turn_id=str(uuid4()), prompt=prompt))
        self.frames = [json.loads(line) for line in response.iter_lines()]
        self.assertEqual(self.frames[-1]["type"], "result", self.frames[-1])
        self.messages = self.model.invoke.call_args.args[0]
        self.reports = [json.loads(m.content) for m in self.messages if isinstance(m, ToolMessage)]
        return self.frames[-1]["response"]

    def test_role_separation_and_independent_party(self):
        self.turn("BBI to DEL business flight for me", search(dict(FLIGHT, origin="BBI", destination="DEL",
                  cabin="business")), "Business fares for one.")
        self.turn("suggest good hotels in delhi for 2 persons. it should be luxirious",
                  "Which dates? Do you want a pool, spa or shuttle?")
        self.assertFalse(self.provider.calls)
        data = self.turn("25 dec will be check in 28 dec will be check out.i wanna luxury hotels",
            search(dict(service="hotel", city="Delhi", country="India", adults=2,
                        check_in="2026-12-25", check_out="2026-12-28", preferences="luxury")), "Results.")
        self.assertIsNone(data["trip"])
        self.assertEqual(len(self.provider.calls), 1)
        service, params = self.provider.calls[0]
        self.assertEqual((service, params["adults"], params["q"]), ("hotel", 2, "Delhi, India"))
        self.assertEqual(self.reports[0]["data"]["request"]["hotel_requirements"], [])
        self.assertTrue(any(isinstance(m, HumanMessage) and "2 persons" in m.content for m in self.messages))
        self.assertTrue(any(isinstance(m, AIMessage) and "spa" in m.content for m in self.messages))
        self.assertNotIn("update_trip", str(self.model.bind_tools.call_args))
        self.assertNotIn("requested_sections", str(self.messages))
        self.assertEqual(self.reports[0]["status"], "empty")  # simulated Jaipur coordinates

    def test_four_dates_in_parallel_business_followup_and_reuse(self):
        barrier = Barrier(4)
        def simultaneous(params):
            barrier.wait(timeout=4)
            return self.provider.search(params)
        flight = dict(service="flight", origin="BBI", destination="DEL", departure_dates=[4,5,6,7,4], adults=1)
        with patch("providers.serp_flight.serp_search", simultaneous):
            data = self.turn("4 to 7 dats later", search(flight), "Compared all four.")
        self.assertEqual(len(self.provider.calls), 4)
        dates = {"2026-12-23", "2026-12-24", "2026-12-25", "2026-12-26"}
        self.assertEqual({p["outbound_date"] for _, p in self.provider.calls}, dates)
        self.assertEqual(data["sections"], [])
        self.assertEqual(data["completion"]["status"], "complete")
        self.assertEqual(len(self.reports[0]["data"]["services"]), 4)
        self.turn("same dates business", search(dict(flight, cabin="business")), "Here.")
        self.assertEqual(len(self.provider.calls), 4)
        self.assertTrue(all(p["travel_class"] == 3 for _, p in self.provider.calls))
        self.turn("repeat", search(dict(flight, cabin="business")), "Again.")
        self.assertFalse(self.provider.calls)

    def test_mixed_batch_then_local_query_and_display(self):
        barrier = Barrier(2)
        def simultaneous(params):
            barrier.wait(timeout=4)
            return self.provider.search(params)
        def query(messages):
            self.ids = datasets(messages)
            return calls(("query_results", dict(dataset_id=self.ids["flight"], sort_by="price")))
        def present(messages):
            return calls(("present_results", dict(dataset_id=[report(messages)["data"]["dataset_id"],
                           self.ids["hotel"]], display_count=1)))
        with patch("providers.serp_flight.serp_search", simultaneous), patch("providers.serp_hotel.serp_search", simultaneous):
            data = self.turn("one of each", search(FLIGHT, dict(HOTEL, adults=2)), query, present, "Here.")
        self.assertEqual(len(self.provider.calls), 2)
        self.assertEqual([len(s["options"]) for s in data["sections"]], [1,1])
        self.assertEqual({k: p["adults"] for k,p in self.provider.calls}, {"flight":1, "hotel":2})
        self.assertEqual([s["section"] for s in data["sections"]], ["flight","hotel"])
        self.turn("all hotels", calls(("present_results", dict(dataset_id=self.ids["hotel"]))), "Here.")
        self.assertFalse(self.provider.calls)
        self.thread = str(uuid4())
        self.turn("try that id", calls(("query_results", dict(dataset_id=self.ids["hotel"]))), "Unavailable.")
        self.assertEqual(self.reports[0]["status"], "needs_input")

    def test_preflight_no_spend(self):
        for invalid in [dict(HOTEL, nights=0), dict(HOTEL, check_out="2027-01-08"),
                        dict(HOTEL, city="DEL"), dict(HOTEL, rooms=2), dict(HOTEL, cabin="economy"),
                        dict(FLIGHT, departure_date="2026-02-30"), dict(FLIGHT, destination="DEL"),
                        {k:v for k,v in HOTEL.items() if k != "adults"}]:
            with self.subTest(request=invalid):
                self.turn("both", search(FLIGHT, invalid), "Please clarify.")
                self.assertFalse(self.provider.calls)
                self.assertTrue(self.reports[0].get("error") or self.reports[0]["status"] == "needs_input")

    def test_partial_failure_keeps_other_results(self):
        self.provider.fault = "hotel"
        data = self.turn("both", search(FLIGHT, HOTEL), "Hotel unavailable.")
        self.assertEqual(data["completion"]["status"], "partial")
        self.assertEqual(self.reports[0]["status"], "partial")
        self.assertIn("dataset_id", self.reports[0]["data"]["services"]["1_flight"]["data"])

    def test_schedule_and_bundle(self):
        def build(messages):
            self.ids = datasets(messages)
            return calls(("build_itinerary", dict(activity_dataset=self.ids["activity"], hotel_dataset=self.ids["hotel"])))
        def compare(messages):
            self.assertEqual(report(messages)["data"]["days"], 4)
            self.itinerary = report(messages)["data"]["dataset_id"]
            return calls(("compare_plans", {k+"_dataset": v for k,v in self.ids.items()}))
        def display(messages):
            self.assertGreater(report(messages)["count"], 0)
            return calls(("present_results", dict(dataset_id=[self.itinerary, report(messages)["data"]["dataset_id"]])))
        data = self.turn("full plan", search(FLIGHT, HOTEL, VISITS), build, compare, display, "Done.")
        self.assertEqual(len(data["sections"][0]["days"]), 4)
        self.assertTrue(data["comparison"]["plans"])
        self.assertEqual(len(self.provider.calls), 3)

    def test_native_helpers_keep_reply_ids_and_order(self):
        request = calls(("resolve_dates", {"reference":"2027-01-31","unit":"months","value":1}),
                        ("calculate_budget", {"currency":"INR","amounts":[4,3.14]}))
        self.turn("work it out", request, "Done.")
        self.assertEqual(self.reports[0]["data"]["resolved"], "2027-02-28")
        self.assertEqual(self.reports[1]["data"]["total_minor"], 714)
        self.assertEqual([m.tool_call_id for m in self.messages if isinstance(m, ToolMessage)],
                         [c["id"] for c in request.tool_calls])
        self.assertFalse(self.provider.calls)
        self.assertEqual(len(chat_registry().definitions), 10)

    def test_two_native_search_calls_share_preflight_and_pool(self):
        def pair(other):
            return calls(("search_travel", {"requests":[FLIGHT]}), ("search_travel", {"requests":[other]}))
        self.turn("try both", pair(dict(HOTEL, rooms=4)), "Need clarification.")
        self.assertFalse(self.provider.calls)
        self.assertTrue(all(r["status"] == "needs_input" for r in self.reports))
        barrier = Barrier(2)
        def together(params):
            barrier.wait(timeout=3)
            return self.provider.search(params)
        batch = pair(HOTEL)
        with patch("providers.serp_flight.serp_search", together), patch("providers.serp_hotel.serp_search", together):
            self.turn("do both", batch, "Here.")
        self.assertEqual([r["data"]["section"] for r in self.reports], ["flight","hotel"])
        self.assertEqual([r["status"] for r in self.reports], ["ok","ok"])
        self.assertEqual([m.tool_call_id for m in self.messages if isinstance(m, ToolMessage)],
                         [c["id"] for c in batch.tool_calls])

    def test_manual_search_can_be_recalled_without_a_chat_trip(self):
        self.provider.fault = "many"
        response = self.client.post("/chat", headers=self.headers, json=dict(thread_id=self.thread, turn_id=str(uuid4()),
            search=dict(sections=["flight"], changes=dict(origin="DEL", destination="JAI",
                        departure_date="2027-01-09", cabin="business"))))
        self.assertEqual(len(response.json()["sections"][0]["options"]), 3)
        def show(messages):
            key = report(messages)["data"]["rows"][0]["dataset_id"]
            return calls(("present_results", dict(dataset_id=key)))
        data = self.turn("show all", calls(("retrieve_memory", dict(kind="datasets"))), show, "All fares.")
        self.assertFalse(self.provider.calls)
        self.assertEqual(len(data["sections"][0]["options"]), 15)
        self.assertIsNone(data["trip"])

    def test_lookup_limit_and_failed_synthesis(self):
        self.turn("many", search(HOTEL, dict(HOTEL, nights=2), dict(HOTEL, nights=5)), "Which two?")
        self.assertEqual(self.reports[0]["status"], "needs_input")
        self.assertFalse(self.provider.calls)
        def timeout(messages):
            self.flight = report(messages)["data"]["dataset_id"]
            raise TimeoutError()
        data = self.turn("flights please", search(FLIGHT), timeout)
        self.assertEqual(data["completion"]["status"], "partial")
        self.turn("continue", calls(("query_results", dict(dataset_id=self.flight))), "Here.")
        self.assertGreater(self.reports[0]["count"], 0)
        self.assertFalse(self.provider.calls)

    def test_different_parties_cannot_be_combined(self):
        def compare(messages):
            return calls(("compare_plans", {k+"_dataset": v for k,v in datasets(messages).items()}))
        self.turn("bundle", search(FLIGHT, dict(HOTEL, adults=2), VISITS), compare, "Which party?")
        self.assertEqual(self.reports[1]["status"], "needs_input")
        self.assertIn("traveler counts", self.reports[1]["message"])

    def test_suggestions_cannot_become_unverified_filters(self):
        self.turn("Luxury hotels for two", "Would you like a pool and spa?")
        self.turn("A spacious room please", search(FLIGHT, dict(HOTEL, required_amenities=["spa", "pool"])),
                  "No hard requirements.")
        self.assertFalse(self.provider.calls)
        self.assertIn("traveler source", self.reports[0]["message"])
        self.turn("Yes, I require a POOL.", search(dict(HOTEL, required_amenities=["pool"])), "One result.")
        self.assertEqual(len(self.provider.calls), 1)
        self.assertEqual(self.reports[0]["count"], 1)

    def test_rate_limit_after_presentation_preserves_quotes(self):
        import httpx
        from groq import RateLimitError
        def display(messages):
            return calls(("present_results", dict(dataset_id=report(messages)["data"]["dataset_id"])))
        def limited(messages):
            response = httpx.Response(429, headers={"Retry-After": "31"},
                                      request=httpx.Request("POST", "https://example.com"))
            raise RateLimitError("Quota", response=response, body={})
        with patch("core.supervisor.sleep") as delay:
            result = self.turn("Show hotels", search(HOTEL), display, limited, limited)
        delay.assert_called_once()
        self.assertEqual(result["completion"]["status"], "partial")
        self.assertEqual(len(result["sections"][0]["options"]), 2)
        self.assertEqual(len(self.provider.calls), 1)

    def test_preview_retains_ids_and_all_can_be_displayed(self):
        self.provider.fault = "many"
        def display(messages):
            data = report(messages)["data"]["services"]
            keys = [item["data"]["dataset_id"] for item in data.values()]
            self.assertEqual(len(keys), 4)
            return calls(("present_results", dict(dataset_id=keys, display_count="all")))
        flight = dict(service="flight", adults=1, origin="DEL", destination="JAI",
                      departure_dates=[4,5,6,7], cabin="business")
        with patch.dict("os.environ", TOOL_RESULT_CHARS="1200", TOOL_RESULT_LIMIT="1"):
            data = self.turn("show every fare", search(flight), display, "All flights.")
        self.assertEqual([len(s["options"]) for s in data["sections"]], [15]*4)

    def test_hotel_filters_share_quotes_and_keep_price_basis(self):
        self.turn("luxury stay", search(dict(HOTEL, required_amenities=["luxury"])),
                  search(dict(HOTEL, preferences="luxury")), "Here.")
        self.assertEqual(len(self.provider.calls), 1)
        self.assertEqual(self.reports[0]["status"], "empty")
        self.assertEqual(self.reports[1]["count"], 2)
        self.assertIn("stay_total", self.reports[1]["data"]["columns"])
        self.assertIn("entire stay", self.reports[1]["data"]["price_basis"])
        self.turn("compare stays with pool and Wi-Fi", search(dict(HOTEL, required_amenities=["pool"]),
                  dict(HOTEL, required_amenities=["Wi-Fi"])), "Done.")
        self.assertEqual(len(self.provider.calls), 1)
        self.assertEqual([p["count"] for p in self.reports[0]["data"]["services"].values()], [1, 2])

    def test_tool_status_questions_keep_history_separate_from_the_request(self):
        self.turn("compare my plans", calls(("compare_plans", {})), "The comparison failed.")
        for prompt in ("ha sit used compare plans recently", "Did the last comparison work?"):
            with self.subTest(prompt=prompt):
                self.turn(prompt, "It was attempted and failed.")
                self.assertFalse(self.provider.calls)
                self.assertTrue(self.messages[0].content.startswith(CHAT))
                self.assertEqual(self.messages[-1].content, prompt)
                for definition in chat_registry().definitions:
                    self.assertIn(definition["function"]["name"], self.messages[0].content)
                context = json.loads(self.messages[1].content.split(": ", 1)[1])
                self.assertEqual(context["recent_tools"][-1]["tool"], "compare_plans")
                self.assertEqual(context["recent_tools"][-1]["status"], "error")

    def test_complete_trip_from_previous_quotes_needs_only_activity_search(self):
        self.turn("Flights and hotels only", search(FLIGHT, HOTEL), "Found both.")
        prior = datasets(self.messages)

        def compare(messages):
            activity = report(messages)["data"]["dataset_id"]
            return calls(("compare_plans", dict(flight_dataset=prior["flight"], hotel_dataset=prior["hotel"],
                         activity_dataset=activity, budget=40000, budget_basis="group")))

        def show(messages):
            self.assertEqual(report(messages)["status"], "ok")
            return calls(("present_results", dict(dataset_id=report(messages)["data"]["dataset_id"])))

        response = self.turn("Use those options for my complete trip with daily visits. Total budget INR 40000.",
                             search(VISITS), compare, show, "Here is the comparison.")
        self.assertEqual([name for name, _ in self.provider.calls], ["activity"])
        self.assertEqual(len(response["comparison"]["plans"][0]["days"]), 4)
        self.assertEqual([f["title"] for f in self.frames
                          if f.get("kind") == "tool" and f["status"] == "done"],
                         ["search_travel", "compare_plans", "present_results"])
