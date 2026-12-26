"""Plan My Trip money rules and plan building, offline. Expected values are worked out by hand."""
import os
import unittest
from datetime import date, datetime, timedelta
from itertools import product
from unittest.mock import patch

from agents.routes import Drive
from evaluation.fixtures import Provider
from providers.serp_activity import serp_activity
from providers.serp_flight import serp_flight
from providers.serp_hotel import serp_hotel

from trip_agent.budget import amount_minor, fixed_minor, keep_possible, limit_minor
from trip_agent.build import (ASSUMED_AIRPORT_LEG, build, cheapest_plan, days_add_up, distances, route_legs,
                              sights_money, visits_wanted)
from trip_agent.form import find_route, to_trip
from trip_agent.models import DayDraft, Money, PlanForm, Stop

LEAVE, BACK = date(2027, 1, 10), date(2027, 1, 14)


def make_form(**changes):
    return PlanForm(**dict(origin="Delhi", destination="Jaipur", leave=LEAVE, back=BACK,
                           adults=2, pace="relaxed") | changes)


def money(amount, percent=0, basis="group"):
    return Money(amount=amount, percent=percent, basis=basis)


def offline(case):
    case.enterContext(patch.dict(os.environ, {"ORS_API_KEY": ""}))
    case.enterContext(patch("requests.sessions.Session.request", side_effect=AssertionError("network access")))


