"""An additive evidence journal on Voyager's existing SQLite connection."""
from langgraph.checkpoint.sqlite import SqliteSaver


def initialize(db: SqliteSaver) -> None:
    # cursor() shares the checkpointer lock and transaction lifecycle, also for :memory:.
    with db.cursor() as cursor:
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS voyager_evidence (
                seq INTEGER PRIMARY KEY,
                thread_key TEXT NOT NULL,
                scope TEXT NOT NULL,
                turn_id TEXT NOT NULL,
                saved_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                payload TEXT NOT NULL,
                UNIQUE(thread_key, turn_id)
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS voyager_history
            ON voyager_evidence(thread_key, scope, seq DESC)
        """)
