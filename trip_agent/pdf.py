"""The PDF of one plan card, with the same content as the page. No external content is fetched."""
import re
from html import escape
from io import BytesIO

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import CondPageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from itinerary_pdf import FONT, GREEN, frame, render_pdf

from trip_agent.build import FREE
from trip_agent.form import rupees
from trip_agent.days import DAY, show, span
from trip_agent.models import PlanCard

INK, MUTED = "#243D37", "#53635C"
PARTS = {"morning": "Morning", "lunch": "Lunch", "afternoon": "Afternoon", "evening": "Evening", "dinner": "Dinner",
         "night": "After dinner"}
FREE_MINUTES = 90  # a shorter gap is only waiting, not free time
KINDS = {"arrival": "Arrival day", "full": "Full day", "rest": "Rest day", "departure": "Departure day"}
BOXES = {"total": "Total", "flights": "Flights", "hotel": "Hotel", "itinerary": "Itinerary"}
WISHES = {"met": "Met", "not_met": "Not met"}
COSTS = {"Accommodation": "Hotel"}
LONGEST = 2000  # characters of one text, far above anything a real plan holds


def money(low, high=None):
    return rupees(low) if high is None or low == high else f"{rupees(low)} to {rupees(high)}"


def duration(minutes):
    hours, rest = divmod(minutes, 60)
    return " ".join(part for part in (f"{hours} h" if hours else "", f"{rest} min" if rest or not hours else "") if part)


def day_name(value):
    return f"{value:%a}, {value.day} {value:%b %Y}"


def stops_text(stops):
    return "Nonstop" if not stops else "1 stop" if stops == 1 else f"{stops} stops"


def ticket_text(stop, party, counted):
    """The same sentence as the page, using only the numbers the server counted."""
    listed = (stop.price or "").strip()
    if listed.casefold() in FREE:
        return "Ticket: free"
    said = f"Ticket listed as {listed}" if listed else "Ticket price not listed"
    if not counted or not stop.high_minor:
        return said
    low, high = round(stop.low_minor / party), round(stop.high_minor / party)
    if low == high and re.sub(r"[^\d.]", "", listed) == f"{high / 100:g}":
        return f"Ticket: {listed} each, as listed"
    return f"{said}, we count {money(low, high)} each"


class Page:
    def __init__(self):
        self.story, self.styles = [], {}

    def para(self, text, size=10, color=INK, keep=False, label="", gap=3, indent=0):
        """One paragraph of plain text. label is a bold lead-in; neither is read as markup."""
        key = size, color, keep, gap, indent
        if key not in self.styles:
            self.styles[key] = ParagraphStyle(f"plan{len(self.styles)}", fontName=FONT, fontSize=size,
                                              leading=size * 1.36, textColor=HexColor(color), spaceAfter=gap,
                                              leftIndent=indent, keepWithNext=keep)
        clean = re.sub(r"[\x00-\x1f\x7f\ud800-\udfff\ufffe\uffff]+", " ", str(text))[:LONGEST]
        lead = f'<font color="{GREEN}">{escape(label)}</font> ' if label else ""
        self.story.append(Paragraph(lead + escape(clean), self.styles[key]))

    def heading(self, text, size=14):
        self.story.append(CondPageBreak(70))  # never a heading alone at the foot of a page
        self.story.append(Spacer(1, 8))
        self.para(text, size, GREEN, True, gap=5)


def header(page, card):
    trip = card.trip
    page.para(f"Plan {card.label}  /  {card.title}", 20, GREEN, gap=8)
    page.para(f"{trip.party} traveler{'' if trip.party == 1 else 's'}  |  {trip.hotel.title}", 12)
    if card.summary:
        page.para(card.summary)
    unknown = any(row.kind == "unknown" for row in trip.expenses)
    page.heading("Total   /   " + money(trip.low_minor, trip.high_minor))
    page.para("Without the costs we could not estimate" if unknown else
              f"Total for {'1 person' if trip.party == 1 else f'{trip.party} people'}", color=MUTED)
    if card.extra:
        page.para(card.extra, color="#924514")
    for check in card.checks:
        used = (f"Extra used: {money(check.over_amount_minor)}" if check.over_amount_minor else "Within your amount")
        page.para(f"{money(check.cost_minor)}. Your amount {money(check.amount_minor)}. "
                  f"Never above {money(check.limit_minor)}. {used}.", label=f"Your {BOXES[check.name].lower()} budget:")
    rows = [("Expense", "Basis", "Cost")] + [
        (COSTS.get(row.name, row.name), row.basis,
         "Not estimated" if row.kind == "unknown" else money(row.low_minor, row.high_minor)) for row in trip.expenses]
    cell = ParagraphStyle("cell", fontName=FONT, fontSize=9, leading=12, textColor=HexColor(INK))
    head = ParagraphStyle("head", parent=cell, textColor=HexColor("#FFFFFF"))
    table = Table([[Paragraph(escape(str(value)[:LONGEST]), head if n == 0 else cell) for value in row]
                   for n, row in enumerate(rows)], colWidths=[105, 265, 140], repeatRows=1, splitInRow=1)
    table.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), HexColor(GREEN)),
                               ("ROWBACKGROUNDS", (0, 1), (-1, -1), [HexColor("#EAF4EF"), HexColor("#F7FAF9")]),
                               ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    page.story.extend([Spacer(1, 6), table])
    for title, lines in (("Better", card.better), ("Worse", card.worse)):
        if lines:
            page.heading(title, 12)
            for line in lines:
                page.para(line)
    if card.wishes:
        page.heading("Your wishes", 12)
        for wish in card.wishes:
            page.para(wish.text + (f'  "{wish.quote}"' if wish.quote else ""),
                      label=WISHES.get(wish.status, "Can't confirm") + ":")


