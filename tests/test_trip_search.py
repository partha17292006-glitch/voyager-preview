import os
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from typing import get_args
from unittest.mock import patch

from core.capacity import Customer, current
from evaluation.fixtures import Provider
from memory.storage import migrate, storage, transaction
from providers import serp_activity, serp_flight, serp_hotel, serp_maps
from providers.provider import ProviderError, refresh_fares, searches_left
from schemas.planner import ActivityOption, HotelOption
from trip_agent import search
from trip_agent.form import to_trip
from trip_agent.models import Facility, PlanForm, Route

LEAVE, BACK = date(2027, 1, 10), date(2027, 1, 14)
ROUTE = Route(origin_code="DEL", destination_code="JAI", origin_name="Delhi", destination_name="Jaipur",
              abroad=False, country="India")


class Fake(Provider):
    """Count like providers.provider.request_json, which the patch replaces."""
    def __init__(self):
        super().__init__()
        self.refreshed = []

    def search(self, params):
        if searches_left.get() is not None:
            if searches_left.get() <= 0:  # as providers.provider.request_json does
                raise ProviderError("SerpApi search limit", retryable=True)
            searches_left.set(searches_left.get() - 1)
        self.refreshed.append(refresh_fares.get())
        return super().search(params)


class Base(unittest.TestCase):
    def setUp(self):
        self.fake, self.cache, self.now = Fake(), search.Cache(), 1_800_000_000
        patches = [patch.object(module, "serp_search", self.fake.search)
                   for module in (serp_flight, serp_hotel, serp_activity, serp_maps)]
        patches += [patch.dict(os.environ, {"ORS_API_KEY": ""}),
                    patch("requests.sessions.Session.request", side_effect=AssertionError("network")),
                    patch.object(search.time, "time", lambda: self.now)]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def form(self, **changes):
        return PlanForm(**{"origin": "Delhi", "destination": "Jaipur", "leave": LEAVE, "back": BACK,
                           "adults": 2, **changes})

    def run_flights(self, way=search.outbound, fresh=False, **changes):
        form = self.form(**changes)
        return way(form, ROUTE, to_trip(form, ROUTE), self.cache, fresh)

    def run_hotels(self, route=ROUTE, look_for=None, sort_by=None, used=0, **changes):
        form = self.form(**changes)
        return search.hotels(form, route, to_trip(form, route), LEAVE, BACK, self.cache,
                             look_for, sort_by, used=used)

    def run_places(self, words=None, wanted=4, used=0):
        return search.places(to_trip(self.form(), ROUTE), words, wanted, self.cache, used=used)


