import itertools
import math
import random
import unittest
from collections import Counter
from datetime import datetime, time, timedelta
from time import perf_counter

from agents.routes import Drive
from travel.combine import cab_only, choose, join, routes
from travel.models import ClassFare, Leg, Place, RouteOption, Service, TravelForm

HOME = Place(label="Mango Lane", lat=20, lon=80, country="in")
AWAY = Place(label="Kite Hill", lat=22, lon=82, country="in")
EARLY = datetime(2030, 3, 1)


def at(hour, minute=0, day=10):
    return datetime(2030, 3, day, hour, minute)


def road(km=30, minutes=50, modeled=False):
    return Drive(km, minutes, modeled)


def form(**changes):
    return TravelForm(**{"start": HOME, "end": AWAY, "date": "2030-03-10", **changes})


def seat(status="AVAILABLE", text="AVAILABLE-0050", fare=400):
    return ClassFare(code="SL", fare=fare, status=status, text=text, updated=at(8, day=1))


def service(kind="train", departure=at(10), arrival=at(15), **changes):
    return Service(**{"kind": kind, "number": "7", "name": "Blue", "start_code": "AA", "start_name": "Alpha",
                      "end_code": "BB", "end_name": "Beta", "departure": departure, "arrival": arrival,
                      "price": 9000 if kind == "flight" else None,
                      "classes": [seat()] if kind == "train" else [], "source": "test",
                      "quoted_at": None, "link": "https://example.test/7", **changes})


def joined(asked=None, main=None, before=road(), after=road(20, 30), now=EARLY, direct=None):
    return join(asked or form(), main or service(), before, after, now, direct=direct)


class JoinTests(unittest.TestCase):
    def test_cab_train_cab_by_hand(self):
        route = joined(form(adults=2))
        # Cab: 50 min + 20% = 60, ready 45 min before 10:00. Then 20 min, then a 30 min cab.
        self.assertEqual([(leg.mode, leg.start, leg.end) for leg in route.legs],
                         [("cab", at(8, 15), at(9, 15)), ("train", at(10), at(15)),
                          ("cab", at(15, 20), at(15, 50))])
        # Cabs: 30 km = 360-540, 20 km = 240-360. Train: 2 x 400.
        self.assertEqual([(leg.low, leg.high) for leg in route.legs], [(360, 540), (800, 800), (240, 360)])
        self.assertEqual((route.low, route.high, route.minutes, route.sure), (1400, 1700, 455, True))
        self.assertEqual([(leg.start_name, leg.end_name) for leg in route.legs],
                         [("Mango Lane", "Alpha"), ("Alpha", "Beta"), ("Beta", "Kite Hill")])
        self.assertEqual(route.legs[1].details,
                         ["7 Blue", "SL, ₹400 per person", "50 seats available", "Fare updated 01 Mar 2030, 08:00"])
        self.assertEqual(route.legs[1].link, "https://example.test/7")

    def test_cab_flight_cab_by_hand(self):
        route = joined(main=service("flight", at(12), at(14), stops=1, quoted_at=at(7, day=1)))
        self.assertEqual((route.start, route.end, route.minutes), (at(9), at(15), 360))
        self.assertEqual((route.kind, route.low, route.high), ("flight", 9600, 9900))
        self.assertEqual(route.legs[1].details, ["7 Blue", "1 stop", "Price quoted 01 Mar 2030, 07:00"])

    def test_short_leg_is_walked(self):
        leg = joined(before=road(0.9, 3)).legs[0]
        self.assertEqual((leg.mode, leg.minutes, leg.low, leg.high, leg.end), ("walk", 14, 0, 0, at(9, 15)))
        self.assertEqual(joined(before=road(1, 3)).legs[0].mode, "cab")

    def test_no_road_and_long_cabs(self):
        self.assertEqual(joined(before=None), "no road to the station")
        self.assertEqual(joined(after=None), "no road from the station")
        self.assertIsInstance(joined(before=road(100, 360)), RouteOption)
        self.assertEqual(joined(before=road(100, 361)), "cab to the station over 6 hours")
        self.assertEqual(joined(main=service("flight"), after=road(100, 361)),
                         "cab from the airport over 6 hours")

    def test_cab_share_of_direct_road(self):
        self.assertIsInstance(joined(before=road(50), after=road(20), direct=road(100)), RouteOption)
        self.assertEqual(joined(before=road(51), after=road(20), direct=road(100)),
                         "cabs cover too much of the direct drive")
        self.assertIsInstance(joined(before=road(51), after=road(20)), RouteOption)

    def test_train_states(self):
        def one(*classes):
            return joined(main=service(classes=list(classes)))
        self.assertEqual(one(seat("TRAIN_CANCELLED")), "cancelled")
        self.assertEqual(one(seat("NOT_AVAILABLE")), "no seats")
        for status, label in (("WAITLIST", "Waiting list"), ("SOMETHING_NEW", "Seats not known")):
            route = one(seat(status, "as written"))
            self.assertEqual((route.sure, route.labels, route.legs[1].details[2]), (False, [label], "as written"))
        self.assertEqual(one(seat("RAC", "RAC 2")).labels, ["RAC: shared berth"])
        few = joined(form(adults=3), service(classes=[seat(text="AVAILABLE-0002")]))
        self.assertEqual(few.labels, ["Only 2 seats left"])

    def test_unknown_fare(self):
        main = service(classes=[seat(fare=None)])
        route = joined(main=main)
        self.assertEqual((route.low, route.high), (None, None))
        self.assertEqual(joined(form(max_price=99999), main),
                         "price not known, so it could not be checked against your maximum")

    def test_traveler_limits_at_the_exact_edge(self):
        # The default route runs 08:15 to 15:50, costs up to 1300 and takes 455 minutes.
        for allowed, refused, reason in (
                ({"max_price": 1300}, {"max_price": 1299}, "over your maximum price"),
                ({"max_hours": 455 / 60}, {"max_hours": 454 / 60}, "over your maximum time"),
                ({"leave_after": time(8, 15)}, {"leave_after": time(8, 16)}, "leaves before your time"),
                ({"arrive_by": at(15, 50)}, {"arrive_by": at(15, 49)}, "arrives after your time")):
            self.assertIsInstance(joined(form(**allowed)), RouteOption, allowed)
            self.assertEqual(joined(form(**refused)), reason)
        self.assertIsInstance(joined(now=at(8, 15)), RouteOption)
        self.assertEqual(joined(now=at(8, 16)), "already too late to catch")

    def test_train_just_after_midnight(self):
        route = joined(main=service(departure=at(0, 20), arrival=at(5)))
        self.assertEqual(route.start, at(22, 35, day=9))
        self.assertIn("Starts the evening before", route.labels)
        self.assertIn("Night cab", route.labels)
        self.assertIn("Arrives next day", route.labels)
        self.assertEqual(joined(form(no_night_cabs=True), service(departure=at(0, 20), arrival=at(5))),
                         "needs a night cab")

    def test_other_labels(self):
        late = joined(main=service(arrival=at(9, day=12)))
        self.assertEqual(late.labels, ["Arrives 2 days later"])
        short = joined(main=service(arrival=at(10, 40)), before=road(minutes=50, modeled=True))
        self.assertEqual(short.labels, ["Mostly by road", "Rough road estimate"])


    def test_estimated_fare_and_empty_seat_text(self):
        filled = ClassFare(code="SL", fare=400, status="", text="", updated=None, estimated=True)
        leg = joined(main=service(classes=[filled])).legs[1]
        self.assertEqual(leg.details, ["7 Blue", "SL, ₹400 per person (estimate)", "Seats not known"])
        self.assertTrue(leg.estimated)


