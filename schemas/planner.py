from datetime import date, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints, field_validator

Section = Literal["flight", "hotel", "activity"]
TripType = Literal["one_way", "round_trip"]
Cabin = Literal["economy", "premium_economy", "business", "first"]
Currency = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]
SECTION_NAMES = {"flight": "flights", "hotel": "hotels", "activity": "activities"}


PREFERENCE_FIELDS = ("flight_preferences", "hotel_preferences", "activity_preferences")


def preference_text(value):
    """Read old list-valued forms, checkpoints and search criteria without rewriting the database."""
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return ", ".join(item.strip() for item in value if item.strip())
    return value.strip() if isinstance(value, str) else value


class TripChanges(BaseModel):
    lowest_fare: bool | None = Field(None, description="True only for cheapest-first ranking.")
    food_per_day: int | None = None
    ticket_per_visit: int | None = None
    extra_costs: int | None = None
    transfer_rate: int | None = None
    departure_window: Literal["morning", "afternoon", "evening", "night"] | None = None
    nights: int | None = Field(None, description="Only a duration expressed in nights.")
    rooms: int | None = None
    child_ages: list[int] | None = None
    pace: Literal["relaxed", "balanced", "packed"] | None = None
    budget: int | None = Field(None, description="Overall target in whole currency units.")
    budget_basis: Literal["group", "person"] | None = None
    budget_mode: Literal["strict", "flexible"] | None = Field(None, description="How binding a stated budget amount is. Omit without an amount.")
    hotel_requirements: list[str] | None = Field(None, description="Mandatory amenities, all required.")
    departure_airport: str | None = Field(None, description="IATA code only if specified by traveler.")
    arrival_airport: str | None = Field(None, description="IATA code only if specified by traveler.")
    domestic_india: bool | None = None
    origin: str | None = Field(None, description="Departure city or region.")
    destination: str | None = Field(None, description="Destination city or region for stays and visits.")
    departure_date: str | None = None
    return_date: str | None = None
    check_in_date: str | None = None
    check_out_date: str | None = None
    days: int | None = Field(None, description="Trip duration expressed in calendar days.")
    adults: int | None = None
    trip_type: TripType | None = None
    cabin: Cabin | None = None
    nonstop: bool | None = None
    flight_max_price: int | None = None
    hotel_max_total: int | None = None
    currency: str | None = None
    flight_preferences: str | None = Field(None, description="Journey preferences and trade-offs.")
    hotel_preferences: str | None = Field(None, description="Preferred accommodation qualities.")
    activity_preferences: str | None = Field(None, description="Interests, experiences and places to visit or avoid.")

    @field_validator(*PREFERENCE_FIELDS, mode="before")
    @classmethod
    def read_preferences(cls, value):
        return preference_text(value)


class Trip(TripChanges):
    food_per_day: int | None = Field(None, ge=0, le=10**7)
    ticket_per_visit: int | None = Field(None, ge=0, le=10**7)
    extra_costs: int | None = Field(None, ge=0, le=10**9)
    transfer_rate: int = Field(18, ge=0, le=500)
    rooms: int = Field(1, ge=1, le=9)
    child_ages: list[Annotated[int, Field(ge=0, le=17)]] = Field(default_factory=list, max_length=8)
    nights: int | None = Field(None, ge=1, le=30)
    pace: Literal["relaxed", "balanced", "packed"] = "balanced"
    budget: int | None = Field(None, gt=0, le=10**10)
    budget_mode: Literal["strict", "flexible"] = "flexible"
    departure_airport: str | None = Field(None, pattern="^[A-Z]{3}$")
    arrival_airport: str | None = Field(None, pattern="^[A-Z]{3}$")

    departure_date: date | None = None
    return_date: date | None = None
    check_in_date: date | None = None
    check_out_date: date | None = None
    days: int | None = Field(None, ge=1, le=30)
    adults: int = Field(1, ge=1, le=9)
    trip_type: TripType = "one_way"
    flight_max_price: int | None = Field(None, gt=0)
    hotel_max_total: int | None = Field(None, gt=0)
    currency: Currency = "USD"

    def budget_summary(self):
        if not self.budget or not self.budget_basis:
            return None
        count = self.adults + len(self.child_ages) if self.budget_basis == "person" else 1
        target = self.budget * count * 100
        return BudgetSummary(
            target_minor=target,
            ceiling_minor=target if self.budget_mode == "strict" else target * 110 // 100,
            currency=self.currency,
        )

    def within_ceiling(self, price: float | None) -> bool:
        summary = self.budget_summary()
        return not summary or price is None or round(price * 100) <= summary.ceiling_minor

    def return_on(self) -> date | None:
        if self.return_date:
            return self.return_date
        if self.departure_date and self.days:
            return self.departure_date + timedelta(days=self.days - 1)
        return None

    def hotel_dates(self, arrival: date | None, include_flight: bool):
        if include_flight:
            check_in = self.check_in_date or arrival or self.departure_date
        else:
            check_in = self.check_in_date
        check_out = self.check_out_date
        if check_in and not check_out:
            if self.nights:
                check_out = check_in + timedelta(days=self.nights)
            elif include_flight and self.return_date:
                check_out = self.return_date
            elif self.days:
                anchor = self.departure_date if include_flight and self.departure_date else check_in
                check_out = anchor + timedelta(days=self.days - 1)
        return check_in, check_out


