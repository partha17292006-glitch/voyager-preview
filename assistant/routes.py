"""Read-only local estimates and dated India journeys for the supervisor."""

from datetime import datetime, time, timedelta, timezone
from typing import Literal

from pydantic import Field, NaiveDatetime, ValidationError

from agents.routes import city_key, distance
from assistant.contracts import Inputs, Job, Result, Text, When
from assistant.quote_basis import attached_destination, party, quote_day
from providers.provider import ProviderError
from travel import hubs, limits, places, roads
from travel.cache import TravelCache
from travel.combine import night_cab
from travel.form import form_errors
from travel.models import Place, RouteOption, TravelForm
from travel.run import Sources, find_routes
from trip_agent.search import Cache

IST = timezone(timedelta(hours=5, minutes=30))
JOURNEY_MODES = ("cab", "train", "flight")
ESTIMATE_MODES = ("cab", "walk")
MODE_NAMES = {"taxi": "cab", "car": "cab", "drive": "cab", "rail": "train", "walking": "walk"}
REGIONS = {
    "andhra pradesh",
    "arunachal pradesh",
    "assam",
    "bihar",
    "chhattisgarh",
    "coorg",
    "goa",
    "gujarat",
    "haryana",
    "himachal pradesh",
    "india",
    "jammu and kashmir",
    "jharkhand",
    "karnataka",
    "kerala",
    "kodagu",
    "ladakh",
    "madhya pradesh",
    "maharashtra",
    "manipur",
    "meghalaya",
    "mizoram",
    "nagaland",
    "odisha",
    "punjab",
    "rajasthan",
    "sikkim",
    "tamil nadu",
    "telangana",
    "tripura",
    "uttar pradesh",
    "uttarakhand",
    "west bengal",
}
TRAIN_LINK = {"Check trains on IRCTC": limits.IRCTC}
_rail_cache, _flight_cache = TravelCache(), Cache()


class Routes(Job):
    tool: Literal["routes"] = "routes"
    action: Literal["estimate", "journey", "reuse"]
    origin: Text | None = None
    destination: Text | None = None
    day: When | None = None
    adults: int | None = None
    children: int | None = Field(None, ge=0, le=8, description="Supply child_ages when known.")
    child_ages: list[int] | None = Field(None, max_length=9)
    modes: list[Text] = Field(
        default_factory=list,
        max_length=8,
        description="Allowed main modes: cab, train, flight for journeys; cab or walk for estimates.",
    )
    exclude_modes: list[Text] = Field(
        default_factory=list,
        max_length=8,
        description="Excluded modes, including access cabs if cab is excluded.",
    )
    no_night_cabs: bool = False
    leave_after: time | None = None
    arrive_by: NaiveDatetime | None = None
    max_price: int | None = Field(None, gt=0)
    max_hours: float | None = Field(None, ge=1, le=96)
    train_class: str | None = Field(None, pattern=r"^[0-9A-Z]{2}$")


class _LocationError(ValueError):
    def __init__(self, message, *, choices=()):
        super().__init__(message)
        self.choices = list(choices)


def _key(value):
    return " ".join(value.casefold().split())


def _mode(value):
    key = _key(value)
    return MODE_NAMES.get(key, key)


def _requested_modes(job, available):
    wanted = {_mode(value) for value in job.modes}
    excluded = {_mode(value) for value in job.exclude_modes}
    default = available
    if job.action == "estimate":
        default = ("walk",) if "cab" in excluded else ("cab",)
    selected = [mode for mode in available if mode in (wanted or default) and mode not in excluded]
    return selected, sorted(wanted.difference(available).difference(excluded)), excluded


def _items(ctx):
    return [item for item in ctx.attached.get("items", []) if isinstance(item, dict)]


