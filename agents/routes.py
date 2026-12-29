"""Bounded India-first airport search and ground journey estimates."""
import json
import math
import os
import re
from dataclasses import dataclass
from itertools import product
from pathlib import Path
from urllib.parse import urlencode

from agents.worker import rank_matches
from schemas.planner import Journey, Trip
from providers.provider import ProviderError, number, request_json

DATA = Path(__file__).resolve().parents[1] / "data"
AIRPORTS = json.loads((DATA / "airports.json").read_text(encoding="utf-8"))
CITIES = json.loads((DATA / "cities.json").read_text(encoding="utf-8"))
# Spellings and former names of directory cities.
SPELLINGS = {"gauhati": "guwahati", "bombay": "mumbai", "bangalore": "bengaluru",
             "calcutta": "kolkata", "madras": "chennai", "panaji": "panjim",
             "gurgaon": "gurugram", "pondicherry": "puducherry", "pondy": "puducherry", "cochin": "kochi",
             "trivandrum": "thiruvananthapuram", "mysore": "mysuru", "banaras": "varanasi", "benares": "varanasi",
             "allahabad": "prayagraj", "vizag": "visakhapatnam", "poona": "pune", "simla": "shimla",
             "calicut": "kozhikode", "mangalore": "mangaluru", "belgaum": "belagavi", "trichy": "tiruchirappalli"}
# V5 and the forms read these regions as a main town. The assistant asks which town instead.
REGION_TOWNS = {"goa": "panjim", "meghalaya": "shillong", "coorg": "madikeri", "kodagu": "madikeri"}
ALIASES = {**SPELLINGS, **REGION_TOWNS}


def city_key(place, regions=True):
    if re.fullmatch("[A-Z]{3}", place or ""):
        return None
    key = (place or "").casefold().removesuffix(", india").strip()
    key = (ALIASES if regions else SPELLINGS).get(key, key)
    if key in CITIES:
        return key
    return None


def route_candidate(name):
    """Require a single directory match. Only established aliases allow a missing vowel."""
    if not name or city_key(name) or name in AIRPORTS:
        return name
    word = name.casefold().strip()
    if not 5 <= len(word) <= 40 or not word.isalpha():
        return None
    matches = {alias for alias in ALIASES if len(alias) == len(word) + 1 and any(
        alias[j] in "aeiou" and alias[:j] + alias[j+1:] == word for j in range(1, len(word)))}
    if len(word) >= 7:
        variants = {word[:j] + word[j-1:] for j in range(1, len(word) + 1)}
        if len(word) >= 9:
            variants.update(word[:j] + word[j+1:] for j in range(1, len(word)))
        matches.update(variants & CITIES.keys())
    return matches.pop().title() if len(matches) == 1 else None


def normalize_route(origin, destination):
    """Resolve both sides together so a typo on one side does not veto the other."""
    pair = [route_candidate(origin), route_candidate(destination)]
    return pair if all(pair) else [origin, destination]


def city(place, regions=True):
    return CITIES.get(city_key(place, regions))


def distance(a, b):
    lat, lon, lat2, lon2 = map(math.radians, (*a[:2], *b[:2]))
    value = math.sin((lat2-lat)/2)**2 + math.cos(lat)*math.cos(lat2)*math.sin((lon2-lon)/2)**2
    return 12742 * math.asin(min(1, math.sqrt(value)))


def candidates(place, fixed):
    if fixed or re.fullmatch("[A-Z]{3}", place or ""):
        return [fixed or place]
    location = city(place)
    if not location:
        return []
    nearby = sorted((distance(location, point), code) for code, point in AIRPORTS.items())
    return [code for km, code in nearby[:3] if km <= 150]


@dataclass(frozen=True)
class Drive:
    km: float
    minutes: int
    modeled: bool


def road_matrix(points):
    # Only public place coordinates are sent, never raw user input.
    key = os.getenv("ORS_API_KEY")
    matrix = {}
    if key and len(points) > 1:
        try:
            data = request_json("openrouteservice", "POST",
                "https://api.openrouteservice.org/v2/matrix/driving-car",
                headers={"Authorization": key},
                json={"locations": [[p[1], p[0]] for p in points.values()],
                      "metrics": ["distance", "duration"]})
            for i, a in enumerate(points):
                for j, b in enumerate(points):
                    meters = number(data["distances"][i][j])
                    seconds = number(data["durations"][i][j])
                    if meters is not None and seconds is not None:
                        matrix[a, b] = Drive(meters / 1000, math.ceil(seconds / 60), False)
        except (ProviderError, KeyError, TypeError, IndexError):
            pass
    for a, b in product(points, repeat=2):
        if (a, b) not in matrix:
            km = distance(points[a], points[b]) * 1.35
            matrix[a, b] = Drive(km, math.ceil(km * 60 / 35), True)
    return matrix


