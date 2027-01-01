"""One assistant that uses tools until it can answer. Reuse the existing supervisor and its limits."""

import json
import re
from datetime import date
from time import monotonic

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from assistant.catalog import Catalog, asked, grounded, prose, rows, tidy
from assistant.context import active
from assistant.contracts import Inputs
from assistant.dispatch import Turn, handlers, outline
from assistant.edits import UNSHARED
from assistant.enrichment import PICK, Enrichment
from assistant.places import result as activity_result
from assistant.prompt import definition, edit_definition, instructions, web_definition
from assistant.web_search import Research, enabled
from config.model_errors import BAD_REQUESTS, CONNECTION_ERRORS, STATUS_ERRORS
from core import tracing, turn_limits
from core.capacity import ModelBudgetExceeded, setting
from core.chat import dialogue
from core.state import Context
from core.supervisor import (
    EMPTY,
    INVALID_TOOL,
    MAX_CONTEXT_CHARS,
    STOP,
    WRAP_UP,
    context_size,
    decide,
    is_tool_rejection,
)
from providers.provider import search_batch, SearchBatch
from schemas.planner import ChatResponse
from voyager.checks import stated_amounts
from voyager.plan import numbers

# Kept back to write the reply: one model request can take 12 s, so this leaves room for a slow one.
# shortcut: checked only before model requests, so slow lookups can still use it up. Cards are kept then.
CLOSING_SECONDS = 20
LIMITED = "The search limit for this message was reached, so some requested lookups did not run."
# What a shortened report keeps: status, references and titles.
BRIEF = {"results", "sources", "options", "source_ref", "tool", "status", "title", "modes", "site", "message", "errors"}
BRIEF |= {"direct", "seats"}  # a route must never read as better than it is
BRIEF |= {"ready", "changes"}  # what a preview would do
UNASKED = (
    "VOYAGER NOTE, not from the traveler: your reply was not sent, because these tool questions are still open: "
    "%s. If the conversation already settles one, call the tool again with that detail. Otherwise reply again and "
    "ask it as [q1: your question]. If the request no longer needs it, write [q1] alone. "
    "Keep what the results show and leave out whatever depends on the missing answer."
)


def compact(value):
    return json.dumps(value, ensure_ascii=False, default=str, separators=(",", ":"))


