"""Hotels for one place and two dates: one search, then our own checks."""
from datetime import date, datetime
from types import SimpleNamespace
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from finders.common import day_error, people_error, search_name, step
from schemas.planner import HotelOption, Trip
from travel.models import Place
from trip_agent import search
from trip_agent.form import MAX_NIGHTS
from trip_agent.models import Facility


class HotelForm(BaseModel):
    model_config = ConfigDict(extra="forbid")
    place: Place
    check_in: date
    check_out: date
    adults: int = Field(1, ge=1, le=9)
    child_ages: list[Annotated[int, Field(ge=2, le=17)]] = Field(default_factory=list, max_length=8)
    budget: int | None = Field(None, gt=0, le=10**8)  # rupees for the whole stay
    hotel_type: Literal["hotel", "resort", "hostel", "homestay", "apartment"] | None = None
    facilities: list[Facility] = Field(default_factory=list)
    order: Literal["best", "price"] = "best"


class HotelResponse(BaseModel):
    status: Literal["options", "nothing"]
    options: list[HotelOption]
    unpriced: list[HotelOption]
    notes: list[str]
    requests: int
    quoted_at: datetime | None = None
    discussion: str | None = Field(None, exclude_if=lambda value: value is None)


def hotel_errors(form, today) -> dict[str, str]:
    errors = {}
    if message := day_error(form.check_in, today):
        errors["check_in"] = message
    nights = (form.check_out - form.check_in).days
    if nights < 1:
        errors["check_out"] = "The check-out date must be after the check-in date."
    elif nights > MAX_NIGHTS:
        errors["check_out"] = f"A stay can be at most {MAX_NIGHTS} nights. Choose an earlier check-out date."
    if message := people_error(form.adults, form.child_ages):
        errors["child_ages"] = message
    return errors


def split_prices(hotels, budget):
    """(within budget, price not known, how many cost more). An unknown price is never within budget."""
    known = [hotel for hotel in hotels if hotel.price is not None]
    unknown = [hotel for hotel in hotels if hotel.price is None]
    within = [hotel for hotel in known if budget is None or hotel.price <= budget]
    return within, unknown, len(known) - len(within)


def count(number):
    return "1 hotel" if number == 1 else f"{number} hotels"


def find_hotels(form, cache, emit) -> HotelResponse:
    trip = Trip(destination=search_name(form.place), adults=form.adults, child_ages=form.child_ages,
                currency="INR", rooms=1)
    look_for = f"{form.hotel_type}s" if form.hotel_type not in (None, "hotel") else None
    step(emit, "hotel", "Searching hotels", "running")
    found = search.hotels(SimpleNamespace(facilities=form.facilities),
                          SimpleNamespace(abroad=False, country=None), trip, form.check_in, form.check_out, cache,
                          look_for, search.LOWEST_PRICE if form.order == "price" else None)
    step(emit, "hotel", "Searching hotels", "done", found=len(found.options) + found.removed)
    step(emit, "compare", "Checking your wishes", "running")
    options, unpriced, dearer = split_prices(found.options, form.budget)
    if form.order == "price":
        options.sort(key=lambda hotel: hotel.price)
    notes = []
    if found.removed:
        notes.append(f"{count(found.removed)} left out: not all your must-haves are listed.")
    if dearer:
        notes.append(f"{count(dearer)} left out: the price is more than your budget.")
    if unpriced and form.budget:
        notes.append("Hotels with no known price could not be checked against your budget.")
    notes.append("Prices are for one room for everyone, for the whole stay. Check the room size before booking.")
    step(emit, "compare", "Checking your wishes", "done")
    return HotelResponse(status="options" if options or unpriced else "nothing", options=options,
                         unpriced=unpriced, notes=notes, requests=found.requests, quoted_at=found.quoted_at)
