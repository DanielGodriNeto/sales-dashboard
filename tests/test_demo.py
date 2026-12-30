"""Tests for deterministic fictional demo CSV generation."""

from __future__ import annotations

from pathlib import Path

from sales_dashboard.cleaning import clean_orders_csv
from sales_dashboard.demo import generate_demo_csv, main


def test_generate_demo_csv_is_deterministic() -> None:
    first = generate_demo_csv(seed=42, valid_count=20)
    second = generate_demo_csv(seed=42, valid_count=20)
    assert first == second


def test_generate_demo_csv_contains_valid_and_intentional_bad_rows() -> None:
    csv_text = generate_demo_csv(seed=42, valid_count=30)
    result = clean_orders_csv(csv_text, currency_code="USD")
    assert len(result.valid_orders) == 30
    assert len(result.rejected_rows) == 6
    reasons = " ".join(r.reason for r in result.rejected_rows)
    assert "duplicate order_id" in reasons
    assert "order_id is empty" in reasons
    assert "invalid date" in reasons
    assert "positive" in reasons
    assert "invalid status" in reasons
    assert "invalid price" in reasons


def test_demo_cli_writes_utf8_file(tmp_path: Path) -> None:
    out_file = tmp_path / "demo.csv"
    code = main(["--seed", "7", "--valid-count", "10", "--out", str(out_file)])
    assert code == 0
    text = out_file.read_text(encoding="utf-8")
    result = clean_orders_csv(text)
    assert len(result.valid_orders) == 10
    assert len(result.rejected_rows) == 6
