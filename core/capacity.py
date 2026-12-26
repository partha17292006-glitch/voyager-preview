"""Small, database-coordinated budgets. Never persist prompts or keys in usage rows."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import os
import secrets
import time

from fastapi import HTTPException
from memory.storage import transaction

current = ContextVar("voyager_customer", default=None)
DAY = 86400


# Usage limits are off unless a VOYAGER_* variable sets one. Providers still enforce their own quotas.
UNLIMITED = 2**60


def setting(name, default):
    value = int(os.getenv("VOYAGER_" + name, default))
    if value < 1:
        raise ValueError(f"VOYAGER_{name} must be positive")
    return value


def serialize(q, key):
    if q.postgres:
        q.execute("SELECT pg_advisory_xact_lock(?)", (key,))


def busy(message, seconds):
    return HTTPException(429, message, headers={"Retry-After": str(max(1, seconds))})


class ModelBudgetExceeded(HTTPException):
    """The specialist can still return existing evidence to the traveler."""


def charge(db, bucket, actor, limits, amount=1):
    """Sliding windows. None as principal counts all account activity."""
    now = int(time.time())
    with transaction(db) as q:
        serialize(q, 79365143)
        q.execute("DELETE FROM voyager_usage WHERE at<=?", (now-DAY,))
        for principal, window, limit in limits:
            sql = "SELECT COALESCE(SUM(amount),0),MIN(at) FROM voyager_usage WHERE bucket=? AND at>?"
            args = (bucket, now-window)
            if principal is not None:
                sql += " AND actor=?"
                args += (principal,)
            used, first = q.execute(sql, args).fetchone()
            if used + max(1, amount) > limit:
                raise busy("Usage limit reached. Please try again later.", (first or now)+window-now)
        if amount:
            q.execute("INSERT INTO voyager_usage VALUES (?,?,?,?)", (bucket, actor, now, amount))


@dataclass
class Customer:
    db: object
    account: str
    session: str
    limited: bool = False  # everyone but the owner shares the few web searches
    spent: bool = False

    def provider(self, name):
        model = name == "model"
        prefix = "MODEL" if model else "SEARCH"
        if self.spent and name == "SerpApi":
            raise busy("You have used your free searches for today. Please try again tomorrow.", DAY)
        charge(self.db, name, self.account, [
            (None, 60, setting(prefix+"_RPM", UNLIMITED)),
            (None, DAY, setting(prefix+"_DAILY", UNLIMITED)),
            (self.account, DAY, setting("USER_"+prefix+"_DAILY", UNLIMITED)),
        ])

    def tokens(self, used=0):
        charge(self.db, "tokens", self.account, [
            # Counts uncached tokens, as Groq does. One v5 turn re-sends its prompt on every model call.
            (None, 60, setting("MODEL_TPM", UNLIMITED) if not used else UNLIMITED),
            (None, DAY, setting("MODEL_TPD", UNLIMITED) if not used else UNLIMITED),
            (self.account, DAY, setting("USER_MODEL_TPD", UNLIMITED) if not used else UNLIMITED),
        ], amount=used)

    def web_searches(self):
        """Searches in the last day. Checked when a run starts, so a started plan is never cut in half."""
        with transaction(self.db, write=False) as q:
            return q.execute("SELECT COALESCE(SUM(amount),0) FROM voyager_usage WHERE bucket=? AND actor=? AND at>?",
                             ("SerpApi", self.account, int(time.time())-DAY)).fetchone()[0]

    @contextmanager
    def slot(self, emit=None):
        self.spent = self.limited and self.web_searches() >= setting("USER_SERPAPI_DAILY", 5)
        # One outstanding request per account, even across multiple worker processes.
        ticket = secrets.token_hex(16)
        capacity = setting("ACTIVE_TURNS", 1)
        wait = setting("QUEUE_SECONDS", 15)
        deadline = time.monotonic() + wait
        with transaction(self.db) as q:
            serialize(q, 79365144)
            q.execute("DELETE FROM voyager_queue WHERE expires<=?", (int(time.time()),))
            count = q.execute("SELECT COUNT(*) FROM voyager_queue").fetchone()[0]
            if count >= capacity + setting("WAITING_TURNS", 5):
                raise busy("Voyager is busy. Please try again shortly.", 15)
            if not q.execute("""INSERT INTO voyager_queue(ticket,account,expires) VALUES (?,?,?)
                                ON CONFLICT(account) DO NOTHING""",
                             (ticket, self.account, int(time.time()) + wait + 3)).rowcount:
                raise busy("One of your requests is still running.", 5)
        try:
            notified = False
            while True:
                with transaction(self.db) as q:
                    serialize(q, 79365144)
                    now = int(time.time())
                    ahead = q.execute("""SELECT COUNT(*) FROM voyager_queue WHERE expires>? AND
                        (active=1 OR seq < (SELECT seq FROM voyager_queue WHERE ticket=?))""",
                                      (now, ticket)).fetchone()[0]
                    if ahead < capacity:
                        if not q.execute("UPDATE voyager_queue SET active=1,expires=? WHERE ticket=? AND expires>?",
                                         (now+180, ticket, now)).rowcount:
                            raise busy("Queue expired. Please retry.", 5)
                        break
                if time.monotonic() >= deadline:
                    raise busy("Other travelers are still planning. Please retry shortly.", 10)
                if emit and not notified:
                    emit(dict(type="step", node="queue", title="Waiting for a planner", status="running",
                              kind="queue", parent=None, data={"ahead": ahead}))
                    notified = True
                time.sleep(0.35)
            if notified:
                emit(dict(type="step", node="queue", title="Planner available", status="done",
                          kind="queue", parent=None, data={}))
            token = current.set(self)
            try:
                yield
            finally:
                current.reset(token)
        finally:
            with transaction(self.db) as q:
                q.execute("DELETE FROM voyager_queue WHERE ticket=?", (ticket,))


class MeteredModel:
    """Wrap the model at its boundary so supervisor, helpers and specialists share a budget."""
    def __init__(self, model):
        self.model = model
        self.kwargs = getattr(model, "kwargs", {})

    def bind_tools(self, *args, **kwargs):
        return MeteredModel(self.model.bind_tools(*args, **kwargs))

    def bind(self, *args, **kwargs):
        return MeteredModel(self.model.bind(*args, **kwargs))

    def with_structured_output(self, *args, **kwargs):
        return MeteredModel(self.model.with_structured_output(*args, **kwargs))

    def invoke(self, *args, **kwargs):
        customer = current.get()
        if not customer:
            raise RuntimeError("Missing authenticated model context")
        try:
            customer.tokens()
            customer.provider("model")
        except HTTPException as exc:
            raise ModelBudgetExceeded(429,"The model usage limit was reached. Please try again later.",
                                      headers=exc.headers) from exc
        result = self.model.invoke(*args, **kwargs)
        used = uncached_tokens(getattr(result, "usage_metadata", None))
        if used:
            customer.tokens(used)
        return result


def uncached_tokens(usage):
    """Tokens the provider counts against its limits. Cached prompt tokens are excluded, as on Groq."""
    usage = usage or {}
    cached = (usage.get("input_token_details") or {}).get("cache_read") or 0
    return max(0, (usage.get("total_tokens") or 0) - cached)
