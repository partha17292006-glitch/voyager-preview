"""Saved trips in the database. Every query names the account, so one person can never reach another's trip."""
import time
from datetime import timedelta

from fastapi import HTTPException

from memory.storage import transaction
from trips.models import DAYS, ITEMS, TRIPS, Kept, Trip
from trips.rules import arrange, by_time, new_dates, ordered, without_day

STALE = "This trip was changed somewhere else."


def now():
    return int(time.time() * 1000)


def _trip(q, account, trip):
    row = q.execute("SELECT details,revision,updated FROM voyager_trips WHERE id=? AND account=?",
                    (trip, account)).fetchone()
    if not row:
        raise HTTPException(404, "This trip was not found.")
    return Trip.model_validate_json(row[0]), row[1], row[2]


def _items(q, trip):
    return {key: Kept.model_validate_json(details) for key, details in
            q.execute("SELECT id,details FROM voyager_trip_items WHERE trip=?", (trip,)).fetchall()}


def _put(q, trip, key, item):
    q.execute("""INSERT INTO voyager_trip_items(trip,id,details) VALUES (?,?,?)
                 ON CONFLICT(trip,id) DO UPDATE SET details=excluded.details""", (trip, key, item.model_dump_json()))


def _shown(trip, details, revision, items):
    return dict(id=trip, revision=revision, trip=details.model_dump(mode="json"),
                items=[dict(id=key, **item.model_dump(mode="json")) for key, item in items.items()])


