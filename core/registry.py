"""Typed, allowlisted native tool calls. No production tools are registered implicitly."""
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass
from typing import Callable

from langchain_core.messages import ToolMessage
from pydantic import BaseModel, ValidationError

from core import tracing
from core.state import Context

MAX_CALLS = 12
MAX_BATCH = 4
MAX_RESULT_CHARS = 2400


def result_budget():
    """Keep model-facing pages below the overall 24k turn guard."""
    try:
        return min(16000, max(1200, int(os.getenv("TOOL_RESULT_CHARS", "8000"))))
    except ValueError:
        return 8000


def compact_schema(schema):
    """Strip display metadata without changing which inputs Python accepts."""
    if isinstance(schema, list):
        return [compact_schema(x) for x in schema]
    if not isinstance(schema, dict):
        return schema
    data = {}
    for key, value in schema.items():
        if key in {"properties", "$defs"}:
            data[key] = {k: compact_schema(v) for k, v in value.items()}
        elif key != "title" and not (key == "default" and value is None):
            data[key] = compact_schema(value)
    return data


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    arguments: type[BaseModel]
    result: type[BaseModel]
    handler: Callable[[BaseModel, Context], BaseModel]
    trace_fields: tuple[str, ...] = ()
    parallel_safe: bool = False
    needs_results: bool = False

    def definition(self):
        schema = compact_schema(self.arguments.model_json_schema())
        schema["additionalProperties"] = False
        return {"type": "function", "function": {
            "name": self.name, "description": self.description, "parameters": schema}}

    def preview(self, data):
        if "requests" in self.trace_fields and isinstance(data.get("requests"), list):
            return {"refresh": data.get("refresh"), "requests": [tracing.clean({k: v for k, v in req.items() if k != "child_ages"})
                                 for req in data["requests"]]}
        return {k: data[k] for k in self.trace_fields if k in data and (
            isinstance(data[k], (str, int, float, bool)) or (k in ("services", "exclude", "dataset_id", "departure_dates") and isinstance(data[k], list)))}


class Registry:
    always_answers = False  # True: the last model step loses its tools and must reply from what was found.

    def __init__(self, tools=()):
        self._tools = {}
        for tool in tools:
            if not re.fullmatch("[a-z][a-z0-9_]{0,63}", tool.name) or tool.name in self._tools:
                raise ValueError("Invalid or duplicate tool name")
            self._tools[tool.name] = tool

    @property
    def definitions(self):
        return self.definitions_for(has_results=True)

    def select(self, *names):
        return [self._tools[name] for name in names]

    def definitions_for(self, *, has_results):
        return [tool.definition() for tool in self._tools.values() if has_results or not tool.needs_results]

    def validate(self, name, arguments):
        """Validate a planned call before any part of the plan can spend provider quota."""
        tool = self._tools.get(name)
        if not tool:
            raise ValueError("Unknown capability")
        return tool.arguments.model_validate(arguments, strict=True, extra="forbid")

    def execute(self, calls, context, cache, round_number, offset=0):
        """Validate the whole batch, execute independent reads concurrently and preserve call order."""
        travel = getattr(context, "travel", None)
        # A write separates independent batches. Recompute the cache key after each write.
        if travel and len(calls) > 1:
            groups = []
            for i, call in enumerate(calls):
                spec = self._tools.get(call["name"])
                parallel = bool(spec and spec.parallel_safe)
                if parallel and groups and groups[-1][1]:
                    groups[-1][2].append(call)
                else:
                    groups.append((i, parallel, [call]))
            if len(groups) > 1:
                replies = []
                for i, _, group in groups:
                    batch, cache = self.execute(group, context, cache, round_number, offset+i)
                    replies.extend(batch)
                return replies, cache
        pending, replies, seen = {}, [], dict(cache)
        for index, call in enumerate(calls):
            node = f"tool-{round_number}-{offset + index}"
            spec = self._tools.get(call["name"])
            key = None
            issue = None
            if spec:
                try:
                    args = self.validate(call["name"], call["args"])
                    values = args.model_dump(mode="json")
                    key = spec.name + ":" + json.dumps(values, sort_keys=True, ensure_ascii=False)
                    if travel:
                        key = f"{travel.revision}:{key}"
                except ValidationError as exc:
                    if hasattr(travel, "record"):
                        first = exc.errors(include_input=False, include_url=False, include_context=False)[0]
                        path = ".".join(map(str, first["loc"]))
                        issue = f"Check {path} ({first['type']}). Nothing ran or was saved. Resend the complete call."
                        if first["type"] == "extra_forbidden":  # Name the valid fields, never the model's invented one.
                            issue = ("Invalid arguments: one field does not exist. Nothing ran or was saved. Resend the complete "
                                     "call with only these fields: " + ", ".join(spec.arguments.model_fields) + ".") if len(first["loc"]) == 1 else None
            if key is None:
                error = issue or ("Invalid arguments. Check the tool schema." if spec else "Unavailable tool.")
                tracing.event(node, spec.name if spec else "Unknown tool", "failed", kind="tool", reason=error)
                replies.append((call["id"], None, error))
            else:
                if key in seen or key in pending:
                    tracing.event(node, spec.name, "reused", kind="cache", reason="Identical call in this turn")
                else:
                    pending[key] = (spec, args, node)
                replies.append((call["id"], key, None))

        parallel = len(pending) > 1 and all(item[0].parallel_safe for item in pending.values())

        def invoke(item):
            spec, args, node = item
            with tracing.step(node, spec.name, kind="tool", batch=round_number if parallel else None,
                              arguments=spec.preview(args.model_dump())) as output:
                try:
                    value = spec.handler(args, context)
                    result = spec.result.model_validate(value, strict=True, extra="forbid")
                    data = result.model_dump_json(exclude_none=True)
                    payload = getattr(result, "data", None)
                    paged = isinstance(payload, dict) and ("rows" in payload or "groups" in payload or isinstance(payload.get("services"), dict) or "fare_comparisons" in payload)
                    if len(data) > (result_budget() if paged else MAX_RESULT_CHARS):
                        output.update(status="failed", reason="Response too large")
                        return '{"error":"Request a smaller result set."}'
                    output["result"] = spec.preview(result.model_dump())
                    if hasattr(travel, "record") and isinstance(payload, dict):
                        if payload.get("dataset_id"):
                            output["result"]["dataset_id"] = payload["dataset_id"]
                        if isinstance(payload.get("services"), dict):
                            output["result"]["datasets"] = [
                                {"id": p.get("data", {}).get("dataset_id"), "count": p.get("count"),
                                 "status": p.get("status")} for p in payload["services"].values()]
                    status = getattr(result, "status", None)
                    if status in ("error", "needs_input"):
                        output["status"] = "failed" if status == "error" else "clarify"
                    elif status == "partial":
                        output["status"] = "partial"
                    return data
                except Exception:
                    output.update(status="failed", reason="Tool execution failed")
                    return '{"error":"Tool failed. Do not assume any results."}'

        if parallel:
            with ThreadPoolExecutor(max_workers=MAX_BATCH) as executor:
                jobs = {key: executor.submit(copy_context().run, invoke, item) for key, item in pending.items()}
                seen.update({key: job.result() for key, job in jobs.items()})
        else:
            for key, item in pending.items():
                seen[key] = invoke(item)
        messages = [ToolMessage(content=seen[key] if key else json.dumps({"error": error}), tool_call_id=ident)
                    for ident, key, error in replies]
        if hasattr(travel, "record"):
            for call, message in zip(calls, messages):
                if call["name"] in self._tools:
                    travel.record(call["name"], message.content)
        return messages, seen
