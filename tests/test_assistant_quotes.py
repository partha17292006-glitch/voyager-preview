"""Read-only quote handlers with a fixed traveler clock and recorded provider shapes."""

import unittest
from datetime import UTC, date, datetime
from importlib import import_module
from unittest.mock import patch

from assistant import discovery
from assistant.contracts import Inputs
from assistant.discovery import Area
from providers.provider import ProviderError, oldest_fare
from schemas.planner import ActivityOption, FlightOption, HotelOption, PlaceMedia, PlacePhoto

flight_tool = import_module("assistant.flights")
stay_tool = import_module("assistant.stays")


def forbidden(*args, **kwargs):
    raise AssertionError("The tool called a provider with unresolved or reusable inputs.")


def row(name, kind, lat, lon, country="India"):
    """An assumed Geoapify result. The result_type values still need a live check."""
    return dict(formatted=f"{name}, {country}", result_type=kind, place_id=f"{name}-{kind}", lat=lat, lon=lon)


GOA = [row("Goa", "state", 15.36, 74.0), row("Goa", "city", 13.7, 123.5, "Philippines")]
GEOCODED = {
    "goa": GOA,
    "गोवा": GOA,
    "kerala": [row("Kerala", "state", 10.35, 76.5)],
    "meghalaya": [row("Meghalaya", "state", 25.54, 91.27)],
    "coorg": [row("Kodagu", "county", 12.42, 75.74)],
    "bali": [row("Bali", "state", -8.4, 115.2, "Indonesia")],
    "bir": [row("Bir", "city", 32.04, 76.72)],
    "goi": [row("Goiás", "state", -15.9, -49.8, "Brazil")],
}


def flight(day, *, price=4000, cabin="economy", stops=0):
    return FlightOption(
        id=str(day) + cabin + str(stops),
        title="Fixture Air",
        cabin=cabin,
        stops=stops,
        source_url="https://example.com/flight",
        currency="INR",
        price=price,
        departure=datetime.combine(day, datetime.min.time()).replace(hour=8),
        arrival=datetime.combine(day, datetime.min.time()).replace(hour=10),
    )


def hotel(title, *, price=None, inclusive=False, rating=4.3):
    return HotelOption(
        id=title,
        title=title,
        price=price,
        tax_inclusive=inclusive,
        rating=rating,
        reviews=80,
        hotel_class="5-star hotel",
        currency="INR",
        amenities=["Outdoor pool"],
        check_in_time="14:00",
        source_url="https://example.com/hotel",
    )


