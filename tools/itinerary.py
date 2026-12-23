"""Combine only explicitly referenced, compatible search results for this calculation."""
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from agents.budget import compare
from agents.router import prepare
from agents.routes import candidates, city_key
from agents.schedule import coordinate_stays
from core.registry import result_budget
from schemas.planner import Trip
from tools.results import Report, question


class Schedule(BaseModel):
    activity_dataset: str
    hotel_dataset: str | None = None
    flight_dataset: str | None = Field(None, description="Use a one-option view to schedule around a chosen flight.")
    pace: Literal["relaxed", "balanced", "packed"] | None = None


class Bundle(Schedule):
    hotel_dataset: str
    flight_dataset: str
    budget: int | None = Field(None, gt=0, le=10**10)
    budget_basis: Literal["group", "person"] | None = None
    budget_mode: Literal["strict", "flexible"] = "flexible"
    food_per_day: int | None = Field(None, ge=0, le=10**7)
    ticket_per_visit: int | None = Field(None, ge=0, le=10**7)
    extra_costs: int | None = Field(None, ge=0, le=10**9)


def source(catalog, key, kind):
    refs = catalog.resolve(key, {})
    if not refs or len({ref[0] for ref in refs}) != 1:
        raise ValueError(f"Choose one {kind} dataset or a view of it.")
    data = catalog.sources[refs[0][0]]
    if data.result.section != kind:
        raise ValueError(f"Expected a {kind} dataset.")
    group = data.result.model_copy(deep=True)
    group.options = [catalog.item(r).model_copy(deep=True) for r in refs]
    return data.trip, group


def same_place(a, b):
    return (city_key(a) or a.casefold()) == (city_key(b) or b.casefold())


def schedule(args, ctx):
    evidence = ctx.travel
    full = isinstance(args, Bundle)
    trips, results = {}, {}
    for kind in ("flight", "hotel", "activity"):
        key = getattr(args, kind + "_dataset")
        if key:
            try:
                trips[kind], results[kind] = source(evidence.catalog, key, kind)
            except ValueError as exc:
                return question(str(exc))
    a, h, f = trips["activity"], trips.get("hotel"), trips.get("flight")
    if len({t.currency for t in trips.values()}) != 1:
        return question("Use datasets in one currency.")
    if h and not same_place(a.destination, h.destination):
        return question("Choose visits and a stay in the same destination.")
    if f and not same_place(f.destination, a.destination) and f.destination not in candidates(a.destination, None):
        return question("The flight destination does not match the visits.")
    if f and h and (f.adults, f.child_ages) != (h.adults, h.child_ages):
        return question("The flight and stay have different traveler counts. Which party is traveling?")
    if f and not full and len(results["flight"].options) != 1:
        return question("Use query_results to select one flight, or omit the flight for a provisional itinerary.")
    start, end = h.hotel_dates(None, False) if h else (a.check_in_date, None)
    if h and ((a.check_in_date and a.check_in_date != start) or (end - start).days + 1 != a.days):
        return question("The stay and activity dates disagree. Which dates should I use?")
    if f and f.return_date and end and f.return_date != end:
        return question("The return flight and checkout dates disagree.")
    selected = results["flight"].options[0] if f and not full else None
    if selected and start and selected.arrival.date() != start:
        return question("The selected flight arrives on a different day than the visits.")
    party = h or f or a
    fields = args.model_dump(exclude_none=True, exclude={"flight_dataset", "hotel_dataset", "activity_dataset"})
    trip = Trip(**{**a.model_dump(), "adults": party.adults, "child_ages": party.child_ages,
                   "rooms": party.rooms, "hotel_preferences": h.hotel_preferences if h else None,
                   "check_in_date": start, "check_out_date": end,
                   "origin": f.origin if f else None, "departure_date": f.departure_date if f else None,
                   "return_date": f.return_date if f else None, "trip_type": f.trip_type if f else "one_way",
                   **fields})
    if trip.budget and not trip.budget_basis and trip.adults == 1 and not trip.child_ages:
        trip.budget_basis = "group"
    work, missing = prepare(trip, list(results), evidence.today, bool(f), selected)
    if missing:
        return question(missing[0])
    if h:
        results["hotel"].options = results["hotel"].options[:10]
    visits = results["activity"]
    places = visits.options = visits.options[:30]
    matrix = coordinate_stays(work, results.get("hotel"), visits)
    if full:
        bundle = compare(trip, work, results, places, matrix)
        key = "plans_" + uuid4().hex[:10]
        evidence.comparisons[key] = bundle
        return Report(status="ok" if bundle.plans else "empty", message=bundle.message, count=len(bundle.plans),
                      data=dict(dataset_id=key, checked=bundle.checked, plans=[
                          dict(label=p.label, flight=p.flight.title[:60], hotel=p.hotel.title[:60],
                               currency=p.currency, low=p.low_minor / 100, high=p.high_minor / 100,
                               unknowns=p.unknowns, days=len(p.days)) for p in bundle.plans]))

    if not visits.options:
        return Report(status="empty", message=visits.message)
    evidence.catalog.add(trip, visits, {"itinerary": args.model_dump(exclude_none=True)})
    names = {p.id: p.title for p in visits.options}
    days = [dict(day=d.day, date=str(d.on_date) if d.on_date else None, travel_minutes=d.travel_minutes,
                 visits=[f"{v.start}-{v.end} {names.get(v.activity_id, '')[:60]}" for v in d.visits]) for d in visits.days]
    report = Report(count=len(days), message=visits.message, data=dict(dataset_id=visits.dataset_id,
                    base=visits.base_name, days=len(days), rows=days))
    while days and len(report.model_dump_json()) > result_budget():
        days.pop()
        report.data["rows"] = days
        report.data["truncated"] = "Use present_results for the complete itinerary."
    return report
