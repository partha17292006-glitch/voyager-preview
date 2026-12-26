"""Rebuild data/rail_hubs.json from the public datameet/railways files (CC0).

The data is old. It only chooses where to search and is never shown as a timetable.

Usage: python scripts/build_rail_hubs.py stations.json schedules.json
"""
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from agents.routes import distance  # noqa: E402

TARGET = ROOT / "data" / "rail_hubs.json"
INDIA_LAT, INDIA_LON = (6, 38), (68, 98)
MIN_KMH, MAX_KMH = 5, 200  # a train outside these has wrong times
SLACK_MINUTES = 2  # times are rounded to the minute, so very short hops look faster than they are


def clock(text):
    """Minutes after midnight, or None."""
    if not text or text == "None":
        return None
    hours, minutes = text.split(":")[:2]
    return int(hours) * 60 + int(minutes)


def title(name):
    return re.sub(r"[A-Za-z]+(?:'[A-Za-z]+)?", lambda m: m[0].capitalize(), " ".join(name.split()))


def points(stations):
    """code -> (lat, lon, name) for stations with a point inside India."""
    found = {}
    for feature in stations["features"]:
        where = (feature.get("geometry") or {}).get("coordinates")
        code, name = feature["properties"].get("code"), feature["properties"].get("name")
        if not where or not code or code.split() != [code]:
            continue
        lon, lat = where[:2]
        if INDIA_LAT[0] <= lat <= INDIA_LAT[1] and INDIA_LON[0] <= lon <= INDIA_LON[1]:
            found[code] = (round(lat, 4), round(lon, 4), title(name or code))
    return found


def timetables(schedules):
    """One list of (code, arrival, departure, day) per train, in stop order (by id). Repeated rows are dropped."""
    trains = defaultdict(dict)
    for row in sorted(schedules, key=lambda row: row["id"]):
        stop = (row["station_code"], clock(row["arrival"]), clock(row["departure"]), row["day"])
        trains[row["train_number"]].setdefault(stop, stop)
    return [list(rows.values()) for rows in trains.values()]


def too_fast(places, a, b):
    """Could no train get from stop a to the later stop b in the time given?"""
    leave = a[2] if a[2] is not None else a[1]
    arrive = b[1] if b[1] is not None else b[2]
    minutes = (arrive - leave) % (24 * 60)
    return distance(places[a[0]], places[b[0]]) > MAX_KMH * (minutes + SLACK_MINUTES) / 60


def misplaced(places, trains):
    """Stations too far from both nearest stops in most of the trains calling there.

    The worst are removed first, so one wrong point does not take its good neighbours with it.
    """
    dropped = set()
    while True:
        votes, calls, beside = Counter(), Counter(), defaultdict(set)
        for train in trains:
            rows = [r for r in train if r[0] in places and r[0] not in dropped and r[1:3] != (None, None)]
            if len(rows) < 3:
                continue
            for i, row in enumerate(rows):
                # An end of the line has one side only, so it is compared with the next two stops on that side.
                first = 1 if i == 0 else len(rows) - 3 if i == len(rows) - 1 else None
                others = (i - 1, i + 1) if first is None else (first, first + 1)
                calls[row[0]] += 1
                votes[row[0]] += all(too_fast(places, *((rows[j], row) if j < i else (row, rows[j])))
                                     for j in others)
                beside[row[0]].update(rows[j][0] for j in others)
        share = {code: votes[code] / calls[code] for code in calls if votes[code] * 2 > calls[code]}
        if not share:
            return dropped
        dropped |= {code for code in share if all(share[code] >= share.get(n, 0) for n in beside[code])}


def halts(places, train):
    """The rows where the train stops: it has a time, and does not arrive and leave in the same minute."""
    found = []
    for row in train:
        code, arrival, departure, _ = row
        if code in places and arrival != departure and (not found or found[-1][0] != code):
            found.append(row)
    return found


def running_minutes(places, rows):
    """Minutes from leaving the first stop to reaching the last, or 0 when the times are unusable."""
    (_, arrival, departure, first), (_, end_arrival, end_departure, last) = rows[0], rows[-1]
    leave = departure if departure is not None else arrival
    arrive = end_arrival if end_arrival is not None else end_departure
    if None in (leave, arrive, first, last):
        return 0
    minutes = (last - first) * 24 * 60 + arrive - leave
    km = sum(distance(places[a[0]], places[b[0]]) for a, b in zip(rows, rows[1:]))
    return minutes if minutes > 0 and MIN_KMH * minutes <= km * 60 <= MAX_KMH * minutes else 0


def build(stations, schedules):
    places, trains = points(stations), timetables(schedules)
    dropped = misplaced(places, trains)
    places = {code: place for code, place in places.items() if code not in dropped}
    routes = [route for route in (halts(places, train) for train in trains) if len(route) > 1]
    used = sorted({row[0] for route in routes for row in route})
    return {"stations": {code: list(places[code]) for code in used},
            "trains": [" ".join(row[0] for row in route) for route in routes],
            "minutes": [running_minutes(places, route) for route in routes]}, sorted(dropped)


if __name__ == "__main__":
    data, dropped = build(*(json.loads(Path(p).read_text(encoding="utf-8")) for p in sys.argv[1:3]))
    TARGET.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(len(data["stations"]), "stations,", len(data["trains"]), "trains,",
          len(dropped), "misplaced stations dropped,", TARGET.stat().st_size, "bytes")
    print(" ".join(dropped))
