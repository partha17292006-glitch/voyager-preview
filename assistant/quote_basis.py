"""Validation shared by the hotel and flight search adapters."""

from datetime import date
from typing import Annotated

from pydantic import Field

from assistant.contracts import Inputs, When
from finders.common import day_error, people_error

ChildAge = Annotated[int, Field(strict=True, ge=0, le=17)]


def attached_destination(ctx: Inputs) -> str | None:
    places = ctx.attached.get("destinations") or []
    return places[0] if len(places) == 1 else None


def quote_day(ctx: Inputs, value: When) -> date:
    try:
        day = ctx.day(value)
    except (ValueError, OverflowError):
        raise ValueError("Use a future calendar date or a day offset from today.") from None
    if message := day_error(day, ctx.today):
        raise ValueError(message)
    return day


def party(ctx: Inputs, adults: int | None, children: int | None, ages: list[int] | None):
    """Resolve occupancy while preserving explicit overrides and labeling defaults."""
    adult_count = adults if adults is not None else ctx.attached.get("adults")
    assumed_adults = adult_count is None
    adult_count = 1 if assumed_adults else adult_count
    if ages is None:
        attached_ages = ctx.attached.get("child_ages") or []
        ages = attached_ages if children is None or len(attached_ages) == children else []
    if children is not None and children != len(ages):
        raise ValueError("What are the ages of all children traveling?")
    if message := people_error(adult_count, ages):
        raise ValueError(message)
    if assumed_adults and ages:
        raise ValueError("How many adults are traveling with the children?")
    return adult_count, ages, assumed_adults
