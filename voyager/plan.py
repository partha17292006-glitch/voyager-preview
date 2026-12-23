"""The living trip plan: confirmed facts, scope, results and selections for one chat.

Everything here is deterministic. The model proposes changes through tools and the
functions below decide what is valid, what is still missing and what to search.
"""
import json
import re
from datetime import date, timedelta
from typing import Literal

from pydantic import BaseModel, Field

from agents.router import indian_place
from agents.routes import AIRPORTS, route_candidate
from schemas.planner import Cabin, Section

SERVICES = ("flight", "hotel", "activity")
LABELS = {"flight": "flights", "hotel": "stays", "activity": "things to do"}


class Brief(BaseModel):
    """Facts the traveler confirmed. Missing means unknown, never a default."""
    origin: str | None = None
    destination: str | None = None
    country: str | None = None
    origin_airport: str | None = None
    destination_airport: str | None = None
    departure_date: date | None = None
    return_date: date | None = None
    round_trip: bool | None = None
    check_in: date | None = None
    check_out: date | None = None
    nights: int | None = None
    days: int | None = None
    adults: int | None = None
    child_ages: list[int] = Field(default_factory=list)
    rooms: int | None = None
    cabin: Cabin | None = None
    nonstop: bool | None = None
    departure_window: Literal["morning", "afternoon", "evening", "night"] | None = None
    currency: str | None = None
    budget: int | None = None
    budget_basis: Literal["group", "person"] | None = None
    budget_mode: Literal["strict", "flexible"] | None = None
    interests: str | None = None
    pace: Literal["relaxed", "balanced", "packed"] | None = None
    flight_preferences: str | None = None
    hotel_preferences: str | None = None
    required_amenities: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)  # lasting preferences that fit no other field


# A changed fact clears what depended on it, unless the same update restates it.
DEPENDS = {
    "origin": ("origin_airport",),
    "destination": ("destination_airport", "country", "itinerary_edits"),
    "round_trip": ("return_date",),
}
# Different ways to state when the trip ends. Stating one replaces the others.
ALTERNATIVES = (("check_out", "return_date", "nights", "days"),)
# Counts the traveler states as numbers. A quote with digits must contain the saved value.
STATED_NUMBERS = ("budget", "nights", "days", "rooms")
NOTES = 6


class TripPlan(BaseModel):
    scope: list[Section] = Field(default_factory=list)
    brief: Brief = Field(default_factory=Brief)
    sources: dict[str, str] = Field(default_factory=dict)  # field -> the traveler's words
    results: dict[str, dict] = Field(default_factory=dict)  # service -> dataset, status, request
    selected: dict[str, dict] = Field(default_factory=dict)  # flight/hotel -> chosen option
    itinerary: dict | None = None
    itinerary_edits: dict = Field(default_factory=lambda: {"skip": [], "must_see": []})
    estimate: dict | None = None
    assumed: dict[str, str] = Field(default_factory=dict)  # field -> how code read the traveler's words


# ---------------------------------------------------------------- derived facts

def stay(b: Brief):
    """Check-in and checkout derived from the same facts every service uses."""
    check_in = b.check_in or b.departure_date
    check_out = b.check_out
    if check_in and not check_out:
        if b.nights:
            check_out = check_in + timedelta(days=b.nights)
        elif b.return_date:
            check_out = b.return_date
        elif b.days and b.days > 1:
            check_out = check_in + timedelta(days=b.days - 1)
    return check_in, check_out


def trip_days(b: Brief):
    check_in, check_out = stay(b)
    if check_in and check_out:
        return (check_out - check_in).days + 1
    return b.days


def is_round_trip(plan):
    b = plan.brief
    if b.round_trip is not None:
        return b.round_trip
    if b.return_date:
        return True
    # Fares already found keep their direction. Adding a stay later must not change it silently.
    searched = plan.results.get("flight", {}).get("round_trip")
    if searched is not None:
        return searched
    # Flights requested together with a stay or itinerary of known length imply a return.
    return "flight" in plan.scope and len(plan.scope) > 1 and bool(stay(b)[1])


