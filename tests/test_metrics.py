"""Tests for pure metric aggregations, comparisons, formatting, and CSV export."""

from __future__ import annotations

import csv
import io
from datetime import date

import pytest

from sales_dashboard.metrics import (
    compute_comparison,
    compute_period_metrics,
    compute_revenue_series,
    compute_top_products,
    filter_orders,
    format_money,
    orders_to_csv_bytes,
    previous_period,
    sanitize_csv_cell,
)
from sales_dashboard.models import FilterParams, Order, OrderStatus


def _order(
    order_id: str,
    order_date: date,
    product: str = "Widget",
    category: str = "Hardware",
    channel: str = "Online",
    quantity: int = 1,
    unit_price_cents: int = 1000,
    status: OrderStatus = "completed",
) -> Order:
    return Order(
        order_id=order_id,
        order_date=order_date,
        product=product,
        category=category,
        channel=channel,
        quantity=quantity,
        unit_price_cents=unit_price_cents,
        total_cents=quantity * unit_price_cents,
        status=status,
    )


def _two_period_orders() -> list[Order]:
    return [
        # Previous period: 2026-01-01 to 2026-01-07
        _order("P1", date(2026, 1, 2), "Alpha", "Books", "Online", 2, 1000, "completed"),
        _order("P2", date(2026, 1, 5), "Beta", "Books", "Store", 1, 2000, "completed"),
        _order("P3", date(2026, 1, 6), "Gamma", "Games", "Online", 1, 1500, "returned"),
        # Current period: 2026-01-08 to 2026-01-14
        _order("C1", date(2026, 1, 8), "Alpha", "Books", "Online", 3, 1000, "completed"),
        _order("C2", date(2026, 1, 10), "Beta", "Books", "Online", 1, 3000, "completed"),
        _order("C3", date(2026, 1, 10), "Delta", "Games", "Store", 2, 500, "completed"),
        _order("C4", date(2026, 1, 12), "Alpha", "Books", "Online", 1, 1000, "returned"),
        _order("C5", date(2026, 1, 13), "Gamma", "Games", "Online", 1, 500, "returned"),
    ]


def test_previous_period_equal_length_and_single_day() -> None:
    assert previous_period(date(2026, 1, 8), date(2026, 1, 14)) == (
        date(2026, 1, 1),
        date(2026, 1, 7),
    )
    assert previous_period(date(2026, 3, 1), date(2026, 3, 1)) == (
        date(2026, 2, 28),
        date(2026, 2, 28),
    )


def test_previous_period_rejects_inverted_range() -> None:
    with pytest.raises(ValueError, match="must not be after"):
        previous_period(date(2026, 1, 10), date(2026, 1, 9))


def test_filter_orders_by_date_category_and_channel() -> None:
    orders = _two_period_orders()
    filters = FilterParams(
        start_date=date(2026, 1, 8),
        end_date=date(2026, 1, 14),
        categories=("Books",),
        channels=("Online",),
    )
    matched = filter_orders(orders, filters)
    assert [order.order_id for order in matched] == ["C1", "C2", "C4"]


def test_compute_period_metrics_and_comparison_hand_calculated() -> None:
    orders = _two_period_orders()
    filters = FilterParams(
        start_date=date(2026, 1, 8),
        end_date=date(2026, 1, 14),
        categories=(),
        channels=(),
    )
    comp = compute_comparison(orders, filters)

    # Current completed: C1 (3000) + C2 (3000) + C3 (1000) = 7000 across 3 orders -> AOV 2333
    # Previous completed: P1 (2000) + P2 (2000) = 4000 across 2 orders -> AOV 2000
    assert comp.revenue.current == 7000
    assert comp.revenue.previous == 4000
    assert comp.revenue.diff == 3000
    assert comp.revenue.pct_change == pytest.approx(75.0)

    assert comp.orders.current == 3
    assert comp.orders.previous == 2
    assert comp.orders.diff == 1
    assert comp.orders.pct_change == pytest.approx(50.0)

    assert comp.aov.current == 2333
    assert comp.aov.previous == 2000
    assert comp.aov.diff == 333
    assert comp.aov.pct_change == pytest.approx(16.65)

    # Current returned: C4 (1000) + C5 (500) = 1500 (2 orders)
    # Previous returned: P3 (1500) (1 order)
    assert comp.returns_count.current == 2
    assert comp.returns_count.previous == 1
    assert comp.returns_count.diff == 1
    assert comp.returns_count.pct_change == pytest.approx(100.0)

    assert comp.returned_cents.current == 1500
    assert comp.returned_cents.previous == 1500
    assert comp.returned_cents.diff == 0
    assert comp.returned_cents.pct_change == pytest.approx(0.0)


def test_empty_slice_returns_zeros_and_none_pct_change() -> None:
    empty_metrics = compute_period_metrics([])
    assert empty_metrics.revenue_cents == 0
    assert empty_metrics.orders_count == 0
    assert empty_metrics.aov_cents == 0
    assert empty_metrics.returns_count == 0
    assert empty_metrics.returned_cents == 0

    filters = FilterParams(
        start_date=date(2026, 2, 1),
        end_date=date(2026, 2, 7),
        categories=(),
        channels=(),
    )
    comp = compute_comparison(_two_period_orders(), filters)
    assert comp.revenue.pct_change is None
    assert comp.orders.pct_change is None
    assert comp.aov.pct_change is None
    assert comp.returns_count.pct_change is None
    assert comp.returned_cents.pct_change is None


