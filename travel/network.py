"""Finds good paths on the train timetable: cabs, then up to MAX_RIDES trains and flights, then a cab.

Rounds as in RAPTOR, over every departure instead of every station, so waits, midnight and running days are exact.
A path is judged by price + worth * people * hours, for every worth in TIME_WORTH at once. Fares are guesses until
a live answer corrects the train run. Times inside are minutes from midnight of the travel date.
No rule stops leaving a train to board it again: that pays the base fare and penalty twice, so it is never best.
"""
import json
import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import cache, lru_cache
from threading import Lock
from typing import Literal

import numpy as np

from agents.routes import AIRPORTS, DATA, distance
from travel import hubs, limits
from travel.costs import berths, cab_cost, cancelled
from travel.models import ClassFare, Hub, Service

DAY = 24 * 60
HORIZON = 4 * DAY  # later times are not searched
RUN_DAYS = range(-3, 4)  # trains that started up to 3 days before or after the date can be boarded
BIG = 1e8  # keeps one run's costs below the ones before it in the running minimum
STRIDE = 1_000_000  # hub * STRIDE + time sorts departures by hub, then time
CHUNK = 4_000  # arrivals changed at once, to save memory
BLOCK = 30_000  # departures given their change at once, to save memory
CAB_SPLITS = (0.2, 0.5, 0.8)  # the first cab's part of the limit for all cabs, when the free search breaks it


@dataclass(frozen=True)
class Ride:
    kind: Literal["train", "flight"]
    start: Hub
    end: Hub
    departure: datetime
    arrival: datetime
    price: float  # for the whole group
    number: str = ""
    real: bool = False  # a live answer gave it


@dataclass(frozen=True)
class Path:
    rides: tuple[Ride, ...]
    price: float  # with the cabs


def _km(lat, lon, lats, lons):
    """agents.routes.distance over arrays."""
    lat, lon, lats, lons = map(np.radians, (lat, lon, lats, lons))
    value = np.sin((lats - lat) / 2) ** 2 + np.cos(lat) * np.cos(lats) * np.sin((lons - lon) / 2) ** 2
    return 12742 * np.arcsin(np.minimum(1, np.sqrt(value)))


@lru_cache(maxsize=None)
def _cab_table(people):
    reach = max(limits.HUB_REACH_KM * limits.ROUGH_ROAD_FACTOR, limits.CHANGE_KM)
    return np.array([sum(cab_cost(tenth / 10, people)) / 2 for tenth in range(int(reach * 10) + 2)])


def _up(minutes):
    return np.ceil(np.round(minutes, 6))


def _cab(km, people):
    """(price, minutes, minutes with traffic delay) of a road of this many km. A very short one is walked."""
    walk = km < limits.SKIP_CAB_KM
    price = np.where(walk, 0, _cab_table(people)[np.ceil(km * 10).astype(np.int32)])
    minutes = km * np.where(walk, limits.WALK_MINUTES_PER_KM, 60 / limits.ROUGH_ROAD_KMH)
    return price, _up(minutes), _up(np.where(walk, minutes, minutes * (1 + limits.CAB_DELAY)))


def _night(start, end):
    """Whether this time touches the night, both ends of it included."""
    begins = limits.NIGHT_START.hour * 60 + limits.NIGHT_START.minute - DAY
    ends = limits.NIGHT_END.hour * 60 + limits.NIGHT_END.minute
    return end >= np.ceil((start - ends) / DAY) * DAY + begins


def _by_group(groups, count):
    """(order, starts): order[starts[g]:starts[g + 1]] are the positions of group g."""
    order = np.argsort(groups, kind="stable")
    return order, np.searchsorted(groups[order], np.arange(count + 1))


def _slices(starts, sizes):
    """The positions starts[i] .. starts[i] + sizes[i] of every i, one after another."""
    return np.arange(sizes.sum()) - np.repeat(np.cumsum(sizes) - sizes - starts, sizes)


