"""Native travel capabilities. The supervisor chooses their order and scope."""
from decimal import Decimal, ROUND_HALF_UP
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from agents.date_resolver import resolve_dates
from agents.routes import candidates, road_alternative, shortlist
from core.objectives import Goal
from core.registry import Registry, Tool
from schemas.planner import DateInstruction, Section, Trip, TripChanges, TurnUpdate
from tools.alternatives import Alternative, explore, normalized_changes
from tools.memory.retrieve import Recall, retrieve
from tools.results import Present, Query, Report, present_results, query_results, question


INTENT = "A short paragraph capturing this traveler's current goals, priorities, exceptions and open choices. Stored as context, never sent to travel providers."


class Update(TripChanges):
    intent: str | None = Field(None, max_length=1200, description=INTENT)
    services: list[Section] | None = Field(None, description="Optional service scope for this turn only. Checks required inputs. Omit for a simple edit.")
    clear: list[str] = Field(default_factory=list, description="Remove fields without replacement. Setting a value replaces it.",
                             json_schema_extra={"items": {"type": "string", "enum": sorted(TripChanges.model_fields)}})
    new_trip: bool = False
    preview: bool = False
    release_selections: bool = False
    selection_dataset: str | None = None
    select_position: int | None = Field(None, ge=1)
    select_flight_id: str | None = None
    select_hotel_id: str | None = None

    @field_validator("hotel_requirements",
                     mode="before", json_schema_input_type=str | list[str] | None)
    @classmethod
    def normalize_requirements(cls, value):
        return [value] if isinstance(value, str) else value


class PlannerUpdate(Update):
    """Only the optional structured planner consumes a persistent objective."""
    objective: Goal | None = None
    exclude: list[Section] | None = None


def update(args, ctx, *, relative_dates=(), question_text=None):
    session = ctx.travel
    if set(args.clear) - set(TripChanges.model_fields):
        return question("Only trip fields can be cleared.")
    changes = args.model_dump(include=set(TripChanges.model_fields), exclude_none=True)
    normalized_changes(changes, Trip() if args.new_trip else session.trip)
    for place, airport in (("origin", "departure_airport"), ("destination", "arrival_airport")):
        if airport in changes:
            code = changes[airport].strip().upper()
            if len(code) == 3 and code.isascii() and code.isalpha():
                changes[airport] = code
                if args.new_trip or not getattr(session.trip, place):
                    changes.setdefault(place, code)
            else:
                value = changes.pop(airport).strip()
                if value:
                    changes.setdefault(place, value)
    selections = {"flight": args.select_flight_id, "hotel": args.select_hotel_id}
    if args.select_position is not None:
        refs = session.catalog.resolve(args.selection_dataset or "last_display", session.saved)
        if not refs or args.select_position > len(refs):
            return question("Choose a position from a displayed flight or hotel dataset.")
        ref = refs[args.select_position - 1]
        item = session.catalog.item(ref)
        group = session.saved.get(item.kind)
        if item.kind not in selections or not group or group.dataset_id != ref[0]:
            return question("Only active flights or hotels can be selected.")
        selections[item.kind] = item.id
    choices = {}
    for name, ident in selections.items():
        if not ident:
            continue
        if changes or args.clear or args.new_trip or args.release_selections or relative_dates:
            return question("Update trip details and select saved options in separate calls.")
        group = session.saved.get(name)
        if group and group.dataset_id in session.catalog.sources:
            group = session.catalog.sources[group.dataset_id].result
        match = next((o for o in group.options if o.id == ident), None) if group else None
        if not match or (name == "flight" and match.departure.date() < session.today):
            return question("Choose an available option from the current results.")
        choices[name] = match
    turn = TurnUpdate(action="search", sections=list(dict.fromkeys(args.services or [])),
                      changes=TripChanges(**changes), new_trip=args.new_trip)
    if relative_dates:
        turn.relative_dates = list(relative_dates)
        saved = session.trip.model_dump(mode="json", exclude=set(args.clear))
        resolve_dates(turn, {"today": ctx.today, "trip": saved})
        question_text = turn.date_question or question_text
    planning = dict(goal=args.objective, excluded=args.exclude) if isinstance(args, PlannerUpdate) else {}
    report = session.update(turn, args.clear, args.preview, args.release_selections, ctx.turn_id, **planning)
    if args.intent and not args.preview and not session.errors and report.data.get("changes") is not None:
        session.intent = args.intent.strip()
    if question_text:
        session.errors = [question_text]
        session.pending = session.services.copy()
        session.last_question = question_text
        return question(question_text)
    if choices and not args.preview:
        if "flight" in choices:
            previous, _ = session.prepare(["hotel"])
            session.flight = choices["flight"]
            updated, _ = session.prepare(["hotel"])
            if any(previous[key] != updated[key] for key in ("check_in", "check_out")):
                for store in (session.saved, session.raw, session.cards):
                    store.pop("hotel", None)
                session.hotel = None
                choices.pop("hotel", None)
                report.message = "Arrival changes the stay dates. Refresh the hotel quotes."
        if "hotel" in choices:
            session.hotel = choices["hotel"].id
        session.invalidate_plan()
        report.data["selected"] = list(choices)
    return report


