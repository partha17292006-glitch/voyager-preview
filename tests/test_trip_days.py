"""Full days, offline. Times and money are worked out by hand, on small made-up places."""
import random
import time
import unittest
from datetime import date, datetime, timedelta

from agents.budget import ledger
from agents.routes import Drive
from providers.place_media import place_media
from schemas.planner import ActivityOption, FlightOption, HotelOption, Journey, Trip

from trip_agent.days import (USUAL, arrange, day_plans, faults, hours_note, meal_excess_minor, openings, read_hours,
                             ticket_minor, window)
from trip_agent.models import DayDraft, DayTimes, Stop, Understanding

MONDAY = date(2027, 1, 4)
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def place(key, price=None, hours="Open 24 hours", minutes=90, details=()):
    return ActivityOption(id=key, title=f"Place {key}", source_url="", currency="INR", price_text=price,
                          operating_hours={day: hours for day in WEEKDAYS} if hours else {},
                          visit_minutes=minutes, details=list(details))


def eat(key, price=None, hours="Open 24 hours"):
    return place(key, price, hours)


def flight(nights=2, land="09:00", leave="20:00", transfer=30):
    arrival = datetime.fromisoformat(f"{MONDAY}T{land}")
    back = datetime.fromisoformat(f"{MONDAY + timedelta(days=nights)}T{leave}")
    return FlightOption(id="f", title="F", source_url="", currency="INR", departure=arrival, arrival=arrival,
                        return_departure=back, journey=Journey(route="A to B", arrival_transfer_minutes=transfer,
                                                               return_transfer_minutes=transfer))


HOTEL = HotelOption(id="h", title="Hotel", source_url="", currency="INR", price=5000,
                    check_in_time="2:00 PM", check_out_time="11:00 AM")


def roads(*options, minutes=10, km=5.0):
    ids = ["h", *(o.id for o in options)]
    return {(a, b): Drive(km, minutes, False) for a in ids for b in ids if a != b}


def trip(pace="balanced", rate=18):
    return Trip(currency="INR", adults=2, pace=pace, transfer_rate=rate)


def draft(day, start=None, title="", lunch=None, dinner=None, **parts):
    stops = {part: [Stop(place=name, minutes=length) for name, length in value] for part, value in parts.items()}
    return DayDraft(day=day, plans=["A"], title=title, start=start,
                    lunch=Stop(place=lunch, minutes=60) if lunch else None,
                    dinner=Stop(place=dinner, minutes=60) if dinner else None, **stops)


class Case(unittest.TestCase):
    def run_days(self, waiting=(), drafts=(), must=(), food=(), money=None, fly=None, tr=None, matrix=None,
                 costed=True, why=None, extra=(), hours=USUAL):
        self.fly, self.tr, self.hours = fly or flight(), tr or trip(), hours
        self.places, self.food = [*must, *waiting, *extra], list(food)
        self.matrix = roads(*self.places, *food) if matrix is None else matrix
        rows = {o.id: o for o in [*self.places, *food]}
        result = arrange(self.tr, self.fly, HOTEL, list(drafts), rows, list(waiting), list(must), list(food),
                         self.matrix, money, "ai", why, costed=costed, hours=hours)
        self.assertEqual([], self.check(result.days, costed))
        return result

    def check(self, days, costed=True):
        return faults(days, self.fly, HOTEL, self.places, self.food, self.matrix, self.tr, costed, self.hours)


def visits(day):
    return [s.id for s in day.stops if s.kind == "visit"]


def meals(day):
    return [(s.part, s.id, s.start) for s in day.stops if s.kind == "meal"]


