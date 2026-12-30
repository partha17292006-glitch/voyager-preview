"""The live check: guess good paths, ask their rides, feed the answers back, until the best paths are checked.

The guesses come from travel.network on old data. No route shape is written here.
Steps and log lines name only stations and airports, never what the traveler typed.
"""
import logging
import math
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import date, datetime, timedelta
from time import monotonic
from typing import NamedTuple

from agents.routes import distance
from core import tracing
from providers.provider import ProviderError
from travel import hubs, limits, network, roads
from travel.costs import cancelled, train_choice
from travel.models import Hub, Service

KINDS = ("train", "flight")
PLURAL = {"cab": "cabs", "train": "trains", "flight": "flights"}
AT_ONCE = 3  # questions asked at the same time
BEFORE = {"train": limits.TRAIN_BEFORE, "flight": limits.FLIGHT_BEFORE}
AFTER = {"train": limits.TRAIN_AFTER, "flight": limits.FLIGHT_AFTER}
LATE = {"train": limits.LATE_TRAIN, "flight": limits.LATE_FLIGHT}
log = logging.getLogger(__name__)


class Spent(Exception):
    """No request of this kind is left in this run."""


def why_failed(kind, exc):
    words, status = str(exc), getattr(exc, "status", None)
    if isinstance(exc, ProviderError):
        if status in (402, 429) or words.endswith("limit"):
            return f"the free limit for {kind} searches is reached"
        if status in (401, 403) or words.endswith("configuration"):
            return f"{kind} search is not set up"
    return f"the {kind} service did not answer"


class Question(NamedTuple):
    """One ride to ask live on one day. `whole` means it was a path by itself."""
    ride: network.Ride
    day: date
    whole: bool

    @property
    def key(self):
        return self.ride.kind, self.ride.start.code, self.ride.end.code, self.day


class Found(NamedTuple):
    """A train or flight the live search gave. price is None when it cannot be booked."""
    service: Service
    start: Hub
    end: Hub
    price: float | None  # for the group, a guess when the fare is not known; never shown
    sure: bool  # a confirmed seat
    question: Question

    @property
    def minutes(self):
        return (self.service.arrival - self.service.departure).total_seconds() / 60


def _rough_km(a, b):
    return roads.rough(a, b).km


def _same_city(a, b):
    return distance((a.lat, a.lon), (b.lat, b.lon)) < limits.SAME_CITY_KM


def _repeats(one, other):
    """RailCore answers for whole cities, so two such train rides are one question."""
    if one.kind != other.kind:
        return False
    if one.kind == "flight":
        return (one.start.code, one.end.code) == (other.start.code, other.end.code)
    return _same_city(one.start, other.start) and _same_city(one.end, other.end)


