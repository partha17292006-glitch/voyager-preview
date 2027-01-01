"""Joins cabs, trains and flights into routes, leaves out bad ones and picks which to show."""
import math
from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import cache
from typing import NamedTuple

from agents.routes import Drive
from travel import limits
from travel.costs import cab_cost, cancelled, seat_count, train_choice
from travel.models import Leg, RouteOption, Service, TravelForm

HUB_WORD = {"train": "station", "flight": "airport"}
NIGHT_CAB = "Night cab"
SHARE_REASON = "cabs cover too much of the direct drive"


def _up(value):
    return math.ceil(round(value, 6))


def _whole_minute(moment):
    floor = moment.replace(second=0, microsecond=0)
    return floor if floor == moment else floor + timedelta(minutes=1)


def _walked(drive):
    return drive.km < limits.SKIP_CAB_KM


def _road_minutes(drive, delay=0.0):
    if _walked(drive):
        return _up(drive.km * limits.WALK_MINUTES_PER_KM)
    return _up(drive.minutes * (1 + delay))


def _road_price(drive, people):
    return (0, 0) if _walked(drive) else cab_cost(drive.km, people)


def _road_leg(drive, start_name, end_name, start, minutes, people):
    walk = _walked(drive)
    low, high = _road_price(drive, people)
    return Leg(mode="walk" if walk else "cab", start_name=start_name, end_name=end_name,
               start=start, end=start + timedelta(minutes=minutes), minutes=minutes, km=drive.km,
               low=low, high=high, estimated=drive.modeled or not walk)


def _night(start, end):
    """Whether this time touches the night, both ends of it included."""
    day = start.date() - timedelta(days=1)
    while day <= end.date():
        begins = datetime.combine(day, limits.NIGHT_START)
        ends = datetime.combine(day + timedelta(days=1), limits.NIGHT_END)
        if start <= ends and end >= begins:
            return True
        day += timedelta(days=1)
    return False


def night_cab(legs):
    return any(leg.mode == "cab" and _night(leg.start, leg.end) for leg in legs)


