import json
import os
import threading
import unittest
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import requests
from langchain_core.messages import HumanMessage, SystemMessage

from evaluation import plan_fixtures as data
from providers import serp_hotel as hotel_module
from providers.provider import ProviderError, searches_left
from providers.serp_activity import serp_activity
from providers.serp_flight import serp_flight
from providers.serp_hotel import serp_hotel
from providers.serp_maps import serp_maps
from schemas.planner import Trip
from trip_agent.models import Choice, DayDrafts, Suggestion, Understanding

CITIES = {"Jaipur": "JAI", "Goa": "GOI", "Kochi": "COK", "Dubai": "DXB"}
LEAVE, BACK = date(2027, 1, 10), date(2027, 1, 14)


def trip(destination="Jaipur", day=LEAVE, **changes):
    fields = dict(origin="Delhi", destination=destination, departure_date=day, adults=2,
                  trip_type="one_way", currency="INR")
    return Trip(**(fields | changes))


class FlightTests(unittest.TestCase):
    def search(self, origin, destination, **changes):
        return serp_flight(origin, destination, trip(**changes), None)[0]

    def test_both_directions_match_the_table(self):
        with data.simulated():
            for city, code in CITIES.items():
                for origin, destination in (("DEL", code), (code, "DEL")):
                    rows = data.FLIGHTS[origin, destination]
                    found = self.search(origin, destination)
                    self.assertTrue(8 <= len(rows) <= 12)
                    self.assertEqual(len(found), len(rows), city)
                    by_numbers = {" ".join(option.numbers): option for option in found}
                    for row in rows:
                        option = by_numbers[row.numbers.replace("+", " ")]
                        self.assertEqual(option.price, row.economy * 2)
                        self.assertEqual(option.departure.strftime("%Y-%m-%d %H:%M"), f"{LEAVE} {row.departs}")
                        self.assertEqual(option.arrival.strftime("%H:%M"), row.arrives)
                        landed = LEAVE + timedelta(days=data.minutes(row.arrives) < data.minutes(row.departs))
                        self.assertEqual(option.arrival.date(), landed)
                        self.assertEqual(option.stops, 1 if row.via else 0)
                        self.assertTrue(30 < option.duration_minutes < 900)
                    hours = [data.minutes(row.departs) // 60 for row in rows]
                    for start, end in ((5, 12), (12, 17), (17, 21)):
                        self.assertTrue(any(start <= h < end for h in hours), (origin, destination, start))
                    self.assertTrue(any(h >= 21 or h < 5 for h in hours))
                    self.assertTrue(any(o.arrival.date() > LEAVE for o in found))
                    self.assertTrue(any(row.business for row in rows) and any(row.via for row in rows))
                    cheapest = min(rows, key=lambda row: row.economy)
                    hour = data.minutes(cheapest.departs) // 60
                    self.assertTrue(cheapest.via or hour < 7 or hour >= 17, (origin, destination))

    def test_dubai_times_are_local(self):
        with data.simulated():
            out = {o.numbers[0]: o for o in self.search("DEL", "DXB")}
            back = {o.numbers[0]: o for o in self.search("DXB", "DEL")}
        self.assertEqual((out["EK 511"].duration_minutes, back["EK 510"].duration_minutes), (235, 200))

    def test_date_cabin_nonstop_and_group_price(self):
        with data.simulated() as provider:
            later = self.search("DEL", "JAI", day=date(2027, 3, 2))
            self.assertTrue(all(o.departure.date() == date(2027, 3, 2) for o in later))
            business = self.search("DEL", "JAI", cabin="business")
            self.assertEqual(sorted(o.price for o in business), [23600, 24800, 27000])
            self.assertTrue(all(o.cabin == "business" for o in business))
            self.assertEqual(self.search("DEL", "JAI", cabin="first"), [])
            direct = self.search("DEL", "JAI", nonstop=True)
            self.assertEqual(len(direct), 8)
            self.assertTrue(all(o.stops == 0 for o in direct))
            family = self.search("DEL", "JAI", child_ages=[7, 13])
            self.assertEqual(min(o.price for o in family), 2400 * 4)
            self.assertEqual(provider.calls[-1][1]["children"], 1)
            self.assertEqual(self.search("DEL", "BOM"), [])


class HotelTests(unittest.TestCase):
    def search(self, city, look_for=None, nights=4, **changes):
        return serp_hotel(trip(city, **changes), LEAVE, LEAVE + timedelta(days=nights),
                          "United Arab Emirates" if city == "Dubai" else None, look_for)

    def test_every_city_matches_the_table(self):
        with data.simulated():
            for city in CITIES:
                rows = data.HOTELS[city]
                found = self.search(city)
                self.assertGreaterEqual(len(rows), 14)
                self.assertEqual([o.title for o in found], [row.name for row in rows])
                for option, row in zip(found, rows):
                    self.assertEqual(option.price, row.night * 4)
                    self.assertEqual((option.tax_inclusive, option.coordinates), (row.taxed, row.gps))
                    self.assertEqual(option.amenities, list(row.amenities))
                prices = [o.price for o in found]
                self.assertNotIn(prices, (sorted(prices), sorted(prices, reverse=True)))
                self.assertTrue(any(not o.tax_inclusive for o in found) and any(not o.coordinates for o in found))
                self.assertTrue({0, 5} <= {row.stars for row in rows})
            self.assertEqual(self.search("Jaipur", nights=2)[0].price, 2800 * 2)

    def test_lowest_price_search_adds_three_cheaper_hotels(self):
        provider = data.PlanProvider()
        with data.simulated(provider):
            for city in CITIES:
                normal = self.search(city)
                with patch.object(hotel_module, "serp_search", lambda p: provider.search({**p, "sort_by": 3})):
                    cheap = self.search(city)
                extra = {o.title for o in cheap} - {o.title for o in normal}
                self.assertEqual((len(cheap), len(extra)), (len(normal) + 3, 3))
                self.assertEqual([o.price for o in cheap], sorted(o.price for o in cheap))
                self.assertEqual({o.title for o in cheap[:3]}, extra)
                self.assertLess(cheap[2].price, min(o.price for o in normal))

    def test_waterfall_words_add_hotels_only_in_kochi(self):
        def mentions(options):
            return [o for o in options if any("waterfall" in line.casefold() for line in o.details)]

        with data.simulated():
            normal, wish = self.search("Kochi"), self.search("Kochi", "hotel near a Waterfall")
            self.assertEqual((len(wish) - len(normal), len(mentions(wish)), mentions(normal)), (3, 3, []))
            self.assertEqual(len(self.search("Goa", "hotel near a waterfall")), len(data.HOTELS["Goa"]))


class PlaceTests(unittest.TestCase):
    def test_every_city_matches_the_table(self):
        with data.simulated() as provider:
            for city in CITIES:
                rows = data.PLACES[city]
                found = {o.title: o for o in serp_activity(trip(city))}
                self.assertGreaterEqual(len(rows), 18)
                self.assertEqual(len(found), len(rows), city)
                for row in rows:
                    option = found[row.name]
                    self.assertEqual(option.coordinates, row.gps)
                    text = None if row.ticket is None else f"₹{row.ticket:,}" if row.ticket else "Free"
                    self.assertEqual(option.price_text, text)
                    self.assertEqual(len(option.operating_hours), 7)
                    if row.closed:
                        self.assertEqual(option.operating_hours[row.closed], "Closed")
                self.assertTrue(any(r.closed for r in rows) and any(r.ticket is None for r in rows))
                self.assertIn(sum(r.gps is None for r in rows), (1, 2))
            self.assertEqual(len(provider.calls), len(CITIES))
            focused = serp_activity(trip("Jaipur"), focus="old forts")
            self.assertTrue(all("Fort" in o.title for o in focused[:3]))

    def test_opening_hours_are_readable(self):
        from agents.schedule import windows
        for rows in data.PLACES.values():
            for row in rows:
                self.assertTrue(windows(row.hours), row)


WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
# Every hours text the restaurant and day-trip tables are meant to use, without the holiday warning.
HOURS = {"Closed", "Open 24 hours", "12–3:30 PM, 7–11 PM", "7–11 PM", "11 AM–11 PM", "8 AM–11 PM", "6 AM–10 PM",
         "8 AM–10:30 PM", "7:30 AM–9:30 PM", "10 AM–7:30 PM", "12–3 PM, 7–11 PM", "11:30 AM–3:30 PM, 7–11 PM",
         "12–3 PM, 7–10:30 PM", "8:30 AM–12 AM", "9 AM–1 AM", "12–4 PM, 7–10:30 PM", "11 AM–3:30 PM, 6:30–11 PM",
         "8 AM–7 PM", "8:30 AM–9:30 PM", "12–3:30 PM, 6:30–10 PM", "9 AM–6 PM", "12 PM–12 AM", "8 AM–9 PM",
         "12 PM–1 AM", "7:30 AM–11 PM", "5 AM–3 AM", "12:30–3:30 PM, 6:30–11 PM", "10 AM–12 AM", "9 AM–10 PM",
         "9 AM–9 PM", "5:00 AM–9:00 PM", "8 AM–6 PM", "6 AM–6 PM", "8 AM–5 PM", "6 AM–5 PM"}


def open_between(value, start, end):
    """Is it open from start to end, in minutes? A missing AM or PM is taken from the closing time."""
    from agents.schedule import windows
    parts = []
    for part in value.removesuffix(data.HOLIDAY_NOTE).split(", "):
        first, _, last = part.partition("–")
        if last and first[-1].isdigit():
            first += " " + last.split()[-1]
        parts.append(f"{first}–{last}" if last else first)
    slots = windows(", ".join(parts))
    assert slots is not None, value
    return any(opens <= start and end <= closes for opens, closes in slots)


class RestaurantTests(unittest.TestCase):
    def search(self, city, words=""):
        return serp_maps(f"{words}restaurants in {city}", city, "INR", section="food")

    def test_every_row_parses(self):
        with data.simulated() as provider:
            for city in CITIES:
                rows = data.RESTAURANTS[city]
                found = {o.title: o for o in self.search(city)}
                self.assertEqual((len(rows), len(found)), (12, 12), city)
                for row in rows:
                    option = found[row.name]
                    self.assertEqual((option.coordinates, option.price_text), (row.gps, row.price or None))
                    self.assertEqual(len(option.operating_hours), 7 if row.hours else 0, row.name)
                    self.assertEqual(row.about in option.details, bool(row.about))
                    for day, value in option.operating_hours.items():
                        self.assertIn(value.removesuffix(data.HOLIDAY_NOTE), HOURS, row.name)
                        self.assertEqual(value == "Closed", day == row.closed)
                self.assertTrue(any(not r.hours for r in rows) and any(r.closed for r in rows))
                self.assertTrue(any(not r.price for r in rows) and any(r.hours == data.SUPPER for r in rows))
                self.assertFalse({o.id for o in found.values()} & {o.id for o in serp_activity(trip(city))})
            self.assertEqual({section for section, _ in provider.calls}, {"food", "activity"})

    def test_lunch_and_dinner_every_day(self):
        with data.simulated():
            for city in CITIES:
                options = self.search(city)
                for day in WEEKDAYS:
                    for start, end in ((13 * 60, 14 * 60), (20 * 60, 21 * 60)):
                        count = sum(open_between(o.operating_hours.get(day, "Closed"), start, end) for o in options)
                        self.assertGreaterEqual(count, 3, (city, day, start))

    def test_some_are_near_each_hotel_area_and_words_lead(self):
        from agents.routes import distance
        for city in CITIES:
            near = [h for h in data.HOTELS[city] if h.gps and any(
                r.gps and distance(h.gps, r.gps) < 5 for r in data.RESTAURANTS[city])]
            self.assertGreaterEqual(len(near), 10, city)
        with data.simulated():
            self.assertIn("Kerala", " ".join(self.search("Kochi", "goan kerala ")[0].details))


class DayTripTests(unittest.TestCase):
    def test_only_the_day_trip_query_finds_them(self):
        from agents.routes import distance
        with data.simulated() as provider:
            for city in CITIES:
                rows = data.DAY_TRIPS.get(city, [])
                found = serp_maps("day trips from " + city, city, "INR")
                self.assertEqual([o.title for o in found], [row.name for row in rows])
                self.assertEqual(len(rows) >= 3, city in ("Jaipur", "Kochi"))
                others = serp_activity(trip(city)) + serp_maps("restaurants in " + city, city, "INR")
                self.assertFalse({row.name for row in rows} & {o.title for o in others})
                for row in rows:
                    for value in next(o for o in found if o.title == row.name).operating_hours.values():
                        self.assertIn(value.removesuffix(data.HOLIDAY_NOTE), HOURS, row.name)
                    # Over an hour by the app's estimate (1.35 times the straight line, at 35 km/h) from any place.
                    nearest = min(distance(row.gps, place.gps) for place in data.PLACES[city] if place.gps)
                    self.assertGreater(nearest * 1.35 * 60 / 35, 60, row.name)
            self.assertEqual([s for s, _ in provider.calls].count("day trips"), len(CITIES))

    def test_holiday_warnings_and_descriptions(self):
        tables = [*data.RESTAURANTS.values(), *data.DAY_TRIPS.values()]
        self.assertLessEqual(set(data.HOLIDAY), {row.name for rows in tables for row in rows})
        places = [row for rows in [*data.PLACES.values(), *data.DAY_TRIPS.values(), *data.NIGHTLIFE.values()]
                  for row in rows]
        self.assertLessEqual(set(data.ABOUT), {row.name for row in places})
        self.assertTrue(0.6 <= len(data.ABOUT) / len(places) <= 0.8)
        with data.simulated():
            amber = next(o for o in serp_activity(trip()) if o.title == "Amber Fort")
        self.assertEqual(amber.details[0], data.ABOUT["Amber Fort"])


class SimulationTests(unittest.TestCase):
    def test_food_and_day_trips_fail_on_their_own(self):
        searches = {"food": lambda: serp_maps("restaurants in Jaipur", "Jaipur", "INR"),
                    "day trips": lambda: serp_maps("day trips from Jaipur", "Jaipur", "INR"),
                    "activity": lambda: serp_activity(trip())}
        for failing in searches:
            with data.simulated(data.PlanProvider(fail=failing)):
                for name, search in searches.items():
                    if name == failing:
                        with self.assertRaises(ProviderError):
                            search()
                    else:
                        self.assertTrue(search())

    def test_no_ticket_prices_switch(self):
        with data.simulated(data.PlanProvider(ticket_prices=False)):
            places = serp_activity(trip()) + serp_maps("day trips from Jaipur", "Jaipur", "INR")
            food = serp_maps("restaurants in Jaipur", "Jaipur", "INR")
        self.assertEqual({o.price_text for o in places}, {None})
        self.assertTrue(any(o.price_text for o in food))  # real results do show restaurant price levels

    def test_chosen_service_fails_and_calls_are_recorded(self):
        searches = {"flight": lambda: serp_flight("DEL", "JAI", trip(), None),
                    "hotel": lambda: serp_hotel(trip(), LEAVE, BACK),
                    "activity": lambda: serp_activity(trip())}
        for failing in searches:
            with data.simulated(data.PlanProvider(fail=failing)) as provider:
                for name, search in searches.items():
                    if name == failing:
                        with self.assertRaises(ProviderError):
                            search()
                    else:
                        search()
                self.assertEqual([name for name, _ in provider.calls], list(searches))

    def test_each_search_is_counted_like_a_real_one(self):
        token = searches_left.set(2)
        try:
            with data.simulated(data.PlanProvider(fail="flight")) as provider:
                with self.assertRaises(ProviderError):
                    serp_flight("DEL", "JAI", trip(), None)
                self.assertEqual(searches_left.get(), 1)  # a chosen failure still uses a request
                serp_hotel(trip(), LEAVE, BACK)
                self.assertEqual(searches_left.get(), 0)
                with self.assertRaisesRegex(ProviderError, "search limit") as caught:
                    serp_hotel(trip(), LEAVE, BACK)
                self.assertTrue(caught.exception.retryable)
                self.assertEqual(len(provider.calls), 2)
        finally:
            searches_left.reset(token)

    def test_requests_are_blocked_and_settings_restored(self):
        import providers.serp_flight as flight_module
        original = flight_module.serp_search
        with patch.dict(os.environ, {"ORS_API_KEY": "before"}):
            with data.simulated():
                self.assertEqual(os.environ["ORS_API_KEY"], "")
                with self.assertRaisesRegex(AssertionError, "network access"):
                    requests.get("https://serpapi.com/search.json")
            self.assertEqual(os.environ["ORS_API_KEY"], "before")
        self.assertIs(flight_module.serp_search, original)

    def test_ai_sdks_can_still_call_over_http(self):
        """A server on this machine stands in for the model provider."""
        from langchain_groq import ChatGroq
        from langchain_openai import ChatOpenAI

        class Model(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                body = json.dumps({"id": "1", "object": "chat.completion", "created": 0, "model": "local",
                                   "choices": [{"index": 0, "finish_reason": "stop",
                                                "message": {"role": "assistant", "content": "hello"}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}"
        try:
            with patch.dict(os.environ, {"NO_PROXY": "127.0.0.1"}), data.simulated():
                for model in (ChatOpenAI(model="local", api_key="test", base_url=url + "/v1", max_retries=0),
                              ChatGroq(model="local", api_key="test", base_url=url, max_retries=0)):
                    self.assertEqual(model.invoke("hi").content, "hello")
        finally:
            server.shutdown()
            server.server_close()


class ScriptTests(unittest.TestCase):
    def ask(self, model, payload):
        return model.bind(timeout=5).invoke([SystemMessage("rules"), HumanMessage(json.dumps(payload))]).content

    def test_answers_each_prompt(self):
        model = data.Script()
        wishes = Understanding.model_validate_json(
            self.ask(model, {"destination": "Jaipur", "interests": "old forts", "notes": None}))
        self.assertEqual([w.text for w in wishes.wishes], ["old forts"])
        picks = Suggestion.model_validate_json(self.ask(model, {
            "trip": {"visits_wanted": 2}, "outbound": ["O1 | ₹9,000", "O2 | ₹4,000"], "return": ["R1 | ₹5,000"],
            "hotels": ["H1 | ₹8,000", "H2 | ₹2,000", "H3 | ₹3,000", "H4 | ₹9,000"],
            "places": ["P1 | Fort", "P2 | Park", "P3 | Lake"]})).plans
        self.assertEqual([(p.out, p.back, p.hotel) for p in picks],
                         [("O2", "R1", "H2"), ("O2", "R1", "H3"), ("O2", "R1", "H1")])
        self.assertEqual(picks[0].places, ["P1", "P2"])
        choice = Choice.model_validate_json(self.ask(model, {
            "plans": {"A": ["..."], "B": ["..."]}, "pick_first_from": ["B"], "wishes": ["W1 | old forts"]}))
        self.assertEqual(choice.order, ["B", "A"])
        self.assertEqual([r.summary for r in choice.reviews], ["A scripted summary."] * 2)
        self.assertEqual(choice.reviews[0].wishes[0].wish, "W1")

    def test_answers_the_write_prompt(self):
        payload = {"calendar": ["1 | Sun 10 Jan", "2 | Mon 11 Jan"], "plans": {"A": ["..."], "B": ["..."]},
                   "places": ["P1 | Fort", "P2 | Park", "P3 | Lake"], "food": [{"name": "F1"}, "F2 | Cafe", "F3"]}
        drafts = DayDrafts.model_validate_json(self.ask(data.Script(), payload))
        self.assertEqual([(d.day, d.plans) for d in drafts.days], [(1, ["A", "B"]), (2, ["A", "B"])])
        self.assertEqual([[s.place for s in d.morning + d.afternoon + d.evening] for d in drafts.days],
                         [["P1", "P3"], ["P2"]])
        self.assertEqual([(d.lunch.place, d.dinner.place) for d in drafts.days], [("F1", "F2"), ("F3", "F1")])
        self.assertEqual([w.place for w in drafts.why], ["P1", "P3", "P2"])
        empty = DayDrafts.model_validate_json(self.ask(data.Script(), {
            "calendar": [{"day": 11, "date": "2027-01-20"}], "plans": [{"name": "A"}], "places": [], "food": []}))
        self.assertEqual((empty.days[0].day, empty.days[0].plans, empty.days[0].lunch), (11, ["A"], None))

    def test_prepared_answers_come_first(self):
        model = data.Script("not json", {"wishes": []}, ConnectionError("down"))
        payload = {"destination": "Goa", "interests": "beaches"}
        self.assertEqual(self.ask(model, payload), "not json")
        self.assertEqual(json.loads(self.ask(model, payload)), {"wishes": []})
        with self.assertRaises(ConnectionError):
            self.ask(model, payload)
        self.assertIn("beaches", self.ask(model, payload))
        self.assertEqual((model.bound[0], model.payloads[0]), ({"timeout": 5}, payload))


if __name__ == "__main__":
    unittest.main()
