"""Turn references into an explicit, expiring editor preview. Only the signed-in editor can apply it."""

from datetime import date, timedelta
from agents.budget import minor
import json
import re
import time
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from assistant.catalog import amount, label, rows
from assistant.contracts import explain
from memory.storage import transaction
from providers.place_media import https
from travel.models import RouteOption
from trips.api import Mine
from trips.models import Clock, Day, ITEMS, Kept, Reference
from trips.rules import arrange, by_time
from trips.store import STALE, _items, _put, _trip

router = APIRouter()
WINDOW = 900
UNSHARED = (
    "To save a place or stay, use Add to trip on its card and choose a day or Ideas. "
    "To let the chat change a day, open it in My trips and choose Ask about this day."
)
REFERENCE = re.compile(r"[rs]\d{1,4}(\.\d{1,4})?")  # safe to repeat back


class Refused(ValueError):
    """Why one change cannot be previewed, in a sentence for the model and the traveler."""


def checked(title, data):
    try:
        return Kept.model_validate(data)
    except ValidationError as exc:
        raise Refused(f"{title}: {explain(exc, Kept)}") from None


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op: Literal["add", "add_to_ideas", "move", "replace", "move_to_ideas", "reorder"]
    item: str | None = None
    option: str | None = None
    day: Day | None = None
    before: str | None = None
    start: Clock | None = None
    end: Clock | None = None


def to_item(o, day, start=None, end=None):
    if isinstance(o, RouteOption):
        if o.start.date() != day:
            raise Refused(f"This {label(o)} leaves on {o.start.date()}, so add it on that day.")
        parts = [
            f"{leg.mode} {leg.start_name} – {leg.end_name} {leg.start:%H:%M}–{leg.end:%H:%M}"
            for leg in o.legs
        ]
        return Kept(
            title=label(o),
            kind="travel",
            day=day,
            end_day=o.end.date(),
            start=f"{o.start:%H:%M}",
            end=f"{o.end:%H:%M}",
            note="\n".join(parts)[:2000],
            reference=Reference(quote=amount(o) or ""),
        )
    if o.kind == "flight":
        if o.departure.date() != day:
            raise Refused(f"{o.title} departs on {o.departure.date()}, so add it on that day.")
        start, end = f"{o.departure:%H:%M}", f"{o.arrival:%H:%M}"
    media = getattr(o, "media", None)
    photo = media.photos[0].thumbnail if media and media.photos else None
    ref = Reference(
        option_id=o.id[:180],
        coordinates=getattr(o, "coordinates", None),
        source=o.source_url if o.source_url and https(o.source_url) else None,
        thumbnail=photo if photo and https(photo, photo=True) else None,
        photo=getattr(o, "photo", None),
        quote=amount(o) or "",
        currency=o.currency,
        price_minor=minor(o.price) if o.price is not None else None,
        quoted_at=str(o.quoted_at) if getattr(o, "quoted_at", None) else None,
    )
    return checked(
        o.title,
        dict(
            title=o.title,
            kind={"hotel": "stay", "flight": "travel", "activity": "place"}[o.kind],
            day=day,
            start=start,
            end=end,
            end_day=o.arrival.date() if o.kind == "flight" else None,
            reference=ref,
        ),
    )


def _plan(turn, shared):
    edits = list(turn.edits)
    if not edits:
        if "flight" in turn.summary:
            ref = turn.summary["flight"]
            flight = turn.catalog.option(ref)
            edits.extend(
                [
                    dict(op="add", option=ref, day=flight.departure.date()),
                    dict(op="add", option=turn.summary["stay"], day=flight.arrival.date()),
                ]
            )
        for ref in turn.shown:
            result = turn.catalog.read(ref, True)
            change = result.facts.get("preview")
            if change:
                for move in change["changes"]:
                    if move["op"] == "add":
                        n = next(i for i, o in enumerate(rows(result), 1) if o.id == move["result_ref"])
                        edits.append(
                            dict(
                                op="add",
                                option=f"{ref}.{n}",
                                day=change["day"],
                                start=move["start"],
                                end=move["end"],
                            )
                        )
                    else:
                        edits.append(dict(op="move_to_ideas", item=move["item_ref"]))
            elif turn.draft:
                for section in result.sections:
                    ids = {o.id: f"{ref}.{i}" for i, o in enumerate(rows(result), 1) if hasattr(o, "id")}
                    for d in section.days:
                        target = d.on_date or date.fromisoformat(shared["data"]["day"]) + timedelta(
                            days=d.day - 1
                        )
                        edits.extend(
                            dict(op="add", day=target, option=ids[v.activity_id], start=v.start, end=v.end)
                            for v in d.visits
                        )
    return TypeAdapter(list[Edit]).validate_python(edits)


