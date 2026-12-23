"""One storage boundary for the planner, accounts and service-wide budgets."""
from contextlib import contextmanager
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver

from memory.database import initialize


class Queries:
    """Use the same parameterized statements on both drivers."""
    def __init__(self, cursor, postgres):
        self.cursor, self.postgres = cursor, postgres

    def execute(self, sql, params=()):
        return self.cursor.execute(sql.replace("?", "%s") if self.postgres else sql, params)


@contextmanager
def transaction(db, *, write=True):
    if isinstance(db, SqliteSaver):
        with db.lock, db.conn:
            if write:
                db.conn.execute("BEGIN IMMEDIATE")
            yield Queries(db.conn.cursor(), False)
    else:
        from psycopg.rows import tuple_row
        with db.conn.connection() as conn, conn.transaction(), conn.cursor(row_factory=tuple_row) as cur:
            yield Queries(cur, True)


@contextmanager
def storage(location):
    if not location.startswith(("postgresql://", "postgres://")):
        with SqliteSaver.from_conn_string(location) as db:
            initialize(db)
            yield db
        return

    from langgraph.checkpoint.postgres import PostgresSaver
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool
    options = dict(autocommit=True, prepare_threshold=None, row_factory=dict_row, connect_timeout=10)
    with ConnectionPool(location, min_size=1, max_size=5, timeout=15, kwargs=options,
                        check=ConnectionPool.check_connection) as pool:
        # setup() contains concurrent index builds. Serialize migrations across
        # deployments using a dedicated session on the direct Postgres endpoint.
        with pool.connection() as conn:
            conn.execute("SELECT pg_advisory_lock(79365141)")
            try:
                PostgresSaver(conn).setup()
            finally:
                conn.execute("SELECT pg_advisory_unlock(79365141)")
        db = PostgresSaver(pool)
        initialize(db)
        yield db


def migrate(db):
    with transaction(db) as q:
        if q.postgres:
            q.execute("SELECT pg_advisory_xact_lock(79365142)")
        q.execute("CREATE TABLE IF NOT EXISTS voyager_migrations (version TEXT PRIMARY KEY)")
        for path in sorted(Path(__file__).with_name("migrations").glob("*.sql")):
            if q.execute("SELECT 1 FROM voyager_migrations WHERE version=?", (path.name,)).fetchone():
                continue
            for statement in path.read_text(encoding="utf-8").split(";"):
                if statement.strip():
                    q.execute(statement.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY")
                              if q.postgres else statement)
            q.execute("INSERT INTO voyager_migrations VALUES (?)", (path.name,))