class TripBudget(unittest.TestCase):
    def setUp(self):
        offline(self)
        provider = Provider()
        for name in ("flight", "hotel", "activity"):
            self.enterContext(patch(f"providers.serp_{name}.serp_search", provider.search))
        form = make_form()
        self.route, errors = find_route(form)
        self.trip = to_trip(form, self.route)
        self.legs = route_legs(self.trip, self.route)
        one_way = {"trip_type": "one_way"}
        self.outbound = serp_flight("DEL", "JAI", self.trip.model_copy(update=one_way), None)[0]
        self.returning = serp_flight("JAI", "DEL", self.trip.model_copy(
            update=one_way | {"departure_date": BACK}), None)[0]
        self.hotels = serp_hotel(self.trip, LEAVE, BACK)
        self.places = serp_activity(self.trip)
        # First 4,000 flight each way and the Garden hotel at 8,000.
        self.out, self.back, self.garden = self.outbound[0], self.returning[0], self.hotels[0]

    def make(self, form=None, out=None, back=None, stay=None, places=None, **kwargs):
        form = form or make_form()
        route = kwargs.pop("route", self.route)
        trip = to_trip(form, self.route)
        return build(form, trip, route, kwargs.pop("legs", self.legs), out or self.out, back or self.back,
                     stay or self.garden, self.places if places is None else places, **kwargs)

    def rows(self, built):
        return {r.name: r.high_minor for r in built.plan.expenses}

    def visited(self, built):
        titles = {p.id: p.title for p in self.places}
        return sorted(titles[s.id] for d in built.days for s in d.stops if s.kind == "visit")

    def adds_up(self, built, form=None):
        form = form or make_form()
        return days_add_up(built, form, to_trip(form, self.route))

    def test_fixture_plan_costs(self):
        built = self.make()
        # Meals 2 x 5 x 900 = 9,000. Airport cars 75.5 km x 18 = 1,359. Park ticket 100 x 2 = 200.
        # The return leaves at 07:00, so one visit on each of the first 4 days. Round trips at straight
        # line x 1.35 x 18: 72 + 55 + 48 + 55 = 230. Itinerary 9,000 + 1,359 + 230 + 200 = 10,789.
        # Total 8,000 + 8,000 + 10,789 = 26,789. Low differs only in meals: 2 x 5 x 500, so 22,789.
        self.assertEqual({"Flights": 800_000, "Airport transfers": 135_900, "Accommodation": 800_000,
                          "Local travel": 23_000, "Meals": 900_000, "Admission": 20_000}, self.rows(built))
        self.assertEqual((2_678_900, 2_278_900), (built.plan.high_minor, built.plan.low_minor))
        self.assertEqual("Two one-way fares", built.plan.expenses[0].basis)
        self.assertEqual(([], False, "ai", 0), (built.problems, built.uses_extra, built.made_by,
                                                built.plan.over_target_minor))
        self.assertEqual([1, 1, 1, 1, 0], [len(d.visits) for d in built.plan.days])
        self.assertEqual((["Market", "Lake"], 5, {"code"}),
                         (built.left_out, len(built.days), {d.made_by for d in built.days}))
        self.assertEqual((self.places, []), (built.picked, built.must))
        self.assertTrue(self.adds_up(built))
        # Packed has room for all six.
        packed = self.make(make_form(pace="packed"))
        self.assertEqual((6, []), (len(self.visited(packed)), packed.left_out))
        self.assertTrue(self.adds_up(packed, make_form(pace="packed")))

    def test_limits_and_fixed_cost(self):
        self.assertEqual(1_575_000, limit_minor(money(15000, 5), 2))
        self.assertEqual(3_000_000, amount_minor(money(15000, 5, "person"), 2))
        # 9,000 food + 1,359 airport cars, or 2,000 x 2 people x 5 days.
        self.assertEqual(1_035_900, fixed_minor(make_form(), self.trip, self.legs))
        self.assertEqual(2_000_000, fixed_minor(make_form(daily_spend=2000), self.trip, self.legs))
        self.assertEqual(8, visits_wanted(make_form(pace="balanced"), 4))

    def left(self, form, back=None):
        return sights_money(form, to_trip(form, self.route), self.legs, self.out, back or self.back, self.garden)

    def test_sights_money(self):
        # Before sights: 8,000 flights + 8,000 hotel + 10,359 = 26,359 in total, 10,359 for the itinerary.
        self.assertIsNone(self.left(make_form()))
        self.assertIsNone(self.left(make_form(flights=money(8000), hotel=money(8000))))
        self.assertIsNone(self.left(make_form(total=money(30000), daily_spend=2000)))
        self.assertEqual(14_100, self.left(make_form(total=money(26500, 10))))  # the amount, not 29,150
        self.assertEqual(43_059, self.left(make_form(total=money(25037, 7))))  # past the amount: 26,789.59
        self.assertEqual(0, self.left(make_form(total=money(20000))))
        self.assertEqual(4_100, self.left(make_form(total=money(26500), itinerary=money(10400))))  # smaller box
        # Home a day late: one more date of meals, 2 x 900.
        late = self.back.model_copy(update={"arrival": self.back.arrival + timedelta(days=1)})
        self.assertEqual(64_100, self.left(make_form(itinerary=money(12800)), back=late))

    def test_exact_limit_keeps_all_and_one_rupee_less_drops_a_visit(self):
        # 430 is left for sights: 272 (Park) + 55 + 48 + 55. With 429 the last one goes: 26,734.
        for name, cost in (("total", 26789), ("itinerary", 10789)):
            exact = self.make(make_form(**{name: money(cost)}))
            self.assertEqual(([], False, 4), (exact.problems, exact.uses_extra, len(self.visited(exact))), name)
            self.assertEqual((cost * 100, 0), (exact.checks[0].cost_minor, exact.checks[0].over_amount_minor))
            short = self.make(make_form(**{name: money(cost - 1)}))
            self.assertEqual(([], False, 3), (short.problems, short.uses_extra, len(self.visited(short))), name)
            self.assertEqual((cost - 55) * 100, short.checks[0].cost_minor)
            self.assertIn("Not enough money left for: Adventure Park, Market, Lake.", short.notes)
            self.assertTrue(self.adds_up(short, make_form(**{name: money(cost - 1)})))

    def test_one_rupee_under_the_cheapest_visit(self):
        no_money = "No visit fits the money left after flights, hotel, meals and airport cars."
        # The cheapest visit is the Adventure Trail at 48, so 26,407 is the least.
        self.assertEqual((["Adventure Trail"], []), (lambda b: (self.visited(b), b.problems))(
            self.make(make_form(total=money(26407)))))
        self.assertEqual([no_money], self.make(make_form(total=money(26406))).problems)
        over = self.make(make_form(total=money(26358)))
        self.assertEqual(["The total cost is ₹26,359, over your total limit of ₹26,358.", no_money], over.problems)
        self.assertEqual((100, True), (over.plan.over_target_minor, over.uses_extra))

    def test_flight_and_hotel_limits_are_exact(self):
        for name in ("flights", "hotel"):
            exact = self.make(make_form(**{name: money(8000)}))
            self.assertEqual(([], False), (exact.problems, exact.uses_extra), name)
            short = self.make(make_form(**{name: money(7999)}))
            self.assertEqual(1, len(short.problems), name)
            self.assertIn(f"over your {name} limit", short.problems[0])
            self.assertTrue(short.uses_extra)

    def test_one_paisa_over_fails(self):
        out = self.out.model_copy(update={"price": 4000.01})
        built = self.make(make_form(flights=money(8000)), out=out)
        self.assertEqual(["The flights cost is ₹8,000.01, over your flights limit of ₹8,000."], built.problems)

    def test_per_person(self):
        self.assertEqual([], self.make(make_form(flights=money(4000, basis="person"))).problems)
        self.assertTrue(self.make(make_form(flights=money(3999, basis="person"))).problems)
        self.assertEqual(4, len(self.visited(self.make(make_form(total=money(13395, basis="person"))))))  # 26,790
        self.assertEqual(3, len(self.visited(self.make(make_form(total=money(13394, basis="person"))))))  # 26,788
        self.assertTrue(self.make(make_form(total=money(13179, basis="person"))).problems)  # 26,358

    def test_amount_against_limit_with_extra(self):
        # Inside the amount before sights, so sights stop at 26,500: 55 + 48 fit in 141, 55 more does not.
        inside = self.make(make_form(total=money(26500, 10)))
        self.assertEqual(([], False, ["Adventure Trail", "Art Museum"]),
                         (inside.problems, inside.uses_extra, self.visited(inside)))
        self.assertEqual(2_646_200, inside.plan.high_minor)
        # Already past 25,037: up to 25,037 x 1.07 = 26,789.59, which covers 26,789.
        past = self.make(make_form(total=money(25037, 7)))
        self.assertEqual(([], True, 2_678_959), (past.problems, past.uses_extra, past.checks[0].limit_minor))
        self.assertEqual(175_200, past.checks[0].over_amount_minor)  # 26,789 - 25,037
        # 24,634 x 1.07 = 26,358.38 is under the 26,359 before sights.
        self.assertIn("over your total limit", self.make(make_form(total=money(24634, 7))).problems[0])

    def test_must_uses_the_extra(self):
        park = self.places[0]  # 72 + 200 = 272, over the 141 left inside 26,500
        built = self.make(make_form(total=money(26500, 10)), must=[park])
        self.assertEqual(([], True, [park]), (built.problems, built.uses_extra, built.must))
        self.assertIn(park.id, built.plan.places)
        # Only the must uses the extra: 26,359 + 272. The other places would have fitted under 29,150.
        self.assertEqual((2_663_100, 13_100), (built.plan.high_minor, built.checks[0].over_amount_minor))
        self.assertEqual(["Park"], self.visited(built))
        without = self.make(make_form(total=money(26500)), must=[park])
        self.assertEqual(["Park is a must but could not be scheduled."], without.problems)
        self.assertFalse(without.uses_extra)

    def draft(self, lunch):
        return DayDraft(day=2, plans=["A"], morning=[Stop(place="P2", minutes=90)],
                        lunch=Stop(place=lunch, minutes=60))

    def with_restaurant(self, price, form=None):
        cafe = self.places[1].model_copy(update={"id": "cafe", "title": "Cafe", "price_text": price})
        return self.make(form, drafts=[self.draft("F1")], rows={"P2": self.places[1], "F1": cafe}, food=[cafe])

    def test_restaurant_above_the_meal_estimate(self):
        plain, dear = self.with_restaurant("₹300"), self.with_restaurant("₹500–₹600")
        self.assertNotIn("Restaurants above the meal estimate", self.rows(plain))
        row = dear.plan.expenses[-1]
        # (500 - 300) x 2 = 400 and (600 - 300) x 2 = 600.
        self.assertEqual(("Restaurants above the meal estimate", 40_000, 60_000),
                         (row.name, row.low_minor, row.high_minor))
        self.assertEqual((60_000, 40_000), (dear.plan.high_minor - plain.plan.high_minor,
                                            dear.plan.low_minor - plain.plan.low_minor))
        self.assertIn("cafe", [s.id for s in dear.days[1].stops])
        self.assertEqual("ai", dear.days[1].made_by)
        self.assertTrue(self.adds_up(dear))
        # The itinerary box counts it too.
        boxed = self.with_restaurant("₹500–₹600", make_form(itinerary=money(20000)))
        self.assertEqual(dear.plan.high_minor - 1_600_000, boxed.checks[0].cost_minor)

    def test_days_add_up(self):
        built = self.make()
        built.days[0].high_minor += 100
        self.assertFalse(self.adds_up(built))
        # Landing a day late leaves one date outside the days, whose meals are still paid.
        late = self.out.model_copy(update={"arrival": self.out.arrival + timedelta(days=1)})
        shifted = self.make(out=late)
        self.assertEqual(4, len(shifted.days))
        self.assertTrue(self.adds_up(shifted))

    def test_nine_nights_fill_every_day(self):
        places = [p.model_copy(update={"id": f"{p.id}-{n}", "title": f"{p.title} {n}"})
                  for n in range(7) for p in self.places]
        evening = self.back.departure.replace(hour=18) + timedelta(days=5)
        back = self.back.model_copy(update={"departure": evening, "arrival": evening + timedelta(hours=2)})
        form = make_form(back=BACK + timedelta(days=5), pace="packed")
        built = self.make(form, back=back, places=places)
        self.assertEqual(([], 10), (built.problems, len(built.days)))
        self.assertTrue(all(any(s.kind == "visit" for s in d.stops) for d in built.days))
        self.assertTrue(self.adds_up(built, form))

    def test_one_matrix_and_at_most_59_points(self):
        many = [self.garden.model_copy(update={"id": f"h{n}"}) for n in range(70)]
        with patch("trip_agent.build.road_matrix", return_value={}) as service:
            matrix = distances(many)
        self.assertEqual((1, 59), (service.call_count, len(service.call_args.args[0])))
        self.assertEqual(70 * 70, len(matrix))

    def test_daily_spend(self):
        form = make_form(daily_spend=2000)
        built = self.make(form)
        # 2,000 x 2 x 5 = 20,000, plus 8,000 flights and 8,000 hotel.
        self.assertEqual({"Flights": 800_000, "Accommodation": 800_000, "Daily spending": 2_000_000},
                         self.rows(built))
        self.assertEqual((3_600_000, 3_600_000), (built.plan.high_minor, built.plan.low_minor))
        self.assertEqual({(None, None)}, {(d.low_minor, d.high_minor) for d in built.days})
        self.assertTrue(self.adds_up(built, form))

    def test_abroad_without_daily_spend_is_not_estimated(self):
        built = self.make(route=self.route.model_copy(update={"abroad": True}))
        self.assertEqual({"Flights": 800_000, "Accommodation": 800_000, "Itinerary": None}, self.rows(built))
        self.assertEqual("unknown", built.plan.expenses[-1].kind)
        self.assertIn("Itinerary", built.plan.unknowns)
        self.assertEqual(1_600_000, built.plan.high_minor)
        self.assertEqual({(None, None)}, {(d.low_minor, d.high_minor) for d in built.days})
        self.assertTrue(self.adds_up(built))

    def test_place_without_coordinates(self):
        museum = self.places[1].model_copy(update={"coordinates": None})  # free entry
        built = self.make(places=[museum])
        # Hotel to the museum and back, 12 km each: 24 x 18 = 432.
        self.assertEqual(43_200, self.rows(built)["Local travel"])
        self.assertEqual(2_679_100, built.plan.high_minor)  # 8,000 + 8,000 + 9,000 + 1,359 + 432
        self.assertTrue(any("12 km is assumed" in w for w in built.plan.warnings))

    def test_unknown_airport_distance(self):
        built = self.make(legs=[ASSUMED_AIRPORT_LEG] * 4)
        self.assertEqual(252_000, self.rows(built)["Airport transfers"])  # 4 x 35 x 18
        self.assertTrue(any("35 km is assumed" in w for w in built.plan.warnings))
        far = self.route.model_copy(update={"origin_code": "LHR", "destination_code": "DXB"})
        trip = self.trip.model_copy(update={"origin": "London", "destination": "Dubai"})
        self.assertEqual([Drive(35.0, 60, True)] * 4, route_legs(trip, far))

    def test_must_place_that_does_not_fit(self):
        closed = self.places[0].model_copy(update={"operating_hours": dict.fromkeys(
            ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"), "Closed")})
        built = self.make(places=self.places[1:], must=[closed])
        self.assertEqual(["Park is a must but could not be scheduled."], built.problems)
        self.assertIn("Park", built.left_out)
        self.assertEqual(["No visit fits the available hours."], self.make(places=[closed]).problems)

    def test_must_place_is_scheduled_first(self):
        built = self.make(must=[self.places[-1]])
        self.assertEqual([], built.problems)
        self.assertIn(self.places[-1].id, built.plan.places)

    def test_flight_landing_next_day(self):
        late = self.out.model_copy(update={"arrival": self.out.arrival + timedelta(days=1)})
        built = self.make(out=late)
        self.assertEqual(date(2027, 1, 11), built.plan.days[0].on_date)
        self.assertEqual(4, len(built.plan.days))
        self.assertEqual(900_000, self.rows(built)["Meals"])  # still five calendar days from leaving
        after = self.out.model_copy(update={"arrival": self.out.arrival + timedelta(days=5)})
        self.assertIn("lands after the return flight leaves", self.make(out=after).problems[0])

    def blockers(self, form=None, outbound=None, returning=None, hotels=None):
        form = form or make_form()
        return keep_possible(form, to_trip(form, self.route), self.outbound if outbound is None else outbound,
                             self.returning if returning is None else returning,
                             self.hotels if hotels is None else hotels,
                             fixed_minor(form, self.trip, self.legs))

    def test_blockers(self):
        pricey = [self.garden.model_copy(update={"price": 9200.0})]
        found = self.blockers(make_form(hotel=money(8000)), hotels=pricey)
        self.assertEqual(["No hotel within ₹8,000. The cheapest found is ₹9,200. Raise the hotel budget."], found[4])
        self.assertEqual([], found[2])
        # Cheapest pair is 3,500 + 3,500.
        self.assertEqual(["No pair of flights within ₹6,999. The cheapest found is ₹7,000 for both ways. "
                          "Raise the flights budget."], self.blockers(make_form(flights=money(6999)))[4])
        self.assertEqual(["No itinerary within ₹10,000. The lowest cost found is ₹10,359. "
                          "Raise the itinerary budget."], self.blockers(make_form(itinerary=money(10000)))[4])
        # 7,000 + 8,000 + 10,359 = 25,359.
        self.assertEqual([], self.blockers(make_form(total=money(25359)))[4])
        self.assertEqual(["No trip within ₹25,358 in total. The lowest cost found is ₹25,359, before tickets and "
                          "sightseeing cars. Raise the total budget."], self.blockers(make_form(total=money(25358)))[4])

    def test_nothing_found_with_no_optional_box(self):
        for kind, sentence in (
                ("outbound", "No flights found from Delhi (DEL) to Jaipur (JAI) on 10 Jan. "
                             "Try another airport or date."),
                ("returning", "No flights found from Jaipur (JAI) to Delhi (DEL) on 14 Jan. "
                              "Try another airport or date."),
                ("hotels", "No hotels found in Jaipur for your dates. Try another date or destination.")):
            self.assertEqual([sentence], self.blockers(**{kind: []})[4])

    def test_nothing_found_with_a_cabin(self):
        self.assertEqual(["No flights found from Delhi (DEL) to Jaipur (JAI) on 10 Jan in business class. "
                          "Try another cabin, airport or date."],
                         self.blockers(make_form(cabin="business"), outbound=[])[4])

    def test_nothing_found_with_everything_filled(self):
        form = make_form(cabin="premium_economy", nonstop=True, leave_window="morning", back_window="night",
                         hotel_type="resort", facilities=["pool", "breakfast", "wifi"])
        self.assertEqual(
            ["No flights found from Delhi (DEL) to Jaipur (JAI) on 10 Jan in premium economy class, nonstop only, "
             "leaving in the morning. Try another cabin, time, airport or date, or allow stops.",
             "No flights found from Jaipur (JAI) to Delhi (DEL) on 14 Jan in premium economy class, nonstop only, "
             "leaving at night. Try another cabin, time, airport or date, or allow stops.",
             "No resorts found in Jaipur with pool, breakfast and Wi-Fi for your dates. "
             "Try another hotel type, date or destination, or tick fewer facilities."],
            self.blockers(form, outbound=[], returning=[], hotels=[])[4])

    def test_found_but_no_price(self):
        def unpriced(options):
            return [option.model_copy(update={"price": None}) for option in options]

        found = self.blockers(make_form(nonstop=True), outbound=unpriced(self.outbound), hotels=unpriced(self.hotels))
        self.assertEqual(["Flights were found from Delhi (DEL) to Jaipur (JAI) on 10 Jan, nonstop only, but none had "
                          "a price. Try another airport or date, or allow stops.",
                          "Hotels were found in Jaipur for your dates, but none had a price. "
                          "Try another date or destination."], found[4])

    def test_removed_options_are_counted(self):
        unpriced = self.garden.model_copy(update={"price": None})
        out, back, hotels, removed, blockers = self.blockers(make_form(hotel=money(8000)),
                                                             hotels=[*self.hotels, unpriced])
        self.assertEqual(([self.garden], []), (hotels, blockers))
        self.assertEqual(["Left out hotels with no price: 1.", "Left out hotels that cannot fit your budget: 1."],
                         removed)

    def test_keep_possible_never_removes_a_usable_option(self):
        dear = self.garden.model_copy(update={"id": "hotel-dear", "price": 20000.0})
        hotels = [*self.hotels, dear]
        combos = []
        for out, back, stay, places in product(self.outbound, self.returning, hotels,
                                               [self.places, *([p] for p in self.places)]):
            built = self.make(out=out, back=back, stay=stay, places=places)
            if not built.problems:
                rows = self.rows(built)
                combos.append((out.id, back.id, stay.id, rows["Flights"], rows["Accommodation"], built.plan.high_minor))
        dropped = 0
        # (box, amount in rupees): from below the cheapest possible to above the dearest.
        for case in ({}, {"total": 25000}, {"total": 26000}, {"total": 26789}, {"total": 30000}, {"total": 36000},
                     {"flights": 7000}, {"flights": 8000}, {"flights": 11000}, {"hotel": 8000}, {"hotel": 12000},
                     {"itinerary": 10600}, {"total": 31000, "flights": 11000, "hotel": 12000}):
            fits = [c for c in combos
                    if c[3] <= case.get("flights", 10**8) * 100 and c[4] <= case.get("hotel", 10**8) * 100
                    and c[5] <= case.get("total", 10**8) * 100 and c[5] - c[3] - c[4] <= case.get("itinerary", 10**8) * 100]
            out, back, stay, _, _ = self.blockers(make_form(**{k: money(v) for k, v in case.items()}), hotels=hotels)
            for index, kept, every in ((0, out, self.outbound), (1, back, self.returning), (2, stay, hotels)):
                self.assertLessEqual({c[index] for c in fits}, {o.id for o in kept}, case)
                dropped += len(every) - len(kept)
        self.assertGreater(dropped, 0)

    def cheapest(self, **changes):
        form = make_form(**changes)
        return cheapest_plan(form, self.trip, self.route, self.legs, self.outbound, self.returning,
                             self.hotels, self.places)

    def test_cheapest_plan(self):
        built = self.cheapest()
        self.assertEqual(("code", [], 3500.0, 3500.0, "Garden"),
                         (built.made_by, built.problems, built.out.price, built.back.price, built.stay.title))
        # The lowest total is found by trying every flight pair, hotel and single place.
        form = make_form()
        every = [build(form, self.trip, self.route, self.legs, o, b, h, [p])
                 for o in self.outbound for b in self.returning for h in self.hotels for p in self.places
                 if None not in (o.price, b.price, h.price)]
        lowest = min(b.plan.high_minor for b in every if not b.problems)
        self.assertEqual(0, lowest % 100)
        small = self.cheapest(total=money(lowest // 100))
        self.assertEqual((lowest, []), (small.plan.high_minor, small.problems))
        self.assertIsNone(self.cheapest(total=money(lowest // 100 - 1)))
        self.assertIsNone(self.cheapest(hotel=money(7999)))

    def test_cheapest_plan_looks_past_flights_that_leave_no_time(self):
        # The cheapest outbound flight lands on the last day, too late for a visit before the return.
        late = self.outbound[0].model_copy(update=dict(
            id="late", price=100.0, departure=datetime(2027, 1, 14, 12, 0), arrival=datetime(2027, 1, 14, 14, 30)))
        built = cheapest_plan(make_form(), self.trip, self.route, self.legs, [late, *self.outbound],
                              self.returning, self.hotels, self.places)
        self.assertNotEqual("late", built.out.id)
        self.assertEqual([], built.problems)

if __name__ == "__main__":
    unittest.main()
