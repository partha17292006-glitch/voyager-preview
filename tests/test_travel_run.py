"""The whole search on an invented map: which rides are asked, in what order, within which limits."""
import json
import logging
import os
import threading
import unittest
from contextlib import ExitStack
from datetime import date, datetime, timedelta
from unittest.mock import patch

import requests

from agents.routes import Drive
from evaluation import travel_fixtures as fixtures
from providers import geoapify, railcore
from providers.provider import ProviderError
from travel import flights, limits, network
from travel.cache import TravelCache
from travel.models import ClassFare, Hub, Place, Service, TravelForm
from travel.run import Sources, find_routes
from trip_agent.search import Cache

NOW = datetime(2026, 12, 25, 9, 0)
DAY = date(2027, 1, 8)
REAL_TRAINS, REAL_MATRIX = railcore.trains, geoapify.matrix  # taken before anything is simulated

# A start town, a city about 200 km on, and a far coast. The city and the coast have an airport.
STATIONS = {"SSS": [20.0, 86.01, "Startpur"], "BBB": [20.0, 84.0, "Midcity"], "VVV": [20.0, 74.0, "Coastpur"]}
AIRPORTS = {"XBB": [20.05, 84.05, "Midcity Airport"], "XGG": [20.05, 74.05, "Coast Airport"]}
NEAR_AIRPORT = {"XSS": [20.05, 86.05, "Startpur Airport"]}
TIMETABLE = ["SSS VVV", "SSS BBB", "BBB VVV"]
ROUTES = [("XBB", "XGG"), ("XSS", "XGG")]

SEATS = {"SL": (500, "AVAILABLE", "AVAILABLE-0040")}
UNKNOWN = {"SL": (None, "", "")}
DIRECT, FEEDER, ONWARD = ("SSS", "VVV"), ("SSS", "BBB"), ("BBB", "VVV")
FLIGHT, NEAR_FLIGHT = ("XBB", "XGG"), ("XSS", "XGG")


def train(number, pair, leaves="06:00", hours=4, classes=SEATS):
    return number, *pair, leaves, hours, classes


def flight(number, leaves="18:00", hours=2, price=4000, day=None):
    """day: only on this date."""
    return number, leaves, hours, price, day


def usual():
    return {DIRECT: [train("10001", DIRECT, "08:00", 34, UNKNOWN)], FEEDER: [train("10002", FEEDER)],
            FLIGHT: [flight("PA 1")], NEAR_FLIGHT: [flight("PA 9", price=9000)]}


class World(unittest.TestCase):
    """Real Sources and the real search; only the providers, the maps and the roads are invented."""
    airports = AIRPORTS

    def setUp(self):
        self.answers, self.asked, self.fare_asks, self.fare_table = usual(), [], [], {}
        self.days = []
        self.build(self.airports)

    def build(self, airports, stations=STATIONS, timetable=TIMETABLE):
        net = network.Network(stations, [(t.split(), 0) for t in timetable], airports, ROUTES)
        stack = ExitStack()
        self.addCleanup(stack.close)
        stops = [tuple(t.split()) for t in timetable]
        for target, value in (
                ("travel.network.network", lambda: net), ("travel.hubs.load", lambda: (stations, stops, {})),
                ("travel.hubs.AIRPORTS", airports), ("travel.flights.AIRPORTS", airports),
                ("travel.roads.matrix", fixtures.matrix), ("providers.railcore.trains", self.trains),
                ("providers.railcore.station", lambda code: None), ("providers.railcore.fares", self.fares),
                ("travel.flights.flights", self.flights)):
            stack.enter_context(patch(target, value))
        stack.enter_context(patch("requests.sessions.Session.request", side_effect=AssertionError("network access")))

    def answer(self, key, day):
        self.asked.append(key)
        self.days.append((key, day))
        answer = self.answers.get(key, [])
        if isinstance(answer, Exception):
            raise answer
        return answer

    def trains(self, a, b, day):
        found = []
        for number, start, end, leaves, hours, classes in self.answer((a, b), day):
            departure = datetime.combine(day, datetime.strptime(leaves, "%H:%M").time())
            found.append(Service(
                kind="train", number=number, name=f"Invented {number}", start_code=start, start_name=start,
                end_code=end, end_name=end, departure=departure, arrival=departure + timedelta(hours=hours),
                price=None, source="Invented", quoted_at=None,
                classes=[ClassFare(code=code, fare=fare, status=status, text=text, updated=None)
                         for code, (fare, status, text) in classes.items()]))
        return railcore.Trains(found)

    def flights(self, a, b, day, adults, child_ages, cache):
        key = json.dumps([a, b, str(day)])
        if cache.rows.get(key):
            return cache.rows[key], 0
        found = []
        for number, leaves, hours, price, only in self.answer((a, b), day):
            if only in (None, day):
                departure = datetime.combine(day, datetime.strptime(leaves, "%H:%M").time())
                found.append(Service(
                    kind="flight", number=number, name=f"Invented {number}", start_code=a, start_name=a, end_code=b,
                    end_name=b, departure=departure, arrival=departure + timedelta(hours=hours), price=price,
                    source="Invented", quoted_at=None))
        cache.rows[key] = found
        return found, 1

    def fares(self, number, a, b):
        self.fare_asks.append(number)
        answer = self.fare_table.get(number, {})
        if isinstance(answer, Exception):
            raise answer
        return answer

    def run_search(self, end=(20.0, 73.99), sources=None, emit=None, **changes):
        place = Place(label="Home", lat=20.0, lon=86.0, country="in")
        goal = Place(label="Goal", lat=end[0], lon=end[1], country="in")
        form = TravelForm(**{"start": place, "end": goal, "date": DAY, **changes})
        return find_routes(form, NOW, sources or Sources(), emit)


