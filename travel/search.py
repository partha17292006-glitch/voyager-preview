"""The live check: take the best paths on the timetable, ask their rides, feed the answers back, and repeat.

The paths come from travel.network. No route shape is written here. A train nobody asked about is taken from the
timetable with no fare. Steps and log lines name only stations and airports, never what the traveler typed.
"""
import logging
import math
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import date, timedelta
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


class Found(NamedTuple):
    """A train or flight for the routes, from a live answer or from the timetable."""
    service: Service
    start: Hub
    end: Hub
    bookable: bool  # a live answer gave it and a seat can be asked for, so its fare is worth knowing


def _same_city(a, b):
    return distance((a.lat, a.lon), (b.lat, b.lon)) < limits.SAME_CITY_KM


def _repeats(one, other):
    """RailCore answers for whole cities, so two such train rides are one question."""
    if one.kind != other.kind:
        return False
    if one.kind == "flight":
        return (one.start.code, one.end.code) == (other.start.code, other.end.code)
    return _same_city(one.start, other.start) and _same_city(one.end, other.end)


def _among(ride, day, questions):
    return any(day == question.day and _repeats(ride, question.ride) for question in questions)


class Search:
    def __init__(self, form, sources, direct, now, kinds=KINDS, excluded_modes=frozenset(), compare_cab=True,
                 rail_live=True):
        self.form, self.sources, self.direct, self.now = form, sources, direct, now
        self.kinds, self.excluded_modes, self.compare_cab = kinds, excluded_modes, compare_cab
        self.live = tuple(kind for kind in kinds if kind != "train" or rail_live)  # the kinds that may be asked
        self.deadline = monotonic() + limits.EXTRA_STOP_SECONDS
        self.plan = None
        self.near = {}  # ("start" or "end", kind of hub, code) -> whether a cab there is within the limit
        self.pruned = set()  # what the plan was told to leave out
        self.tried = []  # every Question sent, so that none is sent twice
        self.answered = []  # those that got an answer
        self.gone = []  # (number, departure) of the trains a live answer called cancelled
        self.services = {}  # what tells a service apart -> Found
        self.whole, self.part = set(), set()  # (number, departure) asked as a path by itself, or as part of one
        self.stations = {}  # code -> Hub, or None when it could not be located
        self.left_out = {}  # (kind, reason) -> the services left out for it
        self.failed = {}  # kind -> why it could not be checked
        self.too_slow = False  # a flight was not worth asking
        self.cut = False  # a limit stopped an idea from being checked
        self.notes = {}  # as a dict, to keep each note once and in order

    def run(self):
        if not self.kinds:
            return
        excluded = self.excluded_modes | (set(KINDS) - set(self.kinds))
        road = self.direct.km if self.direct else math.inf
        with tracing.step(None, "Looking for the best paths", kind="paths"):
            self.plan = network.network().plan(self.form, road, self.now, excluded)
            paths = self.paths()
        while True:
            questions, pruned = self.questions(paths)
            if questions and self.late():
                self.cut = True
                break
            if not questions and not pruned:
                break
            self.ask(questions)
            with tracing.step(None, "Looking for the best paths", kind="paths"):
                paths = self.paths()
        self.fill(paths)

    def can_ask(self, kind):
        return kind in self.live and kind not in self.failed and self.sources.left(kind) > 0

    def paths(self):
        # A flight that can no longer be asked is never shown from a guess
        return self.plan.paths(flights=self.can_ask("flight"))

    def leave_out(self, kind, reason, key):
        self.left_out.setdefault((kind, reason), set()).add(key)

    def late(self):
        return monotonic() >= self.deadline or not limits.time_for_provider()

    def parts(self):
        """The services only ever looked for as a part of a longer path."""
        return frozenset(self.part - self.whole)

    def prune(self, paths):
        """Tell the plan what cannot be taken. Returns the other paths, and whether anything was new."""
        kept, new = [], False
        for path in paths:
            # shortcut: a train across one city is dropped here, not searched around; bar it in network.py if routes go missing
            if any(ride.kind == "train" and _same_city(ride.start, ride.end) for ride in path.rides):
                continue
            slow = [ride for ride in path.rides
                    if ride.kind == "flight" and not ride.real and not self.flying_saves(ride)]
            far = [(side, hub) for side, hub in (("start", path.rides[0].start), ("end", path.rides[-1].end))
                   if not self.in_reach(side, hub)]
            if not slow and not far:
                kept.append(path)
                continue
            self.too_slow = self.too_slow or bool(slow)
            for ride in slow:
                key = ride.start.code, ride.end.code
                new = new or key not in self.pruned
                self.pruned.add(key)
                self.plan.ban_flight(ride.start, ride.end)
            for side, hub in far:
                key = side, hub.kind, hub.code
                new = new or key not in self.pruned
                self.pruned.add(key)
                self.plan.rule_out(side, hub)
        return kept, new

    def unasked(self, ride):
        """Whether a live answer could still say something about this ride."""
        return not ride.real and not _among(ride, ride.departure.date(), self.tried)

    def questions(self, paths):
        """Up to AT_ONCE rides to ask, and whether the plan has to be searched again without asking.

        A direct train comes first, then the pair in most paths, then the longest.
        """
        paths, pruned = self.prune(paths)
        wanted = []  # [direct, paths it is in, km, Question]
        for path in paths:
            for ride in path.rides:
                if not self.unasked(ride) or not self.can_ask(ride.kind):
                    continue
                day, alone = ride.departure.date(), len(path.rides) == 1
                direct = alone and ride.kind == "train"
                same = next((row for row in wanted if _among(ride, day, [row[3]])), None)
                if same:
                    same[0], same[1] = same[0] or direct, same[1] + 1
                    same[3] = same[3]._replace(whole=same[3].whole or alone)
                else:
                    km = distance((ride.start.lat, ride.start.lon), (ride.end.lat, ride.end.lon))
                    wanted.append([direct, 1, km, Question(ride, day, alone)])
        asked = sum(question.ride.kind == "train" for question in self.tried)
        trains = min(limits.RAIL_AIM - asked, self.sources.left("train")) if self.can_ask("train") else 0
        room = {"train": trains, "flight": self.sources.left("flight")}
        found = []
        for *_, question in sorted(wanted, key=lambda row: (not row[0], -row[1], -row[2])):
            if len(found) < AT_ONCE and room[question.ride.kind] > 0:
                room[question.ride.kind] -= 1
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

    def ask(self, questions):
        """Ask these at the same time, then take in the answers in order."""
        if not questions:
            return
        self.tried += questions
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
                self.answered.append(question)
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
        if ride.kind == "flight":
            self.plan.fly(ride.start, ride.end, day, answer)
            if not answer:
                self.notes[f"No flight was found from {ride.start.name} to {ride.end.name} on {day:%d %b %Y}."] = None
            for service in answer:
                self.add(question, service, ride.start, ride.end, False)
            return
        unreserved = getattr(answer, "unreserved", ())
        for number in unreserved:
            self.leave_out("train", "no reserved class, so its fare is not known", number)
        if not answer and not unreserved and question.whole:
            self.notes[f"No direct train was found from {ride.start.name} to {ride.end.name} on this date."] = None
        learned = []
        for service in answer:
            seen = service.number, service.departure
            choice = None if cancelled(service) else train_choice(service, self.form)
            learned.append((service, choice and choice[1], None if choice is None else choice[3] == "yes"))
            if cancelled(service):
                self.gone.append(seen)
                self.leave_out("train", "cancelled", seen)
                continue
            ends = self.station(service.start_code), self.station(service.end_code)
            if all(ends):
                self.add(question, service, *ends, choice is not None and ends[0].code != ends[1].code)
            else:
                self.leave_out("train", "station could not be located", seen)
        self.plan.learn(ride.start, ride.end, day, learned)
        self.sources.kept = int(bool(self.fareless()))  # one rail request is left for the fare table

    def add(self, question, service, start, end, bookable):
        key = (service.kind, service.number, service.departure, service.arrival,
               service.start_code, service.end_code)
        self.services.setdefault(key, Found(service, start, end, bookable))  # the live answer goes in first
        (self.whole if question.whole else self.part).add((service.number, service.departure))

    def fill(self, paths):
        """Put in the timetable trains for the rides of the best paths that nobody asked about."""
        if self.plan is None:
            return
        if any(ride.kind == "flight" and not ride.real for path in paths for ride in path.rides):
            paths = paths + self.plan.paths(flights=False)
        for path in self.prune(paths)[0]:
            for ride in path.rides:
                day = ride.departure.date()
                if ride.kind != "train" or _among(ride, day, self.answered):
                    continue  # a pair that was answered has only what the answer gave
                if "train" in self.live and "train" not in self.failed and self.unasked(ride):
                    self.cut = True
                question = Question(ride, day, len(path.rides) == 1)
                for service in self.plan.between(ride.start, ride.end, day):
                    if any(service.number == number and abs(service.departure - departure) < timedelta(days=1)
                           for number, departure in self.gone):
                        continue
                    ends = self.station(service.start_code), self.station(service.end_code)
                    self.add(question, service, *ends, False)
        self.cut = self.cut or self.flight_left_unasked()

    def flight_left_unasked(self):
        """Whether the request limit kept a likely flight from being asked."""
        if "flight" not in self.live or "flight" in self.failed or self.sources.left("flight") > 0:
            return False
        return any(ride.kind == "flight" and self.unasked(ride) and self.flying_saves(ride)
                   for path in self.plan.paths() for ride in path.rides)

    def fareless(self):
        """The keys of the trains with no fare in any class, where no other train between the cities has one."""
        trains = [(key, found, any(option.fare is not None for option in found.service.classes))
                  for key, found in self.services.items() if found.service.kind == "train" and found.bookable]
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

    def not_searched(self):
        """{kind: why nothing of this kind was asked}"""
        searched = {question.ride.kind for question in self.answered}
        searched |= {found.service.kind for found in self.services.values()}
        why, form = {}, self.form
        # The search leaves out what breaks these, so no left-out line can say so
        limited = form.max_hours or form.arrive_by or form.leave_after or form.no_night_cabs
        where = "fits your time limits" if limited else "was found between these places"
        for kind in self.live:
            if kind in searched or kind in self.failed:
                continue
            if kind == "flight" and self.too_slow:
                hours = limits.FLIGHT_MUST_SAVE // 60
                why[kind] = f"flying could not save at least {hours} hour over driving"
            elif not self.cut:
                why[kind] = f"no likely route by {kind} {where}"
        return why