def test_revenue_series_and_top_products_match_completed_kpi_sum() -> None:
    orders = filter_orders(
        _two_period_orders(),
        FilterParams(date(2026, 1, 8), date(2026, 1, 14), (), ()),
    )
    kpis = compute_period_metrics(orders)
    series, granularity = compute_revenue_series(orders, date(2026, 1, 8), date(2026, 1, 14))
    top = compute_top_products(orders)

    assert granularity == "Daily"
    assert sum(day.revenue_cents for day in series) == kpis.revenue_cents
    assert sum(item.revenue_cents for item in top) == kpis.revenue_cents
    assert [(d.order_date, d.revenue_cents, d.orders_count) for d in series if d.orders_count] == [
        (date(2026, 1, 8), 3000, 1),
        (date(2026, 1, 10), 4000, 2),
    ]
    # Tie-break: Alpha (3000) before Beta (3000), then Delta (1000).
    assert [(p.product, p.revenue_cents, p.units_sold) for p in top] == [
        ("Alpha", 3000, 3),
        ("Beta", 3000, 1),
        ("Delta", 1000, 2),
    ]
    assert len(compute_top_products(orders, limit=2)) == 2
    assert compute_top_products(orders, limit=0) == []


@pytest.mark.parametrize(
    ("cents", "currency", "expected"),
    [
        (0, "USD", "$0.00"),
        (123456, "USD", "$1,234.56"),
        (-505, "USD", "-$5.05"),
        (123456, "EUR", "€1,234.56"),
        (995, "GBP", "£9.95"),
        (1000, "BRL", "R$ 10.00"),
        (4500, "CAD", "CAD 45.00"),
        (-4500, "cad", "-CAD 45.00"),
    ],
)
def test_format_money(cents: int, currency: str, expected: str) -> None:
    assert format_money(cents, currency) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("=SUM(A1)", "'=SUM(A1)"),
        ("+1+1", "'+1+1"),
        ("-cmd", "'-cmd"),
        ("@foo", "'@foo"),
        ("\tbar", "'\tbar"),
        ("\rbaz", "'\rbaz"),
        ("Safe Product", "Safe Product"),
    ],
)
def test_sanitize_csv_cell(raw: str, expected: str) -> None:
    assert sanitize_csv_cell(raw) == expected


def test_compute_revenue_series_fills_missing_days_and_matches_total() -> None:
    orders = [
        _order("A", date(2026, 1, 1), quantity=1, unit_price_cents=1000, status="completed"),
        _order("B", date(2026, 1, 4), quantity=2, unit_price_cents=1500, status="completed"),
        _order("C", date(2026, 1, 4), quantity=1, unit_price_cents=500, status="returned"),
    ]
    series, granularity = compute_revenue_series(orders, date(2026, 1, 1), date(2026, 1, 5))

    assert granularity == "Daily"
    assert [(p.order_date, p.revenue_cents, p.orders_count) for p in series] == [
        (date(2026, 1, 1), 1000, 1),
        (date(2026, 1, 2), 0, 0),
        (date(2026, 1, 3), 0, 0),
        (date(2026, 1, 4), 3000, 1),
        (date(2026, 1, 5), 0, 0),
    ]
    assert sum(p.revenue_cents for p in series) == compute_period_metrics(orders).revenue_cents


def test_compute_revenue_series_groups_weekly_over_45_days_and_fills_gaps() -> None:
    # 2026-01-01 is a Thursday; Monday of that week is 2025-12-29.
    # 2026-02-20 is a Friday (51 days inclusive > 45); Monday is 2026-02-16.
    orders = [
        _order("W1", date(2026, 1, 2), quantity=1, unit_price_cents=1200, status="completed"),
        _order("W2", date(2026, 2, 18), quantity=2, unit_price_cents=800, status="completed"),
        _order("W3", date(2026, 1, 15), quantity=1, unit_price_cents=500, status="returned"),
    ]
    series, granularity = compute_revenue_series(orders, date(2026, 1, 1), date(2026, 2, 20))

    assert granularity == "Weekly"
    assert all(p.order_date.weekday() == 0 for p in series)
    assert len(series) == 8
    assert series[0].order_date == date(2025, 12, 29)
    assert series[0].revenue_cents == 1200
    assert series[0].orders_count == 1
    assert all(p.revenue_cents == 0 and p.orders_count == 0 for p in series[1:-1])
    assert series[-1].order_date == date(2026, 2, 16)
    assert series[-1].revenue_cents == 1600
    assert series[-1].orders_count == 1
    assert sum(p.revenue_cents for p in series) == compute_period_metrics(orders).revenue_cents


def test_compute_revenue_series_boundary_45_days_is_daily_and_rejects_inverted() -> None:
    series, granularity = compute_revenue_series([], date(2026, 1, 1), date(2026, 2, 14))
    assert granularity == "Daily"
    assert len(series) == 45

    with pytest.raises(ValueError, match="must not be after"):
        compute_revenue_series([], date(2026, 2, 1), date(2026, 1, 31))


def test_orders_to_csv_bytes_escapes_formulas_commas_quotes_and_unicode() -> None:
    orders = [
        _order(
            "=ORD-1",
            date(2026, 1, 10),
            product='Café, "Roast" Pro',
            category="+Hot",
            channel="Online",
            quantity=2,
            unit_price_cents=1250,
            status="completed",
        )
    ]
    raw_bytes = orders_to_csv_bytes(orders, "EUR")
    rows = list(csv.reader(io.StringIO(raw_bytes.decode("utf-8"))))

    assert rows[0] == [
        "order_id",
        "order_date",
        "product",
        "category",
        "channel",
        "quantity",
        "unit_price",
        "total",
        "status",
        "currency",
    ]
    assert rows[1] == [
        "'=ORD-1",
        "2026-01-10",
        'Café, "Roast" Pro',
        "'+Hot",
        "Online",
        "2",
        "12.50",
        "25.00",
        "completed",
        "EUR",
    ]
