"""Tests for CSV decoding, normalization, and validation."""

from __future__ import annotations

from datetime import date

import pytest

from sales_dashboard.cleaning import (
    CsvFormatError,
    clean_orders_csv,
    decode_upload_bytes,
    parse_iso_date,
    parse_price_cents,
)

HEADER = "order_id,order_date,product,category,channel,quantity,unit_price,status\n"


def test_decode_upload_bytes_accepts_utf8_and_strips_bom() -> None:
    payload = ("\ufeff" + HEADER).encode("utf-8")
    decoded = decode_upload_bytes(payload)
    assert decoded.startswith("order_id,")


def test_decode_upload_bytes_rejects_oversized_invalid_and_empty() -> None:
    with pytest.raises(CsvFormatError, match="maximum allowed size"):
        decode_upload_bytes(b"a" * 11, max_bytes=10)
    with pytest.raises(CsvFormatError, match="UTF-8"):
        decode_upload_bytes(b"\xff\xfe")
    with pytest.raises(CsvFormatError, match="empty"):
        decode_upload_bytes(b"   \n  ")


@pytest.mark.parametrize(
    ("raw", "currency", "expected"),
    [
        ("19.99", "USD", 1999),
        ("$19.99", "USD", 1999),
        ("USD 19.99", "USD", 1999),
        ("1,234.56", "USD", 123456),
        ("1.234,56", "EUR", 123456),
        ("€ 12,50", "EUR", 1250),
        ("£9.95", "GBP", 995),
        ("R$ 10,00", "BRL", 1000),
        ("0.00", "USD", 0),
        ("12", "USD", 1200),
        ("12.5", "USD", 1250),
        ("1,234,567", "USD", 123456700),
        ("1.234.567", "EUR", 123456700),
    ],
)
def test_parse_price_cents_valid(raw: str, currency: str, expected: int) -> None:
    assert parse_price_cents(raw, currency) == expected


@pytest.mark.parametrize(
    ("raw", "currency"),
    [
        ("", "USD"),
        ("-5.00", "USD"),
        ("abc", "USD"),
        ("1.234", "USD"),
        ("1,234", "USD"),
        ("10.005", "USD"),
        ("£10.00", "USD"),
        ("R$ 10.00", "USD"),
        ("USD 10.00", "EUR"),
        ("1,23.45", "USD"),
    ],
)
def test_parse_price_cents_invalid_or_ambiguous(raw: str, currency: str) -> None:
    with pytest.raises(ValueError):
        parse_price_cents(raw, currency)


def test_parse_iso_date_formats_and_ambiguity() -> None:
    assert parse_iso_date("2026-03-15") == date(2026, 3, 15)
    assert parse_iso_date("2026/03/15") == date(2026, 3, 15)
    assert parse_iso_date("15/03/2026") == date(2026, 3, 15)
    assert parse_iso_date("03/15/2026") == date(2026, 3, 15)

    with pytest.raises(ValueError, match="ambiguous"):
        parse_iso_date("03/04/2026", date_order="reject_ambiguous")

    assert parse_iso_date("03/04/2026", date_order="mdy") == date(2026, 3, 4)
    assert parse_iso_date("03/04/2026", date_order="dmy") == date(2026, 4, 3)

    with pytest.raises(ValueError):
        parse_iso_date("2026-02-30")


def test_clean_orders_csv_happy_path_and_aliases() -> None:
    csv_text = (
        HEADER
        + "  ORD-1 , 2026-03-01 , Mug , Kitchen , Online , 2 , $12.50 , paid \n"
        + "ORD-2,2026-03-02,Pen,Stationery,Store,1,0.00,refunded\n"
    )
    result = clean_orders_csv(csv_text, currency_code="USD")
    assert len(result.rejected_rows) == 0
    assert len(result.valid_orders) == 2

    first, second = result.valid_orders
    assert first.order_id == "ORD-1"
    assert first.total_cents == 2500
    assert first.status == "completed"
    assert second.unit_price_cents == 0
    assert second.total_cents == 0
    assert second.status == "returned"


def test_clean_orders_csv_header_only_and_format_errors() -> None:
    empty_result = clean_orders_csv(HEADER)
    assert empty_result.valid_orders == ()
    assert empty_result.rejected_rows == ()

    with pytest.raises(CsvFormatError, match="empty"):
        clean_orders_csv("   ")

    with pytest.raises(CsvFormatError, match="Missing required columns"):
        clean_orders_csv("order_id,product\n1,Mug\n")


def test_clean_orders_csv_rejects_bad_rows_and_tracks_multiline_lines() -> None:
    csv_text = (
        HEADER
        + 'ORD-1,2026-03-01,"Line 1\nLine 2",Kitchen,Online,1,10.00,completed\n'
        + "ORD-1,2026-03-02,Dup,Kitchen,Online,1,10.00,completed\n"
        + ",2026-03-02,NoId,Kitchen,Online,1,10.00,completed\n"
        + "ORD-2,2026-13-01,BadDate,Kitchen,Online,1,10.00,completed\n"
        + "ORD-3,2026-03-03,BadQty,Kitchen,Online,0,10.00,completed\n"
        + "ORD-4,2026-03-03,BadPrice,Kitchen,Online,1,-1.00,completed\n"
        + "ORD-5,2026-03-03,BadStatus,Kitchen,Online,1,5.00,unknown\n"
        + "ORD-6,2026-03-03,BadCurrency,Kitchen,Online,1,£5.00,completed\n"
    )
    result = clean_orders_csv(csv_text, currency_code="USD")
    assert len(result.valid_orders) == 1
    assert result.valid_orders[0].order_id == "ORD-1"

    assert [r.row_number for r in result.rejected_rows] == [4, 5, 6, 7, 8, 9, 10]
    reasons = [r.reason for r in result.rejected_rows]
    assert reasons[0] == "duplicate order_id in file"
    assert "order_id is empty" in reasons[1]
    assert "invalid date" in reasons[2]
    assert "positive" in reasons[3]
    assert "negative" in reasons[4]
    assert "invalid status" in reasons[5]
    assert "currency" in reasons[6]


def test_clean_orders_csv_allows_omitted_trailing_optional_column() -> None:
    csv_text = (
        "order_id,order_date,product,category,channel,quantity,unit_price,status,notes\n"
        "ORD-1,2026-03-01,Mug,Kitchen,Online,1,12.50,completed\n"
    )
    result = clean_orders_csv(csv_text, currency_code="USD")
    assert result.rejected_rows == ()
    assert len(result.valid_orders) == 1
    assert result.valid_orders[0].order_id == "ORD-1"