def shortlist(trip, origins, destinations):
    points = {code: AIRPORTS[code] for code in origins + destinations if code in AIRPORTS}
    for key, place in (("start", trip.origin), ("end", trip.destination)):
        if city(place):
            points[key] = city(place)
    matrix = road_matrix(points) if "start" in points or "end" in points else {}
    pairs = []
    direct = matrix.get(("start", "end"))
    for a, b in product(origins, destinations):
        if a == b:
            continue
        legs = [matrix.get(("start", a)), matrix.get((b, "end"))]
        # Do not send the traveler past their destination to board a flight back.
        if direct and ((len(origins) > 1 and legs[0] and legs[0].km >= direct.km)
                       or (len(destinations) > 1 and legs[1] and legs[1].km >= direct.km)):
            continue
        if direct and len(origins) > 1 and len(destinations) > 1 and all(legs):
            if legs[0].km + legs[1].km >= direct.km and (a != origins[0] or b != destinations[0]):
                continue
        if trip.trip_type == "round_trip":
            legs.extend([matrix.get(("end", b)), matrix.get((a, "start"))])
        pairs.append((a, b, legs))
    pairs.sort(key=lambda row: sum(d.minutes if d else 10000 for d in row[2]))
    # Preserve the closest pair, but compare both destination gateways from
    # the main Delhi airport instead of spending the whole budget on one end.
    if trip.origin.casefold().strip() in {"delhi", "new delhi", "delhi, india"} and "DEL" in origins:
        main = [pair for pair in pairs if pair[0] == "DEL"][:2]
        pairs = main + [pair for pair in pairs if pair not in main]
    return pairs[:3], matrix


def car_cost(trip, km):
    cars = math.ceil((trip.adults + len(trip.child_ages)) / 4)
    return round(km * trip.transfer_rate * cars) if trip.currency == "INR" else None


def road_alternative(trip, matrix):
    drive = matrix.get(("start", "end"))
    if not drive or not 0 < drive.km <= 350:
        return {}
    start, end = city(trip.origin), city(trip.destination)
    url = "https://www.google.com/maps/dir/?" + urlencode({
        "api": 1, "origin": f"{start[0]},{start[1]}", "destination": f"{end[0]},{end[1]}",
        "travelmode": "driving"})
    cost = car_cost(trip, drive.km)
    note = f"Direct road alternative · one way · about {drive.km:.0f} km and {drive.minutes} min"
    if cost is not None:
        note += f" · ₹{cost:,} estimated for the group"
    if drive.modeled:
        note += ". Rough distance model only. Check road access and conditions."
    return {"road_note": note, "road_url": url}


def enrich(option, trip, a, b, legs):
    both = trip.trip_type == "round_trip"
    complete = all(legs)
    flight_time = option.duration_minutes
    if both:
        flight_time = flight_time + option.return_minutes if flight_time and option.return_minutes else None
    minutes = total = cost = None
    if complete:
        cost = car_cost(trip, sum(d.km for d in legs))
        if cost is not None and option.price is not None:
            total = round(option.price + cost, 2)
        if flight_time:
            minutes = flight_time + sum(d.minutes for d in legs) + (300 if both else 150)
    option.journey = Journey(route=f"{a} → {b}", minutes=minutes, transfer_cost=cost, total=total,
                             estimated=any(d.modeled for d in legs if d))
    if legs[1]:
        option.journey.arrival_transfer_minutes = legs[1].minutes
    if both and legs[2]:
        option.journey.return_transfer_minutes = legs[2].minutes
    for label, leg in zip(("To departure airport", "To destination", "To return airport", "Back to origin"), legs):
        if leg:
            option.details.append(f"{label} · ~{leg.km:.1f} km · {leg.minutes} min")
    if complete:
        option.details.append("Allow 120 min before departure and 30 min after arrival per direction.")
    return option


def rank_journeys(options, trip: Trip, limit=3):
    if not options:
        return []
    use_total = all(o.journey.total is not None for o in options)
    use_time = all(o.journey.minutes is not None for o in options)
    costs = [o.journey.total if use_total else o.price for o in options]
    times = [o.journey.minutes if use_time else
             (o.duration_minutes + (o.return_minutes or 0) if o.duration_minutes and
              (not o.return_departure or o.return_minutes) else None) for o in options]
    scores = [0.0] * len(options)

    def score(values, weight):
        known = [v for v in values if v is not None]
        if not known:
            return
        low, high = min(known), max(known)
        for i, value in enumerate(values):
            if value is not None:
                scores[i] += weight * (1 if low == high else (high - value) / (high - low))

    score(costs, 35)
    score(times, 30)
    score([o.stops + (o.return_stops or 0) for o in options], 15)
    if trip.departure_window:
        def window(hour):
            return "morning" if 5 <= hour < 12 else "afternoon" if 12 <= hour < 17 else "evening" if 17 <= hour < 21 else "night"
        score([int(window(o.departure.hour) != trip.departure_window) for o in options], 10)
    if trip.flight_preferences:
        score([-rank_matches(o, trip.flight_preferences) for o in options], 10)

    def key(i):
        return (-scores[i], costs[i] if costs[i] is not None else math.inf,
                times[i] if times[i] is not None else math.inf, options[i].id)
    ranked = sorted(range(len(options)), key=key)
    winners = [ranked[0]]
    options[ranked[0]].journey.labels.append("Best overall")
    for values, label in ((costs, "Lowest journey cost" if use_total else "Lowest fare"),
                          (times, "Fastest journey" if use_time else "Fastest flight")):
        known = [i for i in ranked if values[i] is not None]
        if known:
            winner = min(known, key=lambda i: values[i])
            options[winner].journey.labels.append(label)
            if winner not in winners:
                winners.append(winner)
    ordered = [options[i] for i in dict.fromkeys(winners + ranked)]
    if trip.lowest_fare:
        ordered.sort(key=lambda o: o.price if o.price is not None else math.inf)
        if ordered[0].price is not None and "Lowest fare" not in ordered[0].journey.labels:
            ordered[0].journey.labels.append("Lowest fare")
    return ordered[:limit]
