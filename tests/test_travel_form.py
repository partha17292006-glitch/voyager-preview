"""Travel options form rules, offline."""
import unittest
from datetime import date, datetime, timedelta

from pydantic import ValidationError

from travel.form import form_errors
from travel.models import TravelForm

TODAY = date(2027, 1, 1)


def place(label="Jaipur", lat=26.91, lon=75.79, country="in"):
    return dict(label=label, lat=lat, lon=lon, country=country)


def form(**changes):
    return TravelForm(**dict(start=place("Delhi", 28.61, 77.21), end=place(), date=date(2027, 1, 10)) | changes)


class TravelFormRules(unittest.TestCase):
    def only_error(self, field, **changes):
        errors = form_errors(form(**changes), TODAY)
        self.assertEqual([field], list(errors), errors)

    def test_valid_form(self):
        self.assertEqual({}, form_errors(form(), TODAY))

    def test_nine_people_and_today(self):
        found = form(adults=7, child_ages=[2, 17], date=TODAY, arrive_by=datetime(2027, 1, 1, 23, 0))
        self.assertEqual(9, found.people)
        self.assertEqual({}, form_errors(found, TODAY))

    def test_ten_people(self):
        self.only_error("child_ages", adults=8, child_ages=[5, 6])

    def test_dates(self):
        self.only_error("date", date=TODAY - timedelta(days=1))
        self.only_error("date", date=TODAY + timedelta(days=331))
        self.assertEqual({}, form_errors(form(date=TODAY + timedelta(days=330)), TODAY))
        self.only_error("arrive_by", arrive_by=datetime(2027, 1, 9, 23, 59))

    def test_places_under_one_km_apart(self):
        self.only_error("end", end=place("Next door", 28.615, 77.21))

    def test_refused_by_the_shapes(self):
        for changes in (dict(child_ages=[1]), dict(end=place("London", 51.5, -0.12)),
                        dict(end=place(country="np")), dict(budget=100)):
            with self.subTest(changes), self.assertRaises(ValidationError):
                form(**changes)


if __name__ == "__main__":
    unittest.main()
