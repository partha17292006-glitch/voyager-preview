"""Flight, hotel and place searches for Plan My Trip, with a 60-minute cache and a request count."""
import hashlib
import json
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import zip_longest
from threading import Lock

from pydantic import TypeAdapter

from core.capacity import current
from memory.storage import transaction
from providers.provider import ProviderError, oldest_fare, refresh_fares, searches_left
from providers.serp_activity import serp_activity
from providers.serp_flight import serp_flight
from providers.serp_hotel import serp_hotel
from providers.serp_maps import serp_maps
from schemas.planner import TravelOption


CACHE_SECONDS = 3600
CACHE_ROWS = 200
OPTIONAL_LIMIT = 7  # optional searches never take a run past this many requests
LOWEST_PRICE = 3  # Google Hotels sort_by
UNCOUNTED = 1000  # high enough that counting never stops a request

# The words Google uses in hotel amenities for each checkbox in models.Facility.
FACILITY_WORDS = {
    "pool": r"pools?(?! table)", "breakfast": "breakfast", "wifi": "wi-?fi", "parking": "parking",
    "air_conditioning": r"air[- ]condition(ing|ed)", "gym": "gym|fitness", "spa": "spa",
    "restaurant": "restaurants?", "kitchen": "kitchens?|kitchenettes?", "airport_shuttle": "airport shuttle",
    "pets": "pet[- ]friendly|pets allowed", "kids": "(kid|child)[- ]friendly|kids'? club",
    "accessible": "accessible|accessibility",
}

_options = TypeAdapter(list[TravelOption])


@dataclass
class Found:
    options: list
    requests: int = 0
    quoted_at: datetime | None = None
    removed: int = 0  # dropped by the time window or the facility boxes
    skipped: bool = False  # optional search not started: the request limit was reached


class Cache:
    """The database when a customer is present, so workers share it, otherwise this process."""
    def __init__(self):
        self.rows, self.lock = {}, Lock()

    def get(self, key):
        """Return (options, quoted_at) or None."""
        oldest = int(time.time()) - CACHE_SECONDS
        if customer := current.get():
            with transaction(customer.db, write=False) as q:
                row = q.execute("SELECT fetched,payload FROM voyager_plan_cache WHERE digest=? AND fetched>?",
                                (key, oldest)).fetchone()
        else:
            with self.lock:
                row = self.rows.get(key)
        if not row or row[0] <= oldest:
            return None
        return _options.validate_json(row[1]), datetime.fromtimestamp(row[0], UTC)

    def put(self, key, options, quoted_at=None):
        now = int(time.time())
        fetched = int(quoted_at.timestamp()) if quoted_at else now
        payload = _options.dump_json(options).decode()
        if customer := current.get():
            with transaction(customer.db) as q:
                q.execute("DELETE FROM voyager_plan_cache WHERE fetched<=?", (now - CACHE_SECONDS,))
                q.execute("""INSERT INTO voyager_plan_cache VALUES (?,?,?) ON CONFLICT(digest)
                             DO UPDATE SET fetched=excluded.fetched,payload=excluded.payload""",
                          (key, fetched, payload))
                q.execute("""DELETE FROM voyager_plan_cache WHERE digest NOT IN
                             (SELECT digest FROM voyager_plan_cache ORDER BY fetched DESC LIMIT ?)""",
                          (CACHE_ROWS,))
        else:
            with self.lock:
                self.rows[key] = (fetched, payload)
                while len(self.rows) > CACHE_ROWS:
                    del self.rows[min(self.rows, key=lambda k: self.rows[k][0])]


def cache_key(kind, params):
    return hashlib.sha256(json.dumps([kind, params], sort_keys=True, default=str).encode()).hexdigest()


def _search(service, kind, params, call, cache, fresh, used, limit=UNCOUNTED):
    """One cached provider call. `used` is what the run has already spent, for optional searches."""
    key = cache_key(kind, params)
    if not fresh and (hit := cache.get(key)):
        return Found(hit[0], 0, hit[1])
    if used >= OPTIONAL_LIMIT:
        return Found([], skipped=True)
    limit = OPTIONAL_LIMIT - used if used else limit
    # fresh must also bypass the provider layer's own short cache.
    tokens = [(searches_left, searches_left.set(limit)), (refresh_fares, refresh_fares.set(fresh)),
              (oldest_fare, oldest_fare.set(None))]
    try:
        options = call()
        requests = limit - searches_left.get()
        quoted = oldest_fare.get() or datetime.fromtimestamp(time.time(), UTC)
    except ProviderError as exc:
        if used and not searches_left.get():
            return Found([], limit, skipped=True)
        exc.service, exc.requests = service, limit - searches_left.get()
        raise
    finally:
        for variable, token in reversed(tokens):
            variable.reset(token)
    cache.put(key, options, quoted)
    return Found(options, requests, quoted)


