"""
SQLite-backed job store — the same pattern from W6, reused here.

This is the whole point of the queue-worker abstraction: once you've
built it well, every new async feature you add ("generate a report",
"send an email", "run an AI call") plugs into the same job table.
The only thing that changes per job type is the handler in the worker.

  init_db()                — create tables (idempotent)
  enqueue(...)             — insert a new job (+ optional idempotency)
  get_job(id)              — read one job
  list_jobs(limit)         — list recent jobs (newest first)
  claim_next_job()         — atomically claim the next ready job
  mark_completed()         — mark done, store result
  mark_failed_or_retry()   — reschedule or mark permanently failed
"""

import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


DB_PATH = Path("data/jobs.db")


SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id              TEXT PRIMARY KEY,
    status          TEXT NOT NULL,           -- queued | running | completed | failed
    payload         TEXT NOT NULL,           -- JSON: request body (report type, filters, etc.)
    result          TEXT,                    -- JSON: filled in when completed
    error           TEXT,                    -- last error message
    attempts        INTEGER NOT NULL DEFAULT 0,
    max_attempts    INTEGER NOT NULL DEFAULT 3,
    next_attempt_at REAL    NOT NULL,        -- worker skips jobs where this is in the future
    created_at      TEXT    NOT NULL,
    updated_at      TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_jobs_status_next
    ON jobs(status, next_attempt_at);

CREATE TABLE IF NOT EXISTS idempotency_keys (
    key         TEXT PRIMARY KEY,
    job_id      TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    FOREIGN KEY (job_id) REFERENCES jobs(id)
);
"""


@contextmanager
def _connect():
    conn = sqlite3.connect(str(DB_PATH), isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
    finally:
        conn.close()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _row_to_dict(row) -> dict:
    d = dict(row)
    for field in ("payload", "result"):
        if d.get(field):
            try:
                d[field] = json.loads(d[field])
            except json.JSONDecodeError:
                pass
    return d


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _connect() as conn:
        conn.executescript(SCHEMA)
        conn.execute("PRAGMA journal_mode=WAL;")


def enqueue(payload: dict, idempotency_key: str | None = None,
            max_attempts: int = 3) -> dict:
    with _connect() as conn:
        if idempotency_key:
            row = conn.execute(
                "SELECT job_id FROM idempotency_keys WHERE key = ?",
                (idempotency_key,),
            ).fetchone()
            if row:
                return get_job(row["job_id"])

        job_id = str(uuid.uuid4())
        now = _now_iso()
        conn.execute(
            """INSERT INTO jobs
               (id, status, payload, next_attempt_at, created_at, updated_at, max_attempts)
               VALUES (?, 'queued', ?, ?, ?, ?, ?)""",
            (job_id, json.dumps(payload), time.time(), now, now, max_attempts),
        )
        if idempotency_key:
            conn.execute(
                "INSERT INTO idempotency_keys (key, job_id, created_at) VALUES (?, ?, ?)",
                (idempotency_key, job_id, now),
            )

        return get_job(job_id)


def get_job(job_id: str) -> dict | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return _row_to_dict(row) if row else None


def list_jobs(limit: int = 50) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [_row_to_dict(r) for r in rows]


def claim_next_job() -> dict | None:
    """Atomically claim the next ready job. See W6 for the reasoning."""
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE;")
        try:
            row = conn.execute(
                """SELECT * FROM jobs
                   WHERE status = 'queued' AND next_attempt_at <= ?
                   ORDER BY next_attempt_at ASC
                   LIMIT 1""",
                (time.time(),),
            ).fetchone()
            if row is None:
                conn.execute("COMMIT;")
                return None

            job = _row_to_dict(row)
            conn.execute(
                "UPDATE jobs SET status = 'running', updated_at = ? WHERE id = ?",
                (_now_iso(), job["id"]),
            )
            conn.execute("COMMIT;")
            job["status"] = "running"
            return job
        except Exception:
            conn.execute("ROLLBACK;")
            raise


def mark_completed(job_id: str, result: dict) -> None:
    with _connect() as conn:
        conn.execute(
            """UPDATE jobs
               SET status = 'completed', result = ?, updated_at = ?
               WHERE id = ?""",
            (json.dumps(result), _now_iso(), job_id),
        )


def mark_failed_or_retry(job_id: str, error: str, backoff_seconds: float) -> str:
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE;")
        try:
            row = conn.execute(
                "SELECT attempts, max_attempts FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
            attempts = row["attempts"] + 1
            max_attempts = row["max_attempts"]

            if attempts >= max_attempts:
                conn.execute(
                    """UPDATE jobs
                       SET status = 'failed', error = ?, attempts = ?, updated_at = ?
                       WHERE id = ?""",
                    (error, attempts, _now_iso(), job_id),
                )
                outcome = "failed"
            else:
                conn.execute(
                    """UPDATE jobs
                       SET status = 'queued', error = ?, attempts = ?,
                           next_attempt_at = ?, updated_at = ?
                       WHERE id = ?""",
                    (error, attempts, time.time() + backoff_seconds,
                     _now_iso(), job_id),
                )
                outcome = "retry"

            conn.execute("COMMIT;")
            return outcome
        except Exception:
            conn.execute("ROLLBACK;")
            raise