class Timetable(Case):
    def test_openings(self):
        self.assertEqual(([(1140, 1380)], None), openings("7–11 PM"))
        self.assertEqual(([(720, 930), (1140, 1380)], None), openings("12–3:30 PM, 7–11 PM"))
        self.assertEqual(([(690, 900)], None), openings("11:30–3 PM"))
        self.assertEqual(([(660, 1500)], None), openings("11 AM–1 AM"))  # past midnight
        self.assertEqual(([(1140, 1440)], None), openings("7 PM–12 AM"))
        self.assertEqual(([(480, 1260)], "Christmas might affect these hours"),
                         openings("8\u202fAM–9\u202fPM (Christmas might affect these hours)"))
        self.assertEqual([], openings("Closed")[0])
        self.assertEqual((None, None), openings(None))
        self.assertIsNone(openings("Hours may vary")[0])

    def test_early_landing(self):
        # 06:40 + 60 + 30 transfer + 30 for bags = 08:40.
        self.assertEqual((520, 1320, []), window(flight(land="06:40"), HOTEL, MONDAY, MONDAY, date(2027, 1, 6)))

    def test_late_landing_has_no_day(self):
        start, end, _ = window(flight(land="23:50"), HOTEL, MONDAY, MONDAY, date(2027, 1, 6))
        self.assertEqual(start, end)
        day = self.run_days([place("a")], fly=flight(land="23:50")).days[0]
        self.assertEqual(("arrival", []), (day.kind, day.stops))

    def test_evening_return(self):
        # 21:45 - 120 - 30 = 19:15.
        last = date(2027, 1, 6)
        self.assertEqual((510, 1155, ["Leave for the airport by 19:15."]),
                         window(flight(leave="21:45"), HOTEL, last, MONDAY, last))

    def test_early_return(self):
        last = date(2027, 1, 6)
        start, end, notes = window(flight(leave="05:15", transfer=None), HOTEL, last, MONDAY, last)
        self.assertEqual((start, ["Leave for the airport by 02:15."]), (end, notes))  # 05:15 - 120 - 60

    def test_leaving_the_evening_before(self):
        last = date(2027, 1, 6)
        fly = flight(leave="01:30")  # 01:30 - 150 = 23:00 the day before
        self.assertIn("23:00 on 5 Jan", window(fly, HOTEL, last, MONDAY, last)[2][0])
        fly = flight(leave="00:30")  # 22:00 the day before, so that day ends then
        start, end, notes = window(fly, HOTEL, date(2027, 1, 5), MONDAY, last)
        self.assertEqual((510, 1320), (start, end))
        self.assertIn("22:00 tonight", notes[0])

    def test_christmas_note(self):
        hours = "9 AM–5 PM (Christmas might affect these hours)"
        result = self.run_days([place("a", hours=hours)])
        self.assertIn("Place a: Christmas might affect these hours.", result.days[0].notes)
        self.assertEqual(hours, next(s for s in result.days[0].stops if s.id).hours)

    def test_closing_time(self):
        # Leave 08:50, 10 minutes away, so 09:00 to 10:30.
        for closes, fits in (("10:30", True), ("10:29", False)):
            result = self.run_days([place("a", hours=f"9 AM–{closes} AM")],
                                   drafts=[draft(1, start="08:50", morning=[("a", 90)])],
                                   fly=flight(nights=1, land="05:00", leave="08:00"))
            first = [(s.start, s.end) for s in result.days[0].stops if s.id == "a"]
            self.assertEqual([("09:00", "10:30")] if fits else [], first)
            self.assertEqual([] if fits else ["a"], [p.id for p in result.left_out])

    def test_start_before_the_usual_hour(self):
        result = self.run_days([place("a")], drafts=[draft(2, start="05:30", morning=[("a", 60)])])
        self.assertEqual("05:40", result.days[1].stops[0].start)

    def test_meal_times_and_unnamed_meals(self):
        day = self.run_days(drafts=[draft(2, morning=[("a", 90)])], extra=[place("a")]).days[1]
        self.assertEqual([("lunch", None, "12:00"), ("dinner", None, "19:00")], meals(day))
        self.assertEqual("Lunch near Place a, your choice", next(s for s in day.stops if s.part == "lunch").name)

    def test_no_lunch_after_a_late_arrival(self):
        day = self.run_days([place("a")], fly=flight(land="14:00")).days[0]  # ready 16:00
        self.assertEqual(["dinner"], [p for p, _, _ in meals(day)])

    def test_bags_notes(self):
        days = self.run_days([place("a"), place("b"), place("c")]).days
        self.assertIn("Ask the hotel to keep your bags until check-in at 14:00.", days[0].notes)
        self.assertIn("Ask the hotel to keep your bags after checkout at 11:00.", days[-1].notes)


