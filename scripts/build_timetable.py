"""Build data/timetable.json from the RailGrid India files at a pinned commit.

The result is git-ignored and never committed: the licence of the data is not confirmed.

Usage: python -m scripts.build_timetable [folder holding local copies of the three files]
"""
import gzip
import hashlib
import html
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.build_rail_hubs import INDIA_LAT, INDIA_LON, clock, misplaced, title, too_fast  # noqa: E402

TARGET = ROOT / "data" / "timetable.json"
SOURCE = ("https://raw.githubusercontent.com/134shubhamyadav/railgrid-india/"
          "9db5000ce5b71f363344e0bf630a61680cdc813d/data/processed/")
DATE = "2026-12-15"  # of the timetable at that commit
SHA256 = {"trains.json.gz": "98036b68bf2a77ed94040697e7c9fb43e928df2cf92d5b69d57567a45d2422c7",
          "routes.json.gz": "fccd8bc595955f9cba32b8efc9e49faec4a1d8779eb3216df38795961ae5802b",
          "stations.json": "b8c41d8569648bcd6500200c0ef29565b0aabaddbcb8c045380d313add8528cd"}
# No reserved class, or runs for a season only: RailCore still adds a special when its pair is asked
EXCLUDED = {"Suburban", "MEMU", "DEMU", "Passenger", "Special"}
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
TRIES = 3


def fetch(name, folder=None):
    """The file's bytes, only when they match its digest."""
    if folder:
        data = (Path(folder) / name).read_bytes()
    else:
        for attempt in range(1, TRIES + 1):
            try:
                with urllib.request.urlopen(SOURCE + name, timeout=60) as response:
                    data = response.read()
                break
            except OSError as error:
                if attempt == TRIES:
                    raise SystemExit(f"{name}: download failed: {error}")
                time.sleep(2 * attempt)
    if hashlib.sha256(data).hexdigest() != SHA256[name]:
        raise SystemExit(f"{name}: wrong SHA-256")
    return data


def stop(row):
    """A route row as (code, arrival, departure, arrival day, departure day), or None for no usable stop.

    Given to json as object_hook, so the 338,000 rows are never all held as dicts.
    """
    if "seq" not in row:
        return row
    arrival, departure = clock(row.get("arr")), clock(row.get("dep"))
    day, leaving_day = row.get("day"), row.get("dep_day")
    if arrival is None:
        arrival, day = departure, leaving_day
    if departure is None:
        departure, leaving_day = arrival, day
    if row.get("type") == "PASSING" or None in (arrival, departure, day, leaving_day):
        return None
    return sys.intern(row["code"]), arrival, departure, day, leaving_day


def points(stations):
    """code -> (lat, lon, name) for stations with a point inside India."""
    found = {}
    for station in stations:
        code, lat, lon = station.get("station_code"), station.get("latitude"), station.get("longitude")
        if not code or code.split() != [code] or lat is None or lon is None:
            continue
        if INDIA_LAT[0] <= lat <= INDIA_LAT[1] and INDIA_LON[0] <= lon <= INDIA_LON[1]:
            found[code] = (round(lat, 4), round(lon, 4), title(clean(station.get("station_name") or code)))
    return found


def clean(name):
    return " ".join(html.unescape(name.replace("&NBSP;", "&nbsp;")).split())


def wanted(trains):
    """number -> (name, type, running days as bits, Monday = 1) for the trains to keep."""
    found = {}
    for train in trains:
        if (train["train_status"] != "ACTIVE" or train["service_type"] == "SPECIAL"
                or train["train_type"] in EXCLUDED):
            continue
        days = sum(1 << i for i, day in enumerate(DAYS) if day in (train["operating_days"] or []))
        if days:
            found[train["train_number"]] = clean(train["train_name"]), train["train_type"], days
    return found


def build(places, trains, routes):
    routes = {number: [row for row in routes.get(number, []) if row and row[0] in places] for number in trains}
    wrong = misplaced(places, list(routes.values()))
    kept, used = [], set()
    for number in sorted(trains):
        rows = [row for row in routes[number] if row[0] not in wrong]
        times = [day * 1440 + minute for _, arrival, departure, first, last in rows
                 for day, minute in ((first, arrival), (last, departure))]
        if (len(rows) < 2 or times[1] >= 1440 or any(b < a for a, b in zip(times, times[1:]))
                or any(too_fast(places, a, b) for a, b in zip(rows, rows[1:]))):
            continue
        codes = [row[0] for row in rows]
        used.update(codes)
        kept.append([number, *trains[number], " ".join(codes), times])
    return {"date": DATE, "stations": {code: list(places[code]) for code in sorted(used)}, "trains": kept}


def main(folder=None, target=TARGET):
    # One file at a time, each freed before the next: the deploy server is small
    places = points(json.loads(fetch("stations.json", folder)))
    trains = wanted(json.loads(gzip.decompress(fetch("trains.json.gz", folder))))
    routes = json.loads(gzip.decompress(fetch("routes.json.gz", folder)), object_hook=stop)
    data = build(places, trains, routes)
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(temporary, target)
    print(len(data["trains"]), "trains,", len(data["stations"]), "stations,", target.stat().st_size, "bytes")


if __name__ == "__main__":
    main(*sys.argv[1:2])
