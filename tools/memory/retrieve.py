"""Read only the authenticated trip. Archive cards never replace the active shortlist."""
from typing import Literal

from pydantic import BaseModel, Field

from schemas.planner import Cabin, SectionResult
from tools.results import Query, Report, query_results
from core import tracing


class Recall(BaseModel):
    section: Literal["flight", "hotel", "activity", "plan", "trip"] = "flight"
    view: Literal["shown", "saved", "unseen", "current"] = "shown"
    cabin: Cabin | None = None
    nonstop: bool | None = None
    max_price: int | None = Field(None, gt=0)
    name: str | None = Field(None, max_length=100)
    order: Literal["original", "price", "departure"] = "original"
    limit: int | None = Field(None, ge=1)
    offset: int = Field(0, ge=0, le=10000)


def compatible(a, b, section):
    if not b:
        return False
    keys = ["destination", "adults", "child_ages", "currency"]
    if section in ("flight", "plan"):
        keys += ["origin", "departure_date", "trip_type"]
        if a.trip_type == "round_trip" and a.return_on() != b.return_on():
            return False
    if section in ("hotel", "plan"):
        keys += ["rooms", "check_in_date", "check_out_date", "nights", "days", "departure_date", "return_date"]
    def normalize(value):
        return value.strip().casefold() if isinstance(value, str) else value
    return all(normalize(getattr(a, k)) == normalize(getattr(b, k)) for k in keys)


def retrieve(args, context):
    session = context.travel
    name = args.section
    if name == "trip":
        return Report(data={"trip": tracing.model_trip(session.trip.model_dump(mode="json", exclude_none=True)),
                            "services": session.services, "selected_flight": session.flight.id if session.flight else None,
                            "selected_hotel": session.hotel})
    records = [] if args.view == "current" or session.reset else context.history.page(limit=25)
    if name == "plan":
        comparison = session.comparison or next((r.evidence.comparison for r in records
            if r.evidence.comparison and compatible(session.trip, r.evidence.trip, name)), None)
        if not comparison:
            return Report(status="empty", message="No saved comparison for these dates.")
        return Report(count=len(comparison.plans), message="Saved comparison. " + comparison.message,
                      data={"plans": [dict(label=p.label, flight=p.flight.title[:70], hotel=p.hotel.title[:70],
                                           low=p.low_minor/100, high=p.high_minor/100, currency=p.currency,
                                           unknowns=p.unknowns) for p in comparison.plans]})
    catalog = session.catalog
    if args.view in ("current", "unseen"):
        keys = [name] if name in session.saved and session.saved[name].dataset_id else []
    else:
        # Backfill compatible pre-catalog quotes locally from this trip's journal.
        for record in records:
            evidence = record.evidence
            if not compatible(session.trip, evidence.trip, name):
                continue
            for group in evidence.shown:
                if group.section != name or group.historical or group.dataset_id in catalog.sources:
                    continue
                if any(d.result.section == name and d.result.fetched_at == group.fetched_at
                       and d.trip == evidence.trip for d in catalog.sources.values()):
                    continue
                shown = [o.id for o in group.options]
                if name == "flight":
                    group.options.extend(evidence.remaining_flights)
                if group.options:
                    catalog.add(evidence.trip, group, {}, shown)
        keys = [k for k,d in reversed(list(catalog.sources.items())) if d.result.section == name
                and compatible(session.trip, d.trip, name)]
    if not keys:
        catalog.last_query = None
        return Report(status="empty", message="No matching saved evidence.")
    # Collapse identical snapshots, keeping revised prices and cabins distinct.
    refs, seen = [], set()
    for key in keys:
        for ref in catalog.resolve(key, session.saved) or []:
            item = catalog.item(ref)
            shown = item.id in catalog.sources[ref[0]].shown
            if args.view == "shown" and not shown or args.view == "unseen" and shown:
                continue
            identity = (item.id, getattr(item, "cabin", None), item.currency, item.price)
            if identity not in seen:
                seen.add(identity)
                refs.append(ref)
    if not refs:
        catalog.last_query = None
        return Report(status="empty", message="No matching saved evidence.")
    key = catalog.view(refs)
    return query_results(Query(dataset_id=key, sort_by=args.order, limit=args.limit, offset=args.offset,
                               cabin=args.cabin, name=args.name, max_price=args.max_price,
                               nonstop=args.nonstop), context)
