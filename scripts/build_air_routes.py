"""Rebuild data/air_routes.json from OpenFlights routes.dat (June 2014, ODbL 1.0).

The data is old. It only chooses where to search and is never shown as a timetable.

Usage: python scripts/build_air_routes.py routes.dat
"""
import csv
import json
import sys
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "data"
TARGET = DATA / "air_routes.json"
SOURCE, DESTINATION = 2, 4  # columns holding the IATA codes


def build(rows, airports):
    """Sorted pairs with a direct flight, each once: a pair works in both directions."""
    pairs = {tuple(sorted((row[SOURCE], row[DESTINATION]))) for row in rows
             if row[SOURCE] in airports and row[DESTINATION] in airports and row[SOURCE] != row[DESTINATION]}
    return [list(pair) for pair in sorted(pairs)]


if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8", newline="") as file:
        pairs = build(csv.reader(file), json.loads((DATA / "airports.json").read_text(encoding="utf-8")))
    TARGET.write_text(json.dumps(pairs, separators=(",", ":")), encoding="utf-8")
    print(len(pairs), "pairs,", TARGET.stat().st_size, "bytes")
