"""Public place suggestions and read-only, local-time itinerary drafts."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta
from itertools import zip_longest
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, field_validator

from agents.routes import distance, road_matrix
from agents.schedule import WEEK, clock, minutes, windows
from agents.worker import rank_matches
from assistant import discovery
from assistant.contracts import Inputs, Job, Result, Text, When
from providers.provider import ProviderError, SearchesFinished
from providers.serp_maps import serp_maps
from schemas.planner import ActivityOption, DayPlan, SectionResult, Visit

Category = Literal["sight", "heritage", "museum", "park", "market", "restaurant", "cafe", "activity"]
Clock = Annotated[str, StringConstraints(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")]
CATEGORIES = {
    "sight": "tourism.sights",
    "heritage": "heritage",
    "museum": "entertainment.museum",
    "park": "leisure.park",
    "market": "commercial.marketplace",
    "restaurant": "catering.restaurant",
    "cafe": "catering.cafe",
    "activity": "entertainment",
}
BROAD = ("heritage", "museum", "park", "market", "sight")
FREE_MINUTES = {"relaxed": 45, "balanced": 15, "packed": 5}  # before each stop, unless the request says
SCHEDULE_LIMIT = 12


class Itinerary(Job):
    tool: Literal["itinerary"] = "itinerary"
    action: Literal["local", "inspect", "reuse", "schedule", "revise"] = "local"
    area: Text | None = None
    anchor_ref: Text | None = None
    category: Category | None = None
    places: list[Text] = Field(default_factory=list, max_length=12)
    evidence: Literal["hours", "rating", "details"] | None = None
    on: When | None = None
    end: When | None = None
    days: int | None = Field(None, ge=1, le=14)
    start_time: Clock | None = None
    end_time: Clock | None = None
    window_minutes: int | None = Field(None, ge=1, le=1440)
    duration_minutes: int | None = Field(None, ge=1, le=1440)
    pace: Literal["relaxed", "balanced", "packed"] = "balanced"
    after_ref: Text | None = Field(None, description="Attached item whose end anchors the available time")
    before_ref: Text | None = Field(None, description="Attached item whose start anchors the available time")
    buffer_minutes: int | None = Field(None, ge=0, le=180)
    replace_ref: Text | None = None
    require_open: bool = False
    for_trip: bool = False
    plan: Text | None = None
    remove: list[Text] = Field(default_factory=list, max_length=12)
    day: int | None = Field(None, ge=1, le=14)

    @field_validator("evidence", mode="before")
    @classmethod
    def evidence_request(cls, value):
        # A full listing includes both weekly hours and rating when available.
        if isinstance(value, list) and value and all(v in ("hours", "rating", "details") for v in value):
            return value[0] if len(set(value)) == 1 else "details"
        return value


def result(status, message, options=(), *, days=(), facts=None, attribution=False):
    return Result(
        status=status,
        message=message,
        facts=facts or {},
        sections=[
            SectionResult(
                section="activity",
                status="ok" if status == "partial" else status,
                options=list(options),
                days=list(days),
                message=message,
                source_url=discovery.GEOAPIFY if attribution else None,
                road_note="OpenStreetMap contributors" if attribution else None,
                road_url=discovery.OSM if attribution else None,
            )
        ],
    )


def previous_places(ctx):
    return (
        [
            option
            for section in ctx.previous.sections
            for option in section.options
            if isinstance(option, ActivityOption)
        ]
        if ctx.previous
        else []
    )


def attached_items(ctx):
    return {str(row["id"]): row for row in ctx.attached.get("items", []) if row.get("id") is not None}


def scope(job, ctx):
    if job.anchor_ref:
        option = next((option for option in previous_places(ctx) if option.id == job.anchor_ref), None)
        if option and option.coordinates:
            return discovery.Area(option.title, option.coordinates)
        item = attached_items(ctx).get(job.anchor_ref, {})
        if coords := discovery.point(item.get("coordinates")):
            return discovery.Area(item["title"], coords)
        if location := item.get("where"):
            area = discovery.resolve_area(location)
            return discovery.Area(area.label, area.coordinates) if area else None
        return None
    destinations = ctx.attached.get("destinations", [])
    location = job.area or (destinations[0] if len(destinations) == 1 else None)
    return discovery.resolve_area(location) if location else None


def _name(value):
    return "".join(ch for ch in value.casefold() if ch.isalnum())


def unique(options):
    found = []
    for option in options:
        index = next(
            (
                index
                for index, other in enumerate(found)
                if option.id == other.id
                or (
                    _name(option.title) == _name(other.title)
                    and (
                        not option.coordinates
                        or not other.coordinates
                        or distance(option.coordinates, other.coordinates) < 0.7
                    )
                )
            ),
            None,
        )
        if index is None:
            found.append(option)
        elif option.details and option.details[0] in CATEGORIES.values():
            row = found[index]
            found[index] = row.model_copy(
                update={"details": list(dict.fromkeys([*option.details, *row.details]))}
            )
    return found


def category_match(option, category):
    code = CATEGORIES[category]
    return any(detail == code or detail.startswith(code + ".") for detail in option.details)


def diversify(options):
    groups = defaultdict(list)
    for option in options:
        groups[option.details[0]].append(option)
    return [option for row in zip_longest(*groups.values()) for option in row if option]


def open_window(job, ctx):
    if not job.require_open:
        return None
    if not job.start_time:
        raise ValueError("What local time should the place be open?")
    at = ctx.day(job.on if job.on is not None else ctx.attached.get("day") or ctx.today.isoformat())
    start = minutes(job.start_time)
    end = minutes(job.end_time) if job.end_time else start + 1
    if end <= start:
        raise ValueError("Use an opening-hours window within one local calendar day.")
    return at, start, end


def has_opening(option, bounds):
    at, start, end = bounds
    return any(
        opens <= start and end <= closes
        for opens, closes in windows(option.operating_hours.get(WEEK[at.weekday()])) or ()
    )


def evidence_only(option, category=None):
    hours = {
        day: value
        for day, value in option.operating_hours.items()
        if day in WEEK and windows(value) is not None
    }
    detail = [CATEGORIES[category]] if category else []
    media = option.media.model_copy(update={"photos": []}) if option.media else None
    rating = option.rating if option.rating is not None and 0 <= option.rating <= 5 else None
    return option.model_copy(
        update={
            "details": detail,
            "operating_hours": hours,
            "media": media,
            "rating": rating,
            "price_text": None,
        }
    )


def discover(job, ctx):
    bounds = open_window(job, ctx)
    area = scope(job, ctx)
    if not area:
        return result(
            "needs_input",
            (
                "Which place should I search near?"
                if job.anchor_ref
                else "Which city or area should I look in? Include the region if the name is shared."
            ),
        )
    local = bool(job.anchor_ref)
    label = area.label
    if area.region and not local and (not area.place_id or job.evidence == "rating" or job.require_open):
        return result("needs_input", "Which city or town should I use for this local search?")
    if job.evidence == "rating" or job.require_open:
        words = job.category or "places to visit"
        options = [
            evidence_only(option, job.category)
            for option in serp_maps(f"{words} near {label}", label, "INR")
            if option.coordinates and distance(area.coordinates, option.coordinates) <= (3 if local else 25)
        ]
        if bounds:
            options = [option for option in options if has_opening(option, bounds)]
        if job.evidence == "rating":
            options = sorted(
                (option for option in options if option.rating is not None and option.reviews),
                key=lambda option: (-option.rating, -option.reviews),
            )
        message = (
            "These places have published weekly hours for your window. Holiday and temporary changes are unknown."
            if bounds
            else "Listed by rating and review count among the matched results."
        )
        return result(
            "ok" if options else "empty",
            message if options else "No nearby results had the requested ratings or opening-hours evidence.",
            unique(options),
            facts={"area": label, "hours_basis": "published weekly"} if bounds else {"area": label},
        )

    options, failed, used_geo = [], 0, False
    codes = (job.category,) if job.category else BROAD
    try:
        options = discovery.nearby(
            area, tuple(CATEGORIES[code] for code in codes), radius=2500 if local else None
        )
        used_geo = bool(options)
    except (ProviderError, TimeoutError):
        failed += 1
    if job.category in {None, "sight"} and not local and not area.region:
        try:
            wiki = discovery.landmarks(area, "landmarks")
            options = unique([*wiki, *options])
        except (ProviderError, TimeoutError):
            failed += 1
    facts = {"area": label}
    if not options:
        return result(
            "error" if failed else "empty",
            (
                "Place sources are unavailable right now."
                if failed
                else "No matching places were found in this area."
            ),
            facts=facts,
        )
    options = sorted(diversify(unique(options)), key=lambda option: -rank_matches(option, job.preferences))
    message = "Map listings chosen by place type, location and available landmark sources."
    if area.region:
        message = "A sample of map listings in this region."
    message += " They do not show quality or popularity. Hours and ratings are unchecked."
    facts["basis"] = "place and landmark suggestions"
    if used_geo:
        message += " Map data by Geoapify and OpenStreetMap contributors."
    if failed:
        message += " One source was unavailable."
    return result(
        "partial" if failed else "ok",
        message,
        options,
        attribution=used_geo,
        facts=facts,
    )


def reuse(job, ctx):
    options = previous_places(ctx)
    if not options:
        return result("needs_input", "Which place suggestions should I use?")
    if job.category:
        options = [option for option in options if category_match(option, job.category)]
    if job.preferences:
        options = sorted(options, key=lambda option: -rank_matches(option, job.preferences))
    attribution = any(section.source_url == discovery.GEOAPIFY for section in ctx.previous.sections)
    return result(
        "ok" if options else "empty",
        (
            "From the previous suggestions."
            if options
            else "The previous suggestions do not contain an evidenced match for that category."
        ),
        options,
        facts={"area": ctx.previous.facts.get("area")},
        attribution=attribution,
    )


def inspect(job, ctx):
    selected = previous_places(ctx)
    if len(selected) > 1:
        return result("needs_input", "Which place would you like me to check?")
    if not selected and not job.area and not job.anchor_ref:
        return result("needs_input", "Which place would you like me to check?")
    place = selected[0] if selected else None
    if (
        place
        and not job.refresh
        and (job.evidence != "hours" or place.operating_hours)
        and (job.evidence != "rating" or place.rating is not None)
        and job.evidence != "details"
    ):
        return result(
            "ok",
            "Using the available evidence for this place. Weekly hours may change on holidays.",
            selected,
        )
    area = discovery.Area(place.title, place.coordinates) if place and place.coordinates else scope(job, ctx)
    name = place.title if place else job.area or attached_items(ctx).get(job.anchor_ref, {}).get("title")
    if not area or not name:
        return result("needs_input", "Which area is that place in?")
    matches = [
        row
        for row in serp_maps(f"{name}, {area.label}", area.label, "INR")
        if _name(row.title) == _name(name.split(",")[0])
        and row.coordinates
        and distance(area.coordinates, row.coordinates) <= 2
    ]
    if not matches:
        return result(
            "partial" if place else "empty", "I could not confirm an exact listing for this place.", selected
        )
    match = evidence_only(matches[0])
    if place:
        match = match.model_copy(
            update={"id": place.id, "details": place.details, "visit_minutes": place.visit_minutes}
        )
    message = "The listing provides an address reference. Published weekly hours can differ on holidays."
    if job.evidence == "hours" and not match.operating_hours:
        message = "The place matched the listing, but published weekly hours were unavailable."
    if job.evidence == "rating" and match.rating is None:
        message = "The place matched the listing, but its rating was unavailable."
    return result("ok", message, [match], facts={"checked": job.evidence or "listing"})


@dataclass(frozen=True)
class Gap:
    start: int
    end: int
    after: str | None = None
    before: str | None = None


def schedule_dates(job, ctx, items):
    anchored = [items.get(ref, {}) for ref in (job.after_ref, job.before_ref, job.replace_ref) if ref]
    anchor_dates = {item.get("day") for item in anchored}
    if None in anchor_dates or len(anchor_dates) > 1:
        raise ValueError("Which dated trip items should bound this change?")
    first = ctx.day(job.on) if job.on is not None else None
    if anchor_dates:
        anchor_date = ctx.day(next(iter(anchor_dates)))
        if first and first != anchor_date:
            raise ValueError("The referenced trip items are on a different day. Which date should I use?")
        first = anchor_date
    if not first and (job.for_trip or not job.days) and ctx.attached.get("day"):
        first = ctx.day(ctx.attached["day"])
    if job.end is not None:
        if not first:
            raise ValueError("Which day should the schedule start?")
        count = (ctx.day(job.end) - first).days + 1
        if job.days and count != job.days:
            raise ValueError("The date range and number of days differ. Which should I use?")
    else:
        count = job.days or 1
    if not 1 <= count <= 14:
        raise ValueError("Choose a schedule of one to fourteen days.")
    if anchored and count != 1:
        raise ValueError("Choose one day for the change around those trip items.")
    return [first + timedelta(days=i) if first else None for i in range(count)]


def item_time(row, key):
    value = row.get(key)
    return minutes(value) if isinstance(value, str) else None


def available_gaps(job, date_, items):
    start = minutes(job.start_time) if job.start_time else 9 * 60
    end = minutes(job.end_time) if job.end_time else 18 * 60
    if job.after_ref:
        after = item_time(items[job.after_ref], "end")
        if after is None:
            raise ValueError("What time does the earlier trip item end?")
        start = max(start, after) if job.start_time else after
    if job.before_ref:
        before = item_time(items[job.before_ref], "start")
        if before is None:
            raise ValueError("What time does the later trip item start?")
        end = min(end, before) if job.end_time else before
    if job.window_minutes and (job.start_time or job.after_ref):
        end = min(end, start + job.window_minutes)
    elif job.window_minutes and (job.end_time or job.before_ref):
        start = max(start, end - job.window_minutes)
    elif job.window_minutes:
        end = min(1439, start + job.window_minutes)
    if start >= end:
        raise ValueError("What local start and end times should I use for the available window?")
    if not date_:
        return [Gap(start, end)]
    busy = []
    for key, row in items.items():
        if (
            key in {job.replace_ref, job.after_ref, job.before_ref}
            or row.get("kind") == "note"
            or row.get("day") != date_.isoformat()
        ):
            continue
        begins, finishes = item_time(row, "start"), item_time(row, "end")
        if (begins is None or finishes is None) and row.get("status") == "booked":
            raise ValueError(f"What are the start and end times for {row['title']}?")
        if (
            begins is not None
            and finishes is not None
            and begins <= finishes
            and begins <= end
            and finishes >= start
        ):
            busy.append((begins, finishes, key))
    gaps, previous, cursor = [], job.after_ref, start
    for begins, finishes, key in sorted(busy):
        if cursor < begins:
            gaps.append(Gap(cursor, begins, previous, key))
        if finishes >= cursor:
            cursor, previous = finishes, key
    if cursor < end:
        gaps.append(Gap(cursor, end, previous, job.before_ref))
    return gaps


def transfer(matrix, left, right):
    if not left or not right or left == right:
        return 0, False, False
    leg = matrix.get((left, right))
    return (leg.minutes, leg.modeled, False) if leg else (0, False, True)


def fit_visit(place, gap, date_, matrix, buffer):
    inbound, estimate_in, unknown_in = transfer(matrix, gap.after, place.id)
    outbound, estimate_out, unknown_out = transfer(matrix, place.id, gap.before)
    # Reserve the total entry/transfer buffer before the visit, including when the last leg is unknown.
    earliest = gap.start + inbound + buffer
    latest = gap.end - outbound
    raw = place.operating_hours.get(WEEK[date_.weekday()]) if date_ else None
    slots = windows(raw)
    fit = (
        next(
            (
                max(earliest, opens)
                for opens, closes in slots
                if max(earliest, opens) + place.visit_minutes <= min(latest, closes)
            ),
            None,
        )
        if slots is not None
        else (earliest if earliest + place.visit_minutes <= latest else None)
    )
    if fit is None:
        return None
    missing_route = unknown_in or unknown_out
    visit = Visit(
        activity_id=place.id,
        start=clock(fit),
        end=clock(fit + place.visit_minutes),
        travel_minutes=inbound,
        hours=raw if slots is not None else None,
        provisional=slots is None or estimate_in or estimate_out or missing_route,
    )
    return visit, outbound, missing_route


def draft_days(options, dates, gaps_by_day, matrix, buffer, base):
    plans, remaining = [], list(options)
    for index, date_ in enumerate(dates, 1):
        plan = DayPlan(day=index, on_date=date_)
        future_days = sum(bool(gaps) for gaps in gaps_by_day[index:])
        # Give priority to visits that cannot fit any later day, e.g. weekly closures.
        last_chance = {
            option.id
            for option in remaining
            if future_days
            and not any(
                fit_visit(
                    option, Gap(s.start, s.end, s.after or base, s.before or base), later, matrix, buffer
                )
                for later, slots in zip(dates[index:], gaps_by_day[index:])
                for s in slots
            )
        }
        target = max(len(last_chance), (len(remaining) + future_days) // (future_days + 1))  # an even spread
        for slot in gaps_by_day[index - 1]:
            gap = Gap(slot.start, slot.end, slot.after or base, slot.before or base)
            last_outbound = 0
            # Fill the nearest feasible stop first. Keep model order for ties and
            # preserve room for later days unless a later day has no free window.
            while remaining and len(plan.visits) < target:
                choices = []
                for order, option in enumerate(remaining):
                    fitted = fit_visit(option, gap, date_, matrix, buffer)
                    if not fitted:
                        continue
                    visit, outbound, missing = fitted
                    # Never promote an unknown drive as a zero-minute transfer.
                    cost = minutes(visit.start) + outbound
                    choices.append(((option.id not in last_chance, missing, cost, order), option, fitted))
                if not choices:
                    break
                _, option, (visit, last_outbound, missing) = min(choices, key=lambda row: row[0])
                plan.visits.append(visit)
                plan.activity_ids.append(option.id)
                plan.travel_minutes += visit.travel_minutes
                plan.incomplete_route |= missing
                remaining.remove(option)
                gap = Gap(minutes(visit.end), gap.end, option.id, gap.before)
            plan.travel_minutes += last_outbound
            plan.return_minutes = last_outbound
        if any(visit.provisional for visit in plan.visits):
            plan.notes.append("Draft times depend on weekly hours and estimated or missing transfers.")
        if plan.incomplete_route:
            plan.notes.append(
                "Some transfer times are unknown and must be checked before relying on this timetable."
            )
        plans.append(plan)
    return plans, remaining


def travel(job, ctx, items, gaps, active):
    """The transfer matrix for these stops, and the point the day starts from."""
    # Use only the candidate points and the neighboring saved stops. Never send names or addresses to routing.
    relevant = dict.fromkeys(ref for day in gaps for gap in day for ref in (gap.after, gap.before) if ref)
    points = {key: coords for key in relevant if (coords := discovery.point(items[key].get("coordinates")))}
    points.update({option.id: option.coordinates for option in active if option.coordinates})
    base = None
    if job.anchor_ref:
        location = scope(job, ctx)
        base = "schedule-base"
        if location:
            points[base] = location.coordinates
    # Keep matrix size bounded. Missing legs are carried through as unknown.
    return road_matrix(dict(list(points.items())[:SCHEDULE_LIMIT])) if len(points) > 1 else {}, base


def timetable(job, ctx, options, plans, left, buffer, *, note="", target=None, attribution=False):
    """Describe timed days, and list them as trip changes when that was asked."""
    window = {
        k: v for k in ("start_time", "end_time", "window_minutes") if (v := getattr(job, k)) is not None
    }
    facts = {
        "buffer_minutes": buffer,
        "assumed_visit_minutes": None if job.duration_minutes else 90,
        **({"window": window} if window else {}),
        "unscheduled": [
            {"id": option.id, "title": option.title, "reason": "No slot within the supplied constraints"}
            for option in left[:SCHEDULE_LIMIT]
        ],
        "undated": all(plan.on_date is None for plan in plans),
        "weekly_hours_only": True,
        "verified": False,
    }
    shorter = " A shorter duration_minutes or pace packed may fit them." if left else ""
    visits = [(plan, visit) for plan in plans for visit in plan.visits]
    if not visits:
        message = "The selected visits do not fit the available time after known travel, buffers and hours."
        return result(
            "empty", note + message + shorter, options, days=plans, facts=facts, attribution=attribution
        )
    message = "Draft in local time. The schedule includes travel where available and a buffer for each visit."
    if any(visit.provisional for _, visit in visits):
        message += " Check opening hours and transfers before relying on these times."
    if left:
        message += " Some stops did not fit or were beyond the scheduling limit." + shorter
    shared = ctx.attached.get("day")
    if target or (job.for_trip and shared):
        changes = [{"op": "move_to_ideas", "item_ref": job.replace_ref}] if target else []
        changes += [
            {
                "op": "add",
                "result_ref": visit.activity_id,
                "day": plan.on_date.isoformat(),
                "start": visit.start,
                "end": visit.end,
            }
            for plan, visit in (visits if job.for_trip else visits[:1])
        ]
        facts["preview"] = {
            "day": visits[0][0].on_date.isoformat(),
            "changes": changes,
            "cost_delta": None,
            "warnings": ["Entry price and day-specific opening hours are unchecked."],
        }
        if target:
            message = f"Draft replacement for {target['title']}. " + message
    elif shared:
        message += " This is only a draft in this chat; the trip is unchanged."
    return result(
        "partial" if left or any(visit.provisional for _, visit in visits) else "ok",
        note + message,
        options,
        days=plans,
        facts=facts,
        attribution=attribution,
    )


def replan(job, ctx):
    """Change a drafted plan and keep the rest: each day is timed again on its own."""
    old = ctx.plan
    days = [d for section in old.sections for d in section.days]
    cards = {o.id: o for section in old.sections for o in section.options}
    if job.day and job.day > len(days):
        return result("needs_input", f"That plan has {len(days)} days. Which of them should the stop go on?")
    removed = {*job.remove, job.replace_ref}
    stops = [[cards[k] for k in d.activity_ids] for d in days]
    scheduled = [o for day in stops for o in day]
    new = []
    for option in unique(previous_places(ctx)):
        if len(unique([*scheduled, *new, option])) > len(unique([*scheduled, *new])):
            new.append(option)
    spot = next(
        ((i, n) for i, day in enumerate(stops) for n, o in enumerate(day) if o.id == job.replace_ref), None
    )
    if job.replace_ref and not new:
        return result(
            "needs_input",
            "The replacement is missing or already in the plan. Which other place should go there?",
        )
    kept = [[o for o in day if o.id not in removed] for day in stops]
    extra = list(new)
    if spot:
        i, n = spot
        kept[i].insert(sum(o.id not in removed for o in stops[i][:n]), extra.pop(0))
    for option in extra:
        i = job.day - 1 if job.day else min(range(len(kept)), key=lambda day: len(kept[day]))
        kept[i].append(option)
    if job.duration_minutes is not None:
        kept = [[o.model_copy(update={"visit_minutes": job.duration_minutes}) for o in day] for day in kept]

    saved = old.facts.get("window", {})
    job = job.model_copy(
        update={**{k: v for k, v in saved.items() if k not in job.model_fields_set}, "replace_ref": None}
    )
    dates = [d.on_date for d in days]
    first = job.on
    if first is None and job.for_trip and not any(dates):
        first = ctx.attached.get("day")
    if first is not None:
        dates = [ctx.day(first) + timedelta(days=i) for i in range(len(days))]
    buffer = job.buffer_minutes
    if buffer is None:
        planned = None if "pace" in job.model_fields_set else old.facts.get("buffer_minutes")
        buffer = FREE_MINUTES[job.pace] if planned is None else planned

    items = attached_items(ctx)
    gaps = [available_gaps(job, date_, items) for date_ in dates]
    active = [o for day in kept for o in day]
    matrix, base = travel(job, ctx, items, gaps, active)
    plans, left = [], []
    for index, (day, date_, slots) in enumerate(zip(kept, dates, gaps), 1):
        (plan,), over = draft_days(day, [date_], [slots], matrix, buffer, base)
        plan.day = index
        plans.append(plan)
        left += over
    # Stops that never fitted stay listed, unless this call dealt with them.
    listed = {o.id for o in [*scheduled, *active]} | removed
    waiting = [
        cards[row["id"]]
        for row in old.facts.get("unscheduled", [])
        if row["id"] in cards and row["id"] not in listed
    ]
    options = [*active, *waiting]
    note = "Stops not named were kept on their days. "
    if any(o in scheduled for o in left):
        note = "Stops not named kept their days, except any that no longer fit. "
    if not options:
        return result("empty", "No stops are left in this plan.", days=plans)
    sections = [*old.sections, *(ctx.previous.sections if ctx.previous else [])]
    attribution = any(s.source_url == discovery.GEOAPIFY for s in sections)
    return timetable(
        job, ctx, options, plans, [*left, *waiting], buffer, note=note, attribution=attribution
    )


def schedule(job, ctx):
    if ctx.plan:
        return replan(job, ctx)
    if job.action == "schedule" and (job.replace_ref or "").startswith("r"):
        # A stop of a drafted plan, not of the trip: the new list already leaves it out.
        job = job.model_copy(update={"replace_ref": None})
    items = attached_items(ctx)
    target = items.get(job.replace_ref, {})
    if job.action == "revise" and not job.replace_ref:
        return result("needs_input", "Which stop on the selected day should I replace?")
    if target.get("status") == "booked":
        return result("needs_input", "That stop is booked. Which movable stop should I replace?")
    dates = schedule_dates(job, ctx, items)
    gaps = [available_gaps(job, date_, items) for date_ in dates]
    # Category is a discovery filter. A selected landmark may have no provider taxonomy.
    options = previous_places(ctx)
    if job.action == "revise" and len(options) != 1:
        return result("needs_input", "Which suggested place should replace that stop?")
    if not options:
        return result("needs_input", "Which places should I put into the itinerary?")
    if job.duration_minutes is not None:
        options = [option.model_copy(update={"visit_minutes": job.duration_minutes}) for option in options]
    if not any(gaps):
        return result("empty", "The existing trip items fill the requested window.", options)

    active = options[:SCHEDULE_LIMIT]
    matrix, base = travel(job, ctx, items, gaps, active)
    buffer = job.buffer_minutes if job.buffer_minutes is not None else FREE_MINUTES[job.pace]
    plans, left = draft_days(active, dates, gaps, matrix, buffer, base)
    left.extend(options[SCHEDULE_LIMIT:])
    return timetable(job, ctx, options, plans, left, buffer, target=target)


def itinerary(job: Itinerary, ctx: Inputs) -> Result:
    try:
        if job.action == "local":
            return discover(job, ctx)
        if job.action == "inspect":
            return inspect(job, ctx)
        if job.action == "reuse":
            return reuse(job, ctx)
        return schedule(job, ctx)
    except ProviderError as exc:
        available = previous_places(ctx)
        message = "The requested place source is unavailable right now."
        if isinstance(exc, SearchesFinished):
            message = "The monthly allowance for detailed place searches has run out."
            if job.action == "local" and (job.evidence == "rating" or job.require_open):
                message += " I can still suggest places without checking ratings or opening hours."
        if available:
            message += " These are earlier results and have not been rechecked."
        return result(
            "partial" if available else "error",
            message,
            available,
        )
    except ValueError as exc:
        message = str(exc)
        return result(
            "needs_input",
            (
                message
                if "\n" not in message and len(message) <= 200
                else "Check the dates and local times for this place request."
            ),
        )
