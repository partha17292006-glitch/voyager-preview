"""Typed tools for the Voyager 5 agent. No tool calls another model."""
from datetime import date, timedelta
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from core.registry import Registry, Tool
from schemas.planner import Cabin, Section, Trip
from tools.chat import Calendar, Display, dates, present, wire_schema
from tools.itinerary import Bundle, Schedule, schedule
from tools.requests import Search, search
from tools.results import Query, Report, query_results, question
from voyager.airports import resolve
from voyager.plan import (ALTERNATIVES, DEPENDS, NO_DESTINATION, NOTES, SERVICES, STATED_NUMBERS, Brief, TripPlan,
                          assumptions, budget_unclear, currency, facts, fingerprint, grounded, is_round_trip, missing,
                          number_stated, problems, requests, shifted, stale, stated_date, stay, trip_days, words)

DATE_FIELDS = ("departure_date", "return_date", "check_in", "check_out")
LIST_FIELDS = ("child_ages", "required_amenities", "notes")
Day = str | int
PREVIEW_ROWS = 6
Text = Field(None, min_length=1, max_length=300)
LABEL = {"departure_date": "Departure", "return_date": "Return", "check_in": "Check-in", "check_out": "Checkout"}


class RelativeDate(BaseModel):
    """Phrases such as "next Friday" or "4 days after we land". Code does the arithmetic."""
    anchor: str = Field("today", description="today, a saved date field or YYYY-MM-DD.")
    unit: Literal["days", "weeks", "months", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday",
                  "sunday"]
    value: int = Field(ge=-366, le=366, description="For a weekday, 1 is the first after the anchor.")


When = str | RelativeDate
DATE_HELP = "YYYY-MM-DD for a date they named, or a relative date."


class BriefUpdate(BaseModel):
    quotes: dict[str, str] = Field(
        description="Field name -> the traveler's exact words for it. Also 'services', 'clear' and 'notes' when used.")
    scope: list[Section] | None = Field(None, max_length=3, description="Replace the services the traveler wants.")
    add_services: list[Section] | None = Field(None, max_length=3)
    remove_services: list[Section] | None = Field(None, max_length=3)
    new_trip: bool = Field(False, description="Only for an unrelated trip. Forgets the plan.")
    clear: list[str] | None = Field(None, max_length=12, description="Fields the traveler withdrew.")
    origin: str | None = Field(None, min_length=1, max_length=120)
    destination: str | None = Field(None, min_length=1, max_length=120)
    country: str | None = Field(None, min_length=2, max_length=60, description="Destination country.")
    origin_airport: str | None = Field(None, pattern="^[A-Za-z]{3}$", description="IATA code.")
    destination_airport: str | None = Field(None, pattern="^[A-Za-z]{3}$", description="IATA code.")
    departure_date: When | None = Field(None, description=DATE_HELP)
    return_date: When | None = None
    round_trip: bool | None = None
    check_in: When | None = Field(None, description="Only if not the departure date.")
    check_out: When | None = None
    nights: int | None = Field(None, ge=1, le=30)
    days: int | None = Field(None, ge=1, le=30, description="Trip length in calendar days.")
    adults: int | None = Field(None, ge=1, le=9)
    child_ages: list[int] | None = Field(None, max_length=8)
    rooms: int | None = Field(None, ge=1, le=9)
    cabin: Cabin | None = None
    nonstop: bool | None = Field(None, description="True only if connections are unacceptable.")
    departure_window: Literal["morning", "afternoon", "evening", "night"] | None = None
    currency: str | None = Field(None, pattern="^[A-Za-z]{3}$")
    budget: int | None = Field(None, gt=0, le=10**10, description="Whole currency units.")
    budget_basis: Literal["group", "person"] | None = None
    budget_mode: Literal["strict", "flexible"] | None = None
    interests: str | None = Text
    pace: Literal["relaxed", "balanced", "packed"] | None = None
    flight_preferences: str | None = Text
    hotel_preferences: str | None = Text
    required_amenities: list[str] | None = Field(None, max_length=8, description="Only ones they insist on.")
    notes: list[str] | None = Field(None, max_length=3, description="Lasting wishes no other field fits.")


