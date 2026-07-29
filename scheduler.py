"""
Simple cron-like scheduler — the stretch goal from the assignment.

Enqueues a daily sales report at a target time (default: 00:00 UTC).
Runs as a separate process alongside the API and worker.

Why not APScheduler / Celery beat?
    Those are great libraries but hide the mechanics. This scheduler
    is 40 lines of Python you can read top-to-bottom. Once you
    understand it, swapping in a library is trivial.

Idempotency matters here more than anywhere else:
    A scheduler is likely to be restarted or briefly overlap with an
    old instance. We use an idempotency key like `daily-20260729` so
    that even if the scheduler triggers twice on the same day, only
    one job is enqueued.
"""

import logging
import time
from datetime import datetime, timedelta, timezone

from job_store import enqueue, init_db


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("scheduler")


CHECK_INTERVAL_SECONDS = 60  # how often the loop wakes up to check the clock


def _next_run(hour: int, minute: int) -> datetime:
    """Return the next UTC datetime at hour:minute (today if still ahead, else tomorrow)."""
    now = datetime.now(timezone.utc)
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return target


def run_forever(hour: int = 0, minute: int = 0) -> None:
    """Loop forever, enqueuing one report per day at hour:minute UTC."""
    init_db()
    next_target = _next_run(hour, minute)
    logger.info("Scheduler started. Next daily report at %s UTC.",
                next_target.isoformat())

    try:
        while True:
            now = datetime.now(timezone.utc)

            if now >= next_target:
                # Idempotency key ensures at most one enqueue per calendar day
                # even if the scheduler crashes and restarts mid-tick.
                idem_key = f"daily-{next_target.strftime('%Y%m%d')}"
                job = enqueue(
                    payload={"type": "sales_report",
                             "start_date": None, "end_date": None},
                    idempotency_key=idem_key,
                )
                logger.info("Enqueued daily report: id=%s (idem=%s)",
                            job["id"], idem_key)

                next_target = _next_run(hour, minute)
                logger.info("Next daily report at %s UTC.",
                            next_target.isoformat())

            time.sleep(CHECK_INTERVAL_SECONDS)

    except KeyboardInterrupt:
        logger.info("Scheduler stopped.")


if __name__ == "__main__":
    # Default: run at 00:00 UTC daily. Change these to any hour/minute you want.
    run_forever(hour=0, minute=0)