def preview(turn, shared, allowed):
    saved = shared.get("saved")
    if not saved:
        return None, "No trip day is shared with the chat. " + UNSHARED if turn.edits else ""
    try:
        edits = _plan(turn, shared)
        if not edits:
            return None, ""
        items = {
            i["id"]: Kept.model_validate({k: v for k, v in i.items() if k != "id"}) for i in saved["items"]
        }
        commands = []

        def stop(ref):
            if ref in shared["keys"]:
                return shared["keys"][ref]
            if REFERENCE.fullmatch(ref or ""):
                raise Refused(f"{ref} is not a stop on the shared day.")
            raise Refused("Name a stop on the shared day, such as s1.")

        for edit in edits:
            day = edit.day or date.fromisoformat(shared["data"]["day"])
            before = stop(edit.before) if edit.before else None
            if edit.op not in ("add", "add_to_ideas"):
                key = stop(edit.item)
                if items[key].status == "booked" or items[key].end_day:
                    raise Refused(locked(items[key]))
                target = None if edit.op in ("move_to_ideas", "replace") else day
                commands.append(
                    dict(
                        key=key,
                        item=edit.item,
                        title=items[key].title,
                        day=target,
                        before=None if edit.op == "replace" else before,  # it belongs to the new item
                        start=edit.start if target else None,
                        end=edit.end if target else None,
                    )
                )
            if edit.op in ("add", "replace", "add_to_ideas"):
                ref = edit.option or ""
                try:
                    if ref.partition(".")[0] not in allowed:
                        raise KeyError(ref)
                    option = turn.catalog.option(ref)
                except KeyError:
                    if REFERENCE.fullmatch(ref):
                        raise Refused(f"{ref} is not one of the results shown.") from None
                    if "|" in ref:
                        raise Refused(
                            "That place could not be matched to one map location, so the chat cannot add it. "
                            "The traveler can add it by hand with Add a plan."
                        ) from None
                    raise Refused("Name what to add by its result reference, such as r1.2.") from None
                if edit.op == "add_to_ideas":
                    if option.kind not in ("activity", "hotel") or edit.start or edit.end:
                        raise Refused(f"{label(option)}: only places and stays, without times, can go to Ideas.")
                    day = None
                add = to_item(option, day, edit.start, edit.end)
                if option.kind == "hotel" and day:
                    basis = turn.catalog.read(edit.option.partition(".")[0]).facts.get("basis", {})
                    if basis.get("check_in") and basis["check_in"] != day.isoformat():
                        raise Refused(f"{option.title} was quoted for check-in on {basis['check_in']}.")
                    if basis.get("check_out"):
                        add.end_day = date.fromisoformat(basis["check_out"])
                commands.append(
                    dict(
                        key=str(uuid4()),
                        title=add.title,
                        day=day,
                        option=edit.option,
                        add=add.model_dump(mode="json"),
                        before=before,
                    )
                )
                if option.kind == "flight" and option.return_departure and option.return_arrival:
                    back = Kept(
                        title="Return · " + option.title,
                        kind="travel",
                        day=option.return_departure.date(),
                        end_day=option.return_arrival.date(),
                        start=f"{option.return_departure:%H:%M}",
                        end=f"{option.return_arrival:%H:%M}",
                        note="Included in the return fare.",
                    )
                    commands.append(
                        dict(
                            key=str(uuid4()), title=back.title, day=back.day, add=back.model_dump(mode="json")
                        )
                    )
        saved_trip = saved["trip"]
        trial = apply_commands(
            items,
            commands,
            date.fromisoformat(saved_trip["start"]),
            date.fromisoformat(saved_trip["end"]),
            seen={*shared.get("keys", {}).values(), *(c["key"] for c in commands)},
        )
        for cmd in commands:
            new = trial[cmd["key"]]
            cmd.update(start=new.start, end=new.end, day=new.day.isoformat() if new.day else None)
        return (
            dict(
                trip_id=saved["id"],
                trip_title=saved_trip.get("title"),
                revision=saved["revision"],
                changes=commands,
                expires=int(time.time()) + WINDOW,
            ),
            "Nothing has been saved yet. Review the changes and press Apply.",
        )
    except Refused as exc:
        return None, str(exc)
    except ValidationError as exc:
        return None, explain(exc, Edit, "edits")
    except (KeyError, ValueError, StopIteration, TypeError, HTTPException):
        return None, "I couldn’t verify this change. Check the selected items, dates, duplicates and timing."


def locked(item):
    return f"{item.title} is booked or runs over several days, so change it by hand in My Trips."


