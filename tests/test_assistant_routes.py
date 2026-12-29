from datetime import date
from unittest import TestCase
from unittest.mock import patch

from pydantic import ValidationError

from agents.routes import Drive
from assistant.contracts import Inputs
from assistant.routes import Routes, routes
from core import turn_limits
from evaluation import travel_fixtures as fixtures
from providers.provider import ProviderError
from travel import limits


TODAY = date(2026, 12, 25)
DAY = date(2027, 1, 8)
HOTEL = {"id": "hotel", "title": "Garden Hotel", "kind": "stay", "coordinates": [20, 75]}
STATION = {"id": "station", "title": "Central Station", "kind": "transport", "coordinates": [20.01, 75.02]}


class AssistantRoutes(TestCase):
    def test_hotel_to_station_uses_attached_coordinates_without_a_date(self):
        ctx = Inputs(today=TODAY, attached={"items": [HOTEL, STATION]})
        with patch("travel.places.find_places") as geocode, patch(
            "assistant.routes.find_routes"
        ) as journey, patch("travel.roads.drives", return_value=[[Drive(3.5, 13, False)]]) as road:
            for fields in (
                {"refs": ["hotel", "station"]},
                {"origin": "garden hotel", "destination": "Central Station"},
            ):
                result = routes(Routes(action="estimate", **fields), ctx)
                self.assertEqual(result.status, "ok")
                self.assertEqual(
                    result.facts["estimates"],
                    [
                        {
                            "origin": "Garden Hotel",
                            "destination": "Central Station",
                            "mode": "cab",
                            "km": 3.5,
                            "minutes": 13,
                            "basis": "estimated driving route",
                        }
                    ],
                )
        self.assertEqual(road.call_count, 2)
        geocode.assert_not_called()
        journey.assert_not_called()

    def test_walk_and_unmeasured_road_have_explicit_uncertainty(self):
        ctx = Inputs(today=TODAY, attached={"items": [HOTEL, STATION]})
        request = {"action": "estimate", "refs": ["hotel", "station"]}
        with patch("travel.roads.drives", return_value=[[None]]) as road:
            walk = routes(Routes(**request, modes=["walk"]), ctx)
            road.assert_not_called()
            unmeasured = routes(Routes(**request), ctx)
        for result in (walk, unmeasured):
            self.assertEqual(result.status, "partial")
            self.assertEqual(result.facts["estimates"][0]["basis"], "straight-line distance")
            self.assertIsNone(result.facts["estimates"][0]["minutes"])
        with patch("travel.roads.drives", side_effect=ProviderError("Geoapify", retryable=True)):
            rough = routes(Routes(**request), ctx)
        self.assertEqual(rough.status, "partial")
        self.assertIn("rough road estimate", rough.message)

    def test_missing_invalid_and_out_of_range_dates_and_party_use_no_provider(self):
        job = {"action": "journey", "origin": "Sample City", "destination": "Testpur"}
        with patch("travel.places.find_places") as geocode:
            for fields, question in (
                ({}, "What day"),
                ({"day": -1}, "future calendar date"),
                ({"day": 331}, "330 days"),
                ({"day": DAY.isoformat(), "adults": 9, "child_ages": [2]}, "9 people"),
                ({"day": 14, "adults": 1, "child_ages": [1]}, "2 through 17"),
                ({"day": 14, "adults": 1, "child_ages": [18]}, "2 through 17"),
                ({"day": 14, "adults": 1, "children": 2}, "ages of all children"),
            ):
                with self.subTest(fields=fields):
                    found = routes(Routes(**job, **fields), Inputs(today=TODAY))
                    self.assertEqual(found.status, "needs_input")
                    self.assertIn(question, found.message)
            geocode.assert_not_called()

    def test_a_region_asks_for_its_town_without_a_route_search(self):
        for name, kind in (
            ("Goa", "state"),
            ("GOA", "state"),  # also a station code, but it spells the region
            ("Kerala", "state"),
            ("Coorg", "county"),
            ("India", "country"),
            ("गोवा", "state"),
        ):
            rows = [{"country_code": "in", "result_type": kind, "lat": 15.3, "lon": 74.0, "formatted": name}]
            with self.subTest(name=name), patch("travel.places.geocode", return_value=rows) as geocode, patch(
                "assistant.routes.find_routes"
            ) as find:
                for job in (
                    Routes(action="journey", origin="Delhi", destination=name, day=14),
                    Routes(action="estimate", origin=name, destination="Delhi"),
                ):
                    found = routes(job, Inputs(today=TODAY))
                    self.assertEqual(found.status, "needs_input", found.message)
                    self.assertIn(f"Which city or town in {name}", found.message)
                find.assert_not_called()
                self.assertEqual(sum(call.args[0] == name for call in geocode.call_args_list), 2)

    def test_a_city_state_is_accepted_and_a_region_is_not_guessed_offline(self):
        state = [{"country_code": "in", "result_type": "state", "lat": 28.65, "lon": 77.23, "formatted": "Delhi"}]
        with patch("travel.places.geocode", return_value=state):
            found = routes(Routes(action="estimate", origin="Delhi", destination="Agra", modes=["walk"]),
                           Inputs(today=TODAY))
        self.assertIn(found.status, ("ok", "partial"), found.message)
        with patch("travel.places.geocode", side_effect=ProviderError("Geoapify", retryable=True)), patch(
            "assistant.routes.find_routes"
        ) as find:
            found = routes(Routes(action="journey", origin="Delhi", destination="Goa", day=14), Inputs(today=TODAY))
        self.assertEqual(found.status, "partial", found.message)
        find.assert_not_called()

    def test_modes_are_fixed_choices_the_model_can_see(self):
        for field in ("modes", "exclude_modes"):
            self.assertEqual(
                Routes.model_json_schema()["properties"][field]["items"]["enum"],
                ["cab", "train", "flight", "walk"],
            )
            with self.assertRaises(ValidationError):
                Routes(action="journey", **{field: ["taxi"]})

    def test_ambiguous_endpoint_and_meghalaya_are_not_replaced_by_a_gateway(self):
        ctx = Inputs(today=TODAY)
        state = [{"country_code": "in", "result_type": "state", "lat": 25.5, "lon": 91.3, "formatted": "Meghalaya"}]

        def geocode(typed):
            return state if typed == "Meghalaya" else fixtures.geocode(typed)

        with fixtures.simulated_travel(), patch("travel.places.geocode", geocode), patch(
            "assistant.routes.find_routes"
        ) as find:
            ambiguous = routes(
                Routes(action="journey", origin="Sample City", destination="Rampura", day=14), ctx
            )
            region = routes(
                Routes(action="journey", origin="Sample City", destination="Meghalaya", day=14), ctx
            )
        self.assertEqual(ambiguous.status, "needs_input")
        self.assertEqual(len(ambiguous.facts["place_choices"]), 3)
        self.assertEqual(region.status, "needs_input")
        self.assertIn("Which city or town in Meghalaya", region.message)
        find.assert_not_called()

    def test_train_only_does_not_look_up_flights_and_uses_attached_party(self):
        ctx = Inputs(today=TODAY, attached={"day": DAY.isoformat(), "adults": 2, "child_ages": [2, 17]})
        with fixtures.simulated_travel(), patch("travel.flights.flights") as flight:
            result = routes(
                Routes(action="journey", origin=fixtures.START, destination="Testpur", modes=["train"]), ctx
            )
        self.assertEqual(result.status, "ok", result)
        self.assertEqual(result.facts["adults"], 2)
        self.assertEqual(result.facts["child_ages"], [2, 17])
        self.assertTrue(result.routes)
        self.assertTrue(all("train" in option.kind for option in result.routes))
        self.assertTrue(any(option.start.date() != option.end.date() for option in result.routes))
        flight.assert_not_called()

    def test_last_supported_date_uses_an_attached_destination(self):
        with fixtures.simulated_travel():
            found = routes(
                Routes(action="journey", origin=fixtures.START, day=330, modes=["train"]),
                Inputs(today=TODAY, attached={"destinations": ["Testpur"]}),
            )
        self.assertEqual(found.status, "ok", found)
        self.assertEqual(found.facts["day"], "2027-11-20")

    def test_rail_disabled_preserves_flight_evidence_and_irctc_link(self):
        ctx = Inputs(today=TODAY)
        args = {"action": "journey", "origin": fixtures.START, "destination": "Testpur", "day": 14}
        with fixtures.simulated_travel(), patch("travel.limits.rail_enabled", return_value=False), patch(
            "providers.railcore.trains"
        ) as rail:
            mixed = routes(Routes(**args), ctx)
            train = routes(Routes(**args, modes=["train"]), ctx)
        for found in (mixed, train):
            self.assertEqual(found.status, "partial", found)
            self.assertIn("train", found.facts["unchecked_modes"])
            self.assertIn(limits.IRCTC, found.facts["links"].values())
        self.assertTrue(any(route.kind == "flight" for route in mixed.routes), mixed)
        self.assertEqual(train.routes, [])
        rail.assert_not_called()

    def test_explicit_access_cab_exclusion_prunes_before_live_transport_calls(self):
        with fixtures.simulated_travel(), patch("providers.railcore.trains") as rail, patch(
            "travel.flights.flights"
        ) as flight:
            found = routes(
                Routes(
                    action="journey",
                    origin=fixtures.START,
                    destination="Testpur",
                    day=14,
                    exclude_modes=["cab"],
                ),
                Inputs(today=TODAY),
            )
        self.assertEqual(found.status, "empty", found)
        rail.assert_not_called()
        flight.assert_not_called()

    def test_reuse_excludes_night_cabs_without_rechecking_providers(self):
        ctx = Inputs(today=TODAY)
        with fixtures.simulated_travel():
            initial = routes(
                Routes(action="journey", origin=fixtures.START, destination="Testpur", day=14), ctx
            )
        self.assertTrue(initial.routes)
        with patch("assistant.routes.find_routes") as find, patch("travel.places.find_places") as places:
            filtered = routes(
                Routes(action="reuse", no_night_cabs=True, exclude_modes=["flight"]),
                ctx.model_copy(update={"previous": initial}),
            )
        self.assertEqual(filtered.status, "ok", filtered)
        self.assertTrue(filtered.routes)
        self.assertTrue(
            all(
                "flight" not in option.kind and "Night cab" not in option.labels for option in filtered.routes
            )
        )
        find.assert_not_called()
        places.assert_not_called()

    def test_deadline_prevents_new_calls_but_preserves_an_estimate_with_saved_points(self):
        ctx = Inputs(today=TODAY, attached={"items": [HOTEL, STATION]})
        from time import monotonic

        token = turn_limits.current.set(turn_limits.TurnLimits(monotonic() - 65))
        try:
            with patch("travel.roads.drives") as road:
                found = routes(Routes(action="estimate", refs=["hotel", "station"]), ctx)
            self.assertEqual(found.status, "partial")
            self.assertIn("rough road estimate", found.message)
            road.assert_not_called()
        finally:
            turn_limits.current.reset(token)
