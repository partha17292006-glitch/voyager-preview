import unittest
from datetime import date, datetime
from unittest.mock import patch

from agents.budget import compare, ledger, winners, Candidate
from agents.routes import road_matrix
from schemas.planner import ActivityOption, DayPlan, FlightOption, HotelOption, Journey, SectionResult, Trip, Visit


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.trip = Trip(adults=2, budget=20000, budget_basis="group", currency="INR",
                         departure_date=date(2027, 1, 4), days=3, trip_type="round_trip")
        self.flight = FlightOption(id="f", title="Flight", source_url="", currency="INR", price=5000,
            departure=datetime(2027, 1, 4, 8), arrival=datetime(2027, 1, 4, 10),
            return_departure=datetime(2027, 1, 6, 18), return_arrival=datetime(2027, 1, 6, 20),
            journey=Journey(route="A to B", minutes=500, transfer_cost=1200, total=6200))
        self.hotel = HotelOption(id="h", title="Hotel", source_url="", currency="INR", price=3000,
            effective_cost=3999, coordinates=(26.92, 75.82), tax_inclusive=True)
        self.place = ActivityOption(id="a", title="Museum", source_url="", currency="INR",
            coordinates=(26.91, 75.82), price_text="₹100")
        self.days = [DayPlan(day=1, activity_ids=["a"], local_cost=400, travel_minutes=20,
                             visits=[Visit(activity_id="a", start="15:30", end="17:00", travel_minutes=10)])]

    def plan(self):
        return ledger(self.trip, self.flight, self.hotel, self.days, {"a": self.place}, 3)

    def compare(self, **locks):
        work = {"check_in": "2027-01-04", "check_out": "2027-01-06"}
        sections = {k: SectionResult(section=k, status="ok", options=[v])
                    for k, v in (("flight", self.flight), ("hotel", self.hotel))}
        with patch.dict("os.environ", {"ORS_API_KEY": ""}):
            matrix = road_matrix({"a": self.place.coordinates, "h": self.hotel.coordinates})
        return compare(self.trip, work, sections, [self.place], matrix, **locks)

    def test_totals_count_each_quote_transfer_and_reserve_once(self):
        plan = self.plan()
        self.assertEqual(plan.quoted_minor, 800000)
        self.assertEqual(plan.low_minor, (5000+3000+1200+400+3000+200+1000)*100)
        self.assertEqual(plan.high_minor, (5000+3000+1200+400+5400+200+1000)*100)
        self.assertEqual(plan.travel_minutes, 520)
        self.assertEqual(plan.unknowns, [])

    def test_missing_prices_are_not_free(self):
        self.hotel.price = None
        self.flight.journey.transfer_cost = None
        self.days[0].local_cost = None
        self.place.price_text = None
        plan = self.plan()
        self.assertEqual(set(plan.unknowns), {"Accommodation", "Airport transfers", "Local travel"})
        self.assertEqual(next(e.high_minor for e in plan.expenses if e.name == "Unpriced visits"), 100000)
        self.assertIn("Partial estimates", self.compare().message)

    def test_custom_allowances_children_and_zero(self):
        self.trip.child_ages = [8]
        self.trip.food_per_day = 300
        self.trip.ticket_per_visit = 0
        self.trip.extra_costs = 200
        self.place.price_text = "Variable"
        self.trip.budget_basis = "person"
        plan = self.plan()
        self.assertEqual(plan.low_minor, (8000+1200+400+2700+200+3000)*100)
        self.assertEqual(plan.low_minor, plan.high_minor)

    def test_strict_upper_bound_flexible_alternative_and_infeasible(self):
        self.trip.budget = 15000
        self.trip.budget_mode = "strict"
        strict = self.compare()
        self.assertFalse(strict.plans)
        self.assertIn("above the limit", strict.message)
        self.trip.budget_mode = "flexible"
        flexible = self.compare()
        self.assertEqual(len(flexible.plans), 1)
        self.assertGreater(flexible.plans[0].over_target_minor, 0)
        self.assertLessEqual(flexible.plans[0].high_minor, 1650000)
        self.trip.budget = 10000
        self.assertFalse(self.compare().plans)

    def test_overnight_landing_disclosed(self):
        self.flight.return_arrival = datetime(2027, 1, 7, 1)
        plan = self.compare().plans[0]
        self.assertTrue(any("next day" in w for w in plan.warnings))
        self.assertEqual(next(e.high_minor for e in plan.expenses if e.name == "Meals"), 720000)

    def test_bounded_adjustment_preserves_flight_and_stay(self):
        self.trip.budget = 11000
        self.trip.food_per_day = 0
        self.trip.ticket_per_visit = 900
        self.trip.budget_mode = "strict"
        self.place.price_text = "Free"
        paid = self.place.model_copy(update={"id": "b", "price_text": None})
        work = {"check_in": "2027-01-04", "check_out": "2027-01-06"}
        sections = {k: SectionResult(section=k, status="ok", options=[v])
                    for k, v in (("flight", self.flight), ("hotel", self.hotel))}
        with patch.dict("os.environ", {"ORS_API_KEY": ""}):
            matrix = road_matrix({"a": self.place.coordinates, "b": paid.coordinates, "h": self.hotel.coordinates})
        result = compare(self.trip, work, sections, [self.place, paid], matrix, "f", "h")
        self.assertEqual(result.plans[0].places, {"a": "Museum"})
        self.assertEqual(result.locked, ["Flight", "Hotel"])
        self.assertIn("Reduced sightseeing", result.plans[0].warnings[-1])

    def test_unavailable_locks_and_overnight_mismatch(self):
        self.assertFalse(self.compare(hotel_lock="other").plans)
        self.assertFalse(self.compare(flight_lock="other").plans)
        self.flight.arrival = datetime(2027, 1, 5, 1)
        comparison = self.compare()
        self.assertFalse(comparison.plans)
        self.assertIn("refresh stay dates", comparison.message)

    def test_distinct_winners_and_duplicate_suppression(self):
        candidates = []
        for ident, high, preference, comfort in (("cheap", 100, 0, 0), ("mid", 150, 5, 3), ("luxury", 200, 3.5, 5)):
            plan = self.plan().model_copy(update={"id": ident, "high_minor": high})
            candidates.append(Candidate(plan, preference, comfort))
        self.assertEqual([p.label for p in winners(candidates)], ["Balanced", "Budget", "Comfort"])
        self.assertEqual(len(winners(candidates[:1])), 1)