class Network:
    """Stations, airports and the timetable as flat arrays. trains holds rows as travel.hubs.load gives them."""

    def __init__(self, stations, trains, airports, routes):
        rows = [("station", code, point) for code, point in stations.items()]
        rows += [("airport", code, point) for code, point in airports.items()]
        self.hubs = [Hub(kind, code, point[2], point[0], point[1]) for kind, code, point in rows]
        self.index = {(hub.kind, hub.code): i for i, hub in enumerate(self.hubs)}
        self.routes = {frozenset(pair) for pair in routes}
        self.lat = np.array([hub.lat for hub in self.hubs], float)
        self.lon = np.array([hub.lon for hub in self.hubs], float)
        self.air = np.array([hub.kind == "airport" for hub in self.hubs], bool)
        self._set_trains(trains)
        self._set_flights()
        source, target, km = self._pairs()
        order, self.into = _by_group(target, len(self.hubs))
        self.source, self.road = source[order], km[order]  # both ways are listed, so this is also "out of"
        self.of = np.repeat(np.arange(len(self.hubs)), np.diff(self.into))  # the same pairs, by the hub listed

    def plan(self, form, direct_km, now, excluded_modes=frozenset()):
        """A search for one form. direct_km is the road from start to end, infinite when there is none."""
        return Plan(self, form, direct_km, now, excluded_modes)

    def _set_trains(self, trains):
        hub, arr, dep, train, self.trains = [], [], [], [], []
        for number, name, kind, days, codes, times in trains:
            known = [(self.index["station", code], times[2 * i], times[2 * i + 1])
                     for i, code in enumerate(codes.split()) if ("station", code) in self.index]
            if len(known) < 2:
                continue
            for where, arrival, departure in known:
                hub.append(where)
                arr.append(arrival)
                dep.append(departure)
                train.append(len(self.trains))
            self.trains.append((number, name, kind, days))
        self.stop = np.array(hub, np.int32)
        self.arr, self.dep = np.array(arr, np.int32), np.array(dep, np.int32)
        self.train = np.array(train, np.int32)
        self.days = np.array([row[3] for row in self.trains], np.int32)
        a, b = self.stop[:-1], self.stop[1:]
        step = _km(self.lat[a], self.lon[a], self.lat[b], self.lon[b]) * limits.TRACK_FACTOR
        step[self.train[:-1] != self.train[1:]] = 0
        self.km = np.concatenate(([0.0], np.cumsum(step)))[:len(hub)]  # only differences within a train are used

    def _set_flights(self):
        self.airports = np.flatnonzero(self.air)
        lat, lon = self.lat[self.airports], self.lon[self.airports]
        km = _km(lat[:, None], lon[:, None], lat, lon)
        codes = [self.hubs[i].code for i in self.airports]
        direct = np.array([[frozenset((a, b)) in self.routes for b in codes] for a in codes], bool)
        direct = direct.reshape(km.shape)
        extra_price, extra_minutes = limits.INDIRECT_FLIGHT
        fare = limits.FLIGHT_RUPEES + limits.FLIGHT_RUPEES_KM * km + np.where(direct, 0, extra_price)
        self.fare = np.where(km >= limits.MIN_FLIGHT_KM, fare, np.inf)  # a person
        self.air_minutes = km / limits.FLIGHT_KMH * 60 + limits.FLIGHT_OVERHEAD + np.where(direct, 0, extra_minutes)

    def _pairs(self):
        """(from, to, road km) for every two hubs a cab can change between, and each hub with itself."""
        reach = limits.CHANGE_KM / limits.ROUGH_ROAD_FACTOR
        by_lat = np.argsort(self.lat, kind="stable")
        lat = self.lat[by_lat]
        low = np.searchsorted(lat, self.lat - reach / 110)
        count = np.searchsorted(lat, self.lat + reach / 110, side="right") - low
        found = []
        for hubs_ in np.array_split(np.arange(len(self.hubs)), len(self.hubs) // 500 + 1):  # in parts, to save memory
            source = np.repeat(hubs_, count[hubs_])
            target = by_lat[_slices(low[hubs_], count[hubs_])]
            km = _km(self.lat[source], self.lon[source], self.lat[target], self.lon[target]) * limits.ROUGH_ROAD_FACTOR
            near = km <= limits.CHANGE_KM
            found.append((source[near], target[near], km[near]))
        return [np.concatenate(values) for values in zip(*found)]


class Plan:
    """The departures around one trip, and what live answers said about them.

    A run is one train on one day, or one flight. Its stops are consecutive events. A ride from event i to j costs
    (base + per_km * (km[j] - km[i])) * factor, and counts `risk` hours of the traveler's time extra.
    """

    def __init__(self, net, form, direct_km, now, excluded_modes):
        self.net, self.form, self.excluded = net, form, excluded_modes
        self.midnight = datetime.combine(form.date, datetime.min.time())
        self.earliest = self._minute(now)  # leaving home
        if form.leave_after:
            self.earliest = max(self.earliest, self._minute(datetime.combine(form.date, form.leave_after)))
        self.latest = self._minute(form.arrive_by) if form.arrive_by else math.inf
        self.rate = np.array(limits.TIME_WORTH, float) * form.people / 60  # rupees a minute, one per worth
        self.cap = limits.CAB_SHARE_MAX * direct_km  # km, all cabs together
        self.before = np.where(net.air, limits.FLIGHT_BEFORE, limits.TRAIN_BEFORE)
        self.after = np.where(net.air, limits.FLIGHT_AFTER, limits.TRAIN_AFTER)
        straight = [_km(place.lat, place.lon, net.lat, net.lon) for place in (form.start, form.end)]
        self.access, self.egress = (self._ends(km) for km in straight)
        self.out = {"start": set(), "end": set()}  # hubs ruled out
        self.checked = set()  # (run, start hub, end hub) a live answer gave
        self.run, self.arr, self.dep = (np.zeros(0, np.int32) for _ in range(3))
        self.hub, self.km = np.zeros(0, np.int64), np.zeros(0)  # hub * STRIDE does not fit in 32 bits
        self.flight, self.live, self.alive = (np.zeros(0, bool) for _ in range(3))
        self.base, self.per_km, self.factor, self.risk = (np.zeros(0) for _ in range(4))
        self.number, self.train = np.zeros(0, object), np.zeros(0, np.int64)
        apart = distance((form.start.lat, form.start.lon), (form.end.lat, form.end.lon))  # no road is shorter
        detour = 1.4 * max(direct_km, apart) + 200
        near = straight[0] + straight[1] <= detour  # hubs roughly on the way
        with _heavy:
            if "train" not in excluded_modes:
                self._add_trains(near)
            if "flight" not in excluded_modes:
                self._add_guesses(near, straight, detour)

    def _minute(self, moment):
        return math.ceil((moment - self.midnight).total_seconds() / 60)

    def _moment(self, minute):
        return self.midnight + timedelta(minutes=int(minute))

    def _ends(self, straight):
        """(road km, price, minutes, delayed) of the cab between a place and every hub. km is inf when too far.

        Rough roads are slow, so a rough time over HUB_CAB_MAX does not rule a hub out: rule_out does.
        """
        km = straight * limits.ROUGH_ROAD_FACTOR
        price, minutes, delayed = _cab(np.where(straight <= limits.HUB_REACH_KM, km, 0), self.form.people)
        usable = (straight <= limits.HUB_REACH_KM) & (km <= self.cap) & self._allowed(km)
        return np.where(usable, km, np.inf), price, minutes, delayed

    def _allowed(self, km):
        """Which roads the excluded modes leave."""
        allowed = np.ones(np.shape(km), bool)
        if "cab" in self.excluded:
            allowed &= km < limits.SKIP_CAB_KM
        if "walk" in self.excluded:
            allowed &= (km == 0) | (km >= limits.SKIP_CAB_KM)
        return allowed

    def _add(self, run, hub, arr, dep, km, **runs):
        """Append events, and one value of each per-run array for every new run (numbered from 0 in `run`)."""
        count, start = len(runs["base"]), len(self.base)
        self.run = np.concatenate((self.run, run + start))
        for name, values in (("hub", hub), ("arr", arr), ("dep", dep), ("km", km)):
            setattr(self, name, np.concatenate((getattr(self, name), values)).astype(getattr(self, name).dtype))
        defaults = dict(flight=False, live=False, alive=True, per_km=0.0, factor=1.0, risk=0.0, number="", train=-1)
        for name in ("base", *defaults):
            values = np.broadcast_to(np.asarray(runs.get(name, defaults.get(name)), getattr(self, name).dtype), count)
            setattr(self, name, np.concatenate((getattr(self, name), values)))

    def _add_trains(self, near):
        net, seats = self.net, berths(self.form)
        kinds = [row[2].casefold() for row in net.trains]
        fast = np.array([any(word.casefold() in kind for word in limits.FAST_TRAINS) for kind in kinds], bool)
        ordinary = np.array(limits.TRAIN_FARE) * limits.CLASS_FARE.get(self.form.train_class, 1)
        fare = np.where(fast[:, None], limits.FAST_TRAIN_FARE, ordinary) * seats if len(fast) else np.zeros((0, 2))
        numbers = np.array([row[0] for row in net.trains], object)
        on_way = np.flatnonzero(near[net.stop])
        for offset in RUN_DAYS:
            day = self.form.date + timedelta(days=offset)
            stops = on_way[(net.days[net.train[on_way]] & 1 << day.weekday()) != 0]
            arr, dep = net.arr[stops] + offset * DAY, net.dep[stops] + offset * DAY
            keep = (dep >= 0) & (arr <= HORIZON)
            stops, arr, dep = stops[keep], arr[keep], dep[keep]
            trains, run = np.unique(net.train[stops], return_inverse=True)
            self._add(run, net.stop[stops], arr, dep, net.km[stops], base=fare[trains, 0], per_km=fare[trains, 1],
                      number=numbers[trains], train=trains)

    def _add_guesses(self, near, straight, detour):
        net = self.net
        some = np.flatnonzero(near[net.airports])
        a, b = np.nonzero(np.isfinite(net.fare[np.ix_(some, some)]))
        a, b = some[a], some[b]
        # The whole flight must be on the way too, not only its two ends
        at, to = net.airports[a], net.airports[b]
        on_way = straight[0][at] + _km(net.lat[at], net.lon[at], net.lat[to], net.lon[to]) + straight[1][to] <= detour
        a, b = a[on_way], b[on_way]
        leaves = np.array([day * DAY + hour * 60 for day in range(3) for hour in limits.FLIGHT_GUESS_HOURS], float)
        dep = np.tile(leaves, len(a))
        a, b = np.repeat(a, len(leaves)), np.repeat(b, len(leaves))
        arr = dep + _up(net.air_minutes[a, b])
        self._add_pairs(net.airports[a], net.airports[b], dep, arr, base=net.fare[a, b] * self.form.people,
                        flight=True)

    def _add_pairs(self, start, end, dep, arr, **runs):
        """Runs of two stops each."""
        both = lambda x, y: np.column_stack((x, y)).ravel()  # noqa: E731
        self._add(np.repeat(np.arange(len(dep)), 2), both(start, end), both(dep, arr), both(dep, arr),
                  np.zeros(2 * len(dep)), **runs)

    def _events(self, run):
        return slice(*np.searchsorted(self.run, (run, run + 1)))

    # What live answers say

    def rule_out(self, side, hub):
        """No cab between this side ("start" or "end") of the trip and this hub."""
        if (i := self.net.index.get((hub.kind, hub.code))) is not None:
            self.out[side].add(i)

    def ban_flight(self, a, b):
        """No flight from airport a to airport b on any day."""
        self._drop_flights(a, b)

    def _drop_flights(self, a, b, day=None):
        ends = [self.net.index.get(("airport", hub.code)) for hub in (a, b)]
        if None in ends:
            return None
        first = np.searchsorted(self.run, np.arange(len(self.base)))
        runs = np.flatnonzero(self.flight)
        i = first[runs]
        hit = (self.hub[i] == ends[0]) & (self.hub[i + 1] == ends[1])
        if day is not None:
            hit &= self.dep[i] // DAY == (day - self.form.date).days
        self.alive[runs[hit]] = False
        return ends

    def fly(self, a, b, day, services):
        """Replace the guessed flights from a to b on this day with the live ones."""
        ends = self._drop_flights(a, b, day)
        if ends is None or not services:
            return
        dep = np.array([self._minute(s.departure) for s in services], float)
        arr = np.array([self._minute(s.arrival) for s in services], float)
        i, j = (np.flatnonzero(self.net.airports == end)[0] for end in ends)
        guess = self.net.fare[i, j] * self.form.people
        price = [s.price or (guess if np.isfinite(guess) else limits.FLIGHT_RUPEES * self.form.people)
                 for s in services]
        self._add_pairs(np.full(len(dep), ends[0]), np.full(len(dep), ends[1]), dep, arr, base=price, flight=True,
                        live=True, number=np.array([s.number for s in services], object))

    def _calls(self, x, y, day):
        """(run, i, j) of the trains boarded at hub x on this day that later call at hub y."""
        offset = (day - self.form.date).days
        ends = {}
        for j in np.flatnonzero(self.hub == y):
            ends[int(self.run[j])] = int(j)
        return [(run, int(i), ends[run]) for i in np.flatnonzero((self.hub == x) & (self.dep // DAY == offset))
                if (run := int(self.run[i])) in ends and ends[run] > i
                and self.alive[run] and not self.flight[run]]

    def _ride_of(self, service, start, end):
        """(run, i, j) of the run a live train is, by number and boarding day, or None.

        Two stops of a train can share a city, so the stations named win, then the departure time.
        """
        net, day = self.net, (service.departure.date() - self.form.date).days
        leaves, best = self._minute(service.departure), None
        for run in np.flatnonzero((self.number == service.number) & ~self.flight):
            events = np.arange(*self._events(run).indices(len(self.run)))
            apart = [_km(net.lat[hub], net.lon[hub], net.lat[self.hub[events]], net.lon[self.hub[events]])
                     for hub in (start, end)]
            for i in np.flatnonzero((apart[0] < limits.SAME_CITY_KM) & (self.dep[events] // DAY == day)):
                later = np.flatnonzero(apart[1][i + 1:] < limits.SAME_CITY_KM) + i + 1
                if not len(later):
                    continue
                j = later[apart[1][later].argmin()]
                found = (apart[0][i] + apart[1][j], abs(self.dep[events[i]] - leaves), int(run), int(events[i]),
                         int(events[j]))
                best = min(best or found, found)
        return best and best[2:]

    def learn(self, a, b, day, answers):
        """Take in the live trains from station a to station b on this day: [(service, price or None, sure)].

        price is for the group, None when the fare is not known. sure is True for a confirmed seat, False without
        one, None when no seat can be booked. A train is only ever removed when cancelled, or when the answer
        should have held it and did not.
        """
        net = self.net
        pairs, found = {(a.code, b.code)}, set()
        for service, price, sure in answers:
            pairs.add((service.start_code, service.end_code))
            start, end = (net.index.get(("station", code)) for code in (service.start_code, service.end_code))
            if start is None or end is None:
                continue
            ride = self._ride_of(service, start, end)
            if cancelled(service):
                if ride:
                    self.alive[ride[0]] = False
                continue
            dep, arr = self._minute(service.departure), self._minute(service.arrival)
            if ride is None:
                km = float(_km(net.lat[start], net.lon[start], net.lat[end], net.lon[end])) * limits.TRACK_FACTOR
                base, per_km = limits.TRAIN_FARE
                self._add_pairs([start], [end], np.array([dep]), np.array([arr]),
                                base=[price or (base + per_km * km) * berths(self.form)], live=True,
                                number=np.array([service.number], object))
                ride = len(self.base) - 1, len(self.run) - 2, len(self.run) - 1
            run, i, j = ride
            found.add(run)
            self.alive[run] = True
            self.dep[i], self.arr[j] = dep, arr
            self.dep[j] = max(self.dep[j], arr)
            guess = self.base[run] + self.per_km[run] * (self.km[j] - self.km[i])
            if price is not None:
                self.factor[run] = price / guess
            self.risk[run] = 24 if sure is None else 0 if sure else limits.SEAT_RISK_HOURS
            self.checked.add((run, int(self.hub[i]), int(self.hub[j])))
        numbers = {service.number for service, _, _ in answers}
        for x, y in pairs:
            x, y = net.index.get(("station", x)), net.index.get(("station", y))
            for run, _, _ in self._calls(x, y, day) if x is not None and y is not None else ():
                if run not in found and self.number[run] not in numbers and not self.live[run]:
                    self.alive[run] = False

    def between(self, a, b, day):
        """The timetable trains from the city of a to the city of b boarded on this day, with no fare."""
        net, offset = self.net, (day - self.form.date).days
        near = [_km(hub.lat, hub.lon, net.lat, net.lon) for hub in (a, b)]
        boards = np.flatnonzero((near[0][self.hub] < limits.SAME_CITY_KM) & (self.dep // DAY == offset))
        boards = boards[self.alive[self.run[boards]] & (self.train[self.run[boards]] >= 0)]
        services = []
        for run in dict.fromkeys(self.run[boards].tolist()):
            mine = boards[self.run[boards] == run]
            end = self._events(run).stop
            ends = np.arange(mine.min() + 1, end)
            ends = ends[near[1][self.hub[ends]] < limits.SAME_CITY_KM]
            if not len(ends):
                continue
            j = int(ends[near[1][self.hub[ends]].argmin()])
            mine = mine[mine < j]
            i = int(mine[near[0][self.hub[mine]].argmin()])
            start, stop = net.hubs[self.hub[i]], net.hubs[self.hub[j]]
            number, name, _, _ = net.trains[self.train[run]]
            services.append(Service(
                kind="train", number=number, name=name, start_code=start.code, start_name=start.name,
                end_code=stop.code, end_name=stop.name, departure=self._moment(self.dep[i]),
                arrival=self._moment(self.arr[j]), price=None, source="Timetable", quoted_at=None, link=limits.IRCTC,
                classes=[ClassFare(code="", fare=None, status="UNCHECKED", text="", updated=None)]))
        return sorted(services, key=lambda service: service.departure)

    # The search

    def paths(self, flights=True):
        """The best direct train first, then the best path for each TIME_WORTH, without duplicates.

        flights=False leaves out guessed flights, never live ones.
        """
        direct, best = self._best(flights)
        return list(dict.fromkeys(path for path in (direct, *best) if path))

    def _best(self, flights):
        """(best direct train, [best path for each TIME_WORTH]), each None when there is none."""
        with _heavy:
            return self._calculate(flights)

    def _calculate(self, flights):
        found = _Search(self, flights, self.cap, self.cap, limits.CHANGE_KM)
        wanted = [found.direct()] + [found.best(worth) for worth in range(len(self.rate))]
        if any(path and path[1] > self.cap for path in wanted):
            # shortcut: fixed shares of the cab limit can miss the very best path; split the bounds further if it matters
            splits = [_Search(self, flights, self.cap * share, self.cap * (1 - share), limits.SKIP_CAB_KM)
                      for share in CAB_SPLITS]
            for n, path in enumerate(wanted):
                if path and path[1] > self.cap:
                    others = [s.direct() if n == 0 else s.best(n - 1) for s in splits]
                    wanted[n] = min((o for o in others if o), key=lambda o: o[3][max(n - 1, 0)], default=None)
        # shortcut: max_hours only drops a finished path, so a dearer but quicker one can be missed. The high
        # TIME_WORTH values find quick paths; bound the search itself if that is not enough.
        longest = math.inf if self.form.max_hours is None else self.form.max_hours * 60
        direct, *best = [path[0] if path and path[2] <= longest else None for path in wanted]
        return direct, best


class _Search:
    """One search with a bound for the first cab, the last cab and the cabs between rides.

    Only finite costs are kept, as (events, values by worth and event), to save memory and time.
    """

    def __init__(self, plan, flights, first_km, last_km, change_km):
        self.plan, self.net, self.change_km = plan, plan.net, change_km
        use = plan.alive[plan.run] & (flights | ~plan.flight[plan.run] | plan.live[plan.run])
        events = np.flatnonzero(use)  # still in run order
        self.source = events  # each event's place in the plan
        self.run, self.hub = plan.run[events], plan.hub[events]
        self.arr, self.dep = plan.arr[events], plan.dep[events]
        self.rate = plan.rate
        factor = plan.factor[self.run]
        self.travelled = plan.per_km[self.run] * factor * plan.km[events]
        self.boarding = plan.base[self.run] * factor
        self.risk = plan.risk[self.run] * 60  # minutes of the traveler's time
        self.first_cab = self._cab_end(plan.access, first_km, "start")
        self.last_cab = self._cab_end(plan.egress, last_km, "end")
        self.labels, self.offs, self.ends = [], [], []  # ends: (score by worth and worth, event) of each round
        self.near = None  # the best single train into the destination's city
        if len(events):
            self._search()

    def _cab_end(self, cabs, bound, side):
        km, price, minutes, delayed = cabs
        usable = km <= bound
        usable[list(self.plan.out[side])] = False
        return km, usable, price, delayed if side == "start" else minutes

    def _leave(self, i):
        """When home is left to board event i first."""
        hub = self.hub[i]
        return self.dep[i] - self.plan.before[hub] - self.first_cab[3][hub]

    def _start(self, follows):
        km, usable, price, minutes = self.first_cab
        at = np.flatnonzero(follows & usable[self.hub] & (self.dep >= 0) & (self.dep < DAY))
        hub, leave = self.hub[at], self._leave(at)
        ok = leave >= self.plan.earliest
        if self.plan.form.no_night_cabs:
            ok &= (km[hub] < limits.SKIP_CAB_KM) | ~_night(leave, leave + minutes[hub])
        at, hub, leave = at[ok], hub[ok], leave[ok]
        return at, (price[hub] - self.rate[:, None] * leave)

    def _ride(self, at, label, wanted=None):
        """The cost of getting off at each event, boarding at the best earlier event of the same run.

        wanted marks the events whose cost is needed, all of them when None.
        """
        runs = np.zeros(len(self.starts) - 1, bool)
        runs[self.run[at]] = True
        if wanted is not None:
            some = np.zeros_like(runs)
            some[self.run[wanted]] = True
            runs &= some
        runs = np.flatnonzero(runs)
        rows = _slices(self.starts[runs], self.starts[runs + 1] - self.starts[runs])  # every event of those runs
        if not len(rows):
            return rows, np.zeros((len(self.rate), 0))
        here = np.full(len(self.run), -1)
        here[rows] = np.arange(len(rows))
        keep = here[at] >= 0
        at, put = at[keep], here[at[keep]]
        travelled, run = self.travelled[rows], self.run[rows]
        shift = np.cumsum(np.concatenate(([0], run[1:] != run[:-1]))) * BIG
        same = run[1:] == run[:-1]
        boards = self.boarding[at] - self.travelled[at]
        off = np.full((len(self.rate), len(rows)), np.inf)
        for c, rate in enumerate(self.rate):
            value = np.full(len(rows), BIG / 2)
            value[put] = np.minimum(label[c, keep] + boards + self.risk[at] * rate, BIG / 2)
            value -= shift
            np.minimum.accumulate(value, out=value)
            value = value[:-1] + shift[1:]
            value += travelled[1:]
            value[~same | (value > BIG / 4)] = np.inf
            off[c, 1:] = value
        some = np.isfinite(off[0])
        if wanted is not None:
            some &= wanted[rows]
        return rows[some], off[:, some]

    def _finishes(self):
        """(events a path can end at, what ending there adds to each worth's cost)."""
        km, usable, price, minutes = self.last_cab
        at = np.flatnonzero(usable[self.hub])
        hub = self.hub[at]
        left = self.arr[at] + self.plan.after[hub]
        home = left + minutes[hub]
        ok = home <= self.plan.latest
        if self.plan.form.no_night_cabs:
            ok &= (km[hub] < limits.SKIP_CAB_KM) | ~_night(left, home)
        at, hub, home = at[ok], hub[ok], home[ok]
        return at, price[hub] + self.rate[:, None] * home

    def _search(self):
        self.starts = np.concatenate(([0], np.flatnonzero(self.run[1:] != self.run[:-1]) + 1, [len(self.run)]))
        self.run = np.repeat(np.arange(len(self.starts) - 1), np.diff(self.starts))  # numbered without gaps
        follows = np.zeros(len(self.run), bool)
        follows[:-1] = self.run[1:] == self.run[:-1]
        ends, extra = self._finishes()
        ending = np.zeros(len(self.run), bool)
        ending[ends] = True
        # The events that can be boarded and that can also end the path
        last = np.full(len(self.starts) - 1, -1)
        np.maximum.at(last, self.run[ends], ends)
        to_end = follows & (np.arange(len(self.run)) < last[self.run])
        best = np.full(len(self.rate), np.inf)
        label = self._start(follows)
        for n in range(limits.MAX_RIDES):
            final = n + 1 == limits.MAX_RIDES
            at, off = self._ride(*label, ending if final else None)
            self.labels.append(label)
            self.offs.append(None if final else (at, off))
            place = np.minimum(np.searchsorted(ends, at), max(len(ends) - 1, 0))
            here = np.flatnonzero(ends[place] == at) if len(ends) else np.zeros(0, np.int64)
            if not len(here):
                self.ends.append((np.full((len(self.rate),) * 2, np.inf), np.zeros(len(self.rate), np.int64)))
            else:
                total = off[:, here] + extra[:, place[here]]
                winners = total.argmin(1)
                self.ends.append((total[:, winners], at[here][winners]))  # each winner's score for every worth
                best = np.minimum(best, total.min(1))
                if not n:
                    self._direct(at[here], total)
            if not final:
                # An arrival already as dear as the best whole path cannot be part of a better one
                use = (off + self.rate[:, None] * self.arr[at] < best[:, None]).any(0) & (self.arr[at] <= self.plan.latest)
                label = self._change(at[use], off[:, use], to_end if n + 2 == limits.MAX_RIDES else follows)

    def _direct(self, at, total):
        near = (self.last_cab[0][self.hub[at]] < limits.SAME_CITY_KM) & ~self.plan.flight[self.plan_run(at)]
        if near.any():
            at, total = at[near], total[:, near]
            i = int(total[0].argmin())
            self.near = int(at[i]), total[:, i]

    def _links(self, hub, others, road, arrive):
        """(cab price, when ready, night) from the arrivals `arrive` at others to hub, one per pair."""
        plan, air = self.plan, self.net.air
        price, _, minutes = _cab(road, plan.form.people)
        out = np.where((others == hub) & ~air[others], 0, plan.after[others])  # the next train is at the same station
        late = np.where(air[others], limits.LATE_FLIGHT, limits.LATE_TRAIN)
        ready = arrive + out + late + minutes + plan.before[hub]
        night = (road >= limits.SKIP_CAB_KM) & _night(arrive + out, arrive + out + minutes)
        return price, ready, night

    def _change(self, sources, off, boards):
        """(events, cost of boarding them) after one of these arrivals: the best one in the 12 hours before."""
        queries = np.flatnonzero(boards)
        if len(queries) and len(sources):
            arrive = self.arr[sources]
            queries = queries[(self.dep[queries] >= arrive.min())
                              & (self.dep[queries] <= arrive.max() + limits.CHANGE_WAIT_MAX)]
        if not len(queries) or not len(sources):
            return queries[:0], np.zeros((len(self.rate), 0))
        keys = self.hub[queries] * STRIDE + self.dep[queries]
        order = np.argsort(keys, kind="stable")
        queries, keys = queries[order], keys[order]
        label = np.empty((len(self.rate), len(queries)))
        start = 0
        while start < len(queries):
            # Whole hubs only, so that each block holds every departure its arrivals can reach
            stop = start + BLOCK
            if stop < len(queries):
                stop = int(np.searchsorted(keys, (keys[stop] // STRIDE + 1) * STRIDE))
            label[:, start:stop] = self._block(sources, off, keys[start:stop], self.hub[queries[start:stop]])
            start = stop
        found = np.flatnonzero(np.isfinite(label[0]))
        found = found[np.argsort(queries[found])]  # back in event order
        return queries[found], label[:, found]

    def _block(self, sources, off, keys, hubs_):
        """The cost of boarding each of these departures, sorted by hub and time."""
        net, plan = self.net, self.plan
        wanted = np.zeros(len(net.hubs), bool)
        wanted[hubs_] = True
        # Only the cab pairs that lead to a departure, listed by the hub they start from
        others = net.source
        keep = wanted[others] & ((net.road < self.change_km) | (others == net.of)) & plan._allowed(net.road)
        of, others, road = net.of[keep], others[keep], net.road[keep]
        first = np.searchsorted(of, np.arange(len(net.hubs) + 1))
        size = np.diff(first)
        # An arrival covers one stretch of the sorted departures: a table of stretches of each power of two
        count, width = len(keys), int(np.bincount(hubs_).max()).bit_length()
        table = np.full((len(self.rate), width, count), np.inf)
        flat = table.reshape(len(self.rate), -1)
        for chunk in range(0, len(sources), CHUNK):
            some = slice(chunk, chunk + CHUNK)
            hubs_of = self.hub[sources[some]]
            sizes = size[hubs_of]
            pair = _slices(first[hubs_of], sizes)
            row = np.repeat(np.arange(chunk, chunk + len(sizes)), sizes)
            event = sources[row]
            target, arrive = others[pair], self.arr[event]
            price, ready, night = self._links(target, self.hub[event], road[pair], arrive)
            until = arrive + limits.CHANGE_WAIT_MAX
            ok = ready <= until
            if plan.form.no_night_cabs:
                ok &= ~night
            ok = np.flatnonzero(ok)
            low = np.searchsorted(keys, target[ok] * STRIDE + ready[ok])
            high = np.searchsorted(keys, target[ok] * STRIDE + until[ok], side="right")
            covers = high > low
            ok, low, high = ok[covers], low[covers], high[covers]
            level = np.frexp(high - low)[1] - 1
            at, to = level * count + low, level * count + high - (1 << level)
            row, price = row[ok], price[ok]
            for c in range(len(self.rate)):
                value = off[c, row] + price
                np.minimum.at(flat[c], at, value)
                np.minimum.at(flat[c], to, value)
        for k in range(width - 1, 0, -1):
            half = 1 << k - 1
            np.minimum(table[:, k - 1], table[:, k], out=table[:, k - 1])
            np.minimum(table[:, k - 1, half:], table[:, k, :-half], out=table[:, k - 1, half:])
        return table[:, 0]

    def plan_run(self, events):
        """The plan's run of these events of the search, whose own numbers have no gaps."""
        return self.plan.run[self.source[events]]

    def best(self, worth):
        """(path, road km of its cabs, minutes from door to door, scores) for one TIME_WORTH, or None."""
        if not self.ends:
            return None
        n = min(range(len(self.ends)), key=lambda n: self.ends[n][0][worth, worth])  # ties go to fewer rides
        score, end = self.ends[n][0][:, worth], int(self.ends[n][1][worth])
        return self._path(n, end, worth, score) if np.isfinite(score[worth]) else None

    def direct(self):
        """The best single train that ends in the destination's city, as best() gives it."""
        return None if self.near is None else self._path(0, self.near[0], 0, self.near[1])

    def _path(self, n, end, c, score):
        """Walk back from arrival `end` of round n, repeating each minimum over the small slice it came from."""
        net, plan = self.net, self.plan
        hub = self.hub[end]
        km, _, price, minutes = self.last_cab
        cabs, fares = [(km[hub], price[hub])], []
        home = self.arr[end] + plan.after[hub] + minutes[hub]
        rides = []
        for k in range(n, -1, -1):
            at, label = self.labels[k]
            low, high = np.searchsorted(at, (self.starts[self.run[end]], end))
            boards = at[low:high]
            value = label[c, low:high] + self.boarding[boards] + self.risk[boards] * self.rate[c] - self.travelled[boards]
            i = int(boards[value.argmin()])
            run = int(self.plan_run(i))
            a, b = int(self.hub[i]), int(self.hub[end])
            fare = float(self.boarding[end] + self.travelled[end] - self.travelled[i])
            fares.append(fare)
            rides.append(Ride("flight" if plan.flight[run] else "train", net.hubs[a], net.hubs[b],
                              plan._moment(self.dep[i]), plan._moment(self.arr[end]), fare, plan.number[run],
                              bool(plan.live[run]) or (run, a, b) in plan.checked))
            if not k:
                break
            pairs = slice(net.into[a], net.into[a + 1])
            road = np.full(len(net.hubs), np.inf)
            road[net.source[pairs]] = net.road[pairs]
            road[(road >= self.change_km) | ~plan._allowed(road)] = np.inf
            road[a] = 0
            sources, off = self.offs[k - 1]
            near = np.flatnonzero(np.isfinite(road[self.hub[sources]]))
            sources, off = sources[near], off[c, near]
            through = road[self.hub[sources]]
            price, ready, night = self._links(a, self.hub[sources], through, self.arr[sources])
            ok = (ready <= self.dep[i]) & (self.dep[i] <= self.arr[sources] + limits.CHANGE_WAIT_MAX)
            if plan.form.no_night_cabs:
                ok &= ~night
            at = int(np.where(ok, off + price, np.inf).argmin())
            end = int(sources[at])
            cabs.append((through[at], price[at]))
        km, _, price, _ = self.first_cab
        cabs.append((km[a], price[a]))
        total = sum(fares) + sum(float(cost) for _, cost in cabs)
        driven = sum(float(km) for km, _ in cabs if km >= limits.SKIP_CAB_KM)
        return Path(tuple(reversed(rides)), total), driven, home - self._leave(i), score


_lock = Lock()
_heavy = Lock()  # one search calculation at a time, so two travelers cannot double the memory it takes


@cache
def _load():
    stations, trains, _ = hubs.load()
    routes = json.loads((DATA / "air_routes.json").read_text(encoding="utf-8"))
    return Network(stations, trains, AIRPORTS, routes)


def network():
    """The network of the real files, built once."""
    with _lock:
        return _load()
