"""The whole Plan My Trip workflow on simulated searches with a scripted AI."""
import json
import os
import re
import unittest
from datetime import date
from threading import Thread
from unittest.mock import patch
from uuid import uuid4

import httpx
from openai import APIConnectionError

from evaluation.plan_fixtures import PlanProvider, Script, read_payload, simulated
from providers.provider import ProviderError

from trip_agent import ai, graph
from trip_agent.graph import hotel_words, run_plan
from trip_agent.models import Money, PlanForm, PlanRequest
from trip_agent.search import Cache
from trip_agent.write import Written

TODAY, LEAVE, BACK = date(2026, 12, 24), date(2027, 1, 10), date(2027, 1, 14)


def make_form(**changes):
    return PlanForm(**dict(origin="Delhi", destination="Jaipur", leave=LEAVE, back=BACK,
                           adults=2, pace="relaxed") | changes)


def down():
    return APIConnectionError(request=httpx.Request("POST", "https://example.invalid"))


def price(line):
    return int(re.search(r"₹([\d,]+)", line)[1].replace(",", ""))


def name(line):
    return line.split(" | ")[0]


def dearest(rows):
    return name(max(rows, key=price))


def cheapest(rows):
    return name(min(rows, key=price))


def picks(payload, *choices):
    """Plans from (flight chooser, hotel chooser) pairs."""
    places = [name(line) for line in payload["places"][:4]]
    return {"plans": [{"out": flight(payload["outbound"]), "back": flight(payload["return"]),
                       "hotel": hotel(payload["hotels"]), "places": places}
                      for flight, hotel in choices]}


class Steered(Script):
    """Script with one function per prompt kind. The function gets the payload."""

    def __init__(self, **handlers):
        super().__init__()
        self.handlers = handlers

    def invoke(self, messages):
        kind = read_payload(self.payload(messages))[0]
        if kind in self.handlers:
            self.answers.insert(0, self.handlers[kind](self.payload(messages)))
        return super().invoke(messages)

    def kinds(self):
        return [read_payload(payload)[0] for payload in self.payloads]


def raising(payload):
    return down()


class Base(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"VOYAGER_PROVIDER": "openai", "OPENAI_BASE_URL": ""}))
        self.enterContext(patch.object(ai, "pause", lambda seconds: None))
        self.cache = Cache()

    def run_trip(self, model=None, provider=None, emit=None, fresh=False, **changes):
        self.model = model or Script()
        with simulated(provider) as self.provider:
            request = PlanRequest(run_id=uuid4(), form=make_form(**changes), fresh=fresh)
            response = run_plan(self.model, self.cache, request, TODAY, emit)
        self.assertFalse([note for note in response.notes if "Left out" in note])  # these belong in removed
        return response

    def calls(self, service):
        return [params for section, params in self.provider.calls if section == service]

    def assert_within(self, response):
        self.assertEqual(response.status, "plans", response.message)
        for card in response.plans:
            for check in card.checks:
                self.assertLessEqual(check.cost_minor, check.limit_minor)


