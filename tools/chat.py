"""Native capabilities for conversational Voyager. No implicit trip or active service."""
import json
from datetime import date
from itertools import islice
from typing import Literal

from langchain_core.messages import ToolMessage

from pydantic import BaseModel, Field, ValidationError

from agents.date_resolver import shift
from core.registry import Registry, Tool, result_budget
from core import tracing
from core.tracing import clean
from schemas.planner import Currency, DateInstruction, Trip
from tools.itinerary import Bundle, Schedule, schedule
from tools.requests import Place, Search, expand, search
from tools.results import Present, Query, Report, pick, query_results, question, search_report, visible
from tools.travel import arithmetic, location_report


class Calendar(BaseModel):
    reference: str = "today"
    unit: Literal["days", "weeks", "months", "monday", "tuesday", "wednesday", "thursday",
                  "friday", "saturday", "sunday"] = "days"
    value: int = Field(ge=-3650, le=3650)


def dates(args, ctx):
    try:
        base = ctx.travel.today if args.reference == "today" else date.fromisoformat(args.reference)
        rule = DateInstruction(target="departure_date", reference="today", unit=args.unit, value=args.value)
        return Report(data={"resolved": shift(base, rule).isoformat()})
    except (ValueError, OverflowError):
        return question("Use a valid ISO date and offset, or 1 for the next weekday.")


class Locations(BaseModel):
    origin: Place
    destination: Place


class Recall(BaseModel):
    kind: Literal["messages", "datasets", "tools"] = "datasets"
    offset: int = Field(0, ge=0)
    limit: int = Field(5, ge=1, le=12)


def recall(args, ctx):
    from core.chat import dialogue
    e = ctx.travel
    if args.kind == "messages":
        records = reversed(e.dialogue)
        def detail(m):
            return {"role": m.type, "text": m.content}
    elif args.kind == "datasets":
        records = reversed(e.catalog.sources.items())
        def detail(pair):
            key, source = pair
            return dict(dataset_id=key, request=clean(source.criteria), count=len(source.result.options),
                        service=source.result.section, quoted_at=str(source.result.fetched_at or ""))
    else:
        records = reversed(e.history)
        def detail(entry):
            return entry
    page = list(islice(records, args.offset, args.offset + args.limit + 1))
    more = len(page) > args.limit
    page = page[:args.limit]
    rows = [detail(r) for r in (dialogue(page) if args.kind == "messages" else page)]
    report = Report(count=len(rows), data={"rows": rows})
    while rows and len(report.model_dump_json()) > result_budget() - 50:
        rows.pop()
        report.data["rows"] = rows
        more = True
    report.count = len(rows)
    if more:
        report.data["next_offset"] = args.offset + len(rows)
    return report


class Display(Present):
    dataset_id: str | list[str] = Field(description="Returned dataset or view ID, or list of IDs.")
    display_count: Literal["all"] | int = "all"


