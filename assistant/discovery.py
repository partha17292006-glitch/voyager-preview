"""Small, typed lookups for public points of interest."""

from dataclasses import dataclass
from urllib.parse import quote, urlencode

from agents.routes import city, distance
from providers import geoapify
from providers.place_media import https
from providers.provider import ProviderError, mapping, number, objects, option_id, request_json, strings, text
from schemas.planner import ActivityOption, PlaceMedia
from travel.places import REGIONS

GEOAPIFY = "https://www.geoapify.com/"
PLACES_URL = "https://api.geoapify.com/v2/places"
OSM = "https://www.openstreetmap.org/copyright"
# Geoapify scores: how well a result matches the text, and how well known the place is, both from 0 to 1.
CONFIDENT = 0.5  # "uttar predesh" gives small towns at 0.25
SAME_SPOT_KM = 1  # entries this close with one name are parts of one place
BETTER_KNOWN = 0.1  # Paris in France is 0.37 above Paris in Texas; towns called Bandra are level
BOUNDARIES = {"city", "suburb", "district", "neighbourhood", "village", "town"} | REGIONS


@dataclass(frozen=True)
class Area:
    label: str
    coordinates: tuple[float, float]
    place_id: str | None = None
    region: bool = False


def point(value):
    if isinstance(value, (tuple, list)) and len(value) == 2:
        lat, lon = value
        if (
            type(lat) in (int, float)
            and type(lon) in (int, float)
            and -90 <= lat <= 90
            and -180 <= lon <= 180
        ):
            return lat, lon
    return None


def resolve_area(name: str) -> Area | None:
    known = city(name, regions=False)
    try:
        # For a directory city, its known position below discards names that only start the same way.
        candidates = geoapify.autocomplete(name) if known else geoapify.search(name)
    except ProviderError:
        if known:
            return Area(name, tuple(known[:2]))
        raise
    found, importance = [], {}
    for row in candidates:
        coords = point((row.get("lat"), row.get("lon")))
        label = text(row.get("formatted"))[:200]
        rank = mapping(row.get("rank"))
        confidence = number(rank.get("confidence"))
        if not coords or not label or (confidence is not None and confidence < CONFIDENT):
            continue
        boundary = text(row.get("place_id")) if row.get("result_type") in BOUNDARIES else None
        area = Area(label, coords, boundary or None, row.get("result_type") in REGIONS)
        found.append(area)
        importance[area] = number(rank.get("importance")) or 0
    if known:
        return next(
            (
                area
                for area in found
                if not area.region and area.place_id and distance(area.coordinates, known) < 30
            ),
            Area(name, tuple(known[:2])),
        )
    if not found:
        return None

    def head(value):
        return value.split(",")[0].strip().casefold()

    # The exact name first: Bali before Bali Island.
    best, *others = sorted(found, key=lambda area: head(area.label) != head(name))
    # An unqualified name shared by distant places needs a region, unless this one is far better known.
    # A town does not rival a region.
    if "," not in name and any(
        head(area.label) == head(best.label)
        and distance(area.coordinates, best.coordinates) > 45
        and importance[best] - importance[area] < BETTER_KNOWN
        for area in others
        if area.region or not best.region
    ):
        return None
    return best


def map_link(coords):
    return "https://www.openstreetmap.org/?" + urlencode({"mlat": coords[0], "mlon": coords[1]})


def canonical(value):
    return " ".join(value.replace("’", "'").casefold().split())


def standout(matches) -> ActivityOption | None:
    """The one place meant by a name that several map entries share, or None when the map cannot tell."""
    if not matches:
        return None
    best, *others = sorted(matches, key=lambda m: -m[1])
    if not others or best[1] - others[0][1] >= BETTER_KNOWN:
        return best[0]
    sights = [option for option, _ in matches if option.details[0].startswith("tourism.")]
    if len(sights) == 1:
        return sights[0]
    chosen = (sights or [best[0]])[0]
    if all(distance(chosen.coordinates, option.coordinates) <= SAME_SPOT_KM for option, _ in matches):
        return chosen
    return None


def named_landmark(area: str, name: str) -> ActivityOption | None:
    """Require the exact name and matching location in the provider's address fields."""
    scope = {canonical(part) for part in area.split(",") if part.strip()}
    if not scope:
        return None
    data = request_json(
        "Geoapify",
        "GET",
        geoapify.BASE + "/geocode/search",
        params={
            "text": f"{name}, {area}",
            "format": "json",
            "limit": 5,
            "lang": "en",
            "apiKey": geoapify._key(),
        },
    )
    if data.get("error") or not isinstance(data.get("results"), list):
        raise ProviderError("Geoapify", retryable=False)
    matches = {}
    for row in objects(data["results"]):
        coords = point((row.get("lat"), row.get("lon")))
        title = text(row.get("name"))
        if not coords or canonical(title) != canonical(name):
            continue
        regions = {
            canonical(text(row.get(k)))
            for k in (
                "city",
                "county",
                "suburb",
                "district",
                "state_district",
                "state",
                "country",
                "village",
                "town",
                "municipality",
            )
        }
        if not scope.issubset(regions):
            continue
        key = text(row.get("place_id")) or f"{title.casefold()}:{coords[0]:.4f}:{coords[1]:.4f}"
        link = map_link(coords)
        option = ActivityOption(
            id=option_id("activity", "geoapify", key),
            title=title,
            coordinates=coords,
            currency="INR",
            source_url=link,
            media=PlaceMedia(maps_url=link),
            details=[text(row.get("category")) or "Map location", text(row.get("formatted"))[:180]],
        )
        matches[key] = option, number(mapping(row.get("rank")).get("importance")) or 0
    return standout(matches.values())


