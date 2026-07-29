# FlyRank W7 — Reports

Generate PDF sales reports as background jobs. The API accepts a request and returns **`202 Accepted`** immediately; a worker builds the PDF (SQL queries + charts + tables); the client polls a status endpoint; when the report is ready, they hit a download URL to fetch the file.

Built as Week 7 of the FlyRank backend internship — combines everything from the last few weeks in one demoable feature: **SQL aggregation** (analytics queries), **artifact handling** (store the PDF on disk, return a link — don't pass 20 MB around), and the **queue-worker pattern** from W6.

---

## Why this matters

"Generate a report" is one of the most classic background jobs in software — every SaaS ships it. It's a beautiful teaching case because it forces you to think about three things at once:

1. **Data.** SQL aggregations across joined tables — the queries that turn raw rows into something a human wants to look at.
2. **Rendering.** Turning tabular results into an actual PDF with charts and typography that doesn't look like Excel from 2003.
3. **Delivery.** Never blocking the HTTP request on a 20-second file generation, and never shoving megabytes into a JSON body.

---

## Architecture

```
                          POST /reports
                           (returns 202)
                                │
                                ▼
                        ┌───────────────┐        ┌──────────────────┐
                        │   API         │───────▶│  jobs.db         │
                        │  (api.py)     │        │  (job queue)     │
                        └───────────────┘        └──────────────────┘
                                ▲                        ▲
   GET /reports/{id}            │                        │ poll + claim
   GET /reports/{id}/download   │                        │
                                │                ┌───────┴──────────┐
                                │                │   Worker         │
                                │                │  (worker.py)     │
                                │                └───────┬──────────┘
                                │                        │
                                │      ┌─────────────────┴──────────┐
                                │      │                            │
                                │      ▼                            ▼
                                │ ┌─────────────────┐   ┌────────────────────┐
                                │ │ analytics.db    │   │  data/reports/     │
                                │ │ (SQL queries)   │   │  {report_id}.pdf   │
                                │ └─────────────────┘   └────────────────────┘
                                │                            │
                                └────────────────────────────┘
                                     download_url points here
```

Three processes, two SQLite files, one PDF on disk per report. The API stays fast forever; the worker does the slow work; the file system holds the artifacts.

---

## Endpoints

| Method | Path | Status | Purpose |
|---|---|---|---|
| `GET`  | `/health` | 200 | Liveness check |
| `POST` | `/reports` | **202** | Enqueue a report. Optional `Idempotency-Key` header, optional `start_date` / `end_date` filters. Returns `report_id` + `status_url`. |
| `GET`  | `/reports/{id}` | 200 / 404 | Return job status. When `status = completed`, response includes `download_url` and `file_size_bytes`. |
| `GET`  | `/reports/{id}/download` | 200 / 404 / 409 | Serves the PDF. 409 if the report isn't ready yet. |
| `GET`  | `/reports` | 200 | List recent reports (newest first). |

### Sample flow

```powershell
# 1. Kick off a report
curl -X POST http://127.0.0.1:8000/reports `
  -H "Content-Type: application/json" `
  -H "Idempotency-Key: my-first-report" `
  -d '{\"type\":\"sales_report\"}'
# → 202 { "report_id": "abc-123", "status": "queued", "status_url": "/reports/abc-123" }

# 2. Poll status
curl http://127.0.0.1:8000/reports/abc-123
# → { "status": "completed", "download_url": "/reports/abc-123/download", ... }

# 3. Download the PDF
curl -o report.pdf http://127.0.0.1:8000/reports/abc-123/download
```

---

## What's in the report

The PDF is a multi-page sales report built from a seeded SaaS-style dataset (users × products × orders). Each section is backed by a specific SQL aggregation:

| Section | SQL that powers it |
|---|---|
| Overview (revenue, orders, active users) | `COUNT` and `SUM` on `orders`, `COUNT DISTINCT user_id` |
| Revenue by category (bar chart + table) | `JOIN` orders + products, `GROUP BY category` |
| Top 10 products | `JOIN` + `GROUP BY product`, `ORDER BY SUM(total) DESC LIMIT 10` |
| Top 5 countries | `JOIN` orders + users, `GROUP BY country` |
| Daily revenue trend (line chart) | `GROUP BY DATE(created_at)` |

A rendered example lives in **[`data/reports/sample_report.pdf`](data/reports/sample_report.pdf)** so you can see what the output looks like without running anything.

---

## Project structure

```
FlyRank-W7-Reports/
├── README.md
├── requirements.txt
├── .gitignore
│
├── api.py                  # FastAPI: POST /reports (202), status, download
├── worker.py               # Background worker: dispatches by job type
├── scheduler.py            # STRETCH: cron-like daily scheduler
│
├── analytics.py            # SQL schema, seed data, aggregation queries
├── report_generator.py     # PDF assembly (reportlab + matplotlib charts)
├── job_store.py            # SQLite job store (same as W6)
├── alerts.py               # Permanent-failure alerts (log + optional webhook)
│
├── smoke_test.py           # End-to-end tests, no server needed
│
└── data/
    ├── .gitkeep
    └── reports/
        ├── .gitkeep
        └── sample_report.pdf   # Committed example — a real generated PDF
```

Every file has one job. `analytics.py` handles data, `report_generator.py` handles rendering, `job_store.py` handles the queue, `api.py` handles HTTP, `worker.py` handles processing. Keeping these separate is what makes it easy to add new report types later (or replace the PDF renderer with an HTML one, or move the queue from SQLite to Redis).

---

## Artifact handling — the "don't pass 20 MB around" rule

Every PDF lives on disk at `data/reports/{report_id}.pdf`. When the job finishes, the worker stores a small dict in `job.result`:

```json
{
  "file_path": "data/reports/abc-123.pdf",
  "filename":  "abc-123.pdf",
  "size_bytes": 125873,
  "generated_at": "2026-07-29T15:44:13.437697+00:00"
}
```

The API never returns bytes in JSON. `GET /reports/{id}` returns a **URL** to the download endpoint; only `GET /reports/{id}/download` actually streams the file, using FastAPI's `FileResponse` (proper `Content-Type: application/pdf` and `Content-Disposition` for a browser filename). This scales trivially — reports could be 5 KB or 5 MB and the API responses stay the same size.

In production you'd replace disk storage with S3 (or R2, or MinIO) and return a signed download URL instead. Same shape, same code contract, different storage backend.

---

## Setup (Windows / PowerShell)

```powershell
# 1. Clone
git clone https://github.com/Vi0ma/FlyRank-W7-Reports.git
cd FlyRank-W7-Reports

# 2. Virtualenv + install
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

On macOS / Linux, replace `.\.venv\Scripts\Activate.ps1` with `source .venv/bin/activate`.

---

## Run it

Three terminals. All with the virtualenv activated.

**Terminal 1 — the API:**
```powershell
uvicorn api:app --reload
# → http://127.0.0.1:8000, Swagger UI at /docs
```

**Terminal 2 — the worker:**
```powershell
python worker.py
# → polls every 1s, generates PDFs as jobs arrive
```

**Terminal 3 (optional, stretch) — the scheduler:**
```powershell
python scheduler.py
# → enqueues one daily report at 00:00 UTC, safe against restarts (idempotency)
```

On first startup, `analytics.py` seeds the DB with 200 users, 12 products, and 800 orders spread over the last 90 days (deterministic — same numbers every time). Then you can generate reports against it.

---

## Smoke test

```powershell
python smoke_test.py
```

Runs against a throwaway temp folder, no server needed. Validates:

```
=== Test 1: SQL aggregations ===
  ✓ overview: 800 orders, $1,130,391.63 revenue, 198 active users
  ✓ revenue by category: 3 rows
  ✓ top products: top revenue = $514,897.00
  ✓ top countries: 5 rows
  ✓ daily revenue: 68 days of data

=== Test 2: PDF generation ===
  ✓ PDF generated: test-report-123.pdf (125,873 bytes)

=== Test 3: Full pipeline (enqueue → worker → completed) ===
  ✓ enqueued
  ✓ worker completed the job — PDF at ...

=== Test 4: Idempotency (scheduler-safe) ===
  ✓ same key → same report_id
  ✓ different day key → different report_id

✅ All smoke tests passed.
```

---

## Design decisions worth noting

- **Two SQLite databases, not one.** `jobs.db` (queue) and `analytics.db` (business data) live separately. In production those are almost always different services entirely (Redis + Postgres), so keeping them apart from day one prevents future untangling.

- **Handlers are registered in a dict.** `worker.py` has `HANDLERS = {"sales_report": generate_sales_report}`. To add a new job type ("send email", "export CSV") you write the handler and add one line — no changes to the queue, the retry logic, or the alerts.

- **matplotlib Agg backend.** `matplotlib.use("Agg")` runs before `import pyplot`. Without it, matplotlib tries to open a display window and crashes on any headless environment (server, Docker, CI). This is a classic "5-minute bug that costs 2 hours to find" and worth building in from the start.

- **Idempotency key format for the scheduler.** `daily-20260729` — the date is baked into the key. That means even if the scheduler process restarts several times on the same day, the API sees the same key each time and returns the existing job. Exactly one report per day, guaranteed.

- **PDF generation is CPU-bound, not I/O-bound.** matplotlib and reportlab both eat CPU while rendering. If this ever needs to scale, you'd run multiple worker processes (not threads — Python's GIL). The SQLite `BEGIN IMMEDIATE` in `claim_next_job()` already handles the concurrent-claim safety.

- **`sample_report.pdf` is committed.** So reviewers and future-me can see what a real output looks like without setting anything up.

---

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `ALERT_WEBHOOK_URL` | *(unset)* | If set, permanent-failure alerts also POST here (Slack/Discord/custom). |

---

## Internship context

- **Program:** FlyRank Backend Internship
- **Week:** 7 — Report generation as a background job
- **Intern:** Zainab ([@Vi0ma](https://github.com/Vi0ma))
- **Previous work:**
  - [W2 CRUD API](https://github.com/Vi0ma/FlyRank-W2-CRUD-API)
  - [W4 Auth API](https://github.com/Vi0ma/FlyRank-W4-Auth-API)
  - [W5 Web Scraper](https://github.com/Vi0ma/FlyRank-W5-Web-Scraper)
  - [W6 Background Jobs](https://github.com/Vi0ma/FlyRank-W6-Background-Jobs)

---

## Dependencies

- `fastapi` + `uvicorn` — API framework and ASGI server
- `reportlab` — pure-Python PDF generation
- `matplotlib` — chart rendering (embedded as PNGs)
- `requests` — used only by `alerts.py` for the optional webhook

No Celery, no Redis, no external database. Everything runs from a file.
