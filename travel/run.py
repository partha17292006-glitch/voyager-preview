"""The whole travel search: the direct road, the live checks in travel.search, then the routes to show.

Steps, log lines and errors never carry a typed address or its coordinates.
"""
import logging
from collections import Counter
from datetime import date
from functools import cache
from threading import Lock
from time import monotonic

from agents.routes import Drive, distance
from core import tracing, turn_limits
from providers import railcore
from providers.geoapify import MATRIX_CELLS
from providers.provider import ProviderError
from travel import combine, hubs, limits, roads
from travel import flights as flight_search
from travel.cache import TravelCache
from travel.costs import with_estimates
from travel.models import Hub, Service, TravelForm, TravelResponse
from travel.search import KINDS, PLURAL, Search, Spent, why_failed
from trip_agent.search import Cache

# What to change, by the reason routes were left out
ADVICE = {
    "over your maximum price": "raise your maximum price",
    "price not known, so it could not be checked against your maximum": "remove your maximum price",
    "over your maximum time": "allow more time",
    "leaves before your time": "choose an earlier time to leave after",
    "arrives after your time": "choose a later time to arrive by",
    "needs a night cab": "allow night cabs",
    "already too late to catch": "choose a later date",
    "no seats in your class": "choose any train class",
    "no seats": "try another date",
    "cancelled": "try another date",
    "did not connect": "try another date",
}
HUB_KIND = {"train": "station", "flight": "airport"}
log = logging.getLogger(__name__)


class Sources:
    """Where trains, stations, fares, flights and roads come from. Answers are remembered and real requests counted."""
    def __init__(self, cache=None, flight_cache=None):
        self.cache, self.flight_cache = cache or TravelCache(), flight_cache or Cache()
        self.requests = dict(trains=0, stations=0, flights=0, fares=0, roads=0)
        self.lock = Lock()
        self.kept = 0  # rail requests held back for the fare table

    def left(self, kind):
        """Real requests still allowed for "train" or "flight". Trains share theirs with stations and fares,
        and see less while some are kept for fares."""
        if kind == "flight":
            return limits.FLIGHT_REQUESTS - self.requests["flights"]
        used = sum(self.requests[name] for name in ("trains", "stations", "fares"))
        return limits.RAIL_REQUESTS - self.kept - used

    def _take(self, name):
        """Count one request before it is made, or say that none is left."""
        with self.lock:
            allowed = self.left("flight" if name == "flights" else "train") + self.kept * (name == "fares") > 0
            most = {"stations": limits.STATION_REQUESTS, "fares": limits.FARE_REQUESTS}.get(name)
            if allowed and (most is None or self.requests[name] < most):
                self.requests[name] += 1
                return True
            return False

    def trains(self, a, b, day):
        params = [a, b, day.isoformat()]
        saved = self.cache.get("trains-all", params, limits.TRAIN_CACHE_SECONDS)
        if saved is not None:
            return railcore.Trains(map(Service.model_validate, saved["trains"]), saved["unreserved"])
        if not self._take("trains"):
            raise Spent
        found = railcore.trains(a, b, day)
        self.cache.put("trains-all", params, {"trains": found, "unreserved": getattr(found, "unreserved", [])})
        return found

    def station(self, code):
        saved = self.cache.get("station", code, limits.STATION_CACHE_SECONDS)
        if saved is None:
            if not self._take("stations"):
                return None
            hub = railcore.station(code)
            saved = [hub] if hub else []
            self.cache.put("station", code, saved)
            return hub
        return Hub(**saved[0]) if saved else None

    def fare(self, number, a, b):
        """{class: fare per person} from the fare table, or None when no request is left."""
        params = [number, a, b]
        saved = self.cache.get("fares", params, limits.TRAIN_CACHE_SECONDS)
        if saved is None:
            if not self._take("fares"):
                return None
            saved = railcore.fares(number, a, b)
            self.cache.put("fares", params, saved)
        return saved

    def flights(self, a, b, day, adults, child_ages):
        if not self._take("flights"):
            raise Spent
        try:
            found, used = flight_search.flights(a, b, day, adults, child_ages, self.flight_cache)
        except ProviderError as exc:
            self._settle(getattr(exc, "requests", 0))
            raise
        self._settle(used)
        return found, used

    def _settle(self, used):
        """Correct the one flight request counted ahead: a cached answer is free."""
        with self.lock:
            self.requests["flights"] += used - 1

    def drives(self, sources, targets):
        with self.lock:
            self.requests["roads"] += 1
        return roads.drives(sources, targets)


