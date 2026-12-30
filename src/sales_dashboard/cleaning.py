"""Pure CSV decoding, validation, and normalization into integer cents."""

from __future__ import annotations

import csv
import io
import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from sales_dashboard.config import DateOrder
from sales_dashboard.models import CleanResult, Order, OrderStatus, RejectedRow

REQUIRED_COLUMNS: tuple[str, ...] = (
    "order_id",
    "order_date",
    "product",
    "category",
    "channel",
    "quantity",
    "unit_price",
    "status",
)

CURRENCY_TOKENS: dict[str, tuple[str, ...]] = {
    "USD": ("$", "USD"),
    "EUR": ("€", "EUR"),
    "GBP": ("£", "GBP"),
    "BRL": ("R$", "BRL"),
}

_STATUS_ALIASES: dict[str, OrderStatus] = {
    "completed": "completed",
    "paid": "completed",
    "shipped": "completed",
    "returned": "returned",
    "refunded": "returned",
}

_ISO_DATE_RE = re.compile(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})")
_SLASH_DATE_RE = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})")
_DIGITS_ONLY_RE = re.compile(r"\d+")
_NUMERIC_CHARS_RE = re.compile(r"[0-9.,]+")
_INT_RE = re.compile(r"[+-]?\d+")

# Sorted longest-first so "R$" is matched before "$".
_ALL_CURRENCY_TOKENS: tuple[tuple[str, str], ...] = tuple(
    sorted(
        ((token, code) for code, tokens in CURRENCY_TOKENS.items() for token in tokens),
        key=lambda pair: len(pair[0]),
        reverse=True,
    )
)


class CsvFormatError(ValueError):
    """Raised when the uploaded CSV cannot be decoded or lacks required headers."""


def decode_upload_bytes(data: bytes, max_bytes: int = 10_485_760) -> str:
    """Validate upload size, decode strict UTF-8, strip optional BOM, and reject empty text."""
    if len(data) > max_bytes:
        raise CsvFormatError(f"File exceeds maximum allowed size of {max_bytes} bytes.")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CsvFormatError("File must be valid UTF-8 text.") from exc
    if text.startswith("\ufeff"):
        text = text[1:]
    if not text.strip():
        raise CsvFormatError("File is empty.")
    return text


def _strip_currency_token(raw: str, currency_code: str) -> str:
    """Remove matching currency tokens and reject tokens belonging to other currencies."""
    working = raw
    for token, token_code in _ALL_CURRENCY_TOKENS:
        if token.isascii() and token.isalpha():
            pattern = re.compile(rf"(?<![A-Za-z]){re.escape(token)}(?![A-Za-z])", re.IGNORECASE)
            if pattern.search(working):
                if token_code != currency_code:
                    raise ValueError(
                        f"currency '{token}' does not match configured currency {currency_code}"
                    )
                working = pattern.sub("", working)
        elif token in working:
            if token_code != currency_code:
                raise ValueError(
                    f"currency '{token}' does not match configured currency {currency_code}"
                )
            working = working.replace(token, "")
    return working.strip()


def _normalize_numeric(num: str, raw: str) -> str:
    """Normalize decimal/thousands separators, rejecting ambiguous 3-digit single separators."""
    if not _NUMERIC_CHARS_RE.fullmatch(num):
        raise ValueError(f"invalid price: {raw!r}")

    has_dot = "." in num
    has_comma = "," in num

    if has_dot and has_comma:
        dec_sep = "." if num.rfind(".") > num.rfind(",") else ","
        thou_sep = "," if dec_sep == "." else "."
        parts = num.split(dec_sep)
        if len(parts) != 2:
            raise ValueError(f"invalid price format: {raw!r}")
        int_part, frac_part = parts
        grouping_re = re.compile(rf"\d{{1,3}}(?:{re.escape(thou_sep)}\d{{3}})+")
        if not grouping_re.fullmatch(int_part) or not _DIGITS_ONLY_RE.fullmatch(frac_part):
            raise ValueError(f"invalid price format: {raw!r}")
        return f"{int_part.replace(thou_sep, '')}.{frac_part}"

    if has_dot or has_comma:
        sep = "." if has_dot else ","
        if num.count(sep) > 1:
            grouping_re = re.compile(rf"\d{{1,3}}(?:{re.escape(sep)}\d{{3}})+")
            if not grouping_re.fullmatch(num):
                raise ValueError(f"invalid price format: {raw!r}")
            return num.replace(sep, "")
        left, right = num.split(sep)
        if not _DIGITS_ONLY_RE.fullmatch(left) or not _DIGITS_ONLY_RE.fullmatch(right):
            raise ValueError(f"invalid price format: {raw!r}")
        if len(right) == 3:
            raise ValueError(f"ambiguous price separator: {raw!r}")
        return f"{left}.{right}"

    if not _DIGITS_ONLY_RE.fullmatch(num):
        raise ValueError(f"invalid price: {raw!r}")
    return num


def parse_price_cents(raw: str, currency_code: str = "USD") -> int:
    """Parse a non-negative monetary amount into integer cents using Decimal."""
    code = currency_code.strip().upper()
    if code not in CURRENCY_TOKENS:
        raise ValueError(f"unsupported currency code: {currency_code!r}")

    text = raw.strip()
    if not text:
        raise ValueError("unit_price is empty")

    stripped = _strip_currency_token(text, code)
    if not stripped:
        raise ValueError(f"invalid price: {raw!r}")
    if stripped.startswith("-"):
        raise ValueError(f"unit_price cannot be negative: {raw!r}")
    if stripped.startswith("+"):
        stripped = stripped[1:].strip()

    normalized = _normalize_numeric(stripped, raw)
    try:
        amount = Decimal(normalized).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except InvalidOperation as exc:
        raise ValueError(f"invalid price: {raw!r}") from exc

    cents = int(amount * 100)
    if cents < 0:
        raise ValueError(f"unit_price cannot be negative: {raw!r}")
    return cents


