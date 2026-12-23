"""Voyager 5: flexible-scope chat planning with a scripted model and simulated providers."""
import json
import secrets
import unittest
from datetime import date
from unittest.mock import Mock
from uuid import uuid4

from langchain_core.messages import AIMessage, ToolMessage

from evaluation.benchmark import offline
from voyager.plan import (Brief, TripPlan, assumptions, grounded, missing, number_stated, optional, problems, requests,
                          stale, stated_date, stay)
from voyager.tools import registry

TODAY = date(2026, 12, 19)


SCOPING = {"scope", "add_services", "remove_services", "new_trip"}


def brief(quote, **fields):
    """An update_brief call whose every field cites the same traveler words."""
    keys = {"services" if k in SCOPING else k for k in fields}
    return dict(fields, quotes={k: quote for k in keys})


def calls(*specs):
    return AIMessage(content="", tool_calls=[dict(id=str(uuid4()), name=name, args=args) for name, args in specs])


class PlanRules(unittest.TestCase):
    def test_flight_only_never_asks_about_stays(self):
        plan = TripPlan(scope=["flight"], brief=Brief(origin="Delhi", destination="Jaipur"))
        fields = [f for f, _ in missing(plan)]
        self.assertEqual(fields, ["departure_date", "adults"])
        self.assertNotIn("check_in", fields)
        self.assertNotIn("days", fields)

    def test_hotel_only_needs_stay_dates_not_origin(self):
        plan = TripPlan(scope=["hotel"], brief=Brief(destination="Goa", adults=2))
        self.assertEqual([f for f, _ in missing(plan)], ["check_in"])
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

    def test_quote_grounding_tolerates_case_and_punctuation(self):
        messages = ["Need a flight from Delhi to JAIPUR, on 9th Jan!"]
        self.assertTrue(grounded("delhi to jaipur on 9th jan", messages))
        self.assertFalse(grounded("delhi to jaipur in business class", messages))

    def test_saved_date_must_match_the_stated_date(self):
        def ok(quote, day):
            return stated_date(quote, day, TODAY)[0] == day
        jan9 = date(2027, 1, 9)
        for quote in ("9 jan 2027, only me", "January 9th", "on the 9th of January", "9 to 12 January 2027", "9 jan se",
                      "2027-01-09", "dates are 9/1", "9 may or 9 jan", "9 Sept or 9 January", "Jan 9-12", "jan 9 to 12",
                      "9 se 12 jan", "2 adults on 9 jan", "9 जनवरी को", "le 9 janvier"):
            self.assertTrue(ok(quote, jan9), quote)
        for quote in ("10 jan 2027, only me", "9 feb", "2027-01-10", "5 days from 10 january", "sometime in january",
                      "5 days in January with my wife", "next friday", "tomorrow", "skip the market, decide later",
                      "in 21 days", "9 jan 2028"):
            self.assertFalse(ok(quote, jan9), quote)
        # Numbers beside the date, a verb that looks like a month and the far end of a range.
        self.assertFalse(ok("2 adults on 9 jan", date(2027, 1, 2)))
        self.assertFalse(ok("we may fly on 9 jan", date(2027, 5, 9)))
        self.assertTrue(ok("from 9 to 12 jan", date(2027, 1, 12)))
        self.assertFalse(ok("on 09/01/2027", date(2027, 3, 3)))
        self.assertEqual(stated_date("on 09/01/2027", jan9, TODAY)[1], "09/01 read as 9 January.")
        self.assertIsNone(stated_date("on 25/01/2027", date(2027, 1, 25), TODAY)[1])  # only one reading is valid

    def test_counts_must_be_numbers_the_traveler_wrote(self):
        self.assertTrue(number_stated("budget 60k for both", 60000))
        self.assertTrue(number_stated("1.5 lakh total", 150000))
        self.assertTrue(number_stated("a week in Goa", 7))  # words are left to the model
        self.assertFalse(number_stated("9 to 12 jan", 3))  # a length worked out from dates is arithmetic
        self.assertFalse(number_stated("budget 60,000", 6000))

    def test_date_without_year_means_the_next_one(self):
        from voyager.plan import next_occurrence
        dec23 = date(2026, 12, 23)
        self.assertEqual(next_occurrence("from delhi on 9 jan", date(2026, 1, 9), dec23), date(2027, 1, 9))
        self.assertEqual(next_occurrence("on 25 dec", date(2025, 12, 25), dec23), date(2026, 12, 25))
        self.assertEqual(next_occurrence("on 9 jan 2026", date(2026, 1, 9), dec23), date(2026, 1, 9))  # stated year stays
        self.assertEqual(next_occurrence("29 feb", date(2024, 2, 29), dec23), date(2024, 2, 29))

    def test_assumptions_are_listed(self):
        plan = TripPlan(scope=["flight", "hotel"], brief=Brief(origin="Delhi", destination="Goa", adults=2,
                                                               departure_date=date(2027, 1, 9), nights=3))
        self.assertIn("Return flight on Tue 12 Jan assumed. Say if you need one way only.", assumptions(plan))
        self.assertIn("Prices in INR.", assumptions(plan))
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
        for place in ("Gurgaon", "Pondicherry", "Coorg", "Delhi"):
            self.assertEqual(resolve(place), (None, None), place)  # the Indian directory compares nearby airports
        self.assertIn("nearest airport", resolve("Kyoto")[1])
        self.assertEqual(resolve("Bali"), ("DPS", None))
        self.assertIn("LHR", resolve("London")[1])

    def test_registry_schemas_are_compact(self):
        definitions = registry().definitions
        self.assertEqual(len(definitions), 8)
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
                         calls(("update_brief", brief(quote="fly from Delhi to Jaipur", origin="Delhi",
                                                     destination="Jaipur", scope=["flight"]))),
                         "Which date, and how many travelers?")
        self.assertEqual(self.provider.calls, [])
        self.assertEqual(data["trip_plan"]["scope"], ["flight"])
        self.assertTrue(all("hotel" not in q and "check" not in q for q in data["trip_plan"]["missing"]))
        self.assertEqual(self.reports[0]["data"]["missing"],
                         ["Which date do you want to fly?", "How many travelers (adults, and children's ages if any)?"])

        data = self.turn("on 9 jan 2027, just me",
                         calls(("update_brief", brief(quote="on 9 jan 2027, just me", departure_date="2027-01-09",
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
                         calls(("update_brief", brief(quote="add a hotel for 3 nights", add_services=["hotel"],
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

    def test_invented_fact_is_rejected(self):
        self.turn("hotels in Goa please",
                  calls(("update_brief", brief(quote="5 star hotels in Goa with a pool", destination="Goa",
                                              scope=["hotel"]))),
                  "Which dates?")
        self.assertEqual(self.reports[0]["status"], "needs_input")
        self.assertIn("verbatim", self.reports[0]["message"])

    def test_undecided_traveler_gets_a_suggestion_hint(self):
        data = self.turn("somewhere cool in january with my wife",
                         calls(("update_brief", brief(quote="somewhere cool in january with my wife", adults=2))),
                         "Shimla for snow, Udaipur for lakes. Which appeals?")
        self.assertIn("suggest", self.reports[0]["data"]["hint"])
        self.assertNotIn("departure_date", data["trip_plan"]["brief"])

    def test_past_year_is_rolled_forward(self):
        data = self.turn("jaipur from delhi on 9 jan, flights only, just me",
                         calls(("update_brief", brief(quote="jaipur from delhi on 9 jan, flights only, just me",
                                                     scope=["flight"], origin="Delhi", destination="Jaipur",
                                                     departure_date="2026-01-09", adults=1))), "Searching?")
        self.assertEqual(data["trip_plan"]["brief"]["departure_date"], "2027-01-09")
        self.assertEqual(data["trip_plan"]["issues"], [])

    def test_wrong_calendar_date_is_corrected_before_search(self):
        prompt = "flight from Delhi to Jaipur on 9 jan 2027, only me"
        facts = dict(scope=["flight"], origin="Delhi", destination="Jaipur", adults=1)
        data = self.turn(prompt,
                         calls(("update_brief", brief(prompt, **facts, departure_date="2027-01-10")),
                               ("search_travel", dict(services=["flight"]))),
                         calls(("update_brief", brief(prompt, **facts, departure_date="2027-01-09")),
                               ("search_travel", dict(services=["flight"]))), "Here are your flights.")
        self.assertEqual({p["outbound_date"] for _, p in self.provider.calls}, {"2027-01-09"})
        self.assertEqual(data["trip_plan"]["brief"]["departure_date"], "2027-01-09")

    def test_search_refused_until_details_known(self):
        data = self.turn("hotels in Goa please",
                         calls(("update_brief", brief(quote="hotels in Goa", destination="Goa", scope=["hotel"]))),
                         calls(("search_travel", dict(services=["hotel"]))),
                         "When do you check in?")
        self.assertEqual(self.provider.calls, [])
        self.assertEqual(self.reports[-1]["status"], "needs_input")
        self.assertEqual(data["completion"]["status"], "needs_input")

    def test_complete_trip_with_itinerary_edit_and_budget(self):
        prompt = "Plan a complete trip from Delhi to Jaipur on 9 Jan 2027 for 3 nights, 1 adult, I love art"
        self.turn(prompt,
                  calls(("update_brief", brief(quote=prompt, scope=["flight", "hotel", "activity"], origin="Delhi",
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
                  calls(("update_brief", brief(quote="hotel in Goa from 2027-01-09 for 3 nights, 2 adults", scope=["hotel"],
                                              destination="Goa", check_in="2027-01-09", nights=3, adults=2))), "Ok.")
        data = self.turn("actually check out on 2027-01-15",
                         calls(("update_brief", brief(quote="check out on 2027-01-15", check_out="2027-01-15"))), "Ok.")
        self.assertEqual(data["trip_plan"]["issues"], [])
        self.assertNotIn("nights", data["trip_plan"]["brief"])
        self.assertEqual(data["trip_plan"]["brief"]["check_in"], "2027-01-09")

    def test_compare_dates_keeps_trip_length_and_choice_confirms_date(self):
        prompt = "return flight Delhi to Jaipur for 3 nights, 1 adult, cheapest of 9, 10 Jan 2027"
        data = self.turn(prompt,
                         calls(("update_brief", brief(quote=prompt, scope=["flight"], origin="DEL", destination="JAI",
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
                  calls(("update_brief", brief(quote=prompt, scope=["flight"], origin="Mumbai", destination="Bali",
                                              departure_date="2027-01-09", round_trip=False, adults=1))),
                  calls(("search_travel", dict(services=["flight"]))), "Here are fares.")
        self.assertEqual({p["arrival_id"] for _, p in self.provider.calls}, {"DPS"})
        self.turn("make it London instead",
                  calls(("update_brief", brief(quote="make it London", destination="London"))),
                  calls(("search_travel", dict(services=["flight"]))), "Heathrow or Gatwick?")
        self.assertEqual(self.provider.calls, [])
        self.assertIn("LHR", self.reports[-1]["message"])

    def test_pace_change_reuses_places(self):
        prompt = "things to do in Jaipur for 3 days from 2027-01-09, 1 adult"
        self.turn(prompt,
                  calls(("update_brief", brief(quote=prompt, scope=["activity"], destination="Jaipur",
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
                  calls(("update_brief", brief(quote=prompt, scope=["flight", "hotel"], origin="DEL", destination="Jaipur",
                                              departure_date="2027-01-09", nights=3, adults=2, budget=60000))),
                  calls(("search_travel", dict(services=["flight", "hotel"]))),
                  calls(("estimate_budget", {})), "Is that for both of you?")
        self.assertEqual(self.services_called(), ["flight", "hotel"])
        self.assertIn("per person", self.reports[-1]["message"])
        data = self.turn("for both of us",
                         calls(("update_brief", brief(quote="for both of us", budget_basis="group"))),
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
                         calls(("update_brief", brief(quote=prompt, scope=["flight", "hotel"], origin="DEL",
                                                     destination="Jaipur", departure_date="2027-01-09", nights=3, adults=1))),
                         calls(("search_travel", dict(services=["flight", "hotel"]))), "Hotels failed.")
        services = data["trip_plan"]["services"]
        self.assertEqual((services["flight"]["status"], services["hotel"]["status"]), ("ok", "error"))
        self.assertEqual(data["completion"]["status"], "partial")

    def test_sessions_are_isolated(self):
        self.turn("fly from Delhi to Jaipur",
                  calls(("update_brief", brief(quote="fly from Delhi to Jaipur", origin="Delhi", destination="Jaipur",
                                              scope=["flight"]))), "When?")
        self.thread = str(uuid4())
        self.assertIsNone(self.turn("hello", "Hi! Where to?")["trip_plan"])

    def test_wrong_destination_after_a_complete_plan(self):
        prompt = "Plan a complete trip from Delhi to Jaipur on 9 Jan 2027 for 3 nights, 2 adults, budget 60000 total"
        self.turn(prompt,
                  calls(("update_brief", brief(quote=prompt, scope=["flight", "hotel", "activity"], origin="Delhi",
                                              destination="Jaipur", country="India", departure_date="2027-01-09",
                                              nights=3, adults=2, budget=60000, budget_basis="group"))),
                  calls(("search_travel", dict(services=["flight", "hotel", "activity"]))),
                  calls(("choose_option", dict(service="hotel", position=1))),
                  calls(("plan_itinerary", dict(skip=["Market"]))),
                  calls(("estimate_budget", {})), "Your plan is ready.")

        # Correct only the destination. The model reports the change but has not searched yet.
        data = self.turn("sorry, the destination was wrong, it should be Udaipur. everything else is the same",
                         calls(("update_brief", brief(quote="it should be Udaipur", destination="Udaipur"))),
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
                  calls(("update_brief", brief(quote=prompt, scope=["flight"], origin="Delhi", destination="Jaipur",
                                              departure_date="2027-01-09", adults=1))),
                  calls(("search_travel", dict(services=["flight"]))),
                  calls(("choose_option", dict(service="flight", position=2))),
                  "Chosen.")
        data = self.turn("sorry, make it 2027-01-10",
                         calls(("update_brief", brief(quote="make it 2027-01-10", departure_date="2027-01-10"))),
                         "Updated. Shall I search again?")
        flight = data["trip_plan"]["services"]["flight"]
        self.assertTrue(flight["stale"])
        self.assertNotIn("selected", flight)

    # ------------------------------------------------------------ hardening regressions

    def test_every_fact_needs_its_own_quote(self):
        data = self.turn("I want to go to Jaipur",
                         calls(("update_brief", dict(quotes={"destination": "Jaipur"}, destination="Jaipur", adults=5,
                                                     budget=100000))), "Ok.")
        # The supported fact is kept; the unsupported ones are skipped, never asked about as wording.
        saved = data["trip_plan"]["brief"]
        self.assertEqual(saved.get("destination"), "Jaipur")
        self.assertNotIn("adults", saved)
        self.assertNotIn("budget", saved)
        self.assertEqual(set(self.reports[0]["data"]["not_saved"]), {"adults", "budget"})
        self.assertIn("Never ask the traveler to repeat", self.reports[0]["message"])
        data = self.turn("me and my wife, around 60k",
                         calls(("update_brief", dict(quotes={"adults": "me and my wife", "budget": "around 60k"},
                                                     adults=2, budget=60000))), "Ok.")
        self.assertEqual((data["trip_plan"]["brief"]["adults"], data["trip_plan"]["brief"]["budget"]), (2, 60000))
        self.turn("budget is 60k", calls(("update_brief", dict(quotes={"budget": "60k"}, budget=6000))), "Ok.")
        self.assertIn("not a number in its quote", self.reports[0]["message"])

    def test_old_message_cannot_undo_a_correction(self):
        self.turn("trip to Jaipur please", calls(("update_brief", brief("trip to Jaipur", destination="Jaipur"))), "Ok.")
        self.turn("sorry, Udaipur not Jaipur", calls(("update_brief", brief("Udaipur not Jaipur", destination="Udaipur"))),
                  "Ok.")
        data = self.turn("what's the weather like?",
                         calls(("update_brief", brief("trip to Jaipur", destination="Jaipur"))), "Sunny.")
        self.assertIn("latest message", self.reports[0]["message"])
        self.assertEqual(data["trip_plan"]["brief"]["destination"], "Udaipur")
        # An older fact that was never saved may still be recorded from an earlier message.
        data = self.turn("ok", calls(("update_brief", brief("trip to Jaipur", interests="Jaipur"))), "Ok.")
        self.assertEqual(self.reports[0]["status"], "ok")

    def test_relative_dates_are_computed_by_code(self):
        data = self.turn("hotel in Goa, we arrive 4 days after new year and leave a week later, 2 of us",
                         calls(("update_brief", dict(
                             quotes={"services": "hotel in Goa", "destination": "Goa", "adults": "2 of us",
                                     "check_in": "4 days after new year", "check_out": "leave a week later"},
                             scope=["hotel"], destination="Goa", adults=2,
                             check_in={"anchor": "2027-01-01", "unit": "days", "value": 4},
                             check_out={"anchor": "check_in", "unit": "weeks", "value": 1}))), "Ok.")
        saved = data["trip_plan"]["brief"]
        self.assertEqual((saved["check_in"], saved["check_out"]), ("2027-01-05", "2027-01-12"))
        self.assertIn('Check-in Tue 05 Jan 2027, from "4 days after new year".', data["trip_plan"]["assumptions"])
        # The weekday after a Saturday (19 Dec 2026) is Friday 25 Dec; 2 means the one after.
        data = self.turn("actually next friday, the week after",
                         calls(("update_brief", dict(quotes={"check_in": "next friday, the week after"},
                                                     check_in={"unit": "friday", "value": 2}))), "Ok.")
        self.assertEqual(data["trip_plan"]["brief"]["check_in"], "2027-01-01")
        # A relative phrase written as a calendar date is refused, and so is an unknown anchor.
        self.turn("then next friday", calls(("update_brief", brief("next friday", check_in="2026-12-25"))), "Ok.")
        self.assertIn("relative date", self.reports[0]["message"])
        self.turn("fly home 2 days after the flight out",
                  calls(("update_brief", dict(quotes={"return_date": "2 days after the flight out"},
                                              return_date={"anchor": "departure_date", "unit": "days", "value": 2}))),
                  "Ok.")  # a hotel-only plan has no flight departure to count from
        self.assertIn("not known yet", self.reports[0]["message"])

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
        self.assertIn("₹1,234", self.model.invoke.call_args.args[0][-1].content)

        cheapest = data["trip_plan"]["services"]["flight"]["from_price"]
        honest = f"Fares start at ₹{cheapest:,.0f}, about ₹{cheapest / 2:,.0f} each."
        data = self.turn("which is cheapest?", honest)
        self.assertEqual(data["reply"], honest)  # tool prices and a correct per-person split pass unchanged

        data = self.turn("total?", "It's ₹99,999 all in.", "It's ₹99,999 all in, trust me.")
        self.assertIn("I couldn't match ₹99,999", data["reply"])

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
                  calls(("update_brief", dict(quotes={"notes": "my wife hates early morning flights"},
                                              notes=["Wife dislikes early morning flights"]))), "Noted!")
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

    # ------------------------------------------------------------ replays of hosted chats that stalled

    def test_bhubaneshwar_trip_reaches_a_search_quickly(self):
        # The hosted chat went to Delhi. Simulated stays and sights exist only around Jaipur, so the replay goes there.
        prompt = ("plan a complete trip from bhubaneshwar jaipur week. get the cheapest flights and best hotels and "
                  "complete trip should be under 40000 rupees. and only me")
        # The model also tries two facts the traveler never stated. They are skipped, not asked about.
        data = self.turn(prompt, calls(("update_brief", dict(
            quotes={"services": "plan a complete trip", "origin": "from bhubaneshwar", "destination": "jaipur",
                    "days": "jaipur week", "budget": "under 40000 rupees", "currency": "40000 rupees",
                    "adults": "only me"},
            scope=["flight", "hotel", "activity"], origin="Bhubaneshwar", destination="Jaipur", days=7, budget=40000,
            currency="INR", adults=1, budget_basis="group", budget_mode="flexible"))), "Which day do you want to fly?")
        plan = data["trip_plan"]
        self.assertEqual((plan["brief"]["origin"], plan["brief"]["budget"], plan["brief"]["adults"]),
                         ("Bhubaneshwar", 40000, 1))
        self.assertEqual(set(self.reports[0]["data"]["not_saved"]), {"budget_basis", "budget_mode"})
        self.assertEqual(plan["missing"], ["Which date do you want to fly?"])  # no city, check-in or currency questions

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

    def test_one_way_flight_without_a_quote_for_direction(self):
        prompt = "Find the cheapest one-way flights from Bhubaneswar to Delhi on 5 Jan 2027 for 1 adult, prices in rupees."
        data = self.turn(prompt,
                         calls(("update_brief", dict(
                             quotes={"services": "Find the cheapest one-way flights", "origin": "from Bhubaneswar",
                                     "destination": "to Delhi", "departure_date": "on 5 Jan 2027", "adults": "1 adult",
                                     "currency": "prices in rupees"},
                             scope=["flight"], origin="Bhubaneswar", destination="Delhi",
                             departure_date="2027-01-05", adults=1, currency="INR", round_trip=False)),
                               ("search_travel", dict(services=["flight"]))),
                         "Here are the cheapest flights.")
        self.assertEqual(self.services_called(), ["flight"])  # the search still runs
        self.assertEqual(data["trip_plan"]["brief"]["journey"], "one way")
        self.assertIn("round_trip", self.reports[0]["data"]["not_saved"])
