"""Thin Streamlit dashboard for cleaning, storing, and analyzing order CSV exports."""

from __future__ import annotations

import hashlib
import sqlite3
from collections import Counter
from collections.abc import Sequence
from datetime import date, timedelta

import altair as alt
import pandas as pd
import streamlit as st

from sales_dashboard.cleaning import (
    REQUIRED_COLUMNS,
    CsvFormatError,
    clean_orders_csv,
    decode_upload_bytes,
)
from sales_dashboard.config import AppConfig, load_config
from sales_dashboard.demo import generate_demo_csv
from sales_dashboard.metrics import (
    compute_comparison,
    compute_revenue_series,
    compute_top_products,
    filter_orders,
    format_money,
    orders_to_csv_bytes,
    previous_period,
)
from sales_dashboard.models import (
    ComparisonMetrics,
    FilterParams,
    ImportSummary,
    MetricDelta,
    Order,
    RejectedRow,
)
from sales_dashboard.storage import (
    MAX_STORED_REJECTED_ROWS,
    connect,
    import_orders,
    init_schema,
    load_latest_import,
    load_orders,
    load_rejected_rows,
)

_ACCENT_COLOR = "#1F513B"
_GRID_COLOR = "#E2DDD4"
_TEXT_COLOR = "#1E2421"
_MAX_DISPLAYED_REJECTED_ROWS = 200
_DEFAULT_WINDOW_DAYS = 30
_NUMBER_FORMATS: dict[str, str] = {
    "USD": "$%.2f",
    "EUR": "€%.2f",
    "GBP": "£%.2f",
    "BRL": "R$ %.2f",
}

_TABULAR_CSS = """
<style>
[data-testid="stMetricValue"],
[data-testid="stMetricDelta"],
[data-testid="stDataFrame"] {
    font-variant-numeric: tabular-nums;
}
[data-testid="stMetric"] {
    background-color: #FFFFFF;
    border: 1px solid #E2DDD4;
    border-radius: 8px;
    padding: 0.9rem 1rem;
}
</style>
"""


def _format_delta(delta: MetricDelta) -> str | None:
    """Format period-over-period percentage change for st.metric."""
    if delta.pct_change is None:
        return None
    return f"{delta.pct_change:+.1f}%"


def _delta_help(delta: MetricDelta, formatter: str, currency_code: str) -> str:
    """Build concise help text describing the prior period baseline."""
    if formatter == "money":
        prev_text = format_money(delta.previous, currency_code)
    else:
        prev_text = f"{delta.previous:,}"
    if delta.pct_change is None:
        return f"Previous period: {prev_text} (percentage change N/A)."
    return f"Previous period: {prev_text}."


def _get_imported_hashes() -> set[str]:
    """Return the session-scoped set of already-imported CSV SHA-256 digests."""
    existing = st.session_state.get("imported_hashes")
    if isinstance(existing, set):
        return existing
    hashes: set[str] = set()
    st.session_state["imported_hashes"] = hashes
    return hashes


def _import_csv_bytes(
    conn: sqlite3.Connection,
    filename: str,
    raw_bytes: bytes,
    config: AppConfig,
) -> tuple[ImportSummary | None, str | None, str | None]:
    """Validate, clean, and import uploaded CSV bytes with session-level dedup guard.

    Returns (summary, info_message, error_message).
    """
    digest = hashlib.sha256(raw_bytes).hexdigest()
    imported_hashes = _get_imported_hashes()
    if digest in imported_hashes:
        return None, f"'{filename}' was already imported in this session.", None

    try:
        raw_text = decode_upload_bytes(raw_bytes, max_bytes=config.max_upload_bytes)
        cleaned = clean_orders_csv(
            raw_text,
            currency_code=config.currency_code,
            date_order=config.date_order,
        )
    except CsvFormatError as exc:
        return None, None, str(exc)

    summary = import_orders(conn, filename=filename, result=cleaned)
    imported_hashes.add(digest)
    return summary, None, None