def _endpoints(job, ctx):
    if not job.refs:
        destination = job.destination or (attached_destination(ctx) if job.action == "journey" else None)
        return [job.origin, destination]
    items = {item.get("id"): item for item in _items(ctx)}
    if any(ref not in items for ref in job.refs):
        raise _LocationError("Which saved stops should I use? Select them from the attached trip.")
    if not job.origin and not job.destination:
        if job.action == "estimate" and 2 <= len(job.refs) <= 5:
            return job.refs
        if len(job.refs) == 2:
            return job.refs
    if len(job.refs) == 1 and bool(job.origin) != bool(job.destination):
        return [job.origin or job.refs[0], job.destination or job.refs[0]]
    raise _LocationError(
        "Which places should I use? Choose a start and a destination, or select up to five stops for an estimate."
    )


def _place(value, ctx):
    matched = [item for item in _items(ctx) if value == item.get("id")]
    if not matched:
        matched = [item for item in _items(ctx) if _key(value) == _key(item.get("title") or "")]
    if len(matched) > 1:
        raise _LocationError(f"Which saved stop named {value} should I use?")
    if matched:
        item = matched[0]
        title = item.get("title") or item.get("where")
        coordinates = item.get("coordinates")
        if isinstance(coordinates, (list, tuple)) and len(coordinates) == 2:
            try:
                return Place(label=title, lat=coordinates[0], lon=coordinates[1], country="in")
            except ValidationError:
                raise _LocationError("Choose a start and destination located in India.") from None
        where = item.get("where")
        value = f"{title}, {where}" if where and where != title else title
        if not value:
            raise _LocationError("Where is that saved stop?")
    if _key(value).removesuffix(", india").strip() in REGIONS:
        raise _LocationError(f"Which city or town in {value} should I use?")
    if 2 <= len(value) <= 5 and value.isupper() and value.isascii() and value.isalpha():
        hub = hubs.find("airport", value) or hubs.find("station", value)
        if hub:
            return Place(label=hub.name, lat=hub.lat, lon=hub.lon, country="in")
    if not limits.time_for_provider():
        raise TimeoutError
    matches = places.find_places(value)
    if len(matches) == 1:
        return matches[0]
    if matches and (known := city_key(value)):
        cities = [place for place in matches if city_key(place.label.split(",", 1)[0]) == known]
        if len(cities) == 1:
            return cities[0]
    if matches:
        raise _LocationError(
            f"Which location did you mean by {value}?", choices=[place.label for place in matches]
        )
    raise _LocationError(f"Where in India is {value}? Include its city or district.")


def _estimate(points, modes, unsupported):
    estimates = []
    for start, end in zip(points, points[1:]):
        if start.lat == end.lat and start.lon == end.lon:
            return Result(
                status="needs_input",
                message="Two consecutive stops resolve to the same place. Which separate stops should I use?",
            )
        direct = distance((start.lat, start.lon), (end.lat, end.lon))
        if "cab" in modes:
            try:
                drive = (
                    roads.drives([start], [end])[0][0]
                    if limits.time_for_provider()
                    else roads.rough(start, end)
                )
            except (ProviderError, TimeoutError):
                drive = roads.rough(start, end)
            basis = "rough road estimate" if drive and drive.modeled else "estimated driving route"
            if drive:
                estimates.append(
                    {
                        "origin": start.label,
                        "destination": end.label,
                        "mode": "cab",
                        "km": round(drive.km, 1),
                        "minutes": drive.minutes,
                        "basis": basis,
                    }
                )
        if "walk" in modes or ("cab" in modes and drive is None):
            estimates.append(
                {
                    "origin": start.label,
                    "destination": end.label,
                    "mode": "walk" if "walk" in modes else "cab",
                    "km": round(direct, 1),
                    "minutes": None,
                    "basis": "straight-line distance",
                }
            )
    return _estimate_result(estimates, unsupported)


def _estimate_result(estimates, unsupported):
    if not estimates:
        return Result(
            status="empty",
            message="None of the earlier estimates fit those modes.",
            facts={"unchecked_modes": unsupported},
        )
    details = []
    for estimate in estimates:
        duration = estimate["minutes"]
        measure = f"{estimate['km']:g} km" + (f", about {duration} minutes" if duration is not None else "")
        details.append(f"{estimate['origin']} to {estimate['destination']}: {measure} ({estimate['basis']}).")
    if unsupported:
        details.append(f"No estimates for {', '.join(unsupported)}.")
    incomplete = unsupported or any(
        estimate["minutes"] is None or estimate["basis"] == "rough road estimate" for estimate in estimates
    )
    return Result(
        status="partial" if incomplete else "ok",
        message=" ".join(details),
        facts={"estimates": estimates, "unchecked_modes": unsupported},
    )


