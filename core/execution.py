"""Compile a supervisor decision to a bounded, validated graph of registered operations."""
import json
from graphlib import CycleError, TopologicalSorter
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from agents.routes import normalize_route
from core import tracing
from core.objectives import Goal, Objective, progress
from core.registry import MAX_CALLS
from schemas.planner import DateInstruction, SECTION_NAMES, TripChanges
from tools.travel import PlannerUpdate as Update, update

TaskName = Literal["search_travel", "retrieve_memory", "query_results", "present_results",
                   "build_itinerary", "compare_plans", "calculate_budget", "optimize_routes",
                   "resolve_locations", "resolve_dates"]
Count = Literal["all"] | int


class Task(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,31}$")
    tool: TaskName
    arguments: dict = Field(default_factory=dict)
    depends_on: list[str] = Field(default_factory=list, max_length=8)

    @field_validator("arguments", mode="before")
    @classmethod
    def decode_arguments(cls, value):
        return json.loads(value) if isinstance(value, str) else value


class ReviewTask(Task):
    tool: Literal["retrieve_memory", "query_results", "present_results", "calculate_budget",
                  "build_itinerary", "compare_plans", "optimize_routes"]


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tasks: list[ReviewTask] = Field(default_factory=list, max_length=4)
    recommended_plan: int | None = Field(None, ge=1)
    recommended_flight: int | None = Field(None, ge=1)
    recommended_hotel: int | None = Field(None, ge=1)
    answer: str | None = Field(None, description="For analysis questions only, never for planning confirmations.")


