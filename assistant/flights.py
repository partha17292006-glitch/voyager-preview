"""Airport guidance and bounded, dated party fares using the existing provider."""

import re
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import UTC, date, datetime, time
from typing import Annotated, Literal
from urllib.parse import urlencode

from pydantic import Field, StringConstraints

from agents.routes import AIRPORTS, candidates, city, city_key, distance, route_candidate
from assistant.contracts import Inputs, Job, Result, Text, When
from assistant.discovery import Area, resolve_area
from assistant.quote_basis import ChildAge, attached_destination, party, quote_day
from providers.provider import ProviderError, oldest_fare, refresh_fares
from providers.serp_flight import serp_flight
from schemas.planner import Cabin, Currency, FlightOption, SectionResult, Trip
from trip_agent.search import in_window
from voyager.airports import SAME_COUNTRY, WORLD, main_airport, plain, world

Iata = Annotated[str, StringConstraints(to_upper=True, pattern=r"^[A-Za-z]{3}$")]
NEARBY_KM = 300  # how far an airport may be from a place and still be offered for it


class Flights(Job):
    tool: Literal["flights"] = "flights"
    action: Literal["airports", "quote", "reuse"] = "quote"
    origin: Text | None = None
    destination: Text | None = None
    origin_airport: Iata | None = None
    destination_airport: Iata | None = None
    outbound: list[When] = Field(
        default_factory=list,
        max_length=6,
        description="Departure dates or offsets from today. Do not derive from the hotel dates.",
    )
    return_on: When | None = None
    round_trip: bool | None = None
    adults: int | None = Field(None, ge=1, le=9)
    children: int | None = Field(None, ge=0, le=8, description="Supply child_ages separately when known.")
    child_ages: list[ChildAge] | None = Field(None, max_length=8)
    cabin: Cabin | None = None
    nonstop: bool | None = None
    departure_window: Literal["morning", "afternoon", "evening", "night"] | None = None
    leave_after: time | None = None
    arrive_before: time | None = Field(
        None, description="A hard local arrival time cutoff. Also supply arrival_on if constrained to a date."
    )
    arrival_on: When | None = None
    max_price: int | None = Field(None, gt=0, description="Maximum fare for the whole party.")
    currency: Currency | None = None


def search_link(origin: str, destination: str, day: date, return_on: date | None) -> str:
    query = f"Flights from {origin} to {destination} on {day}"
    if return_on:
        query += f" returning {return_on}"
    return "https://www.google.com/travel/flights?" + urlencode({"q": query})


def airport_row(code: str, point=None) -> dict:
    row = {"code": code, "name": AIRPORTS[code][2] if code in AIRPORTS else WORLD[code][0]}
    if code in WORLD:
        row["city"], row["country"] = WORLD[code][1:3]
    if point and code in AIRPORTS:  # only the India directory has coordinates
        row["straight_line_km"] = round(distance(point, AIRPORTS[code]))
    return row


def nearest_airports(point) -> list[dict]:
    ranked = sorted((distance(point, airport), code) for code, airport in AIRPORTS.items())
    return [airport_row(code, point) for km, code in ranked[:3] if km <= NEARBY_KM]


def place_airports(place: str) -> tuple[str | None, list[dict], Area | None]:
    """(airport to search without asking, airports to offer, the geocoded area if one was needed)."""
    name = route_candidate(place) or place
    if key := city_key(name.casefold(), regions=False):
        location = city(key)
        rows = [airport_row(code, location) for code in candidates(key, None)]
        if not rows:
            return None, nearest_airports(location), None
        return rows[0]["code"] if len(rows) == 1 else main_airport(key), rows, None
    spelled, _, country = plain(place).partition(",")
    country = country.strip()
    # plain() empties other scripts, and an empty name would match unrelated airports.
    codes = world(place, country) if spelled else []
    if country:
        codes = [code for code in codes if plain(WORLD[code][2]) == SAME_COUNTRY.get(country, country)]
    rows = [airport_row(code) for code in codes[:6]]
    pick = codes[0] if len(codes) == 1 else None
    if any(plain(WORLD[code][1]) == spelled for code in codes):
        return pick, rows, None
    written = re.fullmatch("[A-Z]{3}", place)
    try:
        area = resolve_area(place)
    except (ProviderError, TimeoutError):
        if not codes:
            raise
        area = None
    # The geocoder matches prefixes, so a written code is a region only when the whole name agrees.
    if area and area.region and (not written or plain(area.label.split(",")[0]) == plain(place)):
        return None, rows or nearest_airports(area.coordinates), area
    if written and (place in AIRPORTS or place in WORLD):
        return place, [airport_row(place)], None
    if codes:
        return pick, rows, None
    return None, nearest_airports(area.coordinates) if area else [], area


