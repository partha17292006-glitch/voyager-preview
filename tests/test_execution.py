"""Offline end-to-end tests for the default plan-and-execute engine."""
import json
import secrets
import unittest
from datetime import datetime
from unittest.mock import Mock, patch
from uuid import uuid4

import groq
import httpx
from langchain_core.messages import AIMessage
from core.planner import plan_format, source_span
from agents.routes import normalize_route
from evaluation.benchmark import offline
from evaluation.scenarios import START, FULL


def review(**args):
    return AIMessage(content=json.dumps(args))


def plan(objective="complete_trip", **args):
    facts = []
    for unit in ("days", "nights"):
        if unit in args:
            value = args.pop(unit)
            args["duration"] = dict(value=value, unit=unit, phrase=f"{value} {unit}")
    for key in ("departure_date", "check_in_date"):
        if key in args:
            facts.append(dict(role=key, phrase=args[key], iso_date=args.pop(key)))
    for rule in args.pop("relative_dates", []):
        rule = rule.copy()
        target = rule.pop("target")
        facts.append(dict(role=target, phrase=f"{rule['value']} days", **rule))
    if facts:
        args["time_facts"] = facts
    return AIMessage(content=json.dumps(dict(objective=objective, **args)))


def task(key, tool, after=(), **arguments):
    return dict(id=key, tool=tool, depends_on=list(after), arguments=arguments)


def days(value=7, reference="today"):
    return dict(target="departure_date", reference=reference, value=value, unit="days")


TRIP = dict(origin="Mumbai", destination="Delhi", days=4, relative_dates=[days()],
            activity_preferences="historical places", hotel_preferences="luxurious")


