"""Travel options on the web, with the same access rules as Plan My Trip. Nothing is saved."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, StringConstraints

from core import accounts as users
from core.capacity import DAY, UNLIMITED, charge, current, setting
from providers.provider import ProviderError
from travel import limits
from travel.cache import TravelCache
from travel.form import form_errors
from travel.models import Place, TravelForm, TravelResponse
from travel.places import find_places
from travel.run import Sources, find_routes
from trip_agent.api import Visitor, kept_open
from trip_agent.search import Cache

IST = timezone(timedelta(hours=5, minutes=30))
web_directory = Path(__file__).resolve().parents[1] / "web"


class PlaceQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=200)]


class TravelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: UUID
    form: TravelForm


def add_travel_routes(app, live_turn):
    cache, flight_cache = TravelCache(), Cache()

    def now():
        return datetime.now(app.state.timezone).astimezone(IST).replace(tzinfo=None)

    def limit(user, owner):
        if user:
            charge(user.db, "requests", owner, [(owner, 60, 12), (None, 60, 100)])

    @app.get("/travel", include_in_schema=False)
    def page(request: Request):
        if not app.state.accounts:
            return FileResponse(web_directory / "travel.html", media_type="text/html")
        identity = users.resolve(request)
        if not identity:
            return FileResponse(web_directory / ("login.html" if app.state.ready else "setup.html"))
        html = (web_directory / "travel.html").read_text(encoding="utf-8")
        return HTMLResponse(html.replace('<html lang="en">', f'<html lang="en" data-account="{identity[0].account}">'))

    @app.post("/travel/places", response_model=list[Place])
    def places(query: PlaceQuery, who: Visitor):
        user, owner = who
        limit(user, owner)
        token = current.set(user)  # so the lookup counts towards the search limits
        try:
            return find_places(query.text)
        except ProviderError:
            raise HTTPException(503, "Places could not be searched just now. Please try again later.") from None
        finally:
            current.reset(token)

    @app.post("/travel/check")
    def check(form: TravelForm, who: Visitor):
        return {"errors": form_errors(form, now().date())}

    @app.post("/travel/stream", response_class=StreamingResponse, response_model=None)
    def stream(payload: TravelRequest, request: Request, who: Visitor):
        user, owner = who
        limit(user, owner)
        if errors := form_errors(payload.form, now().date()):
            # The same shape FastAPI uses for a bad field, so the page reads both alike.
            raise HTTPException(422, [{"loc": ["body", "form", field], "msg": message}
                                      for field, message in errors.items()])

        def search(emit) -> TravelResponse:
            if user:
                charge(user.db, "turn", owner, [(owner, 60, setting("USER_TURNS_RPM", UNLIMITED)),
                                                (owner, DAY, setting("USER_TURNS_DAILY", UNLIMITED))])
            response = find_routes(payload.form, now(), Sources(cache, flight_cache), emit,
                                   rail_enabled=limits.rail_enabled())
            if user and app.state.assistant_for(user):
                from assistant.handoff import travel

                response.discussion = travel(owner, payload.form, response)
            return response

        def run(emit):
            if not user:  # one token runs one search at a time
                with app.state.locks[int(owner[:2], 16) % len(app.state.locks)]:
                    return search(emit)
            with user.slot(emit):
                users.signed_in(request)
                return search(emit)

        return StreamingResponse(
            kept_open(live_turn(run, str(payload.run_id))),
            media_type="application/x-ndjson", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