class SearchTests(Base):
    def test_two_one_way_searches(self):
        out, back = self.run_flights(), self.run_flights(search.returning)
        first, second = (params for _, params in self.fake.calls)
        self.assertEqual((first["departure_id"], first["arrival_id"], first["outbound_date"], first["type"]),
                         ("DEL", "JAI", "2027-01-10", 2))
        self.assertEqual((second["departure_id"], second["arrival_id"], second["outbound_date"], second["type"]),
                         ("JAI", "DEL", "2027-01-14", 2))
        for params in (first, second):
            self.assertNotIn("return_date", params)
            self.assertNotIn("max_price", params)
        self.assertEqual((len(out.options), len(back.options)), (3, 3))
        self.assertEqual({o.departure.date() for o in back.options}, {BACK})

    def test_each_window_uses_its_own_box(self):
        self.fake.fault = "late"  # outbound direct flights leave at 20:00, the connection at 06:00
        out = self.run_flights(leave_window="evening", back_window="morning")
        self.assertEqual((len(out.options), out.removed), (2, 1))
        back = self.run_flights(search.returning, leave_window="evening", back_window="morning")
        self.assertTrue(back.options)
        self.assertTrue(all(5 <= o.departure.hour < 12 for o in back.options))

    def test_window_that_removes_everything(self):
        found = self.run_flights(leave_window="night")
        self.assertEqual((found.options, found.removed, found.requests), ([], 3, 1))
        again = self.run_flights()  # the cache holds the unfiltered flights
        self.assertEqual((len(again.options), again.requests), (3, 0))

    def test_window_hours(self):
        cases = {"morning": (5, 11), "afternoon": (12, 16), "evening": (17, 20), "night": (21, 4)}
        for hour in range(24):
            matches = [w for w in cases if search.in_window(datetime(2027, 1, 10, hour), w)]
            self.assertEqual(len(matches), 1, hour)
        for window, hours in cases.items():
            self.assertTrue(all(search.in_window(datetime(2027, 1, 10, h), window) for h in hours))

    def test_nonstop(self):
        found = self.run_flights(nonstop=True)
        self.assertEqual(self.fake.calls[0][1]["stops"], 1)
        self.assertEqual([o.stops for o in found.options], [0, 0])

    def test_children(self):
        self.run_flights(child_ages=[7, 13])
        self.run_hotels(child_ages=[7, 13])
        flight, hotel = (params for _, params in self.fake.calls)
        self.assertEqual((flight["adults"], flight["children"]), (3, 1))
        self.assertEqual((hotel["adults"], hotel["children"], hotel["children_ages"]), (2, 2, "7,13"))
        self.assertEqual(self.run_flights(child_ages=[7, 9]).requests, 1)

    def test_default_hotel_request_is_unchanged(self):
        serp_hotel.serp_hotel(to_trip(self.form(), ROUTE), LEAVE, BACK)
        self.assertEqual(self.fake_params(), {
            "engine": "google_hotels", "q": "Jaipur", "check_in_date": "2027-01-10",
            "check_out_date": "2027-01-14", "adults": 2, "currency": "INR", "hl": "en"})

    def fake_params(self):
        return self.fake.calls[-1][1]

    def fake_params_after(self, **kwargs):
        self.run_hotels(**kwargs)
        return self.fake_params()

    def test_lowest_price_hotels_and_country(self):
        self.run_hotels()
        params = self.fake_params_after(sort_by=search.LOWEST_PRICE)
        self.assertEqual((params["sort_by"], params["q"], len(self.fake.calls)), (3, "Jaipur", 2))
        abroad = ROUTE.model_copy(update={"abroad": True, "country": "Nepal"})
        self.assertEqual(self.fake_params_after(route=abroad, look_for="quiet stay")["q"],
                         "quiet stay in Jaipur, Nepal")

    def test_facilities(self):
        found = self.run_hotels(facilities=["pool", "wifi"])
        self.assertEqual(([h.title for h in found.options], found.removed), (["Palace"], 1))
        self.assertEqual(len(self.run_hotels().options), 2)
        self.assertEqual(self.run_hotels(facilities=["gym"]).options, [])

    def test_facility_words(self):
        def has(amenity, name):
            hotel = HotelOption(id="h", title="H", source_url="https://x.test", currency="INR", amenities=[amenity])
            return search.has_facilities(hotel, [name])
        self.assertEqual(set(search.FACILITY_WORDS), set(get_args(Facility)))
        self.assertTrue(has("Fitness center", "gym"))
        self.assertTrue(has("Indoor pool", "pool"))
        self.assertTrue(has("Pet-friendly", "pets"))
        self.assertTrue(has("Wheelchair accessible", "accessible"))
        self.assertFalse(has("Pool table", "pool"))
        self.assertFalse(has("Coworking space", "spa"))
        self.assertFalse(has("No airport shuttle", "airport_shuttle"))
        self.assertFalse(has("Not wheelchair accessible", "accessible"))

    def test_a_wish_never_hides_the_famous_places(self):
        found = self.run_places("forts", wanted=4)
        self.assertEqual(["forts attractions in Jaipur", "tourist attractions in Jaipur"],
                         [call[1]["q"] for call in self.fake.calls])
        self.assertEqual(2, found.requests)
        self.assertEqual(len(found.options), len({o.id for o in found.options}))
        self.assertEqual(1, self.run_places("lakes", wanted=0).requests)  # the AI's own extra search

    def test_the_two_searches_are_taken_in_turn(self):
        def option(name):
            return ActivityOption(id=name, title=name, source_url="https://example.com", currency="INR")
        with patch.object(search, "serp_activity", lambda trip, focus=None: [
                option(name) for name in (["a", "b", "c"] if focus else ["x", "b", "y", "z"])]):
            self.assertEqual(["a", "x", "b", "c", "y", "z"], [o.id for o in self.run_places("own words").options])

    def test_optional_searches_stop_at_seven(self):
        found = self.run_places("forts", wanted=20, used=6)
        self.assertEqual((found.requests, found.skipped, len(found.options)), (1, True, 6))
        skipped = self.run_hotels(sort_by=3, used=7)
        self.assertEqual((skipped.options, skipped.skipped, skipped.requests), ([], True, 0))
        self.assertEqual(len(self.fake.calls), 1)
        self.run_hotels(sort_by=3, used=6)
        self.assertFalse(self.run_hotels(sort_by=3, used=7).skipped)  # cached results cost nothing

    def test_one_optional_search_never_passes_seven(self):
        # A place search that finds nothing tries a second query by itself. The eighth request must not go out.
        real = self.fake.search
        def nothing(params):
            real(params)
            return {}
        with patch("providers.serp_activity.serp_search", nothing):
            found = self.run_places("igloos", wanted=4, used=6)
        self.assertEqual((found.requests, found.skipped, found.options, len(self.fake.calls)), (1, True, [], 1))

    def test_failed_search_names_the_service_and_is_not_cached(self):
        self.fake.fault = "flight"
        for way, name in ((search.outbound, "outbound flights"), (search.returning, "return flights")):
            with self.assertRaises(ProviderError) as caught:
                self.run_flights(way)
            self.assertEqual((caught.exception.service, caught.exception.requests), (name, 1))
        self.assertEqual(self.cache.rows, {})
        self.assertIsNone(searches_left.get())

    def test_a_failed_general_search_keeps_what_the_wish_found(self):
        def general_fails(finds):
            def run(params):
                answer = self.fake.search(params)
                if params["q"].startswith("tourist"):
                    raise ProviderError("simulated", retryable=True)
                return answer if finds else {}
            return patch("providers.serp_activity.serp_search", run)
        with general_fails(finds=True):
            found = self.run_places("lakes", wanted=20)
        self.assertEqual((2, True), (found.requests, bool(found.options)))
        with general_fails(finds=False), self.assertRaises(ProviderError) as caught:
            self.run_places("igloos", wanted=20)
        self.assertEqual("places", caught.exception.service)
        self.assertEqual(len(self.fake.calls) - 2, caught.exception.requests)  # every request made is counted

    def test_empty_result_is_not_a_failure(self):
        self.fake.fault = "no-sights"
        self.assertEqual(self.run_places().options, [])

    def test_request_count_fresh_then_cached(self):
        def trip(fresh=False):
            form = self.form()
            args = (form, ROUTE, to_trip(form, ROUTE), self.cache, fresh)
            return [search.outbound(*args), search.returning(*args),
                    search.hotels(*args[:3], LEAVE, BACK, self.cache, fresh=fresh),
                    search.places(args[2], None, 4, self.cache, fresh=fresh)]
        first, second, third = trip(), trip(), trip(fresh=True)
        self.assertEqual([sum(f.requests for f in run) for run in (first, second, third)], [4, 0, 4])
        self.assertEqual(len(self.fake.calls), 8)
        self.assertEqual(self.fake.refreshed, [False] * 4 + [True] * 4)
        self.assertEqual([f.quoted_at for f in first], [f.quoted_at for f in second])
        self.assertEqual([f.options for f in first], [f.options for f in second])

    def test_cache_expires_after_sixty_minutes(self):
        self.run_flights()
        self.now += 3599
        self.assertEqual(self.run_flights().requests, 0)
        self.now += 1
        self.assertEqual(self.run_flights().requests, 1)

    def test_memory_cache_holds_200_rows_and_hashes_keys(self):
        for number in range(205):
            self.now += 1
            self.cache.put(str(number), [])
        self.assertEqual(len(self.cache.rows), 200)
        self.assertIsNone(self.cache.get("0"))
        self.assertIsNotNone(self.cache.get("204"))
        self.assertRegex(search.cache_key("places", {"words": "private note"}), "^[0-9a-f]{64}$")


