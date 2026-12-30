from datetime import date
import unittest
from unittest.mock import patch

from agents.routes import Drive
from assistant.contracts import Inputs, Result
from assistant.discovery import Area, nearby, resolve_area
from assistant.places import Itinerary, itinerary
from providers.provider import ProviderError, SearchesFinished
from schemas.planner import ActivityOption, SectionResult


TODAY = date(2027, 1, 1)
MONDAY = date(2027, 1, 4)


def place(key="garden", category="leisure.park", hours="09:00-18:00", point=(28.6, 77.2)):
    return ActivityOption(
        id=key,
        title=key.title(),
        coordinates=point,
        currency="INR",
        source_url="https://www.openstreetmap.org/",
        details=[category],
        operating_hours={"monday": hours} if hours else {},
    )


def context(*options, items=()):
    return Inputs(
        today=TODAY,
        attached={"day": MONDAY.isoformat(), "items": list(items)},
        previous=Result(sections=[SectionResult(section="activity", status="ok", options=list(options))]),
    )


def event(key, start=None, end=None, status="booked", coordinates=(28.61, 77.2)):
    return {
        "id": key,
        "title": key.title(),
        "status": status,
        "kind": "activity",
        "day": MONDAY.isoformat(),
        "start": start,
        "end": end,
        "coordinates": coordinates,
    }


def row(name, kind, lat, lon, country="India", **rank):
    """A Geoapify result. The kinds and scores used here were seen live on 30 December 2026."""
    return dict(
        formatted=f"{name}, {country}", result_type=kind, place_id=f"{name}-{kind}", lat=lat, lon=lon, rank=rank
    )


