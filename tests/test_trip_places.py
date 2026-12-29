"""Place suggestions for My trips: which answers are shown, what happens when a service is down, and whose photo is used."""
import unittest
from unittest.mock import patch

from providers.provider import ProviderError
from trips import places


def item(formatted, kind="city", lat=28.6, lon=77.2, **more):
    return dict(formatted=formatted, result_type=kind, lat=lat, lon=lon, country="India") | more


def page(title, lat, lon, file="View.jpg", folder="commons"):
    return dict(title=title, coordinates=[dict(lat=lat, lon=lon)], pageimage=file, thumbnail=dict(
        source=f"https://thumb.wikimedia.org/wikipedia/{folder}/thumb/a/a1/{file}/960px-{file}?utm_source=x"))


class Suggestions(unittest.TestCase):
    def setUp(self):
        for name in ("_places", "_photos", "_sights"):
            self.enterContext(patch.object(places, name, places.Remembered()))
        self.found = self.enterContext(patch.object(places, "autocomplete", return_value=[]))
        self.wiki = self.enterContext(patch.object(places, "request_json", return_value={}))

    def names(self, typed):
        return [place["name"] for place in places.suggest(typed)]

    def test_picker_excludes_distant_results_and_keeps_credits(self):
        self.wiki.return_value = {"query": {"pages": [
            page("Jaipur", 26.9, 75.8), page("Other city", 28.6, 77.2),
            page("Market", 26.92, 75.8, folder="en"), page("Fort", 26.9, 75.8), {"title": "No map"}
        ]}}
        rows = places.sights("Jaipur, India", "")
        self.assertEqual([p["title"] for p in rows], ["Fort", "Market"])
        self.assertNotIn("photo", rows[1]["reference"])
        image = rows[0]["reference"]["photo"]
        self.assertTrue(image["credit"].endswith("File:View.jpg"))
        self.assertNotIn("utm_", image["url"])
        places.sights("JAIPUR, India", "")
        self.wiki.assert_called_once()
        places.sights("Jaipur, India", "museum")
        self.assertIn("museum", self.wiki.call_args.kwargs["params"]["gsrsearch"])

    def test_towns_and_states_but_no_streets(self):
        self.found.return_value = [
            item("Delhi, India", "state", state="Delhi"), item("Delhi, DL, India", state="Delhi"),
            item("New Delhi, DL, India", state="Delhi", city="New Delhi"), item("Delhi Road, Pune", "street"),
            item("Delhi Police Training College", "amenity"), item("Broken, India", lat=None),
            item("411 10 Gothenburg, Sweden", country="Sweden", lat=57.7, lon=12)]
        self.assertEqual(self.names("delhi"), ["Delhi, India", "New Delhi, Delhi, India", "Gothenburg, Sweden"])
        self.names("Delhi")
        self.assertEqual(self.found.call_count, 1)  # remembered

    def test_our_own_list_helps(self):
        self.assertEqual(self.names("jaipr")[0], "Jaipur, India")  # nothing found, a close spelling
        self.found.side_effect = ProviderError("Geoapify", retryable=True)
        self.assertEqual(self.names("bhopal"), ["Bhopal, India"])
        with self.assertRaises(ProviderError):
            places.suggest("jaipurr")

    def test_a_photo_only_from_the_same_point(self):
        self.found.return_value = [item("Springfield, IL, USA", state="Illinois", country="USA", lat=39.8, lon=-89.6),
                                   item("Springfield, MA, USA", state="Massachusetts", country="USA", lat=42.1, lon=-72.6),
                                   item("Mapville, USA", country="USA", lat=1, lon=1)]
        self.wiki.return_value = dict(query=dict(
            redirects=[{"from": "Springfield, Illinois", "to": "Springfield (Illinois)"}],
            pages=[page("Springfield (Illinois)", 39.8, -89.65), page("Springfield", 39.8, -89.65), page("Mapville", 1, 1, "Map.svg")]))
        first, second, third = places.photos("springf")
        self.assertEqual(first, dict(url="https://thumb.wikimedia.org/wikipedia/commons/thumb/a/a1/View.jpg/960px-View.jpg",
                                     credit="https://commons.wikimedia.org/wiki/File:View.jpg"))
        self.assertIsNone(second)
        self.assertIsNone(third)

    def test_own_photo_and_a_failure(self):
        self.found.return_value = [item("Jaipur, RJ, India", state="Rajasthan", lat=26.92, lon=75.8)]
        self.assertEqual(places.photos("jaipur")[0]["url"], "/assets/places/jaipur.webp")
        self.wiki.assert_not_called()
        self.found.return_value = [item("Pune, MH, India", state="Maharashtra", lat=18.5, lon=73.9)]
        self.wiki.side_effect = ProviderError("Wikipedia", retryable=True)
        self.assertEqual(places.photos("pune"), [])


if __name__ == "__main__":
    unittest.main()
