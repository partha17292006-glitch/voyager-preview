"""One structured decision, local execution, then evidence-based advice with one optional refinement."""
import json
from datetime import date
from difflib import SequenceMatcher
from typing import Literal

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agents.date_resolver import local_dates
from agents.routes import AIRPORTS, city_key
from config.models import provider_name
from core import tracing
from core.execution import ExecutionPlan, Executor, Review, compile_tasks
from core.objectives import progress, receipt
from core.prompts import PLANNER, REASONER
from core.registry import MAX_CALLS, compact_schema, result_budget
from core.supervisor import decide
from schemas.planner import DateField, DateInstruction, Trip, TripChanges


EXPLICIT = ("cabin", "trip_type", "nonstop")
ROUTE_FIELDS = {"origin": "departure_airport", "destination": "arrival_airport"}
TIME_KEYS = {"days", "nights", "departure_date", "return_date", "check_in_date", "check_out_date", "relative_dates"}


class TimeFact(BaseModel):
    model_config = ConfigDict(extra="forbid")
    phrase: str = Field(description="Exact words describing one time fact, copied from the latest message.")
    role: DateField
    value: int | None = None
    unit: Literal["days", "weeks", "months", "monday", "tuesday", "wednesday",
                  "thursday", "friday", "saturday", "sunday"] | None = None
    reference: Literal["today", "departure_date", "return_date", "check_in_date", "check_out_date"] | None = None
    iso_date: str | None = Field(None, description="Only for a stated absolute calendar date.")


def source_span(phrase, prompt):
    """Allow spelling normalization inside a quote without accepting changed numbers."""
    def tokens(text):
        return [w.strip(".,?!:;()[]") for w in text.casefold().split()]
    words = tokens(prompt)
    match = tokens(phrase)
    if not match:
        return None
    for i in range(len(words) - len(match) + 1):
        span = words[i:i + len(match)]
        if all(a == b or (a.isalpha() and b.isalpha() and min(len(a), len(b)) >= 4
                          and SequenceMatcher(None, a, b).ratio() >= .88)
               for a, b in zip(match, span)):
            return " ".join(span)
    return None


def time_edits(items, prompt, duration=None, *, saved=None, prior=()):
    """One source phrase can establish one calendar fact. All derived dates stay in Python."""
    changes, rules, phrases = {}, [], set()
    if not isinstance(items, list) or len(items) > 6:
        raise ValueError("Supply up to six distinct time facts.")
    facts = [TimeFact.model_validate(item, strict=True) for item in items]
    # A single-date search cannot safely choose one of several alternatives.
    # Discard old echoes before testing for conflicting current instructions.
    current = []
    for fact in facts:
        phrase = source_span(fact.phrase, prompt)
        if not phrase:
            # Earlier wording can identify an echo, never authorize an edit. Replaying
            # an old relative offset against today's clock would move the trip.
            existing = (saved or {}).get(fact.role)
            if existing and fact.iso_date in (None, existing) and (
                    fact.iso_date == existing or fact.phrase.strip() == existing
                    or any(source_span(fact.phrase, text) for text in prior)):
                continue
            changes.setdefault("question", f"What {fact.role.replace('_', ' ')} should I use?")
            continue
        current.append((fact, phrase))
    for fact, phrase in current:
        if sum(other.role == fact.role for other, _ in current) > 1:
            label = fact.role.replace("_", " ")
            changes["question"] = f"I can search one {label} at a time. Which date should I check first?"
            continue
        # A verbatim ISO date is already a calendar value. A model may return a
        # different calculated value alongside that quote.
        try:
            literal = date.fromisoformat(phrase)
        except ValueError:
            literal = None
        if duration and fact.role in ("return_date", "check_out_date") and fact.reference in ("departure_date", "check_in_date"):
            # A length reused as an elapsed offset invents an extra day. Preserve a separately
            # stated return, even when the two numbers happen to agree.
            length = source_span(duration.get("phrase", ""), prompt)
            if (length and (length == phrase or phrase.startswith(length + " ") or length.startswith(phrase + " "))
                    and fact.value == duration["value"]
                    and fact.unit == duration["unit"]):
                continue
        if phrase in phrases:
            raise ValueError("Use each time expression only once.")
        phrases.add(phrase)
        target = fact.role
        # The supervisor locates the phrase. A complete, unambiguous calendar phrase can
        # supply an omitted anchor or unit without regenerating the rest of the plan.
        section = {"departure_date": "flight", "check_in_date": "hotel"}.get(target)
        local = local_dates(phrase, {}, [section]) if section and not fact.reference else []
        if literal and literal.isoformat() == phrase:
            changes[target] = phrase
        elif (len(local) == 1 and fact.value in (None, local[0].value) and fact.unit in (None, local[0].unit)):
            rules.append(local[0])
        elif fact.iso_date and fact.value is None and not fact.unit:
            changes[target] = fact.iso_date
        else:
            if fact.value is None or not fact.unit or not fact.reference:
                changes.setdefault("question", f"What exact {target.replace('_', ' ')} should I use?")
                continue
            rules.append(DateInstruction(target=target, unit=fact.unit, value=fact.value, reference=fact.reference))
    return {**changes, "relative_dates": rules}


