"""The places a typed name could mean. The typed text is never cached or logged."""
import re

from pydantic import ValidationError

from agents.routes import CITIES, city_key, distance, route_candidate
from providers.geoapify import geocode
from providers.provider import ProviderError, text
from travel.limits import KNOWN_CITY_KM, PLACE_MATCHES
from travel.models import Place

REGIONS = {"state", "county", "country"}  # Geoapify result types that are not a town


def label(item) -> str:
    """Geoapify's address without the postcode and country, ending in district and state."""
    state = text(item.get("state"))
    district = text(item.get("state_district")) or text(item.get("county"))
    skip = {text(item.get(key)).casefold() for key in ("country", "state", "state_code")}
    parts = [re.sub(r"\s*-?\s*\b\d{6}\b", "", part).strip() for part in text(item.get("formatted")).split(",")]
    parts = [part for part in parts if part.casefold() not in skip][:3]
    seen = {}
    for part in (*parts, district, state):
        if part:
            seen.setdefault(part.casefold(), part)
    return ", ".join(seen.values())[:200]


def offline(name) -> list[Place]:
    key = city_key(route_candidate(name))
    if not key:
        return []
    lat, lon = CITIES[key][:2]
    return [Place(label=f"{key.title()}, India", lat=lat, lon=lon, country="in")]


def find_places(typed: str, towns_only: bool = False) -> list[Place] | None:
    """With towns_only, a state, county or country gives None instead of a point standing in for it."""
    typed = typed.strip()
    if not 2 <= len(typed) <= 200:
        return []
    name = route_candidate(typed)
    town = city_key(name, regions=False)
    stand_in = towns_only and city_key(name) and not town  # a region the directory knows only by its main town
    try:
        results = geocode(typed)
    except ProviderError:
        if not stand_in and (found := offline(typed)):
            return found
        raise
    if towns_only and not town:
        best = next((item for item in results if item.get("country_code") == "in"), {})
        if best.get("result_type") in REGIONS:
            return None
    places = {}
    for item in results:
        if item.get("country_code") != "in":
            continue
        try:
            place = Place(label=label(item), lat=item.get("lat"), lon=item.get("lon"), country="in")
        except ValidationError:  # no name, or a point outside India
            continue
        places.setdefault(place.label.casefold(), place)
    found = list(places.values())
    # The service can miss a city, or know only its namesakes elsewhere.
    known = offline(typed) if not stand_in and (not found or city_key(typed)) else []
    # A school or college in the city is not the city, so the name must match too.
    missing = [city for city in known if not any(
        city_key(place.label.split(",")[0]) == city_key(typed)
        and distance((city.lat, city.lon), (place.lat, place.lon)) <= KNOWN_CITY_KM for place in found)]
    return (missing + found)[:PLACE_MATCHES]