def listed_airports(rows: list[dict]) -> str:
    return ", ".join(
        f"{row['code']} ({row['name']}"
        + (f", about {row['straight_line_km']} km" if "straight_line_km" in row else "")
        + ")"
        for row in rows
    )


def airport_advice(place: str, fixed: str | None) -> Result:
    area = None
    if fixed:
        rows = [airport_row(fixed)] if fixed in AIRPORTS or fixed in WORLD else []
    else:
        try:
            _, rows, area = place_airports(place)
        except (ProviderError, TimeoutError):
            return Result(
                status="needs_input",
                message=f"I could not look up {place} right now. Which city or airport do you mean?",
            )
    if not rows:
        return Result(status="needs_input", message=f"Which city or airport do you mean by {place}?")
    reference = f"an approximate central point of {place}" if area and area.region else place
    return Result(
        message=f"These are directory airports. Distances shown are straight-line estimates from {reference}. "
        "Check flight service and ground transfer times for your dates.",
        facts={"place": place, "airports": rows, "distance_reference": reference},
    )


def resolve_airport(place: str, fixed: str | None, direction: str) -> tuple[str | None, str, list[dict]]:
    if fixed:
        if fixed in AIRPORTS or fixed in WORLD:
            return fixed, "", [airport_row(fixed)]
        return None, f"I could not find airport code {fixed}. Which airport should I search {direction}?", []
    try:
        pick, rows, area = place_airports(place)
    except (ProviderError, TimeoutError):
        question = f"I could not look up {place} right now. Which city or airport should I search {direction}?"
        return None, question, []
    if pick:
        return pick, "", rows
    if area and area.region:
        question = f"Which town or airport in or near {place} should I search flights {direction}?"
        start = f"an approximate central point of {place}"
    else:
        question = f"Which city or airport should I search {direction} for {place}?"
        start = place
    if rows:
        question += f" Options include {listed_airports(rows)}."
    if any("straight_line_km" in row for row in rows):
        question += f" Distances are straight lines from {start}."
    return None, question, rows


def eligible(
    option: FlightOption, job: Flights, arrival_on: date | None, *, cabin: Cabin | None = None
) -> bool:
    return (
        (not job.nonstop or (option.stops == 0 and (not option.return_departure or option.return_stops == 0)))
        and (not (cabin or job.cabin) or option.cabin == (cabin or job.cabin))
        and (job.max_price is None or (option.price is not None and option.price <= job.max_price))
        and (not job.departure_window or in_window(option.departure, job.departure_window))
        and (job.leave_after is None or option.departure.time() >= job.leave_after.replace(tzinfo=None))
        and (job.arrive_before is None or option.arrival.time() < job.arrive_before.replace(tzinfo=None))
        and (arrival_on is None or option.arrival.date() == arrival_on)
    )


