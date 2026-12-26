import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

import requests

from core import tracing
from providers.provider import ProviderError
from travel.places import find_places

FIXTURE = json.loads(Path(__file__).with_name("data").joinpath("geoapify_place.json").read_text(encoding="utf-8"))
MALL = FIXTURE["body"]["results"][0]


class Answer:
    def __init__(self, payload, status=200):
        self.status_code, self.ok, self.headers, self.payload = status, status < 400, {}, payload

    def json(self):
        return self.payload


class PlaceTests(unittest.TestCase):
    def setUp(self):
        for item in (patch.dict(os.environ, {"GEOAPIFY_API_KEY": "secret-key"}), patch("time.sleep")):
            item.start()
            self.addCleanup(item.stop)
        mock = patch("requests.request", return_value=Answer(FIXTURE["body"]))
        self.request = mock.start()
        self.addCleanup(mock.stop)

    def answer(self, *results):
        self.request.return_value = Answer({"results": list(results)})

    def test_one_match(self):
        [place] = find_places("  Mall Road, Darjeeling ")
        self.assertEqual(place.label, "Mall Road, Darjeeling, West Bengal")
        self.assertEqual((place.lat, place.lon, place.country), (27.0484207, 88.2683531, "in"))
        params = self.request.call_args.kwargs["params"]
        self.assertEqual((params["text"], params["filter"], params["limit"]),
                         ("Mall Road, Darjeeling", "countrycode:in", 5))

    def test_namesakes_duplicates_abroad_and_five(self):
        def place(district, **changes):
            return {**MALL, "formatted": "Rampur, UP, India", "state": "Uttar Pradesh", "state_code": "UP",
                    "state_district": district, **changes}
        self.answer(place("Alpha"), place("Alpha"), place("Beta"), place("Gamma", country_code="np"),
                    place("Far", lat=60), *[place(f"D{i}") for i in range(6)])
        labels = [p.label for p in find_places("Rampur")]
        self.assertEqual(labels[:2], ["Rampur, Alpha, Uttar Pradesh", "Rampur, Beta, Uttar Pradesh"])
        self.assertEqual(len(labels), 5)
        self.assertNotIn("Gamma", str(labels))

    def test_length_limits(self):
        for typed in ("", " a ", "x" * 201):
            self.assertEqual(find_places(typed), [])
        self.request.assert_not_called()
        find_places("ab")
        find_places("x" * 200)
        self.assertEqual(self.request.call_count, 2)

    def test_no_match_is_empty_and_hostile_label_is_plain_text(self):
        self.answer()
        self.assertEqual(find_places("zzzz"), [])
        self.answer({**MALL, "formatted": "<img src=x onerror=alert(1)>, India"})
        self.assertTrue(find_places("img")[0].label.startswith("<img src=x onerror=alert(1)>"))

    def test_a_known_city_the_service_misses_comes_from_our_list(self):
        self.answer()
        for typed in ("Delhi", " delhi ", "Delhi, India"):
            [place] = find_places(typed)
            self.assertEqual(place.label, "Delhi, India")
            self.assertAlmostEqual(place.lat, 28.65, 1)

    def test_a_known_city_is_added_to_namesakes_elsewhere_only(self):
        far = {**MALL, "formatted": "Adur, KA, India", "state": "Karnataka", "state_code": "KA", "lat": 13.0, "lon": 77.0}
        self.answer(far)
        self.assertEqual([p.label for p in find_places("Adur")][0], "Adur, India")
        self.assertEqual(len(find_places("Adur")), 2)
        self.answer(far, {**far, "state": "Kerala", "state_code": "KL", "lat": 9.2, "lon": 76.7})
        self.assertNotIn("Adur, India", [p.label for p in find_places("Adur")])

    def test_service_down_uses_offline_cities(self):
        self.request.side_effect = requests.ConnectionError("secret-key")
        [place] = find_places("Jaipur")
        self.assertEqual(place.label, "Jaipur, India")
        with self.assertRaises(ProviderError) as caught:
            find_places("12 Nowhere Lane")
        self.assertNotIn("secret-key", str(caught.exception))
        self.assertNotIn("Nowhere", str(caught.exception))
        self.assertIsNone(caught.exception.__context__)

    def test_no_key_and_bad_status(self):
        self.request.return_value = Answer({}, 401)
        with self.assertRaises(ProviderError) as caught:
            find_places("12 Nowhere Lane")
        self.assertEqual(caught.exception.status, 401)
        self.request.reset_mock()
        with patch.dict(os.environ, {"GEOAPIFY_API_KEY": ""}):
            self.assertEqual(find_places("Jaipur")[0].label, "Jaipur, India")
        self.request.assert_not_called()

    def test_address_and_key_never_reach_the_trace(self):
        events = []
        token = tracing.enabled.set(True)
        self.addCleanup(tracing.enabled.reset, token)
        with patch("core.tracing.get_stream_writer", return_value=events.append), self.assertNoLogs(level="DEBUG"):
            find_places("221 Hidden Street")
        self.assertTrue(events)
        self.assertNotIn("Hidden", repr(events))
        self.assertNotIn("secret-key", repr(events))


if __name__ == "__main__":
    unittest.main()