def ordered(services):
    return [s for s in SERVICES if s in services]


def reset_downstream(plan: TripPlan):
    """Quotes and schedules that no longer match the facts must not be reused silently."""
    for service in list(plan.selected):
        if stale(plan, service):
            del plan.selected[service]
    if any(stale(plan, s) for s in plan.results):
        plan.itinerary = None
        plan.estimate = None


def same(a, b):
    if isinstance(a, str) and isinstance(b, str):
        return a.casefold() == b.casefold()
    return a == b


def anchor_date(name, brief, today):
    if name == "today":
        return today
    if name in DATE_FIELDS:
        working = Brief.model_construct(**brief)
        check_in, check_out = stay(working)
        return {"check_in": check_in, "check_out": check_out}.get(name) or brief.get(name) or \
            (return_date_of(working) if name == "return_date" else None)
    return date.fromisoformat(name)


def return_date_of(brief):
    return brief.return_date or stay(brief)[1]


LEAVE_OUT = ("Not saved: {}. Leave these out. Never ask the traveler to repeat, quote or confirm their wording. "
             "If one of these details is still needed, ask about the detail itself in plain words.")


def update_brief(args: BriefUpdate, ctx):
    """Save every supported fact. A field without support is skipped and reported, never blocking the rest."""
    e = ctx.travel
    quotes = args.quotes
    reserved = {"quotes", "scope", "add_services", "remove_services", "new_trip", "clear", "notes"}
    given = {f: getattr(args, f) for f in args.model_dump(exclude_none=True, exclude=reserved)}
    scoping = args.scope is not None or bool(args.add_services or args.remove_services) or args.new_trip
    latest = e.traveler_text[-1:]
    rejected = {}

    def supported(key):
        quote = quotes.get(key)
        if not quote:
            rejected[key] = "no quote from the traveler"
        elif not grounded(quote, e.traveler_text):
            rejected[key] = "quote must be copied verbatim from the traveler's messages"
        return key not in rejected

    def recent(key):
        return grounded(quotes[key], latest)

    scope_ok = False
    if scoping and supported("services"):
        if e.plan.scope and not args.new_trip and not recent("services"):
            rejected["services"] = "only the traveler's latest message can change the services"
        else:
            scope_ok = True
    plan = TripPlan() if args.new_trip and scope_ok else e.plan.model_copy(deep=True)
    before = plan.brief.model_dump()
    brief = dict(before)
    if args.clear:
        if [f for f in args.clear if f not in brief]:
            rejected["clear"] = "clear accepts brief field names only"
        elif supported("clear") and not recent("clear"):
            rejected["clear"] = "only the traveler's latest message can withdraw facts"
        if "clear" not in rejected:
            for field in args.clear:
                brief[field] = [] if field in LIST_FIELDS else None

    readings, accepted = {}, set()
    # Calendar dates first, so a relative date may count from a date stated in the same message.
    for field, value in sorted(given.items(), key=lambda item: isinstance(item[1], RelativeDate)):
        if not supported(field):
            continue
        quote = quotes[field]
        if field in DATE_FIELDS and isinstance(value, RelativeDate):
            try:
                start = anchor_date(value.anchor, brief, e.today)
                if not start:
                    rejected[field] = f"{value.anchor} is not known yet, so it cannot be worked out"
                    continue
                value = shifted(start, value.unit, value.value)
            except (ValueError, OverflowError):
                rejected[field] = "use a valid anchor and a positive weekday count"
                continue
            readings[field] = f'{LABEL[field]} {value:%a %d %b %Y}, from "{quote[:60]}".'
        elif field in DATE_FIELDS:
            try:
                value = date.fromisoformat(value)
            except ValueError:
                rejected[field] = "must be YYYY-MM-DD or a relative date"
                continue
            value, note = stated_date(quote, value, e.today)
            if value is None:
                rejected[field] = (f"{note} Use the date in their words. Without a stated day, send a relative date "
                                   "or ask which day. Save a trip length as nights or days")
                continue
            if note:
                readings[field] = note
        elif isinstance(value, str):
            value = value.strip()
            if field in ("currency", "origin_airport", "destination_airport"):
                value = value.upper()
        elif field == "child_ages" and any(not 0 <= age <= 17 for age in value):
            rejected[field] = "children's ages must be between 0 and 17"
            continue
        if field in STATED_NUMBERS and not number_stated(quote, value):
            rejected[field] = (f"{value} is not a number in its quote. Save what they said, such as the dates, "
                               "and code works out lengths")
            continue
        if before[field] not in (None, [], "") and not same(value, before[field]) and not recent(field):
            rejected[field] = f"already {before[field]}; only the traveler's latest message can change it"
            continue
        brief[field] = value
        accepted.add(field)
    if args.notes and supported("notes"):
        kept = [n for n in brief["notes"] if words(n) not in map(words, args.notes)]
        brief["notes"] = (kept + [n.strip()[:120] for n in args.notes if n.strip()])[-NOTES:]

    if "return_date" in accepted and "round_trip" not in accepted:
        brief["round_trip"] = True
    moved = {f for f in accepted if not same(brief[f], before[f])}
    reset_edits = False
    for key, dependents in DEPENDS.items():
        if key in moved:
            for dependent in dependents:
                if dependent == "itinerary_edits":
                    reset_edits = True
                elif dependent not in accepted:
                    brief[dependent] = None
    for group in ALTERNATIVES:
        if set(group) & accepted:
            for field in set(group) - accepted:
                brief[field] = None
    try:
        plan.brief = Brief.model_validate(brief)
    except ValidationError:
        return question("One of the facts has an invalid value. Nothing was saved.")

    if scope_ok:
        scope = set(plan.scope if args.scope is None else args.scope)
        scope |= set(args.add_services or [])
        scope -= set(args.remove_services or [])
        plan.scope = ordered(scope)
    for service in list(plan.results):
        if service not in plan.scope:
            plan.results.pop(service)
            plan.selected.pop(service, None)
    if "activity" not in plan.scope:
        plan.itinerary = None
    if reset_edits:
        plan.itinerary_edits = {"skip": [], "must_see": []}  # Place names belong to the old city.
    changed = sorted(k for k, v in plan.brief.model_dump().items() if v != before[k])
    for field in changed:
        plan.sources[field] = quotes.get(field, quotes.get("clear", ""))[:200]
        plan.assumed.pop(field, None)
    plan.assumed.update(readings)
    reset_downstream(plan)
    e.plan = plan
    e.revision += 1
    _, derived = facts(plan)
    extra = {} if plan.brief.destination else {"hint": NO_DESTINATION}
    if readings:
        extra["check_with_traveler"] = list(readings.values())
    if rejected:
        extra["not_saved"] = rejected
    saved = bool(changed or scope_ok)
    message = "Saved." if saved else "No new facts."
    if rejected:
        message += " " + LEAVE_OUT.format("; ".join(f"{k} ({v})" for k, v in rejected.items()))
    return Report(status="needs_input" if rejected and not saved else "ok", message=message, data=dict(
        changed=changed, scope=plan.scope, derived=derived, **extra,
        missing=problems(plan, e.today) + [q for _, q in missing(plan)],
        ready_to_search=[s for s in plan.scope if (s not in plan.results or stale(plan, s))
                         and not missing(plan, [s]) and not problems(plan, e.today)]))


