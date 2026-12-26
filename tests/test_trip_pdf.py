"""The PDF of a plan card with full days, and its route. tests/plan_browser.cjs borrows sample_card."""
import base64
import os
import re
import secrets
import tempfile
import time
import unittest
import zlib
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from itinerary_pdf import FONT, render_pdf
from main import create_app
from trip_agent import api
from trip_agent.models import DayStop, PlanCard, PlanResponse, TripDay
from trip_agent.pdf import render_card

HOSTILE = '<img src=x onerror="window.hacked=1"> & <b>not bold</b>'
ABOUT = "Hilltop fort from 1592 with courtyards, a mirrored hall and long views over the old city."
PALACE = "Five-storey sandstone facade with 953 small windows above the old market street."
SIGHTS = [  # name, price, low and high for two people in paise, rating, hours
    ("Amber Fort", "₹100", 20_000, 20_000, 4.6, "8 AM–5:30 PM"),
    ("Hawa Mahal", None, 40_000, 100_000, 4.5, "9 AM–4:30 PM"),
    ("Galta Ji Temple", "Free", 0, 0, 4.4, "5 AM–9 PM"),
    ("Jantar Mantar", "₹50", 10_000, 10_000, 4.5, "9 AM–4:30 PM (Christmas might affect these hours)"),
    ("City Palace", None, 40_000, 100_000, 4.4, None),
    ("Śrī Govind Dev Jī Mandir", "Free", 0, 0, 4.8, "5 AM–9 PM"),
]


def stop(part, start, end, sight=None, **more):
    name, price, low, high, rating, hours = sight or (f"{part.title()} near your hotel, your choice",
                                                      None, 0, 0, None, None)
    return DayStop(**dict(kind="visit", part=part, start=start, end=end, name=name, price=price, low_minor=low,
                          high_minor=high, rating=rating, hours=hours,
                          id="activity-" + name if sight else None) | more)


def meal(part, start, end, name=None, price=None, **more):
    sight = name and (name, price, 0, 0, 4.3, "11 AM–11 PM")
    return stop(part, start, end, sight, kind="meal", **more)


def sample_days(first, count=5, hostile=False):
    """Hand-made days of every shape: arrival, full, rest, departure, unnamed meals and unlisted tickets."""
    why = "You asked for old forts, and this one has the longest walk along its walls."
    days = []
    for number in range(1, count + 1):
        kind = ("arrival" if number == 1 else "departure" if number == count
                else "rest" if number == 4 else "full")
        sight = SIGHTS[number % len(SIGHTS)]
        if kind == "arrival":
            title, notes = "Settle in and see the pink city", ["Ask the hotel to keep your bags until check-in at 14:00."]
            stops = [stop("morning", "08:30", "10:00", SIGHTS[1], travel_minutes=15, about=PALACE, why=why),
                     meal("lunch", "12:00", "13:00"),
                     stop("afternoon", "14:30", "16:30", SIGHTS[3], travel_minutes=12, travel_assumed=True,
                          why=HOSTILE if hostile else "A short, easy first sight close to your hotel."),
                     meal("dinner", "19:00", "20:00", "Laxmi Misthan Bhandar", "₹400–600", travel_minutes=9)]
        elif kind == "full":
            title, notes = "Forts in the morning, bazaars by evening", [f"{sight[0]}: check before you go."]
            stops = [stop("morning", "08:30", "11:30", SIGHTS[0], travel_minutes=32, about=ABOUT, why=why),
                     meal("lunch", "12:00", "13:00", "1135 AD", "₹₹", travel_minutes=4),
                     stop("afternoon", "13:30", "15:00", sight if sight != SIGHTS[2] else SIGHTS[4], travel_minutes=21),
                     stop("evening", "17:00", "18:30", SIGHTS[2], travel_minutes=35,
                          why="Quiet at sunset, which suits the calm evenings you asked for."),
                     meal("dinner", "19:30", "20:30")]
        elif kind == "rest":
            title, notes = "Free day to rest and explore on your own", [
                "No more places from the search are left for this day."]
            stops = [meal("lunch", "12:00", "13:00"), meal("dinner", "19:00", "20:00")]
        else:
            title, notes = "One last temple, then home", ["Leave for the airport by 17:20."]
            stops = [stop("morning", "09:00", "10:30", SIGHTS[5], travel_minutes=18,
                          why="On the way back and open early."),
                     meal("lunch", "12:00", "13:00", "Rawat Mishthan Bhandar", "₹200–300", travel_minutes=11)]
        back = 14 if any(s.id for s in stops) else 0
        visits = [s for s in stops if s.kind == "visit"]
        days.append(TripDay(
            number=number, on_date=first + timedelta(days=number - 1), kind=kind, title=title,
            made_by="code" if number == 3 else "ai", stops=stops, return_minutes=back,
            travel_minutes=back + sum(s.travel_minutes for s in stops),
            low_minor=100_000 + sum(s.low_minor for s in visits),
            high_minor=180_000 + sum(s.high_minor for s in visits), notes=notes))
    return days


