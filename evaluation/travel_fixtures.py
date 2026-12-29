"""Simulated places, stations, airports, trains, flights and roads for travel options. All of it is invented.

The towns do not exist. Airport codes start with X. Flight searches for other airports are passed on,
so this can run beside plan_fixtures.simulated().
"""
import math
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta
from unittest.mock import patch

from agents.routes import Drive, distance
from providers import serp_flight
from providers.provider import ProviderError, searches_left
from travel import flights, hubs, network
from travel.models import ClassFare, Hub, Service

START = "Sample City"
POINTS = {START: (20.0, 75.0), "Testpur": (20.0, 84.0), "Hillview": (24.0, 80.0), "Brokenpur": (15.0, 77.0),
          "Farville": (20.0, 71.5)}
NAMESAKES = {"North District": (21.0, 75.5), "East District": (20.4, 84.3), "South District": (15.4, 77.3)}
STATIONS = {
    "SCJ": [20.01, 75.02, "Sample City Junction"], "TPR": [20.02, 84.03, "Testpur"],
    "TPC": [20.15, 83.9, "Testpur Road"], "TFR": [20.0, 83.5, "Testpur Outer"],
    "FTH": [23.5, 80.0, "Foothill"], "BRK": [15.01, 77.02, "Brokenpur"], "FRV": [20.01, 71.52, "Farville"],
}
# Stop codes of the old timetable. It only decides where to search.
TIMETABLE = ["SCJ TPR"] * 3 + ["SCJ TFR"] + ["SCJ FTH"] * 3 + ["SCJ BRK"] * 3 + ["FRV SCJ"] * 3
# A station the map does not have, so it has to be looked up
NEW_STATION = Hub("station", "NHL", "Testpur New Halt", 20.08, 83.95)
AIRPORTS = {"XSA": [20.06, 75.08, "Sample City Airport"], "XTP": [20.1, 84.15, "Testpur Airport"],
            "XBP": [15.1, 77.1, "Brokenpur Airport"]}
# Airport pairs the guessing believes have flights
AIR_ROUTES = [("XSA", "XTP"), ("XSA", "XBP")]
# (from, to): (number, leaves, hours, ends at, {class: (fare, status, text)})
CHEAP = {"SL": (420, "AVAILABLE", "AVAILABLE-0040"), "3A": (1150, "AVAILABLE", "AVAILABLE-0012")}
TRAINS = {
    ("SCJ", "TPR"): [
        ("90001", "06:00", 14, "TPR", CHEAP),
        ("90002", "17:00", 15, "TPC", {"SL": (150, "RAC", "RAC 4")}),
        ("90003", "09:00", 13, "TPR", {"SL": (400, "TRAIN_CANCELLED", "TRAIN CANCELLED")}),
        ("90004", "21:00", 16, "NHL", {"2A": (1700, "WAITLIST", "PQWL12/WL8")}),
    ],
    ("SCJ", "FTH"): [("90011", "07:30", 10, "FTH", CHEAP), ("90012", "20:00", 11, "FTH", CHEAP)],
    # Farville has no airport: this train reaches the flights of Sample City
    ("FRV", "SCJ"): [("90021", "05:00", 7, "SCJ", CHEAP)],
}
TRY = (f"Type {START} as From, a date from tomorrow, and as To: Testpur (trains and flights), "
       "Hillview (a hill town without its own station), Brokenpur (the train service fails) "
       "or Rampura (three places share the name). Or go from Farville to Testpur "
       "(no airport near Farville: a train, then a flight).")


def geocode(typed):
    wanted, found = typed.casefold(), []
    for name, point in POINTS.items():
        if name.casefold() in wanted:
            found.append((name, "Central District", point))
    if "rampura" in wanted:
        found += [("Rampura", district, point) for district, point in NAMESAKES.items()]
    return [{"country_code": "in", "lat": lat, "lon": lon, "country": "India", "state": "Practice State", "state_district": district,
             "formatted": f"{name}, {district}, Practice State, India"} for name, district, (lat, lon) in found]


