import unittest
from datetime import datetime

from travel.costs import cab_cost, train_choice, with_estimates
from travel.models import ClassFare, Place, Service, TravelForm

PLACE = Place(label="Mango Lane", lat=20, lon=80, country="in")


def form(**changes):
    return TravelForm(**{"start": PLACE, "end": PLACE, "date": "2030-03-10", **changes})


def seat(code="SL", fare=100, status="AVAILABLE", text="AVAILABLE-0050"):
    return ClassFare(code=code, fare=fare, status=status, text=text, updated=None)


def train(*classes):
    return Service(kind="train", number="1", name="Blue", start_code="AA", start_name="Alpha",
                   end_code="BB", end_name="Beta", departure=datetime(2030, 3, 10, 9),
                   arrival=datetime(2030, 3, 10, 12), price=None, classes=list(classes),
                   source="test", quoted_at=None)


class CabTests(unittest.TestCase):
    def test_group_size_picks_cars(self):
        self.assertEqual(cab_cost(100, 4), (1200, 1800))
        self.assertEqual(cab_cost(100, 5), (1500, 2200))
        self.assertEqual(cab_cost(100, 7), (2700, 4000))

    def test_minimum_per_car_and_rounding_up(self):
        self.assertEqual(cab_cost(2, 1), (150, 250))
        self.assertEqual(cab_cost(2, 8), (300, 500))
        self.assertEqual(cab_cost(20.1, 1), (242, 362))

    def test_long_cab_bills_at_least_250_km(self):
        self.assertEqual(cab_cost(150, 1), (1800, 2700))
        self.assertEqual(cab_cost(151, 1), (1812, 4500))
        self.assertEqual(cab_cost(300, 1), (3600, 5400))


class TrainTests(unittest.TestCase):
    def pick(self, *classes, **changes):
        return train_choice(train(*classes), form(**changes))

    def test_under_five_travels_free(self):
        self.assertEqual(self.pick(seat(), child_ages=[4])[1:], (100, 100, "yes"))
        self.assertEqual(self.pick(seat(), child_ages=[5])[1:], (200, 200, "yes"))

    def test_cheapest_with_a_seat_beats_a_cheaper_waiting_list(self):
        choice = self.pick(seat("SL", 100, "WAITLIST", "WL 3"), seat("3A", 300), seat("2A", 500))
        self.assertEqual((choice[0].code, choice[3]), ("3A", "yes"))

    def test_unknown_fare_stays_none_and_known_fare_is_preferred(self):
        self.assertEqual(self.pick(seat(fare=None))[1:], (None, None, "yes"))
        self.assertEqual(self.pick(seat("SL", None), seat("3A", 300))[0].code, "3A")
        self.assertEqual(self.pick(seat("SL", None), seat("3A", 300, "WAITLIST"))[0].code, "SL")

    def test_statuses(self):
        self.assertIsNone(self.pick(seat(), seat("3A", status="TRAIN_CANCELLED")))
        self.assertIsNone(self.pick(seat(status="NOT_AVAILABLE")))
        self.assertEqual(self.pick(seat(status="RAC", text="RAC 4"))[3], "yes")
        self.assertEqual(self.pick(seat(status="WAITLIST", text="WL 1"))[3], "waiting")
        self.assertEqual(self.pick(seat(status="SOMETHING_NEW", text="?"))[3], "unknown")
        two = seat(text="AVAILABLE-0002")
        self.assertEqual(self.pick(two, adults=3)[3], "few")
        self.assertEqual(self.pick(two, adults=2)[3], "yes")

    def test_regret_cannot_be_booked(self):
        regret = seat("3A", 300, "REGRET", "REGRET")
        self.assertIsNone(self.pick(regret, seat("2A", 500, "REGRET", "REGRET")))
        self.assertIsNone(self.pick(regret, seat(), train_class="3A"))
        choice = self.pick(seat("2S", 50, "REGRET", "REGRET"), seat("SL"))
        self.assertEqual((choice[0].code, choice[3]), ("SL", "yes"))

    def test_estimates_fill_only_missing_fares_of_listed_classes(self):
        service = train(seat("SL", None, "", ""), seat("3A", 300), seat("2A", None, "", ""))
        filled = with_estimates(service, {"SL": 150, "3A": 999, "1A": 2000})
        self.assertEqual([(c.code, c.fare, c.estimated) for c in filled.classes],
                         [("SL", 150, True), ("3A", 300, False), ("2A", None, False)])
        self.assertIsNone(service.classes[0].fare)
        option, low, high, seats = train_choice(filled, form())
        self.assertEqual((option.code, high, seats), ("3A", 300, "yes"))

    def test_chosen_class_only(self):
        self.assertEqual(self.pick(seat("SL"), seat("3A", 300), train_class="3A")[1], 300)
        self.assertIsNone(self.pick(seat("SL"), train_class="3A"))
        self.assertIsNone(self.pick(seat("3A", status="NOT_AVAILABLE"), seat(), train_class="3A"))


if __name__ == "__main__":
    unittest.main()