class Search:
    def __init__(self, form, sources, direct, kinds=KINDS, excluded_modes=frozenset(), compare_cab=True):
        self.form, self.sources, self.direct = form, sources, direct
        self.kinds, self.excluded_modes, self.compare_cab = kinds, excluded_modes, compare_cab
        self.deadline = monotonic() + limits.EXTRA_STOP_SECONDS
        self.banned, self.absent = set(), set()
        self.near = {}  # ("start" or "end", kind of hub, code) -> whether a cab there is within the limit
        self.asked = set()  # (kind, start code, end code, day)
        self.pairs = set()  # (start, end) of the train questions that found something
        self.services = {}  # what tells a service apart -> Found
        self.whole, self.part = set(), set()  # (number, departure) asked as a path by itself, or as part of one
        self.stations = {}  # code -> Hub, or None when it could not be located
        self.left_out = {}  # (kind, reason) -> the services left out for it
        self.failed = {}  # kind -> why it could not be checked
        self.too_slow = False  # a flight was not worth asking
        self.cut = False  # a limit stopped an idea from being checked
        self.notes = {}  # as a dict, to keep each note once and in order

    def run(self):
        paths = self.settle()
        second = self.unconfirmed(paths)
        if second:
            paths += self.settle(sure_only=True)
        self.other_day(paths)
        self.cut = self.cut or self.unchecked(second)

    def unconfirmed(self, paths):
        """Whether a path relies on a train without a confirmed seat."""
        sure = set(self.real_rides(sure_only=True))
        return any(ride.real and ride.kind == "train" and ride not in sure for path in paths for ride in path.rides)

    def leave_out(self, kind, reason, key):
        self.left_out.setdefault((kind, reason), set()).add(key)

    def late(self):
        return monotonic() >= self.deadline or not limits.time_for_provider()

    def parts(self):
        """The services only ever asked as a part of a longer path."""
        return frozenset(self.part - self.whole)

    def guess(self):
        return tuple(kind for kind in self.kinds if kind not in self.failed and self.sources.left(kind) > 0)

    def real_rides(self, sure_only=False):
        """The cheapest and the fastest usable service between each two stations or airports."""
        pairs = {}
        for found in self.services.values():
            if found.price is None or sure_only and not found.sure:
                continue
            service = found.service
            ride = network.Ride(service.kind, found.start, found.end, found.price, found.minutes, True)
            pairs.setdefault((service.kind, found.start.code, found.end.code), []).append(ride)
        return tuple(ride for rides in pairs.values() for ride in dict.fromkeys(
            (min(rides, key=lambda r: (r.price, r.minutes)), min(rides, key=lambda r: (r.minutes, r.price)))))

    def without_seats(self):
        """The city pairs asked whose trains have no confirmed seat. The same trains are no better one stop further."""
        asked = [found.question.ride for found in self.services.values() if found.sure]
        sure = {(ride.start, ride.end) for ride in asked}
        return {(a.code, b.code) for a, b in self.pairs if (a, b) not in sure}

    def learned(self):
        """How much dearer and slower the trains of each question were than guessed. Without this the next stop of the
        same train would look better each time, only because its guess is still too good."""
        answers = {}
        for found in self.services.values():
            if found.service.kind == "train" and found.price is not None:
                answers.setdefault(found.question.ride, []).append(found)
        return [(ride.start.code, ride.end.code, max(1, min(found.price for found in answer) / ride.price),
                 max(1, min(found.minutes for found in answer) / ride.minutes)) for ride, answer in answers.items()]

    def paths(self, guess, sure_only=False):
        absent = frozenset(self.absent | self.without_seats() if sure_only else self.absent)
        real, learned = self.real_rides(sure_only), self.learned()
        if not guess and not real:
            return []
        road = self.direct.km if self.direct else math.inf
        found = [network.suggest(self.form.start, self.form.end, self.form.people, worth, frozenset(self.banned),
                                 absent, real, guess, learned, road,
                                 frozenset(side for side, near in self.near.items() if not near))
                 for worth in limits.TIME_WORTH]
        return [path for path in found if path]

    def settle(self, sure_only=False):
        """Ask until no suggested path has an unchecked ride. Returns the last paths."""
        while True:
            with tracing.step(None, "Looking for the best paths", kind="paths"):
                paths = self.paths(self.guess(), sure_only)
            questions, pruned = self.questions(paths)
            if questions and self.late():
                self.cut = True
                return paths
            if not questions and not pruned:
                return paths
            self.ask(questions)

    def questions(self, paths):
        """One ride to check for each path, and whether a ride was ruled out without asking."""
        found, pruned, guess = [], False, self.guess()
        for path in paths:
            slow = {(ride.kind, ride.start.code, ride.end.code) for ride in path.rides
                    if ride.kind == "flight" and not ride.real and not self.flying_saves(ride)}
            short = {(ride.kind, ride.start.code, ride.end.code) for ride in path.rides
                     if ride.kind == "train" and not ride.real and _same_city(ride.start, ride.end)}
            far = not all((self.in_reach("start", path.rides[0].start), self.in_reach("end", path.rides[-1].end)))
            if slow or short or far:
                pruned = pruned or far or not slow | short <= self.banned
                self.too_slow = self.too_slow or bool(slow)
                self.banned |= slow | short
                continue
            i = self.rarest(path)
            if i is None or path.rides[i].kind not in guess:
                continue
            ride, whole = path.rides[i], len(path.rides) == 1
            same = next((n for n, other in enumerate(found) if _repeats(ride, other.ride)), None)
            if same is not None:
                found[same] = found[same]._replace(whole=found[same].whole or whole)
                continue
            question = Question(ride, self.day(path, i), whole)
            same_kind = sum(other.ride.kind == ride.kind for other in found)
            if question.key not in self.asked and len(found) < AT_ONCE and same_kind < self.sources.left(ride.kind):
                found.append(question)
        return found, pruned

    def in_reach(self, side, hub):
        """Whether the cab between the start or end and a hub is within the limit. A rough time over it is measured."""
        key = side, hub.kind, hub.code
        if key not in self.near:
            place = getattr(self.form, side)
            drive = roads.rough(place, hub)
            if not self.late() and (self.excluded_modes & {"cab", "walk"} or drive.minutes > limits.HUB_CAB_MAX):
                try:
                    drive = self.sources.drives(*(([place], [hub]) if side == "start" else ([hub], [place])))[0][0]
                except Exception as exc:
                    log.warning("Road distances failed: %s", type(exc).__name__)
            self.near[key] = drive is not None and drive.minutes <= limits.HUB_CAB_MAX
            if drive and drive.km:
                mode = "walk" if drive.km < limits.SKIP_CAB_KM else "cab"
                self.near[key] &= mode not in self.excluded_modes
        return self.near[key]

    def rarest(self, path):
        """Which unchecked ride of a path to ask: the one most likely to end it.

        That is the train with the fewest old trains between its cities. A flight waits for every train.
        """
        unchecked = [i for i, ride in enumerate(path.rides) if not ride.real]
        trains = [i for i in unchecked if path.rides[i].kind == "train"]
        if trains:
            links = network.network().links
            return min(trains, key=lambda i: (links(path.rides[i].start, path.rides[i].end), i))
        return unchecked[0] if unchecked else None

    def flying_saves(self, ride):
        """Whether the fastest possible journey with this flight is enough quicker than the drive."""
        if self.direct is None or not self.compare_cab:
            return True
        cabs = sum(distance((place.lat, place.lon), (hub.lat, hub.lon))
                   for place, hub in ((self.form.start, ride.start), (self.form.end, ride.end)))
        air = distance((ride.start.lat, ride.start.lon), (ride.end.lat, ride.end.lon)) * 60 / limits.FLIGHT_KMH
        journey = (limits.FLIGHT_BEFORE + limits.FLIGHT_AFTER + limits.FLIGHT_OVERHEAD + air
                   + cabs * 60 / limits.FAST_ROAD_KMH)
        return self.direct.minutes - journey >= limits.FLIGHT_MUST_SAVE

    def ready(self, path, i):
        """The earliest the traveler can board ride i of a path, going by the services fetched, or None."""
        ready = None
        for first, then in zip(path.rides[:i], path.rides[1:i + 1]):
            times = []
            for found in self.services.values():
                service = found.service
                road = roads.rough(found.end, then.start)
                if road.km > limits.CHANGE_KM or _rough_km(found.start, first.start) > limits.CHANGE_KM:
                    continue
                if ready is None:
                    if service.departure.date() != self.form.date:
                        continue
                elif not ready <= service.departure <= ready + timedelta(minutes=limits.CHANGE_WAIT_MAX):
                    continue
                times.append(service.arrival + timedelta(
                    minutes=AFTER[service.kind] + LATE[service.kind] + road.minutes + BEFORE[then.kind]))
            if not times:
                return None
            ready = min(times)
        return ready

    def guessed_ready(self, path, i):
        """When the traveler might board ride i of a path, leaving home at the usual cab time."""
        first = roads.rough(self.form.start, path.rides[0].start)
        moment = datetime.combine(self.form.date, limits.CAB_START) + timedelta(minutes=first.minutes)
        for ride, then in zip(path.rides[:i], path.rides[1:i + 1]):
            moment += timedelta(minutes=BEFORE[ride.kind] + limits.WAIT_GUESS + ride.minutes + AFTER[ride.kind]
                                + LATE[ride.kind] + roads.rough(ride.end, then.start).minutes)
        return moment + timedelta(minutes=BEFORE[path.rides[i].kind])

    def day(self, path, i):
        ready = None
        if i:
            checked = all(ride.real for ride in path.rides[:i])
            ready = self.ready(path, i) if checked else self.guessed_ready(path, i)
        if ready is None:
            return self.form.date
        return ready.date() + timedelta(days=ready.time() > limits.READY_TOO_LATE)

    def ask(self, questions):
        """Ask these at the same time, then take in the answers in order."""
        if not questions:
            return
        with ThreadPoolExecutor(max_workers=len(questions)) as pool:
            jobs = [pool.submit(copy_context().run, self.fetch, question) for question in questions]
        for question, job in zip(questions, jobs):
            kind = question.ride.kind
            try:
                answer = job.result()
            except Spent:
                self.cut = True
            except Exception as exc:
                log.warning("The %s search failed: %s", kind, type(exc).__name__)
                self.failed[kind] = why_failed(kind, exc)
            else:
                self.asked.add(question.key)
                self.take(question, answer)

    def fetch(self, question):
        ride, form = question.ride, self.form
        title = f"Checking {PLURAL[ride.kind]} from {ride.start.name} to {ride.end.name}"
        with tracing.step(None, title, kind=ride.kind, start=ride.start.name, end=ride.end.name,
                          day=question.day) as output:
            try:
                if ride.kind == "train":
                    answer = self.sources.trains(ride.start.code, ride.end.code, question.day)
                    output["found"] = (sum(not cancelled(service) for service in answer)
                                       + len(getattr(answer, "unreserved", ())))
                else:
                    answer = self.sources.flights(ride.start.code, ride.end.code, question.day, form.adults,
                                                  form.child_ages)[0]
                    output["found"] = len(answer)
                return answer
            except Spent:
                output["status"] = "skipped"  # raised below, or the step would be marked failed
            except Exception as exc:
                output["reason"] = why_failed(ride.kind, exc)
                raise
        raise Spent

    def take(self, question, answer):
        ride, day = question.ride, question.day
        key = ride.kind, ride.start.code, ride.end.code
        if ride.kind == "flight":
            self.banned.add(key)  # asked once, whether or not there was a flight
            if not answer:
                self.notes[f"No flight was found from {ride.start.name} to {ride.end.name} on {day:%d %b %Y}."] = None
            for service in answer:
                self.add(question, service, ride.start, ride.end)
            return
        self.pairs.add((ride.start, ride.end))
        unreserved = getattr(answer, "unreserved", ())
        for number in unreserved:
            self.leave_out("train", "no reserved class, so its fare is not known", number)
        if not answer and not unreserved:
            self.absent.add(key[1:])
            if question.whole:
                self.notes[f"No direct train was found from {ride.start.name} to {ride.end.name} on this date."] = None
            return
        self.banned.add(key)
        for service in answer:
            seen = service.number, service.departure
            if cancelled(service):
                self.leave_out("train", "cancelled", seen)
                continue
            ends = self.station(service.start_code), self.station(service.end_code)
            if all(ends):
                self.add(question, service, *ends)
            else:
                self.leave_out("train", "station could not be located", seen)
        self.sources.kept = int(bool(self.fareless()))  # one rail request is left for the fare table

    def add(self, question, service, start, end):
        price, sure = service.price or question.ride.price, True
        if service.kind == "train":
            choice = train_choice(service, self.form)
            if choice is None:
                price, sure = None, False
            else:
                _, low, _, seats = choice
                price = question.ride.price if low is None else low  # low is for the group
                sure = seats == "yes"
        if start.code == end.code:
            price = None
        key = (service.kind, service.number, service.departure, service.arrival,
               service.start_code, service.end_code)
        self.services[key] = Found(service, start, end, price, sure, question)
        (self.whole if question.whole else self.part).add((service.number, service.departure))

    def fareless(self):
        """The keys of the trains with no fare in any class, where no other train between the cities has one."""
        trains = [(key, found, any(option.fare is not None for option in found.service.classes))
                  for key, found in self.services.items() if found.service.kind == "train" and found.price is not None]
        priced = {(found.start, found.end) for _, found, known in trains if known}
        return [key for key, found, known in trains if not known
                and not any(_same_city(found.start, a) and _same_city(found.end, b) for a, b in priced)]

    def station(self, code):
        if code not in self.stations:
            hub = hubs.find("station", code)
            if not hub and not self.late():
                try:
                    hub = self.sources.station(code)
                except Exception as exc:  # one unknown station must not lose the other trains
                    log.warning("A station lookup failed: %s", type(exc).__name__)
            self.stations[code] = hub
        return self.stations[code]

    def other_day(self, paths):
        """Ask one ride of a checked path again for the day the traveler is really there, when it does not connect.

        Its day was a guess while the rides before it were unchecked, or its last departure is too early.
        """
        tried = set()
        for path in paths:
            if not all(ride.real for ride in path.rides):
                continue
            for i, last in enumerate(path.rides[1:], 1):
                ready = self.ready(path, i)
                if ready is None:
                    break
                pair = [found for found in self.services.values() if
                        (found.service.kind, found.start.code, found.end.code) == (last.kind, last.start.code, last.end.code)]
                if any(ready <= found.service.departure <= ready + timedelta(minutes=limits.CHANGE_WAIT_MAX)
                       for found in pair):
                    continue  # this one connects
                ride = pair[0].question.ride
                key = ride.kind, ride.start.code, ride.end.code
                day = self.day(path, i)
                if (*key, day) in self.asked:
                    day += timedelta(days=1)
                if key in tried or ride.kind in self.failed or (*key, day) in self.asked:
                    break
                tried.add(key)
                if self.late() or self.sources.left(ride.kind) <= 0:
                    self.cut = True
                else:
                    self.ask([Question(ride, day, False)])
                break

    def unchecked(self, second):
        """Whether the request limit or the time left a likely ride unasked."""
        if not (self.late() or any(self.sources.left(kind) <= 0 for kind in self.kinds if kind not in self.failed)):
            return False
        working = tuple(kind for kind in self.kinds if kind not in self.failed)
        asked = {key[:3] for key in self.asked}
        paths = self.paths(working)
        if second:
            paths += self.paths(working, sure_only=True)
        for path in paths:
            i = self.rarest(path)
            ride = None if i is None else path.rides[i]
            if (ride and ride.kind in working and (ride.kind, ride.start.code, ride.end.code) not in asked
                    and (ride.kind != "flight" or self.flying_saves(ride))):
                return True
        return False

    def not_searched(self):
        """{kind: why nothing of this kind was asked}"""
        asked = {key[0] for key in self.asked}
        why = {}
        for kind in self.kinds:
            if kind in asked or kind in self.failed:
                continue
            if kind == "flight" and self.too_slow:
                hours = limits.FLIGHT_MUST_SAVE // 60
                why[kind] = f"flying could not save at least {hours} hour over driving"
            elif not self.cut:
                why[kind] = f"no likely route by {kind} was found between these places"
        return why
