"""Deterministic generator for fictional messy order CSV exports."""

from __future__ import annotations

import argparse
import csv
import io
import random
from datetime import date, timedelta
from pathlib import Path

from sales_dashboard.cleaning import CURRENCY_TOKENS, REQUIRED_COLUMNS

_REFERENCE_END_DATE = date(2026, 3, 31)

_CATALOG: tuple[tuple[str, str, int], ...] = (
    ("Ceramic Pour-Over Set", "Home & Kitchen", 4200),
    ("Insulated Travel Mug", "Home & Kitchen", 2850),
    ("Linen Apron", "Home & Kitchen", 3600),
    ("Merino Wool Beanie", "Apparel", 3200),
    ("Canvas Tote Bag", "Apparel", 2400),
    ("Heavyweight Cotton Tee", "Apparel", 2900),
    ("Hardcover Dot Notebook", "Stationery", 1800),
    ("Brass Rollerball Pen", "Stationery", 4500),
    ("Desk Weekly Planner", "Stationery", 2200),
    ("Single-Origin Coffee Beans", "Pantry", 1950),
    ("Matcha Ceremonial Tin", "Pantry", 3400),
    ("Cold-Pressed Olive Oil", "Pantry", 2600),
)

_CHANNELS: tuple[str, ...] = ("Online Store", "Marketplace", "Local Pickup", "Wholesale")


def _format_raw_price(cents: int, symbol: str, with_symbol: bool, decimal_comma: bool) -> str:
    whole, frac = divmod(cents, 100)
    sep = "," if decimal_comma else "."
    amount = f"{whole}{sep}{frac:02d}"
    return f"{symbol}{amount}" if with_symbol else amount


def generate_demo_csv(seed: int = 42, valid_count: int = 180, currency_code: str = "USD") -> str:
    """Generate a deterministic fictional CSV with valid orders and intentional messy rows."""
    code = currency_code.strip().upper()
    if code not in CURRENCY_TOKENS:
        raise ValueError(f"Unsupported currency code: {currency_code!r}")
    symbol = CURRENCY_TOKENS[code][0]

    rng = random.Random(seed)
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(REQUIRED_COLUMNS)

    first_order_id = ""
    for index in range(1, valid_count + 1):
        order_id = f"ORD-{index:04d}"
        if not first_order_id:
            first_order_id = order_id

        days_ago = rng.randint(0, 89)
        order_date = (_REFERENCE_END_DATE - timedelta(days=days_ago)).isoformat()
        product, category, base_price = rng.choice(_CATALOG)
        channel = rng.choice(_CHANNELS)
        quantity = rng.choices([1, 2, 3, 4], weights=[55, 25, 12, 8], k=1)[0]
        price_cents = base_price + rng.choice([-200, 0, 0, 150, 300])
        price_cents = max(100, price_cents)

        with_symbol = index % 3 == 0
        decimal_comma = index % 17 == 0 and code in {"EUR", "BRL"}
        raw_price = _format_raw_price(price_cents, symbol, with_symbol, decimal_comma)

        status_roll = rng.random()
        if status_roll < 0.08:
            status = "returned"
        elif status_roll < 0.11:
            status = "refunded"
        elif status_roll < 0.20:
            status = "paid"
        else:
            status = "completed"

        if index % 11 == 0:
            order_id = f"  {order_id}  "
            product = f" {product} "
            status = f" {status.upper()} "

        writer.writerow(
            [order_id, order_date, product, category, channel, quantity, raw_price, status]
        )

    # Inject intentional messy rows so data-quality reporting is visibly exercised.
    duplicate_id = first_order_id or "ORD-0001"
    bad_rows: list[list[str]] = [
        [
            "",
            "2026-03-10",
            "Canvas Tote Bag",
            "Apparel",
            "Online Store",
            "1",
            f"{symbol}24.00",
            "completed",
        ],
        [
            duplicate_id,
            "2026-03-11",
            "Linen Apron",
            "Home & Kitchen",
            "Marketplace",
            "1",
            "36.00",
            "completed",
        ],
        [
            "ORD-BAD-DATE",
            "2026-13-45",
            "Brass Rollerball Pen",
            "Stationery",
            "Online Store",
            "1",
            "45.00",
            "completed",
        ],
        [
            "ORD-BAD-QTY",
            "2026-03-12",
            "Merino Wool Beanie",
            "Apparel",
            "Local Pickup",
            "-2",
            "32.00",
            "completed",
        ],
        [
            "ORD-BAD-STATUS",
            "2026-03-14",
            "Desk Weekly Planner",
            "Stationery",
            "Wholesale",
            "1",
            "22.00",
            "pending_unknown",
        ],
        [
            "ORD-BAD-PRICE",
            "2026-03-15",
            "Matcha Ceremonial Tin",
            "Pantry",
            "Online Store",
            "1",
            "not_a_price",
            "completed",
        ],
    ]
    for row in bad_rows:
        writer.writerow(row)

    return buf.getvalue()


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for writing a deterministic fictional demo CSV file."""
    parser = argparse.ArgumentParser(description="Generate a fictional messy sales orders CSV.")
    parser.add_argument("--seed", type=int, default=42, help="Deterministic RNG seed.")
    parser.add_argument("--valid-count", type=int, default=180, help="Number of valid orders.")
    parser.add_argument(
        "--currency", type=str, default="USD", help="Currency code (USD, EUR, GBP, BRL)."
    )
    parser.add_argument(
        "--out", type=Path, default=Path("demo_orders.csv"), help="Output CSV path."
    )
    args = parser.parse_args(argv)

    csv_text = generate_demo_csv(
        seed=args.seed,
        valid_count=args.valid_count,
        currency_code=args.currency,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(csv_text, encoding="utf-8", newline="")
    print(f"Wrote demo CSV to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
