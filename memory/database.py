"""An additive evidence journal on Voyager's checkpoint database."""


def initialize(db) -> None:
    from memory.storage import transaction
    with transaction(db) as cursor:
        if cursor.postgres:
            cursor.execute("SELECT pg_advisory_xact_lock(79365142)")
        sequence = "BIGSERIAL PRIMARY KEY" if cursor.postgres else "INTEGER PRIMARY KEY"
        timestamp = "(CURRENT_TIMESTAMP::text)" if cursor.postgres else "(strftime('%Y-%m-%dT%H:%M:%fZ','now'))"
        cursor.execute(f"""
            CREATE TABLE IF NOT EXISTS voyager_evidence (
                seq {sequence},
                thread_key TEXT NOT NULL,
                scope TEXT NOT NULL,
                turn_id TEXT NOT NULL,
                saved_at TEXT NOT NULL DEFAULT {timestamp},
                payload TEXT NOT NULL,
                UNIQUE(thread_key, turn_id)
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS voyager_history
            ON voyager_evidence(thread_key, scope, seq DESC)
        """)