class Normal(Base):
    def test_normal_trip(self):
        response = self.run_trip(total=Money(amount=60000), interests="old forts")
        self.assert_within(response)
        self.assertEqual(sorted(card.label for card in response.plans), ["A", "B", "C"])
        self.assertEqual((response.searches, response.ai_calls), (5, 4))
        self.assertEqual([read_payload(p)[0] for p in self.model.payloads], ["understand", "suggest", "write", "choose"])
        self.assertIsNone(response.results)
        self.assertIsNotNone(response.oldest_quote)
        card = response.plans[0]
        self.assertEqual(card.wishes[0].text, "old forts")
        self.assertEqual(card.flights_minor + card.hotel_minor + card.itinerary_high_minor, card.trip.high_minor)

    def test_no_wishes_skips_the_first_ai_step(self):
        response = self.run_trip()
        self.assertEqual([read_payload(p)[0] for p in self.model.payloads], ["suggest", "write", "choose"])
        self.assertEqual(response.ai_calls, 3)

    def test_form_errors_search_nothing(self):
        response = self.run_trip(back=LEAVE)
        self.assertEqual(response.status, "check_form")
        self.assertIn("back", response.errors)
        self.assertEqual((response.searches, response.ai_calls, self.provider.calls), (0, 0, []))

    def test_hotel_words(self):
        self.assertIsNone(hotel_words(make_form()))
        self.assertIsNone(hotel_words(make_form(hotel_type="hotel")))
        self.assertEqual(hotel_words(make_form(hotel_type="hostel")), "hostels")
        for words in ("near a lake", "Hotel near a lake", "hotels  near a lake"):
            self.assertEqual(hotel_words(make_form(), words), "hotels near a lake")
        self.assertEqual(hotel_words(make_form(hotel_type="resort"), "near a lake"), "resort near a lake")

    def test_second_identical_run_uses_no_searches(self):
        first = self.run_trip()
        second = self.run_trip()
        self.assertGreater(first.searches, 0)
        self.assertEqual((second.searches, self.provider.calls), (0, []))
        self.assertEqual(second.status, "plans")
        self.assertEqual(self.run_trip(fresh=True).searches, first.searches)


class Budgets(Base):
    over = staticmethod(lambda payload: picks(payload, (dearest, cheapest)))

    def test_over_budget_then_repaired(self):
        answers = [self.over, lambda payload: picks(payload, (cheapest, cheapest), (cheapest, dearest))]
        model = Steered(suggest=lambda payload: answers.pop(0)(payload))
        response = self.run_trip(model, flights=Money(amount=17000), hotel=Money(amount=60000))
        self.assert_within(response)
        self.assertEqual(model.kinds(), ["suggest", "suggest", "write", "choose"])
        fix = model.payloads[1]["fix"]
        self.assertTrue(fix[0].startswith("The plan with O"), fix)
        self.assertIn("over your flights limit of ₹17,000", fix[0])
        self.assertEqual({card.made_by for card in response.plans}, {"ai"})

    def test_code_plan_after_three_bad_tries(self):
        model = Steered(suggest=self.over)
        response = self.run_trip(model, flights=Money(amount=17000))
        self.assert_within(response)
        self.assertEqual(model.kinds(), ["suggest"] * 3 + ["write", "choose"])
        self.assertEqual([card.made_by for card in response.plans], ["code"])
        self.assertIn("chosen by code", response.plans[0].title)
        self.assertEqual(response.ai_calls, 5)

    def test_no_repair_without_time(self):
        model = Steered(suggest=self.over)
        with patch.object(graph, "REPAIR_SECONDS", 1000):
            response = self.run_trip(model, flights=Money(amount=17000))
        self.assertEqual(model.kinds(), ["suggest", "write", "choose"])
        self.assertEqual(response.plans[0].made_by, "code")

    def test_nothing_fits_after_the_tries(self):
        model = Steered(suggest=self.over)
        with patch.object(graph, "cheapest_plan", return_value=None):
            response = self.run_trip(model, flights=Money(amount=17000))
        self.assertEqual((response.status, response.plans), ("nothing_fits", []))
        self.assertIn("No plan we tried", response.message)
        self.assertEqual(len(response.change), len(set(response.change)))
        self.assertTrue(response.change and len(response.change) <= 5)
        self.assertFalse(any(re.search(r"\b[ORHP]\d", sentence) for sentence in response.change))

    def test_impossible_budget_states_the_true_lowest_cost(self):
        response = self.run_trip(total=Money(amount=12000))
        self.assertEqual(response.status, "nothing_fits")
        self.assertTrue(any("Raise the total budget" in c for c in response.change), response.change)
        # Without the lowest-price search, the total would count a dearer hotel than the cheapest one.
        self.assertEqual([params.get("sort_by") for params in self.calls("hotel")], [None, 3])
        self.assertEqual((response.ai_calls, response.results), (0, None))

    def test_lowest_price_search_rescues_the_hotel_budget(self):
        response = self.run_trip(hotel=Money(amount=2000))
        self.assert_within(response)
        self.assertEqual([params.get("sort_by") for params in self.calls("hotel")], [None, 3])

    def test_lowest_price_search_runs_once(self):
        response = self.run_trip(hotel=Money(amount=1000))
        self.assertEqual(response.status, "nothing_fits")
        self.assertEqual(len(self.calls("hotel")), 2)
        self.assertIn("The cheapest found is ₹1,400", response.change[0])

    def test_plans_using_extra_come_last(self):
        model = Steered(suggest=lambda p: picks(p, (cheapest, dearest), (cheapest, cheapest)),
                        choose=lambda p: {"order": sorted(p["plans"], reverse=True), "reviews": []})
        response = self.run_trip(model, hotel=Money(amount=10000, percent=100))
        self.assert_within(response)
        self.assertEqual([(c.label, c.uses_extra) for c in response.plans], [("A", False), ("B", True)])
        self.assertIsNone(response.plans[0].extra)
        used = response.plans[1].checks[0].over_amount_minor // 100
        self.assertEqual(f"It uses ₹{used:,} of your extra on the hotel budget.", response.plans[1].extra)

    def test_plan_a_is_the_one_the_ai_chose(self):
        def choose(payload):
            order = sorted(payload["plans"], reverse=True)
            last = payload["facts"][order[0]]
            return {"order": order, "reviews": [
                {"plan": p, "summary": f"Trip {i}.", "worse": ["cost"],
                 "better": [line.split(" | ")[0] for line in last["better"]][-1:]} for i, p in enumerate(order)]}

        model = Steered(choose=choose)
        response = self.run_trip(model)
        self.assertEqual(["A", "B", "C"], [c.label for c in response.plans])
        self.assertEqual("Trip 0.", response.plans[0].summary)
        first, others = response.plans[0], response.plans[1:]
        for other in others:  # letters in the sentences follow the order shown
            gap = first.trip.high_minor - other.trip.high_minor
            if gap > first.trip.high_minor / 100:
                self.assertIn(f"{gap // 100:,} more than plan {other.label}", " ".join(first.worse))
        self.assertEqual(response.reason, graph.compare.reasons(first.better, first.worse))
        self.assertNotIn("than plan A", " ".join(first.better + first.worse))