def _departure(job, ctx):
    when = job.day if job.day is not None else ctx.attached.get("day")
    if when is None:
        raise _LocationError("What day would you like to leave?")
    try:
        day = quote_day(ctx, when)
    except (TypeError, ValueError) as exc:
        raise _LocationError(str(exc)) from None
    if job.arrive_by and job.arrive_by.date() < day:
        raise _LocationError("What is your arrival deadline? It should be on or after your departure date.")
    if job.leave_after and job.leave_after.tzinfo is not None:
        raise _LocationError("What time in India should the journey start after?")
    return day


def _party(job, ctx):
    adults = job.adults if job.adults is not None else ctx.attached.get("adults")
    if adults is not None and (type(adults) is not int or not 1 <= adults <= limits.MAX_PEOPLE):
        raise _LocationError("How many adults are traveling? The search supports 1 through 9 adults.")
    try:
        adults, ages, assumed = party(ctx, job.adults, job.children, job.child_ages)
    except ValueError as exc:
        raise _LocationError(str(exc)) from None
    if any(type(age) is not int or not 2 <= age <= 17 for age in ages):
        raise _LocationError(
            "The journey search supports child ages 2 through 17. Confirm the traveling party before searching."
        )
    return adults, ages, assumed


def _eligible(route: RouteOption, job, modes, excluded):
    return (
        all(kind in modes for kind in route.kind.split("+"))
        and all(leg.mode not in excluded or not leg.minutes for leg in route.legs)
        and (not job.no_night_cabs or not night_cab(route.legs))
        and (job.max_price is None or route.high is not None and route.high <= job.max_price)
        and (job.max_hours is None or route.minutes <= job.max_hours * 60)
        and (job.leave_after is None or route.start.time() >= job.leave_after)
        and (job.arrive_by is None or route.end <= job.arrive_by)
        and (
            job.train_class is None
            or all(
                leg.mode != "train"
                or len(leg.details) > 1
                and leg.details[1].partition(",")[0] == job.train_class
                for leg in route.legs
            )
        )
    )


def _reuse(job, ctx):
    previous = ctx.previous
    if previous is None:
        return Result(status="needs_input", message="Which earlier route search should I use?")
    if job.leave_after and job.leave_after.tzinfo is not None:
        return Result(status="needs_input", message="What time in India should the journey start after?")
    if estimates := previous.facts.get("estimates"):
        if (
            job.day is not None
            or job.no_night_cabs
            or job.leave_after
            or job.arrive_by
            or job.max_price is not None
            or job.max_hours is not None
        ):
            return Result(
                status="needs_input",
                message="Those estimates have no schedule or fare. Should I check a dated journey?",
            )
        if not (job.modes or job.exclude_modes):
            return previous
        modes, unsupported, _ = _requested_modes(job, ESTIMATE_MODES)
        kept = [estimate for estimate in estimates if estimate["mode"] in modes]
        return _estimate_result(kept, unsupported)
    try:
        day = quote_day(ctx, job.day).isoformat() if job.day is not None else None
    except (TypeError, ValueError) as exc:
        return Result(status="needs_input", message=str(exc))
    requested_basis = {
        "day": day,
        "adults": job.adults,
        "child_ages": job.child_ages,
        "origin": job.origin,
        "destination": job.destination,
    }
    if any(
        value is not None and value != previous.facts.get(key) for key, value in requested_basis.items()
    ) or (job.children is not None and job.children != len(previous.facts.get("child_ages", []))):
        return Result(
            status="needs_input",
            message="The earlier routes used a different journey or party. Should I search again?",
        )
    modes, unsupported, excluded = _requested_modes(job, JOURNEY_MODES)
    kept = [route for route in previous.routes if _eligible(route, job, modes, excluded)]
    facts = {**previous.facts, "reused": True}
    if unsupported:
        facts["unchecked_modes"] = sorted(set(facts.get("unchecked_modes", [])) | set(unsupported))
    if not kept:
        return Result(
            status="empty",
            message="None of the previously checked routes fit those constraints.",
            facts=facts,
        )
    return Result(
        status="partial" if unsupported or previous.status == "partial" else "ok",
        message="Showing the previously checked routes that fit.",
        routes=kept,
        facts=facts,
    )