class RequiredAmenity(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amenity: str = Field(min_length=1, max_length=80)
    verbatim_requirement: str = Field(min_length=1, max_length=300)


class ExecutionPlan(Update):
    model_config = ConfigDict(extra="forbid")
    objective: Literal[*get_args(Goal), "continue", "inspect", "answer"]
    hotel_requirements: list[RequiredAmenity] | None = Field(None, alias="mandatory_amenities",
        description="Only explicitly non-negotiable facilities. Quote the requirement verbatim. Otherwise omit.")
    hotel_preferences: str | None = Field(None, description="Desired hotel style, quality, amenities and trade-offs.")
    trip_type: Literal["one_way", "round_trip"] | None = Field(None, description="Only an explicitly requested flight direction.")
    return_date: str | None = Field(None, description="Explicit return date only. Python derives dates from duration.")
    relative_dates: list[DateInstruction] = Field(default_factory=list, max_length=4)
    question: str | None = Field(None, max_length=300)
    reply: str | None = Field(None, max_length=2000, description="Only for a direct conversational answer.")
    display_count: Count = Field(3, description="Number to show per requested list, or all.")
    refresh: bool = False
    focus: str | None = Field(None, max_length=80)
    tasks: list[Task] = Field(default_factory=list, max_length=8)

    @field_validator("hotel_requirements", mode="before")
    @classmethod
    def normalize_requirements(cls, value):
        # Override Update's string shorthand. A planner must supply structured evidence.
        return value

    def changes(self, session, turn_id, prompt):
        fields = self.model_dump(include=set(Update.model_fields), exclude_none=True)
        saved = {} if self.new_trip else session.trip.model_dump(mode="json", exclude_none=True)
        if self.hotel_requirements is not None:
            existing = set(saved.get("hotel_requirements", []))
            requested = [item.amenity for item in self.hotel_requirements]
            # A partial, unquoted echo must not silently remove another requirement.
            unchanged = existing if existing.issubset(requested) and "hotel_requirements" not in self.clear else set()
            for requirement in self.hotel_requirements:
                if requirement.amenity not in unchanged and (
                        not requirement.verbatim_requirement.strip() or requirement.verbatim_requirement not in prompt):
                    raise ValueError("Each mandatory facility needs an exact quote from this message.")
            fields["hotel_requirements"] = requested
        # Read-only turns and selections forbid edits. Compare typed values first.
        # For writes, merge_trip already computes the difference after applying defaults.
        if (self.objective in ("answer", "inspect") or self.select_position is not None
                or self.select_flight_id or self.select_hotel_id):
            for key in TripChanges.model_fields.keys() & fields.keys() & saved.keys():
                if key not in self.clear and fields[key] == saved[key]:
                    del fields[key]
        if self.objective in ("answer", "inspect"):
            fields.pop("objective")
            if self.relative_dates or self.refresh or Update(**fields) != Update():
                raise ValueError("Read-only requests cannot edit the trip.")
            return None, None
        if self.preview:
            raise ValueError("Use an inspect task for a preview.")
        if self.objective == "continue":
            if not session.objective or self.new_trip:
                raise ValueError("Declare the objective for a new request.")
            fields["objective"] = session.objective.goal
            fields["services"] = session.objective.services
            fields["exclude"] = session.objective.excluded
        edit = Update(**fields)
        if edit.objective == "itinerary" and not edit.services:
            edit.services = ["activity"]
        goal = Objective.define(edit.objective, edit.services or [], edit.exclude or [], turn_id)
        edit.services = goal.services
        if "flight" in goal.services:
            previous = None if edit.new_trip else session.trip
            origin, destination = normalize_route(
                edit.origin or (previous.origin if previous and "origin" not in edit.clear else None),
                edit.destination or (previous.destination if previous and "destination" not in edit.clear else None))
            # Only normalize new input, never silently rewrite the other saved endpoint.
            if edit.origin:
                edit.origin = origin
            if edit.destination:
                edit.destination = destination
        if set(edit.clear) & (set(fields) | {rule.target for rule in self.relative_dates}):
            raise ValueError("A trip field cannot be both cleared and set.")
        if any(getattr(edit, rule.target) is not None for rule in self.relative_dates):
            raise ValueError("Supply one date instruction per target.")
        return edit, goal


def trip_cost(task):
    return task.tool == "compare_plans" or (
        task.tool == "calculate_budget" and task.arguments.get("operation", "trip") == "trip")


def compile_tasks(tasks, registry, *, goal=None, refresh=False, focus=None, remaining=MAX_CALLS):
    """Require a DAG, normalize provider fan-out, then add missing objective prerequisites."""
    tasks = [t.model_copy(deep=True) for t in tasks]
    by_id = {t.id: t for t in tasks}
    if len(tasks) != len(by_id) or any(d not in by_id for t in tasks for d in t.depends_on):
        raise ValueError("Use unique task IDs and dependencies on existing tasks.")
    searches = [t for t in tasks if t.tool == "search_travel"]
    if len(searches) > 1:
        raise ValueError("Group the requested services in one search.")
    if not goal and searches:
        raise ValueError("Only a search objective can authorize provider lookups.")
    if goal:
        if searches:
            search = searches[0]
            requested = search.arguments.get("services", goal.services)
            if not isinstance(requested, list) or any(s not in goal.services for s in requested):
                raise ValueError("A search cannot expand the requested services.")
            search.arguments["services"] = goal.services
        else:
            search = Task(id="autoSearch", tool="search_travel", arguments={"services": goal.services})
            tasks.insert(0, search)
        if refresh:
            search.arguments["refresh"] = True
        if focus:
            search.arguments["focus"] = focus
        if goal.needs_days and not any(t.tool == "build_itinerary" for t in tasks):
            tasks.append(Task(id="autoDays", tool="build_itinerary"))
        if goal.goal == "complete_trip" and set(goal.services) == set(SECTION_NAMES) and not any(map(trip_cost, tasks)):
            tasks.append(Task(id="autoCosts", tool="compare_plans"))
        for task in tasks:
            if task != search and task.tool not in ("retrieve_memory", "resolve_dates", "resolve_locations"):
                task.depends_on.append(search.id)
            if task.tool == "build_itinerary" and "activity" not in goal.services:
                raise ValueError("An itinerary requires activities in scope.")
            if trip_cost(task) and set(goal.services) != set(SECTION_NAMES):
                raise ValueError("A complete comparison needs all three services.")
    if len(tasks) > remaining or len({t.id for t in tasks}) != len(tasks):
        raise ValueError("Use a smaller plan with unique task IDs.")
    days = [t.id for t in tasks if t.tool == "build_itinerary"]
    costs = [t.id for t in tasks if trip_cost(t)]
    for task in tasks:
        if task.tool == "resolve_dates" and task.arguments.get("preview") is not True:
            raise ValueError("Use relative_dates for edits and preview for calculations.")
        if trip_cost(task) and goal:
            task.depends_on.extend(days)
        if task.tool == "present_results":
            key = task.arguments.get("dataset_id")
            task.depends_on.extend({"plans": costs, "itinerary": days}.get(key, []) if isinstance(key, str) else [])
        task.depends_on = list(dict.fromkeys(task.depends_on))
        try:
            registry.validate(task.tool, task.arguments)
        except ValidationError as exc:
            issue = exc.errors()[0]
            field = issue["loc"][0] if issue["loc"] and issue["type"] != "extra_forbidden" else "arguments"
            raise ValueError(f"Check {task.tool}.{field}.") from exc
    try:
        order = TopologicalSorter({t.id: t.depends_on for t in tasks}).static_order()
        lookup = {t.id: t for t in tasks}
        return [lookup[key] for key in order]
    except CycleError as exc:
        raise ValueError("Task dependencies must be acyclic.") from exc


class Executor:
    """One cache, call budget and session for the initial plan and any refinement."""
    def __init__(self, registry, context):
        self.registry = registry
        self.context = context
        self.travel = context.travel
        self.cache = {}
        self.used = 0
        self.reports = []
        self.blocked = None

    def prepare(self, plan, prompt):
        edit, goal = plan.changes(self.travel, self.context.turn_id, prompt)
        if isinstance(plan.display_count, int) and plan.display_count < 1:
            raise ValueError("Use a positive display count or all.")
        if plan.objective in ("answer", "save_only") and plan.tasks:
            raise ValueError("Do not run tasks for a direct answer or a save-only request.")
        if plan.objective == "answer" and not (plan.reply or plan.question):
            raise ValueError("Supply a direct answer.")
        tasks = plan.tasks
        if plan.objective == "inspect" and not (tasks or plan.question):
            tasks = [Task(id="currentTrip", tool="retrieve_memory", arguments={"section": "trip"})]
        search_goal = goal if goal and goal.goal != "save_only" else None
        reserve = len(search_goal.services) + 1 if search_goal else 0
        ordered = compile_tasks(tasks, self.registry, goal=search_goal, refresh=plan.refresh,
                                focus=plan.focus, remaining=MAX_CALLS - reserve)
        return edit, ordered

    def apply(self, plan, edit):
        if not edit:
            return plan.question or (plan.reply if plan.objective == "answer" else None)
        session = self.travel
        with tracing.step("prepare-trip", "Validate trip", kind="preflight",
                          objective=edit.objective, services=edit.services) as output:
            report = update(edit, self.context, relative_dates=plan.relative_dates, question_text=plan.question)
            if report.status == "needs_input":
                reason = next(iter(session.errors), None) or report.message
                if not session.errors and session.objective:
                    _, questions = session.prepare(session.objective.services)
                    if questions and report.message.startswith(questions[0]):
                        reason = questions[0]
                output.update(status="clarify", reason="Traveler clarification requested" if plan.question else reason)
                if session.active and session.objective:
                    check = progress(session)
                    check.needs_input = True
                    session.completion = check.public()
                    check.trace(session.objective)
                return reason
            output.update(changed=list(report.data.get("changes", {})), ready=True,
                          departure=session.trip.departure_date, check_in=report.data.get("check_in"),
                          check_out=report.data.get("check_out"), days=session.trip.days)
        if edit.objective == "save_only":
            return "Your trip details are saved."
        return None

    def run(self, tasks):
        failed = set()
        for task in tasks:
            if any(dep in failed for dep in task.depends_on):
                tracing.event(None, task.tool, "skipped", kind="tool", reason="Required task unavailable",
                              dependencies=task.depends_on)
                failed.add(task.id)
                continue
            result = self.call(task)
            if result.get("status") in ("error", "empty", "needs_input") or "error" in result:
                failed.add(task.id)
                if result.get("status") == "needs_input" and task.tool == "search_travel":
                    self.blocked = result.get("message")
                    break

    def call(self, task):
        if self.used >= MAX_CALLS:
            raise ValueError("Tool limit reached.")
        self.used += 1
        call = {"name": task.tool, "args": task.arguments, "id": str(self.used)}
        messages, self.cache = self.registry.execute([call], self.context, self.cache, self.used)
        result = json.loads(messages[0].content)
        self.reports.append((task.tool, result))
        return result

    def present(self, plan):
        """Queue successful evidence before any optional model call can time out."""
        session = self.travel
        if not session.active or not session.objective or self.blocked:
            return
        shown = set()
        for task in plan.tasks:
            if task.tool == "present_results":
                key = task.arguments.get("dataset_id")
                shown.update(key if isinstance(key, list) else [key])
        def show(key):
            if key not in shown:
                self.call(Task(id="show", tool="present_results",
                               arguments={"dataset_id": key, "display_count": plan.display_count}))
        if session.comparison and session.comparison.plans and not session.presented_comparison:
            show("plans")
        if session.presented_comparison and session.presented_comparison.plans and "display_count" not in plan.model_fields_set:
            return
        for key in session.objective.services:
            group = session.saved.get(key)
            if not group or group.status != "ok" or key in session.cards:
                continue
            if key == "activity" and session.objective.needs_days and group.days:
                show("itinerary")
            else:
                show(key)