class Dates(DateInstruction):
    reference: Literal["today", "departure_date", "return_date", "check_in_date", "check_out_date"] = "today"
    preview: bool = False


def dates(args, ctx):
    session = ctx.travel
    key = args.model_dump_json()
    prior = session.edits.get(key)
    if prior and getattr(session.trip, args.target) == prior[0]:
        return prior[1]
    rule = DateInstruction(**args.model_dump(exclude={"preview"}))
    turn = TurnUpdate(action="search", sections=session.services, relative_dates=[rule])
    resolve_dates(turn, {"today": ctx.today, "trip": session.trip.model_dump(mode="json")})
    if turn.date_question:
        if not args.preview:
            session.errors = [turn.date_question]
        return question(turn.date_question)
    report = session.update(turn, preview=args.preview)
    resolved = getattr(turn.changes, args.target)
    if not args.preview and str(getattr(session.trip, args.target)) != resolved:
        return report
    # Calendar arithmetic can run before the model has supplied the rest of the trip.
    report = Report(message="Preview only" if args.preview else "Date saved. Apply remaining user details.",
                    data={"target": args.target, "resolved": resolved})
    if not args.preview and str(getattr(session.trip, args.target)) == report.data["resolved"]:
        session.edits[key] = (getattr(session.trip, args.target), report)
    return report


class Locations(BaseModel):
    origin: str | None = None
    destination: str | None = None


def locations(args, ctx):
    trip = ctx.travel.trip.model_copy(deep=True)
    if args.origin:
        trip.origin, trip.departure_airport = args.origin.strip(), None
    if args.destination:
        trip.destination, trip.arrival_airport = args.destination.strip(), None
    return location_report(trip, ctx.travel.airports)


def location_report(trip, cache):
    origins = candidates(trip.origin, trip.departure_airport)
    destinations = candidates(trip.destination, trip.arrival_airport)
    data = dict(origins=origins, destinations=destinations)
    if not origins or not destinations:
        return Report(status="needs_input", message="For missing locations provide a city or airport code.", data=data)
    key = (trip.origin, trip.destination, trip.trip_type, tuple(origins), tuple(destinations))
    if key not in cache:
        cache[key] = shortlist(trip, origins, destinations)
    pairs, matrix = cache[key]
    data["routes"] = [dict(origin=a, destination=b, estimated=any(d.modeled for d in legs if d),
                          transfer_minutes=[d.minutes if d else None for d in legs]) for a,b,legs in pairs]
    data.update(road_alternative(trip, matrix))
    return Report(status="ok" if pairs else "empty", count=len(pairs), data=data,
                  message="Nearby gateways and transfer estimates only. No flight availability checked.")


class PlanInputs(BaseModel):
    flight_dataset: str | None = None
    hotel_dataset: str | None = None
    activity_dataset: str | None = None

    def references(self):
        return {name: key for name in ("flight", "hotel", "activity")
                if (key := getattr(self, name + "_dataset"))}