def articles(picks) -> dict:
    """Places the map lists under another name: the article called exactly that, if its opening names the area too."""
    data = request_json(
        "Wikipedia",
        "GET",
        "https://en.wikipedia.org/w/api.php",
        headers={"User-Agent": "Voyager travel planner/1.0"},
        params={
            "action": "query",
            "format": "json",
            "formatversion": 2,
            "redirects": 1,
            "titles": "|".join(dict.fromkeys(name for name, _ in picks)),
            "prop": "coordinates|extracts",
            "colimit": "max",
            "exintro": 1,
            "explaintext": 1,
            "exlimit": "max",
        },
    )
    answer = mapping(data.get("query"))
    follows = {row.get("from"): row.get("to") for step in ("normalized", "redirects") for row in objects(answer.get(step))}
    pages = {page.get("title"): page for page in objects(answer.get("pages"))}
    found = {}
    for name, area in picks:
        title = name
        for _ in range(3):  # a spelling, then a redirect
            title = follows.get(title, title)
        page = pages.get(title, {})
        loc = next(iter(objects(page.get("coordinates"))), {})
        coords, opening = point((loc.get("lat"), loc.get("lon"))), canonical(text(page.get("extract")))
        if not coords or not all(canonical(part) in opening for part in area.split(",")):
            continue
        url = "https://en.wikipedia.org/wiki/" + quote(title.replace(" ", "_"))
        found[name, area] = ActivityOption(
            id=option_id("activity", "wikipedia", title),
            title=name,
            source_url=url,
            currency="INR",
            coordinates=coords,
            details=["Wikipedia landmark article"],
            media=PlaceMedia(source_url=url, maps_url=map_link(coords)),
        )
    return found


def nearby(
    area: Area, categories: tuple[str, ...], *, radius: int | None = None, limit: int = 20
) -> list[ActivityOption]:
    lat, lon = area.coordinates
    local = radius is not None or not area.place_id
    search_radius = radius or 15_000
    search_filter = f"circle:{lon},{lat},{search_radius}" if local else f"place:{area.place_id}"
    params = {
        "categories": ",".join(categories),
        "filter": search_filter,
        "limit": min(20, limit),
        "apiKey": geoapify._key(),
    }
    if local:
        params["bias"] = f"proximity:{lon},{lat}"
    data = request_json("Geoapify", "GET", PLACES_URL, params=params)
    if data.get("error") or not isinstance(data.get("features"), list):
        raise ProviderError("Geoapify Places", retryable=False)
    options = {}
    for feature in objects(data["features"]):
        row = mapping(feature.get("properties"))
        title = text(row.get("name"))[:180]
        coords = point((row.get("lat"), row.get("lon")))
        if not title or not coords or (local and distance(area.coordinates, coords) > search_radius / 1000):
            continue
        categories_found = strings(row.get("categories"))
        match = next(
            (
                name
                for name in categories
                if any(tag == name or tag.startswith(name + ".") for tag in categories_found)
            ),
            None,
        )
        if not match:
            continue
        source = map_link(coords)
        contact = mapping(row.get("contact"))
        website = https(row.get("website")) or https(contact.get("website"))
        locality = next(
            (
                value
                for field in ("suburb", "neighbourhood", "district")
                if (value := text(row.get(field))[:120])
            ),
            "",
        )
        details = [match, text(row.get("formatted"))[:180]]
        if locality:
            details.append(f"Neighborhood: {locality}")
        key = text(row.get("place_id")) or f"{title.casefold()}:{coords[0]:.4f}:{coords[1]:.4f}"
        option = ActivityOption(
            id=option_id("activity", "geoapify", key),
            title=title,
            source_url=source,
            currency="INR",
            coordinates=coords,
            details=list(filter(None, details)),
            media=PlaceMedia(website_url=website, maps_url=source),
        )
        options.setdefault(option.id, option)
    return list(options.values())


def landmarks(area: Area, query: str, *, radius: int = 20_000) -> list[ActivityOption]:
    """Match place articles and validate their coordinates against the resolved area."""
    lat, lon = area.coordinates
    search = request_json(
        "Wikipedia",
        "GET",
        "https://en.wikipedia.org/w/api.php",
        headers={"User-Agent": "Voyager travel planner/1.0"},
        params={
            "action": "query",
            "format": "json",
            "formatversion": 2,
            "generator": "search",
            "gsrsearch": f"{query} {area.label}",
            "gsrlimit": 20,
            "prop": "coordinates",
        },
    )
    if search.get("error"):
        raise ProviderError("Wikipedia", retryable=False)
    found = []
    pages = objects(mapping(search.get("query")).get("pages"))
    for page in sorted(pages, key=lambda page: page["index"] if isinstance(page.get("index"), int) else 99):
        title = text(page.get("title"))
        loc = next(iter(objects(page.get("coordinates"))), {})
        coords = point((loc.get("lat"), loc.get("lon")))
        if not title or len(title) > 180 or not coords or distance((lat, lon), coords) > radius / 1000:
            continue
        if title.casefold() == area.label.split(",")[0].casefold():
            continue
        url = "https://en.wikipedia.org/wiki/" + quote(title.replace(" ", "_"))
        found.append(
            ActivityOption(
                id=option_id("activity", "wikipedia", title),
                title=title,
                source_url=url,
                currency="INR",
                coordinates=coords,
                details=["Wikipedia landmark article"],
                media=PlaceMedia(source_url=url, maps_url=map_link(coords)),
            )
        )
    return found