def reuse(job: Flights, ctx: Inputs) -> Result:
    previous = ctx.previous
    if not previous or not (
        sections := [section for section in previous.sections if section.section == "flight"]
    ):
        return Result(status="needs_input", message="Which earlier flight results should I use?")
    try:
        days = {quote_day(ctx, value) for value in job.outbound}
        return_on = quote_day(ctx, job.return_on) if job.return_on is not None else None
        arrival_on = quote_day(ctx, job.arrival_on) if job.arrival_on is not None else None
    except ValueError as exc:
        return Result(status="needs_input", message=str(exc))
    basis = previous.facts.get("basis", {})
    for key in ("adults", "child_ages", "origin", "destination", "origin_airport", "destination_airport"):
        value = getattr(job, key)
        saved = basis.get(key)
        if isinstance(value, str) and isinstance(saved, str):
            value, saved = plain(value), plain(saved)
        if value is not None and value != saved:
            return Result(
                status="needs_input",
                message="These fares use a different route or party. Should I search for new fares?",
            )
    if job.children is not None and job.children != len(basis.get("child_ages") or []):
        return Result(
            status="needs_input", message="These fares use a different party. Should I search for new fares?"
        )
    filtered = []
    for section in sections:
        options = [
            option
            for option in section.options
            if isinstance(option, FlightOption)
            and eligible(option, job, arrival_on)
            and (not days or option.departure.date() in days)
            and (not return_on or (option.return_departure and option.return_departure.date() == return_on))
            and (job.round_trip is None or bool(option.return_departure) == job.round_trip)
            and (not job.currency or option.currency == job.currency)
        ]
        filtered.append(
            section.model_copy(
                update={
                    "options": options,
                    "more_flights": [],
                    "status": "ok" if options else "empty",
                    "total_matches": len(options),
                }
            )
        )
    message = "Using the previously checked fares."
    if not any(section.options for section in filtered):
        message = "None of the earlier fares match these filters."
    return Result(
        status="ok" if any(section.options for section in filtered) else "empty",
        message=message,
        sections=filtered,
        facts=previous.facts,
    )


def fetch_day(job: Flights, trip: Trip, day: date, return_on: date | None):
    fallback = search_link(trip.departure_airport, trip.arrival_airport, day, return_on)
    oldest = oldest_fare.set(None)
    refresh = refresh_fares.set(job.refresh)
    try:
        found, note, source = serp_flight(
            trip.departure_airport,
            trip.arrival_airport,
            trip.model_copy(update={"departure_date": day}),
            return_on,
        )
        now = oldest_fare.get() or datetime.now(UTC)
        return found, note, source or fallback, now, None
    except (ProviderError, TimeoutError) as exc:
        return [], "", fallback, None, exc
    finally:
        oldest_fare.reset(oldest)
        refresh_fares.reset(refresh)


def flights(job: Flights, ctx: Inputs) -> Result:
    if job.action == "reuse":
        return reuse(job, ctx)
    destination = job.destination or (None if job.destination_airport else attached_destination(ctx))
    if job.action == "airports":
        place = job.destination or job.destination_airport or job.origin or job.origin_airport or destination
        if not place:
            return Result(
                status="needs_input", message="Which city, region or airport would you like to compare?"
            )
        return airport_advice(place, job.destination_airport or job.origin_airport)
    origin = job.origin or job.origin_airport
    destination = destination or job.destination_airport
    if not origin or not destination:
        missing = (
            "origin and destination"
            if not origin and not destination
            else "origin" if not origin else "destination"
        )
        return Result(status="needs_input", message=f"What is your flight {missing}?")
    departure, from_question, from_rows = resolve_airport(origin, job.origin_airport, "from")
    arrival, to_question, to_rows = resolve_airport(destination, job.destination_airport, "to")
    if not departure or not arrival:
        return Result(
            status="needs_input",
            message=" ".join(filter(None, (from_question, to_question))),
            facts={"origin_airports": from_rows, "destination_airports": to_rows},
        )
    if departure == arrival:
        return Result(status="needs_input", message="Choose different departure and arrival airports.")
    if not job.outbound:
        return Result(
            status="needs_input",
            message="When would you like to fly? A date or a few dates to compare will work.",
        )
    if job.round_trip and job.return_on is None:
        return Result(status="needs_input", message="What date would you like to fly back?")
    if job.round_trip is False and job.return_on is not None:
        return Result(
            status="needs_input", message="Should I search for a one-way fare or include that return date?"
        )
    try:
        days = sorted({quote_day(ctx, value) for value in job.outbound})
        return_on = quote_day(ctx, job.return_on) if job.return_on is not None else None
        arrival_on = quote_day(ctx, job.arrival_on) if job.arrival_on is not None else None
        adults, children, adults_assumed = party(ctx, job.adults, job.children, job.child_ages)
    except ValueError as exc:
        return Result(status="needs_input", message=str(exc))
    if return_on and return_on < days[-1]:
        return Result(
            status="needs_input", message="The return date must be on or after each departure date."
        )
    if any(age < 2 for age in children):
        return Result(
            status="needs_input",
            message="This fare search cannot price children under two. Please check infant fares with the airline.",
            facts={"source_url": search_link(departure, arrival, days[0], return_on)},
        )
    trip = Trip(
        origin=origin,
        destination=destination,
        departure_airport=departure,
        arrival_airport=arrival,
        adults=adults,
        child_ages=children,
        cabin=job.cabin or "economy",
        nonstop=job.nonstop,
        flight_max_price=job.max_price,
        currency=job.currency or "INR",
        trip_type="round_trip" if return_on else "one_way",
        return_date=return_on,
    )
    if len(days) == 1:
        checked = [fetch_day(job, trip, days[0], return_on)]
    else:
        with ThreadPoolExecutor(max_workers=min(4, len(days))) as pool:
            pending = [pool.submit(copy_context().run, fetch_day, job, trip, day, return_on) for day in days]
            checked = [future.result() for future in pending]
    return flight_result(job, trip, days, return_on, arrival_on, adults_assumed, checked)


