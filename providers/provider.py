import hashlib
import json
from contextvars import ContextVar
from concurrent.futures import Future
from datetime import UTC, date, datetime
from threading import Lock
import os
import time
from urllib.parse import urlsplit

import requests
from fastapi import HTTPException
from core import tracing as workflow, turn_limits
from core.capacity import current
from memory.storage import transaction

refresh_fares = ContextVar("refresh_fares", default=False)
oldest_fare = ContextVar("oldest_fare", default=None)
searches_left = ContextVar("searches_left", default=None)
search_batch = ContextVar("search_batch", default=None)
_quota_lock = Lock()
_cache_lock = Lock()
_flight_cache = {}

QUOTA_SECONDS = 300
TRANSIENT_STATUS = {408, 429, 500, 502, 503, 504}


class ProviderError(Exception):
    def __init__(self, provider: str, *, retryable: bool, status: int | None = None):
        super().__init__(provider)
        self.retryable = retryable
        self.status = status  # the HTTP status, when the service answered


class SearchesFinished(ProviderError):
    """The month's web searches are used up. `message` is written for travelers."""
    def __init__(self, renews=None):
        super().__init__("SerpApi search limit", retryable=False, status=429)
        when = f" They renew on {renews.day} {renews:%B}." if renews else " Please try again later."
        self.message = "Our free searches for this month are finished." + when


_quota = {}  # the key's digest -> (checked, searches left, renewal date)


class SearchBatch:
    """Bound new requests across parallel jobs and share identical lookups in one turn."""
    def __init__(self, allowance):
        self.left = allowance
        self.lock = Lock()
        self.lookups = {}


    def take(self):
        with self.lock:
            if self.left <= 0:
                raise ProviderError("SerpApi search limit", retryable=True, status=429)
            self.left -= 1

    def run(self, params):
        key = json.dumps(params, sort_keys=True)
        with self.lock:
            future = self.lookups.get(key)
            first = future is None
            if first:
                self.lookups[key] = future = Future()
        if first:
            try:
                future.set_result((_serp_search(params), oldest_fare.get()))
            except Exception as exc:
                if isinstance(exc, ProviderError) and exc.status == 429:
                    with self.lock:
                        self.left = 0
                future.set_exception(exc)
        payload, stamp = future.result()
        if stamp:
            oldest_fare.set(min(oldest_fare.get() or stamp, stamp))
        return payload


def check_searches_left(key):
    """Stop before a search when none are left. The check is free, and a check that fails never blocks a search."""
    name = hashlib.sha256(key.encode()).hexdigest()
    checked, left, renews = _quota.get(name, (None, None, None))
    if checked is None or time.monotonic() - checked >= QUOTA_SECONDS:
        left = renews = None
        try:
            account = requests.get("https://serpapi.com/account.json", params={"api_key": key}, timeout=(3, 5)).json()
            left = number(account.get("total_searches_left"))
            renews = date.fromisoformat(text(account.get("plan_renewal_date"))[:10])
        except Exception:  # an unread answer leaves `left` unknown
            pass
        _quota[name] = (time.monotonic(), left, renews)
    if left is not None and left < 1:
        workflow.event(None, "SerpApi search skipped", "skipped", reason="Monthly search allowance exhausted")
        raise SearchesFinished(renews)


def request_json(provider: str, method: str, url: str, *, retry=True, **kwargs) -> dict:
    engine = kwargs.get("params", {}).get("engine")
    read_timeout = 20 if engine in {"google_maps", "google_hotels"} else 8
    status = None
    for attempt in range(2):
        limits = turn_limits.current.get()
        timeout = (3, read_timeout)
        if limits:
            left = limits.remaining()
            timeout = (min(3, left / 2), min(read_timeout, left / 2))
        remaining = searches_left.get()
        if provider == "SerpApi" and remaining is not None:
            if remaining <= 0:
                raise ProviderError("SerpApi search limit", retryable=True, status=status)
            searches_left.set(remaining - 1)
        status = None
        retryable = False
        retry_after = None
        if provider == "SerpApi" and attempt and search_batch.get() is not None:
            search_batch.get().take()
        customer = current.get()
        if customer:
            try:
                customer.provider(provider)
            except HTTPException as exc:
                raise ProviderError(provider + " usage limit", retryable=True) from exc
        try:
            with workflow.provider(provider, attempt+1, kwargs.get("params", {})) as output:
                response = requests.request(method, url, timeout=timeout, **kwargs)
                status = response.status_code
                retryable = response.status_code in TRANSIENT_STATUS
                retry_after = response.headers.get("Retry-After")
                output.update(http_status=response.status_code, status="failed")
                if response.ok:
                    payload = response.json()
                    if isinstance(payload, dict):
                        if not payload.get("error"):
                            output["status"] = "done"
                        return payload
        except (requests.Timeout, requests.ConnectionError):
            retryable = True
        except (requests.RequestException, ValueError):
            pass
        if not retry or not retryable or attempt == 1 or (status == 429 and provider=="SerpApi" and search_batch.get() is not None):
            raise ProviderError(provider, retryable=retryable, status=status)
        # Let the user retry later if the provider asks for a longer delay.
        if retry_after and retry_after not in {"0", "1"}:
            raise ProviderError(provider, retryable=True, status=status)
        delay = 1 if retry_after == "1" else 0.25
        if limits and limits.remaining() <= delay:
            raise TimeoutError("Provider retry deadline")
        time.sleep(delay)
    raise AssertionError("provider retry loop exhausted")