def travel_and_stay(page, card):
    flight = card.trip.flight
    first = flight.stops + 1
    split = len(flight.numbers) == first + (flight.return_stops or 0) + 1
    page.heading("Flights")
    for title, airline, leaves, lands, stops, numbers, fare in (
            ("Going", card.out_airline, flight.departure, flight.arrival, flight.stops,
             flight.numbers[:first] if split else [], card.out_price),
            ("Coming back", card.back_airline, flight.return_departure, flight.return_arrival, flight.return_stops,
             flight.numbers[first:] if split else flight.numbers, card.back_price)):
        times = (f"{day_name(leaves)} {leaves:%H:%M} to {day_name(lands)} {lands:%H:%M}"
                 if leaves and lands else "Times not listed")
        page.para(f"{airline}, {money(round(fare * 100))}", 11, label=title + ":", keep=True, gap=1)
        page.para("  |  ".join(filter(None, [times, stops_text(stops), ", ".join(numbers)])), 9, MUTED, gap=5)
    for line in flight.details:
        page.para("Coming back" if line == "Return" else line, 9, MUTED, gap=1)
    stay = card.trip.hotel
    page.heading("Hotel")
    page.para(stay.title, 11, keep=True)
    page.para("  |  ".join(filter(None, [
        None if stay.rating is None else f"Rated {stay.rating:g} out of 5",
        f"{money(card.hotel_minor)} for the whole stay",
        "Taxes included" if stay.tax_inclusive else "Taxes not included, so the final bill may be higher"])), 9, MUTED)
    if stay.amenities:
        page.para(", ".join(stay.amenities), 9, MUTED)


def one_day(page, day, party):
    page.heading(f"Day {day.number}  /  {day_name(day.on_date)}  /  {KINDS[day.kind]}", 14)
    page.para(day.title, 12, keep=True)
    counted = day.low_minor is not None and day.high_minor is not None
    sums = [f"{money(day.low_minor, day.high_minor)} for your group, without flights and hotel" if counted else "",
            f"{duration(day.travel_minutes)} of travel by car" if day.travel_minutes else ""]
    if any(sums):
        page.para("  |  ".join(filter(None, sums)), 9, MUTED)
    if day.kind == "rest":
        page.para("A rest day: no sights are planned. Take it slowly.")
    elif not any(stop.kind == "visit" for stop in day.stops):
        page.para("No sights are planned on this day.")
    origin = "your hotel"
    origins = []
    for stop in day.stops:
        origins.append(origin)
        if stop.id is not None:
            origin = "the last stop"
        elif stop.travel_minutes:  # the drive back for a dinner near the hotel
            origin = "your hotel"
    part, free = "", None
    for stop, before in zip(day.stops, origins):  # in time order, as on the page
        begins, ends = span(stop) or (None, None)  # none for a time that is not real: the card comes from the browser
        if None not in (free, begins) and begins - stop.travel_minutes - free >= FREE_MINUTES:
            page.para(f"Free time, {show(free)} to {show(begins - stop.travel_minutes)}. Rest or explore nearby.", 9, MUTED)
            part = ""
        free = ends
        if stop.part != part:
            part = stop.part
            page.story.append(CondPageBreak(60))
            page.para(PARTS[part].upper(), 9, GREEN, True, gap=2)
        page.story.append(CondPageBreak(48))
        page.para(stop.name, 11, label=f"{stop.start} to {stop.end}{' (next day)' if ends and ends > DAY else ''}", keep=True, gap=1)
        meal = stop.kind == "meal"
        facts = [f"{'About ' if stop.travel_assumed else ''}{duration(stop.travel_minutes)} by car from {before}"
                 if stop.travel_minutes else "",
                 "" if stop.rating is None else f"Rated {stop.rating:g} out of 5",
                 ticket_text(stop, party, counted) if not meal else
                 f"Price as listed: {stop.price}" if stop.price else ""]
        if any(facts):
            page.para("  |  ".join(filter(None, facts)), 9, MUTED, gap=1, indent=12)
        for lead, text in (("From Google:", stop.about), ("Why for you:", stop.why),
                           ("Hours that day:", stop.hours)):
            if text:
                page.para(text, 9, label=lead, gap=1, indent=12)
        page.story.append(Spacer(1, 4))
    if day.return_minutes:
        page.para(f"{duration(day.return_minutes)} by car back to your hotel", 9, MUTED)
    for note in day.notes:
        page.para(note, 9, "#924514")


def render_card(card: PlanCard) -> bytes:
    if not card.days:  # a plan saved before full days existed
        return render_pdf(card.trip)
    page = Page()
    header(page, card)
    travel_and_stay(page, card)
    page.heading("Day by day", 17)
    coded = sum(day.made_by == "code" for day in card.days)
    if coded:
        page.para(f"Code wrote {'these days' if coded == len(card.days) else 'some of these days'}, "
                  "because the AI's version was missing or did not fit.", 9, MUTED)
    for day in card.days:
        one_day(page, day, card.trip.party)
    notes = list(card.trip.warnings)
    if card.trip.unknowns:
        notes.append("Not counted: " + ", ".join(card.trip.unknowns) + ".")
    if card.left_out:
        notes.append("Did not fit the days: " + ", ".join(card.left_out) + ".")
    page.heading("Good to know")
    for note in [*notes, "Prices can change. Check prices, times and opening hours before you book."]:
        page.para(note, 9)
    out = BytesIO()
    doc = SimpleDocTemplate(out, pagesize=A4, title="Voyager trip plan", topMargin=63,
                            bottomMargin=55, leftMargin=40, rightMargin=40)
    doc.build(page.story, onFirstPage=frame, onLaterPages=frame)
    return out.getvalue()
