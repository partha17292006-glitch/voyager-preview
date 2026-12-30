"""The Plan My Trip workflow: check, understand, search, remove, suggest, build, choose and check again."""
import operator
import re
from collections import Counter
from dataclasses import replace
from datetime import date, datetime
from functools import partial
from time import monotonic
from typing import Annotated, TypedDict

from langgraph.graph import END, START, StateGraph

from agents.budget import minor
from core import tracing as workflow
from providers.provider import ProviderError, option_id

from trip_agent import compare, prompts, search
from trip_agent.ai import AIFailed, ask
from trip_agent.budget import cheapest, find_blockers, fixed_minor, keep_possible, limits, nothing_priced
from trip_agent.build import (build, cheapest_plan, days_add_up, distances, itinerary_rows, route_legs,
                              visits_wanted)
from trip_agent.days import USUAL, faults, hours_note, read_hours
from trip_agent.form import calendar_days, check_form, minimum_spend_minor, to_trip
from trip_agent.models import (Choice, PlanCard, PlanResponse, Results, Suggestion, Understanding, WishResult)
from trip_agent.write import write_days

RUN_SECONDS = 165  # Customer.slot() expires after 180
REPAIR_SECONDS = 60  # less time than this is not worth another round of suggestions
COMPARE_SECONDS = 35  # kept for the comparison while the AI writes the days
REPAIRS = 2
MOST_PLANS = 3
MOST_CHANGES = 5
KINDS = ("outbound", "returning", "hotels", "places")
CODE_TITLE = "Lowest-cost flights and hotel that fit, chosen by code"
NOT_COMPARED = "The AI could not compare these plans, so the cheapest is listed first."
EXTRA_FAILED = "One extra search for your wishes failed, so these plans use the first results."
CHECK_FOOD = ("Restaurants were chosen from what Google says about them. For a diet or an allergy, ask the restaurant "
              "before you eat.")
NO_FOOD = "We have no restaurant results, so meals say \"your choice\"."
LIMIT_REACHED = "We reached the search limit for one trip, so one extra search was not run."
DROPPED = {"outbound": "outbound flights outside your chosen time",
           "returning": "return flights outside your chosen time"}
MESSAGES = {
    "check_form": "Please correct the form, then try again.",
    "ai_failed": "The AI could not suggest plans just now. Here is everything we found. Please try again.",
    "blocked": "We could not fit a trip to your choices. Here is what to change.",
    "no_plan": "No plan we tried fits all your choices.",
    "unconfirmed": "We could not confirm any plan against the search results, so none is shown. Please try again.",
}


class State(TypedDict, total=False):
    run_id: str
    form: object
    today: date
    fresh: bool
    deadline: float
    next: str
    status: str
    checked: object  # FormCheck
    trip: object
    legs: list
    wishes: list
    hotel_query: str | None
    place_query: str | None
    food_query: str | None
    hours: object  # the hours of a day, from the traveler's words
    # Everything the searches returned, id -> option. Never filtered.
    outbound: dict
    returning: dict
    hotels: dict
    places: dict
    check_in: date | None
    usable: dict  # what is left after the limits
    rows: dict  # row name -> option, for the whole run
    shown: dict
    first: list[str]  # ids from extra searches
    food: dict  # restaurants, id -> option
    day_trips: list[str]  # ids of places found by the day trip search
    matrix: dict  # the travel times the final days were built with
    keep_notes: list[str]
    keep_removed: list[str]  # replaced each time the results are checked again
    change: list[str]
    cheap_hotels: bool
    asked_again: bool
    pending: tuple  # (kind, search words, sort_by) of the extra search
    picks: list
    spare: list  # plans that came with a request to search again
    tries: int
    fix: list[str]
    good: list  # (Pick or None, Built)
    plans: dict  # letter -> Built
    choice: object
    compared: bool
    response: PlanResponse
    notes: Annotated[list[str], operator.add]
    removed: Annotated[list[str], operator.add]  # flights outside the chosen times
    failures: Annotated[list[str], operator.add]
    refused: Annotated[list[str], operator.add]  # the search service's own reason, in plain words
    searches: Annotated[int, operator.add]
    ai_calls: Annotated[int, operator.add]
    quotes: Annotated[list[datetime], operator.add]


