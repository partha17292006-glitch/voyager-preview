"""Synthetic traveler requests and expected structured inputs, independent of model output."""
from dataclasses import dataclass
from datetime import date

TODAY = date(2026, 12, 19)
START = "2027-01-09"
END = "2027-01-13"
FULL = ("flight", "hotel", "activity")


@dataclass(frozen=True)
class Case:
    name: str
    sections: tuple[str, ...]
    prompt: str
    changes: dict
    expect: str = "ok"
    fault: str = ""


def scenarios():
    flight = dict(origin="Delhi", destination="Jaipur", departure_date=START,
                  departure_airport="DEL", arrival_airport="JAI")
    stay = dict(destination="Jaipur", check_in_date=START, nights=4)
    days = dict(destination="Jaipur", days=3, check_in_date=START)
    full = dict(**flight, days=5, nights=4, trip_type="round_trip")
    fly = "Flights only from Delhi DEL to Jaipur JAI on 9 Jan 2027. "
    hotel = "Find a hotel in Jaipur from 9 Jan 2027 for four nights. "
    visit = "Plan three days of sightseeing in Jaipur starting 9 Jan 2027. "
    plan = "Plan my full trip from Delhi DEL to Jaipur JAI on 9 Jan 2027 with round-trip flights, four hotel nights and five days of sightseeing. "

    def f(name, extra="", expect="ok", fault="", **changes):
        yield Case(name, ("flight",), fly + extra, flight | changes, expect, fault)

    def h(name, extra="", expect="ok", fault="", **changes):
        yield Case(name, ("hotel",), hotel + extra, stay | changes, expect, fault)

    def a(name, extra="", expect="ok", fault="", **changes):
        yield Case(name, ("activity",), visit + extra, days | changes, expect, fault)

    def p(name, extra="", expect="ok", fault="", **changes):
        yield Case(name, FULL, plan + extra, full | changes, expect, fault)

    # Start with a representative request from each mode for short live runs.
    yield from f("business", "Business class only.", cabin="business")
    yield from h("pool", "A pool is mandatory.", hotel_requirements=["pool"])
    yield from a("relaxed", "Take it slow.", pace="relaxed")
    yield from p("strict", "Hard cap of INR 30000 for everyone.", budget=30000, budget_mode="strict")
    yield from f("economy", "Economy seats.", cabin="economy")
    yield from f("nonstop", "No connections.", nonstop=True)
    yield from f("cheap", "Show the cheapest first.", lowest_fare=True)
    yield from f("fare-cap", "Maximum airfare INR 4500.", flight_max_price=4500)
    yield from f("no-fare", "I cannot spend more than INR 500.", "empty", flight_max_price=500)
    yield from f("family", "Two adults with children aged 7 and 13.", adults=2, child_ages=[7, 13])
    yield from f("infant", "One adult and a one-year-old.", "ask", child_ages=[1])
    yield from f("return", "Fly back 13 Jan 2027.", trip_type="round_trip", return_date=END)
    yield from f("wrong-route", "Use these exact airports.", "empty", "wrong-route")
    yield from f("wrong-date", "That exact day only.", "empty", "wrong-date")
    yield from f("duplicate", "Only send the request once.", "replay")
    yield Case("road", ("flight",), "Any flight from Guwahati to Shillong on 9 Jan 2027?",
               dict(origin="Guwahati", destination="Shillong", departure_date=START))
    yield Case("gateways", ("flight",), "Find a flight from Delhi to Meghalaya on 9 Jan 2027.",
               dict(origin="Delhi", destination="Meghalaya", departure_date=START))
    yield Case("typo", ("flight",), "Find flights from DEL to JAI, date undecided.",
               dict(origin="DEL", destination="JAI"), "followup")

    yield from h("indoor", "It must have an indoor pool.", "empty", hotel_requirements=["indoor pool"])
    yield from h("wifi", "Require Wi-Fi.", hotel_requirements=["wifi"])
    yield from h("amenities", "I need a pool and Wi-Fi.", hotel_requirements=["pool", "wifi"])
    yield from h("stay-cap", "Total under INR 9000.", hotel_max_total=9000)
    yield from h("no-stay", "My maximum is INR 900 total.", "empty", hotel_max_total=900)
    yield from h("rooms", "Two adults in two rooms.", adults=2, rooms=2)
    yield from h("room-limit", "One adult, two rooms.", "ask", rooms=2)
    yield from h("child-stay", "One adult and a six-year-old.", child_ages=[6])
    yield from h("taxes", "Flag any uncertain taxes.", fault="taxes")
    yield from h("no-quote", "Keep unpriced properties visible.", fault="unpriced")
    yield from h("conflict", "But check out on 11 Jan 2027.", "ask", check_out_date="2027-01-11")
    yield Case("missing-date", ("hotel",), "Need a hotel in Jaipur for two nights, no dates yet.",
               dict(destination="Jaipur", nights=2), "ask")
    yield Case("hotel-typo", ("hotel",), "A three-night stay in Jaipur, please.",
               dict(destination="Jaipur", nights=3), "followup")

    yield from a("packed", "Fit as much as possible.", pace="packed")
    yield from a("art", "I love art.", activity_preferences="art")
    yield from a("adventure", "Prioritize adventure.", activity_preferences="adventure")
    yield from a("closed", "Skip closed places.", "empty", "closed")
    yield from a("limited-hours", "Check admission hours.", fault="limited-hours")
    yield from a("no-hours", "Show provisional visits.", fault="no-hours")
    yield from a("no-gps", "Warn about missing route information.", fault="no-gps")
    yield from a("fallback", "Find alternative attractions.", fault="fallback")
    yield from a("no-sights", "Only include places you find.", "empty", "no-sights")
    yield from a("activity-retry", "Try again if unavailable.", "retry", "activity")
    yield Case("one-day", ("activity",), "Jaipur sightseeing for a day, no dates yet.",
               dict(destination="Jaipur", days=1))
    yield Case("no-days", ("activity",), "What should I do in Jaipur? Build me an itinerary.",
               dict(destination="Jaipur"), "ask")
    yield Case("too-long", ("activity",), "Make a 31-day itinerary in Jaipur.",
               dict(destination="Jaipur", days=31), "ask")

    yield from p("flexible", "Target INR 50000 total with flexibility, allow INR 30000 for extras.",
                 budget=50000, extra_costs=30000)
    yield from p("over-limit", "Hard cap INR 30000 with INR 20000 extras.", "reject",
                 budget=30000, budget_mode="strict", extra_costs=20000)
    yield from p("over-flex", "Target INR 50000 with INR 45000 extra expenses.", "reject",
                 budget=50000, extra_costs=45000)
    yield from p("per-person", "Two adults, budget INR 20000 each.", budget=20000, budget_basis="person", adults=2)
    yield from p("basis", "Two adults. Budget INR 30000.", "ask", adults=2, budget=30000)
    yield from p("late", "Arriving late, keep the first evening free.", fault="late")
    yield from p("partial", "Tell me about any missing fees.", fault="taxes")
    yield from p("hotel-retry", "Retry missing hotels.", "retry", "hotel")
    yield from p("flight-retry", "Retry unavailable flights.", "retry", "flight")
    yield from p("places-retry", "Retry unavailable attractions.", "retry", "activity")
    yield from p("locked", "Keep my selected flight and hotel when I change pace.", "lock")
    yield from p("prepaid", "Food and entry fees prepaid.", food_per_day=0, ticket_per_visit=0)
    yield from p("hard-filters", "Business class and a mandatory pool.", cabin="business", hotel_requirements=["pool"])
    yield from p("missing-price", "Tell me if hotel prices are missing.", fault="unpriced")
    yield from p("new-budget", "I may change the spending limit.", "revise")
