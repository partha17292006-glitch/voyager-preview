"""Guesses good paths on old data: cabs, then up to MAX_RIDES trains and flights, then a cab.

Rounds as in RAPTOR. A path is judged by price + worth * people * hours. No path gets off a train to board the
same train again. Nothing here is shown as a timetable: the rides are only ideas to check live.
"""
import copy
import heapq
import json
import math
from collections import namedtuple
from dataclasses import dataclass
from functools import cache, lru_cache
from threading import Lock
from typing import Literal

import numpy as np

from agents.routes import AIRPORTS, DATA
from travel import limits
from travel.costs import cab_cost
from travel.models import Hub

NEVER = 1e9  # the cost of a hub that cannot be reached
APART = 1e10  # keeps one train's costs below the ones before it in the running minimum
KINDS = {"train": "station", "flight": "airport"}
TRIES = 24  # searches spent on finding the best path within the limit for all cabs together
# One round, by hub: the cost of departing, the best cost (a1), the old train that gave it (id1, -1 for none) and the best cost without
# that train (a2). board and stops are by stop: the cost of boarding there and of getting off there.
Round = namedtuple("Round", "depart board stops a1 id1 a2 flight real")


@dataclass(frozen=True)
class Ride:
    kind: Literal["train", "flight"]
    start: Hub
    end: Hub
    price: float  # for the whole group
    minutes: float
    real: bool = False


@dataclass(frozen=True)
class Path:
    rides: tuple[Ride, ...]
    price: float  # guesses, with the cabs
    minutes: float  # door to door, with cabs, changes and waits


def _km(lat, lon, lats, lons):
    """agents.routes.distance over arrays."""
    lat, lon, lats, lons = map(np.radians, (lat, lon, lats, lons))
    value = np.sin((lats - lat) / 2) ** 2 + np.cos(lat) * np.cos(lats) * np.sin((lons - lon) / 2) ** 2
    return 12742 * np.arcsin(np.minimum(1, np.sqrt(value)))


@lru_cache(maxsize=None)
def _cab_table(people):
    reach = max(limits.HUB_REACH_KM * limits.ROUGH_ROAD_FACTOR, limits.CHANGE_KM)
    return np.array([sum(cab_cost(tenth / 10, people)) / 2 for tenth in range(int(reach * 10) + 2)])


def _cab(km, people):
    """(price, minutes, minutes with traffic delay) of a road of this many km. A very short one is walked."""
    walk = km < limits.SKIP_CAB_KM
    price = np.where(walk, 0, _cab_table(people)[np.ceil(km * 10).astype(np.int32)])
    minutes = km * np.where(walk, limits.WALK_MINUTES_PER_KM, 60 / limits.ROUGH_ROAD_KMH)
    return price, minutes, np.where(walk, minutes, minutes * (1 + limits.CAB_DELAY))


def _first_min(values, starts):
    """The lowest value of each group and the first position holding it. No group may be empty."""
    low = np.minimum.reduceat(values, starts)
    at = np.flatnonzero(values == np.repeat(low, np.diff(np.append(starts, len(values)))))
    return low, at[np.searchsorted(at, starts)]


def _by_group(groups, count):
    """(order, starts): order[starts[g]:starts[g + 1]] are the positions of group g."""
    order = np.argsort(groups, kind="stable")
    return order, np.searchsorted(groups[order], np.arange(count + 1))