def _import_demo_data(conn: sqlite3.Connection, config: AppConfig) -> ImportSummary:
    """Generate and import deterministic fictional demo orders."""
    raw_text = generate_demo_csv(seed=42, currency_code=config.currency_code)
    cleaned = clean_orders_csv(
        raw_text,
        currency_code=config.currency_code,
        date_order=config.date_order,
    )
    return import_orders(conn, filename="demo_orders.csv", result=cleaned)


def _render_sidebar_import(conn: sqlite3.Connection, config: AppConfig) -> None:
    """Render upload, explicit import button, and demo data button in the sidebar."""
    st.sidebar.header("Import Orders")
    uploaded = st.sidebar.file_uploader(
        "Order CSV file",
        type=["csv"],
        help="Expected columns: " + ", ".join(REQUIRED_COLUMNS),
    )
    import_clicked = st.sidebar.button(
        "Import CSV",
        disabled=uploaded is None,
        width="stretch",
        type="primary",
    )
    if import_clicked and uploaded is not None:
        raw_bytes = uploaded.getvalue()
        summary, info_msg, err_msg = _import_csv_bytes(conn, uploaded.name, raw_bytes, config)
        if err_msg:
            st.sidebar.error(err_msg)
        elif info_msg:
            st.sidebar.info(info_msg)
        elif summary is not None:
            st.sidebar.success(
                f"Imported {summary.inserted_count} new orders "
                f"({summary.skipped_duplicate_count} skipped duplicates, "
                f"{summary.rejected_count} rejected)."
            )

    if st.sidebar.button("Load demo data", width="stretch"):
        summary = _import_demo_data(conn, config)
        st.sidebar.success(
            f"Loaded {summary.inserted_count} fictional demo orders "
            f"({summary.skipped_duplicate_count} skipped duplicates, "
            f"{summary.rejected_count} rejected)."
        )


def _render_sidebar_filters(orders: Sequence[Order]) -> FilterParams:
    """Render date range, category, and channel filters based on stored orders."""
    st.sidebar.divider()
    st.sidebar.header("Filters")

    min_date = min(order.order_date for order in orders)
    max_date = max(order.order_date for order in orders)
    default_start = max(min_date, max_date - timedelta(days=_DEFAULT_WINDOW_DAYS - 1))
    selected_dates = st.sidebar.date_input(
        "Date range",
        value=(default_start, max_date),
        min_value=min_date,
        max_value=max_date,
    )
    if isinstance(selected_dates, tuple) and len(selected_dates) == 2:
        start_date, end_date = selected_dates
    elif isinstance(selected_dates, tuple) and len(selected_dates) == 1:
        start_date = end_date = selected_dates[0]
    elif isinstance(selected_dates, date):
        start_date = end_date = selected_dates
    else:
        start_date, end_date = min_date, max_date

    if start_date > end_date:
        start_date, end_date = end_date, start_date

    all_categories = sorted({order.category for order in orders})
    all_channels = sorted({order.channel for order in orders})

    categories = st.sidebar.multiselect("Category", options=all_categories)
    channels = st.sidebar.multiselect("Channel", options=all_channels)

    return FilterParams(
        start_date=start_date,
        end_date=end_date,
        categories=tuple(categories),
        channels=tuple(channels),
    )