class Budget(PlanInputs):
    operation: Literal["trip", "sum", "difference", "per_person", "affordable_units"] = "trip"
    amounts: list[float] = Field(default_factory=list, max_length=40)
    option_ids: list[str] = Field(default_factory=list, max_length=12)
    dataset_id: str | None = None
    positions: list[int] | None = None
    people: int | None = Field(None, ge=1, le=1000)
    currency: str | None = Field(None, pattern="^[A-Z]{3}$")


def budget(args, ctx):
    session = ctx.travel
    if args.operation == "trip":
        return session.schedule(full=True, references=args.references())
    currency = args.currency or session.trip.currency
    amounts = list(args.amounts)
    if args.dataset_id:
        refs = session.catalog.resolve(args.dataset_id, session.saved)
        if not refs or not args.positions or any(i <= 0 or i > len(refs) for i in args.positions):
            return question("Choose valid one-based positions from a saved dataset.")
        for i in args.positions:
            option = session.catalog.item(refs[i - 1])
            if option.price is None or option.currency != currency:
                return question("Use priced options in a single currency.")
            amounts.append(option.price)
    for ident in args.option_ids:
        options = [o for group in session.saved.values() for o in group.options]
        item = next((o for o in options if o.id == ident), None)
        if not item or item.price is None or item.currency != currency:
            return question("Choose a current priced option in the same currency.")
        amounts.append(item.price)
    people = args.people or session.trip.adults + len(session.trip.child_ages)
    return arithmetic(args.operation, amounts, currency, people)


def arithmetic(operation, amounts, currency, people):
    if not amounts or any(not 0 <= n <= 10**12 for n in amounts):
        return question("Supply non-negative amounts in one currency.")
    values = [int((Decimal(str(n)) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP)) for n in amounts]
    total = sum(values)
    data = {"currency": currency, "total_minor": total}
    if operation in ("difference", "affordable_units"):
        if len(values) != 2:
            return question("Provide two amounts in order.")
        if operation == "difference":
            data = dict(currency=currency, difference_minor=values[0] - values[1])
        elif values[1] > 0:
            count, left = divmod(*values)
            data = dict(currency=currency, units=count, remaining_minor=left)
        else:
            return question("Unit cost must be positive.")
    elif operation == "per_person":
        if not people:
            return question("How many people will share the total?")
        share, extra = divmod(total, people)
        data.update(people=people, each_minor=share, people_paying_one_minor_more=extra)
    return Report(data=data, message="100 minor units per currency unit. No currency conversion.")


class SearchTravel(TripChanges):
    services: list[Section] = Field(min_length=1, max_length=3, description="Requested services needing a lookup now.")
    intent: str | None = Field(None, max_length=1200, description=INTENT)
    departures: list[str | int] | None = Field(None, min_length=1, max_length=6,
        description="Compare departure days in parallel. Each item is an ISO date or a number of days from today. Includes all requested days. Does not select a date.")
    alternatives: list[Alternative] | None = Field(None, min_length=1, max_length=6,
        description="Independent searches in parallel. One object per option, inheriting omitted fields from the saved trip. Use departure_date (ISO) or depart_in_days, cabin, origin, destination, stay dates or other overrides.")
    per_alternative: int | None = Field(1, ge=1, description="Results shown per alternative. Null displays all.")
    refresh: bool = False
    focus: str | None = Field(None, max_length=80, description="Public sightseeing categories only. Omit personal details and dislikes.")

    @field_validator("services")
    @classmethod
    def unique_services(cls, values):
        return list(dict.fromkeys(values))


def search_travel(args, ctx):
    if args.departures:
        if args.alternatives or "flight" not in args.services:
            return question("Use departure choices for flights, or specify all overrides in alternatives.")
        args = args.model_copy(update={"alternatives": [
            Alternative(depart_in_days=d) if isinstance(d, int) else Alternative(departure_date=d)
            for d in args.departures]})
    fields = args.model_dump(include=set(TripChanges.model_fields), exclude_none=True)
    if args.alternatives:
        if fields:
            args = args.model_copy(update={"alternatives": [
                Alternative(**{**fields, **alt.model_dump(exclude_none=True)}) for alt in args.alternatives]})
    elif fields:
        if ctx.travel.objective and ctx.travel.objective.goal == "save_only":
            return question("The current request only saves trip details.")
        # Inline details save a separate model round. Search still validates all required inputs.
        edited = update(Update(**fields, intent=args.intent), ctx)
        if edited.status == "needs_input":
            return edited
    report = explore(args, ctx.travel) if args.alternatives else ctx.travel.search(
        args.services, refresh=args.refresh, focus=args.focus, turn_id=ctx.turn_id)
    if args.intent and report.status in ("ok", "partial", "needs_input"):
        ctx.travel.intent = args.intent.strip()
    return report