class Arrange(Case):
    def test_photos_follow_scheduled_stops_and_saved_plan_ids(self):
        a, b, cafe = place("a"), place("b"), eat("c")
        for item in (a, b, cafe):
            item.media = place_media({"thumbnail": "https://lh3.googleusercontent.com/" + item.id}, item.title, "City")
        result = self.run_days([a, b], drafts=[draft(1, morning=[("a", 90)], lunch="c", afternoon=[("b", 90)])],
                               food=[cafe])
        self.assertEqual([a.media, cafe.media, b.media, None], [s.media for s in result.days[0].stops])
        days = day_plans(result.days, self.tr, self.matrix, HOTEL)
        plan = ledger(self.tr, self.fly, HOTEL, days, {"a": a, "b": b}, len(days))
        self.assertEqual({"a": a.media, "b": b.media}, plan.place_media)
        self.assertEqual(plan, type(plan).model_validate_json(plan.model_dump_json()))

    def test_nine_nights_fill_every_day(self):
        result = self.run_days([place(f"p{n}") for n in range(20)], fly=flight(nights=9), tr=trip("packed"))
        counts = [len(visits(d)) for d in result.days]
        self.assertEqual([2] * 10, counts)
        self.assertEqual([], result.left_out)

    def test_pace_caps_code_days(self):
        result = self.run_days([place(f"p{n}") for n in range(20)], tr=trip("relaxed"))
        self.assertEqual([1, 1, 1], [len(visits(d)) for d in result.days])
        self.assertEqual(17, len(result.left_out))

    def test_code_days_use_both_sides_of_lunch(self):
        result = self.run_days([place(f"p{n}") for n in range(4)], fly=flight(nights=3), tr=trip("packed"))
        full = self.run_days([place(f"p{n}") for n in range(16)], fly=flight(nights=3), tr=trip("packed")).days[1]
        self.assertEqual(["morning", "morning", "lunch", "afternoon", "afternoon", "dinner"], [s.part for s in full.stops])
        self.assertEqual([1, 1, 1, 1], [len(visits(day)) for day in result.days])

    def test_code_never_picks_a_restaurant_above_the_meal_estimate(self):
        dear, fair = eat("dear", "₹2,500"), eat("fair", "₹200–400")
        near = roads(place("p"), dear, fair)
        for pair in (("p", "fair"), ("h", "fair")):  # the dear one is nearer
            near[pair] = Drive(9, 25, False)
        result = self.run_days([place("p")], food=[dear, fair], fly=flight(nights=2), matrix=near)
        named = [m[1] for day in result.days for m in meals(day)]
        self.assertIn("fair", named)
        self.assertNotIn("dear", named)
        drafted = self.run_days([], [draft(2, lunch="dear", morning=[("p", 60)])], food=[dear], extra=[place("p")])
        self.assertEqual("dear", meals(drafted.days[1])[0][1])  # the AI may choose it

    def test_few_places_make_rest_days(self):
        result = self.run_days([place(f"p{n}") for n in range(5)], fly=flight(nights=9))
        self.assertEqual([1] * 5 + [0] * 5, [len(visits(d)) for d in result.days])
        rest = result.days[5]
        self.assertEqual(("rest", "Free day to rest and explore on your own"), (rest.kind, rest.title))
        self.assertIn("No more places from the search are left for this day.", rest.notes)
        self.assertEqual(["lunch", "dinner"], [p for p, _, _ in meals(rest)])

    def test_money_for_exactly_one_ticket(self):
        # ₹100 x 2 = 20,000 paise; the car is free at rate 0.
        for money, expected in ((20_000, ["a"]), (19_900, [])):
            result = self.run_days([place("a", "₹100")], money=money, tr=trip(rate=0))
            self.assertEqual(expected, [s for d in result.days for s in visits(d)])
        self.assertIn("Not enough money left for: Place a.", result.notes)

    def test_car_counts_against_money(self):
        # 2 legs x 5 km x 18 = ₹180 on top of the ticket.
        for money, expected in ((38_000, 1), (37_900, 0)):
            result = self.run_days([place("a", "₹100")], money=money)
            self.assertEqual(expected, sum(len(visits(d)) for d in result.days))

    def test_must_is_not_dropped_for_a_normal_place(self):
        # The draft fills the only day the must is open with two normal places.
        must = place("m", hours=None)
        must.operating_hours = {"monday": "Closed", "tuesday": "9 AM–12 PM", "wednesday": "Closed"}
        drafts = [draft(2, morning=[("a", 150), ("b", 30)])]
        result = self.run_days([place("a"), place("b")], drafts=drafts, must=[must])
        self.assertIn("m", visits(result.days[1]))
        self.assertEqual(2, len(visits(result.days[1])))
        self.assertNotIn("m", [p.id for p in result.left_out])

    def test_lunch_may_follow_an_early_afternoon_visit(self):
        # Two hours from the hotel: there at 12:00, and back at the hotel it is too late for lunch.
        far = roads(place("p"), minutes=120)
        result = self.run_days([], [draft(2, afternoon=[("p", 120)])], extra=[place("p", hours="9 AM–2:30 PM")], matrix=far)
        self.assertEqual([("afternoon", "12:00", "14:00"), ("lunch", "14:00", "15:00"), ("dinner", "19:00", "20:00")],
                         [(s.part, s.start, s.end) for s in result.days[1].stops])

    def test_must_gets_the_money_first(self):
        result = self.run_days([place("a", "₹100")], drafts=[draft(1, morning=[("a", 60)])],
                               must=[place("m", "₹100")], money=20_000, tr=trip(rate=0))
        self.assertEqual(["m"], [s for d in result.days for s in visits(d)])
        self.assertEqual(["a"], [p.id for p in result.left_out])

    def test_long_must_takes_the_place_of_a_meal(self):
        result = self.run_days(must=[place("m", minutes=600)], fly=flight(nights=2))
        self.assertIn(["m"], [visits(d) for d in result.days])

    def test_ai_day_keeps_its_count(self):
        drafts = [draft(1, title="Easy start", morning=[("a", 60)]), draft(2, title="Free"), draft(3)]
        result = self.run_days([place("b"), place("c")], drafts=drafts, extra=[place("a")], tr=trip("relaxed"))
        self.assertEqual([["a"], [], []], [visits(d) for d in result.days])
        self.assertEqual(("Easy start", "ai"), (result.days[0].title, result.days[0].made_by))
        self.assertEqual("Free", result.days[1].title)
        self.assertEqual(["b", "c"], [p.id for p in result.left_out])

    def test_bad_drafts(self):
        cases = {"unknown name": [("zz", 60)], "closed": [("shut", 60)], "too long": [("b", 600), ("c", 600)],
                 "restaurant as visit": [("f", 60)]}
        shut = place("shut", hours="Closed")
        for name, stops in cases.items():
            with self.subTest(name):
                result = self.run_days([place("w")], drafts=[draft(1, title="Planned", morning=stops)],
                                       food=[eat("f")], extra=[shut, place("b"), place("c")])
                seen = [s for d in result.days for s in visits(d)]
                self.assertNotIn("f", seen)
                self.assertNotIn("shut", seen)
                self.assertNotEqual("Planned", result.days[0].title)
                self.assertTrue(visits(result.days[0]))  # repaired with another place
        result = self.run_days(drafts=[draft(1, morning=[("a", 60)]), draft(2, morning=[("a", 60)])],
                               extra=[place("a")])
        self.assertEqual([["a"], [], []], [visits(d) for d in result.days])
        self.assertIn("Repeated visits removed: 1.", result.notes)

    def test_place_used_as_restaurant(self):
        result = self.run_days([place("a")], drafts=[draft(1, morning=[("a", 60)], lunch="b")], extra=[place("b")])
        self.assertEqual([None, None], [key for _, key, _ in meals(result.days[0])])
        self.assertIn("b", [s for d in result.days for s in visits(d)] + [p.id for p in result.left_out])

    def test_restaurants(self):
        food = [eat("near"), eat("ai", "₹400–600"), eat("far"), eat("shut", hours="Closed")]
        places = [place("a"), place("b"), place("c")]
        matrix = roads(*places, *food)
        for key in list(matrix):
            if "far" in key:
                matrix[key] = Drive(30, 31, False)  # beyond the 30 minute reach
        result = self.run_days(places, drafts=[draft(1, morning=[("a", 90)], dinner="ai")], food=food,
                               matrix=matrix)
        self.assertEqual(["near", "ai"], [key for _, key, _ in meals(result.days[0])])
        used = [key for d in result.days for _, key, _ in meals(d) if key]
        self.assertEqual(sorted(used), sorted(set(used)))
        self.assertFalse({"far", "shut"} & set(used))

    def test_dinner_past_midnight_hours(self):
        result = self.run_days([place("a")], food=[eat("f", hours="7 PM–1 AM")])
        self.assertIn(("dinner", "f", "19:00"), meals(result.days[0]))

    def test_day_trip_unknown_hours_and_travel(self):
        far = place("a", hours=None)
        result = self.run_days([far], matrix=roads(far, minutes=61))
        self.assertIn("Day trip: Place a is about 61 minutes from your hotel.", result.days[0].notes)
        self.assertIn("Place a: opening hours are not known. Check before you go.", result.days[0].notes)
        result = self.run_days([place("a")], matrix={})
        stop = next(s for s in result.days[0].stops if s.id)
        dinner = result.days[0].stops[-1]  # back at the hotel in time for it
        self.assertEqual([(20, True)] * 2, [(s.travel_minutes, s.travel_assumed) for s in (stop, dinner)])
        self.assertEqual(("Dinner near your hotel, your choice", 0), (dinner.name, result.days[0].return_minutes))

    def test_far_days_have_every_meal_and_one_note(self):
        sights = [place(key) for key in "abc"]
        far = roads(*sights, minutes=122) | {(a.id, b.id): roads(a, b, minutes=5)[a.id, b.id]
                                             for a in sights for b in sights if a != b}
        result = self.run_days([], [draft(2, morning=[("a", 60), ("b", 60)], afternoon=[("c", 60)])],
                               extra=sights, matrix=far)
        day = result.days[1]
        self.assertEqual(["visit", "visit", "meal", "visit", "meal"], [s.kind for s in day.stops])
        self.assertEqual("Dinner near your hotel, your choice", day.stops[-1].name)
        self.assertEqual((122, 0), (day.stops[-1].travel_minutes, day.return_minutes))
        self.assertEqual(["Day trip: Place a, Place b and Place c are about 122 minutes from your hotel."],
                         [note for note in day.notes if "Day trip" in note])

    def test_an_empty_day_takes_a_chosen_place_unless_it_is_for_rest(self):
        chosen = [place("a"), place("b")]
        for pace, rest, expected in (("balanced", False, 1), ("packed", False, 1), ("balanced", True, 0),
                                     ("relaxed", False, 0)):
            with self.subTest(pace=pace, rest=rest):
                drafts = [draft(1), draft(2, morning=[("a", 60)]), draft(3)]
                drafts = [d.model_copy(update={"rest_for": "W1" if rest else None}) for d in drafts]
                result = self.run_days(chosen, drafts, tr=trip(pace))
                self.assertEqual(expected, sum(s.id == "b" for d in result.days for s in d.stops))

    def test_an_unknown_place_does_not_make_a_far_one_near(self):
        lost, far = place("lost"), place("far")
        day = draft(2, morning=[("lost", 60)], afternoon=[("far", 60)])
        result = self.run_days([], [day], extra=[lost, far], matrix=roads(far, minutes=150, km=100.0))
        stops = {s.id: s for d in result.days for s in d.stops if s.id}
        for key, stop in stops.items():
            before = next(d for d in result.days if stop in d.stops)
            self.assertGreaterEqual(before.travel_minutes, 300 if key == "far" else 40)
        same = next(d for d in result.days if any(s.id == "far" for s in d.stops))
        if any(s.id == "lost" for s in same.stops):  # 08:30 + 20, one hour, then 150 minutes and not 20
            self.assertEqual((150, True), (stops["far"].travel_minutes, stops["far"].travel_assumed))

    def test_a_late_start_keeps_lunch(self):
        for start, lunch in (("16:00", "12:00"), ("14:30", "12:00"), ("10:30", "12:00")):
            with self.subTest(start=start):
                result = self.run_days([], [draft(2, start=start, evening=[("a", 60)])], extra=[place("a")])
                self.assertEqual([("lunch", lunch), ("evening", "17:00"), ("dinner", "19:00")],
                                 [(s.part, s.start) for s in result.days[1].stops])

    def test_dinner_near_the_last_stop_after_a_late_visit(self):
        result = self.run_days([], [draft(2, evening=[("a", 120)])], extra=[place("a")])
        dinner = result.days[1].stops[-1]
        self.assertEqual(("Dinner near Place a, your choice", 0), (dinner.name, dinner.travel_minutes))

    def test_about_why_and_price(self):
        cases = {("Old fort.", "Castle", "Road, 3020", "2 reviews"): "Old fort.",
                 ("Castle", "Road, City 3020", "2 reviews"): "Castle",
                 ("Road, City 3020", "1 reviews"): None}
        for details, about in cases.items():
            result = self.run_days([place("a", "₹50", details=details)], why={"a": "You like forts."})
            stop = next(s for s in result.days[0].stops if s.id)
            self.assertEqual((about, "You like forts.", "₹50"), (stop.about, stop.why, stop.price))