START_A, B_END = ("start", ("station", "AA")), (("station", "BB"), "end")


def ride(number, a, b, departure, arrival, kind="train", **changes):
    return service(kind, departure, arrival, number=number, start_code=a, start_name=f"From {a}",
                   end_code=b, end_name=f"To {b}", **changes)


def station(code):
    return "station", code


def airport(code):
    return "airport", code


def found(services, table, asked=None, direct=None, now=EARLY, parts=()):
    return routes(asked or form(), services, lambda a, b: table.get((a, b)), now, direct,
                  parts=frozenset((one.number, one.departure) for one in parts))


class RoutesTests(unittest.TestCase):
    # Train AA-BB, then a flight CC-DD from another place. BB to CC is a 50 minute drive, 60 with traffic.
    TABLE = {("start", station("AA")): road(30, 50), (station("BB"), airport("CC")): road(40, 50),
             (airport("DD"), "end"): road(20, 30)}

    def pair(self, first="train", second="train", departure=at(14, 15), same=True, arrival=at(12), **kwargs):
        """Two rides, at the same place or 50 minutes apart. Only the whole chain has both cabs."""
        hub = {"train": station, "flight": airport}
        b, c = "BB", "BB" if same else "CC"
        services = [ride("11", "AA", b, at(10), arrival, first),
                    ride("22", c, "DD", departure, departure + timedelta(hours=2), second)]
        table = {("start", hub[first]("AA")): road(30, 50), (hub[second]("DD"), "end"): road(20, 30)}
        if not same:
            table[hub[first](b), hub[second](c)] = road(40, 50)
        kwargs.setdefault("parts", services)
        return found(services, table, **kwargs)

    def test_train_then_flight_with_a_cab_between_by_hand(self):
        services = [ride("11", "AA", "BB", at(10), at(12)), ride("QX", "CC", "DD", at(17), at(19), "flight")]
        options, left = found(services, self.TABLE)
        self.assertEqual(left, Counter())
        [route] = options
        self.assertEqual([(leg.mode, leg.start, leg.end, leg.low, leg.high) for leg in route.legs],
                         [("cab", at(8, 15), at(9, 15), 360, 540), ("train", at(10), at(12), 400, 400),
                          ("cab", at(12, 20), at(13, 20), 480, 720), ("flight", at(17), at(19), 9000, 9000),
                          ("cab", at(19, 30), at(20), 240, 360)])
        self.assertEqual((route.kind, route.low, route.high, route.minutes, route.sure, route.labels),
                         ("train+flight", 10480, 11020, 705, True, ["Separate tickets"]))
        self.assertEqual((route.legs[2].start_name, route.legs[2].end_name), ("To BB", "From CC"))

    def test_train_then_train_at_one_station(self):
        options, left = self.pair()
        self.assertEqual([leg.mode for leg in options[0].legs], ["cab", "train", "train", "cab"])
        self.assertEqual((options[0].kind, options[0].minutes, left), ("train+train", 530, Counter()))

    def test_connection_at_the_limit_and_one_minute_under(self):
        # train-flight: 20 + 90 + 60 + 120. train-train: 90 + 45. flight-train: 30 + 60 + 60 + 45.
        # flight-flight at one airport: 30 + 60 + 120.
        for first, second, same, ready in (("train", "flight", False, at(16, 50)), ("train", "train", True, at(14, 15)),
                                           ("flight", "train", False, at(15, 15)), ("flight", "flight", True, at(15, 30))):
            with self.subTest(first=first, second=second):
                self.assertEqual(len(self.pair(first, second, ready, same)[0]), 1)
                self.assertEqual(self.pair(first, second, ready - timedelta(minutes=1), same)[0], [])

    def test_wait_of_twelve_hours(self):
        self.assertEqual(len(self.pair(departure=at(0, day=11))[0]), 1)
        options, left = self.pair(departure=at(0, 1, day=11))
        self.assertEqual(options, [])
        self.assertEqual(left, Counter({("train", "did not connect"): 2}))

    def test_change_after_midnight(self):
        [route] = self.pair(departure=at(0, 30, day=11), arrival=at(22))[0]
        self.assertEqual((route.end, route.labels),
                         (at(3, 20, day=11), ["Separate tickets", "Night cab", "Arrives next day"]))

    def test_first_ride_on_another_date(self):
        table = {START_A: road(30, 50), B_END: road(20, 30)}
        self.assertEqual(found([ride("11", "AA", "BB", at(10, day=11), at(12, day=11))], table),
                         ([], Counter({("train", "did not connect"): 1})))
        self.assertEqual(self.pair(asked=form(date="2030-03-09"))[0], [])

    def test_waiting_list_and_unknown_price(self):
        table = {START_A: road(30, 50), (station("DD"), "end"): road(20, 30)}
        first = ride("11", "AA", "BB", at(10), at(12))
        second = ride("22", "BB", "DD", at(15), at(17), classes=[seat("WAITLIST", "WL8")])
        [route] = found([first, second], table)[0]
        self.assertEqual((route.sure, route.labels), (False, ["Waiting list", "Separate tickets"]))
        second = ride("22", "BB", "DD", at(15), at(17), classes=[seat(fare=None)])
        [route] = found([first, second], table)[0]
        self.assertEqual((route.low, route.high), (None, None))
        self.assertEqual(found([first, second], table, form(max_price=99999))[0], [])

    def test_cancelled_feeder(self):
        first = ride("11", "AA", "BB", at(10), at(12), classes=[seat("TRAIN_CANCELLED")])
        second = ride("QX", "CC", "DD", at(17), at(19), "flight")
        self.assertEqual(found([first, second], self.TABLE, parts=[first, second]),
                         ([], Counter({("train", "cancelled"): 1, ("flight", "did not connect"): 1})))

    def test_cab_between_rides_not_over_change_km(self):
        services = [ride("11", "AA", "BB", at(10), at(12)), ride("QX", "CC", "DD", at(17), at(19), "flight")]
        for km, count in ((60, 1), (60.5, 0)):
            table = {**self.TABLE, (station("BB"), airport("CC")): road(km, 50)}
            self.assertEqual(len(found(services, table)[0]), count)

    def test_cab_share_counts_all_three_cabs(self):
        services = [ride("11", "AA", "BB", at(10), at(12)), ride("QX", "CC", "DD", at(17), at(19), "flight")]
        for first, count in ((30, 1), (31, 0)):
            table = {("start", station("AA")): road(first, 50), (station("BB"), airport("CC")): road(20, 50),
                     (airport("DD"), "end"): road(20, 30)}
            self.assertEqual(len(found(services, table, direct=road(100))[0]), count)
            self.assertEqual(len(found(services, table)[0]), 1)

    def test_night_cab_between_rides(self):
        services = [ride("11", "AA", "BB", at(18), at(22, 30)), ride("22", "CC", "DD", at(2, 30, day=11), at(6, day=11))]
        table = {START_A: road(30, 50), (station("BB"), station("CC")): road(40, 50),
                 (station("DD"), "end"): road(20, 30)}
        [route] = found(services, table)[0]
        self.assertEqual((route.legs[2].start, route.legs[2].end), (at(22, 50), at(23, 50)))
        self.assertIn("Night cab", route.labels)
        self.assertEqual(found(services, table, form(no_night_cabs=True))[0], [])

    def test_flight_too_far_by_cab_but_usable_after_a_train_is_not_left_out(self):
        flight = ride("QX", "CC", "DD", at(17), at(19), "flight")
        table = {**self.TABLE, ("start", airport("CC")): road(400, 500)}
        self.assertEqual(join(form(), flight, road(400, 500), road(20, 30), EARLY),
                         "cab to the airport over 6 hours")
        options, left = found([ride("11", "AA", "BB", at(10), at(12)), flight], table)
        self.assertEqual(([route.kind for route in options], left), (["train+flight"], Counter()))
        self.assertEqual(found([flight], table), ([], Counter({("flight", "cab to the airport over 6 hours"): 1})))

    def test_three_rides_and_never_four(self):
        services = [ride("11", "AA", "BB", at(6), at(8)), ride("22", "BB", "CC", at(10, 15), at(12)),
                    ride("QX", "DD", "EE", at(17), at(19), "flight")]
        table = {START_A: road(30, 50), (station("CC"), airport("DD")): road(10, 20),
                 (airport("EE"), "end"): road(20, 30)}
        [route] = found(services, table)[0]
        self.assertEqual((route.kind, [leg.mode for leg in route.legs]),
                         ("train+train+flight", ["cab", "train", "train", "cab", "flight", "cab"]))
        self.assertEqual((route.start, route.end), (at(4, 15), at(20)))
        fourth = ride("QY", "EE", "FF", at(23), at(1, day=11), "flight")
        table = {**table, (airport("FF"), "end"): road(20, 30)}
        del table[airport("EE"), "end"]
        self.assertEqual(found([*services, fourth], table)[0], [])

    def test_stays_on_a_train_and_never_goes_back(self):
        table = {START_A: road(30, 50), (station("DD"), "end"): road(20, 30), (station("AA"), "end"): road(20, 30),
                 (station("BB"), station("CC")): road(40, 50)}
        same = [ride("11", "AA", "BB", at(10), at(12)), ride("11", "BB", "DD", at(15), at(17))]
        self.assertEqual(found(same, table)[0], [])
        back = [ride("11", "AA", "BB", at(10), at(12)), ride("22", "BB", "AA", at(15), at(17))]
        self.assertEqual([route.kind for route in found(back, table)[0]], [])
        # Back to a station that was left by cab, not by train
        by_cab = [ride("11", "AA", "BB", at(10), at(12)), ride("22", "CC", "BB", at(17), at(19))]
        self.assertEqual(found(by_cab, {**table, B_END: None})[0], [])

    def test_a_feeder_that_misses_is_not_called_too_far(self):
        # The flight leaves too soon after the train, so neither is called far although neither has both cabs
        services = [ride("11", "AA", "BB", at(10), at(12)), ride("QX", "CC", "DD", at(13), at(15), "flight")]
        missed = Counter({("train", "did not connect"): 1, ("flight", "did not connect"): 1})
        self.assertEqual(found(services, self.TABLE, parts=services), ([], missed))
        # Asked as routes of their own, each keeps what is wrong with its place
        alone = Counter({("train", "no road from the station"): 1, ("flight", "no road to the airport"): 1})
        self.assertEqual(found(services, self.TABLE), ([], alone))
        self.assertEqual(found(services, self.TABLE, parts=services[:1])[1],
                         Counter({("train", "did not connect"): 1, ("flight", "no road to the airport"): 1}))

    def test_other_reasons_stay_for_a_part(self):
        table = {START_A: road(30, 50), (station("DD"), "end"): road(20, 30)}
        near = [ride("11", "AA", "BB", at(10), at(12)), ride("22", "BB", "DD", at(12, 30), at(14))]
        self.assertEqual(found(near, table, parts=near)[1], Counter({("train", "did not connect"): 2}))
        # A reason that is not about places is kept even when another ride is near
        table = {**table, B_END: road(20, 30)}
        self.assertEqual(found(near, table, form(no_night_cabs=True, arrive_by=at(12)), parts=near)[1],
                         Counter({("train", "arrives after your time"): 1, ("train", "did not connect"): 1}))

    def test_routes_that_are_beaten_are_left_out_but_their_rides_are_not(self):
        table = {START_A: road(30, 50), B_END: road(20, 30), (station("DD"), "end"): road(20, 30)}
        services = [ride("11", "AA", "BB", at(10), at(12)), ride("22", "BB", "DD", at(15), at(17))]
        options, left = found(services, table)
        self.assertEqual(([route.kind for route in options], left), (["train"], Counter()))

    def test_the_same_place_needs_no_road_and_repeats_count_once(self):
        asked = []
        table = {START_A: road(30, 50), (station("DD"), "end"): road(20, 30)}
        services = [ride("11", "AA", "BB", at(10), at(12)), ride("22", "BB", "DD", at(15), at(17))]
        options, _ = routes(form(), services + services, lambda a, b: asked.append((a, b)) or table.get((a, b)), EARLY)
        self.assertEqual(len(options), 1)
        self.assertNotIn((station("BB"), station("BB")), asked)
        self.assertEqual(len(asked), len(set(asked)))


