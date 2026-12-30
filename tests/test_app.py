"""Streamlit UI tests using streamlit.testing.v1.AppTest."""

from __future__ import annotations

import hashlib
from datetime import date, timedelta
from pathlib import Path

import pytest
from streamlit.proto.Metric_pb2 import Metric as MetricProto
from streamlit.testing.v1 import AppTest

from sales_dashboard import app as app_module
from sales_dashboard.app import (
    _ACCENT_COLOR,
    _build_revenue_chart,
    _build_top_products_chart,
    _import_csv_bytes,
)
from sales_dashboard.config import AppConfig
from sales_dashboard.models import CleanResult, Order, RejectedRow
from sales_dashboard.storage import MAX_STORED_REJECTED_ROWS, connect, import_orders, init_schema

APP_PATH = str(Path(__file__).resolve().parent.parent / "src" / "sales_dashboard" / "app.py")


def _click_button(at: AppTest, label: str) -> None:
    matches = [btn for btn in at.button if btn.label == label]
    assert matches, f"Button with label {label!r} not found"
    matches[0].click().run()


def test_empty_state_renders_cleanly(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SALES_DASHBOARD_DB_PATH", str(tmp_path / "test.db"))
    at = AppTest.from_file(APP_PATH, default_timeout=15).run()

    assert not at.exception
    assert len(at.metric) == 0
    assert len(at.info) == 0
    assert any("No orders imported yet" in md.value for md in at.markdown)


def test_load_demo_data_populates_kpis_quality_notice_and_table(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("SALES_DASHBOARD_DB_PATH", str(tmp_path / "test.db"))
    at = AppTest.from_file(APP_PATH, default_timeout=15).run()
    assert not at.exception

    _click_button(at, "Load demo data")
    assert not at.exception

    assert len(at.metric) == 4
    labels = [m.label for m in at.metric]
    assert labels == ["Revenue", "Orders", "Average Order Value", "Returns"]
    assert any(m.delta != "" for m in at.metric)
    assert any("Comparing 2026-03-02 to 2026-03-31 vs" in cap.value for cap in at.caption)
    assert any("Returned value:" in cap.value for cap in at.caption)

    assert any("rejected" in warn.value for warn in at.warning)
    assert len(at.dataframe) >= 1


def test_filter_updates_kpis(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("SALES_DASHBOARD_DB_PATH", str(tmp_path / "test.db"))
    at = AppTest.from_file(APP_PATH, default_timeout=15).run()
    _click_button(at, "Load demo data")
    assert not at.exception

    full_orders_value = int(at.metric[1].value.replace(",", ""))
    assert full_orders_value > 0

    category_widget = next(ms for ms in at.multiselect if ms.label == "Category")
    category_widget.select("Apparel").run()
    assert not at.exception

    filtered_orders_value = int(at.metric[1].value.replace(",", ""))
    assert 0 < filtered_orders_value < full_orders_value


def test_empty_filter_notice_with_disjoint_dates(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("SALES_DASHBOARD_DB_PATH", str(tmp_path / "test.db"))
    at = AppTest.from_file(APP_PATH, default_timeout=15).run()
    _click_button(at, "Load demo data")
    assert not at.exception

    # Force a filter state that yields zero matches via a direct empty-category check:
    # add one synthetic order via storage, then set a category with no rows?
    # AppTest date_input enforces min/max bounds from stored orders, so verify
    # a known empty combo across a single day without orders.
    db_path = tmp_path / "disjoint.db"
    conn = connect(db_path)
    init_schema(conn)
    import_orders(
        conn,
        "seed.csv",
        CleanResult(
            valid_orders=(
                Order(
                    order_id="A1",
                    order_date=date(2026, 1, 1),
                    product="Widget",
                    category="CatA",
                    channel="Online",
                    quantity=1,
                    unit_price_cents=1000,
                    total_cents=1000,
                    status="completed",
                ),
                Order(
                    order_id="B1",
                    order_date=date(2026, 1, 5),
                    product="Gadget",
                    category="CatB",
                    channel="Retail",
                    quantity=1,
                    unit_price_cents=2000,
                    total_cents=2000,
                    status="completed",
                ),
            ),
            rejected_rows=(),
        ),
    )
    conn.close()

    monkeypatch.setenv("SALES_DASHBOARD_DB_PATH", str(db_path))
    at_disjoint = AppTest.from_file(APP_PATH, default_timeout=15).run()
    assert not at_disjoint.exception

    cat_ms = next(ms for ms in at_disjoint.multiselect if ms.label == "Category")
    chan_ms = next(ms for ms in at_disjoint.multiselect if ms.label == "Channel")
    date_widget = at_disjoint.date_input[0]
    date_widget.set_value((date(2026, 1, 1), date(2026, 1, 1) + timedelta(days=1)))
    cat_ms.set_value(["CatA"])
    chan_ms.set_value(["Retail"]).run()

    assert not at_disjoint.exception
    assert len(at_disjoint.metric) == 0
    assert any("No orders match these filters" in info.value for info in at_disjoint.info)


def test_invalid_db_path_shows_error_banner(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # Passing an existing directory as the SQLite database file triggers OperationalError.
    bad_path = tmp_path / "is_a_directory"
    bad_path.mkdir()
    monkeypatch.setenv("SALES_DASHBOARD_DB_PATH", str(bad_path))

    at = AppTest.from_file(APP_PATH, default_timeout=15).run()
    assert not at.exception
    assert len(at.error) >= 1
    assert any("database" in err.value.lower() for err in at.error)


def test_invalid_currency_shows_config_error_banner(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("SALES_DASHBOARD_DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("SALES_DASHBOARD_CURRENCY", "CAD")

    at = AppTest.from_file(APP_PATH, default_timeout=15).run()
    assert not at.exception
    assert len(at.error) >= 1
    assert any("CAD" in err.value for err in at.error)


def test_quality_banner_matches_displayed_rejected_rows_limit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "many_rejected.db"
    conn = connect(db_path)
    init_schema(conn)
    bad_rows = tuple(
        RejectedRow(row_number=i + 2, raw_data="bad", reason="invalid")
        for i in range(MAX_STORED_REJECTED_ROWS + 5)
    )
    import_orders(conn, "many_bad.csv", CleanResult(valid_orders=(), rejected_rows=bad_rows))
    conn.close()

    monkeypatch.setenv("SALES_DASHBOARD_DB_PATH", str(db_path))
    at = AppTest.from_file(APP_PATH, default_timeout=15).run()
    assert not at.exception
    assert any("1,000" in warn.value and "200" in warn.value for warn in at.warning)
    assert any("(200 shown)" in exp.label for exp in at.expander)


def test_returns_metric_uses_inverse_delta_color(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "inverse_delta.db"
    conn = connect(db_path)
    init_schema(conn)
    import_orders(
        conn,
        "returns.csv",
        CleanResult(
            valid_orders=(
                Order(
                    order_id="R-PREV-1",
                    order_date=date(2026, 1, 1),
                    product="Mug",
                    category="Kitchen",
                    channel="Online",
                    quantity=1,
                    unit_price_cents=1000,
                    total_cents=1000,
                    status="returned",
                ),
                Order(
                    order_id="R-CURR-1",
                    order_date=date(2026, 1, 2),
                    product="Mug",
                    category="Kitchen",
                    channel="Online",
                    quantity=1,
                    unit_price_cents=1000,
                    total_cents=1000,
                    status="returned",
                ),
                Order(
                    order_id="R-CURR-2",
                    order_date=date(2026, 1, 2),
                    product="Bowl",
                    category="Kitchen",
                    channel="Online",
                    quantity=1,
                    unit_price_cents=2000,
                    total_cents=2000,
                    status="returned",
                ),
            ),
            rejected_rows=(),
        ),
    )
    conn.close()

    monkeypatch.setenv("SALES_DASHBOARD_DB_PATH", str(db_path))
    at = AppTest.from_file(APP_PATH, default_timeout=15).run()
    assert not at.exception

    at.date_input[0].set_value((date(2026, 1, 2), date(2026, 1, 2))).run()
    assert not at.exception

    returns_metric = at.metric[3]
    assert returns_metric.label == "Returns"
    assert returns_metric.value == "2"
    assert returns_metric.delta == "+100.0%"
    assert returns_metric.proto.direction == MetricProto.UP
    assert returns_metric.proto.color == MetricProto.RED


def test_revenue_chart_uses_theme_accent_for_line_and_points() -> None:
    orders = (
        Order(
            order_id="R1",
            order_date=date(2026, 1, 2),
            product="Ceramic Mug",
            category="Home & Kitchen",
            channel="Online",
            quantity=1,
            unit_price_cents=1200,
            total_cents=1200,
            status="completed",
        ),
    )

    chart, granularity = _build_revenue_chart(orders, "USD", date(2026, 1, 1), date(2026, 1, 3))
    assert granularity == "Daily"
    assert chart is not None

    mark = chart.to_dict()["mark"]
    assert mark["color"] == _ACCENT_COLOR
    assert mark["point"]["color"] == _ACCENT_COLOR
    assert mark["point"]["fill"] == _ACCENT_COLOR


def test_top_products_chart_disambiguates_duplicate_names_across_categories() -> None:
    orders = (
        Order(
            order_id="P1",
            order_date=date(2026, 1, 2),
            product="Gift Box",
            category="Home & Kitchen",
            channel="Online",
            quantity=2,
            unit_price_cents=1500,
            total_cents=3000,
            status="completed",
        ),
        Order(
            order_id="P2",
            order_date=date(2026, 1, 2),
            product="Gift Box",
            category="Pantry",
            channel="Retail",
            quantity=1,
            unit_price_cents=2000,
            total_cents=2000,
            status="completed",
        ),
        Order(
            order_id="P3",
            order_date=date(2026, 1, 2),
            product="Ceramic Mug",
            category="Home & Kitchen",
            channel="Online",
            quantity=1,
            unit_price_cents=1200,
            total_cents=1200,
            status="completed",
        ),
    )

    chart = _build_top_products_chart(orders, currency_code="USD")
    assert chart is not None

    spec = chart.to_dict()
    assert spec["encoding"]["y"]["field"] == "Label"
    tooltip_fields = {item["field"] for item in spec["encoding"]["tooltip"]}
    assert {"Product", "Category"}.issubset(tooltip_fields)

    labels = list(chart.data["Label"])
    assert labels == ["Gift Box (Home & Kitchen)", "Gift Box (Pantry)", "Ceramic Mug"]
    assert len(set(labels)) == 3


def test_import_csv_bytes_records_hash_and_blocks_duplicate_in_session(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    fake_state: dict[str, object] = {}
    monkeypatch.setattr(app_module.st, "session_state", fake_state)

    db_path = tmp_path / "session_dedup.db"
    config = AppConfig(db_path=db_path)
    raw_bytes = (
        b"order_id,order_date,product,category,channel,quantity,unit_price,status\n"
        b"ORD-1,2026-01-10,Mug,Kitchen,Online,2,12.50,completed\n"
    )
    expected_digest = hashlib.sha256(raw_bytes).hexdigest()

    conn = connect(db_path)
    try:
        init_schema(conn)
        summary, info_msg, err_msg = _import_csv_bytes(conn, "orders.csv", raw_bytes, config)
        assert summary is not None
        assert summary.inserted_count == 1
        assert info_msg is None
        assert err_msg is None
        assert fake_state["imported_hashes"] == {expected_digest}

        def _unexpected_call(*args: object, **kwargs: object) -> None:
            raise AssertionError("import_orders must not run on duplicate session hash")

        monkeypatch.setattr(app_module, "import_orders", _unexpected_call)
        dup_summary, dup_info, dup_err = _import_csv_bytes(conn, "orders.csv", raw_bytes, config)
        assert dup_summary is None
        assert dup_info is not None
        assert "already imported" in dup_info
        assert dup_err is None
    finally:
        conn.close()


def test_import_csv_bytes_format_error_does_not_record_hash(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    fake_state: dict[str, object] = {}
    monkeypatch.setattr(app_module.st, "session_state", fake_state)

    db_path = tmp_path / "bad_format.db"
    config = AppConfig(db_path=db_path)
    bad_bytes = b"wrong_col1,wrong_col2\nfoo,bar\n"

    conn = connect(db_path)
    try:
        init_schema(conn)
        summary, info_msg, err_msg = _import_csv_bytes(conn, "bad.csv", bad_bytes, config)
        assert summary is None
        assert info_msg is None
        assert err_msg is not None
        assert "missing required columns" in err_msg.lower()
        assert fake_state["imported_hashes"] == set()
    finally:
        conn.close()