def kinds(found):
    return [route.kind for route in found.options + found.unpriced]


def said(found):
    return " ".join(found.notes + found.missing + found.left_out)


LIMIT_NOTE = "Some other routes could not be checked, because each search has a limit."


class TheSearch(World):
    def test_direct_train_and_train_then_flight(self):
        found = self.run_search()
        self.assertLessEqual({"train", "train+flight"}, set(kinds(found)), said(found))
        for kind in set(kinds(found)):
            self.assertLessEqual([r.kind for r in found.options].count(kind), limits.PER_KIND)
        self.assertEqual(len(self.asked), len(set(self.days)), "nothing is asked twice")
        self.assertIn("Routes with a change use separate tickets.", said(found))
        self.assertIn("We allow 90 minutes for a late train and 60 for a late flight.", said(found))
        self.assertEqual(found.requests["trains"] + found.requests["flights"], len(self.asked))
        self.assertEqual(found.requests["fares"], len(self.fare_asks))

    def test_order_of_questions(self):
        self.run_search()
        # The direct train and the city's flight first, then the way to that airport, then the sweep
        # without the train that has no confirmed seat.
        self.assertEqual(sorted(self.asked[:2]), sorted([DIRECT, FEEDER]), self.asked)
        self.assertEqual(self.asked[2:], [FLIGHT, ONWARD], self.asked)

    def test_a_missing_direct_train_is_said_once_and_not_asked_again(self):
        del self.answers[DIRECT]
        found = self.run_search()
        self.assertEqual(self.asked.count(DIRECT), 1, self.asked)
        self.assertIn("No direct train was found from Startpur to Coastpur on this date.", found.notes)
        self.assertEqual(set(kinds(found)), {"train+flight"})
        self.assertEqual(len(self.asked), 4, self.asked)

    def test_an_empty_flight_answer_is_said(self):
        self.answers[FLIGHT] = []
        found = self.run_search()
        self.assertIn("No flight was found from Midcity Airport to Coast Airport on 08 Jan 2027.", found.notes)
        self.assertEqual(self.asked.count(FLIGHT), 1)

    def test_a_second_sweep_looks_for_confirmed_seats(self):
        self.answers[DIRECT] = [train("10001", DIRECT, "08:00", 34)]
        self.run_search()
        confirmed = list(self.asked)
        self.asked.clear()
        self.answers[DIRECT] = usual()[DIRECT]
        self.answers[ONWARD] = [train("10003", ONWARD, "20:00", 20)]
        found = self.run_search()
        self.assertNotIn(ONWARD, confirmed)
        self.assertIn(ONWARD, self.asked)
        self.assertIn("train+train", kinds(found), said(found))
        self.assertEqual((len(confirmed), len(self.asked)), (3, 4), (confirmed, self.asked))

    def test_a_late_feeder_asks_the_flight_of_the_next_day(self):
        self.answers[FEEDER] = [train("10002", FEEDER, "06:00", 14)]
        self.answers[FLIGHT] = [flight("PA 1", "06:00")]
        found = self.run_search()
        self.assertEqual([day for key, day in self.days if key == FLIGHT], [DAY + timedelta(days=1)])
        self.assertIn("train+flight", kinds(found))

    def test_a_last_ride_that_does_not_connect_is_asked_for_the_next_day_once(self):
        self.answers[FEEDER] = [train("10002", FEEDER, "10:00")]
        self.answers[FLIGHT] = [flight("PA 1", "01:00")]
        found = self.run_search()
        self.assertEqual([day for key, day in self.days if key == FLIGHT], [DAY, DAY + timedelta(days=1)])
        self.assertIn("train+flight", kinds(found), said(found))

    def test_a_last_ride_asked_for_too_late_a_day_is_asked_again(self):
        """Its day was guessed before the ride to it was known, and that guess was a day too long."""
        stations = {"SSS": STATIONS["SSS"], "CCC": [20.0, 80.0, "Halfway"], "VVV": STATIONS["VVV"]}
        self.build({}, stations, ["SSS CCC", "SSS CCC", "CCC VVV"])
        self.answers = {("SSS", "CCC"): [train("30001", ("SSS", "CCC"), "08:00", 3)],
                        ("CCC", "VVV"): [train("30002", ("CCC", "VVV"), "15:00", 9)]}
        found = self.run_search()
        self.assertEqual([day for key, day in self.days if key == ("CCC", "VVV")], [DAY + timedelta(days=1), DAY])
        self.assertIn("train+train", kinds(found), said(found))

    def test_two_questions_at_the_same_time(self):
        both, plain = threading.Barrier(2, timeout=5), self.trains

        def together(a, b, day):
            if len(self.asked) < 2 and (a, b) in (DIRECT, FEEDER):
                both.wait()
            return plain(a, b, day)
        with patch("providers.railcore.trains", together):
            found = self.run_search()
        self.assertEqual(found.missing, [])

    def test_a_flight_that_cannot_save_an_hour_is_not_asked(self):
        def quick(origins, targets):
            from agents.routes import Drive
            return [[Drive(100, 120, False) for _ in targets] for _ in origins]
        with patch("travel.roads.matrix", quick):
            found = self.run_search()
        self.assertEqual(found.requests["flights"], 0)
        self.assertIn("Flights were not searched: flying could not save at least 1 hour over driving.", found.notes)

    def test_no_path_at_all(self):
        found = self.run_search(end=(10.0, 78.0))  # no station or airport within reach
        self.assertEqual((found.status, self.asked), ("nothing", []))
        self.assertIn("Trains were not searched: no likely route by train was found between these places.", found.notes)
        self.assertIn("Flights were not searched", said(found))
        self.assertIn("To find a route", found.notes[-1])
        self.assertNotIn(LIMIT_NOTE, found.notes)


