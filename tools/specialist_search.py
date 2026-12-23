"""Service-scoped functions. Keep provider inputs and evidence out of the delegation contract."""
from decimal import Decimal
from typing import Literal

from pydantic import Field, create_model

from core import tracing
from core.registry import Tool, result_budget
from tools.chat import ChatRegistry, chat_registry
from tools.itinerary import Bundle, Schedule, schedule
from tools.requests import Activity, Flight, Hotel, Search, search
from tools.results import Report


def inputs(cls, **extra):
    fields = {k: (f.annotation, f) for k, f in cls.model_fields.items() if k != "service"}
    return create_model("Find" + cls.__name__, **fields, **extra, refresh=(bool, False))


COST_FIELDS = {k: (f.annotation, f) for k, f in Bundle.model_fields.items() if k not in Schedule.model_fields}
SCHEMAS = {
    "flight": inputs(Flight, savings_per_person=(float | None, Field(None, ge=0)),
                     savings_rule=(Literal["over", "at_least"], "over")),
    "hotel": inputs(Hotel),
    "activity": inputs(Activity, **COST_FIELDS,
                       flight_dataset=(str | None, Field(None, description="Explicit saved flight reference in brief.")),
                       hotel_dataset=(str | None, Field(None, description="Explicit saved stay reference in brief."))),
}
NAMES = {"flight": "search_flights", "hotel": "search_hotels", "activity": "search_activities"}
DESCRIPTIONS = {
    "flight": "Search one route. Use departure_date or departure_dates, never both. Omit nonstop for preferences. "
              "Use savings_per_person and savings_rule for conditional connections. Returns verified party fares by date.",
    "hotel": "Search one city. Give check_in and either nights or check_out. Prices cover the full stay.",
    "activity": "Find attractions and calculate a draft schedule. Supply destination, days, known timing and trip budget.",
}


def fares(source, threshold=None, rule="over"):
    trip = source.trip
    rows = source.result.options
    def lowest(direct):
        return min((o for o in rows if o.price is not None and (o.stops == 0 and not o.return_stops) == direct),
                   key=lambda o: o.price, default=None)
    direct, connection = lowest(True), lowest(False)
    data = {"date": str(trip.departure_date), "currency": trip.currency, "people": trip.adults + len(trip.child_ages),
            "nonstop": direct.price if direct else None, "connecting": connection.price if connection else None}
    if direct and connection:
        difference = Decimal(str(direct.price)) - Decimal(str(connection.price))
        data["saving_per_person"] = float(round(difference / data["people"], 2))
        if threshold is not None:
            target = Decimal(str(threshold)) * data["people"]
            data["qualifies"] = difference > target if rule == "over" else difference >= target
    if trip.nonstop:
        data["nonstop_only"] = True
    return data


def compact(report):
    """Keep the full evidence in the catalog even for a small configured preview."""
    pages = [v["data"] for v in report.data.get("services", {}).values()] or [report.data]
    while len(report.model_dump_json(exclude_none=True)) > result_budget():
        page = max(pages, key=lambda p: len(p.get("rows", [])))
        if page.get("rows"):
            page["rows"].pop()
            page["returned"] = page["next_offset"] = len(page["rows"])
        elif any("columns" in p or "request" in p for p in pages):
            for p in pages:
                for field in ("columns", "request", "shared_by_preview_rows", "display", "price_summary"):
                    p.pop(field, None)
        elif report.data.get("services"):
            report.data.pop("services")
        elif report.data.get("draft", {}).get("rows"):
            report.data["draft"]["rows"].pop()
            report.data["draft"]["truncated"] = True
        elif report.data.get("fare_comparisons"):
            report.data["fare_comparisons"].pop()
            report.data["truncated"] = True
        else:
            break
    return report


def request_for(kind, args):
    req = args.model_dump(exclude_none=True, exclude={"refresh", "savings_per_person", "savings_rule",
                                                     "flight_dataset", "hotel_dataset", *COST_FIELDS})
    return Search(requests=[dict(req, service=kind)], refresh=args.refresh)


def find(args, ctx):
    e = ctx.travel
    kind = e.specialty
    criteria = request_for(kind, args)
    if kind == "activity":
        e.costs = args.model_dump(include=set(COST_FIELDS), exclude_none=True)
        e.pace = args.pace
        e.linked = args.model_dump(exclude_none=True, include={"flight_dataset", "hotel_dataset"})
    report = search(criteria, ctx)
    if report.status in ("needs_input", "error"):
        report.data["reason"] = "invalid_arguments" if report.status == "needs_input" else "provider_failure"
        return compact(report)
    if kind == "flight":
        with tracing.step(None, "Compare fares") as output:
            for item in e.coverage.values():
                key = item.get("dataset_id")
                if key and "fares" not in item:
                    item["fares"] = fares(e.catalog.sources[key], args.savings_per_person, args.savings_rule)
            report.data["fare_comparisons"] = [dict(dataset_id=v["dataset_id"], **v["fares"])
                                                for v in e.coverage.values() if "fares" in v]
            output["dates"] = len(report.data["fare_comparisons"])
    if kind == "activity" and report.data.get("dataset_id"):
        with tracing.step(None, "Prepare daily routes") as output:
            draft = schedule(Schedule(activity_dataset=report.data["dataset_id"], pace=args.pace), ctx)
            if draft.status == "ok":
                e.draft = draft.data["dataset_id"]
                report.data["draft"] = draft.data
            output["days"] = draft.count
    if any(v["status"] == "resource_limit" for v in e.coverage.values()):
        report.status = "partial"
        report.message = "Allowance reached. Some lookups were skipped."
    report.data["remaining_attempts"] = e.allowances[kind]
    return compact(report)


def internal_registry(kind):
    fields = tuple(k for k in SCHEMAS[kind].model_fields if k not in {"child_ages", "preferences"})
    lookup = Tool(NAMES[kind], DESCRIPTIONS[kind], SCHEMAS[kind], Report, find, (*fields, "status", "count"))
    helpers = ["resolve_dates", "query_results", "calculate_budget"]
    if kind == "flight":
        helpers.append("resolve_locations")
    return ChatRegistry([lookup, *chat_registry().select(*helpers)])
