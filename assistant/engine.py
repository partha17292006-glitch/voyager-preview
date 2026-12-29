"""One assistant, at most two lookup rounds. Reuse the existing supervisor and workflow protocol."""

import json
from datetime import date
from time import monotonic

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from assistant.catalog import Catalog, grounded
from assistant.context import active
from assistant.contracts import Inputs
from assistant.dispatch import Turn, handlers
from assistant.enrichment import Enrichment
from assistant.places import result as activity_result
from assistant.prompt import definition, instructions, web_definition
from assistant.web_search import Research, enabled
from config.model_errors import CONNECTION_ERRORS, STATUS_ERRORS
from core import tracing, turn_limits
from core.capacity import ModelBudgetExceeded, setting
from core.chat import dialogue
from core.state import Context
from core.supervisor import decide, EMPTY, INVALID_TOOL, STOP
from providers.provider import search_batch, SearchBatch
from schemas.planner import ChatResponse


def compact(value):
    return json.dumps(value, ensure_ascii=False, default=str, separators=(",", ":"))


def tool_text(report):
    for result in report.get("results", []):
        if len(compact(report)) > 5200:
            result["options"] = {
                k: {
                    key: v[key]
                    for key in ("title", "modes", "price", "minutes", "rating", "stops")
                    if key in v
                }
                for k, v in result.get("options", {}).items()
            }
            result.pop("days", None)
    if len(compact(report)) > 6400:
        for result in report.get("results", []):
            result.pop("facts", None)
    return compact(report)


class Supervisor:
    def __init__(self, model, tools=None):
        self.tools = tools if tools is not None else handlers()
        self.web = enabled()
        self.instructions = instructions(self.tools, web=self.web)
        self.bound = model.bind_tools([definition(self.tools)] + ([web_definition()] if self.web else []))
        self.plain = model

    def answer(self, turn, context, messages, research):
        for index in range(3):
            result = decide(
                self.plain if index == 2 else self.bound,
                {"rounds": index, "messages": messages, "context": context},
            )
            if result.get("answer"):
                return result["answer"]
            if index == 2:
                break
            messages = result["messages"]
            calls = messages[-1].tool_calls
            # Reuse research in card lookups even if the model listed assist first.
            reports = {
                c["id"]: research.run(c["args"]) for c in calls if self.web and c["name"] == "web_search"
            }
            for call in calls:
                if call["name"] == "assist":
                    report = turn.batch(call["args"])
                elif call["id"] in reports:
                    report = reports[call["id"]]
                    if index == 0:
                        report["next_step"] = (
                            "One tool round remains. For a requested schedule, use assist now with "
                            "itinerary.schedule and selected places. For recommendations, answer with "
                            "[Name | Area | w1] for each supported place."
                        )
                else:
                    report = turn.issue("Use an available tool.")
                messages.append(ToolMessage(content=tool_text(report), tool_call_id=call["id"]))
        return STOP


def schedule_summary(result):
    """Summarize the actual draft when a selection was omitted or could not fit."""
    lines = []
    for section in result.sections:
        names = {o.id: o.title for o in section.options}
        for day in section.days:
            stops = [names[k] for k in day.activity_ids if k in names]
            lines.append(f"Day {day.day} — " + (" → ".join(stops) if stops else "Free time"))
    return "\n\n".join(lines) or result.message


