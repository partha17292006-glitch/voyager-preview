"""Small, request-scoped, allowlisted observations for Voyager's workflow view."""
import re
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date
from time import perf_counter
from uuid import uuid4

from langgraph.config import get_stream_writer
from schemas.planner import PREFERENCE_FIELDS, preference_text

enabled = ContextVar("workflow_enabled", default=False)
parent = ContextVar("workflow_parent", default=None)
namespace = ContextVar("workflow_namespace", default="")
outer_writer = ContextVar("outer_workflow_writer", default=None)
# Only expose sanitized delegation previews. Never include full chats, system prompts,
# raw options, provider payloads or headers.
FIELDS = frozenset("""
origin destination departure_airport arrival_airport departure_date return_date check_in_date
check_out_date days nights trip_type adults rooms cabin nonstop departure_window pace currency budget
budget_basis budget_mode flight_max_price hotel_max_total lowest_fare food_per_day ticket_per_visit
extra_costs hotel_requirements hotel_preferences activity_preferences flight_preferences transfer_rate
""".split())
SECRET = re.compile(r"(?i)https?://\S+|(?:bearer\s+|(?:api[_ -]?key|token|secret|password)\s*[:=]\s*)\S+|[\w.+-]+@[\w.-]+|[\w-]{28,}")


def clean(value):
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        return SECRET.sub("[redacted]", value)[:120]
    if isinstance(value, list):
        return [clean(v) for v in value[:12]]
    if isinstance(value, dict):
        return {k: clean(v) for k, v in value.items() if v is not None}
    return value


def model_trip(fields):
    """Redact sensitive text while preserving qualifiers beyond the 120-character trace preview."""
    trip = clean(fields)
    for key in PREFERENCE_FIELDS:
        if key in trip:
            trip[key] = SECRET.sub("[redacted]", preference_text(fields[key]))
    return trip


def fields(trip, keys=FIELDS):
    return {k: v for k, v in trip.items() if k in FIELDS and k in keys and v is not None and v != []}


def event(node, title, status, *, kind="step", **data):
    if enabled.get():
        if node and namespace.get() and not node.startswith(namespace.get()):
            node = (parent.get() or namespace.get()) + "-" + node
        writer = outer_writer.get() or get_stream_writer()
        writer({"type": "step", "node": node or uuid4().hex, "title": title, "parent": parent.get(),
                             "kind": kind, "status": status, "data": clean(data), "at": perf_counter()})


@contextmanager
def nested_run():
    """Forward child graph observations to the outer chat stream without checkpointing them."""
    token = outer_writer.set(get_stream_writer() if enabled.get() else None)
    try:
        yield
    finally:
        outer_writer.reset(token)


@contextmanager
def step(node, title, *, kind="step", **inputs):
    output = {}
    if not enabled.get():
        yield output
        return
    node = node or uuid4().hex
    if "alternative-" in (parent.get() or ""):
        node = f"{parent.get()}-{node}"
    if namespace.get() and not node.startswith(namespace.get()):
        node = namespace.get() + node
    event(node, title, "running", kind=kind, **inputs)
    token = parent.set(node)
    try:
        yield output
    except Exception:
        output["status"] = "failed"
        raise
    finally:
        parent.reset(token)
        event(node, title, output.pop("status", "done"), kind=kind, **output)


def provider(name, attempt, params):
    # Pick known non-secret fields explicitly. Params may also contain keys and opaque booking tokens.
    engine = params.get("engine")
    label = {"google_flights": "Return fares" if "departure_token" in params else "Flight fares",
             "google_hotels": "Hotel quotes", "google_maps": "Place search", "google": "Web fallback"}
    safe = {k: params[k] for k in ("departure_id", "arrival_id", "outbound_date", "return_date",
                                    "check_in_date", "check_out_date", "currency") if k in params}
    return step(None, label.get(engine, name), kind="provider", provider=name, attempt=attempt, **safe)
