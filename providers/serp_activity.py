from urllib.parse import urlencode

from schemas.planner import ActivityOption, Trip
from providers.provider import coordinates, mapping, number, objects, option_id, serp_search, text, web_url


def serp_activity(trip: Trip, *, focus: str | None = None) -> list[ActivityOption]:
    searches = ["tourist attractions in " + trip.destination]
    # Send place categories to public search, not a traveler's full narrative.
    interests = (focus or "").strip()
    preference = trip.activity_preferences or ""
    if not interests and preference.isalpha() and len(preference) <= 32:
        interests = preference
    if interests:
        searches.insert(0, f"{interests} attractions in {trip.destination}")

    searches = (searches + ["things to do in " + trip.destination])[:2]
    for index, query in enumerate(searches):
        params = {"engine": "google_maps", "type": "search"} if index == 0 else {"engine": "google"}
        data = serp_search({**params, "q": query, "hl": "en"})
        sights = objects(data.get("local_results")) or objects(mapping(data.get("top_sights")).get("sights"))
        if not sights:
            sights = objects(mapping(data.get("local_results")).get("places"))
        activities = []
        for sight in sights:
            name = text(sight.get("title")) or text(sight.get("name"))
            if sight.get("permanently_closed") or sight.get("temporarily_closed"):
                continue
            if not name:
                continue
            url = web_url(sight.get("link"))
            if not url:
                url = "https://www.google.com/maps/search/?" + urlencode({"api": 1, "query": f"{name} {trip.destination}"})
            reviews = number(sight.get("reviews"))
            details = [text(sight.get("description"))[:240], text(sight.get("type")), text(sight.get("address"))]
            if reviews is not None:
                details.append(f"{int(reviews):,} reviews")
            activities.append(ActivityOption(
                id=option_id("activity", name.casefold(), trip.destination.casefold()),
                title=name,
                coordinates=coordinates(sight),
                reviews=int(reviews) if reviews else None,
                operating_hours={key.casefold(): text(value) for key, value in mapping(sight.get("operating_hours")).items()
                                 if isinstance(key, str) and text(value)},
                source_url=url,
                currency=trip.currency,
                rating=number(sight.get("rating")),
                price_text=text(sight.get("price")) or None,
                details=list(filter(None, details)),
            ))
        if activities:
            return activities
    return []
