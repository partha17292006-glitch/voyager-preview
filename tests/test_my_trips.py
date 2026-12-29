"""My Trips: dates and order, saving from two places, and one account never reaching another's trip."""
import unittest
from datetime import date
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from pydantic import ValidationError

from test_accounts import Accounts, Echo
from main import create_app
from trips.models import Dates, Item, Kept, Trip
from trips.rules import arrange, new_dates, ordered, without_day


def kept(day, position=0, **more):
    return Kept(title=more.pop("title", "x"), day=day, position=position, **more)


class Rules(unittest.TestCase):
    def test_dates(self):
        Dates(start="2028-02-29", end="2028-02-29")
        Dates(start="2027-01-01", end="2027-03-31")  # 90 days
        for start, end in (("2027-01-02", "2027-01-01"), ("2027-02-29", "2027-03-01"), ("2027-01-01", "2027-04-01")):
            with self.assertRaises(ValidationError, msg=start):
                Dates(start=start, end=end)

    def test_items_make_sense(self):
        self.assertIsNone(Item(title="a", day="2027-01-01", end_day="2027-01-01").end_day)
        Item(title="night train", kind="travel", day="2027-01-01", end_day="2027-01-02", start="22:00", end="07:00")
        for bad in (dict(title=" "), dict(title="a", end_day="2027-01-02"), dict(title="a", start="25:00"),
                    dict(title="a", day="2027-01-02", end_day="2027-01-01"), dict(title="a", start="10:00", end="09:00")):
            with self.assertRaises(ValidationError, msg=bad):
                Item(**bad)

    def test_arrange(self):
        day = date(2027, 1, 1)
        items = {"a": kept(day, 0), "b": kept(day, 1), "c": kept(None, 0)}
        arrange(items, "c", day, "b")
        self.assertEqual([key for key, _ in ordered(items, day)], ["a", "c", "b"])
        arrange(items, "a", day)
        self.assertEqual([key for key, _ in ordered(items, day)], ["c", "b", "a"])

    def test_new_dates(self):
        trip = Trip(title="t", destinations=["x"], start="2027-01-30", end="2027-02-02")
        day = date(2027, 1, 30)
        items = {"flex": kept(day, title="fort"), "last": kept(date(2027, 2, 2), title="lake"), "idea": kept(None),
                 "stay": kept(day, title="inn", kind="stay", end_day=date(2027, 2, 2)),
                 "booked": kept(day, title="train", status="booked")}
        same = new_dates(trip, items, Dates(start="2027-01-30", end="2027-02-01"), False)
        self.assertEqual(same[1], dict(moved=[], to_ideas=["lake", "inn"], outside=[]))
        self.assertIsNone(same[0]["stay"].end_day)
        moved = new_dates(trip, items, Dates(start="2027-02-27", end="2027-03-02"), True)
        self.assertEqual(moved[1], dict(moved=["fort", "lake", "inn"], to_ideas=[], outside=["train"]))
        self.assertEqual(moved[0]["last"].day, date(2027, 3, 2))
        self.assertNotIn("booked", moved[0])


    def test_without_day(self):
        trip = Trip(title="t", destinations=["x"], start="2028-02-28", end="2028-03-01")
        first, leap, last = date(2028, 2, 28), date(2028, 2, 29), date(2028, 3, 1)
        items = {"a": kept(first, title="a"), "b": kept(leap, title="b"), "c": kept(last, title="c"), "i": kept(None),
                 "stay": kept(first, title="stay", kind="stay", end_day=last),
                 "train": kept(last, title="train", status="booked")}
        end, changed, said = without_day(trip, items, leap)
        self.assertEqual(end, leap)
        self.assertEqual(said, dict(to_ideas=["b"], booked=["train"]))
        self.assertEqual({key: (item.day, item.end_day) for key, item in changed.items()},
                         {"b": (None, None), "c": (leap, None), "stay": (first, leap)})
        self.assertEqual(without_day(trip, items, first)[2]["to_ideas"], ["a", "stay"])
        self.assertEqual(set(without_day(trip, items, last)[1]), {"c", "stay"})
        self.assertEqual(changed["b"].position, 1)  # after the idea that was already there


