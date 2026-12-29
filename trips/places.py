"""Suggestions while someone types where they are going, and a photo of the exact place."""
import re
from collections import OrderedDict
from difflib import get_close_matches
from pathlib import Path
from threading import Lock
from urllib.parse import quote, urlsplit

from agents.routes import CITIES, city_key, distance
from providers.geoapify import autocomplete
from providers.provider import ProviderError, mapping, objects, request_json, text

SHOWN = 5
# How far, in km, Wikipedia's point may be from the suggestion's. A state's middle is a matter of opinion.
NEAR = {"landmark": 0.5, "city": 40, "county": 100, "state": 300, "country": 1500}
OWN = Path(__file__).resolve().parents[1] / "web" / "assets" / "places"


class Remembered:
    """The last answers, so typing a name again costs nothing."""
    def __init__(self, size=500):
        self.rows, self.size, self.lock = OrderedDict(), size, Lock()

    def get(self, key, make):
        with self.lock:
            if key in self.rows:
                self.rows.move_to_end(key)
                return self.rows[key]
        value = make()  # an error is passed on, not remembered
        with self.lock:
            self.rows[key] = value
            while len(self.rows) > self.size:
                self.rows.popitem(last=False)
        return value


_places, _photos = Remembered(), Remembered()


def known(typed, close=False):
    """Indian cities from our own list: the exact name, or a close spelling when nothing else was found."""
    key = city_key(typed)
    keys = [key] if key else get_close_matches(typed.casefold(), CITIES, n=2, cutoff=0.8) if close else []
    return [dict(name=f"{typed.title() if key else name.title()}, India", kind="city", region="",
                 lat=CITIES[name][0], lon=CITIES[name][1]) for name in keys]


def _place(item):
    kind = item.get("result_type")
    # The address starts with the place itself, sometimes after a postcode. `city` can be the town it belongs to.
    title = re.sub(r"^[\d\s-]+", "", text(item.get("formatted")).split(",")[0]) if kind in NEAR else ""
    if not title or not all(isinstance(item.get(at), (int, float)) for at in ("lat", "lon")):
        return None  # a street, a shop or a part of a city
    region = text(item.get("state")) if kind in ("city", "county") else ""
    parts = dict.fromkeys(part for part in (title, region, text(item.get("country"))) if part)
    return dict(name=", ".join(parts)[:120], kind=kind, region=region, lat=item["lat"], lon=item["lon"])


def _find(typed):
    try:
        found = [place for item in autocomplete(typed) if (place := _place(item))]
    except ProviderError:
        if own := known(typed):
            return own
        raise
    first = city_key(typed)
    if not found or first and not any(distance((p["lat"], p["lon"]), CITIES[first]) <= NEAR["city"] for p in found):
        found = known(typed, close=not found) + found
    names = {}
    for place in found:
        names.setdefault(place["name"].casefold(), place)
    return list(names.values())[:SHOWN]


def suggest(typed):
    found = _places.get(typed.casefold(), lambda: _find(typed))
    return [dict(name=place["name"], lat=place["lat"], lon=place["lon"]) for place in found]


def _own_photo(place):
    title = place["name"].split(",")[0].casefold()
    key = city_key(title)
    file = title.replace(" ", "-") + ".webp"
    if place["kind"] != "landmark" and key and distance((place["lat"], place["lon"]), CITIES[key]) <= 60 and (OWN / file).is_file():
        return dict(url="/assets/places/" + file, credit="/assets/places/credits.html")


def _titles(place):
    title = place["name"].split(",")[0]
    return [f"{title}, {place['region']}", title] if place["region"] else [title]


