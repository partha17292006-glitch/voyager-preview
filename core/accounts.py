"""Accounts with open sign-up. The browser never chooses its owner or a server session ID."""
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from threading import BoundedSemaphore
from uuid import UUID, uuid4

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints
from typing import Annotated

from core import google
from core.capacity import Customer, DAY, charge, serialize
from memory.storage import transaction

router = APIRouter(prefix="/account")
hasher = PasswordHasher(time_cost=3, memory_cost=24576, parallelism=1)
password_slots = BoundedSemaphore(2)
dummy = hasher.hash(secrets.token_urlsafe(32))


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def cookie(request):
    return "__Host-voyager" if request.app.state.secure else "voyager_local"


def resolve(request):
    raw = request.cookies.get(cookie(request))
    if not raw or len(raw) != 43 or not request.app.state.ready:
        return None
    sid = digest(raw)
    db = request.app.state.db
    with transaction(db, write=False) as q:
        row = q.execute("""SELECT u.id,u.name,u.owner FROM voyager_sessions s
            JOIN voyager_users u ON u.id=s.account
            WHERE s.digest=? AND s.expires>? AND u.enabled=1""", (sid, int(time.time()))).fetchone()
    if row:
        return Customer(db, row[0], sid, limited=not row[2]), row[1], bool(row[2])


def signed_in(request: Request):
    identity = resolve(request)
    if not identity:
        raise HTTPException(401, "Please sign in again.")
    if request.headers.get("X-Voyager-Account") != identity[0].account:
        raise HTTPException(403, "Account changed. Reload this page.")
    return identity


def owner(identity=Depends(signed_in)):
    if not identity[2]:
        raise HTTPException(403, "Owner access required.")
    return identity[0]


def planner_user(request: Request):
    if not request.app.state.accounts:
        return None
    return signed_in(request)[0]


USERNAME = re.compile(r"[a-zA-Z0-9_.-]{3,40}")
NAME_HELP = "Choose a username of 3 to 40 letters, numbers, dots, dashes or underscores."


def has_owner(q):
    return bool(q.execute("SELECT 1 FROM voyager_users WHERE owner=1").fetchone())


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=3, max_length=254)  # when logging in, also an email address
    email: str = Field(default="", max_length=254)
    password: SecretStr = Field(min_length=1, max_length=256)
    code: SecretStr = Field(default=SecretStr(""), max_length=256)


def login_attempt(request, name):
    ip = request.client.host if request.client else "unknown"
    db = request.app.state.db
    # The username and service limits still apply behind a shared reverse proxy.
    charge(db, "authentication", digest(ip), [(digest(ip), 300, 30), (None, 300, 100)])
    charge(db, "login", digest(name), [(digest(name), 300, 10)])


def create_user(q, name, password_hash, recovery, owner=False, email=None, google=None):
    uid = str(uuid4())
    if not q.execute("""INSERT INTO voyager_users(id,name,password_hash,recovery_hash,owner,created,email,google)
          VALUES (?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING""",
          (uid, name, password_hash, digest(recovery), int(owner), int(time.time()), email, google)).rowcount:
        raise HTTPException(409, "That username or email is already taken. Log in, or choose another one.")
    return uid


def start_session(q, uid):
    """The new cookie value. Only its digest is stored."""
    now, token = int(time.time()), secrets.token_urlsafe(32)
    q.execute("DELETE FROM voyager_sessions WHERE expires<=?", (now,))
    q.execute("INSERT INTO voyager_sessions VALUES (?,?,?)", (digest(token), uid, now+7*DAY))
    return token


def give_cookie(request, response, name, value, seconds):
    response.set_cookie(name, value, max_age=seconds, httponly=True, secure=request.app.state.secure,
                        samesite="lax", path="/")


