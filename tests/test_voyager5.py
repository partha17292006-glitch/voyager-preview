"""Voyager 5: flexible-scope chat planning with a scripted model and simulated providers."""
import json
import secrets
import unittest
from datetime import date
from unittest.mock import Mock, patch
from uuid import uuid4

from langchain_core.messages import AIMessage, ToolMessage

from evaluation.benchmark import offline
from voyager.plan import Brief, TripPlan, assumptions, missing, numbers, optional, problems, requests, stale, stay
from voyager.tools import registry

TODAY = date(2026, 12, 19)


def brief(words, **fields):
    """An update_brief call. The words show which part of the message the facts came from."""
    return fields


def calls(*specs):
    return AIMessage(content="", tool_calls=[dict(id=str(uuid4()), name=name, args=args) for name, args in specs])


class PlanRules(unittest.TestCase):
    def test_flight_only_never_asks_about_stays(self):
        plan = TripPlan(scope=["flight"], brief=Brief(origin="Delhi", destination="Jaipur"))
        fields = [f for f, _ in missing(plan)]
        self.assertEqual(fields, ["departure_date"])
        self.assertTrue(any("how many" in q for q in optional(plan)))  # asked in passing, never blocking
        self.assertNotIn("check_in", fields)
        self.assertNotIn("days", fields)

    def test_hotel_only_needs_stay_dates_not_origin(self):
        plan = TripPlan(scope=["hotel"], brief=Brief(destination="Goa", adults=2))
        self.assertEqual([f for f, _ in missing(plan)], ["check_in", "nights"])  # asked together, once
        plan.brief.check_in = date(2027, 1, 5)
        self.assertEqual([f for f, _ in missing(plan)], ["nights"])
        plan.brief.nights = 3
        self.assertEqual(missing(plan), [])

    def test_shared_dates_keep_services_consistent(self):
        plan = TripPlan(scope=["flight", "hotel", "activity"],
                        brief=Brief(origin="Delhi", destination="Jaipur", departure_date=date(2027, 1, 9),
                                    nights=3, adults=2))
        built = requests(plan, plan.scope)
        self.assertEqual(built["flight"]["return_date"], "2027-01-12")
        self.assertEqual((built["hotel"]["check_in"], built["hotel"]["check_out"]), ("2027-01-09", "2027-01-12"))
        self.assertEqual((built["activity"]["start_date"], built["activity"]["days"]), ("2027-01-09", 4))
        self.assertEqual(built["hotel"]["currency"], "INR")

    def test_one_question_settles_the_length_of_the_trip(self):
        def fields(**brief):
            return [f for f, _ in missing(TripPlan(scope=brief.pop("scope", ["flight", "hotel", "activity"]), brief=Brief(
                origin="Delhi", destination="Jaipur", **brief)))]
        self.assertEqual(fields(), ["departure_date", "nights"])
        self.assertEqual(fields(departure_date=date(2027, 1, 9)), ["nights"])
        for known in (dict(nights=2), dict(days=3), dict(return_date=date(2027, 1, 12))):
            self.assertEqual(fields(**known), ["departure_date"], known)
        self.assertEqual(fields(scope=["flight"], round_trip=True), ["departure_date", "return_date"])
        self.assertEqual(fields(scope=["flight"], round_trip=True, nights=2), ["departure_date"])
        self.assertEqual(fields(scope=["activity"]), ["days"])
        self.assertEqual(fields(scope=["activity"], return_date=date(2027, 1, 12)), ["days"])
        self.assertEqual(fields(scope=["activity"], days=1), [])

    def test_one_way_flight_with_stay_is_respected(self):
        plan = TripPlan(scope=["flight", "hotel"], brief=Brief(origin="Delhi", destination="Goa", round_trip=False,
                                                               departure_date=date(2027, 1, 9), nights=2, adults=1))
        self.assertNotIn("return_date", requests(plan, ["flight"])["flight"])

    def test_contradictions_block(self):
        plan = TripPlan(scope=["hotel"], brief=Brief(destination="Goa", check_in=date(2027, 1, 9),
                                                     check_out=date(2027, 1, 12), nights=5, adults=1))
        self.assertTrue(problems(plan, TODAY))
        plan.brief = Brief(destination="Goa", departure_date=date(2026, 12, 1), adults=1)
        self.assertIn("passed", problems(plan, TODAY)[0])
        # An unclear budget matters for estimates only. It must not hold up a search.
        plan.brief = Brief(destination="Goa", budget=50000, adults=2)
        self.assertEqual(problems(plan, TODAY), [])
        self.assertIn("per person", optional(plan)[0])

    def test_unknown_currency_is_asked_not_defaulted(self):
        plan = TripPlan(scope=["hotel"], brief=Brief(destination="Lisbon", check_in=date(2027, 2, 1),
                                                     nights=2, adults=1))
        self.assertEqual([f for f, _ in missing(plan)], ["currency"])
        plan.brief.origin = "Mumbai"
        self.assertEqual(missing(plan), [])

    def test_stale_after_fact_change(self):
        from voyager.plan import fingerprint
        plan = TripPlan(scope=["hotel"], brief=Brief(destination="Goa", check_in=date(2027, 1, 9), nights=2, adults=1))
        plan.results["hotel"] = dict(status="ok", dataset_id="hotel_x", request=fingerprint(requests(plan, ["hotel"])["hotel"]))
        self.assertFalse(stale(plan, "hotel"))
        plan.brief.nights = 4
        self.assertTrue(stale(plan, "hotel"))
        self.assertEqual(stay(plan.brief)[1], date(2027, 1, 13))

    def test_one_reader_for_every_way_of_writing_an_amount(self):
        for text, value in (("60k for both", 60000), ("1.5 lakh total", 150000), ("Rs 1,50,000", 150000), ("24,129", 24129),
                            ("24 129", 24129), ("24\u202f129", 24129), ("24\u00a0129", 24129), ("under 40000", 40000)):
            self.assertIn(value, numbers(text), text)

    def test_dates_use_only_calendar_arithmetic(self):
        from voyager.tools import RelativeDate, read_date
        self.assertEqual(read_date("2027-01-09", {}, TODAY), date(2027, 1, 9))
        self.assertEqual(read_date("2026-01-09", {}, TODAY), date(2027, 1, 9))  # the next one, never a past day
        self.assertEqual(read_date("2026-12-19", {}, TODAY), TODAY)
        self.assertEqual(read_date(RelativeDate(unit="friday", value=2), {}, TODAY), date(2027, 1, 1))
        self.assertEqual(read_date("2027-01-09 Saturday", {}, TODAY), date(2027, 1, 9))  # as the tools show it
        for bad in ("next friday", "2027-02-31", " ", "9 jan"):
            with self.assertRaises(ValueError):
                read_date(bad, {}, TODAY)

    def test_assumptions_are_listed(self):
        plan = TripPlan(scope=["flight", "hotel"], brief=Brief(origin="Delhi", destination="Goa", adults=2,
                                                               departure_date=date(2027, 1, 9), nights=3))
        self.assertIn("Return flight on Tue 12 Jan assumed. Say if you need one way only.", assumptions(plan))
        self.assertIn("Prices in INR.", assumptions(plan))
        self.assertNotIn("Prices for 1 adult.", assumptions(plan))
        plan.brief.adults = None
        self.assertIn("Prices for 1 adult.", assumptions(plan))
        plan.brief.round_trip = False
        self.assertFalse(any("Return flight" in a for a in assumptions(plan)))
        plan = TripPlan(scope=["hotel"], brief=Brief(destination="Goa", check_in=date(2027, 1, 9), days=5))
        self.assertIn("5 days read as 4 nights, checking out Wed 13 Jan.", assumptions(plan))
        plan.brief.nights = 5
        self.assertFalse(any("read as" in a for a in assumptions(plan)))

    def test_airports_for_unusual_names(self):
        from voyager.airports import resolve
        self.assertEqual(resolve("Milan"), ("MXP", None))  # listed under the town Ferno
        self.assertEqual(resolve("Venice"), ("VCE", None))  # listed as Venezia
        self.assertIn("IAD", resolve("Washington")[1])  # Dulles is no longer missed
        self.assertIn("DCA", resolve("Washington")[1])
        from voyager.airports import main_airport
        self.assertEqual(main_airport("Delhi"), "DEL")  # Hindon is nearer to the centre but small
        self.assertIsNone(main_airport("Bali"))
        for place in ("Gurgaon", "Pondicherry", "Coorg", "Delhi"):
            self.assertEqual(resolve(place), (None, None), place)  # the Indian directory compares nearby airports
        self.assertIn("nearest airport", resolve("Kyoto")[1])
        self.assertEqual(resolve("Bali"), ("DPS", None))
        self.assertIn("LHR", resolve("London")[1])

    def test_registry_schemas_are_compact(self):
        definitions = registry().definitions
        self.assertEqual(len(definitions), 7)
        self.assertLess(len(json.dumps(definitions)), 9000)


