"""Compose an explicitly requested draft from this turn's evidence, without another lookup."""

from datetime import datetime, timedelta
from decimal import Decimal

from agents.budget import minor
from assistant.catalog import rows
from travel.limits import FLIGHT_BEFORE, FLIGHT_AFTER


def covers(flight, fare, stay, rate, days):
    if (
        fare.get("price_basis") != "party_fare"
        or rate.get("price_basis") != "whole_stay"
        or not rate.get("nights")
    ):
        return False
    if any(fare.get(k) != rate.get(k) for k in ("adults", "child_ages")) or not fare.get("adults"):
        return False
    if flight.currency != stay.currency or not flight.return_departure or not flight.return_arrival:
        return False
    city = (fare.get("destination") or "").strip().casefold()
    if not city or city not in {
        (rate.get(k) or "").strip().casefold() for k in ("destination", "requested_area", "area")
    }:
        return False
    if flight.arrival.date().isoformat() != rate.get(
        "check_in"
    ) or flight.return_departure.date().isoformat() != rate.get("check_out"):
        return False
    earliest = flight.arrival.replace(tzinfo=None) + timedelta(minutes=FLIGHT_AFTER)
    latest = flight.return_departure.replace(tzinfo=None) - timedelta(minutes=FLIGHT_BEFORE)
    for day in days:
        if not day.on_date:
            return False
        for visit in day.visits:
            start = datetime.fromisoformat(f"{day.on_date}T{visit.start}")
            end = datetime.fromisoformat(f"{day.on_date}T{visit.end}")
            if start - timedelta(minutes=visit.travel_minutes) < earliest or end > latest:
                return False
    return True


def assemble(turn):
    candidates = {"flight": [], "hotel": []}
    schedules = []
    for ref in turn.shown:
        result = turn.catalog.read(ref, True)
        for section in result.sections:
            if section.days:
                schedules.append(section.days)
            if section.section not in candidates or section.historical:
                continue
            basis = result.facts.get("basis", {})
            for i, o in enumerate(rows(result), 1):
                if o.kind == section.section and o.price is not None:
                    candidates[o.kind].append((f"{ref}.{i}", o, basis))
    days = schedules[0] if len(schedules) == 1 else []
    incomplete = dict(
        message="I couldn't verify a matching return fare and whole-stay rate for this schedule. The individual results are still available."
    )
    if len(schedules) > 1:
        return incomplete
    best = None
    for fref, flight, fare in candidates["flight"]:
        for href, hotel, rate in candidates["hotel"]:
            if not covers(flight, fare, hotel, rate, days):
                continue
            total = minor(flight.price) + minor(hotel.price)
            if best is None or (
                turn.budget and total < best["known_minor"] and flight.currency == best["currency"]
            ):
                best = dict(
                    flight=fref,
                    stay=href,
                    known_minor=total,
                    currency=flight.currency,
                    party=fare["adults"] + len(fare.get("child_ages") or []),
                    nights=rate["nights"],
                    taxes_included=hotel.tax_inclusive,
                )
    if not best:
        return incomplete
    f, h = (turn.catalog.option(best[key]) for key in ("flight", "stay"))
    unit = best["currency"]
    money = lambda n: f"{unit} {Decimal(n)/100:,.2f}"
    unknown = ["local transport", "meals", "admission"]
    if not best["taxes_included"]:
        unknown.append("hotel taxes")
    best["unknown"] = unknown
    best["message"] = (
        f"{f.title} return + {h.title} for {best['nights']} nights, {best['party']} traveler(s). "
        f"Quoted subtotal {money(best['known_minor'])}. "
    )
    if turn.budget:
        if turn.currency == unit:
            delta = minor(turn.budget) - best["known_minor"]
            best.update(budget_minor=minor(turn.budget), balance_minor=delta)
            best["message"] += (
                f"{money(delta)} left before extras. " if delta >= 0 else f"Over budget by {money(-delta)}. "
            )
        else:
            best["message"] += "Budget currency unknown or different. "
    best["message"] += "Not priced here — " + ", ".join(unknown) + ". Check airport transfers."
    return best
