"""Account-bound, short-lived form results for explicit discussion in chat."""

from base64 import urlsafe_b64decode, urlsafe_b64encode
from datetime import datetime, timedelta, timezone
import hmac
import os
from secrets import token_bytes
from time import time
from typing import Literal
from urllib.parse import urlencode
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from assistant.contracts import Result
from core.capacity import current
from providers.provider import option_id
from schemas.planner import ActivityOption, DayPlan, FlightOption, HotelOption, SectionResult, Visit
from travel.limits import IRCTC

TTL = 15 * 60
MAX_BYTES = 110_000  # under the chat request cap after base64 encoding
_process_key = token_bytes(32)
Tool = Literal["stays", "places", "routes", "flights"]
Entries = list[tuple[Tool, Result]]


class _Party(BaseModel):
    adults: int = Field(ge=1, le=9)
    child_ages: list[int] = Field(max_length=8)


class _Envelope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expires: int
    entries: Entries = Field(default_factory=list, max_length=6)
    plan_run: UUID | None = None
    party: _Party | None = None


def _signature(account, body):
    configured = os.getenv("VOYAGER_DISCUSSION_KEY")
    key = configured.encode("utf-8") if configured else _process_key
    message = b"voyager-discussion-v1\0" + account.encode() + b"\0" + body
    return urlsafe_b64encode(hmac.digest(key, message, "sha256")).decode("ascii")


def _issue(account, **data):
    payload = _Envelope(expires=int(time()) + TTL, **data).model_dump_json()
    raw = payload.encode("utf-8")
    if len(raw) > MAX_BYTES:
        return None
    body = urlsafe_b64encode(raw)
    return body.decode("ascii") + "." + _signature(account, body)


