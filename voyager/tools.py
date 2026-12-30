"""Typed tools for the Voyager 5 agent. No tool calls another model."""
from datetime import date, timedelta
from decimal import Decimal
from itertools import zip_longest
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from core.registry import Registry, Tool, result_budget
from schemas.planner import Cabin, Section, SectionResult, Trip
from tools.chat import Display, present, wire_schema
from tools.itinerary import Bundle, Schedule, schedule
from tools.requests import Flight, Search, expand, search
from tools.results import Query, Report, preview_limit, query_results, question, summarize
from voyager.airports import main_airport, resolve
from voyager.plan import (ALTERNATIVES, DEPENDS, NOTES, SERVICES, Brief, TripPlan, assumptions,
                          budget_unclear, currency, facts, fingerprint, hints, is_round_trip, missing, possible_days, problems,
                          requests, saved_search, shifted, stale, stay, with_weekdays, words)

DATE_FIELDS = ("departure_date", "earliest_departure", "latest_departure", "return_date", "check_in", "check_out")
LIST_FIELDS = ("child_ages", "notes")
PREVIEW_ROWS = 6  # per service, unless TOOL_RESULT_LIMIT=0 shows the model every result
Text = Field(None, min_length=1, max_length=300)
LABEL = {"departure_date": "Departure", "earliest_departure": "First possible day", "latest_departure": "Last possible day",
         "return_date": "Return", "check_in": "Check-in", "check_out": "Checkout"}


class RelativeDate(BaseModel):
    """Phrases such as "next Friday" or "4 days after we land". Code does the arithmetic."""
    reference: str = Field("today", description="today, a saved date field or YYYY-MM-DD.")
    unit: Literal["days", "weeks", "months", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday",
                  "sunday"]
    value: int = Field(ge=-366, le=366, description="For a weekday, 1 is the first after the reference.")


When = str | RelativeDate
DATE_HELP = "One particular day: YYYY-MM-DD if they named it, otherwise a relative date."


class BriefUpdate(BaseModel):
    scope: list[Section] | None = Field(None, max_length=3, description="Every service they want. A complete trip is all three.")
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
    earliest_departure: When | None = Field(None, description="First of several days that would suit them. Use "
                                            "with latest_departure instead of departure_date.")
    latest_departure: When | None = None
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
    notes: list[str] | None = Field(None, max_length=3, description="Any other wish, in the traveler's words.")
    guessed: list[str] | None = Field(None, max_length=20, description="Fields here the traveler neither gave nor left to you.")


def ordered(services):
    return [s for s in SERVICES if s in services]


def answering(plan: TripPlan):
    return {service: saved_search(plan, service).get("dataset_id") for service in plan.results}


def reset_downstream(plan: TripPlan, before):
    """Quotes and schedules that no longer match the facts must not be reused silently."""
    now = answering(plan)
    outdated = {s for s in plan.results if stale(plan, s) or now[s] != before.get(s)}
    for service in outdated:
        plan.selected.pop(service, None)
    if outdated:
        plan.itinerary = plan.estimate = None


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
    return calendar_day(name)


def calendar_day(text):
    """Read YYYY-MM-DD, also with the weekday that the tools add to it."""
    return date.fromisoformat(text.split()[0] if text.strip() else text)


def return_date_of(brief):
    return brief.return_date or stay(brief)[1]


def read_date(value, brief, today):
    """Work out a relative date and move a date that has passed to its next occurrence."""
    if isinstance(value, RelativeDate):
        start = anchor_date(value.reference, brief, today)
        if not start:
            raise ValueError(f"{value.reference} is not known yet")
        return shifted(start, value.unit, value.value)
    day = calendar_day(value)
    while day < today and day.year < today.year + 1:
        day = day.replace(year=day.year + 1)
    return day


def refusal(field, args, e):
    """The traveler writes nothing new within one message, so a gap filled halfway through it may be a guess."""
    same_fact = next((set(group) for group in ALTERNATIVES if field in group), {field})
    if field in (args.guessed or []) or same_fact & e.guessed:
        e.guessed |= same_fact
        return "a guess is never saved. Ask the traveler for it if it is missing"
    if same_fact & e.gaps:
        e.gaps -= same_fact
        return ("they have written nothing since this was reported missing. If their messages do say it, or left it to "
                "you, send it again. Otherwise ask them")
    return None


