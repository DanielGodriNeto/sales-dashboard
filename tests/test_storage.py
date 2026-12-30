"""Tests for SQLite persistence, insert-only idempotency, and batch isolation."""

from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path

import pytest

from sales_dashboard.models import CleanResult, Order, OrderStatus, RejectedRow
from sales_dashboard.storage import (
    MAX_RAW_DATA_CHARS,
    MAX_STORED_REJECTED_ROWS,
    connect,
    import_orders,
    init_schema,
    load_latest_import,
    load_orders,
    load_rejected_rows,
)


def _make_order(order_id: str, status: OrderStatus = "completed") -> Order:
    return Order(
        order_id=order_id,
        order_date=date(2026, 3, 1),
        product="Mug",
        category="Kitchen",
        channel="Online",
        quantity=2,
        unit_price_cents=1500,
        total_cents=3000,
        status=status,
    )


def test_import_orders_is_insert_only_idempotent() -> None:
    conn = connect(Path(":memory:"))
    init_schema(conn)

    first_batch = CleanResult(
        valid_orders=(_make_order("ORD-1", "completed"), _make_order("ORD-2", "completed")),
        rejected_rows=(RejectedRow(row_number=4, raw_data="bad", reason="bad row"),),
    )
    summary1 = import_orders(conn, "batch1.csv", first_batch)
    assert summary1.inserted_count == 2
    assert summary1.skipped_duplicate_count == 0
    assert summary1.rejected_count == 1

    # Re-importing the same IDs (even with changed status) preserves original records.
    second_batch = CleanResult(
        valid_orders=(_make_order("ORD-1", "returned"), _make_order("ORD-3", "completed")),
        rejected_rows=(),
    )
    summary2 = import_orders(conn, "batch2.csv", second_batch)
    assert summary2.inserted_count == 1
    assert summary2.skipped_duplicate_count == 1
    assert summary2.rejected_count == 0

    orders = {order.order_id: order for order in load_orders(conn)}
    assert set(orders) == {"ORD-1", "ORD-2", "ORD-3"}
    assert orders["ORD-1"].status == "completed"

    latest = load_latest_import(conn)
    assert latest == summary2
    conn.close()


def test_load_rejected_rows_isolates_batches() -> None:
    conn = connect(Path(":memory:"))
    init_schema(conn)

    s1 = import_orders(
        conn,
        "a.csv",
        CleanResult(
            valid_orders=(),
            rejected_rows=(RejectedRow(row_number=2, raw_data="row-a", reason="err-a"),),
        ),
    )
    s2 = import_orders(
        conn,
        "b.csv",
        CleanResult(
            valid_orders=(),
            rejected_rows=(RejectedRow(row_number=3, raw_data="row-b", reason="err-b"),),
        ),
    )

    assert load_rejected_rows(conn, import_id=s1.import_id) == [
        RejectedRow(row_number=2, raw_data="row-a", reason="err-a")
    ]
    assert load_rejected_rows(conn, import_id=s2.import_id) == [
        RejectedRow(row_number=3, raw_data="row-b", reason="err-b")
    ]
    conn.close()


def test_rejected_rows_cap_preserves_exact_total_count() -> None:
    conn = connect(Path(":memory:"))
    init_schema(conn)

    oversized_raw = "x" * (MAX_RAW_DATA_CHARS + 50)
    many_bad = tuple(
        RejectedRow(row_number=i + 2, raw_data=oversized_raw, reason="bad")
        for i in range(MAX_STORED_REJECTED_ROWS + 25)
    )
    summary = import_orders(
        conn,
        "huge_bad.csv",
        CleanResult(valid_orders=(), rejected_rows=many_bad),
    )
    assert summary.rejected_count == MAX_STORED_REJECTED_ROWS + 25

    stored = load_rejected_rows(
        conn, import_id=summary.import_id, limit=MAX_STORED_REJECTED_ROWS + 100
    )
    assert len(stored) == MAX_STORED_REJECTED_ROWS
    assert len(stored[0].raw_data) == MAX_RAW_DATA_CHARS
    conn.close()


def test_connect_creates_parent_directory(tmp_path: Path) -> None:
    db_file = tmp_path / "nested" / "dir" / "sales.db"
    conn = connect(db_file)
    init_schema(conn)
    assert db_file.exists()
    assert load_latest_import(conn) is None
    conn.close()


def test_import_orders_rolls_back_on_integrity_error() -> None:
    conn = connect(Path(":memory:"))
    init_schema(conn)

    invalid_order = Order(
        order_id="ORD-BAD",
        order_date=date(2026, 3, 1),
        product="Mug",
        category="Kitchen",
        channel="Online",
        quantity=0,
        unit_price_cents=1500,
        total_cents=0,
        status="completed",
    )
    batch = CleanResult(
        valid_orders=(_make_order("ORD-OK"), invalid_order),
        rejected_rows=(RejectedRow(row_number=3, raw_data="bad", reason="bad row"),),
    )

    with pytest.raises(sqlite3.IntegrityError):
        import_orders(conn, "broken.csv", batch)

    assert load_latest_import(conn) is None
    assert load_orders(conn) == []
    assert load_rejected_rows(conn) == []
    conn.close()
