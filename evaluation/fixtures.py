"""Small deterministic provider responses, including bad data, with no API keys."""
from calendar import day_name
from datetime import datetime

from providers.provider import ProviderError
from evaluation.scenarios import TODAY


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(TODAY.year, TODAY.month, TODAY.day, 12, tzinfo=tz)


def gps(lat, lon):
    return {"gps_coordinates": {"latitude": lat, "longitude": lon}}


def flights(params, fault):
    origin, destination = params["departure_id"], params["arrival_id"]
    inbound = "departure_token" in params
    day = params["outbound_date"]
    if inbound:
        origin, destination = destination, origin
        day = params["return_date"]
    if fault == "wrong-route":
        destination = "BOM"
    if fault == "wrong-date":
        day = "2027-01-10"

    def group(code, cabin, price, connection=False):
        late = fault == "late" and not inbound
        start, end = ("18:00", "20:00") if inbound else ("20:00", "22:00") if late else ("07:00", "09:00")

        def leg(number, a, b, takeoff, landing):
            return {"airline": "Fixture Air", "flight_number": number, "travel_class": cabin,
                    "departure_airport": {"id": a, "time": f"{day} {takeoff}"},
                    "arrival_airport": {"id": b, "time": f"{day} {landing}"}}

        legs = [leg(code, origin, destination, start, end)]
        if connection:
            legs = [leg(code, origin, "BHO", "06:00", "07:00"),
                    leg("FX5", "BHO", destination, "08:00", "09:00")]
        return {"price": price, "flights": legs, "total_duration": 180 if connection else 120,
                "departure_token": code}

    if fault == "many":
        count = 15 if params.get("travel_class") == 3 else 48
        cabin = "Business" if count == 15 else "Economy"
        return {"best_flights": [group(f"DEMO {i+1}", cabin, 5000 + i * 100) for i in range(count)]}
    if inbound:
        business = params["departure_token"] == "FX2"
        return {"best_flights": [group("FX4", "Business" if business else "Economy", 14000 if business else 8000)]}
    groups = [group("FX1", "Economy", 4000), group("FX2", "Business", 7000)]
    if params["type"] == 2:
        groups.append(group("FX3", "Economy", 3500, True))
    return {"best_flights": groups}


def hotels(fault):
    properties = []
    for name, price, amenities, lat in (("Garden", 8000, ["Wi-Fi"], 26.92),
                                        ("Palace", 12000, ["Wi-Fi", "Outdoor pool"], 26.93)):
        field = "extracted_lowest" if fault == "taxes" else "extracted_after_taxes_fees"
        properties.append({"name": name, "amenities": amenities, "overall_rating": 4.5,
                           "total_rate": {} if fault == "unpriced" else {field: price}, **gps(lat, 75.82)})
    return {"properties": properties}


def sights(params, fault):
    if fault == "no-sights" or (fault == "fallback" and params["engine"] == "google_maps"):
        return {}
    interval = {"closed": "Closed", "limited-hours": "14:00-16:00"}.get(fault, "09:00-18:00")
    hours = {} if fault == "no-hours" else dict.fromkeys(day_name, interval)
    rows = [{"title": "Closed Fort", "permanently_closed": True, "rating": 5}]
    for i, title in enumerate(("Park", "Art Museum", "Adventure Trail", "Adventure Park", "Market", "Lake")):
        coords = {} if fault == "no-gps" else gps(26.91 + i/200, 75.81)
        rows.append({"title": title, "rating": 4.9-i/10, "price": "Free" if i else "INR 100",
                     "operating_hours": hours, **coords})
    return {"local_results": rows}


class Provider:
    def __init__(self):
        self.calls = []
        self.fault = ""

    def search(self, params):
        section = {"google_flights": "flight", "google_hotels": "hotel",
                   "google_maps": "activity", "google": "activity"}[params["engine"]]
        self.calls.append((section, params))
        if self.fault == section:
            raise ProviderError("simulated outage", retryable=True)
        if section == "flight":
            return flights(params, self.fault)
        if section == "hotel":
            return hotels(self.fault)
        return sights(params, self.fault)