def matrix(sources, targets):
    def drive(a, b):
        km = distance((a.lat, a.lon), (b.lat, b.lon)) * 1.25
        return Drive(km, math.ceil(km * 60 / 50), False)
    return [[drive(a, b) for b in targets] for a in sources]


def train(number, start, end, departure, arrival, classes):
    names = {**{code: point[2] for code, point in STATIONS.items()}, NEW_STATION.code: NEW_STATION.name}
    updated = departure - timedelta(days=1)
    fares = [ClassFare(code=code, fare=fare, status=status, text=text, updated=updated)
             for code, (fare, status, text) in classes.items()]
    return Service(kind="train", number=number, name=f"Practice Express {number}", start_code=start,
                   start_name=names.get(start, start), end_code=end, end_name=names.get(end, end),
                   departure=departure, arrival=arrival, price=None, classes=fares, source="Simulated",
                   quoted_at=updated)


def trains(a, b, day):
    if b == "BRK":
        raise ProviderError("RailCore", retryable=True, status=503)
    found = []
    for number, leaves, hours, end, classes in TRAINS.get((a, b), []):
        departure = datetime.combine(day, datetime.strptime(leaves, "%H:%M").time())
        found.append(train(number, a, end, departure, departure + timedelta(hours=hours), classes))
    return found


def station(code):
    return NEW_STATION if code == NEW_STATION.code else None


def flight_answer(params):
    a, b, day = params["departure_id"], params["arrival_id"], params["outbound_date"]
    people = params["adults"] + params.get("children", 0)

    def group(number, leaves, arrives, price):
        segment = {"departure_airport": {"id": a, "time": f"{day} {leaves}"},
                   "arrival_airport": {"id": b, "time": f"{day} {arrives}"},
                   "airline": "Practice Air", "flight_number": number, "travel_class": "Economy"}
        minutes = int((datetime.strptime(arrives, "%H:%M") - datetime.strptime(leaves, "%H:%M")).seconds // 60)
        return {"flights": [segment], "price": price * people, "total_duration": minutes}

    if a != "XSA" or b not in AIRPORTS:
        return {}
    return {"best_flights": [group("PA 101", "08:30", "10:30", 4200), group("PA 205", "18:00", "20:05", 3600)]}


@contextmanager
def simulated_travel():
    """Serve travel options from the tables above. requests is blocked."""
    elsewhere = serp_flight.serp_search

    def search_flights(params):
        if not params["departure_id"].startswith("X"):
            return elsewhere(params)
        if (left := searches_left.get()) is not None:  # counted as a real request would be
            searches_left.set(left - 1)
        return flight_answer(params)

    stops = [tuple(t.split()) for t in TIMETABLE]
    calls = {}
    for number, codes in enumerate(stops):
        for code in codes:
            calls.setdefault(code, []).append(number)

    # Paths are guessed on this invented map, not on the real stations and airports
    invented = network.Network(STATIONS, [(codes, 0) for codes in stops], AIRPORTS, AIR_ROUTES)

    with ExitStack() as stack:
        for target, value in (
                ("travel.limits.rail_enabled", lambda: True),
                ("travel.network.network", lambda: invented),
                ("travel.hubs.load", lambda: (STATIONS, stops, calls)),
                ("travel.places.geocode", geocode),
                ("travel.places.offline", lambda name: []),  # real cities have no trains or flights here
                ("travel.roads.matrix", matrix),
                ("providers.railcore.trains", trains),
                ("providers.railcore.station", station),
                ("providers.serp_flight.serp_search", search_flights)):
            stack.enter_context(patch(target, value))
        for module in (hubs, flights):
            stack.enter_context(patch.object(module, "AIRPORTS", AIRPORTS))
        stack.enter_context(patch("requests.sessions.Session.request", side_effect=AssertionError("network access")))
        yield
