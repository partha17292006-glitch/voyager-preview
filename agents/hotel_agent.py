from datetime import UTC, date, datetime

from core import tracing as workflow
from agents.worker import rank_matches, unique_options
from schemas.planner import SectionResult, Trip
from providers.serp_hotel import serp_hotel


def amenity_key(name: str) -> str:
    name = name.strip().casefold().replace("wi-fi", "wifi")
    return {"swimming pool": "pool", "outdoor pool": "pool", "indoor pool": "pool"}.get(name, name)


def search_hotels(work: dict, *, fetch=None) -> SectionResult:
    trip = Trip.model_validate(work["trip"])
    check_in = date.fromisoformat(work["check_in"])
    check_out = date.fromisoformat(work["check_out"])
    lookup = fetch or serp_hotel
    extra = {name: work[key] for name, key in (("country", "hotel_country"), ("look_for", "hotel_query")) if work.get(key)}
    options = lookup(trip, check_in, check_out, **extra)
    received = len(options)
    options = [option for option in options if trip.within_ceiling(option.price)]
    for required in trip.hotel_requirements or []:
        options = [option for option in options if any(
            required.strip().casefold() == item.strip().casefold()
            or (required.strip().casefold() not in {"indoor pool", "outdoor pool"}
                and amenity_key(required) == amenity_key(item))
            for item in option.amenities
        )]
    if trip.hotel_max_total:
        options = [option for option in options if option.price is not None and option.price <= trip.hotel_max_total]
    workflow.event("stays", "Filter stays", "done", received=received, eligible=len(options),
                   excluded=received-len(options), required=trip.hotel_requirements, limit=trip.hotel_max_total)
    options.sort(key=lambda option: (
        -rank_matches(option, trip.hotel_preferences),
        -(option.rating or 0),
        option.price if option.price is not None else float("inf"),
    ))
    options = unique_options(options, len(options) if work.get("dataset") or work.get("retain_all") else 10)
    message = f"Stay from {check_in} to {check_out} for {trip.adults} adult(s)."
    if not options:
        message = f"No hotels matched the stay from {check_in} to {check_out}."
    elif work.get("provisional_check_in"):
        message += " Check-in uses your departure date until you select a flight."
    if work.get("dataset") and any(h.price is not None and not h.tax_inclusive for h in options):
        message += " Some quotes may exclude taxes and fees."
    if trip.child_ages:
        message += f" Includes {len(trip.child_ages)} child(ren)."
    if trip.hotel_requirements and not options:
        message += " Required amenities could not be verified for a matching stay."
    if trip.rooms > 1:
        message += f" The provider cannot quote {trip.rooms} rooms together. Verify availability and total with the hotel."
    return SectionResult(
        section="hotel", status="ok" if options else "empty",
        options=options, message=message, fetched_at=datetime.now(UTC),
    )