def _render_quality_banner(
    latest_import: ImportSummary | None,
    rejected_rows: Sequence[RejectedRow],
) -> None:
    """Display data-quality summary scoped to the most recent import batch."""
    if latest_import is None:
        return

    parts = [
        f"Latest import **{latest_import.filename}**:",
        f"**{latest_import.inserted_count}** inserted,",
        f"**{latest_import.skipped_duplicate_count}** skipped (already in database),",
        f"**{latest_import.rejected_count}** rejected (invalid or duplicate in file).",
    ]
    message = " ".join(parts)

    if latest_import.rejected_count > 0:
        if latest_import.rejected_count > MAX_STORED_REJECTED_ROWS:
            message += (
                f" Stored up to {MAX_STORED_REJECTED_ROWS:,} rejected rows; "
                f"showing up to {_MAX_DISPLAYED_REJECTED_ROWS:,} below."
            )
        elif latest_import.rejected_count > _MAX_DISPLAYED_REJECTED_ROWS:
            message += f" Showing up to {_MAX_DISPLAYED_REJECTED_ROWS:,} rejected rows below."
        st.warning(message)
        if rejected_rows:
            with st.expander(
                f"Inspect rejected rows from {latest_import.filename} ({len(rejected_rows)} shown)"
            ):
                rej_df = pd.DataFrame(
                    [
                        {
                            "Line": row.row_number,
                            "Reason": row.reason,
                            "Raw Data": row.raw_data,
                        }
                        for row in rejected_rows
                    ]
                )
                st.dataframe(rej_df, hide_index=True, width="stretch")
    else:
        st.info(message)


def _render_kpis(
    comparison: ComparisonMetrics,
    currency_code: str,
    filters: FilterParams,
) -> None:
    """Render the four headline KPI metric cards and compared date ranges."""
    prev_start, prev_end = previous_period(filters.start_date, filters.end_date)
    st.caption(
        f"Comparing {filters.start_date.isoformat()} to {filters.end_date.isoformat()} "
        f"vs {prev_start.isoformat()} to {prev_end.isoformat()}"
    )
    col1, col2, col3, col4 = st.columns(4)

    with col1:
        st.metric(
            label="Revenue",
            value=format_money(comparison.revenue.current, currency_code),
            delta=_format_delta(comparison.revenue),
            help=_delta_help(comparison.revenue, "money", currency_code),
            border=False,
        )
    with col2:
        st.metric(
            label="Orders",
            value=f"{comparison.orders.current:,}",
            delta=_format_delta(comparison.orders),
            help=_delta_help(comparison.orders, "count", currency_code),
            border=False,
        )
    with col3:
        st.metric(
            label="Average Order Value",
            value=format_money(comparison.aov.current, currency_code),
            delta=_format_delta(comparison.aov),
            help=_delta_help(comparison.aov, "money", currency_code),
            border=False,
        )
    with col4:
        st.metric(
            label="Returns",
            value=f"{comparison.returns_count.current:,}",
            delta=_format_delta(comparison.returns_count),
            delta_color="inverse",
            help=_delta_help(comparison.returns_count, "count", currency_code),
            border=False,
        )
        returned_label = format_money(comparison.returned_cents.current, currency_code)
        st.caption(f"Returned value: {returned_label}")


def _build_revenue_chart(
    orders: Sequence[Order],
    currency_code: str,
    start_date: date,
    end_date: date,
) -> tuple[alt.Chart | None, str]:
    """Build daily or weekly completed revenue Altair line chart with accent-colored points."""
    series, granularity = compute_revenue_series(orders, start_date, end_date)
    if all(point.orders_count == 0 for point in series):
        return None, granularity

    date_tooltip_title = "Week of" if granularity == "Weekly" else "Date"
    df = pd.DataFrame(
        [
            {
                "Date": pd.Timestamp(point.order_date),
                "Revenue": point.revenue_cents / 100.0,
                "Orders": point.orders_count,
                "Formatted": format_money(point.revenue_cents, currency_code),
            }
            for point in series
        ]
    )
    chart = (
        alt.Chart(df)
        .mark_line(
            color=_ACCENT_COLOR,
            strokeWidth=2.5,
            point=alt.OverlayMarkDef(
                size=36,
                color=_ACCENT_COLOR,
                fill=_ACCENT_COLOR,
            ),
        )
        .encode(
            x=alt.X(
                "Date:T",
                title=None,
                axis=alt.Axis(grid=False, labelColor=_TEXT_COLOR, format="%b %d"),
            ),
            y=alt.Y(
                "Revenue:Q",
                title=f"Revenue ({currency_code})",
                axis=alt.Axis(
                    gridColor=_GRID_COLOR,
                    labelColor=_TEXT_COLOR,
                    titleColor=_TEXT_COLOR,
                ),
            ),
            tooltip=[
                alt.Tooltip("Date:T", title=date_tooltip_title, format="%Y-%m-%d"),
                alt.Tooltip("Formatted:N", title="Revenue"),
                alt.Tooltip("Orders:Q", title="Completed orders"),
            ],
        )
        .properties(height=280)
        .configure_view(strokeWidth=0)
    )
    return chart, granularity


