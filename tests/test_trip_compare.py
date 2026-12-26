"""The sentences that compare plans: each one is worked out again here, in another way."""
import copy
import re
import unittest
from itertools import combinations
from unittest.mock import patch
from uuid import uuid4

from evaluation.plan_demo import TODAY, TRIPS
from evaluation.plan_fixtures import PlanProvider, Script, simulated

from trip_agent import compare
from trip_agent.graph import Nodes, run_plan
from trip_agent.models import PlanRequest
from trip_agent.search import Cache


class NoDays(Script):
    """Never writes the days, so code plans them."""

    def invoke(self, messages):
        if "calendar" in self.payload(messages):
            self.answers.insert(0, "not json")
        return super().invoke(messages)


def built_plans(name, written=True):
    """Every plan the workflow builds for one demo trip, before the choice."""
    kept = {}

    class Watching(Nodes):
        def choose(self, state):
            kept.update(plans=[built for _, built in state["good"]], trip=state["trip"])
            return super().choose(state)

    # Without written days, code plans them with unnamed meals, so the costs are easy to work out by hand.
    provider = None if written else PlanProvider("food")
    model = Script() if written else NoDays()
    with simulated(provider), patch("trip_agent.graph.Nodes", Watching):
        run_plan(model, Cache(), PlanRequest(run_id=uuid4(), form=TRIPS[name]), TODAY)
    return kept["plans"], kept["trip"]


def number(text):
    return float(text.replace(",", ""))