def hotel_words(form, words=None):
    """The words put before "in <destination>" in a hotel search, or None for the ordinary search."""
    if words:
        words = re.sub(r"^hotels?\s+", "", words.strip(), flags=re.IGNORECASE)  # the AI often repeats it
        return f"{form.hotel_type or 'hotels'} {words}"
    if form.hotel_type and form.hotel_type != "hotel":
        return f"{form.hotel_type}s"
    return None


def counted(number, what):
    return f"{number} {what}{'' if number == 1 else 's'}"


def by_id(options):
    return {option.id: option for option in options}


def fitting(form, hotels):
    return [hotel for hotel in hotels if search.has_facilities(hotel, form.facilities)]


def all_hotels(form):
    """The form for a hotel search that drops nothing, so hotels are filtered and counted once, at the end."""
    return form.model_copy(update={"facilities": []})


def usual_arrival(outbound, back):
    """The most common arrival date that still leaves a night before the return, or None."""
    days = Counter(o.arrival.date() for o in outbound if o.arrival.date() < back)
    return min(days, key=lambda day: (-days[day], day)) if days else None


def found_update(kind, found):
    return {"searches": found.requests, "quotes": [found.quoted_at] if found.quoted_at else [],
            "notes": [LIMIT_REACHED] if found.skipped else [],
            "removed": [f"Left out {DROPPED[kind]}: {found.removed}."] if found.removed else []}


def run_search(kind, title, call):
    with workflow.step(None, title) as output:
        try:
            found = call()
        except ProviderError as exc:
            output["status"] = "failed"
            return {"failures": [exc.service], "searches": exc.requests,
                    "refused": [exc.message] if hasattr(exc, "message") else []}
        output["found"] = len(found.options)
    return {kind: by_id(found.options), **found_update(kind, found)}


def meets_filters(form, out, back, stay):
    """The boxes that are not about money, read from the search results themselves."""
    flights = ((out, form.leave_window), (back, form.back_window))
    return (all(not window or search.in_window(f.departure, window) for f, window in flights)
            and not (form.nonstop and (out.stops or back.stops))
            and all(not form.cabin or f.cabin == form.cabin for f in (out, back))
            and search.has_facilities(stay, form.facilities))


def confirmed(form, trip, route, found, matrix, built, hours=USUAL):
    """Check a finished plan again, from the search results and the form, adding the costs up again."""
    plan, flight = built.plan, built.plan.flight
    out = found["outbound"].get(built.out.id)
    back = found["returning"].get(built.back.id)
    stay = found["hotels"].get(plan.hotel.id)
    visits = [(day.on_date, visit.activity_id) for day in plan.days for visit in day.visits]
    places = {key: found["places"].get(key) for _, key in visits}
    if any(o is None or o.price is None for o in (out, back, stay)) or not all(places.values()):
        return False
    fares, bed = minor(out.price) + minor(back.price), minor(stay.price)
    rows = {row.name: row.high_minor or 0 for row in plan.expenses}
    rest = sum(cost for name, cost in rows.items() if name not in ("Flights", "Accommodation"))
    costs = {"total": fares + bed + rest, "flights": fares, "hotel": bed, "itinerary": rest}
    estimated = not any(row.name == "Itinerary" and row.kind == "unknown" for row in plan.expenses)
    first, last = out.arrival.date(), back.departure.date()
    limit = limits(form)
    return all((
        flight.id == option_id("flight", out.id, back.id),
        (flight.departure, flight.arrival) == (out.departure, out.arrival),
        (flight.return_departure, flight.return_arrival) == (back.departure, back.arrival),
        out.departure.date() == form.leave, last == form.back, first < last,
        flight.price is not None and minor(flight.price) == fares,
        plan.hotel.price is not None and minor(plan.hotel.price) == bed,
        plan.hotel.title == stay.title,
        all(plan.places.get(key) == place.title for key, place in places.items()),
        all(first <= day <= last for day, _ in visits),
        rows.get("Flights") == fares, rows.get("Accommodation") == bed, plan.high_minor == costs["total"],
        rest >= minimum_spend_minor(form) or not estimated,
        all(costs[name] <= top for name, top in limit.items()),
        {c.name: (c.cost_minor, c.limit_minor) for c in built.checks}
        == {name: (costs[name], top) for name, top in limit.items()},
        meets_filters(form, out, back, stay),
        not faults(built.days, flight, stay, list(found["places"].values()), list(found["food"].values()), matrix,
                   trip, costed=itinerary_rows(form, route, 0) is None, hours=hours),
        days_add_up(built, form, trip),
    ))