def return_date(plan):
    if not is_round_trip(plan):
        return None
    return plan.brief.return_date or stay(plan.brief)[1]


def in_india(place, code):
    """An Indian airport code or an Indian city, including misspellings such as "Bhubaneshwar"."""
    return bool(code and code in AIRPORTS) or bool(place and indian_place(route_candidate(place) or place))


def currency(b: Brief):
    if b.currency:
        return b.currency
    starts = b.origin or b.origin_airport
    if in_india(b.origin, b.origin_airport) or (not starts and in_india(b.destination, b.destination_airport)):
        return "INR"
    return None


# ---------------------------------------------------------------- checklist

def problems(plan: TripPlan, today: date):
    """Contradictions and impossible values. Each one blocks provider searches."""
    b, issues = plan.brief, []
    for field in ("departure_date", "return_date", "check_in", "check_out"):
        value = getattr(b, field)
        if value and value < today:
            issues.append(f"The {field.replace('_', ' ')} {value} has passed. Which new date?")
    if b.departure_date and b.return_date and b.return_date < b.departure_date:
        issues.append("The return date is before departure. Which date is wrong?")
    check_in, check_out = stay(b)
    if check_in and check_out and check_out <= check_in:
        issues.append("Checkout must be after check-in. Which dates should I use?")
    if check_in and check_out and (check_out - check_in).days > 30:
        issues.append("I can plan stays of up to 30 nights. Which dates should I use?")
    if b.nights and b.check_out and check_in and (b.check_out - check_in).days != b.nights:
        issues.append("The checkout date and number of nights disagree. Which is right?")
    if (b.origin and b.destination and b.origin.casefold() == b.destination.casefold()
            and "flight" in plan.scope):
        issues.append("The departure and destination are the same. Where are you flying from?")
    if b.rooms and b.adults and b.rooms > b.adults:
        issues.append("Each room needs at least one adult. How many rooms?")
    return issues


def assumptions(plan: TripPlan):
    """Readings the traveler did not state outright. Shown to them so a wrong one is caught early."""
    b, scope, found = plan.brief, plan.scope, []
    if "flight" in scope and b.round_trip is None and not b.return_date and is_round_trip(plan) and return_date(plan):
        found.append(f"Return flight on {return_date(plan):%a %d %b} assumed. Say if you need one way only.")
    if ("hotel" in scope and b.days and not (b.check_out or b.nights or b.return_date) and stay(b)[1]):
        found.append(f"{b.days} days read as {b.days - 1} nights, checking out {stay(b)[1]:%a %d %b}.")
    if not b.currency and currency(b) and scope:
        found.append(f"Prices in {currency(b)}.")
    return found + [v for k, v in plan.assumed.items() if getattr(b, k, None) is not None]


def budget_unclear(b: Brief):
    return bool(b.budget and not b.budget_basis and (b.adults or 1) + len(b.child_ages) > 1)


def missing(plan: TripPlan, services=None):
    """Required details for the requested services only, as (field, question)."""
    b = plan.brief
    services = services or plan.scope
    need = []

    def ask(field, question):
        if (field, question) not in need:
            need.append((field, question))

    if not services:
        ask("scope", "What would you like help with: flights, stays, things to do or a complete trip?")
    # An airport code is enough for flights. Stays and things to do need the city.
    if not (b.destination or (b.destination_airport and set(services) == {"flight"})):
        ask("destination", "Where would you like to go?")
    if "flight" in services:
        if not (b.origin or b.origin_airport):  # An airport code is enough to search.
            ask("origin", "Which city are you flying from?")
        if not b.departure_date:
            ask("departure_date", "Which date do you want to fly?")
        if b.round_trip and not return_date(plan):
            ask("return_date", "Which date do you want to fly back?")
    if "hotel" in services:
        check_in, check_out = stay(b)
        if not check_in:
            # With flights, check-in follows the flight date, so ask only for that.
            if not ("flight" in services and not b.departure_date):
                ask("check_in", "Which date do you check in?")
        elif not check_out:
            ask("nights", "How many nights will you stay?")
    if "activity" in services and not trip_days(b):
        ask("days", "How many days should the itinerary cover?")
    if services and not b.adults:
        ask("adults", "How many travelers (adults, and children's ages if any)?")
    if services and not currency(b):
        ask("currency", "Which currency should I show prices in?")
    return need