class Network:
    """Stations, airports and old trains as flat arrays. trains holds (stop codes in order, running minutes or 0)."""

    def __init__(self, stations, trains, airports, routes):
        rows = [("station", code, point) for code, point in stations.items()]
        rows += [("airport", code, point) for code, point in airports.items()]
        self.hubs = [Hub(kind, code, point[2], point[0], point[1]) for kind, code, point in rows]
        self.index = {(hub.kind, hub.code): i for i, hub in enumerate(self.hubs)}
        self.routes = {frozenset(pair) for pair in routes}
        self._links = {}
        self._set_points()
        self._set_trains(trains)
        self._set_flights()
        self._set_changes(self._pairs())

    def _set_points(self):
        self.lat = np.array([hub.lat for hub in self.hubs], float)
        self.lon = np.array([hub.lon for hub in self.hubs], float)
        self.air = np.array([hub.kind == "airport" for hub in self.hubs], bool)

    def _set_trains(self, trains):
        stops, train, minutes, line, lines = [], [], [], [], {}
        for codes, total in trains:
            known = [self.index["station", code] for code in codes if ("station", code) in self.index]
            if len(known) < 2:
                continue
            train += [len(minutes)] * len(known)
            line += [lines.setdefault(tuple(known), len(lines))] * len(known)
            stops += known
            minutes.append(total)
        self.stop = np.array(stops, np.int32)
        self.train = np.array(train, np.int32)
        self.line = np.array(line, np.int32)  # trains with the same stops, such as those of other weekdays, are one line
        self.first = np.searchsorted(self.train, np.arange(len(minutes)))
        a, b = self.stop[:-1], self.stop[1:]
        step = _km(self.lat[a], self.lon[a], self.lat[b], self.lon[b]) * limits.TRACK_FACTOR
        step[self.train[:-1] != self.train[1:]] = 0
        run = np.concatenate(([0.0], np.cumsum(step)))[:len(stops)]
        self.km = run - run[self.first][self.train]
        hours = np.array(minutes, float) / 60
        total = self.km[np.append(self.first[1:], len(stops)) - 1] if minutes else hours
        pace = np.where((hours > 0) & (total > 0), hours / np.maximum(total, 1e-9), 1 / limits.TRAIN_KMH)
        self.pace = pace[self.train]  # hours per km
        self.order, self.starts = _by_group(self.stop, len(self.hubs))
        self.called = np.flatnonzero(np.diff(self.starts))  # hubs some train calls at

    def _set_flights(self):
        self.airports = np.flatnonzero(self.air)
        lat, lon = self.lat[self.airports], self.lon[self.airports]
        km = _km(lat[:, None], lon[:, None], lat, lon)
        codes = [self.hubs[i].code for i in self.airports]
        direct = np.array([[frozenset((a, b)) in self.routes for b in codes] for a in codes], bool)
        direct = direct.reshape(km.shape)
        extra_price, extra_minutes = limits.INDIRECT_FLIGHT
        fare = limits.FLIGHT_RUPEES + limits.FLIGHT_RUPEES_KM * km + np.where(direct, 0, extra_price)
        self.fare = np.where(km >= limits.MIN_FLIGHT_KM, fare, NEVER)  # a person
        self.air_minutes = km / limits.FLIGHT_KMH * 60 + limits.FLIGHT_OVERHEAD + np.where(direct, 0, extra_minutes)

    def _pairs(self):
        """(from, to, road km) for every two hubs a cab can change between, and each hub with itself."""
        reach = limits.CHANGE_KM / limits.ROUGH_ROAD_FACTOR
        by_lat = np.argsort(self.lat, kind="stable")
        lat = self.lat[by_lat]
        low = np.searchsorted(lat, self.lat - reach / 110)
        count = np.searchsorted(lat, self.lat + reach / 110, side="right") - low
        found = []
        for hubs in np.array_split(np.arange(len(self.hubs)), len(self.hubs) // 500 + 1):  # in parts, to save memory
            size = count[hubs]
            source = np.repeat(hubs, size)
            target = by_lat[np.arange(size.sum()) - np.repeat(np.cumsum(size) - size - low[hubs], size)]
            km = _km(self.lat[source], self.lon[source], self.lat[target], self.lon[target]) * limits.ROUGH_ROAD_FACTOR
            near = km <= limits.CHANGE_KM
            found.append((source[near], target[near], km[near]))
        return [np.concatenate(values) for values in zip(*found)]

    def _set_changes(self, pairs):
        source, target, km = pairs
        order, self.into = _by_group(target, len(self.hubs))
        self.source, self.target, self.road = (values[order] for values in (source, target, km))

    def with_hubs(self, extra):
        """A copy that also knows these hubs, such as a station only the live service named."""
        new = [hub for hub in dict.fromkeys(extra) if (hub.kind, hub.code) not in self.index]
        if not new:
            return self
        net = copy.copy(self)
        net.hubs = self.hubs + new
        net.index = self.index | {(hub.kind, hub.code): len(self.hubs) + i for i, hub in enumerate(new)}
        net._set_points()
        net.starts = np.append(self.starts, [self.starts[-1]] * len(new))
        net._set_flights()
        source, target, road = [self.source], [self.target], [self.road]
        for i in range(len(self.hubs), len(net.hubs)):
            km = _km(net.lat[i], net.lon[i], net.lat, net.lon) * limits.ROUGH_ROAD_FACTOR
            near = np.flatnonzero(km <= limits.CHANGE_KM)
            old = near[near < len(self.hubs)]  # pairs of two new hubs come once from each side
            source += [np.full(len(near), i), old]
            target += [near, np.full(len(old), i)]
            road += [km[near], km[old]]
        net._set_changes([np.concatenate(values) for values in (source, target, road)])
        return net

    def links(self, start, end):
        """How many old trains call in the city of hub start and later in the city of hub end."""
        key = start.lat, start.lon, end.lat, end.lon
        if key not in self._links:
            near = [(_km(hub.lat, hub.lon, self.lat, self.lon) < limits.SAME_CITY_KM)[self.stop] for hub in (start, end)]
            found = 0
            if len(self.first):
                at = np.arange(len(self.stop))
                first = np.minimum.reduceat(np.where(near[0], at, len(at)), self.first)
                last = np.maximum.reduceat(np.where(near[1], at, -1), self.first)
                found = int((first < last).sum())
            self._links[key] = found
        return self._links[key]

    def suggest(self, start, end, people, worth, banned=frozenset(), absent=frozenset(), real=(),
                guess=("train", "flight"), learned=(), road=None, far=frozenset()):
        if not guess and not real or not self.hubs and not real:
            return None
        net = self.with_hubs([hub for ride in real for hub in (ride.start, ride.end)])
        return _Search(net, start, end, people, worth, banned, absent, tuple(real), guess, learned, road, far).best()


class _Search:
    def __init__(self, net, start, end, people, worth, banned, absent, real, guess, learned, road, far):
        self.net, self.people, self.real, self.guess = net, people, real, guess
        self.rate = worth * people  # rupees per hour of the group
        if road is None:
            road = _km(start.lat, start.lon, end.lat, end.lon) * limits.ROUGH_ROAD_FACTOR
        self.cabs = limits.CAB_SHARE_MAX * road  # km, all cabs together
        self.access, self.egress = (self._ends(place, [code for side, *code in far if side == name])
                                    for name, place in (("start", start), ("end", end)))
        self.ride_after = np.where(net.air, limits.FLIGHT_AFTER, limits.TRAIN_AFTER)
        self.board = np.where(net.air, limits.FLIGHT_BEFORE, limits.TRAIN_BEFORE) + limits.WAIT_GUESS
        self._set_changes()
        self.dearer, self.pace = np.ones(len(net.stop)), net.pace.copy()
        if "train" in guess:
            self._set_learned(learned)
        self.per_km = people * limits.TRAIN_RUPEES_KM * self.dearer + self.rate * self.pace  # train cost per km
        bans = set(banned) | {("train", a, b) for a, b in absent}
        bans |= {(ride.kind, ride.start.code, ride.end.code) for ride in real}
        hubs = {(ride.kind, hub.code): hub for ride in real for hub in (ride.start, ride.end)}
        self.excluded, self.redo, self.dead = {}, [], None
        if "train" in guess:
            self._set_train_bans(bans, hubs)
            self._set_absent(absent)
        if "flight" in guess:
            self._set_flight_cost(bans)

    def cost(self, price, minutes):
        return price + self.rate * minutes / 60

    def _ends(self, place, far):
        """(road km, price, minutes, delayed) of the cab between a place and every hub. km is inf when too far.

        Rough roads are slow, so a rough time over the limit for a cab does not rule a hub out: far does.
        """
        net = self.net
        straight = _km(place.lat, place.lon, net.lat, net.lon)
        km = straight * limits.ROUGH_ROAD_FACTOR
        price, minutes, delayed = _cab(np.where(straight <= limits.HUB_REACH_KM, km, 0), self.people)
        usable = (straight <= limits.HUB_REACH_KM) & (km <= self.cabs)
        usable[[net.index[key] for code in far if (key := tuple(code)) in net.index]] = False
        return np.where(usable, km, np.inf), price, minutes, delayed

    def _set_changes(self):
        net = self.net
        same = net.source == net.target
        price, _, road = _cab(net.road, self.people)
        after = np.where(same & ~net.air[net.source], 0, self.ride_after[net.source])
        late = np.where(net.air[net.source], limits.LATE_FLIGHT, limits.LATE_TRAIN)
        self.change_price = np.where(same, 0, price)
        self.change_minutes = after + late + np.where(same, 0, road) + self.board[net.target]
        self.change_cost = self.cost(self.change_price, self.change_minutes)

    def _within(self, hubs, hub):
        """Which of these hubs are in the same city as a hub."""
        return _km(hub.lat, hub.lon, self.net.lat[hubs], self.net.lon[hubs]) < limits.SAME_CITY_KM

    def _set_train_bans(self, bans, hubs):
        """For each stop at a banned end: which boarding hubs it may not use, and the trains to redo for it."""
        net, everywhere = self.net, np.arange(len(self.net.hubs))
        pairs, ends = [], {}
        for kind, a, b in bans:
            found = [hubs.get((kind, code)) for code in (a, b)]
            found = [hub or (net.hubs[net.index[KINDS[kind], code]] if (KINDS[kind], code) in net.index else None)
                     for hub, code in zip(found, (a, b))]
            if kind != "train" or None in found:
                continue
            for i in np.flatnonzero(self._within(everywhere, found[1]) & ~net.air):
                ends.setdefault(int(i), []).append(len(pairs))
            pairs.append(self._within(everywhere, found[0]))
        groups = {}
        for hub, which in ends.items():
            groups.setdefault(tuple(sorted(which)), []).append(hub)
        for which, members in groups.items():
            excluded = np.logical_or.reduce([pairs[n] for n in which])
            self.excluded.update(dict.fromkeys(members, excluded))
            at = np.isin(net.stop, members)
            if at.any():
                some = np.flatnonzero(np.isin(net.train, net.train[at]))
                self.redo.append((some, at[some], excluded))

    def _running(self, a, b):
        """Every stop of the trains that run from the city of station a to the city of station b, or None."""
        net, at = self.net, np.arange(len(self.net.stop))
        found = [net.index.get(("station", code)) for code in (a, b)]
        if None in found or not len(at):
            return None
        start, end = (self._within(np.arange(len(net.hubs)), net.hubs[i])[net.stop] for i in found)
        boarded = np.minimum.reduceat(np.where(start, at, len(at)), net.first)
        left = np.maximum.reduceat(np.where(end, at, -1), net.first)
        return (boarded < left)[net.train]

    def _set_absent(self, absent):
        for a, b in absent:
            if (dead := self._running(a, b)) is not None:
                self.dead = dead if self.dead is None else self.dead | dead

    def _set_learned(self, learned):
        slower = np.ones(len(self.pace))
        for a, b, price, minutes in learned:
            if (stops := self._running(a, b)) is not None:
                self.dearer[stops] = np.maximum(self.dearer[stops], price)
                slower[stops] = np.maximum(slower[stops], minutes)
        self.pace *= slower

    def _set_flight_cost(self, bans):
        net = self.net
        self.air_cost = self.cost(net.fare * self.people, net.air_minutes)
        self.air_cost[net.fare >= NEVER] = np.inf
        place = {net.hubs[i].code: n for n, i in enumerate(net.airports)}
        for kind, a, b in bans:
            if kind == "flight" and a in place and b in place:
                self.air_cost[place[a], place[b]] = np.inf

    def _pass(self, board, some):
        """The cost of getting off at each stop, boarding at the best earlier stop of the same train."""
        net = self.net
        train, fare = net.train[some], self.per_km[some] * net.km[some]
        apart = train * APART
        low = np.minimum.accumulate(np.minimum(board, NEVER) - fare - apart)
        off = np.full(len(train), np.inf)
        same = train[1:] == train[:-1]
        off[1:][same] = (low[:-1] + apart[1:] + fare[1:])[same]
        off[off > NEVER / 2] = np.inf
        return off

    def _trains(self, depart, did, other):
        """(cost of boarding, cost of getting off) by stop. A train that led to a hub is not boarded there again."""
        net = self.net
        board = depart[net.stop]
        if did is not None:
            board = np.where(did[net.stop] == net.line, other[net.stop], board)
        if self.dead is not None:
            board[self.dead] = np.inf
        stops = self._pass(board, slice(None))
        for some, at, excluded in self.redo:
            stops[some[at]] = self._pass(np.where(excluded[net.stop[some]], np.inf, board[some]), some)[at]
        return board, stops

    def _ride(self, depart, did, other, more):
        """One more ride from these hubs. more says that another round follows, so a2 is needed."""
        net, count = self.net, len(self.net.hubs)
        train, flight, real = (np.full(count, np.inf) for _ in range(3))
        board = stops = None
        called = net.called if "train" in self.guess else net.called[:0]
        if len(called):
            board, stops = self._trains(depart, did, other)
            by_hub, starts = stops[net.order], net.starts[called]
            train[called], at = _first_min(by_hub, starts)
        if "flight" in self.guess and len(net.airports):
            flight[net.airports] = (depart[net.airports][:, None] + self.air_cost).min(0)
        for ride in self.real:
            a, b = (net.index[hub.kind, hub.code] for hub in (ride.start, ride.end))
            real[b] = min(real[b], depart[a] + self.cost(ride.price, ride.minutes))
        rest = np.minimum(flight, real)
        a1, id1, a2 = np.minimum(train, rest), np.full(count, -1), np.full(count, np.inf)
        if len(called):
            best = net.line[net.order[at]]
            id1[called] = np.where(train[called] < rest[called], best, -1)
            if more:
                sizes = np.diff(np.append(starts, len(by_hub)))
                train[called] = np.minimum.reduceat(
                    np.where(net.line[net.order] == np.repeat(best, sizes), np.inf, by_hub), starts)
                a2 = np.where(id1 >= 0, np.minimum(train, rest), np.inf)
        return Round(depart, board, stops, a1, id1, a2, flight, real)

    def _change(self, last, limit):
        """(depart, did, other) by hub after a change: the cost, the train behind it and the cost without it."""
        net = self.net
        cost = np.where((net.source == net.target) | (net.road < limit), self.change_cost, np.inf)
        first = last.a1[net.source] + cost
        depart, at = _first_min(first, net.into[:-1])
        did, before = last.id1[net.source[at]], last.id1[net.source]
        same = (before >= 0) & (did[net.target] == before)
        if not same.any():
            return depart, None, None
        other = np.minimum.reduceat(np.where(same, last.a2[net.source] + cost, first), net.into[:-1])
        return depart, did, other

    def _search(self, box):
        """The cheapest path with each cab shorter than its bound in box: first, last, first change, second change."""
        km, price, _, delayed = self.access
        first = self.cost(price, delayed + self.board)
        depart = np.where(km < box[0], first, np.inf), None, None
        km, price, minutes, _ = self.egress
        last = np.where(km < box[1], self.cost(price, minutes + self.ride_after), np.inf)
        rounds, best = [], (np.inf, 0, 0)
        for n in range(limits.MAX_RIDES):
            if n:
                depart = self._change(rounds[-1], box[1 + n])
            rounds.append(self._ride(*depart, n + 1 < limits.MAX_RIDES))
            total = rounds[-1].a1 + last
            hub = int(total.argmin())
            if total[hub] < best[0]:
                best = float(total[hub]), n, hub
        return self._path(rounds, box, *best[1:]) if best[0] < np.inf else None

    def _last_ride(self, labels, hub, barred):
        """(the hub boarded at, the ride, its old train or -1) reaching a hub in one round without the barred train."""
        net, second = self.net, barred >= 0 and labels.id1[hub] == barred
        cost = (labels.a2 if second else labels.a1)[hub]
        if labels.flight[hub] == cost:
            b = int(np.searchsorted(net.airports, hub))
            a = int((labels.depart[net.airports] + self.air_cost[:, b]).argmin())
            u = int(net.airports[a])
            return u, Ride("flight", net.hubs[u], net.hubs[hub], float(net.fare[a, b]) * self.people,
                           float(net.air_minutes[a, b])), -1
        for ride in self.real:
            u, v = (net.index[h.kind, h.code] for h in (ride.start, ride.end))
            if v == hub and labels.depart[u] + self.cost(ride.price, ride.minutes) == cost:
                return u, Ride(ride.kind, ride.start, ride.end, ride.price, ride.minutes, True), -1
        return self._last_train(labels, hub, barred if second else -1)

    def _last_train(self, labels, hub, barred):
        net = self.net
        calls = net.order[net.starts[hub]:net.starts[hub + 1]]
        calls = calls[net.line[calls] != barred]
        j = int(calls[labels.stops[calls].argmin()])
        i = int(net.first[net.train[j]])
        board = labels.board[i:j] - self.per_km[i:j] * net.km[i:j]
        if hub in self.excluded:
            board[self.excluded[hub][net.stop[i:j]]] = np.inf
        i += int(board.argmin())
        km, u = float(net.km[j] - net.km[i]), int(net.stop[i])
        price = self.people * limits.TRAIN_RUPEES_KM * km * float(self.dearer[j])
        ride = Ride("train", net.hubs[u], net.hubs[hub], price, km * float(self.pace[j]) * 60)
        return u, ride, int(net.line[j])

    def _path(self, rounds, box, n, hub):
        """(path, the road km of its cabs in the order of box, 0 where there is none)."""
        net, cabs = self.net, [0.0, float(self.egress[0][hub]), 0.0, 0.0]
        price = self._cab_price(cabs[1])
        minutes = float(self.egress[2][hub] + self.ride_after[hub])
        rides, train = [], -1
        for k in range(n, -1, -1):
            u, ride, train = self._last_ride(rounds[k], hub, train)
            rides.append(ride)
            price, minutes = price + ride.price, minutes + ride.minutes
            if not k:
                break
            a, b = net.into[u], net.into[u + 1]
            cost = np.where((net.source[a:b] == u) | (net.road[a:b] < box[1 + k]), self.change_cost[a:b], np.inf)
            last, source = rounds[k - 1], net.source[a:b]
            reach = last.a1[source]
            if train >= 0:
                reach = np.where(last.id1[source] == train, last.a2[source], reach)
            e = a + int((reach + cost).argmin())
            hub = int(net.source[e])
            if hub != u:
                cabs[1 + k] = float(net.road[e])
                price += self._cab_price(cabs[1 + k])
            minutes += float(self.change_minutes[e])
        cabs[0] = float(self.access[0][u])
        price += self._cab_price(cabs[0])
        minutes += float(self.access[3][u] + self.board[u])
        return Path(tuple(reversed(rides)), price, minutes), cabs

    def _cab_price(self, km):
        return 0.0 if km < limits.SKIP_CAB_KM else sum(cab_cost(km, self.people)) / 2

    def best(self):
        """The cheapest path whose cabs together are within the limit.

        Each search only bounds single cabs. A path that is over the total by some km is split: a path within the limit
        has at least one cab that is shorter than the same cab of this one by an equal share of those km, or more.
        So searching once under each of those bounds misses nothing.
        After TRIES searches the total is shared out in fixed parts instead, which may miss the very best.
        """
        heap, seen, tries = [], set(), 0

        def push(box):
            nonlocal tries
            if box in seen:
                return
            seen.add(box)
            tries += 1
            if found := self._search(box):
                path, cabs = found
                heapq.heappush(heap, (self.cost(path.price, path.minutes), tries, box, path, cabs))

        push((np.inf,) * 4)
        while heap and tries < TRIES:
            *_, box, path, cabs = heapq.heappop(heap)
            over = sum(cabs) - self.cabs
            if over <= 0:
                return path
            share = over / sum(km > 0 for km in cabs)
            for i, km in enumerate(cabs):
                if km and km >= share:
                    push(box[:i] + (math.nextafter(km - share, np.inf),) + box[i + 1:])
        for share in (0.2, 0.5, 0.8) if heap else ():
            # A bound of 0 for a change keeps only the same station or airport.
            push((math.nextafter(self.cabs * share, np.inf), math.nextafter(self.cabs * (1 - share), np.inf), 0, 0))
        return next((path for *_, path, cabs in sorted(heap) if sum(cabs) <= self.cabs), None)


_lock = Lock()


@cache
def _load():
    data = json.loads((DATA / "rail_hubs.json").read_text(encoding="utf-8"))
    routes = json.loads((DATA / "air_routes.json").read_text(encoding="utf-8"))
    trains = ((train.split(), minutes) for train, minutes in zip(data["trains"], data["minutes"]))
    return Network(data["stations"], trains, AIRPORTS, routes)


def network():
    """The network of the real files, built once."""
    with _lock:
        return _load()


def suggest(start, end, people, worth, banned=frozenset(), absent=frozenset(), real=(),
            guess=("train", "flight"), learned=(), road=None, far=frozenset()) -> Path | None:
    """The best path by price + worth * people * hours, or None. start and end have .lat and .lon.

    banned holds (kind, start code, end code). absent holds (start code, end code) of train pairs that had no train
    that day: no old train running between those cities is used. real holds Rides with real prices and times, which
    are always allowed. guess names the kinds of ride that may be guessed. learned holds (start code, end code, price
    factor, minutes factor): how much worse than guessed the trains between those cities are, at all their stops. road is
    the measured km from start to end, infinite when there is no road. far holds ("start" or "end", kind of hub, code) of hubs the cab limit rules out.
    """
    return network().suggest(start, end, people, worth, banned, absent, real, guess, learned, road, far)