class Limits(World):
    def test_train_requests(self):
        for most, asked in ((0, 0), (1, 1), (2, 2)):
            with self.subTest(most=most), patch.object(limits, "RAIL_REQUESTS", most):
                self.asked.clear()
                found = self.run_search()
                self.assertEqual((found.requests["trains"], found.requests["fares"]), (asked, 0))
                self.assertIn(LIMIT_NOTE, found.notes)

    def test_flight_requests(self):
        for most in (0, 1):
            with self.subTest(most=most), patch.object(limits, "FLIGHT_REQUESTS", most):
                found = self.run_search()
                self.assertEqual(found.requests["flights"], most)

    def test_flights_never_over_the_cap(self):
        self.build(AIRPORTS | NEAR_AIRPORT)
        self.answers[FLIGHT], self.answers[NEAR_FLIGHT] = [], []
        with patch.object(limits, "FLIGHT_REQUESTS", 1):
            found = self.run_search()
        self.assertEqual((found.requests["flights"], sum(a.startswith("X") for a, _ in self.asked)), (1, 1))

    def test_fare_requests(self):
        self.answers[DIRECT] = [train(f"1000{i}", DIRECT, f"0{i}:00", 30 + i, UNKNOWN) for i in (1, 2, 3)]
        self.fare_table = {f"1000{i}": {"SL": 700} for i in (1, 2, 3)}
        found = self.run_search()
        self.assertEqual((self.fare_asks, found.requests["fares"]), (["10001", "10002"], 2))
        estimated = [r for r in found.options if r.kind == "train" and r.high is not None]
        self.assertTrue(any("₹700 per person (estimate)" in leg.details[1]
                            for r in estimated for leg in r.legs if leg.mode == "train"), said(found))

    def test_trains_stations_and_fares_share_one_cap(self):
        self.answers[DIRECT] = [train("10001", ("SSS", "NEW"), "08:00", 34, UNKNOWN)]
        with patch("providers.railcore.station", lambda code: Hub("station", code, code, 20.0, 74.0)), \
                patch.object(limits, "RAIL_REQUESTS", 3):
            found = self.run_search()
        self.assertEqual(sum(found.requests[k] for k in ("trains", "stations", "fares")), 3, found.requests)

    def test_station_lookups(self):
        self.answers[DIRECT] = [train(f"2000{i}", ("SSS", f"NEW{i}"), "08:00", 34) for i in range(3)]
        looked = []

        def station(code):
            looked.append(code)
            return Hub("station", code, code, 20.0, 74.0)
        with patch("providers.railcore.station", station):
            found = self.run_search()
        self.assertEqual((looked, found.requests["stations"]), (["NEW0", "NEW1"], 2))
        self.assertIn("1 train left out: station could not be located.", found.left_out)

    def test_no_new_question_after_the_time(self):
        with patch.object(limits, "EXTRA_STOP_SECONDS", 0):
            found = self.run_search()
        self.assertEqual((self.asked, self.fare_asks), ([], []))
        self.assertIn(LIMIT_NOTE, found.notes)

    def test_a_cached_answer_is_free(self):
        cache, flight_cache = TravelCache(), Cache()
        first = self.run_search(sources=Sources(cache, flight_cache))
        asked = len(self.asked)
        second = self.run_search(sources=Sources(cache, flight_cache))
        self.assertEqual(len(self.asked), asked, self.asked)
        self.assertEqual([second.requests[k] for k in ("trains", "stations", "flights", "fares")], [0, 0, 0, 0])
        self.assertEqual([r.model_dump() for r in second.options], [r.model_dump() for r in first.options])