def plan_format(model=ExecutionPlan, *, strict=True):
    """Closed provider schema. Null means unchanged, and Python checks all business constraints."""
    schema = compact_schema(convert_to_openai_tool(model))["function"]["parameters"]
    if model is ExecutionPlan:
        fields = schema["properties"]
        fields["clear"] = {"type": "array", "items": {"type": "string", "enum": sorted(TripChanges.model_fields)},
                           "description": "Only fields the traveler wants removed without replacement. Setting a new value replaces the old one."}
        for place, airport in ROUTE_FIELDS.items():
            fields.pop(airport)
            fields[place]["description"] = "City, region or explicit IATA code as written by the traveler. Never infer a code."
        for name in TIME_KEYS:
            fields.pop(name)
        fields["duration"] = {"type": "object", "description": "How long the trip or stay lasts, in the stated unit. Python derives the end.",
                              "properties": {"phrase": {"type": "string", "description": "Exact words giving the length."},
                                             "value": {"type": "integer"},
                                             "unit": {"type": "string", "enum": ["days", "weeks", "nights"]}},
                              "required": ["phrase", "value", "unit"]}
        fields["time_facts"] = {"type": "array", "items": compact_schema(TimeFact.model_json_schema()),
            "description": "One date per role. For alternatives explain the single-date search limit and ask which to check first. Never derive the end from duration."}
        first = ("objective", "origin", "destination", "duration", "time_facts")
        schema["properties"] = {**{k: fields[k] for k in first}, **fields}
        fields = schema["properties"]
        fields["tasks"]["description"] = "Optional extra analysis only. Search, scheduling and presentation are automatic."
        fields["tasks"]["items"]["properties"]["tool"]["enum"].remove("search_travel")
        for name in EXPLICIT:
            value = fields[name]["anyOf"][0]
            schema["properties"][name] = {
                "type": "object", "description": "Only when explicitly specified. Quote the traveler's exact words.",
                "properties": {"value": value, "verbatim_request": {"type": "string"}},
                "required": ["value", "verbatim_request"]}
    # Tool-specific arguments have different schemas. Decode and validate against the registry
    # before execution, without embedding eleven more schemas on every planner call.
    schema["properties"]["tasks"]["items"]["properties"]["arguments"] = {
        "type": "string", "description": "Tool arguments encoded as a JSON object string."}

    def close(node):
        for key in ("default", "minLength", "maxLength", "pattern", "maximum", "minimum", "minItems", "maxItems"):
            node.pop(key, None)
        if "const" in node:
            node["enum"] = [node.pop("const")]
        if "items" in node:
            close(node["items"])
        for part in node.get("anyOf", []):
            close(part)
        if "properties" in node:
            for field in node["properties"].values():
                close(field)
            node["additionalProperties"] = False
            if strict:
                node["required"] = list(node["properties"])

    for name, field in schema["properties"].items():
        if name != "objective" and not any(v.get("type") == "null" for v in field.get("anyOf", [])):
            schema["properties"][name] = {"anyOf": [field, {"type": "null"}]}
    close(schema)
    name = "execution_plan" if model is ExecutionPlan else "review"
    return {"type": "json_schema", "json_schema": {"name": name, "strict": strict, "schema": schema}}