class SearchArgs(BaseModel):
    services: list[Section] = Field(min_length=1, max_length=3)
    departure_dates: list[Day] | None = Field(
        None, min_length=1, max_length=6, description="Only to compare several flight dates. Omit for the saved date.")
    refresh: bool = Field(False, description="Recheck prices instead of reusing saved results.")


def pages_by_service(report, services):
    """Previews can be trimmed to an ID, so rely on the page key for the service."""
    if not isinstance(report.data.get("services"), dict):
        return {services[0]: [report]}
    grouped = {}
    for name, page in report.data["services"].items():
        grouped.setdefault(name.split("_", 1)[1], []).append(Report.model_validate(page))
    return grouped


def lighten(report):
    """The model needs a sample and statistics. Full datasets stay queryable and cards show by themselves."""
    services = report.data.get("services")
    pages = [page["data"] for page in services.values()] if isinstance(services, dict) else [report.data]
    for data in pages:
        for field in ("display", "request"):
            data.pop(field, None)
        rows = data.get("rows")
        if rows and len(rows) > PREVIEW_ROWS:
            data["rows"] = rows[:PREVIEW_ROWS]
            data["returned"] = data["next_offset"] = PREVIEW_ROWS
    return report


def flight_dates(request, plan, today, departures):
    """One request per departure. A trip of fixed length keeps its length on every date."""
    built = []
    length = trip_days(plan.brief) if is_round_trip(plan) and not plan.brief.return_date else None
    for value in departures:
        day = today + timedelta(days=value) if isinstance(value, int) else date.fromisoformat(value)
        item = dict(request, departure_date=day.isoformat())
        if length:
            item["return_date"] = (day + timedelta(days=length - 1)).isoformat()
        built.append(item)
    return built