class OneWayDown(PlanProvider):
    def __init__(self, origin):
        super().__init__()
        self.origin = origin

    def search(self, params):
        if params.get("departure_id") == self.origin:
            raise ProviderError("simulated outage", retryable=True)
        return super().search(params)


class Failures(Base):
    def test_each_search_failing_is_named(self):
        cases = [("outbound flights", OneWayDown("DEL")), ("return flights", OneWayDown("JAI")),
                 ("hotels", PlanProvider("hotel")), ("places", PlanProvider("activity"))]
        for service, provider in cases:
            with self.subTest(service):
                self.cache = Cache()
                response = self.run_trip(provider=provider)
                self.assertEqual(response.status, "search_failed")
                self.assertIn(f"search for {service} failed", response.message)
                self.assertIsNotNone(response.results)
                self.assertEqual((response.plans, response.ai_calls), ([], 0))
                if not isinstance(provider, OneWayDown):
                    self.assertEqual(response.searches, len(provider.calls))

    def test_ai_down_from_the_start(self):
        model = Steered(understand=raising, suggest=raising)
        response = self.run_trip(model, interests="forts")
        self.assertEqual((response.status, response.ai_calls), ("ai_failed", 6))
        self.assertTrue(response.results.hotels and response.results.outbound)
        self.assertEqual(response.plans, [])
        # The page says why, both times, so that a rejected key is not mistaken for a slow answer.
        self.assertTrue(any(note.startswith("The AI could not read your wishes") and "The AI service" in note
                            for note in response.notes))
        self.assertTrue(any(note.startswith("Why it stopped: The AI service") for note in response.notes))

    def test_a_failed_run_does_not_claim_a_last_check(self):
        steps = []
        self.run_trip(Steered(suggest=raising), emit=steps.append)
        titles = [step.get("title", "") for step in steps]
        self.assertTrue(any(title.startswith("Asking the AI for plans") for title in titles))
        self.assertFalse(any(title.startswith("Checking every price") for title in titles))

    def test_ai_down_only_for_the_wishes(self):
        model = Steered(understand=raising)
        response = self.run_trip(model, interests="forts", notes="no early starts")
        self.assert_within(response)
        self.assertEqual(response.plans[0].wishes[0].text, "forts. no early starts")
        self.assertTrue(any("could not read your wishes" in note for note in response.notes))

    def test_ai_down_only_for_the_choice(self):
        response = self.run_trip(Steered(choose=raising), interests="forts")
        self.assert_within(response)
        self.assertTrue(response.reason.startswith("The AI could not compare these plans, so the cheapest is listed first."))
        totals = [card.trip.high_minor for card in response.plans]
        self.assertEqual(sorted(totals), totals)
        self.assertNotIn("wish", response.reason)  # nobody judged the wishes
        self.assertIn("less than plan", response.plans[0].better[0])
        self.assertEqual(response.plans[0].wishes[0].status, "cannot_confirm")

    def test_ai_down_on_a_later_try_uses_code(self):
        answers = [Budgets.over, raising, raising, raising]
        model = Steered(suggest=lambda payload: answers.pop(0)(payload))
        response = self.run_trip(model, flights=Money(amount=17000))
        self.assert_within(response)
        self.assertEqual(response.plans[0].made_by, "code")


