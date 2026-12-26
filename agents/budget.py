"""Compare complete trips locally. Money is carried as integer hundredths."""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
import re

from agents.schedule import build_days
from agents.worker import rank_matches
from schemas.planner import Comparison, Expense, TripPlan
from providers.provider import option_id


def minor(amount):
    return int((Decimal(str(amount)) * 100).to_integral_value(rounding=ROUND_HALF_UP))


def ledger(trip, flight, hotel, days, places, calendar_days):
    party = trip.adults + len(trip.child_ages)
    rows, unknowns, warnings = [], [], []

    def add(name, basis, kind, low, high=None):
        if low is None:
            unknowns.append(name)
            kind = "unknown"
        rows.append(Expense(name=name, basis=basis, kind=kind, low_minor=low,
                            high_minor=high if high is not None else low))

    def amount(value):
        return minor(value) if value is not None else None

    add("Flights", "Round trip" if flight.return_departure else "One way only", "quote", amount(flight.price))
    add("Airport transfers", "Group car estimate, excluding tolls", "estimate",
        amount(flight.journey.transfer_cost if flight.journey else None))
    add("Accommodation", "Entire stay, all travelers", "quote", amount(hotel.price))
    if hotel.price is not None and not hotel.tax_inclusive:
        unknowns.append("Hotel taxes and fees")
    used = [d for d in days if d.visits]
    drives = [d.local_cost for d in used]
    add("Local travel", "Daily sightseeing routes including return to hotel", "estimate",
        minor(sum(drives)) if None not in drives else None)

    meals = party * calendar_days
    if trip.food_per_day is not None:
        food = minor(trip.food_per_day) * meals
        add("Meals", f"{party} travelers × {calendar_days} days × {trip.food_per_day:,}", "allowance", food)
    elif trip.currency == "INR":
        add("Meals", f"{meals} person-days at ₹500–900 each (assumed)", "estimate", meals*50000, meals*90000)
    else:
        add("Meals", "Set food per person per day", "unknown", None)

    known, missing = 0, 0
    for day in days:
        for visit in day.visits:
            place = places[visit.activity_id]
            price = (place.price_text or "").strip()
            if price.casefold() in {"free", "free entry", "free admission"}:
                continue
            match = re.fullmatch(r"(?:₹|INR\s*)(\d+(?:,\d{3})*(?:\.\d{1,2})?)", price, re.I)
            if match and trip.currency == "INR":
                known += minor(match[1].replace(",", "")) * party
            else:
                missing += 1
    if known or not missing:
        add("Admission", "Listed amounts assumed per traveler, including free entries", "estimate", known)
    if missing:
        count = missing * party
        if trip.ticket_per_visit is not None:
            add("Unpriced visits", f"{count} entries × {trip.ticket_per_visit:,}", "allowance",
                count * minor(trip.ticket_per_visit))
        elif trip.currency == "INR":
            add("Unpriced visits", f"{count} entries at ₹200–500 each (assumed)", "estimate",
                count * 20000, count * 50000)
        else:
            add("Unpriced visits", "Set a ticket allowance per person per visit", "unknown", None)

    if trip.extra_costs is not None:
        add("Extras", "Group allowance for baggage, permits, tolls and fees", "allowance", minor(trip.extra_costs))
    else:
        warnings.append("Baggage, permits, tolls and other extras excluded unless included in quotes.")
    if any(v.provisional for d in days for v in d.visits):
        warnings.append("Verify missing opening hours or travel times.")
    if not flight.return_departure:
        warnings.append("One-way airfare only. No return fare or return airport transfers included.")
    if flight.return_arrival and flight.return_departure and flight.return_arrival.date() > flight.return_departure.date():
        warnings.append("Return lands the next day. Meals include the arrival date at home.")
    quoted = sum(r.low_minor for r in rows if r.kind == "quote")
    low = sum(r.low_minor or 0 for r in rows)
    high = sum(r.high_minor or 0 for r in rows)
    target = trip.budget_summary()
    reserve_low = (target.target_minor if target else low) // 20
    reserve_high = (target.target_minor if target else high) // 20
    add("Reserve", "5% of group target" if target else "5% of priced expenses",
        "allowance", reserve_low, reserve_high)
    high += reserve_high
    journey_time = flight.journey.minutes if flight.journey else None
    minutes = None
    if journey_time is not None and not any(d.incomplete_route for d in used):
        minutes = journey_time + sum(d.travel_minutes for d in used)
    # The hotel search may have been ranked using a different flight or visit order.
    local = sum(drives) if None not in drives else None
    hotel = hotel.model_copy(update={
        "visit_count": sum(len(day.visits) for day in used),
        "travel_minutes": sum(day.travel_minutes for day in used) if not any(d.incomplete_route for d in used) else None,
        "local_cost": local,
        "effective_cost": round(hotel.price + local, 2) if local is not None and hotel.price is not None else None,
    })
    return TripPlan(
        id=option_id("plan", flight.id, hotel.id, *(k for d in days for k in d.activity_ids)),
        flight=flight, hotel=hotel, days=days, party=party, currency=trip.currency,
        places={k: places[k].title for d in days for k in d.activity_ids},
        place_media={k: places[k].media for d in days for k in d.activity_ids if places[k].media},
        coordinates={k: places[k].coordinates for d in days for k in d.activity_ids if places[k].coordinates},
        expenses=rows, quoted_minor=quoted, low_minor=low + reserve_low, high_minor=high,
        over_target_minor=max(0, high - target.target_minor) if target else 0,
        unknowns=unknowns, warnings=warnings, travel_minutes=minutes,
    )