def itinerary(args, ctx):
    if "activity" not in ctx.travel.raw:
        return question("Search activities first.")
    return ctx.travel.schedule(references=args.references())


def production_registry():
    def tool(name, description, args, handler, *fields, needs_results=False):
        return Tool(name, description, args, Report, handler, ("status", "count", *fields),
                    needs_results=needs_results)

    return Registry([
        tool("retrieve_memory", "Recall this chat's trip, comparisons or earlier options without a new search. "
             "Choose shown, saved, current or unseen. Returns facts or a preview for follow-up questions.", Recall, retrieve,
             "section", "view", "limit"),
        tool("query_results", "Filter, rank, page or compare existing datasets locally. Use IDs or service aliases. "
             "Positions start at 1. Returns a preview and last_query, or grouped price statistics.",
             Query, query_results, "view", "sort_by", "offset", "limit", needs_results=True),
        tool("present_results", "Show cards or a table. Group services together in one list when possible. Accepts a dataset ID, flight, hotel, activity, last_query, "
             "last_display, itinerary or plans. Choose count, all or one-based positions. Returns display confirmation.",
             Present, present_results, "format", "view", "display_count", needs_results=True),
        tool("update_trip", "Save confirmed facts or preferences without searching. Omitted fields persist. "
             "Use new_trip to start over, clear to forget fields, select_position to choose a displayed result locally. "
             "Returns changes or missing details. No booking.", Update, update, "new_trip", "preview", "services"),
        tool("resolve_dates", "Calculate a relative date from a named reference and signed offset. "
             "Returns and saves the date unless preview is true. For next weekday use value 1.", Dates, dates,
             "target", "reference", "unit", "value"),
        tool("resolve_locations", "Compare nearby airports and estimated ground transfers for two cities or IATA codes. "
             "Returns routes, not fares. Flight search already checks gateways.", Locations, locations),
        tool("search_travel", "Look up current options. Group requested independent services in one call for parallel search. "
             "Flights need origin, destination and departure date. Hotels need a city, check-in and checkout or nights. "
             "Activities need destination and duration. A full trip combines all three. "
             "Supply known facts inline or inherit saved details. Use city names for places, airport fields for explicit IATA codes. "
             "Set cabin to search a specific flight class. Results only cover searched classes. Ordinary searches save supplied facts and return dataset previews for present_results. "
             "Refresh requests new quotes. Departures or alternatives compare in parallel, return per-choice summaries and "
             "show cards without changing the confirmed trip.", SearchTravel, search_travel, "services", "refresh", "per_alternative"),
        tool("calculate_budget", "Estimate a trip from saved quotes or calculate with amounts in major units and saved options. "
             "Difference subtracts second from first. Affordable units takes budget then unit cost.", Budget, budget, "operation"),
        tool("optimize_routes", "Rank saved stays or group saved activities into daily routes. Returns a ranked preview and travel estimates.", PlanInputs,
             lambda args, ctx: ctx.travel.schedule(references=args.references()), needs_results=True),
        tool("build_itinerary", "Build a daily schedule after finding activities. Uses available flight and hotel details. Returns visit counts and days. Show with present_results on itinerary.",
             PlanInputs, itinerary, needs_results=True),
        tool("compare_plans", "Compare full plans after finding flights, stays and activities. Returns plan summaries and cost ranges. "
             "Use present_results on plans to show the bundle.", PlanInputs, lambda args, ctx: ctx.travel.schedule(full=True, references=args.references()), needs_results=True),
    ])