class ExtraSearch(Base):
    @staticmethod
    def again(payload):
        answer = picks(payload, (cheapest, cheapest))
        answer["search_again"] = {"what": "hotel", "query": "near a waterfall", "wish": "W1"}
        return answer

    def test_one_extra_search_and_names_stay(self):
        model = Steered(suggest=self.again)
        response = self.run_trip(model, destination="Kochi", interests="a waterfall")
        self.assert_within(response)
        self.assertEqual(len(self.calls("hotel")), 2)
        self.assertEqual(self.calls("hotel")[1]["q"], "hotels near a waterfall in Kochi")
        first, second = [p for p in model.payloads if "outbound" in p][:2]
        self.assertTrue(first["can_search_again"])
        self.assertFalse(second["can_search_again"])
        self.assertEqual(second["hotels"][:len(first["hotels"])], first["hotels"])
        self.assertGreater(len(second["hotels"]), len(first["hotels"]))
        self.assertIn("Athirappilly", " ".join(second["hotels"]))

    def test_failed_answer_after_the_search_uses_the_earlier_plans(self):
        answers = [self.again, raising, raising, raising]
        model = Steered(suggest=lambda payload: answers.pop(0)(payload))
        response = self.run_trip(model, destination="Kochi", interests="a waterfall")
        self.assert_within(response)
        self.assertEqual(response.plans[0].made_by, "ai")

    def test_failed_extra_search_goes_on_with_the_first_results(self):
        class ExtraDown(PlanProvider):
            def search(self, params):
                answer = super().search(params)
                if "waterfall" in params.get("q", ""):
                    raise ProviderError("simulated outage", retryable=True)
                return answer

        model = Steered(suggest=self.again)
        response = self.run_trip(model, provider=ExtraDown(), destination="Kochi", interests="a waterfall")
        self.assert_within(response)
        self.assertEqual((response.searches, len(self.provider.calls)), (6, 6))  # restaurants too
        self.assertIn(graph.EXTRA_FAILED, response.notes)

    def test_facilities_are_counted_once_over_both_hotel_searches(self):
        class NoPool(PlanProvider):
            def search(self, params):
                answer = super().search(params)
                for hotel in answer.get("properties", [])[::2]:
                    hotel["amenities"] = []
                return answer

        response = self.run_trip(Steered(suggest=self.again), provider=NoPool(), destination="Kochi",
                                 interests="a waterfall", facilities=["wifi"])
        self.assertEqual(2, len(self.calls("hotel")))
        with simulated(NoPool()):
            listed = {}
            for params in self.calls("hotel"):
                listed |= {h["name"]: h["amenities"] for h in NoPool().search(params)["properties"]}
        without = sum(not amenities for amenities in listed.values())
        self.assertGreater(without, 0)
        self.assertEqual([f"Left out hotels without the facilities you ticked: {without}."],
                         [line for line in response.removed if "facilities" in line])

    def test_the_title_names_the_hotel(self):
        response = self.run_trip()
        self.assertEqual(3, len(response.plans))
        for card in response.plans:
            self.assertEqual(f"Stay at {card.trip.hotel.title}", card.title)

    def test_never_more_than_seven_searches(self):
        words = {"wishes": [{"text": "a waterfall"}], "place_search": "waterfalls"}
        model = Steered(understand=lambda payload: words, suggest=self.again)
        response = self.run_trip(model, destination="Kochi", back=date(2027, 1, 17), pace="packed",
                                 hotel=Money(amount=3000), interests="a waterfall")
        self.assertEqual((response.searches, len(self.provider.calls)), (7, 7))
        self.assertFalse(any(p["can_search_again"] for p in model.payloads[2:] if "outbound" in p))
        self.assertLessEqual(len(self.calls("hotel")), 3)