def plan_card(letter, built, review, wishes, facts):
    costs = {row.name: (row.low_minor or 0, row.high_minor or 0) for row in built.plan.expenses}
    fares, bed = costs["Flights"][1], costs["Accommodation"][1]
    named = prompts.wish_names(wishes)
    return PlanCard(
        label=letter, summary=review.summary, made_by=built.made_by,
        title=CODE_TITLE if built.made_by == "code" else f"Stay at {built.stay.title}",
        better=compare.chosen(review.better, facts["better"]), worse=compare.chosen(review.worse, facts["worse"]),
        extra=compare.extra_used(built),
        trip=built.plan.model_copy(update={"label": f"Plan {letter}", "reason": review.summary}),
        out_airline=built.out.title, back_airline=built.back.title, back_link=built.back.source_url,
        out_price=built.out.price, back_price=built.back.price, flights_minor=fares, hotel_minor=bed,
        itinerary_low_minor=built.plan.low_minor - fares - bed,
        itinerary_high_minor=built.plan.high_minor - fares - bed,
        checks=built.checks, uses_extra=built.uses_extra, left_out=built.left_out, days=built.days,
        wishes=[WishResult(text=named[a.wish].text, status=a.status, quote=a.quote) for a in review.wishes])


class Nodes:
    def __init__(self, model, cache):
        self.model, self.cache = model, cache

    def check(self, state):
        with workflow.step(None, "Checking your form"):
            form = state["form"]
            checked = check_form(form, state["today"])
            if checked.errors:
                return {"checked": checked, "status": "check_form", "next": "finish"}
            trip = to_trip(form, checked.route)
            return {"checked": checked, "trip": trip, "legs": route_legs(trip, checked.route),
                    "notes": list(checked.warnings), "next": "understand"}

    def understand(self, state):
        form, route = state["form"], state["checked"].route
        understanding, calls, notes = None, 0, []
        with workflow.step(None, "Reading your wishes") as output:
            if form.interests or form.notes:
                try:
                    understanding, calls = ask(
                        self.model, prompts.UNDERSTAND_SYSTEM, prompts.understand_payload(form, route),
                        Understanding, prompts.check_understanding, state["deadline"])
                except AIFailed as exc:
                    calls, output["status"] = exc.calls, "failed"
                    notes = [f"The AI could not read your wishes, so your own words were used as they are. {exc}"]
            wishes = prompts.read_wishes(form, understanding)
            output["wishes"] = len(wishes)
        hours = read_hours(understanding and understanding.times)
        if said := hours_note(hours):
            notes = [*notes, said]
        return {"wishes": wishes, "ai_calls": calls, "notes": notes, "hours": hours,
                "hotel_query": hotel_words(form, understanding and understanding.hotel_search),
                "place_query": understanding and understanding.place_search,
                "food_query": understanding and understanding.food_search}

    def search_out(self, state):
        return run_search("outbound", "Searching outbound flights", lambda: search.outbound(
            state["form"], state["checked"].route, state["trip"], self.cache, state["fresh"]))

    def search_back(self, state):
        return run_search("returning", "Searching return flights", lambda: search.returning(
            state["form"], state["checked"].route, state["trip"], self.cache, state["fresh"]))

    def search_places(self, state):
        form = state["form"]
        wanted = visits_wanted(form, calendar_days(form))
        return run_search("places", "Searching places to visit", lambda: search.places(
            state["trip"], state["place_query"], wanted, self.cache, state["fresh"]))

    def search_hotels(self, state):
        form = state["form"]
        check_in = usual_arrival(state.get("outbound", {}).values(), form.back)
        if not check_in:
            return {"check_in": None}
        update = run_search("hotels", "Searching hotels", lambda: search.hotels(
            all_hotels(form), state["checked"].route, state["trip"], check_in, form.back, self.cache,
            state["hotel_query"], fresh=state["fresh"]))
        return {"check_in": check_in, **update}

    def keep(self, state):
        if state.get("failures"):
            return {"status": "search_failed", "next": "finish"}
        found = {kind: list(state.get(kind, {}).values()) for kind in KINDS}
        title = (f"Checking {counted(len(found['outbound']), 'outbound flight')}, "
                 f"{counted(len(found['returning']), 'return flight')} and "
                 f"{counted(len(found['hotels']), 'hotel')} against your limits")
        with workflow.step(None, title) as output:
            update = self._keep(state, found)
            if usable := update.get("usable"):
                output.update({kind: len(options) for kind, options in usable.items()})
        return update

    def _keep(self, state, found):
        form, check_in, dropped = state["form"], state["check_in"], []
        hotels = fitting(form, found["hotels"])
        outbound = [o for o in found["outbound"] if not check_in or o.arrival.date() == check_in]
        if late := len(found["outbound"]) - len(outbound):
            dropped.append(f"Left out outbound flights that do not land on {check_in:%d %b}: {late}.")
        fixed = fixed_minor(form, state["trip"], state["legs"])
        out, back, stay, removed, blockers = keep_possible(form, state["trip"], outbound, found["returning"],
                                                           hotels, fixed)
        low_out, low_back = (cheapest([o for o in options if o.price is not None])
                             for options in (outbound, found["returning"]))
        if not check_in:  # hotels were not searched, so say nothing about them
            blockers = (["Every outbound flight lands on or after your return date. Choose a later return date."]
                        if outbound else find_blockers(
                            limits(form), None, low_back, 0, fixed, "",
                            nothing_priced(form, state["trip"], outbound, found["returning"], [])))
        elif not stay and not state.get("cheap_hotels"):  # also so that the lowest cost we state is true
            return {"cheap_hotels": True, "pending": ("hotels", None, search.LOWEST_PRICE), "next": "search_more"}
        dropped += removed
        if not blockers and not found["places"]:
            blockers = ["No places to visit were found there. Check the destination."]
        if blockers or not (out and back and stay):
            return {"status": "nothing_fits", "change": blockers, "keep_removed": dropped, "next": "finish"}
        rows, shown, note = prompts.name_rows(state.get("rows", {}), out, back, stay, found["places"],
                                              state.get("first", ()))
        usable = {"outbound": out, "returning": back, "hotels": stay, "places": found["places"]}
        return {"usable": usable, "rows": rows, "shown": shown, "keep_notes": [note] * bool(note),
                "keep_removed": dropped, "next": "suggest"}

    def search_more(self, state):
        kind, words, sort_by = state["pending"]
        form, used = state["form"], state["searches"]
        if kind == "hotels":
            call = partial(search.hotels, all_hotels(form), state["checked"].route, state["trip"], state["check_in"], form.back,
                           self.cache, words, sort_by, fresh=state["fresh"], used=used)
        else:  # nothing wanted, so only the focused search runs
            call = partial(search.places, state["trip"], words, 0, self.cache, fresh=state["fresh"], used=used)
        update = run_search(kind, f"Searching once more for {kind}", call)
        if "failures" in update and not sort_by:  # the AI's own search: there are results to go on with
            return {"searches": update["searches"], "notes": [EXTRA_FAILED]}
        if kind in update:
            old = state.get(kind, {})
            new = {key: option for key, option in update[kind].items() if key not in old}
            update["first"] = [*state.get("first", []), *new]
            update[kind] = old | new  # a result seen before keeps its first price
        return update

    def suggest(self, state):
        form, shown, wishes = state["form"], state["shown"], state["wishes"]
        again = not state.get("asked_again") and state["searches"] < search.OPTIONAL_LIMIT - 1  # one for restaurants
        good = [pick for pick, _ in state.get("good", []) if pick]
        args = (shown, wishes, again, good)
        payload = prompts.suggest_payload(form, state["trip"], state["checked"].route, state["legs"], shown, wishes,
                                          good, state.get("fix", []), again)
        title = (f"Asking the AI for plans from {counted(len(shown['hotels']), 'hotel')} and "
                 f"{counted(len(shown['places']), 'place')}")
        with workflow.step(None, title) as output:
            try:
                value, calls = ask(self.model, prompts.SUGGEST_SYSTEM, payload, Suggestion,
                                   lambda v: prompts.check_suggestion(v, *args), state["deadline"],
                                   settle=lambda v, _: prompts.settle_suggestion(v, *args))
            except AIFailed as exc:
                output["status"] = "failed"
                spare = state.get("spare", [])
                if not (state.get("tries") or state.get("good") or spare):
                    return {"ai_calls": exc.calls, "status": "ai_failed", "next": "finish", "notes": [f"Why it stopped: {exc}"]}
                return {"ai_calls": exc.calls, "picks": spare, "next": "build",
                        "notes": ["The AI stopped answering, so its earlier answers were used."]}
            output["plans"] = len(value.plans)
        if not (wanted := prompts.wanted_search(value, wishes, again)):
            return {"ai_calls": calls, "picks": value.plans, "next": "build"}
        pending = (("hotels", hotel_words(form, wanted.query), None) if wanted.what == "hotel"
                   else ("places", wanted.query, None))
        return {"ai_calls": calls, "asked_again": True, "pending": pending, "spare": value.plans,
                "next": "search_more"}

    def build(self, state):
        picks = state["picks"]
        with workflow.step(None, f"Adding up {counted(len(picks), 'suggested plan')}") as output:
            good, fix, problems = self._build(state, picks)
            output["fit"] = len(good)
        tries = state.get("tries", 0) + 1
        update = {"good": good, "fix": fix, "tries": tries, "spare": []}
        if len(good) < 2 and fix and tries <= REPAIRS and state["deadline"] - monotonic() > REPAIR_SECONDS:
            return update | {"next": "suggest"}
        if good:
            return update | {"next": "search_food"}
        with workflow.step(None, "Looking for the lowest-cost flights and hotel that fit") as output:
            usable = state["usable"]
            built = cheapest_plan(state["form"], state["trip"], state["checked"].route, state["legs"],
                                  *(usable[kind] for kind in KINDS), hours=state["hours"])
            output["plans"] = int(built is not None)
        if built is None:
            return update | {"status": "nothing_fits", "change": problems, "next": "finish"}
        note = "No plan suggested by the AI passed our checks, so code chose the lowest-cost flights and hotel that fit."
        return update | {"good": [(None, built)], "notes": [note], "next": "search_food"}

    def _build(self, state, picks):
        """Return (good plans, sentences for the AI to fix, the same problems without row names)."""
        rows, good, fix, problems = state["rows"], list(state.get("good", [])), [], []
        named = [name for pick in picks for name in (pick.hotel, *pick.must, *pick.places)]
        matrix = distances([rows[name] for name in named])
        seen = {(b.out.id, b.back.id, b.stay.id) for _, b in good}
        for pick in picks:
            built = build(state["form"], state["trip"], state["checked"].route, state["legs"], rows[pick.out],
                          rows[pick.back], rows[pick.hotel], [rows[name] for name in pick.places],
                          must=[rows[name] for name in pick.must], matrix=matrix, hours=state["hours"])
            key = (built.out.id, built.back.id, built.stay.id)
            if built.problems:
                problems += built.problems
                fix += [f"The plan with {pick.out}, {pick.back} and {pick.hotel}: {problem}"
                        for problem in built.problems]
            elif key not in seen and len(good) < MOST_PLANS:
                seen.add(key)
                good.append((pick, built))
        return good, fix, problems

    def search_food(self, state):
        """Restaurants, and day trips when the places found are too few for the days. Neither can fail the run."""
        form, trip, used = state["form"], state["trip"], state["searches"]
        update = run_search("food", "Searching restaurants", lambda: search.food(
            trip, state["food_query"], self.cache, state["fresh"], used))
        notes, found = [], update.get("food", {})
        if not found:
            notes = [NO_FOOD]
        result = {"food": found, "searches": update["searches"], "quotes": update.get("quotes", []), "notes": notes}
        used += update["searches"]
        if len(state["places"]) >= visits_wanted(form, calendar_days(form)) or used >= search.OPTIONAL_LIMIT:
            return result
        extra = run_search("places", "Searching day trips", lambda: search.day_trips(
            trip, self.cache, state["fresh"], used))
        new = {key: option for key, option in extra.get("places", {}).items() if key not in state["places"]}
        return result | {"places": state["places"] | new, "day_trips": list(new),
                         "searches": result["searches"] + extra["searches"],
                         "quotes": result["quotes"] + extra.get("quotes", [])}

    def write(self, state):
        form, trip, route, legs = state["form"], state["trip"], state["checked"].route, state["legs"]
        plans = {letter: built for letter, (_, built) in zip("ABC", state["good"])}
        trips = [state["places"][key] for key in state.get("day_trips", [])]
        near = [o for key, o in state["places"].items() if key not in state.get("day_trips", [])]
        food = list(state["food"].values())
        with workflow.step(None, "Writing your days, from morning to dinner") as output:
            written = write_days(self.model, form, trip, route, legs, plans, state["rows"], [*trips, *near], food,
                                 state["wishes"], state["deadline"] - COMPARE_SECONDS, state["hours"])
            if written.failed:
                output["status"] = "failed"
            picked = [p for built in plans.values() for p in [*built.must, *built.picked]]
            matrix = distances([*(built.stay for built in plans.values()), *picked, *trips, *near, *food])

            # Code may only add what the AI could judge: with something to avoid, the places it read and did not rule
            # out, and with a diet, the restaurants it said suit the traveler.
            spare = near
            if any(wish.avoid and wish.about == "days" for wish in state["wishes"]):
                spare = [p for p in near if p.id in written.seen] if written.ruled_out else []
            if any(wish.about == "food" and wish.strict for wish in state["wishes"]):
                food = [o for o in food if o.id in written.suits]
                written.notes.append(CHECK_FOOD)

            def rebuilt(letter, old):
                spares = [p for p in [*old.picked, *spare] if p.id not in written.ruled_out]
                for drafts, eat in ((written.drafts[letter], food), ([], food), ([], [])):
                    new = build(form, trip, route, legs, old.out, old.back, old.stay, spares, must=old.must,
                                made_by=old.made_by, matrix=matrix, drafts=drafts, rows=written.rows, food=eat,
                                why=written.why, hours=state["hours"])
                    if not new.problems:
                        left = [p.title for p in old.picked if p.id not in {*new.plan.places, *written.ruled_out}]
                        return replace(new, picked=old.picked, left_out=left if old.made_by == "ai" else [])
                return None

            good = [(pick, new) for (pick, _), (letter, old) in zip(state["good"], plans.items())
                    if (new := rebuilt(letter, old))]
            output["plans"] = len(good)
        update = {"rows": written.rows, "matrix": matrix, "ai_calls": written.calls, "notes": written.notes}
        if not good:
            return update | {"plans": {}, "choice": Choice(order=[], reviews=[]), "compared": False, "next": "finish"}
        return update | {"good": good, "next": "choose"}

    def choose(self, state):
        form, wishes = state["form"], state["wishes"]
        ordered = sorted(state["good"], key=lambda plan: plan[1].uses_extra)
        built = {letter: plan for letter, (_, plan) in zip("ABC", ordered)}
        lines, rows = prompts.plan_lines(form, state["trip"], built, state["rows"], list(state["places"].values()),
                                         list(state["food"].values()))
        first_from = prompts.pick_first_from(built)
        shared = {"lines": lines, "wishes": wishes, "first_from": first_from, "rows": rows}
        settle, compared = partial(prompts.settle_choice, **shared), True
        payload = prompts.choice_payload(wishes, lines, first_from, compare.facts(built, state["trip"]))
        with workflow.step(None, f"Comparing {counted(len(built), 'plan')}") as output:
            try:
                value, calls = ask(self.model, prompts.CHOOSE_SYSTEM, payload, Choice,
                                   partial(prompts.check_choice, **shared), state["deadline"],
                                   settle=lambda v, _: settle(v))
            except AIFailed as exc:
                output["status"] = "failed"
                calls, compared = exc.calls, False
                value = Choice(order=sorted(built, key=lambda p: built[p].plan.high_minor), reviews=[])
        return {"plans": built, "ai_calls": calls, "compared": compared,
                "choice": prompts.named_choice(settle(value), rows)}

    def finish(self, state):
        if state.get("status") in ("search_failed", "ai_failed"):  # there is no plan to check
            return {"response": self._response(state)}
        with workflow.step(None, "Checking every price, date and limit again") as output:
            response = self._response(state)
            output["plans"] = len(response.plans)
        return {"response": response}

    def _response(self, state):
        status, checked = state.get("status", "plans"), state["checked"]
        notes = [*state.get("notes", []), *state.get("keep_notes", [])]
        cards, change, reason, message, results = [], [], "", MESSAGES.get(status, ""), None
        removed = list(state.get("removed", []))
        hotels = list(state.get("hotels", {}).values())
        if without := len(hotels) - len(fitting(state["form"], hotels)):
            removed.append(f"Left out hotels without the facilities you ticked: {without}.")
        removed += state.get("keep_removed", [])
        if status == "plans":
            cards, reason = self._cards(state, notes)
            message = f"Here {'is' if len(cards) == 1 else 'are'} {counted(len(cards), 'plan')} for your trip."
            if not cards:
                status, message = "nothing_fits", MESSAGES["unconfirmed"]
        elif status == "nothing_fits":
            change = list(dict.fromkeys(state.get("change", [])))[:MOST_CHANGES]
            # Only the removal before any suggestion proves that nothing can fit.
            message = MESSAGES["blocked" if change and not state.get("tries") else "no_plan"]
        if status == "search_failed":
            services = " and ".join(dict.fromkeys(state["failures"]))
            message = (state.get("refused") or
                       [f"The search for {services} failed. Please try again in a few minutes."])[0]
        if status in ("search_failed", "ai_failed"):
            found = {kind: list(state.get(kind, {}).values()) for kind in KINDS}
            results = Results(**found | {"hotels": fitting(state["form"], hotels)})
        return PlanResponse(
            run_id=state["run_id"], status=status, message=message, change=change, plans=cards, reason=reason,
            notes=list(dict.fromkeys(notes)), removed=removed, errors=checked.errors, budget=checked.budget, route=checked.route,
            hours=None if state.get("hours", USUAL) == USUAL else state["hours"],
            results=results, searches=state.get("searches", 0), ai_calls=state.get("ai_calls", 0),
            oldest_quote=min(state.get("quotes", []), default=None))

    def _cards(self, state, notes):
        """(the plans that pass the final check, best first, and why the first is best). Adds to notes."""
        form, choice, wishes = state["form"], state["choice"], state["wishes"]
        found = {kind: state.get(kind, {}) for kind in (*KINDS, "food")}
        checked = (form, state["trip"], state["checked"].route, found, state["matrix"])
        passed = [p for p in choice.order if confirmed(*checked, state["plans"][p], state["hours"])]
        if failed := len(choice.order) - len(passed):
            notes.append(f"{counted(failed, 'plan')} failed the final check, so we do not show {'it' if failed == 1 else 'them'}.")
        if not passed:
            return [], ""
        # Letters follow the order shown, and every comparison is written for exactly these plans.
        plans = dict(zip("ABC", (state["plans"][p] for p in passed)))
        reviews = dict(zip("ABC", (next(r for r in choice.reviews if r.plan == p) for p in passed)))
        facts = compare.facts(plans, state["trip"])
        cards = [plan_card(p, built, reviews[p], wishes, facts[p]) for p, built in plans.items()]
        notes += [f"The hotel price in plan {p} does not include taxes, so the final bill may be higher."
                  for p, built in plans.items() if not built.stay.tax_inclusive]
        if state["checked"].route.abroad and not (form.daily_spend or form.total or form.itinerary):
            notes.append("The cost of meals, visits and cars is not estimated outside India.")
        met = {p: sum(a.status == "met" for a in review.wishes) for p, review in reviews.items()}
        first = compare.wish_sentence("A", met, len(wishes)) if state["compared"] else NOT_COMPARED
        return cards, " ".join(filter(None, [first, compare.reasons(cards[0].better, cards[0].worse)]))


