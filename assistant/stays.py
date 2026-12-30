"""Undated accommodation discovery and verified stay totals."""

from collections import defaultdict
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Literal
from urllib.parse import urlencode

from pydantic import Field

from agents.routes import distance
from assistant.contracts import Inputs, Job, Result, Text, When
from assistant.discovery import GEOAPIFY, OSM, Area, nearby, point, resolve_area
from assistant.quote_basis import ChildAge, attached_destination, party, quote_day
from providers.provider import ProviderError, oldest_fare, option_id, refresh_fares
from providers.serp_hotel import serp_hotel
from providers.serp_maps import serp_maps
from schemas.planner import Currency, HotelOption, SectionResult, Trip
from trip_agent.form import MAX_NIGHTS
from trip_agent.models import Facility
from trip_agent.search import LOWEST_PRICE, has_facilities

HOTEL_CATEGORIES = {
    "hotel": "accommodation.hotel",
    "hostel": "accommodation.hostel",
    "homestay": "accommodation.guest_house",
    "apartment": "accommodation.apartment",
}


class Stays(Job):
    tool: Literal["stays"] = "stays"
    action: Literal["areas", "discover", "quote", "reuse"] = "discover"
    destination: Text | None = None
    area: Text | None = None
    property_name: Text | None = None
    search_for: Text | None = Field(
        None,
        description="Short retrieval terms for the property style, such as luxury hotels. Do not put personal details here.",
    )
    hotel_type: Literal["hotel", "resort", "hostel", "homestay", "apartment"] | None = None
    hotel_class: int | None = Field(
        None, ge=1, le=5, description="Hard hotel star-class requirement, distinct from the review score."
    )
    facilities: list[Facility] = Field(
        default_factory=list,
        max_length=14,
        description="Required amenities. Unknown evidence cannot meet a requirement.",
    )
    min_rating: float | None = Field(None, gt=0, le=5)
    check_in: When | None = None
    check_out: When | None = None
    nights: int | None = Field(None, ge=1, le=MAX_NIGHTS)
    adults: int | None = Field(None, ge=1, le=9)
    children: int | None = Field(None, ge=0, le=8, description="Supply child_ages separately when known.")
    child_ages: list[ChildAge] | None = Field(None, max_length=8)
    rooms: int | None = Field(None, ge=1, le=9)
    max_price: int | None = Field(None, gt=0)
    price_basis: Literal["nightly", "total"] | None = None
    currency: Currency | None = None


def search_link(place: str) -> str:
    return "https://www.google.com/travel/hotels?" + urlencode({"q": place})


def hotel_name(value: str) -> str:
    return " ".join(value.casefold().split())


def exact_property(title: str, property_name: str) -> bool:
    name = hotel_name(title)
    target = hotel_name(property_name)
    return name == target or name.split(",", 1)[0] == target


def query_words(job: Stays, property_name: str | None = None) -> str | None:
    if property_name:
        return property_name
    if job.search_for:
        return job.search_for
    if job.hotel_class:
        return f"{job.hotel_class}-star {job.hotel_type or 'hotel'}"
    if job.hotel_type:
        return job.hotel_type
    if job.facilities:
        return "hotels with " + ", ".join(name.replace("_", " ") for name in job.facilities)
    return None


def filter_hotel(option: HotelOption, job: Stays, nights: int | None, *, unpriced: bool = False) -> bool:
    if job.property_name and not exact_property(option.title, job.property_name):
        return False
    classes = {f"{job.hotel_class}-star hotel", f"{job.hotel_class}-star", f"{job.hotel_class} stars"}
    hotel_class = [option.hotel_class] if option.hotel_class else option.details
    if job.hotel_class and not (classes & {value.strip().casefold() for value in hotel_class}):
        return False
    if job.min_rating and (not option.rating or not (job.min_rating <= option.rating <= 5)):
        return False
    if job.facilities and not has_facilities(option, job.facilities):
        return False
    if job.max_price is None or unpriced:
        return True
    if not job.price_basis or not nights or option.price is None or not option.tax_inclusive:
        return False
    ceiling = job.max_price * (nights if job.price_basis == "nightly" else 1)
    return Decimal(str(option.price)) <= ceiling


def make_card(option, currency: str, *, verified_reviews: bool = False) -> HotelOption:
    media = option.media.model_copy(update={"photos": []}) if option.media else None
    return HotelOption(
        id=option_id("hotel", option.id),
        title=option.title,
        currency=currency,
        source_url=option.source_url,
        media=media,
        coordinates=option.coordinates,
        details=option.details,
        rating=option.rating if verified_reviews else None,
        reviews=option.reviews if verified_reviews else None,
    )