def present(args, ctx):
    evidence = ctx.travel
    catalog = evidence.catalog
    ids = [args.dataset_id] if isinstance(args.dataset_id, str) else list(dict.fromkeys(args.dataset_id))
    if not 1 <= len(ids) <= 10 or isinstance(args.display_count, int) and args.display_count < 1:
        return question("Provide 1-10 dataset IDs and a positive count or all.")
    stop = None if args.display_count == "all" else args.display_count
    cards, shown, comparison = {}, [], None
    for key in ids:
        if key in evidence.comparisons:
            if comparison is not None:
                return question("Display one plan comparison at a time.")
            bundle = evidence.comparisons[key]
            comparison = bundle.model_copy(update={"plans": bundle.plans[args.offset:][:stop]})
            continue
        refs = catalog.resolve(key, {})
        if refs is None:
            return question("Choose a dataset ID from this chat.")
        refs = visible(catalog, refs, args.view)
        try:
            chosen = pick(refs, args.selected_positions)[args.offset:][:stop]
        except ValueError:
            return question("Choose valid one-based positions.")
        if not chosen:
            return Report(status="empty", message="No matching options to display.")
        source = catalog.sources[chosen[0][0]]
        group = source.result
        itinerary = "itinerary" in source.criteria and key in catalog.sources
        if itinerary:
            chosen = refs = catalog.resolve(key, {})
        items = []
        for ref in chosen:
            item = catalog.item(ref)
            if item.kind == "flight":
                item = item.model_copy(update={"quoted_at": catalog.sources[ref[0]].result.fetched_at})
            items.append(item)
        view = catalog.view(chosen)
        cards[key] = group.model_copy(update=dict(options=items, dataset_id=view, more_flights=[],
            days=group.days if itinerary else [], total_matches=len(refs), display_format=args.format,
            message=group.message if len({r[0] for r in chosen}) == 1 else "Compared across saved quotes."))
        shown.extend(chosen)
    for ref in shown:
        dataset = catalog.sources[ref[0]]
        ident = catalog.item(ref).id
        if ident not in dataset.shown:
            dataset.shown.append(ident)
    if shown:
        catalog.view(shown, displayed=True)
    if comparison is not None:
        evidence.presented = comparison
    evidence.cards.update(cards)
    evidence.revision += 1
    return Report(message="Queued for display.", count=len(shown) + (len(comparison.plans) if comparison else 0),
                  data={"views": [group.dataset_id for group in cards.values()]})


class Costs(BaseModel):
    operation: Literal["sum", "difference", "per_person", "affordable_units"] = "sum"
    currency: Currency
    amounts: list[float] = Field(default_factory=list, max_length=40)
    dataset_id: str | None = None
    positions: list[int] | None = None
    people: int | None = Field(None, ge=1, le=1000)


def costs(args, ctx):
    amounts = list(args.amounts)
    if args.dataset_id or args.positions:
        catalog = ctx.travel.catalog
        refs = catalog.resolve(args.dataset_id, {})
        if not refs or not args.positions:
            return question("Provide a dataset and one-based positions.")
        for pos in args.positions:
            if not 1 <= pos <= len(refs):
                return question("Choose an available position.")
            item = catalog.item(refs[pos - 1])
            if item.currency != args.currency or item.price is None:
                return question("Use priced options in the same currency.")
            amounts.append(item.price)
    return arithmetic(args.operation, amounts, args.currency, args.people)


def wire_schema(value):
    """Omit optional null branches. Models should leave unused fields out of tool calls."""
    if isinstance(value, list):
        return [wire_schema(item) for item in value]
    if not isinstance(value, dict):
        return value
    obj = {k: wire_schema(v) for k, v in value.items()}
    if "anyOf" in obj:
        variants = [v for v in obj["anyOf"] if v != {"type": "null"}]
        if len(variants) == 1:
            obj.pop("anyOf")
            obj.update(variants[0])
        else:
            obj["anyOf"] = variants
    return obj


class ChatRegistry(Registry):
    @property
    def definitions(self):
        return wire_schema(super().definitions)

    def execute(self, calls, context, cache, round_number, offset=0):
        # Providers may emit distinct native search calls instead of one requests array.
        # Run the same preflight and pool, then restore each native call's own result.
        searches = [c for c in calls if c["name"] == "search_travel"]
        if len(searches) < 2:
            return super().execute(calls, context, cache, round_number, offset)
        indexes, owners, requests = {}, {}, []
        try:
            batches = [self.validate(c["name"], c["args"]) for c in searches]
            if len({b.refresh for b in batches}) != 1:
                raise ValueError("Send fresh and cached lookups in separate rounds.")
            for call, batch in zip(searches, batches):
                owned = owners[call["id"]] = set()
                for request in batch.requests:
                    requests.append(request.model_dump(exclude_none=True))
                    for _, _, criteria in expand(request, context.travel.today):
                        key = json.dumps(criteria, sort_keys=True)
                        owned.add(indexes.setdefault(key, len(indexes) + 1))
            if len(requests) > 10:
                raise ValueError("Use at most ten requests together.")
        except (ValidationError, ValueError, OverflowError) as exc:
            reason = "Check the required service and search fields." if isinstance(exc, ValidationError) else str(exc)
            tracing.event(None, "search_travel", "clarify", kind="tool", reason=reason)
            context.travel.last_status = "needs_input"
            return [ToolMessage(content=question(reason).model_dump_json(), tool_call_id=c["id"]) for c in calls], cache
        merged = dict(searches[0], args={"requests": requests, "refresh": batches[0].refresh})
        group = [merged if c is searches[0] else c for c in calls if c is searches[0] or c["name"] != "search_travel"]
        replies, cache = super().execute(group, context, cache, round_number, offset)
        by_id = {r.tool_call_id: r for r in replies}
        result = by_id[merged["id"]].content
        services = json.loads(result).get("data", {}).get("services")
        for ident, owned in owners.items():
            content = result
            if services:
                pages = {key: Report.model_validate(page) for key, page in services.items()
                         if int(key.split("_")[0]) in owned}
                content = search_report(pages).model_dump_json(exclude_none=True)
            by_id[ident] = ToolMessage(content=content, tool_call_id=ident)
        return [by_id[c["id"]] for c in calls], cache


