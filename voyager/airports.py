"""Resolve a city to airports worldwide. India keeps its own directory with nearby alternatives."""
import json
import unicodedata

from agents.routes import AIRPORTS, DATA, candidates, city, distance, route_candidate

WORLD = json.loads((DATA / "world_airports.json").read_text(encoding="utf-8"))
SAME_COUNTRY = {"uk": "united kingdom", "england": "united kingdom", "usa": "united states", "us": "united states",
                "uae": "united arab emirates"}


def plain(text):
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    return " ".join(text.casefold().split())


def named(name, airport):
    """The place appears as whole words in the airport's own name, as in Milan Malpensa or Washington Dulles."""
    return f" {name} " in f" {plain(airport).replace('-', ' ')} "


def world(place, country=None):
    """Airports for a city outside India. Large airports win over small namesakes."""
    name, _, suffix = plain(place).partition(",")
    country = plain(country or suffix)
    country = SAME_COUNTRY.get(country, country)
    by_city = {c for c, row in WORLD.items() if plain(row[1]) == name}
    found = by_city | {c for c, row in WORLD.items() if name in map(plain, row[4]) or (len(name) > 3 and named(name, row[0]))}
    if country:
        found = {c for c in found if plain(WORLD[c][2]) == country} or found
    return sorted({c for c in found if WORLD[c][3]} or found)


def main_airport(place):
    """The large airport serving an Indian city, or its nearest one. The nearest alone can be a small airfield."""
    place = route_candidate(place) or place
    codes = candidates(place, None)
    if not codes or not city(place):
        return None
    close = [c for c in codes if c in AIRPORTS and distance(city(place), AIRPORTS[c]) <= 60]
    return next((c for c in close if WORLD.get(c, [0] * 4)[3]), codes[0])


def resolve(place, fixed=None, country=None):
    """Return (airport code or None when the local search handles it, question or None)."""
    code = fixed or (place if place and len(place) == 3 and place.isupper() else None)
    if code:
        if code in AIRPORTS or code in WORLD:
            return code, None
        return None, f"I don't recognise the airport code {code}. Which city or airport is it?"
    if candidates(place, None):
        return None, None
    found = world(place, country)
    if len(found) == 1:
        return found[0], None
    if found:
        names = ", ".join(f"{c} ({WORLD[c][0]}, {WORLD[c][2]})" for c in found[:6])
        return None, f"Several airports match {place}: {names}. Which one should I use?"
    if (route_candidate(place) or place) != place:
        return None, None  # A recognised misspelling. The Indian route resolver corrects it.
    return None, (f"I have no airport listed for {place}. If you know the nearest airport city, suggest it to the "
                  "traveler and save its code with update_brief only after they agree. Otherwise ask which airport to use.")