class Fares(World):
    def test_unknown_without_a_maximum_price_is_listed_apart(self):
        found = self.run_search()
        self.assertIn("train", [r.kind for r in found.unpriced], said(found))
        self.assertTrue(all(r.high is not None for r in found.options))

    def test_unknown_with_a_maximum_price_is_left_out(self):
        found = self.run_search(max_price=90000)
        self.assertEqual(found.unpriced, [])
        self.assertIn("1 train left out: price not known, so it could not be checked against your maximum.",
                      found.left_out)
        self.assertEqual(self.fare_asks, ["10001"])

    def test_an_estimate_lets_it_pass_the_maximum_price(self):
        self.fare_table = {"10001": {"SL": 600}}
        found = self.run_search(max_price=90000)
        self.assertIn("train", [r.kind for r in found.options], said(found))

    def test_a_failed_fare_lookup_is_said(self):
        self.fare_table = {"10001": ProviderError("RailCore", retryable=True, status=503)}
        found = self.run_search()
        self.assertIn("Some train fares could not be checked because the train service did not answer.", found.missing)
        self.assertIn("train+flight", kinds(found))


class Failures(World):
    airports = AIRPORTS | NEAR_AIRPORT

    def test_trains_failing_leaves_flights_and_cabs(self):
        for error, words in ((ProviderError("RailCore", retryable=True, status=429), "free limit"),
                             (ProviderError("RailCore", retryable=False, status=401), "not set up"),
                             (RuntimeError("bug"), "did not answer")):
            with self.subTest(words=words):
                self.asked.clear()
                self.answers = usual() | {DIRECT: error, FEEDER: error}
                found = self.run_search()
                self.assertEqual(set(kinds(found)), {"flight"}, said(found))
                [sentence] = found.missing
                self.assertEqual(sentence[:36], "Trains could not be checked because ")
                self.assertIn(words, sentence)
                self.assertTrue(sentence.endswith("so only flights are shown."), sentence)
                self.assertLessEqual(found.requests["trains"], 2, "no round after the failure")

    def test_without_trains_a_far_airport_is_judged_by_the_real_road(self):
        """Balasore to Delhi, with the free train requests used up: 7 rough hours to the airport, 4 real ones."""
        self.build({"XCC": [20.0, 84.15, "Far Airport"], "XGG": AIRPORTS["XGG"]})
        self.answers = {FEEDER: ProviderError("RailCore", retryable=False, status=429),
                        DIRECT: ProviderError("RailCore", retryable=False, status=429), ("XCC", "XGG"): [flight("PA 5")]}
        found = self.run_search()
        self.assertEqual(kinds(found), ["flight"], said(found))
        self.assertIn("so only flights are shown", said(found))
        self.asked.clear()

        def slow(sources, targets):  # a mountain road to the airport: over 6 hours
            return [[Drive(250, 400, False) if b.lon > 80 else Drive(1600, 2400, False) for b in targets] for _ in sources]
        with patch("travel.roads.matrix", slow):
            found = self.run_search()
        self.assertNotIn(("XCC", "XGG"), self.asked)
        self.assertIn("Flights were not searched: no likely route by flight", said(found))

    def test_flights_failing_leaves_trains_and_cabs(self):
        self.answers[FLIGHT] = self.answers[NEAR_FLIGHT] = ProviderError("SerpApi", retryable=True, status=500)
        found = self.run_search()
        self.assertEqual(set(kinds(found)), {"train"}, said(found))
        self.assertIn("Flights could not be checked because the flight service did not answer", found.missing[0])
        self.assertTrue(any(leg.mode == "cab" for r in found.unpriced for leg in r.legs))

    def test_road_service_down(self):
        with patch("travel.roads.matrix", side_effect=ProviderError("Geoapify", retryable=True)):
            found = self.run_search()
        self.assertTrue(found.options)
        self.assertTrue(all("Rough road estimate" in route.labels for route in found.options))
        self.assertIn("rough estimates", found.missing[0])

    def test_everything_failing_still_answers(self):
        with patch("providers.railcore.trains", side_effect=RuntimeError), \
                patch.object(flights, "flights", side_effect=RuntimeError), \
                patch("travel.roads.drives", side_effect=RuntimeError):
            found = self.run_search()
        self.assertEqual((found.status, found.options), ("nothing", []))
        self.assertEqual(len(found.missing), 3, found.missing)
        self.assertIn("try again later", " ".join(found.notes))