class Trips:
    def __init__(self, db, account):
        self.db, self.account = db, account

    def _next(self, q, trip, revision, details=None):
        """Claim the next version, or refuse because someone saved first."""
        sql, args = "UPDATE voyager_trips SET revision=revision+1,updated=?", (now(),)
        if details:
            sql, args = sql + ",details=?", args + (details.model_dump_json(),)
        if not q.execute(sql + " WHERE id=? AND account=? AND revision=?",
                         args + (trip, self.account, revision)).rowcount:
            _trip(q, self.account, trip)  # not found, rather than changed
            raise HTTPException(409, STALE)

    def list(self):
        with transaction(self.db, write=False) as q:
            rows = q.execute("""SELECT id,details,updated,(SELECT COUNT(*) FROM voyager_trip_items i WHERE i.trip=t.id)
                                FROM voyager_trips t WHERE account=?""", (self.account,)).fetchall()
        found = [dict(id=key, items=count, updated=updated, **Trip.model_validate_json(details).model_dump(
            mode="json", include={"title", "destinations", "start", "end", "adults", "child_ages"}))
            for key, details, updated, count in rows]
        return sorted(found, key=lambda trip: (trip["start"], trip["title"]))

    def load(self, trip):
        with transaction(self.db, write=False) as q:
            details, revision, _ = _trip(q, self.account, trip)
            return _shown(trip, details, revision, _items(q, trip))

    def create(self, trip, details, items=()):
        with transaction(self.db) as q:
            # The account row is locked first, so two requests cannot both take the last place.
            q.execute("SELECT id FROM voyager_users WHERE id=?" + (" FOR UPDATE" if q.postgres else ""), (self.account,))
            owner = q.execute("SELECT account FROM voyager_trips WHERE id=?", (trip,)).fetchone()
            if owner:
                if owner[0] != self.account:
                    raise HTTPException(409, "Please try again.")
                return  # a repeated request: the trip is already there
            if q.execute("SELECT COUNT(*) FROM voyager_trips WHERE account=?", (self.account,)).fetchone()[0] >= TRIPS:
                raise HTTPException(422, f"You can keep up to {TRIPS} trips. Delete one you no longer need.")
            stamp = now()
            q.execute("INSERT INTO voyager_trips(id,account,created,updated,details) VALUES (?,?,?,?,?)",
                      (trip, self.account, stamp, stamp, details.model_dump_json()))
            for key, item in items:
                _put(q, trip, key, item)

    def copy(self, trip, new):
        """The same plan to use again. Nothing in a copy is booked."""
        with transaction(self.db, write=False) as q:
            details, _, _ = _trip(q, self.account, trip)
            items = _items(q, trip)
        details = details.model_copy(update={
            "title": details.title[:113] + " (copy)", "checklist": [tick.model_copy(update={"done": False})
                                                                    for tick in details.checklist]})
        self.create(new, details, [(key, item.model_copy(update={"status": "planned"})) for key, item in items.items()])

    def about(self, trip, revision, about):
        with transaction(self.db) as q:
            details, current, _ = _trip(q, self.account, trip)
            wanted = Trip(**about.model_dump(), start=details.start, end=details.end)
            if wanted != details:  # a repeated request changes nothing
                self._next(q, trip, revision, wanted)

    def dates(self, trip, revision, dates, shift, apply):
        with transaction(self.db, write=apply) as q:
            details, _, _ = _trip(q, self.account, trip)
            items = _items(q, trip)
            changed, summary = new_dates(details, items, dates, shift)
            if apply:
                self._next(q, trip, revision, details.model_copy(update={"start": dates.start, "end": dates.end}))
                for key, item in changed.items():
                    _put(q, trip, key, item)
            return summary

    def add_day(self, trip, revision):
        with transaction(self.db) as q:
            details, _, _ = _trip(q, self.account, trip)
            if (details.end - details.start).days + 1 >= DAYS:
                raise HTTPException(422, f"A trip can have up to {DAYS} days.")
            self._next(q, trip, revision, details.model_copy(update={"end": details.end + timedelta(days=1)}))

    def remove_day(self, trip, revision, day, sure):
        """What it did, or what the person must agree to first: then `applied` is false and nothing changed."""
        with transaction(self.db) as q:
            details, current, _ = _trip(q, self.account, trip)
            if current != revision:
                raise HTTPException(409, STALE)
            if not details.start <= day <= details.end:
                raise HTTPException(422, "This day is not in the trip.")
            if details.start == details.end:
                raise HTTPException(422, "A trip needs at least one day.")
            end, changed, summary = without_day(details, _items(q, trip), day)
            if summary["booked"] and not sure:
                return dict(summary, applied=False)
            self._next(q, trip, revision, details.model_copy(update={"end": end}))
            for key, item in changed.items():
                _put(q, trip, key, item)
            return dict(summary, applied=True)

    def put_back(self, trip, revision, dates, places):
        with transaction(self.db) as q:
            details, _, _ = _trip(q, self.account, trip)
            items = _items(q, trip)
            self._next(q, trip, revision, details.model_copy(update={"start": dates.start, "end": dates.end}))
            for key, place in places.items():
                if str(key) in items:
                    _put(q, trip, str(key), Kept(**items[str(key)].model_dump(exclude={"day", "end_day", "position"}),
                                                 **place.model_dump()))

    def delete(self, trip):
        with transaction(self.db) as q:
            _trip(q, self.account, trip)
            q.execute("DELETE FROM voyager_trip_items WHERE trip=?", (trip,))
            q.execute("DELETE FROM voyager_trips WHERE id=? AND account=?", (trip, self.account))

    def save_item(self, trip, revision, key, item, position=None):
        with transaction(self.db) as q:
            _trip(q, self.account, trip)
            items = _items(q, trip)
            old = items.get(key)
            if old and old.model_dump(exclude={"position"}) == item.model_dump():
                return  # a repeated request
            if not old and len(items) >= ITEMS:
                raise HTTPException(422, f"A trip can hold up to {ITEMS} things. Delete some to add more.")
            self._next(q, trip, revision)
            items[key] = Kept(**item.model_dump(), position=old.position if old else 0)
            if old and (old.day, old.start) == (item.day, item.start):
                changed = {key}
            else:
                before = by_time(items, key, item.day)
                if position is not None:
                    before = next((other for other, kept in ordered(items, item.day)
                                   if other != key and kept.position >= position), None)
                changed = arrange(items, key, item.day, before)
            for other in changed:
                _put(q, trip, other, items[other])

    def move(self, trip, revision, key, day, before):
        with transaction(self.db) as q:
            _trip(q, self.account, trip)
            items = _items(q, trip)
            if key not in items:
                raise HTTPException(404, "This was already deleted.")
            item = items[key]
            if item.status == "booked" and day != item.day:
                raise HTTPException(422, "This is booked, so its day is not moved. Open Edit to change it.")
            self._next(q, trip, revision)
            if item.end_day:
                item.end_day = day and day + (item.end_day - item.day)
            for other in arrange(items, key, day, before):
                _put(q, trip, other, items[other])

    def delete_item(self, trip, revision, key):
        with transaction(self.db) as q:
            _trip(q, self.account, trip)
            if q.execute("SELECT 1 FROM voyager_trip_items WHERE trip=? AND id=?", (trip, key)).fetchone():
                self._next(q, trip, revision)
                q.execute("DELETE FROM voyager_trip_items WHERE trip=? AND id=?", (trip, key))
