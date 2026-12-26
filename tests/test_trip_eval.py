"""The acceptance checker must accept a good answer and catch each single thing changed in it."""
import os
import re
import unittest
from copy import deepcopy
from dataclasses import replace
from unittest.mock import patch

from evaluation import plan_fixtures as tables
from evaluation.plan_cases import CASES, Wish
from evaluation.plan_eval import (MEAL_WINDOWS, CountingProvider, Trip, case_problems, check_run, free_for, openings, run_one,
                                  search_problems, summary, times, true_costs)
from trip_agent.compare import reasons
from trip_agent.models import Money


class CheckerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for context in (patch.dict(os.environ, {"VOYAGER_PROVIDER": "openai"}),
                        tables.simulated(CountingProvider())):
            context.__enter__()
            cls.addClassCleanup(context.__exit__, None, None, None)
        first = CASES[1]
        cls.trip = Trip(replace(first, form=first.form.model_copy(update={"total": Money(amount=40_000)})))
        cls.wished, cls.nothing, cls.long = Trip(CASES[3]), Trip(CASES[9]), Trip(CASES[13])
        cls.records = {name: run_one(getattr(cls, name), 1, None, script=True)
                       for name in ("trip", "wished", "nothing", "long")}

    def good(self, name="trip"):
        return deepcopy(self.records[name]["response"])

    def caught(self, response, text, trip=None):
        problems = check_run(trip or self.trip, response, script=True)[0]
        self.assertTrue(any(text in p for p in problems), f"{text!r} not in {problems}")

    def test_unchanged_answers_are_accepted(self):
        for name, record in self.records.items():
            self.assertEqual(record["problems"], [], name)
        self.assertEqual(len(self.good()["plans"]), 3)

    def test_every_case_expects_what_the_tables_give(self):
        for case in CASES.values():
            self.assertEqual(case_problems(Trip(case)), [], case.name)

    def test_price(self):
        response = self.good()
        response["plans"][0]["out_price"] += 1
        self.caught(response, "outbound fare")
        response = self.good()
        response["plans"][0]["trip"]["hotel"]["price"] += 1
        self.caught(response, "hotel price")

    def test_date(self):
        response = self.good()
        response["plans"][0]["trip"]["flight"]["departure"] = "2027-01-11T05:40:00"
        self.caught(response, "departure is")

    def test_flight_number(self):
        response = self.good()
        response["plans"][0]["trip"]["flight"]["numbers"][0] = "6E 9999"
        self.caught(response, "match no allowed pair")

    def test_hotel_name(self):
        response = self.good()
        response["plans"][0]["trip"]["hotel"]["title"] = "Amber Courtyard Hotel"
        self.caught(response, "hotel price")
        response["plans"][0]["trip"]["hotel"]["title"] = "Hotel Nowhere"
        self.caught(response, "not in the tables")

    def found(self, response, matches):
        """(day, stop) of the first stop of plan A that matches."""
        return next((day, stop) for day in response["plans"][0]["days"] for stop in day["stops"] if matches(stop))

    def test_one_change_to_a_stop(self):
        visit = lambda s: s["kind"] == "visit"
        meal = lambda s: s["kind"] == "meal" and s["id"]
        unnamed = lambda s: s["kind"] == "meal" and not s["id"]
        lunch = lambda s: s["part"] == "lunch"
        changes = [  # which stop, what is changed in it, what the checker must say
            (visit, {"start": "03:00", "end": "04:00"}, "outside opening hours"),
            (visit, {"start": "05:00"}, "before the traveler can get there"),
            (visit, {"start": "09:00", "end": "09:10"}, "lasts 10 minutes"),
            (lunch, {"start": "15:30", "end": "16:30"}, "wrong time for lunch"),
            (lunch, {"part": "morning"}, "a meal is shown as morning"),
            (visit, {"travel_minutes": 1}, "travel is 1 minutes"),
            (visit, {"travel_assumed": True}, "travel is"),
            (visit, {"hours": "Open 24 hours, always"}, "hours of"),
            (visit, {"price": "₹1"}, "price of"),
            (visit, {"rating": 5.0}, "rating of"),
            (visit, {"low_minor": 1}, "cost of"),
            (meal, {"high_minor": 1}, "cost of"),
            (visit, {"name": "Niros"}, "place Niros is not in the tables"),
            (meal, {"name": "Cafe Nowhere"}, "restaurant Cafe Nowhere is not in the tables"),
            (unnamed, {"name": "Lunch at the Ritz, your choice"}, "meal without a restaurant"),
            (unnamed, {"price": "₹200"}, "has a price or other facts"),
            (visit, {"about": "Best sunset in India."}, "is not what the tables say"),
            (visit, {"why": "Entry is only ₹ fifty."}, "gives a price"),
            (visit, {"why": "Lovely on a Tuesday."}, "gives a weekday"),
            (visit, {"why": "It has 77 halls."}, "has the number 77"),
            (visit, {"why": "Pair it with Dudhsagar Falls."}, 'names "Dudhsagar Falls"'),
        ]
        for matches, change, text in changes:
            with self.subTest(change=change):
                response = self.good("long")
                self.found(response, matches)[1].update(change)
                self.caught(response, text, self.long)

    def test_one_change_to_a_day(self):
        first = lambda r: r["plans"][0]["days"][0]
        full = lambda r: next(d for d in r["plans"][0]["days"] if d["kind"] == "full")
        def two_visits(r):
            return next(v for d in r["plans"][0]["days"]
                        if len(v := [s for s in d["stops"] if s["kind"] == "visit"]) > 1)
        def drop(part):
            return lambda r: full(r)["stops"].remove(next(s for s in full(r)["stops"] if s["part"] == part))
        def repeat(r):
            days = r["plans"][0]["days"]
            days[1]["stops"].append(deepcopy(self.found(r, lambda s: s["kind"] == "visit")[1]))
        def forget_note(wanted):
            def change(r):
                for day in r["plans"][0]["days"]:
                    day["notes"] = [n for n in day["notes"] if wanted not in n]
            return change
        changes = [
            (lambda r: r["plans"][0]["days"].pop(), "days is"),
            (lambda r: first(r).update(kind="full"), "kind of 10 Jan"),
            (lambda r: full(r).update(kind="rest"), "kind of"),
            (lambda r: two_visits(r)[1].update(start=two_visits(r)[0]["start"]), "overlaps"),
            (lambda r: full(r)["stops"][-1].update(end="23:50"), "ends too late"),
            (repeat, "is used 2 times"),
            (drop("lunch"), "has no lunch"),
            (drop("dinner"), "has no dinner"),
            (lambda r: full(r).update(return_minutes=999), "drive back"),
            (lambda r: full(r).update(travel_minutes=999), "travel on"),
            (lambda r: full(r).update(high_minor=full(r)["high_minor"] + 100), "cost of 2027-"),
            (lambda r: full(r).update(title="An evening at Dudhsagar Falls"), "which is not on that day"),
            (forget_note("Day trip"), 'has no "Day trip" note'),
            (forget_note("not known"), "are not known"),
            (lambda r: r["plans"][0]["trip"]["days"][0]["visits"][0].update(start="09:01"), "list of visits"),
            (lambda r: r["plans"][0]["trip"].update(low_minor=r["plans"][0]["trip"]["low_minor"] + 100), "total is"),
            (lambda r: r["plans"][0]["trip"]["expenses"].pop(
                next(i for i, row in enumerate(r["plans"][0]["trip"]["expenses"]) if "Restaurants" in row["name"])),
             "cost row Restaurants above the meal estimate"),
            (lambda r: r.update(ai_calls=1), "AI calls"),
        ]
        for number, (change, text) in enumerate(changes):
            with self.subTest(number, text=text):
                response = self.good("long")
                change(response)
                self.caught(response, text, self.long)

    def test_arrival_and_departure_limits(self):
        """Trip 13 lands at 06:40 (+ 60 + 26 to the hotel + 30) and flies home at 05:15 (- 120 - 26)."""
        trip = self.long
        out, back = next((o, b) for o in trip.outbound for b in trip.returning
                         if (o.row.departs, b.row.departs) == ("05:40", "05:15"))
        self.assertEqual(trip.bounds(trip.check_in, out, back), (8 * 60 + 36, 22 * 60))
        self.assertEqual(trip.bounds(trip.form.back, out, back), (8 * 60 + 30, 2 * 60 + 49))

    def test_extra_spent_on_sights_without_a_wish(self):
        response = self.good()
        dearest = response["plans"][0]["trip"]["high_minor"] // 100
        form = self.trip.form.model_copy(update={"total": Money(amount=dearest - 1, percent=10)})
        self.caught(response, "sights use the extra", Trip(replace(self.trip.case, form=form)))

    def test_searches(self):
        usual = ["google_flights", "google_flights", "google_hotels", "google_maps", "food"]
        for status, calls, wrong in (("plans", usual, False), ("plans", usual[:4], True),
                                     ("plans", usual + ["food"], True), ("nothing_fits", usual[:4], False),
                                     ("nothing_fits", usual, True), ("plans", usual + ["google_hotels"] * 3, True)):
            with self.subTest(status=status, calls=len(calls)):
                found = search_problems({"status": status, "searches": len(calls)}, calls)
                self.assertEqual(bool(found), wrong, found)

    def test_hours_are_read(self):
        for text, intervals in ((None, None), ("Closed", []), ("Open 24 hours", [(0, 2880)]),
                                ("12–3:30 PM, 7–11 PM", [(720, 930), (1140, 1380)]),
                                ("11:30–3 PM", [(690, 900)]), ("7 PM–1 AM", [(1140, 1500)]),
                                ("8 AM–5 PM (Christmas might affect these hours)", [(480, 1020)])):
            with self.subTest(text=text):
                self.assertEqual(openings(text), intervals)

    def test_times_after_midnight_belong_to_the_day_before(self):
        for start, end, next_day, expected in (("22:00", "23:30", False, (1320, 1410)), ("23:00", "24:00", False, (1380, 1440)),
                                               ("23:30", "01:00", False, (1410, 1500)), ("00:15", "02:00", True, (1455, 1560))):
            with self.subTest(start=start):
                self.assertEqual(expected, times({"start": start, "end": end, "next_day": next_day}))

    def test_the_checker_judges_the_hours_against_the_words(self):
        usual, late = Trip(CASES[1]), Trip(CASES[16])
        hours = {"start": 510, "floor": 0, "end": 1440, "lunch": [720, 900], "dinner": [1320, 1410]}
        self.assertEqual([], usual.hours_problems(None))
        self.assertTrue(usual.hours_problems(hours))  # nobody asked for them
        self.assertEqual([], late.hours_problems(hours))
        self.assertTrue(late.hours_problems(None))
        self.assertTrue(late.hours_problems(hours | {"dinner": [1140, 1290]}))
        self.assertTrue(late.hours_problems(hours | {"dinner": None}))

    def test_a_meal_is_missing_only_when_an_hour_was_free(self):
        def stop(start, end, travel=0):
            return {"start": start, "end": end, "travel_minutes": travel, "next_day": False}
        cases = [  # meal, stops, start, limit, drive back, was there time
            ("lunch", [stop("08:50", "12:00"), stop("13:20", "15:00", 20)], 510, 1320, 0, True),
            ("lunch", [stop("08:50", "12:00"), stop("13:19", "16:00", 20)], 510, 1320, 0, False),
            ("lunch", [stop("08:50", "15:01")], 510, 1320, 0, False),  # too late to start
            ("lunch", [], 900, 1320, 0, True),  # arrives just in time
            ("lunch", [], 901, 1320, 0, False),
            ("dinner", [], 510, 1199, 0, False),  # leaves for the airport before an hour passes
            ("dinner", [stop("17:00", "20:00")], 510, 1320, 60, True),
            ("dinner", [stop("17:00", "20:01")], 510, 1320, 60, False),
        ]
        for meal, stops, start, limit, back, free in cases:
            with self.subTest(meal=meal, stops=stops, start=start):
                self.assertEqual(free_for(meal, MEAL_WINDOWS[meal], stops, start, limit, back), free)

    def test_lowest_cost_of_trip_2_by_hand(self):
        """Flights 2 x (3,200 + 2,500), Chandpole dorms 4 x 350, meals 2 x 5 x 900, airport cars 75.5 km x 18
        = 1,359, and one free visit, Bapu Bazaar, 2 x 2.11 km from the dorms x 18 = 76."""
        trip = Trip(CASES[2])
        by_hand = 11_400 + 1_400 + 9_000 + 1_359 + 76
        self.assertEqual(by_hand, 23_235)
        self.assertEqual((trip.lowest(), true_costs(trip)["total"]), (by_hand * 100, (by_hand - 76) * 100))

    def test_cost_row(self):
        response = self.good()
        row = next(r for r in response["plans"][0]["trip"]["expenses"] if r["name"] == "Local travel")
        row["high_minor"] += 100
        self.caught(response, "cost row Local travel")

    def test_total_one_rupee_over_the_limit(self):
        response = self.good()
        dearest = max(card["trip"]["high_minor"] for card in response["plans"])
        for amount, over in ((dearest // 100, False), (dearest // 100 - 1, True)):
            form = self.trip.form.model_copy(update={"total": Money(amount=amount)})
            problems = check_run(Trip(replace(self.trip.case, form=form)), response, script=True)[0]
            self.assertEqual(any(p.startswith("over limit:") for p in problems), over, problems)

    def met(self, quote):
        response = self.good("wished")
        response["plans"][0]["wishes"][0].update(status="met", quote=quote)
        response["reason"] = ("It meets your wish. We could not confirm it for plan B and C. "
                              + reasons(response["plans"][0]["better"], response["plans"][0]["worse"]))
        return response

    def test_true_quote_is_accepted(self):
        plan = self.good("wished")["plans"][0]["trip"]
        for quote in (plan["hotel"]["title"], "about: Hilltop fort-palace with mirrored halls",
                      "Amber Fort, rating 4.7"):
            self.assertEqual(check_run(self.wished, self.met(quote), script=True)[0], [], quote)

    def test_false_quote(self):
        self.caught(self.met("snow leopards on the roof"), "is not in this plan", self.wished)

    def test_quote_from_another_plan(self):
        other = self.good("wished")["plans"][1]["trip"]["hotel"]["title"]
        self.caught(self.met(other), "is not in this plan", self.wished)

    def test_wish_that_is_false_for_the_plan(self):
        case = replace(CASES[3], wish=Wish(places=("Patrika Gate",)))
        self.caught(self.met("Amber Fort"), "false for it", Trip(case))

    def test_every_kind_of_true_sentence_is_accepted(self):
        seen, usual = set(), tables.default_answer

        def varied(payload):  # each plan gets its own flights
            answer = usual(payload)
            for i, pick in enumerate(answer.get("plans", [])):
                pick.update({key: payload[rows][i * 2 % len(payload[rows])].split(" | ")[0]
                             for key, rows in (("out", "outbound"), ("back", "return"))})
            return answer

        with (patch("trip_agent.graph.compare.chosen", lambda kinds, sentences: list(sentences.values())),
              patch.object(tables, "default_answer", varied)):
            for case in CASES.values():
                record = run_one(Trip(case), 1, None, script=True)
                self.assertEqual([], record["problems"], case.name)
                seen.update(re.split(r":| visits? | ₹", s)[0] for card in record["response"]["plans"]
                            for s in card["better"] + card["worse"])
        self.assertGreaterEqual(len(seen), 16, seen)  # so nearly every kind was really checked

    def test_false_list_of_facilities(self):
        response = self.good()
        response["plans"][0]["worse"] = ["Its hotel does not list: pool, breakfast, restaurant, spa and 9 more."]
        self.caught(response, "false sentence")

    def test_false_comparing_sentence(self):
        response = self.good("long")
        card, cost = next((card, s) for card in response["plans"] for s in card["better"]
                          if s.startswith("It costs"))
        for false in (cost.replace("less", "more", 1), "It costs ₹1 less than plan C.",
                      "It has more visits: 9, against 7 for plan B.", "Only this plan visits Hawa Mahal."):
            card["better"] = [false]
            self.caught(response, "false sentence", self.long)

    def test_false_reason(self):
        response = self.good()
        response["reason"] = "It meets your wish. " + response["reason"]
        self.caught(response, "reason starts")

    def test_false_number_in_a_summary(self):
        response = self.good()
        response["plans"][0]["summary"] = "A stay loved by 9999 guests."
        self.caught(response, "has the number 9999")

    def test_text_about_another_plan_or_hotel(self):
        response = self.good()
        response["plans"][0]["title"] = "Better than Plan B"
        self.caught(response, 'mentions "Plan B"')
        response["plans"][0]["title"] = "A night at Rajputana Crown Palace"
        self.caught(response, "which is not in this plan")

    def test_hidden_taxes_note(self):
        response = self.good()
        self.assertTrue(any("taxes" in note for note in response["notes"]))
        response["notes"] = [note for note in response["notes"] if "taxes" not in note]
        self.caught(response, "leaves out taxes")

    def test_wrong_lowest_cost_when_nothing_fits(self):
        response = self.good("nothing")
        response["change"] = [s.replace("₹3,150", "₹3,100") for s in response["change"]]
        self.caught(response, "true lowest from the tables is ₹3,150", self.nothing)

    def test_wrong_ending(self):
        self.caught(self.good(), "ending: plans", self.nothing)

    def test_summary_fails_on_one_wrong_fact(self):
        record = self.records["trip"]
        self.assertEqual(summary([record])[-1], "  PASS")
        self.assertEqual(summary([record | {"problems": ["plan A: a price is wrong"]}])[-1], "  FAIL")


if __name__ == "__main__":
    unittest.main()