def _find_photos(places):
    """Wikipedia's lead photo, only from an article at the same point on the map, and only a freely licensed one."""
    found = [_own_photo(place) for place in places]
    titles = list(dict.fromkeys(title for place, photo in zip(places, found) if not photo for title in _titles(place)))
    if not titles:
        return found
    answer = mapping(request_json("Wikipedia", "GET", "https://en.wikipedia.org/w/api.php", headers={
        "User-Agent": "trip-planner/1.0"}, params=dict(
            action="query", format="json", formatversion=2, redirects=1, titles="|".join(titles), colimit="max",
            prop="pageimages|coordinates", piprop="thumbnail|name", pithumbsize=960, pilicense="free")).get("query"))
    follows = {step.get("from"): step.get("to") for name in ("normalized", "redirects") for step in objects(answer.get(name))}
    pages = {page.get("title"): page for page in objects(answer.get("pages"))}
    for at, place in enumerate(places):
        for title in [] if found[at] else _titles(place):
            for _ in range(3):  # a spelling, then a redirect
                title = follows.get(title, title)
            page = pages.get(title, {})
            point = next(iter(objects(page.get("coordinates"))), {})
            file, url = text(page.get("pageimage")), urlsplit(text(mapping(page.get("thumbnail")).get("source")))
            if (file.lower().endswith((".jpg", ".jpeg")) and "/commons/" in url.path  # not a map or a flag
                    and (url.hostname or "").endswith(".wikimedia.org") and "lat" in point and "lon" in point
                    and distance((place["lat"], place["lon"]), (point["lat"], point["lon"])) <= NEAR[place["kind"]]):
                found[at] = dict(url=f"https://{url.hostname}{url.path}",
                                 credit="https://commons.wikimedia.org/wiki/File:" + quote(file.replace(" ", "_")))
                break
    return found


def landmark_photos(options):
    """One batched lookup for already verified points, with a tight landmark radius."""
    return _find_photos([
        dict(name=o.title, region="", lat=o.coordinates[0], lon=o.coordinates[1], kind="landmark")
        for o in options
    ])


def photos(typed):
    """One photo or None for each suggestion. A photo is a nicety, so a failure only means no photos."""
    typed = typed.casefold()
    try:
        return _photos.get(typed, lambda: _find_photos(_places.get(typed, lambda: _find(typed))))
    except ProviderError:
        return []


_sights = Remembered(150)


def sights(destination, query):
    """Public place pages only. A missing image never hides the place."""
    def lookup():
        search = (query or "tourist attractions") + " " + destination
        result = mapping(request_json("Wikipedia", "GET", "https://en.wikipedia.org/w/api.php",
            headers={"User-Agent": "trip-planner/1.0"}, params=dict(
                action="query", format="json", formatversion=2, generator="search", gsrsearch=search,
                gsrlimit=18, prop="pageimages|coordinates", pilicense="free", piprop="name|thumbnail",
                pithumbsize=500, colimit="max")))
        city = destination.split(",")[0].strip()
        center = CITIES.get(city_key(city)) if destination.casefold() == city.casefold() or destination.casefold().endswith(", india") else None
        rows = []
        for page in sorted(objects(mapping(result.get("query")).get("pages")), key=lambda p: p.get("index", 99)):
            title = text(page.get("title"))
            point = next(iter(objects(page.get("coordinates"))), {})
            if not title or len(title) > 200 or title.casefold() in {city.casefold(), destination.casefold()}:
                continue
            if not all(isinstance(point.get(k), (int, float)) for k in ("lat", "lon")):
                continue
            if center and distance(center, (point["lat"], point["lon"])) > NEAR["city"]:
                continue
            ref = dict(source="https://en.wikipedia.org/wiki/" + quote(title.replace(" ", "_")))
            file, url = text(page.get("pageimage")), text(mapping(page.get("thumbnail")).get("source"))
            if file.lower().endswith((".jpg", ".jpeg", ".webp")) and url.startswith("https://thumb.wikimedia.org/wikipedia/commons/"):
                thumbnail = url.split("?")[0].replace("(", "%28").replace(")", "%29")
                credit = "https://commons.wikimedia.org/wiki/File:" + quote(file.replace(" ", "_"))
                if max(len(thumbnail), len(credit)) <= 600:
                    ref["photo"] = dict(url=thumbnail, credit=credit)
            rows.append(dict(title=title, kind="place", reference=ref))
        return sorted(rows, key=lambda row: "photo" not in row["reference"])

    return _sights.get((destination.casefold(), query.casefold()), lookup)