@router.post("/access/{action}")
def access(action: str, body: Credentials, request: Request, response: Response):
    if action not in {"signup", "login", "recover"}:
        raise HTTPException(404)
    db = request.app.state.db
    name, email = body.username.strip().lower(), body.email.strip().lower()
    password, code = body.password.get_secret_value(), body.code.get_secret_value()
    login_attempt(request, name)
    invalid = HTTPException(401, "Check your username, email, password or recovery code.")
    if action != "login" and len(password) < 12:
        raise HTTPException(422, "Choose a password with at least 12 characters.")
    if action == "signup":
        if not USERNAME.fullmatch(name):
            raise HTTPException(422, NAME_HELP)
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            raise HTTPException(422, "Enter your email address, such as name@example.com.")
    if not password_slots.acquire(timeout=2):
        raise HTTPException(429, "Please try again shortly.")
    try:
        with transaction(db, write=False) as q:
            # A username has no @, so one box can take either.
            user = q.execute("SELECT id,password_hash FROM voyager_users WHERE (name=? OR email=?) AND enabled=1",
                             (name, name)).fetchone()
        if action == "login":
            try:
                hasher.verify(user[1] if user else dummy, password)
            except VerifyMismatchError:
                raise invalid
            if not user:
                raise invalid
        else:
            new_hash = hasher.hash(password)
    finally:
        password_slots.release()
    recovery = secrets.token_urlsafe(24) if action != "login" else None
    with transaction(db) as q:
        serialize(q, 79365145)
        if action == "signup":
            configured = os.getenv("VOYAGER_OWNER_CODE", "")
            first = not has_owner(q)
            if first and not code:
                raise HTTPException(403, "This site is new. Enter the owner code to create the first account.")
            if first and (len(configured) < 32 or not hmac.compare_digest(digest(code), digest(configured))):
                raise invalid
            uid = create_user(q, name, new_hash, recovery, owner=first, email=email)
        else:
            if not user:
                raise invalid
            uid = user[0]
            if action == "recover":
                if not q.execute("""UPDATE voyager_users SET password_hash=?,recovery_hash=?
                          WHERE id=? AND recovery_hash=? AND enabled=1""",
                          (new_hash, digest(recovery), uid, digest(code))).rowcount:
                    raise invalid
                q.execute("DELETE FROM voyager_sessions WHERE account=?", (uid,))
            elif not q.execute("SELECT 1 FROM voyager_users WHERE id=? AND password_hash=? AND enabled=1",
                               (uid, user[1])).fetchone():
                raise invalid
        token = start_session(q, uid)
    give_cookie(request, response, cookie(request), token, 7*DAY)
    return {"recovery_code": recovery}


@router.get("/options")
def options():
    return {"google": google.keys() is not None}


@router.get("/google")
def google_start(request: Request):
    if not google.keys():
        raise HTTPException(404)
    address, remember = google.begin(google.callback_url(request))
    response = RedirectResponse(address, 303)
    give_cookie(request, response, cookie(request) + "-google", remember, 600)
    return response


@router.get("/google/callback")
def google_back(request: Request, state: str = "", code: str = ""):
    """Known person: signed in. New person: they choose a username next."""
    flow = cookie(request) + "-google"

    def back(address):
        response = RedirectResponse(address, 303)
        response.delete_cookie(flow, path="/", secure=request.app.state.secure, httponly=True, samesite="lax")
        return response

    if not google.keys():
        raise HTTPException(404)
    login_attempt(request, "google " + (request.client.host if request.client else "unknown"))
    try:
        person = google.finish(google.callback_url(request), request.cookies.get(flow, ""), state, code)
    except google.GoogleError:
        return back("/?google=failed")
    with transaction(request.app.state.db) as q:
        user = q.execute("SELECT id,enabled FROM voyager_users WHERE google=?", (person,)).fetchone()
        if user and not user[1]:
            return back("/?google=off")
        if user:
            response = back("/")
            give_cookie(request, response, cookie(request), start_session(q, user[0]), 7*DAY)
            return response
        now, token = int(time.time()), secrets.token_urlsafe(32)
        q.execute("DELETE FROM voyager_google WHERE expires<=?", (now,))
        q.execute("INSERT INTO voyager_google VALUES (?,?,?)", (digest(token), person, now+900))
    response = back("/?google=new")
    give_cookie(request, response, cookie(request) + "-join", token, 900)
    return response


