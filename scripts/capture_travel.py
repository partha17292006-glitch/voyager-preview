"""Save 4 real RailCore and Geoapify answers to check their shape. Keys are never saved or printed."""
import argparse
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path

from dotenv import load_dotenv
import requests

ROOT = Path(__file__).resolve().parents[1]
RAILCORE = "https://ir.railcore.tech/v1"
GEOAPIFY = "https://api.geoapify.com/v1/geocode/search"
LIMIT_HEADERS = ("X-RailCore-RateLimit-Remaining", "X-RailCore-RateLimit-Day-Remaining")


def plan(day, later):
    """(file name, url, params without a key) for each request."""
    trains = {"quota": "GN", "match": "city", "trains": "reserved"}
    return [
        ("railcore_stations.json", f"{RAILCORE}/stations/search", {"q": "Darjeeling", "limit": 5}),
        ("railcore_busy.json", f"{RAILCORE}/routes/trains", {"from": "NDLS", "to": "JP", "date": day, **trains}),
        ("railcore_overnight.json", f"{RAILCORE}/routes/trains",
         {"from": "NDLS", "to": "NJP", "date": later, **trains}),
        ("geoapify_place.json", GEOAPIFY,
         {"text": "Mall Road, Darjeeling", "filter": "countrycode:in", "format": "json", "limit": 5}),
    ]


def count(body):
    if isinstance(body, dict):
        body = next((v for v in body.values() if isinstance(v, list)), None)
    return len(body) if isinstance(body, list) else "unknown"


def capture(name, url, params, keys, out):
    """Make one request and save the answer. Returns True if it succeeded."""
    railcore = url.startswith(RAILCORE)
    headers = {"X-RailCore-Key": keys["RAILCORE_API_KEY"]} if railcore else {}
    sent = params if railcore else {**params, "apiKey": keys["GEOAPIFY_API_KEY"]}
    status, body, limits, ok = None, None, {}, False
    try:
        # No redirects: they would be extra requests and could carry the key elsewhere.
        response = requests.get(url, params=sent, headers=headers, timeout=(5, 30), allow_redirects=False)
        status = response.status_code
        if railcore:
            limits = {h: response.headers[h] for h in LIMIT_HEADERS if h in response.headers}
        body = response.json()
        ok = 200 <= status < 300
    except (requests.RequestException, ValueError) as error:
        body = {"error": type(error).__name__}  # the message can contain the key
    record = {"status": status, "captured": datetime.now(timezone.utc).isoformat(),
              "request": {"url": url, "params": params}, "body": body}
    if railcore:
        record["limits"] = limits
    text = json.dumps(record, indent=2, ensure_ascii=False)
    if any(key in text or json.dumps(key, ensure_ascii=False)[1:-1] in text for key in keys.values()):
        print(f"{name}: status {status}, NOT SAVED because the answer contains a key")
        return False
    (out / name).write_text(text + "\n", encoding="utf-8")
    line = f"{name}: status {status}, results {count(body) if ok else 0}"
    print(line + "".join(f", {header} {value}" for header, value in limits.items()))
    if not ok:
        print("  failed:", json.dumps(body, ensure_ascii=False)[:500])
    return ok


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", required=True, type=date.fromisoformat, help="date for the busy route")
    parser.add_argument("--later", required=True, type=date.fromisoformat, help="date for the overnight route")
    parser.add_argument("--out", type=Path, default=ROOT / "tests" / "data")
    args = parser.parse_args(argv)
    load_dotenv(ROOT / ".env")
    keys = {name: os.getenv(name, "").strip() for name in ("RAILCORE_API_KEY", "GEOAPIFY_API_KEY")}
    missing = [name for name, value in keys.items() if not value]
    if missing:
        raise SystemExit(f"Missing {' and '.join(missing)} in .env. Nothing was requested.")
    args.out.mkdir(parents=True, exist_ok=True)
    results = [capture(*request, keys, args.out)
               for request in plan(args.date.isoformat(), args.later.isoformat())]
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