def _render_revenue_chart(
    orders: Sequence[Order],
    currency_code: str,
    start_date: date,
    end_date: date,
) -> None:
    """Render daily or weekly completed revenue as a clean Altair line chart."""
    chart, granularity = _build_revenue_chart(orders, currency_code, start_date, end_date)
    st.subheader(f"{granularity} Revenue Over Time")
    if chart is None:
        st.caption("No completed orders in the selected period.")
        return
    st.altair_chart(chart, width="stretch")


def _build_top_products_chart(orders: Sequence[Order], currency_code: str) -> alt.Chart | None:
    """Build horizontal Altair bar chart for top completed products by revenue."""
    products = compute_top_products(orders, limit=10)
    if not products:
        return None

    name_counts = Counter(item.product for item in products)
    df = pd.DataFrame(
        [
            {
                "Label": (
                    f"{item.product} ({item.category})"
                    if name_counts[item.product] > 1
                    else item.product
                ),
                "Product": item.product,
                "Category": item.category,
                "Revenue": item.revenue_cents / 100.0,
                "Units": item.units_sold,
                "Formatted": format_money(item.revenue_cents, currency_code),
            }
            for item in products
        ]
    )
    return (
        alt.Chart(df)
        .mark_bar(color=_ACCENT_COLOR, cornerRadiusEnd=3)
        .encode(
            x=alt.X(
                "Revenue:Q",
                title=f"Revenue ({currency_code})",
                axis=alt.Axis(
                    gridColor=_GRID_COLOR,
                    labelColor=_TEXT_COLOR,
                    titleColor=_TEXT_COLOR,
                ),
            ),
            y=alt.Y(
                "Label:N",
                sort="-x",
                title=None,
                axis=alt.Axis(labelColor=_TEXT_COLOR, labelLimit=200),
            ),
            tooltip=[
                alt.Tooltip("Product:N", title="Product"),
                alt.Tooltip("Category:N", title="Category"),
                alt.Tooltip("Formatted:N", title="Revenue"),
                alt.Tooltip("Units:Q", title="Units sold"),
            ],
        )
        .properties(height=280)
        .configure_view(strokeWidth=0)
    )


def _render_top_products_chart(orders: Sequence[Order], currency_code: str) -> None:
    """Render top completed products by revenue as a horizontal Altair bar chart."""
    st.subheader("Top Products")
    chart = _build_top_products_chart(orders, currency_code)
    if chart is None:
        st.caption("No completed product sales in the selected period.")
        return
    st.altair_chart(chart, width="stretch")