def with_airports(plan, request):
    """Fill in airport codes for cities outside the local directory, or return a question."""
    b = plan.brief
    for place, fixed, country, key in ((b.origin, b.origin_airport, None, "departure_airport"),
                                       (b.destination, b.destination_airport, b.country, "arrival_airport")):
        code, issue = resolve(place, fixed, country)
        if issue:
            return issue
        if code:
            request[key] = code
    return None


def search_travel(args: SearchArgs, ctx):
    e = ctx.travel
    plan = e.plan
    services = ordered(args.services)
    if args.departure_dates and "flight" not in services:
        return question("departure_dates applies to flights only.")
    plan.scope = ordered(set(plan.scope) | set(services))
    if args.departure_dates and not plan.brief.departure_date:
        # Comparing dates is a valid way to search before one is chosen.
        try:
            first = flight_dates({}, plan, e.today, args.departure_dates[:1])[0]["departure_date"]
        except (ValueError, OverflowError):
            return question("departure_dates must be YYYY-MM-DD or whole days from today.")
        plan = plan.model_copy(deep=True)
        plan.brief.departure_date = date.fromisoformat(first)
        if services != ["flight"]:
            return question("Compare flight dates first. Stays and visits need one chosen departure date.")
    blocking = problems(plan, e.today) + [q for _, q in missing(plan, services)]
    if blocking:
        e.last_status = "needs_input"
        return Report(status="needs_input", message="Ask the traveler first. No searches ran.",
                      data={"missing": blocking})
    plain = requests(plan, services)
    batch = [dict(plain[s]) for s in services]
    try:
        if "flight" in services:
            issue = with_airports(plan, batch[0])
            if issue:
                e.last_status = "needs_input"
                return question(issue + " No searches ran.")
            if args.departure_dates:
                batch[:1] = flight_dates(batch[0], plan, e.today, args.departure_dates)
        batch = Search.model_validate({"requests": batch, "refresh": args.refresh})
    except (ValueError, OverflowError):
        return question("The confirmed facts are not enough to search. Ask for the missing detail.")
    report = search(batch, ctx)
    if report.status == "needs_input" and not report.data:
        return report
    round_trip = is_round_trip(plan)
    plan = e.plan  # Compared dates are candidates, never a confirmed departure.
    for service, pages in pages_by_service(report, services).items():
        keys = [p.data["dataset_id"] for p in pages if p.data.get("dataset_id")]
        refs = [ref for key in keys for ref in (e.catalog.resolve(key, {}) or [])]
        key = keys[0] if len(keys) == 1 else (e.catalog.view(refs) if refs else None)
        prices = [e.catalog.item(ref).price for ref in refs]
        prices = [p for p in prices if p is not None]
        statuses = {p.status for p in pages}
        old = plan.results.get(service, {})
        previous = old.get("dataset_id")
        if not key and "error" in statuses and previous and old.get("request") == fingerprint(plain[service]):
            continue  # A failed refresh must not discard matching quotes.
        plan.results[service] = dict(
            status="ok" if key else (statuses.pop() if len(statuses) == 1 else "partial"),
            dataset_id=key, count=len(refs), from_price=min(prices) if prices else None,
            currency=currency(plan.brief), request=fingerprint(plain[service]),
            message=" ".join(p.message for p in pages)[:300])
        if service == "flight":
            plan.results[service]["round_trip"] = round_trip
        if key and key != previous:
            plan.selected.pop(service, None)
            e.searched.append(service)
    plan.itinerary = plan.estimate = None
    e.revision += 1
    lighten(report)
    if e.searched:
        report.message = (report.message + " The top options are displayed automatically.").strip()
        if assumptions(plan):
            report.message += " Tell the traveler these assumptions in one short sentence: " + " ".join(assumptions(plan))
    return report


