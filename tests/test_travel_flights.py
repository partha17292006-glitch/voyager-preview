import os
import unittest
from datetime import date, datetime
from unittest.mock import patch

from providers import provider
from providers.provider import ProviderError, searches_left
from test_travel_places import Answer
from travel.flights import flights
from trip_agent.search import Cache

DAY = date(2027, 1, 10)


def group(departure="2027-01-10 06:00", arrival="2027-01-10 08:00", duration=120, **changes):
    segment = {"departure_airport": {"id": "DEL", "time": departure},
               "arrival_airport": {"id": "BOM", "time": arrival}, "airline": "Demo Air",
               "flight_number": "DA 1", "travel_class": "Economy"}
    return {"flights": [segment], "price": 9000, "total_duration": duration, **changes}


class FlightTests(unittest.TestCase):
    def setUp(self):
        provider._flight_cache.clear()
        for item in (patch.dict(os.environ, {"SERP_API_KEY": "secret-key"}), patch("time.sleep")):
            item.start()
            self.addCleanup(item.stop)
        mock = patch("requests.request", return_value=Answer({"best_flights": [group()]}))
        self.request = mock.start()
        self.addCleanup(mock.stop)
        self.cache = Cache()

    def search(self):
        return flights("DEL", "BOM", DAY, 2, [7], self.cache)

    def test_service_then_cached(self):
        [flight], used = self.search()
        self.assertEqual((flight.number, flight.name, flight.start_code, flight.end_code, flight.price, used),
                         ("DA 1", "Demo Air", "DEL", "BOM", 9000, 1))
        self.assertEqual((flight.departure, flight.arrival), (datetime(2027, 1, 10, 6), datetime(2027, 1, 10, 8)))
        self.assertIsNone(flight.quoted_at.tzinfo)
        params = self.request.call_args.kwargs["params"]
        self.assertEqual((params["type"], params["adults"], params["children"], params["currency"],
                          params["travel_class"]), (2, 2, 1, "INR", 1))
        self.assertEqual(self.search()[1], 0)
        self.assertEqual(self.request.call_count, 1)
        self.assertIsNone(searches_left.get())

    def test_midnight_and_missing_duration(self):
        self.request.return_value = Answer({"best_flights": [
            group("2027-01-10 23:00", "2027-01-11 00:00", 60),
            group("2027-01-10 09:00", "2027-01-10 08:00", None),
            group("2027-01-10 10:00", "2027-01-10 09:00", 90),
            group("2027-01-10 11:00", "2027-01-10 12:00", None, price=None)]})
        found, _ = self.search()
        self.assertEqual([f.arrival for f in found],
                         [datetime(2027, 1, 11), datetime(2027, 1, 10, 11, 30), datetime(2027, 1, 10, 12)])
        self.assertIsNone(found[-1].price)

    def test_no_results_is_empty(self):
        self.request.return_value = Answer({"error": "Google Flights hasn't returned any results."})
        self.assertEqual(self.search(), ([], 1))

    def test_failures_raise_with_status_after_one_request(self):
        for status in (401, 429, 503):
            self.request.reset_mock()
            self.request.return_value = Answer({}, status)
            with self.subTest(status), self.assertRaises(ProviderError) as caught:
                self.search()
            self.assertEqual((caught.exception.status, caught.exception.requests, self.request.call_count),
                             (status, 1, 1))
            self.assertNotIn("secret-key", str(caught.exception))
        self.assertEqual(self.cache.rows, {})
        self.assertIsNone(searches_left.get())


if __name__ == "__main__":
    unittest.main()