def optional(plan: TripPlan):
    """Useful but non-blocking. The agent may ask once or just proceed."""
    b, scope, extra = plan.brief, plan.scope, []
    if "flight" in scope and b.round_trip is None and not is_round_trip(plan):
        extra.append("whether they also need a return flight")
    if budget_unclear(b):
        extra.append("whether the budget is for everyone together or per person")
    if "activity" in scope and not b.interests:
        extra.append("interests for sightseeing")
    if set(scope) == set(SERVICES) and not b.budget:
        extra.append("overall budget")
    return extra


# ---------------------------------------------------------------- search requests

def requests(plan: TripPlan, services):
    """Provider requests built only from confirmed facts, consistent across services."""
    b = plan.brief
    money = currency(b)
    party = dict(adults=b.adults or 1, child_ages=list(b.child_ages), currency=money)
    check_in, check_out = stay(b)
    built = {}
    if "flight" in services:
        req = dict(service="flight", origin=b.origin or b.origin_airport,
                   destination=b.destination or b.destination_airport, **party)
        req["departure_date"] = b.departure_date.isoformat()
        back = return_date(plan)
        if back:
            req["return_date"] = back.isoformat()
        for key, value in (("departure_airport", b.origin_airport), ("arrival_airport", b.destination_airport),
                           ("cabin", b.cabin), ("nonstop", b.nonstop), ("departure_window", b.departure_window),
                           ("preferences", b.flight_preferences)):
            if value is not None:
                req[key] = value
        built["flight"] = req
    if "hotel" in services:
        req = dict(service="hotel", city=b.destination, check_in=check_in.isoformat(),
                   check_out=check_out.isoformat(), **party)
        for key, value in (("country", b.country), ("rooms", b.rooms), ("preferences", b.hotel_preferences)):
            if value is not None:
                req[key] = value
        if b.required_amenities:
            req["required_amenities"] = list(b.required_amenities)
        built["hotel"] = req
    if "activity" in services:
        req = dict(service="activity", destination=b.destination, days=trip_days(b), currency=money)
        if check_in:
            req["start_date"] = check_in.isoformat()
        # Pace only shapes the schedule, so changing it never needs another search.
        if b.interests:
            req["preferences"] = b.interests
        built["activity"] = req
    return built


def fingerprint(request):
    return json.dumps(request, sort_keys=True)


def stale(plan: TripPlan, service):
    """A saved result is stale once the facts behind its request changed."""
    saved = plan.results.get(service)
    if not saved or missing(plan, [service]) or problems(plan, date.min):
        return False
    current = requests(plan, [service]).get(service)
    return saved.get("request") != fingerprint(current)


# ---------------------------------------------------------------- views

def facts(plan: TripPlan):
    b, scope = plan.brief, plan.scope
    data = {k: v for k, v in b.model_dump(mode="json").items() if v not in (None, [], "")}
    check_in, check_out = stay(b)
    derived = {}
    if "hotel" in scope or "activity" in scope:
        if check_in and "check_in" not in data:
            derived["check_in"] = check_in.isoformat()
        if check_out and "check_out" not in data:
            derived["check_out"] = check_out.isoformat()
    if "activity" in scope and trip_days(b):
        derived["trip_days"] = trip_days(b)
    if "flight" in scope:
        derived["journey"] = "round trip" if is_round_trip(plan) else "one way"
        back = return_date(plan)
        if back and "return_date" not in data:
            derived["return_date"] = back.isoformat()
    if currency(b) and "currency" not in data:
        derived["currency"] = currency(b)
    return data, derived


NO_DESTINATION = ("No destination yet. If they are undecided, your reply must suggest two to four fitting places, each with "
                  "a short reason, before asking which one appeals.")


