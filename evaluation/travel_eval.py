"""The separate checker for travel options: run invented maps and work every answer out again.

python -m evaluation.travel_eval [--seed N] [--maps N]

Nothing here uses the app's joining, costing, choosing or limits. The numbers below are written again from
PLAN.md, and everything is recalculated from each map's raw tables, so a mistake in the app cannot hide itself.
Every town, station, airport, train and flight is invented.
"""
import argparse
import math
import random
import re
import sys
from collections import Counter
from contextlib import ExitStack, contextmanager
from datetime import date, datetime, time, timedelta
from itertools import product
from threading import Lock, current_thread
from time import monotonic
from unittest.mock import patch

from agents.routes import Drive, distance
from providers.provider import ProviderError
from providers.railcore import Trains
from travel import network
from travel.models import ClassFare, Hub, Place, Service, TravelForm
from travel.run import find_routes
from travel.search import Spent

# From PLAN.md. Minutes unless the name says otherwise.
CAB_ONLY_MAX = 12 * 60
CAB_START = time(8, 0)
HUB_CAB_MAX = 6 * 60
HUB_REACH_KM = 200
CAB_SHARE_MAX = 0.70
CAB_DELAY = 0.20
SKIP_CAB_KM = 1
WALK_MINUTES_PER_KM = 15
WAIT = {"train": (45, 20), "flight": (120, 30)}  # before, after
NIGHT_START, NIGHT_END = time(23, 0), time(5, 0)
CAB_SMALL_SEATS, CAB_SMALL_RATE = 4, (12, 18)
CAB_BIG_SEATS, CAB_BIG_RATE = 6, (15, 22)
CAB_MINIMUM = (150, 250)
LONG_CAB_KM, LONG_CAB_BILLED_KM = 150, 250
FULL_FARE_AGE = 5
SAME_CITY_KM = 30
FLIGHT_MUST_SAVE, FLIGHT_KMH, FLIGHT_OVERHEAD, FAST_ROAD_KMH = 60, 700, 30, 60
SHOWN, PER_KIND = 5, 2
RAIL_REQUESTS, STATION_REQUESTS, FARE_REQUESTS, FLIGHT_REQUESTS = 6, 2, 2, 2
MAX_RIDES, CHANGE_KM, CHANGE_WAIT_MAX = 3, 60, 12 * 60
LATE = {"train": 90, "flight": 60}  # allowed for a ride running late when another follows
ROUGH_ROAD_FACTOR, ROUGH_ROAD_KMH = 1.35, 35

NOW = datetime(2030, 1, 1, 9, 0)
DAY = date(2030, 1, 15)
PLURAL = {"train": "Trains", "flight": "Flights"}
# The words each left-out message must carry, first match wins
REASONS = (
    ("connect", "did not connect"), ("unreserved", "no reserved class"), ("cancelled", "cancel"),
    ("unlocated", "could not be located"), ("class", "no seats in your class"), ("seats", "no seats"),
    ("road_to", "no road to"), ("road_from", "no road from"),
    ("cab_to", "cab to the"), ("cab_from", "cab from the"), ("share", "cabs cover"),
    ("late", "too late"), ("leave", "leaves before"), ("arrive", "arrives after"), ("night", "night cab"),
    ("hours", "maximum time"), ("unpriced", "price not known"), ("price", "maximum price"),
    ("long", "drive over"), ("road", "no road"),
)
GEOGRAPHY = {"road_to", "road_from", "cab_to", "cab_from", "share"}


# ---------------------------------------------------------------- the raw tables

def make(name, start=(20.0, 75.0), end=(20.0, 82.0), **tables):
    """One invented map. See World for what the tables hold."""
    return {"name": name, "start": start, "end": end, "stations": {}, "airports": {}, "new_stations": {},
            "timetable": [], "trains": {}, "flights": {}, "fares": {}, "drives": {}, "down": set(), "form": {},
            "now": NOW, "expect": {}, **tables}


def same_city(a, b):
    return distance(a[:2], b[:2]) < SAME_CITY_KM


class World:
    """The services find_routes asks, answered from one map's tables, with every call written down.

    stations: code -> (lat, lon, name); airports: code -> (lat, lon, name, large)
    trains: (from, to) asked -> [(number, "HH:MM", minutes, from, to, {class: (fare, status, text)}[, days])]
    flights: (from, to) -> [(number, "HH:MM", minutes, fare per person[, days])]
    fares: (number, from, to) -> {class: fare per person}, the fare table
    drives: (point, point) -> (km, minutes) or None for no road; points are "start", "end" or codes.
    A drive that is not listed is 1.25 times the straight line at 50 km/h. `days` are the days after the date
    of travel on which it runs; without them it runs every day. A train with no classes has no reserved class.
    """
    def __init__(self, raw):
        self.raw = raw
        self.form = TravelForm(start=Place(label="Fromtown", lat=raw["start"][0], lon=raw["start"][1], country="in"),
                               end=Place(label="Totown", lat=raw["end"][0], lon=raw["end"][1], country="in"),
                               **{"date": DAY, **raw["form"]})
        self.points = {"start": raw["start"], "end": raw["end"]}
        for table in ("stations", "airports", "new_stations"):
            self.points.update({code: row[:2] for code, row in raw[table].items()})
        self.names = {point: name for name, point in self.points.items()}
        assert len(self.names) == len(self.points), "two places of the map are on the same spot"
        self.calls = []  # ("train" | "flight", a, b, services or None when it failed)
        self.asks = []  # beside calls: day, batch, unreserved numbers, whether a path of that one ride was suggested
        self.lookups = []
        self.fares_asked = {}  # (number, from, to) -> the answer
        self.paths = []  # suggested since the last question
        self.requests = dict(trains=0, stations=0, flights=0, fares=0, roads=0)
        self.kept = 0  # as Sources has it: rail requests held back for the fare table
        self.lock = Lock()

    def left(self, kind):
        if kind == "flight":
            return FLIGHT_REQUESTS - self.requests["flights"]
        return RAIL_REQUESTS - self.kept - sum(self.requests[name] for name in ("trains", "stations", "fares"))

    def station_name(self, code):
        table = {**self.raw["stations"], **self.raw["new_stations"]}
        return table[code][2] if code in table else f"Unlisted {code}"

    def drive(self, x, y):
        if "roads" in self.raw["down"]:
            km = distance(self.points[x], self.points[y]) * ROUGH_ROAD_FACTOR
            return Drive(km, math.ceil(km * 60 / ROUGH_ROAD_KMH), True)
        for key in ((x, y), (y, x)):
            if key in self.raw["drives"]:
                row = self.raw["drives"][key]
                return None if row is None else Drive(row[0], row[1], False)
        km = distance(self.points[x], self.points[y]) * 1.25
        return Drive(km, math.ceil(km * 60 / 50), False)

    def within_cabs(self, path):
        """Whether the first and last cab are short enough. The real road counts where the rough one is too long."""
        for x, y in (("start", path.rides[0].start.code), (path.rides[-1].end.code, "end")):
            km = distance(self.points[x], self.points[y]) * ROUGH_ROAD_FACTOR
            if km * 60 / ROUGH_ROAD_KMH > HUB_CAB_MAX:
                real = self.drive(x, y)
                if real is None or real.minutes > HUB_CAB_MAX:
                    return False
        return True

    def asked(self, kind, a, b, day):
        """Write down one question and take its request. Returns where its answer goes."""
        table = self.raw["airports" if kind == "flight" else "stations"]
        table = {**table, **(self.raw["new_stations"] if kind == "train" else {})}

        def fits(ride):
            if ride.kind != kind:
                return False
            if kind == "flight":
                return (ride.start.code, ride.end.code) == (a, b)
            return all(same_city((hub.lat, hub.lon), table[code]) for hub, code in ((ride.start, a), (ride.end, b)))

        with self.lock:
            name = current_thread().name
            batch = name.rsplit("_", 1)[0] if name.startswith("ThreadPoolExecutor") else len(self.calls)
            whole = any(len(path.rides) == 1 and fits(path.rides[0]) for path in self.paths)
            if self.left(kind) <= 0:
                raise Spent
            self.requests[kind + "s"] += 1
            self.calls.append((kind, a, b, None))
            self.asks.append({"day": day, "batch": batch, "unreserved": [], "whole": whole})
            return len(self.calls) - 1

    def answered(self, place, found):
        self.calls[place] = (*self.calls[place][:3], found)

    def runs(self, row, length, day):
        return len(row) <= length or (day - DAY).days in row[length]

    # What find_routes calls

    def drives(self, sources, targets):
        self.requests["roads"] += 1
        if "roads" in self.raw["down"]:
            raise ProviderError("Geoapify", retryable=True, status=503)
        return [[self.drive(self.names[a.lat, a.lon], self.names[b.lat, b.lon]) for b in targets] for a in sources]

    def trains(self, a, b, day):
        place = self.asked("train", a, b, day)
        if "trains" in self.raw["down"]:
            raise ProviderError("RailCore", retryable=True, status=503)
        found, unreserved = [], []
        for row in self.raw["trains"].get((a, b), []):
            if not self.runs(row, 6, day):
                continue
            number, leaves, minutes, start, end, classes = row[:6]
            if not classes:
                unreserved.append(number)
                continue
            departure = datetime.combine(day, time.fromisoformat(leaves))
            fares = [ClassFare(code=code, fare=fare, status=status, text=words, updated=None)
                     for code, (fare, status, words) in classes.items()]
            found.append(Service(kind="train", number=number, name=f"Invented {number}", start_code=start,
                                 start_name=self.station_name(start), end_code=end, end_name=self.station_name(end),
                                 departure=departure, arrival=departure + timedelta(minutes=minutes), price=None,
                                 classes=fares, source="Invented", quoted_at=None))
        self.answered(place, found)
        self.asks[place]["unreserved"] = unreserved
        return Trains(found, unreserved)

    def station(self, code):
        with self.lock:
            if self.left("train") <= 0 or self.requests["stations"] >= STATION_REQUESTS:
                return None
            self.requests["stations"] += 1
        self.lookups.append(code)
        row = self.raw["new_stations"].get(code)
        return Hub("station", code, row[2], row[0], row[1]) if row else None

    def fare(self, number, a, b):
        key = number, a, b
        if key not in self.fares_asked:  # a remembered answer is free
            if self.left("train") + self.kept <= 0 or self.requests["fares"] >= FARE_REQUESTS:
                return None
            self.requests["fares"] += 1
            self.fares_asked[key] = self.raw["fares"].get(key, {})
        return self.fares_asked[key]

    def flights(self, a, b, day, adults, child_ages):
        place = self.asked("flight", a, b, day)
        if "flights" in self.raw["down"]:
            raise ProviderError("SerpApi", retryable=True, status=503)
        found, people = [], adults + len(child_ages)
        airports = self.raw["airports"]
        for row in self.raw["flights"].get((a, b), []):
            if not self.runs(row, 4, day):
                continue
            number, leaves, minutes, fare = row[:4]
            departure = datetime.combine(day, time.fromisoformat(leaves))
            found.append(Service(kind="flight", number=number, name=f"Invented {number}", start_code=a,
                                 start_name=airports[a][2], end_code=b, end_name=airports[b][2],
                                 departure=departure, arrival=departure + timedelta(minutes=minutes),
                                 price=None if fare is None else fare * people, source="Invented", quoted_at=None))
        self.answered(place, found)
        return found, 1


