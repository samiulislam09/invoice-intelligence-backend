from contextlib import contextmanager
from pathlib import Path

from pgvector.psycopg import register_vector
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .config import settings

_pool: ConnectionPool | None = None


def migrate(url: str | None = None) -> None:
    """Apply schema.sql. Idempotent, and serialised so several processes can start together."""
    import psycopg

    with psycopg.connect(url or settings.database_url) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(727001)")
        conn.execute(Path(__file__).with_name("schema.sql").read_text())


def pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(
            settings.database_url,
            min_size=1,
            max_size=12,
            timeout=5,
            kwargs={"row_factory": dict_row},
            configure=lambda c: (register_vector(c), c.commit()),
            open=True,
        )
    return _pool


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


@contextmanager
def tx():
    """One pooled connection, one transaction: commits on success, rolls back on error."""
    with pool().connection() as conn:
        yield conn


def log_event(conn, document_id, stage: str, message: str) -> None:
    conn.execute(
        "INSERT INTO events (document_id, stage, message) VALUES (%s, %s, %s)", (document_id, stage, message)
    )