DateField = Literal["departure_date", "return_date", "check_in_date", "check_out_date"]


class DateInstruction(BaseModel):
    target: DateField
    reference: Literal["today", "departure_date", "return_date", "check_in_date", "check_out_date"]
    unit: Literal["days", "weeks", "months", "monday", "tuesday", "wednesday",
                  "thursday", "friday", "saturday", "sunday"]
    value: int


class TurnUpdate(BaseModel):
    action: Literal["search", "answer", "select_flight", "chat"]
    sections: list[Section] = Field(description="Requested scope, including services still missing details.")
    relative_dates: list[DateInstruction] = Field(default_factory=list)
    date_question: str | None = None
    changes: TripChanges = Field(default_factory=TripChanges)
    new_trip: bool = False
    selected_flight_id: str | None = None
    reply: str | None = None


class Option(BaseModel):
    id: str
    title: str
    source_url: str
    price: float | None = None
    currency: Currency
    details: list[str] = Field(default_factory=list)


class Journey(BaseModel):
    route: str
    minutes: int | None = None
    transfer_cost: int | None = None
    arrival_transfer_minutes: int | None = None
    return_transfer_minutes: int | None = None
    total: float | None = None
    estimated: bool = False
    labels: list[str] = Field(default_factory=list)


class FlightOption(Option):
    cabin: Cabin | None = None
    numbers: list[str] = Field(default_factory=list)
    quoted_at: datetime | None = None
    journey: Journey | None = None
    return_minutes: int | None = None
    return_stops: int | None = None
    kind: Literal["flight"] = "flight"
    departure: datetime
    arrival: datetime
    return_departure: datetime | None = None
    return_arrival: datetime | None = None
    stops: int = 0
    duration_minutes: int | None = None


class PlacePhoto(BaseModel):
    thumbnail: str
    original: str | None = None


class PlaceMedia(BaseModel):
    """Provider evidence for one place. Only used by the UI."""
    photos: list[PlacePhoto] = Field(default_factory=list, max_length=5)
    website_url: str | None = None
    source_url: str | None = None
    maps_url: str


class PlaceOption(Option):
    media: PlaceMedia | None = None
    coordinates: tuple[float, float] | None = None
    reviews: int | None = None


class HotelOption(PlaceOption):
    hotel_class: str | None = None
    free_cancellation: bool | None = None
    check_in_time: str | None = None
    check_out_time: str | None = None
    tax_inclusive: bool = False
    travel_minutes: int | None = None
    local_cost: int | None = None
    effective_cost: float | None = None
    centre_km: float | None = None
    visit_count: int | None = None
    amenities: list[str] = Field(default_factory=list)
    kind: Literal["hotel"] = "hotel"
    rating: float | None = None


class ActivityOption(PlaceOption):
    photo: dict[str, str] | None = Field(None, exclude_if=lambda v: v is None)
    guide_urls: list[str] = Field(default_factory=list, max_length=6)
    operating_hours: dict[str, str] = Field(default_factory=dict)
    visit_minutes: int = Field(90, ge=1, le=1440)
    kind: Literal["activity"] = "activity"
    rating: float | None = None
    price_text: str | None = None


