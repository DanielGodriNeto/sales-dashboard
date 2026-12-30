"""Immutable domain models shared across cleaning, storage, metrics, and UI."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Literal

OrderStatus = Literal["completed", "returned"]


@dataclass(frozen=True, slots=True)
class Order:
    """Validated order record stored in integer cents."""

    order_id: str
    order_date: date
    product: str
    category: str
    channel: str
    quantity: int
    unit_price_cents: int
    total_cents: int
    status: OrderStatus


@dataclass(frozen=True, slots=True)
class RejectedRow:
    """Row rejected during CSV cleaning with its 1-based file line number."""

    row_number: int
    raw_data: str
    reason: str


@dataclass(frozen=True, slots=True)
class CleanResult:
    """Output of CSV validation and normalization."""

    valid_orders: tuple[Order, ...]
    rejected_rows: tuple[RejectedRow, ...]


@dataclass(frozen=True, slots=True)
class ImportSummary:
    """Counts recorded for a single CSV import batch."""

    import_id: int
    filename: str
    inserted_count: int
    skipped_duplicate_count: int
    rejected_count: int


@dataclass(frozen=True, slots=True)
class FilterParams:
    """Active dashboard filter selection."""

    start_date: date
    end_date: date
    categories: tuple[str, ...]
    channels: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PeriodMetrics:
    """Aggregate KPIs for a single time window."""

    revenue_cents: int
    orders_count: int
    aov_cents: int
    returns_count: int
    returned_cents: int


@dataclass(frozen=True, slots=True)
class MetricDelta:
    """Comparison of a metric against the preceding period."""

    current: int
    previous: int
    diff: int
    pct_change: float | None


@dataclass(frozen=True, slots=True)
class ComparisonMetrics:
    """Period-over-period comparisons for all dashboard KPIs."""

    revenue: MetricDelta
    orders: MetricDelta
    aov: MetricDelta
    returns_count: MetricDelta
    returned_cents: MetricDelta


@dataclass(frozen=True, slots=True)
class DailyRevenue:
    """Completed revenue and order count aggregated by calendar day."""

    order_date: date
    revenue_cents: int
    orders_count: int


@dataclass(frozen=True, slots=True)
class TopProduct:
    """Completed revenue and unit count aggregated by product."""

    product: str
    category: str
    revenue_cents: int
    units_sold: int
