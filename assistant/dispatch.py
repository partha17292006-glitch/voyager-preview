"""The model chooses operations. Independent reads share a budget but never write to the same catalog."""

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import datetime, timezone
from hashlib import sha256
import json
from typing import Annotated

from pydantic import ConfigDict, Field, StringConstraints, ValidationError

from assistant.catalog import Catalog, named_ref, order, rows
from assistant.contracts import Inputs, Lenient, Result, explain
from core import tracing
from providers.provider import ProviderError, SearchesFinished, refresh_fares, search_batch


class Batch(Lenient):
    model_config = ConfigDict(extra="forbid")
    calls: list = Field(max_length=6)
    edits: list[dict] = Field(default_factory=list, max_length=24)
    draft: bool = False
    budget: int | None = Field(None, gt=0, le=10**10)
    currency: Annotated[str, StringConstraints(to_upper=True, pattern="^[A-Za-z]{3}$")] | None = None


def handlers():
    from assistant.flights import Flights, flights
    from assistant.places import Itinerary, itinerary
    from assistant.stays import Stays, stays
    from assistant.routes import Routes, routes

    return {
        "itinerary": (Itinerary, itinerary),
        "stays": (Stays, stays),
        "flights": (Flights, flights),
        "routes": (Routes, routes),
    }


def perform(worker, job, ctx):
    with tracing.step(None, job.tool.title(), kind="tool", action=job.action) as trace:
        token = refresh_fares.set(job.refresh)
        try:
            response = worker(job, ctx)
            if job.tool == "itinerary" and job.action in ("schedule", "revise"):
                response.facts["operation"] = job.action
            if getattr(job, "places", None) and ctx.previous and ctx.previous.facts.get("unverified"):
                response.facts["unverified"] = ctx.previous.facts["unverified"]
                note = "Some selected stops could not be verified and were omitted."
                response.message = note + " " + response.message
                if response.status == "ok":
                    response.status = "partial"
                for section in response.sections:
                    section.message = response.message
        except SearchesFinished as exc:
            response = Result(status="error", message=exc.message)
        except (ProviderError, TimeoutError):
            response = Result(
                status="error", message="Lookup unavailable or quota reached. Retry this search later."
            )
        except (ValueError, OverflowError):
            response = Result(status="needs_input", message="Check the supplied dates and constraints.")
        finally:
            refresh_fares.reset(token)
        if response.status != "ok":
            trace["status"] = {"error": "failed", "needs_input": "clarify"}.get(response.status, "partial")
        if found := rows(response):  # advice has none, and "0 options" reads as a failed search
            trace["options"] = len(found)
        return response


def drafted(job, catalog):
    """The drafted plan a schedule changes, with the stops it names turned into option ids."""

    def planned(ref):
        entry = catalog.entries.get(ref)
        return bool(entry) and any(s.get("days") for s in entry["data"]["sections"])

    if (whole := (job.replace_ref or "").strip("[] ")) and "." not in whole and planned(whole):
        job = job.model_copy(update={"plan": job.plan or whole, "replace_ref": None})  # it names the plan, not a stop
    named = [r.strip("[] ") for r in (job.replace_ref, *job.remove) if r]
    sources = (r.partition(".")[0] for r in named if r.startswith("r"))
    plan = (job.plan or "").strip("[] ") or next((r for r in sources if planned(r)), None)
    if not plan:
        if job.remove:
            raise ValueError("remove needs a drafted plan and its stops, such as plan r2 and remove r2.3.")
        return job, None
    if not planned(plan):
        raise ValueError("plan must be a drafted schedule from this chat, such as r2.")

    def stop(ref):
        ref = ref.strip("[] ")
        try:
            if ref.partition(".")[0] == plan:
                return catalog.option(ref).id
        except KeyError:
            pass
        raise ValueError(f"replace_ref and remove name stops of plan {plan}, such as {plan}.1.")

    update = {
        "plan": plan,
        "replace_ref": stop(job.replace_ref) if job.replace_ref else None,
        "remove": [stop(r) for r in job.remove],
    }
    return job.model_copy(update=update), catalog.read(plan)