def chat_registry():
    def tool(name, description, schema, handler, *fields, safe=False):
        return Tool(name, description, schema, Report, handler, (*fields, "status", "count"), parallel_safe=safe)

    return ChatRegistry([
        tool("search_travel", "Search in parallel. Each requests item MUST set service to flight, hotel or activity. "
             "Dates are YYYY-MM-DD or integer days from today. Flight needs origin, destination, adults and departure_date "
             "or departure_dates. Hotel needs city, adults, check_in and check_out or nights. Activity needs destination and days. "
             "Use city names for stays and visits. Up to 6 flight, 2 hotel and 2 activity lookups per turn. "
             "Returns dated previews and dataset IDs. Does not show cards.", Search, search, "requests", "refresh"),
        tool("resolve_dates", "Calculate an ISO date from today or YYYY-MM-DD and a signed offset. For next weekday use 1.",
             Calendar, dates, "reference", "unit", "value", safe=True),
        tool("resolve_locations", "Find nearby airports and estimated ground transfers for two cities or IATA codes. No fares.",
             Locations, lambda a, c: location_report(Trip(origin=a.origin, destination=a.destination), {}),
             "origin", "destination", safe=True),
        tool("retrieve_memory", "Read earlier messages, dataset IDs or tool outcomes (kind=tools), newest first. Offset starts at zero.",
             Recall, recall, "kind", "offset", safe=True),
        tool("query_results", "Filter, sort, group or compare saved quotes locally by ID. Use one service and currency. "
             "Returns statistics and a view ID. Positions start at 1, offset at 0. Use positions to choose specific options.",
             Query, query_results, "dataset_id", "sort_by", "view", "offset"),
        tool("present_results", "Show cards or tables for returned IDs, or a complete itinerary or plan comparison. "
             "Choose all, a count per ID or one-based positions. Optional for text replies.",
             Display, present, "dataset_id", "display_count", "format"),
        tool("calculate_budget", "Compute amounts in a single currency, optionally including quoted positions. "
             "Inputs in major units, outputs in hundredths. Difference is first minus second. Affordable units takes budget then cost.",
             Costs, costs, "operation", "currency", safe=True),
        tool("optimize_routes", "Group nearby visits by day and estimate travel time from a stay or city centre. Returns itinerary ID.",
             Schedule, schedule, "activity_dataset", "hotel_dataset"),
        tool("build_itinerary", "Build day-by-day visits from activity results. Optionally include matching stays or one chosen flight. "
             "Returns daily routes and an ID for display.", Schedule, schedule, "activity_dataset", "hotel_dataset"),
        tool("compare_plans", "Full trip only. Requires three successful searches or saved datasets for flight, hotel and activity. "
             "Pass their IDs or filtered views. Returns cost ranges and a comparison ID for displaying daily plans this turn.",
             Bundle, schedule, "flight_dataset", "hotel_dataset", "activity_dataset"),
    ])