def area_suggestions(area: Area, listings, ctx: Inputs) -> Result:
    neighborhoods = defaultdict(list)
    for listing in listings:
        for detail in listing.details:
            if detail.startswith("Neighborhood: ") and listing.coordinates:
                neighborhoods[detail.removeprefix("Neighborhood: ")].append(listing.coordinates)
    items = [
        (item.get("title"), coordinates)
        for item in ctx.attached.get("items", [])
        if item.get("title") and (coordinates := point(item.get("coordinates")))
    ][:5]
    comparisons = []
    for name, coordinates in neighborhoods.items():
        access = [
            {
                "stop": title,
                "nearest_listed_stay_km": round(
                    min(distance(target, location) for location in coordinates), 1
                ),
            }
            for title, target in items
        ]
        comparisons.append({"name": name, "listings_seen": len(coordinates), "stop_distances": access})
    comparisons.sort(
        key=lambda row: (
            sum(stop["nearest_listed_stay_km"] for stop in row["stop_distances"]),
            -row["listings_seen"],
            row["name"],
        )
    )
    message = "These neighborhoods have accommodation listings in the checked area. Quietness, room prices and availability are unchecked."
    if items:
        message += " Distances from selected stops to the nearest retrieved accommodation are straight-line estimates."
    if not comparisons:
        message = "The listings did not identify separate neighborhoods. Share a specific area or a stop you want to stay near."
    return Result(
        status="ok" if comparisons else "empty",
        message=message,
        facts={"area": area.label, "neighborhoods": comparisons[:3], "sources": [GEOAPIFY, OSM]},
    )


def discover(job: Stays, ctx: Inputs, place: str) -> Result:
    try:
        area = resolve_area(place)
        if not area:
            return Result(status="needs_input", message=f"Which city or neighborhood do you mean by {place}?")
        if area.region and not area.place_id:  # no boundary to search, and its centre is not a town
            return Result(status="needs_input", message=f"Which town or neighborhood in {place} should I use?")
        category = HOTEL_CATEGORIES.get(job.hotel_type, "accommodation")
        review_lookup = bool(
            job.property_name
            or job.min_rating
            or job.hotel_class
            or job.facilities
            or job.search_for
            or job.hotel_type == "resort"
        )
        if review_lookup and job.action != "areas":
            query = f"{query_words(job, job.property_name) or 'hotels'} in {area.label}"
            mapped = serp_maps(query, area.label, job.currency or "INR", section="stay_listing")
            # A map result's type is evidence that it is an accommodation listing.
            categories = set(HOTEL_CATEGORIES) | {
                "resort",
                "lodging",
                "motel",
                "guest house",
                "bed & breakfast",
            }
            options = [
                make_card(option, job.currency or "INR", verified_reviews=True)
                for option in mapped
                if any(
                    set(detail.casefold().replace("-", " ").split()) & categories
                    or detail.casefold() in categories
                    for detail in option.details[:3]
                )
            ]
            sources = ["https://www.google.com/maps"]
        else:
            listings = nearby(area, (category,))
            if job.action == "areas":
                return area_suggestions(area, listings, ctx)
            options = [make_card(option, job.currency or "INR") for option in listings]
            sources = [GEOAPIFY, OSM]
    except (ProviderError, TimeoutError) as exc:
        return failure_result(place, "Accommodation listings are temporarily unavailable.", exc)
    options = [option for option in options if filter_hotel(option, job, None, unpriced=True)]
    status = "ok" if options else "empty"
    message = (
        "Availability and price unchecked."
        if options
        else "No accommodation listings matched the verified requirements."
    )
    if job.max_price and options:
        message += " Fit with the budget is unverified."
    if not options and (job.facilities or job.hotel_class):
        message += " Listings with unverified amenities or hotel class cannot meet a hard requirement."
    section = SectionResult(
        section="hotel",
        status=status,
        options=options,
        message=message,
        total_matches=len(options),
        fetched_at=datetime.now(UTC),
        source_url=search_link(area.label),
    )
    return Result(
        status=status,
        message=message,
        sections=[section],
        facts={"basis": {"area": area.label, "priced": False}, "sources": sources},
    )


def failure_result(place: str, message: str, error=None) -> Result:
    retryable = isinstance(error, TimeoutError) or bool(error and error.retryable)
    section = SectionResult(
        section="hotel", status="error", message=message, source_url=search_link(place), retryable=retryable
    )
    return Result(status="error", message=message, sections=[section])