def parse_iso_date(raw: str, date_order: DateOrder = "reject_ambiguous") -> date:
    """Parse ISO dates (YYYY-MM-DD / YYYY/MM/DD) and slash dates honoring date_order."""
    text = raw.strip()
    if not text:
        raise ValueError("order_date is empty")

    iso_match = _ISO_DATE_RE.fullmatch(text)
    if iso_match:
        year, month, day = (int(group) for group in iso_match.groups())
        try:
            return date(year, month, day)
        except ValueError as exc:
            raise ValueError(f"invalid date: {raw!r}") from exc

    slash_match = _SLASH_DATE_RE.fullmatch(text)
    if slash_match:
        first, second, year = (int(group) for group in slash_match.groups())
        if first > 12 and second <= 12:
            month, day = second, first
        elif second > 12 and first <= 12:
            month, day = first, second
        elif first > 12 and second > 12:
            raise ValueError(f"invalid date: {raw!r}")
        elif date_order == "mdy":
            month, day = first, second
        elif date_order == "dmy":
            month, day = second, first
        else:
            raise ValueError(f"ambiguous date: {raw!r}")
        try:
            return date(year, month, day)
        except ValueError as exc:
            raise ValueError(f"invalid date: {raw!r}") from exc

    raise ValueError(f"invalid date format: {raw!r}")


def _parse_row(
    row: list[str],
    column_index: dict[str, int],
    currency_code: str,
    date_order: DateOrder,
    seen_ids: set[str],
) -> Order:
    """Validate and convert a single CSV row into an Order, raising ValueError on failure."""
    max_needed = max(column_index[col] for col in REQUIRED_COLUMNS)
    if len(row) <= max_needed:
        raise ValueError("missing required columns")

    order_id = row[column_index["order_id"]].strip()
    if not order_id:
        raise ValueError("order_id is empty")
    if order_id in seen_ids:
        raise ValueError("duplicate order_id in file")

    raw_date = row[column_index["order_date"]]
    order_date = parse_iso_date(raw_date, date_order=date_order)

    product = row[column_index["product"]].strip()
    if not product:
        raise ValueError("product is empty")

    category = row[column_index["category"]].strip()
    if not category:
        raise ValueError("category is empty")

    channel = row[column_index["channel"]].strip()
    if not channel:
        raise ValueError("channel is empty")

    raw_quantity = row[column_index["quantity"]].strip()
    if not _INT_RE.fullmatch(raw_quantity):
        raise ValueError(f"invalid quantity: {raw_quantity!r}")
    quantity = int(raw_quantity)
    if quantity <= 0:
        raise ValueError(f"quantity must be positive: {quantity}")

    raw_price = row[column_index["unit_price"]]
    unit_price_cents = parse_price_cents(raw_price, currency_code=currency_code)

    raw_status = row[column_index["status"]].strip().lower()
    status = _STATUS_ALIASES.get(raw_status)
    if status is None:
        raise ValueError(f"invalid status: {raw_status!r}")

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


def clean_orders_csv(
    raw_text: str,
    currency_code: str = "USD",
    date_order: DateOrder = "reject_ambiguous",
) -> CleanResult:
    """Parse and validate CSV text into valid orders and rejected rows with file line numbers."""
    text = raw_text[1:] if raw_text.startswith("\ufeff") else raw_text
    if not text.strip():
        raise CsvFormatError("CSV content is empty.")

    try:
        reader = csv.reader(io.StringIO(text, newline=""))
        header = next(reader, None)
    except csv.Error as exc:
        raise CsvFormatError(f"Unreadable CSV: {exc}") from exc

    if header is None or all(not col.strip() for col in header):
        raise CsvFormatError("CSV header row is missing.")

    normalized_headers = [col.strip().lower() for col in header]
    column_index: dict[str, int] = {}
    for idx, name in enumerate(normalized_headers):
        if name and name not in column_index:
            column_index[name] = idx

    missing = [col for col in REQUIRED_COLUMNS if col not in column_index]
    if missing:
        expected = ", ".join(REQUIRED_COLUMNS)
        raise CsvFormatError(
            f"Missing required columns: {', '.join(missing)}. Expected columns: {expected}"
        )

    valid_orders: list[Order] = []
    rejected_rows: list[RejectedRow] = []
    seen_ids: set[str] = set()

    while True:
        start_line = reader.line_num + 1
        try:
            row = next(reader)
        except StopIteration:
            break
        except csv.Error as exc:
            rejected_rows.append(
                RejectedRow(row_number=start_line, raw_data="", reason=f"CSV parse error: {exc}")
            )
            continue

        if not row or all(not cell.strip() for cell in row):
            continue

        try:
            order = _parse_row(
                row=row,
                column_index=column_index,
                currency_code=currency_code,
                date_order=date_order,
                seen_ids=seen_ids,
            )
        except ValueError as exc:
            rejected_rows.append(
                RejectedRow(row_number=start_line, raw_data=",".join(row), reason=str(exc))
            )
            continue

        seen_ids.add(order.order_id)
        valid_orders.append(order)

    return CleanResult(valid_orders=tuple(valid_orders), rejected_rows=tuple(rejected_rows))