def tool_text(report):
    for result in report.get("results", []):
        if len(compact(report)) > 5200:
            result["options"] = {
                k: {
                    key: v[key]
                    for key in ("title", "modes", "direct", "seats", "price", "minutes", "rating", "stops")
                    if key in v
                }
                for k, v in result.get("options", {}).items()
            }
    for result in report.get("results", []):
        if len(compact(report)) > 5200:
            result.pop("days", None)  # after every option's details: a plan is changed by its days
    if len(compact(report)) > 6400:
        for result in report.get("results", []):
            result.pop("facts", None)
    sources = report.get("sources")
    if sources and len(compact(report)) > 6400:
        for source in sources.values():
            source["text"] = source["text"][: 4000 // len(sources)]
    return compact(report)


def brief(value):
    if isinstance(value, list):
        return [brief(v) for v in value]
    if not isinstance(value, dict):
        return value
    return {k: brief(v) for k, v in value.items() if k in BRIEF or re.fullmatch(r"[rw]\d+(\.\d+)?", k)}


def fit(messages):
    """Shorten the oldest tool reports until the request fits, with room for the closing note.
    The latest round stays whole, as do the instructions and the traveler's words."""
    # shortcut: a latest round too big by itself ends the turn with its cards. Trim previews if seen live.
    latest = max((i for i, m in enumerate(messages) if getattr(m, "tool_calls", None)), default=0)
    for i, message in enumerate(messages[:latest]):
        if context_size([*messages, HumanMessage(content=WRAP_UP)]) <= MAX_CONTEXT_CHARS:
            break
        if isinstance(message, ToolMessage):
            report = dict(brief(json.loads(message.content)), shortened=True)
            messages[i] = message.model_copy(update={"content": compact(report)})


class Supervisor:
    def __init__(self, model, tools=None):
        self.tools = tools if tools is not None else handlers()
        self.web = enabled()
        self.instructions = instructions(self.tools, web=self.web)
        definitions = [definition(self.tools), edit_definition()] + ([web_definition()] if self.web else [])
        self.bound = model.bind_tools(definitions)
        self.closing = model.bind_tools(definitions, tool_choice="none")

    def answer(self, turn, context, messages, research):
        run = {"messages": messages, "context": context}
        # Ends: `decide` closes at its round and call limits and never returns tool calls from that step.
        held = None  # a finished reply that left a question out, kept in case the round back fails
        try:
            while True:
                fit(run["messages"])
                late = turn_limits.current.get().deadline - monotonic() < CLOSING_SECONDS
                result = decide(self.bound, run, closing=self.closing, final=late)
                if reply := result.get("answer"):
                    failed = reply in (EMPTY, INVALID_TOOL, STOP)
                    if held:
                        turn.retried = "held" if failed else "replied"
                        return held if failed else reply
                    if (
                        failed
                        or turn_limits.current.get().deadline - monotonic() <= CLOSING_SECONDS
                        or all(map(asked(tidy(reply), turn.questions)[1].get, turn.questions))
                    ):
                        return reply
                    # The held reply is not shown back, so its unsupported facts do not carry over.
                    held, run["rounds"] = reply, result["rounds"]
                    run["messages"].append(HumanMessage(content=UNASKED % compact(turn.open_questions())))
                    continue
                run.update(result)
                messages = run["messages"]
                calls = messages[-1].tool_calls
                turn.next_round()
                # Reuse research in card lookups even if the model listed assist first.
                reports = {
                    c["id"]: research.run({k: v for k, v in c["args"].items() if v is not None})  # null: not given
                    for c in calls
                    if self.web and c["name"] == "web_search"
                }
                turn.limited = any("limit reached" in e for r in reports.values() for e in r.get("errors", []))
                for call in calls:
                    if call["name"] == "assist":
                        report = turn.batch(call["args"])
                    elif call["name"] == "edit_trip":
                        report = turn.batch({"calls": [], **call["args"]})
                    elif call["id"] in reports:
                        report = reports[call["id"]]
                    else:
                        report = turn.issue("Use an available tool.")
                    messages.append(ToolMessage(content=tool_text(report), tool_call_id=call["id"]))
        except (*CONNECTION_ERRORS, *STATUS_ERRORS, TimeoutError, ModelBudgetExceeded):
            if held is None:
                raise
            turn.retried = "held"
            return held


def settle(turn, reply):
    """Put every open question in the reply. Returns (reply, the questions as the traveler sees them)."""
    text, words = asked(reply, range(1, turn.issued + 1))
    said, unasked = [], []
    for ident, question in list(turn.questions.items()):
        if words.get(ident):
            said.append(words[ident])
        elif ident in words and turn.retried == "replied" and text.strip():
            del turn.questions[ident]
            tracing.event(None, "Question set aside", "skipped")
        else:
            unasked.append(question["text"])
    if unasked:
        # A reply that cites nothing may answer from memory what the tool could not: only the question stays.
        kept = turn.retried == "held" or re.search(r"\[[rsw]\d", text) or PICK.search(text)
        text = "\n\n".join(filter(None, [text.strip() if kept else " ".join(said), " ".join(unasked)]))
    return text, said + unasked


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
    turn = Turn(supervisor.tools, inputs, catalog, shared, previous)
    research = Research()
    context = Context(history, state["today"], state["turn_id"])
    data = {
        "using_day": inputs.attached,
        "results": [catalog.preview(ref, min(4, 12 // len(previous)), old=True) for ref in previous],
    }
    if memory.get("proposal") and memory.get("revision") == shared.get("saved", {}).get("revision"):
        data["last_unapplied_preview"] = memory["proposal"]
    if inputs.attached:
        tracing.event(None, "Used shared day", "done", kind="step", count=len(inputs.attached["items"]))
    prior = memory.get("dialogue", [])
    user = next(dialogue(state["messages"][-1:], 4000))
    named = [user.content, *(text for _, text in prior), *(inputs.attached.get("destinations") or [])]
    turn.enrichment = Enrichment(research, " ".join(named), catalog)
    prompt = supervisor.instructions + f"\nToday is {inputs.today} ({timezone})."
    if inputs.attached:
        prompt += (
            "\nOnly the shared day is visible to you. The trip's other days, Ideas, notes and checklists are private: "
            "say you cannot see them, never that they are empty."
        )
    else:
        prompt += "\nNo trip day is shared with this message, so edit_trip has nothing to change. " + UNSHARED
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
    missed, pending = [], []
    try:
        with tracing.nested_run():
            answer = tidy(supervisor.answer(turn, context, messages, research))
            if answer not in (EMPTY, INVALID_TOOL, STOP):
                answer, pending = settle(turn, answer)
            # Picks become cards, never timetable entries: an omitted stop stays out of the schedule.
            if research.used:
                answer, selected, missed = turn.enrichment.from_reply(answer)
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
    except (*CONNECTION_ERRORS, *STATUS_ERRORS, TimeoutError, ModelBudgetExceeded) as exc:
        # A tool request the model cannot get right is ours to absorb, never an error for the traveler.
        refused = isinstance(exc, BAD_REQUESTS) and is_tool_rejection(exc)
        if not (turn.shown or research.pages or refused):
            raise
        answer = STOP
    finally:
        search_batch.reset(quota)
        turn_limits.current.reset(deadline)
    model_failed = answer in (EMPTY, INVALID_TOOL, STOP)
    # How the turn ended. A missed place is only named in a note; one dropped from a schedule makes it partial.
    failed = model_failed or research.failed or turn.failed or turn.limited or bool(turn.errors)
    sections, routes, facts, links = [], [], [], {}
    clarification = " ".join(q["text"] for q in turn.questions.values()) or None
    for ref in turn.shown:
        result = catalog.read(ref, True)
        if result.status == "needs_input" and not rows(result):
            continue  # Only a question: there is nothing to show.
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
    if model_failed and clarification:
        answer = clarification
    elif model_failed and (sections or routes or research.pages):
        answer = "I couldn’t finish the summary. Here’s what I found."
    elif answer == STOP:
        answer = "I reached a limit. Please try again."
    allowed, unverified = set(previous + turn.shown), False
    reply = answer
    if not model_failed:
        # Amounts that belong to no single row: the traveler's, a cited page's and the tools' own sums.
        said = [user.content, *(text for role, text in prior if role == "user"), research.cited(answer)]
        computed = [turn.summary.get("message", "")]
        computed += [f"{compact(r.facts)} {r.message}" for r in map(catalog.read, allowed)]
        known = {float(turn.budget)} if turn.budget else set()
        known.update(*map(numbers, said))
        known.update(value for text in said + computed for _, value in stated_amounts(text))
        reply, unverified = grounded(
            answer,
            catalog,
            allowed,
            known=known,
            items={i["id"]: i["title"] for i in inputs.attached.get("items", [])},
        )
    reply, citations = research.citations(prose(reply))
    links.update(citations)
    if research.failed and (turn.shown or research.pages):
        facts.append("Some web lookups could not be completed.")
    results = [catalog.read(ref) for ref in turn.shown]
    unmatched = [name for r in results for name in r.facts.get("unverified", [])] + missed
    unfit = [stop["title"] for r in results for stop in r.facts.get("unscheduled", [])]
    for heading, names in (
        ("Could not match to a map location", unmatched),
        ("Did not fit in the schedule", unfit),
    ):
        if names := list(dict.fromkeys(filter(None, names))):
            facts.append(f"{heading}: {', '.join(names)}.")
    if unverified:
        facts.append("An amount or reference in this reply could not be checked.")
    if (
        not model_failed
        and (research.used or results)
        and not research.pages
        and all(r.status in ("error", "empty") and not rows(r) for r in results)
    ):
        facts.append("The search returned nothing, so this reply is not checked against a source.")
    if turn.limited:
        facts.append(LIMITED)
    if turn.errors:
        facts.append("Some requested details could not be matched. Please check the selection.")
    info = {"routes": [o.model_dump(mode="json") for o in routes], "links": links}
    if turn.summary:
        info["draft"] = turn.summary
        facts.append(turn.summary["message"])
        failed |= "known_minor" not in turn.summary
    proposed = turn.proposal  # the model's own edits, already checked in their tool call
    if proposed is None and (turn.draft or any(catalog.read(r).facts.get("preview") for r in turn.shown)):
        from assistant.edits import preview

        proposed = preview(turn, shared, allowed)
    if proposed:
        proposal, note = proposed
        if proposal:
            info["proposal"] = dict(proposal, turn_id=state["turn_id"])  # its box says whether it is saved
        elif note:
            facts.append(note)
    info["notes"] = list(dict.fromkeys(x for x in facts if x not in reply))
    status = "partial" if failed else "needs_input" if turn.questions else "complete"
    if model_failed and not (sections or routes or research.pages):
        status = "needs_input" if clarification else "failed"
    response = ChatResponse(
        reply=reply, sections=sections, assistant=info, completion={"status": status, "engine": "assistant"}
    )
    remembered = reply[:700]
    if pending and len(reply) > 700:  # the next turn must still see what was asked
        tail = " ".join(pending)[:699]
        remembered = reply[: 699 - len(tail)] + "\n" + tail
    transcript = [*prior, ("user", user.content[:700]), ("assistant", remembered)]
    previous_changes = outline(info.get("proposal", {}).get("changes", []))
    for change in previous_changes:
        change.pop("item", None)  # s1 may be another stop when a different day is shared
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
