import unittest

from agents.date_resolver import local_dates, resolve_dates
from schemas.planner import TurnUpdate


class DateResolverTests(unittest.TestCase):
    def resolve(self, prompt, rules=(), today="2026-12-19", trip=None, sections=("flight",), **changes):
        turn = TurnUpdate(action="search", sections=list(sections), relative_dates=[
            dict(target=target, reference=ref, value=value, unit=unit) for target, ref, value, unit in rules
        ], changes=changes)
        resolve_dates(turn, {"today": today, "trip": trip or {}}, prompt)
        return turn

    def test_spelling_number_words_and_offsets(self):
        cases = {"aftr 10 days": "2026-12-29", "AFTR ten dys!": "2026-12-29",
                 "in 2 weks": "2027-01-02", "tmrw": "2026-12-20", "day after tomorrow": "2026-12-21"}
        for prompt, expected in cases.items():
            with self.subTest(prompt=prompt):
                turn = self.resolve(prompt, departure_date="2099-01-01", days=10)
                self.assertEqual(turn.changes.departure_date, expected)
                self.assertIsNone(turn.changes.days)

    def test_missed_compound_offsets(self):
        turn = self.resolve("fly aftr ten dys and retrn five days latr")
        self.assertEqual(turn.changes.departure_date, "2026-12-29")
        self.assertEqual(turn.changes.return_date, "2027-01-03")
        self.assertEqual(turn.changes.trip_type, "round_trip")

    def test_structured_dates_resolve_in_dependency_order(self):
        turn = self.resolve("travel 10 din baad and come back five days later", [
            ("return_date", "departure_date", 5, "days"), ("departure_date", "today", 10, "days")],
            trip={"departure_date": "2026-12-20"})
        self.assertEqual(turn.changes.return_date, "2027-01-03")
        self.assertEqual(turn.changes.departure_date, "2026-12-29")

    def test_calendar_boundaries_and_weekday(self):
        for today, expected in (("2027-01-31", "2027-02-28"), ("2028-01-31", "2028-02-29"),
                                ("2026-12-31", "2027-01-31")):
            self.assertEqual(self.resolve("in one month", today=today).changes.departure_date, expected)
        turn = self.resolve("hotel nxt friday for 3 nights", [("check_in_date", "today", 1, "friday")],
                            today="2026-12-25", sections=("hotel",), nights=3)
        self.assertEqual(turn.changes.check_in_date, "2027-01-01")
        self.assertEqual(turn.changes.nights, 3)

    def test_duration_is_not_a_date(self):
        turn = self.resolve("stay for 5 days", days=5)
        self.assertIsNone(turn.changes.departure_date)
        self.assertEqual(turn.changes.days, 5)
        turn = self.resolve("leave after ten days for five days", [("departure_date", "today", 10, "days")], days=5)
        self.assertEqual(turn.changes.days, 5)
        self.assertEqual(turn.changes.departure_date, "2026-12-29")

    def test_duration_is_not_an_extra_return_offset(self):
        turn = self.resolve("fly after one month for 5 days", [
            ("departure_date", "today", 1, "months"), ("return_date", "departure_date", 5, "days")],
            today="2027-01-31", trip_type="round_trip")
        self.assertEqual(turn.changes.departure_date, "2027-02-28")
        self.assertEqual(turn.changes.days, 5)
        self.assertIsNone(turn.changes.return_date)
        self.assertIsNone(turn.changes.trip_type)

    def test_partial_stay_does_not_replace_trip_length(self):
        turn = self.resolve("fly tomorrow, stay in Delhi for 2 days of a 7-day trip",
                            [("departure_date", "today", 1, "days")], days=7)
        self.assertEqual(turn.changes.days, 7)

    def test_pending_stay_does_not_move_known_departure(self):
        state = {"trip": {"departure_date": "2027-01-01"}, "pending": ["flight", "hotel"]}
        self.assertEqual(local_dates("in 10 days", state, state["pending"]), [])

    def test_saved_and_explicit_dates(self):
        turn = self.resolve("move it a week earlier", [("departure_date", "departure_date", -1, "weeks")],
                            trip={"departure_date": "2027-01-09"})
        self.assertEqual(turn.changes.departure_date, "2027-01-02")
        turn = self.resolve("check in Jan 1, check out 3 days later", [("check_out_date", "check_in_date", 3, "days")],
                            sections=("hotel",), check_in_date="2027-01-01")
        self.assertEqual(turn.changes.check_out_date, "2027-01-04")

    def test_no_guess_on_missing_conflicting_or_circular_dates(self):
        for rules in [
            [("return_date", "departure_date", 2, "days")],
            [("departure_date", "today", 2, "days"), ("departure_date", "today", 4, "days")],
            [("departure_date", "return_date", -1, "days"), ("return_date", "departure_date", 1, "days")],
            [("departure_date", "today", 10**9, "months")],
        ]:
            turn = self.resolve("uncertain request", rules)
            self.assertTrue(turn.date_question)
            self.assertIsNone(turn.changes.departure_date)
            self.assertIsNone(turn.changes.return_date)
