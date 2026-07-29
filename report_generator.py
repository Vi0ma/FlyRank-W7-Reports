"""
PDF report generator.

Assembles a multi-page sales report from analytics data:
  - Overview: total revenue, orders, active users
  - Bar chart: revenue by product category
  - Table: top 10 products
  - Table: top 5 countries
  - Line chart: daily revenue trend

Design choices:
  - reportlab for the PDF (pure Python, no system deps).
  - matplotlib for charts (rendered as PNGs and embedded — reportlab
    can't draw complex charts natively).
  - matplotlib uses the "Agg" backend so it doesn't try to open a
    display, which would crash on a headless server.
"""

import io
from datetime import datetime, timezone
from pathlib import Path

# IMPORTANT: set the non-interactive backend BEFORE importing pyplot.
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from reportlab.lib import colors  # noqa: E402
from reportlab.lib.pagesizes import A4  # noqa: E402
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle  # noqa: E402
from reportlab.lib.units import cm  # noqa: E402
from reportlab.platypus import (  # noqa: E402
    Image, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
)

import analytics


REPORTS_DIR = Path("data/reports")

# Brand-ish accent colour used across chart bars and table headers.
ACCENT = "#4a7ba8"


# ---------------------------------------------------------------------------
# Chart helpers — return PNG bytes ready to embed
# ---------------------------------------------------------------------------
def _bar_chart_png(data: list[dict], key_x: str, key_y: str, title: str) -> bytes:
    fig, ax = plt.subplots(figsize=(6, 3.5))
    labels = [str(d[key_x]) for d in data]
    values = [d[key_y] for d in data]
    ax.bar(labels, values, color=ACCENT)
    ax.set_title(title)
    ax.set_ylabel(key_y.title())
    ax.grid(axis="y", alpha=0.3)
    ax.set_axisbelow(True)
    plt.xticks(rotation=25, ha="right")
    plt.tight_layout()

    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=150)
    plt.close(fig)
    return buf.getvalue()


def _line_chart_png(data: list[dict], key_x: str, key_y: str, title: str) -> bytes:
    fig, ax = plt.subplots(figsize=(6, 3.5))
    labels = [d[key_x] for d in data]
    values = [d[key_y] for d in data]
    ax.plot(range(len(labels)), values, marker="o", markersize=3,
            linewidth=1.5, color=ACCENT)
    ax.fill_between(range(len(labels)), values, alpha=0.15, color=ACCENT)
    ax.set_title(title)
    ax.set_ylabel(key_y.title())
    ax.grid(alpha=0.3)
    ax.set_axisbelow(True)
    # Only show ~10 x-axis labels no matter how many data points there are.
    step = max(1, len(labels) // 10)
    ax.set_xticks(range(0, len(labels), step))
    ax.set_xticklabels([labels[i] for i in range(0, len(labels), step)],
                       rotation=45, ha="right")
    plt.tight_layout()

    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=150)
    plt.close(fig)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Table style used across every data table in the report
# ---------------------------------------------------------------------------
def _table_style() -> TableStyle:
    return TableStyle([
        # Header row
        ("FONTNAME",   (0, 0), (-1, 0),  "Helvetica-Bold"),
        ("BACKGROUND", (0, 0), (-1, 0),  colors.HexColor(ACCENT)),
        ("TEXTCOLOR",  (0, 0), (-1, 0),  colors.white),
        # Body
        ("FONTNAME",   (0, 1), (-1, -1), "Helvetica"),
        ("FONTSIZE",   (0, 0), (-1, -1), 10),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING",    (0, 0), (-1, -1), 6),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1),
            [colors.white, colors.HexColor("#f7f7f7")]),
        ("LINEBELOW",  (0, 0), (-1, -1), 0.5, colors.HexColor("#dddddd")),
        # Right-align numeric columns (assume 2nd column onward are numbers-ish)
        ("ALIGN",      (1, 1), (-1, -1), "RIGHT"),
    ])


