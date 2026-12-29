from datetime import date

from schemas.planner import HotelOption, Trip
from providers.place_media import place_media
from providers.provider import coordinates, mapping, number, objects, option_id, serp_search, strings, text


def serp_hotel(trip: Trip, check_in: date, check_out: date, country: str | None = None,
               look_for: str | None = None, sort_by: int | None = None) -> list[HotelOption]:
    place = f"{trip.destination}, {country}" if country else trip.destination
    data = serp_search({
        "engine": "google_hotels",
        "q": f"{look_for} in {place}" if look_for else place,
        "check_in_date": check_in.isoformat(),
        "check_out_date": check_out.isoformat(),
        "adults": trip.adults,
        **({"children": len(trip.child_ages),
            "children_ages": ",".join(str(max(age, 1)) for age in trip.child_ages)} if trip.child_ages else {}),
        "currency": trip.currency,
        "hl": "en",
        **({"sort_by": sort_by} if sort_by else {}),
    })
    hotels = []
    for property_data in objects(data.get("properties")):
        name = text(property_data.get("name"))
        if not name:
            continue
        total_rate = mapping(property_data.get("total_rate"))
        price = number(total_rate.get("extracted_after_taxes_fees"))
        tax_inclusive = price is not None
        if price is None:
            price = number(total_rate.get("extracted_lowest"))
        hotel_class = text(property_data.get("hotel_class"))
        details = [
            hotel_class,
            text(property_data.get("description"))[:240],
            *strings(property_data.get("amenities"))[:12],
            *(text(place.get("name")) for place in objects(property_data.get("nearby_places"))[:5]),
        ]
        address = text(property_data.get("address")) or text(trip.destination)
        media = place_media(property_data, name, address, hotel=True)
        hotels.append(HotelOption(
            id=option_id("hotel", name.casefold(), text(property_data.get("property_token")) or address.casefold()),
            title=name,
            hotel_class=hotel_class or None,
            coordinates=coordinates(property_data),
            tax_inclusive=tax_inclusive,
            reviews=int(number(property_data.get("reviews")) or 0) or None,
            check_in_time=text(property_data.get("check_in_time")) or None,
            check_out_time=text(property_data.get("check_out_time")) or None,
            free_cancellation=property_data.get("free_cancellation") if type(property_data.get("free_cancellation")) is bool else None,
            media=media,
            source_url=media.source_url or media.website_url or media.maps_url,
            amenities=strings(property_data.get("amenities")),
            price=price if trip.rooms == 1 else None,
            currency=trip.currency,
            rating=number(property_data.get("overall_rating")),
            details=list(dict.fromkeys(filter(None, details))),
        ))
    return hotels
