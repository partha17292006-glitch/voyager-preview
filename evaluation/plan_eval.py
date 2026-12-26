"""The acceptance test of Plan My Trip: run the sixteen trips and check every answer against the raw tables.

python -m evaluation.plan_eval [--script] [--runs N] [--jobs N] [--only 3,10] [--results FILE] [--fresh]

Nothing here uses the app's own budget, building or comparing code: it is all worked out again from
evaluation/plan_fixtures.py, so a mistake in the app cannot hide itself.
"""
import argparse
import json
import math
import os
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from contextvars import ContextVar
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import median
from threading import Lock
from time import monotonic
from typing import NamedTuple
from unittest.mock import patch
from uuid import uuid4

from agents.routes import AIRPORTS as INDIAN_AIRPORTS, city, distance, road_matrix
from evaluation import plan_fixtures as tables
from evaluation.plan_cases import AIRPORTS, CASES, TODAY
from evaluation.plan_demo import real_model
from trip_agent.graph import run_plan
from trip_agent.models import PlanRequest
from trip_agent.search import Cache

RESULTS = Path(__file__).with_name("plan_results.json")
RATE, FOOD_LOW, FOOD_HIGH, UNLISTED_LOW, UNLISTED_HIGH = 18, 50_000, 90_000, 20_000, 50_000
MEAL_COVERED = 30_000  # per person a meal; a listed restaurant price above this costs extra
DAY_START, DAY_END = 8 * 60 + 30, 22 * 60
LANDING, BAG_DROP, BEFORE_TAKEOFF = 60, 30, 120
CODE_VISIT = 90  # how long a visit lasts in the days code writes, so also in the lowest possible cost
MEAL, DAY_TRIP = 60, 60  # minutes: a meal, and the drive beyond which a place is a day trip
MEAL_WINDOWS = {"lunch": (12 * 60, 15 * 60), "dinner": (19 * 60, 21 * 60 + 30)}  # earliest and latest start
PART_FROM = {"afternoon": 12 * 60, "evening": 17 * 60, "night": 17 * 60}
UNKNOWN_UNTIL = 22 * 60  # a stop with no listed hours is never later
RESTAURANT_ROW = "Restaurants above the meal estimate"
BOXES = ("total", "flights", "hotel", "itinerary")
WINDOWS = {"morning": (5, 12), "afternoon": (12, 17), "evening": (17, 21), "night": (21, 5)}
FACILITIES = {"pool": "Pool", "breakfast": "Free breakfast", "wifi": "Free Wi-Fi", "parking": "Free parking",
              "air_conditioning": "Air conditioning", "gym": "Fitness center", "spa": "Spa",
              "restaurant": "Restaurant", "kitchen": "Kitchen", "airport_shuttle": "Airport shuttle",
              "pets": "Pet-friendly", "kids": "Child-friendly", "accessible": "Accessible"}
LISTED_AS = {"Wi-Fi": "wifi", "pets allowed": "pets", "child-friendly": "kids", "accessible rooms": "accessible"}
NOT_COMPARED = "The AI could not compare these plans, so the cheapest is listed first."
CODE_TITLE = "Lowest-cost flights and hotel that fit, chosen by code"
OTHER_PLAN = re.compile(r"\b[Pp]lans? [A-C]\b")
WEEKDAY = re.compile(r"\b(mon|tues|wednes|thurs|fri|satur|sun)days?\b", re.I)
PRICE_WORDS = re.compile(r"₹|(?<!\w)(rs\.?|inr|rupees?)(?!\w)", re.I)
NUMBER = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?")
MONEY = r"₹\d+(?:,\d{3})*(?:\.\d\d)?"
COMPARING = re.compile(
    r"\b(cheap(er|est)|best|better|most|more|less|least|fewer|than|only|(clos|high|low|long|short|fast|larg|near)"
    r"(er|est)|top|finest|one|two|three|four|five|six|seven|eight|nine|ten|twice|double|half)\b", re.I)


def rupees(minor):
    return f"₹{minor / 100:,.2f}".removesuffix(".00")


def paise(text):
    return int(round(float(text.strip("₹").replace(",", "")) * 100))


def mins(clock):
    return int(clock[:2]) * 60 + int(clock[3:])


def spoken(parts):
    return " and ".join(filter(None, [", ".join(parts[:-1]), parts[-1]]))


def plain(text):
    return " ".join(re.sub(r"[|,;]", " ", text).split()).casefold()


def hours_text(row, day):
    """The opening hours the search shows for that weekday, or None when it lists none."""
    weekday = f"{day:%A}".casefold()
    text = "Closed" if row.closed == weekday else row.hours or None
    holiday = tables.HOLIDAY.get(row.name) == weekday
    return text + tables.HOLIDAY_NOTE if text and holiday else text


def clock_minutes(text, suffix):
    hour, _, minute = text.partition(":")
    return (int(hour) % 12 + (12 if suffix == "PM" else 0)) * 60 + int(minute or 0)


def openings(text):
    """Opening intervals in minutes. None is unknown and [] is closed."""
    if text is None:
        return None
    text = re.sub(r"\s*\([^)]*\)", "", text)
    if text == "Closed":
        return []
    if text == tables.ALWAYS:
        return [(0, 2880)]
    found = []
    for part in text.split(","):
        (first, first_suffix), (last, suffix) = (end.strip().partition(" ")[::2] for end in re.split("[-–]", part))
        closes = clock_minutes(last, suffix)
        opens = clock_minutes(first, first_suffix or suffix)
        if not first_suffix and opens > closes:  # "11:30–3 PM" opens in the morning
            opens = clock_minutes(first, "AM" if suffix == "PM" else "PM")
        found.append((opens, closes if closes > opens else closes + 1440))  # closes after midnight
    return found


def times(stop):
    """(begin, end) in minutes of the day the stop belongs to. After midnight is above 1440."""
    begin, end = (mins(stop[key]) + 1440 * stop["next_day"] for key in ("start", "end"))
    return begin, end + 1440 if end <= begin else end


def dines_at_hotel(clear, home, limit, dinner):
    """An unnamed dinner is near the hotel when the traveler can be back by the time dinner starts,
    or when a dinner near the last stop would bring them back too late."""
    return clear + home <= dinner or max(clear, dinner) + MEAL + home > limit


class Fare(NamedTuple):
    row: tables.Flight
    departs: datetime
    arrives: datetime
    cost: int  # paise, all travelers
    minutes: int


