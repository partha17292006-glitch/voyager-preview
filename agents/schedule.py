"""Build local-time day plans and compare stays against the same visits."""
import math
import re
from datetime import date, timedelta
from itertools import permutations

from agents.routes import car_cost, city, distance, road_matrix
from agents.worker import rank_matches
from schemas.planner import DayPlan, FlightOption, Trip, Visit

WEEK = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def minutes(value):
    match = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", value.strip().lower())
    if not match:
        return None
    hour, minute, suffix = match.groups()
    h, m = int(hour), int(minute or 0)
    if m >= 60 or (suffix and not 1 <= h <= 12) or h > 23:
        return None
    if suffix:
        h = h % 12 + (12 if suffix == "pm" else 0)
    return h * 60 + m


def clock(value):
    return f"{value // 60:02d}:{value % 60:02d}"


def windows(raw):
    """Return None for unknown, [] for closed, or local opening intervals."""
    if not raw:
        return None
    value = " ".join(raw.lower().split())
    if "closed" in value:
        return []
    if value in {"open 24 hours", "24 hours"}:
        return [(0, 1440)]
    intervals = []
    for part in re.split(r"[,;]", value):
        ends = re.split(r"[-–—−]", part)
        if len(ends) != 2:
            return None
        start, end = map(minutes, ends)
        if start is None or end is None or start == end:
            return None
        if re.search("[ap]m", ends[1]) and not re.search("[ap]m", ends[0]):
            return None
        intervals.append((start, end if end > start else 1440))
    return sorted(intervals)


def travel(matrix, a, b):
    leg = matrix.get((a, b))
    return leg.minutes if leg else 20


def fit(order, bounds, base, matrix, day):
    start, limit, _ = bounds
    previous, now = base, start
    visits, total = [], 0
    for place in order:
        leg = travel(matrix, previous, place.id)
        total += leg
        raw = place.operating_hours.get(WEEK[day.weekday()]) if day else None
        slots = windows(raw)
        for opens, closes in (slots if slots is not None else [(0, 1440)]):
            begin = max(now + leg, opens)
            # Reserve lunch even when travel would cross the break.
            if now < 810 and begin + place.visit_minutes > 750:
                begin = max(810 + leg, opens)
            finish = begin + place.visit_minutes
            if finish <= min(limit, closes):
                break
        else:
            return None
        visits.append(Visit(activity_id=place.id, start=clock(begin), end=clock(finish),
                            travel_minutes=leg, hours=raw if slots is not None else None,
                            provisional=slots is None or (previous, place.id) not in matrix))
        now = finish + 10
        previous = place.id
    back = travel(matrix, previous, base)
    if now - 10 + back > limit:
        return None
    return total + back, finish, visits, back


def best_order(places, bounds, base, matrix, day):
    # Four stops at most, so we can check every order, including time windows.
    routes = (fit(order, bounds, base, matrix, day) for order in permutations(places))
    return min((route for route in routes if route), key=lambda route: route[:2], default=None)


def day_bounds(day, work, selected, hotel):
    start, limit, notes = 510, 1140, []
    if not day:
        return start, limit, ["Undated draft. Opening days need confirmation."]
    if selected and selected.arrival.date() == day:
        landing = selected.arrival
        transfer = selected.journey.arrival_transfer_minutes if selected.journey else None
        start = max(start, landing.hour * 60 + landing.minute + 60 + (transfer if transfer is not None else 60))
        notes.append("Arrival buffer includes baggage, transfer and settling in.")
    if work.get("activity_end") == day.isoformat():
        if not selected or not selected.return_departure:
            return start, 0, ["Return flight time pending. Keep this day free."]
        takeoff = selected.return_departure
        transfer = selected.journey.return_transfer_minutes if selected.journey else None
        limit = min(limit, takeoff.hour * 60 + takeoff.minute - 120 - (transfer if transfer is not None else 60))
        if limit > 0:
            notes.append(f"Leave for the airport by {clock(limit)}.")
    if hotel and work.get("check_in") == day.isoformat():
        checkin = minutes(hotel.check_in_time or "")
        start = max(start, (checkin if checkin is not None else 900) + 30)
        notes.append("Allow 30 min for check-in at " + (clock(checkin) if checkin is not None else "15:00 (assumed)") + ".")
    if hotel and work.get("check_out") == day.isoformat():
        checkout = minutes(hotel.check_out_time or "")
        limit = min(limit, (checkout if checkout is not None else 660) - 30)
        notes.append("Return for checkout by " + (clock(limit) if limit >= 0 else "departure") + ".")
    return start, limit, notes