class RarestFirst(World):
    """The direct train has no fare. A town on the way has many old trains from the start and one to the coast."""
    stations = STATIONS | {"CCC": [20.0, 80.0, "Halfway"]}
    timetable = ["SSS VVV"] + ["SSS BBB"] * 3 + ["SSS CCC"] * 5 + ["CCC VVV"]
    TO_TOWN, ON = ("SSS", "CCC"), ("CCC", "VVV")

    def setUp(self):
        super().setUp()
        self.build(AIRPORTS, self.stations, self.timetable)
        self.answers[self.TO_TOWN] = [train("30001", self.TO_TOWN, "10:00", 12)]

    def only_trains(self, timetable=("SSS VVV", "SSS CCC", "SSS CCC", "CCC VVV")):
        self.build({}, self.stations, list(timetable))

    def test_the_order_of_questions(self):
        self.answers[self.ON] = [train("30002", self.ON, "09:00", 12)]
        found = self.run_search()
        # The one train on to the coast goes with the first questions, the way to it only once it exists
        self.assertEqual(sorted(self.asked[:3]), sorted([DIRECT, FEEDER, self.ON]), self.asked)
        self.assertEqual(self.asked[3:], [FLIGHT, self.TO_TOWN], self.asked)
        self.assertIn("train+train", kinds(found), said(found))

    def test_the_rare_train_is_asked_first_and_without_it_the_path_is_dead(self):
        self.only_trains()
        self.run_search()
        self.assertEqual(self.asked, [DIRECT, self.ON])

    def test_with_the_rare_train_the_other_ride_of_the_same_path_is_next(self):
        self.only_trains()
        self.answers[self.ON] = [train("30002", self.ON, "09:00", 12)]
        found = self.run_search()
        self.assertEqual(self.asked, [DIRECT, self.ON, self.TO_TOWN])
        self.assertIn("train+train", kinds(found), said(found))

    def test_a_later_ride_is_asked_for_the_day_the_guesses_reach_it(self):
        self.only_trains()
        self.run_search()
        self.assertEqual(dict(self.days)[self.ON], DAY + timedelta(days=1))  # ten hours and more on the way first
        self.days.clear()
        self.build({}, self.stations | {"CCC": [20.0, 85.0, "Nearby"]}, ["SSS VVV", "SSS CCC", "SSS CCC", "CCC VVV"])
        self.run_search()
        self.assertEqual(dict(self.days)[self.ON], DAY)

    def test_one_request_is_kept_for_the_fare(self):
        self.only_trains()
        self.answers[self.ON] = [train("30002", self.ON, "09:00", 12)]
        for most, trains in ((2, 1), (3, 2), (6, 3)):
            with self.subTest(most=most), patch.object(limits, "RAIL_REQUESTS", most):
                self.asked.clear()
                self.fare_asks.clear()
                found = self.run_search()
                self.assertEqual((found.requests["trains"], found.requests["fares"]), (trains, 1), self.asked)
                self.assertEqual(self.fare_asks, ["10001"])
                self.assertEqual(LIMIT_NOTE in found.notes, most < 4)

    def test_questions_stop_one_short_of_the_cap(self):
        self.answers[self.ON] = [train("30002", self.ON, "09:00", 12)]
        with patch.object(limits, "RAIL_REQUESTS", 4):
            found = self.run_search()
        self.assertEqual((found.requests["trains"], found.requests["fares"]), (3, 1), self.asked)

    def test_learning_from_answers_reaches_the_second_train(self):
        stations = self.stations | {f"C{i}": [20.0, 80.0 - i, f"Stop {i}"] for i in range(1, 5)}
        self.build({}, stations, ["SSS CCC C1 C2 C3 C4", "CCC C1 C2 C3 C4 VVV", "CCC C1 C2 C3 C4 VVV"])
        stops = ["CCC", "C1", "C2", "C3", "C4"]
        for i, stop in enumerate(stops):
            self.answers["SSS", stop] = [train("30001", ("SSS", stop), "10:00", 16 + 3 * i, UNKNOWN)]
        self.run_search()
        learning = list(self.asked)
        self.asked.clear()
        with patch("travel.search.Search.learned", return_value=[]):
            self.run_search()
        # Without learning every request goes to the same first train, and the one to change to is never asked
        self.assertEqual({a for a, _ in self.asked}, {"SSS"}, self.asked)
        self.assertIn("CCC", {a for a, _ in learning}, learning)
        self.assertLess(len(learning), len(self.asked))

    def test_a_train_inside_one_city_is_never_asked(self):
        self.build({}, self.stations | {"CCD": [20.0, 79.9, "Halfway Road"]},
                   ["SSS CCC", "CCC CCD", "CCD VVV"])
        self.run_search()
        self.assertNotIn(("CCC", "CCD"), self.asked)

    def test_no_fare_is_asked_or_kept_when_another_train_shows_it(self):
        self.answers[DIRECT].append(train("10003", DIRECT, "09:00", 34))
        found = self.run_search()
        self.assertEqual((self.fare_asks, found.requests["fares"]), ([], 0))

    def test_a_part_of_a_longer_route_is_not_called_too_far(self):
        self.only_trains()
        self.answers[self.ON] = [train("30002", self.ON, "09:00", 12)]
        del self.answers[self.TO_TOWN]
        found = self.run_search()
        self.assertIn("1 train left out: did not connect.", found.left_out)
        self.assertNotIn("cab to the station", said(found))