class Trip:
    """What one case's form means, worked out from the tables alone."""

    def __init__(self, case):
        self.case, self.form = case, case.form
        form = self.form
        self.city = form.destination
        self.codes = AIRPORTS[form.origin], AIRPORTS[form.destination]
        self.party = form.adults + len(form.child_ages)
        self.cars = math.ceil(self.party / 4)
        self.days = (form.back - form.leave).days + 1
        self.centre = city(self.city)
        self.hotels = {h.name: h for h in [*tables.HOTELS[self.city], *tables.CHEAP_HOTELS[self.city],
                                           *(tables.WATERFALL_HOTELS if self.city == "Kochi" else [])]}
        self.sights = [p.name for p in tables.PLACES[self.city]]  # what a plan can hold before any extra search
        self.places = {p.name: p for p in [*tables.PLACES[self.city], *tables.DAY_TRIPS.get(self.city, []),
                                          *tables.NIGHTLIFE.get(self.city, [])]}
        self.use_hours(None)
        self.diners = {r.name: r for r in tables.RESTAURANTS[self.city]}
        abroad = self.codes[1] not in INDIAN_AIRPORTS
        # Without this, days have no costs: daily spending replaces them, or they are not estimated abroad.
        self.costed = not (form.daily_spend or (abroad and not (form.total or form.itinerary)))
        self.legs = self._airport_legs()
        self.outbound = self._fares(*self.codes, form.leave, form.leave_window)
        self.returning = self._fares(*self.codes[::-1], form.back, form.back_window)
        # The app books hotels from the date most outbound flights land, and drops the others.
        arrivals = Counter(f.arrives.date() for f in self.outbound if f.arrives.date() < form.back)
        self.check_in = min(arrivals, key=lambda day: (-arrivals[day], day)) if arrivals else None
        self.outbound = [f for f in self.outbound if f.arrives.date() == self.check_in]
        self.nights = (form.back - self.check_in).days if self.check_in else 0
        rows = self.hotels | self.places | self.diners
        self.matrix = road_matrix({name: row.gps for name, row in rows.items() if row.gps})
        self.limits = {}
        for name in BOXES:
            if money := getattr(form, name):
                count = self.party if money.basis == "person" else 1
                self.limits[name] = (money.amount * count * 100, money.amount * count * (100 + money.percent))
        self._lowest = None

    def use_hours(self, hours):
        """The hours of a day, as the answer says the traveler's words changed them, or the usual ones."""
        hours = hours or {"start": DAY_START, "floor": 0, "end": DAY_END, **MEAL_WINDOWS}
        self.day_start, self.floor, self.day_end = hours["start"], hours["floor"], hours["end"]
        self.meals = {meal: tuple(hours[meal]) for meal in MEAL_WINDOWS if hours[meal]}

    def hours_problems(self, hours):
        case = self.case
        if not (case.back_after or case.dinner_from):
            return [f"the hours are {hours}, but the words do not ask for other hours"] if hours else []
        if not hours:
            return ["the words ask for other hours, but the usual ones were used"]
        found = []
        if case.back_after and hours["end"] <= case.back_after:
            found.append(f"days end at minute {hours['end']}, too early for the words")
        if case.dinner_from and (not hours["dinner"] or hours["dinner"][0] < case.dinner_from):
            found.append(f"dinner is {hours['dinner']}, earlier than the words ask for")
        return found

    def _fares(self, origin, destination, day, window):
        found = []
        for row in tables.FLIGHTS[origin, destination]:
            fare = row.business if self.form.cabin == "business" else row.economy
            hour = mins(row.departs) // 60
            start, end = WINDOWS[window] if window else (0, 24)
            inside = start <= hour < end if start < end else hour >= start or hour < end
            if fare is None or (self.form.nonstop and row.via) or not inside:
                continue
            departs = datetime.fromisoformat(f"{day} {row.departs}")
            arrives = datetime.fromisoformat(f"{day} {row.arrives}") + timedelta(days=row.arrives < row.departs)
            zones = tables.UTC_OFFSET.get(destination, 330) - tables.UTC_OFFSET.get(origin, 330)
            minutes = (mins(row.arrives) - mins(row.departs) - zones) % 1440
            found.append(Fare(row, departs, arrives, fare * self.party * 100, minutes))
        return found

    def _airport_legs(self):
        """(km, minutes): home to airport, airport to destination, and the same two on the way back."""
        points = {code: INDIAN_AIRPORTS[code][:2] for code in self.codes if code in INDIAN_AIRPORTS}
        points |= {key: city(name) for key, name in (("start", self.form.origin), ("end", self.city)) if city(name)}
        matrix = road_matrix(points)
        a, b = self.codes
        legs = (matrix.get(pair) for pair in (("start", a), (b, "end"), ("end", b), (a, "start")))
        return [(leg.km, leg.minutes) if leg else (35.0, 60) for leg in legs]

    def car(self, km):
        return round(km * RATE * self.cars) * 100

    def drive(self, hotel, a, b):
        """(km, minutes). With one end off the map, at least as far as the hotel is from the other end."""
        if (a, b) in self.matrix:
            return self.matrix[a, b].km, self.matrix[a, b].minutes
        km, minutes = 12, 20
        for end in {a, b} - {hotel}:
            if (hotel, end) in self.matrix:
                km, minutes = max(km, self.matrix[hotel, end].km), max(minutes, self.matrix[hotel, end].minutes)
        return km, minutes

    def ready(self, out):
        """When the traveler can first leave the hotel after landing."""
        return out.arrives + timedelta(minutes=LANDING + self.legs[1][1] + BAG_DROP)

    def bounds(self, day, out, back):
        """(usual start, latest time to be back) in minutes of that date."""
        midnight = datetime.combine(day, datetime.min.time())
        gone = back.departs - timedelta(minutes=BEFORE_TAKEOFF + self.legs[2][1])
        limit = min(self.day_end, int((gone - midnight).total_seconds() // 60))
        ready = int((self.ready(out) - midnight).total_seconds() // 60) if day == out.arrives.date() else 0
        return max(self.day_start, ready), limit

    def dates(self):
        return [self.check_in + timedelta(days=i) for i in range((self.form.back - self.check_in).days + 1)]

    def can_visit(self, hotel, name, out, back):
        """Whether this visit, the only one of its day, fits some day of the trip."""
        leg = self.drive(hotel, hotel, name)[1]
        for day in self.dates():
            start, limit = self.bounds(day, out, back)
            slots = openings(hours_text(self.places[name], day))
            for opens, closes in [(0, UNKNOWN_UNTIL)] if slots is None else slots:
                begin = max(start + leg, opens)
                if begin + CODE_VISIT <= min(limit, closes) and begin + CODE_VISIT + leg <= limit:
                    return True
        return False

    # money

    def ticket(self, name):
        """Listed rupees for one person, or None when the search lists no price."""
        return self.places[name].ticket if self.case.ticket_prices else None

    def stop_cost(self, kind, name):
        """(low, high) a named stop adds for the group: a ticket, or a restaurant above the meal estimate."""
        if kind == "visit":
            ticket = self.ticket(name)
            if ticket is None:
                return UNLISTED_LOW * self.party, UNLISTED_HIGH * self.party
            return (ticket * 100 * self.party,) * 2
        found = self.costed and re.fullmatch(r"₹([\d,]+)(?:–([\d,]+))?", self.diners[name].price)
        if not found:  # no price, or only signs such as "₹₹"
            return 0, 0
        return tuple(max(0, paise(value) - MEAL_COVERED) * self.party for value in (found[1], found[2] or found[1]))

    def day_car(self, hotel, names):
        """Sightseeing cars of one day: hotel, the named stops in order, hotel."""
        stops = [hotel, *names, hotel]
        return self.car(sum(self.drive(hotel, a, b)[0] for a, b in zip(stops, stops[1:]))) if names else 0

    def day_cost(self, hotel, named):
        """(low, high) of one date with these (kind, name) stops."""
        if not self.costed:
            return None, None
        car = self.day_car(hotel, [name for _, name in named])
        costs = [self.stop_cost(*stop) for stop in named]
        return tuple(car + meals * self.party + sum(cost[i] for cost in costs)
                     for i, meals in enumerate((FOOD_LOW, FOOD_HIGH)))

    def days_counted(self, back_row_lands):
        return max(self.days, (back_row_lands.date() - self.form.leave).days + 1)

    def itinerary(self, hotel, days, lands):
        """{cost row: (low, high)} for everything except flights and hotel. days: (kind, name) stops per day."""
        form, count = self.form, self.days_counted(lands)
        if form.daily_spend:
            cost = form.daily_spend * 100 * self.party * count
            return {"Daily spending": (cost, cost)}
        if not self.costed:
            return {"Itinerary": (0, 0)}
        transfers = self.car(sum(km for km, _ in self.legs))
        local = sum(self.day_car(hotel, [name for _, name in day]) for day in days)
        stops = [stop for day in days for stop in day]
        visits = [name for kind, name in stops if kind == "visit"]
        known = sum(self.ticket(n) * 100 * self.party for n in visits if self.ticket(n))
        missing = sum(self.ticket(n) is None for n in visits) * self.party
        meals = self.party * count
        rows = {"Airport transfers": (transfers, transfers), "Local travel": (local, local),
                "Meals": (meals * FOOD_LOW, meals * FOOD_HIGH)}
        if known or not missing:
            rows["Admission"] = (known, known)
        if missing:
            rows["Unpriced visits"] = (missing * UNLISTED_LOW, missing * UNLISTED_HIGH)
        extras = [self.stop_cost(*stop) for stop in stops if stop[0] == "meal"]
        if sum(high for _, high in extras):
            rows[RESTAURANT_ROW] = tuple(map(sum, zip(*extras)))
        return rows

    def fixed(self):
        """Food and airport cars, or the daily spending: what every trip costs before anything is visited."""
        if self.form.daily_spend:
            return self.form.daily_spend * 100 * self.party * self.days
        return FOOD_HIGH * self.party * self.days + self.car(sum(km for km, _ in self.legs))

    def cheapest_hotel(self):
        return min((h.night * self.nights * 100 for h in self.hotels.values()
                    if h not in tables.WATERFALL_HOTELS and self.suits(h)), default=None)

    def suits(self, hotel):
        return all(FACILITIES[name] in hotel.amenities for name in self.form.facilities)

    def lowest(self):
        """(lowest possible total of a plan within every box, or None). Tries every combination."""
        if self._lowest is None:
            self._lowest = (min(self._combinations(), default=None),)
        return self._lowest[0]

    def money_fits(self, fares, bed, fixed, visit):
        """Whether one visit can still be paid. The extra is used only when what comes before it needs it."""
        for name, spent in (("total", fares + bed + fixed), ("itinerary", fixed)):
            if name not in self.limits:
                continue
            amount, limit = self.limits[name]
            if spent + visit > (limit if self.form.daily_spend or spent > amount else amount):
                return False
        return True

    def _combinations(self):
        top = {name: limit for name, (_, limit) in self.limits.items()}
        visits = {}
        for name, hotel in self.hotels.items():
            bed = hotel.night * self.nights * 100
            if not self.suits(hotel) or bed > top.get("hotel", math.inf):
                continue
            for out in self.outbound:
                for back in self.returning:
                    fares = out.cost + back.cost
                    if fares > top.get("flights", math.inf):
                        continue
                    for place in self.sights:
                        key = name, place, out.arrives, back.departs
                        if key not in visits:
                            visits[key] = self.can_visit(name, place, out, back)
                        if not visits[key]:
                            continue
                        rows = self.itinerary(name, [[("visit", place)]], back.arrives)
                        rest = sum(high for _, high in rows.values())
                        fixed = sum(rows.get(row, (0, 0))[1]
                                    for row in ("Daily spending", "Airport transfers", "Meals"))
                        if self.money_fits(fares, bed, fixed, rest - fixed):
                            yield fares + bed + rest

    def ending(self):
        return "nothing_fits" if self.lowest() is None else "plans"


class Plan:
    """One shown plan, matched to the table rows it names. Problems are collected, never raised."""

    def __init__(self, trip, card):
        self.trip, self.card, self.label = trip, card, card["label"]
        self.data, self.problems = card["trip"], []
        self.out, self.back = self._flights()
        self.name = self.data["hotel"]["title"]
        self.hotel = trip.hotels.get(self.name)
        if not self.hotel:
            self.wrong(f"hotel {self.name} is not in the tables")
        self.days = card["days"]
        self.named = [[(s["kind"], s["name"]) for s in day["stops"] if s["id"]] for day in self.days]
        self.visited = [name for day in self.named for kind, name in day if kind == "visit"]
        self.eaten = [name for day in self.named for kind, name in day if kind == "meal"]
        for name in self.visited:
            if name not in trip.places:
                self.wrong(f"place {name} is not in the tables")
        for name in self.eaten:
            if name not in trip.diners:
                self.wrong(f"restaurant {name} is not in the tables")

    def wrong(self, text):
        self.problems.append(f"plan {self.label}: {text}")

    def same(self, what, shown, true):
        if shown != true:
            self.wrong(f"{what} is {shown}, the tables give {true}")

    @property
    def known(self):
        return (self.out and self.back and self.hotel and all(n in self.trip.places for n in self.visited)
                and all(n in self.trip.diners for n in self.eaten))

    def _flights(self):
        numbers = self.data["flight"]["numbers"]
        for out in self.trip.outbound:
            first = out.row.numbers.split("+")
            for back in self.trip.returning:
                if numbers == first + back.row.numbers.split("+"):
                    return out, back
        self.wrong(f"flight numbers {numbers} match no allowed pair of flights (date, cabin, stops, time window)")
        return None, None

    # facts

    def check(self):
        if not self.known:
            return
        self.check_flight()
        self.check_hotel()
        self.check_days()
        self.check_costs()

    def check_flight(self):
        flight, out, back = self.data["flight"], self.out, self.back
        ways = [list(dict.fromkeys(tables.AIRLINES[n[:2]] for n in f.row.numbers.split("+"))) for f in (out, back)]
        self.same("airline", flight["title"], ", ".join(dict.fromkeys(ways[0] + ways[1])))
        self.same("airline each way", (self.card["out_airline"], self.card["back_airline"]),
                  tuple(", ".join(names) for names in ways))
        for field, moment in (("departure", out.departs), ("arrival", out.arrives),
                              ("return_departure", back.departs), ("return_arrival", back.arrives)):
            self.same(field.replace("_", " "), flight[field], moment.isoformat())
        self.same("stops", (flight["stops"], flight["return_stops"]),
                  tuple(int(bool(f.row.via)) for f in (out, back)))
        self.same("flying minutes", (flight["duration_minutes"], flight["return_minutes"]), (out.minutes, back.minutes))
        if self.trip.form.cabin:
            self.same("cabin", flight["cabin"], self.trip.form.cabin)
        self.same("outbound fare", round(self.card["out_price"] * 100), out.cost)
        self.same("return fare", round(self.card["back_price"] * 100), back.cost)
        self.same("flight price", round(flight["price"] * 100), out.cost + back.cost)
        self.same("flights cost", self.card["flights_minor"], out.cost + back.cost)

    def check_hotel(self):
        shown, row = self.data["hotel"], self.hotel
        bed = row.night * self.trip.nights * 100
        self.same("hotel price", round(shown["price"] * 100), bed)
        self.same("hotel cost", self.card["hotel_minor"], bed)
        self.same("hotel rating", shown["rating"], row.rating)
        self.same("taxes included", shown["tax_inclusive"], row.taxed)
        if not self.trip.suits(row):
            self.wrong(f"{self.name} lacks a ticked facility")

    # the days

    def check_days(self):
        dates = self.trip.dates()
        self.same("days", [(day["number"], day["on_date"]) for day in self.days],
                  [(number, str(on)) for number, on in enumerate(dates, 1)])
        for name, count in Counter(self.visited + self.eaten).items():
            if count > 1:
                self.wrong(f"{name} is used {count} times")
        if not self.visited:
            self.wrong("no visit at all")
        self.check_visit_list()
        for day in self.days:
            self.check_day(day, date.fromisoformat(day["on_date"]))

    def check_visit_list(self):
        """The plan's own list of visits, used by saved plans and totals, must agree with the days shown."""
        names = self.data["places"]
        listed = [(d["on_date"], d["travel_minutes"], d["return_minutes"],
                   [(names.get(v["activity_id"]), v["start"], v["end"], v["travel_minutes"]) for v in d["visits"]])
                  for d in self.data["days"]]
        shown = [(d["on_date"], d["travel_minutes"], d["return_minutes"],
                  [(s["name"], s["start"], s["end"], s["travel_minutes"]) for s in d["stops"] if s["kind"] == "visit"])
                 for d in self.days]
        self.same("number of days listed", len(listed), len(shown))
        for old, new in zip(listed, shown):  # name only the date that differs, not the whole list
            self.same(f"list of visits on {new[0]}", old, new)
        ids = {v["activity_id"] for day in self.data["days"] for v in day["visits"]}
        if ids != set(names):
            self.wrong("the list of places differs from the day plans")

    def check_day(self, day, on):
        trip = self.trip
        start, limit = trip.bounds(on, self.out, self.back)
        # An AI day may leave when it likes, but nobody leaves before they have arrived.
        midnight = datetime.combine(on, datetime.min.time())
        ready = (trip.ready(self.out) - midnight).total_seconds() // 60 if on == self.out.arrives.date() else 0
        floor = start if day["made_by"] == "code" else max(ready, trip.floor)
        out_late = any(stop["part"] == "night" for stop in day["stops"])
        here, near, clear = self.name, "your hotel", None
        for stop in day["stops"]:
            begin, end = times(stop)
            when = f"{stop['name']} on {on:%a %d %b} {stop['start']}-{stop['end']}"
            travel, assumed = 0, False
            if stop["id"]:
                travel, assumed = trip.drive(self.name, here, stop["name"])[1], (here, stop["name"]) not in trip.matrix
                here = near = stop["name"]
                self.check_named(stop, on, begin, end, when)
            else:
                home = trip.drive(self.name, here, self.name)[1]
                if (stop["part"] == "dinner" and "dinner" in trip.meals and here != self.name and not out_late
                        and dines_at_hotel(clear, home, limit, trip.meals["dinner"][0])):
                    travel, assumed, here = home, (here, self.name) not in trip.matrix, self.name
                self.check_unnamed(stop, "your hotel" if travel else near, when)
            if (stop["travel_minutes"], stop["travel_assumed"]) != (travel, assumed):
                self.wrong(f"{when}: travel is {stop['travel_minutes']} minutes, the tables give {travel}"
                           + (", assumed" if assumed else ""))
            if clear is not None and begin < clear + travel:
                self.wrong(f"{when}: overlaps or leaves no time to drive there")
            if begin - travel < floor:
                self.wrong(f"{when}: before the traveler can get there")
            self.check_time(stop, begin, end, when)
            clear = end
        back = trip.drive(self.name, here, self.name)[1] if here != self.name else 0
        if clear is not None and clear + back > limit:
            self.wrong(f"{here} on {on:%a %d %b} ends too late to be back or to leave for the airport")
        self.same(f"drive back on {on:%d %b}", day["return_minutes"], back)
        self.same(f"travel on {on:%d %b}", day["travel_minutes"],
                  back + sum(s["travel_minutes"] for s in day["stops"]))
        self.check_kind(day, on)
        self.check_meals(day, on, start, limit, back)
        self.check_title(day, on)

    def check_time(self, stop, begin, end, when):
        part = stop["part"]
        if not 15 <= end - begin <= 600:
            self.wrong(f"{when}: lasts {end - begin} minutes")
        if (stop["kind"] == "meal") != (part in MEAL_WINDOWS):
            self.wrong(f"{when}: a {stop['kind']} is shown as {part}")
        first, last = self.trip.meals.get(part, (PART_FROM.get(part, 0), 2880))
        if part in MEAL_WINDOWS and part not in self.trip.meals:
            self.wrong(f"{when}: the traveler wants no {part}")
        if not first <= begin <= last:
            self.wrong(f"{when}: wrong time for {part}")

    def check_named(self, stop, on, begin, end, when):
        """A visit or a restaurant against its row."""
        trip, name, meal = self.trip, stop["name"], stop["kind"] == "meal"
        row = trip.diners[name] if meal else trip.places[name]
        text = hours_text(row, on)
        slots = openings(text)
        if slots == []:
            self.wrong(f"{when}: closed that weekday")
        elif slots and not any(opens <= begin and end <= closes for opens, closes in slots):
            self.wrong(f"{when}: outside opening hours {text}")
        elif slots is None and end > UNKNOWN_UNTIL:
            self.wrong(f"{when}: late, although its hours are not known")
        ticket = None if meal else trip.ticket(name)
        price = row.price or None if meal else None if ticket is None else f"₹{ticket:,}" if ticket else "Free"
        for what, true in (("hours", text), ("price", price), ("rating", row.rating)):
            self.same(f"{what} of {name}", stop[what], true)
        self.same(f"cost of {name}", (stop["low_minor"], stop["high_minor"]), trip.stop_cost(stop["kind"], name))
        about = row.about if meal else tables.ABOUT.get(name, "")
        if stop["about"] not in (None, about or row.kind, row.kind):
            self.wrong(f'"{stop["about"]}" is not what the tables say about {name}')
        if stop["why"]:
            self.check_why(stop["why"], row, about)

    def check_unnamed(self, stop, near, when):
        if stop["kind"] != "meal":
            self.wrong(f"{when}: a visit with no place")
        self.same(f"meal without a restaurant, {when},", stop["name"],
                  f"{stop['part'].title()} near {near}, your choice")
        if stop["low_minor"] or stop["high_minor"] or any(stop[key] for key in ("about", "why", "hours", "price")):
            self.wrong(f"{when}: a meal with no restaurant has a price or other facts")

    def check_why(self, why, row, about):
        """A reason may only repeat its row, and name places of this plan."""
        if PRICE_WORDS.search(why):
            self.wrong(f'why of {row.name} gives a price: "{why}"')
        if WEEKDAY.search(why):
            self.wrong(f'why of {row.name} gives a weekday: "{why}"')
        facts = f"{row.name} {row.kind} {about} {row.rating:g} {row.reviews} {row.reviews:,}"
        if extra := set(NUMBER.findall(why)) - set(NUMBER.findall(facts)):
            self.wrong(f"why of {row.name} has the number {min(extra)}, which its row does not give")
        for name in other_names(why, [self.name, *self.visited, *self.eaten]):
            if name not in facts:
                self.wrong(f'why of {row.name} names "{name}", which is not in this plan')

    def check_kind(self, day, on):
        visits = any(stop["kind"] == "visit" for stop in day["stops"])
        kind = ("arrival" if on == self.out.arrives.date() else "departure" if on == self.trip.form.back
                else "full" if visits else "rest")
        self.same(f"kind of {on:%d %b}", day["kind"], kind)

    def check_meals(self, day, on, start, limit, back):
        parts = Counter(stop["part"] for stop in day["stops"])
        for meal, window in self.trip.meals.items():
            if parts[meal] > 1:
                self.wrong(f"{on:%a %d %b} has {parts[meal]} times {meal}")
            elif not parts[meal] and free_for(meal, window, day["stops"], start, limit, back):
                self.wrong(f"{on:%a %d %b} has no {meal} although there was time for it")

    def check_title(self, day, on):
        """Titles name only that day's places, and the notes say what the traveler must know."""
        here = [(s["kind"], s["name"]) for s in day["stops"] if s["id"]]
        rows = [self.trip.diners[n] if kind == "meal" else self.trip.places[n] for kind, n in here]
        facts = " ".join(f"{r.name} {r.about if hasattr(r, 'about') else tables.ABOUT.get(r.name, '')}" for r in rows)
        for name in other_names(day["title"], [self.name, *(n for _, n in here)]):
            if name not in facts:
                self.wrong(f'title "{day["title"]}" of {on:%d %b} names "{name}", which is not on that day')
        for (kind, name), row in zip(here, rows):
            if hours_text(row, on) is None and not any(name in n and "not known" in n for n in day["notes"]):
                self.wrong(f"no note says that the hours of {name} are not known")
            far = kind == "visit" and self.trip.drive(self.name, self.name, name)[1] > DAY_TRIP
            if far and not any(n.startswith("Day trip") and name in n for n in day["notes"]):
                self.wrong(f'{name} has no "Day trip" note')

    def check_day_costs(self):
        for day, named in zip(self.days, self.named):
            self.same(f"cost of {day['on_date']}", (day["low_minor"], day["high_minor"]),
                      self.trip.day_cost(self.name, named))

    def rows(self):
        """{cost row: (low, high)} as it should be."""
        bed = self.hotel.night * self.trip.nights * 100
        fares = self.out.cost + self.back.cost
        return {"Flights": (fares, fares), "Accommodation": (bed, bed),
                **self.trip.itinerary(self.name, self.named, self.back.arrives)}

    def costs(self):
        rows = self.rows()
        total = sum(high for _, high in rows.values())
        fares, bed = rows["Flights"][1], rows["Accommodation"][1]
        return {"total": total, "flights": fares, "hotel": bed, "itinerary": total - fares - bed}

    def check_costs(self):
        rows, costs = self.rows(), self.costs()
        shown = {r["name"]: (r["low_minor"] or 0, r["high_minor"] or 0) for r in self.data["expenses"]}
        for name in sorted(set(rows) | set(shown)):
            self.same(f"cost row {name}", shown.get(name), rows.get(name))
        low = sum(low for low, _ in rows.values())
        self.same("total", (self.data["low_minor"], self.data["high_minor"]), (low, costs["total"]))
        rest = costs["itinerary"]
        self.same("itinerary cost", self.card["itinerary_high_minor"], rest)
        self.same("low itinerary cost", self.card["itinerary_low_minor"], low - costs["flights"] - costs["hotel"])
        self.check_day_costs()
        self.check_limits(costs)
        self.check_extra(rows, costs)

    def check_limits(self, costs):
        checks = {c["name"]: c for c in self.card["checks"]}
        self.same("budget boxes checked", sorted(checks), sorted(self.trip.limits))
        used = []
        for name, (amount, limit) in self.trip.limits.items():
            cost = costs[name]
            if cost > limit:
                self.problems.append(f"over limit: plan {self.label}: {name} costs {rupees(cost)}, "
                                     f"the limit is {rupees(limit)}")
            if name in checks:
                c = checks[name]
                self.same(f"{name} box", (c["amount_minor"], c["limit_minor"], c["cost_minor"],
                                          c["over_amount_minor"]), (amount, limit, cost, max(0, cost - amount)))
            if cost > amount:
                used.append(f"{rupees(cost - amount)} of your extra on the {name} budget")
        self.same("uses extra", self.card["uses_extra"], bool(used))
        self.same("extra sentence", self.card["extra"], f"It uses {spoken(used)}." if used else None)

    def check_extra(self, rows, costs):
        """Sights may use the extra only for a must, and only a wish makes a place a must."""
        wish = self.trip.case.wish
        if wish and not wish.avoid and set(wish.places) & set(self.visited):
            return
        sights = sum(rows.get(row, (0, 0))[1] for row in ("Local travel", "Admission", "Unpriced visits",
                                                           RESTAURANT_ROW))
        for name in ("total", "itinerary"):
            if name in self.trip.limits and costs[name] > self.trip.limits[name][0] >= costs[name] - sights:
                self.wrong(f"sights use the extra on the {name} budget although no wish asks for them")

    # text

    def lines(self):
        """What the tables say about this plan, one fact a line, as a quote may show it without row names."""
        named = dict.fromkeys(stop for day in self.named for stop in day)
        facts = [*map(self._flight_facts, (self.out, self.back)), self._hotel_facts(),
                 *(self._stop_facts(*stop) for stop in named)]
        days = [line for day in self.days for line in self._day_lines(day)]
        return [f"{head} | {fact}" for head, *rest in facts for fact in rest] + days + list(self._cost_lines())

    def _flight_facts(self, fare):
        numbers = fare.row.numbers.split("+")
        airlines = ", ".join(dict.fromkeys(tables.AIRLINES[n[:2]] for n in numbers))
        return [f"{airlines} {'/'.join(numbers)}", f"leaves {fare.departs:%a %d %b %H:%M}",
                f"lands {fare.arrives:%a %d %b %H:%M}",
                f"{'1 stop' if fare.row.via else 'nonstop'}, {fare.minutes // 60} h {fare.minutes % 60:02d} min",
                f"{rupees(fare.cost)} for all travelers", f"cabin {self.trip.form.cabin or 'economy'}"]

    def _hotel_facts(self):
        row, centre = self.hotel, self.trip.centre
        far = (f"{distance(centre, row.gps):.1f} km from the centre" if centre and row.gps
               else "distance from centre unknown")
        taxes = "taxes included" if row.taxed else "taxes not included"
        about = [f"about: {text}" for text in (f"{row.stars}-star hotel" if row.stars else "", row.about) if text]
        if not row.amenities:
            about += [f"about: {name}" for name in row.nearby]
        near = [f"near: {', '.join(row.nearby)}"] if row.amenities and row.nearby else []
        amenities = ["amenities: " + ", ".join(row.amenities[:12])] if row.amenities else []
        return [row.name, f"{rupees(row.night * self.trip.nights * 100)} for the whole stay, {taxes}",
                f"rating {row.rating:g} from {row.reviews:,} reviews", far, *amenities, *about, *near]

    def _stop_facts(self, kind, name):
        trip = self.trip
        if kind == "meal":
            row = trip.diners[name]
            what = "restaurant" + (f", listed price {row.price}" if row.price else "")
            about = row.about
        else:
            row, ticket, about = trip.places[name], trip.ticket(name), tables.ABOUT.get(name)
            listed = "" if ticket is None else f"₹{ticket:,}" if ticket else "Free"
            if ticket == 0:
                what = "ticket free"
            elif trip.form.daily_spend:
                what = f"ticket {listed or 'unknown'}"
            elif listed:
                what = f"ticket {rupees(ticket * trip.party * 100)} for all travelers"
            else:
                what = f"ticket price unknown, count {rupees(UNLISTED_HIGH * trip.party)} for all travelers"
        return [name, f"rating {row.rating:g}", what, *(f"about: {text}" for text in (about, row.kind) if text)]

    def _day_lines(self, day):
        head, on = f"Day {day['number']}", date.fromisoformat(day["on_date"])
        yield f"{head} {on:%a %d %b} | {day['kind']} day"
        for stop in day["stops"]:
            yield f"{head} | {stop['part']} {stop['start']}-{stop['end']}: {stop['name']}"
        if not any(stop["kind"] == "visit" for stop in day["stops"]):
            yield f"{head} | no planned visits"

    def _cost_lines(self):
        costs, unknown = self.costs(), "Itinerary" in self.rows()
        rest = "not estimated" if unknown else f"about {rupees(costs['itinerary'])}"
        yield f"Cost of flights: {rupees(costs['flights'])}"
        yield f"Cost of hotel: {rupees(costs['hotel'])}"
        yield f"Cost of meals, visits and cars: {rest}"
        yield f"Total: {rupees(costs['total'])}" + (" without those costs" if unknown else "")
        for name, (amount, limit) in self.trip.limits.items():
            yield f"Budget for {name}: {rupees(amount)}, never over {rupees(limit)}"
            if costs[name] > amount:
                yield f"Extra used on the {name} budget: {rupees(costs[name] - amount)}"

    def check_text(self):
        """Title, summary and wish quotes."""
        if not self.known:
            return
        lines = [plain(line) for line in self.lines()]
        numbers = {n.replace(",", "") for line in self.lines() for n in NUMBER.findall(line)}
        allowed = [self.name, *self.visited, *self.eaten, *self.hotel.nearby]
        for field in ("title", "summary"):
            text = self.card[field]
            if field == "title" and text not in (f"Stay at {self.name}", CODE_TITLE):
                self.wrong(f'title "{text}" does not name the hotel')
            if found := OTHER_PLAN.search(text):
                self.wrong(f'{field} mentions "{found[0]}"')
            for number in NUMBER.findall(text):
                if len(number.replace(",", "")) > 1 and number.replace(",", "") not in numbers:
                    self.wrong(f"{field} has the number {number}, which the tables do not give for this plan")
            for name in other_names(text, allowed):
                self.wrong(f'{field} names "{name}", which is not in this plan')
        for wish in self.card["wishes"]:
            if wish["status"] != "met" or (self.trip.case.wish and self.trip.case.wish.avoid):
                continue
            quote = plain((wish["quote"] or "").removesuffix("..."))
            if not quote or not any(quote in line for line in lines):
                self.wrong(f'wish "{wish["text"]}" is met, but the quote "{wish["quote"]}" is not in this plan')

    def meets(self, wish):
        visits = bool(set(wish.places) & set(self.visited))
        return not visits if wish.avoid else visits or self.name in wish.hotels


def free_for(meal, window, stops, start, limit, back):
    """Whether an hour was free inside the meal window without moving any stop, drives included."""
    first, last = window
    gaps, clear = [], start
    for stop in stops:
        begin, end = times(stop)
        gaps.append((clear, begin - stop["travel_minutes"]))
        clear = end
    # After the last stop the meal is near it, and the drive back follows. A late dinner can be at the hotel.
    at_hotel = meal == "dinner" and back and dines_at_hotel(clear, back, limit, first)
    gaps.append((clear + back, limit) if at_hotel else (clear, limit - back))
    return any(max(free, first) <= last and max(free, first) + MEAL <= until for free, until in gaps)


def other_names(text, allowed):
    """Hotels and places from any table that the text names although they are not allowed."""
    names = {row.name for group in (*tables.HOTELS.values(), *tables.CHEAP_HOTELS.values(),
                                    tables.WATERFALL_HOTELS, *tables.PLACES.values(), *tables.DAY_TRIPS.values(), *tables.NIGHTLIFE.values(),
                                    *tables.RESTAURANTS.values()) for row in group}
    for name in sorted(allowed, key=len, reverse=True):
        text = text.replace(name, " ")
    return [name for name in sorted(names - set(allowed))
            if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text, re.I if " " in name else 0)]


# comparing sentences

def visit_count(plan):
    return len(plan.visited)


def time_there(plan):
    return int((plan.back.departs - plan.out.arrives).total_seconds() // 60)


def centre_km(plan):
    centre = plan.trip.centre
    return round(distance(centre, plan.hotel.gps), 1) if centre and plan.hotel.gps else None


MEASURES = {  # words -> (value, True if a smaller value is what the words claim, how it is written)
    "Its hotel is rated higher": (lambda p: p.hotel.rating, False, "{:.1f}".format),
    "Its hotel is rated lower": (lambda p: p.hotel.rating, True, "{:.1f}".format),
    "It has more visits": (visit_count, False, str),
    "It has fewer visits": (visit_count, True, str),
    "It gives you more time there": (time_there, False, lambda m: f"{m // 1440} days {m % 1440 // 60} hours"),
    "It gives you less time there": (time_there, True, lambda m: f"{m // 1440} days {m % 1440 // 60} hours"),
    "Its flights take less time both ways": (lambda p: p.out.minutes + p.back.minutes, True,
                                             lambda m: f"{m // 60} h {m % 60:02d} min"),
    "Its flights take more time both ways": (lambda p: p.out.minutes + p.back.minutes, False,
                                             lambda m: f"{m // 60} h {m % 60:02d} min"),
    "Its flights have fewer stops": (lambda p: bool(p.out.row.via) + bool(p.back.row.via), True,
                                     lambda n: str(n) if n else "none"),
    "Its flights have more stops": (lambda p: bool(p.out.row.via) + bool(p.back.row.via), False,
                                    lambda n: str(n) if n else "none"),
    "Its hotel is closer to the centre": (centre_km, True, "{:.1f} km".format),
    "Its hotel is farther from the centre": (centre_km, False, "{:.1f} km".format),
}


def listed_problem(named, mine, others, only, read=str):
    """For "Only this plan visits X", "It does not visit X" and the same about hotel facilities."""
    more = re.search(r"^(.*) and (\d+) more$", named)
    names = [read(name) for name in re.split(r", | and ", more[1] if more else named)]
    elsewhere = set().union(*others.values())
    true = set(mine) - elsewhere if only else elsewhere - set(mine)
    if set(names) - true or len(names) + (int(more[2]) if more else 0) != len(true):
        return f"the true list is {sorted(true)}"
    return None


def listed_by(plan):
    return {name for name, word in FACILITIES.items() if word in plan.hotel.amenities}


def sentence_problem(sentence, me, plans):
    """Why this comparing sentence about plan `me` is not true, or None."""
    mine = plans[me]
    others = {p: plan for p, plan in plans.items() if p != me}
    if found := re.fullmatch(r"It costs (.*?)\.(?: Hotel taxes are not included yet for plan (.*)\.)?", sentence):
        claims = re.findall(rf"({MONEY}) (less|more) than plan ([A-C])", found[1])
        for amount, word, p in claims:
            gap = plans[p].costs()["total"] - mine.costs()["total"] if p in others else 0
            if gap != paise(amount) * (1 if word == "less" else -1):
                return f"the true gap to plan {p} is {rupees(gap)}"
        taxed = [p for p in re.findall(r"\b[A-C]\b", found[2] or "") if p not in plans or plans[p].hotel.taxed]
        return f"plan {taxed[0]} does include taxes" if taxed else None if claims else "no gap is given"
    if found := re.fullmatch(r"(Only this plan visits|It does not visit) (.*)\.", sentence):
        return listed_problem(found[2], mine.visited, {p: o.visited for p, o in others.items()},
                              found[1].startswith("Only"))
    if found := re.fullmatch(r"(Only its hotel lists|Its hotel does not list): (.*)\.", sentence):
        return listed_problem(found[2], listed_by(mine), {p: listed_by(o) for p, o in others.items()},
                              found[1].startswith("Only"), lambda n: LISTED_AS.get(n, n.replace(" ", "_")))
    if (found := re.fullmatch(r"([^:]+): (.*?), against (.*)\.", sentence)) and found[1] in MEASURES:
        value, smaller, show = MEASURES[found[1]]
        if found[2] != show(value(mine)):
            return f"this plan has {show(value(mine))}"
        claims = re.findall(r"(.+?) for plan ([A-C])(?:, | and |$)", found[3])
        for shown, p in claims:
            theirs = value(others[p]) if p in others else None
            if theirs is None or show(theirs) != shown:
                return f"plan {p} has {None if theirs is None else show(theirs)}"
            if theirs == value(mine) or (value(mine) < theirs) != smaller:
                return f"the comparison with plan {p} is the wrong way round"
        return None if claims else "no other plan is given"
    return "the checker does not know this kind of sentence"


def reason_problems(response, plans):
    reason, first = response["reason"], response["plans"][0]
    drawback = first["worse"][:1]
    if first["better"] and drawback:
        drawback = [re.sub("^It", "But it", drawback[0])]
    rest = " ".join(first["better"] + drawback)
    if not reason.endswith(rest):
        return ["reason does not end with plan A's own sentences"]
    opening = reason[:len(reason) - len(rest)].strip()
    met = {p["label"]: sum(w["status"] == "met" for w in p["wishes"]) for p in response["plans"]}
    wanted = len(first["wishes"])
    others = {p: n for p, n in met.items() if p != "A" and n != met["A"]}
    if opening == NOT_COMPARED:
        cheaper = [p for p, plan in plans.items() if plan.costs()["total"] < plans["A"].costs()["total"]]
        return [f"reason says the cheapest is first, but plan {cheaper[0]} costs less"] if cheaper else []
    if not wanted:
        true = ""
    elif wanted == 1 and not met["A"]:
        true = "We could not confirm your wish for this plan."
    elif wanted == 1:
        true = "It meets your wish." + (f" We could not confirm it for plan {spoken(list(others))}." if others else "")
    else:
        against = f", against {spoken([f'{n} for plan {p}' for p, n in others.items()])}" if others else ""
        true = f"It meets {met['A']} of your {wanted} wishes{against}."
    return [] if opening == true else [f'reason starts "{opening}", the wish answers give "{true}"']


# one answer

def check_plans(trip, response):
    cards = response["plans"]
    plans = {card["label"]: Plan(trip, card) for card in cards}
    problems = []
    if not cards:
        return ["status is plans but there is none"], plans
    if list(plans) != list("ABC"[:len(cards)]):
        problems.append(f"plan letters are {[c['label'] for c in cards]}")
    for plan in plans.values():
        plan.check()
        plan.check_text()
        if not plan.hotel or plan.hotel.taxed:
            continue
        if not any(f"plan {plan.label} does not include taxes" in note for note in response["notes"]):
            plan.wrong("no note says that the hotel price leaves out taxes")
    keys = [(tuple(p.data["flight"]["numbers"]), p.name) for p in plans.values()]
    if len(set(keys)) < len(keys):
        problems.append("two plans have the same flights and hotel")
    extra = [card["uses_extra"] for card in cards]
    if extra != sorted(extra):
        problems.append("a plan using extra money is listed before one that does not")
    if all(plan.known for plan in plans.values()):
        for label, plan in plans.items():
            for side in ("better", "worse"):
                for sentence in plan.card[side]:
                    if why := sentence_problem(sentence, label, plans):
                        plan.wrong(f'false sentence "{sentence}": {why}')
        problems += reason_problems(response, plans)
    return problems + [p for plan in plans.values() for p in plan.problems], plans


def true_costs(trip):
    """What each "nothing fits" sentence may state."""
    flights = (min(f.cost for f in trip.outbound) + min(f.cost for f in trip.returning)
               if trip.outbound and trip.returning else None)
    hotel = trip.cheapest_hotel()
    total = None if None in (flights, hotel) else flights + hotel + trip.fixed()
    return {"flights": flights, "hotel": hotel, "itinerary": trip.fixed(), "total": total}


def check_nothing(trip, response):
    problems, named, truth = [], set(), true_costs(trip)
    sentences = [response["message"], *response["change"]]
    if response["plans"]:
        problems.append("nothing fits, yet plans are shown")
    for sentence in response["change"]:
        named.update(re.findall(r"Raise the (\w+) budget", sentence))
        if found := re.search(rf"within ({MONEY})(?: in total)?\. The (?:cheapest|lowest cost) found is ({MONEY})",
                              sentence):
            box = next(b for b, words in (("flights", "pair of flights"), ("hotel", "No hotel"),
                                          ("itinerary", "No itinerary"), ("total", "in total")) if words in sentence)
            if box not in trip.limits or paise(found[1]) != trip.limits[box][1]:
                problems.append(f'"{sentence}" states a limit that is not the {box} limit')
            if paise(found[2]) != truth[box]:
                true = "nothing" if truth[box] is None else rupees(truth[box])
                problems.append(f'"{sentence}" states {found[2]}, the true lowest from the tables is {true}')
        elif "₹" in sentence and not re.search(r" cost is .*, over your \w+ limit", sentence):
            problems.append(f'"{sentence}" states an amount the checker cannot verify')
    if trip.case.boxes and not named & set(trip.case.boxes):
        problems.append(f"no box to change is named (expected {', '.join(trip.case.boxes)}): {sentences}")
    return problems


def case_problems(trip):
    """A wrong case file, or a mistake in this checker."""
    case, found = trip.case, []
    if trip.ending() != case.ending:
        found.append(f"case {case.number}: expects {case.ending}, the tables give {trip.ending()}")
    if case.lowest_total and trip.limits["total"][1] != trip.lowest():
        lowest = "nothing" if trip.lowest() is None else rupees(trip.lowest())
        found.append(f"case {case.number}: the total budget should be the lowest possible cost, {lowest}")
    if case.cheapest_pair and trip.limits["flights"][1] != true_costs(trip)["flights"]:
        found.append(f"case {case.number}: the flights budget should be {rupees(true_costs(trip)['flights'])}")
    return found


def ai_call_problems(trip, response):
    """The fake AI never fails to answer, so each step must have asked it at least once."""
    if response["status"] != "plans":
        return []
    wishes = bool(trip.form.interests or trip.form.notes)
    least = wishes + 1 + math.ceil(len(trip.dates()) / 10) + 1  # understand, suggest, write, choose
    made = response["ai_calls"]
    return [f"only {made} AI calls, at least {least} are needed"] if made < least else []


def search_problems(response, calls):
    """At most 7 searches, and one for restaurants only when there are plans to eat on."""
    problems = []
    if response["searches"] != len(calls) or len(calls) > 7:
        problems.append(f"{response['searches']} searches are reported and {len(calls)} were made (most: 7)")
    plans, food = response["status"] == "plans", calls.count("food")
    if food != plans and not (plans and len(calls) == 7):
        problems.append(f"{food} restaurant searches for the ending {response['status']}")
    return problems


def check_run(trip, response, script=False):
    """Return (problems, quality) for a PlanResponse as a dict. quality is None or True/False for the wish."""
    problems, quality, status = case_problems(trip), None, response["status"]
    trip.use_hours(response["hours"])
    if not script or trip.case.prepared:  # the fake AI answers these only where a trip prepares it
        problems += trip.hours_problems(response["hours"])
    if status == "plans":
        found, plans = check_plans(trip, response)
        problems += found
        if trip.case.eats and not script:
            problems += [f"plan {plan.label}: {name} does not suit the traveler's diet"
                         for plan in plans.values() for name in plan.eaten if name not in trip.case.eats]
        if wish := trip.case.wish:
            for plan in plans.values():
                if plan.known and not plan.meets(wish) and any(w["status"] == "met" for w in plan.card["wishes"]):
                    plan_text = f"plan {plan.label}: says the wish is met, which is false for it"
                    problems.append(plan_text)
            if not script:  # the fake AI does not read wishes
                quality = any(plan.known and plan.meets(wish) for plan in plans.values())
                best = plans.get("A")
                if trip.case.best_must_meet and not (best and best.known and best.meets(wish)):
                    problems.append("wish: the best plan does not meet it")
    elif status == "nothing_fits":
        problems += check_nothing(trip, response)
    if script:
        problems += ai_call_problems(trip, response)
    if status != trip.ending():
        problems.append(f"ending: {status}, the right ending is {trip.ending()}")
    return problems, quality


def readable_warnings(trip, response):
    """Text a person should read: comparing words, number words and names the tables do not have."""
    found = []
    for card in response["plans"]:
        plan = Plan(trip, card)
        if not plan.known:
            continue
        known = set(re.findall(r"\w+", " ".join([*plan.lines(), trip.form.origin, trip.city]).casefold()))
        for field in ("summary",):
            text = card[field]
            if word := COMPARING.search(text):
                found.append(f'plan {card["label"]} {field} has "{word[0]}": {text}')
            names = [w for part in re.split(r"[.!?]\s+", text) for w in re.findall(r"\b[A-Z][a-z]+", part)[1:]
                     if w.casefold() not in known]
            if names:
                found.append(f'plan {card["label"]} {field} has unknown names {names}: {text}')
    return found


# running

calls_of_run = ContextVar("calls_of_run", default=None)
prices_of_run = ContextVar("prices_of_run", default=True)  # whether places list a ticket price


class CountingProvider(tables.PlanProvider):
    """One provider is shared by all threads, so each run keeps its own list of requests."""
    def search(self, params):
        if (mine := calls_of_run.get()) is not None:
            mine.append("food" if "restaurants in " in params.get("q", "").casefold()
                        and params["engine"] == "google_maps" else params["engine"])
        if prices_of_run.get():
            return super().search(params)
        return tables.PlanProvider(ticket_prices=False).search(params)


def run_one(trip, run, model, script):
    """One run of one trip, checked. Must be called inside simulated(CountingProvider())."""
    case, calls, started = trip.case, [], monotonic()
    token, prices = calls_of_run.set(calls), prices_of_run.set(case.ticket_prices)
    record = {"trip": case.number, "run": run, "script": script, "ending": "crashed",
              "problems": [], "warnings": [], "quality": None,
              "searches": 0, "ai_calls": 0, "made_by_code": False, "compared": None, "response": None}
    try:
        ai = tables.Script(*case.prepared) if script else model
        request = PlanRequest(run_id=uuid4(), form=case.form)
        response = run_plan(ai, Cache(), request, TODAY).model_dump(mode="json")
        record["seconds"] = round(monotonic() - started, 1)
        problems, quality = check_run(trip, response, script)
        problems += search_problems(response, calls)
        record.update(
            ending=response["status"], problems=problems, quality=quality, response=response,
            warnings=readable_warnings(trip, response), searches=response["searches"], ai_calls=response["ai_calls"],
            made_by_code=any(c["made_by"] == "code" for c in response["plans"]),
            compared=NOT_COMPARED not in response["reason"] if response["plans"] else None)
    except Exception as exc:  # the message may hold provider details, so only the type is kept
        record.setdefault("seconds", round(monotonic() - started, 1))
        record["problems"] = [f"crashed: {type(exc).__name__}"]
    finally:
        calls_of_run.reset(token)
        prices_of_run.reset(prices)
    return record


def load(path, script, fresh):
    """(runs of this kind, runs of the other kind). A scripted run never wipes real results, or the reverse."""
    saved = json.loads(path.read_text(encoding="utf-8"))["runs"] if path.exists() else []
    mine = [] if fresh else [r for r in saved if r["script"] == script]
    return mine, [r for r in saved if r["script"] != script]


def save(path, records):
    part = path.with_suffix(".part")
    part.write_text(json.dumps({"runs": records}, indent=1, ensure_ascii=False), encoding="utf-8")
    part.replace(path)


def over_limit(record):
    return {p.split(":")[1] for p in record["problems"] if p.startswith("over limit:")}


def wrong_facts(record):
    return [p for p in record["problems"] if not p.startswith(("over limit:", "ending:", "wish:"))]


def right_ending(record):
    return not any(p.startswith(("ending:", "wish:", "crashed:")) for p in record["problems"])


def summary(records):
    total = len(records)
    right = sum(map(right_ending, records))
    over = sum(len(over_limit(r)) for r in records)
    wrong = sum(len(wrong_facts(r)) for r in records)
    needed = math.ceil(total * 34 / 36)
    seconds = [r["seconds"] for r in records]
    quality = [r["quality"] for r in records if r["quality"] is not None]
    alone = sorted({r["trip"] for r in records if r["compared"] is False})
    built = sorted({r["trip"] for r in records if r["made_by_code"]})
    lines = ["", "SUMMARY", f"  Right endings: {right} of {total} (needed: {needed})",
             f"  Plans over a limit: {over}", f"  Wrong facts: {wrong}",
             f"  Seconds: typical {median(seconds):.1f}, slowest {max(seconds):.1f}",
             f"  AI calls: {sum(r['ai_calls'] for r in records)}",
             f"  Trips where code built the plan: {built or 'none'}",
             f"  Trips where the AI could not compare: {alone or 'none'}"]
    if quality:
        lines.append(f"  Quality, at least one plan meets the wish: {sum(quality)} of {len(quality)}")
    passed = not over and not wrong and right >= needed
    return lines + [f"  {'PASS' if passed else 'FAIL'}"]


def report(record):
    line = (f"trip {record['trip']:>2} run {record['run']}: {record['ending']}, {record['seconds']} s, "
            f"{record['searches']} searches, {record['ai_calls']} AI calls, {len(record['problems'])} problem(s)")
    return "\n".join([line, *(f"    {p}" for p in record["problems"])])


def arguments():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--script", action="store_true", help="use the fake AI")
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--jobs", type=int, default=3)
    parser.add_argument("--only", help="trip numbers, such as 3,10")
    parser.add_argument("--results", type=Path, default=RESULTS)
    parser.add_argument("--fresh", action="store_true", help="forget saved runs")
    return parser.parse_args()


def main():
    args = arguments()
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    numbers = [int(n) for n in args.only.split(",")] if args.only else list(CASES)
    records, others = load(args.results, args.script, args.fresh)
    done = {(r["trip"], r["run"]) for r in records if r["ending"] != "crashed"}
    wanted = [(n, run) for run in range(1, args.runs + 1) for n in numbers]
    todo = [key for key in wanted if key not in done]
    settings = patch.dict(os.environ, {"VOYAGER_PROVIDER": "openai"}) if args.script else nullcontext()
    model = None if args.script else real_model()
    lock = Lock()
    # simulated() patches module globals, so it is entered once, around every thread.
    with settings, tables.simulated(CountingProvider()):
        trips = {n: Trip(CASES[n]) for n in numbers}

        def work(key):
            record = run_one(trips[key[0]], key[1], model, args.script)
            with lock:
                records[:] = [r for r in records if (r["trip"], r["run"]) != key] + [record]
                save(args.results, others + records)
                print(report(record), flush=True)

        if len(todo) < len(wanted):
            print(f"{len(wanted) - len(todo)} run(s) already saved in {args.results}. --fresh repeats them.")
        with ThreadPoolExecutor(max(1, args.jobs)) as pool:
            list(pool.map(work, todo))
    chosen = sorted((r for r in records if (r["trip"], r["run"]) in wanted), key=lambda r: (r["trip"], r["run"]))
    if warnings := [f"  trip {r['trip']} run {r['run']}, {w}" for r in chosen for w in r["warnings"]]:
        print("\n".join(["", "TO READ (warnings, not failures)", *warnings]))
    print("\n".join(summary(chosen)))


if __name__ == "__main__":
    main()