def unpack_route(data, prompt):
    """Each endpoint has one source. Only a literal traveler-supplied code can pin a gateway."""
    for place, airport in ROUTE_FIELDS.items():
        location = data.get(place)
        if (isinstance(location, str) and location.upper() in AIRPORTS
                and not city_key(location) and source_span(location, prompt)):
            location = data[place] = location.upper()
        # Accept the earlier wire format during migration without trusting inferred overrides.
        override = data.pop(airport, None)
        code = override.get("value") if isinstance(override, dict) else override
        if not code and isinstance(location, str) and location.isupper() and len(location) == 3:
            code = data.pop(place)
        if not code:
            continue
        is_code = isinstance(code, str) and len(code) == 3 and code.isascii() and code.isalpha()
        same_name = is_code and isinstance(location, str) and location.casefold() == code.casefold()
        if is_code and source_span(code, prompt) and (not same_name or location.isupper()):
            data[airport] = code.upper()
            if location == code:
                data[place] = code.upper()
        else:
            tracing.event(None, "Airport override", "skipped", kind="preflight",
                          field=airport, reason="Use the location instead of an unconfirmed airport code.")


def scope_edits(data, prompt):
    """Separate read-only requests from writes before interpreting any proposed field edits."""
    if data.get("objective") in ("answer", "inspect"):
        for key in set(TripChanges.model_fields) | TIME_KEYS | {"duration", "time_facts", "mandatory_amenities", "clear"}:
            data.pop(key, None)
        return
    clear = data.get("clear", [])
    if not isinstance(clear, list) or not all(isinstance(key, str) for key in clear):
        raise ValueError("Use a list of trip fields to clear.")
    if set(clear) - TripChanges.model_fields.keys():
        raise ValueError("Remove unknown clear entries. Replacing a value only requires setting its field.")
    # A directly quoted replacement already removes the old value. Other
    # conflicting instructions still need clarification before any edit.
    if clear:
        data["clear"] = [key for key in clear if not (
            isinstance(data.get(key), str) and source_span(data[key], prompt))]


def parse_decision(response, model, prompt="", *, trip=None, prior=()):
    try:
        data = json.loads(response.get("draft", ""))
        if not isinstance(data, dict):
            raise ValueError("Submit a single plan object.")
        data = {k: v for k, v in data.items() if v is not None}
        if model is ExecutionPlan:
            scope_edits(data, prompt)
            saved = trip.model_dump(mode="json", exclude_none=True) if trip and not data.get("new_trip") else {}
            for key in data.get("clear", []):
                saved.pop(key, None)
            for key in TIME_KEYS & data.keys():
                if (key in saved and data[key] == saved[key]) or (key == "relative_dates" and data[key] == []):
                    del data[key]
                else:
                    raise ValueError("Use time_facts for calendar information.")
            duration = data.pop("duration", None)
            if duration is not None:
                if (not isinstance(duration, dict) or duration.get("unit") not in ("days", "weeks", "nights")
                        or type(duration.get("value")) is not int or not isinstance(duration.get("phrase", ""), str)):
                    raise ValueError("Use a duration with a number and its original unit.")
                key = "nights" if duration["unit"] == "nights" else "days"
                value = duration["value"] * (7 if duration["unit"] == "weeks" else 1)
                if value != saved.get(key):
                    if saved.get(key) and not source_span(duration["phrase"], prompt):
                        data["question"] = f"How many {key} should I plan for?"
                    else:
                        data[key] = value
            data.update(time_edits(data.pop("time_facts", []), prompt, duration, saved=saved, prior=prior))
            unpack_route(data, prompt)
            for key in EXPLICIT:
                if key not in data:
                    continue
                item = data[key]
                quote = item.get("verbatim_request") if isinstance(item, dict) else None
                if not isinstance(quote, str) or not quote.strip() or quote not in prompt or "value" not in item:
                    if (isinstance(item, dict) and key in saved and type(item.get("value")) is type(saved[key])
                            and item["value"] == saved[key]):
                        del data[key]
                        continue
                    raise ValueError(f"Omit {key} unless the traveler explicitly requested it.")
                data[key] = item["value"]
        return model.model_validate(data, strict=True)
    except json.JSONDecodeError as exc:
        raise ValueError("Submit a valid JSON object.") from exc
    except ValidationError as exc:
        error = exc.errors()[0]
        field = error["loc"][0] if error["loc"] else None
        if field in model.model_fields:
            raise ValueError(f"Correct the type or value of {field}.") from exc
        raise ValueError("Use one JSON object with only allowed top-level keys.") from exc


