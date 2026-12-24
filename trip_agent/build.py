"""Join two one-way flights, arrange the days, price the plan and check it against the form."""
import heapq
import re
from dataclasses import dataclass, field
from itertools import product
from math import ceil, inf

from agents.budget import ledger, minor
from agents.routes import Drive, car_cost, distance, enrich, road_matrix, shortlist
from providers.provider import option_id
from schemas.planner import ActivityOption, Expense, FlightOption, HotelOption, TripPlan

from trip_agent.budget import fixed_minor, limits
from trip_agent.days import CODE_VISITS, USUAL, arrange, day_plans, meal_estimate
from trip_agent.form import FOOD_PER_DAY_MINOR, amount_minor, budget_lines, calendar_days, limit_minor, people, rupees
from trip_agent.models import Check, TripDay

ASSUMED_AIRPORT_LEG = Drive(35.0, 60, True)
ASSUMED_VISIT_KM = 12
FREE = {"free", "free entry", "free admission"}  # as agents.budget.ledger reads them
MAX_COMBINATIONS = 40  # flight pairs and hotels tried by the safety net, cheapest first
MATRIX_POINTS = 59  # the most sent to the route service in one request
NO_MONEY_NOTE = "Not enough money left for:"  # how days.arrange reports places it dropped for money
RESTAURANT_ROW = "Restaurants above the meal estimate"


@dataclass
class Built:
    plan: TripPlan
    out: FlightOption
    back: FlightOption
    stay: HotelOption
    checks: list[Check]
    uses_extra: bool
    problems: list[str]
    left_out: list[str]
    made_by: str
    days: list[TripDay] = field(default_factory=list)  # the final days, the ones to show
    notes: list[str] = field(default_factory=list)  # what arranging the days changed or left out
    picked: list[ActivityOption] = field(default_factory=list)  # best first
    must: list[ActivityOption] = field(default_factory=list)


def visits_wanted(form, activity_days):
    return CODE_VISITS[form.pace] * activity_days


def route_legs(trip, route):  # one airport each side
    pairs, _ = shortlist(trip, [route.origin_code], [route.destination_code])
    return [leg or ASSUMED_AIRPORT_LEG for leg in pairs[0][2]]


def pair(trip, out, back, route, legs):
    flight = out.model_copy(deep=True, update={
        "id": option_id("flight", out.id, back.id), "price": out.price + back.price,
        "title": ", ".join(dict.fromkeys([*out.title.split(", "), *back.title.split(", ")])),
        "cabin": out.cabin if out.cabin == back.cabin else None, "numbers": out.numbers + back.numbers,
        "return_minutes": back.duration_minutes, "return_stops": back.stops,
        "return_departure": back.departure, "return_arrival": back.arrival,
        "details": [*out.details, "Return", *back.details]})
    return enrich(flight, trip, route.origin_code, route.destination_code, legs)


def distances(options):
    """One matrix for hotels, places and restaurants, most needed first.

    Only the first MATRIX_POINTS go to the route service; legs of the others are estimated.
    """
    points = {o.id: o.coordinates for o in options if o.coordinates}
    matrix = road_matrix(dict(list(points.items())[:MATRIX_POINTS]))
    for a, b in product(points, repeat=2):
        if (a, b) not in matrix:
            km = distance(points[a], points[b]) * 1.35  # as agents.routes.road_matrix estimates
            matrix[a, b] = Drive(km, ceil(km * 60 / 35), True)
    return matrix


def counted_days(form, leaves, home):
    """Dates to pay for. Never fewer than the form's, so fixed_minor stays a lower bound across the date line."""
    return max(calendar_days(form), (home.date() - leaves.date()).days + 1)


def sights_money(form, trip, legs, out, back, stay, use_extra=False):
    """Paise left for tickets, sightseeing cars and restaurant excess, or None when not limited.

    A plan inside the traveler's own amount before sights keeps to the amount, unless use_extra.
    """
    if form.daily_spend:
        return None
    count = people(form)
    extra_dates = counted_days(form, out.departure, back.arrival or back.departure) - calendar_days(form)
    fixed = fixed_minor(form, trip, legs) + FOOD_PER_DAY_MINOR * count * extra_dates
    found = []
    for name in ("total", "itinerary"):
        if not (money := getattr(form, name)):
            continue
        spent = fixed
        if name == "total":
            spent += minor(out.price) + minor(back.price) + minor(stay.price)
        cap = amount_minor(money, count)
        if use_extra or spent > cap:
            cap = limit_minor(money, count)
        found.append(max(0, cap - spent))
    return min(found, default=None)