def _route(form, kind, legs, sure, labels, rough):
    """The finished route, or the reason it breaks what the traveler asked for."""
    start, end = legs[0].start, legs[-1].end
    minutes = int((end - start).total_seconds() // 60)
    low, high = (None if None in prices else sum(prices)
                 for prices in ([leg.low for leg in legs], [leg.high for leg in legs]))
    night = night_cab(legs)
    if form.leave_after and start < datetime.combine(form.date, form.leave_after):
        return "leaves before your time"
    if form.arrive_by and end > form.arrive_by:
        return "arrives after your time"
    if night and form.no_night_cabs:
        return "needs a night cab"
    if form.max_hours is not None and minutes > form.max_hours * 60:
        return "over your maximum time"
    if form.max_price is not None:
        if high is None:
            return "price not known, so it could not be checked against your maximum"
        if high > form.max_price:
            return "over your maximum price"
    days = (end.date() - start.date()).days
    found = [(night, NIGHT_CAB),
             (start.date() < form.date, "Starts the evening before"),
             (days == 1, "Arrives next day"),
             (days > 1, f"Arrives {days} days later"),
             (rough, "Rough road estimate")]
    shown = labels + [label for true, label in found if true]
    return RouteOption(kind=kind, legs=legs, start=start, end=end, minutes=minutes,
                       low=low, high=high, sure=sure, labels=shown)


def cab_only(form: TravelForm, drive: Drive | None, now: datetime) -> RouteOption | str:
    if drive is None:
        return "no road"
    if drive.minutes > limits.CAB_ONLY_MAX:
        return f"drive over {limits.CAB_ONLY_MAX // 60} hours"
    now = _whole_minute(now)
    minutes = _road_minutes(drive)
    if form.leave_after:
        start = datetime.combine(form.date, form.leave_after)
    elif form.arrive_by:
        start = form.arrive_by - timedelta(minutes=minutes)
    else:
        start = datetime.combine(form.date, limits.CAB_START)
    if start < now and now.date() == form.date:
        start = now
    if start < now:
        return "already too late to catch"
    leg = _road_leg(drive, form.start.label, form.end.label, start, minutes, form.people)
    labels = [] if form.leave_after or form.arrive_by else ["Leave any time"]
    return _route(form, "cab", [leg], True, labels, drive.modeled)


def _train_part(form, service):
    """(low, high, sure, labels, details, estimated, seats) for a train, or the reason it cannot be taken."""
    if cancelled(service):
        return "cancelled"
    choice = train_choice(service, form)
    if choice is None:
        return "no seats in your class" if form.train_class else "no seats"
    option, low, high, seats = choice
    if seats == "unchecked":
        # The class asked for stays first in its line, where a route is matched against it
        fare = f"{form.train_class}, fare not checked" if form.train_class else "Fare not checked"
        details = [f"{service.number} {service.name}", fare, "Seats not checked"]
        return None, None, False, ["Fare not checked"], details, False, seats
    labels = {"waiting": ["Waiting list"], "unknown": ["Seats not known"],
              "few": [f"Only {seat_count(option.text)} seats left"], "yes": []}[seats]
    if option.status == "RAC":
        labels = ["RAC: shared berth"]
    fare = "fare not known" if option.fare is None else f"₹{option.fare} per person"
    fare += " (estimate)" * option.estimated
    count = seat_count(option.text) if option.status == "AVAILABLE" else None
    seat_text = option.text if count is None else f"{count} seat{'s' * (count != 1)} available"
    details = [f"{service.number} {service.name}", f"{option.code}, {fare}", seat_text or "Seats not known"]
    if option.updated:
        details.append(f"Fare updated {option.updated:%d %b %Y, %H:%M}")
    return low, high, seats == "yes", labels, details, option.estimated, seats


def _flight_part(service):
    stops = {0: "Non-stop", 1: "1 stop"}.get(service.stops, f"{service.stops} stops")
    details = [f"{service.number} {service.name}", stops]
    if service.quoted_at:
        details.append(f"Price quoted {service.quoted_at:%d %b %Y, %H:%M}")
    return service.price, service.price, True, [], details, False, ""


@dataclass(frozen=True)
class _Ride:
    """A train or flight that can be taken, with the time it needs around it."""
    service: Service
    leg: Leg
    sure: bool
    labels: list
    before: int  # to be at the station or airport before it leaves
    after: int  # to get out when it arrives
    late: int  # allowed for it running late, when another ride follows

    @property
    def start_key(self):
        return HUB_WORD[self.service.kind], self.service.start_code

    @property
    def end_key(self):
        return HUB_WORD[self.service.kind], self.service.end_code


def _ride(form, service):
    """The ride, or the reason this train cannot be taken at all."""
    train = service.kind == "train"
    part = _train_part(form, service) if train else _flight_part(service)
    if isinstance(part, str):
        return part
    low, high, sure, labels, details, estimated, seats = part
    leg = Leg(mode=service.kind, start_name=service.start_name, end_name=service.end_name,
              start=service.departure, end=service.arrival,
              minutes=int((service.arrival - service.departure).total_seconds() // 60), km=None,
              low=low, high=high, estimated=estimated, details=details, link=service.link, seats=seats)
    needs = ((limits.TRAIN_BEFORE, limits.TRAIN_AFTER, limits.LATE_TRAIN) if train
             else (limits.FLIGHT_BEFORE, limits.FLIGHT_AFTER, limits.LATE_FLIGHT))
    return _Ride(service, leg, sure, labels, *needs)


def _too_long(drive):
    return not _walked(drive) and drive.minutes > limits.HUB_CAB_MAX


def _cab_refused(drive, way, kind):
    """Why there is no cab to or from this station or airport, or None."""
    if drive is None:
        return f"no road {way} the {HUB_WORD[kind]}"
    if _too_long(drive):
        return f"cab {way} the {HUB_WORD[kind]} over {limits.HUB_CAB_MAX // 60} hours"
    return None


def _cab_km(*drives):
    return sum(drive.km for drive in drives if not _walked(drive))


def _too_much_cab(km, direct):
    return bool(direct) and km > direct.km * limits.CAB_SHARE_MAX


def _first_leg(form, ride, drive):
    minutes = _road_minutes(drive, limits.CAB_DELAY)
    return _road_leg(drive, form.start.label, ride.service.start_name,
                     ride.service.departure - timedelta(minutes=ride.before + minutes), minutes, form.people)


def _last_leg(form, ride, drive):
    return _road_leg(drive, ride.service.end_name, form.end.label,
                     ride.service.arrival + timedelta(minutes=ride.after), _road_minutes(drive), form.people)


def _finish(form, rides, legs, rough):
    """The route over these rides, or the reason it breaks what the traveler asked for."""
    labels = list(dict.fromkeys(label for ride in rides for label in ride.labels))
    longest = max(ride.leg.minutes for ride in rides)
    if any(leg.mode == "cab" and leg.minutes > longest for leg in legs):
        labels.append("Mostly by road")
    if len(rides) > 1:
        labels.append("Separate tickets")
    return _route(form, "+".join(ride.service.kind for ride in rides), legs,
                  all(ride.sure for ride in rides), labels, rough)


def _off_the_map(kind, before, after, direct):
    """Why the places rule out cab, this ride, cab, or None."""
    if reason := _cab_refused(before, "to", kind) or _cab_refused(after, "from", kind):
        return reason
    return SHARE_REASON if _too_much_cab(_cab_km(before, after), direct) else None


def _single(form, ride, before, after, now, direct):
    if reason := _off_the_map(ride.service.kind, before, after, direct):
        return reason
    first = _first_leg(form, ride, before)
    if first.start < now:
        return "already too late to catch"
    return _finish(form, [ride], [first, ride.leg, _last_leg(form, ride, after)], before.modeled or after.modeled)


def join(form: TravelForm, service: Service, before: Drive | None, after: Drive | None,
         now: datetime, *, direct: Drive | None = None) -> RouteOption | str:
    """Cab, train or flight, cab. `direct` is the road from start to end, if there is one."""
    ride = _ride(form, service)
    return ride if isinstance(ride, str) else _single(form, ride, before, after, now, direct)


def _key(service, code):
    return HUB_WORD[service.kind], code


def _joins(road, arrived, leaving):
    """The drive from one hub to the next if a cab between rides may cover it, True for the same hub, else None."""
    if arrived == leaving:
        return True
    drive = road(arrived, leaving)
    return None if drive is None or drive.km > limits.CHANGE_KM or _too_long(drive) else drive


class _Link(NamedTuple):
    """What lies between two rides, as numbers. There is no drive at the same hub."""
    drive: Drive | None = None
    start: datetime | None = None
    minutes: int = 0
    high: int = 0
    km: float = 0
    night: bool = False


def _change(form, road, first, second):
    """The link from one ride to the next, or None when they do not connect."""
    arrival, departure = first.service.arrival, second.service.departure
    if departure - arrival > timedelta(minutes=limits.CHANGE_WAIT_MAX):
        return None
    drive = _joins(road, first.end_key, second.start_key)
    if drive is None:
        return None
    minutes, out = 0, first.after
    if drive is not True:
        minutes = _road_minutes(drive, limits.CAB_DELAY)
    elif first.service.kind == "train":
        out = 0  # the next train is at the same station
    if arrival + timedelta(minutes=out + first.late + minutes + second.before) > departure:
        return None
    if drive is True:
        return _Link()
    start = arrival + timedelta(minutes=out)
    night = not _walked(drive) and _night(start, start + timedelta(minutes=minutes))
    return _Link(drive, start, minutes, _road_price(drive, form.people)[1], _cab_km(drive), night)


class _Front:
    """The best prices and times seen for each sort of route, to tell at once whether another is beaten.

    A sort is (kind, rides, sure, night, priced). Routes without a price are compared only with each other,
    so that a priced one never hides them.
    """
    def __init__(self):
        self.stairs = {}  # group -> (prices rising, minutes falling)
        self.rivals = {}  # sort -> the groups that beat it by being better, and by being no worse

    def _stair(self, *group):
        return self.stairs.setdefault(group, ([], []))

    def _find_rivals(self, sort):
        kind, rides, sure, night, priced = sort
        flags = [(s, n) for s in ((True,) if sure else (False, True)) for n in ((False, True) if night else (False,))]
        return ([self._stair(kind, s, n, priced) for s, n in flags],
                [self._stair(fewer, s, n, priced) for fewer in range(1, rides) for s, n in flags])

    def beaten(self, sort, price, minutes):
        rivals = self.rivals.get(sort) or self.rivals.setdefault(sort, self._find_rivals(sort))
        same_kind, fewer_rides = rivals
        for prices, times in same_kind:
            i = bisect_right(prices, price) - 1
            if i >= 0 and (times[i] < minutes or times[i] == minutes and prices[i] < price):
                return True
        for prices, times in fewer_rides:
            i = bisect_right(prices, price) - 1
            if i >= 0 and times[i] <= minutes:
                return True
        return False

    def add(self, sort, price, minutes):
        kind, rides, sure, night, priced = sort
        for prices, times in (self._stair(kind, sure, night, priced), self._stair(rides, sure, night, priced)):
            i = bisect_right(prices, price) - 1
            if i >= 0 and times[i] <= minutes:
                continue
            start = end = bisect_left(prices, price)
            while end < len(times) and times[end] >= minutes:
                end += 1
            prices[start:end], times[start:end] = [price], [minutes]


class _Step(NamedTuple):
    """What the walk needs to know about a ride. Times are seconds from the start of the travel date."""
    ready: float  # no route through this ride ends sooner
    high: float  # infinite when the price is not known
    sure: bool
    kind: str
    number: str | None  # of a train, which nobody leaves to board it again
    start: int  # one bit for each hub
    end: int


class _Chains:
    """Every valid route of two or more rides. Only those not beaten are built, after the walk."""
    def __init__(self, form, rides, road, now, direct, front):
        self.form, self.road, self.now, self.front = form, road, now, front
        self.rides = sorted(rides, key=lambda ride: ride.service.departure)
        self.departures = [ride.service.departure for ride in self.rides]
        self.midnight = datetime.combine(form.date, datetime.min.time())
        keys = dict.fromkeys(key for ride in self.rides for key in (ride.start_key, ride.end_key))
        bits = {key: 1 << i for i, key in enumerate(keys)}
        self.steps = [_Step(self.seconds(ride.service.arrival + timedelta(minutes=ride.after)),
                            math.inf if ride.leg.high is None else ride.leg.high, ride.sure, ride.service.kind,
                            ride.service.number if ride.service.kind == "train" else None,
                            bits[ride.start_key], bits[ride.end_key]) for ride in self.rides]
        self.cap = direct.km * limits.CAB_SHARE_MAX if direct else math.inf
        self.arrive_by = self.seconds(form.arrive_by) if form.arrive_by else math.inf
        self.longest = math.inf if form.max_hours is None else form.max_hours * 60
        self.dearest = math.inf if form.max_price is None else form.max_price
        self.used = 0  # one bit for each ride that is in a valid route
        self.found = []  # (sort, price, minutes, path)
        self.follows, self.tail, self.head = cache(self.follows), cache(self.tail), cache(self.head)

    def seconds(self, moment):
        return (moment - self.midnight).total_seconds()

    def follows(self, index):
        first = self.rides[index]
        arrival = first.service.arrival
        soonest = first.late + min(limits.TRAIN_BEFORE, limits.FLIGHT_BEFORE)
        low = bisect_left(self.departures, arrival + timedelta(minutes=soonest))
        high = bisect_right(self.departures, arrival + timedelta(minutes=limits.CHANGE_WAIT_MAX))
        return [(i, link) for i in range(low, high)
                if (link := _change(self.form, self.road, first, self.rides[i])) is not None]

    def head(self, index):
        """(cab leg, km) to a ride that starts a chain, or None."""
        ride = self.rides[index]
        if ride.service.departure.date() != self.form.date:
            return None
        drive = self.road("start", ride.start_key)
        if _cab_refused(drive, "to", ride.service.kind):
            return None
        return _first_leg(self.form, ride, drive), _cab_km(drive), drive

    def tail(self, index):
        """(end, price, km, night, cab leg, drive) after a ride that ends a chain, or None."""
        ride = self.rides[index]
        drive = self.road(ride.end_key, "end")
        if _cab_refused(drive, "from", ride.service.kind):
            return None
        leg = _last_leg(self.form, ride, drive)
        night = leg.mode == "cab" and _night(leg.start, leg.end)
        return self.seconds(leg.end), leg.high, _cab_km(drive), night, leg, drive

    def walk(self):
        form = self.form
        for index, step in enumerate(self.steps):
            if not (head := self.head(index)):
                continue
            leg, km, _ = head
            start = self.seconds(leg.start)
            night = leg.mode == "cab" and _night(leg.start, leg.end)
            high = leg.high + step.high
            if (leg.start < self.now or km > self.cap or step.ready > self.arrive_by or high > self.dearest
                    or (step.ready - start) // 60 > self.longest or night and form.no_night_cabs
                    or form.leave_after and leg.start < datetime.combine(form.date, form.leave_after)):
                continue
            self.extend(((index, _Link()),), 1 << index, start, high, step.sure, night, km, step.kind, step.start)

    def extend(self, path, taken, start, high, sure, night, km, kind, left):
        # The innermost loop runs once for every chain, so it works on plain numbers only
        previous = self.steps[path[-1][0]]
        rides = len(path) + 1
        no_night, cap, arrive_by = self.form.no_night_cabs, self.cap, self.arrive_by
        longest, dearest, front, steps, tail = self.longest, self.dearest, self.front, self.steps, self.tail
        for index, link in self.follows(path[-1][0]):
            ready, fare, seated, mode, number, first_hub, last_hub = steps[index]
            gone = left if link.drive is None else left | previous.end
            if (first_hub | last_hub) & gone or number is not None and number == previous.number:
                continue
            driven, dark, total = km + link.km, night or link.night, high + link.high + fare
            if (driven > cap or ready > arrive_by or (ready - start) // 60 > longest or total > dearest
                    or dark and no_night):
                continue
            kinds, surely = f"{kind}+{mode}", sure and seated
            if end := tail(index):
                finish, cab_fare, cab_km, late_cab, _, _ = end
                minutes, price, late = int((finish - start) // 60), total + cab_fare, dark or late_cab
                if not (driven + cab_km > cap or finish > arrive_by or minutes > longest or price > dearest
                        or late and no_night):
                    self.used |= taken | 1 << index
                    priced = price < math.inf
                    sort, price = (kinds, rides, surely, late, priced), price if priced else 0
                    if not front.beaten(sort, price, minutes):
                        front.add(sort, price, minutes)
                        self.found.append((sort, price, minutes, (*path, (index, link))))
            if rides < limits.MAX_RIDES:
                self.extend((*path, (index, link)), taken | 1 << index, start, total, surely, dark, driven, kinds,
                            gone | first_hub)

    def build(self, path):
        form, rides = self.form, [self.rides[index] for index, _ in path]
        leg, _, drive = self.head(path[0][0])
        legs, rough = [leg, rides[0].leg], drive.modeled
        for before, ride, (_, link) in zip(rides, rides[1:], path[1:]):
            if link.drive is not None:
                legs.append(_road_leg(link.drive, before.service.end_name, ride.service.start_name,
                                      link.start, link.minutes, form.people))
                rough |= link.drive.modeled
            legs.append(ride.leg)
        *_, leg, drive = self.tail(path[-1][0])
        return _finish(form, rides, [*legs, leg], rough or drive.modeled)


def _name(service):
    return service.kind, service.number, service.departure


def routes(form: TravelForm, services: list[Service], roads, now: datetime,
           direct: Drive | None = None, *, parts=frozenset()) -> tuple[list[RouteOption], Counter]:
    """The routes over 1 to MAX_RIDES of these trains and flights that no other route beats, and how many trains
    and flights are in no valid route, by (mode, reason). Unpriced routes are only beaten by unpriced ones.

    `roads(a, b)` gives the Drive between two points, or None for no road. A point is "start", "end"
    or (kind, code) with kind "station" or "airport". `parts` holds (number, departure) of the services that were
    only looked for as a part of a longer route: where they are does not rule them out, they did not connect.
    """
    road = cache(roads)
    services = list({(*_name(s), s.arrival, s.start_code, s.end_code): s for s in services}.values())
    front, singles, used, rides, refused = _Front(), [], set(), [], []
    for service in services:
        ride = _ride(form, service)
        if isinstance(ride, str):
            refused.append((service, ride))
            continue
        rides.append(ride)
        if service.departure.date() != form.date:
            refused.append((service, "did not connect"))
            continue
        before, after = road("start", ride.start_key), road(ride.end_key, "end")
        route = _single(form, ride, before, after, now, direct)
        if isinstance(route, str):
            # A feeder or onward ride is not too far from anything, it only found no connection
            off = _off_the_map(service.kind, before, after, direct)
            if (service.number, service.departure) in parts and route == off:
                route = "did not connect"
            refused.append((service, route))
            continue
        used.add(_name(service))
        priced = route.high is not None
        sort = (route.kind, 1, route.sure, NIGHT_CAB in route.labels, priced)
        price = route.high if priced else 0
        front.add(sort, price, route.minutes)
        singles.append((sort, price, route.minutes, route))
    chains = _Chains(form, rides, road, now, direct, front)
    if limits.MAX_RIDES > 1:
        chains.walk()
    used.update(_name(ride.service) for i, ride in enumerate(chains.rides) if chains.used >> i & 1)
    found = [route for sort, price, minutes, route in singles if not front.beaten(sort, price, minutes)]
    found += [chains.build(path) for sort, price, minutes, path in chains.found
              if not front.beaten(sort, price, minutes)]
    left = {(service.kind, reason, _name(service)) for service, reason in refused if _name(service) not in used}
    return found, Counter((kind, reason) for kind, reason, _ in left)


def _price(route):
    return math.inf if route.high is None else route.high


def _cheap(route):
    return _price(route), route.minutes


def _fast(route):
    return route.minutes, _price(route)


def _rides(route):
    return 0 if route.kind == "cab" else route.kind.count("+") + 1


def _beats(a, b):
    """a makes b pointless: no worse in price or time, no less sure and no new night cab, and either the same kind
    and better in price or time, or fewer rides (at least one)."""
    return (_price(a) <= _price(b) and a.minutes <= b.minutes and (a.sure or not b.sure)
            and (NIGHT_CAB not in a.labels or NIGHT_CAB in b.labels)
            and (1 <= _rides(a) < _rides(b) or (a.kind == b.kind and _cheap(a) != _cheap(b))))


def _same(route):
    """What tells two routes apart, so that a tie does not depend on the order they came in."""
    return route.kind, route.start, [(leg.start, leg.end, leg.start_name, leg.end_name, leg.details[:1])
                                     for leg in route.legs]


def _unbeaten(routes):
    # Whatever beats a route sorts before it, and beating carries over, so comparing with those kept is enough
    kept = []
    for route in sorted(routes, key=lambda route: (*_cheap(route), _rides(route), _same(route))):
        if not any(_beats(other, route) for other in kept):
            kept.append(route)
    return kept


def choose(routes: list[RouteOption], most=limits.SHOWN) -> list[RouteOption]:
    """Up to `most` routes, cheapest first. An unknown price counts as the dearest, never as free."""
    kept = _unbeaten(routes)
    ranked = sorted(kept, key=lambda route: (not route.sure, *_cheap(route)))
    seated = [route for route in ranked if route.sure]
    # The last one is so that night trips are not all there is when a day one exists
    daytime = [route for route in seated if route.kind != "cab" and NIGHT_CAB not in route.labels][:1]
    picked = []

    def shown(route):
        return any(route is other for other in picked)

    def of_kind(route):
        return sum(other.kind == route.kind for other in picked)

    for route in [*seated[:1], *sorted(seated, key=_fast)[:1], *daytime]:
        if len(picked) < most and not shown(route):
            picked.append(route)
    for per_kind in (1, limits.PER_KIND):  # first the best of each kind not shown yet, then the rest
        for route in ranked:
            if len(picked) < most and not shown(route) and of_kind(route) < per_kind:
                picked.append(route)
    picked.sort(key=_cheap)
    sure = [route for route in picked if route.sure]
    cheapest = min((route for route in sure if route.high is not None), key=_cheap, default=None)
    quickest = min(sure, key=_fast, default=None)
    return [route.model_copy(update={"labels": route.labels
                                     + ["Cheapest"] * (route is cheapest)
                                     + ["Fastest"] * (route is quickest)})
            for route in picked]
