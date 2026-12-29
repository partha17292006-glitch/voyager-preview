"""Plan My Trip on the web: the same access rules as /chat, and each person's saved plans."""
import asyncio
import re
import time
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from threading import Lock
from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from core import accounts as users
from core.capacity import DAY, UNLIMITED, charge, setting
from memory.storage import transaction

from trip_agent.form import check_form
from trip_agent.graph import run_plan
from trip_agent.models import FormCheck, PlanCard, PlanForm, PlanRequest, PlanResponse
from trip_agent.pdf import render_card
from trip_agent.search import Cache

KEPT = 20  # plans per person
TOKENS = 100  # without accounts plans are held in memory, so the number of people is capped too
# A card with 30 full days is larger than the 160,000 characters /itinerary.pdf takes. This holds one with
# 300 long stops, and stays under the 600,000 bytes main.py accepts.
PDF_CHARS = 400_000
STOPS = 20  # a day
QUIET = 15  # seconds without news before an empty line shows a proxy that the connection is in use
bearer = HTTPBearer(auto_error=False)
session_key_format = re.compile(r"[A-Za-z0-9_-]{43}")
web_directory = Path(__file__).resolve().parents[1] / "web"


class DatabasePlans:
    def __init__(self, db):
        self.db = db

    def find(self, owner, run):
        """Return (fingerprint, response JSON) or None."""
        with transaction(self.db, write=False) as q:
            return q.execute("SELECT fingerprint,response FROM voyager_plans WHERE account=? AND run=?",
                             (owner, run)).fetchone()

    def list(self, owner):
        with transaction(self.db, write=False) as q:
            rows = q.execute("""SELECT run,created,title FROM voyager_plans WHERE account=?
                                ORDER BY created DESC LIMIT ?""", (owner, KEPT)).fetchall()
        return [dict(run=run, created=created, title=title) for run, created, title in rows]

    def save(self, owner, run, fingerprint, title, response):
        with transaction(self.db) as q:
            newest = q.execute("SELECT MAX(created) FROM voyager_plans WHERE account=?", (owner,)).fetchone()[0]
            created = max(int(time.time() * 1000), (newest or 0) + 1)  # two saves never tie
            q.execute("""INSERT INTO voyager_plans(account,run,created,title,fingerprint,response)
                         VALUES (?,?,?,?,?,?) ON CONFLICT(account,run) DO NOTHING""",
                      (owner, run, created, title, fingerprint, response))
            q.execute("""DELETE FROM voyager_plans WHERE account=? AND run NOT IN
                         (SELECT run FROM voyager_plans WHERE account=? ORDER BY created DESC LIMIT ?)""",
                      (owner, owner, KEPT))


class MemoryPlans:
    def __init__(self):
        self.people, self.lock = OrderedDict(), Lock()  # owner -> {run: row}, oldest first

    def find(self, owner, run):
        with self.lock:
            row = self.people.get(owner, {}).get(run)
        return row and (row["fingerprint"], row["response"])

    def list(self, owner):
        with self.lock:
            rows = list(self.people.get(owner, {}).items())
        return [dict(run=run, created=row["created"], title=row["title"]) for run, row in reversed(rows)]

    def save(self, owner, run, fingerprint, title, response):
        with self.lock:
            plans = self.people.setdefault(owner, {})
            plans.setdefault(run, dict(created=int(time.time() * 1000), title=title,
                                       fingerprint=fingerprint, response=response))
            while len(plans) > KEPT:
                del plans[next(iter(plans))]
            self.people.move_to_end(owner)
            while len(self.people) > TOKENS:
                self.people.popitem(last=False)


def plan_title(form):
    leave, back = form.leave, form.back
    first = str(leave.day)
    if leave.year != back.year:
        first += f" {leave:%b %Y}"
    elif leave.month != back.month:
        first += f" {leave:%b}"
    return f"{form.origin} to {form.destination}, {first} to {back.day} {back:%b %Y}"


def visitor(auth: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
            user=Depends(users.planner_user)):
    """Return (the signed-in customer or None, the owner of the saved plans). A token is only kept as a digest."""
    if user:
        return user, user.account
    if not auth or not session_key_format.fullmatch(auth.credentials):
        raise HTTPException(401, "A session token is required.", headers={"WWW-Authenticate": "Bearer"})
    return None, users.digest(auth.credentials)


Visitor = Annotated[tuple, Depends(visitor)]


