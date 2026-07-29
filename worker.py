"""
Background worker.

Same skeleton as W6 (poll → claim → run → retry-or-alert), with one
addition: it dispatches based on the job's `type` in the payload. That
way a single worker process can handle multiple kinds of jobs — reports
today, emails or thumbnails tomorrow — without changing the queue code.

Register a new job type by adding it to HANDLERS.
"""

import logging
import time

from alerts import send_alert
from job_store import (
    claim_next_job,
    get_job,
    init_db,
    mark_completed,
    mark_failed_or_retry,
)
from report_generator import generate_sales_report


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("worker")


POLL_INTERVAL = 1.0
BACKOFF_BASE  = 2.0


# Job type → handler function. Each handler takes (report_id, params)
# and returns a dict that becomes job.result.
HANDLERS = {
    "sales_report": generate_sales_report,
}


def process_one_job() -> bool:
    """Claim and process one job. Returns True if a job was processed."""
    job = claim_next_job()
    if job is None:
        return False

    attempt_number = job["attempts"] + 1
    job_type = job["payload"].get("type", "sales_report")
    logger.info("Processing %s job %s (attempt %d/%d)",
                job_type, job["id"], attempt_number, job["max_attempts"])

    try:
        handler = HANDLERS.get(job_type)
        if handler is None:
            # Unknown type → don't retry, just fail permanently.
            raise ValueError(f"unknown job type: {job_type!r}")

        result = handler(report_id=job["id"], params=job["payload"])
        mark_completed(job["id"], result)
        logger.info("✓ Job %s completed (%d bytes)", job["id"],
                    result.get("size_bytes", 0))

    except Exception as e:  # noqa: BLE001
        _handle_failure(job, error=str(e), attempt_number=attempt_number)

    return True


def _handle_failure(job: dict, error: str, attempt_number: int) -> None:
    backoff = BACKOFF_BASE ** attempt_number
    outcome = mark_failed_or_retry(job["id"], error=error,
                                   backoff_seconds=backoff)

    if outcome == "retry":
        logger.warning(
            "✗ Job %s failed (%s). Retrying in %.1fs (next attempt %d/%d)",
            job["id"], error, backoff, attempt_number + 1, job["max_attempts"],
        )
    else:
        logger.error("✗ Job %s FAILED PERMANENTLY after %d attempts: %s",
                     job["id"], attempt_number, error)
        final = get_job(job["id"])
        send_alert(final)


def run_forever() -> None:
    init_db()
    logger.info("Worker started. Polling every %.1fs. Handlers: %s",
                POLL_INTERVAL, ", ".join(HANDLERS.keys()))
    try:
        while True:
            if not process_one_job():
                time.sleep(POLL_INTERVAL)
    except KeyboardInterrupt:
        logger.info("Worker stopped.")


if __name__ == "__main__":
    run_forever()