def routes(job: Routes, ctx: Inputs) -> Result:
    if job.action == "reuse":
        return _reuse(job, ctx)
    available = ESTIMATE_MODES if job.action == "estimate" else JOURNEY_MODES
    modes, unsupported, excluded = _requested_modes(job, available)
    facts = {"unchecked_modes": unsupported}
    if not modes:
        message = (
            f"I can't check {', '.join(unsupported)} here." if unsupported else "Which travel mode may I use?"
        )
        return Result(status="empty" if unsupported else "needs_input", message=message, facts=facts)
    rail_enabled = limits.rail_enabled() if job.action == "journey" else False
    try:
        if job.action == "journey":
            day = _departure(job, ctx)
            adults, child_ages, assumed_adults = _party(job, ctx)
            if modes == ["train"] and not rail_enabled:
                return Result(
                    status="partial",
                    message="Train services were not checked. Check train schedules and availability on IRCTC.",
                    facts={"unchecked_modes": ["train", *unsupported], "links": TRAIN_LINK},
                )
        endpoint_values = _endpoints(job, ctx)
        if None in endpoint_values:
            return Result(
                status="needs_input",
                message=(
                    "Where are you starting?" if not endpoint_values[0] else "Where would you like to go?"
                ),
            )
        points = [_place(value, ctx) for value in endpoint_values]
        if job.action == "estimate":
            return _estimate(points, modes, unsupported)
        form = TravelForm(
            start=points[0],
            end=points[1],
            date=day,
            adults=adults,
            child_ages=child_ages,
            max_price=job.max_price,
            max_hours=job.max_hours,
            leave_after=job.leave_after,
            arrive_by=job.arrive_by,
            train_class=job.train_class,
            no_night_cabs=job.no_night_cabs,
        )
        if errors := form_errors(form, ctx.today):
            return Result(status="needs_input", message=" ".join(errors.values()))
        if not limits.time_for_provider():
            raise TimeoutError
        now = datetime.now(IST).replace(tzinfo=None)
        if now.date() != ctx.today:
            now = datetime.combine(ctx.today, time.min)
        found = find_routes(
            form,
            now,
            Sources(_rail_cache, _flight_cache),
            modes=modes,
            rail_enabled=rail_enabled,
            excluded_modes=excluded,
        )
    except _LocationError as exc:
        return Result(
            status="needs_input",
            message=str(exc),
            facts={"place_choices": exc.choices} if exc.choices else {},
        )
    except (ProviderError, TimeoutError):
        return Result(
            status="partial",
            message="The route lookup could not be completed. Please try again later.",
            facts=facts,
        )
    options = found.options + found.unpriced
    unchecked = [*unsupported, *(["train"] if "train" in modes and not rail_enabled else [])]
    facts.update(
        unchecked_modes=unchecked,
        notes=found.notes,
        missing=found.missing,
        left_out=found.left_out,
        links=found.links,
        day=day.isoformat(),
        adults=adults,
        child_ages=child_ages,
        origin=endpoint_values[0],
        destination=endpoint_values[1],
    )
    partial = bool(
        unchecked or found.missing or any("each search has a limit" in note for note in found.notes)
    )
    message = (
        "These are the door-to-door routes I could check."
        if options
        else "No eligible door-to-door route was found."
    )
    if found.missing:
        message += " " + " ".join(found.missing)
    if unsupported:
        message += f" I couldn't check {', '.join(unsupported)}."
    if assumed_adults and options:
        message += " Fares use one adult."
    return Result(
        status="partial" if partial else "ok" if options else "empty",
        message=message,
        routes=options,
        facts=facts,
    )
