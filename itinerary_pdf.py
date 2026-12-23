"""Render a self-contained local PDF without fetching any external content."""
from html import escape
from io import BytesIO
from pathlib import Path

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from schemas.planner import TripPlan

FONT = "Helvetica"
for path in ("C:/Windows/Fonts/segoeui.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
    if Path(path).exists():
        pdfmetrics.registerFont(TTFont("VoyagerText", path))
        FONT = "VoyagerText"
        break

GREEN = "#13483C"


def frame(canvas, doc):
    canvas.setFillColor(HexColor(GREEN))
    canvas.setFont("Helvetica-Bold", 11)
    canvas.drawString(44, 799, "VOYAGER     /     TRIP PLAN")
    canvas.setFont("Helvetica", 9)
    canvas.drawString(44, 32, "Local times  /  Estimates only  /  Verify prices and schedules before booking")
    canvas.drawRightString(550, 32, str(doc.page))


def render_pdf(plan: TripPlan) -> bytes:
    out = BytesIO()
    doc = SimpleDocTemplate(out, pagesize=A4, title="Voyager itinerary", topMargin=63,
                            bottomMargin=55, leftMargin=40, rightMargin=40)
    story = []

    def para(value, size=10, color="#243D37", keep=False):
        return Paragraph(escape(str(value)), ParagraphStyle("text", fontName=FONT, fontSize=size,
                         leading=size * 1.34, textColor=HexColor(color), spaceAfter=4, keepWithNext=keep))

    def money(value):
        return "Unknown" if value is None else f"{plan.currency} {value/100:,.2f}"

    def heading(title):
        story.extend([Spacer(1, 10), para(title, 15, GREEN, True)])

    f = plan.flight
    story.extend([para(plan.label + "  /  " + (f.journey.route if f.journey else f.title), 22, GREEN),
                  para(f"{plan.party} traveler(s)  |  {plan.hotel.title}", 12), para(plan.reason)])
    heading("Travel dates")
    story.append(para(f"{f.title}   {f.departure:%d %b %Y %H:%M} to {f.arrival:%d %b %Y %H:%M}"))
    if f.return_departure and f.return_arrival:
        story.append(para(f"Return   {f.return_departure:%d %b %Y %H:%M} to {f.return_arrival:%d %b %Y %H:%M}"))
    for line in f.details:
        if "→" in line and "·" in line:
            story.append(para(line))
    heading("Group estimate   /   " + money(plan.low_minor) + " to " + money(plan.high_minor))
    story.append(para("Quoted subtotal   " + money(plan.quoted_minor)))
    if plan.unknowns:
        story.append(para("Partial estimate. Unpriced: " + ", ".join(plan.unknowns), 11, "#924514"))
    if plan.over_target_minor:
        story.append(para("Upper estimate exceeds target by " + money(plan.over_target_minor), 11, "#924514"))
    rows = [[para(x, 9, "#FFFFFF") for x in ("Expense", "Basis", "Low", "High")]]
    for item in plan.expenses:
        rows.append([para(x, 9) for x in (item.name, item.kind + " / " + item.basis,
                                         money(item.low_minor), money(item.high_minor))])
    table = Table(rows, colWidths=[100, 190, 106, 106], repeatRows=1)
    table.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), HexColor(GREEN)),
                               ("ROWBACKGROUNDS", (0, 1), (-1, -1), [HexColor("#EAF4EF"), HexColor("#F7FAF9")]),
                               ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story.extend([table, Spacer(1, 8)])
    for warning in plan.warnings:
        story.append(para(warning, 9))
    for day in plan.days:
        start = len(story)
        heading(f"Day {day.day}" + (day.on_date.strftime("   /   %a, %d %b %Y") if day.on_date else ""))
        for note in day.notes:
            story.append(para(note))
        for visit in day.visits:
            name = plan.places.get(visit.activity_id, "Visit")
            story.append(para(f"{visit.start} - {visit.end}     {name}", 11, GREEN, True))
            story.append(para(f"{visit.travel_minutes} min transfer   /   " +
                              (visit.hours or "Check opening hours") + ("   /   Provisional" if visit.provisional else ""), 9))
        if day.visits:
            story.append(para(f"{day.return_minutes} min back to hotel   /   {day.travel_minutes} min total travel", 9))
        else:
            story.append(para("Free time"))
        story[start:] = [KeepTogether(story[start:])]
    doc.build(story, onFirstPage=frame, onLaterPages=frame)
    return out.getvalue()