def summary(plan: TripPlan, today: date):
    """Compact model context: what is known, found, chosen and still missing."""
    brief, derived = facts(plan)
    results = {}
    for service, info in plan.results.items():
        row = {k: info[k] for k in ("status", "dataset_id", "count", "from_price", "currency") if info.get(k) is not None}
        if stale(plan, service):
            row["stale"] = "Facts changed since this search. Search again before relying on it."
        results[service] = row
    data = dict(scope=plan.scope, brief=brief, derived=derived)
    if results:
        data["results"] = results
    if plan.selected:
        data["selected"] = {k: {f: v[f] for f in ("title", "price", "currency") if f in v} for k, v in plan.selected.items()}
    if plan.itinerary:
        data["itinerary"] = {k: plan.itinerary[k] for k in ("dataset_id", "days", "visits") if k in plan.itinerary}
    if any(plan.itinerary_edits.values()):
        data["itinerary_edits"] = plan.itinerary_edits
    if plan.estimate:
        data["estimate"] = {k: v for k, v in plan.estimate.items() if k != "lines"}
    blocking = problems(plan, today) + [q for _, q in missing(plan)]
    data["missing"] = blocking
    if assumptions(plan):
        data["assumptions"] = assumptions(plan)
    if not plan.brief.destination:
        data["hint"] = NO_DESTINATION
    extra = optional(plan)
    if extra:
        data["could_ask"] = extra
    return data


def panel(plan: TripPlan, today: date):
    """Traveler-facing view for the Trip Plan panel. Only sections in scope appear."""
    if not plan.scope and not any(plan.brief.model_dump(exclude_defaults=True).values()):
        return None
    brief, derived = facts(plan)
    view = dict(scope=plan.scope, brief={**brief, **derived}, missing=[q for _, q in missing(plan)][:3],
                issues=problems(plan, today)[:2], assumptions=assumptions(plan)[:4], services={})
    for service in plan.scope:
        info = plan.results.get(service) or {}
        entry = dict(status=info.get("status", "not_searched"), count=info.get("count"),
                     from_price=info.get("from_price"), currency=info.get("currency"),
                     stale=stale(plan, service))
        if service in plan.selected:
            entry["selected"] = {k: v for k, v in plan.selected[service].items() if k != "view"}
        if service == "activity" and plan.itinerary:
            entry["itinerary"] = plan.itinerary
        view["services"][service] = entry
    if plan.estimate:
        view["estimate"] = plan.estimate
    return view


# ---------------------------------------------------------------- grounding

def words(text):
    return " ".join(re.sub(r"[^\w]+", " ", text.casefold()).split())


def grounded(quote, messages):
    """The quote must come from the traveler. Proves provenance, not interpretation."""
    needle = words(quote)
    return bool(needle) and any(needle in words(m) for m in messages)


# English month names or usual abbreviations, so "market" or "janvier" never read as a month.
MON = r"(?<![a-z])(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t|tember)?|" \
      r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)(?![a-z])"
TH = r"(?:st|nd|rd|th)?"
JOIN = r"\s*(?:[-–]|[a-z]{1,5})\s*"  # "9-12", "9 to 12", "9 se 12": one short joining word at most
DAY_MONTH = re.compile(rf"(?<!\d)(\d{{1,2}}){TH}(?:{JOIN}(\d{{1,2}}){TH})?\s*(?:of\s+)?{MON}")
MONTH_DAY = re.compile(rf"{MON}\s*(\d{{1,2}}){TH}(?!\d)(?:{JOIN}(\d{{1,2}}){TH}(?!\d))?")
NUMERIC_DATE = re.compile(r"(?<![\d/.])(\d{1,2})[/.](\d{1,2})(?:[/.](\d{2,4}))?(?![\d/.])")
MONTHS = "janfebmaraprmayjunjulaugsepoctnovdec"


def month_number(name):
    return MONTHS.index(name[:3]) // 3 + 1


