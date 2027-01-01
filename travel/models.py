"""Shapes for travel options. Money is whole rupees. Times without a zone are Indian time."""
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, NaiveDatetime

ChildAge = Annotated[int, Field(ge=2, le=17)]


class Place(BaseModel):
    """A place the traveler has confirmed, inside India."""
    model_config = ConfigDict(extra="forbid")
    label: str = Field(min_length=1, max_length=200)
    lat: float = Field(ge=6, le=38)
    lon: float = Field(ge=68, le=98)
    country: Literal["in"]


class TravelForm(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: Place
    end: Place
    date: date  # the day the train or flight leaves
    adults: int = Field(1, ge=1, le=9)
    child_ages: list[ChildAge] = Field(default_factory=list)
    max_price: int | None = Field(None, gt=0)  # for the whole group
    max_hours: float | None = Field(None, ge=1, le=96)
    leave_after: time | None = None
    arrive_by: NaiveDatetime | None = None
    train_class: str | None = Field(None, pattern=r"^[0-9A-Z]{2}$")
    no_night_cabs: bool = False

    @property
    def people(self):
        return self.adults + len(self.child_ages)


@dataclass(frozen=True)
class Hub:
    """A station or airport."""
    kind: Literal["station", "airport"]
    code: str
    name: str
    lat: float
    lon: float


class ClassFare(BaseModel):
    code: str
    fare: int | None
    status: str
    text: str
    updated: datetime | None
    estimated: bool = False  # the fare comes from a fare table, not from a seat check


class Service(BaseModel):
    """One train or flight."""
    kind: Literal["train", "flight"]
    number: str
    name: str
    start_code: str
    start_name: str
    end_code: str
    end_name: str
    departure: datetime
    arrival: datetime
    price: int | None  # flights: whole group
    classes: list[ClassFare] = Field(default_factory=list)  # trains
    stops: int = 0
    source: str
    quoted_at: datetime | None
    link: str = ""


class Leg(BaseModel):
    """One step of a route."""
    mode: Literal["cab", "walk", "train", "flight"]
    start_name: str
    end_name: str
    start: datetime
    end: datetime
    minutes: int
    km: float | None
    low: int | None
    high: int | None
    estimated: bool
    details: list[str] = Field(default_factory=list)
    link: str = ""
    seats: Literal["", "yes", "few", "waiting", "unknown", "unchecked"] = ""  # trains


class RouteOption(BaseModel):
    kind: str  # the main modes in order, such as "cab", "train" or "train+flight"
    legs: list[Leg]
    start: datetime
    end: datetime
    minutes: int
    low: int | None
    high: int | None
    sure: bool
    labels: list[str] = Field(default_factory=list)


class TravelResponse(BaseModel):
    status: Literal["options", "nothing"]
    options: list[RouteOption] = Field(default_factory=list)
    unpriced: list[RouteOption] = Field(default_factory=list)
    left_out: list[str] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    links: dict[str, str] = Field(default_factory=dict)
    requests: dict[str, int] = Field(default_factory=dict)
    discussion: str | None = Field(None, exclude_if=lambda value: value is None)
