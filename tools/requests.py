"""Independent searches. Validate every input before spending any provider quota."""
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import timedelta
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from agents.router import merge_trip, prepare
from agents.routes import candidates, city, distance
from core import tracing
from core.registry import MAX_BATCH, result_budget
from schemas.planner import Cabin, Currency, Trip, TripChanges, TurnUpdate
from tools.alternatives import lookup, normalized_changes
from tools.results import question, search_report, summarize

Place = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
When = str | Annotated[int, Field(ge=0, le=3650)]


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    currency: Currency | None = None
    preferences: str | None = Field(None, max_length=600, description="Traveler's preferences for this service only.")


class Party(Request):
    adults: int = Field(ge=1, le=9)
    child_ages: list[int] = Field(default_factory=list, max_length=8)


class Flight(Party):
    service: Literal["flight"]
    origin: Place
    destination: Place
    departure_date: When | None = None
    departure_dates: list[When] | None = Field(None, min_length=1, max_length=6, description="Alternative dates for this same route.")
    return_date: When | None = Field(None, description="Include for round trips only.")
    departure_airport: str | None = None
    arrival_airport: str | None = None
    cabin: Cabin | None = None
    nonstop: bool | None = None
    lowest_fare: bool = False
    departure_window: Literal["morning", "afternoon", "evening", "night"] | None = None
    max_price: int | None = Field(None, gt=0)


class Hotel(Party):
    service: Literal["hotel"]
    city: Place
    country: Place | None = None
    check_in: When
    check_out: When | None = None
    nights: int | None = Field(None, ge=1, le=30)
    rooms: int = Field(1, ge=1, le=9)
    required_amenities: list[Place] = Field(default_factory=list, max_length=12, description="Only mandatory amenities quoted verbatim from traveler messages. Omit inferred or suggested features.")
    max_total: int | None = Field(None, gt=0)
    look_for: str | None = Field(None, max_length=100, description="Search words to use beside the city.")


class Activity(Request):
    service: Literal["activity"]
    destination: Place
    days: int = Field(ge=1, le=30)
    start_date: When | None = None
    pace: Literal["relaxed", "balanced", "packed"] = "balanced"
    look_for: str | None = Field(None, max_length=100, description="Search words to use beside the city.")


class Search(BaseModel):
    requests: list[Annotated[Flight | Hotel | Activity, Field(discriminator="service")]] = Field(min_length=1, max_length=10,
        description="Each object must include service (flight, hotel, or activity) and that service's inputs.")
    refresh: bool = Field(False, description="Recheck prices instead of reusing matching evidence.")

    @classmethod
    def model_json_schema(cls, **kwargs):
        # Some native tool renderers omit referenced union fields and const values.
        schema = super().model_json_schema(**kwargs)
        definitions = schema.pop("$defs")
        items = schema["properties"]["requests"]["items"]
        variants = items["oneOf"]
        schema["properties"]["requests"]["items"] = {"anyOf": variants}
        for i, ref in enumerate(variants):
            variant = definitions[ref["$ref"].split("/")[-1]]
            fields = variant["properties"]
            service = fields.pop("service")
            service["enum"] = [service.pop("const")]
            variant["properties"] = {"service": service, **fields}
            variants[i] = variant
        return schema


def expand(request, today):
    def iso(value):
        return (today + timedelta(days=value)).isoformat() if isinstance(value, int) else value

    name = request.service
    fields = request.model_dump(exclude_none=True, exclude={"service", "departure_dates", "country", "look_for"})
    if "preferences" in fields:
        fields[name + "_preferences"] = fields.pop("preferences")
    mapping = {"city": "destination", "check_in": "check_in_date", "check_out": "check_out_date",
               "required_amenities": "hotel_requirements", "max_total": "hotel_max_total",
               "max_price": "flight_max_price", "start_date": "check_in_date"}
    fields = {mapping.get(k, k): v for k, v in fields.items()}
    for key in ("check_in_date", "check_out_date", "return_date"):
        if key in fields:
            fields[key] = iso(fields[key])
    dates = [None]
    if isinstance(request, Flight):
        if (request.departure_date is None) == (request.departure_dates is None):
            raise ValueError("Provide departure_date or departure_dates, exclusively.")
        dates = request.departure_dates or [request.departure_date]
    elif isinstance(request, Hotel) and request.country:
        fields["domestic_india"] = request.country.casefold() == "india"
    for departure in dates:
        if departure is not None:
            fields["departure_date"] = iso(departure)
        changes = TripChanges(**normalized_changes(dict(fields), Trip()))
        update = TurnUpdate(action="search", sections=[name], changes=changes)
        trip, _, errors = merge_trip(Trip(), update)
        if errors:
            raise ValueError(errors[0])
        work, missing = prepare(trip, [name], today, name == "flight", None)
        if missing:
            raise ValueError(missing[0])
        if name == "flight":
            origins = candidates(trip.origin, trip.departure_airport)
            destinations = candidates(trip.destination, trip.arrival_airport)
            if not origins or not destinations:
                raise ValueError("Supply the correct IATA airport code for the unresolved endpoint.")
            if len(origins) == 1 and origins == destinations:
                raise ValueError("Choose different departure and arrival airports.")
        if name == "hotel" and (trip.hotel_dates(None, False)[1] - trip.check_in_date).days > 30:
            raise ValueError("Choose a stay of at most 30 nights.")
        if name == "hotel" and request.country:
            work["hotel_country"] = request.country
        if name == "activity" and trip.check_in_date and trip.check_in_date < today:
            raise ValueError("Choose a current or future activity date.")
        work.update(manual=False, dataset=True, flight_only=name == "flight")
        criteria = dict(changes.model_dump(exclude_none=True), service=name)
        if work.get("hotel_country"):
            criteria["country"] = work["hotel_country"]
        if getattr(request, "look_for", None):
            work["activity_focus" if name == "activity" else "hotel_query"] = criteria["look_for"] = request.look_for
        yield trip, work, criteria