class Events(World):
    """What the progress card is built from: the kind of each step and what a live search found."""

    def steps(self, **changes):
        events = []
        place = Place(label="221 Hidden Lane", lat=20.0, lon=86.0, country="in")
        self.run_search(emit=events.append, start=place, **changes)
        return events, [event for event in events if not event["parent"]]

    def checks(self, events, status="done"):
        """{(kind, from, to): data of the step with this status}. Only the running step carries the names."""
        names = {e["node"]: (e["kind"], e["data"]["start"], e["data"]["end"])
                 for e in events if e["kind"] in ("train", "flight") and e["status"] == "running"}
        return {names[e["node"]]: e["data"] for e in events if e["node"] in names and e["status"] == status}

    def test_kinds_and_found(self):
        events, top = self.steps()
        self.assertEqual({e["kind"] for e in top}, {"road", "paths", "train", "flight", "compare"})
        self.assertEqual((top[0]["kind"], top[-1]["kind"]), ("road", "compare"))
        self.assertEqual([e["data"] for e in top if e["kind"] == "road"], [{}, {"rough": False}])
        running = self.checks(events, "running")
        self.assertEqual(running["train", "Startpur", "Coastpur"],
                         {"start": "Startpur", "end": "Coastpur", "day": DAY.isoformat()})
        done = self.checks(events)
        self.assertEqual(set(done), set(running))
        self.assertEqual(done["train", "Startpur", "Coastpur"]["found"], 1)
        self.assertEqual(done["flight", "Midcity Airport", "Coast Airport"]["found"], 1)
        self.assertNotIn("Hidden", json.dumps(events))

    def test_found_counts_unreserved_and_not_cancelled(self):
        gone = {"SL": (500, "TRAIN_CANCELLED", "")}
        self.answers[DIRECT] = [train("10001", DIRECT, "08:00", 34), train("10004", DIRECT, classes=gone)]
        plain = self.trains

        def trains(a, b, day):
            found = plain(a, b, day)
            found.unreserved = ["59001", "59002"] if (a, b) == DIRECT else []
            return found
        with patch("providers.railcore.trains", trains):
            events, _ = self.steps()
        self.assertEqual(self.checks(events)["train", "Startpur", "Coastpur"]["found"], 3)

    def test_nothing_found(self):
        self.answers[FLIGHT] = []
        events, _ = self.steps()
        self.assertEqual(self.checks(events)["flight", "Midcity Airport", "Coast Airport"]["found"], 0)

    def test_a_failed_search_keeps_its_reason(self):
        self.answers[FLIGHT] = ProviderError("SerpApi", retryable=True, status=429)
        events, top = self.steps()
        failed = self.checks(events, "failed")["flight", "Midcity Airport", "Coast Airport"]
        self.assertEqual(failed["reason"], "the free limit for flight searches is reached")
        self.assertNotIn("found", failed)
        self.assertEqual((top[-1]["kind"], top[-1]["status"]), ("compare", "done"))

    def test_no_request_left_is_skipped_not_failed(self):
        with patch.object(Sources, "_take", lambda self, name: False):
            events, top = self.steps()
        self.assertTrue(self.checks(events, "skipped"))
        self.assertFalse([e for e in top if e["status"] in ("failed", "done") and e["kind"] in ("train", "flight")])
        self.assertEqual(self.asked, [])

    def test_a_rough_road_is_marked(self):
        with patch("travel.roads.drives", side_effect=ProviderError("Geoapify", retryable=True)):
            _, top = self.steps()
        self.assertEqual([e["data"] for e in top if e["kind"] == "road" and e["status"] == "done"], [{"rough": True}])


