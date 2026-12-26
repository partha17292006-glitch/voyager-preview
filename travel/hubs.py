"""A station or airport by its code.

The station map is old open data. It only says where a station is and is never shown as a timetable.
"""
import json
from functools import cache

from agents.routes import AIRPORTS, DATA
from travel.models import Hub


@cache
def load():
    """(stations: code -> [lat, lon, name], trains: stop codes in order, calls: code -> train numbers)"""
    data = json.loads((DATA / "rail_hubs.json").read_text(encoding="utf-8"))
    shared = {code: code for code in data["stations"]}  # one string per code, to save memory
    trains = [tuple(shared[code] for code in train.split()) for train in data["trains"]]
    calls = {}
    for number, train in enumerate(trains):
        for code in set(train):
            calls.setdefault(code, []).append(number)
    return data["stations"], trains, calls


def find(kind, code):
    point = (load()[0] if kind == "station" else AIRPORTS).get(code)
    if not point:
        return None
    lat, lon, name = point[:3]
    return Hub(kind, code, name, lat, lon)
