"""Language decisions belong to the model. Execution limits and tool contracts belong to Python."""
import json
import re
from time import monotonic, sleep

from config.model_errors import BAD_REQUESTS, RATE_LIMITS, insufficient_quota
from config.models import provider_name

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from core.objectives import Objective
from core import tracing, turn_limits
from core.prompts import SUPERVISOR, traveler_messages
from core.registry import MAX_BATCH, MAX_CALLS, result_budget
from core.state import Run

MAX_ROUNDS = 8
MAX_CONTEXT_CHARS = 24000
STOP = "I reached the planning limit. Please narrow the request or use Trip details."
EMPTY = "I couldn’t generate a reply. Please try again."
INVALID_TOOL = "I couldn't read a tool request. Please retry or use Trip details."
WRAP_UP = ("VOYAGER NOTE, not from the traveler: no more tool calls are possible for this message. Reply now with what the "
           "results above show and say plainly what is still open.")


def conversation(state, inventory=None, *, planner=False):
    summary = {"today": state["today"]}
    if state.get("traveler_intent"):
        summary["traveler_intent"] = tracing.SECRET.sub("[redacted]", state["traveler_intent"][:1200])
    trip = tracing.model_trip(tracing.fields(state.get("trip", {})))
    if trip:
        summary["trip"] = trip
    if planner and state.get("objective"):
        objective = Objective.model_validate(state["objective"])
        summary["objective"] = objective.public()
        if state.get("objective_progress"):
            summary["previous_progress"] = state["objective_progress"]
        if objective.source_turn and not any(m.id == objective.source_turn for m in state["messages"][-7:]):
            original = next((m for m in reversed(state["messages"]) if m.id == objective.source_turn), None)
            if original and isinstance(original.content, str):
                summary["original_request"] = tracing.SECRET.sub("[redacted]", original.content[:600])
    if planner:
        for key in ("last_requested", "pending"):
            if state.get(key):
                summary[key] = state[key]
    elif state.get("comparison_dates"):
        summary["last_compared_departures"] = state["comparison_dates"]
    if state.get("selected_flight_id"):
        summary["selected_flight"] = True
    if state.get("locked_hotel"):
        summary["selected_hotel"] = True
    if inventory:
        summary["datasets"] = tracing.clean(inventory)
    return traveler_messages(SUPERVISOR, state, summary)


def is_tool_rejection(exc) -> bool:
    body = exc.body if isinstance(exc.body, dict) else {}
    error = body.get("error", body)
    return isinstance(error, dict) and error.get("code") == "tool_use_failed"


def correction_hint(model, exc):
    """Use only local tool names, field names and descriptions, never Groq's text or generated values."""
    kwargs = getattr(model, "kwargs", None)
    if isinstance(kwargs, dict) and kwargs.get("tool_choice") == "none":
        return WRAP_UP  # nothing is wrong with the schema: no call was allowed at all
    hint = "Tool request rejected before execution. Check the schema and omit unknown arguments."
    error = exc.body.get("error", exc.body)
    detail = error.get("message")
    if isinstance(detail, str) and isinstance(kwargs, dict):
        if "not in request.tools" in detail:
            names = ", ".join(tool["function"]["name"] for tool in kwargs.get("tools") or [])
            return f"Tool request rejected before execution: no function has that name. The only functions are: {names}."
        for tool in kwargs.get("tools") or []:
            spec = tool["function"]
            if f"tool {spec['name']} " not in detail:
                continue
            params = spec["parameters"]
            required, missing = params.get("required", []), detail.partition("missing propert")[2]
            for field, schema in params.get("properties", {}).items():
                if re.search(rf"`/{field}[`/]", detail) or field in required and re.search(rf"\b{field}\b", missing):
                    action = "Correct" if field in required else "Omit or correct"
                    return f"{hint} {action} {spec['name']}.{field}. {schema.get('description', '')}".rstrip()
    return hint


def invoke_model(model, messages):
    """Correct a rejected tool request once, without executing raw provider output."""
    try:
        return turn_limits.request(model, messages)
    except BAD_REQUESTS as exc:
        if not is_tool_rejection(exc):
            raise
        # Provider diagnostics can include generated arguments or untrusted text.
        # Keep them out of the conversation, inspector and retry prompt.
        hint = correction_hint(model, exc)
        corrected = list(messages)
        if corrected and isinstance(corrected[0], SystemMessage):
            corrected[0] = SystemMessage(content=corrected[0].content + "\n" + hint)
        else:
            corrected.insert(0, SystemMessage(content=hint))
        with tracing.step(None, "Correct rejected tool request"):
            return turn_limits.request(model, corrected)