class Money(Case):
    def test_readers(self):
        self.assertEqual((0, 0), ticket_minor(place("a", "Free"), 2))
        self.assertEqual((20_000, 20_000), ticket_minor(place("a", "₹100"), 2))
        self.assertEqual((40_000, 100_000), ticket_minor(place("a", "$5"), 2))
        self.assertEqual((20_000, 60_000), meal_excess_minor(eat("f", "₹400–600"), 2))
        self.assertEqual((40_000, 40_000), meal_excess_minor(eat("f", "₹500"), 2))
        for price in ("₹₹", "$20", None, "₹200"):
            self.assertEqual((0, 0), meal_excess_minor(eat("f", price), 2))

    def test_one_day_by_hand_and_the_ledger(self):
        a, b, food = place("a", "₹100"), place("b"), eat("f", "₹400–600")
        result = self.run_days([a, b], drafts=[draft(1, morning=[("a", 90)], lunch="f", afternoon=[("b", 90)])],
                               food=[food])
        day = result.days[0]
        self.assertEqual(["a", "f", "b", None], [s.id for s in day.stops])
        # Car: 4 legs x 5 km x 18 = 36,000. Meals 100,000 to 180,000. Tickets 20,000 and 40,000 to
        # 100,000. Restaurant excess 20,000 to 60,000.
        self.assertEqual((216_000, 396_000), (day.low_minor, day.high_minor))
        self.assertEqual((0, 40), (day.return_minutes, day.travel_minutes))  # the last 10 are before dinner
        for stay in (None, HOTEL):
            made = day_plans(result.days, self.tr, self.matrix, stay)
            self.assertEqual(360, made[0].local_cost)
            self.assertEqual(["a", "b"], made[0].activity_ids)
            plan = ledger(self.tr, self.fly, HOTEL, made, {"a": a, "b": b}, len(made))
            rows = {r.name: (r.low_minor, r.high_minor) for r in plan.expenses}
            excess = [sum(getattr(s, side) for d in result.days for s in d.stops if s.kind == "meal")
                      for side in ("low_minor", "high_minor")]
            for side, name in enumerate(("low_minor", "high_minor")):
                total = sum(rows[r][side] for r in ("Local travel", "Meals", "Admission", "Unpriced visits"))
                self.assertEqual(total + excess[side], sum(getattr(d, name) for d in result.days))

    def test_uncosted_days(self):
        result = self.run_days([place("a")], food=[eat("f", "₹900")], costed=False)
        self.assertEqual({(None, None)}, {(d.low_minor, d.high_minor) for d in result.days})
        self.assertEqual({0}, {s.low_minor for d in result.days for s in d.stops if s.kind == "meal"})
        self.assertIsNone(day_plans(result.days, self.tr, self.matrix)[0].local_cost)