def recommendation(session, review):
    """Only reference positions the user can see. Review prose cannot create planning facts."""
    if not session.active:
        return review.answer or ""
    bundle = session.presented_comparison
    if bundle and bundle.plans:
        position = review.recommended_plan
        if position and position <= len(bundle.plans):
            plan = bundle.plans[position - 1]
            return f"I recommend the {plan.label} plan. {plan.reason}"
        return ""
    picks = []
    for name, position in (("flight", review.recommended_flight), ("hotel", review.recommended_hotel)):
        card = session.cards.get(name)
        if name == "flight" and session.trip.lowest_fare and card:
            priced = [(o.price, i) for i, o in enumerate(card.options, 1) if o.price is not None]
            if priced:
                position = min(priced)[1]
        if position and card and position <= len(card.options):
            picks.append(f"{name} {position} ({card.options[position - 1].title})")
    return "I'd start with " + " and ".join(picks) + "." if picks else ""


def trace_plan(tasks, phase):
    labels = {task.id: str(i) for i, task in enumerate(tasks, 1)}
    steps = [dict(step=labels[t.id], operation=t.tool, after=[labels[d] for d in t.depends_on])
             for t in tasks]
    tracing.event(None, phase, "done", kind="plan", tasks=steps, count=len(tasks))


def evidence(executor):
    """Include compact results within a single budget, preserving every operation's status."""
    session = executor.travel
    packet = {"results": []}
    if session.active and session.objective:
        packet["objective"] = session.objective.public()
        packet["progress"] = progress(session).public()
        packet["displayed"] = {key: [o.title[:48] for o in card.options[:5]]
                               for key, card in session.cards.items() if card.options}
        if session.presented_comparison:
            packet["displayed"]["plans"] = [p.label for p in session.presented_comparison.plans]
    for tool, report in executor.reports:
        row = {"operation": tool, "status": report.get("status", "error"), "count": report.get("count", 0)}
        if report.get("message"):
            row["message"] = report["message"][:160]
        packet["results"].append(row)
    def encode():
        return json.dumps(packet, ensure_ascii=False, separators=(",", ":"))
    # Prefer derived comparisons and queries over older raw pages. Never cut JSON in the middle.
    for row, (tool, report) in reversed(list(zip(packet["results"], executor.reports))):
        data = report.get("data")
        if not data or tool == "present_results":
            continue
        row["data"] = data
        if len(encode()) > result_budget():
            del row["data"]
            # Keep a small sample from each service even if the combined preview was at the limit.
            pages = data.get("services", {tool: report})
            row["sample"] = {k: {**{field: r["data"][field] for field in ("columns", "currency", "shared_by_preview_rows")
                                    if field in r["data"]}, "rows": r["data"]["rows"][:2]}
                             for k, r in pages.items() if isinstance(r, dict) and r.get("data", {}).get("rows")}
            if not row["sample"] or len(encode()) > result_budget():
                del row["sample"]
    if len(encode()) > result_budget():
        for row in packet["results"]:
            row.pop("message", None)
    if len(encode()) > result_budget():
        packet.pop("displayed", None)
    if len(encode()) > result_budget():
        packet["results"] = [[row["operation"], row["status"]] for row in packet["results"]]
    return encode()