class _Run:
    """The roads, fares and answer around one Search."""
    def __init__(self, form, now, sources, modes, rail_enabled, excluded_modes):
        self.form, self.now, self.sources = form, now, sources
        self.modes, self.excluded_modes, self.rail_enabled = modes, excluded_modes, rail_enabled
        self.kinds = tuple(kind for kind in KINDS if kind in modes)
        self.timetable = None  # the date of the installed timetable
        if "train" in self.kinds:
            self.timetable = hubs.load()[2]
        self.no_timetable = "train" in self.kinds and self.timetable is None
        if self.no_timetable:
            self.kinds = tuple(kind for kind in self.kinds if kind != "train")
        self.direct = None
        self.table = {}  # (point, point) -> Drive, or None for no road
        self.rough = False
        self.fare_failed = None
        self.search = None

    def measure(self, origins, targets):
        try:
            if not limits.time_for_provider():
                raise TimeoutError
            rows = self.sources.drives(origins, targets)
        except Exception as exc:
            log.warning("Road distances failed: %s", type(exc).__name__)
            rows = [[roads.rough(a, b) for b in targets] for a in origins]
        if any(drive and drive.modeled for row in rows for drive in row):
            self.rough = True
        return rows

    def measure_roads(self, services):
        """Every road combine.routes can ask about. Points too far apart for a cab get a rough one, unmeasured."""
        points = {"start": self.form.start, "end": self.form.end}
        firsts, lasts = {}, {}  # dicts, to keep the order
        for found in services:
            first, last = ((HUB_KIND[found.service.kind], code)
                           for code in (found.service.start_code, found.service.end_code))
            points[first], points[last] = found.start, found.end
            firsts[first] = lasts[last] = None
        wanted = [("start", key, limits.HUB_REACH_KM) for key in firsts]
        wanted += [(key, "end", limits.HUB_REACH_KM) for key in lasts]
        wanted += [(a, b, limits.CHANGE_KM) for a in lasts for b in firsts if a != b]
        near = {}
        for a, b, reach in wanted:
            one, other = points[a], points[b]
            if distance((one.lat, one.lon), (other.lat, other.lon)) > reach:
                self.table[a, b] = roads.rough(one, other)
            else:
                near[a, b] = None
        sources = list(dict.fromkeys(a for a, _ in near))
        targets = list(dict.fromkeys(b for _, b in near))
        width = min(len(targets), MATRIX_CELLS) or 1
        for left in range(0, len(targets), width):
            columns = targets[left:left + width]
            height = MATRIX_CELLS // len(columns)
            for top in range(0, len(sources), height):
                rows = sources[top:top + height]
                found = self.measure([points[a] for a in rows], [points[b] for b in columns])
                for a, row in zip(rows, found):
                    self.table.update({(a, b): drive for b, drive in zip(columns, row) if (a, b) in near})

    def road(self, a, b):
        drive = Drive(0, 0, False) if a == b else self.table[a, b]
        if drive and drive.km:
            mode = "walk" if drive.km < limits.SKIP_CAB_KM else "cab"
            if mode in self.excluded_modes:
                return None
        return drive

    def join(self, form):
        services = [found.service for found in self.search.services.values()]
        return combine.routes(form, services, self.road, self.now, self.direct, parts=self.search.parts())

    def fill_fares(self):
        """Ask the fare table about trains no other fare stands in for, those of the quickest routes first."""
        unknown = {}  # (departure, first line of its leg) -> key in the search
        for key in self.search.fareless():
            service = self.search.services[key].service
            unknown[service.departure, f"{service.number} {service.name}"] = key
        self.sources.kept = 0  # what was kept is used here
        if not self.rail_enabled or not unknown or self.sources.left("train") <= 0 or self.search.late():
            return
        routes, _ = self.join(self.form.model_copy(update={"max_price": None}))  # unpriced ones must be in it
        quickest = dict.fromkeys(
            key for route in sorted(routes, key=lambda route: route.minutes) for leg in route.legs
            if leg.mode == "train" and (key := unknown.get((leg.start, leg.details[0]))))
        # Then those no route shows yet, such as a slower train that a price could bring in
        rest = sorted(unknown.values(), key=lambda key: key[3] - key[2])  # by time on board
        for key in list(dict.fromkeys([*quickest, *rest]))[:limits.FARE_REQUESTS]:
            found = self.search.services[key]
            service = found.service
            try:
                fares = self.sources.fare(service.number, service.start_code, service.end_code)
            except Exception as exc:
                log.warning("A fare lookup failed: %s", type(exc).__name__)
                self.fare_failed = why_failed("train", exc)
                return
            if fares:
                self.search.services[key] = found._replace(service=with_estimates(service, fares))

    def find(self):
        if self.kinds or "cab" in self.modes:
            with tracing.step(None, "Measuring the road", kind="road") as output:
                self.direct = self.measure([self.form.start], [self.form.end])[0][0]
                output["rough"] = self.rough
        self.search = Search(self.form, self.sources, self.direct, self.now, self.kinds, self.excluded_modes,
                             compare_cab="cab" in self.modes, rail_live=self.rail_enabled)
        self.search.run()
        with tracing.step(None, "Joining and comparing routes", kind="compare"):
            self.measure_roads(self.search.services.values())
            self.fill_fares()
            return self.response(*self.join(self.form))

    def response(self, routes, refused):
        search = self.search
        if "cab" in self.modes:
            cab = combine.cab_only(self.form, self.direct, self.now)
            if isinstance(cab, str):
                search.leave_out("cab", cab, None)
            else:
                routes = [cab, *routes]
        priced = [route for route in routes if route.high is not None]
        unpriced = sorted((r for r in routes if r.high is None), key=lambda r: r.minutes)
        most = limits.SHOWN
        if not any("train" in route.kind for route in priced):  # keep places for trains without a fare
            most -= min(2, len(unpriced))
        options = combine.choose(priced, most)
        unpriced = unpriced[:limits.SHOWN - len(options)]
        shown = options + unpriced
        modes = {mode for route in shown for mode in route.kind.split("+")}
        trains = [leg for route in shown for leg in route.legs if leg.mode == "train"]
        unchecked = any(leg.seats == "unchecked" for leg in trains)
        live = any(leg.seats != "unchecked" for leg in trains)

        counts = refused + Counter({key: len(items) for key, items in search.left_out.items()})
        left = []
        for (kind, reason), count in counts.items():
            who = "Cab only" if kind == "cab" else f"{count} {kind if count == 1 else PLURAL[kind]}"
            left.append(f"{who} left out: {reason}.")

        missing = []
        if self.no_timetable:
            missing.append("Trains were not searched, because the train timetable is not installed here.")
        elif "train" in self.kinds and not self.rail_enabled:
            missing.append("Train fares and seats were not checked. Check them on IRCTC before booking.")
        for kind, why in search.failed.items():
            if kind == "train" and unchecked:
                which = "Some train" if live else "Train"
                missing.append(f"{which} fares and seats could not be checked because {why}, so trains are shown "
                               "from the timetable without them.")
                continue
            rest = [PLURAL[name] for name in PLURAL if name in modes]
            so = f", so only {' and '.join(rest)} are shown" if rest and kind not in modes else ""
            missing.append(f"{PLURAL[kind].title()} could not be checked because {why}{so}.")
        if self.fare_failed:
            missing.append(f"Some train fares could not be checked because {self.fare_failed}.")
        if self.rough:
            missing.append("Road distances could not be measured, so cab times and prices are rough estimates.")

        notes = []
        if any(leg.mode == "cab" for route in shown for leg in route.legs):
            notes.append("Cab prices and times are estimates. Tolls and parking are extra, and mountain roads can take longer.")
        if live:
            notes.append("Train seats and fares can be some hours or days old. Check on IRCTC before booking.")
        if unchecked:
            day = date.fromisoformat(self.timetable)
            notes.append(f"Trains without a fare come from a timetable of {day:%d %b %Y}.")
        if "train" in self.kinds:
            notes.append("Unreserved local and passenger trains are not included.")
        if any("+" in route.kind for route in shown):
            notes.append("Routes with a change use separate tickets. If the first one runs late, the next one does "
                         f"not wait and may not be refunded. We allow {limits.LATE_TRAIN} minutes for a late train "
                         f"and {limits.LATE_FLIGHT} for a late flight.")
        notes += search.notes
        notes += [f"{PLURAL[kind].title()} were not searched: {why}." for kind, why in search.not_searched().items()]
        if search.cut:
            notes.append("Some other routes could not be checked, because each search has a limit.")
        if not shown:
            advice = list(dict.fromkeys(ADVICE[reason] for _, reason in counts if reason in ADVICE))
            if search.failed:
                advice.append("try again later")
            if not advice:
                advice = ["try another date, or places nearer a station or airport"]
            notes.append(f"To find a route, {', or '.join(advice)}.")

        return TravelResponse(status="options" if shown else "nothing", options=options, unpriced=unpriced,
                              left_out=left, missing=missing, notes=notes, requests=dict(self.sources.requests),
                              links={"Check trains on IRCTC": limits.IRCTC}
                              if unchecked or self.no_timetable else {})


def find_routes(form: TravelForm, now, sources, emit=None, *, modes=("cab", *KINDS),
                rail_enabled=True, excluded_modes=frozenset()) -> TravelResponse:
    """The one entry point. `now` is naive Indian time and `emit` receives the steps for the page."""
    tokens = []
    if turn_limits.current.get() is None:
        tokens.append((turn_limits.current, turn_limits.current.set(  # 65 s from its start
            turn_limits.TurnLimits(monotonic() - (65 - limits.RUN_SECONDS)))))
    if emit:
        lock = Lock()

        def one_at_a_time(item):  # questions are asked from several threads
            with lock:
                emit(item)

        tokens += [(tracing.enabled, tracing.enabled.set(True)),
                   (tracing.outer_writer, tracing.outer_writer.set(one_at_a_time))]
    try:
        return _Run(form, now, sources, modes, rail_enabled, excluded_modes).find()
    finally:
        for variable, token in reversed(tokens):
            variable.reset(token)