class PlacesTests(unittest.TestCase):
    @patch("assistant.discovery.geoapify.autocomplete")
    @patch("assistant.discovery.geoapify.search")
    def test_a_region_stays_a_region_and_a_city_stays_a_city(self, search, autocomplete):
        goa = [row("Goa", "state", 15.36, 74.0), row("Goa", "city", 13.7, 123.5, "Philippines")]
        for name, rows in (
            ("goa", goa),
            ("Goa", goa),
            ("GOA", goa),
            ("गोवा", goa),
            ("Meghalaya", [row("Meghalaya", "state", 25.54, 91.27)]),
            ("Coorg", [row("Kodagu", "county", 12.42, 75.74)]),
            ("Kerala", [row("Kerala", "state", 10.35, 76.5)]),
            ("Bali", [row("Bali", "state", -8.4, 115.2, "Indonesia")]),
            ("Singapore", [row("Singapore", "country", 1.35, 103.8, "Singapore")]),
        ):
            with self.subTest(name=name):
                search.reset_mock()
                search.return_value = rows
                area = resolve_area(name)
                self.assertTrue(area.region)
                self.assertEqual(area.place_id, rows[0]["place_id"])
                search.assert_called_once_with(name)
        for name, lat, lon in (
            ("Delhi", 28.65, 77.23),
            ("Bangalore", 12.97, 77.59),
            ("Bengaluru", 12.97, 77.59),
        ):
            with self.subTest(name=name):
                autocomplete.return_value = [row(name, "state", lat + 0.05, lon), row(name, "city", lat, lon)]
                area = resolve_area(name)
                self.assertEqual((area.region, area.place_id), (False, f"{name}-city"))
        for rows in (
            [],
            [row("Springfield", "city", 39.8, -89.6), row("Springfield", "city", 42.1, -72.6)],
            [row("Washington", "state", 47.5, -120.5), row("Washington", "county", 37.0, -90.0)],
            [row("New York", "city", 40.7, -74.0), row("New York", "state", 43.0, -75.5)],
        ):
            search.return_value = rows
            self.assertIsNone(resolve_area(rows[0]["formatted"].split(",")[0] if rows else "Springfield"))

    def test_the_geocoders_own_scores_settle_shared_names_and_weak_guesses(self):
        paris = row("Paris", "city", 48.86, 2.35, "France", importance=0.9, confidence=1)
        for name, rows, expected in (
            (
                "Bali",
                [
                    row("Bali Island", "amenity", -8.4, 115.1, "Indonesia", importance=0.61, confidence=1),
                    row("Bali", "state", -8.4, 115.2, "Indonesia", importance=0.65, confidence=1),
                    row("Bali", "county", 7.8, 10.9, "Nigeria", importance=0.27, confidence=1),
                    dict(paris, rank={"importance": 0.9, "confidence": 0}),
                ],
                "Bali, Indonesia",
            ),
            ("Paris", [paris, row("Paris", "city", 33.7, -95.6, "USA", importance=0.53, confidence=1)], "Paris, France"),
            (
                "Bandra",
                [
                    row("Bandra", "city", 26.0, 73.0, importance=0.1467, confidence=1),
                    row("Bandra", "city", 23.0, 78.0, importance=0.1467, confidence=1),
                ],
                None,
            ),
            ("uttar predesh", [row("Uttar Raypur", "city", 22.5, 88.2, confidence=0.25)], None),
            ("गोवा", [row("Goa", "state", 15.36, 74.0, importance=0.65, confidence=1)], "Goa, India"),
        ):
            with self.subTest(name=name), patch("assistant.discovery.geoapify.search", return_value=rows):
                area = resolve_area(name)
                self.assertEqual(area and area.label, expected)

    @patch("assistant.discovery.geoapify.search", side_effect=ProviderError("Geoapify", retryable=True))
    @patch("assistant.discovery.geoapify.autocomplete", side_effect=ProviderError("Geoapify", retryable=True))
    def test_without_the_geocoder_a_city_works_and_a_region_is_not_guessed(self, autocomplete, search):
        self.assertEqual(resolve_area("Delhi").coordinates, (28.65195, 77.23149))
        for name in ("Goa", "Meghalaya", "Coorg"):
            with self.assertRaises(ProviderError):
                resolve_area(name)

    @patch("assistant.places.road_matrix", return_value={})
    def test_later_closure_takes_priority_over_input_order(self, matrix):
        closes = place("temple")
        closes.operating_hours["tuesday"] = "Closed"
        value = itinerary(
            Itinerary(action="schedule", days=2, on=MONDAY.isoformat(), pace="relaxed"),
            context(place("park"), closes),
        )
        self.assertEqual([d.activity_ids for d in value.sections[0].days], [["temple"], ["park"]])

    def test_schedule_needs_choices_before_provider_calls(self):
        with patch("assistant.places.discover") as lookup:
            value = itinerary(Itinerary(action="schedule", area="Delhi", days=2), context())
            self.assertEqual(value.status, "needs_input")
            lookup.assert_not_called()

    @patch(
        "assistant.places.road_matrix",
        return_value={("garden", "near"): Drive(1, 5, False), ("garden", "far"): Drive(40, 60, False)},
    )
    def test_schedule_spreads_days_and_prefers_short_transfers(self, matrix):
        ctx = context(place("garden"), place("far"), place("near"))
        value = itinerary(Itinerary(action="schedule", days=2), ctx)
        self.assertEqual([d.activity_ids for d in value.sections[0].days], [["garden", "near"], ["far"]])
        from assistant.catalog import visible

        self.assertEqual(itinerary(Itinerary(action="schedule", days=2, replace_ref="r1.2"), ctx), value)
        value = itinerary(Itinerary(action="schedule", days=1, pace="relaxed"), ctx)
        self.assertEqual(value.facts["unscheduled"], [], "a chosen stop is dropped only for lack of time")
        self.assertEqual([v.start for v in value.sections[0].days[0].visits][0], "09:45")
        value = itinerary(Itinerary(action="schedule", days=1, end_time="11:30", pace="relaxed"), ctx)
        self.assertEqual(len(value.facts["unscheduled"]), 2)
        self.assertEqual(len(visible(value, None).sections[0].options), 3)

    @patch("assistant.places.discovery.resolve_area", return_value=Area("Delhi", (28.6, 77.2), "city"))
    @patch("assistant.places.serp_maps", side_effect=SearchesFinished())
    @patch("assistant.places.discovery.nearby", return_value=[place()])
    @patch("assistant.places.discovery.landmarks", return_value=[])
    def test_general_sights_work_without_ratings_quota(self, wiki, nearby_, maps, resolve):
        found = itinerary(Itinerary(area="Delhi"), Inputs(today=TODAY))
        self.assertEqual(found.status, "ok")
        maps.assert_not_called()
        for job in (
            Itinerary(area="Delhi", evidence="rating"),
            Itinerary(area="Delhi", require_open=True, start_time="09:00"),
        ):
            unavailable = itinerary(job, Inputs(today=TODAY))
            self.assertEqual(unavailable.status, "error")
            self.assertIn("monthly allowance", unavailable.message)
            self.assertFalse(unavailable.sections[0].options)
        previous = itinerary(Itinerary(area="Delhi", evidence="rating"), context(place()))
        self.assertEqual(previous.status, "partial")
        self.assertIn("earlier results", previous.message)
        self.assertEqual(previous.sections[0].options[0].id, "garden")
        nearby_.assert_called_once()

    @patch("assistant.discovery.geoapify.search")
    @patch("assistant.discovery.geoapify._key", return_value="test-key")
    @patch("assistant.discovery.request_json")
    def test_region_search_uses_boundary_instead_of_center(self, request, key, search):
        for area, kind in [("Odisha", "state"), ("India", "country"), ("West Sussex", "county"), ("Goa", "state")]:
            with self.subTest(area=area):
                search.return_value = [
                    dict(formatted=area, result_type=kind, place_id="boundary", lat=20.3, lon=85.8)
                ]
                request.reset_mock()
                row = dict(name="Distant sight", lat=19.89, lon=86.09, categories=["tourism.sights"])
                request.return_value = {"features": [{"properties": row}]}
                found = itinerary(Itinerary(area=area), Inputs(today=TODAY))
                self.assertEqual(found.status, "ok")
                self.assertEqual(found.sections[0].options[0].title, "Distant sight")
                self.assertFalse(found.sections[0].days)
                request.assert_called_once()
                self.assertEqual(request.call_args.args[2], "https://api.geoapify.com/v2/places")
                params = request.call_args.kwargs["params"]
                self.assertEqual(params["filter"], "place:boundary")
                self.assertNotIn("bias", params)

    @patch("assistant.places.discovery.resolve_area", return_value=Area("Region", (20.3, 85.8), None, True))
    @patch("assistant.places.discovery.nearby")
    def test_region_without_boundary_needs_locality(self, lookup, resolve):
        result = itinerary(Itinerary(area="Region"), Inputs(today=TODAY))
        self.assertEqual(result.status, "needs_input")
        lookup.assert_not_called()

    @patch("assistant.places.discovery.landmarks")
    @patch("assistant.places.discovery.nearby")
    @patch("assistant.places.discovery.resolve_area", return_value=Area("Delhi", (28.6, 77.2), "city"))
    def test_delhi_discovery_has_no_schedule_and_deduplicates(self, resolve, nearby_, landmarks):
        nearby_.return_value = [place("tomb", "heritage"), place()]
        landmarks.return_value = [place("tomb", "Wikipedia landmark article")]
        found = itinerary(Itinerary(area="Delhi"), Inputs(today=TODAY))
        self.assertEqual(found.status, "ok")
        self.assertEqual([option.id for option in found.sections[0].options], ["tomb", "garden"])
        self.assertIn("heritage", found.sections[0].options[0].details)
        self.assertEqual(found.sections[0].days, [])
        self.assertEqual(found.sections[0].road_url, "https://www.openstreetmap.org/copyright")

    @patch("assistant.places.discovery.resolve_area")
    @patch("assistant.places.serp_maps")
    def test_historic_filter_uses_previous_evidence_only(self, maps, resolve):
        found = itinerary(
            Itinerary(action="reuse", category="heritage"), context(place(), place("tomb", "heritage"))
        )
        self.assertEqual([option.id for option in found.sections[0].options], ["tomb"])
        maps.assert_not_called()
        resolve.assert_not_called()

    @patch("assistant.places.discovery.resolve_area", return_value=Area("Delhi", (28.6, 77.2)))
    @patch("assistant.places.discovery.landmarks", return_value=[place()])
    @patch("assistant.places.discovery.nearby", side_effect=ProviderError("Geoapify", retryable=True))
    def test_provider_failure_keeps_other_source(self, nearby_, landmarks, resolve):
        result = itinerary(Itinerary(area="Delhi"), Inputs(today=TODAY))
        self.assertEqual(result.status, "partial")
        self.assertEqual(result.sections[0].options[0].id, "garden")

    @patch("assistant.places.serp_maps")
    def test_open_window_excludes_unknowns_and_closed_results(self, maps):
        maps.return_value = [place(), place("unknown", hours=None), place("closed", hours="Closed")]
        ctx = context(items=[event("hotel")])
        job = Itinerary(anchor_ref="hotel", category="cafe", require_open=True, start_time="17:00")
        result = itinerary(job, ctx)
        self.assertEqual([option.id for option in result.sections[0].options], ["garden"])
        self.assertIn("weekly hours", result.message)
        maps.assert_called_once()

    @patch(
        "assistant.places.road_matrix",
        return_value={("arrival", "garden"): Drive(4, 20, False), ("garden", "lunch"): Drive(5, 25, False)},
    )
    def test_gap_subtracts_both_directed_legs_and_buffer(self, matrix):
        ctx = context(place(), items=[event("arrival", end="10:00"), event("lunch", start="12:30")])
        job = Itinerary(action="schedule", after_ref="arrival", before_ref="lunch", duration_minutes=120)
        rejected = itinerary(job, ctx)
        self.assertEqual(rejected.status, "empty")
        self.assertEqual(rejected.sections[0].days[0].visits, [])
        accepted = itinerary(job.model_copy(update={"duration_minutes": 90}), ctx)
        visit = accepted.sections[0].days[0].visits[0]
        self.assertEqual((visit.start, visit.end, visit.travel_minutes), ("10:35", "12:05", 20))
        self.assertFalse(visit.provisional)

    @patch("assistant.places.road_matrix", return_value={})
    def test_unknown_transfers_and_hours_leave_draft_provisional(self, matrix):
        ctx = context(place(hours=None), items=[event("lunch", start="12:30", coordinates=None)])
        result = itinerary(Itinerary(action="schedule", before_ref="lunch"), ctx)
        self.assertEqual(result.status, "partial")
        self.assertTrue(result.sections[0].days[0].visits[0].provisional)
        self.assertTrue(result.sections[0].days[0].incomplete_route)

    @patch("assistant.places.road_matrix", return_value={})
    def test_relative_days_do_not_inherit_selected_trip_date(self, matrix):
        ctx = context(place(), place("tomb", "heritage"))
        result = itinerary(Itinerary(action="schedule", days=2, pace="relaxed"), ctx)
        self.assertEqual([plan.on_date for plan in result.sections[0].days], [None, None])
        self.assertEqual([plan.activity_ids for plan in result.sections[0].days], [["garden"], ["tomb"]])

    @patch("assistant.places.road_matrix", return_value={})
    def test_revision_previews_movable_target_and_preserves_booked_lunch(self, matrix):
        ctx = context(
            place(),
            items=[event("museum", "10:00", "11:00", status="planned"), event("lunch", "12:00", "14:00")],
        )
        result = itinerary(
            Itinerary(action="revise", replace_ref="museum", end_time="12:00", duration_minutes=60), ctx
        )
        edits = result.facts["preview"]["changes"]
        self.assertEqual(edits[0], {"op": "move_to_ideas", "item_ref": "museum"})
        self.assertEqual(edits[1]["result_ref"], "garden")
        self.assertLessEqual(edits[1]["end"], "12:00")
        result = itinerary(Itinerary(action="revise", replace_ref="lunch"), ctx)
        self.assertEqual(result.status, "needs_input")
        self.assertNotIn("preview", result.facts)

    @patch("assistant.discovery.geoapify._key", return_value="test-key")
    @patch("assistant.discovery.request_json")
    def test_city_places_search_uses_boundary_and_rejects_category_mismatches(self, request, key):
        request.return_value = {
            "features": [
                {
                    "properties": {
                        "name": "Park",
                        "lat": 28.6,
                        "lon": 77.2,
                        "categories": ["leisure.park"],
                        "website": "javascript:alert(1)",
                    }
                },
                {"properties": {"name": "Cafe", "lat": 28.6, "lon": 77.2, "categories": ["catering.cafe"]}},
            ]
        }
        hits = nearby(Area("Delhi", (28.6, 77.2), "boundary"), ("leisure.park",))
        self.assertEqual([hit.title for hit in hits], ["Park"])
        self.assertIsNone(hits[0].media.website_url)
        self.assertEqual(request.call_args.kwargs["params"]["filter"], "place:boundary")
        self.assertNotIn("bias", request.call_args.kwargs["params"])