def update_brief(args: BriefUpdate, ctx):
    """Save what the model understood. An unusable value is reported and never blocks the rest."""
    e = ctx.travel
    scoping = {"scope", "add_services", "remove_services", "new_trip"}
    given = {f: getattr(args, f) for f in args.model_dump(exclude_none=True, exclude={*scoping, "clear", "notes", "guessed"})}
    plan = TripPlan() if args.new_trip else e.plan.model_copy(deep=True)
    old_scope, before, answered = plan.scope, plan.brief.model_dump(), answering(plan)
    rejected = {field: why for field in given if (why := refusal(field, args, e))}
    e.tried |= set(given)
    given = {field: value for field, value in given.items() if field not in rejected}
    brief, worked_out = dict(before), {}
    for field in args.clear or []:
        if field in brief:
            brief[field] = [] if field in LIST_FIELDS else None
        else:
            rejected[field] = "not a field that can be cleared"

    accepted = set()
    # Calendar dates first, so a relative date may count from a date stated in the same message.
    for field, value in sorted(given.items(), key=lambda item: isinstance(item[1], RelativeDate)):
        if field in DATE_FIELDS:
            try:
                day = read_date(value, brief, e.today)
            except (ValueError, OverflowError) as exc:
                rejected[field] = (f"send YYYY-MM-DD or a relative date, or for several possible days earliest_departure and "
                                   f"latest_departure ({str(exc)[:80]})")
                continue
            if day.isoformat() != value:
                worked_out[field] = f"{LABEL[field]} worked out as {day:%a %d %b %Y}."
            value = day
        elif field in ("currency", "origin_airport", "destination_airport"):
            value = value.upper()
        elif isinstance(value, str):
            value = value.strip()
        elif field == "child_ages" and any(not 0 <= age <= 17 for age in value):
            rejected[field] = "children's ages must be between 0 and 17"
            continue
        brief[field] = value
        accepted.add(field)
    if args.notes:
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
    if brief["check_in"] and brief["check_in"] == brief["departure_date"]:
        brief["check_in"] = None  # The stay follows the flight, also when the flight moves.
    try:
        plan.brief = Brief.model_validate(brief)
    except ValidationError:
        return question("One of the facts has an invalid value. Nothing was saved.")

    scope = set(plan.scope if args.scope is None else args.scope)
    plan.scope = ordered((scope | set(args.add_services or [])) - set(args.remove_services or []))
    for service in list(plan.results):
        if service not in plan.scope:
            plan.results.pop(service)
            plan.selected.pop(service, None)
    if "activity" not in plan.scope:
        plan.itinerary = None
    if reset_edits:
        plan.itinerary_edits = {"skip": [], "must_see": []}  # Place names belong to the old city.
    after = with_weekdays(plan.brief.model_dump(mode="json"))
    was = with_weekdays(Brief.model_validate(before).model_dump(mode="json"))
    changed = {k: f"{was[k]} -> {v}" if was[k] not in (None, []) else v for k, v in after.items() if v != was[k]}
    for field in changed:
        plan.assumed.pop(field, None)
    plan.assumed.update(worked_out)
    reset_downstream(plan, answered)
    e.plan = plan
    e.revision += 1
    _, derived = facts(plan)
    extra = hints(plan)
    if worked_out:
        extra["worked_out"] = list(worked_out.values())
    if rejected:
        extra["not_saved"] = rejected
    saved = bool(changed or plan.scope != old_scope or args.new_trip)
    needed = missing(plan)
    message = "Saved. Tell the traveler any date or changed fact." if saved else "No new facts."
    if rejected:
        message = f"NOT saved: {', '.join(rejected)}. The reasons are in not_saved. Everything else: {message}"
    e.gaps |= {field for field, _ in needed} - e.tried
    return Report(status="needs_input" if rejected and not saved else "ok",
                  message=message,
                  data=dict(changed=changed, scope=plan.scope, derived=with_weekdays(derived), **extra,
                            missing=problems(plan, e.today) + [q for _, q in needed],
                            ready_to_search=[s for s in plan.scope if (s not in plan.results or stale(plan, s))
                                             and (s == "flight" or stay(plan.brief)[0] or "flight" not in plan.scope)
                                             and not needed and not problems(plan, e.today)]))


