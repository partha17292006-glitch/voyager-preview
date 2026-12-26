"""Run one named trip through Plan My Trip on simulated searches and print the answer as text.

python -m evaluation.plan_demo <name> [--script] [--json FILE]
--script uses the fake AI and needs no key. No run makes a real search.
"""
import argparse
import os
import sys
from contextlib import nullcontext
from datetime import date
from pathlib import Path
from time import monotonic
from unittest.mock import patch
from uuid import uuid4

from dotenv import load_dotenv

from config.models import make_model
from evaluation.plan_fixtures import Script, simulated

from trip_agent.form import budget_lines, rupees
from trip_agent.graph import run_plan
from trip_agent.models import Money, PlanForm, PlanRequest
from trip_agent.search import Cache

TODAY = date(2026, 12, 24)


def form(destination, **changes):
    return PlanForm(**dict(origin="Delhi", destination=destination, leave=date(2027, 1, 10),
                           back=date(2027, 1, 14), adults=2) | changes)


TRIPS = {
    "jaipur": form("Jaipur", total=Money(amount=40_000)),
    "goa": form("Goa", flights=Money(amount=24_000, percent=5), hotel=Money(amount=14_000, percent=15),
                itinerary=Money(amount=20_000), leave=date(2027, 1, 17), back=date(2027, 1, 21)),
    "wishes": form("Goa", total=Money(amount=70_000, percent=10), interests="beaches and old churches",
                   notes="I would love to watch snow leopards from the hotel room."),
    "family": form("Jaipur", child_ages=[7, 13], total=Money(amount=22_000, basis="person", percent=20),
                   facilities=["pool"], pace="relaxed"),
    "impossible": form("Jaipur", total=Money(amount=12_000)),
    "waterfall": form("Kochi", total=Money(amount=90_000, percent=10), notes="A hotel near a waterfall."),
    "dubai": form("Dubai", destination_airport="DXB", daily_spend=6_000, total=Money(amount=250_000, percent=15),
                  nonstop=True, leave=date(2027, 1, 24), back=date(2027, 1, 28)),
}
# The fake AI cannot choose search words itself, so this trip's first answer is prepared.
PREPARED = {"waterfall": [{"wishes": [{"text": "A hotel near a waterfall"}], "hotel_search": "near a waterfall"}]}


def money(minor):
    return rupees(minor)


def stamp(moment):
    return f"{moment:%a %d %b %H:%M}"


def form_lines(trip):
    lines = ["FORM"]
    for name, value in trip.model_dump(mode="json", exclude_defaults=True).items():
        if isinstance(value, dict):
            basis = "per person" if value.get("basis") == "person" else "whole group"
            value = f"{rupees(value['amount'] * 100)}, {basis}, flexibility {value.get('percent', 0)}%"
        lines.append(f"  {name}: {value}")
    lines.append("LIMITS")
    lines += [f"  {line.name}: {money(line.amount_minor)}, never over {money(line.limit_minor)}"
              for line in budget_lines(trip)] or ["  none set"]
    return lines


def flight_line(label, flight_departure, arrival, stops, fare):
    stop = "nonstop" if not stops else f"{stops} stop(s)"
    return f"  {label}: {stamp(flight_departure)} -> {stamp(arrival)}, {stop}, {rupees(round(fare * 100))}"


