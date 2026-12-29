"""Read-only quote handlers with a fixed traveler clock and recorded provider shapes."""

import unittest
from datetime import UTC, date, datetime
from importlib import import_module
from unittest.mock import patch

from assistant.contracts import Inputs
from assistant.discovery import Area
from providers.provider import ProviderError, oldest_fare
from schemas.planner import ActivityOption, FlightOption, HotelOption, PlaceMedia, PlacePhoto

flight_tool = import_module("assistant.flights")
stay_tool = import_module("assistant.stays")


def forbidden(*args, **kwargs):
    raise AssertionError("The tool called a provider with unresolved or reusable inputs.")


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
        assert "Which town" in result.message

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
