"""Job queue on Postgres.

A job is claimed with SKIP LOCKED and holds a lease. If a worker dies, the lease runs out and
another worker takes the job. A job is marked done in the same transaction that stores its
result, so a result is never counted twice.
"""

from psycopg.types.json import Jsonb

from .config import settings
from .db import tx


class StaleJob(Exception):
    """Another worker took this job over, or the document was reprocessed or deleted."""


def enqueue(conn, document_id, run: int, type_: str, payload: dict | None = None, priority: int = 5) -> None:
    conn.execute(
        "INSERT INTO jobs (document_id, run, type, payload, priority) VALUES (%s, %s, %s, %s, %s)",
        (document_id, run, type_, Jsonb(payload or {}), priority),
    )


def claim() -> dict | None:
    with tx() as conn:
        return conn.execute(
            """UPDATE jobs SET status = 'running', attempts = attempts + 1, lease_until = now() + make_interval(secs => %s)
               WHERE id = (SELECT id FROM jobs
                           WHERE (status = 'queued' AND run_after <= now()) OR (status = 'running' AND lease_until < now())
                           ORDER BY priority, id FOR UPDATE SKIP LOCKED LIMIT 1)
               RETURNING *""",
            (settings.job_lease_seconds,),
        ).fetchone()


def finish(conn, job: dict, status: str = "done", error: str | None = None) -> None:
    """Close the job inside the caller's transaction, or raise StaleJob to undo that transaction."""
    current = conn.execute("SELECT run FROM documents WHERE id = %s FOR UPDATE", (job["document_id"],)).fetchone()
    row = conn.execute(
        """UPDATE jobs SET status = %s, error = %s, lease_until = NULL
           WHERE id = %s AND status = 'running' AND attempts = %s RETURNING id""",
        (status, error, job["id"], job["attempts"]),
    ).fetchone()
    if not row or not current or current["run"] != job["run"]:
        raise StaleJob


def retry(job: dict, delay: float, error: str, count_attempt: bool = True) -> None:
    with tx() as conn:
        conn.execute(
            """UPDATE jobs SET status = 'queued', run_after = now() + make_interval(secs => %s), error = %s,
                 attempts = attempts - %s, lease_until = NULL
               WHERE id = %s AND status = 'running' AND attempts = %s""",
            (delay, error, 0 if count_attempt else 1, job["id"], job["attempts"]),
        )


def reserve_llm_call(provider: str = "gemini") -> float:
    """Take one call from the provider's quota. Returns 0 when granted, seconds to wait, or -1 if today's is used up."""
    per_minute, per_day = (
        (settings.groq_requests_per_minute, settings.groq_requests_per_day)
        if provider == "groq"
        else (settings.llm_requests_per_minute, settings.llm_requests_per_day)
    )
    with tx() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(727003)")
        used = conn.execute(
            """SELECT count(*) AS day, count(*) FILTER (WHERE created_at > now() - interval '1 minute') AS minute,
                 extract(epoch FROM min(created_at) FILTER (WHERE created_at > now() - interval '1 minute')
                   + interval '1 minute' - now()) AS wait
               FROM llm_calls WHERE provider = %s AND created_at > now() - interval '1 day'""",
            (provider,),
        ).fetchone()
        if used["day"] >= per_day:
            return -1
        if used["minute"] >= per_minute:
            return max(1.0, float(used["wait"]))
        conn.execute("DELETE FROM llm_calls WHERE created_at < now() - interval '2 days'")
        conn.execute("INSERT INTO llm_calls (provider) VALUES (%s)", (provider,))
        return 0