class Faults(Case):
    def setUp(self):
        places = [place("a", "₹100", hours="9 AM–6 PM"), place("b"), place("c")]
        self.days = self.run_days(places, food=[eat("f")],
                                  drafts=[draft(1, morning=[("a", 90)], lunch="f", afternoon=[("b", 90)]),
                                          draft(2, morning=[("c", 90)])]).days

    def broken(self, text, day=0, stop=None, **changes):
        days = [d.model_copy(deep=True) for d in self.days]
        target = days[day] if stop is None else days[day].stops[stop]
        for name, value in changes.items():
            setattr(target, name, value)
        found = self.check(days)
        self.assertTrue(any(text in line for line in found), found)

    def test_each_fault(self):
        # Day 1 is a (09:10), f (12:00), b, dinner.
        self.broken("dates of the trip", number=5)
        self.broken("not a real place", stop=0, id="zz")
        self.broken("not a real restaurant", stop=1, name="Other")
        self.broken("is repeated", day=1, stop=0, id="a", name="Place a")
        self.broken("bad times", stop=0, end="08:00")
        self.broken("wrong travel time", stop=0, travel_minutes=1)
        self.broken("before the traveler can get there", stop=1, start="10:45")
        self.broken("outside its opening hours", stop=0, start="17:00", end="18:30")
        self.broken("ends too late", stop=3, start="21:30", end="22:30")
        self.broken("before the traveler has arrived", stop=0, start="08:00", end="09:00")
        self.broken("before the day starts", day=2, made_by="code",
                    stops=[self.days[2].stops[0].model_copy(update={"part": "morning", "start": "08:00"})])
        self.broken("wrong time for dinner", stop=3, start="18:00")
        self.broken("visit with no place", stop=3, kind="visit")
        self.broken("cost but no place", stop=3, high_minor=1)
        self.broken("wrong cost", stop=0, low_minor=1)
        self.broken("travel total", return_minutes=3)
        self.broken("car is not counted", stops=[self.days[0].stops[1]])
        self.broken("should be a arrival day", kind="full")
        self.broken("day's cost is wrong", high_minor=1)
        self.assertEqual([], self.check(self.days))


