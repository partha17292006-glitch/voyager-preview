"""A station or airport by its code, and the train timetable when it is installed (scripts/build_timetable.py)."""
import json
from functools import cache

from agents.routes import AIRPORTS, DATA
from travel.models import Hub


@cache
def load():
    """(stations: code -> [lat, lon, name], trains, date of the timetable). Without one: the old station map,
    no trains and None. A train is [number, name, type, day bits, stop codes, [arrival, departure, ...]]."""
    try:
        data = json.loads((DATA / "timetable.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = json.loads((DATA / "rail_hubs.json").read_text(encoding="utf-8"))
        return data["stations"], [], None
    return data["stations"], data["trains"], data["date"]


def find(kind, code):
    point = (load()[0] if kind == "station" else AIRPORTS).get(code)
    if not point:
        return None
    lat, lon, name = point[:3]
    return Hub(kind, code, name, lat, lon)