class Choice(BaseModel):
    service: Literal["flight", "hotel"]
    position: int = Field(ge=1, description="One-based position in the dataset or displayed view.")
    dataset_id: str | None = Field(None, description="Dataset or view ID. Defaults to the latest search.")


def choose_option(args: Choice, ctx):
    e = ctx.travel
    plan = e.plan
    key = args.dataset_id or plan.results.get(args.service, {}).get("dataset_id")
    refs = e.catalog.resolve(key, {}) if key else None
    if not refs:
        return question(f"There are no saved {args.service} results to choose from.")
    if args.position > len(refs):
        return question(f"Choose a position from 1 to {len(refs)}.")
    ref = refs[args.position - 1]
    item = e.catalog.item(ref)
    if item.kind != args.service:
        return question(f"That position is not a {args.service}.")
    choice = dict(view=e.catalog.view([ref]), id=item.id, title=item.title, price=item.price, currency=item.currency)
    if item.kind == "flight":
        choice.update(departure=item.departure.isoformat(timespec="minutes"),
                      arrival=item.arrival.isoformat(timespec="minutes"), stops=item.stops,
                      numbers=item.numbers[:4])
        if item.return_departure:
            choice["return_departure"] = item.return_departure.isoformat(timespec="minutes")
    else:
        choice.update(rating=item.rating)
    plan.scope = ordered(set(plan.scope) | {args.service})
    picked = item.departure.date() if item.kind == "flight" else None
    if picked and picked != plan.brief.departure_date:
        # Choosing one of several compared dates confirms that departure.
        plan.brief.departure_date = picked
        plan.sources["departure_date"] = "Chosen flight"
        if item.return_departure and plan.brief.return_date:
            plan.brief.return_date = item.return_departure.date()
        plan.results["flight"]["request"] = fingerprint(requests(plan, ["flight"])["flight"])
    plan.selected[args.service] = choice
    reset_downstream(plan)
    plan.itinerary = plan.estimate = None
    e.revision += 1
    return Report(message=f"Selected {item.title}.", data={k: v for k, v in choice.items() if k != "view"})


def place_view(plan, catalog):
    """The saved places after the traveler's skips, with must-sees first."""
    info = plan.results.get("activity") or {}
    if not info.get("dataset_id"):
        return None, "Search things to do first."
    if stale(plan, "activity"):
        return None, "The trip facts changed. Search things to do again first."
    refs = catalog.resolve(info["dataset_id"], {}) or []
    titles = {ref: words(catalog.item(ref).title) for ref in refs}

    def match(name):
        needle = words(name)
        found = [ref for ref in refs if needle and needle in titles[ref]]
        return found

    skipped = set()
    for name in plan.itinerary_edits["skip"]:
        found = match(name)
        if not found:
            return None, f"No saved place matches '{name}'."
        skipped.update(found)
    first = []
    for name in plan.itinerary_edits["must_see"]:
        found = [r for r in match(name) if r not in skipped]
        if not found:
            return None, f"'{name}' is not in the saved places. Search with that interest first."
        first.extend(r for r in found[:1] if r not in first)
    rest = [r for r in refs if r not in skipped and r not in first]
    if not first + rest:
        return None, "No places remain after the skips."
    return catalog.view(first + rest), None


def usable(plan, service, *, prefer_selected=True):
    if prefer_selected and service in plan.selected:
        return plan.selected[service]["view"]
    info = plan.results.get(service) or {}
    if info.get("dataset_id") and not stale(plan, service):
        return info["dataset_id"]
    return None


class Itinerary(BaseModel):
    pace: Literal["relaxed", "balanced", "packed"] | None = None
    skip: list[str] | None = Field(None, max_length=10, description="Places to leave out, by name.")
    must_see: list[str] | None = Field(None, max_length=10, description="Places to prioritise, by name.")
    reset_edits: bool = False


