"""Data passed between the Plan My Trip steps. Money is integer paise, named _minor."""
import re
from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints, model_validator

from schemas.planner import ActivityOption, Cabin, FlightOption, HotelOption, PlaceMedia, TripPlan

Window = Literal["morning", "afternoon", "evening", "night"]  # 05-12, 12-17, 17-21, 21-05, by departure hour
Facility = Literal["pool", "breakfast", "wifi", "parking", "air_conditioning", "gym", "spa",
                   "restaurant", "kitchen", "airport_shuttle", "pets", "kids", "accessible"]
BudgetName = Literal["total", "flights", "hotel", "itinerary"]
Place = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
AirportCode = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]


class FormModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Money(FormModel):
    amount: int = Field(ge=1, le=10**8)
    basis: Literal["group", "person"] = "group"
    percent: int = Field(0, ge=0, le=100)


class PlanForm(FormModel):
    origin: Place
    destination: Place
    leave: date
    back: date
    adults: int = Field(ge=1, le=9)

    origin_airport: AirportCode | None = None
    destination_airport: AirportCode | None = None
    child_ages: list[Annotated[int, Field(ge=0, le=17)]] = Field(default_factory=list, max_length=8)
    total: Money | None = None
    flights: Money | None = None
    hotel: Money | None = None
    itinerary: Money | None = None
    daily_spend: int | None = Field(None, ge=1, le=10**7)  # INR per person per day
    cabin: Cabin | None = None
    nonstop: bool = False
    leave_window: Window | None = None
    back_window: Window | None = None
    hotel_type: Literal["hotel", "resort", "hostel", "homestay", "apartment"] | None = None
    facilities: list[Facility] = Field(default_factory=list)
    pace: Literal["relaxed", "balanced", "packed"] = "balanced"
    interests: str | None = Field(None, max_length=300)
    notes: str | None = Field(None, max_length=1000)


class PlanRequest(FormModel):
    run_id: UUID
    form: PlanForm
    fresh: bool = False


class Route(BaseModel):
    origin_code: str
    destination_code: str
    origin_name: str
    destination_name: str
    abroad: bool
    country: str | None = None


class BudgetLine(BaseModel):
    name: BudgetName
    amount_minor: int
    limit_minor: int
    percent: int
    basis: str


class FormCheck(BaseModel):
    errors: dict[str, str] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    route: Route | None = None
    budget: list[BudgetLine] = Field(default_factory=list)


class WishText(BaseModel):
    text: str = Field(max_length=160)
    avoid: bool = False
    about: Literal["hotel", "flights", "food", "days"] = "days"  # what can meet it
    strict: bool = False  # for food: no meal may break it, as with a diet. Otherwise it is a preference


class DayTimes(BaseModel):
    """What the traveler's own words say about the hours of their days, as "HH:MM". None keeps the usual hours."""
    leave_from: str | None = None
    back_by: str | None = None
    lunch_from: str | None = None
    lunch_by: str | None = None
    dinner_from: str | None = None
    dinner_by: str | None = None
    no_lunch: bool = False
    no_dinner: bool = False


class Hours(BaseModel):
    """The hours of a day in minutes after midnight. Above 1440 is after midnight, still on the same day of the trip."""
    model_config = ConfigDict(frozen=True)
    start: int = 8 * 60 + 30  # when a day starts, unless the AI has a reason to choose another time
    floor: int = 0  # never leave the hotel before this, because the traveler said so
    end: int = 22 * 60  # back at the hotel
    lunch: tuple[int, int] | None = (12 * 60, 15 * 60)  # earliest and latest start, None for no lunch
    dinner: tuple[int, int] | None = (19 * 60, 21 * 60 + 30)


def _at_most(size):
    """Cut a text between words, or a list, so that a good answer is not refused for its length."""
    def cut(value):
        if isinstance(value, list):
            return value[:size]
        if isinstance(value, str) and len(value) > size:
            return value[:size - 2].rsplit(" ", 1)[0].rstrip(" ,;:.") + "..."
        return value
    return BeforeValidator(cut)


