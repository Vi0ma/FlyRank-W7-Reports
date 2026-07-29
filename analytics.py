"""
Analytics data — a mock SaaS dataset that our reports aggregate over.

Schema (deliberately small but realistic):
    users     (id, email, country, signup_date)
    products  (id, name, category, price)
    orders    (id, user_id, product_id, quantity, total, created_at)

The DB is seeded once on first startup with deterministic mock data
(fixed random seed) so every developer sees the same numbers when
running the demo. Reports then hit this DB with plain SQL.

Why plain SQL and not an ORM?
    - The assignment is about SQL aggregation. Writing it by hand keeps
      that visible: you can read the GROUP BY, the JOIN, the SUM.
    - An ORM would hide exactly what we want to see.
"""

import random
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path


# Module-level path so tests can override it.
DB_PATH = Path("data/analytics.db")


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id          TEXT PRIMARY KEY,
    email       TEXT NOT NULL,
    country     TEXT NOT NULL,
    signup_date TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS products (
    id       TEXT PRIMARY KEY,
    name     TEXT NOT NULL,
    category TEXT NOT NULL,
    price    REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS orders (
    id         TEXT PRIMARY KEY,
    user_id    TEXT NOT NULL,
    product_id TEXT NOT NULL,
    quantity   INTEGER NOT NULL,
    total      REAL NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id)    REFERENCES users(id),
    FOREIGN KEY (product_id) REFERENCES products(id)
);