def unpack(account: str, token: str) -> Entries:
    """Validate the exact token before interpreting its payload or reading a saved plan."""
    unavailable = "This shared result is unavailable. Reopen the form results and share them again."
    try:
        if len(token) > 4 * ((MAX_BYTES + 2) // 3) + 45:
            raise ValueError
        body, supplied = token.split(".")
        encoded = body.encode("ascii")
        if not hmac.compare_digest(supplied, _signature(account, encoded)):
            raise ValueError
        envelope = _Envelope.model_validate_json(urlsafe_b64decode(encoded))
        if envelope.expires <= time():
            raise ValueError
    except (ValueError, TypeError, ValidationError):
        raise HTTPException(422, unavailable) from None
    if envelope.plan_run:
        customer = current.get()
        if not customer or customer.account != account:
            raise HTTPException(422, unavailable)
        from trip_agent.api import DatabasePlans
        from trip_agent.models import PlanResponse

        saved = DatabasePlans(customer.db).find(account, str(envelope.plan_run))
        if not saved:
            raise HTTPException(422, unavailable)
        return _plan_entries(PlanResponse.model_validate_json(saved[1]), envelope.party)
    if not envelope.entries:
        raise HTTPException(422, unavailable)
    return envelope.entries


def _historical(quoted_at):
    return bool(
        quoted_at
        and datetime.now(timezone.utc) - quoted_at.replace(tzinfo=quoted_at.tzinfo or timezone.utc)
        >= timedelta(minutes=15)
    )


def _map_public(title):
    return "https://www.google.com/maps/search/?" + urlencode({"api": 1, "query": title})


def _hotel(option):
    title = option.title[:180]
    return HotelOption(
        id=option.id,
        title=title,
        source_url=_map_public(title),
        currency=option.currency,
        price=option.price,
        rating=option.rating,
        reviews=option.reviews,
        coordinates=option.coordinates,
        tax_inclusive=option.tax_inclusive,
        free_cancellation=option.free_cancellation,
        amenities=[amenity[:80] for amenity in option.amenities[:20]],
    )


def _flight(option, origin_code, destination_code, quoted_at=None):
    query = f"Flights from {origin_code} to {destination_code} on {option.departure.date()}"
    if option.return_departure:
        query += f" returning {option.return_departure.date()}"
    return FlightOption(
        id=option.id,
        title=option.title[:140],
        currency=option.currency,
        price=option.price,
        source_url="https://www.google.com/travel/flights?" + urlencode({"q": query}),
        cabin=option.cabin,
        numbers=option.numbers[:8],
        quoted_at=option.quoted_at or quoted_at,
        departure=option.departure,
        arrival=option.arrival,
        duration_minutes=option.duration_minutes,
        stops=option.stops,
        return_departure=option.return_departure,
        return_arrival=option.return_arrival,
        return_minutes=option.return_minutes,
        return_stops=option.return_stops,
    )


def _activity(id, title, currency="INR", rating=None):
    title = title[:180]
    return ActivityOption(id=id, title=title, rating=rating, currency=currency, source_url=_map_public(title))


def _section(kind, options, *, days=(), quoted_at=None):
    return SectionResult(
        section=kind,
        status="ok",
        options=options,
        days=list(days),
        fetched_at=quoted_at,
        historical=_historical(quoted_at),
    )


def _hotel_result(
    options, quoted_at=None, *, start=None, end=None, party=None, travelers=None, source="Hotels form"
):
    basis = {
        "rooms": 1,
        "currency": options[0].currency,
        "price_basis": "whole_stay",
        "priced": any(option.price is not None for option in options),
    }
    if party:
        basis.update(party.model_dump())
    if start and end:
        basis.update(check_in=start.isoformat(), check_out=end.isoformat(), nights=(end - start).days)
    return Result(
        message="Previously displayed rates for one room for the whole stay. Rates can change.",
        facts={"basis": basis, "source": source, "travelers": travelers},
        sections=[_section("hotel", [_hotel(option) for option in options], quoted_at=quoted_at)],
    )


def hotels(account, form, response):
    options = response.options + response.unpriced
    if not options:
        return None
    result = _hotel_result(
        options,
        response.quoted_at,
        start=form.check_in,
        end=form.check_out,
        party=_Party(adults=form.adults, child_ages=form.child_ages),
        travelers=form.adults + len(form.child_ages),
    )
    return _issue(account, entries=[("stays", result)])


def itinerary(account, response):
    options, days = {}, []
    for day in response.days:
        visits = []
        for stop in day.visits:
            key = option_id("activity", stop.title, stop.url or "")
            options.setdefault(key, _activity(key, stop.title, rating=stop.rating))
            visits.append(
                Visit(
                    activity_id=key,
                    start=stop.start,
                    end=stop.end,
                    travel_minutes=stop.travel_minutes,
                    provisional=stop.hours_unknown or stop.estimated,
                )
            )
        days.append(
            DayPlan(
                day=day.day,
                on_date=day.on_date,
                visits=visits,
                return_minutes=day.return_minutes,
                activity_ids=[visit.activity_id for visit in visits],
                incomplete_route=day.return_estimated,
            )
        )
    if not options:
        return None
    result = Result(
        message="Previously displayed sightseeing schedule. Travel times are estimates.",
        facts={"source": "Itinerary form"},
        sections=[_section("activity", list(options.values()), days=days)],
    )
    return _issue(account, entries=[("places", result)])


def travel(account, form, response):
    routes = response.options + response.unpriced
    if not routes:
        return None
    names = {form.start.label: "Start", form.end.label: "Destination"}
    public = []
    for route in routes:
        legs = [
            leg.model_copy(
                update={
                    "start_name": names.get(leg.start_name, leg.start_name),
                    "end_name": names.get(leg.end_name, leg.end_name),
                    "details": [],
                    "link": "",
                }
            )
            for leg in route.legs
        ]
        # First and last endpoint names belong to this traveler, even if a provider reformatted them.
        if legs:
            legs[0].start_name = "Start"
            legs[-1].end_name = "Destination"
        public.append(route.model_copy(update={"legs": legs}))
    unchecked = ["train"] if IRCTC in response.links.values() else []
    facts = dict(
        day=form.date.isoformat(),
        adults=form.adults,
        child_ages=form.child_ages,
        source="Travel form",
        unchecked_modes=unchecked,
        links={"Check trains on IRCTC": IRCTC} if unchecked else {},
    )
    result = Result(
        status="partial" if response.missing else "ok",
        routes=public,
        facts=facts,
        message="Previously displayed door-to-door options. Estimates and availability can change.",
    )
    return _issue(account, entries=[("routes", result)])


def _flight_entry(options, origin, destination, party, quoted_at, message):
    options = [_flight(option, origin, destination, quoted_at) for option in options]
    basis = dict(
        origin_airport=origin, destination_airport=destination, origin=origin, destination=destination
    )
    if party:
        basis.update(party.model_dump())
    return "flights", Result(
        message=message,
        facts={"basis": basis, "source": "Plan My Trip"},
        sections=[_section("flight", options, quoted_at=quoted_at)],
    )


def _plan_flight(card, returning):
    flight = card.trip.flight
    split = flight.stops + 1
    complete = len(flight.numbers) == split + (flight.return_stops or 0) + 1
    return FlightOption(
        id=option_id("flight", flight.id, "return" if returning else "outbound"),
        title=card.back_airline if returning else card.out_airline,
        source_url="",
        currency=flight.currency,
        price=card.back_price if returning else card.out_price,
        departure=flight.return_departure if returning else flight.departure,
        arrival=flight.return_arrival if returning else flight.arrival,
        duration_minutes=flight.return_minutes if returning else flight.duration_minutes,
        stops=(flight.return_stops or 0) if returning else flight.stops,
        cabin=flight.cabin,
        numbers=(flight.numbers[split:] if returning else flight.numbers[:split]) if complete else [],
    )


def _plan_entries(response, party):
    origin = response.route.origin_code if response.route else ""
    destination = response.route.destination_code if response.route else ""
    quoted_at = response.oldest_quote
    entries = []
    if response.plans:
        cards = response.plans
        flights = [card.trip.flight for card in cards]
        for returning, start, end in ((False, origin, destination), (True, destination, origin)):
            options = [
                _plan_flight(card, returning)
                for card in cards
                if not returning or card.trip.flight.return_departure and card.trip.flight.return_arrival
            ]
            if options:
                direction = "Return" if returning else "Outbound"
                entries.append(
                    _flight_entry(
                        options,
                        start,
                        end,
                        party,
                        quoted_at,
                        f"{direction} fares from the displayed plans, as separate one-way quotes.",
                    )
                )
        starts = {flight.arrival.date() for flight in flights}
        ends = {flight.return_departure.date() for flight in flights if flight.return_departure}
        entries.append(
            (
                "stays",
                _hotel_result(
                    [card.trip.hotel for card in cards],
                    quoted_at,
                    party=party,
                    start=next(iter(starts)) if len(starts) == 1 else None,
                    end=next(iter(ends)) if len(ends) == 1 else None,
                    travelers=cards[0].trip.party,
                    source="Plan My Trip",
                ),
            )
        )
        options, days = {}, []
        for card in cards:
            trip = card.trip
            for day in trip.days:
                for visit in day.visits:
                    if title := trip.places.get(visit.activity_id):
                        options.setdefault(
                            visit.activity_id, _activity(visit.activity_id, title, trip.currency)
                        )
                if card is cards[0]:
                    visits = [
                        Visit(
                            activity_id=visit.activity_id,
                            start=visit.start,
                            end=visit.end,
                            travel_minutes=visit.travel_minutes,
                            provisional=visit.provisional,
                        )
                        for visit in day.visits
                        if visit.activity_id in options
                    ]
                    days.append(
                        DayPlan(
                            day=day.day,
                            on_date=day.on_date,
                            visits=visits,
                            return_minutes=day.return_minutes,
                            travel_minutes=day.travel_minutes,
                            activity_ids=[visit.activity_id for visit in visits],
                            incomplete_route=day.incomplete_route,
                        )
                    )
        totals = [
            dict(
                plan=card.label,
                low_minor=card.trip.low_minor,
                high_minor=card.trip.high_minor,
                currency=card.trip.currency,
                travelers=card.trip.party,
                includes_unknowns=bool(card.trip.unknowns),
            )
            for card in cards
        ]
        entries.append(
            (
                "places",
                Result(
                    message="Places from the displayed plans and the first plan's schedule.",
                    facts={"plans": totals, "source": "Plan My Trip"},
                    sections=[_section("activity", list(options.values()), days=days)],
                ),
            )
        )
    elif found := response.results:
        if found.outbound:
            entries.append(
                _flight_entry(
                    found.outbound, origin, destination, party, quoted_at, "Displayed outbound fares."
                )
            )
        if found.returning:
            entries.append(
                _flight_entry(
                    found.returning, destination, origin, party, quoted_at, "Displayed return fares."
                )
            )
        if found.hotels:
            entries.append(
                ("stays", _hotel_result(found.hotels, quoted_at, party=party, source="Plan My Trip"))
            )
        if found.places:
            places = [
                _activity(option.id, option.title, option.currency, option.rating) for option in found.places
            ]
            entries.append(
                (
                    "places",
                    Result(
                        message="Displayed place suggestions.",
                        facts={"source": "Plan My Trip"},
                        sections=[_section("activity", places)],
                    ),
                )
            )
    return entries


def plan(account, response, form=None):
    party = _Party(adults=form.adults, child_ages=form.child_ages) if form else None
    if response.plans:
        return _issue(account, plan_run=response.run_id, party=party)
    entries = _plan_entries(response, party)
    return _issue(account, entries=entries) if entries else None