class Random(unittest.TestCase):
    HOURS = [None, "Open 24 hours", "Closed", "9 AM–5 PM", "7–11 PM", "12–3:30 PM, 7–11 PM", "6 AM–10 AM",
             "11 AM–1 AM", "Hours may vary", "9 AM–6 PM (Christmas might affect these hours)"]
    PRICES = [None, "Free", "₹100", "₹2,500", "₹400–600", "₹₹"]

    def option(self, rng, key):
        found = place(key, rng.choice(self.PRICES), None, rng.choice([30, 90, 90, 240, 600]))
        found.operating_hours = {d: h for d in WEEKDAYS if (h := rng.choice(self.HOURS))}
        return found

    def test_arranged_days_are_always_right(self):
        rng = random.Random(7)
        for case in range(300):
            with self.subTest(case=case):
                places = [self.option(rng, f"p{n}") for n in range(rng.randint(0, 14))]
                food = [self.option(rng, f"f{n}") for n in range(rng.randint(0, 5))]
                nights = rng.randint(1, 6)
                clock = lambda: f"{rng.randrange(24):02d}:{rng.choice((0, 15, 50)):02d}"
                fly = flight(nights, clock(), clock(), rng.choice([None, 20, 90]))
                matrix = {(a, b): Drive(rng.uniform(1, 60), rng.randint(2, 100), False)
                          for a in ["h", *(o.id for o in places + food)]
                          for b in ["h", *(o.id for o in places + food)] if a != b and rng.random() < 0.85}
                rows = {o.id: o for o in places + food}
                stops = lambda: [(rng.choice([*rows, "zz"]), rng.choice([30, 120, 500]))
                                 for _ in range(rng.randint(0, 3))]
                drafts = [draft(n, rng.choice([None, "05:00", "11:00", "bad"]), "T",
                                rng.choice([None, *rows]), rng.choice([None, *rows]),
                                morning=stops(), afternoon=stops(), evening=stops())
                          for n in range(1, nights + 3) if rng.random() < 0.5]
                must = places[:rng.randint(0, min(3, len(places)))]
                waiting = places[len(must):len(must) + rng.randint(0, 8)]
                money = rng.choice([None, None, None, -5, 0, 20_000, 200_000, 900_000])
                tr = trip(rng.choice(["relaxed", "balanced", "packed"]), rng.choice([0, 18]))
                result = arrange(tr, fly, HOTEL, drafts, rows, waiting, must, food, matrix, money, "ai")
                self.assertEqual([], faults(result.days, fly, HOTEL, places, food, matrix, tr))
                if money is not None:
                    spent = sum(d.high_minor - 180_000 for d in result.days)
                    self.assertLessEqual(spent, max(money, 0))
                wanted = {p.id for p in must + waiting} | {
                    s.place for d in drafts for s in d.morning + d.afternoon + d.evening
                    if s.place.startswith("p")}
                seen = [s.id for d in result.days for s in d.stops if s.kind == "visit"]
                left = {p.id for p in result.left_out}
                self.assertEqual(len(seen), len(set(seen)))
                self.assertFalse(wanted - set(seen) - left)
                self.assertFalse(left & set(seen))
                day_plans(result.days, tr, matrix)