class Dates(Base):
    def test_check_in_follows_the_arrivals(self):
        response = self.run_trip(leave_window="night")
        self.assert_within(response)
        self.assertEqual(self.calls("hotel")[0]["check_in_date"], "2027-01-11")
        self.assertEqual(response.plans[0].trip.flight.arrival.date(), date(2027, 1, 11))

    def test_flights_landing_another_day_are_left_out(self):
        model = Script()
        response = self.run_trip(model)
        self.assertEqual(self.calls("hotel")[0]["check_in_date"], "2027-01-10")
        self.assertFalse(any("lands Mon 11" in line for line in model.payloads[0]["outbound"]))
        self.assertIn("Left out outbound flights that do not land on 10 Jan: 2.", response.removed)

    def test_every_arrival_on_the_return_date(self):
        response = self.run_trip(leave_window="night", back=date(2027, 1, 11))
        self.assertEqual(response.status, "nothing_fits")
        self.assertIn("later return date", response.change[0])
        self.assertEqual(self.calls("hotel"), [])


class Days(Base):
    """Restaurants and the written days, from the search to the cards."""

    def test_every_day_is_there_and_written_by_the_ai(self):
        response = self.run_trip(back=date(2027, 1, 19), pace="balanced")
        self.assert_within(response)
        self.assertEqual(1, len(self.calls("food")))
        for card in response.plans:
            self.assertEqual(list(range(1, 11)), [day.number for day in card.days])
            self.assertEqual({"ai"}, {day.made_by for day in card.days})
            self.assertEqual(sum(day.low_minor for day in card.days) <= card.trip.high_minor, True)
        named = [s.name for day in response.plans[0].days for s in day.stops if s.kind == "meal" and s.id]
        self.assertGreater(len(named), 4)

    def test_nothing_fits_never_searches_restaurants(self):
        self.run_trip(total=Money(amount=12000))
        self.assertEqual([], self.calls("food"))

    def test_restaurants_down(self):
        response = self.run_trip(provider=PlanProvider("food"))
        self.assert_within(response)
        self.assertIn(graph.NO_FOOD, response.notes)
        meals = [s for card in response.plans for day in card.days for s in day.stops if s.kind == "meal"]
        self.assertTrue(meals)
        self.assertEqual({None}, {s.id for s in meals})

    def test_ai_cannot_write_the_days(self):
        for answer in (raising, lambda payload: "not json"):
            with self.subTest(answer):
                response = self.run_trip(Steered(write=answer))
                self.assert_within(response)
                days = [day for card in response.plans for day in card.days]
                self.assertEqual({"code"}, {day.made_by for day in days})
                self.assertTrue(any(s.kind == "visit" for day in days for s in day.stops))
                self.assertTrue(any("your days" in note for note in response.notes), response.notes)

    def test_free_time_never_takes_a_place_a_dislike_rules_out(self):
        """The AI plans one visit. Code fills the rest from all other places, but only once it knows the museums."""
        wishes = {"wishes": [{"text": "No museums", "avoid": True}]}

        def write(named):
            def handler(payload):
                rows = [line for line in payload["places"] if "Museum" not in line]
                empty = [{"day": n, "plans": list("ABC"), "morning": [{"place": name(rows[0]), "minutes": 60}] * (n == 2)}
                         for n in range(1, 11)]
                museums = [name(line) for line in payload["places"] if "Museum" in line.split(" | ")[1]]
                return {"days": empty, "ruled_out": museums * named}
            return handler

        def suggest(payload):
            return picks(payload | {"places": [p for p in payload["places"] if "Museum" not in p]}, (cheapest, cheapest))

        for named, fewest in ((True, 12), (False, 4)):
            with self.subTest(named=named):
                model = Steered(understand=lambda p: wishes, suggest=suggest, write=write(named))
                card = self.run_trip(model, back=date(2027, 1, 19), pace="balanced", notes="No museums").plans[0]
                seen = [s.name for d in card.days for s in d.stops if s.kind == "visit"]
                self.assertFalse([title for title in seen if "Museum" in title])
                self.assertGreaterEqual(len(seen), fewest)
                self.assertEqual(named, len(seen) > 4)

    def test_no_time_left_still_gives_whole_days(self):
        with patch.object(graph, "COMPARE_SECONDS", 1000):
            response = self.run_trip(model := Steered())
        self.assert_within(response)
        self.assertNotIn("write", model.kinds())
        self.assertIn("choose", model.kinds())
        self.assertEqual({"code"}, {day.made_by for card in response.plans for day in card.days})

    def test_too_few_places_adds_day_trips(self):
        class Few(PlanProvider):
            def search(self, params):
                answer = super().search(params)
                if self.calls[-1][0] == "activity":
                    answer["local_results"] = answer["local_results"][:4]
                return answer

        for provider, extra in ((Few(), 1), (Few("day trips"), 1), (PlanProvider(), 0)):
            with self.subTest(extra=extra, fail=provider.fail):
                self.cache = Cache()
                response = self.run_trip(provider=provider, back=date(2027, 1, 19), pace="balanced")
                self.assert_within(response)
                self.assertEqual(extra, len(self.calls("day trips")))
                self.assertLessEqual(response.searches, 7)


