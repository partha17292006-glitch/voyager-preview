"""Small read-only jobs. Only IDs belonging to this turn's context can be resolved."""

from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from schemas.planner import SectionResult
from travel.models import RouteOption

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=180)]
When = str | int  # YYYY-MM-DD or a day offset from the traveler's local today


class Job(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    preferences: str | None = Field(None, max_length=500)
    source_ref: Text | None = None
    refs: list[Text] = Field(default_factory=list, max_length=24)
    limit: int | None = Field(None, ge=1, le=100)
    sort: Text | None = None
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

    def day(self, value: When) -> date:
        from datetime import timedelta

        target = self.today + timedelta(days=value) if isinstance(value, int) else date.fromisoformat(value)
        if target < self.today:
            raise ValueError("The date is in the past.")
        return target
