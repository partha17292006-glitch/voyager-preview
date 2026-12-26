"""Media must follow the exact provider row and stay out of tool previews."""
import json
import unittest
from datetime import date
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from providers.place_media import place_media
from providers.serp_activity import serp_activity
from providers.serp_hotel import serp_hotel
from providers.serp_maps import serp_maps
from schemas.planner import ActivityOption, HotelOption, Trip
from tools.results import row

THUMB = "https://lh3.googleusercontent.com/123=s280"
FULL = "https://q-xx.bstatic.com/photo.jpg"
TRIP = Trip(destination="Delhi", currency="INR")


class Photos(unittest.TestCase):
    def test_hotel_uses_only_its_serpapi_images(self):
        logo = "https://www.gstatic.com/logo.png"
        prop = {"name": "Same name", "thumbnail": logo, "image": logo}
        rows = [dict(prop, property_token="1", images=[{"image": logo}, {"original_image": FULL}]),
                dict(prop, property_token="2"), dict(prop, property_token="3", images=[])]
        with patch("providers.serp_hotel.serp_search", return_value={"properties": rows}):
            first, missing, empty = serp_hotel(TRIP, date(2027, 1, 2), date(2027, 1, 3))
        self.assertEqual([FULL], [p.thumbnail for p in first.media.photos])
        self.assertFalse(missing.media.photos)
        self.assertFalse(empty.media.photos)

    def test_hotel_photos_belong_to_one_property_and_only_ui_sees_them(self):
        data = {"properties": [
            {"name": "Lake Hotel", "property_token": "one", "link": "https://listing.example/one",
             "images": [{"thumbnail": THUMB, "original_image": FULL}, {"thumbnail": THUMB},
                        {"thumbnail": "https://bad.example/test", "original_image": "https://lh5.googleusercontent.com/b"}]},
            {"name": "Lake Hotel", "property_token": "two", "images": [None, "bad"]},
        ]}
        with patch("providers.serp_hotel.serp_search", return_value=data) as search:
            a, b = serp_hotel(TRIP, date(2027, 1, 2), date(2027, 1, 3))
        search.assert_called_once()
        self.assertNotEqual(a.id, b.id)
        self.assertEqual(2, len(a.media.photos))
        self.assertEqual((THUMB, FULL), (a.media.photos[0].thumbnail, a.media.photos[0].original))
        self.assertIsNone(a.media.website_url)
        self.assertEqual("https://listing.example/one", a.source_url)
        self.assertFalse(b.media.photos)
        self.assertEqual(b.media.maps_url, b.source_url)
        self.assertNotIn("https:", json.dumps(row(1, a)))
        self.assertEqual(a, HotelOption.model_validate_json(a.model_dump_json()))

    def test_place_website_maps_identity_and_multilingual_name(self):
        sight = {"title": "किला & Garden", "thumbnail": THUMB, "website": "https://museum.example/tickets",
                 "place_id": "ChIJ+Test", "link": "javascript:alert(1)"}
        with patch("providers.serp_activity.serp_search", return_value={"local_results": [sight]}) as search:
            option, = serp_activity(TRIP)
        search.assert_called_once()
        with patch("providers.serp_maps.serp_search", return_value={"local_results": {"places": [sight]}}):
            restaurant, = serp_maps("lunch", "Delhi", "INR", section="food")
        self.assertEqual(option.media, restaurant.media)
        self.assertEqual(THUMB, option.media.photos[0].thumbnail)
        self.assertEqual(sight["website"], option.source_url)
        self.assertEqual({"api": ["1"], "query": ["किला & Garden Delhi"], "query_place_id": ["ChIJ+Test"]},
                         parse_qs(urlsplit(option.media.maps_url).query))
        self.assertNotIn("https:", json.dumps(row(1, option)))

    def test_no_media_and_legacy_results(self):
        old = ActivityOption.model_validate(dict(id="p", title="Park", currency="INR", source_url=""))
        self.assertIsNone(old.media)
        with patch("providers.serp_activity.serp_search", return_value={"top_sights":{"sights":[{"name":"Park"}]}}):
            item, = serp_activity(TRIP)
        self.assertFalse(item.media.photos)
        self.assertIn("query=Park+Delhi", item.source_url)

    def test_limit_and_bad_urls(self):
        protocol_relative = place_media({"thumbnail":"//lh3.googleusercontent.com/123=s280"}, "x", "y")
        self.assertEqual(THUMB, protocol_relative.photos[0].thumbnail)
        bad = ["data:image/png;base64,x", "https://user@gstatic.com/a", "http://gstatic.com/",
               "https://googleusercontent.com.example/", "https://evilgstatic.com/a", "https://[",
               "https://gstatic.com:80/a", "https://gstatic.com\\@evil.example",
               "https://gstatic.com/" + "a" * 2048, 123, None]
        result = place_media({"website":"https://bad:pass@evil.test", "link":"http://museum.test",
                              "images":[{"thumbnail": value} for value in bad]}, "x", "y")
        self.assertIsNone(result.website_url)
        self.assertIsNone(result.source_url)
        self.assertFalse(result.photos)
        gallery = place_media({"images":[{"thumbnail": THUMB + str(i)} for i in range(9)]}, "x", "y")
        self.assertEqual(5, len(gallery.photos))