class Privacy(World):
    airports = AIRPORTS | NEAR_AIRPORT

    def test_steps_and_no_address_in_steps_logs_or_errors(self):
        """With the real providers and a network that fails, so every provider step and warning happens."""
        events = []

        def broken(method, url, **kwargs):
            raise requests.ConnectionError(f"{url} 221 Hidden Lane {kwargs}")
        secret = TravelForm(start=Place(label="221 Hidden Lane", lat=20.0123456, lon=86.0123456, country="in"),
                            end=Place(label="9 Secret Road", lat=20.0, lon=74.0, country="in"), date=DAY)
        with patch.dict(os.environ, {"GEOAPIFY_API_KEY": "k-geo", "RAILCORE_API_KEY": "k-rail"}), \
                patch("travel.roads.matrix", REAL_MATRIX), patch("providers.railcore.trains", REAL_TRAINS), \
                patch("requests.request", broken), patch("time.sleep"), \
                self.assertLogs(level=logging.DEBUG) as logs:
            found = find_routes(secret, NOW, Sources(), events.append)
        titles = {event["title"] for event in events}
        self.assertLessEqual({"Measuring the road", "Looking for the best paths", "Joining and comparing routes",
                              "Checking trains from Startpur to Coastpur",
                              "Checking flights from Startpur Airport to Coast Airport", "Geoapify"}, titles, titles)
        text = json.dumps(events) + "\n".join(logs.output) + said(found)
        for private in ("Hidden", "Secret Road", "20.012", "86.012", "k-geo", "k-rail"):
            self.assertNotIn(private, text)


if __name__ == "__main__":
    unittest.main()