class Speed(Case):
    def test_ten_days_forty_places(self):
        places = [place(f"p{n}", hours="9 AM–6 PM") for n in range(40)]
        food = [eat(f"f{n}") for n in range(16)]
        start = time.perf_counter()
        self.run_days(places, food=food, fly=flight(nights=9), tr=trip("packed"), money=10**9)
        taken = time.perf_counter() - start
        self.assertLess(taken, 1.0)


class OwnHours(Case):
    """The traveler's words can change the hours of a day."""
    LATE = read_hours(DayTimes(back_by="02:00"))

    def stop(self, result, key):
        return next(s for d in result.days for s in d.stops if s.id == key)

    def test_words_become_hours(self):
        usual = (USUAL.start, USUAL.floor, USUAL.end, USUAL.lunch, USUAL.dinner)
        for times, expected in (
                (None, usual), (DayTimes(), usual), (DayTimes(back_by="soon", dinner_from="late"), usual),
                (DayTimes(back_by="02:00"), (600, 0, 1560, *usual[3:])),  # eight hours of sleep
                (DayTimes(back_by="20:00"), (510, 0, 1200, *usual[3:])),
                (DayTimes(back_by="09:00", leave_from="10:00"), (600, 600, 1740, *usual[3:])),  # never past 05:00
                (DayTimes(leave_from="11:00"), (660, 660, 1320, *usual[3:])),
                (DayTimes(dinner_from="22:00"), (510, 0, 1440, usual[3], (1320, 1410))),
                (DayTimes(dinner_from="00:30"), (630, 0, 1590, usual[3], (1470, 1560))),
                (DayTimes(dinner_by="18:00"), (510, 0, 1320, usual[3], (1020, 1080))),
                (DayTimes(no_lunch=True), (510, 0, 1320, None, usual[4]))):
            with self.subTest(times=times):
                found = read_hours(times)
                self.assertEqual(expected, (found.start, found.floor, found.end, found.lunch, found.dinner))

    def test_times_written_inside_a_wish_are_not_lost(self):
        late, empty = {"back_by": "02:00", "lunch_from": None, "no_lunch": False}, {"back_by": None}
        for answer, expected in (({"wishes": [{"text": "Nightlife", "times": late}]}, "02:00"),
                                 ({"wishes": [{"text": "Nightlife", "times": late}], "times": empty}, "02:00"),
                                 ({"wishes": [{"text": "Nightlife", "times": late}], "times": {"back_by": "01:00"}}, "01:00"),
                                 ({"wishes": [{"text": "Forts"}], "times": empty}, None),
                                 ({"wishes": [{"text": "Forts"}]}, None)):
            with self.subTest(answer=answer):
                times = Understanding.model_validate(answer).times
                self.assertEqual(expected, times and times.back_by)

    def test_the_traveler_is_told(self):
        self.assertIsNone(hours_note(USUAL))
        self.assertIn("back at the hotel by 02:00", hours_note(self.LATE))
        self.assertIn("no lunch", hours_note(read_hours(DayTimes(no_lunch=True))))

    def test_a_club_after_dinner_runs_past_midnight(self):
        club, sight = place("club", hours="10 PM–3 AM"), place("sight")
        day = draft(2, morning=[("sight", 60)], dinner="eat", night=[("club", 120)])
        result = self.run_days([], [day], food=[eat("eat")], extra=[club, sight], hours=self.LATE)
        found = self.stop(result, "club")
        self.assertEqual(("night", "22:00", "24:00"), (found.part, found.start, found.end))
        self.assertEqual("dinner", result.days[1].stops[-2].part)

    def test_a_stop_can_start_after_midnight(self):
        club = place("club", hours="12:15 AM–4 AM")
        late = place("late", hours="11:30 PM–4 AM")
        day = draft(2, night=[("late", 60), ("club", 45)])
        found = self.stop(self.run_days([], [day], extra=[late], hours=self.LATE), "late")
        self.assertEqual(("23:30", "00:30", False), (found.start, found.end, found.next_day))
        found = self.stop(self.run_days([], [draft(2, night=[("late", 45)])], extra=[place("late", hours="11:59 PM–4 AM")],
                                        hours=self.LATE), "late")
        self.assertEqual(("00:00", "00:45", True), (found.start, found.end, found.next_day))

    def test_a_club_is_not_planned_with_the_usual_hours_or_past_closing(self):
        for hours, opening in ((USUAL, "10 PM–3 AM"), (self.LATE, "7 PM–10 PM"), (self.LATE, "Closed"), (self.LATE, None)):
            with self.subTest(opening=opening, end=hours.end):
                club = place("club", hours=opening)
                day = draft(2, dinner="eat", night=[("club", 180)])
                result = self.run_days([], [day], food=[eat("eat")], extra=[club], hours=hours)
                for stop in (s for d in result.days for s in d.stops if s.id == "club"):
                    self.assertLessEqual(stop.end, "22:00")  # only earlier, while it is surely open
                    self.assertFalse(stop.next_day)

    def test_unknown_hours_are_never_late(self):
        result = self.run_days([], [draft(2, night=[("bar", 60)])], extra=[place("bar", hours=None)], hours=self.LATE)
        self.assertLessEqual(self.stop(result, "bar").end, "22:00")
        bar = self.stop(result, "bar")
        bar.start, bar.end = "22:30", "23:30"
        self.assertIn("late although its opening hours are not known", " ".join(self.check(result.days)))

    def test_late_dinner_and_no_lunch(self):
        hours = read_hours(DayTimes(dinner_from="22:00", no_lunch=True))
        result = self.run_days([place("a")], [draft(2, morning=[("a", 90)], dinner="eat")], food=[eat("eat")], hours=hours)
        self.assertEqual([("dinner", "eat", "22:00")], meals(result.days[1]))
        self.assertFalse([s for d in result.days for s in d.stops if s.part == "lunch"])

    def test_the_morning_after_waits_for_the_night(self):
        club, sun = place("club", hours="10 PM–5 AM"), place("sun")
        days = [draft(1, night=[("club", 180)]), draft(2, start="01:00", morning=[("sun", 60)])]
        result = self.run_days([], days, extra=[club, sun], hours=self.LATE)
        self.assertGreaterEqual(self.stop(result, "sun").start, "02:00")

    def test_a_night_ends_before_an_early_flight(self):
        fly = flight(leave="05:00")  # leave for the airport at 02:30
        result = self.run_days([], [draft(2, night=[("club", 300)])], extra=[place("club", hours="10 PM–5 AM")], fly=fly,
                               hours=read_hours(DayTimes(back_by="04:30")))
        self.assertEqual("23:30", self.stop(result, "club").end)  # moved to the first night

    def test_a_place_open_only_at_night_does_not_cost_dinner(self):
        club, sight = place("club", hours="9 PM–3 AM"), place("sight")
        for drafts in ([], [draft(2, evening=[("club", 90)])], [draft(2, night=[("club", 90)])]):
            with self.subTest(drafts=len(drafts), part=bool(drafts and drafts[0].night)):
                result = self.run_days([club], drafts, extra=[sight], hours=self.LATE)
                day = next(d for d in result.days if "club" in visits(d))
                self.assertEqual(["dinner", "night"], [s.part for s in day.stops][-2:])
        early = place("show", hours="6 PM–7 PM")  # over before dinner
        day = next(d for d in self.run_days([early.model_copy(update={"visit_minutes": 60})]).days if "show" in visits(d))
        self.assertEqual(["evening", "dinner"], [s.part for s in day.stops][-2:])

    def test_random_late_days_have_no_faults(self):
        pick = random.Random(5)
        for _ in range(150):
            opening = ["9 PM–3 AM", "7 PM–12 AM", "Open 24 hours", "10 AM–5 PM", None, "Closed"]
            options = [place(f"p{n}", hours=pick.choice(opening)) for n in range(9)]
            food = [eat(f"f{n}", hours=pick.choice(opening)) for n in range(4)]
            names = [o.id for o in options]
            drafts = [draft(n, start=pick.choice([None, "05:00", "12:00"]), dinner=pick.choice([None, "f0", "f1"]),
                            **{part: [(pick.choice(names), pick.choice([45, 90, 200]))]
                               for part in ("morning", "evening", "night") if pick.random() < 0.7}) for n in (1, 2, 3)]
            hours = read_hours(DayTimes(back_by=pick.choice([None, "01:30", "04:00", "20:00"]),
                                        dinner_from=pick.choice([None, "21:30", "22:30"]), no_lunch=pick.random() < 0.3))
            self.run_days(options, drafts, food=food, hours=hours,
                          matrix=roads(*options, *food, minutes=pick.choice([10, 40, 90])))


if __name__ == "__main__":
    unittest.main()