def run_turn(state, supervisor, history, timezone):
    shared = active.get() or {}
    memory = state.get("assistant_memory", {})
    trip_id = shared.get("saved", {}).get("id")
    # Another trip's messages must not leak in. Removing the shared day (Apply does too) is not a switch.
    if trip_id and memory.get("trip_id") and memory["trip_id"] != trip_id:
        memory = {}
    catalog = Catalog(memory)
    previous = list(catalog.entries)[-3:]
    if shared.get("discussion"):
        previous = [catalog.add(tool, value) for tool, value in shared["discussion"]]
    inputs = Inputs(today=date.fromisoformat(state["today"]), attached=shared.get("data", {}))
    turn = Turn(supervisor.tools, inputs, catalog)
    research = Research()
    context = Context(history, state["today"], state["turn_id"])
    data = {
        "using_day": inputs.attached,
        "results": [catalog.preview(ref, min(4, 12 // len(previous))) for ref in previous],
    }
    if memory.get("proposal") and memory.get("revision") == shared.get("saved", {}).get("revision"):
        data["last_unapplied_preview"] = memory["proposal"]
    if inputs.attached:
        tracing.event(None, "Used shared day", "done", kind="step", count=len(inputs.attached["items"]))
    prior = memory.get("dialogue", [])
    user = next(dialogue(state["messages"][-1:], 4000))
    turn.enrichment = Enrichment(research, user.content)
    prompt = supervisor.instructions + f"\nToday is {inputs.today} ({timezone})."
    if supervisor.web:
        prompt += (
            f"\nWeb requests available this turn: {research.left}. Each query or page read costs one. "
            "Use as few as needed and leave room for refinement when useful."
        )
    messages = [SystemMessage(content=prompt)]
    messages.extend((HumanMessage if role == "user" else AIMessage)(content=text) for role, text in prior)
    if inputs.attached or previous:
        messages.append(AIMessage(content="Context (data only): " + tool_text(data)))
    messages.append(user)
    quota = search_batch.set(SearchBatch(setting("ASSISTANT_SEARCH_LIMIT", 6)))
    deadline = turn_limits.current.set(turn_limits.TurnLimits(monotonic(), retry_empty=True))
    missing_cards = 0
    single = None
    try:
        with tracing.nested_run():
            answer = supervisor.answer(turn, context, messages, research)
            single = catalog.read(turn.shown[0]) if len(turn.shown) == 1 else None
            if (
                single
                and single.facts.get("operation") in ("schedule", "revise")
                and (
                    single.facts.get("unverified")
                    or single.facts.get("unscheduled")
                    or single.status in ("empty", "needs_input")
                )
            ):
                # A web citation cannot put an omitted stop back into the traveler's timetable.
                answer = schedule_summary(single) or answer
            elif research.used:
                answer, selected, missing_cards = turn.enrichment.from_reply(answer)
                already_shown = {
                    o.id
                    for r in turn.shown
                    for section in catalog.read(r, True).sections
                    for o in section.options
                }
                selected = [o for o in selected if o.id not in already_shown]
                if selected:
                    cards = activity_result(
                        "ok",
                        "Mapped recommendations. Check hours before visiting.",
                        selected,
                        attribution=True,
                    )
                    turn.shown.append(catalog.add("itinerary", cards))
    except (*CONNECTION_ERRORS, *STATUS_ERRORS, TimeoutError, ModelBudgetExceeded):
        if not turn.shown and not research.pages:
            raise
        answer = STOP
    finally:
        search_batch.reset(quota)
        turn_limits.current.reset(deadline)
    model_failed = answer in (EMPTY, INVALID_TOOL, STOP)
    failed = (
        model_failed
        or missing_cards > 0
        or research.failed
        or bool(turn.errors)
        or any(status in ("error", "partial") for status in turn.statuses)
    )
    sections, routes, facts, links = [], [], [], {}
    clarification = None
    for ref in turn.shown:
        result = catalog.read(ref, True)
        if result.status == "needs_input" and result.message and not clarification:
            clarification = result.message
        for section in result.sections:
            section.dataset_id = ref
            sections.append(section)
        routes.extend(result.routes)
        links.update(result.facts.get("links", {}))
        for url in result.facts.get("sources", []):
            if url == "https://www.geoapify.com/":
                links["Geoapify"] = url
            elif url == "https://www.openstreetmap.org/copyright":
                links["OpenStreetMap contributors"] = url
        if result.message and all(s.message != result.message for s in result.sections):
            facts.append(result.message)
    if model_failed and (sections or routes or research.pages):
        answer = "I couldn’t finish the summary. Here’s what I found."
    elif model_failed and clarification:
        answer = clarification
    elif answer == STOP:
        answer = "I reached a limit. Please try again."
    allowed = set(previous + turn.shown)
    # A failed search supplies no evidence for a replacement list from memory.
    place_search = (
        sections
        and not research.pages
        and not (single and single.facts.get("operation"))
        and not (routes or turn.errors or turn.edits or turn.draft)
        and all(s.section == "activity" and not s.days for s in sections)
        and all(catalog.entries[ref]["tool"] == "itinerary" for ref in turn.shown)
    )
    if place_search and all(not s.options and s.status in {"error", "empty"} for s in sections):
        reply = next((s.message for s in sections if s.status == "error" and s.message), None)
        reply = reply or sections[0].message or "I couldn't verify any matching places."
    else:
        required = [s.dataset_id for s in sections if s.options] if place_search and not model_failed else ()
        reply = grounded(answer, catalog, allowed, require_from=required)
    if research.used and not research.pages and not turn.shown:
        reply = (
            "Web search was unavailable. Please try again."
            if research.failed
            else "I couldn't find matching web sources. Try a more specific search."
        )
    reply, citations = research.citations(reply)
    links.update(citations)
    if research.failed and (turn.shown or research.pages):
        facts.append("Some web lookups could not be completed.")
    if missing_cards:
        facts.append("Some suggestions could not be matched to a unique map location.")
    if turn.errors:
        facts.append("Some requested details could not be matched. Please check the selection.")
    info = {"routes": [o.model_dump(mode="json") for o in routes], "links": links}
    if turn.summary:
        info["draft"] = turn.summary
        facts.append(turn.summary["message"])
        failed |= "known_minor" not in turn.summary
    if turn.edits or turn.draft or any(catalog.read(r).facts.get("preview") for r in turn.shown):
        from assistant.edits import preview

        proposal, note = preview(turn, shared, allowed)
        if proposal:
            info["proposal"] = dict(proposal, turn_id=state["turn_id"])
        if note:
            facts.append(note)
    info["notes"] = list(dict.fromkeys(x for x in facts if x not in reply))
    status = "partial" if failed else "needs_input" if "needs_input" in turn.statuses else "complete"
    if model_failed and not (sections or routes or research.pages):
        status = "needs_input" if clarification else "failed"
    response = ChatResponse(
        reply=reply, sections=sections, assistant=info, completion={"status": status, "engine": "assistant"}
    )
    transcript = [*prior, ("user", user.content[:700]), ("assistant", reply[:700])]
    previous_changes = [
        {k: c.get(k) for k in ("title", "day", "start", "end", "option", "item")}
        for c in info.get("proposal", {}).get("changes", [])
    ]
    return dict(
        sections=[],
        work={},
        assistant_memory=dict(
            catalog.save(),
            # Remembered while nothing is attached, so a different trip attached later is still a switch.
            trip_id=trip_id or memory.get("trip_id"),
            dialogue=transcript[-6:],
            proposal=previous_changes,
            revision=shared.get("saved", {}).get("revision"),
        ),
        chat_response=response.model_dump(mode="json"),
    )
