"""Only an explicit, account-scoped attachment is available during a turn."""

from contextlib import contextmanager
from contextvars import ContextVar
from fastapi import HTTPException

from trips.store import Trips, STALE

active = ContextVar("assistant_attachment", default=None)


def day_view(saved, selection):
    trip = saved["trip"]
    if saved["revision"] != selection.revision:
        raise HTTPException(409, STALE)
    day = selection.day.isoformat()
    if not trip["start"] <= day <= trip["end"]:
        raise HTTPException(422, "Choose a day in the trip.")
    visible, keys = [], {}
    for item in sorted(saved["items"], key=lambda x: (x["position"], x["id"])):
        if item["kind"] == "note" or item["day"] != day:
            continue
        ref = "s" + str(len(visible) + 1)
        keys[ref] = item["id"]
        info = {k: item[k] for k in ("kind", "title", "start", "end", "status", "day", "end_day")}
        coordinates = (item.get("reference") or {}).get("coordinates")
        if coordinates:
            info["coordinates"] = coordinates
        visible.append(dict(info, id=ref))
    selected = next((k for k, v in keys.items() if v == str(selection.item_id)), None)
    if selection.item_id and selected is None:
        raise HTTPException(404, "This stop is not on the shared day.")
    if len(visible) > 30:
        raise HTTPException(422, "This day has too many stops to discuss at once.")
    data = dict(
        day=day,
        selected=selected,
        items=visible,
        destinations=[p["name"] for p in trip["destinations"]],
        **{k: trip[k] for k in ("start", "end", "adults", "child_ages")}
    )
    return data, keys


@contextmanager
def sharing(user, payload):
    context = {}
    if payload.attachment:
        request = payload.attachment
        saved = Trips(user.db, user.account).load(str(request.trip_id))
        data, keys = day_view(saved, request)
        context.update(data=data, keys=keys, saved=saved)
    if payload.discussion:
        from assistant.handoff import unpack

        context["discussion"] = unpack(user.account, payload.discussion)
    token = active.set(context)
    try:
        yield
    finally:
        active.reset(token)