def build_days(work, trip, places, matrix, hotel=None):
    base = hotel.id if hotel else "centre"
    selected = FlightOption.model_validate(work["selected"]) if work.get("selected") else None
    first = date.fromisoformat(work["activity_start"]) if work.get("activity_start") else None
    cap = {"relaxed": 1, "balanced": 2, "packed": 4}[trip.pace]
    pending, days = list(places), []
    for i in range(work["activity_days"]):
        day = first + timedelta(days=i) if first else None
        bounds = day_bounds(day, work, selected, hotel)
        plan = DayPlan(day=i+1, on_date=day, notes=bounds[2])
        days.append(plan)
        if bounds[1] <= bounds[0]:
            continue
        group, route = [], None
        for _ in range(cap):
            # Start with the highest-interest feasible place, then fill its surrounding area.
            choices = pending if not group else sorted(pending, key=lambda p: min(
                matrix[s.id, p.id].minutes if (s.id, p.id) in matrix else 10_000 for s in group
            ))
            for place in choices:
                candidate = best_order([*group, place], bounds, base, matrix, day)
                if candidate:
                    group.append(place)
                    pending.remove(place)
                    route = candidate
                    break
            else:
                break
        if route:
            plan.travel_minutes, _, plan.visits, plan.return_minutes = route
            plan.activity_ids = [visit.activity_id for visit in plan.visits]
            if plan.visits[0].start < "12:30" and plan.visits[-1].end > "13:30":
                plan.notes.append("Lunch and rest 12:30–13:30.")
            legs = [matrix.get(pair) for pair in zip([base] + plan.activity_ids, plan.activity_ids + [base])]
            if all(legs):
                plan.local_cost = car_cost(trip, sum(leg.km for leg in legs))
            else:
                plan.incomplete_route = True
                plan.notes.append("Missing coordinates. Allow 20 min per unknown leg and verify before travel.")
    return days


def rank_hotels(options, trip, plans):
    """Prioritize feasible coverage, then cost, travel time and verified features."""
    centre = city(trip.destination)
    coverage = {}
    for hotel in options:
        if centre and hotel.coordinates:
            hotel.centre_km = round(distance(centre, hotel.coordinates), 1)
        days = plans.get(hotel.id, [])
        used = [d for d in days if d.visits]
        coverage[hotel.id] = sum(len(d.visits) for d in used)
        if days:
            hotel.visit_count = coverage[hotel.id]
        if used and hotel.coordinates and not any(d.incomplete_route for d in used):
            hotel.travel_minutes = sum(d.travel_minutes for d in used)
            if all(d.local_cost is not None for d in used):
                hotel.local_cost = sum(d.local_cost for d in used)
                if hotel.price is not None:
                    hotel.effective_cost = round(hotel.price + hotel.local_cost, 2)
    use_effective = any(h.effective_cost is not None for h in options)
    use_time = any(h.travel_minutes is not None for h in options)
    scores = {h.id: 0 for h in options}
    for weight, metric in (
        (30, lambda h: h.effective_cost if use_effective else h.price),
        (25, lambda h: h.travel_minutes if use_time else h.centre_km),
    ):
        known = [metric(h) for h in options if metric(h) is not None]
        if not known:
            continue
        low, high = min(known), max(known)
        for h in options:
            value = metric(h)
            if value is not None:
                scores[h.id] += weight * (1 if low == high else (high-value)/(high-low))
    for h in options:
        if trip.hotel_preferences:
            scores[h.id] += 25 * rank_matches(h, trip.hotel_preferences)
        confidence = min(1, math.log10(1 + (h.reviews or 0)) / 3)
        scores[h.id] += 15 * min(1, (h.rating or 0)/5) * (0.7 + 0.3 * confidence)
        scores[h.id] += 5 * int(h.free_cancellation is True)
    options.sort(key=lambda h: (-coverage[h.id], -scores[h.id], h.id))


def coordinate_stays(work, hotels, activities, choice=None):
    trip = Trip.model_validate(work["trip"])
    stays = hotels.options if hotels and hotels.status == "ok" else []
    places = activities.options if activities and activities.status == "ok" else []
    points = {o.id: o.coordinates for o in [*stays, *places] if o.coordinates}
    centre = city(trip.destination)
    if centre:
        points["centre"] = centre
    matrix = road_matrix(points) if places else {}
    plans = {h.id: build_days(work, trip, places, matrix, h) for h in stays} if places else {}
    if stays:
        rank_hotels(stays, trip, plans)
        if choice:
            stays.sort(key=lambda h: h.id != choice)
        hotels.options = stays[:5]
        if plans:
            hotels.base_name = stays[0].title
            if choice:
                hotels.message += " Your selected hotel is shown first."
            else:
                hotels.message += " Ranked by visits that fit, then cost, travel, preferences, reviews and cancellation."
        elif any(h.centre_km is not None for h in stays):
            hotels.message += " Distances are straight-line estimates to the city centre."
        if any(h.price is not None and not h.tax_inclusive for h in stays):
            hotels.message += " Some quotes may exclude taxes and fees."
    if not places:
        return matrix
    best = stays[0] if stays else None
    days = plans[best.id] if best else build_days(work, trip, places, matrix)
    activities.base_name = best.title if best else ("city centre" if centre else "unconfirmed starting point")
    activities.days = days
    by_id = {p.id: p for p in places}
    activities.options = [by_id[k] for day in days for k in day.activity_ids]
    if not activities.options:
        activities.status = "empty"
        activities.message = "No visits fit the available hours. Try different dates, a longer stay or another base."
        return matrix
    activities.message = f"Starting from {activities.base_name}. Allow about 90 minutes per visit. Times are local."
    if any(d.modeled for d in matrix.values()):
        activities.message += " Travel estimates use 1.35 × straight-line distance at 35 km/h."
    elif matrix:
        activities.message += " Routing by openrouteservice / © OpenStreetMap contributors."
    if any(d.local_cost is not None for d in days):
        activities.message += f" Car estimate ₹{trip.transfer_rate}/km per four travelers, excluding tolls."
    if best and not best.coordinates:
        activities.message += " Hotel coordinates unavailable. Verify transfers before departure."
    if work.get("provisional_check_in"):
        activities.message += " Travel days are provisional until you choose a flight."
    return matrix
