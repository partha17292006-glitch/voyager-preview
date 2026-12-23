"""Rebuild data/world_airports.json from the public OurAirports files.

Usage: python scripts/build_world_airports.py airports.csv countries.csv
"""
import csv
import json
import re
import sys
from pathlib import Path

TARGET = Path(__file__).resolve().parents[1] / "data" / "world_airports.json"


def build(airports, countries):
    with open(countries, encoding="utf-8") as f:
        names = {row["code"]: row["name"] for row in csv.DictReader(f)}
    index = {}
    with open(airports, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            code = row["iata_code"]
            # Indian airports are a fallback for names the Indian city directory leaves out as ambiguous,
            # such as Udaipur. Known Indian cities still use that directory and its nearby airports.
            sizes = ("large_airport", "medium_airport", "small_airport") if row["iso_country"] == "IN" else \
                ("large_airport", "medium_airport")
            if not re.fullmatch("[A-Z]{3}", code) or row["scheduled_service"] != "yes" or row["type"] not in sizes:
                continue
            city = re.sub(r"\s*\(.*", "", row["municipality"]).split(",")[0].strip()
            aliases = [k.strip() for k in row["keywords"].split(",")]
            aliases = [k for k in aliases if 3 < len(k) <= 30 and k.replace(" ", "").isalpha()]
            index[code] = [row["name"], city, names.get(row["iso_country"], row["iso_country"]),
                           int(row["type"] == "large_airport"), aliases]
    return dict(sorted(index.items()))


if __name__ == "__main__":
    data = build(*sys.argv[1:3])
    body = ",\n".join(f"{json.dumps(k)}: {json.dumps(v, ensure_ascii=False)}" for k, v in data.items())
    TARGET.write_text("{\n" + body + "\n}\n", encoding="utf-8")
    print(len(data), "airports")
