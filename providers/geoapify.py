"""Geoapify: find a typed place in India, and measure road distances."""
import math
import os

from agents.routes import Drive
from providers.provider import ProviderError, number, objects, request_json
from travel.limits import PLACE_MATCHES

BASE = "https://api.geoapify.com/v1"
MATRIX_CELLS = 1000  # the most sources x targets in one request


def _key():
    key = os.getenv("GEOAPIFY_API_KEY")
    if not key:
        raise ProviderError("Geoapify configuration", retryable=False)
    return key


def geocode(text: str) -> list[dict]:
    # Tracing keeps only known fields of params, so the typed text is never recorded.
    data = request_json("Geoapify", "GET", BASE + "/geocode/search",
                        params={"text": text, "filter": "countrycode:in", "format": "json",
                                "limit": PLACE_MATCHES, "apiKey": _key()})
    if data.get("error") or not isinstance(data.get("results"), list):
        raise ProviderError("Geoapify", retryable=False)
    return objects(data["results"])


def autocomplete(text: str) -> list[dict]:
    """Places anywhere in the world whose name starts with the typed text."""
    data = request_json("Geoapify", "GET", BASE + "/geocode/autocomplete",
                        params={"text": text, "format": "json", "limit": 10, "apiKey": _key()})
    if data.get("error") or not isinstance(data.get("results"), list):
        raise ProviderError("Geoapify", retryable=False)
    return objects(data["results"])


def search(text: str) -> list[dict]:
    """Places anywhere in the world with this name. Autocomplete also returns names that only start with it."""
    data = request_json("Geoapify", "GET", BASE + "/geocode/search",
                        params={"text": text, "format": "json", "limit": 10, "lang": "en", "apiKey": _key()})
    if data.get("error") or not isinstance(data.get("results"), list):
        raise ProviderError("Geoapify", retryable=False)
    return objects(data["results"])


def matrix(sources, targets) -> list[list[Drive | None]]:
    """Drives between points with .lat and .lon. None means there is no road."""
    if len(sources) * len(targets) > MATRIX_CELLS:
        raise ProviderError("Geoapify matrix size", retryable=False)

    def points(items):  # rounded to about 100 m, so an exact address is not sent
        return [{"location": [round(p.lon, 3), round(p.lat, 3)]} for p in items]

    data = request_json("Geoapify", "POST", BASE + "/routematrix", params={"apiKey": _key()},
                        json={"mode": "drive", "traffic": "approximated",  # empty roads are far too fast
                              "sources": points(sources), "targets": points(targets)})

    def drive(cell):
        if cell["distance"] is None or cell["time"] is None:
            return None
        meters, seconds = number(cell["distance"]), number(cell["time"])
        if meters is None or seconds is None:
            raise ValueError
        return Drive(meters / 1000, math.ceil(seconds / 60), False)

    try:
        rows = data["sources_to_targets"]
        return [[drive(rows[i][j]) for j in range(len(targets))] for i in range(len(sources))]
    except (KeyError, IndexError, TypeError, ValueError):
        raise ProviderError("Geoapify", retryable=False) from None
