"""Pure aggregation, comparison, formatting, and safe CSV export helpers."""

from __future__ import annotations

import csv
import io
from collections import defaultdict
from collections.abc import Sequence
from datetime import date, timedelta
from typing import Literal

from sales_dashboard.models import (
    ComparisonMetrics,
    DailyRevenue,
    FilterParams,
    MetricDelta,
    Order,
    PeriodMetrics,
    TopProduct,
)

_CURRENCY_SYMBOLS: dict[str, str] = {
    "USD": "$",
    "EUR": "€",
    "GBP": "£",
    "BRL": "R$ ",
}

_FORMULA_PREFIXES: tuple[str, ...] = ("=", "+", "-", "@", "\t", "\r")
_DAILY_SERIES_MAX_DAYS = 45


def filter_orders(orders: Sequence[Order], filters: FilterParams) -> list[Order]:
    """Return orders matching the inclusive date range, categories, and channels."""
    category_set = frozenset(filters.categories)
    channel_set = frozenset(filters.channels)
    return [
        order
        for order in orders
        if filters.start_date <= order.order_date <= filters.end_date
        and (not category_set or order.category in category_set)
        and (not channel_set or order.channel in channel_set)
    ]


def previous_period(start_date: date, end_date: date) -> tuple[date, date]:
    """Return an equal-length window ending the day before start_date."""
    if start_date > end_date:
        raise ValueError(f"start_date ({start_date}) must not be after end_date ({end_date})")
    window_days = (end_date - start_date).days + 1
    prev_end = start_date - timedelta(days=1)
    prev_start = prev_end - timedelta(days=window_days - 1)
    return prev_start, prev_end


def compute_period_metrics(orders: Sequence[Order]) -> PeriodMetrics:
    """Aggregate KPIs for a single window.

    Revenue, order count, and average order value include completed orders only.
    Returns count and returned value include returned orders only.
    """
    revenue_cents = 0
    orders_count = 0
    returns_count = 0
    returned_cents = 0

    for order in orders:
        if order.status == "completed":
            revenue_cents += order.total_cents
            orders_count += 1
        elif order.status == "returned":
            returned_cents += order.total_cents
            returns_count += 1

    aov_cents = round(revenue_cents / orders_count) if orders_count > 0 else 0
    return PeriodMetrics(
        revenue_cents=revenue_cents,
        orders_count=orders_count,
        aov_cents=aov_cents,
        returns_count=returns_count,
        returned_cents=returned_cents,
    )


def _make_delta(current: int, previous: int) -> MetricDelta:
    """Build a MetricDelta with pct_change expressed as percentage points."""
    diff = current - previous
    pct_change = None if previous == 0 else (diff / previous) * 100.0
    return MetricDelta(
        current=current,
        previous=previous,
        diff=diff,
        pct_change=pct_change,
    )


def compute_comparison(orders: Sequence[Order], filters: FilterParams) -> ComparisonMetrics:
    """Compare filtered KPIs against the immediately preceding equal-length window."""
    prev_start, prev_end = previous_period(filters.start_date, filters.end_date)
    prev_filters = FilterParams(
        start_date=prev_start,
        end_date=prev_end,
        categories=filters.categories,
        channels=filters.channels,
    )
    current = compute_period_metrics(filter_orders(orders, filters))
    previous = compute_period_metrics(filter_orders(orders, prev_filters))

    return ComparisonMetrics(
        revenue=_make_delta(current.revenue_cents, previous.revenue_cents),
        orders=_make_delta(current.orders_count, previous.orders_count),
        aov=_make_delta(current.aov_cents, previous.aov_cents),
        returns_count=_make_delta(current.returns_count, previous.returns_count),
        returned_cents=_make_delta(current.returned_cents, previous.returned_cents),
    )