@contextmanager
def mapped(world):
    """Put the map's stations, airports and old trains where the app looks for them."""
    raw = world.raw
    stations = {code: list(row) for code, row in raw["stations"].items()}
    airports = {code: list(row[:3]) for code, row in raw["airports"].items()}
    stops = [tuple(train) for train in raw["timetable"]]

    class Recorded(network.Network):
        """The app's own guessing on this map's old data. What it suggests is noted."""
        seen = 0

        def suggest(self, *args, **kwargs):
            if self.seen != len(world.calls):
                world.paths, self.seen = [], len(world.calls)
            path = super().suggest(*args, **kwargs)
            if path and world.within_cabs(path):
                world.paths.append(path)
            return path

    invented = Recorded(stations, [(codes, 0) for codes in stops], airports, list(raw["flights"]))
    with ExitStack() as stack:
        stack.enter_context(patch("travel.network.network", lambda: invented))
        stack.enter_context(patch("travel.hubs.load", lambda: (stations, stops, {})))
        stack.enter_context(patch("travel.hubs.AIRPORTS", airports))
        stack.enter_context(patch("requests.sessions.Session.request", side_effect=AssertionError("network access")))
        yield


def run(raw):
    world = World(raw)
    with mapped(world):
        response = find_routes(world.form, raw["now"], world)
    return world, response


# ---------------------------------------------------------------- working it out again

def cab_price(km, people):
    cars = ([CAB_SMALL_RATE] if people <= CAB_SMALL_SEATS else [CAB_BIG_RATE] if people <= CAB_BIG_SEATS
            else [CAB_SMALL_RATE, CAB_BIG_RATE])
    low = high = 0
    for rate in cars:
        far = max(km, LONG_CAB_BILLED_KM) if km > LONG_CAB_KM else km
        low += math.ceil(round(max(CAB_MINIMUM[0], km * rate[0]), 6))
        high += math.ceil(round(max(CAB_MINIMUM[1], far * rate[1]), 6))
    return low, high


def road(drive, start_name, end_name, begin, people, delay=0.0):
    """A cab or walk leg as it should be. begin(minutes) gives its start."""
    walk = drive.km < SKIP_CAB_KM
    minutes = math.ceil(round(drive.km * WALK_MINUTES_PER_KM if walk else drive.minutes * (1 + delay), 6))
    low, high = (0, 0) if walk else cab_price(drive.km, people)
    start = begin(minutes)
    return dict(mode="walk" if walk else "cab", start_name=start_name, end_name=end_name, start=start,
                end=start + timedelta(minutes=minutes), minutes=minutes, km=drive.km, low=low, high=high,
                estimated=drive.modeled or not walk)


def at_night(leg):
    """Whether any moment of the leg is from NIGHT_START to NIGHT_END, both ends included."""
    begins = leg["start"].hour * 60 + leg["start"].minute
    night_starts, night_ends = NIGHT_START.hour * 60, NIGHT_END.hour * 60
    return begins >= night_starts or begins <= night_ends or begins + leg["minutes"] >= night_starts