class OwnWords(Base):
    """Hours and food from the traveler's words reach the finished plans."""
    def run_words(self, understanding, notes, **more):
        return self.run_trip(model=Script(understanding), notes=notes, **more)

    def stops(self, response):
        return [s for card in response.plans for d in card.days for s in d.stops]

    def test_a_late_dinner_is_late_in_every_plan(self):
        response = self.run_words({"wishes": [{"text": "Dinner after 10 pm"}], "times": {"dinner_from": "22:00"}},
                                  "dinner after 10 pm")
        dinners = [s.start for s in self.stops(response) if s.part == "dinner"]
        self.assertTrue(dinners and min(dinners) >= "22:00", dinners)
        self.assertEqual((1320, 1440), (response.hours.dinner[0], response.hours.end))
        self.assertTrue(any("dinner from 22:00" in note for note in response.notes))

    def test_the_usual_hours_need_no_note(self):
        response = self.run_trip()
        self.assertIsNone(response.hours)
        self.assertFalse(any("From your words" in note for note in response.notes))

    def test_code_names_no_restaurant_when_the_ai_could_not_judge_the_diet(self):
        wish = {"wishes": [{"text": "Only vegetarian food", "about": "food", "strict": True}]}

        with patch("trip_agent.graph.write_days", lambda *args: Written(
                {p: [] for p in args[5]}, {}, set(), set(), set(), dict(args[6]), 1, True, ["failed"])):
            response = self.run_words(wish, "only vegetarian food")
            self.assertTrue(response.plans)
            self.assertFalse([s.name for s in self.stops(response) if s.kind == "meal" and s.id])
            plain = self.run_trip()
            self.assertTrue([s.name for s in self.stops(plain) if s.kind == "meal" and s.id])