class CompareTests(unittest.TestCase):
    def test_every_sentence_is_true(self):
        checked = 0
        for name in ("jaipur", "goa", "wishes", "family", "waterfall", "dubai"):
            plans, trip = built_plans(name)
            groups = [group for size in (2, 3) for group in combinations(plans, size)]
            for group in groups:
                named = dict(zip("ABC", group))
                for letter, sides in compare.facts(named, trip).items():
                    for side, sentences in sides.items():
                        for kind, text in sentences.items():
                            with self.subTest(trip=name, plan=letter, text=text):
                                self.check(kind, side == "better", text, named, letter)
                                checked += 1
        self.assertGreater(checked, 60)

    def check(self, kind, better, text, plans, letter):
        me = plans[letter]
        self.assertNotIn(f"plan {letter}.", text.split(" Hotel taxes")[0])
        if kind == "cost":
            total = lambda b: sum(row.high_minor or 0 for row in b.plan.expenses) / 100
            for amount, word, other in re.findall(r"₹([\d,]+) (less|more) than plan ([ABC])", text):
                gap = total(plans[other]) - total(me)
                self.assertAlmostEqual(number(amount), abs(gap), delta=1)
                self.assertEqual((word == "less", better), (gap > 0, gap > 0))
        elif kind in ("rating", "visits", "stops"):
            value = {"rating": lambda b: b.stay.rating, "visits": lambda b: sum(len(d.visits) for d in b.plan.days),
                     "stops": lambda b: b.out.stops + b.back.stops}[kind]
            text = text.replace("none", "0")
            self.assertEqual(number(re.search(r": ([\d.]+),", text)[1]), value(me))
            for shown, other in re.findall(r"([\d.]+) for plan ([ABC])", text):
                self.assertEqual(number(shown), value(plans[other]))
                wins = value(me) < number(shown) if kind == "stops" else value(me) > number(shown)
                self.assertEqual(wins, better)
        elif kind == "places":
            mine = {me.plan.places[v.activity_id] for d in me.plan.days for v in d.visits}
            others = {b.plan.places[v.activity_id] for p, b in plans.items() if p != letter
                      for d in b.plan.days for v in d.visits}
            shown = [title for title in mine | others if title in text]
            self.assertTrue(shown)
            for title in shown:
                self.assertEqual((title in mine, title in others), (better, not better))

    def test_worked_example(self):
        plans, trip = built_plans("jaipur", written=False)
        cheap, dear = sorted(plans, key=lambda b: b.plan.high_minor)[::2]
        # Flights 11,400 + airport cars 1,359 + meals 9,000 + tickets 4,800 = 26,559 for both.
        # Zostop: hotel 2,480 + cars 1,645. Station Inn: hotel 4,400 + cars 1,993.
        self.assertEqual((3_068_400, 3_295_200), (cheap.plan.high_minor, dear.plan.high_minor))
        found = compare.facts({"A": dear, "B": cheap}, trip)
        # 32,952 - 30,684 = 2,268. Station Inn's price is without taxes, Zostop's is not.
        self.assertEqual("It costs ₹2,268 more than plan B. Hotel taxes are not included yet for plan A.",
                         found["A"]["worse"]["cost"])
        self.assertEqual("Its hotel is rated higher: 4.0, against 3.5 for plan A.", found["B"]["better"]["rating"])
        self.assertNotIn("stops", found["A"]["better"] | found["A"]["worse"])  # the same flights

    def test_equal_or_single_plans_have_nothing_to_compare(self):
        plans, trip = built_plans("jaipur")
        self.assertEqual({"better": {}, "worse": {}}, compare.facts({"A": plans[0]}, trip)["A"])
        same = compare.facts({"A": plans[0], "B": plans[0]}, trip)
        self.assertEqual([{"better": {}, "worse": {}}] * 2, list(same.values()))

    def test_small_gaps_are_left_out(self):
        plans, trip = built_plans("jaipur")
        near = copy.deepcopy(plans[0])
        near.plan.high_minor += 1300
        near.stay = near.stay.model_copy(update={"rating": plans[0].stay.rating - 0.04})
        self.assertEqual({"better": {}, "worse": {}}, compare.facts({"A": plans[0], "B": near}, trip)["A"])
        near.stay = near.stay.model_copy(update={"rating": plans[0].stay.rating - 0.1})
        self.assertEqual(["rating"], list(compare.facts({"A": plans[0], "B": near}, trip)["A"]["better"]))

    def test_unknown_values_are_not_compared(self):
        plans, trip = built_plans("jaipur")
        plans[0].stay = plans[0].stay.model_copy(update={"rating": None, "coordinates": None})
        found = compare.facts({"A": plans[0], "B": plans[1]}, trip)
        for sides in found.values():
            self.assertFalse({"rating", "centre"} & {*sides["better"], *sides["worse"]})

    def test_chosen(self):
        sentences = {"cost": "c", "rating": "r", "visits": "v", "places": "p"}
        self.assertEqual(["v", "c"], compare.chosen(["visits", "luck", "cost", "visits"], sentences))
        self.assertEqual(["c", "r"], compare.chosen(["luck"], sentences))
        self.assertEqual(3, len(compare.chosen(list(sentences), sentences)))
        self.assertEqual([], compare.chosen(["cost"], {}))

    def test_reasons(self):
        self.assertEqual("It is cheap. But its hotel is far.", compare.reasons(["It is cheap."], ["Its hotel is far.", "x"]))
        self.assertEqual("Its hotel is far.", compare.reasons([], ["Its hotel is far."]))
        self.assertEqual("It is cheap.", compare.reasons(["It is cheap."], []))

    def test_wishes(self):
        say = compare.wish_sentence
        self.assertEqual("", say("A", {"A": 0}, 0))
        self.assertEqual("It meets your wish.", say("A", {"A": 1, "B": 1}, 1))
        self.assertEqual("It meets your wish. We could not confirm it for plan B.", say("A", {"A": 1, "B": 0}, 1))
        self.assertEqual("We could not confirm your wish for this plan.", say("A", {"A": 0, "B": 1}, 1))
        self.assertEqual("It meets 2 of your 3 wishes, against 1 for plan C.", say("A", {"A": 2, "B": 2, "C": 1}, 3))


if __name__ == "__main__":
    unittest.main()