class Planner:
    def __init__(self, model, registry):
        self.registry = registry
        strict = provider_name() == "OpenAI"
        self.planner = model.bind(response_format=plan_format(strict=strict))
        self.reviewer = model.bind(response_format=plan_format(Review, strict=strict))

    def invoke(self, run):
        executor = Executor(self.registry, run["context"])
        session = executor.travel
        background = run["messages"][1:]
        # Only use the same bounded, trip-scoped traveler history the planner saw.
        context = json.loads(background[0].content) if background[0].name == "trip_context" else {}
        prior = [row["text"] for row in context.get("recent_conversation", []) if row["role"] == "human"]
        if context.get("original_request"):
            prior.append(context["original_request"])
        request = [SystemMessage(content=PLANNER), *background]
        for attempt in range(2):
            response = decide(self.planner, {**run, "messages": request, "rounds": attempt},
                              title="Plan request" if not attempt else "Correct plan", structured=True)
            if response.get("answer"):
                return response
            try:
                plan = parse_decision(response, ExecutionPlan, background[-1].content, trip=session.trip, prior=prior)
                edit, tasks = executor.prepare(plan, background[-1].content)
                break
            except ValueError as exc:
                tracing.event(None, "Validate plan", "clarify", kind="preflight", reason=str(exc))
                if attempt:
                    return {"answer": "I couldn't validate the request. I haven't changed any trip details."}
                request = [*request, HumanMessage(name="plan_validation", content=json.dumps({
                    "problem": str(exc), "previous_plan": response.get("draft", "")[:3000],
                    "instruction": "Return the full corrected plan, preserving the other supported facts."}))]

        if tasks:
            trace_plan(tasks, "Execution plan")
        early = executor.apply(plan, edit)
        if early:
            return {"answer": early}
        executor.run(tasks)
        if (plan.objective == "inspect" and len(tasks) == 1 and tasks[0].tool == "retrieve_memory"
                and tasks[0].arguments.get("section") == "trip" and session.trip == Trip()
                and not session.saved and not session.objective):
            return {"answer": "There are no saved trip details in this chat yet."}
        executor.present(plan)
        if session.active:
            check = progress(session)
            if executor.blocked or check.needs_input or not check.evidence:
                return self.finish(session, executor.blocked or "")
        for review in range(2 - attempt):
            history = [SystemMessage(content=REASONER), *background,
                       HumanMessage(content=evidence(executor), name="verified_results")]
            allow_more = not review and not attempt and executor.used < MAX_CALLS
            result = decide(self.reviewer,
                            {**run, "messages": history, "rounds": attempt + review + 1},
                            title="Review results" if not review else "Summarize results", structured=True)
            try:
                extra = parse_decision(result, Review)
                if not allow_more or not extra.tasks:
                    return self.finish(session, recommendation(session, extra))
                tasks = compile_tasks(extra.tasks, self.registry, remaining=MAX_CALLS - executor.used)
            except ValueError as exc:
                tracing.event(None, "Validate refinement", "skipped", kind="preflight", reason=str(exc))
                break
            trace_plan(tasks, "Refine plan")
            executor.run(tasks)
        return self.finish(session, "")

    @staticmethod
    def finish(session, advice):
        if not session.active:
            return {"answer": advice or "I couldn't finish reviewing the saved results."}
        check = progress(session)
        session.completion = check.public()
        check.trace(session.objective)
        summary = receipt(session, check)
        if "flight" in check.displayed:
            direction = "round-trip" if session.trip.trip_type == "round_trip" else "one-way"
            summary = f"Flight prices are for {direction} travel. {summary}"
        if check.status != "complete":
            return {"answer": summary or advice}
        return {"answer": " ".join(part for part in (summary, advice) if part)}