def finished(form, kind, identity, legs, sure, extra, choices, rough):
    """(route, reasons it breaks what the traveler asked for)"""
    start, end = legs[0]["start"], legs[-1]["end"]
    minutes = int((end - start).total_seconds() // 60)
    low, high = (None if None in [leg[key] for leg in legs] else sum(leg[key] for leg in legs)
                 for key in ("low", "high"))
    night = any(leg["mode"] == "cab" and at_night(leg) for leg in legs)
    bad = set()
    if form.leave_after and start < datetime.combine(form.date, form.leave_after):
        bad.add("leave")
    if form.arrive_by and end > form.arrive_by:
        bad.add("arrive")
    if night and form.no_night_cabs:
        bad.add("night")
    if form.max_hours is not None and minutes > form.max_hours * 60:
        bad.add("hours")
    if form.max_price is not None:
        if high is None:
            bad.add("unpriced")
        elif high > form.max_price:
            bad.add("price")
    days = (end.date() - start.date()).days
    extra = extra | {label for label, true in (
        ("Night cab", night), ("Starts the evening before", start.date() < form.date),
        ("Arrives next day", days == 1), (f"Arrives {days} days later", days > 1),
        ("Rough road estimate", rough)) if true}
    route = dict(kind=kind, id=identity, legs=legs, start=start, end=end, minutes=minutes, low=low, high=high,
                 sure=sure, night=night, rides=len(choices), labels=extra, choices=choices)
    return route, bad


def cab_only(world, now):
    """(route or None, reasons)"""
    form, drive = world.form, world.drive("start", "end")
    if drive is None:
        return None, {"road"}
    if drive.minutes > CAB_ONLY_MAX:
        return None, {"long"}
    if now.second or now.microsecond:
        now = now.replace(second=0, microsecond=0) + timedelta(minutes=1)

    def begin(minutes):
        if form.leave_after:
            start = datetime.combine(form.date, form.leave_after)
        elif form.arrive_by:
            start = form.arrive_by - timedelta(minutes=minutes)
        else:
            start = datetime.combine(form.date, CAB_START)
        return now if start < now and now.date() == form.date else start

    leg = road(drive, form.start.label, form.end.label, begin, form.people)
    if leg["start"] < now:
        return None, {"late"}
    labels = set() if form.leave_after or form.arrive_by else {"Leave any time"}
    route, bad = finished(form, "cab", ("cab",), [leg], True, labels, [], drive.modeled)
    return (None, bad) if bad else (route, set())


def train_classes(form, service):
    """[(class, seats, total)] that may be shown, or the reason there is none. Ties are all kept."""
    if any(option.status == "TRAIN_CANCELLED" for option in service.classes):
        return "cancelled"
    needed = form.adults + sum(age >= FULL_FARE_AGE for age in form.child_ages)
    open_ones = []
    for option in service.classes:
        if option.status in ("NOT_AVAILABLE", "REGRET") or form.train_class not in (None, option.code):
            continue
        count = re.search(r"AVAILABLE\D*(\d+)", option.text)
        if option.status == "AVAILABLE":
            seats = "few" if count and int(count[1]) < needed else "yes"
        else:
            seats = {"RAC": "yes", "WAITLIST": "waiting"}.get(option.status, "unknown")
        rank = seats != "yes", option.fare is None, option.fare or 0
        open_ones.append((rank, option, seats, None if option.fare is None else option.fare * needed))
    if not open_ones:
        return "class" if form.train_class else "seats"
    best = min(row[0] for row in open_ones)
    return [row[1:] for row in open_ones if row[0] == best]


def seat_words(option):
    """How the page should say it: "AVAILABLE-0001" is one seat. Anything else stays as the service wrote it,
    and a train with no seat data says so."""
    digits = option.text.removeprefix("AVAILABLE-")
    if option.status != "AVAILABLE" or not digits.isdigit():
        return option.text or "Seats not known"
    return "1 seat available" if int(digits) == 1 else f"{int(digits)} seats available"


def key_of(service):
    return (service.kind, service.number, service.departure, service.arrival,
            service.start_code, service.end_code)


def fetched(world):
    """Every train and flight the app was given, once, with fares filled in from the fare table answers."""
    found = {}
    for _, _, _, services in world.calls:
        for service in services or []:
            table = world.fares_asked.get((service.number, service.start_code, service.end_code))
            if table and service.kind == "train" and all(c.fare is None for c in service.classes):
                service = service.model_copy(update={"classes": [
                    c.model_copy(update={"fare": table[c.code], "estimated": True}) if c.code in table else c
                    for c in service.classes]})
            found[key_of(service)] = service
    return list(found.values())


def ride_of(world, service):
    """(the ride, set of reasons it can never be taken)"""
    form = world.form
    ride = dict(service=service, kind=service.kind, start=service.start_code, end=service.end_code,
                number=service.number, departs=service.departure, arrives=service.arrival)
    if service.kind == "train":
        choice = train_classes(form, service)
        if choice == "cancelled":
            return None, {"cancelled"}
        known = {*world.raw["stations"], *(c for c in world.lookups if c in world.raw["new_stations"])}
        if not {ride["start"], ride["end"]} <= known:
            return None, {"unlocated"}
        if isinstance(choice, str):
            return None, {choice}
        low = high = choice[0][2]
        ride["sure"] = choice[0][1] == "yes"
        variants = []
        for option, seats, _ in choice:
            labels = {"waiting": {"Waiting list"}, "unknown": {"Seats not known"}, "yes": set()}.get(seats)
            if seats == "few":
                labels = {f"Only {int(re.search(r'AVAILABLE[^0-9]*([0-9]+)', option.text)[1])} seats left"}
            if option.status == "RAC":
                labels = {"RAC: shared berth"}
            variants.append((labels, option.code, seat_words(option), option.estimated))
    else:
        low = high = service.price
        ride["sure"], variants = True, [(set(), None, None, False)]
    ride["choices"] = variants
    ride["leg"] = dict(mode=service.kind, start_name=service.start_name, end_name=service.end_name,
                       start=service.departure, end=service.arrival,
                       minutes=int((service.arrival - service.departure).total_seconds() // 60),
                       km=None, low=low, high=high, estimated=variants[0][3])
    return ride, set()


def hub_drive(world, side, code):
    """The first or last cab. A hub over HUB_REACH_KM away in a straight line is never measured: no cab goes."""
    point = world.points[code]
    if distance(world.raw[side], point) > HUB_REACH_KM:
        km, minutes = rough_drive(world.raw[side], point)
        return Drive(km, minutes, True)
    return world.drive(*((side, code) if side == "start" else (code, side)))


def cab_km(drive):
    return drive.km if drive.km >= SKIP_CAB_KM else 0


def too_much_cab(world, km):
    direct = world.drive("start", "end")
    return direct is not None and km > direct.km * CAB_SHARE_MAX


def off_the_map(world, ride, sides=("start", "end")):
    """(drives, reasons) for the first cab, the last cab, or both."""
    drives, bad = [], set()
    for side in sides:
        way = "to" if side == "start" else "from"
        drive = hub_drive(world, side, ride["start" if side == "start" else "end"])
        drives.append(drive)
        if drive is None:
            bad.add(f"road_{way}")
        elif drive.km >= SKIP_CAB_KM and drive.minutes > HUB_CAB_MAX:
            bad.add(f"cab_{way}")
    return drives, bad


def first_cab(world, ride, drive):
    wait = WAIT[ride["kind"]][0]
    return road(drive, world.form.start.label, ride["leg"]["start_name"],
                lambda m: ride["departs"] - timedelta(minutes=wait + m), world.form.people, CAB_DELAY)


def last_cab(world, ride, drive):
    wait = WAIT[ride["kind"]][1]
    return road(drive, ride["leg"]["end_name"], world.form.end.label,
                lambda m: ride["arrives"] + timedelta(minutes=wait), world.form.people)


def change(world, first, then):
    """What lies between two rides: (cab leg or None, drive or None), or None when they do not connect."""
    if then["departs"] - first["arrives"] > timedelta(minutes=CHANGE_WAIT_MAX):
        return None
    if first["kind"] == then["kind"] == "train" and first["number"] == then["number"]:
        return None
    after = WAIT[first["kind"]][1]
    drive, leg, minutes = None, None, 0
    if first["end"] != then["start"]:
        drive = world.drive(first["end"], then["start"])
        if drive is None or drive.km > CHANGE_KM or drive.km >= SKIP_CAB_KM and drive.minutes > HUB_CAB_MAX:
            return None
        leg = road(drive, first["leg"]["end_name"], then["leg"]["start_name"],
                   lambda m: first["arrives"] + timedelta(minutes=after), world.form.people, CAB_DELAY)
        minutes = leg["minutes"]
    elif first["kind"] == "train":
        after = 0  # the next train is at the same station
    ready = first["arrives"] + timedelta(minutes=after + LATE[first["kind"]] + minutes + WAIT[then["kind"]][0])
    return None if ready > then["departs"] else (leg, drive)


def visits_twice(chain):
    """Whether the traveler comes back to a station or airport already left."""
    seen = [chain[0]["start"]]
    for ride in chain:
        for hub in (ride["start"], ride["end"]):
            if hub != seen[-1]:
                if hub in seen:
                    return True
                seen.append(hub)
    return False


def built(world, chain, first, links, last):
    """(route, reasons) from the rides, the first cab (leg, drive), the links between them and the last cab."""
    legs, drives = [first[0], chain[0]["leg"]], [first[1]]
    for ride, (leg, drive) in zip(chain[1:], links):
        if leg:
            legs.append(leg)
            drives.append(drive)
        legs.append(ride["leg"])
    legs.append(last[0])
    drives.append(last[1])
    longest = max(ride["leg"]["minutes"] for ride in chain)
    extra = {label for label, true in (
        ("Mostly by road", any(leg["mode"] == "cab" and leg["minutes"] > longest for leg in legs)),
        ("Separate tickets", len(chain) > 1)) if true}
    identity = tuple((ride["kind"], ride["number"], ride["departs"], ride["start"], ride["end"]) for ride in chain)
    route, bad = finished(world.form, "+".join(ride["kind"] for ride in chain), identity, legs,
                          all(ride["sure"] for ride in chain), extra, [ride["choices"] for ride in chain],
                          any(drive.modeled for drive in drives))
    if first[0]["start"] < world.raw["now"]:
        bad.add("late")
    if too_much_cab(world, sum(cab_km(drive) for drive in drives)):
        bad.add("share")
    return route, bad


def valid_routes(world, rides):
    """Every chain of 1 to 3 of these rides that the rules allow, by plain loops."""
    count = len(rides)
    firsts, lasts = [None] * count, [None] * count
    for i, ride in enumerate(rides):
        if ride["departs"].date() == world.form.date:
            (drive,), bad = off_the_map(world, ride, ["start"])
            firsts[i] = None if bad else (first_cab(world, ride, drive), drive)
        (drive,), bad = off_the_map(world, ride, ["end"])
        lasts[i] = None if bad else (last_cab(world, ride, drive), drive)
    links = [{} for _ in rides]
    for i in range(count):
        for j in range(count):
            if i != j and (link := change(world, rides[i], rides[j])) is not None:
                links[i][j] = link
    routes = []

    def offer(*places):
        chain = [rides[i] for i in places]
        if visits_twice(chain) or not lasts[places[-1]]:
            return
        between = [links[i][j] for i, j in zip(places, places[1:])]
        route, bad = built(world, chain, firsts[places[0]], between, lasts[places[-1]])
        if not bad:
            routes.append(route)

    for i in range(count):
        if not firsts[i] or firsts[i][0]["start"] < world.raw["now"]:
            continue
        offer(i)
        for j in links[i]:
            offer(i, j)
            if visits_twice([rides[i], rides[j]]):
                continue
            for k in links[j]:
                if k != i:
                    offer(i, j, k)
    return routes


def alone(world, ride):
    """Why cab, this ride, cab cannot be offered."""
    drives, bad = off_the_map(world, ride)
    if None in drives:
        return bad
    before, after = drives
    route, broken = built(world, [ride], (first_cab(world, ride, before), before), [],
                          (last_cab(world, ride, after), after))
    return bad | broken


def cheap(route):
    return (math.inf if route["high"] is None else route["high"]), route["minutes"]


def fast(route):
    return route["minutes"], (math.inf if route["high"] is None else route["high"])


def by_day(route):
    return not route["night"]


def dominates(a, b):
    """a is no worse in price, time, sureness and night cab, and either of the same kind and better in price or
    time, or with fewer rides (at least one)."""
    return (cheap(a)[0] <= cheap(b)[0] and a["minutes"] <= b["minutes"] and (a["sure"] or not b["sure"])
            and (by_day(a) or not by_day(b))
            and (1 <= a["rides"] < b["rides"] or a["kind"] == b["kind"] and cheap(a) != cheap(b)))


def unbeaten(routes):
    # A route that dominates another sorts before it, and domination carries over to what it dominates
    kept = []
    for route in sorted(routes, key=lambda r: (*cheap(r), r["rides"])):
        if not any(dominates(other, route) for other in kept):
            kept.append(route)
    return kept


def choose(kept, prefer=()):
    """The routes to show. Among exact ties any one is right, so those in `prefer` are taken first."""
    ranked = sorted(kept, key=lambda r: (not r["sure"], *cheap(r), r["id"] not in prefer))
    seated = [r for r in ranked if r["sure"]]
    quickest = sorted(seated, key=lambda r: (*fast(r), r["id"] not in prefer))[:1]
    day = [r for r in seated if r["kind"] != "cab" and by_day(r)][:1]
    picked = []
    for route in [*seated[:1], *quickest, *day]:
        if route not in picked:
            picked.append(route)
    for most in (1, PER_KIND):  # the best of each kind not shown yet, then the rest
        for route in ranked:
            if (len(picked) < SHOWN and route not in picked
                    and sum(r["kind"] == route["kind"] for r in picked) < most):
                picked.append(route)
    return picked


# ---------------------------------------------------------------- comparing

def describe(route):
    if not route["rides"]:
        return f"cab only (₹{route['high']}, {route['minutes']} min)"
    numbers = " + ".join(f"{ride[1]} {ride[3]}-{ride[4]} {ride[2]:%d %H:%M}" for ride in route["id"])
    return f"{route['kind']} {numbers} (₹{route['high']}, {route['minutes']} min)"


def same_route(shown, expected, where):
    """Differences between a returned route and the recalculated one."""
    errors = []
    for key in ("kind", "start", "end", "minutes", "low", "high", "sure"):
        if getattr(shown, key) != expected[key]:
            errors.append(f"{where}: {key} is {getattr(shown, key)}, should be {expected[key]}")
    if len(shown.legs) != len(expected["legs"]):
        return errors + [f"{where}: {len(shown.legs)} legs, should be {len(expected['legs'])}"]
    rides, used = iter(expected["choices"]), []
    for number, (leg, right) in enumerate(zip(shown.legs, expected["legs"]), 1):
        for key, value in right.items():
            got = getattr(leg, key)
            if got != value and not (key == "km" and None not in (got, value) and abs(got - value) < 1e-6):
                errors.append(f"{where}: leg {number} {key} is {got}, should be {value}")
        if right["mode"] not in ("train", "flight"):
            continue
        choices = next(rides)
        if right["mode"] == "train":
            details = " | ".join(leg.details)
            fits = [c for c in choices if c[1] in details and c[2] in details]
            if not fits:
                errors.append(f"{where}: details do not show class {choices[0][1]} and its status text")
            elif ("(estimate)" in details) != fits[0][3]:
                errors.append(f"{where}: an estimated fare is {'not ' * fits[0][3]}marked")
            choices = fits or choices
        used.append(choices)
    labels = set(shown.labels) - {"Cheapest", "Fastest"}
    allowed = [expected["labels"].union(*(c[0] for c in one)) for one in product(*used)]
    if labels not in allowed:
        errors.append(f"{where}: labels are {sorted(labels)}, should be {sorted(allowed[0])}")
    return errors


def joined_up(shown, form, where):
    """What must hold of any route whatever was fetched: no overlap, no jump, and the money adds up."""
    errors, legs = [], shown.legs
    if (legs[0].start_name, legs[-1].end_name) != (form.start.label, form.end.label):
        errors.append(f"{where}: does not go from the start to the end")
    for number, (first, then) in enumerate(zip(legs, legs[1:]), 2):
        if then.start < first.end:
            errors.append(f"{where}: leg {number} starts before the one before it ends")
        if then.start_name != first.end_name:
            errors.append(f"{where}: leg {number} does not start where the one before it ended")
    for leg in legs:
        if leg.end - leg.start != timedelta(minutes=leg.minutes):
            errors.append(f"{where}: a leg's minutes do not fit its times")
    for key in ("low", "high"):
        prices = [getattr(leg, key) for leg in legs]
        if getattr(shown, key) != (None if None in prices else sum(prices)):
            errors.append(f"{where}: the {key} money of the legs does not add up to {getattr(shown, key)}")
    return errors


def identify(shown, routes):
    if shown.kind == "cab":
        return next((r for r in routes if r["kind"] == "cab"), None)
    mains = [leg for leg in shown.legs if leg.mode in ("train", "flight")]

    def fits(route):
        rights = [leg for leg in route["legs"] if leg["mode"] in ("train", "flight")]
        return len(rights) == len(mains) and all(
            (leg.mode, leg.start, leg.start_name, leg.end_name)
            == (right["mode"], right["start"], right["start_name"], right["end_name"])
            and re.search(rf"(?<!\w){re.escape(ride[1])}(?!\w)", " ".join(leg.details))
            for leg, right, ride in zip(mains, rights, route["id"]))

    return next((r for r in routes if r["kind"] == shown.kind and fits(r)), None)


def check_left_out(rejected, lines):
    """Every rejected train, flight or cab is counted once, under a reason that is true of it."""
    errors, stated = [], {}
    for line in lines:
        found = re.fullmatch(r"(?:(\d+) (train|flight)s?|(Cab only)) left out: (.+)\.", line)
        reason = found and next((key for key, words in REASONS if words in found[4]), None)
        if not reason:
            errors.append(f"left_out line not understood: {line!r}")
            continue
        kind = "cab" if found[3] else found[2]
        stated[kind, reason] = stated.get((kind, reason), 0) + (1 if found[3] else int(found[1]))
    for kind in ("cab", "train", "flight"):
        items = [(identity, reasons) for identity, reasons in rejected.items() if identity[0] == kind]
        slots = [reason for (k, reason), count in stated.items() if k == kind for _ in range(count)]
        owner = {}

        def place(index, seen):
            for slot, reason in enumerate(slots):
                if reason in items[index][1] and slot not in seen:
                    seen.add(slot)
                    if slot not in owner or place(owner[slot], seen):
                        owner[slot] = index
                        return True
            return False

        matched = sum(place(i, set()) for i in range(len(items)))
        if not (matched == len(items) == len(slots)):
            truth = Counter("/".join(sorted(reasons)) for _, reasons in items)
            said = {reason: count for (k, reason), count in stated.items() if k == kind}
            errors.append(f"{kind} left-out counts wrong: said {said}, true reasons {dict(truth)}")
    return errors


def rough_drive(a, b):
    km = distance(a, b) * ROUGH_ROAD_FACTOR
    return km, math.ceil(km * 60 / ROUGH_ROAD_KMH)


def check_requests(world, response):
    """The limits, no question twice, and what may no longer be asked after an answer."""
    errors, raw = [], world.raw
    rail = sum(c[0] == "train" for c in world.calls) + len(world.lookups) + len(world.fares_asked)
    flights = sum(c[0] == "flight" for c in world.calls)
    for count, limit, what in ((rail, RAIL_REQUESTS, "rail requests"), (flights, FLIGHT_REQUESTS, "flight requests"),
                               (len(world.lookups), STATION_REQUESTS, "station lookups"),
                               (len(world.fares_asked), FARE_REQUESTS, "fare requests")):
        if count > limit:
            errors.append(f"{count} {what}, at most {limit}")
    questions = [(c[0], c[1], c[2], ask["day"]) for c, ask in zip(world.calls, world.asks)]
    for question, count in Counter(questions).items():
        if count > 1:
            errors.append(f"asked twice: {question[0]}s {question[1]}-{question[2]} on {question[3]}")
    table = {**raw["stations"], **raw["new_stations"]}
    direct = world.drive("start", "end")
    for place, ((kind, a, b, found), ask) in enumerate(zip(world.calls, world.asks)):
        later = list(zip(world.calls, world.asks))[place + 1:]
        if found is None and any(c[0] == kind and other["batch"] != ask["batch"] for c, other in later):
            errors.append(f"{kind}s asked again after the service failed")
        if kind == "train" and found == [] and not ask["unreserved"]:
            for (other, x, y, _), again in later:
                if (other == "train" and again["day"] == ask["day"] and same_city(table[a], table[x])
                        and same_city(table[b], table[y])):
                    errors.append(f"asked trains {x}-{y} after {a}-{b}, the same cities, had none that day")
        if kind == "flight" and direct is not None:
            start, end = raw["airports"][a][:2], raw["airports"][b][:2]
            cabs = distance(raw["start"], start) + distance(raw["end"], end)
            journey = (sum(WAIT["flight"]) + FLIGHT_OVERHEAD + distance(start, end) * 60 / FLIGHT_KMH
                       + cabs * 60 / FAST_ROAD_KMH)
            if direct.minutes - journey < FLIGHT_MUST_SAVE:
                errors.append(f"flights {a}-{b} asked although flying cannot save an hour")
    if len(world.lookups) != len(set(world.lookups)):
        errors.append("a station code was looked up twice")
    services = [s for c in world.calls if c[0] == "train" for s in c[3] or []]
    open_lookups = len(world.lookups) < STATION_REQUESTS and rail < RAIL_REQUESTS - 1
    for service in services:
        for code in (service.start_code, service.end_code):
            if (open_lookups and code not in raw["stations"] and code not in world.lookups
                    and not any(option.status == "TRAIN_CANCELLED" for option in service.classes)):
                errors.append(f"station {code} was never looked up")
    # Trains with a seat to book, their stations located and no fare, when no other train between
    # the same cities has a fare that would stand in for theirs
    known = {*raw["stations"], *(c for c in world.lookups if c in raw["new_stations"])}
    bookable = [s for s in services if {s.start_code, s.end_code} <= known and s.start_code != s.end_code
                and not isinstance(train_classes(world.form, s), str)]
    priced = [(table[s.start_code], table[s.end_code]) for s in bookable
              if any(c.fare is not None for c in s.classes)]
    unfared = [s for s in bookable if all(c.fare is None for c in s.classes)
               and not any(same_city(table[s.start_code], a) and same_city(table[s.end_code], b) for a, b in priced)]
    for key in world.fares_asked:
        if not any(key == (s.number, s.start_code, s.end_code) and all(c.fare is None for c in s.classes)
                   for s in services):
            errors.append(f"a fare was asked for {key}, which is not a train without a fare")
    if unfared and not world.fares_asked and rail < RAIL_REQUESTS:
        errors.append("a train has no fare, a request is left, and no fare estimate was asked")
    if response.requests != world.requests:
        errors.append(f"requests say {response.requests}, the calls made were {world.requests}")
    return errors + check_notes(world, response, rail, flights)


def check_notes(world, response, rail, flights):
    errors = []
    names = {code: row[2] for table in ("stations", "new_stations", "airports")
             for code, row in world.raw[table].items()}
    for kind in ("train", "flight"):
        asked = any(c[0] == kind for c in world.calls)
        failed = any(c[0] == kind and c[3] is None for c in world.calls)
        noted = any(note.startswith(f"{PLURAL[kind]} were not searched") for note in response.notes)
        if asked and noted:
            errors.append(f"{kind}s searched but noted as not")
        cut = any("each search has a limit" in note for note in response.notes)
        if not (asked or failed or noted or cut):
            errors.append(f"{kind}s not searched and not said")
    empty_trains, empty_flights = {}, set()
    for (kind, a, b, found), ask in zip(world.calls, world.asks):
        if found != [] or ask["unreserved"]:
            continue
        if kind == "train":
            note = f"No direct train was found from {names[a]} to {names[b]} on this date."
            empty_trains[note] = empty_trains.get(note) or ask["whole"]
        else:
            empty_flights.add(f"No flight was found from {names[a]} to {names[b]} on {ask['day']:%d %b %Y}.")
    said = {note for note in response.notes if note.startswith("No direct train was found")}
    errors += [f"said without an empty answer: {note}" for note in sorted(said - set(empty_trains))]
    errors += [f"not said: {note}" for note, whole in empty_trains.items() if whole and note not in said]
    said = {note for note in response.notes if note.startswith("No flight was found")}
    if said != empty_flights:
        errors.append(f"notes about missing flights are {sorted(said)}, should be {sorted(empty_flights)}")
    if any("each search has a limit" in note for note in response.notes):
        if rail < RAIL_REQUESTS - 1 and flights < FLIGHT_REQUESTS:
            errors.append("says a limit was reached, but requests are left")
    changes = any("+" in route.kind for route in response.options + response.unpriced)
    if changes != any("separate tickets" in note for note in response.notes):
        errors.append("the note about separate tickets is " + ("missing" if changes else "there without a change"))
    return errors


def check(world, response):
    """Every way the answer differs from what the raw tables give."""
    raw, form = world.raw, world.form
    routes, rejected = [], {}
    cab, reasons = cab_only(world, raw["now"])
    if cab:
        routes.append(cab)
    else:
        rejected["cab",] = reasons

    rides, never = [], []
    for service in fetched(world):
        ride, why = ride_of(world, service)
        if ride:
            rides.append(ride)
        else:
            never.append((service, why))
    chains = valid_routes(world, rides)
    routes += chains
    used = {(part[0], part[1], part[2]) for route in chains for part in route["id"]}

    # A train or flight is "a part" when no question that returned it was for a path of that one ride
    whole = {(c[0], s.number, s.departure) for c, ask in zip(world.calls, world.asks) if ask["whole"]
             for s in c[3] or []}

    def leave(service, reasons):
        identity = service.kind, service.number, service.departure
        if identity not in used:
            rejected.setdefault(identity, set()).update(reasons)

    for service, why in never:
        leave(service, why)
    for ride in rides:
        service = ride["service"]
        if ride["departs"].date() != form.date:
            leave(service, {"connect"})
            continue
        why = alone(world, ride)
        if why & GEOGRAPHY and (ride["kind"], ride["number"], ride["departs"]) not in whole:
            why = {"connect"}
        # A ride that could be offered alone would be in used, so there is always a reason here
        leave(service, why)
    for ask in world.asks:
        for number in ask["unreserved"]:
            rejected["train", number] = {"unreserved"}

    errors = []
    priced = [r for r in routes if r["high"] is not None]
    unpriced = [r for r in routes if r["high"] is None]
    kept, kept_unpriced = unbeaten(priced), sorted(unbeaten(unpriced), key=lambda r: r["minutes"])

    seen, mine = [], []
    for group, shown_list in (("option", response.options), ("unpriced", response.unpriced)):
        for place, shown in enumerate(shown_list, 1):
            where = f"{group} {place}"
            errors += joined_up(shown, form, where)
            expected = identify(shown, priced if group == "option" else unpriced)
            if expected is None:
                errors.append(f"{where}: a {shown.kind} route shown that is not valid")
                continue
            if expected["id"] in seen:
                errors.append(f"{where}: shown twice")
            seen.append(expected["id"])
            if group == "option":
                mine.append(expected)
            better = next((r for r in (kept if group == "option" else kept_unpriced)
                           if dominates(r, expected)), None)
            if better:
                errors.append(f"{where}: {describe(expected)} is shown although {describe(better)} is better")
            errors += same_route(shown, expected, f"{where} ({describe(expected)})")

    keys = [(math.inf if r.high is None else r.high, r.minutes) for r in response.options]
    if keys != sorted(keys):
        errors.append("options are not in order of price, then time")
    if [r.minutes for r in response.unpriced] != [r["minutes"] for r in kept_unpriced[:SHOWN]]:
        errors.append("unpriced routes are not the quickest unbeaten ones, in order of time")
    if len(response.options) > SHOWN:
        errors.append(f"{len(response.options)} options, at most {SHOWN}")

    right = choose(kept, {r["id"] for r in mine})
    wanted = Counter((r["sure"], *cheap(r)) for r in right)
    got = Counter((r["sure"], *cheap(r)) for r in mine)
    for key in wanted - got:
        missed = next(r for r in right if (r["sure"], *cheap(r)) == key)
        errors.append(f"missed: {describe(missed)}")
    for key in got - wanted:
        extra = next(r for r in mine if (r["sure"], *cheap(r)) == key)
        errors.append(f"should not be shown: {describe(extra)}")

    for label, order in (("Cheapest", cheap), ("Fastest", fast)):
        marked = [r for r in response.options if label in r.labels]
        best = min((order(r) for r in priced if r["sure"]), default=None)
        if best is None:
            if marked:
                errors.append(f"{label} marked though no sure route exists")
        elif len(marked) != 1:
            errors.append(f"{len(marked)} routes marked {label}")
        else:
            shown = identify(marked[0], priced)
            if not shown or not shown["sure"] or order(shown) != best:
                better = next(r for r in priced if r["sure"] and order(r) == best)
                errors.append(f"{label} is marked on the wrong route; {describe(better)} is")
    if any({"Cheapest", "Fastest"} & set(r.labels) for r in response.unpriced):
        errors.append("an unpriced route is marked Cheapest or Fastest")

    errors += check_left_out(rejected, response.left_out)
    for kind in ("train", "flight"):
        failed = any(c[0] == kind and c[3] is None for c in world.calls)
        said = any(line.startswith(f"{PLURAL[kind]} could not be checked") for line in response.missing)
        if failed != said:
            errors.append(f"{kind} failure {'not stated' if failed else 'stated but did not happen'}")
    if ("roads" in raw["down"]) != any("rough" in line for line in response.missing):
        errors.append("rough road estimates not stated correctly")
    status = "options" if response.options or response.unpriced else "nothing"
    if response.status != status:
        errors.append(f"status is {response.status}, should be {status}")
    if status == "nothing" and not any(note.startswith("To find a route") for note in response.notes):
        errors.append("nothing found, with no advice")
    errors += check_requests(world, response)
    errors += check_expected(world, response)
    return errors


def check_expected(world, response):
    """What a hand-written map is there to show. Without this a map could pass while testing nothing."""
    errors, expect = [], world.raw["expect"]
    text = " | ".join(response.left_out + response.missing + response.notes)
    for words in expect.get("says", []):
        if words not in text:
            errors.append(f"expected to say {words!r}")
    shown = response.options + response.unpriced
    kinds = {r.kind for r in shown}
    if "kinds" in expect and kinds != expect["kinds"]:
        errors.append(f"expected {sorted(expect['kinds'])}, got {sorted(kinds)}")
    for key, count in expect.get("requests", {}).items():
        if world.requests[key] != count:
            errors.append(f"expected {count} {key} requests, made {world.requests[key]}")
    labels = {label for r in shown for label in r.labels}
    for label in expect.get("labels", []):
        if label not in labels:
            errors.append(f"expected a route labelled {label!r}")
    return errors


# ---------------------------------------------------------------- hand-written maps

def seats(fare, count=40):
    return fare, "AVAILABLE", f"AVAILABLE-{count:04d}"


SLEEPER = {"SL": seats(450), "3A": seats(1200, 12)}
CANCELLED = {"SL": (400, "TRAIN_CANCELLED", "TRAIN CANCELLED"), "3A": seats(900)}
WAITING = {"SL": (420, "WAITLIST", "PQWL12/WL8"), "3A": (1100, "WAITLIST", "GNWL9/WL4")}
STATIONS = {"KVA": (20.01, 75.03, "Kovapur"), "MLN": (20.02, 82.02, "Melanur")}
AIRPORTS = {"XAA": (20.08, 75.1, "Kovapur Field", True), "XBB": (20.1, 82.12, "Melanur Field", True)}
FLIGHTS = {("XAA", "XBB"): [("QX101", "10:00", 100, 4100), ("QX202", "17:30", 105, 3500)]}


def rail(name, rows, **tables):
    """The usual two stations with these trains: (number, leaves, minutes, classes)."""
    tables = {"stations": STATIONS, "timetable": [("KVA", "MLN")] * 3, **tables}
    return make(name, trains={("KVA", "MLN"): [(n, t, m, "KVA", "MLN", c) for n, t, m, c in rows]}, **tables)


# A line of places, west to east: the start, two stations of one city, and an end too far to drive
HOME, MID, MID_TWO, COAST = (20.01, 75.03, "Homely"), (20.0, 79.0, "Midway"), (20.0, 79.05, "Midway Central"), (
    20.02, 90.02, "Coastal")
LINE = {"HOM": HOME, "MID": MID, "CST": COAST}
HOP = [("HOM", "MID"), ("MID", "CST")]


def rows(number, a, b, leaves, minutes, classes=SLEEPER, days=None):
    """One pair of the timetable table with one train on it."""
    row = (number, leaves, minutes, a, b, classes)
    return {(a, b): [row if days is None else (*row, days)]}


def line(name, trains, **tables):
    tables = {"end": (20.0, 90.0), "stations": LINE, "timetable": HOP * 3, **tables}
    merged = {}
    for one in trains:
        merged.update(one)
    return make(name, trains=merged, **tables)


def two_trains(name, leaves, classes=SLEEPER, days=None, **tables):
    """A 06:00 train that arrives at 10:00 and a second one leaving the same station."""
    return line(name, [rows("72001", "HOM", "MID", "06:00", 240),
                       rows("72002", "MID", "CST", leaves, 600, classes, days)], **tables)


def chain_maps():
    nothing = {"kinds": set(), "says": ["did not connect"]}
    both = {"kinds": {"train+train"}, "labels": ["Separate tickets"]}
    coast_field = {"XEE": (20.08, 90.1, "Coastal Field", True)}
    far = {"XMM": (20.05, 79.05, "Midway Field", True), **coast_field}
    hop = [("XMM", "XEE")]
    unseen = {"SL": (None, "", "")}
    many = {f"{side}{i}": (20.0 + 0.4 * i, lon, f"{side} {i}") for side, lon in (("P", 75.2), ("Q", 89.8))
            for i in range(4)}
    return [
        line("far airport reached by train", [rows("72011", "HOM", "MID", "06:00", 420)],
             stations={"HOM": HOME, "MID": MID}, timetable=HOP[:1] * 3, airports=far,
             flights={hop[0]: [("QX1", "18:00", 120, 5000)]},
             expect={"kinds": {"train+flight"}, "labels": ["Separate tickets"]}),
        line("feeder trains at both ends",
             [rows("72021", "HOM", "MID", "04:00", 300), rows("72022", "PTA", "CST", "20:00", 240)],
             stations={"HOM": HOME, "MID": MID, "PTA": (20.0, 87.0, "Portside"), "CST": COAST},
             timetable=[("HOM", "MID")] * 3 + [("PTA", "CST")] * 3,
             airports={"XMM": far["XMM"], "XPT": (20.05, 87.05, "Portside Field", True)},
             flights={("XMM", "XPT"): [("QX2", "15:00", 100, 4000)]},
             expect={"kinds": {"train+flight+train"}}),
        two_trains("change at the same station", "14:00", expect=both),
        line("change between two stations of a city",
             [rows("72031", "HOM", "MID", "06:00", 240), rows("72032", "MDC", "CST", "15:00", 600)],
             stations={**LINE, "MDC": MID_TWO}, timetable=[("HOM", "MID"), ("MDC", "CST")] * 3, expect=both),
        # Arrives 10:00, then 90 minutes for a late train and 45 before the next one
        two_trains("connection exactly at the limit", "12:15", expect=both),
        two_trains("connection one minute under", "12:14", expect=nothing),
        two_trains("feeder cancelled", "14:00", expect={"kinds": set(), "says": ["cancelled"]}) | {"trains": {
            **rows("72001", "HOM", "MID", "06:00", 240, CANCELLED), **rows("72002", "MID", "CST", "14:00", 600)}},
        line("feeder on a waiting list",
             [rows("72001", "HOM", "MID", "06:00", 240, WAITING), rows("72002", "MID", "CST", "14:00", 600)],
             expect={"kinds": {"train+train"}, "labels": ["Waiting list"]}),
        line("change after midnight",
             [rows("72041", "HOM", "MID", "18:00", 300), rows("72042", "MID", "CST", "02:00", 600)],
             expect={"kinds": {"train+train"}, "labels": ["Arrives next day"]}),
        line("next train only the next day",
             [rows("72051", "HOM", "MID", "09:00", 600), rows("72052", "MID", "CST", "05:00", 600, days={1})],
             expect={"kinds": {"train+train"}, "requests": {"trains": 2}}),
        line("direct train without seat data, estimate", [rows("72061", "HOM", "CST", "06:00", 900, unseen)],
             timetable=[("HOM", "CST")] * 3, fares={("72061", "HOM", "CST"): {"SL": 600}},
             expect={"kinds": {"train"}, "labels": ["Seats not known"], "requests": {"fares": 1}}),
        line("direct train without seat data, no estimate", [rows("72061", "HOM", "CST", "06:00", 900, unseen)],
             timetable=[("HOM", "CST")] * 3,
             expect={"kinds": {"train"}, "labels": ["Seats not known"], "requests": {"fares": 1}}),
        line("every class REGRET",
             [rows("72071", "HOM", "CST", "06:00", 900, {"SL": (400, "REGRET", "REGRET"),
                                                         "3A": (900, "REGRET", "REGRET")})],
             timetable=[("HOM", "CST")] * 3, expect={"kinds": set(), "says": ["no seats"]}),
        make("train requests used up", end=(20.0, 90.0), stations=many,
             timetable=[(f"P{i}", f"Q{j}") for i in range(4) for j in range(4)] * 3,
             expect={"kinds": set(), "says": ["has a limit"], "requests": {"trains": 6}}),
        line("flight service failing with a feeder found", [rows("72011", "HOM", "MID", "06:00", 420)],
             stations={"HOM": HOME, "MID": MID}, timetable=HOP[:1] * 3, airports=far,
             flights={hop[0]: [("QX1", "18:00", 120, 5000)]}, down={"flights"},
             expect={"says": ["Flights could not be checked"], "requests": {"flights": 1}}),
        # One train that halts at the middle station is not two trains
        line("the same train not split in two",
             [rows("72081", "HOM", "MID", "06:00", 240), rows("72081", "MID", "CST", "13:00", 600)],
             expect=nothing),
        line("an old train that no longer runs",
             [rows("72001", "HOM", "MID", "06:00", 240), rows("72002", "MID", "CST", "14:00", 600)],
             timetable=[("HOM", "CST")] * 5 + HOP * 2,
             expect={**both, "says": ["No direct train was found from Homely to Coastal"]}),
    ]


def hand_maps():
    usual = [("71001", "06:00", 660, SLEEPER), ("71002", "14:00", 600, {"2A": seats(1900), "SL": seats(520)})]
    hill = make(
        "hill town without a station", end=(24.0, 80.0),
        stations={"KVA": STATIONS["KVA"], "FOT": (23.4, 80.0, "Lower Foot")},
        timetable=[("KVA", "FOT")] * 3, trains={("KVA", "FOT"): [("71011", "07:30", 600, "KVA", "FOT", SLEEPER)]},
        expect={"kinds": {"train"}})
    two = make(
        "two stations in one city", stations={**STATIONS, "MLC": (20.1, 81.93, "Melanur Cantonment")},
        timetable=[("KVA", "MLN")] * 3 + [("KVA", "MLC")],
        trains={("KVA", "MLN"): [("71021", "06:00", 700, "KVA", "MLN", SLEEPER),
                                 ("71022", "09:00", 640, "KVA", "MLC", {"SL": seats(430)})]},
        expect={"requests": {"trains": 1}})
    elsewhere = make(
        "train arrives at another station", stations=STATIONS, timetable=[("KVA", "MLN")] * 3,
        new_stations={"NWH": (20.3, 81.8, "Melanur New Halt")},
        trains={("KVA", "MLN"): [("71031", "08:00", 650, "KVA", "NWH", SLEEPER)]},
        expect={"kinds": {"train"}, "requests": {"stations": 1}})
    unlisted = make(
        "unknown station code", stations=STATIONS, timetable=[("KVA", "MLN")] * 3,
        trains={("KVA", "MLN"): [("71041", "08:00", 650, "KVA", "ZZQ", SLEEPER),
                                 ("71042", "10:00", 650, "KVA", "MLN", SLEEPER)]},
        expect={"kinds": {"train"}, "says": ["could not be located"]})
    island = make(
        "no road, an island", airports=AIRPORTS, flights=FLIGHTS, drives={("start", "end"): None},
        expect={"kinds": {"flight"}, "says": ["no road"]})
    far_airports = make(
        "airports first judged by rough cab times", end=(20.0, 76.5),
        airports={"XPP": (20.0, 74.427, "Left Field", True), "XQQ": (20.0, 77.073, "Right Field", True)},
        flights={("XPP", "XQQ"): [("QX909", "12:00", 45, 3000)]},
        drives={("start", "end"): (500, 480), ("start", "XPP"): (70, 80), ("XQQ", "end"): (70, 80)},
        # Two 81 km rough cabs are over 70% of a rough direct road (212 km), but well inside the real one (500 km)
        expect={"kinds": {"cab", "flight"}, "requests": {"flights": 1}})
    return [
        rail("trains and flights", usual, airports=AIRPORTS, flights=FLIGHTS,
             expect={"kinds": {"train", "flight"}, "labels": ["Cheapest", "Fastest"],
                     "requests": {"trains": 1, "flights": 1}}),
        hill, two, elsewhere, unlisted, far_airports,
        rail("all trains cancelled", [("71051", "06:00", 660, CANCELLED), ("71052", "12:00", 660, CANCELLED)],
             expect={"kinds": set(), "says": ["cancelled", "To find a route"]}),
        rail("waiting list only", [("71061", "06:00", 660, WAITING)],
             expect={"kinds": {"train"}, "labels": ["Waiting list"]}),
        rail("too few seats for the group",
             [("71071", "06:00", 660, {"SL": seats(450, 3), "2A": (1900, "RAC", "RAC 7")}),
              ("71072", "12:00", 660, {"SL": seats(450, 4)})],
             form={"adults": 4, "child_ages": [3, 9]},
             expect={"labels": ["Only 4 seats left", "RAC: shared berth"]}),
        rail("unknown fares", [("71081", "06:00", 660, {"SL": (None, "AVAILABLE", "AVAILABLE-0009")}),
                               ("71082", "12:00", 600, SLEEPER)],
             airports=AIRPORTS, flights={("XAA", "XBB"): [("QX303", "11:00", 100, None)]},
             expect={"kinds": {"train", "flight"}}),
        island, *chain_maps(),
        make("very short trip", end=(20.05, 75.04), airports=AIRPORTS, stations=STATIONS,
             timetable=[("KVA", "MLN")], expect={"kinds": {"cab"}, "requests": {"trains": 0, "flights": 0}}),
        rail("very long drive", [("71091", "06:00", 1500, SLEEPER)], end=(20.0, 91.0),
             stations={"KVA": STATIONS["KVA"], "MLN": (20.02, 91.02, "Melanur")},
             expect={"kinds": {"train"}, "says": ["drive over 12 hours"], "labels": ["Arrives next day"]}),
        rail("night train", [("71101", "22:30", 600, SLEEPER)],
             expect={"labels": ["Arrives next day"]}),
        rail("train at 00:20", [("71111", "00:20", 600, SLEEPER)],
             expect={"labels": ["Night cab", "Starts the evening before"]}),
        make("first pair empty",
             stations={**STATIONS, "MLF": (20.0, 81.5, "Melanur Far Side")},
             timetable=[("KVA", "MLN")] * 3 + [("KVA", "MLF")],
             trains={("KVA", "MLF"): [("71121", "06:00", 600, "KVA", "MLF", SLEEPER)]},
             expect={"kinds": {"cab", "train"}, "requests": {"trains": 2}}, drives={("start", "end"): (870, 700)}),
        rail("train service failing", usual, airports=AIRPORTS, flights=FLIGHTS, down={"trains"},
             expect={"kinds": {"flight"}, "says": ["Trains could not be checked"], "requests": {"trains": 1}}),
        rail("flight service failing", usual, airports=AIRPORTS, flights=FLIGHTS, down={"flights"},
             expect={"kinds": {"train"}, "says": ["Flights could not be checked"], "requests": {"flights": 1}}),
        rail("road service down", usual, down={"roads"},
             expect={"labels": ["Rough road estimate"], "says": ["rough estimates"]}),
        rail("tight maximum price", usual, airports=AIRPORTS, flights=FLIGHTS, form={"max_price": 2000},
             expect={"kinds": {"train"}, "says": ["over your maximum price"]}),
        rail("tight maximum hours", usual, airports=AIRPORTS, flights=FLIGHTS, form={"max_hours": 9},
             expect={"kinds": {"flight"}, "says": ["over your maximum time"]}),
        rail("leave after noon", usual, airports=AIRPORTS, flights=FLIGHTS, form={"leave_after": time(12, 0)},
             expect={"says": ["leaves before your time"]}),
        rail("arrive by evening", usual, airports=AIRPORTS, flights=FLIGHTS,
             form={"arrive_by": datetime.combine(DAY, time(19, 0))}, expect={"says": ["arrives after your time"]}),
        rail("train class chosen", usual + [("71131", "18:00", 660, {"3A": seats(1300)})],
             form={"train_class": "SL"}, expect={"says": ["no seats in your class"]}),
        rail("no night cabs", usual + [("71141", "05:30", 660, SLEEPER)], form={"no_night_cabs": True},
             expect={"says": ["needs a night cab"]}),
    ]


# ---------------------------------------------------------------- random maps

def random_map(number, seed):
    rng = random.Random(f"{seed}/{number}")

    def near(point, low, high):
        # Drawn again when outside India's box: clamping would put two places on one spot.
        while True:
            angle, km = rng.uniform(0, 6.283), rng.uniform(low, high)
            lat = round(point[0] + km * math.sin(angle) / 111, 5)
            lon = round(point[1] + km * math.cos(angle) / 111, 5)
            if 6.1 <= lat <= 37.9 and 68.1 <= lon <= 97.9:
                return lat, lon

    start = (rng.uniform(12, 30), rng.uniform(73, 85))
    # In a relay map the two ends are rarely linked directly and the changes are mostly well timed
    relay = rng.random() < 0.75
    end = near(start, *rng.choice([(250, 700), (700, 1400)] if relay else [(20, 150), (250, 700), (700, 1400)]))
    stations, airports, new = {}, {}, {}
    sides = {"start": [], "end": []}
    fields = {"start": [], "end": []}
    for side, point, letter in (("start", start, "A"), ("end", end, "B")):
        for i in range(rng.choice([1, 1, 2]) if relay else rng.choice([1, 2, 2, 3, 3, 0])):
            code = f"S{letter}{i}"
            ranges = [(0.1, 0.8), (3, 40), (3, 40), (3, 40), (40, 190), (195, 240)]
            stations[code] = (*near(point, *rng.choice(ranges[1:4] if relay else ranges)),
                              f"Halt {code}")
            sides[side].append(code)
        for i in range(rng.choice([0, 1, 1, 2])):
            code = f"X{letter}{i}"
            airports[code] = (*near(point, 3, rng.choice([60, 180])), f"Field {code}", rng.random() < 0.6)
            fields[side].append(code)
        if rng.random() < 0.4:
            new[f"N{letter}"] = (*near(point, 3, 230), f"New Halt {letter}")

    # Middle cities, some with two stations and some with an airport, which may be far from both ends
    middles, hops = [], []
    for i in range(1 if relay else rng.choice([0, 1, 1, 2])):
        part = rng.uniform(0.25, 0.75)
        centre = near((start[0] + (end[0] - start[0]) * part, start[1] + (end[1] - start[1]) * part), 1, 60)
        codes = []
        for j in range(rng.choice([1, 1, 1, 2])):
            code = f"M{i}{j}"
            stations[code] = (*near(centre, 0.1, 15), f"Junction {code}")
            codes.append(code)
        middles.append(codes)
        if rng.random() < 0.4:
            airports[f"XM{i}"] = (*near(centre, 3, 40), f"Field XM{i}", True)
            hops.append(f"XM{i}")

    if not stations and not airports:
        stations["SA0"] = (*near(start, 3, 40), "Halt SA0")
        sides["start"].append("SA0")

    def classes(local=0.04):
        if rng.random() < local:
            return {}  # no reserved class
        if rng.random() < 0.05:
            return {code: (None, "", "") for code in ("SL", "3A")}  # no seat data loaded
        if rng.random() < 0.04:
            return {"SL": (400, "REGRET", "REGRET"), "3A": (900, "REGRET", "REGRET")}
        found = {}
        for code in rng.sample(["SL", "3A", "2A", "CC"], rng.randint(1, 3)):
            fare = rng.choice([None, *range(150, 2600, 50)]) if rng.random() < 0.2 else rng.randrange(150, 2600, 10)
            status = rng.choice(["AVAILABLE"] * 6 + ["RAC", "WAITLIST", "NOT_AVAILABLE", "REGRET"]
                                + (["TRAIN_CANCELLED"] if rng.random() < 0.3 else []))
            words = f"AVAILABLE-{rng.randint(1, 20):04d}" if status == "AVAILABLE" else f"{status} {code}"
            found[code] = fare, status, words
        return found

    def clock(first=0, last=24):
        return f"{rng.randrange(first, last):02d}:{rng.randrange(0, 60, 5):02d}"

    trains, flights, timetable, fares, serial = {}, {}, [], {}, 0

    def days():
        """Which days a train runs: nothing added means every day."""
        return () if rng.random() < 0.8 else (set(rng.sample([0, 1, 2], rng.randint(1, 2))),)

    hopping = [(a, m[0]) for a in sides["start"] for m in middles] + [(m[-1], b) for b in sides["end"] for m in middles]
    hopping += [(a[-1], b[0]) for a in middles for b in middles if a is not b]
    for a, b in hopping:
        timetable += [(a, b)] * (rng.choice([1, 3, 4]) if relay else rng.choice([0, 1, 3, 4]))
        rows_here = []
        for _ in range(rng.choice([2, 3, 4]) if relay else rng.choice([0, 2, 3, 5])):
            serial += 1
            if relay and rng.random() < 0.8:  # out in the morning, on in the evening
                into = b.startswith("M") and a.startswith("S")
                leaves, minutes = clock(4, 9) if into else clock(17, 22), rng.randrange(120, 360, 5)
            else:
                leaves, minutes = clock(), rng.randrange(90, 900, 5)
            rows_here.append((str(80000 + serial), leaves, minutes, a, b, classes(), *days()))
        trains[a, b] = rows_here
    for a in sides["start"]:
        for b in sides["end"]:
            timetable += [(a, b)] * (rng.choice([0, 0, 1]) if relay else rng.choice([0, 1, 3, 4]))
            rows = []
            for _ in range(rng.choice([0, 0, 0, 2]) if relay else rng.choice([0, 0, 2, 3, 6])):
                serial += 1
                ends = [a, b]
                if rng.random() < 0.3:
                    ends[1] = rng.choice(sides["end"] + [c for c in new if c == "NB"] + ["QQ9"] * (not new))
                if rng.random() < 0.15:
                    ends[0] = rng.choice(sides["start"] + [c for c in new if c == "NA"])
                rows.append((str(80000 + serial), clock(), rng.randrange(90, 2000, 5), *ends, classes(), *days()))
            trains[a, b] = rows
    air = [(a, b) for a in fields["start"] for b in fields["end"]]
    air += [(a, m) for a in fields["start"] for m in hops] + [(m, b) for m in hops for b in fields["end"]]
    for a, b in air:
        rows = []
        direct = relay and a in fields["start"] and b in fields["end"]
        for _ in range(rng.choice([0, 0, 1]) if direct else rng.choice([0, 1, 3, 6])):
            serial += 1
            fare = None if rng.random() < 0.1 else rng.randrange(1800, 9000, 100)
            rows.append((f"ZZ{serial}", clock(), rng.randrange(45, 240, 5), fare))
        flights[a, b] = rows
    for rows_here in trains.values():
        for row in rows_here:
            if row[5] and all(fare is None for fare, _, _ in row[5].values()) and rng.random() < 0.6:
                fares[row[0], row[3], row[4]] = {code: rng.randrange(150, 2000, 10) for code in row[5]}

    drives = {}
    for side in ("start", "end"):
        other = dict(start=start, end=end)[side]
        for table in (stations, airports, new):
            for code, row in table.items():
                if rng.random() < 0.35:
                    km = distance(other, row[:2]) * rng.uniform(1.05, 2.2)
                    drives[side, code] = (None if rng.random() < 0.15
                                          else (round(km, 3), math.ceil(km * 60 / rng.uniform(15, 55))))
    if rng.random() < 0.3:
        km = distance(start, end) * rng.uniform(1.05, 1.8)
        drives["start", "end"] = None if rng.random() < 0.25 else (round(km, 3), math.ceil(km * 60 / rng.uniform(25, 70)))

    form = {}
    if rng.random() < 0.5:
        form["adults"] = rng.randint(1, 6)
        form["child_ages"] = [rng.randint(2, 17) for _ in range(rng.randint(0, 9 - form["adults"]) % 4)]
    if rng.random() < 0.15:
        form["max_price"] = rng.randrange(1500, 40000, 500)
    if rng.random() < 0.15:
        form["max_hours"] = rng.randint(4, 40)
    if rng.random() < 0.12:
        form["leave_after"] = time(rng.randrange(20), 0)
    if rng.random() < 0.12:
        form["arrive_by"] = datetime.combine(DAY + timedelta(days=rng.randint(0, 2)), time(rng.randrange(24), 0))
    if rng.random() < 0.15:
        form["no_night_cabs"] = True
    if rng.random() < 0.12:
        form["train_class"] = rng.choice(["SL", "3A", "2A"])
    now = NOW
    if rng.random() < 0.08:
        now = datetime.combine(DAY, time(rng.randrange(24), rng.randrange(60), 30))
    down = {name for name in ("trains", "flights", "roads") if rng.random() < 0.05}
    return make(f"random {number} (seed {seed})", start, end, stations=stations, airports=airports,
                new_stations=new, timetable=timetable, trains=trains, flights=flights, fares=fares, drives=drives, form=form,
                now=now, down=down)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Recalculate travel options on invented maps.")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--maps", type=int, default=60, help="random maps, after the hand-written ones")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    began, failed, total = monotonic(), 0, 0
    routes, roads = 0, 0
    maps = hand_maps()
    total_hand = len(maps)
    maps += [random_map(i, args.seed) for i in range(1, args.maps + 1)]
    changing = 0
    for number, raw in enumerate(maps):
        total += 1
        try:
            world, response = run(raw)
            errors = check(world, response)
            count = len(response.options) + len(response.unpriced)
            routes += count
            changing += number >= total_hand and any("+" in r.kind for r in response.options + response.unpriced)
            roads = max(roads, world.requests["roads"])
            summary = (f"{count} shown, {world.requests['trains']} train and "
                       f"{world.requests['flights']} flight requests")
        except Exception as exc:  # a crash is a finding too, and the other maps still run
            errors, summary = [f"crashed: {type(exc).__name__}: {exc}"], "no answer"
        failed += bool(errors)
        print(f"{'FAIL' if errors else 'ok  '} {raw['name']}: {summary}")
        for error in errors:
            print(f"       {error}")
    print(f"\n{total} maps, {total - failed} passed, {failed} with errors; {routes} routes recalculated; "
          f"at most {roads} road requests in a run; {monotonic() - began:.1f} s")
    if args.maps:
        print(f"{changing} of {args.maps} random maps ({changing / args.maps:.0%}) showed a route with 2 or more rides")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