class FinalCheck(Base):
    def test_changed_plan_is_dropped(self):
        def cheaper(built):
            built.plan.hotel = built.plan.hotel.model_copy(update={"price": 1.0})

        def moved(built):
            built.plan.days[0].on_date = date(2027, 2, 1)

        def lowered(built):
            built.plan.high_minor -= 100

        def early(built):  # before the place opens
            stop = next(s for day in built.days for s in day.stops if s.kind == "visit")
            stop.start, stop.end = "05:10", "05:40"

        def unlisted(built):  # a ticket that no longer adds up
            next(day for day in built.days if day.low_minor).low_minor += 100

        for change in (cheaper, moved, lowered, early, unlisted):
            with self.subTest(change.__name__):
                response = self.run_trip(Steered(suggest=lambda p: picks(p, (cheapest, cheapest))))
                title = response.plans[0].trip.hotel.title
                real = graph.build

                def build(*args, **kwargs):
                    built = real(*args, **kwargs)
                    if built.stay.title == title:
                        change(built)
                    return built

                with patch.object(graph, "build", build):
                    response = self.run_trip(Steered(suggest=lambda p: picks(p, (cheapest, cheapest),
                                                                              (cheapest, dearest))))
                self.assertEqual(len(response.plans), 1)
                self.assertNotEqual(response.plans[0].trip.hotel.title, title)
                self.assertTrue(any("failed the final check" in note for note in response.notes))

    def test_no_plan_shown_when_all_fail(self):
        with patch.object(graph, "confirmed", return_value=False):
            response = self.run_trip()
        self.assertEqual((response.status, response.plans, response.reason), ("nothing_fits", [], ""))


class Streaming(Base):
    def test_step_events(self):
        events = []
        response = self.run_trip(emit=events.append, interests="forts", notes="SECRETNOTE please")
        self.assertEqual(response.status, "plans")
        self.assertEqual({event["type"] for event in events}, {"step"})
        titles = [event["title"] for event in events if event["status"] == "running"]
        order = ["Checking your form", "Reading your wishes", "Searching outbound", "Searching hotels",
                 "against your limits", "Asking the AI", "Adding up", "Searching restaurants",
                 "Writing your days", "Comparing", "Checking every price"]
        found = [next(i for i, title in enumerate(titles) if part in title) for part in order]
        self.assertEqual(found, sorted(found))
        self.assertNotIn("SECRETNOTE", json.dumps(events))
        self.assertFalse(graph.workflow.enabled.get())


class TwoRuns(Base):
    def test_runs_do_not_mix(self):
        results = {}
        forms = {"Jaipur": make_form(), "Goa": make_form(destination="Goa")}

        def run(city):
            results[city] = run_plan(Script(), self.cache, PlanRequest(run_id=uuid4(), form=forms[city]), TODAY)

        with simulated():
            threads = [Thread(target=run, args=(city,)) for city in forms]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        for city, code in (("Jaipur", "JAI"), ("Goa", "GOI")):
            response = results[city]
            self.assertEqual((response.status, response.route.destination_code), ("plans", code))
            self.assertEqual(response.searches, 5)
            for card in response.plans:
                self.assertIn(code, card.trip.flight.journey.route)


if __name__ == "__main__":
    unittest.main()
