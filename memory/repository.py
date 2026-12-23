"""Storage only. Relevance, filtering and fare identity belong to the paired memory tool."""
from dataclasses import dataclass
from datetime import datetime
from langgraph.checkpoint.sqlite import SqliteSaver
from memory.storage import transaction
from pydantic import BaseModel, Field

from schemas.planner import ChatResponse, Comparison, FlightOption, SectionResult, Trip


class Evidence(BaseModel):
    trip: Trip | None = None
    shown: list[SectionResult]
    remaining_flights: list[FlightOption] = Field(default_factory=list)
    comparison: Comparison | None = None
    selected_flight_id: str | None = None
    selected_hotel_id: str | None = None


@dataclass(frozen=True)
class Record:
    seq: int
    turn_id: str
    saved_at: datetime
    evidence: Evidence


@dataclass(frozen=True)
class History:
    """Server-bound session and trip identity. Neither is a model argument."""
    _db: SqliteSaver
    _thread: str
    _scope: str

    def append(self, turn_id: str, response: ChatResponse, remaining=(), flight=None, hotel=None):
        if not (response.sections or response.comparison or flight or hotel):
            return
        payload = Evidence(trip=response.trip, shown=response.sections, comparison=response.comparison,
                           remaining_flights=list(remaining), selected_flight_id=flight, selected_hotel_id=hotel)
        with transaction(self._db) as cur:
            cur.execute("""
                INSERT INTO voyager_evidence(thread_key, scope, turn_id, payload)
                VALUES (?, ?, ?, ?) ON CONFLICT(thread_key, turn_id) DO NOTHING
            """, (self._thread, self._scope, turn_id, payload.model_dump_json(exclude_none=True)))

    def page(self, *, before: int | None = None, limit: int = 10) -> list[Record]:
        """Read one page in storage order. A cursor never changes the authorized scope."""
        if not 1 <= limit <= 25:
            raise ValueError("Choose a page size from 1 through 25")
        with transaction(self._db, write=False) as cur:
            rows = cur.execute("""
                SELECT seq, turn_id, saved_at, payload FROM voyager_evidence
                WHERE thread_key = ? AND scope = ? AND (CAST(? AS BIGINT) IS NULL OR seq < ?)
                ORDER BY seq DESC LIMIT ?
            """, (self._thread, self._scope, before, before, limit)).fetchall()
        return [Record(seq, turn, datetime.fromisoformat(saved), Evidence.model_validate_json(data))
                for seq, turn, saved, data in rows]
