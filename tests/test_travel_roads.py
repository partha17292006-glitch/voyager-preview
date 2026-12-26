import os
import unittest
from unittest.mock import patch

import requests

from test_travel_places import Answer
from travel.models import Hub, Place
from travel.roads import drives

START = Place(label="Start", lat=26.123456, lon=80.987654, country="in")
HUBS = [Hub("station", "AAA", "A", 26.5, 81.0), Hub("station", "BBB", "B", 27.0, 81.0)]


def cell(meters, seconds):
    return {"distance": meters, "time": seconds}


class RoadTests(unittest.TestCase):
    def setUp(self):
        for item in (patch.dict(os.environ, {"GEOAPIFY_API_KEY": "secret-key"}), patch("time.sleep")):
            item.start()
            self.addCleanup(item.stop)
        mock = patch("requests.request")
        self.request = mock.start()
        self.addCleanup(mock.stop)

    def test_answer_and_rounded_points(self):
        self.request.return_value = Answer({"sources_to_targets": [[cell(12500, 601), cell(0, 0)]]})
        [[first, same]] = drives([START], HUBS)
        self.assertEqual((first.km, first.minutes, first.modeled), (12.5, 11, False))
        self.assertEqual((same.km, same.minutes), (0, 0))
        sent = self.request.call_args.kwargs["json"]
        self.assertEqual(sent["sources"], [{"location": [80.988, 26.123]}])
        self.assertEqual(len(sent["targets"]), 2)

    def test_no_road_is_none(self):
        self.request.return_value = Answer({"sources_to_targets": [[cell(None, 60), cell(1000, None)]]})
        self.assertEqual(drives([START], HUBS), [[None, None]])

    def around(self, blocked, near=0.004):
        """A service with no road within `near` degrees of the blocked points. A drive takes longer further east."""
        def answer(method, url, json, **_):
            def one(a, b):
                shut = any(abs(p[0] - q[0]) < near and abs(p[1] - q[1]) < near for p in (a, b) for q in blocked)
                return cell(None, None) if shut else cell(1000, 60 * round(1000 + 100 * (b[0] - 80) + 100 * (a[0] - 80)))
            places = [[p["location"] for p in json[side]] for side in ("sources", "targets")]
            return Answer({"sources_to_targets": [[one(a, b) for b in places[1]] for a in places[0]]})
        self.request.side_effect = answer

    def test_a_point_without_a_road_is_tried_from_around_it(self):
        self.around([(81.0, 26.5)])
        [[first, second]] = drives([START], HUBS)
        self.assertFalse(first.modeled)
        self.assertEqual(self.request.call_count, 2)  # half a kilometre was enough
        west = min(p["location"][0] for p in self.request.call_args.kwargs["json"]["targets"])
        self.assertLess(west, 81.0)
        self.assertEqual(second.minutes, 1000 + 100 + 99)
        self.assertLess(first.minutes, 1000 + 100 + 99)  # the quickest of the four, to the west
        self.request.reset_mock()
        self.assertFalse(drives(HUBS, [START])[0][0].modeled)
        self.assertEqual(self.request.call_count, 2)

    def test_a_start_without_a_road_is_moved_and_not_every_target(self):
        self.around([(80.988, 26.123)])
        self.assertTrue(all(drives([START], HUBS)[0]))
        self.assertEqual(len(self.request.call_args.kwargs["json"]["targets"]), 2)
        self.assertEqual(self.request.call_count, 2)

    def test_a_kilometre_is_tried_and_then_it_is_no_road(self):
        self.around([(81.0, 26.5)], near=0.007)
        self.assertTrue(drives([START], HUBS)[0][0])
        self.around([(81.0, 26.5)], near=0.05)
        self.request.reset_mock()
        self.assertIsNone(drives([START], HUBS)[0][0])
        self.assertEqual(self.request.call_count, 3)

    def test_empty_roads_are_not_assumed(self):
        self.request.return_value = Answer({"sources_to_targets": [[cell(1, 1), cell(1, 1)]]})
        drives([START], HUBS)
        self.assertEqual(self.request.call_args.kwargs["json"]["traffic"], "approximated")

    def assert_rough(self):
        [[first, second]] = drives([START], HUBS)
        self.assertTrue(first.modeled and second.modeled)
        self.assertLess(first.km, second.km)

    def test_down_or_unusable_answer_is_rough(self):
        self.request.side_effect = requests.Timeout()
        self.assert_rough()
        self.request.side_effect = None
        for answer in (Answer({}, 500), Answer({}), Answer({"sources_to_targets": [[cell(1, 1)]]}),
                       Answer({"sources_to_targets": [[cell("x", 1), cell(1, 1)]]})):
            self.request.return_value = answer
            self.assert_rough()
        with patch.dict(os.environ, {"GEOAPIFY_API_KEY": ""}):
            self.assert_rough()

    def test_limit_of_1000_cells_and_empty(self):
        self.assertEqual(drives([], HUBS), [])
        self.assertEqual(drives([START], []), [[]])
        rows = drives([START] * 7, HUBS * 72)  # 1008 cells
        self.assertTrue(rows[0][0].modeled)
        self.request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
