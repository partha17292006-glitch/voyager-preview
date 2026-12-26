"""The path search, on the real old data and then against an exhaustive search on small invented maps."""
import json
import random
import unittest

from agents.routes import DATA, distance
from travel import limits, network
from travel.costs import cab_cost
from travel.models import Hub
from travel.network import Network, Ride
from travel.roads import Point

BALASORE, GOA = Point(21.4934, 86.9337), Point(15.4909, 73.8278)
LEH, DELHI, JAIPUR = Point(34.1526, 77.5771), Point(28.6315, 77.2167), Point(26.9124, 75.7873)
SEA = Point(12.0, 69.0)


def road(a, b):
    return distance((a.lat, a.lon), (b.lat, b.lon)) * limits.ROUGH_ROAD_FACTOR


def best(start, end, **options):
    return [network.suggest(start, end, 1, worth, **options) for worth in limits.TIME_WORTH]


def pairs(path):
    return {(r.kind, r.start.code, r.end.code) for r in path.rides}


def covered(ride, ban):
    hubs = [network.network().hubs[network.network().index["station", code]] for code in ban[1:]]
    return ride.kind == "train" and all(distance((a.lat, a.lon), (b.lat, b.lon)) < limits.SAME_CITY_KM
                                        for a, b in zip((ride.start, ride.end), hubs))


