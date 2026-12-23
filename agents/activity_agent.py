from datetime import UTC, date, datetime, timedelta

from core import tracing as workflow
from agents.worker import rank_matches, unique_options
from schemas.planner import DayPlan, SectionResult, Trip
from providers.serp_activity import serp_activity


def search_activities(work: dict) -> SectionResult:
    trip = Trip.model_validate(work["trip"])
    start = date.fromisoformat(work["activity_start"]) if work.get("activity_start") else None
    end = date.fromisoformat(work["activity_end"]) if work.get("activity_end") else None
    day_count = work["activity_days"]
    calendar = [start + timedelta(days=index) if start else None for index in range(day_count)]
    days = [DayPlan(day=index + 1, on_date=day) for index, day in enumerate(calendar)]
    if day_count == 1 and (work.get("late_arrival") or (end and end == start and not work.get("selected"))):
        return SectionResult(section="activity", status="empty", days=days,
                             message="The flight schedule leaves this day free for travel.")
    options = serp_activity(trip, focus=work.get("activity_focus"))
    workflow.event("sights", "Match interests", "done", places=len(options), interests=trip.activity_preferences,
                   days=day_count, pace=trip.pace)
    options.sort(key=lambda option: (-rank_matches(option, trip.activity_preferences), -(option.rating or 0)))
    return SectionResult(
        section="activity", status="ok" if options else "empty",
        options=unique_options(options, len(options) if work.get("dataset") or work.get("retain_all") else 30), days=days,
        message="" if options else "No attractions matched this search. Unfilled days are left free.",
        fetched_at=datetime.now(UTC),
    )