class QuoteTools(unittest.TestCase):
    def setUp(self):
        self.ctx = Inputs(
            today=date(2027, 2, 1),
            attached={
                "destinations": ["Delhi"],
                "start": "2027-02-07",
                "end": "2027-02-09",
            },
        )
        self.asked = []
        self.replace(discovery.geoapify, "autocomplete", self.geocode)
        self.replace(discovery.geoapify, "search", self.geocode)

    def geocode(self, name):
        self.asked.append(name)
        return GEOCODED.get(name.casefold(), [])

    def fly(self, **fields):
        return flight_tool.flights(flight_tool.Flights(outbound=[10], **fields), self.ctx)

    def searched(self):
        routes = []

        def quote(origin, destination, trip, return_on):
            routes.append((origin, destination))
            return [flight(trip.departure_date)], "", "https://example.com/flight"

        self.replace(flight_tool, "serp_flight", quote)
        return routes

    def test_a_region_asks_which_airport_without_a_fare_search(self):
        self.replace(flight_tool, "serp_flight", forbidden)
        for place, codes in (
            ("goa", {"GOI", "GOX"}),
            ("Goa", {"GOI", "GOX"}),
            ("GOA", {"GOI", "GOX"}),
            ("गोवा", {"GOI", "GOX"}),
            ("Kerala", {"COK"}),
            ("Meghalaya", {"SHL", "GAU"}),
            ("Coorg", {"CNN", "MYQ"}),
            ("Bali", {"DPS"}),
        ):
            with self.subTest(place=place):
                self.asked.clear()
                result = self.fly(origin="Delhi", destination=place)
                self.assertEqual(result.status, "needs_input", result.message)
                rows = result.facts["destination_airports"]
                self.assertLessEqual(codes, {entry["code"] for entry in rows}, rows)
                self.assertIn("Which town or airport", result.message)
                self.assertEqual(self.asked, [place])
        result = self.fly(origin="Delhi", destination="Goa")
        self.assertIn("Goa Dabolim International Airport", result.message)
        self.assertIn("approximate", result.message)
        self.assertRegex(result.message, r"GOI \([^)]*, about \d+ km\)")
        advice = flight_tool.flights(flight_tool.Flights(action="airports", destination="Goa"), self.ctx)
        self.assertEqual({r["code"] for r in advice.facts["airports"]} >= {"GOI", "GOX"}, True)
        self.assertIn("approximate", advice.message)

    def test_a_town_without_its_own_airport_offers_the_nearest(self):
        self.replace(flight_tool, "serp_flight", forbidden)
        result = self.fly(origin="Delhi", destination="Bir")
        codes = [entry["code"] for entry in result.facts["destination_airports"]]
        self.assertEqual(result.status, "needs_input")
        self.assertIn("DHM", codes)
        self.assertNotIn("BIR", codes)
        unknown = self.fly(origin="Delhi", destination="Qwertyville")
        self.assertEqual(unknown.status, "needs_input")
        self.assertEqual(unknown.facts["destination_airports"], [])
        self.assertIn("Qwertyville", unknown.message)

    def test_cities_and_written_codes_search_without_a_question(self):
        routes = self.searched()
        for origin, destination, expected, looked_up in (
            ("Delhi", "Bangalore", ("DEL", "BLR"), []),
            ("New Delhi", "Bengaluru", ("DEL", "BLR"), []),
            ("Mumbai", "Singapore", ("BOM", "SIN"), []),
            ("Delhi", "GOI", ("DEL", "GOI"), ["GOI"]),
            ("DEL", "BIR", ("DEL", "BIR"), ["DEL", "BIR"]),
        ):
            with self.subTest(destination=destination):
                self.asked.clear()
                routes.clear()
                result = self.fly(origin=origin, destination=destination)
                self.assertEqual(result.status, "ok", result.message)
                self.assertEqual(routes, [expected])
                self.assertEqual(self.asked, looked_up)
        self.replace(flight_tool, "serp_flight", forbidden)
        several = self.fly(origin="Delhi", destination="New York")
        self.assertEqual(several.status, "needs_input")
        self.assertIn("JFK", several.message)

    def test_explicit_airport_fields_need_no_lookup(self):
        routes = self.searched()
        result = self.fly(origin="Delhi", destination="Goa", origin_airport="del", destination_airport="GOX")
        self.assertEqual((result.status, routes, self.asked), ("ok", [("DEL", "GOX")], []))

    def test_geocoder_outage_keeps_cities_and_never_guesses_a_region(self):
        def down(name):
            raise ProviderError("Geoapify", retryable=True)

        self.replace(discovery.geoapify, "autocomplete", down)
        self.replace(discovery.geoapify, "search", down)
        self.replace(flight_tool, "serp_flight", forbidden)
        for place in ("Goa", "GOA", "Meghalaya"):
            result = self.fly(origin="Delhi", destination=place)
            self.assertEqual(result.status, "needs_input", result.message)
            self.assertIn(f"could not look up {place}", result.message)
        routes = self.searched()
        self.assertEqual(self.fly(origin="Delhi", destination="Mumbai").status, "ok")
        self.assertEqual(routes, [("DEL", "BOM")])

    def test_inr_is_stated_only_when_assumed(self):
        self.searched()
        self.assertEqual(self.fly(origin="Delhi", destination="Mumbai").message.count("Prices in INR"), 1)
        chosen = self.fly(origin="Delhi", destination="Mumbai", currency="INR")
        self.assertNotIn("Prices in INR", chosen.message)
        self.mock_area()
        self.replace(stay_tool, "serp_hotel", lambda *a, **k: [hotel("Priced", price=9000, inclusive=True)])
        job = dict(action="quote", area="Delhi", check_in=5, nights=2)
        self.assertEqual(stay_tool.stays(stay_tool.Stays(**job), self.ctx).message.count("Prices in INR"), 1)
        stated = stay_tool.stays(stay_tool.Stays(**job, currency="INR"), self.ctx)
        self.assertNotIn("Prices in INR", stated.message)

    def test_stays_in_a_region_without_a_boundary_ask_for_a_town(self):
        self.replace(stay_tool, "resolve_area", lambda _: Area("Goa, India", (15.36, 74.0), None, True))
        self.replace(stay_tool, "nearby", forbidden)
        result = stay_tool.stays(stay_tool.Stays(action="discover", area="Goa"), self.ctx)
        self.assertEqual(result.status, "needs_input")
        self.assertIn("Which town", result.message)

    def replace(self, module, name, implementation):
        self.enterContext(patch.object(module, name, implementation))

    def mock_area(self):
        self.replace(
            stay_tool, "resolve_area", lambda _: Area("Connaught Place, Delhi, India", (28.63, 77.22))
        )

    def test_airport_advice_and_region_ambiguity(self):
        self.replace(flight_tool, "serp_flight", forbidden)
        result = flight_tool.flights(flight_tool.Flights(action="airports", destination="Shillong"), self.ctx)
        assert result.status == "ok"
        assert {row["code"] for row in result.facts["airports"]} >= {"SHL", "GAU"}
        assert all(row["straight_line_km"] >= 0 for row in result.facts["airports"])
        result = flight_tool.flights(
            flight_tool.Flights(origin="Bhubaneswar", destination="Meghalaya", outbound=[10]), self.ctx
        )
        assert result.status == "needs_input"
        assert {row["code"] for row in result.facts["destination_airports"]} >= {"SHL", "GAU"}
        assert "Which town or airport" in result.message

    def test_flight_uses_local_offset_and_own_date(self):
        calls = []

        def quote(origin, destination, trip, return_on):
            calls.append((origin, destination, trip.departure_date, trip.adults, trip.cabin, return_on))
            return [flight(trip.departure_date)], "", "https://example.com/flight"

        self.replace(flight_tool, "serp_flight", quote)
        first = flight_tool.flights(flight_tool.Flights(origin="Bombay", destination="Delhi"), self.ctx)
        assert first.status == "needs_input" and calls == []
        result = flight_tool.flights(
            flight_tool.Flights(origin="Bombay", destination="Delhi", outbound=[10]), self.ctx
        )
        assert calls == [("BOM", "DEL", date(2027, 2, 11), 1, "economy", None)]
        assert result.facts["basis"]["price_basis"] == "party_fare"
        assert result.status == "ok" and "Assumed one adult" in result.message

    def test_flight_invalid_basis_makes_no_provider_calls(self):
        self.replace(flight_tool, "serp_flight", forbidden)
        for extra in [
            {"outbound": [-1]},
            {"outbound": [331]},
            {"outbound": ["2027-02-30"]},
            {"outbound": [10], "return_on": 9},
            {"outbound": [10], "round_trip": True},
            {"outbound": [10], "adults": 2, "child_ages": [1]},
            {"outbound": [10], "adults": 9, "child_ages": [6]},
        ]:
            with self.subTest(extra=extra):
                assert (
                    flight_tool.flights(
                        flight_tool.Flights(origin="Mumbai", destination="Delhi", **extra), self.ctx
                    ).status
                    == "needs_input"
                )

    def test_batch_keeps_successes_and_exact_date_coverage(self):
        taken = []

        def quote(origin, destination, trip, return_on):
            day = trip.departure_date
            taken.append(day)
            if day.day == 4:
                raise ProviderError("fixture", retryable=True, status=429)
            return (
                [
                    flight(day, cabin="business"),
                    flight(day, cabin="economy"),
                    flight(day, cabin="business", stops=1),
                ],
                "",
                "",
            )

        self.replace(flight_tool, "serp_flight", quote)
        job = flight_tool.Flights(
            origin="BOM",
            destination="DEL",
            outbound=["2027-03-02", "2027-03-03", "2027-03-04", "2027-03-05", "2027-03-02"],
            cabin="business",
            nonstop=True,
        )
        result = flight_tool.flights(job, self.ctx)
        assert result.status == "partial"
        assert [day.day for day in sorted(taken)] == [2, 3, 4, 5]
        assert [row["status"] for row in result.facts["coverage"]] == [
            "checked",
            "checked",
            "unavailable",
            "checked",
        ]
        assert [option.departure.day for option in result.sections[0].options] == [2, 3, 5]
        assert result.sections[0].retryable
        self.replace(flight_tool, "serp_flight", forbidden)
        reused = flight_tool.flights(
            flight_tool.Flights(action="reuse", arrive_before="09:00"),
            self.ctx.model_copy(update={"previous": result}),
        )
        assert reused.status == "empty"

    def test_undated_stays_do_not_quote_or_use_unmatched_images(self):
        self.mock_area()
        self.replace(stay_tool, "serp_hotel", forbidden)
        media = PlaceMedia(
            maps_url="https://example.com/maps",
            photos=[PlacePhoto(thumbnail="https://example.com/photo.jpg")],
        )
        item = ActivityOption(
            id="a",
            title="Fixture Stay",
            source_url="https://example.com/maps",
            currency="USD",
            media=media,
            coordinates=(28.63, 77.22),
            details=["accommodation.hotel", "Neighborhood: Connaught Place"],
        )
        self.replace(stay_tool, "nearby", lambda *_: [item])
        job = stay_tool.Stays(action="discover", hotel_type="hotel", max_price=4000)
        result = stay_tool.stays(job, self.ctx)
        assert result.status == "ok" and "budget is unverified" in result.message
        option = result.sections[0].options[0]
        assert option.price is None and option.media.photos == []
        area = stay_tool.stays(stay_tool.Stays(action="areas"), self.ctx)
        assert area.facts["neighborhoods"][0]["name"] == "Connaught Place"

    def test_rated_undated_discovery_never_assumes_unverified_amenities(self):
        self.mock_area()
        self.replace(stay_tool, "serp_hotel", forbidden)
        rated = ActivityOption(
            id="rated",
            title="Rated Stay",
            source_url="https://example.com/maps",
            currency="INR",
            details=["Hotel"],
            rating=4.7,
            reviews=80,
        )
        self.replace(stay_tool, "serp_maps", lambda *args, **kwargs: [rated])
        result = stay_tool.stays(stay_tool.Stays(action="discover", min_rating=4.5), self.ctx)
        card = result.sections[0].options[0]
        assert (card.rating, card.hotel_class, card.reviews, card.price) == (4.7, None, 80, None)
        pool = stay_tool.stays(stay_tool.Stays(action="discover", facilities=["pool"]), self.ctx)
        assert pool.status == "empty"

    def test_stay_ambiguity_and_invalid_date_do_not_call_provider(self):
        self.replace(stay_tool, "resolve_area", forbidden)
        self.replace(stay_tool, "serp_hotel", forbidden)
        for extra in [
            {"nights": 2, "check_in": None},
            {"check_in": 0},
            {"check_in": 0, "check_out": 0},
            {"check_in": 0, "check_out": 3, "nights": 2},
            {"check_in": 0, "nights": 2, "max_price": 8000},
            {"check_in": 0, "nights": 2, "rooms": 2, "adults": 4, "children": 1},
        ]:
            with self.subTest(extra=extra):
                assert (
                    stay_tool.stays(stay_tool.Stays(action="quote", **extra), self.ctx).status
                    == "needs_input"
                )

    def test_stay_compares_whole_stay_tax_inclusive_basis(self):
        self.mock_area()
        taken = []

        def quote(trip, start, end, **kwargs):
            taken.append((trip.destination, trip.adults, start, end))
            oldest_fare.set(datetime(2027, 2, 1, tzinfo=UTC))
            return [
                hotel("Fits", price=16000, inclusive=True),
                hotel("Above", price=16001, inclusive=True),
                hotel("Tax unknown", price=8000),
                hotel("Unknown"),
            ]

        self.replace(stay_tool, "serp_hotel", quote)
        job = stay_tool.Stays(
            action="quote",
            area="Connaught Place, Delhi",
            check_in=11,
            nights=2,
            adults=2,
            hotel_class=5,
            facilities=["pool"],
            max_price=8000,
            price_basis="nightly",
        )
        result = stay_tool.stays(job, self.ctx)
        assert taken == [("Connaught Place, Delhi, India", 2, date(2027, 2, 12), date(2027, 2, 14))]
        assert result.facts["basis"]["price_basis"] == "whole_stay"
        assert result.sections[0].fetched_at == datetime(2027, 2, 1, tzinfo=UTC)
        assert [item.title for item in result.sections[0].options] == ["Fits"]
        self.replace(stay_tool, "serp_hotel", forbidden)
        reused = stay_tool.stays(
            stay_tool.Stays(action="reuse", facilities=["accessible"]),
            self.ctx.model_copy(update={"previous": result}),
        )
        assert reused.status == "empty"

    def test_referenced_property_and_multiple_room_rates(self):
        self.mock_area()
        previous = stay_tool.Result(
            sections=[stay_tool.SectionResult(section="hotel", status="ok", options=[hotel("The Imperial")])]
        )
        self.replace(stay_tool, "serp_hotel", forbidden)
        selected = self.ctx.model_copy(update={"previous": previous})
        request_details = stay_tool.stays(stay_tool.Stays(action="quote"), selected)
        assert "The Imperial" in request_details.message
        two_rooms = stay_tool.stays(
            stay_tool.Stays(action="quote", rooms=2, adults=4, child_ages=[9], check_in=2, nights=3), selected
        )
        assert two_rooms.status == "partial" and not two_rooms.sections[0].options
        assert "combined price" in two_rooms.message

    def test_old_hotel_records_allow_missing_class(self):
        saved = hotel("Old option").model_dump(exclude={"hotel_class"})
        assert HotelOption.model_validate(saved).hotel_class is None

    def test_quote_failure_keeps_unpriced_suggestions(self):
        self.mock_area()

        def unavailable(*args, **kwargs):
            raise ProviderError("fixture", retryable=True, status=429)

        self.replace(stay_tool, "serp_hotel", unavailable)
        listed = ActivityOption(
            id="listed", title="Listed Stay", source_url="https://example.com/maps", currency="INR"
        )
        self.replace(stay_tool, "nearby", lambda *_: [listed])
        result = stay_tool.stays(stay_tool.Stays(action="quote", check_in=2, nights=2), self.ctx)
        assert result.status == "partial" and result.sections[0].options[0].price is None
        assert result.sections[0].retryable and result.facts["basis"]["priced"] is False