async def kept_open(lines):
    """The same lines, with an empty one whenever nothing was said for a while. The page skips empty lines."""
    following = asyncio.ensure_future(anext(lines, None))
    try:
        while True:
            if not (await asyncio.wait([following], timeout=QUIET))[0]:
                yield "\n"
                continue
            if (line := following.result()) is None:
                return
            yield line
            following = asyncio.ensure_future(anext(lines, None))
    finally:
        following.cancel()


def add_plan_routes(app, live_turn):
    cache, memory = Cache(), MemoryPlans()

    def plans():
        return DatabasePlans(app.state.db) if app.state.accounts else memory

    def today():
        return datetime.now(app.state.timezone).date()

    def discuss(response, user, owner, form=None):
        if user and app.state.assistant_for(user):
            from assistant.handoff import plan

            response.discussion = plan(owner, response, form)
        return response

    def answer(payload, user, owner, emit):
        run, fingerprint = str(payload.run_id), users.digest(payload.form.model_dump_json())
        store = plans()
        if saved := store.find(owner, run):
            if saved[0] != fingerprint:
                raise HTTPException(409, "This request ID was already used. Please start a new plan.")
            emit(dict(type="step", node="replay", title="Saved response", status="reused", kind="cache",
                      parent=None, data={"reason": "This plan was already made."}))
            return discuss(PlanResponse.model_validate_json(saved[1]), user, owner, payload.form)
        if app.state.model is None:
            raise HTTPException(503, "Trip planning is not available just now. Please try again later.")
        if user:
            charge(user.db, "turn", owner, [(owner, 60, setting("USER_TURNS_RPM", UNLIMITED)),
                                            (owner, DAY, setting("USER_TURNS_DAILY", UNLIMITED))])
        response = run_plan(app.state.model, cache, payload, today(), emit)
        if response.status == "plans":  # anything else may be tried again with the same ID
            store.save(owner, run, fingerprint, plan_title(payload.form), response.model_dump_json())
        return discuss(response, user, owner, payload.form)

    @app.get("/plan", include_in_schema=False)
    def page(request: Request):
        if not app.state.accounts:
            return FileResponse(web_directory / "plan.html", media_type="text/html")
        identity = users.resolve(request)
        if not identity:
            return FileResponse(web_directory / ("login.html" if app.state.ready else "setup.html"))
        html = (web_directory / "plan.html").read_text(encoding="utf-8")
        return HTMLResponse(html.replace('<html lang="en">', f'<html lang="en" data-account="{identity[0].account}">'))

    @app.post("/plan/check", response_model=FormCheck)
    def check(form: PlanForm, who: Visitor):
        return check_form(form, today())

    @app.post("/plan/stream", response_class=StreamingResponse, response_model=None)
    def stream(payload: PlanRequest, request: Request, who: Visitor):
        user, owner = who
        if user:
            charge(user.db, "requests", owner, [(owner, 60, 12), (None, 60, 100)])

        def run(emit):
            if not user:  # one token runs one plan at a time
                with app.state.locks[int(owner[:2], 16) % len(app.state.locks)]:
                    return answer(payload, user, owner, emit)
            with user.slot(emit):
                users.signed_in(request)
                return answer(payload, user, owner, emit)

        return StreamingResponse(
            kept_open(live_turn(run, str(payload.run_id))),
            media_type="application/x-ndjson", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.post("/plan/pdf")
    def export(card: PlanCard, who: Visitor):
        user = who[0]
        if user:
            charge(user.db, "pdf", user.account, [(user.account, 60, 5), (None, 60, 30)])
        if (len(card.days) > 30 or any(len(day.stops) > STOPS for day in card.days) or len(card.trip.days) > 30
                or len(card.trip.expenses) > 40 or len(card.model_dump_json()) > PDF_CHARS):
            raise HTTPException(422, "Plan is too large for export.")
        return Response(render_card(card), media_type="application/pdf", headers={
            "Content-Disposition": 'attachment; filename="Voyager-plan.pdf"', "Cache-Control": "no-store"})

    @app.get("/plan/saved")
    def saved_list(who: Visitor):
        return plans().list(who[1])

    @app.get("/plan/saved/{run}", response_model=PlanResponse)
    def saved_plan(run: UUID, who: Visitor):
        saved = plans().find(who[1], str(run))
        if not saved:
            raise HTTPException(404, "Plan unavailable.")
        return discuss(PlanResponse.model_validate_json(saved[1]), *who)