class ExecutionTests(unittest.TestCase):
    def setUp(self):
        self.model = Mock()
        self.model.bind.return_value = self.model
        self.model.bind_tools.return_value = self.model
        self.client, self.provider = self.enterContext(offline(model=self.model, engine="planner"))
        self.headers = {"Authorization": "Bearer " + secrets.token_urlsafe(32)}
        self.thread = str(uuid4())

    def turn(self, prompt, *responses):
        self.model.invoke.reset_mock()
        self.model.invoke.side_effect = [review(answer=r) if isinstance(r, str) else r for r in responses]
        self.payload = dict(thread_id=self.thread, turn_id=str(uuid4()), prompt=prompt)
        response = self.client.post("/chat/stream", headers=self.headers, json=self.payload)
        self.frames = [json.loads(line) for line in response.iter_lines()]
        self.assertEqual(self.frames[-1]["type"], "result", self.frames[-1])
        self.assertEqual(self.model.invoke.call_count, len(responses))
        return self.frames[-1]["response"]

    def assert_searches(self, services):
        # One flight task can compare several airport pairs. Never repeat a route.
        self.assertCountEqual([f["title"].lower() for f in self.frames
                               if f.get("kind") == "agent" and f["status"] == "running"],
                              [{"activity": "activities", "flight": "flights", "hotel": "hotels"}[s] for s in services])
        keys = [(s, p.get("departure_id"), p.get("arrival_id")) for s, p in self.provider.calls]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual({s for s, _ in self.provider.calls}, set(services))

    def test_reported_delhi_trip_is_ready_before_review(self):
        prompt = ("i wanna go from mumbai to delhi for 4 days . i wanna go 7 days later from now. "
                  "plan a 4 days complete tri in delhi. i prefer historical places and i wanna luxirious hotels")
        with patch("main.datetime") as clock:
            clock.now.return_value = datetime(2026, 12, 20)
            result = self.turn(prompt, plan(**TRIP), review(recommended_plan=1, answer="Fake hotel for INR 1"))
        self.assertIn("Balanced", result["reply"])
        self.assertNotIn("Fake hotel", result["reply"])
        self.assertEqual(result["trip"]["departure_date"], "2026-12-27")
        self.assertEqual(result["trip"]["activity_preferences"], "historical places")
        self.assertEqual(result["trip"]["hotel_preferences"], "luxurious")
        self.assertEqual(result["completion"]["status"], "complete")
        self.assertEqual(result["completion"]["itinerary_days"], 4)
        self.assertTrue(result["comparison"]["plans"])
        self.assert_searches(FULL)
        num_requests = len(self.provider.calls)
        steps = next(f for f in self.frames if f.get("kind") == "plan")["data"]["tasks"]
        self.assertEqual([s["operation"] for s in steps], ["search_travel", "build_itinerary", "compare_plans"])
        self.assertIn("2", steps[-1]["after"])
        msg = self.model.invoke.call_args.args[0][-1]
        self.assertEqual(msg.name, "verified_results")
        self.assertEqual(json.loads(msg.content)["progress"]["status"], "complete")
        self.assertIn("Palace", msg.content)
        self.assertEqual(self.client.post("/chat", headers=self.headers, json=self.payload).json(), result)
        self.assertEqual(len(self.provider.calls), num_requests)

    def test_cheapest_regional_flight_discards_inferred_airports_and_preserves_date(self):
        prompt = "i wanna go from bhubaneshwar to meghalaya after 5 days suggest cheapest flights"
        intent = plan("options", services=["flight"], origin="bhubaneshwar", destination="meghalaya",
                      departure_airport={"value":"BBI", "verbatim_request":"BBI"},
                      arrival_airport={"value":"GAU", "verbatim_request":"meghalaya"},
                      lowest_fare=True, time_facts=[dict(phrase="after 5 days", role="departure_date",
                                                        value=5, unit="days")])
        with patch("main.datetime") as clock:
            clock.now.return_value = datetime(2026, 12, 20)
            r = self.turn(prompt, intent, review(recommended_flight=1))
        self.assert_searches(["flight"])
        self.assertEqual(r["trip"]["origin"], "Bhubaneswar")
        self.assertEqual(r["trip"]["departure_date"], "2026-12-25")
        self.assertIsNone(r["trip"]["arrival_airport"])
        self.assertIsNone(r["trip"]["departure_airport"])
        self.assertEqual({params["departure_id"] for _, params in self.provider.calls}, {"BBI"})
        self.assertTrue({"SHL", "GAU"} <= {params["arrival_id"] for _, params in self.provider.calls})
        prices = [o["price"] for o in r["sections"][0]["options"]]
        self.assertEqual(prices, sorted(prices))
        self.assertEqual(prices[0], 3500)
        self.provider.calls.clear()
        r = self.turn("what is my saved trip", plan("inspect"), review(answer="Bhubaneswar to Meghalaya"))
        self.assertFalse(self.provider.calls)
        self.assertIn("Bhubaneswar", r["reply"])
        evidence = json.loads(self.model.invoke.call_args.args[0][-1].content)
        self.assertEqual(evidence["results"][0]["data"]["trip"]["departure_date"], "2026-12-25")

    def test_memory_without_a_task_on_fresh_chat_has_no_invented_trip(self):
        r = self.turn("what is my saved trip", plan("inspect"))
        self.assertIn("no saved trip", r["reply"])
        self.assertFalse(self.provider.calls)

    def test_invalid_clear_repaired_before_applying_destination_correction(self):
        fields = plan_format(strict=False)["json_schema"]["schema"]["properties"]
        allowed = fields["clear"]["anyOf"][0]["items"]["enum"]
        self.assertIn("destination", allowed)
        self.assertNotIn("results", allowed)
        self.turn(f"Flights Bombay to Bhubaneswar {START}", plan("options", services=["flight"],
                  origin="Bombay", destination="Bhubaneswar", departure_date=START), review())
        self.provider.calls.clear()
        bad = plan("continue", destination="shilong", clear=["results"])
        replacement = plan("continue", destination="Shillong", clear=["destination"])
        r = self.turn("sorry i gave the wrong destination destination is shilong", bad, replacement, review())
        self.assertEqual(r["trip"]["destination"], "Shillong")
        self.assertEqual(r["trip"]["departure_date"], START)
        self.assert_searches(["flight"])
        self.assertNotIn("BBI", {p["arrival_id"] for _, p in self.provider.calls})
        self.provider.calls.clear()
        r = self.turn("what happened", review(objective="answer", reply="Your destination changed to Shillong.",
                      destination="Bhubaneswar", clear=["destination"], departure_date="2026-12-26"))
        self.assertEqual(r["trip"]["destination"], "Shillong")
        self.assertEqual(r["trip"]["departure_date"], START)
        self.assertIn("Shillong", r["reply"])
        self.assertFalse(self.provider.calls)

    def test_read_only_plan_cannot_search_or_release_a_selection(self):
        for bad in (plan("inspect", release_selections=True), plan("inspect", new_trip=True),
                    plan("inspect", tasks=[task("lookup", "search_travel", services=["flight"])])):
            r = self.turn("What happened?", bad, bad)
            self.assertIn("validate", r["reply"])
            self.assertFalse(self.provider.calls)

    def test_route_followup_ignores_historical_offset_even_after_midnight(self):
        original = "i wanna go from bhubaneshwar to meghalaya after 5 days suggest cheapest flights"
        offset = dict(phrase="after 5 days", role="departure_date", value=5, unit="days", reference="today")
        with patch("main.datetime") as clock:
            clock.now.return_value = datetime(2026, 12, 20)
            self.turn(original, plan("options", services=["flight"], origin="bhubaneshwar",
                      destination="meghalaya", lowest_fare=True, time_facts=[offset]), review())
            self.provider.calls.clear()
            clock.now.return_value = datetime(2026, 12, 21)
            r = self.turn("bbi to shilong", plan("continue", origin="bbi", destination="shilong",
                          time_facts=[offset]), review())
            self.assertEqual(r["trip"]["departure_date"], "2026-12-25")
            self.assertEqual(r["trip"]["destination"], "Shillong")
            self.assertEqual(r["trip"]["departure_airport"], "BBI")
            self.assertTrue(r["trip"]["lowest_fare"])
            self.assert_searches(["flight"])
            self.assertIn("SHL", {params["arrival_id"] for _, params in self.provider.calls})
            self.assertTrue(all(params["outbound_date"] == "2026-12-25" for _, params in self.provider.calls))
            self.provider.calls.clear()
            r = self.turn("Actually leave after 5 days", plan("continue", time_facts=[offset]), review())
            self.assertEqual(r["trip"]["departure_date"], "2026-12-26")
            self.assert_searches(["flight"])

    def test_echoed_facts_do_not_turn_inspection_into_an_edit(self):
        fields = dict(origin="Delhi", destination="Jaipur", departure_date=START, days=4,
                      cabin=dict(value="business", verbatim_request="business"),
                      nonstop=dict(value=True, verbatim_request="nonstop"),
                      trip_type=dict(value="round_trip", verbatim_request="round trip"),
                      mandatory_amenities=[dict(amenity="pool", verbatim_requirement="must have a pool")],
                      budget=50000, currency="INR")
        self.turn(f"Save Delhi to Jaipur {START} for 4 days, nonstop business round trip, "
                  "must have a pool, INR 50000", plan("save_only", **fields))
        r = self.turn("Meri trip ki details?", plan("inspect", **fields), review(answer="Saved details"))
        self.assertEqual(r["reply"], "Saved details")
        self.assertFalse(self.provider.calls)
        self.assertEqual(r["trip"]["hotel_requirements"], ["pool"])
        self.assertEqual(r["trip"]["cabin"], "business")

    def test_conflicting_unsupported_date_keeps_facts_and_waits(self):
        self.turn(f"Save Delhi to Jaipur on {START}", plan("save_only", origin="Delhi",
                  destination="Jaipur", departure_date=START))
        r = self.turn("Fly to Mumbai instead", plan("options", services=["flight"], destination="Mumbai",
                      departure_date="2027-02-02"))
        self.assertFalse(self.provider.calls)
        self.assertIn("departure date", r["reply"])
        self.assertEqual(r["trip"]["departure_date"], START)
        self.assertEqual(r["trip"]["destination"], "Mumbai")
        r = self.turn("2027-02-03", plan("continue", departure_date="2027-02-03"), review())
        self.assertEqual(r["trip"]["departure_date"], "2027-02-03")
        self.assert_searches(["flight"])

    def test_verbatim_calendar_change_wins_over_stale_model_value(self):
        self.turn(f"Save the departure {START}", plan("save_only", departure_date=START))
        r = self.turn("Depart on 2027-02-03 instead", plan("save_only", time_facts=[
            dict(role="departure_date", phrase="2027-02-03", iso_date=START)]))
        self.assertEqual(r["trip"]["departure_date"], "2027-02-03")
        self.assertFalse(self.provider.calls)

    def test_unrelated_offset_and_changed_duration_require_confirmation(self):
        self.turn(f"Save Delhi to Jaipur on {START} for 4 days", plan("save_only", origin="Delhi",
                  destination="Jaipur", departure_date=START, days=4))
        r = self.turn("Find flights", plan("options", services=["flight"], relative_dates=[days(8)]))
        self.assertIn("departure date", r["reply"])
        self.assertEqual(r["trip"]["departure_date"], START)
        r = self.turn("Find hotels", plan("options", services=["hotel"], days=8))
        self.assertIn("How many days", r["reply"])
        self.assertEqual(r["trip"]["days"], 4)
        self.assertFalse(self.provider.calls)

    def test_defaults_do_not_override_explicit_currency_or_allow_conflicting_clears(self):
        r = self.turn("Save Mumbai to Delhi in USD", plan("save_only", origin="Mumbai",
                      destination="Delhi", currency="USD"))
        self.assertEqual(r["trip"]["currency"], "USD")
        conflict = plan("options", services=["flight"], clear=["departure_date"], relative_dates=[days(5)])
        r = self.turn("Clear the departure and leave in 5 days", conflict, conflict)
        self.assertIn("validate", r["reply"])
        self.assertFalse(self.provider.calls)

    def test_new_trip_and_clear_do_not_inherit_previous_dates(self):
        self.turn(f"Save Delhi to Jaipur on {START}", plan("save_only", origin="Delhi",
                  destination="Jaipur", departure_date=START))
        r = self.turn("New flight from Mumbai to Delhi", plan("options", new_trip=True, services=["flight"],
                      origin="Mumbai", destination="Delhi", departure_date=START))
        self.assertIsNone(r["trip"]["departure_date"])
        self.assertIn("departure date", r["reply"])
        self.assertFalse(self.provider.calls)
        self.turn(START, plan("continue", departure_date=START), review())
        self.provider.calls.clear()
        r = self.turn("Forget my date", plan("save_only", clear=["departure_date"]))
        self.assertIsNone(r["trip"]["departure_date"])
        self.assertFalse(self.provider.calls)

    def test_explicit_airport_codes_and_cheapest_first_override_costlier_pick(self):
        r = self.turn(f"Lowest fare BBI to GAU on {START}",
                      plan("options", services=["flight"], origin="BBI", destination="GAU",
                           departure_date=START, lowest_fare=True), review(recommended_flight=3))
        self.assertEqual((r["trip"]["departure_airport"], r["trip"]["arrival_airport"]), ("BBI", "GAU"))
        self.assertEqual(len(self.provider.calls), 1)
        self.assertEqual(r["sections"][0]["options"][0]["price"], 3500)
        self.assertIn("flight 1", r["reply"])

    def test_missing_date_anchor_can_wait_without_losing_the_route(self):
        intent = plan("options", services=["flight"], origin="Delhi", destination="Jaipur",
                      time_facts=[dict(phrase="5 days after that", role="departure_date", value=5, unit="days")])
        r = self.turn("Fly from Delhi to Jaipur 5 days after that", intent)
        self.assertFalse(self.provider.calls)
        self.assertEqual(r["completion"]["status"], "needs_input")
        self.assertEqual(r["trip"]["origin"], "Delhi")
        self.assertIn("departure date", r["reply"])
        r = self.turn(START, plan("continue", departure_date=START), review())
        self.assert_searches(["flight"])
        self.assertEqual(r["completion"]["status"], "complete")

    def test_city_correction_requires_one_clear_candidate(self):
        self.assertEqual(normalize_route("BBI", "shilong"), ["BBI", "Shillong"])
        self.assertEqual(normalize_route("Unknown", "shilong"), ["Unknown", "shilong"])
        self.assertEqual(normalize_route("BBI", "shilung"), ["BBI", "shilung"])
        with patch("agents.routes.CITIES", {"abbcdefg": [], "abcdeffg": []}):
            self.assertEqual(normalize_route("BBI", "abcdefg"), ["BBI", "abcdefg"])
        self.assertEqual(normalize_route("Delhi", "Bengaluruu"), ["Delhi", "Bengaluru"])
        self.assertEqual(normalize_route("Bhubaneshwar", "Unknown"), ["Bhubaneshwar", "Unknown"])
        with patch("agents.routes.CITIES", {"abcdefgh": [], "abcdefgi": [], "delhi": []}):
            self.assertEqual(normalize_route("Delhi", "abcdefghi"), ["Delhi", "abcdefghi"])

    def test_two_services_and_user_count(self):
        r = self.turn(f"Sirf flight aur hotel, ek ek dikhao, {START}, 3 days", plan("options", services=["flight", "hotel"],
                      origin="Delhi", destination="Jaipur", departure_date=START, days=3, display_count=1), "Done")
        self.assertEqual([s["section"] for s in r["sections"]], ["flight", "hotel"])
        self.assertEqual([len(s["options"]) for s in r["sections"]], [1, 1])
        self.assert_searches(["flight", "hotel"])
        self.provider.calls.clear()
        r = self.turn("Which is cheapest?", plan("inspect", tasks=[
            task("show", "present_results", ["filter"], dataset_id="last_query", display_count=1),
            task("filter", "query_results", dataset_id="flight", sort_by="price")]), "The cheaper one connects.")
        self.assertFalse(self.provider.calls)
        self.assertEqual(r["sections"][0]["options"][0]["price"], 3500)

    def test_clarification_stops_then_continues_once(self):
        r = self.turn(f"Plan my Delhi to Jaipur holiday {START}", plan(origin="Delhi", destination="Jaipur", departure_date=START))
        self.assertEqual(r["completion"]["status"], "needs_input")
        self.assertIn("days", r["reply"])
        self.assertFalse(self.provider.calls)
        self.assertTrue(any(f.get("data", {}).get("reason") == r["reply"] for f in self.frames))
        r = self.turn("Four days", plan("continue", days=4), "Ready")
        self.assertEqual(r["completion"]["status"], "complete")
        self.assert_searches(FULL)

    def test_ambiguous_relative_offsets_do_not_guess(self):
        r = self.turn("Fly 2 days after it", plan("options", services=["flight"], origin="Delhi",
                      destination="Jaipur", relative_dates=[days(2, "return_date")]))
        self.assertFalse(self.provider.calls)
        self.assertIn("return date", r["reply"])
        self.assertEqual(r["trip"]["origin"], "Delhi")
        self.assertIsNone(r["trip"]["departure_date"])

    def test_refinement_uses_only_saved_records(self):
        extra = review(tasks=[task("q", "query_results", dataset_id="flight", nonstop=True),
                     task("p", "present_results", ["q"], dataset_id="last_query", display_count="all")])
        r = self.turn("Show the nonstop options in 7 days for 4 days", plan("options", services=["flight"], **TRIP),
                      extra, review(recommended_flight=1))
        self.assert_searches(["flight"])
        self.assertTrue(all(o["stops"] == 0 for o in r["sections"][0]["options"]))
        self.assertIn("flight 1", r["reply"])

    def test_outage_and_review_interruption_preserve_successes(self):
        self.provider.fault = "hotel"
        r = self.turn(f"Organise everything {START} for 4 days", plan(origin="Delhi", destination="Jaipur", days=4,
                      departure_date=START), TimeoutError())
        self.assertEqual(r["completion"]["unavailable"], ["hotel"])
        self.assertEqual(r["completion"]["itinerary_days"], 4)
        self.assertEqual(r["completion"]["displayed"], ["flight", "activity"])
        self.assertEqual(r["retryable_sections"], ["hotel"])
        self.assert_searches(FULL)

    def test_rate_limit_during_review_preserves_completed_plan(self):
        response = httpx.Response(429, request=httpx.Request("POST", "https://example.test"))
        limit = groq.RateLimitError("Quota", response=response, body={})
        result = self.turn("Full trip in 7 days for 4 days", plan(**TRIP), limit)
        self.assertEqual(result["completion"]["status"], "complete")
        self.assertEqual(len(result["comparison"]["plans"][0]["days"]), 4)
        self.assertIn("rate limit", result["reply"])
        self.assert_searches(FULL)

    def test_explicit_direction_and_budget(self):
        result = self.turn("A round trip in 7 days for 4 days under INR 50000", plan(**TRIP,
            trip_type={"value":"round_trip", "verbatim_request":"round trip"}, budget=50000,
            currency="INR", budget_mode="strict"), review(recommended_plan=1))
        self.assertIn("round-trip", result["reply"])
        self.assertEqual(result["completion"]["status"], "complete")
        self.assertLessEqual(result["comparison"]["plans"][0]["high_minor"], 5000000)

    def test_cyclic_unknown_and_out_of_scope_plans_cannot_run(self):
        for bad in ([task("a", "query_results", ["a"], dataset_id="hotel")],
                    [task("a", "query_results", ["missing"], dataset_id="hotel")],
                    [task("a", "search_travel", services=["activity"])],
                    [task("a", "query_results", dataset_id="hotel", arbitrary="x")]):
            invalid = plan("options", services=["flight"], tasks=bad, **TRIP)
            r = self.turn("Only flights in 7 days for 4 days", invalid, invalid)
            self.assertIn("validate", r["reply"])
            self.assertFalse(self.provider.calls)

    def test_exclusion_reuse_and_no_repeat_on_rejected_refinement(self):
        r = self.turn(f"Plan everything except a stay, DEL to JAI {START} for 4 days", plan(exclude=["hotel"], origin="Delhi", destination="Jaipur",
                      departure_airport=dict(value="DEL", verbatim_request="DEL"),
                      arrival_airport=dict(value="JAI", verbatim_request="JAI"), days=4, departure_date=START),
                      review(tasks=[task("more", "search_travel", services=["hotel"])]))
        self.assertEqual(r["completion"]["status"], "complete")
        self.assert_searches(["flight", "activity"])
        self.provider.calls.clear()
        r = self.turn("Show all my flights", plan("options", services=["flight"], display_count="all"), "Here")
        self.assertFalse(self.provider.calls)
        self.assertEqual(len(r["sections"][0]["options"]), 3)

    def test_direct_answer_and_save_only(self):
        self.turn("Remember luxury hotels", plan("save_only", hotel_preferences="Luxury"))
        r = self.turn("Thanks", plan("answer", reply="You're welcome."))
        self.assertEqual(r["reply"], "You're welcome.")
        self.assertEqual(r["trip"]["hotel_preferences"], "Luxury")
        self.assertFalse(self.provider.calls)

    def test_strict_contract_and_quoted_hotel_filters(self):
        schema = plan_format()["json_schema"]["schema"]
        self.assertEqual(set(schema["required"]), set(schema["properties"]))
        self.assertFalse(schema["additionalProperties"])
        values = dict.fromkeys(schema["properties"])
        values.update(objective="options", services=["hotel"], destination="Jaipur", check_in_date=START,
                      nights=2, hotel_preferences="upscale", mandatory_amenities=[
                          {"amenity": "pool", "verbatim_requirement": "must have a pool"}])
        r = self.turn(f"An upscale stay in Jaipur, must have a pool {START} for 2 nights", plan(**values), "Check the cancellation terms.")
        self.assertEqual([o["title"] for o in r["sections"][0]["options"]], ["Palace"])
        self.assertEqual(r["trip"]["hotel_preferences"], "upscale")
        self.assertEqual(r["trip"]["hotel_requirements"], ["pool"])

    def test_unsupported_filter_repaired_before_any_provider(self):
        bad = plan(**TRIP, mandatory_amenities=[dict(amenity="pool", verbatim_requirement="must have pool")])
        r = self.turn("I prefer a luxurious hotel in 7 days for 4 days", bad, plan(**TRIP), "Review the plans.")
        self.assert_searches(FULL)
        self.assertFalse(r["trip"]["hotel_requirements"])

    def test_unverified_flight_constraints_are_not_applied(self):
        wrong = plan("options", services=["flight"], cabin={"value":"business", "verbatim_request":"business"}, **TRIP)
        r = self.turn("Only flight fares in 7 days for 4 days", wrong, plan("options", services=["flight"], **TRIP), review())
        self.assertIsNone(r["trip"]["cabin"])
        self.assert_searches(["flight"])

    def test_schema_does_not_ask_for_derived_nights_or_duplicate_searches(self):
        fields = plan_format(strict=False)["json_schema"]["schema"]["properties"]
        self.assertNotIn("nights", fields)
        self.assertNotIn("days", fields)
        self.assertIn("time_facts", fields)
        self.assertNotIn("search_travel", fields["tasks"]["anyOf"][0]["items"]["properties"]["tool"]["enum"])

    def test_normalized_quote_keeps_numbers_and_relative_calendar_math(self):
        self.assertIsNone(source_span("7 days", "17 days"))
        self.assertIsNone(source_span("after 7 days", "aftr 8 days"))
        r = self.turn("A four-day holiday from Mumbai to Delhi aftr seven days.",
                      plan(origin="Mumbai", destination="Delhi", days=4, time_facts=[
                          dict(role="departure_date", phrase="after seven days", value=7, unit="days",
                               reference="today", iso_date="2026-12-30")]), review(recommended_plan=1))
        self.assertEqual(r["trip"]["departure_date"], "2026-12-26")
        self.assertEqual(r["completion"]["itinerary_days"], 4)

    def test_length_cannot_double_as_an_independent_return_offset(self):
        dates = [dict(role="departure_date", phrase="after seven days", value=7, unit="days", reference="today"),
                 dict(role="return_date", phrase="four-day holiday", value=4, unit="days", reference="departure_date")]
        args = dict(origin="Mumbai", destination="Delhi", duration=dict(value=4, unit="days", phrase="four-day"),
                    time_facts=dates)
        r = self.turn("A four-day holiday from Mumbai to Delhi aftr seven days.", plan(**args), review())
        self.assertEqual(r["completion"]["itinerary_days"], 4)
        self.assertIsNone(r["trip"]["return_date"])
        dates[1]["phrase"] = "return four days later"
        self.provider.calls.clear()
        r = self.turn("A four-day holiday aftr seven days, return four days later", plan(**args))
        self.assertEqual(r["completion"]["status"], "needs_input")
        self.assertFalse(self.provider.calls)

    def test_schema_tasks_decode_and_no_implicit_search(self):
        t = task("sum", "calculate_budget")
        t["arguments"] = json.dumps({"operation": "sum", "amounts": [10, 32]})
        self.turn("How much is 10 and 32?", plan("inspect", tasks=[t]), "42")
        self.assertIn("4200", self.model.invoke.call_args.args[0][-1].content)
        self.assertFalse(self.provider.calls)