def plan_itinerary(args: Itinerary, ctx):
    e = ctx.travel
    plan = e.plan
    edits = {"skip": [], "must_see": []} if args.reset_edits else {k: list(v) for k, v in plan.itinerary_edits.items()}
    for name in args.skip or []:
        if words(name) not in map(words, edits["skip"]):
            edits["skip"].append(name)
        edits["must_see"] = [m for m in edits["must_see"] if words(m) != words(name)]
    for name in args.must_see or []:
        if words(name) not in map(words, edits["must_see"]):
            edits["must_see"].append(name)
        edits["skip"] = [s for s in edits["skip"] if words(s) != words(name)]
    previous = plan.itinerary_edits
    plan.itinerary_edits = edits
    view, issue = place_view(plan, e.catalog)
    if issue:
        plan.itinerary_edits = previous
        return question(issue)
    pace = args.pace or plan.brief.pace
    flight = plan.selected.get("flight", {}).get("view") if not stale(plan, "flight") else None
    hotel = usable(plan, "hotel") if "hotel" in plan.scope else None
    report = schedule(Schedule(activity_dataset=view, hotel_dataset=hotel, flight_dataset=flight,
                               pace=pace), ctx)
    if report.status != "ok":
        plan.itinerary_edits = previous  # Keep the last schedule that worked.
        return report
    plan.brief.pace = pace
    rows = report.data.get("rows", [])
    plan.itinerary = dict(dataset_id=report.data["dataset_id"], days=report.data.get("days"),
                          base=report.data.get("base"), visits=sum(len(r["visits"]) for r in rows),
                          rows=rows[:30])
    plan.estimate = None
    present(Display(dataset_id=report.data["dataset_id"], display_count="all"), ctx)
    e.revision += 1
    report.message = (report.message + " Itinerary queued for display.").strip()
    return report


class Estimate(BaseModel):
    food_per_day: int | None = Field(None, ge=0, le=10**7, description="Per person per day.")
    ticket_per_visit: int | None = Field(None, ge=0, le=10**7)
    extra_costs: int | None = Field(None, ge=0, le=10**9, description="Group extras.")


def estimate_budget(args: Estimate, ctx):
    e = ctx.travel
    plan = e.plan
    b = plan.brief
    stale_services = [s for s in plan.scope if stale(plan, s)]
    if stale_services:
        return question("Search again first: " + ", ".join(stale_services) + " no longer match the trip facts.")
    if budget_unclear(b):
        return question("Is the budget for everyone together or per person?")
    ids = {s: usable(plan, s) for s in plan.scope}
    if set(SERVICES) <= {s for s, k in ids.items() if k}:
        view, issue = place_view(plan, e.catalog)
        if issue:
            return question(issue)
        bundle = Bundle(flight_dataset=ids["flight"], hotel_dataset=ids["hotel"], activity_dataset=view,
                        pace=b.pace, budget=b.budget, budget_basis=b.budget_basis,
                        budget_mode=b.budget_mode or "flexible", **args.model_dump(exclude_none=True))
        report = schedule(bundle, ctx)
        if report.status == "ok":
            plans = report.data.get("plans", [])
            plan.estimate = dict(kind="full", message=report.message, plans=plans[:3])
            present(Display(dataset_id=report.data["dataset_id"], display_count="all"), ctx)
            report.message += " Plan comparison queued for display."
            e.revision += 1
        return report

    lines, money = [], currency(b)
    for service in ("flight", "hotel"):
        if service not in plan.scope:
            continue
        if service in plan.selected:
            chosen = plan.selected[service]
            lines.append(dict(item=service, name=chosen["title"][:60], amount=chosen["price"], basis="selected"))
            continue
        refs = e.catalog.resolve(ids[service], {}) if ids.get(service) else None
        priced = [e.catalog.item(r) for r in refs or [] if e.catalog.item(r).price is not None]
        if not priced:
            return question(f"Search {service}s first, or choose one, before estimating.")
        low = min(priced, key=lambda o: o.price)
        lines.append(dict(item=service, name=low.title[:60], amount=low.price, basis="cheapest found"))
    if not lines:
        return question("Search flights or stays first. Activity entry fees are not priced on their own.")
    total = sum(Decimal(str(line["amount"])) for line in lines if line["amount"] is not None)
    party = (b.adults or 1) + len(b.child_ages)
    check_in, check_out = stay(b)
    nights = (check_out - check_in).days if check_in and check_out and "hotel" in plan.scope else None
    for line in lines:
        if line["amount"] is not None and line["item"] == "hotel" and nights:
            line["per_night"] = round(line["amount"] / nights, 2)
    data = dict(currency=money, total=float(total), rows=lines,
                note="Quotes only: flight fares are party totals, stays are whole-stay totals.")
    if party > 1:
        data["per_person"] = round(float(total) / party, 2)
    trip = Trip(budget=b.budget, budget_basis=b.budget_basis, budget_mode=b.budget_mode or "flexible",
                adults=b.adults or 1, child_ages=b.child_ages, currency=money or "USD")
    target = trip.budget_summary()
    unpriced = [line["item"] for line in lines if line["amount"] is None]
    if unpriced:
        data["unpriced"] = unpriced
    if target:
        data["budget_target"] = target.target_minor / 100
        if not unpriced:  # An unknown price cannot confirm affordability.
            data["within_budget"] = total * 100 <= target.ceiling_minor
    if "activity" in plan.scope:
        data["note"] += " Meals, local travel and entry fees are not included."
    plan.estimate = dict(kind="partial", **data)
    e.revision += 1
    return Report(count=len(lines), data=data)