@dataclass
class Candidate:
    plan: TripPlan
    preference: float
    convenience: float


def evaluate(plan, trip, places):
    matched = rank_matches(plan.hotel, trip.hotel_preferences) + rank_matches(plan.flight, trip.flight_preferences)
    interests = sum(rank_matches(places[k], trip.activity_preferences) for k in plan.places)
    preference = matched * 2 + interests + len(plan.places)
    stops = plan.flight.stops + (plan.flight.return_stops or 0)
    comfort = (plan.hotel.rating or 0) + int(plan.hotel.free_cancellation is True) - stops
    return Candidate(plan, preference, comfort)


def winners(candidates):
    # Avoid promoting missing data as savings. Only compare similarly complete estimates.
    gaps = min(len(c.plan.unknowns) for c in candidates)
    pool = [c for c in candidates if len(c.plan.unknowns) == gaps]
    def normalized(metric):
        values = [metric(c) for c in pool if metric(c) is not None]
        if len(values) < len(pool) or min(values) == max(values):
            return lambda c: 0
        return lambda c: (metric(c) - min(values)) / (max(values) - min(values))
    cost = normalized(lambda c: c.plan.high_minor)
    travel = normalized(lambda c: c.plan.travel_minutes)
    preference = normalized(lambda c: c.preference)
    comfort = normalized(lambda c: c.convenience)
    def balance(c):
        return 35*preference(c) + 15*comfort(c) - 30*cost(c) - 20*travel(c)
    def quality(c):
        return 35*comfort(c) + 30*preference(c) - 30*travel(c) - 5*cost(c)
    under = [c for c in pool if not c.plan.over_target_minor]
    balanced = max(under or pool, key=lambda c: (balance(c), -c.plan.high_minor))
    cheapest = min(pool, key=lambda c: (c.plan.high_minor, -balance(c)))
    premium = max(pool, key=lambda c: (quality(c), -c.plan.high_minor))
    result = []
    for c, name, reason in (
        (balanced, "Balanced", "Weighs visit and preference matches against travel time and cost."),
        (cheapest, "Budget", "Lowest upper estimate among comparable options."),
        (premium, "Comfort", "Prioritizes fewer stops, hotel quality, convenience and usable visits."),
    ):
        plan = c.plan
        if any(p.id == plan.id for p in result):
            continue
        plan.label = name
        plan.reason = reason
        if result:
            reference = result[0]
            delta = plan.high_minor - reference.high_minor
            if delta:
                plan.reason += f" {trip_money(plan.currency, abs(delta))} {'more' if delta > 0 else 'less'} than Balanced at the upper estimate."
            if reference.travel_minutes and plan.travel_minutes:
                saved = reference.travel_minutes - plan.travel_minutes
                if saved:
                    plan.reason += f" {abs(saved)} min {'less' if saved > 0 else 'more'} travel."
        result.append(plan)
    return result


def trip_money(currency, value):
    return f"{currency} {value / 100:,.2f}"


