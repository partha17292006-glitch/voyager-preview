"""Scoped travel datasets, bounded model previews and explicit UI presentation."""
import os
from collections import Counter, defaultdict
from datetime import time
from decimal import Decimal, ROUND_HALF_UP
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator

from core.registry import result_budget
from schemas.planner import Cabin, PREFERENCE_FIELDS, Section, SectionResult, Trip, preference_text


class Report(BaseModel):
    status: Literal["ok", "empty", "needs_input", "error", "partial"] = "ok"
    message: str = ""
    count: int = 0
    data: dict = Field(default_factory=dict)


def question(message):
    return Report(status="needs_input", message=message)


def preview_limit():
    try:
        value = int(os.environ.get("TOOL_RESULT_LIMIT", "12"))
        return value if value >= 0 else 12
    except ValueError:
        return 12


def row(position, item):
    values = [position, item.title[:60], item.price]
    if item.kind == "flight":
        return values + [item.cabin, "/".join(item.numbers)[:60], item.departure.isoformat(timespec="minutes"),
                         item.arrival.isoformat(timespec="minutes"), item.stops, item.duration_minutes,
                         item.return_departure.isoformat(timespec="minutes") if item.return_departure else None,
                         ", ".join(item.details)[:120]]
    if item.kind == "hotel":
        extras = [detail for detail in item.details if detail not in item.amenities]
        return values + [item.rating, item.free_cancellation, ", ".join(item.amenities)[:120], ", ".join(extras)[:120]]
    return values + [item.rating, item.price_text, ", ".join(item.details)[:160]]


def compact_rows(data):
    """Factor constants out of the preview only. Each position still maps to the same option."""
    rows = data["rows"]
    if len(rows) < 3:
        return
    shared, keep = {}, []
    for i, column in enumerate(data["columns"]):
        value = rows[0][i]
        if column not in ("position", "name", "price", "stay_total") and all(r[i] == value for r in rows):
            shared[column] = value
        else:
            keep.append(i)
    data["columns"] = [data["columns"][i] for i in keep]
    data["rows"] = [[row[i] for i in keep] for row in rows]
    if shared:
        data["shared_by_preview_rows"] = shared


