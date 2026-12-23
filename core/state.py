"""Ephemeral agent state. Only the final answer enters the trip checkpoint."""
from dataclasses import dataclass, field
from time import monotonic
from typing import TYPE_CHECKING, TypedDict

if TYPE_CHECKING:
    from tools.session import TravelSession
    from core.chat import Evidence

from langchain_core.messages import BaseMessage
from memory.repository import History


@dataclass(frozen=True)
class Context:
    history: History
    today: str
    turn_id: str
    travel: "TravelSession | Evidence | None" = None
    started: float = field(default_factory=monotonic)


class Run(TypedDict, total=False):
    context: Context
    messages: list[BaseMessage]
    rounds: int
    calls: int
    cache: dict[str, str]
    answer: str