class Understanding(BaseModel):
    wishes: list[WishText] = Field(default_factory=list, max_length=8)
    hotel_search: Annotated[str | None, _at_most(60)] = Field(None, max_length=60)
    place_search: Annotated[str | None, _at_most(60)] = Field(None, max_length=60)
    food_search: Annotated[str | None, _at_most(60)] = Field(None, max_length=60)
    times: DayTimes | None = None

    @model_validator(mode="before")
    @classmethod
    def times_from_wishes(cls, value):
        """Models sometimes write the times inside the wish they belong to, which would lose them."""
        if not isinstance(value, dict) or not isinstance(value.get("wishes"), list):
            return value
        found = {}
        for part in (*value["wishes"], value):  # the right place is read last, so it wins
            if isinstance(part, dict) and isinstance(times := part.get("times"), dict):
                found |= {name: said for name, said in times.items() if said}
        return value | {"times": found or None}


def _bare(value):
    """"H2" from "H2 | Palace | ...": models often copy a whole row where its name is asked for."""
    if not isinstance(value, str):
        return value
    value = value.split("|")[0].strip()
    row = re.match(r"[A-Z]\d+\b", value)  # also from "P9 Calangute Beach"
    return row[0] if row else value


Name = Annotated[str, BeforeValidator(_bare)]


class SearchAgain(BaseModel):
    what: Literal["hotel", "places"]
    query: Annotated[str, _at_most(60)] = Field(max_length=60)
    wish: Name


class Pick(BaseModel):
    out: Name
    back: Name
    hotel: Name
    places: Annotated[list[Name], _at_most(40)] = Field(min_length=1, max_length=40)  # best first
    must: Annotated[list[Name], _at_most(3)] = Field(default_factory=list, max_length=3)

    @model_validator(mode="after")
    def must_holds_places(self):
        self.must = [name for name in self.must if name not in (self.out, self.back, self.hotel)]
        return self


def _between(low, high):
    """Bring a number into range, so that a good answer is not refused for one visit length."""
    return BeforeValidator(lambda value: max(low, min(high, value)) if isinstance(value, int) else value)


class Stop(BaseModel):
    place: Name
    minutes: Annotated[int, _between(15, 600)]


def _stops(value):
    """Read a part of a day as models really write it, so that one odd stop does not cost the whole day."""
    if value is None:
        return []
    found = []
    for item in value if isinstance(value, list) else [value]:
        if item := _stop(item):
            found.append(item)
    return found


def _stop(item):
    """A stop, also from a bare name or with minutes that are missing or not a whole number. None is unreadable."""
    if isinstance(item, Stop):
        return item
    item = {"place": item} if isinstance(item, str) else item
    if not isinstance(item, dict) or not isinstance(item.get("place"), str) or not item["place"].strip():
        return None
    try:
        length = round(float(item.get("minutes")))
    except (TypeError, ValueError, OverflowError):
        length = USUAL_STOP
    return {"place": item["place"], "minutes": length}


USUAL_STOP = 60  # minutes, when the AI gave a stop no readable length
Stops = Annotated[list[Stop], BeforeValidator(_stops)]
Meal = Annotated[Stop | None, BeforeValidator(lambda value: next(iter(_stops(value)), None))]  # some write a list


class DayDraft(BaseModel):
    """One day as the AI wrote it. One draft can serve several plans."""
    day: int  # 1 is the day of arrival
    plans: list[Name]
    title: Annotated[str, _at_most(80)] = ""
    start: str | None = None  # "HH:MM", only when the day must start at a certain time
    rest_for: Name | None = None  # the wish that asks for this day to stay free, so code adds nothing to it
    morning: Stops = Field(default_factory=list)
    lunch: Meal = None
    afternoon: Stops = Field(default_factory=list)
    evening: Stops = Field(default_factory=list)
    dinner: Meal = None
    night: Stops = Field(default_factory=list)  # after dinner


class Why(BaseModel):
    wish: Name | None = None  # named first, so that the AI starts from the wish and not from the place
    place: Name
    why: Annotated[str, _at_most(160)]


class DayDrafts(BaseModel):
    days: list[DayDraft]
    ruled_out: list[Name] = Field(default_factory=list)  # places a wish to avoid keeps out
    suits: list[Name] = Field(default_factory=list)  # restaurants that suit every wish about food
    why: list[Why] = Field(default_factory=list)


