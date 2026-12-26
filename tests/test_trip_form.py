"""Plan My Trip form rules, offline. Expected values are worked out by hand."""
import os
import unittest
from datetime import date
from unittest.mock import patch
from uuid import uuid4

from pydantic import ValidationError

from trip_agent.form import airport, check_form, limit_minor, to_trip
from trip_agent.models import Money, PlanForm, PlanRequest

TODAY = date(2027, 1, 1)


def data(**changes):
    return dict(origin="Delhi", destination="Jaipur", leave=date(2027, 1, 10), back=date(2027, 1, 14),
                adults=2) | changes


def check(**changes):
    return check_form(PlanForm(**data(**changes)), TODAY)


class TripForm(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"ORS_API_KEY": ""}))
        self.enterContext(patch("requests.sessions.Session.request",
                                side_effect=AssertionError("network call")))

    def only_error(self, field, *words, **changes):
        result = check(**changes)
        self.assertEqual([field], list(result.errors), result.errors)
        for word in words:
            self.assertIn(word, result.errors[field])
        return result

    def test_delhi_to_jaipur(self):
        result = check()
        self.assertEqual({}, result.errors)
        self.assertEqual([], result.warnings)
        self.assertEqual([], result.budget)
        self.assertEqual(("DEL", "JAI"), (result.route.origin_code, result.route.destination_code))
        self.assertEqual((False, "India"), (result.route.abroad, result.route.country))

    def test_city_with_several_airports_lists_codes(self):
        result = self.only_error("destination", "LHR", "LGW", destination="London")
        self.assertIsNone(result.route)
        self.assertNotIn("Which one should I use", result.errors["destination"])

    def test_chosen_airport_settles_a_city(self):
        result = check(destination="London", destination_airport="LHR")
        self.assertEqual({}, result.errors)
        self.assertEqual(("LHR", True, "United Kingdom"),
                         (result.route.destination_code, result.route.abroad, result.route.country))

    def test_manali_is_the_hill_town_and_not_the_suburb_of_chennai(self):
        self.assertEqual("KUU", check(destination="Manali").route.destination_code)  # Kullu, 50 km away

    def test_unknown_place_and_code(self):
        self.only_error("origin", "three-letter airport code", origin="Atlantis")
        self.only_error("origin_airport", "three-letter airport code", origin_airport="ZZZ")
        self.assertEqual(("DEL", None), airport("DEL", None))

    def test_same_airport_on_both_sides(self):
        self.only_error("destination", "same airport", destination="New Delhi")

    def test_leaving_date(self):
        self.only_error("leave", "passed", leave=date(2026, 12, 31))
        self.assertEqual({}, check(leave=TODAY).errors)
        self.assertEqual({}, check(leave=date(2027, 11, 27), back=date(2027, 11, 30)).errors)
        self.only_error("leave", "330 days", leave=date(2027, 11, 28), back=date(2027, 11, 30))

    def test_return_date(self):
        self.only_error("back", "after", back=date(2027, 1, 10))
        self.only_error("back", "after", back=date(2027, 1, 9))
        self.assertEqual({}, check(back=date(2027, 2, 8)).errors)
        self.only_error("back", "29 nights", back=date(2027, 2, 9))

    def test_travelers(self):
        self.assertEqual({}, check(adults=7, child_ages=[2, 17]).errors)
        self.only_error("child_ages", "up to 9", adults=8, child_ages=[5, 6])
        self.only_error("child_ages", "under 2", child_ages=[1])

    def test_abroad_budget_needs_daily_spend(self):
        budget = {"amount": 500000}
        for name in ("total", "itinerary"):
            self.only_error("daily_spend", "per person per day", destination="Dubai",
                            destination_airport="DXB", **{name: budget})
            self.assertEqual({}, check(destination="Dubai", destination_airport="DXB",
                                       daily_spend=5000, **{name: budget}).errors)
        self.assertEqual({}, check(destination="Dubai", destination_airport="DXB", flights=budget).errors)

    def test_food_alone_over_a_budget(self):
        # 2 people x 5 days x Rs 900 = Rs 9,000
        for name in ("total", "itinerary"):
            self.assertEqual({}, check(**{name: {"amount": 9000}}).errors)
            self.only_error(name, "₹9,000", "₹8,999", **{name: {"amount": 8999}})
        self.assertEqual({}, check(flights={"amount": 1}, hotel={"amount": 1}).errors)

    def test_daily_spend_replaces_the_food_estimate(self):
        # 2 people x 5 days x Rs 500 = Rs 5,000
        self.assertEqual({}, check(daily_spend=500, itinerary={"amount": 5000}).errors)
        self.only_error("itinerary", "₹5,000", daily_spend=500, itinerary={"amount": 4999})

    def test_five_percent_on_fifteen_thousand(self):
        self.assertEqual(1_575_000, limit_minor(Money(amount=15000, percent=5), 2))
        line, = check(total={"amount": 15000, "percent": 5}).budget
        self.assertEqual(("total", 1_500_000, 1_575_000, 5, "group"),
                         (line.name, line.amount_minor, line.limit_minor, line.percent, line.basis))

    def test_per_person_with_own_percentage(self):
        # Rs 10,000 x 3 people = Rs 30,000, plus 7% = Rs 32,100
        line, = check(child_ages=[8], hotel={"amount": 10000, "basis": "person", "percent": 7}).budget
        self.assertEqual((3_000_000, 3_210_000), (line.amount_minor, line.limit_minor))

    def test_parts_over_the_total_only_warn(self):
        result = check(total={"amount": 20000}, flights={"amount": 10000},
                       hotel={"amount": 5000, "percent": 20}, itinerary={"amount": 9000})
        self.assertEqual({}, result.errors)
        warning, = result.warnings
        self.assertIn("₹24,000", warning)
        self.assertEqual(["total", "flights", "hotel", "itinerary"], [line.name for line in result.budget])
        equal = check(total={"amount": 20000}, flights={"amount": 11000}, itinerary={"amount": 9000})
        self.assertEqual([], equal.warnings)

    def test_crowded_room_warns(self):
        self.assertEqual([], check(adults=4).warnings)
        warning, = check(adults=5).warnings
        self.assertIn("one hotel room", warning)

    def test_several_mistakes_are_reported_together(self):
        result = check(origin="Atlantis", leave=date(2026, 12, 1), back=date(2026, 11, 1),
                       child_ages=[0], total={"amount": 1})
        self.assertEqual({"origin", "leave", "back", "child_ages"}, set(result.errors))

    def test_trip_for_the_searches(self):
        form = PlanForm(**data(child_ages=[6], cabin="business", pace="packed", leave_window="morning",
                               total={"amount": 90000}))
        trip = to_trip(form, check_form(form, TODAY).route)
        self.assertEqual(("round_trip", "INR", None), (trip.trip_type, trip.currency, trip.nonstop))
        self.assertEqual(("DEL", "JAI"), (trip.departure_airport, trip.arrival_airport))
        self.assertEqual((date(2027, 1, 10), date(2027, 1, 14)), (trip.departure_date, trip.return_date))
        self.assertEqual((2, [6], "business", "packed", "morning"),
                         (trip.adults, trip.child_ages, trip.cabin, trip.pace, trip.departure_window))
        self.assertEqual((None, None, None), (trip.budget, trip.flight_max_price, trip.hotel_max_total))
        nonstop = form.model_copy(update={"nonstop": True})
        self.assertTrue(to_trip(nonstop, check_form(nonstop, TODAY).route).nonstop)

    def test_unknown_fields_and_bad_values_are_rejected(self):
        for changes in ({"budget": 5}, {"total": {"amount": 5, "currency": "USD"}}, {"origin": "  "},
                        {"origin_airport": "del"}, {"child_ages": [18]}, {"adults": 0},
                        {"total": {"amount": 0}}, {"total": {"amount": 5, "percent": 101}}):
            with self.subTest(changes), self.assertRaises(ValidationError):
                PlanForm(**data(**changes))
        with self.assertRaises(ValidationError):
            PlanRequest(run_id=uuid4(), form=data(), extra=True)


if __name__ == "__main__":
    unittest.main()