class Web(Accounts):
    # Only the setup is shared, not the tests of the accounts themselves.
    def start(self, c, name="alice", code=None):
        self.access(c, name, self.owner if code is None else code)

    def new(self, c, status=200, **more):
        trip = dict(title="Jaipur trip", destinations=["Jaipur"], start="2027-01-12", end="2027-01-16", adults=2) | more
        body = dict(id=str(uuid4()), trip=trip)
        r = c.post("/api/trips", json=body)
        self.assertEqual(r.status_code, status, r.text)
        return r.json()

    def put(self, c, state, key=None, expect=200, position=None, **item):
        item = dict(title="Fort", day="2027-01-12") | item
        r = c.put(f"/api/trips/{state['id']}/items/{key or uuid4()}",
                  json=dict(revision=state["revision"], item=item, position=position))
        self.assertEqual(r.status_code, expect, r.text)
        return r.json()

    def order(self, state, day="2027-01-12"):
        return [i["title"] for i in sorted((i for i in state["items"] if i["day"] == day), key=lambda i: i["position"])]

    def test_make_fill_reload_delete(self):
        with self.running() as c:
            self.start(c)
            self.assertEqual(c.get("/api/trips").json(), [])
            for page in ("/trips", "/trips/" + str(uuid4())):
                self.assertIn("data-account", c.get(page).text)
            s = self.new(c)
            s = self.put(c, s, title="Lunch", start="13:00")
            s = self.put(c, s, title="Fort", start="09:00")
            s = self.put(c, s, title="Walk")
            self.assertEqual(self.order(s), ["Fort", "Lunch", "Walk"])
            walk = next(i["id"] for i in s["items"] if i["title"] == "Walk")
            fort = next(i["id"] for i in s["items"] if i["title"] == "Fort")
            s = c.post(f"/api/trips/{s['id']}/items/{walk}/move",
                       json=dict(revision=s["revision"], day="2027-01-12", before=fort)).json()
            self.assertEqual(self.order(s), ["Walk", "Fort", "Lunch"])
            s = c.delete(f"/api/trips/{s['id']}/items/{fort}?revision={s['revision']}").json()
            s = self.put(c, s, fort, title="Fort", start="09:00", position=1)  # undo
            self.assertEqual(self.order(s), ["Walk", "Fort", "Lunch"])
        with self.running() as c:  # the server restarted
            c.post("/account/access/login", json={"username": "alice", "password": self.pw, "code": "", "email": ""})
            import re
            c.headers["X-Voyager-Account"] = re.search('data-account="([^"]+)"', c.get("/").text)[1]
            self.assertEqual(c.get(f"/api/trips/{s['id']}").json(), s)
            self.assertEqual(c.get("/api/trips").json()[0]["items"], 3)
            self.assertEqual(c.delete(f"/api/trips/{s['id']}").status_code, 200)
            self.assertEqual(c.get(f"/api/trips/{s['id']}").status_code, 404)

    def test_repeats_and_two_devices(self):
        with self.running() as c:
            self.start(c)
            trip = dict(id=str(uuid4()), trip=dict(title="a", destinations=["b"], start="2027-01-12", end="2027-01-12"))
            first = c.post("/api/trips", json=trip).json()
            self.assertEqual(c.post("/api/trips", json=trip).json(), first)
            key = str(uuid4())
            second = self.put(c, first, key)
            self.assertEqual(self.put(c, first, key), second)  # the same save, sent again
            self.assertIn("somewhere else", self.put(c, first, expect=409)["detail"])
            r = c.put(f"/api/trips/{first['id']}/about", json=dict(revision=first["revision"], about=dict(
                title="z", destinations=["b"])))
            self.assertEqual(r.status_code, 409)
            self.assertEqual(c.get(f"/api/trips/{first['id']}").json(), second)

    def test_booked_keeps_its_day_and_dates_preview(self):
        with self.running() as c:
            self.start(c)
            s = self.put(c, self.new(c), title="Train", status="booked")
            s = self.put(c, s, title="Fort", day="2027-01-16")
            train = next(i["id"] for i in s["items"] if i["title"] == "Train")
            self.assertEqual(c.post(f"/api/trips/{s['id']}/items/{train}/move",
                                    json=dict(revision=s["revision"], day=None)).status_code, 422)
            body = dict(revision=s["revision"], dates=dict(start="2027-01-13", end="2027-01-15"))
            shown = c.post(f"/api/trips/{s['id']}/dates", json=body).json()
            self.assertEqual(shown["summary"], dict(moved=[], to_ideas=["Fort"], outside=["Train"]))
            self.assertEqual(shown["revision"], s["revision"])  # only a preview
            done = c.post(f"/api/trips/{s['id']}/dates", json=body | dict(apply=True)).json()
            self.assertEqual({i["title"]: i["day"] for i in done["items"]}, dict(Train="2027-01-12", Fort=None))
            copied = c.post(f"/api/trips/{s['id']}/copy", json=dict(id=str(uuid4()))).json()
            self.assertEqual({i["status"] for i in copied["items"]}, {"planned"})
            self.assertEqual(copied["trip"]["title"], "Jaipur trip (copy)")

    def test_days_come_go_and_come_back(self):
        with self.running() as c:
            self.start(c)
            s = self.new(c, end="2027-01-12")
            url = f"/api/trips/{s['id']}/days"
            again = c.post(url + "/remove", json=dict(revision=1, day="2027-01-12"))
            self.assertIn("at least one day", again.json()["detail"])
            for _ in range(2):
                s = c.post(url, json=dict(revision=s["revision"])).json()
            self.assertEqual(s["trip"]["end"], "2027-01-14")
            self.assertEqual(c.post(url, json=dict(revision=1)).status_code, 409)
            s = self.put(c, s, title="Fort", day="2027-01-13")
            s = before = self.put(c, s, title="Lake", day="2027-01-14")
            s = c.post(url + "/remove", json=dict(revision=s["revision"], day="2027-01-13")).json()
            self.assertEqual({i["title"]: i["day"] for i in s["items"]}, dict(Fort=None, Lake="2027-01-13"))
            self.assertTrue(s["summary"]["applied"])
            s = c.post(url + "/put-back", json=dict(revision=s["revision"], dates=dict(start="2027-01-12", end="2027-01-14"),
                items={i["id"]: {k: i[k] for k in ("day", "end_day", "position")} for i in before["items"]})).json()
            self.assertEqual((s["trip"], sorted(s["items"], key=str)), (before["trip"], sorted(before["items"], key=str)))
            s = self.put(c, s, title="Train", day="2027-01-14", status="booked")
            asked = c.post(url + "/remove", json=dict(revision=s["revision"], day="2027-01-13")).json()
            self.assertEqual((asked["summary"]["applied"], asked["summary"]["booked"], asked["revision"]),
                             (False, ["Train"], s["revision"]))
            s = c.post(url + "/remove", json=dict(revision=s["revision"], day="2027-01-13", sure=True)).json()
            self.assertEqual(next(i["day"] for i in s["items"] if i["title"] == "Train"), "2027-01-14")

    def test_destinations_keep_only_safe_photos(self):
        good = dict(url="https://upload.wikimedia.org/wikipedia/commons/thumb/a/a1/X.jpg/960px-X.jpg",
                    credit="https://commons.wikimedia.org/wiki/File:X.jpg")
        with self.running() as c:
            self.start(c)
            s = self.new(c, destinations=[dict(name="Goa, India", lat=15.3, lon=74.1, photo=good), "My village"])
            self.assertEqual([d["name"] for d in s["trip"]["destinations"]], ["Goa, India", "My village"])
            for url in ("https://evil.test/a.jpg", "javascript:alert(1)", "/assets/places/../x.webp",
                        "https://upload.wikimedia.org.evil.test/wikipedia/commons/a.jpg"):
                self.new(c, status=422, destinations=[dict(name="x", photo=good | dict(url=url))])

    def test_chat_recommendation_is_a_snapshot(self):
        with self.running() as c:
            self.start(c)
            s = self.new(c)
            ref = dict(source="https://example.com/hotel", thumbnail="https://lh3.googleusercontent.com/room",
                       quote="INR 12500")
            for bad in (dict(source="javascript:alert(1)"), dict(thumbnail="https://googleusercontent.com.evil.test/x"),
                        dict(thumbnail="https://tracker.test/x"), dict(quote="x" * 181)):
                self.put(c, s, expect=422, reference=ref | bad)
            saved = self.put(c, s, kind="stay", reference=ref)
            item = c.get("/api/trips/" + saved["id"]).json()["items"][0]
            self.assertEqual(item["status"], "planned")
            self.assertEqual(item["reference"], ref | {"photo": None})

    def test_place_search_requires_an_account_and_handles_a_provider_failure(self):
        from providers.provider import ProviderError

        with self.running() as c, patch("trips.api.sights") as search:
            path = "/api/trips/explore"
            body = {"destination": " Jaipur ", "query": " fort "}
            self.assertIn(c.post(path, json=body).status_code, (401, 403))
            self.start(c)
            self.assertEqual(c.post(path, json=body | {"query": "x" * 101}).status_code, 422)
            search.assert_not_called()
            search.side_effect = ProviderError("Wikipedia", retryable=False)
            self.assertEqual(c.post(path, json=body).status_code, 503)
            search.assert_called_once_with("Jaipur", "fort")
            search.side_effect = None
            search.return_value = [{"title": "Amber Fort", "kind": "place"}]
            self.assertEqual(c.post(path, json=body).json(), search.return_value)

    def test_another_account_finds_nothing(self):
        with self.running() as c:
            self.start(c)
            s = self.put(c, self.new(c))
            item = s["items"][0]["id"]
            c.post("/account/logout")
            c.cookies.clear()
            c.headers.pop("X-Voyager-Account", None)
            url = f"/api/trips/{s['id']}"
            self.assertEqual(c.get(url).status_code, 401)
            self.start(c, "bob", "")
            self.assertEqual(c.get("/api/trips").json(), [])
            about = dict(revision=2, about=dict(title="z", destinations=["b"]))
            dates = dict(revision=2, dates=dict(start="2027-01-13", end="2027-01-15"))
            thing = dict(revision=2, item=dict(title="mine"))
            for method, more, body in (("GET", "", None), ("DELETE", "", None), ("PUT", "/about", about),
                                       ("POST", "/dates", dates), ("POST", "/dates", dates | dict(apply=True)),
                                       ("POST", "/days", dict(revision=2)),
                                       ("POST", "/days/remove", dict(revision=2, day="2027-01-12", sure=True)),
                                       ("POST", "/days/put-back", dates | dict(items={})),
                                       ("POST", "/copy", dict(id=str(uuid4()))), ("PUT", "/items/" + item, thing),
                                       ("PUT", "/items/" + str(uuid4()), thing),
                                       ("DELETE", f"/items/{item}?revision=2", None),
                                       ("POST", f"/items/{item}/move", dict(revision=2, day=None))):
                self.assertEqual(c.request(method, url + more, json=body).status_code, 404, method + more)
            same_id = dict(id=s["id"], trip=dict(title="a", destinations=["b"], start="2027-01-12", end="2027-01-12"))
            self.assertEqual(c.post("/api/trips", json=same_id).status_code, 409)

    def test_limits(self):
        with self.running() as c, patch("trips.store.TRIPS", 1), patch("trips.store.ITEMS", 1):
            self.start(c)
            s = self.new(c)
            self.assertIn("up to 1 trips", self.new(c, status=422)["detail"])
            s = self.put(c, s)
            self.assertIn("up to 1 things", self.put(c, s, expect=422)["detail"])
            self.new(c, status=422, start="2027-01-12", end="2027-01-11")
            self.new(c, status=422, destinations=[])
            self.assertEqual(c.get("/api/trips", headers={"X-Voyager-Account": "x"}).status_code, 403)
            self.assertEqual(c.post("/api/trips", json={}, headers={"X-Voyager": ""}).status_code, 403)

    def test_without_accounts(self):
        with TestClient(create_app(model=Echo(), database=":memory:", accounts=False)) as c:
            self.assertEqual(c.get("/trips").status_code, 200)
            self.assertEqual(c.get("/api/trips").status_code, 404)


for name in [name for name in dir(Accounts) if name.startswith("test_") and name not in vars(Web)]:
    setattr(Web, name, None)
del Accounts  # or its own tests would run again here

if __name__ == "__main__":
    unittest.main()