LIMITS = {"minLength", "maxLength", "minItems", "maxItems", "minimum", "maximum", "exclusiveMinimum", "pattern"}


def slim(schema):
    """Send field meanings only. Python still enforces every limit, so repeating them costs tokens."""
    if isinstance(schema, list):
        return [slim(v) for v in schema]
    if not isinstance(schema, dict):
        return schema
    return {k: ({name: slim(v) for name, v in value.items()} if k == "properties" else slim(value))
            for k, value in schema.items() if k not in LIMITS}


class V5Registry(Registry):
    @property
    def definitions(self):
        return slim(wire_schema(super().definitions))


def registry():
    def tool(name, description, schema, handler, *fields, safe=False):
        return Tool(name, description, schema, Report, handler, (*fields, "status", "count"), parallel_safe=safe)

    return V5Registry([
        tool("update_brief", "Save facts or service changes the traveler stated, corrected or withdrew. Call before "
             "searching. Returns what is missing and what is ready to search.",
             BriefUpdate, update_brief, "scope", "add_services", "remove_services", "new_trip"),
        tool("search_travel", "Search the services listed, using the saved trip facts. Refuses and lists questions "
             "if details are missing. Returns previews and dataset IDs.", SearchArgs, search_travel,
             "services", "departure_dates", "refresh"),
        tool("query_results", "Filter, sort or group saved results by dataset ID. Returns a view ID with positions.",
             Query, query_results, "dataset_id", "sort_by", "view", "offset"),
        tool("present_results", "Show cards or a table for a dataset or view ID, a count or positions. Fresh searches, "
             "itineraries and plan comparisons display without this.",
             Display, present, "dataset_id", "display_count", "format"),
        tool("choose_option", "Record the flight or stay the traveler picked, by position in a dataset or view.",
             Choice, choose_option, "service", "position", "dataset_id"),
        tool("plan_itinerary", "Build or edit the day-by-day plan from saved places. Skip or prioritise places by name "
             "or change pace. Uses the chosen flight and stay when available. Displays the itinerary.",
             Itinerary, plan_itinerary, "pace", "reset_edits"),
        tool("estimate_budget", "Estimate costs for the services in scope. With flights, stays and places it compares "
             "complete plans with schedules and displays them.", Estimate, estimate_budget,
             "food_per_day", "ticket_per_visit", "extra_costs"),
        tool("resolve_dates", "Look up a date to tell the traveler, from today or YYYY-MM-DD and an offset. To save a "
             "relative date, give update_brief a relative date instead.",
             Calendar, dates, "reference", "unit", "value", safe=True),
    ])
