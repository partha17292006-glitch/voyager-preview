"""The finder pages on the web, with the same access rules as the Route planner. Nothing is saved."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Generic, TypeVar
from uuid import UUID

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict

from core import accounts as users
from core.capacity import DAY, UNLIMITED, charge, setting
from finders.hotels import HotelForm, find_hotels, hotel_errors
from finders.itinerary import ItineraryForm, find_itinerary, itinerary_errors
from providers.provider import ProviderError
from trip_agent.api import Visitor, kept_open
from trip_agent.search import Cache

IST = timezone(timedelta(hours=5, minutes=30))
web_directory = Path(__file__).resolve().parents[1] / "web"
Form = TypeVar("Form", bound=BaseModel)


class FinderRequest(BaseModel, Generic[Form]):
    model_config = ConfigDict(extra="forbid")
    run_id: UUID
    form: Form


def add_finder(app, live_turn, name, form_type, form_errors, find, down):
    """A page at /name, its form check and its streamed search."""
    cache = Cache()

    def today():
        return datetime.now(app.state.timezone).astimezone(IST).date()

    @app.get(f"/{name}", include_in_schema=False)
    def page(request: Request):
        file = web_directory / f"{name}.html"
        if not app.state.accounts:
            return FileResponse(file, media_type="text/html")
        identity = users.resolve(request)
        if not identity:
            return FileResponse(web_directory / ("login.html" if app.state.ready else "setup.html"))
        html = file.read_text(encoding="utf-8")
        return HTMLResponse(html.replace('<html lang="en">', f'<html lang="en" data-account="{identity[0].account}">'))

    @app.post(f"/{name}/check")
    def check(form: form_type, who: Visitor):
        return {"errors": form_errors(form, today())}

    @app.post(f"/{name}/stream", response_class=StreamingResponse, response_model=None)
    def stream(payload: FinderRequest[form_type], request: Request, who: Visitor):
        user, owner = who
        if user:
            charge(user.db, "requests", owner, [(owner, 60, 12), (None, 60, 100)])
        if errors := form_errors(payload.form, today()):
            raise HTTPException(422, [{"loc": ["body", "form", field], "msg": message}
                                      for field, message in errors.items()])

        def search(emit):
            if user:
                charge(user.db, "turn", owner, [(owner, 60, setting("USER_TURNS_RPM", UNLIMITED)),
                                                (owner, DAY, setting("USER_TURNS_DAILY", UNLIMITED))])
            try:
                response = find(payload.form, cache, emit)
            except ProviderError as exc:
                raise HTTPException(503, getattr(exc, "message", down)) from None
            if user and app.state.assistant_for(user):
                from assistant.handoff import hotels, itinerary

                response.discussion = (hotels(owner, payload.form, response) if name == "hotels"
                                       else itinerary(owner, response))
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


def add_finder_routes(app, live_turn):
    add_finder(app, live_turn, "hotels", HotelForm, hotel_errors, find_hotels,
               "Hotels could not be searched just now. Please try again later.")
    add_finder(app, live_turn, "itinerary", ItineraryForm, itinerary_errors, find_itinerary,
               "Places could not be searched just now. Please try again later.")