class Conversation(unittest.TestCase):
    def setUp(self):
        self.model = Mock()
        self.model.bind_tools.return_value = self.model
        self.client, self.provider = self.enterContext(offline(model=self.model, engine="v5"))
        self.headers = {"Authorization": "Bearer " + secrets.token_urlsafe(32)}
        self.thread = str(uuid4())

    def turn(self, prompt, *responses):
        self.provider.calls.clear()
        replies = iter(responses)
        seen = []

        def respond(messages):
            seen.append(messages)
            value = next(replies)
            return AIMessage(content=value) if isinstance(value, str) else value
        self.model.invoke.side_effect = respond
        response = self.client.post("/chat", headers=self.headers,
                                    json=dict(thread_id=self.thread, turn_id=str(uuid4()), prompt=prompt))
        self.assertEqual(response.status_code, 200, response.text)
        self.context = seen[0]
        self.reports = [json.loads(m.content) for m in seen[-1] if isinstance(m, ToolMessage)]
        return response.json()

    def services_called(self):
        return sorted({service for service, _ in self.provider.calls})

    def test_flight_only_then_add_hotel(self):
        data = self.turn("I want to fly from Delhi to Jaipur",
                         calls(("update_brief", brief("fly from Delhi to Jaipur", origin="Delhi",
                                                     destination="Jaipur", scope=["flight"]))),
                         "Which date, and how many travelers?")
        self.assertEqual(self.provider.calls, [])
        self.assertEqual(data["trip_plan"]["scope"], ["flight"])
        self.assertTrue(all("hotel" not in q and "check" not in q for q in data["trip_plan"]["missing"]))
        self.assertEqual(self.reports[0]["data"]["missing"],
                         ["Which date do you want to fly, or which days should I compare?"])

        data = self.turn("on 9 jan 2027, just me",
                         calls(("update_brief", brief("on 9 jan 2027, just me", departure_date="2027-01-09",
                                                     adults=1))),
                         calls(("search_travel", dict(services=["flight"]))),
                         "Here are flights from Delhi to Jaipur.")
        self.assertEqual(self.services_called(), ["flight"])
        self.assertEqual([s["section"] for s in data["sections"]], ["flight"])  # shown even without present_results
        self.assertEqual(data["trip_plan"]["services"]["flight"]["status"], "ok")
        self.assertNotIn("hotel", data["trip_plan"]["services"])
        self.assertEqual(data["trip_plan"]["brief"]["journey"], "one way")
        self.assertIn("TRIP_PLAN", self.context[-2].content)

        data = self.turn("add a hotel for 3 nights",
                         calls(("update_brief", brief("add a hotel for 3 nights", add_services=["hotel"],
                                                     nights=3))),
                         calls(("search_travel", dict(services=["hotel"]))),
                         "Here are stays in Jaipur.")
        self.assertEqual(self.services_called(), ["hotel"])
        params = self.provider.calls[0][1]
        self.assertEqual((params["check_in_date"], params["check_out_date"], params["adults"]),
                         ("2027-01-09", "2027-01-12", 1))
        self.assertEqual(data["trip_plan"]["scope"], ["flight", "hotel"])
        # Adding a stay must not silently turn the one-way fares into a return trip.
        self.assertFalse(data["trip_plan"]["services"]["flight"]["stale"])
        self.assertEqual(data["trip_plan"]["brief"]["journey"], "one way")

    def test_undecided_traveler_gets_a_suggestion_hint(self):
        data = self.turn("somewhere cool in january with my wife",
                         calls(("update_brief", brief("somewhere cool in january with my wife", adults=2))),
                         "Shimla for snow, Udaipur for lakes. Which appeals?")
        self.assertIn("suggest", self.reports[0]["data"]["hint"])
        self.assertNotIn("departure_date", data["trip_plan"]["brief"])

    def test_past_year_is_rolled_forward(self):
        data = self.turn("jaipur from delhi on 9 jan, flights only, just me",
                         calls(("update_brief", brief("jaipur from delhi on 9 jan, flights only, just me",
                                                     scope=["flight"], origin="Delhi", destination="Jaipur",
                                                     departure_date="2026-01-09", adults=1))), "Searching?")
        self.assertEqual(data["trip_plan"]["brief"]["departure_date"], "2027-01-09")
        self.assertEqual(data["trip_plan"]["issues"], [])

    def test_a_change_is_reported_as_old_and_new(self):
        self.turn("trip to Jaipur for 2", calls(("update_brief", dict(destination="Jaipur", adults=2))), "Ok.")
        data = self.turn("sorry, Udaipur", calls(("update_brief", dict(destination="Udaipur", adults=2))), "Udaipur it is.")
        self.assertEqual(self.reports[0]["data"]["changed"], {"destination": "Jaipur -> Udaipur"})
        self.turn("on 9 jan", calls(("update_brief", dict(departure_date="2027-01-09"))), "Saturday the 9th.")
        self.assertEqual(self.reports[0]["data"]["changed"], {"departure_date": "2027-01-09 Saturday"})
        self.assertEqual(data["trip_plan"]["brief"]["adults"], 2)

    def test_one_unusable_value_does_not_lose_the_rest(self):
        data = self.turn("Jaipur next friday", calls(("update_brief", dict(destination="Jaipur",
                                                                          departure_date="next friday"))), "Ok.")
        self.assertEqual(data["trip_plan"]["brief"]["destination"], "Jaipur")
        self.assertEqual(set(self.reports[0]["data"]["not_saved"]), {"departure_date"})
        self.assertIn("relative date", self.reports[0]["data"]["not_saved"]["departure_date"])

    def test_an_open_day_is_compared_and_an_unknown_field_is_explained(self):
        self.turn("cheapest flight delhi to jaipur next week",
                  calls(("update_brief", dict(services=["flight"], origin="DEL"))),
                  calls(("update_brief", dict(scope=["flight"], origin="DEL", destination="JAI"))), "Comparing.")
        self.assertIn("only these fields: scope, add_services", self.reports[0]["error"])
        self.assertNotIn("services=", self.reports[0]["error"])
        self.assertIn("do not ask for a date", self.reports[1]["data"]["hint"])
        self.turn("somewhere warm", calls(("update_brief", dict(destination="None", origin="null", adults=2))), "Goa?")
        self.assertEqual(self.reports[0]["data"]["changed"], {"adults": 2})  # "None" is not a place
        self.assertIn("Then come Sun 20 Dec, Mon 21 Dec,", self.context[0].content)  # the model never counts weekdays

    def test_party_size_never_blocks_a_search(self):
        data = self.turn("flights delhi to jaipur 9 jan",
                         calls(("update_brief", dict(scope=["flight"], origin="Delhi", destination="Jaipur",
                                                     departure_date="2027-01-09")),
                               ("search_travel", dict(services=["flight"]))), "Here are flights for one adult.")
        self.assertEqual(self.services_called(), ["flight"])
        self.assertIn("Prices for 1 adult.", data["trip_plan"]["assumptions"])

    def test_the_model_can_search_again_in_its_own_words(self):
        facts = dict(scope=["hotel"], destination="Jaipur", check_in="2027-01-09", nights=2, adults=2,
                     notes=["near a stepwell, grandmother cannot climb stairs"])
        data = self.turn("hotel in jaipur near a stepwell, my grandmother can't climb stairs",
                         calls(("update_brief", facts), ("search_travel", dict(services=["hotel"]))),
                         calls(("search_travel", dict(services=["hotel"], departure_dates=[],
                                                      look_for="hotels with lift near stepwell"))),
                         "These two look closest.")
        self.assertEqual([p["q"] for _, p in self.provider.calls], ["Jaipur", "hotels with lift near stepwell in Jaipur"])
        self.assertEqual(data["trip_plan"]["brief"]["notes"], facts["notes"])
        self.assertFalse(data["trip_plan"]["services"]["hotel"]["stale"])
        self.turn("and places like that", calls(("update_brief", dict(add_services=["activity"], days=3)),
                                                ("search_travel", dict(services=["activity"], look_for="stepwells"))), "Ok.")
        self.assertIn("stepwells", self.provider.calls[0][1]["q"])

    def test_the_model_sees_every_result_when_the_setting_allows(self):
        self.provider.fault = "many"
        prompt = "flights from DEL to JAI on 9 jan 2027"
        search = calls(("update_brief", dict(scope=["flight"], origin="DEL", destination="JAI",
                                             departure_date="2027-01-09")), ("search_travel", dict(services=["flight"])))
        for limit, seen in (("12", 6), ("0", 48)):
            self.thread = str(uuid4())
            with patch.dict("os.environ", TOOL_RESULT_LIMIT=limit, TOOL_RESULT_CHARS="16000"):
                self.turn(prompt, search, "Ok.")
            page = self.reports[-1]["data"]
            self.assertEqual(len(page["rows"]), seen)
            self.assertEqual("preview" in page, seen < 48)  # a partial list says so

    def test_dates_to_compare_can_be_relative(self):
        saturdays = [{"reference": "2027-01-01", "unit": "saturday", "value": n} for n in (1, 2, 3)]
        self.turn("DEL to JAI any saturday in january",
                  calls(("update_brief", dict(scope=["flight"], origin="DEL", destination="JAI")),
                        ("search_travel", dict(services=["flight"], departure_dates=saturdays))), "Compared.")
        self.assertEqual({p["outbound_date"] for _, p in self.provider.calls}, {"2027-01-02", "2027-01-09", "2027-01-16"})

    def test_a_pick_cannot_change_the_saved_day(self):
        self.turn("cheapest day for DEL to JAI, 9 or 10 jan",
                  calls(("update_brief", dict(scope=["flight"], origin="DEL", destination="JAI")),
                        ("search_travel", dict(services=["flight"], departure_dates=["2027-01-09", "2027-01-10"]))),
                  "9 or 10 Jan.")
        self.assertIn("Days checked: Sat 09 Jan 2027 (from INR 3,500), Sun 10 Jan 2027 (from INR 3,500).",
                      self.reports[-1]["message"])
        both_days = self.reports[-1]["data"]["dataset_id"]
        data = self.turn("the 10th", calls(("update_brief", dict(departure_date="2027-01-10")),
                                           ("choose_option", dict(service="flight", position=1, dataset_id=both_days))), "Ok.")
        self.assertIn("the trip is saved for Sun 10 Jan", self.reports[-1]["message"])
        self.assertEqual(data["trip_plan"]["brief"]["departure_date"], "2027-01-10")

    def test_search_refused_until_details_known(self):
        data = self.turn("hotels in Goa please",
                         calls(("update_brief", brief("hotels in Goa", destination="Goa", scope=["hotel"]))),
                         calls(("search_travel", dict(services=["hotel"]))),
                         "When do you check in?")
        self.assertEqual(self.provider.calls, [])
        self.assertEqual(self.reports[-1]["status"], "needs_input")
        self.assertEqual(data["completion"]["status"], "needs_input")

    def test_complete_trip_with_itinerary_edit_and_budget(self):
        prompt = "Plan a complete trip from Delhi to Jaipur on 9 Jan 2027 for 3 nights, 1 adult, I love art"
        self.turn(prompt,
                  calls(("update_brief", brief(prompt, scope=["flight", "hotel", "activity"], origin="Delhi",
                                              destination="Jaipur", departure_date="2027-01-09", nights=3, adults=1,
                                              interests="art"))),
                  calls(("search_travel", dict(services=["flight", "hotel", "activity"]))),
                  calls(("choose_option", dict(service="flight", position=1))),
                  calls(("plan_itinerary", dict(must_see=["Art Museum"]))),
                  "Your 4-day plan is ready.")
        self.assertEqual(self.services_called(), ["activity", "flight", "hotel"])
        statuses = [r["status"] for r in self.reports]
        self.assertEqual(statuses[-1], "ok", self.reports[-1])

        data = self.turn("skip the market and estimate the total cost",
                         calls(("plan_itinerary", dict(skip=["Market"]))),
                         calls(("estimate_budget", {})),
                         "Here is the estimate.")
        self.assertEqual(self.provider.calls, [])  # edits and costs reuse saved quotes
        plan = data["trip_plan"]
        itinerary = plan["services"]["activity"]["itinerary"]
        visits = " ".join(v for row in itinerary["rows"] for v in row["visits"])
        self.assertNotIn("Market", visits)
        self.assertIn("Art Museum", visits)
        self.assertEqual(plan["estimate"]["kind"], "full", self.reports[-1])
        self.assertTrue(data["comparison"]["plans"])

    def test_checkout_correction_replaces_nights(self):
        self.turn("hotel in Goa from 2027-01-09 for 3 nights, 2 adults",
                  calls(("update_brief", brief("hotel in Goa from 2027-01-09 for 3 nights, 2 adults", scope=["hotel"],
                                              destination="Goa", check_in="2027-01-09", nights=3, adults=2))), "Ok.")
        data = self.turn("actually check out on 2027-01-15",
                         calls(("update_brief", brief("check out on 2027-01-15", check_out="2027-01-15"))), "Ok.")
        self.assertEqual(data["trip_plan"]["issues"], [])
        self.assertNotIn("nights", data["trip_plan"]["brief"])
        self.assertEqual(data["trip_plan"]["brief"]["check_in"], "2027-01-09")

    def test_compare_dates_keeps_trip_length_and_choice_confirms_date(self):
        prompt = "return flight Delhi to Jaipur for 3 nights, 1 adult, cheapest of 9, 10 Jan 2027"
        data = self.turn(prompt,
                         calls(("update_brief", brief(prompt, scope=["flight"], origin="DEL", destination="JAI",
                                                     round_trip=True, nights=3, adults=1))),
                         calls(("search_travel", dict(services=["flight"],
                                                      departure_dates=["2027-01-09", "2027-01-10"]))),
                         "Compared both dates.")
        pairs = {(p["outbound_date"], p["return_date"]) for _, p in self.provider.calls}
        self.assertEqual(pairs, {("2027-01-09", "2027-01-12"), ("2027-01-10", "2027-01-13")})
        self.assertNotIn("departure_date", data["trip_plan"]["brief"])  # candidates are not a decision
        count = data["trip_plan"]["services"]["flight"]["count"]
        data = self.turn("I'll take the last one", calls(("choose_option", dict(service="flight", position=count))), "Done.")
        flight = data["trip_plan"]["services"]["flight"]
        self.assertEqual(data["trip_plan"]["brief"]["departure_date"], "2027-01-10")
        self.assertFalse(flight["stale"])
        self.assertTrue(flight["selected"]["departure"].startswith("2027-01-10"))

    def test_international_airports(self):
        prompt = "flight from Mumbai to Bali on 2027-01-09, one way, 1 adult"
        self.turn(prompt,
                  calls(("update_brief", brief(prompt, scope=["flight"], origin="Mumbai", destination="Bali",
                                              departure_date="2027-01-09", round_trip=False, adults=1))),
                  calls(("search_travel", dict(services=["flight"]))), "Here are fares.")
        self.assertEqual({p["arrival_id"] for _, p in self.provider.calls}, {"DPS"})
        self.turn("make it London instead",
                  calls(("update_brief", brief("make it London", destination="London"))),
                  calls(("search_travel", dict(services=["flight"]))), "Heathrow or Gatwick?")
        self.assertEqual(self.provider.calls, [])
        self.assertIn("LHR", self.reports[-1]["message"])

    def test_pace_change_reuses_places(self):
        prompt = "things to do in Jaipur for 3 days from 2027-01-09, 1 adult"
        self.turn(prompt,
                  calls(("update_brief", brief(prompt, scope=["activity"], destination="Jaipur",
                                              check_in="2027-01-09", days=3, adults=1))),
                  calls(("search_travel", dict(services=["activity"]))),
                  calls(("plan_itinerary", dict(pace="packed"))), "Ready.")
        data = self.turn("too busy, make it relaxed", calls(("plan_itinerary", dict(pace="relaxed"))), "Relaxed.")
        self.assertEqual(self.provider.calls, [])
        rows = data["trip_plan"]["services"]["activity"]["itinerary"]["rows"]
        self.assertEqual(len(rows), 3)
        self.assertLessEqual(max(len(r["visits"]) for r in rows), 1)

    def test_partial_estimate_with_flight_and_stay(self):
        prompt = "flight and hotel Delhi to Jaipur 2027-01-09 for 3 nights, 2 adults, budget 60000"
        self.turn(prompt,
                  calls(("update_brief", brief(prompt, scope=["flight", "hotel"], origin="DEL", destination="Jaipur",
                                              departure_date="2027-01-09", nights=3, adults=2, budget=60000))),
                  calls(("search_travel", dict(services=["flight", "hotel"]))),
                  calls(("estimate_budget", {})), "Is that for both of you?")
        self.assertEqual(self.services_called(), ["flight", "hotel"])
        self.assertIn("per person", self.reports[-1]["message"])
        data = self.turn("for both of us",
                         calls(("update_brief", brief("for both of us", budget_basis="group"))),
                         calls(("estimate_budget", {})), "Within budget.")
        self.assertEqual(self.provider.calls, [])
        estimate = data["trip_plan"]["estimate"]
        self.assertEqual(estimate["total"], sum(r["amount"] for r in estimate["rows"]))
        self.assertTrue(estimate["within_budget"])
        self.assertNotIn("activity", data["trip_plan"]["services"])

    def test_provider_failure_keeps_other_results(self):
        self.provider.fault = "hotel"
        prompt = "flight and hotel Delhi to Jaipur 2027-01-09 for 3 nights, 1 adult"
        data = self.turn(prompt,
                         calls(("update_brief", brief(prompt, scope=["flight", "hotel"], origin="DEL",
                                                     destination="Jaipur", departure_date="2027-01-09", nights=3, adults=1))),
                         calls(("search_travel", dict(services=["flight", "hotel"]))), "Hotels failed.")
        services = data["trip_plan"]["services"]
        self.assertEqual((services["flight"]["status"], services["hotel"]["status"]), ("ok", "error"))
        self.assertEqual(data["completion"]["status"], "partial")

    def test_sessions_are_isolated(self):
        self.turn("fly from Delhi to Jaipur",
                  calls(("update_brief", brief("fly from Delhi to Jaipur", origin="Delhi", destination="Jaipur",
                                              scope=["flight"]))), "When?")
        self.thread = str(uuid4())
        self.assertIsNone(self.turn("hello", "Hi! Where to?")["trip_plan"])

    def test_wrong_destination_after_a_complete_plan(self):
        prompt = "Plan a complete trip from Delhi to Jaipur on 9 Jan 2027 for 3 nights, 2 adults, budget 60000 total"
        self.turn(prompt,
                  calls(("update_brief", brief(prompt, scope=["flight", "hotel", "activity"], origin="Delhi",
                                              destination="Jaipur", country="India", departure_date="2027-01-09",
                                              nights=3, adults=2, budget=60000, budget_basis="group"))),
                  calls(("search_travel", dict(services=["flight", "hotel", "activity"]))),
                  calls(("choose_option", dict(service="hotel", position=1))),
                  calls(("plan_itinerary", dict(skip=["Market"]))),
                  calls(("estimate_budget", {})), "Your plan is ready.")

        # Correct only the destination. The model reports the change but has not searched yet.
        data = self.turn("sorry, the destination was wrong, it should be Udaipur. everything else is the same",
                         calls(("update_brief", brief("it should be Udaipur", destination="Udaipur"))),
                         "Updated to Udaipur. Searching again.")
        plan = data["trip_plan"]
        saved = plan["brief"]
        self.assertEqual((saved["origin"], saved["departure_date"], saved["nights"], saved["adults"], saved["budget"]),
                         ("Delhi", "2027-01-09", 3, 2, 60000))  # everything else kept
        self.assertNotIn("country", saved)  # "India" belonged to the old place; Udaipur is still inferred as INR
        self.assertEqual(plan["missing"], [])
        for service in ("flight", "hotel", "activity"):
            self.assertTrue(plan["services"][service]["stale"], service)
            self.assertNotIn("selected", plan["services"][service])  # the Jaipur hotel is no longer chosen
        self.assertNotIn("itinerary", plan["services"]["activity"])
        self.assertNotIn("estimate", plan)

        # A cost or itinerary built on Jaipur quotes is refused until a new search.
        self.turn("what will it cost now?", calls(("estimate_budget", {})), "I need to search Udaipur first.")
        self.assertEqual(self.reports[-1]["status"], "needs_input")
        self.assertEqual(self.provider.calls, [])

        data = self.turn("ok search again",
                         calls(("search_travel", dict(services=["flight", "hotel", "activity"]))),
                         calls(("plan_itinerary", {})), calls(("estimate_budget", {})), "Your Udaipur plan.")
        self.assertEqual({p["arrival_id"] for s, p in self.provider.calls if s == "flight"}, {"UDR"})
        self.assertTrue(all("Udaipur" in p["q"] for s, p in self.provider.calls if s != "flight"))
        flight_dates = {(p["outbound_date"], p.get("return_date")) for s, p in self.provider.calls if s == "flight"}
        self.assertEqual(flight_dates, {("2027-01-09", "2027-01-12")})
        plan = data["trip_plan"]
        self.assertFalse(any(plan["services"][s]["stale"] for s in plan["scope"]))
        self.assertTrue(plan["services"]["activity"]["itinerary"]["rows"])  # the old "skip Market" was dropped
        self.assertEqual(plan["estimate"]["kind"], "full")

    def test_correction_resets_selection(self):
        prompt = "flight from Delhi to Jaipur on 2027-01-09 for 1 adult"
        self.turn(prompt,
                  calls(("update_brief", brief(prompt, scope=["flight"], origin="Delhi", destination="Jaipur",
                                              departure_date="2027-01-09", adults=1))),
                  calls(("search_travel", dict(services=["flight"]))),
                  calls(("choose_option", dict(service="flight", position=2))),
                  "Chosen.")
        data = self.turn("sorry, make it 2027-01-10",
                         calls(("update_brief", brief("make it 2027-01-10", departure_date="2027-01-10"))),
                         "Updated. Shall I search again?")
        flight = data["trip_plan"]["services"]["flight"]
        self.assertTrue(flight["stale"])
        self.assertNotIn("selected", flight)

    # ------------------------------------------------------------ hardening regressions

    def test_relative_dates_are_computed_by_code(self):
        data = self.turn("hotel in Goa, we arrive 4 days after new year and leave a week later, 2 of us",
                         calls(("update_brief", dict(
                             scope=["hotel"], destination="Goa", adults=2,
                             check_in={"reference": "2027-01-01", "unit": "days", "value": 4},
                             check_out={"reference": "check_in", "unit": "weeks", "value": 1}))), "Ok.")
        saved = data["trip_plan"]["brief"]
        self.assertEqual((saved["check_in"], saved["check_out"]), ("2027-01-05", "2027-01-12"))
        self.assertIn("Check-in worked out as Tue 05 Jan 2027.", data["trip_plan"]["assumptions"])
        # The weekday after a Saturday (19 Dec 2026) is Friday 25 Dec; 2 means the one after.
        data = self.turn("actually next friday, the week after",
                         calls(("update_brief", dict(check_in={"unit": "friday", "value": 2}))), "Ok.")
        self.assertEqual(data["trip_plan"]["brief"]["check_in"], "2027-01-01")
        self.turn("fly home 2 days after the flight out",
                  calls(("update_brief", dict(return_date={"reference": "departure_date", "unit": "days", "value": 2}))),
                  "Ok.")  # a hotel-only plan has no flight departure to count from
        self.assertIn("not known yet", self.reports[0]["data"]["not_saved"]["return_date"])

    def test_reply_amounts_must_come_from_tools(self):
        prompt = "flights from Delhi to Jaipur on 9 jan 2027 for 2 adults"
        data = self.turn(prompt,
                         calls(("update_brief", brief(prompt, scope=["flight"], origin="Delhi", destination="Jaipur",
                                                      departure_date="2027-01-09", adults=2))),
                         calls(("search_travel", dict(services=["flight"]))),
                         "The whole trip costs ₹1,234 and fits your budget!",
                         "Here are the flights. Compare fares on the cards.")
        self.assertEqual(data["reply"], "Here are the flights. Compare fares on the cards.")
        self.assertIn("VOYAGER CHECK", self.model.invoke.call_args.args[0][-1].content)
        # The rewrite sees the results already found, so it does not search again.
        self.assertTrue(any(isinstance(m, ToolMessage) for m in self.model.invoke.call_args.args[0]))
        self.assertIn("₹1,234", self.model.invoke.call_args.args[0][-1].content)

        cheapest = data["trip_plan"]["services"]["flight"]["from_price"]
        honest = f"Fares start at ₹{cheapest:,.0f}, about ₹{cheapest / 2:,.0f} each."
        data = self.turn("which is cheapest?", honest)
        self.assertEqual(data["reply"], honest)  # tool prices and a correct per-person split pass unchanged

        data = self.turn("total?", "It's ₹99,999 all in.", "It's ₹99,999 all in, trust me.")
        self.assertIn("I couldn't match ₹99,999", data["reply"])

    def test_options_named_in_the_reply_must_exist(self):
        facts = dict(scope=["hotel"], destination="Jaipur", check_in="2027-01-09", nights=2, adults=2)
        data = self.turn("hotel in jaipur 9 jan 2 nights", calls(("update_brief", facts),
                                                                 ("search_travel", dict(services=["hotel"]))),
                         "Pick **Hotel A** or **Hotel B**.", "I suggest **Garden**, it has Wi-Fi.")
        self.assertEqual(data["reply"], "I suggest **Garden**, it has Wi-Fi.")
        self.assertIn("Hotel A, Hotel B", self.model.invoke.call_args.args[0][-1].content)
        # A made-up price near the real ones is caught as well.
        data = self.turn("how much?", "**Garden** is ₹8,450 in total.", "**Garden** is ₹8,000 in total.")
        self.assertEqual(data["reply"], "**Garden** is ₹8,000 in total.")

    def test_budgeted_full_trip_always_gets_an_estimate(self):
        prompt = "Plan a complete trip from Delhi to Jaipur on 9 Jan 2027 for 3 nights, 2 adults, budget 60000 total"
        data = self.turn(prompt,
                         calls(("update_brief", brief(prompt, scope=["flight", "hotel", "activity"], origin="Delhi",
                                                      destination="Jaipur", departure_date="2027-01-09", nights=3,
                                                      adults=2, budget=60000, budget_basis="group"))),
                         calls(("search_travel", dict(services=["flight", "hotel", "activity"]))),
                         "Here are your options.")
        self.assertEqual(data["trip_plan"]["estimate"]["kind"], "full")
        self.assertTrue(data["comparison"])

    def test_notes_outlive_the_recent_messages(self):
        self.turn("btw my wife hates early morning flights",
                  calls(("update_brief", dict(notes=["Wife dislikes early morning flights"]))), "Noted!")
        for i in range(5):
            self.turn(f"question {i}", f"answer {i}")
        context = " ".join(m.content for m in self.context)
        self.assertNotIn("btw my wife", context)  # the message itself has scrolled away
        self.assertIn("Wife dislikes early morning flights", context)

    def test_dependents_follow_their_fact(self):
        prompt = "one way flight from Delhi to Jaipur on 9 jan 2027, 1 adult, from DEL"
        self.turn(prompt, calls(("update_brief", brief(prompt, scope=["flight"], origin="Delhi", origin_airport="DEL",
                                                      destination="Jaipur", departure_date="2027-01-09", adults=1))),
                  "Ok.")
        data = self.turn("actually from Mumbai", calls(("update_brief", brief("from Mumbai", origin="Mumbai"))), "Ok.")
        self.assertNotIn("origin_airport", data["trip_plan"]["brief"])
        data = self.turn("return on 12 jan", calls(("update_brief", brief("return on 12 jan", return_date="2027-01-12"))),
                         "Ok.")
        self.assertEqual(data["trip_plan"]["brief"]["journey"], "round trip")
        data = self.turn("no, one way only", calls(("update_brief", brief("one way only", round_trip=False))), "Ok.")
        self.assertNotIn("return_date", data["trip_plan"]["brief"])
        self.assertEqual(data["trip_plan"]["brief"]["journey"], "one way")

    # ------------------------------------------------------------ ask, never guess

    TRIP = dict(scope=["flight", "hotel", "activity"], origin="DEL", destination="Jaipur", destination_airport="JAI", adults=1)

    def fares(self, **prices):
        """Give each departure day its own fare, such as d28=9000 for the 28th."""
        original = self.provider.search

        def search(params):
            data = original(params)
            if params["engine"] == "google_flights":
                for group in ("best_flights", "other_flights"):
                    for option in data.get(group) or []:
                        option["price"] = prices.get("d" + params["outbound_date"][-2:], 9999)
            return data
        self.enterContext(patch("providers.serp_flight.serp_search", search))

    def test_a_guess_is_never_saved_and_nothing_is_searched(self):
        data = self.turn("complete trip delhi to jaipur 9 jan, only me",
                         calls(("update_brief", dict(self.TRIP, departure_date="2027-01-09", nights=2, guessed=["nights"])),
                               ("search_travel", dict(services=["flight", "hotel", "activity"]))),
                         calls(("update_brief", dict(return_date="2027-01-11"))),  # the same guess in other words
                         "How many nights will you stay?")
        self.assertEqual(self.provider.calls, [])
        self.assertEqual(data["trip_plan"]["missing"], ["How many nights will you stay?"])
        self.assertNotIn("nights", data["trip_plan"]["brief"])
        self.assertNotIn("return_date", data["trip_plan"]["brief"])
        self.assertIn("never saved", self.reports[0]["data"]["not_saved"]["nights"])
        self.assertIn("never saved", self.reports[2]["data"]["not_saved"]["return_date"])
        self.assertEqual(data["completion"]["status"], "needs_input")
        data = self.turn("3 nights", calls(("update_brief", dict(nights=3)),
                                           ("search_travel", dict(services=["flight", "hotel", "activity"]))), "Ready.")
        self.assertEqual(self.services_called(), ["activity", "flight", "hotel"])
        self.assertEqual(data["trip_plan"]["brief"]["nights"], 3)

    def test_filling_a_reported_gap_without_a_new_message_is_questioned_once(self):
        first = calls(("update_brief", dict(self.TRIP, departure_date="2027-01-09")))
        fill = dict(nights=2)
        data = self.turn("complete trip delhi to jaipur 9 jan, only me", first,
                         calls(("update_brief", fill), ("search_travel", dict(services=["flight", "hotel"]))),
                         "How many nights?")
        self.assertEqual(self.provider.calls, [])
        self.assertEqual(data["trip_plan"]["missing"], ["How many nights will you stay?"])
        self.assertIn("Otherwise ask them", self.reports[1]["data"]["not_saved"]["nights"])
        # A detail the traveler did give, but the model first overlooked, still gets through.
        self.thread = str(uuid4())
        data = self.turn("complete trip delhi to jaipur 9 jan 2 nights, only me", first, calls(("update_brief", fill)),
                         calls(("update_brief", fill)), "Saved.")
        self.assertEqual(data["trip_plan"]["brief"]["nights"], 2)
        # So does a corrected format, which was never a gap.
        self.thread = str(uuid4())
        data = self.turn("flights delhi to jaipur 9 jan",
                         calls(("update_brief", dict(scope=["flight"], origin="DEL", destination="JAI", departure_date="9 jan"))),
                         calls(("update_brief", dict(departure_date="2027-01-09"))), "Saved.")
        self.assertEqual(data["trip_plan"]["brief"]["departure_date"], "2027-01-09")

    def test_more_days_than_the_limit_are_checked_in_parts(self):
        week = [f"2026-12-{d}" for d in (28, 29, 30, 31)] + ["2027-01-01", "2027-01-02", "2027-01-03"]
        self.fares(d28=9000, d29=7000, d30=8000, d31=9500, d01=5000, d02=6000, d03=6500)
        compare = calls(("search_travel", dict(services=["flight"], departure_dates=week)))
        data = self.turn("cheapest return flight DEL to JAI next week for 2 nights",
                         calls(("update_brief", dict(scope=["flight"], origin="DEL", destination="JAI", nights=2, round_trip=True))),
                         compare, "29 Dec is the cheapest of the three days checked.")
        self.assertEqual({p["outbound_date"] for _, p in self.provider.calls}, set(week[:3]))
        self.assertLessEqual(len(self.provider.calls), 6)
        note = data["trip_plan"]["assumptions"][0]
        self.assertIn("Tue 29 Dec 2026 (from INR 7,000)", note)
        self.assertIn("Not checked yet: Thu 31 Dec 2026 to Sun 03 Jan 2027.", note)
        self.assertIn(note, data["sections"][0]["message"])  # code shows it beside the cards
        # The preview starts with the cheapest flight of every day.
        page = self.reports[-1]["data"]
        self.assertEqual([row[page["columns"].index("departure")][:10] for row in page["rows"][:3]], week[:3])

        data = self.turn("check the rest", compare, "31 Dec, 1 and 2 Jan are done too.")
        self.assertEqual({p["outbound_date"] for _, p in self.provider.calls}, set(week[3:6]))  # nothing is paid for twice
        self.assertEqual(data["trip_plan"]["services"]["flight"]["from_price"], 5000)
        data = self.turn("and the last one", compare, "All seven days are checked.")
        self.assertEqual({p["outbound_date"] for _, p in self.provider.calls}, {"2027-01-03"})
        self.assertNotIn("Not checked", data["trip_plan"]["assumptions"][0])

    def test_flight_and_stay_always_share_the_chosen_day(self):
        self.fares(d09=9000, d10=4000, d11=7000)
        days = ["2027-01-09", "2027-01-10", "2027-01-11"]
        everything = dict(services=["flight", "hotel", "activity"])
        # A saved day must not pull the stay away from the days being compared.
        data = self.turn("complete trip delhi to jaipur, 2 nights, whichever of 9-11 jan is cheapest",
                         calls(("update_brief", dict(self.TRIP, nights=2, departure_date="2027-01-09"))),
                         calls(("search_travel", dict(everything, departure_dates=days))),
                         calls(("update_brief", dict(departure_date="2027-01-10")), ("search_travel", everything)),
                         "10 Jan is the cheapest.")
        self.assertEqual({p["outbound_date"] for s, p in self.provider.calls if s == "flight"}, set(days))
        self.assertEqual(sum(s == "flight" for s, _ in self.provider.calls), 6)  # the chosen day is not searched again
        self.assertEqual([(p["check_in_date"], p["check_out_date"]) for s, p in self.provider.calls if s == "hotel"],
                         [("2027-01-10", "2027-01-12")])
        flight = data["trip_plan"]["services"]["flight"]
        self.assertEqual((flight["from_price"], flight["stale"]), (4000, False))
        shown = next(s for s in data["sections"] if s["section"] == "flight")
        self.assertEqual({o["departure"][:10] for o in shown["options"]}, {"2027-01-10"})
        self.assertIn("Days checked", shown["message"])

        # Moving to another compared day drops the flight picked for the old one.
        data = self.turn("take the first flight", calls(("choose_option", dict(service="flight", position=1))), "Chosen.")
        self.assertTrue(data["trip_plan"]["services"]["flight"]["selected"]["departure"].startswith("2027-01-10"))
        data = self.turn("no, go on the 11th", calls(("update_brief", dict(departure_date="2027-01-11"))), "Moved.")
        services = data["trip_plan"]["services"]
        self.assertEqual((services["flight"]["from_price"], services["flight"]["stale"]), (7000, False))
        self.assertNotIn("selected", services["flight"])
        self.assertTrue(services["hotel"]["stale"])

    def test_a_span_of_days_is_an_answer_not_a_gap(self):
        self.fares(d21=9000, d22=7000, d23=8000, d24=3000, d25=9500, d26=9600, d27=9700)
        everything = dict(services=["flight", "hotel", "activity"])
        week = dict(earliest_departure={"unit": "monday", "value": 1},
                    latest_departure={"reference": "earliest_departure", "unit": "days", "value": 6})
        data = self.turn("complete trip delhi to jaipur, only me, cheapest flight next week",
                         calls(("update_brief", dict(self.TRIP, **week)), ("search_travel", everything)),
                         "How many nights will you stay?")
        self.assertEqual(data["trip_plan"]["missing"], ["How many nights will you stay?"])  # the day is not asked again
        self.assertEqual(self.provider.calls, [])
        self.assertEqual(data["trip_plan"]["brief"]["latest_departure"], "2026-12-27")

        # The span is remembered, so the short answer is enough to search.
        data = self.turn("2 nights", calls(("update_brief", dict(nights=2)), ("search_travel", everything)),
                         "22 Dec is the cheapest so far.")
        self.assertEqual({(p["outbound_date"], p["return_date"]) for _, p in self.provider.calls},
                         {("2026-12-21", "2026-12-23"), ("2026-12-22", "2026-12-24"), ("2026-12-23", "2026-12-25")})
        self.assertIn("Not checked yet: Thu 24 Dec 2026 to Sun 27 Dec 2026.", data["trip_plan"]["assumptions"][0])
        self.assertEqual(self.reports[0]["data"]["ready_to_search"], ["flight"])  # stays wait for the day
        data = self.turn("check the other days too", calls(("search_travel", dict(services=["flight"]))), "24 Dec is cheaper.")
        self.assertEqual({p["outbound_date"] for _, p in self.provider.calls}, {"2026-12-24", "2026-12-25", "2026-12-26"})
        self.assertIn("Mon 21 Dec 2026 (from INR 9,000)", data["trip_plan"]["assumptions"][0])  # earlier days are kept
        self.assertEqual(data["trip_plan"]["services"]["flight"]["from_price"], 3000)

        data = self.turn("ok the 24th", calls(("update_brief", dict(departure_date="2026-12-24")),
                                              ("search_travel", everything)), "All set.")
        self.assertEqual({s: (p.get("check_in_date"), p.get("check_out_date")) for s, p in self.provider.calls},
                         {"hotel": ("2026-12-24", "2026-12-26"), "activity": (None, None)})
        self.assertNotIn("earliest_departure", data["trip_plan"]["brief"])
        self.assertEqual(data["trip_plan"]["services"]["flight"]["from_price"], 3000)

    def test_an_open_flight_day_never_blocks_the_rest(self):
        week = dict(earliest_departure="2026-12-22", latest_departure="2026-12-24")
        self.turn("cheapest flight DEL to JAI from 22 to 24 dec",
                  calls(("update_brief", dict(scope=["flight"], origin="DEL", destination="JAI", round_trip=False, **week)),
                        ("search_travel", dict(services=["flight"]))), "The 23rd.")
        # The model settles the stay on a compared day without saving that day for the flight.
        data = self.turn("2 nights", calls(("update_brief", dict(add_services=["hotel"], destination="Jaipur", check_in="2026-12-23",
                                                                 nights=2))),
                         calls(("search_travel", dict(services=["hotel"]))), "Here are stays.")
        self.assertIn("save it as departure_date", self.reports[0]["data"]["hint"])
        self.assertEqual([(p["check_in_date"], p["check_out_date"]) for _, p in self.provider.calls], [("2026-12-23", "2026-12-25")])
        self.assertEqual(data["trip_plan"]["issues"], [])
        # Only the days that fit the rest of the trip are compared.
        self.turn("and flights again", calls(("search_travel", dict(services=["flight"], refresh=True))), "Compared.")
        self.assertEqual({p["outbound_date"] for _, p in self.provider.calls}, {"2026-12-22", "2026-12-23"})
        self.thread = str(uuid4())
        self.turn("DEL to JAI 14 jan, back on the 17th",
                  calls(("update_brief", dict(scope=["flight"], origin="DEL", destination="JAI", return_date="2027-01-17"))),
                  calls(("search_travel", dict(services=["flight"], departure_dates=["2027-01-18"]))), "Which day?")
        self.assertIn("The return date is before departure. Which date is wrong?", self.reports[-1]["data"]["missing"])

    def test_checking_more_days_never_pays_again_for_saved_ones(self):
        self.turn("cheapest DEL to JAI from 21 to 28 dec",
                  calls(("update_brief", dict(scope=["flight"], origin="DEL", destination="JAI", round_trip=False,
                                              earliest_departure="2026-12-21", latest_departure="2026-12-28")),
                        ("search_travel", dict(services=["flight"]))), "So far.")
        self.assertEqual(len({p["outbound_date"] for _, p in self.provider.calls}), 6)
        data = self.turn("check the other days also", calls(("search_travel", dict(services=["flight"], refresh=True))), "Done.")
        self.assertEqual({p["outbound_date"] for _, p in self.provider.calls}, {"2026-12-27", "2026-12-28"})
        self.assertNotIn("Not checked", data["trip_plan"]["assumptions"][0])
        # A day that cannot fit the stay is named, not dropped silently.
        self.turn("2 nights from the 26th, hotel too", calls(("update_brief", dict(
            add_services=["hotel"], destination="Jaipur", check_in="2026-12-26", nights=2))), "Ok.")
        data = self.turn("flights again", calls(("search_travel", dict(services=["flight"]))), "Done.")
        self.assertIn("do not fit the other trip dates: Sun 27 Dec 2026 to Mon 28 Dec 2026.", data["trip_plan"]["assumptions"][0])

    def test_unsaved_facts_and_outdated_results_are_said_first(self):
        self.turn("delhi to jaipur next week", calls(("update_brief", dict(
            scope=["flight"], origin="DEL", destination="JAI", departure_date="next week"))), "Which days?")
        self.assertTrue(self.reports[0]["message"].startswith("NOT saved: departure_date."))
        self.assertIn("earliest_departure", self.reports[0]["data"]["not_saved"]["departure_date"])
        self.thread = str(uuid4())
        self.turn("DEL to JAI 23 to 30 dec", calls(
            ("update_brief", dict(scope=["flight"], origin="DEL", destination="JAI", departure_date="2026-12-23",
                                  return_date="2026-12-30")), ("search_travel", dict(services=["flight"]))), "Flights.")
        self.turn("only 2 nights, and a hotel", calls(
            ("update_brief", dict(add_services=["hotel"], destination="Jaipur", nights=2)),
            ("search_travel", dict(services=["hotel"]))), "Hotels.")
        self.assertIn("The earlier flight results are for other dates or details.", self.reports[1]["message"])

    def test_a_stay_follows_its_flight(self):
        self.turn("hotel in jaipur 14 jan 1 night, 2 of us",
                  calls(("update_brief", dict(scope=["hotel"], destination="Jaipur", check_in="2027-01-14", nights=1, adults=2))), "Ok.")
        self.turn("and flights from delhi that day",
                  calls(("update_brief", dict(add_services=["flight"], origin="DEL", departure_date="2027-01-14"))), "Ok.")
        data = self.turn("make it the 15th", calls(("update_brief", dict(departure_date="2027-01-15"))), "Ok.")
        self.assertEqual(data["trip_plan"]["brief"]["check_in"], "2027-01-15")
        data = self.turn("hotel from the 13th", calls(("update_brief", dict(check_in="2027-01-13"))), "Hm.")
        self.assertEqual(data["trip_plan"]["issues"], ["The stay starts before the flight leaves. Which date is right?"])

    def test_a_comparison_never_passes_for_a_day_it_did_not_check(self):
        data = self.turn("flights DEL to JAI on 9 jan. how about 11 or 12?",
                         calls(("update_brief", dict(scope=["flight"], origin="DEL", destination="JAI",
                                                     departure_date="2027-01-09")),
                               ("search_travel", dict(services=["flight"], departure_dates=["2027-01-11", "2027-01-12"]))),
                         "11 or 12?")
        self.assertTrue(data["trip_plan"]["services"]["flight"]["stale"])
        self.assertEqual(data["trip_plan"]["brief"]["departure_date"], "2027-01-09")

    def test_a_day_without_flights_is_named(self):
        self.provider.fault = "flight"
        data = self.turn("DEL to JAI on 9 or 10 jan",
                         calls(("update_brief", dict(scope=["flight"], origin="DEL", destination="JAI")),
                               ("search_travel", dict(services=["flight"], departure_dates=["2027-01-09", "2027-01-10"]))),
                         "Both searches failed.")
        self.assertIn("Sat 09 Jan 2027 (search failed)", data["trip_plan"]["assumptions"][0])
        self.assertEqual(data["trip_plan"]["services"]["flight"]["status"], "error")

    def test_the_last_step_answers_with_what_was_found(self):
        facts = dict(scope=["hotel"], destination="Jaipur", check_in="2027-01-09", nights=2, adults=2)
        busy = [calls(("query_results", dict(dataset_id=f"unknown_{i}"))) for i in range(6)]
        data = self.turn("hotel in jaipur 9 jan 2 nights",
                         calls(("update_brief", facts), ("search_travel", dict(services=["hotel"]))), *busy,
                         "**Garden** fits best.")
        self.assertEqual(data["reply"], "**Garden** fits best.")
        self.assertEqual(self.model.invoke.call_count, 8)
        self.assertIn("no more tool calls", self.model.invoke.call_args.args[0][-1].content)
        self.assertEqual(self.model.bind_tools.call_args_list[-1].kwargs, {"tool_choice": "none"})
        # Even an empty last step leaves the traveler with something useful.
        data = self.turn("add flights from DEL", calls(("update_brief", dict(add_services=["flight"], origin="DEL"))), "")
        self.assertEqual(data["reply"], "Which date do you want to fly, or which days should I compare?")
        self.assertEqual(data["completion"]["status"], "partial")
        # Too many calls at once also ends in an answer.
        self.thread = str(uuid4())
        data = self.turn("hello", calls(*[("query_results", dict(dataset_id=f"x{i}")) for i in range(5)]), "Where to?")
        self.assertEqual(data["reply"], "Where to?")

    # ------------------------------------------------------------ replays of hosted chats that stalled

    def test_bhubaneshwar_trip_reaches_a_search_quickly(self):
        # The hosted chat went to Delhi. Simulated stays and sights exist only around Jaipur, so the replay goes there.
        prompt = ("plan a complete trip from bhubaneshwar jaipur week. get the cheapest flights and best hotels and "
                  "complete trip should be under 40000 rupees. and only me")
        data = self.turn(prompt, calls(("update_brief", dict(
            scope=["flight", "hotel", "activity"], origin="Bhubaneshwar", destination="Jaipur", days=7, budget=40000,
            currency="INR", adults=1, budget_basis="group", budget_mode="flexible"))), "Which day do you want to fly?")
        plan = data["trip_plan"]
        self.assertEqual((plan["brief"]["origin"], plan["brief"]["budget"], plan["brief"]["adults"]),
                         ("Bhubaneshwar", 40000, 1))
        self.assertEqual(plan["missing"], ["Which date do you want to fly, or which days should I compare?"])  # no city, check-in or currency questions

        # "You find the cheapest day": compare dates instead of demanding one.
        data = self.turn("u find the date that has cheaper flight next week",
                         calls(("search_travel", dict(services=["flight"],
                                                      departure_dates=["2026-12-28", "2026-12-29", "2026-12-30"]))),
                         "29 Dec is the cheapest. Shall I plan around it?")
        self.assertEqual(sorted({p["outbound_date"] for _, p in self.provider.calls}),
                         ["2026-12-28", "2026-12-29", "2026-12-30"])
        self.assertNotIn("departure_date", data["trip_plan"]["brief"])  # compared dates are not confirmed

        data = self.turn("ok 29 dec",
                         calls(("update_brief", brief("29 dec", departure_date="2026-12-29")),
                               ("search_travel", dict(services=["flight", "hotel", "activity"]))),
                         "Here is your Jaipur plan.")
        plan = data["trip_plan"]
        self.assertEqual(plan["missing"], [])
        self.assertEqual(plan["estimate"]["kind"], "full")  # the budget comparison runs even if the model forgets