def summarize(section, options=None, *, offset=0, limit=None, message=None):
    items = section.options if options is None else options
    columns = ["position", "name", "price"]
    if section.section == "flight":
        columns += ["cabin", "flight_numbers", "departure", "arrival", "stops", "minutes", "return_departure", "details"]
    else:
        columns += (["rating", "free_cancellation", "amenities", "details"] if section.section == "hotel"
                    else ["rating", "entry", "details"])
    data = dict(dataset_id=section.dataset_id, section=section.section, columns=columns,
                currency=items[0].currency if items else None, offset=offset)
    if items:
        data["display"] = "Preview only. Call present_results to show options."
    data["price_summary"] = stats(items)
    if section.section == "hotel":
        data["price_basis"] = "Total for the entire stay. Star classification must be verified separately from review ratings."
        data["columns"][2] = "stay_total"
    if section.section == "flight":
        data["price_basis"] = "Total for all travelers, return included if searched."
        data["cabins"] = dict(Counter(o.cabin or "unknown" for o in items))
        data["nonstop"] = sum(o.stops == 0 and not o.return_stops for o in items)
    if section.fetched_at:
        data["quoted_at"] = section.fetched_at.isoformat()
    size = min(preview_limit() or len(items), limit or len(items), result_budget() // 12)
    data["rows"] = [row(i, o) for i, o in enumerate(items[offset:offset + size], start=offset + 1)]
    compact_rows(data)
    report = Report(status=section.status, message=(message if message is not None else section.message)[:420],
                    count=len(items), data=data)
    # Preserve full UI data when a long title or flight number consumes the result budget.
    while True:
        batch = report.data["rows"]
        end = offset + len(batch)
        report.data.update(returned=len(batch), next_offset=end if end < len(items) else None)
        if len(report.model_dump_json(exclude_none=True)) <= result_budget() or not batch:
            return report
        batch.pop()


def search_report(reports):
    """One bounded model response. Stored datasets and visible card counts are independent."""
    if len(reports) == 1:
        return next(iter(reports.values()))
    outcomes = {r.status for r in reports.values()}
    status = next(iter(outcomes)) if len(outcomes) == 1 else "partial"
    result = Report(status=status, count=sum(r.count for r in reports.values()),
                    data={"services": {name: r.model_dump(exclude_none=True) for name, r in reports.items()}})
    services = result.data["services"]
    limit, budget = preview_limit(), result_budget()
    # Trim the longest preview first so small sets retain their share of the page.
    pages = [item["data"] for item in services.values() if "rows" in item["data"]]
    while pages:
        page = max(pages, key=lambda p: len(p["rows"]))
        if not page["rows"]:
            break
        if (not limit or sum(len(p["rows"]) for p in pages) <= limit) and len(result.model_dump_json()) <= budget:
            return result
        page["rows"].pop()
        page["returned"] = page["next_offset"] = len(page["rows"])
    if len(result.model_dump_json()) > budget:
        # Preserve comparison evidence even when the full column labels do not fit.
        for item in services.values():
            page = item["data"]
            if "request" not in page:
                continue
            request = page["request"]
            item["message"] = item["message"][:80] if not item["count"] else ""
            item["data"] = {k: v for k, v in page.items() if k in
                            ("dataset_id", "section", "currency", "price_summary", "price_basis", "next_offset")}
            item["data"]["request"] = {k: v for k, v in request.items()
                                       if k in ("origin", "destination", "departure_date", "check_in_date", "cabin")}
        if len(result.model_dump_json()) <= budget:
            return result
        # Even the column labels can exceed the smallest configured budget.
        for item in services.values():
            item["message"] = item["message"][:100]
            item["data"] = {k: v for k, v in item["data"].items() if k in ("dataset_id", "returned", "next_offset")}
        result.message = "Use query_results with the returned dataset ID for details."
        if len(result.model_dump_json()) > budget:
            for item in services.values():
                item.pop("message", None)
                item["data"].pop("next_offset", None)
                item["data"].pop("returned", None)
    return result


class Dataset(BaseModel):
    trip: Trip
    result: SectionResult
    criteria: dict
    shown: list[str] = Field(default_factory=list)

    @field_validator("criteria")
    @classmethod
    def migrate_preferences(cls, criteria):
        return {k: preference_text(v) if k in PREFERENCE_FIELDS else v for k, v in criteria.items()}


class Catalog(BaseModel):
    sources: dict[str, Dataset] = Field(default_factory=dict)
    views: dict[str, list[tuple[str, int]]] = Field(default_factory=dict)
    last_query: str | None = None
    last_display: str | None = None

    def add(self, trip, group, criteria, shown=()):
        key = group.section + "_" + uuid4().hex[:10]
        group.dataset_id = key
        self.sources[key] = Dataset(trip=trip, result=group.model_copy(deep=True),
                                    criteria=criteria, shown=list(shown))
        return key

    def view(self, refs, *, displayed=False):
        key = next((k for k, existing in self.views.items() if existing == refs), None)
        if not key:
            key = "view_" + uuid4().hex[:10]
            self.views[key] = refs
        if displayed:
            self.last_display = key
        else:
            self.last_query = key
        return key

    def resolve(self, key, saved):
        if key in saved:
            key = saved[key].dataset_id
        if key == "last_query":
            key = self.last_query
        if key == "last_display":
            key = self.last_display
        if key in self.sources:
            return [(key, i) for i in range(len(self.sources[key].result.options))]
        return self.views.get(key)

    def item(self, ref):
        return self.sources[ref[0]].result.options[ref[1]]

    def inventory(self, saved):
        active = {s.dataset_id for s in saved.values()}
        result = []
        for key, source in reversed(list(self.sources.items())):
            if len(result) >= 8 and key not in active:
                continue
            group = source.result
            trip = source.trip
            info = dict(id=key, service=group.section, active=key in active, total=len(group.options),
                        displayed=len(source.shown), destination=trip.destination, adults=trip.adults,
                        date=trip.check_in_date if group.section == "hotel" else trip.departure_date)
            if group.section == "flight":
                info.update(origin=trip.origin, cabin=trip.cabin, journey=trip.trip_type,
                            cabins=dict(Counter(o.cabin or "unknown" for o in group.options)))
            result.append({k: str(v) if k == "date" else v for k, v in info.items() if v is not None})
        for alias, key in (("last_query", self.last_query), ("last_display", self.last_display)):
            if key in self.views:
                result.append(dict(id=key, alias=alias, total=len(self.views[key])))
        return result


class Query(BaseModel):
    dataset_id: str
    compare_with: list[str] = Field(default_factory=list, max_length=8)
    view: Literal["all", "shown", "unseen"] = "all"
    name: str | None = Field(None, max_length=100)
    cabin: Cabin | None = None
    nonstop: bool | None = None
    max_stops: int | None = Field(None, ge=0)
    min_price: float | None = Field(None, ge=0)
    max_price: float | None = Field(None, ge=0)
    min_rating: float | None = Field(None, ge=0, le=5)
    departure_before: str | None = None
    departure_after: str | None = None
    sort_by: Literal["original", "price", "departure", "duration", "rating", "stops"] = "original"
    order: Literal["asc", "desc"] = "asc"
    group_by: Literal["airline", "cabin", "stops", "name", "dataset"] | None = None
    positions: list[int] | None = None
    offset: int = Field(0, ge=0)
    limit: int | None = Field(None, ge=1)


class Present(BaseModel):
    dataset_id: str | Annotated[list[Section], Field(min_length=1, max_length=3)] = Field(
        description="A dataset ID or alias. To show several services together pass a list of service names. Count applies to each.")
    display_count: Literal["all"] | int = "all"
    view: Literal["all", "shown", "unseen"] = "all"
    selected_positions: list[int] | None = None
    offset: int = Field(0, ge=0)
    format: Literal["cards", "table", "comparison"] = "cards"


def pick(refs, positions):
    if positions is None:
        return refs
    if any(i <= 0 or i > len(refs) for i in positions):
        raise ValueError("Position outside the dataset")
    return [refs[i-1] for i in dict.fromkeys(positions)]


def visible(catalog, refs, view):
    if view == "all":
        return refs
    return [ref for ref in refs if (catalog.item(ref).id in catalog.sources[ref[0]].shown) == (view == "shown")]


def stats(items):
    amounts = [Decimal(str(o.price)) for o in items if o.price is not None]
    data = dict(count=len(items), priced=len(amounts))
    if amounts:
        data.update(min=float(min(amounts)), max=float(max(amounts)),
                    average=float((sum(amounts)/len(amounts)).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)))
    return data


