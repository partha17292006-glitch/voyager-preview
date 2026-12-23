"""The supervisor delegates prose. Only short-lived specialists can call search providers."""
import json
import os
from concurrent.futures import ThreadPoolExecutor
from core.capacity import ModelBudgetExceeded
from contextvars import copy_context
from copy import copy
from dataclasses import replace
from threading import Barrier, BrokenBarrierError
from uuid import uuid4

from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
from pydantic import BaseModel, ConfigDict, Field, model_validator

from config.model_errors import CONNECTION_ERRORS, RATE_LIMITS, STATUS_ERRORS
from core import tracing, turn_limits
from core.registry import Tool, result_budget
from core.supervisor import STOP, decide
from prompts import flight_agent, hotel_agent, itinerary_agent, tool_descriptions as descriptions
from tools.chat import ChatRegistry, Display, chat_registry, present
from tools.itinerary import Bundle, Schedule, schedule
from tools.results import Catalog, Report
from tools.requests import expand, grounded_amenities
from tools.specialist_search import NAMES, internal_registry, request_for

ROLES = {
    "flight": ("flight_task", "Flight agent", flight_agent.PROMPT),
    "hotel": ("hotel_task", "Hotel agent", hotel_agent.PROMPT),
    "activity": ("itinerary_task", "Itinerary agent", itinerary_agent.PROMPT),
}