def check_evidence(group, trip):
    center = city(trip.destination) if trip.domestic_india is not False else None
    if center and group.section != "flight":
        valid = [o for o in group.options if not o.coordinates or distance(center, o.coordinates) <= 150]
        if len(valid) != len(group.options):
            group.message += " Excluded results far outside the requested area."
            group.options = valid
            if not valid:
                group.status = "empty"
    for item in group.options:
        if getattr(item, "journey", None):
            item.journey.labels = [v for v in item.journey.labels if v.casefold() != "best overall"]


def grounded_amenities(requirements, messages):
    """Verify provenance of exclusion filters without interpreting the user's intent."""
    def words(text):
        return " " + " ".join("".join(c if c.isalnum() else " " for c in text.casefold()).split()) + " "
    texts = [words(m) for m in messages]
    return all(words(r).strip() and any(words(r) in m for m in texts) for r in requirements)


def search(args, ctx):
    evidence = ctx.travel
    tasks = {}
    for index, request in enumerate(args.requests, 1):
        if isinstance(request, Hotel) and request.required_amenities and not grounded_amenities(
                request.required_amenities, evidence.traveler_text):
            return question("An exclusion filter has no traveler source. Omit inferred amenities and use preferences "
                            "for broad qualities. No searches ran.")
        try:
            for trip, work, criteria in expand(request, evidence.today):
                if getattr(evidence, "specialty", None) == "flight" and not trip.nonstop:
                    criteria.pop("nonstop", None)
                key = json.dumps(criteria, sort_keys=True)
                tasks[key] = trip, work, criteria
        except (ValueError, OverflowError) as exc:
            return question(f"Request {index} ({request.service}): {exc}")

    specialist = getattr(evidence, "specialty", None)
    results, jobs = {}, {}
    for key, (_, work, criteria) in tasks.items():
        cached = evidence.lookups.get((key, args.refresh))
        if cached is None and not args.refresh:
            cached = next((d.result for d in reversed(evidence.catalog.sources.values())
                           if d.criteria == criteria), None)
        if cached is not None:
            results[key] = cached
            tracing.event(None, cached.section.title(), "reused", kind="cache", options=len(cached.options))
        else:
            jobs[key] = work
    if specialist:
        left = evidence.allowances[specialist]
        for key, work in list(jobs.items()):
            needed = 2 if work["return_on"] else 1
            if left < needed:
                evidence.coverage[key] = dict(request=tasks[key][2], status="resource_limit")
                tracing.event(None, "Search allowance reached", "partial", service=specialist)
                del jobs[key], tasks[key]
            else:
                left -= needed
        if not tasks:
            return Report(status="partial", message="Search allowance reached. Use saved evidence.",
                          data={"reason": "resource_limit"})
    counts = Counter(tasks[k][2]["service"] for k in jobs)
    shares = {s: evidence.allowances[s] // n for s, n in counts.items()}
    for key, work in jobs.items():
        service = tasks[key][2]["service"]
        if shares[service] < (2 if work["return_on"] else 1):
            return question(f"Too many {service} lookups for this turn. Compare fewer at once.")

    with ThreadPoolExecutor(max_workers=MAX_BATCH) as pool:
        pending = {}
        for key, work in jobs.items():
            service = tasks[key][2]["service"]
            pending[key] = pool.submit(copy_context().run, lookup, evidence, service, work, shares[service], args.refresh)
        for key, job in pending.items():
            trip, _, criteria = tasks[key]
            group, spent = job.result()
            evidence.allowances[group.section] -= spent
            check_evidence(group, trip)
            if group.options:
                evidence.catalog.add(trip, group, criteria)
            evidence.lookups[key, args.refresh] = results[key] = group

    pages = {}
    for i, (key, (trip, work, criteria)) in enumerate(tasks.items(), 1):
        group = results[key]
        evidence.outcomes[key] = group.status
        if specialist:
            evidence.coverage[key] = dict(request=criteria, status=group.status, dataset_id=group.dataset_id,
                                          count=len(group.options), message=group.message[:180])
        page = summarize(group)
        page.data["request"] = tracing.clean(criteria)
        pages[f"{i}_{group.section}"] = page
    if len(pages) == 1:
        page = next(iter(pages.values()))
        # The individual preview was bounded before attaching its request.
        if len(page.model_dump_json(exclude_none=True)) > result_budget():
            page.data.pop("request", None)
    return search_report(pages)