def query_results(args, ctx):
    session = ctx.travel
    catalog = session.catalog
    session.revision += 1
    refs = []
    for key in [args.dataset_id, *args.compare_with]:
        source = catalog.resolve(key, session.saved)
        if source is None:
            catalog.last_query = None
            return question("Unknown dataset in this trip. Choose an available ID.")
        refs.extend(source)
    catalog.last_query = None
    refs = visible(catalog, list(dict.fromkeys(refs)), args.view)
    if not refs:
        catalog.last_query = None
        return Report(status="empty", message="No matching records.")
    kinds = {(catalog.item(r).kind, catalog.item(r).currency) for r in refs}
    if len(kinds) != 1:
        return question("Compare one service and currency at a time.")
    kind, currency = next(iter(kinds))
    if kind != "flight" and (any(v is not None for v in (args.cabin, args.nonstop, args.max_stops,
            args.departure_after, args.departure_before)) or args.sort_by in ("stops", "duration", "departure")
            or args.group_by in ("airline", "stops", "cabin")):
        return question("Flight filters require flight data.")
    if kind == "flight" and (args.min_rating is not None or args.sort_by == "rating"):
        return question("Flight ratings are unavailable.")
    try:
        before = time.fromisoformat(args.departure_before) if args.departure_before else None
        after = time.fromisoformat(args.departure_after) if args.departure_after else None
        if any(t and t.tzinfo for t in (before, after)):
            raise ValueError
    except ValueError:
        return question("Use local departure times as HH:MM.")

    def matches(o):
        if args.name and args.name.casefold() not in " ".join([o.title, *o.details]).casefold():
            return False
        if args.min_price is not None and (o.price is None or o.price < args.min_price):
            return False
        if args.max_price is not None and (o.price is None or o.price > args.max_price):
            return False
        if args.min_rating is not None and (o.rating is None or o.rating < args.min_rating):
            return False
        if kind != "flight":
            return True
        stops = max(o.stops, o.return_stops or 0)
        return ((args.cabin is None or args.cabin == o.cabin)
                and (args.nonstop is None or args.nonstop == (stops == 0))
                and (args.max_stops is None or stops <= args.max_stops)
                and (not before or o.departure.time() < before)
                and (not after or o.departure.time() > after))

    filtered = [r for r in refs if matches(catalog.item(r))]
    if args.sort_by != "original":
        field = "duration_minutes" if args.sort_by == "duration" else args.sort_by
        def value(r):
            return getattr(catalog.item(r), field)
        known = [r for r in filtered if value(r) is not None]
        known.sort(key=value, reverse=args.order == "desc")
        filtered = known + [r for r in filtered if value(r) is None]
    try:
        filtered = pick(filtered, args.positions)
    except ValueError:
        return question("Use one-based positions within the matching list.")
    if not filtered:
        catalog.last_query = None
        return Report(status="empty", message="No matches in saved data.")
    key = catalog.view(filtered)
    items = [catalog.item(r) for r in filtered]
    if args.group_by:
        groups = defaultdict(list)
        for ref, item in zip(filtered, items):
            field = "title" if args.group_by in ("airline", "name") else args.group_by
            label = ref[0] if field == "dataset" else getattr(item, field)
            groups[str(label) if label is not None else "unknown"].append(item)
        rows = [{"group": name[:80], **stats(values)} for name, values in groups.items()]
        size = min(preview_limit() or len(rows), args.limit or len(rows))
        page = rows[args.offset:args.offset+size]
        report = Report(count=len(items), data=dict(dataset_id=key, currency=currency, groups=page,
                                                    total_groups=len(rows), **stats(items)))
        if kind == "hotel":
            report.data["price_basis"] = "Total for the entire stay."
        while page:
            end = args.offset + len(page)
            report.data.update(groups=page, next_offset=end if end < len(rows) else None)
            if len(report.model_dump_json(exclude_none=True)) <= result_budget():
                break
            page.pop()
        return report
    group = SectionResult(section=kind, status="ok", dataset_id=key)
    return summarize(group, items, offset=args.offset, limit=args.limit, message="Saved query. No cards displayed.")


