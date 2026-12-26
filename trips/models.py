"""A saved trip. Everything in it is an item: a place, a stay, a journey, a note. An item without a day is an idea."""
from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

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


class About(Strict):
    """What a person can change at any time. Dates have their own step, because they move other things."""
    title: Name
    destinations: list[Name] = Field(min_length=1, max_length=20)
    adults: int = Field(1, ge=1, le=50)
    child_ages: list[Annotated[int, Field(ge=0, le=17)] | None] = Field(default_factory=list, max_length=20)
    notes: str = Field("", max_length=10_000)
    checklist: list[Tick] = Field(default_factory=list, max_length=100)


class Trip(About, Dates):
    pass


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


class ChangeItem(Change):
    item: Item
    position: int | None = None  # where a deleted item was, to put it back


class Move(Change):
    day: Day | None
    before: UUID | None = None  # the item it should come before; last when missing


class Copy(Strict):
    id: UUID
