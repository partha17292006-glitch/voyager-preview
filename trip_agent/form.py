"""Check the form, choose airports and turn a form into a Trip. No searches."""
from agents.routes import AIRPORTS, route_candidate
from schemas.planner import Trip
from voyager.airports import WORLD, main_airport, resolve, world

from trip_agent.models import BudgetLine, FormCheck, Route

FOOD_PER_DAY_MINOR = 90_000  # the high meal estimate in agents.budget.ledger
MAX_DAYS_AHEAD = 330
MAX_NIGHTS = 29
BUDGETS = ("total", "flights", "hotel", "itinerary")


def people(form):
    return form.adults + len(form.child_ages)


def calendar_days(form):
    return (form.back - form.leave).days + 1


def amount_minor(money, count):
    return money.amount * (count if money.basis == "person" else 1) * 100


def limit_minor(money, count):
    return money.amount * (count if money.basis == "person" else 1) * (100 + money.percent)


def minimum_spend_minor(form):
    """The least the itinerary can cost, before airport cars. daily_spend replaces the food estimate."""
    per_day = form.daily_spend * 100 if form.daily_spend else FOOD_PER_DAY_MINOR
    return per_day * people(form) * calendar_days(form)


def rupees(minor):
    return f"₹{minor / 100:,.2f}".removesuffix(".00")


def budget_lines(form):
    count = people(form)
    return [BudgetLine(name=name, amount_minor=amount_minor(money, count), limit_minor=limit_minor(money, count),
                       percent=money.percent, basis=money.basis)
            for name in BUDGETS if (money := getattr(form, name))]


def airport(place, fixed):
    """Return (airport code, None) or (None, a message for the form)."""
    code, question = resolve(place, fixed)
    if not question and (code := code or main_airport(place)):
        return code, None
    found = world(place) if question else []
    if not found:
        return None, "Enter a city or a three-letter airport code."
    names = ", ".join(f"{c} ({WORLD[c][0]})" for c in found[:6])
    return None, f"Please pick an airport for {place} and enter its three-letter code: {names}."


def airport_name(code):
    return WORLD[code][0] if code in WORLD else AIRPORTS[code][2]


def find_route(form):
    codes, errors = {}, {}
    for side in ("origin", "destination"):
        fixed = getattr(form, f"{side}_airport")
        codes[side], error = airport(getattr(form, side), fixed)
        if error:
            errors[f"{side}_airport" if fixed else side] = error
    if errors:
        return None, errors
    origin, destination = codes["origin"], codes["destination"]
    if origin == destination:
        return None, {"destination": f"Both places use the same airport ({origin}). Choose a different destination."}
    return Route(origin_code=origin, destination_code=destination, origin_name=airport_name(origin),
                 destination_name=airport_name(destination), abroad=destination not in AIRPORTS,
                 country=WORLD[destination][2] if destination in WORLD else None), {}


def to_trip(form, route):
    return Trip(
        origin=route_candidate(form.origin) or form.origin,
        destination=route_candidate(form.destination) or form.destination,
        departure_airport=route.origin_code, arrival_airport=route.destination_code,
        departure_date=form.leave, return_date=form.back, adults=form.adults, child_ages=list(form.child_ages),
        trip_type="round_trip", currency="INR", cabin=form.cabin, nonstop=form.nonstop or None,
        departure_window=form.leave_window, pace=form.pace)


def date_errors(form, today):
    errors = {}
    if form.leave < today:
        errors["leave"] = "The leaving date has already passed. Choose today or a later date."
    elif (form.leave - today).days > MAX_DAYS_AHEAD:
        errors["leave"] = f"We can only plan up to {MAX_DAYS_AHEAD} days ahead. Choose an earlier leaving date."
    if form.back <= form.leave:
        errors["back"] = "The return date must be after the leaving date."
    elif (form.back - form.leave).days > MAX_NIGHTS:
        errors["back"] = f"A trip can be at most {MAX_NIGHTS} nights. Choose an earlier return date."
    return errors


def traveler_errors(form):
    errors = []
    if people(form) > 9:
        errors.append("We can plan for up to 9 people, adults and children together.")
    if any(age < 2 for age in form.child_ages):
        errors.append("We can't plan for children under 2 yet.")
    return {"child_ages": " ".join(errors)} if errors else {}


def spend_errors(form, abroad):
    if abroad and not form.daily_spend and (form.total or form.itinerary):
        return {"daily_spend": "Our cost estimates are for India. For a trip abroad with a total or itinerary "
                               "budget, enter your spending per person per day."}
    return {}


def minimum_errors(form):
    least = minimum_spend_minor(form)
    what = "Your daily spending comes to" if form.daily_spend else "Food alone is estimated at"
    errors = {}
    for name in ("total", "itinerary"):
        money = getattr(form, name)
        if money and least > (limit := limit_minor(money, people(form))):
            errors[name] = (f"{what} {rupees(least)} for {people(form)} people over {calendar_days(form)} days, "
                            f"which is more than your {name} limit of {rupees(limit)}. Raise this budget.")
    return errors


def warnings(form):
    found, count = [], people(form)
    parts = sum(amount_minor(m, count) for m in (form.flights, form.hotel, form.itinerary) if m)
    if form.total and parts > amount_minor(form.total, count):
        found.append(f"Your separate budgets add up to {rupees(parts)}, more than your total of "
                     f"{rupees(amount_minor(form.total, count))}. Every plan must stay within both.")
    if count > 4:
        found.append(f"All {count} people are planned into one hotel room. Check the room size before booking.")
    return found


def check_form(form, today):
    route, errors = find_route(form)
    dates = date_errors(form, today)
    missing = spend_errors(form, route and route.abroad)
    errors |= dates | traveler_errors(form) | missing
    # Without usable dates or a daily figure for abroad, the least cost would be a wrong number.
    if not dates and not missing:
        errors |= minimum_errors(form)
    return FormCheck(errors=errors, warnings=warnings(form), route=route, budget=budget_lines(form))