def in_window(moment, window):
    hour = moment.hour
    if window == "night":
        return hour >= 21 or hour < 5
    start, end = {"morning": (5, 12), "afternoon": (12, 17), "evening": (17, 21)}[window]
    return start <= hour < end


def flights(service, origin, destination, day, window, trip, cache, fresh, limit=UNCOUNTED):
    one_way = trip.model_copy(update={"departure_date": day, "return_date": None, "trip_type": "one_way",
                                      "flight_max_price": None})  # the cheapest price must stay known
    params = one_way.model_dump(include={"adults", "child_ages", "currency", "cabin", "nonstop"})
    params.update(origin=origin, destination=destination, day=day)
    found = _search(service, "flight", params,
                    lambda: serp_flight(origin, destination, one_way, None)[0], cache, fresh, 0, limit)
    if window:
        kept = [option for option in found.options if in_window(option.departure, window)]
        found.removed, found.options = len(found.options) - len(kept), kept
    return found


def outbound(form, route, trip, cache, fresh=False):
    return flights("outbound flights", route.origin_code, route.destination_code, form.leave,
                    form.leave_window, trip, cache, fresh)


def returning(form, route, trip, cache, fresh=False):
    return flights("return flights", route.destination_code, route.origin_code, form.back,
                    form.back_window, trip, cache, fresh)


def has_facilities(hotel, wanted):
    offered = [a.casefold() for a in hotel.amenities if not a.casefold().startswith(("no ", "not "))]
    return all(any(re.search(rf"\b({FACILITY_WORDS[name]})\b", a) for a in offered) for name in wanted)


def hotels(form, route, trip, check_in, check_out, cache, look_for=None, sort_by=None, fresh=False, used=0):
    country = route.country if route.abroad else None
    params = trip.model_dump(include={"destination", "adults", "child_ages", "currency", "rooms"})
    params.update(country=country, check_in=check_in, check_out=check_out, look_for=look_for, sort_by=sort_by)
    found = _search("hotels", "hotel", params,
                    lambda: serp_hotel(trip, check_in, check_out, country, look_for, sort_by), cache, fresh, used)
    kept = [hotel for hotel in found.options if has_facilities(hotel, form.facilities)]
    found.removed, found.options = len(found.options) - len(kept), kept
    return found


def places(trip, words, visits_wanted, cache, fresh=False, used=0):
    """The traveler's words and the general search, taken in turn, so that a wish does not hide the famous places."""
    def search(focus, spent):
        params = {"destination": trip.destination, "currency": trip.currency, "words": focus}
        return _search("places", "places", params, lambda: serp_activity(trip, focus=focus), cache, fresh, spent)

    first = search(words or None, used)
    if not words or not visits_wanted:  # none wanted: only the focused search
        return first
    try:
        general = search(None, used + first.requests)
    except ProviderError as exc:
        if not first.options:
            exc.requests += first.requests
            raise
        general = Found([], exc.requests)  # the traveler's own words found places, so go on with those
    merged = {option.id: option for pair in zip_longest(first.options, general.options) for option in pair if option}
    return Found(list(merged.values()), first.requests + general.requests,
                 min(filter(None, (first.quoted_at, general.quoted_at)), default=None),
                 skipped=first.skipped or general.skipped)


def _maps(service, kind, query, section, trip, cache, fresh, used):
    """An optional search of one request, so `used` alone keeps a run at OPTIONAL_LIMIT."""
    params = {"destination": trip.destination, "currency": trip.currency, "query": query}
    return _search(service, kind, params,
                   lambda: serp_maps(query, trip.destination, trip.currency, section=section), cache, fresh, used)


def food(trip, words, cache, fresh=False, used=0):
    words = re.sub(r"\s*\brestaurants?$", "", (words or "").strip(), flags=re.IGNORECASE)  # the AI often repeats it
    query = " ".join(filter(None, (words, "restaurants in", trip.destination)))
    return _maps("restaurants", "food", query, "food", trip, cache, fresh, used)


def day_trips(trip, cache, fresh=False, used=0):
    return _maps("day trips", "day trips", "day trips from " + trip.destination, "activity", trip, cache, fresh, used)


def interest(trip, words, cache, used=0):
    """One search for places that match the traveler's own words. Always optional."""
    return _maps("places", "interest", f"{words} in {trip.destination}", "activity", trip, cache, False, used)
