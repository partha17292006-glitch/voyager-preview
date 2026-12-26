"""RailCore: trains between two stations on a date, and one station by its code."""
import os
from datetime import datetime, timedelta, timezone

from providers.provider import ProviderError, number, objects, request_json, strings, text
from travel.models import ClassFare, Hub, Service

BASE = "https://ir.railcore.tech/v1"
LINK = "https://www.irctc.co.in/nget/train-search"
UNRESERVED = "GS"  # general seating: RailCore's code for coaches without a booking
IST = timezone(timedelta(hours=5, minutes=30))


def _get(path, params) -> dict:
    key = os.getenv("RAILCORE_API_KEY")
    if not key:
        raise ProviderError("RailCore configuration", retryable=False)
    # The provider error carries the status: 429 limit, 402 month used up, 401 or 403 key problem.
    answer = request_json("RailCore", "GET", BASE + path, params=params, headers={"X-RailCore-Key": key})
    if answer.get("success") is not True or not isinstance(answer.get("data"), dict):
        raise ProviderError("RailCore", retryable=False)
    return answer["data"]


def _updated(value):
    try:
        moment = datetime.fromisoformat(text(value))
    except ValueError:
        return None
    return moment.astimezone(IST).replace(tzinfo=None) if moment.tzinfo else moment


class Trains(list):
    """The trains found. `unreserved` holds the numbers of those left out for having no reserved class."""
    def __init__(self, trains=(), unreserved=()):
        super().__init__(trains)
        self.unreserved = list(unreserved)


def _rupees(value):
    fare = number(value)
    return round(fare) if fare else None


def _class(item):
    return ClassFare(code=text(item.get("class_code")), fare=_rupees(item.get("fare")),
                     status=text(item.get("status")), text=text(item.get("text")),
                     updated=_updated(item.get("last_updated_at")))


def _train(item, day):
    """One train, or None when its answer cannot be trusted."""
    fields = {name: text(item.get(key)) for name, key in (
        ("number", "train_number"), ("start_code", "from_station_code"), ("start_name", "from_station_name"),
        ("end_code", "to_station_code"), ("end_name", "to_station_name"))}
    minutes = number(item.get("duration_minutes"))
    summary = item.get("availability_summary")
    if not all(fields.values()) or not minutes or not isinstance(summary, list):
        return None
    try:
        departure = datetime.combine(day, datetime.strptime(text(item.get("departure_time")), "%H:%M").time())
        arrival = departure + timedelta(minutes=int(minutes))
    except (ValueError, OverflowError):
        return None
    if arrival.strftime("%H:%M") != text(item.get("arrival_time")):
        return None
    classes = [_class(entry) for entry in objects(summary) if text(entry.get("class_code")) not in ("", UNRESERVED)]
    if not classes:  # no seat data loaded: the classes are known, their fares and seats are not
        classes = [ClassFare(code=text(code), fare=None, status="", text="", updated=None)
                   for code in strings(item.get("classes")) if code != UNRESERVED]
    name = text(item.get("extended_train_name")) or text(item.get("train_name")) or fields["number"]
    return Service(kind="train", name=name, departure=departure, arrival=arrival, price=None, classes=classes,
                   source="RailCore", link=LINK,
                   quoted_at=min((c.updated for c in classes if c.updated), default=None), **fields)


def trains(a: str, b: str, day) -> Trains:
    """Trains with a reserved class between the cities of two stations. Each train names its own stations."""
    try:
        data = _get("/routes/trains", {"from": a, "to": b, "date": day.isoformat(), "quota": "GN",
                                       "match": "city", "trains": "all"})
    except ProviderError as exc:
        if exc.status == 404:  # NO_TRAINS_FOUND
            return Trains()
        raise
    rows = data.get("trains")
    if not isinstance(rows, list):
        raise ProviderError("RailCore", retryable=False)
    found = [train for row in objects(rows) if (train := _train(row, day))]
    if rows and not found:
        raise ProviderError("RailCore", retryable=False)
    return Trains([train for train in found if train.classes],
                  [train.number for train in found if not train.classes])


def fares(number: str, start_code: str, end_code: str) -> dict[str, int]:
    """{class: fare per person} from RailCore's fare table, empty when it has none for this train."""
    try:
        data = _get("/fares/estimate", {"train_number": number, "from": start_code, "to": end_code,
                                        "quota": "GN"})
    except ProviderError as exc:
        if exc.status == 404:
            return {}
        raise
    rows = data.get("fares")
    if not isinstance(rows, list):
        raise ProviderError("RailCore", retryable=False)
    found = {code: fare for row in objects(rows)
             if (code := text(row.get("class_code"))) and (fare := _rupees(row.get("fare")))
             and text(row.get("currency")) in ("", "INR")}
    if rows and not found:
        raise ProviderError("RailCore", retryable=False)
    return found


def station(code: str) -> Hub | None:
    """The station with this current or old code."""
    code = code.strip().upper()
    for item in objects(_get("/stations/search", {"q": code, "limit": 3}).get("results")):
        current = text(item.get("station_code"))
        lat, lon = item.get("latitude"), item.get("longitude")
        if (current and code in (current, *strings(item.get("aliases")))
                and number(lat) is not None and number(lon) is not None):
            name = text(item.get("display_name")) or text(item.get("station_name")) or current
            return Hub("station", current, name, lat, lon)
    return None
