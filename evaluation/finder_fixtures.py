"""Invented hotels and sights for the invented places of travel_fixtures. Nothing is searched."""
from contextlib import contextmanager
from datetime import date
from unittest.mock import patch

from evaluation import travel_fixtures
from providers import serp_activity, serp_hotel, serp_maps
from providers.provider import searches_left

# name, rupees a night (None: not listed), tax included, rating, reviews, amenities
HOTELS = (
    ("Practice Palm Resort", 4200, True, 4.5, 820, ["Pool", "Free breakfast", "Free Wi-Fi", "Free parking", "Spa"]),
    ("Practice Station Lodge", 900, False, 3.7, 140, ["Free Wi-Fi", "No pool"]),
    ("Practice Garden Hotel", 2100, True, 4.1, 410, ["Free breakfast", "Free Wi-Fi", "Restaurant"]),
    ("Practice Quiet Homestay", None, False, None, None, ["Free Wi-Fi", "Kitchen", "Free breakfast"]),
)

# name, hours on most days (None: not listed), Monday hours, north and east offset in degrees (None: no location)
SIGHTS = (
    ("Practice Old Fort", "9 AM–5 PM", "Closed", (0.02, 0.01)),
    ("Practice River Temple", "6 AM–12 PM, 3–9 PM", None, (0.01, -0.02)),
    ("Practice Night Market", "5 PM–1 AM", None, (-0.02, 0.01)),
    ("Practice Hill View", None, None, (0.05, 0.04)),
    ("Practice City Museum", "10 AM–6 PM", "Closed", (-0.01, -0.01)),
    ("Practice Lake Garden", "Open 24 hours", None, (0.03, -0.03)),
    ("Practice Lost Shrine", "9 AM–5 PM", None, None),
)
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def sights(params):
    rows = []
    for name, usual, monday, offset in SIGHTS:
        row = {"title": name, "rating": 4.3, "reviews": 90, "link": "https://example.com/" + name.replace(" ", "-")}
        row["thumbnail"] = "https://lh3.googleusercontent.com/fixture-sight"
        row["website"] = "https://example.org/" + name.replace(" ", "-")
        if usual:
            row["operating_hours"] = {day: monday if monday and day == "monday" else usual for day in WEEKDAYS}
        if offset:
            row["gps_coordinates"] = {"latitude": 20.0 + offset[0], "longitude": 84.0 + offset[1]}
        rows.append(row)
    return {"local_results": rows}


def answer(params):
    nights = (date.fromisoformat(params["check_out_date"]) - date.fromisoformat(params["check_in_date"])).days
    rows = sorted(HOTELS, key=lambda row: row[1] or 10**9) if params.get("sort_by") == 3 else HOTELS
    found = []
    for name, night, taxed, rating, reviews, amenities in rows:
        key = "extracted_after_taxes_fees" if taxed else "extracted_lowest"
        found.append({"name": name, "amenities": amenities, "overall_rating": rating, "reviews": reviews,
                      "images": [{"thumbnail": "https://lh3.googleusercontent.com/fixture-stay",
                                  "original_image": "https://lh3.googleusercontent.com/fixture-large"},
                                 {"thumbnail": "https://lh3.googleusercontent.com/fixture-garden"}],
                      "total_rate": {key: night * nights} if night else {},
                      "link": "https://example.com/" + name.replace(" ", "-").lower(),
                      "check_in_time": "2:00 PM", "check_out_time": "11:00 AM"})
    return {"properties": found}


@contextmanager
def simulated_finder():
    """Serve invented places from the tables above; other places go to whatever was there before."""
    calls = []

    def serve(module, reply):
        elsewhere = module.serp_search

        def search(params):
            if not any(name in params["q"] for name in travel_fixtures.POINTS):
                return elsewhere(params)
            if (left := searches_left.get()) is not None:  # counted as a real request would be
                searches_left.set(left - 1)
            calls.append(dict(params))
            return reply(params)

        return patch.object(module, "serp_search", search)

    with serve(serp_hotel, answer), serve(serp_activity, sights), serve(serp_maps, sights):
        yield calls
