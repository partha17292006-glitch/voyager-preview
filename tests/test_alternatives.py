"""Exercise the native supervisor with actual tool calls and isolated provider results."""
import json
import secrets
import unittest
from datetime import datetime
from threading import Barrier
from unittest.mock import Mock, patch
from uuid import uuid4

from langchain_core.messages import AIMessage, ToolMessage

from core.prompts import SUPERVISOR
from evaluation.benchmark import offline


def calls(*requests):
    return AIMessage(content="", tool_calls=[dict(id=str(uuid4()), name=name, args=args)
                                              for name, args in requests])


def alternatives(*options, services=("flight",), **args):
    return "search_travel", dict(services=list(services), alternatives=list(options), **args)


class AlternativeTests(unittest.TestCase):
    def setUp(self):
        self.model = Mock()
        self.model.bind_tools.return_value = self.model
        self.client, self.provider = self.enterContext(offline(model=self.model, engine="classic"))
        self.enterContext(patch("main.datetime")).now.return_value = datetime(2026, 12, 20)
        self.headers = {"Authorization": "Bearer " + secrets.token_urlsafe(32)}
        self.thread = str(uuid4())

    def turn(self, text, *responses):
        self.provider.calls.clear()
        self.model.invoke.reset_mock()
        self.model.invoke.side_effect = [AIMessage(content=r) if isinstance(r, str) else r for r in responses]
        r = self.client.post("/chat/stream", headers=self.headers,
                             json=dict(thread_id=self.thread, turn_id=str(uuid4()), prompt=text))
        frames = [json.loads(line) for line in r.iter_lines()]
        self.assertEqual(frames[-1]["type"], "result", frames[-1])
        self.assertEqual(self.model.invoke.call_count, len(responses))
        self.messages = self.model.invoke.call_args.args[0]
        self.reports = [json.loads(m.content) for m in self.messages if isinstance(m, ToolMessage)]
        return frames[-1]["response"]

    def test_two_round_parallel_dates_and_independent_memory(self):
        intent = "Compare low fares for all three days, no day chosen."
        self.turn("Cheap flights from BOM to BBI please", calls(("update_trip", dict(
            origin="BOM", destination="BBI", services=["flight"], lowest_fare=True,
            intent="Find an affordable flight."))), "Which date?")
        barrier = Barrier(3)
        def concurrent(params):
            barrier.wait(timeout=3)
            return self.provider.search(params)
        opts = [dict(depart_in_days=d) for d in [4, 5, 6, 5]]
        with patch("providers.serp_flight.serp_search", concurrent):
            data = self.turn("4 to 6 days later from now, all these 3",
                calls(alternatives(*opts, intent=intent)), "These are the three dates.")
        self.assertEqual(data["completion"]["status"], "complete")
        self.assertEqual(self.messages[0].content, SUPERVISOR)
        self.model.bind.assert_not_called()
        self.assertEqual(len(self.provider.calls), 3)
        dates = ["2026-12-24", "2026-12-25", "2026-12-26"]
        self.assertEqual([s["options"][0]["departure"][:10] for s in data["sections"]], dates)
        self.assertTrue(all(s["historical"] for s in data["sections"]))
        self.assertIsNone(data["trip"]["departure_date"])
        rows = self.reports[-1]["data"]["alternatives"]
        self.assertEqual([r["date"] for r in rows], dates)
        self.assertTrue(all(r["minimum"] == 3500 for r in rows))
        self.turn("Compare them again", calls(alternatives(*opts)), "Same prices.")
        self.assertFalse(self.provider.calls)
        self.assertEqual(json.loads(self.messages[1].content)["traveler_intent"], intent)
        reply = self.turn("Pick the middle date and show all flights.",
            calls(("update_trip", dict(departure_date=dates[1], services=["flight"])),
                  ("search_travel", dict(services=["flight"]))),
            calls(("present_results", dict(dataset_id="flight", display_count="all"))), "Done")
        self.assertFalse(self.provider.calls)
        self.assertEqual(reply["trip"]["departure_date"], dates[1])
        self.assertEqual(len(reply["sections"][0]["options"]), 3)

    def test_reported_messages_work_without_a_planner_objective_or_extra_summary_round(self):
        search = dict(services=["flight"], origin="BOM", destination="BBI", lowest_fare=True,
                      intent="Find inexpensive flights to Bhubaneswar.")
        r = self.turn("i wanna go from bomby to bhubaneshwar . recommend cheap flights",
                      calls(("search_travel", search)), "When would you like to go?")
        self.assertFalse(self.provider.calls)
        self.assertEqual(r["completion"]["status"], "needs_input")
        self.assertEqual(r["trip"]["origin"], "BOM")
        self.assertEqual(r["trip"]["destination"], "BBI")
        r = self.turn("4 to 6 days later from now", calls(("search_travel",
                      dict(services=["flight"], departures=[4, 5, 6]))), "Three days to compare.")
        self.assertEqual({p["outbound_date"] for _, p in self.provider.calls},
                         {"2026-12-24", "2026-12-25", "2026-12-26"})
        self.assertIsNone(r["trip"]["departure_date"])
        self.assertEqual(len(r["sections"]), 3)
        r = self.turn("all these 3", calls(("search_travel", dict(services=["flight"],
                      departures=["2026-12-24", "2026-12-25", "2026-12-26"]))), "All three are shown.")
        self.assertFalse(self.provider.calls)
        self.assertEqual(len(r["sections"]), 3)
        self.assertEqual(r["completion"]["alternatives"], 3)

    def test_alternatives_respect_saved_date_and_the_service_budget(self):
        self.turn("Remember 28 December", calls(("update_trip", dict(origin="BOM",
                  destination="DEL", departure_date="2026-12-28"))), "Saved.")
        r = self.turn("Compare tomorrow and the day after", calls(("search_travel",
                      dict(services=["flight"], departures=[1, 2]))), "Two dates.")
        self.assertEqual(r["trip"]["departure_date"], "2026-12-28")
        self.assertEqual(len(self.provider.calls), 2)
        r = self.turn("Compare three hotel stays", calls(alternatives(*[
            dict(destination="Delhi", check_in_in_days=n, nights=2) for n in (1, 2, 3)], services=["hotel"])), "Which two?")
        self.assertFalse(self.provider.calls)
        self.assertIn("budget", self.reports[0]["message"])
        self.assertEqual(r["trip"]["departure_date"], "2026-12-28")

    def test_cabins_and_hotel_choices_use_independent_snapshots(self):
        base = dict(origin="BOM", destination="DEL", departure_date="2026-12-28")
        self.turn("Remember my flight", calls(("update_trip", dict(**base,
                  cabin="economy", intent="Economy preferred, open to comparing upgrades."))), "Saved.")
        result = self.turn("Compare that with business", calls(alternatives(
            dict(cabin="economy"), dict(cabin="business"))), "Compare the fares.")
        self.assertEqual(result["trip"]["cabin"], "economy")
        self.assertEqual([r["options"][0]["cabin"] for r in result["sections"]], ["economy", "business"])
        self.assertEqual(len(self.provider.calls), 2)
        r = self.turn("Compare stays in Jaipur and Delhi for two nights",
            calls(alternatives(*[dict(destination=place, check_in_in_days=8, nights=2)
                                 for place in ("Jaipur", "Delhi")], services=["hotel"], per_alternative=None)),
            "Two stays per city.")
        self.assertEqual(r["trip"]["destination"], "DEL")
        self.assertEqual([len(s["options"]) for s in r["sections"]], [2, 2])
        self.assertEqual({n for n, _ in self.provider.calls}, {"hotel"})

    def test_repeated_display_updates_existing_alternative(self):
        option = dict(origin="BOM", destination="DEL", departure_date="2026-12-28")
        def choose_format(messages):
            result = json.loads(messages[-1].content)["data"]["alternatives"][0]
            return calls(("present_results", dict(dataset_id=result["dataset_id"], format="table", display_count=2)))
        responses = iter([calls(alternatives(option)), choose_format, AIMessage(content="Two options.")])
        def respond(messages):
            step = next(responses)
            return step(messages) if callable(step) else step
        self.model.invoke.side_effect = respond
        r = self.client.post("/chat", headers=self.headers, json=dict(thread_id=self.thread,
                             turn_id=str(uuid4()), prompt="Give me a table of two options.")).json()
        self.assertEqual(len(r["sections"]), 1)
        self.assertEqual(r["sections"][0]["display_format"], "table")
        self.assertEqual(len(r["sections"][0]["options"]), 2)
        self.assertEqual(len(self.provider.calls), 1)

    def test_unconfirmed_changes_and_invalid_jobs_are_atomic(self):
        base = dict(origin="BOM", destination="DEL", depart_in_days=5)
        for other in [dict(base, depart_in_days=-1), dict(base, destination="BOM"),
                      dict(base, departure_date="2026-12-29"), dict(base, departure_day="today")]:
            with self.subTest(other=other):
                r = self.turn("Compare dates", calls(alternatives(base, other)), "Which date?")
                self.assertFalse(self.provider.calls)
                self.assertFalse(r["sections"])
                self.assertTrue("error" in self.reports[-1] or self.reports[-1]["status"] == "needs_input")

    def test_missing_results_are_disclosed_and_new_trip_resets_intent(self):
        self.provider.fault = "wrong-date"
        opts = [dict(origin="BOM", destination="DEL", departure_date=d) for d in ("2027-01-09", "2027-01-10")]
        result = self.turn("Compare two dates", calls(alternatives(*opts, intent="Check my two travel days.")),
                           "Only one date returned valid quotes.")
        self.assertEqual(result["completion"]["status"], "partial")
        self.assertEqual([len(s["options"]) for s in result["sections"]], [0, 1])
        self.turn("Different trip", calls(("update_trip", dict(new_trip=True))), "Starting over.")
        self.turn("What do you remember?", "Nothing yet.")
        context = json.loads(self.messages[1].content)
        self.assertNotIn("traveler_intent", context)
        self.assertNotIn("datasets", context)

    def test_premium_followup_receives_comparison_dates_without_committing_one(self):
        dates = ["2026-12-24", "2026-12-25", "2026-12-26"]
        self.turn("Cheap flights from Bombay to Bhubaneswar",
                  calls(("search_travel", dict(services=["flight"], origin="BOM", destination="BBI",
                                               lowest_fare=True))), "Which date?")
        self.turn("4 to 6 days later", calls(("search_travel", dict(
            services=["flight"], departures=[4, 5, 6]))), "Three choices.")
        r = self.turn("Same dates, now business class", calls(("search_travel", dict(
            services=["flight"], cabin="business", departures=dates))), "Here are the business fares.")
        context = json.loads(self.messages[1].content)
        self.assertEqual(context["last_compared_departures"], dates)
        self.assertNotIn("pending", context)
        self.assertEqual([p["travel_class"] for _, p in self.provider.calls], [3, 3, 3])
        self.assertEqual({p["outbound_date"] for _, p in self.provider.calls}, set(dates))
        self.assertIsNone(r["trip"]["departure_date"])
        self.assertIsNone(r["trip"]["cabin"])
        self.turn("Different trip", calls(("update_trip", dict(new_trip=True))), "Where?")
        self.turn("What dates?", "No dates yet.")
        self.assertNotIn("last_compared_departures", json.loads(self.messages[1].content))

    def test_hotel_followup_never_inherits_flight_question(self):
        self.turn("i wanna go from bomby to bhubaneshwar . recommend cheap flights",
                  calls(("update_trip", dict(services=["flight"], origin="BOM", destination="BBI",
                                             intent="Find cheap flights."))), "What date?")
        self.turn("4 to 6 days later", calls(("search_travel", dict(
            services=["flight"], departures=[4, 5, 6]))), "Three comparisons.")
        question = "When would you like to check in and for how many nights?"
        r = self.turn("suggest some best luxirious hotels in bhubanshwar",
                      calls(("update_trip", dict(services=["hotel"], intent="Recommend luxurious hotels"))),
                      question)
        self.assertEqual(r["requested_sections"], ["hotel"])
        self.assertEqual(r["reply"], question)
        self.assertIn("hotel check-in", self.reports[0]["message"])
        self.assertFalse(self.provider.calls)
        r = self.turn("Paanch din baad, four nights", calls(("search_travel", dict(
            services=["hotel"], destination="Bhubaneswar", check_in_date="2026-12-25", nights=4,
            hotel_preferences="luxurious"))), "Here are the available stays.")
        self.assertEqual([name for name, _ in self.provider.calls], ["hotel"])
        self.assertEqual(self.provider.calls[0][1]["check_out_date"], "2026-12-29")
        self.assertEqual(r["trip"]["hotel_preferences"], "luxurious")
        self.assertEqual(r["reply"], "Here are the available stays.")

    def test_bare_gateway_cannot_become_a_hotel_search_query(self):
        result = self.turn("Hotels for four nights", calls(("search_travel", dict(services=["hotel"],
            destination="BBI", check_in_date="2026-12-25", nights=4))), "Which city?")
        self.assertFalse(self.provider.calls)
        self.assertIn("destination city", self.reports[0]["message"])
        self.assertEqual(result["completion"]["status"], "needs_input")
        self.turn("Bhubaneswar", calls(("search_travel", dict(
            services=["hotel"], destination="Bhubaneswar", arrival_airport="BBI"))), "Here are the stays.")
        self.assertEqual([p["q"] for _, p in self.provider.calls], ["Bhubaneswar"])