def flight_result(job, trip, days, return_on, arrival_on, adults_assumed, checked):
    options, coverage, notes, timestamps = {}, [], [], []
    retryable = False
    for day, (found, note, source, timestamp, failure) in zip(days, checked):
        matches = [option for option in found if eligible(option, job, arrival_on, cabin=trip.cabin)]
        incomplete_return = "failed" in note
        checked_status = "unavailable" if failure else "partial" if incomplete_return else "checked"
        coverage.append(
            {"day": day.isoformat(), "status": checked_status, "matches": len(matches), "source_url": source}
        )
        if failure:
            retryable |= isinstance(failure, TimeoutError) or failure.retryable
            continue
        retryable |= incomplete_return
        timestamps.append(timestamp)
        if note:
            notes.append(f"{day:%d %b}: {note}")
        for option in matches:
            previous = options.get(option.id)
            if previous is None or (
                option.price is not None and (previous.price is None or option.price < previous.price)
            ):
                options[option.id] = option.model_copy(update={"quoted_at": timestamp})
    kind = "round trip" if return_on else "one way"
    message = f"{trip.departure_airport} to {trip.arrival_airport}, {kind}, {trip.cabin.replace('_', ' ')}. "
    message += f"Fares are for {trip.adults} adult(s) and {len(trip.child_ages)} child(ren). Ground transfers are extra."
    if adults_assumed:
        message += " Assumed one adult."
    if not job.currency and options:
        message += " Prices in INR."
    if not job.cabin:
        message += " Assumed economy."
    if not return_on and job.round_trip is None:
        message += " Searched one way."
    failed = [row["day"] for row in coverage if row["status"] == "unavailable"]
    if failed:
        message += " Could not check " + ", ".join(failed) + "."
    if timestamps and not options:
        message += " No matching fares were returned for the checked dates."
    if notes:
        message += " " + " ".join(notes)
    section = SectionResult(
        section="flight",
        status="ok" if options else "empty" if timestamps else "error",
        message=message,
        options=list(options.values()),
        fetched_at=min(timestamps, default=None),
        total_matches=len(options),
        source_url=coverage[0]["source_url"],
        retryable=retryable,
    )
    basis = {
        "origin": trip.origin,
        "destination": trip.destination,
        "origin_airport": trip.departure_airport,
        "destination_airport": trip.arrival_airport,
        "cabin": trip.cabin,
        "currency": trip.currency,
        "adults": trip.adults,
        "child_ages": trip.child_ages,
        "price_basis": "party_fare",
        "trip_type": trip.trip_type,
        "return_on": return_on.isoformat() if return_on else None,
    }
    status = (
        "error"
        if not timestamps
        else "partial" if failed or any("failed" in note for note in notes) else section.status
    )
    return Result(
        status=status, message=message, sections=[section], facts={"basis": basis, "coverage": coverage}
    )
