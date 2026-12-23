"""Read-only travel searches against independent copies of a traveler's saved facts."""
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import timedelta
from uuid import uuid4

from pydantic import ConfigDict, Field

from agents.router import RESULT_KEYS, SEARCH_BUDGET, merge_trip, prepare, worker_node
from agents.routes import AIRPORTS, city_key, normalize_route
from core import tracing
from core.registry import MAX_BATCH, result_budget
from providers.provider import refresh_fares
from schemas.planner import TripChanges, TurnUpdate, SectionResult
from tools.results import Report, question


class Alternative(TripChanges):
    model_config = ConfigDict(extra="forbid")
    depart_in_days: int | None = Field(None, ge=0, le=3650, description="Departure offset from today instead of departure_date.")
    check_in_in_days: int | None = Field(None, ge=0, le=3650, description="Check-in offset from today instead of check_in_date.")


def normalized_changes(changes, previous):
    """Use the same endpoint resolution for saved edits and hypothetical routes."""
    for key in ("origin", "destination"):
        value = changes.get(key)
        if value and value.upper() in AIRPORTS and not city_key(value):
            changes[key] = value.upper()
    for field, place in zip(("origin", "destination"), normalize_route(
            changes.get("origin", previous.origin), changes.get("destination", previous.destination))):
        if field in changes and place:
            changes[field] = place
    return changes


def candidate(session, alternative, services):
    values = alternative.model_dump(exclude_none=True)
    for offset, target in (("depart_in_days", "departure_date"), ("check_in_in_days", "check_in_date")):
        if offset in values:
            if target in values:
                raise ValueError(f"Supply only one reference for {target}.")
            values[target] = (session.today + timedelta(days=values.pop(offset))).isoformat()
    changes = TripChanges(**normalized_changes(values, session.trip))
    turn = TurnUpdate(action="search", sections=services, changes=changes)
    trip, _, errors = merge_trip(session.trip, turn)
    work, missing = prepare(trip, services, session.today, "flight" in services, None)
    if errors or missing:
        raise ValueError((errors or missing)[0])
    work.update(manual=False, dataset=True, flight_only=services == ["flight"])
    return trip, work


def lookup(session, name, work, allowance, refresh):
    # Workers own their counters. Only the calling thread writes the catalog.
    counters = {name: allowance}
    token = refresh_fares.set(refresh)
    try:
        result = worker_node({"work": dict(work, route_allowance=allowance)}, worker=session.workers[name],
                             section=name, allowances=counters, node="alternative-" + uuid4().hex)
        group = SectionResult.model_validate(result[RESULT_KEYS[name]])
    except Exception:
        group = SectionResult(section=name, status="error", message="This alternative could not be checked.")
    finally:
        refresh_fares.reset(token)
    return group, allowance - counters[name]


def explore(args, session):
    """Validate all candidates before lookup, share limits and preserve the traveler's order."""
    if session.errors:
        return question(session.errors[0])
    if session.declared and not set(args.services) <= set(session.services):
        return question("These alternatives are outside the requested services.")
    choices, jobs = {}, {}
    for index, alt in enumerate(args.alternatives, 1):
        try:
            trip, work = candidate(session, alt, args.services)
        except ValueError as exc:
            return question(f"Alternative {index}: {exc}")
        if args.focus:
            work["activity_focus"] = args.focus
        for name in args.services:
            criteria = session.criteria(name, work)
            if name == "activity" and args.focus:
                criteria["focus"] = args.focus
            key = name, json.dumps(criteria, sort_keys=True), args.refresh
            if key in choices:
                continue
            choices[key] = trip, criteria
            if key in session.alternative_cache:
                continue
            if not args.refresh:
                previous = next((d for d in reversed(session.catalog.sources.values())
                                 if d.result.section == name and d.criteria == criteria), None)
                if previous:
                    session.alternative_cache[key] = previous.result
                    tracing.event(None, name.title(), "reused", kind="cache", options=len(previous.result.options))
                    continue
            jobs[key] = work

    counts = Counter(k[0] for k in jobs)
    shares = {}
    for name, count in counts.items():
        available = session.allowances.get(name, SEARCH_BUDGET[name])
        shares[name] = available // count
        if shares[name] < 1 or (name == "flight" and shares[name] < 2 and
                               any(w["return_on"] for k, w in jobs.items() if k[0] == name)):
            return question(f"These {name} options exceed the remaining lookup budget. Compare fewer at a time.")

    if jobs:
        with ThreadPoolExecutor(max_workers=MAX_BATCH) as pool:
            pending = {key: pool.submit(copy_context().run, lookup, session, key[0], work,
                                        shares[key[0]], args.refresh) for key, work in jobs.items()}
            for key, future in pending.items():
                name = key[0]
                group, spent = future.result()
                session.allowances[name] = session.allowances.get(name, SEARCH_BUDGET[name]) - spent
                if group.options:
                    session.catalog.add(choices[key][0], group, choices[key][1])
                session.alternative_cache[key] = group
        session.revision += 1

    rows = []
    for key, (trip, _) in choices.items():
        group = session.alternative_cache[key]
        name = key[0]
        label = {"flight": trip.departure_date, "hotel": trip.check_in_date or trip.departure_date,
                 "activity": trip.check_in_date or trip.departure_date}[name]
        summary = dict(service=name, date=str(label) if label else None, destination=trip.destination,
                       status=group.status, count=len(group.options), dataset_id=group.dataset_id)
        if group.options:
            head = min((o for o in group.options if o.price is not None), key=lambda o: o.price,
                       default=group.options[0])
            summary.update(currency=head.currency, minimum=head.price, name=head.title[:55])
            if name == "flight":
                summary.update(origin=trip.origin, cabin=head.cabin, numbers=head.numbers, stops=head.stops,
                               departure=head.departure.isoformat(timespec="minutes"))
            if name == "hotel":
                summary["checkout"] = str(trip.hotel_dates(None, "flight" in args.services)[1])
        else:
            summary["message"] = group.message[:120]
        rows.append(summary)
        if any(previous is group or (group.dataset_id and previous.dataset_id == group.dataset_id)
               for previous in session.explored):
            continue
        session.explored.append(group)
        if group.options:
            shown = session.catalog.sources[group.dataset_id].shown
            shown.extend(o.id for o in group.options[:args.per_alternative] if o.id not in shown)
        heading = " · ".join(str(s) for s in (trip.destination, label, trip.cabin if name == "flight" else None) if s)
        session.archive.append(group.model_copy(update=dict(
            options=group.options[:args.per_alternative], historical=True, total_matches=len(group.options),
            message=f"Alternative · {heading}. {group.message}")))
    departures = list(dict.fromkeys(row["date"] for row in rows if row["service"] == "flight" and row["date"]))
    if departures:
        session.comparison_dates = departures
    ok = sum(bool(row["count"]) for row in rows)
    status = "ok" if ok == len(rows) else "partial" if ok else "empty"
    if not ok and any(row["status"] == "error" for row in rows):
        status = "error"
    if not ok and any(row["status"] == "needs_input" for row in rows):
        status = "needs_input"
    report = Report(status=status, count=ok, message="Cards already displayed for each available alternative. Saved choices unchanged.",
                    data={"alternatives": rows})
    if len(report.model_dump_json()) > min(result_budget(), 2400):
        report.data["alternatives"] = [{k: v for k, v in row.items()
                                       if k in ("service", "date", "status", "dataset_id", "minimum", "currency")}
                                      for row in rows]
    return report