def prepare(raw, tools, ctx, catalog):
    if not isinstance(raw, dict) or not isinstance(raw.get("tool"), str) or raw["tool"] not in tools:
        raise ValueError(f"tool: choose one of {', '.join(tools)}.")
    schema, worker = tools[raw["tool"]]
    job = schema.model_validate(raw)
    plan = None
    if job.tool == "itinerary" and job.action in ("schedule", "revise"):
        if job.places and (cards := [r for r in job.refs if r.startswith("r")]):
            for ref in cards:
                catalog.option(ref)  # an unknown card is refused, not reported as an unmatched place
            others = [r for r in job.refs if r not in cards]
            job = job.model_copy(update={"places": cards + job.places, "refs": others})
        job, plan = drafted(job, catalog)
    refs = [r for r in job.refs if r.startswith("r")]
    if any(r not in refs and r not in {s["id"] for s in ctx.attached.get("items", [])} for r in job.refs):
        raise KeyError("Unknown item")
    locations = refs if job.tool == "routes" and job.action != "reuse" else []
    if locations:
        refs = []
    if getattr(job, "anchor_ref", None) and job.anchor_ref.startswith("r"):
        locations.append(job.anchor_ref)
    ctx = ctx.model_copy(deep=True)
    for ref in locations:
        point = catalog.option(ref)
        if getattr(point, "kind", None) not in {"hotel", "activity"}:
            raise KeyError(ref)
        ctx.attached.setdefault("items", []).append(
            dict(
                id=ref,
                title=point.title,
                coordinates=point.coordinates,
                kind="stay" if point.kind == "hotel" else "place",
            )
        )
    source = job.source_ref or (refs[0].partition(".")[0] if refs else None)
    if (job.action == "reuse" and not source) or (source and catalog.entries[source]["tool"] != job.tool):
        raise KeyError("Missing source")
    previous = catalog.previous(source, refs)
    if previous and refs and job.tool != "routes":
        job = job.model_copy(
            update={
                "refs": [o.id for o in rows(previous) if hasattr(o, "id")]
                + [r for r in job.refs if r not in refs]
            }
        )
    key = sha256(
        json.dumps(
            [job.model_dump(exclude={"refresh"}), source, ctx.today.isoformat(), ctx.attached],
            sort_keys=True,
            default=str,
        ).encode()
    ).hexdigest()
    ctx.previous, ctx.plan = previous, plan
    return key, worker, job, ctx, source


OPEN = (
    "open_questions need an answer. If the conversation already gives it, call the tool again with it. "
    "Otherwise ask the traveler in their language, writing each as [q1: your question], and leave out "
    "whatever depends on it. Never guess the answer or fill it in from memory."
)


def unsent(exc, model):
    """explain() for the workflow view: only this app's field names, never one the model made up."""
    errors = exc.errors(include_input=False, include_url=False, include_context=False)[:3]
    names = [e["loc"][0] if e["loc"] else "request" for e in errors]
    return "; ".join(
        f"{n if n in model.model_fields or n == 'request' else 'unknown field'}: {e['msg']}"
        for n, e in zip(names, errors)
    )


def outline(changes):
    """What a preview would do, for the model."""
    keys = ("title", "start", "end", "option", "item")
    return [{**{k: c[k] for k in keys if c.get(k)}, "day": c.get("day") or "Ideas"} for c in changes]