# ---------------------------------------------------------------------------
# Main entry point — this is what the worker calls
# ---------------------------------------------------------------------------
def generate_sales_report(report_id: str, params: dict | None = None) -> dict:
    """Build the PDF and write it to disk. Returns metadata about the artifact.

    The return value is what gets stored in job.result — deliberately small
    (path + size + filename), not the file bytes. "Store and link, don't
    pass 20 MB around."
    """
    params = params or {}
    start_date = params.get("start_date")
    end_date = params.get("end_date")

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    output_path = REPORTS_DIR / f"{report_id}.pdf"

    # ---- Gather data ---------------------------------------------------
    overview     = analytics.overview_stats(start_date, end_date)
    by_category  = analytics.revenue_by_category(start_date, end_date)
    top_prod     = analytics.top_products(10, start_date, end_date)
    by_country   = analytics.revenue_by_country(5, start_date, end_date)
    daily        = analytics.daily_revenue(start_date, end_date)

    # ---- Build the PDF -------------------------------------------------
    doc = SimpleDocTemplate(
        str(output_path),
        pagesize=A4,
        leftMargin=2 * cm, rightMargin=2 * cm,
        topMargin=2 * cm,  bottomMargin=2 * cm,
        title=f"Sales Report {report_id}",
        author="FlyRank Reports",
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle("title", parent=styles["Title"],
                                 fontSize=22, spaceAfter=12)
    h2_style    = ParagraphStyle("h2",    parent=styles["Heading2"],
                                 fontSize=14, spaceBefore=14, spaceAfter=6)
    small_style = ParagraphStyle("small", parent=styles["Normal"],
                                 fontSize=9, textColor=colors.grey)

    story = []

    # --- Header -------------------------------------------------------
    story.append(Paragraph("Sales Report", title_style))
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    range_str = f"{start_date or 'all time'} → {end_date or 'now'}"
    story.append(Paragraph(
        f"Generated {now} · Range: {range_str} · Report ID: <b>{report_id[:8]}</b>",
        small_style,
    ))
    story.append(Spacer(1, 16))

    # --- Overview -----------------------------------------------------
    story.append(Paragraph("Overview", h2_style))
    overview_rows = [
        ["Total Revenue",              f"${overview['revenue']:,.2f}"],
        ["Total Orders",               f"{overview['orders']:,}"],
        ["Active Users (with an order)", f"{overview['active_users']:,}"],
        ["Total Users",                f"{overview['total_users']:,}"],
    ]
    overview_table = Table(overview_rows, colWidths=[9 * cm, 6 * cm])
    overview_table.setStyle(TableStyle([
        ("FONTNAME",     (0, 0), (-1, -1), "Helvetica"),
        ("FONTSIZE",     (0, 0), (-1, -1), 11),
        ("BOTTOMPADDING",(0, 0), (-1, -1), 6),
        ("TOPPADDING",   (0, 0), (-1, -1), 6),
        ("BACKGROUND",   (0, 0), (0, -1),  colors.HexColor("#f0f0f0")),
        ("LINEBELOW",    (0, 0), (-1, -1), 0.5, colors.HexColor("#dddddd")),
        ("ALIGN",        (1, 0), (1, -1),  "RIGHT"),
    ]))
    story.append(overview_table)

    # --- Revenue by category -----------------------------------------
    story.append(Paragraph("Revenue by Category", h2_style))
    if by_category:
        chart = _bar_chart_png(by_category, "category", "revenue",
                               "Revenue by Product Category")
        story.append(Image(io.BytesIO(chart), width=15 * cm, height=8 * cm))
        rows = [["Category", "Revenue", "Orders"]] + [
            [r["category"], f"${r['revenue']:,.2f}", str(r["orders"])]
            for r in by_category
        ]
        t = Table(rows, colWidths=[6 * cm, 5 * cm, 4 * cm])
        t.setStyle(_table_style())
        story.append(t)
    else:
        story.append(Paragraph("<i>No data in this range.</i>", styles["BodyText"]))

    story.append(PageBreak())

    # --- Top 10 products ---------------------------------------------
    story.append(Paragraph("Top 10 Products by Revenue", h2_style))
    if top_prod:
        rows = [["#", "Product", "Category", "Units", "Revenue"]] + [
            [str(i + 1), r["name"], r["category"], str(r["units"]),
             f"${r['revenue']:,.2f}"]
            for i, r in enumerate(top_prod)
        ]
        t = Table(rows, colWidths=[1 * cm, 6 * cm, 3.5 * cm, 2 * cm, 3.5 * cm])
        t.setStyle(_table_style())
        story.append(t)
    else:
        story.append(Paragraph("<i>No data in this range.</i>", styles["BodyText"]))

    story.append(Spacer(1, 18))

    # --- Top 5 countries ---------------------------------------------
    story.append(Paragraph("Top 5 Countries by Revenue", h2_style))
    if by_country:
        rows = [["Country", "Revenue", "Orders"]] + [
            [r["country"], f"${r['revenue']:,.2f}", str(r["orders"])]
            for r in by_country
        ]
        t = Table(rows, colWidths=[4 * cm, 5 * cm, 4 * cm])
        t.setStyle(_table_style())
        story.append(t)
    else:
        story.append(Paragraph("<i>No data in this range.</i>", styles["BodyText"]))

    story.append(PageBreak())

    # --- Daily revenue trend -----------------------------------------
    story.append(Paragraph("Daily Revenue Trend", h2_style))
    if daily:
        chart = _line_chart_png(daily, "day", "revenue", "Daily Revenue")
        story.append(Image(io.BytesIO(chart), width=15 * cm, height=8 * cm))
    else:
        story.append(Paragraph("<i>No data in this range.</i>", styles["BodyText"]))

    doc.build(story)

    # ---- Artifact metadata --------------------------------------------
    size = output_path.stat().st_size
    return {
        "file_path":  str(output_path),
        "filename":   output_path.name,
        "size_bytes": size,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