class SearchArgs(BaseModel):
    services: list[Section] = Field(min_length=1, max_length=3)
    departure_dates: list[When] | None = Field(
        None, min_length=1, max_length=31, description="Outbound days to compare, only if not the saved day or span.")
    look_for: str | None = Field(None, min_length=2, max_length=100, description="Your own search words for stays or "
                                 "things to do, without the city, when a plain search is not enough.")
    refresh: bool = Field(False, description="Recheck saved prices.")


def pages_by_service(report, services):
    """Previews can be trimmed to an ID, so rely on the page key for the service."""
    if not isinstance(report.data.get("services"), dict):
        return {services[0]: [report]}
    grouped = {}
    for name, page in report.data["services"].items():
        grouped.setdefault(name.split("_", 1)[1], []).append(Report.model_validate(page))
    return grouped


def finish(report, e):
    """Add what the traveler must hear, then drop what the model does not need. Full datasets stay queryable."""
    if e.searched:
        report.message = (report.message + " The top options are displayed automatically.").strip()
        if assumptions(e.plan):
            report.message += " Tell the traveler these assumptions in one short sentence: " + " ".join(assumptions(e.plan))
        old = [s for s in e.plan.scope if s in e.plan.results and stale(e.plan, s)]
        if old:
            report.message += (f" The earlier {' and '.join(old)} results are for other dates or details. Search again before "
                               "quoting them.")
    services = report.data.get("services")
    pages = [page["data"] for page in services.values()] if isinstance(services, dict) else [report.data]
    for data in pages:
        for field in ("display", "request"):
            data.pop(field, None)
        if preview_limit() and data.get("rows"):
            data["rows"] = data["rows"][:PREVIEW_ROWS]
    full = [data for data in pages if data.get("rows")]
    while full and len(report.model_dump_json(exclude_none=True)) > result_budget() - 200 * len(full):  # room for the notes
        max(full, key=lambda data: len(data["rows"]))["rows"].pop()
    for data in full:
        shown, total = len(data["rows"]), data.get("price_summary", {}).get("count", 0)
        if total > shown:
            data.update(returned=shown, next_offset=shown,
                        preview=f"Only {shown} of {total} options, not in price order. Use query_results on the "
                                "full list before calling any option the most or least of something.")
    return report


def blocked(plan, e):
    """Everything still needed for the services in scope. No quota is spent on half a request."""
    needed = problems(plan, e.today) + [q for _, q in missing(plan)]
    if not needed:
        return None
    e.last_status = "needs_input"
    return Report(status="needs_input", message="Ask the traveler first, in one message. No searches ran. If they want only "
                  "some of the services now, set scope to those.", data={"missing": needed})


def keep(e, service, info):
    """Save the outcome of a search. New quotes replace the choice made from the old ones."""
    plan = e.plan
    previous = plan.results.get(service, {}).get("dataset_id")
    plan.results[service] = info
    if info["dataset_id"] and info["dataset_id"] != previous:
        plan.selected.pop(service, None)
        e.searched.append(service)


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


def spans(days):
    """Write days compactly, joining neighbours: Mon 28 Dec 2026 to Wed 30 Dec 2026."""
    runs = []
    for day in sorted(days):
        if runs and day - runs[-1][-1] == timedelta(days=1):
            runs[-1].append(day)
        else:
            runs.append([day])
    return ", ".join(" to ".join(f"{d:%a %d %b %Y}" for d in dict.fromkeys((run[0], run[-1]))) for run in runs)


