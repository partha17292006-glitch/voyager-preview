"""Validate traveler outcomes through the actual graph with isolated, deterministic evidence."""
import json
import secrets
import unittest
from datetime import datetime
from unittest.mock import Mock, patch
from uuid import uuid4

from langchain_core.messages import AIMessage

from evaluation.benchmark import offline
from evaluation.scenarios import FULL, START


def tools(*requests):
    return AIMessage(content="", tool_calls=[
        {"id": str(uuid4()), "name": name, "args": args} for name, args in requests])


def update(**fields):
    return ("update_trip", fields)


def search(*services):
    return ("search_travel", {"services": list(services)})


def show(key, count=1):
    return ("present_results", {"dataset_id": key, "display_count": count})


def plan(**other):
    fields = dict(services=list(FULL), origin="Delhi", destination="Jaipur",
                  departure_date=START, days=4, departure_airport="DEL", arrival_airport="JAI")
    return update(**{**fields, **other})


class ObjectiveTests(unittest.TestCase):
    def setUp(self):
        self.model = Mock()
        self.model.bind_tools.return_value = self.model
        self.client, self.provider = self.enterContext(offline(model=self.model, engine="classic"))
        self.headers = {"Authorization": "Bearer " + secrets.token_urlsafe(32)}
        self.thread = str(uuid4())

    def turn(self, text, *responses):
        self.model.invoke.reset_mock()
        self.model.invoke.side_effect = [AIMessage(content=r) if isinstance(r, str) else r for r in responses]
        self.payload = dict(thread_id=self.thread, turn_id=str(uuid4()), prompt=text)
        r = self.client.post("/chat/stream", headers=self.headers, json=self.payload)
        self.frames = [json.loads(line) for line in r.iter_lines()]
        self.assertEqual(self.frames[-1]["type"], "result", self.frames[-1].get("detail"))
        self.assertEqual(self.model.invoke.call_count, len(responses))
        return self.frames[-1]["response"]

    def test_delhi_model_composes_plan_without_repair_or_duplicate_providers(self):
        request = ("i wanna go from mumbai to delhi for 4 days . i wanna go 7 days later from now. "
                   "plan a 4 days complete tri in delhi. i prefer historical places and i wanna luxirious hotels")
        draft = "Here are the flights, hotels and four days of visits."
        with patch("main.datetime") as clock:
            clock.now.return_value = datetime(2026, 12, 20)
            result = self.turn(request,
                tools(update(services=list(FULL), origin="Mumbai",
                             destination="Delhi", days=4, activity_preferences="historical places",
                             hotel_preferences="luxurious"),
                      ("resolve_dates", dict(target="departure_date", unit="days", value=7))),
                tools(search(*FULL)), tools(("build_itinerary", {})),
                tools(show("flight"), show("hotel"), show("itinerary")), draft)
        self.assertEqual(result["trip"]["departure_date"], "2026-12-27")
        self.assertEqual(result["trip"]["activity_preferences"], "historical places")
        self.assertEqual(result["trip"]["hotel_preferences"], "luxurious")
        self.assertEqual(result["requested_sections"], list(FULL))
        self.assertEqual(result["completion"]["status"], "complete")
        self.assertEqual(result["completion"]["itinerary_days"], 4)
        self.assertEqual([s["section"] for s in result["sections"]], list(FULL))
        self.assertEqual(len(result["sections"][0]["options"]), 1)
        self.assertEqual(result["reply"], draft)
        self.assertEqual([e["data"]["outcome"] for e in self.frames if e.get("kind") == "validation"],
                         ["complete"])
        self.assertEqual([k for k, _ in self.provider.calls].count("hotel"), 1)
        requests = len(self.provider.calls)
        self.assertEqual(self.client.post("/chat", json=self.payload, headers=self.headers).json(), result)
        self.assertEqual(len(self.provider.calls), requests)

    def test_missing_evidence_reported_without_a_forced_model_turn(self):
        result = self.turn("Arrange my whole holiday", tools(plan(), search("flight", "hotel")),
                           tools(show("flight"), show("hotel")), "I have flights and hotels so far.")
        self.assertEqual(result["requested_sections"], list(FULL))
        self.assertEqual(result["completion"]["missing"], ["activity_evidence"])
        self.assertEqual(result["completion"]["status"], "partial")
        self.assertEqual(result["reply"], "I have flights and hotels so far.")
        self.assertEqual(len(result["sections"]), 2)
        self.assertEqual(len(self.provider.calls), 2)

    def test_complete_bundle_does_not_require_selections_or_duplicate_cards(self):
        result = self.turn("Put together a complete getaway within INR 30000",
                           tools(plan(budget=30000), search(*FULL)),
                           tools(("compare_plans", {}), show("plans")), "See the plans")
        self.assertTrue(result["comparison"]["plans"])
        self.assertEqual(result["comparison"]["locked"], [])
        self.assertEqual(result["sections"], [])
        self.assertEqual(result["completion"]["status"], "complete")
        self.assertEqual(result["completion"]["itinerary_days"], 4)

    def test_exclusion_and_explicit_replacement_on_later_turn(self):
        first = self.turn("Plan everything except a stay", tools(plan(services=["flight", "activity"]), search(*FULL)),
                          tools(search("flight", "activity")), tools(("build_itinerary", {})),
                          tools(show("flight"), show("itinerary")), "Done")
        self.assertEqual(first["completion"]["status"], "complete")
        self.assertEqual(first["requested_sections"], ["flight", "activity"])
        self.assertNotIn("hotel", [s for s, _ in self.provider.calls])
        self.provider.calls.clear()
        answer = self.turn("Why did you pick this route?", "It avoids changing planes.")
        self.assertIsNone(answer["completion"])
        self.assertEqual(answer["reply"], "It avoids changing planes.")
        next_turn = self.turn("Sirf flight dikhao", tools(update(services=["flight"]),
                                                         show("flight", 2)), "Shown")
        self.assertEqual(next_turn["completion"]["displayed"], ["flight"])
        self.assertEqual(next_turn["requested_sections"], ["flight"])
        self.assertFalse(self.provider.calls)

    def test_missing_detail_waits_and_answer_resumes_previous_goal(self):
        first = self.turn("Organise my whole holiday", tools(plan(days=None), search(*FULL)), "How many days?")
        self.assertEqual(first["completion"]["status"], "needs_input")
        self.assertIn("days", first["reply"])
        self.assertFalse(self.provider.calls)
        second = self.turn("Four days", tools(update(days=4), search(*FULL)),
                           tools(("compare_plans", {}), show("plans")), "Finished")
        data = json.loads(self.model.invoke.call_args_list[0].args[0][1].content)
        self.assertNotIn("objective", data)
        self.assertEqual(data["recent_conversation"][-1]["text"], "How many days?")
        self.assertEqual(second["completion"]["status"], "complete")

    def test_unavailable_provider_is_reported_without_restarting_successes(self):
        self.provider.fault = "hotel"
        result = self.turn("Only flights and hotels", tools(plan(services=["flight", "hotel"]),
                           search("flight", "hotel")), tools(show("flight")), "The hotel search failed. Here are the flights.")
        self.assertEqual(result["completion"]["unavailable"], ["hotel"])
        self.assertEqual(result["completion"]["displayed"], ["flight"])
        self.assertEqual(result["retryable_sections"], ["hotel"])
        self.assertIn("hotel search failed", result["reply"])
        self.assertEqual(len(self.provider.calls), 2)

    def test_a_list_of_places_is_not_a_daily_itinerary(self):
        result = self.turn("Make me a daily sightseeing schedule",
                           tools(update(destination="Jaipur", days=3), search("activity")),
                           tools(show("activity")), "Here are the places.")
        self.assertEqual(result["completion"]["itinerary_days"], 0)
        self.assertEqual(result["sections"][0]["days"], [])
        self.assertEqual(len(self.provider.calls), 1)

    def test_local_save_and_clarification_make_no_provider_calls(self):
        result = self.turn("Find a stay", tools(update(destination="Jaipur", services=["hotel"]),
                           search("hotel")), "Which check-in date works for you?")
        self.assertEqual(result["completion"]["status"], "needs_input")
        self.assertEqual(result["reply"], "Which check-in date works for you?")
        saved = self.turn("Save my preference and wait", tools(update(
                          hotel_preferences="quiet", check_in_date=START, nights=3)), "Saved")
        self.assertEqual(saved["trip"]["hotel_preferences"], "quiet")
        self.assertFalse(self.provider.calls)

    def test_interruption_retains_progress_and_can_resume_using_saved_results(self):
        result = self.turn("Arrange everything", tools(plan(), search(*FULL)), tools(show("flight")),
                           TimeoutError())
        self.assertEqual(result["completion"]["status"], "partial")
        self.assertIn("could not finish", result["reply"])
        self.assertEqual(self.frames[-1]["response"]["completion"]["displayed"], ["flight"])
        self.assertEqual([e["data"]["outcome"] for e in self.frames if e.get("kind") == "validation"], ["partial"])
        self.provider.calls.clear()
        resumed = self.turn("Finish the plan", tools(("compare_plans", {})), tools(show("plans")), "Done")
        context = json.loads(self.model.invoke.call_args_list[0].args[0][1].content)
        self.assertNotIn("previous_progress", context)
        self.assertEqual({d["service"] for d in context["datasets"] if d.get("active")}, set(FULL))
        self.assertFalse(self.provider.calls)
        self.assertEqual(resumed["completion"]["status"], "complete")
        self.assertEqual(resumed["completion"]["itinerary_days"], 4)

    def test_budget_comparison_and_subsequent_hotel_only_display(self):
        result = self.turn("Plan my trip within a budget", tools(plan(budget=30000), search(*FULL)),
                           tools(("build_itinerary", {})), tools(show("flight"), show("hotel"), show("itinerary")),
                           tools(("compare_plans", {}), show("plans")), "Done")
        self.assertEqual(result["completion"]["status"], "complete")
        self.assertTrue(result["comparison"]["plans"])
        narrowed = self.turn("Now just show hotels", tools(update(services=["hotel"]),
                             show("flight"), show("hotel")), "Shown")
        self.assertEqual([s["section"] for s in narrowed["sections"]], ["hotel"])
        self.assertEqual(narrowed["completion"]["status"], "complete")

    def test_conflicting_stay_cannot_trigger_travel_providers(self):
        result = self.turn("Plan my trip", tools(plan(check_out_date="2027-01-13"), search(*FULL)), "Which checkout date is correct?")
        self.assertEqual(result["completion"]["status"], "needs_input")
        report = json.loads(self.model.invoke.call_args.args[0][-1].content)
        self.assertIn("2027-01-12", report["message"])
        self.assertIn("2027-01-13", report["message"])
        self.assertEqual(result["reply"], "Which checkout date is correct?")
        self.assertFalse(self.provider.calls)

    def test_partial_failure_does_not_force_a_retry(self):
        self.provider.fault = "hotel"
        result = self.turn("Flights and hotel", tools(plan(services=["flight", "hotel"]),
                           search("flight", "hotel")), tools(show("flight")), "Only flights are available.")
        self.assertEqual(len(self.provider.calls), 2)
        self.assertEqual(result["completion"]["status"], "partial")
        self.assertEqual(result["completion"]["displayed"], ["flight"])
        self.assertEqual(result["completion"]["unavailable"], ["hotel"])

    def test_unrelated_session_cannot_see_objective_and_reset_drops_it(self):
        self.turn("Plan a full stay", tools(plan(days=None)), "How long?")
        original = self.headers
        self.headers = {"Authorization": "Bearer " + secrets.token_urlsafe(32)}
        self.turn("Hello", "Hello")
        self.assertNotIn("objective", json.loads(self.model.invoke.call_args.args[0][1].content))
        self.headers = original
        self.turn("Start over", tools(update(new_trip=True)), "Where to?")
        self.turn("What have you saved?", "Nothing")
        self.assertNotIn("objective", json.loads(self.model.invoke.call_args.args[0][1].content))