class DayStop(BaseModel):
    media: PlaceMedia | None = None
    kind: Literal["visit", "meal"]
    part: Literal["morning", "lunch", "afternoon", "evening", "dinner", "night"]
    id: str | None = None  # None is a meal with no named restaurant
    name: str
    start: str  # "HH:MM"
    end: str
    next_day: bool = False  # it starts after midnight. An end before the start is after midnight too
    travel_minutes: int = 0  # from the stop before, or from the hotel or airport
    travel_assumed: bool = False
    about: str | None = None  # Google's own words
    why: str | None = None  # the AI's
    hours: str | None = None
    price: str | None = None  # as listed
    rating: float | None = None
    low_minor: int = 0  # tickets for the group, or what a restaurant adds to the meal estimate
    high_minor: int = 0


class TripDay(BaseModel):
    number: int
    on_date: date
    kind: Literal["arrival", "full", "rest", "departure"]
    title: str
    made_by: Literal["ai", "code"]
    stops: list[DayStop] = Field(default_factory=list)
    return_minutes: int = 0
    travel_minutes: int = 0
    low_minor: int | None = None  # None when daily spending or an estimate abroad replaces it
    high_minor: int | None = None
    notes: list[str] = Field(default_factory=list)


class Suggestion(BaseModel):
    plans: Annotated[list[Pick], _at_most(3)] = Field(default_factory=list, max_length=3)
    search_again: SearchAgain | None = None


class WishAnswer(BaseModel):
    wish: Name
    status: Literal["met", "not_met", "cannot_confirm"]
    quote: str | None = None


class Review(BaseModel):
    plan: Name
    summary: Annotated[str, _at_most(600)] = Field(max_length=600)
    better: list[Name] = Field(default_factory=list)  # names of sentences from compare.facts
    worse: list[Name] = Field(default_factory=list)
    wishes: list[WishAnswer] = Field(default_factory=list)


class Choice(BaseModel):
    order: list[Name]
    reviews: list[Review]


class Check(BaseModel):
    name: str
    amount_minor: int
    limit_minor: int
    cost_minor: int
    over_amount_minor: int


class WishResult(BaseModel):
    text: str
    status: str
    quote: str | None = None


class PlanCard(BaseModel):
    label: str
    title: str
    summary: str
    better: list[str] = Field(default_factory=list)  # compared with the other plans, written by code
    worse: list[str] = Field(default_factory=list)
    extra: str | None = None  # what it uses of the traveler's flexibility
    made_by: Literal["ai", "code"]
    trip: TripPlan
    out_airline: str
    back_airline: str
    back_link: str | None = None  # trip.flight holds the outbound one
    out_price: float
    back_price: float
    flights_minor: int
    hotel_minor: int
    itinerary_low_minor: int
    itinerary_high_minor: int
    checks: list[Check] = Field(default_factory=list)
    uses_extra: bool = False
    wishes: list[WishResult] = Field(default_factory=list)
    left_out: list[str] = Field(default_factory=list)
    days: list[TripDay] = Field(default_factory=list)  # empty in plans saved before full days existed


class Results(BaseModel):
    outbound: list[FlightOption] = Field(default_factory=list)
    returning: list[FlightOption] = Field(default_factory=list)
    hotels: list[HotelOption] = Field(default_factory=list)
    places: list[ActivityOption] = Field(default_factory=list)


class PlanResponse(BaseModel):
    run_id: str
    status: Literal["plans", "nothing_fits", "search_failed", "ai_failed", "check_form"]
    message: str = ""
    change: list[str] = Field(default_factory=list)  # which box to change
    plans: list[PlanCard] = Field(default_factory=list)  # best first
    reason: str = ""
    notes: list[str] = Field(default_factory=list)
    removed: list[str] = Field(default_factory=list)  # what the limits and boxes ruled out
    errors: dict[str, str] = Field(default_factory=dict)
    budget: list[BudgetLine] = Field(default_factory=list)
    route: Route | None = None
    hours: Hours | None = None  # only when the traveler's words changed the usual hours
    results: Results | None = None  # only for ai_failed and search_failed
    searches: int = 0
    ai_calls: int = 0
    oldest_quote: datetime | None = None
    discussion: str | None = Field(None, exclude_if=lambda value: value is None)