def compare(trip, work, sections, raw_activity, matrix, flight_lock=None, hotel_lock=None):
    result = Comparison(locked=[name for name, lock in (("Flight", flight_lock), ("Hotel", hotel_lock)) if lock])
    quotes = [s.fetched_at for s in sections.values() if s.fetched_at]
    result.oldest_quote = min(quotes, default=None)
    if not all(sections.get(k) and sections[k].options for k in ("flight", "hotel")) or not raw_activity:
        result.message = "A full estimate needs matching flights, hotels and places. Check the individual searches below."
        return result
    flights = [f for f in sections["flight"].options if not flight_lock or f.id == flight_lock]
    hotels = [h for h in sections["hotel"].options if not hotel_lock or h.id == hotel_lock]
    if not flights or not hotels:
        result.message = "A selected option is unavailable. Pick a replacement or reset your selections in Trip details."
        return result

    places = {p.id: p for p in raw_activity}
    variants = [raw_activity, sorted(raw_activity, key=lambda p: (p.price_text or "").lower() != "free"),
                sorted(raw_activity, key=lambda p: -(p.rating or 0))]
    budget = trip.budget_summary()
    eligible, rejected, seen = [], [], set()
    mismatched = 0
    unique_plans = set()
    for flight in flights:
        arrival = flight.arrival.date()
        start, end = date.fromisoformat(work["check_in"]), date.fromisoformat(work["check_out"])
        departure = flight.return_departure.date() if flight.return_departure else end
        if (start != arrival or end != departure or flight.departure.date() != trip.departure_date
                or (trip.trip_type == "round_trip" and not flight.return_departure)):
            mismatched += 1
            continue
        calendar_days = ((flight.return_arrival.date() if flight.return_arrival else departure)
                         - flight.departure.date()).days + 1
        if calendar_days < 1 or not 0 < (end - start).days < 30:
            continue
        schedule = {**work, "selected": flight.model_dump(mode="json"), "activity_start": str(arrival),
                    "activity_days": (end - start).days + 1,
                    "activity_end": str(departure) if flight.return_departure else None}
        for hotel in hotels:
            if hotel.currency != trip.currency or flight.currency != trip.currency:
                continue
            for variant in variants:
                key = (flight.id, hotel.id, tuple(p.id for p in variant))
                if key in seen:
                    continue
                seen.add(key)
                days = build_days(schedule, trip, variant, matrix, hotel)
                if not any(d.visits for d in days):
                    continue
                plan = ledger(trip, flight, hotel, days, places, calendar_days)
                if plan.id in unique_plans:
                    continue
                unique_plans.add(plan.id)
                result.checked += 1
                if budget and plan.high_minor > budget.ceiling_minor:
                    rejected.append(plan)
                else:
                    eligible.append(evaluate(plan, trip, places))
    # Try at most two smaller schedules before declaring the target infeasible.
    # Rebuild from the remaining visits so the driving costs and time windows stay valid.
    original = list(rejected)
    for reduction in (1, 2):
        if eligible or not original:
            break
        for prior in original:
            if len(prior.places) <= reduction:
                continue
            remaining = sorted((places[k] for k in prior.places), key=lambda p: (
                -rank_matches(p, trip.activity_preferences),
                (p.price_text or "").casefold() != "free", -(p.rating or 0)
            ))[:-reduction]
            flight = prior.flight
            schedule = {**work, "selected": flight.model_dump(mode="json"),
                        "activity_start": str(flight.arrival.date()), "activity_days": len(prior.days),
                        "activity_end": str(flight.return_departure.date()) if flight.return_departure else None}
            days = build_days(schedule, trip, remaining, matrix, prior.hotel)
            if not any(d.visits for d in days):
                continue
            last = flight.return_arrival.date() if flight.return_arrival else date.fromisoformat(work["check_out"])
            plan = ledger(trip, flight, prior.hotel, days, places, (last - flight.departure.date()).days + 1)
            if plan.id in unique_plans:
                continue
            unique_plans.add(plan.id)
            result.checked += 1
            plan.warnings.append(f"Reduced sightseeing from {len(prior.places)} to {len(plan.places)} visits to lower costs.")
            if plan.high_minor <= budget.ceiling_minor:
                eligible.append(evaluate(plan, trip, places))
            else:
                rejected.append(plan)
    if eligible:
        result.plans = winners(eligible)
        if result.plans[0].unknowns:
            result.message = "Partial estimates only. Unpriced items prevent a budget check."
        elif result.plans[0].over_target_minor:
            result.message = "Only flexible alternatives fit. The upper estimates exceed your target."
        else:
            result.message = "Compare group estimates including a 5% reserve. Prices can change."
    elif rejected:
        best = min(rejected, key=lambda p: (len(p.unknowns), p.high_minor))
        gap = best.high_minor - budget.ceiling_minor
        largest = max((r for r in best.expenses if r.high_minor and r.name != "Reserve"),
                      key=lambda r: r.high_minor, default=None)
        result.message = (f"No estimate fits the ceiling. The closest upper estimate is {trip_money(trip.currency, best.high_minor)}, "
                          f"{trip_money(trip.currency, gap)} above the limit. Try cheaper dates or a shorter stay.")
        if largest:
            result.message += f" Largest cost: {largest.name} ({trip_money(trip.currency, largest.high_minor)})."
        if result.locked:
            result.message += " Compare all again to release saved choices."
        if best.unknowns:
            result.message += " Still unpriced: " + ", ".join(best.unknowns) + "."
    else:
        result.message = "No compatible schedule fits these dates. Check arrival, hotel nights and time for visits."
    if mismatched:
        result.message += " Flights outside the quoted stay were skipped. Select one to refresh stay dates."
    return result