def serp_search(params: dict) -> dict:
    batch = search_batch.get()
    return batch.run(params) if batch else _serp_search(params)


def _serp_search(params: dict) -> dict:
    key = os.environ.get("SERP_API_KEY")
    if not key:
        raise ProviderError("SerpApi configuration", retryable=False)
    cache_key = None
    customer = current.get()
    shared = customer and params.get("engine") in ("google_flights","google_hotels")
    if shared:
        cache_key = hashlib.sha256((key + json.dumps(params,sort_keys=True)).encode()).hexdigest()
        if not refresh_fares.get():
            with transaction(customer.db,write=False) as q:
                row = q.execute("SELECT fetched,payload FROM voyager_cache WHERE digest=? AND fetched>?",
                                (cache_key,int(time.time())-900)).fetchone()
            if row:
                if params["engine"] in ("google_flights", "google_hotels"):
                    quoted = datetime.fromtimestamp(row[0],UTC)
                    oldest_fare.set(min(oldest_fare.get() or quoted, quoted))
                workflow.event(None, "Cached search", "reused", kind="cache")
                return json.loads(row[1])
    elif params.get("engine") == "google_flights":
        cache_key = hashlib.sha256((key + json.dumps(params, sort_keys=True)).encode()).digest()
        with _cache_lock:
            cached = _flight_cache.get(cache_key)
            if cached and not refresh_fares.get() and time.monotonic() - cached[0] < 900:
                oldest_fare.set(min(oldest_fare.get() or cached[2], cached[2]))
                workflow.event(None, "Cached fares", "reused", kind="cache",
                               origin=params.get("departure_id"), destination=params.get("arrival_id"))
                return cached[1]
    with _quota_lock:
        batch = search_batch.get()
        if batch:
            batch.take()
        check_searches_left(key)
        name = hashlib.sha256(key.encode()).hexdigest()
        if name in _quota:
            checked, remaining, renewal = _quota[name]
            if remaining is not None:
                _quota[name] = (checked, remaining - 1, renewal)
    payload = request_json(
        "SerpApi", "GET", "https://serpapi.com/search.json", params={**params, "api_key": key}
    )
    if payload.get("error"):
        error = str(payload["error"]).lower()
        if "hasn't returned any results" in error or "no results" in error:
            return {"search_metadata": mapping(payload.get("search_metadata"))}
        raise ProviderError("SerpApi", retryable=False)
    if shared:
        # Cache only public inventory, never request metadata, model prompts or user selections.
        snapshot = {k:payload[k] for k in ("best_flights","other_flights","properties") if payload.get(k)}
        if snapshot:
            url = mapping(payload.get("search_metadata")).get("google_flights_url")
            if url:
                snapshot["search_metadata"] = {"google_flights_url":url}
            raw = json.dumps(snapshot)
            if len(raw) <= 256000 and key not in raw:
                now = int(time.time())
                with transaction(customer.db) as q:
                    q.execute("DELETE FROM voyager_cache WHERE fetched<=?", (now-900,))
                    q.execute("""INSERT INTO voyager_cache VALUES (?,?,?) ON CONFLICT(digest)
                               DO UPDATE SET fetched=excluded.fetched,payload=excluded.payload""", (cache_key,now,raw))
                    q.execute("""DELETE FROM voyager_cache WHERE digest NOT IN
                                 (SELECT digest FROM voyager_cache ORDER BY fetched DESC LIMIT 64)""")
    elif cache_key and (payload.get("best_flights") or payload.get("other_flights")):
        with _cache_lock:
            if len(_flight_cache) >= 64:
                _flight_cache.pop(next(iter(_flight_cache)))
            _flight_cache[cache_key] = (time.monotonic(), payload, datetime.now(UTC))
    return payload


def objects(value) -> list[dict]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def mapping(value) -> dict:
    return value if isinstance(value, dict) else {}


def text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def strings(value) -> list[str]:
    return [item for item in value if isinstance(item, str) and item.strip()] if isinstance(value, list) else []


def number(value) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value < float("inf"):
        return value
    return None


def option_id(section: str, *fields: str) -> str:
    digest = hashlib.sha256("\0".join(fields).encode()).hexdigest()[:10]
    return f"{section}-{digest}"


def web_url(value) -> str:
    value = text(value)
    try:
        parsed = urlsplit(value)
        if parsed.scheme in {"http", "https"} and parsed.hostname and not parsed.username:
            return value
    except ValueError:
        pass
    return ""


def coordinates(item: dict) -> tuple[float, float] | None:
    gps = mapping(item.get("gps_coordinates"))
    lat, lon = gps.get("latitude"), gps.get("longitude")
    if type(lat) in (int, float) and type(lon) in (int, float) and -90 <= lat <= 90 and -180 <= lon <= 180:
        return float(lat), float(lon)
    return None
