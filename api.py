"""
FastAPI app for the reports service.

Endpoints:
  POST /reports                       → 202 with report_id + status_url
  GET  /reports/{id}                  → status; download_url when completed
  GET  /reports/{id}/download         → serves the actual PDF (artifact)
  GET  /reports                       → list recent reports
  GET  /health                        → liveness

Key artifact-handling decision:
  The generated PDF stays on disk. The API never returns file bytes in
  JSON — it returns a download URL. That's what "store and link, don't
  pass 20 MB around" means. The download endpoint streams the file with
  proper Content-Type so browsers open/save it correctly.
"""

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, status
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

import analytics
from job_store import enqueue, get_job, init_db, list_jobs


REPORTS_DIR = Path("data/reports")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # On startup: make sure both DBs exist and the analytics one is seeded.
    init_db()
    analytics.init_and_seed()
    yield


app = FastAPI(
    title="FlyRank W7 — Reports",
    description=(
        "Generate sales reports as background jobs.\n\n"
        "POST /reports returns 202 immediately. Poll GET /reports/{id} "
        "until status is 'completed', then GET /reports/{id}/download."
    ),
    version="1.0.0",
    lifespan=lifespan,
)


class ReportRequest(BaseModel):
    type: str = "sales_report"
    start_date: str | None = None  # ISO date string, e.g. "2026-06-01"
    end_date:   str | None = None


@app.get("/health", tags=["meta"])
def health():
    return {"status": "ok"}


@app.post("/reports", status_code=status.HTTP_202_ACCEPTED, tags=["reports"])
def create_report(
    body: ReportRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    """Enqueue a report. Returns 202 immediately with a report_id."""
    if body.type != "sales_report":
        raise HTTPException(400, f"Unknown report type: {body.type!r}")

    payload = {
        "type":       body.type,
        "start_date": body.start_date,
        "end_date":   body.end_date,
    }
    job = enqueue(payload=payload, idempotency_key=idempotency_key)

    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED,
        content={
            "report_id":   job["id"],
            "status":      job["status"],
            "status_url":  f"/reports/{job['id']}",
        },
    )


@app.get("/reports/{report_id}", tags=["reports"])
def read_report(report_id: str):
    """Return the current status of a report. `download_url` appears when done."""
    job = get_job(report_id)
    if not job:
        raise HTTPException(404, f"Report {report_id} not found")

    response = {
        "report_id":  job["id"],
        "status":     job["status"],
        "created_at": job["created_at"],
        "updated_at": job["updated_at"],
        "attempts":   job["attempts"],
    }
    if job["status"] == "completed":
        response["download_url"]    = f"/reports/{report_id}/download"
        response["file_size_bytes"] = job["result"].get("size_bytes")
        response["filename"]        = job["result"].get("filename")
    elif job["status"] == "failed":
        response["error"] = job["error"]
    return response


@app.get("/reports/{report_id}/download", tags=["reports"])
def download_report(report_id: str):
    """Serve the generated PDF."""
    job = get_job(report_id)
    if not job:
        raise HTTPException(404, f"Report {report_id} not found")
    if job["status"] != "completed":
        raise HTTPException(
            409, f"Report {report_id} is not ready (status: {job['status']})"
        )

    file_path = REPORTS_DIR / f"{report_id}.pdf"
    if not file_path.exists():
        # The DB says completed but the file is gone — this shouldn't happen.
        # Surface it clearly rather than silently returning nothing.
        raise HTTPException(500, "Report file missing on disk")

    return FileResponse(
        path=str(file_path),
        media_type="application/pdf",
        filename=f"sales_report_{report_id[:8]}.pdf",
    )


@app.get("/reports", tags=["reports"])
def read_reports(limit: int = 50):
    """List the most recent report jobs (newest first)."""
    return list_jobs(limit=limit)