def sample_card(card, count=5, hostile=False):
    return card.model_copy(update={"days": sample_days(card.trip.flight.arrival.date(), count, hostile)})


def saved_card():
    saved = (Path(__file__).parent / "data" / "plan_saved_v1.json").read_text(encoding="utf-8")
    return PlanResponse.model_validate_json(saved).plans[0]


def pdf_text(data):
    """The words of the body, without the page header and footer. Spaces are dropped, as lines wrap anywhere."""
    objects = dict(re.findall(rb"(\d+) 0 obj\s(.*?)endobj", data, re.S))

    def stream(number):
        head, body = objects[number].split(b"stream", 1)
        body = body.rsplit(b"endstream", 1)[0].strip(b"\r\n")
        if b"ASCII85Decode" in head:
            body = base64.a85decode(body.strip().removesuffix(b"~>"))
        return zlib.decompress(body) if b"FlateDecode" in head else body

    fonts = {}  # resource name -> {character code: text}
    for resources in objects.values():
        for name, number in re.findall(rb"/(F[\w+]+) (\d+) 0 R", resources):
            if found := re.search(rb"/ToUnicode (\d+) 0 R", objects[number]):
                cmap = stream(found[1])
                table = fonts.setdefault(name, {})
                for low, high, block in re.findall(rb"<(\w+)> <(\w+)> \[(.*?)\]", cmap, re.S):
                    for offset, code in enumerate(re.findall(rb"<(\w+)>", block)):
                        table[int(low, 16) + offset] = bytes.fromhex(code.decode()).decode("utf-16-be")
                for block in re.findall(rb"beginbfchar(.*?)endbfchar", cmap, re.S):
                    for code, value in re.findall(rb"<(\w+)> <(\w+)>", block):
                        table[int(code, 16)] = bytes.fromhex(value.decode()).decode("utf-16-be")
    escapes = {b"n": b"\n", b"r": b"\r", b"t": b"\t", b"b": b"\b", b"f": b"\f"}

    def unescape(match):
        value = match[1]
        return bytes([int(value, 8)]) if value[:1].isdigit() else escapes.get(value, value)

    words = []
    for number in re.findall(rb"/Contents (\d+) 0 R", data):
        font = None
        for name, raw in re.findall(rb"/(F[\w+]+) [\d.]+ Tf|\(((?:\\.|[^\\)])*)\)\s*Tj", stream(number), re.S):
            if name:
                font = name
            elif font in fonts:
                codes = re.sub(rb"\\([0-7]{1,3}|.)", unescape, raw, flags=re.S)
                words.append("".join(fonts[font].get(code, "�") for code in codes))
    return squeeze("".join(words))


def squeeze(text):
    return re.sub(r"\s+", "", text)