def compute_revenue_series(
    orders: Sequence[Order],
    start_date: date,
    end_date: date,
) -> tuple[list[DailyRevenue], Literal["Daily", "Weekly"]]:
    """Aggregate completed revenue across start_date..end_date, filling missing buckets with zero.

    Uses daily buckets for periods up to 45 days and Monday-aligned weekly buckets beyond 45 days.
    """
    if start_date > end_date:
        raise ValueError(f"start_date ({start_date}) must not be after end_date ({end_date})")

    window_days = (end_date - start_date).days + 1
    use_weekly = window_days > _DAILY_SERIES_MAX_DAYS
    granularity: Literal["Daily", "Weekly"] = "Weekly" if use_weekly else "Daily"

    totals: dict[date, list[int]] = {}
    if use_weekly:
        cursor = start_date - timedelta(days=start_date.weekday())
        last_bucket = end_date - timedelta(days=end_date.weekday())
        step = timedelta(days=7)
    else:
        cursor = start_date
        last_bucket = end_date
        step = timedelta(days=1)

    while cursor <= last_bucket:
        totals[cursor] = [0, 0]
        cursor += step

    for order in orders:
        if order.status != "completed":
            continue
        if not (start_date <= order.order_date <= end_date):
            continue
        bucket_date = (
            order.order_date - timedelta(days=order.order_date.weekday())
            if use_weekly
            else order.order_date
        )
        totals[bucket_date][0] += order.total_cents
        totals[bucket_date][1] += 1

    series = [
        DailyRevenue(
            order_date=bucket_date,
            revenue_cents=values[0],
            orders_count=values[1],
        )
        for bucket_date, values in sorted(totals.items())
    ]
    return series, granularity


def compute_top_products(orders: Sequence[Order], limit: int = 10) -> list[TopProduct]:
    """Rank completed orders by revenue descending, then product name ascending."""
    if limit <= 0:
        return []

    totals: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])
    for order in orders:
        if order.status != "completed":
            continue
        bucket = totals[(order.product, order.category)]
        bucket[0] += order.total_cents
        bucket[1] += order.quantity

    ranked = [
        TopProduct(
            product=product,
            category=category,
            revenue_cents=values[0],
            units_sold=values[1],
        )
        for (product, category), values in totals.items()
    ]
    ranked.sort(key=lambda item: (-item.revenue_cents, item.product, item.category))
    return ranked[:limit]


def format_money(cents: int, currency_code: str = "USD") -> str:
    """Format integer cents with a currency symbol or code without float arithmetic."""
    code = currency_code.upper()
    sign = "-" if cents < 0 else ""
    whole, remainder = divmod(abs(cents), 100)
    amount = f"{whole:,}.{remainder:02d}"
    symbol = _CURRENCY_SYMBOLS.get(code)
    if symbol is not None:
        return f"{sign}{symbol}{amount}"
    return f"{sign}{code} {amount}"


def sanitize_csv_cell(value: str) -> str:
    """Neutralize spreadsheet formula prefixes by prepending a single quote."""
    if value.startswith(_FORMULA_PREFIXES):
        return "'" + value
    return value


def _format_decimal_cents(cents: int) -> str:
    """Format integer cents as a plain dot-decimal string for CSV export."""
    sign = "-" if cents < 0 else ""
    whole, remainder = divmod(abs(cents), 100)
    return f"{sign}{whole}.{remainder:02d}"


def orders_to_csv_bytes(orders: Sequence[Order], currency_code: str = "USD") -> bytes:
    """Serialize orders to UTF-8 CSV bytes with formula-injection protection."""
    code = sanitize_csv_cell(currency_code.upper())
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(
        [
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
    )
    for order in orders:
        writer.writerow(
            [
                sanitize_csv_cell(order.order_id),
                order.order_date.isoformat(),
                sanitize_csv_cell(order.product),
                sanitize_csv_cell(order.category),
                sanitize_csv_cell(order.channel),
                order.quantity,
                _format_decimal_cents(order.unit_price_cents),
                _format_decimal_cents(order.total_cents),
                sanitize_csv_cell(order.status),
                code,
            ]
        )
    return buffer.getvalue().encode("utf-8")
