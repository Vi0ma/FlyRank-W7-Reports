"""
End-to-end smoke test for the reports service.

Runs against a throwaway temp folder — no server, no external services.
Validates:

  1. SQL aggregation queries return sensible data
  2. PDF generation actually produces a valid PDF on disk
  3. Full pipeline: enqueue → worker runs it → completed with file metadata
  4. Idempotency: same key → same report_id (matters for the scheduler)
"""

import shutil
import tempfile
from pathlib import Path

import alerts
import analytics
import job_store
import report_generator
import worker


def _setup_temp() -> str:
    """Point every module's data path at a fresh temp folder."""
    tmp = tempfile.mkdtemp()
    job_store.DB_PATH = Path(tmp) / "test_jobs.db"
    analytics.DB_PATH = Path(tmp) / "test_analytics.db"
    report_generator.REPORTS_DIR = Path(tmp) / "reports"
    alerts.ALERTS_LOG_PATH = Path(tmp) / "alerts.log"
    job_store.init_db()
    analytics.init_and_seed(seed=42)
    return tmp


def test_analytics_queries():
    print("=== Test 1: SQL aggregations ===")
    tmp = _setup_temp()
    try:
        overview = analytics.overview_stats()
        assert overview["orders"] > 0, overview
        assert overview["revenue"] > 0, overview
        print(f"  ✓ overview: {overview['orders']} orders, "
              f"${overview['revenue']:,.2f} revenue, "
              f"{overview['active_users']} active users")

        by_cat = analytics.revenue_by_category()
        assert len(by_cat) > 0
        assert {"category", "revenue", "orders"}.issubset(by_cat[0].keys())
        print(f"  ✓ revenue by category: {len(by_cat)} rows")

        top = analytics.top_products(limit=5)
        assert len(top) == 5
        print(f"  ✓ top products: top revenue = ${top[0]['revenue']:,.2f}")

        countries = analytics.revenue_by_country(limit=5)
        assert len(countries) <= 5
        print(f"  ✓ top countries: {len(countries)} rows")

        daily = analytics.daily_revenue()
        assert len(daily) > 0
        print(f"  ✓ daily revenue: {len(daily)} days of data")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_pdf_generation():
    print("\n=== Test 2: PDF generation ===")
    tmp = _setup_temp()
    try:
        result = report_generator.generate_sales_report(
            report_id="test-report-123", params={}
        )
        path = Path(result["file_path"])
        assert path.exists(), f"PDF not created at {path}"
        assert result["size_bytes"] > 5000, \
            f"PDF suspiciously small: {result['size_bytes']} bytes"

        # Confirm it's a real PDF (starts with the magic bytes %PDF-)
        header = path.read_bytes()[:5]
        assert header == b"%PDF-", f"Not a valid PDF (header={header!r})"
        print(f"  ✓ PDF generated: {result['filename']} "
              f"({result['size_bytes']:,} bytes)")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_full_pipeline():
    print("\n=== Test 3: Full pipeline (enqueue → worker → completed) ===")
    tmp = _setup_temp()
    try:
        job = job_store.enqueue(payload={"type": "sales_report"})
        assert job["status"] == "queued"
        print(f"  ✓ enqueued: id={job['id'][:8]}… status={job['status']}")

        worked = worker.process_one_job()
        assert worked

        final = job_store.get_job(job["id"])
        assert final["status"] == "completed", final
        assert "file_path" in final["result"]
        assert Path(final["result"]["file_path"]).exists()
        print(f"  ✓ worker completed the job — "
              f"PDF at {final['result']['file_path']}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_idempotency():
    print("\n=== Test 4: Idempotency (scheduler-safe) ===")
    tmp = _setup_temp()
    try:
        j1 = job_store.enqueue(payload={"type": "sales_report"},
                               idempotency_key="daily-20260729")
        j2 = job_store.enqueue(payload={"type": "sales_report"},
                               idempotency_key="daily-20260729")
        assert j1["id"] == j2["id"], f"Expected same job, got {j1['id']} vs {j2['id']}"
        print(f"  ✓ same key → same report_id: {j1['id'][:8]}…")

        j3 = job_store.enqueue(payload={"type": "sales_report"},
                               idempotency_key="daily-20260730")
        assert j3["id"] != j1["id"]
        print("  ✓ different day key → different report_id")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    test_analytics_queries()
    test_pdf_generation()
    test_full_pipeline()
    test_idempotency()
    print("\n✅ All smoke tests passed.")


if __name__ == "__main__":
    main()