def quote_fallback(job: Stays, area: Area, property_name: str | None, basis: dict, error) -> Result:
    place = f"{property_name or 'Hotels'} in {area.label}"
    message = "Hotel quotes could not be checked. Check the property or search link for availability."
    failed = failure_result(place, message, error)
    if job.max_price is not None or job.hotel_class or job.facilities or job.min_rating:
        return failed
    try:
        listings = nearby(area, (HOTEL_CATEGORIES.get(job.hotel_type, "accommodation"),))
    except (ProviderError, TimeoutError):
        return failed
    options = [
        make_card(listing, basis["currency"])
        for listing in listings
        if not property_name or exact_property(listing.title, property_name)
    ]
    if not options:
        return failed
    message += " These local listings have unchecked availability and prices."
    section = failed.sections[0].model_copy(
        update={"options": options, "status": "ok", "message": message, "total_matches": len(options)}
    )
    return Result(
        status="partial",
        message=message,
        sections=[section],
        facts={"basis": {"area": area.label, "priced": False}, "sources": [GEOAPIFY, OSM]},
    )


def reuse(job: Stays, ctx: Inputs) -> Result:
    previous = ctx.previous
    if not previous or not (
        sections := [section for section in previous.sections if section.section == "hotel"]
    ):
        return Result(status="needs_input", message="Which earlier hotel results should I use?")
    basis = previous.facts.get("basis", {})
    if job.max_price is not None and not job.price_basis:
        return Result(status="needs_input", message="Is that budget per night or for the entire stay?")
    try:
        dates = {
            key: quote_day(ctx, value).isoformat()
            for key in ("check_in", "check_out")
            if (value := getattr(job, key)) is not None
        }
    except ValueError as exc:
        return Result(status="needs_input", message=str(exc))
    keys = ("adults", "rooms", "child_ages", "nights", "destination")
    if (
        any(value != basis.get(key) for key, value in dates.items())
        or any(getattr(job, key) is not None and getattr(job, key) != basis.get(key) for key in keys)
        or job.area
        and job.area not in (basis.get("area"), basis.get("requested_area"))
        or job.children is not None
        and job.children != len(basis.get("child_ages") or [])
    ):
        return Result(
            status="needs_input",
            message="These results use a different location, date or occupancy. Should I search again?",
        )
    filtered = []
    for section in sections:
        options = [
            option
            for option in section.options
            if isinstance(option, HotelOption)
            and filter_hotel(option, job, basis.get("nights"))
            and (not job.currency or option.currency == job.currency)
        ]
        filtered.append(
            section.model_copy(
                update={
                    "options": options,
                    "status": "ok" if options else "empty",
                    "total_matches": len(options),
                }
            )
        )
    status = "ok" if any(section.options for section in filtered) else "empty"
    message = (
        "Using the earlier hotel results."
        if status == "ok"
        else "None of the earlier hotel results match these filters."
    )
    return Result(status=status, message=message, sections=filtered, facts=previous.facts)


def stays(job: Stays, ctx: Inputs) -> Result:
    if job.action == "reuse":
        return reuse(job, ctx)
    reference = ctx.previous if job.action == "quote" else None
    previous_basis = reference.facts.get("basis", {}) if reference else {}
    previous_hotels = (
        [
            option
            for section in reference.sections
            for option in section.options
            if isinstance(option, HotelOption)
        ]
        if reference
        else []
    )
    property_name = job.property_name or (previous_hotels[0].title if len(previous_hotels) == 1 else None)
    destination = job.destination or attached_destination(ctx)
    place = job.area or job.destination or previous_basis.get("area") or destination
    if job.area and job.destination and job.destination.casefold() not in job.area.casefold():
        place = f"{job.area}, {job.destination}"
    if not place:
        return Result(
            status="needs_input", message="Which destination or neighborhood would you like to stay in?"
        )
    if job.action != "quote":
        return discover(job, ctx, place)
    if job.check_in is None:
        prompt = (
            f"When would you like to check in at {property_name}?"
            if property_name
            else "When would you like to check in?"
        )
        if job.check_out is None and job.nights is None:
            prompt += " Please include the check-out date or number of nights."
        return Result(status="needs_input", message=prompt)
    if job.check_out is None and job.nights is None:
        return Result(
            status="needs_input",
            message="When would you like to check out, or how many nights will you stay?",
        )
    if job.max_price is not None and not job.price_basis:
        return Result(status="needs_input", message="Is that budget per night or for the entire stay?")
    try:
        check_in = quote_day(ctx, job.check_in)
        checkout_value = (
            job.check_out
            if job.check_out is not None
            else (check_in + timedelta(days=job.nights)).isoformat()
        )
        check_out = quote_day(ctx, checkout_value)
        adults, child_ages, adults_assumed = party(ctx, job.adults, job.children, job.child_ages)
    except (ValueError, OverflowError) as exc:
        return Result(status="needs_input", message=str(exc))
    night_count = (check_out - check_in).days
    if not 1 <= night_count <= MAX_NIGHTS or (job.nights is not None and job.nights != night_count):
        return Result(
            status="needs_input",
            message=f"Confirm a check-out date after check-in for a stay of up to {MAX_NIGHTS} nights. The dates and night count must agree.",
        )
    rooms = job.rooms or 1
    if rooms > adults + len(child_ages):
        return Result(status="needs_input", message="How many guests will use those rooms?")
    if 0 in child_ages and rooms == 1:
        return Result(
            status="needs_input",
            message="Check rates directly with the hotel for children under one.",
            facts={"source_url": search_link(f"{property_name or 'Hotels'} in {place}")},
        )
    return quote(
        job, place, property_name, check_in, check_out, night_count, rooms, adults, child_ages, adults_assumed
    )