def card_lines(card):
    plan, flight = card.trip, card.trip.flight
    lines = ["", f"PLAN {card.label}: {card.title} (made by {card.made_by})", f"  {card.summary}",
             f"  Airline: {flight.title} ({', '.join(flight.numbers)})",
             flight_line("Out ", flight.departure, flight.arrival, flight.stops, card.out_price),
             flight_line("Back", flight.return_departure, flight.return_arrival, flight.return_stops,
                         card.back_price),
             f"  Hotel: {plan.hotel.title}, rating {plan.hotel.rating}, {money(card.hotel_minor)} for the stay"
             + ("" if plan.hotel.tax_inclusive else " before taxes"),
             "  Day by day:"]
    for day in card.days:
        cost = "" if day.high_minor is None else f", {money(day.low_minor)} to {money(day.high_minor)}"
        lines.append(f"    Day {day.number}, {day.on_date:%a %d %b}, {day.kind} (by {day.made_by}): {day.title}{cost}")
        for stop in day.stops:
            travel = f", {stop.travel_minutes} min by car first" if stop.travel_minutes else ""
            facts = " | ".join(filter(None, [stop.price, stop.hours, stop.why]))
            lines.append(f"      {stop.start}-{stop.end} {stop.part}: {stop.name}{travel}" + (f" | {facts}" if facts else ""))
        lines += [f"      Note: {note}" for note in day.notes]
    lines.append("  Cost split:")
    for row in plan.expenses:
        cost = ("not estimated" if row.kind == "unknown" else money(row.low_minor) if row.low_minor == row.high_minor
                else f"{money(row.low_minor)} to {money(row.high_minor)}")
        lines.append(f"    {row.name}: {cost} ({row.basis})")
    lines.append(f"    Total (high estimate): {money(plan.high_minor)}")
    lines.append("  Limit checks:")
    lines += [f"    {c.name}: {money(c.cost_minor)} of {money(c.limit_minor)} allowed, "
              f"extra used {money(c.over_amount_minor)}" for c in card.checks] or ["    no budget set"]
    if card.uses_extra:
        lines.append(f"  Extra: {card.extra}")
    lines += [f"  Wish: {w.text} -> {w.status}" + (f' ("{w.quote}")' if w.quote else "") for w in card.wishes]
    lines += [f"  + {sentence}" for sentence in card.better] + [f"  - {sentence}" for sentence in card.worse]
    if card.left_out:
        lines.append(f"  Did not fit the days: {', '.join(card.left_out)}")
    lines += [f"  Check: {warning}" for warning in plan.warnings]
    return lines


def answer_lines(response):
    lines = ["", f"ANSWER: {response.status}", f"  {response.message}"]
    lines += [f"  Change: {sentence}" for sentence in response.change]
    lines += [f"  Error in {box}: {sentence}" for box, sentence in response.errors.items()]
    for card in response.plans:
        lines += card_lines(card)
    if response.reason:
        lines += ["", f"WHY PLAN A: {response.reason}"]
    if response.results:
        found = {name: len(options) for name, options in response.results}
        lines.append(f"Results found: {found}")
    lines += ["", "REMOVED"] + [f"  {line}" for line in response.removed]
    lines += ["", "NOTES"] + [f"  {note}" for note in response.notes]
    return lines


def real_model():
    load_dotenv()
    if not (model := make_model(agent=True)):  # agent: Groq's low-thinking setting, which its limits need
        sys.exit("No model key is set. Use --script to run without a key.")
    return model


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("name", choices=TRIPS)
    parser.add_argument("--script", action="store_true", help="use the fake AI")
    parser.add_argument("--json", metavar="FILE", help="also save the answer as JSON")
    args = parser.parse_args()
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    # The fake AI reads every row, whatever provider this computer is set up for.
    settings = patch.dict(os.environ, {"VOYAGER_PROVIDER": "openai"}) if args.script else nullcontext()
    model = Script(*PREPARED.get(args.name, [])) if args.script else real_model()
    trip = TRIPS[args.name]
    with settings, simulated():
        started = monotonic()
        response = run_plan(model, Cache(), PlanRequest(run_id=uuid4(), form=trip), TODAY)
        seconds = monotonic() - started
    print("\n".join(form_lines(trip) + answer_lines(response)))
    print(f"\nSearches: {response.searches}   AI calls: {response.ai_calls}   Seconds: {seconds:.1f}")
    if args.json:
        Path(args.json).write_text(response.model_dump_json(indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