def build_graph(model, cache):
    nodes, graph = Nodes(model, cache), StateGraph(State)
    for name in ("check", "understand", "search_out", "search_back", "search_places", "search_hotels", "keep",
                 "search_more", "suggest", "build", "search_food", "write", "choose", "finish"):
        graph.add_node(name, getattr(nodes, name))

    def route(*targets):
        return lambda state: state["next"], list(targets)

    graph.add_edge(START, "check")
    graph.add_conditional_edges("check", *route("understand", "finish"))
    for name in ("search_out", "search_back", "search_places"):
        graph.add_edge("understand", name)
    graph.add_edge("search_out", "search_hotels")
    graph.add_edge(["search_hotels", "search_back", "search_places"], "keep")
    graph.add_conditional_edges("keep", *route("search_more", "suggest", "finish"))
    graph.add_edge("search_more", "keep")
    graph.add_conditional_edges("suggest", *route("search_more", "build", "finish"))
    graph.add_conditional_edges("build", *route("suggest", "search_food", "finish"))
    graph.add_edge("search_food", "write")
    graph.add_conditional_edges("write", *route("choose", "finish"))
    graph.add_edge("choose", "finish")
    graph.add_edge("finish", END)
    return graph.compile()


def run_plan(model, cache, request, today, emit=None) -> PlanResponse:
    graph = build_graph(model, cache)
    start = {"run_id": str(request.run_id), "form": request.form, "today": today, "fresh": request.fresh,
             "deadline": monotonic() + RUN_SECONDS, "searches": 0, "ai_calls": 0}
    if not emit:
        return graph.invoke(start)["response"]
    state = {}
    token = workflow.enabled.set(True)
    try:
        for mode, update in graph.stream(start, stream_mode=["custom", "values"]):
            if mode == "values":
                state = update
            elif isinstance(update, dict) and update.get("type") == "step":
                emit(update)
    finally:
        workflow.enabled.reset(token)
    return state["response"]