class BruteForceTests(unittest.TestCase):
    """The same rules written again in the plainest way, with the numbers typed out."""
    def test_random_cases_match(self):
        rng = random.Random(20261225)
        sizes, reasons, hidden = Counter(), Counter(), 0
        for case in range(1500):
            asked, services, table, direct, now = self.invent(rng)
            parts = frozenset((one.number, one.departure) for one in services if rng.random() < 0.5)
            options, left = routes(asked, services, lambda a, b: table.get((a, b)), now, direct, parts=parts)
            everything, out = self.brute(asked, services, table, direct, now, parts)
            expected = [a for a in everything if not any(self.beats(b, a) for b in everything)]
            self.assertEqual(Counter(map(self.facts, options)), Counter(map(self.facts, expected)), f"case {case}")
            self.assertEqual(left, out, f"case {case}")
            self.assertEqual(list(map(self.facts, choose(options))), list(map(self.facts, choose(everything))),
                             f"case {case}")
            backwards, _ = routes(asked, services[::-1], lambda a, b: table.get((a, b)), now, direct, parts=parts)
            self.assertEqual(choose(backwards), choose(options), f"case {case}")
            hidden += len(everything) - len(expected)
            sizes.update(route.kind.count("+") + 1 for route in everything)
            reasons.update(reason for _, reason in left)
        # The cases must really exercise chains and refusals
        self.assertGreater(min(sizes[1], sizes[2]), 150, sizes)
        self.assertGreater(sizes[3], 30, sizes)
        self.assertGreater(len(reasons), 12, reasons)
        self.assertGreater(sum(n for reason, n in reasons.items() if reason.startswith(("no road ", "cab"))), 100, reasons)
        self.assertGreater(hidden, 100)

    def invent(self, rng):
        hubs = {"train": ["S1", "S2", "S3", "S4"], "flight": ["P1", "P2", "P3"]}
        word = {"train": "station", "flight": "airport"}
        keys = [(word[kind], code) for kind in hubs for code in hubs[kind]]

        def drive(long=300):
            if rng.random() < 0.03:
                return None
            return Drive(rng.choice([0.5, 8, 20, 45, 60, 61, long]), rng.choice([10, 30, 50, 90, 361 if rng.random() < 0.3 else 40]),
                         rng.random() < 0.1)

        table = {("start", key): drive() for key in keys}
        table.update({(key, "end"): drive() for key in keys})
        apart = rng.choice([0, 0.9, 1])  # often most hubs are far from each other
        table.update({(a, b): None if rng.random() < apart else drive(70) for a in keys for b in keys if a != b})
        services, clock = [], at(rng.randint(3, 12))
        for _ in range(rng.randint(2, 9)):
            kind = rng.choice(["train", "train", "flight"])
            a, b = rng.sample(hubs[kind], 2)
            if services and services[-1].kind == kind and rng.random() < 0.7:  # carry on from where the last one ends
                a = services[-1].end_code
                b = rng.choice([code for code in hubs[kind] if code != a])
            departure = clock + timedelta(minutes=rng.choice([135, 210, 290, 300, 420, 720, rng.randint(-200, 900)]))
            arrival = departure + timedelta(minutes=rng.randint(30, 300))
            if rng.random() < 0.8:
                clock = arrival
            classes = [ClassFare(code=code, fare=rng.choice([None, 300, 900]),
                                 status=rng.choice(["AVAILABLE"] * 5 + ["RAC", "WAITLIST", "NOT_AVAILABLE", "TRAIN_CANCELLED"]),
                                 text="AVAILABLE-0050", updated=None)
                       for code in rng.sample(["SL", "3A"], 1)]
            services.append(ride(rng.choice("123456789") + kind[0], a, b, departure, arrival, kind,
                                 **({"classes": classes} if kind == "train" else {"price": rng.choice([None, 2500, 6000])})))
        changes = {}
        for key, value, share in (("max_price", rng.choice([3000, 9000]), 0.15), ("max_hours", rng.choice([8, 20]), 0.15),
                                  ("leave_after", time(rng.randint(5, 12)), 0.1),
                                  ("arrive_by", at(rng.randint(12, 23), day=rng.choice([10, 11])), 0.1),
                                  ("train_class", "SL", 0.1), ("no_night_cabs", True, 0.2)):
            if rng.random() < share:
                changes[key] = value
        direct = rng.choice([None, Drive(100, 120, False), Drive(2000, 2000, False), Drive(2000, 2000, False)])
        now = at(rng.randint(0, 9), day=10) if rng.random() < 0.1 else EARLY
        return form(adults=rng.randint(1, 4), **changes), services, table, direct, now

    def facts(self, route):
        return (tuple((leg.mode, leg.start, leg.end, leg.low, leg.high) for leg in route.legs), route.kind,
                route.low, route.high, route.minutes, route.sure, frozenset(route.labels))

    def beats(self, a, b):
        def numbers(route):
            rides = route.kind.count("+") + 1
            night = "Night cab" in route.labels
            return rides, night, math.inf if route.high is None else route.high

        (rides, night, price), (other_rides, other_night, other_price) = numbers(a), numbers(b)
        if (a.high is None) != (b.high is None):  # routes() keeps unpriced ones apart
            return False
        if price > other_price or a.minutes > b.minutes or (b.sure and not a.sure) or (night and not other_night):
            return False
        better = price < other_price or a.minutes < b.minutes
        return rides < other_rides or (a.kind == b.kind and better)

    def unfit(self, asked, one):
        if one.kind == "flight":
            return None
        if any(c.status == "TRAIN_CANCELLED" for c in one.classes):
            return "cancelled"
        if not [c for c in one.classes if c.status != "NOT_AVAILABLE" and asked.train_class in (None, c.code)]:
            return "no seats in your class" if asked.train_class else "no seats"
        return None

    def build(self, asked, chain, table, direct, now):
        """The facts of this chain, or why it is not a route."""
        flight = [one.kind == "flight" for one in chain]
        key = lambda one, code: ("airport" if one.kind == "flight" else "station", code)
        word = lambda one: "airport" if one.kind == "flight" else "station"
        people, legs, drives, left = asked.adults, [], [], set()

        def cab(drive, start, delay):
            walk = drive.km < 1
            minutes = math.ceil(round(drive.km * 15 if walk else drive.minutes * (1 + delay), 6))
            billed = max(drive.km, 250) if drive.km > 150 else drive.km
            low = 0 if walk else math.ceil(round(max(150, drive.km * 12), 6))
            high = 0 if walk else math.ceil(round(max(250, billed * 18), 6))
            return ("walk" if walk else "cab", start, start + timedelta(minutes=minutes), low, high)

        for way, drive, one in (("to", table.get(("start", key(chain[0], chain[0].start_code))), chain[0]),
                                ("from", table.get((key(chain[-1], chain[-1].end_code), "end")), chain[-1])):
            if drive is None:
                return f"no road {way} the {word(one)}"
            if drive.km >= 1 and drive.minutes > 360:
                return f"cab {way} the {word(one)} over 6 hours"
            drives.append(drive)
        first, last = drives
        _, leaves, ready_at, _, _ = cab(first, chain[0].departure, 0.2)  # only for how long it takes
        ready = timedelta(minutes=120 if flight[0] else 45)
        legs.append(cab(first, chain[0].departure - ready - (ready_at - leaves), 0.2))
        rough, driven = first.modeled or last.modeled, first.km if first.km >= 1 else 0
        for n, one in enumerate(chain):
            if n:
                before = chain[n - 1]
                if one.kind == before.kind == "train" and one.number == before.number:
                    return "stay on"
                gap = (one.departure - before.arrival).total_seconds() / 60
                late, out = (60, 30) if before.kind == "flight" else (90, 20)
                ready = 120 if flight[n] else 45
                a, b = key(before, before.end_code), key(one, one.start_code)
                if gap > 720:
                    return "long wait"
                if a == b:
                    if gap < late + ready + (out if before.kind == "flight" else 0):
                        return "missed"
                else:
                    left.add(a)
                    drive = table.get((a, b))
                    if drive is None or drive.km > 60 or (drive.km >= 1 and drive.minutes > 360):
                        return "no change"
                    between = cab(drive, before.arrival + timedelta(minutes=out), 0.2)
                    if gap < out + late + ready + (between[2] - between[1]).total_seconds() / 60:
                        return "missed"
                    legs.append(between)
                    rough |= drive.modeled
                    driven += drive.km if drive.km >= 1 else 0
                if b in left or key(one, one.end_code) in left:
                    return "goes back"
            left.add(key(one, one.start_code))
            if one.kind == "flight":
                fare = one.price
            else:
                seat_fare = next(c.fare for c in one.classes)
                fare = None if seat_fare is None else seat_fare * people
            legs.append((one.kind, one.departure, one.arrival, fare, fare))
        legs.append(cab(last, chain[-1].arrival + timedelta(minutes=30 if flight[-1] else 20), 0))
        driven += last.km if last.km >= 1 else 0
        if direct and driven > direct.km * 0.7:
            return "cabs cover too much of the direct drive"
        start, end = legs[0][1], legs[-1][2]
        if start < now:
            return "already too late to catch"
        minutes = int((end - start).total_seconds() // 60)
        low = None if any(leg[3] is None for leg in legs) else sum(leg[3] for leg in legs)
        high = None if any(leg[4] is None for leg in legs) else sum(leg[4] for leg in legs)
        night = False
        for mode, s, e, _, _ in legs:
            moment = s
            while mode == "cab" and moment <= e:
                night |= moment.time() >= time(23) or moment.time() <= time(5)
                moment += timedelta(minutes=1)
        if asked.leave_after and start < datetime.combine(asked.date, asked.leave_after):
            return "leaves before your time"
        if asked.arrive_by and end > asked.arrive_by:
            return "arrives after your time"
        if night and asked.no_night_cabs:
            return "needs a night cab"
        if asked.max_hours is not None and minutes > asked.max_hours * 60:
            return "over your maximum time"
        if asked.max_price is not None and high is None:
            return "price not known, so it could not be checked against your maximum"
        if asked.max_price is not None and high > asked.max_price:
            return "over your maximum price"
        labels, sure = set(), True
        for one in chain:
            status = one.classes[0].status if one.kind == "train" else "AVAILABLE"
            if status == "WAITLIST":
                labels.add("Waiting list")
                sure = False
            if status == "RAC":
                labels.add("RAC: shared berth")
        longest = max((one.arrival - one.departure).total_seconds() / 60 for one in chain)
        days = (end.date() - start.date()).days
        for true, label in ((any(m == "cab" and (e - s).total_seconds() / 60 > longest for m, s, e, _, _ in legs), "Mostly by road"),
                            (len(chain) > 1, "Separate tickets"), (night, "Night cab"),
                            (start.date() < asked.date, "Starts the evening before"), (days == 1, "Arrives next day"),
                            (days > 1, f"Arrives {days} days later"), (rough, "Rough road estimate")):
            if true:
                labels.add(label)
        rides = iter(chain)
        built = []
        for n, (mode, s, e, cheap, dear) in enumerate(legs):
            one = next(rides) if mode in ("train", "flight") else None
            if one:
                names, details = (one.start_name, one.end_name), [f"{one.number} {one.name}"]
            else:  # a cab goes from where the leg before ended to where the next one starts
                names, details = (self.places(chain, legs, n)), []
            built.append(Leg(mode=mode, start_name=names[0], end_name=names[1], start=s, end=e, minutes=0, km=None,
                             low=cheap, high=dear, estimated=False, details=details))
        return RouteOption(kind="+".join(one.kind for one in chain), legs=built, start=start, end=end,
                           minutes=minutes, low=low, high=high, sure=sure, labels=sorted(labels))

    def places(self, chain, legs, n):
        done = sum(leg[0] in ("train", "flight") for leg in legs[:n])
        return (chain[done - 1].end_name if done else HOME.label,
                chain[done].start_name if done < len(chain) else AWAY.label)

    def brute(self, asked, services, table, direct, now, parts):
        fit = [one for one in services if not self.unfit(asked, one)]
        everything, used, out = [], set(), set()
        for size in (1, 2, 3):
            for chain in itertools.permutations(fit, size):
                if chain[0].departure.date() != asked.date:
                    continue
                built = self.build(asked, chain, table, direct, now)
                if not isinstance(built, str):
                    everything.append(built)
                    used.update((one.kind, one.number, one.departure) for one in chain)
        for one in services:
            name = one.kind, one.number, one.departure
            reason = self.unfit(asked, one)
            if not reason:
                single = self.build(asked, [one], table, direct, now) if one.departure.date() == asked.date else None
                reason = single if isinstance(single, str) else "did not connect"
                places = isinstance(single, str) and single.startswith(("no road ", "cab"))
                if places and (one.number, one.departure) in parts:
                    reason = "did not connect"
            if name not in used:
                out.add((one.kind, reason, name))
        return everything, Counter((kind, reason) for kind, reason, _ in out)


class SpeedTests(unittest.TestCase):
    """Sixty trains, then thirty flights, then sixty trains."""
    def timed(self, services, roads, limit):
        times = []
        for _ in range(3):
            began = perf_counter()
            options, left = routes(form(), services, roads, EARLY, road(1000, 1200))
            picked = choose(options)
            times.append(perf_counter() - began)
        self.assertLess(min(times), limit)
        self.assertGreater(len(picked), 0)

    def trip(self, first, flights, last):
        """Each leg as (first departure, minutes between departures, minutes on the way)."""
        day = at(0)
        rows = [(f"A{i}", "AA", f"B{i % 3}", i, first, "train") for i in range(60)]
        rows += [(f"Q{i}", f"C{i % 2}", "DD", i, flights, "flight") for i in range(30)]
        rows += [(f"E{i}", "EE", "FF", i, last, "train") for i in range(60)]
        return [ride(number, a, b, day + timedelta(minutes=leave + gap * i),
                     day + timedelta(minutes=leave + gap * i + lasts), kind)
                for number, a, b, i, (leave, gap, lasts), kind in rows]

    def roads(self, a, b):
        if a == "start":
            return road(30, 50) if b == station("AA") else None
        if b == "end":
            return road(20, 30) if a in (station("FF"), airport("DD")) else None
        return road(10, 20)

    def test_spread_over_two_days(self):
        self.timed(self.trip((0, 23, 240), (360, 80, 120), (600, 46, 180)), self.roads, 0.15)

    def test_everything_connects_with_everything(self):
        services = self.trip((0, 1, 60), (480, 1, 60), (900, 1, 180))
        # All 60 x 30 x 60 chains connect: the earliest and latest of each leg do, in every combination
        for trio in itertools.product((0, 59), (60, 89), (90, 149)):
            # Without the road from the flights to the end, so that no shorter chain hides the three rides
            options, _ = routes(form(), [services[i] for i in trio],
                                lambda a, b: None if (a, b) == (airport("DD"), "end") else self.roads(a, b), EARLY)
            self.assertEqual([route.kind for route in options], ["train+flight+train"], trio)
        self.timed(services, self.roads, 1)


class CabOnlyTests(unittest.TestCase):
    def test_start_time(self):
        plain = cab_only(form(), road(100, 120), EARLY)
        self.assertEqual((plain.start, plain.end, plain.low, plain.high), (at(8), at(10), 1200, 1800))
        self.assertEqual(plain.labels, ["Leave any time"])
        self.assertEqual(cab_only(form(leave_after=time(13)), road(100, 120), EARLY).start, at(13))
        self.assertEqual(cab_only(form(arrive_by=at(18)), road(100, 120), EARLY).start, at(16))
        both = form(leave_after=time(13), arrive_by=at(14))
        self.assertEqual(cab_only(both, road(100, 120), EARLY), "arrives after your time")

    def test_never_before_now(self):
        self.assertEqual(cab_only(form(), road(), at(11, 30)).start, at(11, 30))
        self.assertEqual(cab_only(form(leave_after=time(9)), road(), at(11, 30)).start, at(11, 30))
        self.assertEqual(cab_only(form(arrive_by=at(12)), road(100, 120), at(11)), "arrives after your time")
        self.assertEqual(cab_only(form(), road(), at(1, day=11)), "already too late to catch")

    def test_twelve_hours(self):
        self.assertIsInstance(cab_only(form(), road(500, 720), EARLY), RouteOption)
        self.assertEqual(cab_only(form(), road(500, 721), EARLY), "drive over 12 hours")
        self.assertEqual(cab_only(form(), None, EARLY), "no road")

    def test_night_edges(self):
        def night(leave, minutes):
            return "Night cab" in cab_only(form(leave_after=leave), road(30, minutes), EARLY).labels
        self.assertFalse(night(time(22), 59))
        self.assertTrue(night(time(22), 60))
        self.assertTrue(night(time(5), 30))
        self.assertFalse(night(time(5, 1), 30))


def option(kind, high, minutes, sure=True, night=False):
    return RouteOption(kind=kind, legs=[], start=at(8), end=at(8) + timedelta(minutes=minutes),
                       minutes=minutes, low=high, high=high, sure=sure, labels=["Night cab"] if night else [])


class ChooseTests(unittest.TestCase):
    def shown(self, *given):
        return [(route.kind, route.high) for route in choose(list(given))]

    def test_fewer_rides_remove_a_longer_chain(self):
        train = option("train", 500, 300)
        self.assertEqual(self.shown(train, option("train+flight", 500, 300)), [("train", 500)])
        self.assertEqual(self.shown(train, option("train+train+train", 600, 300), option("flight+train", 500, 400)),
                         [("train", 500)])
        self.assertEqual(self.shown(option("train+train", 500, 300), option("train+flight+train", 500, 300)),
                         [("train+train", 500)])
        for better in (option("train+flight", 499, 300), option("train+flight", 500, 299)):
            self.assertEqual(len(self.shown(train, better)), 2)
        # Not when the shorter one is less sure or needs a night cab
        for worse in (option("train", 500, 300, sure=False), option("train", 500, 300, night=True)):
            self.assertEqual(len(self.shown(worse, option("train+flight", 500, 300))), 2)
        # Nor between rides of equal number and another kind
        self.assertEqual(len(self.shown(train, option("flight", 500, 300))), 2)

    def test_cab_only_and_one_ride_never_remove_each_other(self):
        self.assertEqual(len(self.shown(option("cab", 100, 100), option("train", 900, 900))), 2)
        self.assertEqual(len(self.shown(option("train", 100, 100), option("cab", 900, 900))), 2)
        self.assertEqual(len(self.shown(option("cab", 100, 100), option("train+train", 900, 900))), 2)

    def test_six_kinds(self):
        given = [option("cab", 1000, 600), option("train", 100, 700, night=True), option("flight", 3000, 200),
                 option("train+flight", 800, 400), option("flight+train", 50, 650, sure=False),
                 option("train+train", 200, 800)]
        # Cheapest sure: train. Fastest: flight. Cheapest sure ride without a night cab: train+train.
        # Then the kinds left, sure first: train+flight, cab. The waiting list one does not fit.
        picked = choose(given)
        self.assertEqual([(route.kind, route.high) for route in picked],
                         [("train", 100), ("train+train", 200), ("train+flight", 800), ("cab", 1000), ("flight", 3000)])
        self.assertEqual([route.labels for route in picked],
                         [["Night cab", "Cheapest"], [], [], [], ["Fastest"]])

    def test_the_first_three_are_kept_over_two_of_a_kind(self):
        given = [option("train", 100, 500, night=True), option("train", 900, 100, night=True),
                 option("train", 500, 300), option("train", 200, 400, night=True)]
        self.assertEqual(self.shown(*given), [("train", 100), ("train", 500), ("train", 900)])

    def test_a_kind_already_shown_competes_with_the_rest(self):
        given = [option("train", 100, 900), option("train", 200, 850), option("flight", 900, 100),
                 option("flight", 800, 300), option("train+train", 50, 990), option("train+train", 60, 980)]
        # train+train and flight are in as cheapest and fastest, then train as a new kind (and the daytime pick is
        # train+train). Two places remain for the cheapest of the rest.
        self.assertEqual(self.shown(*given), [("train+train", 50), ("train+train", 60), ("train", 100),
                                              ("train", 200), ("flight", 900)])

    def test_waiting_list_never_removes_or_outranks_a_seat(self):
        seated, waiting = option("train", 900, 600), option("train", 500, 300, sure=False)
        shown = choose([seated, waiting])
        self.assertEqual([route.high for route in shown], [500, 900])
        self.assertEqual([route.labels for route in shown], [[], ["Cheapest", "Fastest"]])
        self.assertEqual(seated.labels, [])

    def test_night_trips_never_hide_the_day_ones(self):
        night = [option("train", 100 + i, 90 - i, night=True) for i in range(5)]
        day = [option("train", 900, 200), option("train", 950, 210)]
        shown = choose(night + day)
        self.assertEqual([(route.high, "Night cab" in route.labels) for route in shown],
                         [(100, True), (104, True), (900, False)])
        self.assertEqual([route.high for route in choose([option("train", 900, 200, night=True), option("train", 800, 100)])],
                         [800])  # a day route still removes a worse night one

    def test_unknown_price_never_first(self):
        shown = choose([option("train", None, 100), option("cab", 900, 600)])
        self.assertEqual([route.high for route in shown], [900, None])
        self.assertEqual([route.labels for route in shown], [["Cheapest"], ["Fastest"]])

    def test_two_of_a_kind_and_five_in_all(self):
        trains = [option("train", 100 + i, 900 - i) for i in range(6)]
        self.assertEqual(len(choose(trains)), 2)
        others = [option(kind, 100 + i, 900 - i) for kind in ("cab", "flight") for i in range(4)]
        self.assertEqual(len(choose(trains + others)), 5)
        self.assertEqual(choose([]), [])

    def test_random_inputs_keep_the_rules(self):
        random.seed(7)
        for _ in range(300):
            routes = [option(random.choice(["cab", "train", "flight"]),
                             random.choice([None, *range(1, 9)]), random.randint(1, 9),
                             random.random() < 0.7, random.random() < 0.4) for _ in range(random.randint(0, 14))]
            before = [route.model_dump() for route in routes]
            shown = choose(routes)
            self.assertEqual(before, [route.model_dump() for route in routes])
            self.check(routes, shown)

    def check(self, routes, shown):
        def facts(route):
            return (route.kind, 99 if route.high is None else route.high, route.minutes, route.sure,
                    "Night cab" in route.labels)

        def pointless(b):
            return any(a[0] == b[0] and a[1] <= b[1] and a[2] <= b[2] and (a[1], a[2]) != (b[1], b[2])
                       and not (b[3] and not a[3]) and not (a[4] and not b[4]) for a in map(facts, routes))

        good = [facts(route) for route in routes if not pointless(facts(route))]
        got = [facts(route) for route in shown]
        self.assertEqual([g[1:3] for g in got], sorted(g[1:3] for g in got))
        self.assertLessEqual(len(got), 5)
        left = list(good)
        for item in got:
            left.remove(item)  # only good routes, each no more often than given
        for kind in {g[0] for g in good}:
            mine = [g for g in got if g[0] == kind]
            self.assertIn(len(mine), (1, 2, 3))  # three only when all are first picks
            best = min((g for g in good if g[0] == kind), key=lambda g: (not g[3], g[1], g[2]))
            # The best of a kind is left out only when that kind got in as fastest or as the daytime one
            if best not in mine:
                fastest = min((g[2], g[1]) for g in good if g[3])
                day = min((g[1:3] for g in good if g[3] and g[0] != "cab" and not g[4]), default=None)
                self.assertTrue(any(g[3] and ((g[2], g[1]) == fastest or g[1:3] == day) for g in mine))
        if len(got) < 5:
            self.assertTrue(all(sum(g[0] == item[0] for g in got) >= 2 for item in left))
        seated = [g for g in good if g[3]]
        if seated:
            self.assertIn(min((g[2], g[1]) for g in seated), [(g[2], g[1]) for g in got if g[3]])
        if by_day := [g for g in seated if g[0] != "cab" and not g[4]]:
            self.assertIn(min(g[1:3] for g in by_day), [g[1:3] for g in got if g[3] and g[0] != "cab" and not g[4]])
        for label, key, pool in (("Cheapest", lambda g: (g[1], g[2]), [g for g in got if g[3] and g[1] < 99]),
                                 ("Fastest", lambda g: (g[2], g[1]), [g for g in got if g[3]])):
            marked = [facts(route) for route in shown if label in route.labels]
            self.assertEqual([key(g) for g in marked], [min(map(key, pool))] if pool else [])


if __name__ == "__main__":
    unittest.main()
