import unittest
from datetime import date
from unittest.mock import patch

from agents.routes import Drive, road_matrix
from agents.schedule import best_order, build_days, day_bounds, windows
from schemas.planner import ActivityOption, FlightOption, Journey, Trip


def place(key, lat=26.91, hours="Open 24 hours"):
    return ActivityOption(id=key, title=key, source_url="", currency="INR",
                          coordinates=(lat, 75.82), operating_hours={"monday": hours})


class ScheduleTests(unittest.TestCase):
    def test_provider_time_formats(self):
        self.assertEqual(windows("9:30\u202fAM–7:30\u202fPM"), [(570, 1170)])
        self.assertEqual(windows("9 AM–12 PM, 2 PM–6 PM"), [(540, 720), (840, 1080)])
        self.assertEqual(windows("Closed"), [])
        self.assertEqual(windows("Open 24 hours"), [(0, 1440)])
        self.assertIsNone(windows("Hours may vary"))

    def test_hours_override_shorter_but_impossible_order(self):
        late, early = place("late", hours="2 PM–6 PM"), place("early", hours="9 AM–11 AM")
        matrix = {(a, b): Drive(1, 10, False) for a in ("late", "early", "base") for b in ("late", "early", "base")}
        result = best_order([late, early], (510, 1140, []), "base", matrix, date(2027, 1, 4))
        self.assertEqual([v.activity_id for v in result[2]], ["early", "late"])
        self.assertEqual(result[2][1].start, "14:00")
        self.assertIsNone(best_order([early], (510, 635, []), "base", matrix, date(2027, 1, 4)))

    def test_cluster_and_no_repeated_visits(self):
        places = [place("a"), place("b", 27.01), place("c", 26.911), place("d", 27.011)]
        with patch.dict("os.environ", {"ORS_API_KEY": ""}):
            matrix = road_matrix({"centre": (26.9, 75.82), **{p.id: p.coordinates for p in places}})
        days = build_days({"activity_start": "2027-01-04", "activity_days": 2}, Trip(), places, matrix)
        self.assertEqual(set(days[0].activity_ids), {"a", "c"})
        self.assertEqual(set(days[1].activity_ids), {"b", "d"})

    def test_flight_buffers(self):
        flight = FlightOption(id="f", title="F", source_url="", currency="INR", departure="2027-01-04T10:00",
                              arrival="2027-01-04T14:00", return_departure="2027-01-06T15:00",
                              journey=Journey(route="A to B", arrival_transfer_minutes=40, return_transfer_minutes=50))
        work = {"activity_end": "2027-01-06"}
        self.assertEqual(day_bounds(date(2027, 1, 4), work, flight, None)[0], 940)
        self.assertEqual(day_bounds(date(2027, 1, 6), work, flight, None)[1], 730)
