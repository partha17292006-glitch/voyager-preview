from datetime import date, datetime
from urllib.parse import urlencode

from core import tracing as workflow
from schemas.planner import FlightOption, Trip
from providers.provider import ProviderError, mapping, number, objects, option_id, serp_search, strings, text, web_url

CABIN_CODES = {"economy": 1, "premium_economy": 2, "business": 3, "first": 4}


def matches_cabin(group: dict, trip: Trip) -> bool:
    if not trip.cabin:
        return True
    return all(
        text(segment.get("travel_class")).strip().casefold().removesuffix(" class").replace(" ", "_") == trip.cabin
        for segment in objects(group.get("flights"))
    )


def flight_groups(data: dict) -> list[dict]:
    return objects(data.get("best_flights")) + objects(data.get("other_flights"))


def normalize(group: dict, currency: str, source_url: str) -> FlightOption | None:
    segments = objects(group.get("flights"))
    if not segments:
        return None
    start = mapping(segments[0].get("departure_airport"))
    end = mapping(segments[-1].get("arrival_airport"))
    try:
        departure = datetime.fromisoformat(text(start.get("time")))
        arrival = datetime.fromisoformat(text(end.get("time")))
    except ValueError:
        return None

    airlines = list(dict.fromkeys(text(s.get("airline")) for s in segments if s.get("airline")))
    route = " → ".join(code for code in (text(start.get("id")), text(end.get("id"))) if code)
    title = ", ".join(airlines) or route or "Flight"
    details = [route] if route else []
    for segment in segments:
        segment_start = mapping(segment.get("departure_airport"))
        segment_end = mapping(segment.get("arrival_airport"))
        leg = " → ".join(text(airport.get("id")) or text(airport.get("name")) for airport in (segment_start, segment_end))
        details.append(" · ".join(filter(None, (text(segment.get("flight_number")), leg, text(segment.get("travel_class"))))))
    details.extend(strings(group.get("extensions")))
    duration = number(group.get("total_duration"))
    identity = [text(s.get("flight_number")) for s in segments]
    cabins = {text(s.get("travel_class")).strip().casefold().removesuffix(" class").replace(" ", "_")
              for s in segments}
    cabin = next(iter(cabins)) if len(cabins) == 1 and cabins <= CABIN_CODES.keys() else None
    return FlightOption(
        id=option_id("flight", route, departure.isoformat(), arrival.isoformat(), *identity, cabin or "mixed"),
        cabin=cabin, numbers=[n for n in identity if n],
        title=title,
        source_url=source_url,
        departure=departure,
        arrival=arrival,
        price=number(group.get("price")),
        currency=currency,
        stops=len(segments) - 1,
        duration_minutes=int(duration) if duration is not None else None,
        details=list(dict.fromkeys(details))[:12],
    )


def matching_leg(group, trip, origin, destination, day, url) -> FlightOption | None:
    """Check the provider's actual itinerary against the requested direction and local date."""
    segments = objects(group.get("flights"))
    if not segments or (trip.nonstop and len(segments) != 1) or not matches_cabin(group, trip):
        return None
    start = mapping(segments[0].get("departure_airport"))
    end = mapping(segments[-1].get("arrival_airport"))
    if start.get("id") != origin or end.get("id") != destination:
        return None
    option = normalize(group, trip.currency, url)
    return option if option and option.departure.date() == day else None


def serp_flight(origin: str, destination: str, trip: Trip, return_on: date | None, *, return_limit: int = 2) -> tuple[list[FlightOption], str, str]:
    params = {
        "engine": "google_flights",
        "departure_id": origin,
        "arrival_id": destination,
        "outbound_date": trip.departure_date.isoformat(),
        "type": 1 if return_on else 2,
        "adults": trip.adults + sum(age >= 12 for age in trip.child_ages),
        **({"children": sum(age < 12 for age in trip.child_ages)} if any(age < 12 for age in trip.child_ages) else {}),
        "currency": trip.currency,
        "hl": "en",
    }
    if return_on:
        params["return_date"] = return_on.isoformat()
    if trip.cabin:
        params["travel_class"] = CABIN_CODES[trip.cabin]
    if trip.nonstop:
        params["stops"] = 1
    if trip.flight_max_price:
        params["max_price"] = trip.flight_max_price

    data = serp_search(params)
    url = web_url(mapping(data.get("search_metadata")).get("google_flights_url"))
    if not url:
        query = f"Flights from {origin} to {destination} on {trip.departure_date}"
        if return_on:
            query += f" returning {return_on}"
        url = "https://www.google.com/travel/flights?" + urlencode({"q": query})

    outbound = []
    groups = flight_groups(data)
    for group in groups:
        option = matching_leg(group, trip, origin, destination, trip.departure_date, url)
        if option:
            outbound.append((option, text(group.get("departure_token"))))
    workflow.event(None, "Check outbound flights", "done", origin=origin, destination=destination,
                   received=len(groups), eligible=len(outbound), excluded=len(groups)-len(outbound),
                   checks="Airports, date, cabin and stops")
    if not return_on:
        return [option for option, _ in outbound], "", url

    # SerpApi returns outbound choices first. Resolve return legs for up to two choices.
    eligible = [(option, token) for option, token in outbound if token]
    eligible.sort(key=lambda item: item[0].price if item[0].price is not None else float("inf"))
    seen_tokens = set()
    round_trips = []
    failures = []
    for option, token in eligible:
        if token in seen_tokens:
            continue
        if len(seen_tokens) >= return_limit:
            break
        seen_tokens.add(token)
        try:
            inbound_data = serp_search({**params, "departure_token": token})
        except ProviderError as exc:
            failures.append(exc)
            continue
        for group in flight_groups(inbound_data):
            inbound = matching_leg(group, trip, destination, origin, return_on, url)
            # Both times are local to the destination airport.
            if not inbound or inbound.departure.replace(tzinfo=None) <= option.arrival.replace(tzinfo=None):
                continue
            round_trips.append(option.model_copy(update={
                "id": option_id("flight", option.id, inbound.id),
                "cabin": option.cabin if option.cabin == inbound.cabin else None,
                "numbers": option.numbers + inbound.numbers,
                "price": inbound.price,
                "return_minutes": inbound.duration_minutes,
                "return_stops": inbound.stops,
                "return_departure": inbound.departure,
                "return_arrival": inbound.arrival,
                "details": [*option.details, "Return", *inbound.details],
            }))
    if failures and not round_trips:
        raise next((failure for failure in failures if failure.retryable), failures[0])
    if round_trips:
        note = f"Checked return legs for {len(seen_tokens)} outbound option(s)."
        if failures:
            note += " One return lookup failed."
        return round_trips, note, url
    return [], "", url
