import copy
import json
import os
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

from core.capacity import Customer, current
from memory.storage import migrate, storage, transaction
from providers import railcore
from providers.provider import ProviderError
from test_travel_places import Answer
from travel import cache as travel_cache
from travel.cache import TravelCache
from travel.limits import STATION_CACHE_SECONDS, TRAIN_CACHE_SECONDS
from travel.models import Service

DATA = Path(__file__).with_name("data")


def fixture(name):
    return json.loads(DATA.joinpath(f"railcore_{name}.json").read_text(encoding="utf-8"))["body"]


class TrainTests(unittest.TestCase):
    def setUp(self):
        for item in (patch.dict(os.environ, {"RAILCORE_API_KEY": "secret-key"}), patch("time.sleep")):
            item.start()
            self.addCleanup(item.stop)
        mock = patch("requests.request", return_value=Answer(fixture("busy")))
        self.request = mock.start()
        self.addCleanup(mock.stop)

    def trains(self):
        return railcore.trains("NDLS", "JP", date(2027, 1, 8))

    def rows(self, *changes):
        body = fixture("busy")
        row = body["data"]["trains"][0]
        body["data"]["trains"] = [{**copy.deepcopy(row), **change} for change in changes]
        self.request.return_value = Answer(body)

    def test_fixture(self):
        found = self.trains()
        self.assertEqual(len(found), 20)
        first = found[0]
        self.assertEqual((first.start_code, first.end_code, first.departure, first.arrival),
                         ("DEC", "JP", datetime(2027, 1, 8, 0, 7), datetime(2027, 1, 8, 8, 30)))
        self.assertEqual(first.quoted_at, datetime(2026, 12, 25, 0, 20, 35, 1000))
        self.assertEqual((first.classes[0].code, first.classes[0].fare, first.source, first.link),
                         ("1A", 1600, "RailCore", railcore.LINK))
        kwargs = self.request.call_args.kwargs
        self.assertEqual(kwargs["headers"], {"X-RailCore-Key": "secret-key"})
        self.assertEqual(kwargs["params"], {"from": "NDLS", "to": "JP", "date": "2027-01-08", "quota": "GN",
                                            "match": "city", "trains": "all"})
        self.request.return_value = Answer(fixture("overnight"))
        self.assertEqual(len(self.trains()), 7)

    def test_midnight_arrivals_and_contradicting_times(self):
        self.rows({"departure_time": "22:00", "duration_minutes": 120, "arrival_time": "00:00"},
                  {"departure_time": "22:00", "duration_minutes": 121, "arrival_time": "00:00"},
                  {"departure_time": "07:00", "duration_minutes": 2880, "arrival_time": "07:00"})
        self.assertEqual([t.arrival for t in self.trains()], [datetime(2027, 1, 9), datetime(2027, 1, 10, 7)])

    def test_bad_trains_are_skipped_and_all_bad_fails(self):
        self.rows({}, {"duration_minutes": None}, {"departure_time": "25:00"}, {"train_number": None},
                  {"availability_summary": "none"})
        self.assertEqual(len(self.trains()), 1)
        self.rows({"duration_minutes": "x"}, {"from_station_code": ""})
        with self.assertRaises(ProviderError):
            self.trains()
        for body in ({"success": True, "data": {}}, {"success": False, "error": {"code": "X", "message": "m"}}):
            self.request.return_value = Answer(body)
            with self.assertRaises(ProviderError):
                self.trains()

    def test_unknown_fare_stays_none_and_hostile_name_is_text(self):
        self.rows({"extended_train_name": "<script>x</script>",
                   "availability_summary": [{"class_code": "SL", "fare": 0}, "junk"]})
        [train] = self.trains()
        self.assertEqual((train.name, train.classes[0].fare, train.classes[0].status, train.quoted_at),
                         ("<script>x</script>", None, "", None))

    def test_classes_without_seat_data(self):
        self.rows({"train_number": "18047", "classes": ["SL", "3A", "2A"], "availability_summary": []})
        [train] = self.trains()
        self.assertEqual([(c.code, c.fare, c.status, c.text, c.updated, c.estimated) for c in train.classes],
                         [(code, None, "", "", None, False) for code in ("SL", "3A", "2A")])
        self.assertIsNone(train.quoted_at)

    def test_general_seating_is_not_a_class_to_book(self):
        self.rows({"train_number": "22644", "classes": ["3A", "GS"], "availability_summary": []},
                  {"train_number": "68407", "classes": ["GS"], "availability_summary": []})
        found = self.trains()
        self.assertEqual([[option.code for option in train.classes] for train in found], [["3A"]])
        self.assertEqual(found.unreserved, ["68407"])

    def test_a_train_with_no_class_is_dropped_and_named(self):
        self.rows({}, {"train_number": "1", "classes": [], "availability_summary": []},
                  {"train_number": "2", "classes": None, "availability_summary": []})
        found = self.trains()
        self.assertEqual((len(found), found.unreserved), (1, ["1", "2"]))
        self.rows({"train_number": "1", "classes": [], "availability_summary": []})
        found = self.trains()
        self.assertEqual((found, found.unreserved), ([], ["1"]))

    def test_404_is_empty(self):
        self.request.return_value = Answer({"success": False, "error": {"code": "NO_TRAINS_FOUND"}}, 404)
        self.assertEqual(self.trains(), [])

    def fares(self, *rows):
        if rows:
            self.request.return_value = Answer({"success": True, "data": {"fares": list(rows)}})
        return railcore.fares("18047", "BLS", "VSG")

    def test_fares(self):
        def row(code, fare, currency="INR"):
            return {"class_code": code, "fare": fare, "currency": currency}
        self.assertEqual(self.fares(row("SL", 725.0), row("3A", 1910), row("2A", 0), row("", 5),
                                    row("1A", 90, "USD")), {"SL": 725, "3A": 1910})
        self.assertTrue(self.request.call_args.args[1].endswith("/v1/fares/estimate"))
        self.assertEqual(self.request.call_args.kwargs["params"],
                         {"train_number": "18047", "from": "BLS", "to": "VSG", "quota": "GN"})

    def test_no_fares_and_bad_fares(self):
        for body in ({"success": True, "data": {}}, {"success": True, "data": {"fares": ["junk"]}}):
            self.request.return_value = Answer(body)
            with self.subTest(body=body), self.assertRaises(ProviderError):
                self.fares()
        self.request.return_value = Answer({"success": False, "error": {"code": "NOT_FOUND"}}, 404)
        self.assertEqual(self.fares(), {})
        self.request.return_value = Answer({"success": False, "error": {}}, 401)
        with self.assertRaises(ProviderError):
            self.fares()

    def test_quota_and_key_failures_keep_status_and_hide_the_key(self):
        for status, attempts in ((429, 2), (402, 1), (401, 1), (403, 1), (503, 2)):
            self.request.reset_mock()
            self.request.return_value = Answer({"success": False, "error": {"message": "secret-key"}}, status)
            with self.subTest(status), self.assertRaises(ProviderError) as caught:
                self.trains()
            self.assertEqual((caught.exception.status, self.request.call_count), (status, attempts))
            self.assertNotIn("secret-key", str(caught.exception))

    def test_retried_request(self):
        self.request.side_effect = [Answer({}, 503), Answer(fixture("busy"))]
        self.assertEqual(len(self.trains()), 20)
        self.assertEqual(self.request.call_count, 2)

    def test_missing_key(self):
        with patch.dict(os.environ, {"RAILCORE_API_KEY": ""}), self.assertRaises(ProviderError):
            self.trains()
        self.request.assert_not_called()

    def test_station_by_code_or_old_code(self):
        def result(code, aliases=()):
            return {"station_code": code, "display_name": "Prayagraj", "aliases": list(aliases),
                    "latitude": 25.4, "longitude": 81.8}
        self.request.return_value = Answer({"success": True, "data": {"results": [
            result("XXX"), result("PRYJ", ["ALD"])]}})
        hub = railcore.station("ald")
        self.assertEqual((hub.kind, hub.code, hub.name, hub.lat), ("station", "PRYJ", "Prayagraj", 25.4))
        self.assertEqual(self.request.call_args.kwargs["params"], {"q": "ALD", "limit": 3})
        self.assertIsNone(railcore.station("ZZZ"))


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.now = 1_800_000_000
        mock = patch.object(travel_cache.time, "time", lambda: self.now)
        mock.start()
        self.addCleanup(mock.stop)
        self.cache = TravelCache()
        self.params = {"from": "AAA", "to": "BBB", "date": date(2027, 1, 8)}

    def check(self):
        train = Service(kind="train", number="1", name="N", start_code="AAA", start_name="A", end_code="BBB",
                        end_name="B", departure=datetime(2027, 1, 8, 23), arrival=datetime(2027, 1, 9),
                        price=None, source="RailCore", quoted_at=None)
        self.assertIsNone(self.cache.get("trains", self.params, TRAIN_CACHE_SECONDS))
        self.cache.put("trains", self.params, [train])
        self.cache.put("trains", {}, [])
        self.now += TRAIN_CACHE_SECONDS - 1
        [stored] = self.cache.get("trains", self.params, TRAIN_CACHE_SECONDS)
        self.assertEqual(Service.model_validate(stored), train)
        self.assertEqual(self.cache.get("trains", {}, TRAIN_CACHE_SECONDS), [])
        self.assertIsNone(self.cache.get("station", self.params, STATION_CACHE_SECONDS))
        self.now += 1
        self.assertIsNone(self.cache.get("trains", self.params, TRAIN_CACHE_SECONDS))
        self.assertIsNone(self.cache.get("trains", self.params, STATION_CACHE_SECONDS))  # deleted
        for number in range(205):
            self.now += 1
            self.cache.put("station", number, {})
        self.assertIsNone(self.cache.get("station", 0, STATION_CACHE_SECONDS))
        self.assertEqual(self.cache.get("station", 204, STATION_CACHE_SECONDS), {})

    def test_memory(self):
        self.check()
        self.assertEqual(len(self.cache.rows), 200)

    def test_database(self):
        with tempfile.TemporaryDirectory() as folder, storage(str(Path(folder) / "db.sqlite")) as db:
            migrate(db)
            token = current.set(Customer(db, "a", "s"))
            try:
                self.check()
                with transaction(db, write=False) as q:
                    self.assertEqual(q.execute("SELECT COUNT(*) FROM voyager_travel_cache").fetchone()[0], 200)
                self.assertEqual(self.cache.rows, {})
            finally:
                current.reset(token)


if __name__ == "__main__":
    unittest.main()
