"""Days of visits for one place: real places from search, then our own timetable."""
from datetime import date, timedelta
from itertools import zip_longest
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from agents.routes import road_matrix
from agents.schedule import WEEK, build_days, clock
from finders.common import day_error, search_name, step
from providers.provider import ProviderError
from schemas.planner import PlaceMedia, Trip
from travel.models import Place
from trip_agent import search
from trip_agent.days import openings

MAX_DAYS = 10
MAX_PLACES = 58  # with the centre, the largest road table the route service takes
DAY = 24 * 60

Interest = Annotated[str, StringConstraints(strip_whitespace=True, max_length=60)]


class ItineraryForm(BaseModel):
    model_config = ConfigDict(extra="forbid")
    place: Place
    first_day: date
    last_day: date
    pace: Literal["relaxed", "balanced", "packed"] = "balanced"
    interests: list[Interest] = Field(default_factory=list, max_length=2)


class Stop(BaseModel):
    media: PlaceMedia | None = None
    title: str
    start: str
    end: str
    hours: str | None  # the provider's own words for that weekday
    hours_unknown: bool
    travel_minutes: int
    estimated: bool
    rating: float | None
    url: str | None


class Day(BaseModel):
    day: int
    on_date: date
    visits: list[Stop]
    return_minutes: int = 0
    return_estimated: bool = False
    notes: list[str] = Field(default_factory=list)


class ItineraryResponse(BaseModel):
    status: Literal["plan", "nothing"]
    days: list[Day]
    left_out: list[str]
    no_location: list[str]
    notes: list[str]
    requests: int
    discussion: str | None = Field(None, exclude_if=lambda value: value is None)


def itinerary_errors(form, today) -> dict[str, str]:
    errors = {}
    if message := day_error(form.first_day, today):
        errors["first_day"] = message
    days = (form.last_day - form.first_day).days + 1
    if days < 1:
        errors["last_day"] = "The last day cannot be before the first day."
    elif days > MAX_DAYS:
        errors["last_day"] = f"We can plan at most {MAX_DAYS} days. Choose an earlier last day."
    return errors


def day_hours(raw):
    """The provider's hours for one weekday, rewritten for the timetable. None when we cannot read them."""
    slots = openings(raw)[0]
    if slots is None:
        return None
    parts = []
    for opens, closes in slots:
        if opens >= DAY:
            continue
        if opens == 0 and closes >= DAY:
            return "Open 24 hours"
        parts.append(f"{clock(opens)}–{clock(closes if closes < DAY else 0)}")
    return ", ".join(parts) or "Closed"


def readable(place):
    """A copy whose hours the timetable understands. The original keeps the provider's words."""
    hours = {day: found for day in WEEK if (found := day_hours(place.operating_hours.get(day))) is not None}
    return place.model_copy(update={"operating_hours": hours})


def merge(groups):
    """Take one from each search in turn, without repeats."""
    found = {}
    for row in zip_longest(*groups):
        for place in row:
            if place:
                found.setdefault(place.id, place)
    return list(found.values())


def gather(form, trip, cache):
    """The general search and one for each interest. A failed interest search does not lose the rest."""
    general = search.places(trip, None, 0, cache)
    used, groups, notes = general.requests, [], []
    for words in dict.fromkeys(word for word in form.interests if word):
        try:
            found = search.interest(trip, words, cache, used)
        except ProviderError as exc:
            used += exc.requests
            notes.append(f"We could not search for “{words}” just now. The other places are still here.")
            continue
        used += found.requests
        if found.skipped:
            notes.append(f"We did not search for “{words}”: this run reached its search limit.")
        elif not found.options:
            notes.append(f"Nothing was found for “{words}”.")
        groups.append(found.options)
    return merge([*groups, general.options]), notes, used


def plan_days(form, places):
    """(days, names of places left out, names of places without a location)."""
    located = [place for place in places if place.coordinates][:MAX_PLACES]
    unlocated = [place.title for place in places if not place.coordinates]
    points = {"centre": (form.place.lat, form.place.lon), **{place.id: place.coordinates for place in located}}
    matrix = road_matrix(points) if located else {}
    count = (form.last_day - form.first_day).days + 1
    work = {"activity_days": count, "activity_start": form.first_day.isoformat()}
    trip = Trip(destination=form.place.label, currency="INR", pace=form.pace)
    plans = build_days(work, trip, [readable(place) for place in located], matrix) if located else []
    originals = {place.id: place for place in located}
    days = []
    for i in range(count):
        on_date = form.first_day + timedelta(days=i)
        plan = plans[i] if plans else None
        stops, previous = [], "centre"
        for visit in plan.visits if plan else []:
            place = originals[visit.activity_id]
            stops.append(Stop(
                title=place.title, start=visit.start, end=visit.end,
                hours=place.operating_hours.get(WEEK[on_date.weekday()]), hours_unknown=visit.hours is None,
                travel_minutes=visit.travel_minutes, estimated=matrix[previous, place.id].modeled,
                rating=place.rating, url=place.source_url, media=place.media))
            previous = place.id
        days.append(Day(day=i + 1, on_date=on_date, visits=stops,
                        return_minutes=plan.return_minutes if stops else 0,
                        return_estimated=bool(stops) and matrix[previous, "centre"].modeled,
                        notes=plan.notes if plan else []))
    visited = {key for plan in plans for key in plan.activity_ids}
    return days, [place.title for place in places if place.coordinates and place.id not in visited], unlocated


def find_itinerary(form, cache, emit) -> ItineraryResponse:
    trip = Trip(destination=search_name(form.place), currency="INR")
    step(emit, "activity", "Searching places", "running")
    places, notes, requests = gather(form, trip, cache)
    step(emit, "activity", "Searching places", "done", found=len(places))
    step(emit, "schedule", "Planning your days", "running")
    days, left_out, no_location = plan_days(form, places)
    planned = any(day.visits for day in days)
    if planned and not all(day.visits for day in days):
        notes.append("Some days are empty: not enough places fit.")
    notes.append("Visits are counted as 90 minutes. Travel starts from the centre of the place. "
                 "Holidays may change opening hours, so check before you go.")
    step(emit, "schedule", "Planning your days", "done")
    return ItineraryResponse(status="plan" if planned else "nothing", days=days, left_out=left_out,
                             no_location=no_location, notes=notes, requests=requests)