def present_results(args, ctx):
    if isinstance(args.dataset_id, list):
        # Card updates share session state. Batch them locally in the requested order.
        return search_report({name: present_results(args.model_copy(update={"dataset_id": name}), ctx)
                              for name in dict.fromkeys(args.dataset_id)})
    session = ctx.travel
    catalog = session.catalog
    if isinstance(args.display_count, int) and args.display_count < 1:
        return question("Choose a positive display count or all.")
    if args.dataset_id in ("plans", "itinerary"):
        return session.present_plan(args.dataset_id, args.display_count)
    refs = catalog.resolve(args.dataset_id, session.saved)
    if refs is None:
        return question("Unknown dataset. Check the inventory or run a query first.")
    refs = visible(catalog, refs, args.view)
    try:
        selected = pick(refs, args.selected_positions)[args.offset:]
    except ValueError:
        return question("Select one-based positions in the available list.")
    if isinstance(args.display_count, int):
        selected = selected[:args.display_count]
    if not selected:
        return Report(status="empty", message="No options on this page. No cards added.")
    key = selected[0][0]
    source = catalog.sources[key].result
    if (session.active or session.declared) and (source.section not in session.services or
                           (session.objective and session.objective.goal == "save_only")):
        return question("This result is outside the requested services.")
    active = session.saved.get(source.section)
    historical = any(r[0] != getattr(active, "dataset_id", None) for r in selected)
    items = []
    for ref in selected:
        dataset = catalog.sources[ref[0]]
        item = catalog.item(ref)
        if item.kind == "flight":
            item = item.model_copy(update={"quoted_at": dataset.result.fetched_at})
        items.append(item)
        if item.id not in dataset.shown:
            dataset.shown.append(item.id)
    label = f"Showing {len(items)} of {len(refs)} matching options."
    if historical:
        label += " Earlier quotes are for reference only."
    if not historical and key in session.reused:
        label += " Saved results. Verify prices before booking."
    group = source.model_copy(update=dict(options=items, days=[], more_flights=[], historical=historical,
        total_matches=len(refs), display_format=args.format, additional_page=args.view == "unseen",
        message=label + (" " + source.message if source.message and not historical else ""),
        fetched_at=None if historical else source.fetched_at, base_name=None))
    if historical:
        # A later presentation can change the count or format of an alternative
        # that is already queued. Keep one section per independently searched set.
        index = next((i for i, prior in enumerate(session.archive)
                      if prior.dataset_id == key and all(ref[0] == key for ref in selected)
                      and any(s.dataset_id == key for s in session.explored)), None)
        if index is None:
            session.archive.append(group)
        else:
            group.message = session.archive[index].message
            session.archive[index] = group
    else:
        session.cards[source.section] = group
    catalog.view(selected, displayed=True)
    session.revision += 1
    return Report(count=len(items), message="Results queued for display.",
                  data=dict(displayed=len(items), matches=len(refs), format=args.format, historical=historical))
