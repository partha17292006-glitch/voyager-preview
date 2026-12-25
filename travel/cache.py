"""Remembers train lists and stations. Only station codes and dates go in, never a place a traveler typed."""
import hashlib
import json
import time
from threading import Lock

from pydantic_core import to_jsonable_python

from core.capacity import current
from memory.storage import transaction
from travel.limits import STATION_CACHE_SECONDS

CACHE_ROWS = 200


def _digest(kind, params):
    return hashlib.sha256(json.dumps([kind, params], sort_keys=True, default=str).encode()).hexdigest()


class TravelCache:
    """The database when a customer is present, so workers share it, otherwise this process."""
    def __init__(self):
        self.rows, self.lock = {}, Lock()

    def get(self, kind, params, seconds):
        """Return the stored JSON value, or None. An empty list is a stored answer."""
        key, oldest = _digest(kind, params), int(time.time()) - seconds
        if customer := current.get():
            with transaction(customer.db, write=False) as q:
                row = q.execute("SELECT fetched,payload FROM voyager_travel_cache WHERE digest=?", (key,)).fetchone()
        else:
            with self.lock:
                row = self.rows.get(key)
        if not row:
            return None
        if row[0] <= oldest:
            self._delete(key, oldest)
            return None
        return json.loads(row[1])

    def put(self, kind, params, value):
        """Store a successful answer. Pydantic models and dataclasses are stored as plain JSON."""
        key, now = _digest(kind, params), int(time.time())
        payload = json.dumps(to_jsonable_python(value))
        expired = now - STATION_CACHE_SECONDS  # the longest any row is kept
        if customer := current.get():
            with transaction(customer.db) as q:
                q.execute("DELETE FROM voyager_travel_cache WHERE fetched<=?", (expired,))
                q.execute("""INSERT INTO voyager_travel_cache VALUES (?,?,?) ON CONFLICT(digest)
                             DO UPDATE SET fetched=excluded.fetched,payload=excluded.payload""", (key, now, payload))
                q.execute("""DELETE FROM voyager_travel_cache WHERE digest NOT IN
                             (SELECT digest FROM voyager_travel_cache ORDER BY fetched DESC LIMIT ?)""", (CACHE_ROWS,))
        else:
            with self.lock:
                self.rows[key] = (now, payload)
                for old in [k for k, row in self.rows.items() if row[0] <= expired]:
                    del self.rows[old]
                while len(self.rows) > CACHE_ROWS:
                    del self.rows[min(self.rows, key=lambda k: self.rows[k][0])]

    def _delete(self, key, oldest):
        if customer := current.get():
            with transaction(customer.db) as q:
                q.execute("DELETE FROM voyager_travel_cache WHERE digest=? AND fetched<=?", (key, oldest))
        else:
            with self.lock:
                self.rows.pop(key, None)