def itinerary_rows(form, route, days_count):
    """The rows that replace the ledger's estimates, or None to keep them."""
    if form.daily_spend:
        cost = form.daily_spend * 100 * people(form) * days_count
        basis = f"{people(form)} travelers × {days_count} days × {rupees(form.daily_spend * 100)}"
        return [Expense(name="Daily spending", basis=basis, kind="allowance", low_minor=cost, high_minor=cost)]
    if route.abroad and not (form.total or form.itinerary):
        return [Expense(name="Itinerary", basis="Not estimated outside India", kind="unknown")]
    return None


def price(form, route, plan, days_count, days):
    """Turn the ledger's plan into this feature's costs: no reserve, two one-way fares."""
    rows = [r for r in plan.expenses if r.name != "Reserve"]
    rows[0].basis = "Two one-way fares"
    if replaced := itinerary_rows(form, route, days_count):
        rows = [r for r in rows if r.name in ("Flights", "Accommodation")] + replaced
    meals = [s for day in days for s in day.stops if s.kind == "meal"]
    if high := sum(s.high_minor for s in meals):  # never set on days that are not costed
        rows.append(Expense(name=RESTAURANT_ROW, basis="Listed prices above ₹300 per person a meal",
                            kind="estimate", low_minor=sum(s.low_minor for s in meals), high_minor=high))
    plan.expenses = rows
    names = {r.name for r in rows} | {"Hotel taxes and fees"}
    plan.unknowns = [u for u in plan.unknowns if u in names]
    plan.unknowns += [r.name for r in rows if r.kind == "unknown" and r.name not in plan.unknowns]
    plan.low_minor = sum(r.low_minor or 0 for r in rows)
    plan.high_minor = sum(r.high_minor or 0 for r in rows)
    plan.over_target_minor = next((max(0, plan.high_minor - line.amount_minor)
                                   for line in budget_lines(form) if line.name == "total"), 0)


def check_costs(form, plan):
    cost = {r.name: r.high_minor or 0 for r in plan.expenses}
    boxes = {"total": plan.high_minor, "flights": cost["Flights"], "hotel": cost["Accommodation"],
             "itinerary": plan.high_minor - cost["Flights"] - cost["Accommodation"]}
    return [Check(name=line.name, amount_minor=line.amount_minor, limit_minor=line.limit_minor,
                  cost_minor=boxes[line.name], over_amount_minor=max(0, boxes[line.name] - line.amount_minor))
            for line in budget_lines(form)]


def find_problems(flight, days, checks, must, planned, short_of_money):
    found = [f"The {c.name} cost is {rupees(c.cost_minor)}, over your {c.name} limit of {rupees(c.limit_minor)}."
             for c in checks if c.cost_minor > c.limit_minor]
    if flight.arrival.replace(tzinfo=None) >= flight.return_departure.replace(tzinfo=None):
        found.append("The outbound flight lands after the return flight leaves.")
    if not any(s.kind == "visit" for day in days for s in day.stops):
        found.append("No visit fits the money left after flights, hotel, meals and airport cars."
                     if short_of_money else "No visit fits the available hours.")
    found += [f"{p.title} is a must but could not be scheduled." for p in must if p.id not in planned]
    return found


def build(form, trip, route, legs, out: FlightOption, back: FlightOption, stay: HotelOption,
          picked: list[ActivityOption], must=(), made_by="ai", matrix=None, drafts=(), rows=None, food=(),
          why=None, hours=USUAL) -> Built:
    """drafts and rows (row name -> option) are the AI's days; without them code writes the days."""
    flight = pair(trip, out, back, route, legs)
    picked, must, drafts, food, rows = list(picked), list(must), list(drafts), list(food), dict(rows or {})
    ordered = list({p.id: p for p in [*must, *picked]}.values())
    eaten = {o.id for o in food}
    drafted = [o for o in rows.values() if isinstance(o, ActivityOption) and o.id not in eaten]
    places = {p.id: p for p in [*drafted, *ordered]}
    matrix = distances([stay, *ordered, *drafted, *food]) if matrix is None else matrix
    costed = itinerary_rows(form, route, 0) is None

    def attempt(money):
        return arrange(trip, flight, stay, drafts, rows, picked, must, food, matrix, money, "ai", why,
                       costed=costed, hours=hours)

    def needed_by_musts(most):
        """What the musts cost alone, so that only they use the extra."""
        alone = arrange(trip, flight, stay, [], {}, [], must, [], matrix, most, "ai", hours=hours).days
        return sum(day.high_minor for day in alone) - len(alone) * meal_estimate(trip)[1]

    def musts_kept(arranged):
        return len({p.id for p in must} & {s.id for day in arranged.days for s in day.stops})

    money = sights_money(form, trip, legs, out, back, stay)
    arranged = attempt(money)
    if money is not None and musts_kept(arranged) < len({p.id for p in must}):
        more = sights_money(form, trip, legs, out, back, stay, use_extra=True)
        for cap in (min(more, max(money, needed_by_musts(more))), more):  # a wish is what the extra is for
            again = attempt(cap)
            if musts_kept(again) > musts_kept(arranged):
                arranged = again
            if musts_kept(arranged) == len({p.id for p in must}):
                break
    days = day_plans(arranged.days, trip, matrix, stay)
    days_count = counted_days(form, flight.departure, flight.return_arrival or flight.return_departure)
    plan = ledger(trip, flight, stay, days, places, days_count)
    price(form, route, plan, days_count, arranged.days)
    if ASSUMED_AIRPORT_LEG in legs and not form.daily_spend:
        plan.warnings.append("Some airport distances are unknown, so 35 km is assumed for each.")
    if any(d.incomplete_route for d in days) and not form.daily_spend:
        plan.warnings.append(f"Some distances are unknown, so at least {ASSUMED_VISIT_KM} km is assumed for each such leg.")
    checks = check_costs(form, plan)
    short = any(note.startswith(NO_MONEY_NOTE) for note in arranged.notes)
    return Built(plan=plan, out=out, back=back, stay=stay, checks=checks,
                 uses_extra=any(c.over_amount_minor for c in checks),
                 problems=find_problems(flight, arranged.days, checks, must, plan.places, short),
                 # Code offers every place found, so what it leaves out was nobody's choice.
                 left_out=[p.title for p in ordered if p.id not in plan.places] if made_by == "ai" else [],
                 made_by=made_by,
                 days=arranged.days, notes=arranged.notes, picked=picked, must=must)


