"""A saved trip. Everything in it is an item: a place, a stay, a journey, a note. An item without a day is an idea."""
from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from providers.place_media import https

TRIPS = 50  # for each person
ITEMS = 300  # in each trip
DAYS = 90  # in each trip

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Clock = Annotated[str, StringConstraints(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]
Day = Annotated[date, Field(ge=date(2000, 1, 1), le=date(2100, 12, 31))]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Dates(Strict):
    start: Day
    end: Day

    @model_validator(mode="after")
    def in_order(self):
        if self.end < self.start:
            raise ValueError("The last day is before the first day.")
        if (self.end - self.start).days >= DAYS:
            raise ValueError(f"A trip can have up to {DAYS} days.")
        return self


class Tick(Strict):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    done: bool = False


class Photo(Strict):
    """Only our own pictures and Wikimedia's, so a trip can never point a browser at another site."""
    url: str = Field(max_length=600, pattern=r"^(https://(thumb|upload)\.wikimedia\.org/wikipedia/commons/[^\s\"'()\\]+|/assets/places/[a-z-]+\.webp)$")
    credit: str = Field(max_length=600, pattern=r"^(https://commons\.wikimedia\.org/wiki/File:\S+|/assets/places/credits\.html)$")


class Destination(Strict):
    name: Name
    lat: float | None = Field(None, ge=-90, le=90)
    lon: float | None = Field(None, ge=-180, le=180)
    photo: Photo | None = None

    @model_validator(mode="before")
    @classmethod
    def typed(cls, value):
        return {"name": value} if isinstance(value, str) else value  # typed by hand, or saved by the first version


class About(Strict):
    """What a person can change at any time. Dates have their own step, because they move other things."""
    title: Name
    destinations: list[Destination] = Field(min_length=1, max_length=20)
    adults: int = Field(1, ge=1, le=50)
    child_ages: list[Annotated[int, Field(ge=0, le=17)] | None] = Field(default_factory=list, max_length=20)
    notes: str = Field("", max_length=10_000)
    checklist: list[Tick] = Field(default_factory=list, max_length=100)


class Trip(About, Dates):
    pass


class Reference(Strict):
    """A snapshot of the recommendation, never a booking or a live price."""
    coordinates: tuple[Annotated[float,Field(ge=-90,le=90)], Annotated[float,Field(ge=-180,le=180)]] | None = Field(None,exclude_if=lambda v:v is None)
    option_id: str | None = Field(None, max_length=180,exclude_if=lambda v:v is None)
    price_minor: int | None = Field(None, ge=0,exclude_if=lambda v:v is None)
    currency: str | None = Field(None,pattern="^[A-Z]{3}$",exclude_if=lambda v:v is None)
    quoted_at: str | None = Field(None,max_length=48,exclude_if=lambda v:v is None)
    photo: Photo | None = None
    thumbnail: str | None = None
    source: str | None = None
    quote: str = Field("", max_length=180)

    @model_validator(mode="after")
    def safe_links(self):
        if self.thumbnail is not None and not https(self.thumbnail, photo=True):
            raise ValueError("Invalid provider image.")
        if self.source is not None and not https(self.source):
            raise ValueError("Invalid source.")
        return self


class Item(Strict):
    kind: Literal["place", "food", "stay", "travel", "activity", "note"] = "place"
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    day: Day | None = None
    end_day: Day | None = None  # a stay, or a journey that arrives on a later day
    start: Clock | None = None
    end: Clock | None = None
    where: str = Field("", max_length=300)
    note: str = Field("", max_length=2000)
    status: Literal["planned", "booked"] = "planned"
    reference: Reference | None = None

    @model_validator(mode="after")
    def in_order(self):
        if self.end_day and not self.day:
            raise ValueError("Choose the first day too.")
        if self.end_day and self.end_day < self.day:
            raise ValueError("The last day is before the first day.")
        if self.end_day == self.day:
            self.end_day = None
        if self.start and self.end and not self.end_day and self.end < self.start:
            raise ValueError("The end time is before the start time.")
        return self


class Kept(Item):
    """An item as it is stored."""
    position: int = 0  # among the items of its day, or among the ideas


class NewTrip(Strict):
    id: UUID
    trip: Trip


class Change(Strict):
    revision: int = Field(ge=1)  # the version the person was looking at


class ChangeAbout(Change):
    about: About


class ChangeDates(Change):
    dates: Dates
    shift: bool = False  # move what is not booked by as many days as the first day moved
    apply: bool = False  # otherwise only say what would happen


class RemoveDay(Change):
    day: Day
    sure: bool = False  # the person has read that something booked keeps its date


class Place(Strict):
    day: Day | None
    end_day: Day | None = None
    position: int = Field(0, ge=0, le=10_000)


class PutBack(Change):
    """Undo for days: the dates, and where each item was."""
    dates: Dates
    items: dict[UUID, Place] = Field(max_length=ITEMS)


class ChangeItem(Change):
    item: Item
    position: int | None = None  # where a deleted item was, to put it back


class Move(Change):
    day: Day | None
    before: UUID | None = None  # the item it should come before; last when missing


class Copy(Strict):
    id: UUID