def model_messages(messages):
    """Keep the latest tool batch intact. Summarize redundant or oversized earlier pages."""
    last_request = next((i for i in reversed(range(len(messages))) if isinstance(messages[i], AIMessage)), -1)
    compact = list(messages)
    remaining = result_budget()
    seen = set()
    for i in reversed(range(len(messages))):
        msg = messages[i]
        if not isinstance(msg, ToolMessage) or not isinstance(msg.content, str):
            continue
        try:
            report = json.loads(msg.content)
        except ValueError:
            continue
        data = report.get("data") if isinstance(report, dict) else None
        if not isinstance(data, dict):
            continue
        services = data.get("services")
        pages = [v.get("data") for v in services.values() if isinstance(v, dict)] if isinstance(services, dict) else [data]
        changed = False
        for page in pages:
            if not isinstance(page, dict) or not page.get("dataset_id") or not page.get("rows"):
                continue
            key = json.dumps(page, ensure_ascii=False, separators=(",", ":"))
            if i < last_request and (key in seen or len(key) > remaining):
                for name in ("columns", "rows", "shared_by_preview_rows"):
                    page.pop(name, None)
                page["preview"] = "Repeated below" if key in seen else "Use query_results to reopen this page"
                changed = True
            else:
                seen.add(key)
                remaining -= len(key)
        if changed:
            compact[i] = msg.model_copy(update={"content": json.dumps(report, ensure_ascii=False, separators=(",", ":"))})
    return compact


def context_size(messages):
    return sum(len(str(m.content)) + len(str(getattr(m, "tool_calls", []))) for m in messages)


def recover_empty(model, messages, message, output):
    """Retry one blank decision per assistant turn, keeping completed tool reports intact."""
    limits = turn_limits.current.get()
    if (not limits or not limits.retry_empty or message.tool_calls or message.invalid_tool_calls
            or message.text.strip() or message.additional_kwargs.get("refusal")
            or message.response_metadata.get("finish_reason") in {"content_filter", "safety"}):
        return message
    limits.retry_empty = False
    hint = ("Return a visible reply or a valid tool call. If an essential input is missing, "
            "ask only for that detail. Use any results already provided.")
    retry = list(messages)
    if retry and isinstance(retry[0], SystemMessage):
        retry[0] = SystemMessage(content=retry[0].content + "\n" + hint)
    else:
        retry.insert(0, SystemMessage(content=hint))
    # Keep the initial token count if the retry fails. Never log raw model output.
    usage = message.usage_metadata or {}
    output.update(tokens=usage.get("total_tokens"), input_tokens=usage.get("input_tokens"),
                  output_tokens=usage.get("output_tokens"), retried_empty=True)
    with tracing.step(None, "Retry empty response"):
        return turn_limits.request(model, retry)


def decide(model, run: Run, *, title="Supervisor", structured=False, closing=None, final=False):
    """One model step. On the last one, `closing` (the model without tool use) answers from what was found.
    `final` makes this the last step before the round and call limits are reached."""
    number = run.get("rounds", 0) + 1
    messages = model_messages(run["messages"])
    last = closing is not None and (final or number >= MAX_ROUNDS or run.get("calls", 0) >= MAX_CALLS)
    if last:
        model, messages = closing, [*messages, HumanMessage(content=WRAP_UP)]
    if context_size(messages) > MAX_CONTEXT_CHARS:
        return {"answer": STOP}
    with tracing.step(f"model-{number}", title, kind="model", model_provider=provider_name(), round=number) as output:
        try:
            message = invoke_model(model, messages)
        except RATE_LIMITS as exc:
            if insufficient_quota(exc):
                raise
            # Retry the pending model round only. Replaying the turn could repeat provider work.
            try:
                wait = float(exc.response.headers.get("Retry-After", "0"))
            except ValueError:
                wait = 0
            context = run.get("context")
            if not context or not 0 < wait <= 45 or monotonic() - context.started + wait + 1 > 65:
                raise
            with tracing.step(None, f"Waiting for {provider_name()} quota", seconds=wait):
                limits = turn_limits.current.get()
                if limits:
                    limits.cooldown(wait + 1)
                    if not limits.retry_lock.acquire(timeout=limits.remaining()):
                        raise TimeoutError("Model retry deadline")
                    try:
                        message = invoke_model(model, messages)
                    finally:
                        limits.retry_lock.release()
                else:
                    sleep(wait + 1)
                    message = invoke_model(model, messages)
        message = recover_empty(model, messages, message, output)
        usage = message.usage_metadata or {}
        for field, key in (("tokens", "total_tokens"), ("input_tokens", "input_tokens"), ("output_tokens", "output_tokens")):
            if key in usage:
                output[field] = (output.get(field) or 0) + usage[key]
        output["requested_calls"] = len(message.tool_calls)
        if message.invalid_tool_calls:
            output.update(status="failed", reason="Invalid tool request")
            return {"answer": INVALID_TOOL}
        calls = message.tool_calls
        if not calls:
            text = message.text.strip()
            if not text:
                output.update(status="failed", reason="Empty model response")
                return {"answer": EMPTY}
            output["decision"] = "Structured decision" if structured else "Reply"
            return {"draft" if structured else "answer": text, "rounds": number}
        ids = [call.get("id") for call in calls]
        if (last or number >= MAX_ROUNDS or len(calls) > MAX_BATCH or run.get("calls", 0) + len(calls) > MAX_CALLS
                or not all(ids) or len(set(ids)) != len(ids)):
            output.update(status="failed", reason="Call limit or invalid identifiers")
            if closing is None or last:
                return {"answer":STOP}
            return decide(model, {**run, "rounds": MAX_ROUNDS - 1}, title=title, structured=structured, closing=closing)
        output["decision"] = "Call tools"
        # Forward only the tool protocol. Discard provider-specific metadata and reasoning.
        request = AIMessage(content="", tool_calls=calls)
        return {"messages":[*run["messages"], request], "rounds":number, "calls":run.get("calls", 0)+len(calls)}
