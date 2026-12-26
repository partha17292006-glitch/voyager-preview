import unittest
from unittest.mock import patch

from travel import places


def item(name, state, lat, lon):
    return {"formatted": f"{name}, {state}, India", "state": state, "country": "India", "country_code": "in",
            "lat": lat, "lon": lon}


class KnownCityTests(unittest.TestCase):
    def find(self, typed, *items):
        with patch.object(places, "geocode", return_value=list(items)):
            return [place.label for place in places.find_places(typed)]

    def test_a_college_in_the_city_does_not_hide_the_city(self):
        for typed, name, state in (("delhi", "Delhi", "Delhi"), ("Jaipur", "Jaipur", "Rajasthan")):
            lat, lon = places.CITIES[places.city_key(typed)][:2]
            labels = self.find(typed, item(f"{name} Police Training College", state, lat + .05, lon))
            self.assertEqual(labels[0], f"{name}, India")
            self.assertEqual(len(labels), 2)

    def test_the_city_is_not_listed_twice(self):
        lat, lon = places.CITIES[places.city_key("Jaipur")][:2]
        self.assertEqual(self.find("Jaipur", item("Jaipur", "Rajasthan", lat, lon)), ["Jaipur, Rajasthan"])


if __name__ == "__main__":
    unittest.main()
