"""Trip outcomes are independent of the tools the supervisor uses to achieve them."""
from typing import Literal

from pydantic import BaseModel, Field

from core import tracing
from schemas.planner import SECTION_NAMES, Section

Goal = Literal["complete_trip", "itinerary", "options", "save_only"]


class Objective(BaseModel):
    goal: Goal
    services: list[Section]
    excluded: list[Section] = Field(default_factory=list)
    source_turn: str | None = None

    @classmethod
    def define(cls, goal, services, excluded, source_turn):
        """A full plan has product-defined coverage. Only explicit exclusions reduce it."""
        excluded = list(dict.fromkeys(excluded))
        requested = list(SECTION_NAMES) if goal == "complete_trip" else list(services)
        if goal == "itinerary":
            requested.append("activity")
        required = [s for s in dict.fromkeys(requested) if s not in excluded]
        if not required and goal != "save_only":
            raise ValueError("Choose the services to include in this plan.")
        return cls(goal=goal, services=required, excluded=excluded, source_turn=source_turn)

    @property
    def needs_days(self):
        return self.goal in ("complete_trip", "itinerary") and "activity" in self.services

    def public(self):
        return self.model_dump(exclude={"source_turn"})


class Progress(BaseModel):
    evidence: list[Section] = Field(default_factory=list)
    displayed: list[Section] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)
    unavailable: list[Section] = Field(default_factory=list)
    itinerary_days: int = 0
    needs_input: bool = False

    @property
    def status(self):
        if self.needs_input:
            return "needs_input"
        if self.missing or self.unavailable:
            return "partial"
        return "complete"

    def public(self):
        return {"status": self.status, **self.model_dump()}

    def trace(self, objective, *, retry=False):
        tracing.event(None, "Check trip objective", "clarify" if self.needs_input else "done",
                      kind="validation", outcome=self.status, retry=retry,
                      goal=objective.goal if objective else None, missing=self.missing,
                      unavailable=self.unavailable, displayed=self.displayed,
                      itinerary_days=self.itinerary_days)


def progress(session):
    """Count only current, provider-backed data actually queued for this traveler."""
    goal = session.objective
    result = Progress()
    if not goal:
        return Progress(missing=["objective"])
    if goal.goal == "save_only":
        return result
    work, questions = session.prepare(goal.services)
    result.needs_input = bool(questions or session.errors or session.pending)
    plans = session.presented_comparison
    bundled = plans.plans if plans else []
    for service in goal.services:
        group = session.saved.get(service)
        if group and group.status in ("empty", "error"):
            result.unavailable.append(service)
            continue
        if group and group.status == "needs_input":
            result.needs_input = True
        if not group or group.status != "ok" or not group.options:
            result.missing.append(service + "_evidence")
            continue
        result.evidence.append(service)
        card = session.cards.get(service)
        visible = (card and not card.historical and card.status == "ok" and card.options
                   and card.dataset_id == group.dataset_id)
        if bundled or visible:
            result.displayed.append(service)
        else:
            result.missing.append(service + "_presentation")
    # Displaying existing options does not require the inputs for a new provider lookup.
    if goal.goal == "options" and result.displayed == goal.services and not session.errors:
        result.needs_input = False
    if goal.needs_days and "activity" not in result.unavailable:
        activity = session.cards.get("activity")
        days = bundled[0].days if bundled else (activity.days if activity and "activity" in result.displayed else [])
        result.itinerary_days = len(days)
        if not days or not any(day.visits for day in days) or len(days) != work["activity_days"]:
            result.missing.append("daily_itinerary")
    if (goal.goal == "complete_trip" and session.trip.budget and set(goal.services) == set(SECTION_NAMES)
            and not result.unavailable and not plans):
        result.missing.append("budget_comparison")
    return result


def receipt(session, check):
    """Render planning confirmations from the evidence that will reach the traveler."""
    lines = []
    if check.needs_input:
        _, questions = session.prepare(session.objective.services)
        blocked = [session.saved[name].message for name in session.objective.services
                   if name in session.saved and session.saved[name].status == "needs_input"]
        return next(iter(session.errors or questions or blocked), session.last_question or "Which trip details should I use?")
    if check.displayed:
        if session.presented_comparison and session.presented_comparison.plans:
            lines.append(session.presented_comparison.message or "Here are the plans based on the saved quotes.")
        else:
            shown = []
            for name in check.displayed:
                count = len(session.cards[name].options)
                if name == "activity" and check.itinerary_days:
                    shown.append(f"a {check.itinerary_days}-day itinerary")
                else:
                    shown.append(f"{count} {name} option" + ("s" if count != 1 else ""))
            lines.append("Showing " + ", ".join(shown) + ".")
    if check.unavailable:
        names = ", ".join(SECTION_NAMES[name] for name in check.unavailable)
        lines.append(f"No verified results were available for {names}.")
    if check.missing:
        if "objective" in check.missing:
            return "Which parts of the trip would you like me to plan?"
        missing = dict.fromkeys(item.split("_")[0] for item in check.missing)
        if "daily" in missing:
            missing.pop("activity", None)
        labels = {**SECTION_NAMES, "daily": "daily itinerary", "budget": "budget comparison"}
        lines.append("I couldn't finish the " + ", ".join(labels[k] for k in missing) + ".")
        if check.evidence:
            lines.append("Your search results are saved. You can continue this plan without starting over.")
    return " ".join(lines)