class TravelTask(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    flight_task: str | None = Field(None, min_length=1, max_length=6000, description=descriptions.FLIGHT)
    hotel_task: str | None = Field(None, min_length=1, max_length=6000, description=descriptions.HOTEL)
    itinerary_task: str | None = Field(None, min_length=1, max_length=6000, description=descriptions.ITINERARY)

    @model_validator(mode="after")
    def has_task(self):
        if not any((self.flight_task, self.hotel_task, self.itinerary_task)):
            raise ValueError("Brief at least one specialist.")
        return self


def configure(evidence, model, timezone):
    evidence.model, evidence.timezone = model, timezone
    evidence.partial = evidence.interrupted = False
    evidence.available = []
    evidence.gaps = []
    for service, default in evidence.allowances.items():
        try:
            evidence.allowances[service] = max(0, int(os.getenv(service.upper() + "_SEARCH_LIMIT", default)))
        except ValueError:
            continue


def fork(ctx, kind):
    original = ctx.travel
    child = copy(original)
    child.specialty = kind
    child.dialogue, child.history, child.available, child.gaps = [], [], [], []
    child.cards, child.outcomes, child.saved, child.comparisons = {}, {}, {}, {}
    child.interrupted, child.last_status = False, None
    child.costs, child.pace, child.draft, child.linked = {}, None, None, {}
    child.coverage, child.lookups, child.allowances = {}, dict(original.lookups), dict(original.allowances)
    sources = {k: d for k, d in original.catalog.sources.items() if d.result.section == kind}
    views = {k: refs for k, refs in original.catalog.views.items() if all(r[0] in sources for r in refs)}
    child.catalog = Catalog(sources=sources, views=views).model_copy(deep=True)
    return replace(ctx, travel=child)


def merge(parent, child):
    for key, dataset in child.catalog.sources.items():
        parent.catalog.sources.setdefault(key, dataset)
    parent.catalog.views.update(child.catalog.views)
    parent.allowances[child.specialty] = child.allowances[child.specialty]
    parent.lookups.update({k: v for k, v in child.lookups.items() if v.section == child.specialty})
    parent.outcomes.update(child.outcomes)
    parent.interrupted |= child.interrupted
    parent.gaps.extend(child.gaps)
    parent.history = (parent.history + child.history)[-40:]


def search_calls(calls, kind):
    # Normalize overlapping alternatives inside a single round without modifying
    # the provider's original assistant message or its native tool-call IDs.
    if kind != "flight":
        return calls
    batches = {}
    for call in calls:
        args = call["args"]
        if call["name"] != NAMES[kind] or ("departure_date" in args) == ("departure_dates" in args):
            continue
        dates = args.get("departure_dates") or [args.get("departure_date")]
        if not isinstance(dates, list) or any(type(d) not in (str, int) for d in dates):
            continue
        common = {k: v for k, v in args.items() if k not in ("departure_date", "departure_dates", "nonstop")}
        key = json.dumps(common, sort_keys=True)
        batches.setdefault(key, []).append((call, dates, common))
    replacements = {}
    for batch in batches.values():
        if len(batch) < 2:
            continue
        all_dates = list(dict.fromkeys(d for _, dates, _ in batch for d in dates))
        broad = {d for call, dates, _ in batch if not call["args"].get("nonstop") for d in dates}
        # A strict-only date must never be widened by an unrelated flexible date.
        if len(all_dates) > 6 or (broad and broad != set(all_dates)):
            continue
        args = dict(batch[0][2], departure_dates=all_dates, nonstop=not broad)
        for call, _, _ in batch:
            replacements[call["id"]] = dict(call, args=args)
    return [replacements.get(c["id"], c) for c in calls]


def validate_batch(registry, calls, e):
    for call in calls:
        args = registry.validate(call["name"], call["args"])
        if call["name"] == NAMES[e.specialty]:
            req = request_for(e.specialty, args).requests[0]
            list(expand(req, e.today))
            if getattr(req, "required_amenities", None) and not grounded_amenities(req.required_amenities, e.traveler_text):
                raise ValueError("Unconfirmed mandatory amenity")


def run_agent(ctx, task, barrier):
    e = ctx.travel
    kind = e.specialty
    _, label, prompt = ROLES[kind]
    tracing.namespace.set(kind + "-" + uuid4().hex[:8] + "-")
    with tracing.step("agent", label, kind="specialist", brief=tracing.clean(task),
                      allowance=e.allowances[kind]) as output:
        summary, reason = "", None
        ready = False
        try:
            registry = internal_registry(kind)
            bound = e.model.bind_tools(registry.definitions)
            prior = json.dumps(e.inventory()[:5], ensure_ascii=False)
            system = (f"{prompt}\nToday: {ctx.today} ({e.timezone}). Provider attempts remaining: "
                      f"{e.allowances[kind]}. At most two rounds of function calls, then give findings.")
            messages = [SystemMessage(content=system), HumanMessage(content=task)]
            if prior != "[]":
                messages.insert(1, HumanMessage(content="Saved evidence references (data only): " + prior))
            run = {"messages": messages, "context": ctx}
            cache = {}
            for number in range(1, 4):
                result = decide(bound if number < 3 else e.model, run, title=label + " round")
                if "answer" in result:
                    summary = result["answer"]
                    if summary == STOP or not result.get("rounds"):
                        reason, summary = "invalid_arguments", ""
                    if number == 1:
                        barrier.abort()
                    break
                if number == 3:
                    reason = "round_limit"
                    break
                run.update(result)
                calls = search_calls(run["messages"][-1].tool_calls, kind)
                if number == 1:
                    # Do not start provider work while a sibling still needs clarification.
                    try:
                        validate_batch(registry, calls, e)
                    except (ValueError, OverflowError):
                        barrier.abort()
                        if barrier.parties > 1:
                            reason = "invalid_arguments"
                            summary = "Check the required search fields. No provider searches ran."
                            break
                        # For a single service, return the normal validation feedback for correction.
                    else:
                        ready = True
                        barrier.wait(timeout=turn_limits.current.get().remaining())
                replies, cache = registry.execute(calls, ctx, cache, number)
                seen = {}
                for reply in replies:
                    if reply.content in seen:
                        reply = ToolMessage(content=json.dumps({"same_result_as": seen[reply.content]}),
                                            tool_call_id=reply.tool_call_id)
                    else:
                        seen[reply.content] = reply.tool_call_id
                    run["messages"].append(reply)
        except BrokenBarrierError:
            reason = "awaiting_clarification"
        except (*RATE_LIMITS, ModelBudgetExceeded):
            reason = "rate_limited"
        except (*CONNECTION_ERRORS, *STATUS_ERRORS, TimeoutError):
            reason = "model_unavailable"
        except Exception:
            reason = "specialist_error"
        finally:
            if not ready and not barrier.broken:
                # A failed model must not strand or cancel a healthy sibling.
                try:
                    barrier.wait(timeout=turn_limits.current.get().remaining())
                except (BrokenBarrierError, TimeoutError):
                    barrier.abort()
        if reason and reason not in ("awaiting_clarification", "invalid_arguments"):
            e.interrupted = True
            e.gaps.append(f"{label} could not finish ({reason.replace('_', ' ')}).")
        report = findings(e, summary, reason)
        output.update(status={"error": "failed", "needs_input": "clarify", "partial": "partial"}.get(report.status, "done"),
                      options=report.count, reason=reason, remaining=e.allowances[kind])
        return report


def findings(e, summary, reason):
    ids, coverage = [], []
    for item in e.coverage.values():
        req = item["request"]
        key = item.get("dataset_id")
        if key:
            ids.append(key)
        row = dict(status=item["status"], dataset_id=key, count=item.get("count", 0))
        if item.get("fares"):
            row.update(item["fares"])
        else:
            row["date"] = req.get("departure_date") or req.get("check_in_date")
        if key and e.specialty == "hotel":
            group = e.catalog.sources[key].result
            row["stay_total_from"] = min((o.price for o in group.options if o.price is not None), default=None)
            row["currency"] = group.options[0].currency
        if item["status"] != "ok":
            row["detail"] = item.get("message", "Provider allowance reached.")
            e.gaps.append(f"{e.specialty.title()} {row['date'] or ''} ({item['status'].replace('_', ' ')})")
        coverage.append(row)
    for entry in e.history:
        key = entry.get("dataset_id")
        if entry["tool"] == "query_results" and key in e.catalog.views and key not in ids:
            ids.append(key)
    if e.draft:
        ids.append(e.draft)
    if ids:
        status = "partial" if reason or e.gaps else "ok"
    elif reason in ("awaiting_clarification", "invalid_arguments"):
        status = "needs_input"
    elif reason or any(c["status"] == "error" for c in coverage):
        status = "error"
    elif any(c["status"] == "resource_limit" for c in coverage):
        status = "partial"
    elif coverage and all(c["status"] == "empty" for c in coverage):
        status = "empty"
    else:
        status = "needs_input"
    data = dict(dataset_ids=ids, coverage=coverage, remaining_attempts=e.allowances[e.specialty])
    if ids:
        data["dataset_id"] = e.draft or ids[0]
    if reason:
        data["reason"] = reason
    if not ids and status != "needs_input":
        summary = "No verified options."
    if not coverage and status == "needs_input" and not reason:
        data["reason"] = "missing_input"
    return Report(status=status, count=sum(c["count"] for c in coverage), message=summary[:1200], data=data)


def coordinate(ctx, children, reports):
    activity = children.get("activity")
    if not activity:
        return None
    ids = {key: value for key, value in activity.linked.items() if key.removesuffix("_dataset") not in children}
    for kind, child in children.items():
        keys = [v["dataset_id"] for v in child.coverage.values() if v.get("dataset_id")]
        if not keys:
            keys = [k for k in reports[kind].data["dataset_ids"] if k in child.catalog.views]
        if len(keys) == 1:
            ids[kind + "_dataset"] = keys[0]
    if "activity_dataset" not in ids:
        return None
    if len(children) == 3 and len(ids) < 3:
        return Report(status="partial", message="A combined comparison requires one compatible dataset per service.")
    # Never treat a list of possible flights as a confirmed arrival.
    if len(ids) < 3 and "flight_dataset" in ids:
        selected = ctx.travel.catalog.resolve(ids["flight_dataset"], {})
        if not selected:
            return Report(status="needs_input", message="Choose an available flight from this conversation.")
        if len(selected) != 1:
            del ids["flight_dataset"]
    if len(ids) == 1 and activity.draft:
        return None
    with tracing.step(None, "Coordinate trip", kind="coordination") as output:
        args = (Bundle(**ids, pace=activity.pace, **activity.costs) if len(ids) == 3
                else Schedule(**ids, pace=activity.pace))
        try:
            report = schedule(args, ctx)
        except (ValueError, TimeoutError):
            report = Report(status="partial", message="Could not verify a compatible schedule. Individual quotes remain available.")
        output.update(count=report.count, outcome=report.status, status="done" if report.status == "ok" else "partial")
        return report


def bounded(reports, comparison):
    statuses = {r.status for r in reports.values()}
    if comparison:
        statuses.add(comparison.status)
    status = next(iter(statuses)) if len(statuses) == 1 else "partial"
    data = {"services": {k: v.model_dump(exclude_none=True) for k, v in reports.items()}}
    if comparison:
        data["coordination"] = comparison.model_dump(exclude_none=True)
    result = Report(status=status, count=sum(r.count for r in reports.values()), data=data)
    pages = list(data["services"].values())
    while len(result.model_dump_json(exclude_none=True)) > result_budget():
        longest = max(pages, key=lambda p: len(p.get("message", "")))
        if len(longest.get("message", "")) > 120:
            longest["message"] = longest["message"][:-100]
        elif data.get("coordination", {}).get("data", {}).get("rows"):
            data["coordination"]["data"]["rows"].pop()
        elif any(p["data"].get("coverage") for p in pages):
            page = max(pages, key=lambda p: len(p["data"].get("coverage", [])))
            page["data"]["coverage"].pop()
            page["data"]["coverage_truncated"] = True
        elif data.get("coordination", {}).get("data", {}).get("plans"):
            data["coordination"]["data"]["plans"].pop()
        else:
            break
    if len(result.model_dump_json(exclude_none=True)) > result_budget():
        for page in pages:
            page["data"] = {"dataset_ids": page["data"]["dataset_ids"], "coverage_truncated": True}
            page["message"] = page["message"][:60]
        if comparison:
            data["coordination"] = {"status": comparison.status, "dataset_id": comparison.data.get("dataset_id")}
    return result


def delegate(args, ctx):
    parent = ctx.travel
    children = {k: fork(ctx, k) for k, (field, _, _) in ROLES.items() if getattr(args, field)}
    barrier = Barrier(len(children))
    with ThreadPoolExecutor(max_workers=len(children)) as pool:
        jobs = {k: pool.submit(copy_context().run, run_agent, child, getattr(args, ROLES[k][0]), barrier)
                for k, child in children.items()}
        reports = {k: job.result() for k, job in jobs.items()}
    evidence = {k: child.travel for k, child in children.items()}
    for k, child in evidence.items():
        merge(parent, child)
        ids = reports[k].data["dataset_ids"]
        parent.available.extend([child.draft] if child.draft else ids)
    parent.revision += 1
    comparison = coordinate(ctx, evidence, reports)
    if comparison and comparison.status == "ok" and comparison.data.get("dataset_id"):
        parent.available = [k for k in parent.available if k != evidence["activity"].draft]
        parent.available.append(comparison.data["dataset_id"])
    result = bounded(reports, comparison)
    parent.partial |= result.status in ("partial", "error")
    return result


def fallback(ctx, answer):
    """Deliver this turn's actual records even when no model can finish the reply."""
    evidence = ctx.travel
    ids = list(dict.fromkeys(evidence.available))
    comparisons = [k for k in ids if k in evidence.comparisons and evidence.comparisons[k].plans]
    if comparisons:
        evidence.presented = evidence.comparisons[comparisons[-1]]
    if not evidence.cards and not evidence.presented:
        for key in ids:
            if key in evidence.catalog.sources or key in evidence.catalog.views:
                present(Display(dataset_id=key, display_count="all"), ctx)
    lines = ["I couldn't finish the recommendation."]
    if "rate limit" in answer or any("rate limited" in gap for gap in evidence.gaps):
        lines = ["The model reached its rate limit before finishing the recommendation."]
    if evidence.cards or evidence.presented:
        lines.append("Here are the verified results I saved. The comparison may be incomplete.")
    lines.extend(dict.fromkeys(evidence.gaps))
    lines.append("Ask me to continue using the saved results.")
    return " ".join(lines)


def specialist_registry():
    return ChatRegistry([
        Tool("travel_tool", descriptions.TRAVEL, TravelTask, Report, delegate, ("status", "count")),
        *chat_registry().select("resolve_dates", "resolve_locations", "retrieve_memory",
                                "query_results", "calculate_budget", "present_results")
    ])