class Turn:
    def __init__(self, tools, ctx: Inputs, catalog: Catalog, shared=None, previous=()):
        self.tools, self.ctx, self.catalog = tools, ctx, catalog
        self.shared, self.previous = shared or {}, list(previous)
        self.proposal = None  # (proposal or None, note) of the latest edits
        self.shown = []
        self.round = 0
        self.errors = []  # requests rejected in the latest tool round
        self.questions = {}  # id -> dict(round, tool, action, text), open until a later round answers it
        self.issued = 0  # question ids are never reused in a turn
        self.retried = None  # after a round back for an unasked question: "replied", or "held" if it failed
        self.failed = False  # a lookup came back partial or failed
        self.limited = False  # the latest tool round hit a lookup limit
        self.keys = {}
        self.edits = []
        self.draft = False
        self.budget = self.currency = None
        self.summary = {}
        self.calls = 0
        self.enrichment = None

    def next_round(self):
        self.round += 1
        self.errors = []
        self.limited = False

    def batch(self, raw):
        if isinstance(raw, dict) and raw.get("edits"):
            # A new list replaces the earlier one, even when this request is then refused.
            self.proposal = None, "The change was not previewed because the request was refused."
        try:
            batch = Batch.model_validate(raw)
        except ValidationError as exc:
            return self.issue("Nothing ran. " + explain(exc, Batch), "Nothing ran. " + unsent(exc, Batch))
        if not (batch.calls or batch.edits or batch.draft):
            return self.issue("No runnable calls.")
        if self.calls + len(batch.calls) > 8:
            self.limited = True
            message = f"Travel job limit: 8 a turn, {8 - self.calls} left. None of these {len(batch.calls)} ran."
            self.skipped(message)
            return {"status": "invalid", "message": message}
        self.calls += len(batch.calls)
        self.draft |= batch.draft
        if batch.budget:
            self.budget, self.currency = batch.budget, batch.currency
        pending, sequence, jobs = {}, [], {}
        for_trip, planned = set(), []  # this batch's schedules that change the trip
        with ThreadPoolExecutor(max_workers=4) as pool:
            for call in batch.calls:
                try:
                    key, worker, job, ctx, source = prepare(call, self.tools, self.ctx, self.catalog)
                except (ValueError, KeyError, TypeError) as exc:
                    reason = None
                    if isinstance(exc, ValidationError):
                        schema = self.tools[call["tool"]][0]
                        detail = f"{call['tool']}: {explain(exc, schema)}"
                        reason = f"{call['tool']}: {unsent(exc, schema)}"
                    elif isinstance(exc, KeyError):
                        detail = (
                            "Use the visible result and item references: refs takes options such as r1.2 or shared "
                            "stops such as s1, source_ref takes a result of the same tool that holds those options, "
                            "reuse needs one, and a route or anchor reference must be a place or a stay."
                        )
                    elif isinstance(exc, TypeError):
                        detail, reason = str(exc), "A field has the wrong type."
                    else:
                        detail = str(exc)
                    sequence.append(self.issue(detail, reason))
                    continue
                if key not in pending and key not in self.keys:
                    existing = next(
                        (
                            ref
                            for ref, entry in reversed(self.catalog.entries.items())
                            if entry["key"] == key
                            and entry["data"]["status"] == "ok"
                            and (
                                datetime.now(timezone.utc) - datetime.fromisoformat(entry["at"])
                            ).total_seconds()
                            < 900
                        ),
                        None,
                    )
                    selections = getattr(job, "places", None)
                    if selections:
                        if (
                            self.enrichment is None
                            or job.action not in ("schedule", "revise")
                            or ctx.previous
                            or job.refs
                        ):
                            sequence.append(
                                self.issue(
                                    "Put every stop in places, without source_ref: 'r1.2' or 'Name | Area | r1.2' "
                                    "for an earlier card, 'Name | Area | w1' for a web result."
                                )
                            )
                            continue
                        from assistant.places import result

                        options, missed = self.enrichment.resolve(selections)
                        ctx.previous = result(
                            "partial" if missed else "ok",
                            "",
                            options,
                            facts={"unverified": missed},
                            attribution=True,
                        )
                        existing = None
                    if existing and not job.refresh:
                        self.keys[key] = existing
                    else:
                        pending[key] = job, source, pool.submit(copy_context().run, perform, worker, job, ctx)
                sequence.append(key)
                jobs[key] = job
                if getattr(job, "for_trip", False) and job.action in ("schedule", "revise"):
                    for_trip.add(key)
        results = []
        for key in sequence:
            if isinstance(key, dict):
                results.append(key)
                continue
            if key in self.keys:
                tracing.event(None, "Reused search", "reused", kind="cache")
            else:
                job, source, future = pending[key]
                try:
                    value = future.result()
                except Exception:
                    value = Result(
                        status="error", message="This lookup failed. Other results are still usable."
                    )
                order(value, job.sort)
                stamp = self.catalog.entries[source]["at"] if job.action == "reuse" and source else None
                if (
                    stamp
                    and (datetime.now(timezone.utc) - datetime.fromisoformat(stamp)).total_seconds() >= 900
                ):
                    for section in value.sections:
                        section.historical = True
                    value.message = "Earlier results. Recheck current availability. " + value.message
                self.keys[key] = self.catalog.add(job.tool, value, key, job.limit, stamp)
            ref = self.keys[key]
            if ref not in self.shown:
                self.shown.append(ref)
            if key in for_trip and ref not in planned:
                planned.append(ref)
            preview = self.catalog.preview(ref, 12 // len(sequence))
            tool, status = preview["tool"], preview["status"]
            self.failed |= status in ("error", "partial")
            self.track(jobs[key], status, self.catalog.read(ref).message)
            results.append(preview)
        if self.draft and any(self.catalog.entries[r]["tool"] in ("flights", "stays") for r in self.shown):
            from assistant.draft import assemble

            self.summary = assemble(self)
        left = {"travel_jobs": 8 - self.calls}
        if quota := search_batch.get():
            left["live_searches"] = quota.left
        report = {"results": results, "draft": self.summary, "left": left}
        if self.questions:
            report["open_questions"] = self.open_questions()
            report["next"] = OPEN  # sent only now, so a turn without a question reads the same instructions as ever
        if batch.edits or for_trip:
            from assistant.edits import NO_DAY, preview, previewed

            # Built now so the model can correct it. The turn's proposal is this same result.
            self.edits = self.placed(batch.edits) + [e for ref in planned for e in previewed(self.catalog, ref)]
            if self.edits:
                self.proposal = preview(self, self.shared, {*self.previous, *self.shown})
            else:
                note = "Nothing was scheduled, so there is no trip change."
                self.proposal = None, note if self.shared.get("saved") else NO_DAY
            proposal, note = self.proposal
            report["ready"] = bool(proposal)
            report["message"] = note  # also when ready: nothing is saved until the traveler applies it
            if proposal:
                report["changes"] = outline(proposal["changes"])
        return report

    def track(self, job, status, text):
        """Open, replace or close the question a tool asked."""

        def newest(*actions):
            # Only from an earlier round: the model has not seen what a sibling job in this one asked.
            found = [
                (q["round"], ident)
                for ident, q in self.questions.items()
                if q["round"] < self.round and q["tool"] == job.tool and q["action"] in actions
            ]
            return max(found)[1] if found else None

        if status == "needs_input":
            if any(q["text"] == text for q in self.questions.values()):
                return
            ident = newest(job.action)
            if ident is None:
                self.issued += 1
                ident = self.issued
            self.questions[ident] = dict(round=self.round, tool=job.tool, action=job.action, text=text)
        elif status != "error":
            self.questions.pop(newest(job.action, "reuse"), None)

    def open_questions(self):
        return {f"q{ident}": q["text"] for ident, q in self.questions.items()}

    def placed(self, edits):
        """An edit may name a place as a schedule does. A verified one becomes a result, with its card."""
        edits = [dict(e, option=named_ref(o) or o) if isinstance(o := e.get("option"), str) else e for e in edits]
        named = {e["option"] for e in edits if isinstance(e.get("option"), str) and "|" in e["option"]}
        if not named or not self.enrichment or not self.shared.get("saved"):
            return edits
        from assistant.places import result

        self.enrichment.resolve(sorted(named))  # one parallel lookup; each name below is then already known
        for name in named - set(self.keys):
            options, _ = self.enrichment.resolve([name])
            if options:
                self.keys[name] = self.catalog.add("itinerary", result("ok", "", options, attribution=True))
                self.shown.append(self.keys[name])
        return [dict(e, option=f"{self.keys[o]}.1") if (o := e.get("option")) in named & set(self.keys) else e for e in edits]

    def skipped(self, reason):
        tracing.event(None, "Request not run", "skipped", reason=reason)

    def issue(self, message, reason=None):
        self.skipped(reason or message)
        self.errors.append(message)
        return {"status": "invalid", "message": message}