TravelOption = Annotated[
    FlightOption | HotelOption | ActivityOption, Field(discriminator="kind")
]


class Visit(BaseModel):
    activity_id: str
    start: str
    end: str
    travel_minutes: int
    hours: str | None = None
    provisional: bool = False


class DayPlan(BaseModel):
    incomplete_route: bool = False
    visits: list[Visit] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    travel_minutes: int = 0
    return_minutes: int = 0
    local_cost: int | None = None
    day: int
    on_date: date | None = None
    activity_ids: list[str] = Field(default_factory=list)


class SectionResult(BaseModel):
    dataset_id: str | None = None
    display_format: Literal["cards", "table", "comparison"] = "cards"
    total_matches: int | None = None
    historical: bool = False
    additional_page: bool = False
    more_flights: list[FlightOption] = Field(default_factory=list)
    base_name: str | None = None
    road_note: str | None = None
    road_url: str | None = None
    section: Section
    status: Literal["ok", "empty", "needs_input", "error"]
    options: list[TravelOption] = Field(default_factory=list)
    days: list[DayPlan] = Field(default_factory=list)
    message: str = ""
    source_url: str | None = None
    retryable: bool = False
    fetched_at: datetime | None = None


class BudgetSummary(BaseModel):
    target_minor: int
    ceiling_minor: int
    currency: Currency


class Expense(BaseModel):
    name: str
    basis: str
    kind: Literal["quote", "estimate", "allowance", "unknown"]
    low_minor: int | None = None
    high_minor: int | None = None


class TripPlan(BaseModel):
    id: str
    label: str = ""
    reason: str = ""
    flight: FlightOption
    hotel: HotelOption
    days: list[DayPlan]
    places: dict[str, str]
    place_media: dict[str, PlaceMedia] = Field(default_factory=dict)
    coordinates: dict[str, tuple[float, float]] = Field(default_factory=dict)
    expenses: list[Expense]
    quoted_minor: int
    low_minor: int
    high_minor: int
    currency: Currency
    party: int
    unknowns: list[str]
    warnings: list[str]
    over_target_minor: int = 0
    travel_minutes: int | None = None


class Comparison(BaseModel):
    plans: list[TripPlan] = Field(default_factory=list)
    checked: int = 0
    message: str = ""
    locked: list[str] = Field(default_factory=list)
    oldest_quote: datetime | None = None


class FormSearch(BaseModel):
    reset_choices: bool = False
    sections: list[Section] = Field(min_length=1, max_length=3)
    changes: TripChanges
    clear: list[Literal["food_per_day", "ticket_per_visit", "extra_costs", "departure_window", "budget", "days", "nights", "return_date", "check_in_date", "check_out_date",
                        "departure_airport", "arrival_airport", "cabin", "departure_date",
                        "flight_preferences", "hotel_preferences", "activity_preferences"]] = Field(default_factory=list)


class Attachment(BaseModel):
    trip_id: UUID
    revision: int = Field(ge=1)
    day: date
    item_id: UUID | None = None


class ChatRequest(BaseModel):
    attachment: Attachment | None = Field(None, exclude_if=lambda v: v is None)
    discussion: str | None = Field(None, max_length=180000, exclude_if=lambda v: v is None)
    search: FormSearch | None = None
    select_plan_id: str | None = Field(None, min_length=1, max_length=150)
    select_hotel_id: str | None = Field(None, min_length=1, max_length=150)
    select_flight_id: str | None = Field(None, min_length=1, max_length=150)
    thread_id: UUID
    turn_id: UUID
    prompt: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)] | None = None
    retry_sections: list[Section] = Field(default_factory=list, max_length=3)


class ChatResponse(BaseModel):
    assistant: dict | None = Field(None, exclude_if=lambda v: v is None)
    completion: dict | None = None
    trip_plan: dict | None = None
    comparison: Comparison | None = None
    trip: Trip | None = None
    budget_summary: BudgetSummary | None = None
    requested_sections: list[Section] = Field(default_factory=list)
    reply: str
    sections: list[SectionResult] = Field(default_factory=list)
    retryable_sections: list[Section] = Field(default_factory=list)