def _render_orders_table(orders: Sequence[Order], currency_code: str) -> None:
    """Render the filtered orders table and a formula-safe CSV download button."""
    header_col, action_col = st.columns([3, 1], vertical_alignment="center")
    with header_col:
        st.subheader("Orders")
    with action_col:
        csv_bytes = orders_to_csv_bytes(orders, currency_code=currency_code)
        st.download_button(
            label="Download CSV",
            data=csv_bytes,
            file_name="sales_orders_export.csv",
            mime="text/csv",
            width="stretch",
        )

    st.markdown("<div style='height: 0.75rem;'></div>", unsafe_allow_html=True)

    money_format = _NUMBER_FORMATS.get(currency_code.upper(), f"{currency_code.upper()} %.2f")
    table_df = pd.DataFrame(
        [
            {
                "Order ID": order.order_id,
                "Date": order.order_date.isoformat(),
                "Product": order.product,
                "Category": order.category,
                "Channel": order.channel,
                "Qty": order.quantity,
                "Unit Price": order.unit_price_cents / 100.0,
                "Total": order.total_cents / 100.0,
                "Status": order.status,
            }
            for order in orders
        ]
    )
    st.dataframe(
        table_df,
        hide_index=True,
        width="stretch",
        column_config={
            "Unit Price": st.column_config.NumberColumn("Unit Price", format=money_format),
            "Total": st.column_config.NumberColumn("Total", format=money_format),
        },
    )


def _render_empty_state() -> None:
    """Show onboarding guidance when the database contains no orders."""
    st.markdown(
        "<div style='background-color: #F2EFE9; border-left: 4px solid #1F513B; "
        "border-radius: 4px; padding: 0.9rem 1rem; margin-bottom: 1rem;'>"
        "No orders imported yet. Upload a CSV export in the sidebar and click "
        "<strong>Import CSV</strong>, or click <strong>Load demo data</strong> "
        "to explore with fictional sample orders."
        "</div>",
        unsafe_allow_html=True,
    )
    st.markdown(
        "**Expected CSV columns:** " + ", ".join(f"`{col}`" for col in REQUIRED_COLUMNS) + "\n\n"
        "Invalid rows are never silently dropped. Each rejected row is recorded with its "
        "file line number and reason. Re-importing an existing `order_id` skips the duplicate "
        "and preserves the first valid record."
    )


def main() -> None:
    """Entry point for the Streamlit dashboard application."""
    st.set_page_config(page_title="Sales Dashboard", layout="wide")
    st.markdown(_TABULAR_CSS, unsafe_allow_html=True)

    try:
        config = load_config()
    except ValueError as exc:
        st.title("Sales Dashboard")
        st.error(f"Configuration error: {exc}")
        return

    st.title("Sales Dashboard")
    st.caption(
        f"Track revenue, orders, and returns from your CSV exports "
        f"with automatic error checking ({config.currency_code})."
    )

    try:
        conn = connect(config.db_path)
    except (OSError, sqlite3.Error):
        st.error(
            "Could not open the local database. Check SALES_DASHBOARD_DB_PATH and permissions."
        )
        return

    try:
        with conn:
            init_schema(conn)
        _render_sidebar_import(conn, config)
        all_orders = load_orders(conn)
        latest_import = load_latest_import(conn)
        rejected_rows = (
            load_rejected_rows(
                conn, import_id=latest_import.import_id, limit=_MAX_DISPLAYED_REJECTED_ROWS
            )
            if latest_import is not None and latest_import.rejected_count > 0
            else []
        )
    except sqlite3.Error:
        st.error(
            "A database error occurred while reading or importing orders. "
            "No incomplete changes were saved."
        )
        return
    finally:
        conn.close()

    _render_quality_banner(latest_import, rejected_rows)

    if not all_orders:
        _render_empty_state()
        return

    filters = _render_sidebar_filters(all_orders)
    filtered_orders = filter_orders(all_orders, filters)

    if not filtered_orders:
        st.info("No orders match these filters. Adjust the date range, category, or channel.")
        return

    comparison = compute_comparison(all_orders, filters)
    _render_kpis(comparison, config.currency_code, filters)

    chart_col1, chart_col2 = st.columns(2)
    with chart_col1:
        _render_revenue_chart(
            filtered_orders,
            config.currency_code,
            filters.start_date,
            filters.end_date,
        )
    with chart_col2:
        _render_top_products_chart(filtered_orders, config.currency_code)

    _render_orders_table(filtered_orders, config.currency_code)


if __name__ == "__main__":
    main()
