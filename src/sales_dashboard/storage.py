"""SQLite persistence adapter with insert-only idempotent order imports."""

from __future__ import annotations

import sqlite3
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal, cast

from sales_dashboard.models import CleanResult, ImportSummary, Order, OrderStatus, RejectedRow

MAX_RAW_DATA_CHARS = 500
MAX_STORED_REJECTED_ROWS = 1000

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS imports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filename TEXT NOT NULL,
    imported_at TEXT NOT NULL,
    inserted_count INTEGER NOT NULL,
    skipped_duplicate_count INTEGER NOT NULL,
    rejected_count INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY,
    order_date TEXT NOT NULL,
    product TEXT NOT NULL,
    category TEXT NOT NULL,
    channel TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    unit_price_cents INTEGER NOT NULL CHECK (unit_price_cents >= 0),
    total_cents INTEGER NOT NULL CHECK (total_cents >= 0),
    status TEXT NOT NULL CHECK (status IN ('completed', 'returned')),
    import_id INTEGER NOT NULL REFERENCES imports(id)
);

CREATE TABLE IF NOT EXISTS rejected_rows (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    import_id INTEGER NOT NULL REFERENCES imports(id),
    row_number INTEGER NOT NULL,
    raw_data TEXT NOT NULL,
    reason TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_orders_date ON orders(order_date);
CREATE INDEX IF NOT EXISTS idx_orders_cat_chan ON orders(category, channel);
CREATE INDEX IF NOT EXISTS idx_rejected_import ON rejected_rows(import_id);
"""


def connect(db_path: Path) -> sqlite3.Connection:
    """Open SQLite with foreign keys enabled, creating parent directories if needed."""
    if str(db_path) != ":memory:":
        db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    """Create tables and indexes if they do not already exist."""
    conn.executescript(_SCHEMA_SQL)


def import_orders(conn: sqlite3.Connection, filename: str, result: CleanResult) -> ImportSummary:
    """Persist valid orders (insert-only by order_id) and capped rejected rows in one txn."""
    imported_at = datetime.now(UTC).isoformat()
    total_rejected = len(result.rejected_rows)

    with conn:
        cursor = conn.execute(
            """
            INSERT INTO imports (
                filename, imported_at, inserted_count, skipped_duplicate_count, rejected_count
            )
            VALUES (?, ?, 0, 0, ?)
            """,
            (filename, imported_at, total_rejected),
        )
        import_id = int(cursor.lastrowid or 0)

        changes_before = conn.total_changes
        for order in result.valid_orders:
            conn.execute(
                """
                INSERT INTO orders (
                    order_id, order_date, product, category, channel,
                    quantity, unit_price_cents, total_cents, status, import_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(order_id) DO NOTHING
                """,
                (
                    order.order_id,
                    order.order_date.isoformat(),
                    order.product,
                    order.category,
                    order.channel,
                    order.quantity,
                    order.unit_price_cents,
                    order.total_cents,
                    order.status,
                    import_id,
                ),
            )
        inserted_count = conn.total_changes - changes_before
        skipped_duplicate_count = len(result.valid_orders) - inserted_count

        conn.execute(
            """
            UPDATE imports
            SET inserted_count = ?, skipped_duplicate_count = ?
            WHERE id = ?
            """,
            (inserted_count, skipped_duplicate_count, import_id),
        )

        rows_to_store = result.rejected_rows[:MAX_STORED_REJECTED_ROWS]
        if rows_to_store:
            conn.executemany(
                """
                INSERT INTO rejected_rows (import_id, row_number, raw_data, reason)
                VALUES (?, ?, ?, ?)
                """,
                [
                    (import_id, row.row_number, row.raw_data[:MAX_RAW_DATA_CHARS], row.reason)
                    for row in rows_to_store
                ],
            )

    return ImportSummary(
        import_id=import_id,
        filename=filename,
        inserted_count=inserted_count,
        skipped_duplicate_count=skipped_duplicate_count,
        rejected_count=total_rejected,
    )


def load_orders(conn: sqlite3.Connection) -> list[Order]:
    """Load all stored orders ordered by order_date and order_id."""
    rows = conn.execute(
        """
        SELECT
            order_id, order_date, product, category, channel,
            quantity, unit_price_cents, total_cents, status
        FROM orders
        ORDER BY order_date ASC, order_id ASC
        """
    ).fetchall()
    return [
        Order(
            order_id=str(row["order_id"]),
            order_date=date.fromisoformat(str(row["order_date"])),
            product=str(row["product"]),
            category=str(row["category"]),
            channel=str(row["channel"]),
            quantity=int(row["quantity"]),
            unit_price_cents=int(row["unit_price_cents"]),
            total_cents=int(row["total_cents"]),
            status=cast(OrderStatus, cast(Literal["completed", "returned"], str(row["status"]))),
        )
        for row in rows
    ]


def load_rejected_rows(
    conn: sqlite3.Connection,
    import_id: int | None = None,
    limit: int = 200,
) -> list[RejectedRow]:
    """Load rejected rows, optionally scoped to a single import batch."""
    if import_id is not None:
        rows = conn.execute(
            """
            SELECT row_number, raw_data, reason
            FROM rejected_rows
            WHERE import_id = ?
            ORDER BY id ASC
            LIMIT ?
            """,
            (import_id, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT row_number, raw_data, reason
            FROM rejected_rows
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [
        RejectedRow(
            row_number=int(row["row_number"]),
            raw_data=str(row["raw_data"]),
            reason=str(row["reason"]),
        )
        for row in rows
    ]


def load_latest_import(conn: sqlite3.Connection) -> ImportSummary | None:
    """Return the most recent import batch summary, or None if no imports exist."""
    row = conn.execute(
        """
        SELECT id, filename, inserted_count, skipped_duplicate_count, rejected_count
        FROM imports
        ORDER BY id DESC
        LIMIT 1
        """
    ).fetchone()
    if row is None:
        return None
    return ImportSummary(
        import_id=int(row["id"]),
        filename=str(row["filename"]),
        inserted_count=int(row["inserted_count"]),
        skipped_duplicate_count=int(row["skipped_duplicate_count"]),
        rejected_count=int(row["rejected_count"]),
    )