class MapsTests(Base):
    ROWS = [{"title": "Hawa Mahal", "type": "Landmark", "rating": 4.5, "reviews": 10, "price": "₹200",
             "description": "Pink sandstone palace.", "address": "Badi Choupad",
             "operating_hours": {"Monday": "9 AM–5 PM"},
             "gps_coordinates": {"latitude": 26.92, "longitude": 75.82}},
            {"title": "Shut for good", "permanently_closed": True},
            {"title": "Shut for now", "temporarily_closed": True},
            {"title": ""}]

    def setUp(self):
        super().setUp()
        self.queries, self.down = [], False
        item = patch.object(serp_maps, "serp_search", self.answer)
        item.start()
        self.addCleanup(item.stop)

    def answer(self, params):
        self.fake.search({**params, "q": "Jaipur"})  # counts the request like a real one
        self.queries.append(params)
        if self.down:
            raise ProviderError("simulated", retryable=True)
        return {"local_results": self.ROWS}

    def food(self, words=None, **kwargs):
        return search.food(to_trip(self.form(), ROUTE), words, self.cache, **kwargs)

    def day_trips(self, **kwargs):
        return search.day_trips(to_trip(self.form(), ROUTE), self.cache, **kwargs)

    def test_exact_queries(self):
        self.food()
        self.food("  pure vegetarian Restaurants ")
        self.day_trips()
        self.assertEqual([p["q"] for p in self.queries],
                         ["restaurants in Jaipur", "pure vegetarian restaurants in Jaipur", "day trips from Jaipur"])
        self.assertEqual(self.queries[0], {"engine": "google_maps", "type": "search",
                                           "q": "restaurants in Jaipur", "hl": "en"})

    def test_parsed_like_places_and_closed_ones_skipped(self):
        found = self.day_trips()
        self.assertEqual([o.title for o in found.options], ["Hawa Mahal"])
        with patch.object(serp_activity, "serp_search", lambda params: {"local_results": self.ROWS}):
            place = serp_activity.serp_activity(to_trip(self.form(), ROUTE))[0]
        self.assertEqual(found.options[0], place)  # same id, currency and every other field
        restaurant = self.food().options[0]
        self.assertTrue(restaurant.id.startswith("food-"))
        self.assertEqual(restaurant.model_copy(update={"id": place.id}), place)

    def test_second_call_comes_from_the_cache(self):
        for call in (self.food, self.day_trips):
            first, again = call(), call()
            self.assertEqual((first.requests, again.requests, again.options), (1, 0, first.options))
            self.assertEqual(again.quoted_at, first.quoted_at)
            self.assertFalse(call(used=7).skipped)
            self.assertEqual(call(fresh=True).requests, 1)
        self.assertEqual(len(self.queries), 4)

    def test_skipped_at_seven_and_runs_at_six(self):
        for call in (self.food, self.day_trips):
            skipped = call(used=7)
            self.assertEqual((skipped.options, skipped.skipped, skipped.requests), ([], True, 0))
        self.assertEqual(self.queries, [])
        for call in (self.food, self.day_trips):
            found = call(used=6)
            self.assertEqual((found.requests, found.skipped, len(found.options)), (1, False, 1))

    def test_failure_is_counted_and_not_cached(self):
        self.down = True
        for call, name in ((self.food, "restaurants"), (self.day_trips, "day trips")):
            with self.assertRaises(ProviderError) as caught:
                call(used=5)
            self.assertEqual((caught.exception.service, caught.exception.requests), (name, 1))
            # On the last allowed request _search cannot tell a failure from the limit, as for every optional search.
            last = call(used=6)
            self.assertEqual((last.options, last.requests, last.skipped), ([], 1, True))
        self.assertEqual(self.cache.rows, {})
        self.assertIsNone(searches_left.get())

    def test_one_request_even_when_nothing_is_found(self):
        self.ROWS = []
        found = self.food(used=6)
        self.assertEqual((found.options, found.requests, len(self.queries)), ([], 1, 1))


class DatabaseTests(Base):
    def test_migration_twice_and_shared_cache(self):
        with tempfile.TemporaryDirectory() as folder, storage(str(Path(folder) / "plans.db")) as db:
            migrate(db)
            migrate(db)
            with transaction(db, write=False) as q:
                tables = {row[0] for row in q.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            self.assertLessEqual({"voyager_plans", "voyager_plan_cache"}, tables)
            token = current.set(Customer(db, "account-1", "session-1"))
            try:
                self.assertEqual(self.run_flights().requests, 1)
                self.cache = search.Cache()  # another worker
                self.assertEqual(self.run_flights().requests, 0)
                self.assertEqual(self.cache.rows, {})
                self.assertEqual(self.run_flights(fresh=True).requests, 1)
                self.now += 3600
                self.assertEqual(self.run_flights().requests, 1)
                for number in range(205):
                    self.now += 1
                    self.cache.put(str(number), [])
                with transaction(db, write=False) as q:
                    self.assertEqual(q.execute("SELECT COUNT(*) FROM voyager_plan_cache").fetchone()[0], 200)
            finally:
                current.reset(token)


if __name__ == "__main__":
    unittest.main()
