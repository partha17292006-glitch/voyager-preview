"""Signed form handoffs use minimized results and never need another search."""

from datetime import date
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException

from assistant import handoff
from finders.hotels import HotelForm, HotelResponse
from finders.itinerary import ItineraryResponse
from schemas.planner import HotelOption
from travel.models import TravelForm, TravelResponse
from trip_agent.models import PlanResponse, Results

LOCATION = dict(label="Private address", lat=28.6, lon=77.2, country="in")
DAY = date(2027, 2, 1)
HOTEL = HotelOption(
    id="h",
    title="Garden Hotel",
    source_url="https://example.org/private",
    price=1200,
    currency="INR",
    details=["Private description"],
)


class Share(unittest.TestCase):
    def test_hotels_and_expiry(self):
        form = HotelForm(place=LOCATION, check_in=DAY, check_out=date(2027, 2, 3))
        response = HotelResponse(status="options", options=[HOTEL], unpriced=[], notes=[], requests=1)
        token = handoff.hotels("a", form, response)
        tool, result = handoff.unpack("a", token)[0]
        self.assertEqual(tool, "stays")
        self.assertEqual(result.sections[0].options[0].price, 1200)
        self.assertNotIn("private", str(result).lower())
        self.assertEqual(result.facts["basis"]["nights"], 2)
        for user, value in (("b", token), ("a", token + "!"), ("a", "bad"), ("a", "धन्यवाद")):
            with self.assertRaises(HTTPException):
                handoff.unpack(user, value)
        with patch("assistant.handoff.time", return_value=10**10), self.assertRaises(HTTPException):
            handoff.unpack("a", token)

    def test_plan_and_itinerary(self):
        response = PlanResponse(run_id=str(uuid4()), status="ai_failed", results=Results(hotels=[HOTEL]))
        token = handoff.plan("alice", response)
        self.assertEqual(handoff.unpack("alice", token)[0][0], "stays")
        stop = dict(
            title="Garden",
            start="10:00",
            end="11:00",
            hours=None,
            hours_unknown=True,
            travel_minutes=15,
            estimated=True,
            rating=None,
            url=None,
        )
        answer = ItineraryResponse(
            status="plan",
            days=[dict(day=1, on_date=DAY, visits=[stop])],
            left_out=[],
            no_location=[],
            notes=[],
            requests=1,
        )
        tool, places = handoff.unpack("a", handoff.itinerary("a", answer))[0]
        self.assertEqual(tool, "places")
        self.assertEqual(places.sections[0].days[0].activity_ids, [places.sections[0].options[0].id])

    def test_route_with_unknown_prices_and_redacted_endpoints(self):
        form = TravelForm(start=LOCATION, end={**LOCATION, "label": "Private destination"}, date=DAY)
        base = dict(start="2027-02-01T10:00", end="2027-02-01T10:30", minutes=30, low=None, high=None)
        leg = dict(
            **base,
            mode="cab",
            km=None,
            estimated=True,
            start_name="Private",
            end_name="Private",
            link="private"
        )
        response = TravelResponse(
            status="options", unpriced=[dict(**base, kind="cab", legs=[leg], sure=False)]
        )
        tool, result = handoff.unpack("a", handoff.travel("a", form, response))[0]
        self.assertEqual(tool, "routes")
        self.assertNotIn("private", str(result).lower())
        self.assertIsNone(result.routes[0].low)