def quote(
    job, place, property_name, check_in, check_out, night_count, rooms, adults, child_ages, adults_assumed
):
    try:
        area = resolve_area(place)
    except (ProviderError, TimeoutError) as exc:
        return failure_result(place, "The hotel search area could not be checked.", exc)
    if not area:
        return Result(status="needs_input", message=f"Which city or region do you mean by {place}?")
    currency = job.currency or "INR"
    link = search_link(f"{property_name or 'Hotels'} in {area.label}")
    basis = {
        "destination": job.destination,
        "area": area.label,
        "requested_area": place,
        "adults": adults,
        "child_ages": child_ages,
        "rooms": rooms,
        "nights": night_count,
        "currency": currency,
        "check_in": check_in.isoformat(),
        "check_out": check_out.isoformat(),
        "price_basis": "whole_stay",
        "priced": False,
    }
    if rooms > 1:
        message = "The hotel provider supplies rates for one room. Verify availability and the combined price for all rooms directly."
        return Result(
            status="partial",
            message=message,
            facts={"basis": basis, "source_url": link},
            sections=[SectionResult(section="hotel", status="empty", message=message, source_url=link)],
        )
    trip = Trip(destination=area.label, currency=currency, adults=adults, child_ages=child_ages, rooms=rooms)
    oldest = oldest_fare.set(None)
    refresh = refresh_fares.set(job.refresh)
    try:
        found = serp_hotel(
            trip,
            check_in,
            check_out,
            look_for=query_words(job, property_name),
            sort_by=LOWEST_PRICE if job.sort in {"price", "cheapest"} else None,
        )
        timestamp = oldest_fare.get() or datetime.now(UTC)
    except (ProviderError, TimeoutError) as exc:
        return quote_fallback(job, area, property_name, basis, exc)
    finally:
        oldest_fare.reset(oldest)
        refresh_fares.reset(refresh)
    options = {}
    for option in found:
        if (property_name and not exact_property(option.title, property_name)) or not filter_hotel(
            option, job, night_count
        ):
            continue
        old = options.get(option.id)
        if old is None or quote_order(option) < quote_order(old):
            options[option.id] = option
    message = f"{check_in:%d %b %Y} to {check_out:%d %b %Y}, {night_count} night(s), one room, {adults} adult(s), {len(child_ages)} child(ren). "
    message += "Rates are for the whole stay. Taxes are included where indicated. Payment and room conditions may vary by offer."
    if adults_assumed or job.rooms is None:
        message += " Search assumption: " + (
            "one adult and one room."
            if adults_assumed and job.rooms is None
            else "one adult." if adults_assumed else "one room."
        )
    if not options:
        message += " No offers matched the requested property and filters."
    if job.max_price is not None:
        message += " The price filter uses tax-inclusive totals. For a nightly budget, it checks the average across the stay."
    if options and not any(option.price is not None for option in options.values()):
        message += " The provider returned listings without rates."
    status = "ok" if options else "empty"
    section = SectionResult(
        section="hotel",
        status=status,
        options=list(options.values()),
        message=message,
        total_matches=len(options),
        fetched_at=timestamp,
        source_url=link,
    )
    basis["priced"] = any(option.price is not None for option in options.values())
    if basis["priced"] and not job.currency:
        section.message = message = message + " Prices in INR."
    return Result(status=status, message=message, sections=[section], facts={"basis": basis})


def quote_order(option: HotelOption):
    return option.price is None, not option.tax_inclusive, option.price or 0