class RealData(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.paths = best(BALASORE, GOA)

    def test_a_train_then_a_flight_and_trains_only(self):
        kinds = [[r.kind for r in path.rides] for path in self.paths]
        self.assertTrue(any("flight" in k and "train" in k[:k.index("flight")] for k in kinds), kinds)
        self.assertTrue(any(set(k) == {"train"} for k in kinds), kinds)

    def test_a_banned_ride_is_gone_and_another_path_is_found(self):
        banned = set()
        for _ in range(4):
            path = network.suggest(BALASORE, GOA, 1, 100, frozenset(banned))
            self.assertIsNotNone(path)
            for ride in path.rides:
                self.assertFalse(any(ban[0] == "train" and covered(ride, ban) for ban in banned))
                self.assertNotIn((ride.kind, ride.start.code, ride.end.code), banned)
            banned |= pairs(path)

    def test_a_cheap_real_ride_is_used_and_an_expensive_one_is_not(self):
        start, end = self.paths[0].rides[0].start, self.paths[0].rides[-1].end
        cheap = Ride("train", start, end, 1, 60, True)
        self.assertIn(cheap, network.suggest(BALASORE, GOA, 1, 100, real=[cheap]).rides)
        dear = Ride("train", start, end, 10 ** 7, 60, True)
        path = network.suggest(BALASORE, GOA, 1, 100, real=[dear])
        self.assertFalse(any(ride.real for ride in path.rides))
        self.assertNotIn(("train", start.code, end.code), pairs(path))  # its guess is banned

    def test_a_real_ride_from_a_station_the_map_does_not_have(self):
        new = Hub("station", "NEW CODE", "New", BALASORE.lat, BALASORE.lon)
        end = self.paths[0].rides[-1].end
        ride = Ride("train", new, end, 1, 60, True)
        self.assertEqual(network.suggest(BALASORE, GOA, 1, 100, real=[ride]).rides, (ride,))

    def test_only_the_guessed_kinds_and_real_rides(self):
        flown = Ride("flight", Hub("airport", "BBI", "", 20.25, 85.8), Hub("airport", "GOI", "", 15.38, 73.8), 1, 60, True)
        for path in best(BALASORE, GOA, guess=("train",)) + best(BALASORE, LEH, guess=("train",)):
            if path:
                self.assertEqual({ride.kind for ride in path.rides}, {"train"})
        for path in best(BALASORE, GOA, guess=("train",), real=[flown]):
            self.assertTrue(all(ride.kind == "train" or ride.real for ride in path.rides))
        near = Point(flown.start.lat, flown.start.lon)
        self.assertEqual(network.suggest(near, GOA, 1, 100, real=[flown], guess=()).rides, (flown,))
        self.assertIsNone(network.suggest(BALASORE, GOA, 1, 100, guess=()))

    def test_an_absent_pair_removes_every_train_that_runs_it(self):
        data = json.loads((DATA / "rail_hubs.json").read_text(encoding="utf-8"))
        where = {code: (lat, lon) for code, (lat, lon, _) in data["stations"].items()}

        def near(a, b):
            return distance(where[a], where[b]) < limits.SAME_CITY_KM

        def runs_it(stops):
            boarded = next((i for i, code in enumerate(stops) if near(code, "BLS")), len(stops))
            return any(near(code, "VSG") for code in stops[boarded + 1:])

        live = [stops for stops in (train.split() for train in data["trains"]) if not runs_it(stops)]
        self.assertLess(len(live), len(data["trains"]))
        trains = 0
        for path in best(BALASORE, GOA, absent={("BLS", "VSG"), ("NO SUCH", "CODE")}):
            for ride in path.rides:
                if ride.kind == "train":
                    trains += 1
                    self.assertTrue(any(ride.start.code in stops and ride.end.code in stops[stops.index(ride.start.code):]
                                        for stops in live), ride)
        self.assertGreater(trains, 0)

    def test_ride_and_cab_limits(self):
        for start, end in ((BALASORE, GOA), (BALASORE, LEH), (DELHI, JAIPUR)):
            for path in best(start, end):
                self.assertTrue(1 <= len(path.rides) <= limits.MAX_RIDES)
                first, last = road(start, path.rides[0].start), road(path.rides[-1].end, end)
                changes = [road(a.end, b.start) for a, b in zip(path.rides, path.rides[1:])]
                for cab in (first, last):
                    self.assertLessEqual(cab / limits.ROUGH_ROAD_FACTOR, limits.HUB_REACH_KM)
                self.assertTrue(all(cab <= limits.CHANGE_KM for cab in changes), changes)
                self.assertLessEqual(first + last + sum(changes), limits.CAB_SHARE_MAX * road(start, end) + 0.001)

    def test_no_path(self):
        self.assertIsNone(network.suggest(SEA, GOA, 1, 100))
        self.assertIsNone(network.suggest(BALASORE, BALASORE, 1, 100))

    def test_same_result_twice(self):
        self.assertEqual(best(BALASORE, GOA), self.paths)


def place(code, lat, lon):
    return Hub("station", code, code, lat, lon)


class Bans(unittest.TestCase):
    """A1 and A2 are one city, C1 and C2 another, B lies on the line between them."""
    stations = {"A1": (20, 75, ""), "A2": (20.08, 75, ""), "B": (20, 77, ""), "C1": (20, 80, ""), "C2": (20.08, 80, "")}

    def rides(self, trains, banned, start=75, **options):
        net = Network(self.stations, [(t.split(), 0) for t in trains], {}, [])
        path = net.suggest(Point(20, start), Point(20, 80), 1, 100, banned, **options)
        return path and [(r.start.code, r.end.code) for r in path.rides]

    def test_a_banned_pair_covers_the_neighbouring_stations(self):
        ban = {("train", "A1", "C1")}
        self.assertIsNotNone(self.rides(["A2 C2"], set()))
        self.assertIsNone(self.rides(["A1 C1", "A2 C2", "A1 C2"], ban))

    def test_but_not_the_same_train_boarded_in_another_city(self):
        ban = {("train", "A1", "C1")}
        self.assertEqual(self.rides(["A1 B C1"], ban, start=77), [("B", "C1")])

    def test_two_bans_to_one_city(self):
        ban = {("train", "A1", "C1"), ("train", "B", "C2")}
        self.assertIsNone(self.rides(["A2 B C2"], ban | {("train", "A1", "B")}))

    def test_a_train_is_not_left_and_boarded_again(self):
        ban = {("train", "A1", "C1")}
        self.assertIsNone(self.rides(["A1 B C1"], ban))
        self.assertEqual(self.rides(["A1 B C1", "B C1"], ban), [("A1", "B"), ("B", "C1")])
        self.assertEqual(self.rides(["A1 B C1", "A1 B"], ban), [("A1", "B"), ("B", "C1")])

    def test_nor_its_twin_of_another_weekday(self):
        self.assertIsNone(self.rides(["A1 B C1", "A1 B C1"], {("train", "A1", "C1")}))

    def test_a_hub_out_of_reach_is_not_used_on_that_side(self):
        net = Network({"A": [20, 75, ""], "B": [20, 80, ""]}, [("A B".split(), 0), ("B A".split(), 0)], {}, [])
        start, end = Point(20, 75), Point(20, 80)
        self.assertIsNone(net.suggest(start, end, 1, 100, far=[("start", "station", "A")]))
        self.assertIsNone(net.suggest(start, end, 1, 100, far=[("end", "station", "B")]))
        self.assertTrue(net.suggest(start, end, 1, 100, far=[("end", "station", "A"), ("start", "station", "?")]))

    def test_what_was_learned_counts_at_every_stop_of_the_train(self):
        net = Network({"A": [20, 75, ""], "B": [20, 79, ""], "C": [20, 80, ""]}, [("A B C".split(), 0)], {}, [])
        start, end = Point(20, 75), Point(20, 80)
        [guess] = net.suggest(start, end, 1, 100).rides
        [ride] = net.suggest(start, end, 1, 100, learned=[("A", "B", 2, 1.5), ("A", "B", 1, 1)]).rides
        self.assertAlmostEqual(ride.price, guess.price * 2)
        self.assertAlmostEqual(ride.minutes, guess.minutes * 1.5)
        self.assertEqual(net.suggest(start, end, 1, 100, learned=[("C", "B", 2, 2), ("A", "?", 2, 2)]).rides, (guess,))


def cab(km, people):
    if km < limits.SKIP_CAB_KM:
        return 0, km * limits.WALK_MINUTES_PER_KM, km * limits.WALK_MINUTES_PER_KM
    minutes = km * 60 / limits.ROUGH_ROAD_KMH
    return sum(cab_cost(km, people)) / 2, minutes, minutes * (1 + limits.CAB_DELAY)


def invented(rng):
    """A few towns on a line, with stations and airports in and between them."""
    towns = [(20 + rng.uniform(-.3, .3), lon) for lon in (75, 75.8, 77, 79, rng.uniform(75, 80))]

    def spot():
        lat, lon = rng.choice(towns)
        return lat + rng.uniform(-.25, .25), lon + rng.uniform(-.25, .25), ""

    stations = {f"S{i}": spot() for i in range(9)}
    airports = {f"F{i}": spot() for i in range(3)}
    trains = [(rng.sample(list(stations), rng.randint(2, 5)), rng.choice((0, rng.randint(100, 900))))
              for _ in range(6)]
    trains.append((list(trains[0][0]), rng.randint(100, 900)))  # the same stops on another weekday
    for codes, _ in trains:  # mostly in order along the line, as real trains run
        codes.sort(key=lambda c: stations[c][1], reverse=rng.random() < 0.15)
    routes = [(a, b) for a in airports for b in airports if a < b and rng.random() < 0.5]
    return stations, trains, airports, routes


def guesses(stations, trains, airports, routes, people):
    """Every ride on the old data, with the train it is on, or None for a flight."""
    hub = {c: Hub("station", c, "", p[0], p[1]) for c, p in stations.items()}
    air = {c: Hub("airport", c, "", p[0], p[1]) for c, p in airports.items()}

    def km(a, b):
        return distance((a.lat, a.lon), (b.lat, b.lon))

    for number, (codes, total) in enumerate(trains):
        along = [0]
        for a, b in zip(codes, codes[1:]):
            along.append(along[-1] + km(hub[a], hub[b]) * limits.TRACK_FACTOR)
        speed = along[-1] / (total / 60) if total else limits.TRAIN_KMH
        for i, a in enumerate(codes):
            for j in range(i + 1, len(codes)):
                length = along[j] - along[i]
                yield Ride("train", hub[a], hub[codes[j]], limits.TRAIN_RUPEES_KM * length * people,
                           length / speed * 60), number
    for a in air.values():
        for b in air.values():
            length = km(a, b)
            if length < limits.MIN_FLIGHT_KM:
                continue
            known = (a.code, b.code) in routes or (b.code, a.code) in routes
            price, minutes = (0, 0) if known else limits.INDIRECT_FLIGHT
            price += limits.FLIGHT_RUPEES + limits.FLIGHT_RUPEES_KM * length
            yield Ride("flight", a, b, price * people,
                       length / limits.FLIGHT_KMH * 60 + limits.FLIGHT_OVERHEAD + minutes), None


def exhaustive(data, start, end, people, worth, banned, absent, real, guess):
    """The lowest price + worth * people * hours over every chain of rides, or None."""
    stations, trains = data[0], data[1]
    bans = set(banned) | {("train", a, b) for a, b in absent}
    bans |= {(r.kind, r.start.code, r.end.code) for r in real}

    def near(a, b):
        return distance(stations[a], stations[b]) < limits.SAME_CITY_KM

    dead = {number for number, (codes, _) in enumerate(trains) for a, b in absent
            if any(near(codes[i], a) and near(codes[j], b)
                   for i in range(len(codes)) for j in range(i + 1, len(codes)))}

    def allowed(ride, train):
        if ride.kind not in guess or train in dead:
            return False
        if ride.kind == "flight":
            return (ride.kind, ride.start.code, ride.end.code) not in bans
        return not any(kind == "train" and near(ride.start.code, a) and near(ride.end.code, b) for kind, a, b in bans)

    # Trains with the same stops are one here: changing between them is pointless
    rides = [(ride, None if train is None else tuple(trains[train][0]))
             for ride, train in guesses(*data, people) if allowed(ride, train)]
    rides += [(ride, None) for ride in real]
    share = limits.CAB_SHARE_MAX * road(start, end)

    def before(hub):
        return (limits.FLIGHT_BEFORE if hub.kind == "airport" else limits.TRAIN_BEFORE) + limits.WAIT_GUESS

    def after(hub):
        return limits.FLIGHT_AFTER if hub.kind == "airport" else limits.TRAIN_AFTER

    def end_cab(place, hub):
        km = road(place, hub)
        price, minutes, delayed = cab(km, people)
        usable = km / limits.ROUGH_ROAD_FACTOR <= limits.HUB_REACH_KM
        return (km, price, minutes, delayed) if usable else None

    def change(a, b):
        late = limits.LATE_FLIGHT if a.kind == "airport" else limits.LATE_TRAIN
        if (a.kind, a.code) == (b.kind, b.code):
            return 0, 0, late + (after(a) if a.kind == "airport" else 0) + before(b)
        km = road(a, b)
        if km > limits.CHANGE_KM:
            return None
        price, _, delayed = cab(km, people)
        return km, price, after(a) + late + delayed + before(b)

    found = []

    def go(ride, train, cabs, price, minutes, count):
        price, minutes = price + ride.price, minutes + ride.minutes
        last = end_cab(end, ride.end)
        if last and cabs + last[0] <= share:
            found.append(price + last[1] + worth * people * (minutes + after(ride.end) + last[2]) / 60)
        if count < limits.MAX_RIDES:
            for onward, other in rides:
                if train is not None and other == train:
                    continue  # no getting off a train to board it again
                step = change(ride.end, onward.start)
                if step and cabs + step[0] <= share:
                    go(onward, other, cabs + step[0], price + step[1], minutes + step[2], count + 1)

    for ride, train in rides:
        first = end_cab(start, ride.start)
        if first and first[0] <= share:
            go(ride, train, first[0], first[1], first[3] + before(ride.start), 1)
    return min(found, default=None)


class Exhaustive(unittest.TestCase):
    def test_small_random_maps(self):
        rng, paths, lengths = random.Random(7), 0, set()
        for case in range(600):
            data = invented(rng)
            stations, _, airports, _ = data
            net = Network(*data)
            start = Point(20 + rng.uniform(-.4, .4), rng.uniform(74.7, 76))
            # Every third trip is short, so the limit for all cabs together matters.
            end = Point(20 + rng.uniform(-.4, .4), start.lon + rng.uniform(.5, 1.5) if case % 3 == 0
                        else rng.uniform(77.5, 80.3))
            people, worth = rng.choice((1, 4, 7)), rng.choice(limits.TIME_WORTH)
            guess = [ride for ride, _ in guesses(*data, people)]
            banned = frozenset((r.kind, r.start.code, r.end.code) for r in rng.sample(guess, min(3, len(guess)))
                               if rng.random() < 0.6)
            real = []
            if case % 4 == 0:
                for ride in rng.sample(guess, min(2, len(guess))):
                    real.append(Ride(ride.kind, ride.start, ride.end, ride.price * rng.uniform(.2, 2),
                                     ride.minutes * rng.uniform(.5, 2), True))
            absent = frozenset((r.start.code, r.end.code) for r in rng.sample(guess, min(2, len(guess)))
                               if r.kind == "train" and case % 3 == 1)
            kinds = (("train",), ("flight",), ())[case % 3] if case % 5 == 0 else ("train", "flight")
            path = net.suggest(start, end, people, worth, banned, absent, real, kinds)
            expected = exhaustive(data, start, end, people, worth, banned, absent, real, kinds)
            with self.subTest(case=case):
                if expected is None:
                    self.assertIsNone(path)
                    continue
                self.assertIsNotNone(path)
                # The search prices a cab from a table in steps of 100 m, so it can differ by a few rupees.
                self.assertAlmostEqual(path.price + worth * people * path.minutes / 60, expected, delta=10)
                paths, lengths = paths + 1, lengths | {len(path.rides)}
        self.assertGreater(paths, 200)
        self.assertEqual(lengths, set(range(1, limits.MAX_RIDES + 1)))


if __name__ == "__main__":
    unittest.main()