@unittest.skipIf(FONT == "Helvetica", "needs a font with the rupee sign")
class Contents(unittest.TestCase):
    def check(self, text, *parts):
        for part in parts:
            self.assertIn(squeeze(str(part)), text, part)

    def test_every_day_is_printed_in_full(self):
        card = sample_card(saved_card(), hostile=True)
        card.days[0].stops[0].name = "आमेर Fort"  # a script the font may lack must not break the PDF
        card.days[1].stops[0].name = "Kalyanjī " + "a" * 1500
        card.summary, card.extra = "Forts first, then the old city.", "Uses ₹500 of your extra."
        card.better, card.worse = ["Cheaper than plan B."], ["A longer drive than plan B."]
        text = pdf_text(render_card(card))
        self.check(text, card.title, card.summary, card.extra, card.trip.hotel.title, card.out_airline,
                   card.back_airline, *card.better, *card.worse, *card.trip.flight.numbers,
                   *card.trip.warnings, "Prices can change", "₹11,400")
        for row in card.trip.expenses:
            self.check(text, row.basis)
        for day in card.days:
            self.check(text, day.title, f"Day {day.number}", *day.notes)
            for s in day.stops:
                self.check(text, *filter(None, [s.name if "आ" not in s.name else "Fort", s.why, s.about, s.hours]),
                           f"{s.start} to {s.end}")
                if s.kind == "meal" and s.price:
                    self.check(text, "Price as listed: " + s.price)
        self.check(text, "Ticket: ₹100 each, as listed", "Ticket: free",
                   "Ticket price not listed, we count ₹200 to ₹500 each", "About 12 min by car",
                   "14 min by car back to your hotel", "without flights and hotel", "Śrī Govind Dev Jī Mandir",
                   "Code wrote some of these days", "A rest day: no sights are planned.")
        self.assertNotIn("�", text)

    def test_a_night_past_midnight_is_printed_in_order(self):
        card = sample_card(saved_card())
        card.days[1].stops = [
            stop("morning", "10:00", "11:00", SIGHTS[0]), meal("dinner", "21:00", "22:00"),
            stop("night", "22:15", "00:45", SIGHTS[2]), stop("night", "01:00", "02:00", SIGHTS[4], next_day=True)]
        text = pdf_text(render_card(card))
        self.check(text, "AFTER DINNER", "22:15 to 00:45 (next day)", "01:00 to 02:00 (next day)",
                   "Free time, 11:00 to 21:00")
        self.assertNotIn(squeeze("Free time, 22"), text)

    def test_an_older_plan_uses_the_old_pdf(self):
        card = saved_card()
        self.assertEqual(card.days, [])
        self.assertEqual(pdf_text(render_card(card)), pdf_text(render_pdf(card.trip)))
        self.check(pdf_text(render_card(card)), card.trip.hotel.title, "Day 1")

    def test_thirty_days_render_quickly(self):
        started = time.perf_counter()
        text = pdf_text(render_card(sample_card(saved_card(), 30)))
        self.assertLess(time.perf_counter() - started, 8)
        self.check(text, "Day 1", "Day 30", "One last temple, then home")


class Route(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "PYTHON_DOTENV_DISABLED": "1", "RENDER": "", "RENDER_EXTERNAL_URL": "", "VOYAGER_PROVIDER": "openai",
            "OPENAI_BASE_URL": "", "VOYAGER_ENGINE": "legacy", "OPENAI_API_KEY": ""}))
        folder = self.enterContext(tempfile.TemporaryDirectory())
        app = create_app(database=str(Path(folder) / "pdf.db"), accounts=False)
        self.client = self.enterContext(TestClient(app, base_url="https://testserver"))
        self.who = {"Authorization": "Bearer " + secrets.token_urlsafe(32)}

    def send(self, card, headers=None):
        return self.client.post("/plan/pdf", json=card.model_dump(mode="json"),
                                headers=self.who if headers is None else headers)

    def test_a_signed_in_traveler_gets_a_pdf(self):
        for card in (saved_card(), sample_card(saved_card(), 30, hostile=True)):
            response = self.send(card)
            self.assertEqual(response.status_code, 200, response.text[:200])
            self.assertEqual(response.headers["content-type"], "application/pdf")
            self.assertEqual(response.headers["content-disposition"], 'attachment; filename="Voyager-plan.pdf"')
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertTrue(response.content.startswith(b"%PDF-"))

    def test_no_sign_in_is_refused(self):
        self.assertEqual(self.send(saved_card(), {}).status_code, 401)
        self.assertEqual(self.send(saved_card(), {"Authorization": "Bearer short"}).status_code, 401)

    def test_oversized_cards_are_refused(self):
        card = sample_card(saved_card(), 30)
        self.assertEqual(self.send(sample_card(saved_card(), 31)).status_code, 422)
        crowded = card.model_copy(deep=True)
        crowded.days[0].stops = crowded.days[0].stops[:1] * (api.STOPS + 1)
        self.assertEqual(self.send(crowded).status_code, 422)
        long = card.model_copy(deep=True)
        long.summary = "a" * api.PDF_CHARS
        self.assertEqual(self.send(long).status_code, 422)

    def test_the_limit_holds_thirty_crowded_days(self):
        card = sample_card(saved_card(), 30)
        for day in card.days:  # ten stops a day, each with the longest reason and a long description
            day.stops = [day.stops[0].model_copy(update={"why": "w" * 160, "about": "a" * 400})] * 10
        self.assertLess(len(card.model_dump_json()), api.PDF_CHARS)
        self.assertEqual(self.send(card).status_code, 200)


if __name__ == "__main__":
    unittest.main()