def compare_days(args, days, ctx):
    """Flights on several days side by side. Stays and visits wait until one day is chosen, so all dates agree."""
    e = ctx.travel
    found_days, checked, later, unfit, left, conflict = [], [], [], [], e.allowances["flight"], None
    for day in days:
        plan = e.plan.model_copy(deep=True)
        plan.brief.departure_date = day
        if problems(plan, e.today) or missing(plan):
            conflict = conflict or blocked(plan, e)  # Such as a day after the return. The other days still count.
            unfit.append(day)
            continue
        request = requests(plan, ["flight"])["flight"]
        sent = dict(request)
        unresolved = with_airports(plan, sent)
        if unresolved:
            e.last_status = "needs_input"
            return question(unresolved + " No searches ran.")
        # Each day gets few lookups, so spend them on the airport most fares use.
        for place, key in ((plan.brief.origin, "departure_airport"), (plan.brief.destination, "arrival_airport")):
            if key not in sent and main_airport(place):
                sent[key] = main_airport(place)
        try:
            item = Flight.model_validate(sent)
            _, _, criteria = next(expand(item, e.today))
        except (ValueError, OverflowError) as exc:
            return question(f"{day:%a %d %b %Y}: {str(exc)[:200]}")
        known = any(d.criteria == criteria for d in e.catalog.sources.values())
        found_days.append((known, day, item, dict(day=day.isoformat(), request=fingerprint(request), sent=sent)))
    # New days come first: saved prices are rechecked only when every day has been checked once.
    refresh = args.refresh and all(known for known, *_ in found_days)
    for known, day, item, entry in found_days:
        cost = 0 if known and not refresh else 2 if item.return_date else 1
        if cost > left:
            later.append(day)
            continue
        left -= cost
        checked.append((day, item, entry))
    unchecked = f"Not {'rechecked' if refresh else 'checked yet'}: {spans(later)}." if later else ""
    if unfit:
        unchecked += f" Left out, as they do not fit the other trip dates: {spans(unfit)}."
    unchecked = unchecked.strip()
    if not checked and not later:
        return conflict
    if not checked:
        return Report(status="partial", message=f"No flight searches are left for this message. {unchecked} Offer to check "
                      "them in the next one.")
    report = search(Search.model_construct(requests=[item for _, item, _ in checked], refresh=refresh), ctx)
    if report.status == "needs_input" and not report.data:
        return report

    def price(ref):
        value = e.catalog.item(ref).price
        return float("inf") if value is None else value

    money, picks, said = currency(e.plan.brief), [], []
    for (day, _, entry), page in zip(checked, pages_by_service(report, ["flight"])["flight"]):
        refs = sorted(e.catalog.resolve(page.data.get("dataset_id"), {}) or [], key=price)
        low = price(refs[0]) if refs and price(refs[0]) != float("inf") else None
        entry.update(status=page.status, dataset_id=page.data.get("dataset_id"), count=len(refs), from_price=low)
        picks.append(refs)
        found = f"from {money or ''} {low:,.0f}" if low is not None else "search failed" if page.status == "error" else \
            "found, price unknown" if refs else "none found"
        said.append(f"{day:%a %d %b %Y} ({found.replace('  ', ' ')})")
    entries = [entry for *_, entry in checked]
    # The cheapest of each day comes first, so a short preview still covers every day.
    refs = [ref for rank in zip_longest(*picks) for ref in rank if ref]
    prices = [entry["from_price"] for entry in entries if entry["from_price"] is not None]
    statuses = {entry["status"] for entry in entries}
    note = f"Days checked: {', '.join(said)}. {unchecked}".strip()
    status = "ok" if refs else statuses.pop() if len(statuses) == 1 else "empty"
    if refs or not e.plan.results.get("flight", {}).get("dataset_id"):  # A failed check must not discard earlier quotes.
        keep(e, "flight", dict(
            status=status, dataset_id=e.catalog.view(refs) if refs else None, count=len(refs),
            from_price=min(prices) if prices else None, currency=money, request=None, message="", days=entries, note=note,
            round_trip=is_round_trip(plan)))
        e.gaps -= {"departure_date"}  # The results may now decide the day.
    e.plan.itinerary = e.plan.estimate = None
    e.revision += 1
    group = SectionResult(section="flight", status=status, dataset_id=e.plan.results["flight"]["dataset_id"])
    report = summarize(group, [e.catalog.item(ref) for ref in refs], message="" if refs else note)
    if later:
        report.message += " The same search in their next message checks more days and keeps these."
    if set(e.plan.scope) - {"flight"}:
        report.message += (" Stays and things to do were not searched: they need one travel day. If their wish decides the "
                           "day, save it with update_brief and search them now. Otherwise ask which day.")
    return finish(report, e)


