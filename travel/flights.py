"""One-way economy flights between two airports, using the flight search Plan My Trip already has."""
from datetime import timedelta, timezone

from agents.routes import AIRPORTS
from schemas.planner import Trip
from travel.models import Service
from trip_agent import search

IST = timezone(timedelta(hours=5, minutes=30))


def _name(code):
    return AIRPORTS[code][2] if code in AIRPORTS else code


def _service(option, a, b, quoted_at):
    departure, arrival = (moment.replace(tzinfo=None) for moment in (option.departure, option.arrival))
    if arrival < departure:
        if not option.duration_minutes:
            return None
        arrival = departure + timedelta(minutes=option.duration_minutes)
    return Service(kind="flight", number=", ".join(option.numbers), name=option.title,
                   start_code=a, start_name=_name(a), end_code=b, end_name=_name(b),
                   departure=departure, arrival=arrival, price=round(option.price) if option.price else None,
                   stops=option.stops or 0, source="Google Flights", quoted_at=quoted_at,
                   link=option.source_url or "")


def flights(a: str, b: str, day, adults: int, child_ages: list[int], cache) -> tuple[list[Service], int]:
    """Return (flights, requests used). The price is for the whole group. At most one request is made."""
    trip = Trip(origin=_name(a), destination=_name(b), departure_airport=a, arrival_airport=b,
                departure_date=day, adults=adults, child_ages=list(child_ages), trip_type="one_way",
                currency="INR", cabin="economy")
    found = search.flights("flights", a, b, day, None, trip, cache, False, limit=1)
    quoted = found.quoted_at and found.quoted_at.astimezone(IST).replace(tzinfo=None)
    services = [service for option in found.options if (service := _service(option, a, b, quoted))]
    return services, found.requests
