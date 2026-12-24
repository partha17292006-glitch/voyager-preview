"""One Google Maps search, for restaurants and day trips. Results are read as serp_activity reads places."""
from urllib.parse import urlencode

from schemas.planner import ActivityOption
from providers.provider import coordinates, mapping, number, objects, option_id, serp_search, text, web_url


def serp_maps(query: str, place: str, currency: str, *, section: str = "activity") -> list[ActivityOption]:
    """One request, with no fallback query. `section` starts each id.

    The default gives a real place the same id as serp_activity does. Another section keeps its ids apart.
    """
    data = serp_search({"engine": "google_maps", "type": "search", "q": query, "hl": "en"})
    rows = objects(data.get("local_results")) or objects(mapping(data.get("top_sights")).get("sights"))
    if not rows:
        rows = objects(mapping(data.get("local_results")).get("places"))
    found = []
    for row in rows:
        name = text(row.get("title")) or text(row.get("name"))
        if not name or row.get("permanently_closed") or row.get("temporarily_closed"):
            continue
        url = web_url(row.get("link"))
        if not url:
            url = "https://www.google.com/maps/search/?" + urlencode({"api": 1, "query": f"{name} {place}"})
        reviews = number(row.get("reviews"))
        details = [text(row.get("description"))[:240], text(row.get("type")), text(row.get("address"))]
        if reviews is not None:
            details.append(f"{int(reviews):,} reviews")
        found.append(ActivityOption(
            id=option_id(section, name.casefold(), place.casefold()),
            title=name,
            coordinates=coordinates(row),
            reviews=int(reviews) if reviews else None,
            operating_hours={key.casefold(): text(value) for key, value in mapping(row.get("operating_hours")).items()
                             if isinstance(key, str) and text(value)},
            source_url=url,
            currency=currency,
            rating=number(row.get("rating")),
            price_text=text(row.get("price")) or None,
            details=list(filter(None, details)),
        ))
    return found