def stated_days(text):
    """(day, month) pairs written in words, including ranges such as "9 to 12 Jan"."""
    pairs = set()
    for first, second, name in DAY_MONTH.findall(text):
        pairs |= {(int(d), month_number(name)) for d in (first, second) if d}
    for name, first, second in MONTH_DAY.findall(text):
        pairs |= {(int(d), month_number(name)) for d in (first, second) if d}
    return pairs


def next_occurrence(quote, value, today):
    """A day and month without a year means the next one, e.g. "9 Jan" said in December."""
    if value >= today or re.search(r"\b\d{4}\b", quote):
        return value
    try:
        later = value.replace(year=today.year)
        return later if later >= today else value.replace(year=today.year + 1)
    except ValueError:  # 29 February in a common year
        return value


def stated_date(quote, value, today):
    """Check a calendar date against the traveler's words. Returns (date, note) or (None, reason).

    The day number must be in the quote. A month written beside it, or a written year, must match too.
    Words without a day number ("next Friday") must arrive as a relative date that code computes.
    """
    text = quote.casefold()
    iso = re.findall(r"\b\d{4}-\d{2}-\d{2}\b", text)
    if iso:
        return (value, None) if value.isoformat() in iso else (None, f"{value} is not the date in the quote.")
    value = next_occurrence(quote, value, today)
    years = {int(y) for y in re.findall(r"(?<!\d)(20\d{2})(?!\d)", text)}
    if years and value.year not in years:
        return None, f"{value} is not in the year the traveler wrote."
    pairs, note = stated_days(text), None
    if not pairs:
        for a, b, _ in NUMERIC_DATE.findall(text):
            readings = {(int(a), int(b)), (int(b), int(a))}
            pairs |= {(d, m) for d, m in readings if 1 <= d <= 31 and 1 <= m <= 12}
            if len(readings) == 2 and all(1 <= m <= 12 for _, m in readings) and (value.day, value.month) in readings:
                note = f"{a}/{b} read as {value.day} {value:%B}."
    if pairs:
        if (value.day, value.month) in pairs:
            return value, note
        return None, f"{value} is not the day and month the traveler wrote."
    days = {int(d) for d in re.findall(r"(?<!\d)(\d{1,2})(?!\d)", text)}
    if not days:
        return None, ("The quote has no day number. Send a relative date (anchor, unit, value) for phrases like "
                      "'next Friday', or ask which day.")
    if value.day not in days:
        return None, f"{value} is not the day the traveler wrote."
    return value, None  # A month in another language is not checked. The traveler sees the saved date.


MULTIPLIERS = {"k": 1e3, "thousand": 1e3, "l": 1e5, "lac": 1e5, "lacs": 1e5, "lakh": 1e5, "lakhs": 1e5,
               "m": 1e6, "million": 1e6, "cr": 1e7, "crore": 1e7, "crores": 1e7}
AMOUNT = r"(\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s?(k|thousand|lakhs?|lacs?|l|m|million|cr|crores?)?(?![a-z])"
NUMBER = re.compile(r"(?<![\w.])" + AMOUNT, re.I)


def amount(digits, unit):
    return float(digits.replace(",", "")) * MULTIPLIERS.get((unit or "").casefold(), 1)


def numbers(text):
    """Every number written in the text, reading 60k and 1.5 lakh as amounts."""
    return {amount(d, u) for d, u in NUMBER.findall(text or "")}


def number_stated(quote, value):
    """Digits in a quote must include the saved count. Words such as "a week" are left to the model."""
    found = numbers(quote)
    return not found or float(value) in found


def shifted(anchor: date, unit, value):
    """Date arithmetic for relative phrases. A weekday means the value-th one after the anchor."""
    if unit == "days":
        return anchor + timedelta(days=value)
    if unit == "weeks":
        return anchor + timedelta(weeks=value)
    if unit == "months":
        year, month = divmod(anchor.year * 12 + anchor.month - 1 + value, 12)
        month += 1
        last = (date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)).day
        return date(year, month, min(anchor.day, last))
    if value < 1:
        raise ValueError("A weekday needs a value of 1 or more.")
    weekday = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday").index(unit)
    return anchor + timedelta(days=((weekday - anchor.weekday()) % 7 or 7) + 7 * (value - 1))
