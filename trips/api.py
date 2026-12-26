"""My Trips on the web. It needs an account, no AI and no searches."""
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse

from core import accounts as users
from core.capacity import charge
from trips.models import ChangeAbout, ChangeDates, ChangeItem, Copy, Move, NewTrip
from trips.store import Trips

SAVES = 120  # a minute for each person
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
    return HTMLResponse(html.replace('<html lang="en">', f'<html lang="en" data-account="{identity[0].account}">'))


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
