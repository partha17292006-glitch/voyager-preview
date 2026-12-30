"""Small read-only jobs. Only IDs belonging to this turn's context can be resolved."""

import re
from datetime import date
from typing import Annotated, Literal, get_args, get_origin

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

from schemas.planner import SectionResult
from travel.models import RouteOption

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=180)]
When = str | int  # YYYY-MM-DD or a day offset from the traveler's local today


class Lenient(BaseModel):
    """Models send one value where a list belongs, or null for "not given". Nothing else is guessed."""

    @model_validator(mode="before")
    @classmethod
    def as_meant(cls, data):
        if not isinstance(data, dict):
            return data
        given = {}
        for name, value in data.items():
            if field := cls.model_fields.get(name):
                if value is None and not field.is_required():
                    continue
                kinds = (field.annotation, *get_args(field.annotation))
                if value is not None and not isinstance(value, list):
                    if any(list in (kind, get_origin(kind)) for kind in kinds):
                        value = [value]
            given[name] = value
        return given


def explain(exc: ValidationError, model: type[BaseModel], *where):
    """Which field failed and why, in pydantic's words. What was sent is never repeated."""
    parts, unknown = [], False
    for error in exc.errors(include_input=False, include_url=False, include_context=False)[:3]:
        path = [*where, *error["loc"]]
        if error["type"] == "extra_forbidden":
            unknown = True
            if not re.fullmatch(r"\w{1,40}", str(path[-1]), re.ASCII):
                path[-1] = "(unknown field)"
        name = ".".join(map(str, path))
        parts.append(f"{name}: {error['msg']}" if name else error["msg"])
    if unknown:
        parts.append("Allowed fields: " + ", ".join(model.model_fields))
    return "; ".join(parts) + "."


class Job(Lenient):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    preferences: str | None = Field(None, max_length=500)
    source_ref: Text | None = None
    refs: list[Text] = Field(default_factory=list, max_length=24)
    limit: int | None = Field(None, ge=1, le=100)
    sort: Literal["price", "duration", "rating", "easiest"] | None = None
    refresh: bool = False


class Result(BaseModel):
    status: Literal["ok", "partial", "needs_input", "error", "empty"] = "ok"
    message: str = ""
    sections: list[SectionResult] = Field(default_factory=list)
    routes: list[RouteOption] = Field(default_factory=list)
    facts: dict = Field(default_factory=dict)  # short, public evidence only


class Inputs(BaseModel):
    today: date
    attached: dict = Field(default_factory=dict)
    previous: Result | None = None  # resolved source_ref, narrowed to refs if provided
    plan: Result | None = None  # the drafted plan this schedule changes

    def day(self, value: When) -> date:
        from datetime import timedelta

        try:
            target = self.today + timedelta(days=value) if isinstance(value, int) else date.fromisoformat(value)
        except (ValueError, OverflowError):  # Python's own text would repeat what was sent
            raise ValueError("That is not a calendar date (YYYY-MM-DD). Which date should I use?") from None
        if target < self.today:
            raise ValueError("That date is in the past. Which date should I use?")
        return target