class NewName(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(max_length=254)


@router.post("/google/join")
def google_join(body: NewName, request: Request, response: Response):
    name = body.username.strip().lower()
    login_attempt(request, name)
    if not USERNAME.fullmatch(name):
        raise HTTPException(422, NAME_HELP)
    ticket = digest(request.cookies.get(cookie(request) + "-join", ""))
    with transaction(request.app.state.db) as q:
        serialize(q, 79365145)
        found = q.execute("SELECT google FROM voyager_google WHERE digest=? AND expires>?",
                          (ticket, int(time.time()))).fetchone()
        if not found:
            raise HTTPException(401, "This took too long. Please choose Continue with Google again.")
        if not has_owner(q):
            raise HTTPException(403, "The owner must create the first account with the owner code.")
        # No password or recovery code can match these, so only Google opens this account.
        uid = create_user(q, name, dummy, secrets.token_urlsafe(32), google=found[0])
        q.execute("DELETE FROM voyager_google WHERE digest=?", (ticket,))
        token = start_session(q, uid)
    response.delete_cookie(cookie(request) + "-join", path="/", secure=request.app.state.secure, httponly=True,
                           samesite="lax")
    give_cookie(request, response, cookie(request), token, 7*DAY)
    return {"recovery_code": None}


@router.post("/logout")
def logout(request: Request, response: Response, identity=Depends(signed_in)):
    user = identity[0]
    with transaction(user.db) as q:
        q.execute("DELETE FROM voyager_sessions WHERE digest=?", (user.session,))
    response.delete_cookie(cookie(request), path="/", secure=request.app.state.secure, httponly=True, samesite="lax")
    return {"ok": True}


@router.get("/members")
def members(user=Depends(owner)):
    with transaction(user.db, write=False) as q:
        rows = q.execute("SELECT id,name,enabled FROM voyager_users WHERE owner=0 ORDER BY name").fetchall()
        totals = q.execute("""SELECT bucket,SUM(amount) FROM voyager_usage
                     WHERE at>? AND bucket IN ('model','tokens','SerpApi','turn') GROUP BY bucket""",
                           (int(time.time())-DAY,)).fetchall()
    return {"members": [dict(id=i, name=n, enabled=bool(e)) for i,n,e in rows], "usage": dict(totals)}


@router.post("/members/{uid}/{action}")
def change_member(uid: UUID, action: str, user=Depends(owner)):
    if action not in ("enable", "disable"):
        raise HTTPException(404)
    with transaction(user.db) as q:
        serialize(q, 79365145)
        if not q.execute("UPDATE voyager_users SET enabled=? WHERE id=? AND owner=0",
                         (int(action=="enable"), str(uid))).rowcount:
            raise HTTPException(404, "Member unavailable.")
        q.execute("DELETE FROM voyager_sessions WHERE account=?", (str(uid),))
    return {"ok": True}


def thread_key(account, trip):
    return digest(f"account:{account}:{trip}")


def remember(user, payload, result):
    label = payload.prompt or ("Trip details" if payload.search else "Update trip")
    with transaction(user.db) as q:
        q.execute("""INSERT INTO voyager_turns(account,trip,turn,label,result,fingerprint) VALUES (?,?,?,?,?,?)
              ON CONFLICT(account,trip,turn) DO NOTHING""",
              (user.account, str(payload.thread_id), str(payload.turn_id), label, result.model_dump_json(),
               digest(payload.model_dump_json())))


@router.get("/workspace")
def workspace(before: int = 9223372036854775807, identity=Depends(signed_in)):
    user, name, admin = identity
    with transaction(user.db, write=False) as q:
        library, revision = q.execute("SELECT library,revision FROM voyager_users WHERE id=?",
                                      (user.account,)).fetchone()
        rows = q.execute("""SELECT t.trip,t.label,a.last_id FROM voyager_turns t JOIN
            (SELECT MIN(seq) AS first_id, MAX(seq) AS last_id FROM voyager_turns
             WHERE account=? GROUP BY trip) a ON t.seq=a.first_id
             WHERE a.last_id<? ORDER BY a.last_id DESC LIMIT 101""",
            (user.account,before)).fetchall()
    return dict(username=name, owner=admin, library=json.loads(library), revision=revision,
                before=rows[99][2] if len(rows)>100 else None,
                trips=[dict(id=trip, title=label[:100]) for trip,label,_ in rows[:100]])


@router.get("/trips/{trip}")
def transcript(trip: UUID, before: int = 9223372036854775807, identity=Depends(signed_in)):
    user = identity[0]
    with transaction(user.db, write=False) as q:
        rows = q.execute("""SELECT seq,label,result FROM voyager_turns WHERE account=? AND trip=? AND seq<?
                            ORDER BY seq DESC LIMIT 21""", (user.account, str(trip), before)).fetchall()
    if not rows:
        raise HTTPException(404, "Trip unavailable.")
    return dict(before=rows[19][0] if len(rows)>20 else None,
                turns=[dict(label=label, data=json.loads(result)) for _,label,result in reversed(rows[:20])])


@router.delete("/trips/{trip}")
def delete_trip(trip: UUID, identity=Depends(signed_in)):
    user = identity[0]
    key = thread_key(user.account, trip)
    with user.slot(), transaction(user.db) as q:
        q.execute("DELETE FROM voyager_turns WHERE account=? AND trip=?", (user.account, str(trip)))
        q.execute("DELETE FROM voyager_evidence WHERE thread_key=?", (key,))
        for table in (["checkpoint_writes", "checkpoint_blobs", "checkpoints"] if q.postgres else ["writes","checkpoints"]):
            q.execute(f"DELETE FROM {table} WHERE thread_id=?", (key,))
    return {"ok": True}


class Library(BaseModel):
    revision: int = Field(ge=0)
    versions: list[dict] = Field(max_length=50)
    preferences: dict | None = None
    destinations: list[Annotated[str, StringConstraints(pattern=r"^[a-z0-9-]{1,48}$")]] = Field(
        default_factory=list, max_length=100)


@router.put("/library")
def update_library(body: Library, identity=Depends(signed_in)):
    user = identity[0]
    value = body.model_dump_json(exclude={"revision"}, exclude_none=True)
    if len(value.encode()) > 512000:
        raise HTTPException(413, "Remove an older plan to make space.")
    with transaction(user.db) as q:
        if not q.execute("UPDATE voyager_users SET library=?,revision=revision+1 WHERE id=? AND revision=?",
                         (value,user.account,body.revision)).rowcount:
            raise HTTPException(409, "Saved plans changed in another tab. Reload to continue.")
    return {"revision":body.revision+1}
