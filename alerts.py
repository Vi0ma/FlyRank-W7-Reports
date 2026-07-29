"""
Alerts on permanent job failure. Same as W6.

Two channels:
  - Local: append to data/alerts.log (always on).
  - Remote: POST to ALERT_WEBHOOK_URL if env var is set (Slack/Discord/custom).
"""

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

import requests


ALERTS_LOG_PATH = Path("data/alerts.log")
WEBHOOK_URL = os.getenv("ALERT_WEBHOOK_URL")

logger = logging.getLogger(__name__)


def send_alert(job: dict) -> None:
    ALERTS_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)

    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "job_id":    job.get("id"),
        "attempts":  job.get("attempts"),
        "error":     job.get("error"),
        "payload":   job.get("payload"),
    }

    with open(ALERTS_LOG_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    logger.error(
        "ALERT: report job %s permanently failed after %s attempts: %s",
        job.get("id"), job.get("attempts"), job.get("error"),
    )

    if WEBHOOK_URL:
        try:
            requests.post(
                WEBHOOK_URL,
                json={
                    "text": (
                        f"🚨 Report job {job.get('id')} failed permanently after "
                        f"{job.get('attempts')} attempts: {job.get('error')}"
                    ),
                    **entry,
                },
                timeout=5,
            )
        except Exception as e:  # noqa: BLE001
            logger.warning("Failed to post alert to webhook: %s", e)