def search_travel(args: SearchArgs, ctx):
    e = ctx.travel
    plan = e.plan
    services = ordered(args.services)
    if args.departure_dates and "flight" not in services:
        return question("departure_dates applies to flights only.")
    plan.scope = ordered(set(plan.scope) | set(services))
    try:
        days = list(dict.fromkeys(read_date(v, plan.brief.model_dump(), e.today) for v in args.departure_dates or []))
    except (ValueError, OverflowError):
        return question("departure_dates must be YYYY-MM-DD or relative dates.")
    issue = None if days else blocked(plan, e)
    if issue:
        return issue
    # A stay or visit without a start day needs the flight day first.
    if "flight" in plan.scope and ("flight" in services or not stay(plan.brief)[0]):
        days = days or possible_days(plan.brief, e.today)
    if days and days != [plan.brief.departure_date]:
        return compare_days(args, days, ctx)
    plain = requests(plan, services)
    batch = [dict(plain[s], look_for=args.look_for) if args.look_for and s != "flight" else dict(plain[s])
             for s in services]
    # A day chosen from a comparison keeps the quotes and the day-by-day note it already has.
    compared = saved_search(plan, "flight").get("sent") if not args.refresh and not stale(plan, "flight") else None
    try:
        if "flight" in services and compared:
            batch[0] = compared
        elif "flight" in services:
            unresolved = with_airports(plan, batch[0])
            if unresolved:
                e.last_status = "needs_input"
                return question(unresolved + " No searches ran.")
        batch = Search.model_validate({"requests": batch, "refresh": args.refresh})
    except (ValueError, OverflowError):
        return question("The confirmed facts are not enough to search. Ask for the missing detail.")
    report = search(batch, ctx)
    if report.status == "needs_input" and not report.data:
        return report
    round_trip = is_round_trip(plan)
    for service, pages in pages_by_service(report, services).items():
        page = pages[0]
        key = page.data.get("dataset_id")
        old = plan.results.get(service, {})
        if service == "flight" and compared:
            e.searched.append(service)
            continue
        if not key and page.status == "error" and old.get("dataset_id") and old.get("request") == fingerprint(plain[service]):
            continue  # A failed refresh must not discard matching quotes.
        prices = [e.catalog.item(ref).price for ref in e.catalog.resolve(key, {}) or []]
        known = [p for p in prices if p is not None]
        keep(e, service, dict(
            status="ok" if key else page.status, dataset_id=key, count=len(prices), from_price=min(known) if known else None,
            currency=currency(plan.brief), request=fingerprint(plain[service]), message=page.message[:300],
            **(dict(round_trip=round_trip) if service == "flight" else dict(look_for=args.look_for))))
    plan.itinerary = plan.estimate = None
    e.revision += 1
    return finish(report, e)


class Choice(BaseModel):
    service: Literal["flight", "hotel"]
    position: int = Field(ge=1, description="One-based position in the dataset or displayed view.")
    dataset_id: str | None = Field(None, description="Dataset or view ID. Defaults to the latest search.")


def choose_option(args: Choice, ctx):
    e = ctx.travel
    plan = e.plan
    key = args.dataset_id or saved_search(plan, args.service).get("dataset_id")
    refs = e.catalog.resolve(key, {}) if key else None
    if not refs:
        return question(f"There are no saved {args.service} results to choose from.")
    if args.position > len(refs):
        return question(f"Choose a position from 1 to {len(refs)}.")
    ref = refs[args.position - 1]
    item = e.catalog.item(ref)
    if item.kind != args.service:
        return question(f"That position is not a {args.service}.")
    picked = item.departure.date() if item.kind == "flight" else None
    if picked and plan.brief.departure_date and picked != plan.brief.departure_date:
        return question(f"That flight leaves on {picked:%a %d %b}, but the trip is saved for "
                        f"{plan.brief.departure_date:%a %d %b}. Choose a flight on the saved day. Change the date with "
                        "update_brief only if the traveler asked for another day.")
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
    if picked and not plan.brief.departure_date:
        plan.brief.departure_date = picked  # Choosing one of several compared dates confirms that departure.
    reset_downstream(plan, answering(plan))
    plan.selected[args.service] = choice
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
    info = saved_search(plan, service)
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
    always_answers = True

    def validate(self, name, arguments):
        """Models often fill unused fields with an empty value. That means "not given", never an error or a fact."""
        return super().validate(name, {k: v for k, v in arguments.items() if v not in (None, "", [], "None", "null")})

    @property
    def definitions(self):
        return slim(wire_schema(super().definitions))


def registry():
    def tool(name, description, schema, handler, *fields):
        return Tool(name, description, schema, Report, handler, (*fields, "status", "count"))

    return V5Registry([
        tool("update_brief", "Save what the traveler wants: new facts, corrections, withdrawals and services. Returns "
             "the changes, what is missing and what is ready to search.",
             BriefUpdate, update_brief, "scope", "add_services", "remove_services", "new_trip"),
        tool("search_travel", "Search the services listed, using the saved trip facts. Search again with look_for "
             "when the results do not fit what they asked for. Returns previews and dataset IDs.", SearchArgs,
             search_travel, "services", "departure_dates", "look_for", "refresh"),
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
    ])