CREATE INDEX IF NOT EXISTS idx_orders_created ON orders(created_at);
CREATE INDEX IF NOT EXISTS idx_orders_product ON orders(product_id);
CREATE INDEX IF NOT EXISTS idx_orders_user    ON orders(user_id);
"""


# ---------------------------------------------------------------------------
# Connection helper
# ---------------------------------------------------------------------------
@contextmanager
def _connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Seed
# ---------------------------------------------------------------------------
def init_and_seed(force: bool = False, seed: int = 42) -> None:
    """Create the schema and seed mock data. Skips seeding if data is already there."""
    with _connect() as conn:
        conn.executescript(SCHEMA)

        already_seeded = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] > 0
        if already_seeded and not force:
            return

        if force:
            conn.executescript("DELETE FROM orders; DELETE FROM products; DELETE FROM users;")

        rng = random.Random(seed)

        # --- Users -----------------------------------------------------
        countries = ["MA", "FR", "US", "UK", "DE", "ES", "SN", "CI"]
        first_names = ["alice", "bob", "chloe", "david", "elena", "farid",
                       "gina", "hakim", "iris", "jamil", "kenza", "louis"]
        users = []
        now = datetime.now(timezone.utc)
        for _ in range(200):
            uid = str(uuid.uuid4())
            name = rng.choice(first_names) + str(rng.randint(1, 999))
            country = rng.choice(countries)
            days_ago = rng.randint(0, 365)
            signup = (now - timedelta(days=days_ago)).isoformat()
            users.append((uid, f"{name}@example.com", country, signup))
        conn.executemany("INSERT INTO users VALUES (?, ?, ?, ?)", users)

        # --- Products --------------------------------------------------
        product_catalogue = [
            ("Pro Plan (Monthly)",      "Subscription",  29.99),
            ("Pro Plan (Yearly)",       "Subscription", 299.00),
            ("Team Plan (Monthly)",     "Subscription",  99.00),
            ("Team Plan (Yearly)",      "Subscription", 990.00),
            ("Enterprise Plan",         "Subscription", 4999.00),
            ("Consulting Hour",         "Services",     150.00),
            ("Setup Package",           "Services",     500.00),
            ("Migration Package",       "Services",    1200.00),
            ("Custom Integration",      "Services",    2500.00),
            ("Training Session",        "Services",     300.00),
            ("Priority Support",        "Add-on",        49.00),
            ("Extra Storage (100 GB)",  "Add-on",        15.00),
        ]
        products = [(str(uuid.uuid4()), n, c, p) for n, c, p in product_catalogue]
        conn.executemany("INSERT INTO products VALUES (?, ?, ?, ?)", products)

        # --- Orders (biased toward the last 90 days, more recent = more) ----
        user_ids       = [u[0] for u in users]
        product_lookup = [(p[0], p[3]) for p in products]  # (id, price)
        orders = []
        for _ in range(800):
            uid       = rng.choice(user_ids)
            pid, price = rng.choice(product_lookup)
            qty       = rng.choices([1, 2, 3, 5, 10], weights=[70, 15, 8, 4, 3])[0]
            total     = round(price * qty, 2)
            # betavariate(2, 5) skews toward 0 → more recent orders
            days_ago  = int(rng.betavariate(2, 5) * 90)
            created   = (now - timedelta(days=days_ago,
                                         hours=rng.randint(0, 23),
                                         minutes=rng.randint(0, 59))).isoformat()
            orders.append((str(uuid.uuid4()), uid, pid, qty, total, created))
        conn.executemany("INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?)", orders)
        conn.commit()


# ---------------------------------------------------------------------------
# Aggregation queries — these are what the report renders.
# Each takes optional start_date / end_date (ISO strings) to filter by range.
# ---------------------------------------------------------------------------
def _date_filter(prefix: str, start_date: str | None, end_date: str | None):
    """Build the WHERE fragments + params for an optional date range."""
    where = ""
    params: list = []
    if start_date:
        where += f" AND {prefix}.created_at >= ?"
        params.append(start_date)
    if end_date:
        where += f" AND {prefix}.created_at <= ?"
        params.append(end_date)
    return where, params


def overview_stats(start_date: str | None = None, end_date: str | None = None) -> dict:
    """Top-line numbers: orders, revenue, active users, total users."""
    with _connect() as conn:
        where, params = _date_filter("o", start_date, end_date)
        totals = conn.execute(f"""
            SELECT COUNT(*) AS orders,
                   COALESCE(SUM(total), 0) AS revenue,
                   COUNT(DISTINCT user_id) AS active_users
            FROM orders o
            WHERE 1=1 {where}
        """, params).fetchone()

        total_users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]

        return {
            "orders":       totals["orders"],
            "revenue":      round(totals["revenue"], 2),
            "active_users": totals["active_users"],
            "total_users":  total_users,
        }


def revenue_by_category(start_date=None, end_date=None) -> list[dict]:
    with _connect() as conn:
        where, params = _date_filter("o", start_date, end_date)
        rows = conn.execute(f"""
            SELECT p.category,
                   SUM(o.total) AS revenue,
                   COUNT(*)     AS orders
            FROM orders   o
            JOIN products p ON o.product_id = p.id
            WHERE 1=1 {where}
            GROUP BY p.category
            ORDER BY revenue DESC
        """, params).fetchall()
        return [dict(r) for r in rows]


def top_products(limit: int = 10, start_date=None, end_date=None) -> list[dict]:
    with _connect() as conn:
        where, params = _date_filter("o", start_date, end_date)
        rows = conn.execute(f"""
            SELECT p.name,
                   p.category,
                   SUM(o.total)    AS revenue,
                   SUM(o.quantity) AS units
            FROM orders   o
            JOIN products p ON o.product_id = p.id
            WHERE 1=1 {where}
            GROUP BY p.id
            ORDER BY revenue DESC
            LIMIT ?
        """, params + [limit]).fetchall()
        return [dict(r) for r in rows]


def revenue_by_country(limit: int = 5, start_date=None, end_date=None) -> list[dict]:
    with _connect() as conn:
        where, params = _date_filter("o", start_date, end_date)
        rows = conn.execute(f"""
            SELECT u.country,
                   SUM(o.total) AS revenue,
                   COUNT(*)     AS orders
            FROM orders o
            JOIN users  u ON o.user_id = u.id
            WHERE 1=1 {where}
            GROUP BY u.country
            ORDER BY revenue DESC
            LIMIT ?
        """, params + [limit]).fetchall()
        return [dict(r) for r in rows]


def daily_revenue(start_date=None, end_date=None) -> list[dict]:
    with _connect() as conn:
        where, params = _date_filter("orders", start_date, end_date)
        rows = conn.execute(f"""
            SELECT DATE(created_at) AS day,
                   SUM(total)       AS revenue,
                   COUNT(*)         AS orders
            FROM orders
            WHERE 1=1 {where}
            GROUP BY DATE(created_at)
            ORDER BY day ASC
        """, params).fetchall()
        return [dict(r) for r in rows]