def days_add_up(built, form, trip) -> bool:
    """Day costs + airport cars + meals on counted dates outside the days = the itinerary cost, low and high."""
    rows = {r.name: r for r in built.plan.expenses}
    if "Daily spending" in rows or "Itinerary" in rows:  # these replace the cost of single days
        return all(d.low_minor is None and d.high_minor is None for d in built.days)
    if any(d.low_minor is None or d.high_minor is None for d in built.days):
        return False
    flight = built.plan.flight
    outside = counted_days(form, flight.departure, flight.return_arrival or flight.return_departure) - len(built.days)
    low_meals, high_meals = meal_estimate(trip)
    fares, bed, cars = rows["Flights"], rows["Accommodation"], rows["Airport transfers"]
    return (
        sum(d.low_minor for d in built.days) + cars.low_minor + outside * low_meals
        == built.plan.low_minor - fares.low_minor - bed.low_minor
        and sum(d.high_minor for d in built.days) + cars.high_minor + outside * high_meals
        == built.plan.high_minor - fares.high_minor - bed.high_minor)


def visit_cost(trip, stay, place, matrix):
    """Roughly what one visit adds, to try the cheapest visits first."""
    price = (place.price_text or "").strip()
    listed = re.fullmatch(r"(?:₹|INR\s*)(\d+(?:,\d{3})*(?:\.\d{1,2})?)", price, re.I)
    ticket = 0 if price.casefold() in FREE else float(listed[1].replace(",", "")) if listed else 500
    legs = [matrix.get(leg) for leg in ((stay.id, place.id), (place.id, stay.id))]
    return ticket * (trip.adults + len(trip.child_ages)) + car_cost(
        trip, sum(leg.km if leg else ASSUMED_VISIT_KM for leg in legs))


def cheapest_plan(form, trip, route, legs, outbound, returning, hotels, places, hours=USUAL):
    """The safety net: the first low-cost combination with no problems, or None."""
    limit, fixed = limits(form), fixed_minor(form, trip, legs)

    def fits(out, back, stay):  # arithmetic that needs no build
        fares, bed = minor(out.price) + minor(back.price), minor(stay.price)
        return (out.arrival.replace(tzinfo=None) < back.departure.replace(tzinfo=None)
                and fares <= limit.get("flights", inf) and bed <= limit.get("hotel", inf)
                and fixed <= limit.get("itinerary", inf) and fares + bed + fixed <= limit.get("total", inf))

    known = [[o for o in options if o.price is not None] for options in (outbound, returning, hotels)]
    combinations = heapq.nsmallest(MAX_COMBINATIONS, (c for c in product(*known) if fits(*c)),
                                   key=lambda c: sum(o.price for o in c))
    matrix = distances([*{c[2].id: c[2] for c in combinations}.values(), *places])
    for out, back, stay in combinations:
        # One build is enough: arranging the days drops whatever the money does not cover.
        order = sorted(places, key=lambda p: visit_cost(trip, stay, p, matrix))
        built = build(form, trip, route, legs, out, back, stay, order, made_by="code", matrix=matrix, hours=hours)
        if not built.problems:
            return built
    return None
