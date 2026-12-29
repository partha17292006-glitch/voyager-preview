"""My Trips on the web. Account-scoped editing and destination lookups."""
from html import escape
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import StringConstraints

from core import accounts as users
from core.capacity import charge, current
from providers.provider import ProviderError
from trips.models import (Change, ChangeAbout, ChangeDates, ChangeItem, Copy, Move, NewTrip, PutBack, RemoveDay,
                          Strict)
from trips.places import photos, sights, suggest
from trips.store import Trips

SAVES = 120  # a minute for each person
SUGGESTIONS = 60  # a minute for each person
web_directory = Path(__file__).resolve().parents[1] / "web"
router = APIRouter()


def mine(request: Request):
    if not request.app.state.accounts:
        raise HTTPException(404, "My trips needs an account.")
    user = users.signed_in(request)[0]
    if request.method != "GET":
        charge(user.db, "trips", user.account, [(user.account, 60, SAVES)])
    return Trips(user.db, user.account)


Mine = Annotated[Trips, Depends(mine)]


def page(request, name):
    file = web_directory / name
    if not request.app.state.accounts:
        return FileResponse(file, media_type="text/html")
    identity = users.resolve(request)
    if not identity:
        return FileResponse(web_directory / ("login.html" if request.app.state.ready else "setup.html"))
    html = file.read_text(encoding="utf-8")
    return HTMLResponse(html.replace('<html lang="en">', f'<html lang="en" data-account="{identity[0].account}" '
                                     f'data-name="{escape(identity[1])}">'))


class Typed(Strict):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=100)]


def lookup(request, operation, *args):
    if not request.app.state.accounts:
        raise HTTPException(404, "My trips needs an account.")
    user = users.signed_in(request)[0]
    charge(user.db, "suggestions", user.account, [(user.account, 60, SUGGESTIONS)])
    token = current.set(user)  # so the lookup counts towards the search limits
    try:
        return operation(*args)
    except ProviderError:
        message = ("Place search is unavailable. You can still add a custom plan." if operation is sights
                   else "Suggestions are not working just now. You can use what you typed.")
        raise HTTPException(503, message) from None
    finally:
        current.reset(token)


@router.post("/api/places")
def places(body: Typed, request: Request):
    """Places a typed name could mean. The typed words are never logged."""
    return lookup(request, suggest, body.text)


class Explore(Strict):
    destination: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    query: Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)] = ""


@router.post("/api/trips/explore")
def explore(body: Explore, request: Request):
    return lookup(request, sights, body.destination, body.query)


@router.post("/api/places/photos")
def place_photos(body: Typed, trips: Mine):
    """A photo for each suggestion, in the same order. Asked for separately, so the names never wait for it."""
    return photos(body.text)


@router.get("/trips", include_in_schema=False)
def trips_page(request: Request):
    return page(request, "trips.html")


@router.get("/trips/{trip}", include_in_schema=False)
def trip_page(trip: UUID, request: Request):
    return page(request, "trip.html")


@router.get("/api/trips")
def all_trips(trips: Mine):
    return trips.list()


@router.post("/api/trips")
def create(body: NewTrip, trips: Mine):
    trips.create(str(body.id), body.trip)
    return trips.load(str(body.id))


@router.get("/api/trips/{trip}")
def load(trip: UUID, trips: Mine):
    return trips.load(str(trip))


@router.delete("/api/trips/{trip}")
def delete(trip: UUID, trips: Mine):
    trips.delete(str(trip))
    return {"ok": True}


@router.post("/api/trips/{trip}/copy")
def copy(trip: UUID, body: Copy, trips: Mine):
    trips.copy(str(trip), str(body.id))
    return trips.load(str(body.id))


@router.put("/api/trips/{trip}/about")
def about(trip: UUID, body: ChangeAbout, trips: Mine):
    trips.about(str(trip), body.revision, body.about)
    return trips.load(str(trip))


@router.post("/api/trips/{trip}/dates")
def dates(trip: UUID, body: ChangeDates, trips: Mine):
    summary = trips.dates(str(trip), body.revision, body.dates, body.shift, body.apply)
    return dict(trips.load(str(trip)), summary=summary)


@router.post("/api/trips/{trip}/days")
def add_day(trip: UUID, body: Change, trips: Mine):
    trips.add_day(str(trip), body.revision)
    return trips.load(str(trip))


@router.post("/api/trips/{trip}/days/remove")
def remove_day(trip: UUID, body: RemoveDay, trips: Mine):
    summary = trips.remove_day(str(trip), body.revision, body.day, body.sure)
    return dict(trips.load(str(trip)), summary=summary)


@router.post("/api/trips/{trip}/days/put-back")
def put_back(trip: UUID, body: PutBack, trips: Mine):
    trips.put_back(str(trip), body.revision, body.dates, body.items)
    return trips.load(str(trip))


@router.put("/api/trips/{trip}/items/{item}")
def save_item(trip: UUID, item: UUID, body: ChangeItem, trips: Mine):
    trips.save_item(str(trip), body.revision, str(item), body.item, body.position)
    return trips.load(str(trip))


@router.post("/api/trips/{trip}/items/{item}/move")
def move(trip: UUID, item: UUID, body: Move, trips: Mine):
    trips.move(str(trip), body.revision, str(item), body.day, body.before and str(body.before))
    return trips.load(str(trip))


@router.delete("/api/trips/{trip}/items/{item}")
def delete_item(trip: UUID, item: UUID, revision: int, trips: Mine):
    trips.delete_item(str(trip), revision, str(item))
    return trips.load(str(trip))