def apply_commands(items, commands, first, last, seen=None):
    """`seen` are the items the model was shown. Others are never named in a refusal."""

    def name(key):
        return items[key].title if seen is None or key in seen else "a stop that was not shared"

    changed = set()
    for c in commands:
        key = c["key"]
        day = date.fromisoformat(c["day"]) if isinstance(c["day"], str) else c["day"]
        if day and not first <= day <= last:
            raise Refused(f"{c['title']} cannot go on {day}: the trip runs from {first} to {last}.")
        if "add" in c:
            add = Kept.model_validate(c["add"])
            if len(items) >= ITEMS or key in items:
                raise Refused(f"{add.title} cannot be added: the trip has no room for it.")
            if add.end_day and add.end_day > last:
                raise Refused(f"{add.title} would end after the trip's last day, {last}.")
            if any(
                v.kind == add.kind and v.day == day and v.title.casefold() == add.title.casefold()
                for v in items.values()
            ):
                raise Refused(f"{add.title} is already {f'on {day}' if day else 'in Ideas'}.")
            items[key] = add
        else:
            old = items[key]
            if old.status == "booked" or old.end_day:
                raise Refused(locked(old))
            if c.get("start") or c.get("end"):
                times = {"start": c.get("start"), "end": c.get("end")}
                items[key] = checked(old.title, {**old.model_dump(), **times})
        before = c.get("before")
        if before == key:
            raise Refused(f"{name(key)} cannot go before itself.")
        if before and items[before].day != day:
            where = "in Ideas" if not items[before].day else "on another day"
            raise Refused(f"{name(before)} is {where}, so this cannot go before it.")
        arrange(items, key, day, before or by_time(items, key, day))
        changed.add(key)
    for key in changed:
        item = items[key]
        if not item.day or not item.start or not item.end or item.kind == "stay":
            continue
        for other, v in items.items():
            if other == key or not v.day or v.kind in ("stay", "note"):
                continue
            if (item.end_day or item.day) < v.day or (v.end_day or v.day) < item.day:
                continue
            if not v.start or not v.end:
                if v.status == "booked":
                    raise Refused(f"{name(other)} is booked without times, so {item.title} cannot be timed.")
                continue
            if (item.day, item.start) < (v.end_day or v.day, v.end) and (v.day, v.start) < (
                item.end_day or item.day,
                item.end,
            ):
                when = f" {v.start}–{v.end}" if seen is None or other in seen else ""
                raise Refused(f"{item.title} {item.start}–{item.end} clashes with {name(other)}{when}.")
    return items


class Approval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    thread_id: UUID
    turn_id: UUID
    revision: int = Field(ge=1)


@router.post("/api/trips/{trip}/assistant/{action}")
def commit(trip: UUID, action: Literal["apply", "undo"], body: Approval, request: Request, trips: Mine):
    from core.accounts import signed_in

    if not request.app.state.assistant_for(signed_in(request)[0]):
        raise HTTPException(404, "Assistant disabled.")
    key, turn = str(trip), str(body.turn_id)
    now = int(time.time())
    with transaction(trips.db) as q:
        details, revision, _ = _trip(q, trips.account, key)
        row = q.execute(
            "SELECT result FROM voyager_turns WHERE account=? AND trip=? AND turn=?",
            (trips.account, str(body.thread_id), turn),
        ).fetchone()
        proposal = (json.loads(row[0]).get("assistant") or {}).get("proposal") if row else None
        if not proposal or proposal["trip_id"] != key:
            raise HTTPException(404, "Preview unavailable.")
        q.execute("DELETE FROM voyager_edit_receipts WHERE expires<=?", (now,))
        receipt = q.execute(
            "SELECT revision,undo,undone FROM voyager_edit_receipts WHERE trip=? AND turn=?", (key, turn)
        ).fetchone()
        if receipt and (action == "apply" or receipt[2]):
            return {"revision": revision, "undone": bool(receipt[2])}
        if revision != body.revision:
            raise HTTPException(409, STALE)
        if action == "undo":
            if not receipt or receipt[0] != revision:
                raise HTTPException(409, "Undo unavailable. Check the current trip.")
            trips._next(q, key, revision)
            for item, value in json.loads(receipt[1]).items():
                if value is None:
                    q.execute("DELETE FROM voyager_trip_items WHERE trip=? AND id=?", (key, item))
                else:
                    _put(q, key, item, Kept.model_validate(value))
            q.execute(
                "UPDATE voyager_edit_receipts SET undone=1,undo='{}' WHERE trip=? AND turn=?", (key, turn)
            )
        else:
            if proposal["revision"] != revision or now >= proposal["expires"]:
                raise HTTPException(409, "Preview expired or changed. Ask for a new preview.")
            trips._next(q, key, revision)
            items = _items(q, key)
            old = {k: v.model_dump(mode="json") for k, v in items.items()}
            try:
                apply_commands(items, proposal["changes"], details.start, details.end)
            except (KeyError, ValueError) as exc:
                raise HTTPException(409, "This change no longer fits.") from exc
            undo = {}
            for k, v in items.items():
                if old.get(k) != v.model_dump(mode="json"):
                    _put(q, key, k, v)
                    undo[k] = old.get(k)
            q.execute(
                "INSERT INTO voyager_edit_receipts(trip,turn,revision,expires,undo) VALUES (?,?,?,?,?)",
                (key, turn, revision + 1, now + WINDOW, json.dumps(undo)),
            )
    return {"revision": revision + 1, "undone": action == "undo"}
