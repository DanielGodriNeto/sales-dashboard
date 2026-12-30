"""Runtime configuration loaded from defaults and environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

DateOrder = Literal["reject_ambiguous", "mdy", "dmy"]

SUPPORTED_CURRENCIES: frozenset[str] = frozenset({"USD", "EUR", "GBP", "BRL"})
_VALID_DATE_ORDERS: frozenset[str] = frozenset({"reject_ambiguous", "mdy", "dmy"})
_DEFAULT_DB_PATH = Path("data/sales.db")
_DEFAULT_CURRENCY = "USD"
_DEFAULT_DATE_ORDER: DateOrder = "reject_ambiguous"
_DEFAULT_MAX_UPLOAD_BYTES = 10_485_760


@dataclass(frozen=True, slots=True)
class AppConfig:
    """Application runtime settings."""

    db_path: Path
    currency_code: str = _DEFAULT_CURRENCY
    date_order: DateOrder = _DEFAULT_DATE_ORDER
    max_upload_bytes: int = _DEFAULT_MAX_UPLOAD_BYTES


def load_config() -> AppConfig:
    """Build AppConfig from environment variables with safe defaults."""
    raw_db_path = os.environ.get("SALES_DASHBOARD_DB_PATH", "").strip()
    db_path = Path(raw_db_path) if raw_db_path else _DEFAULT_DB_PATH

    raw_currency = os.environ.get("SALES_DASHBOARD_CURRENCY", "").strip().upper()
    if raw_currency:
        if raw_currency not in SUPPORTED_CURRENCIES:
            allowed = ", ".join(sorted(SUPPORTED_CURRENCIES))
            raise ValueError(
                f"Invalid SALES_DASHBOARD_CURRENCY: {raw_currency!r}. Expected one of: {allowed}"
            )
        currency_code = raw_currency
    else:
        currency_code = _DEFAULT_CURRENCY

    raw_date_order = os.environ.get("SALES_DASHBOARD_DATE_ORDER", "").strip().lower()
    if raw_date_order:
        if raw_date_order not in _VALID_DATE_ORDERS:
            allowed = ", ".join(sorted(_VALID_DATE_ORDERS))
            raise ValueError(
                f"Invalid SALES_DASHBOARD_DATE_ORDER: {raw_date_order!r}. "
                f"Expected one of: {allowed}"
            )
        date_order = cast(DateOrder, raw_date_order)
    else:
        date_order = _DEFAULT_DATE_ORDER

    raw_max_bytes = os.environ.get("SALES_DASHBOARD_MAX_UPLOAD_BYTES", "").strip()
    if raw_max_bytes:
        try:
            max_upload_bytes = int(raw_max_bytes)
        except ValueError as exc:
            raise ValueError(
                f"Invalid SALES_DASHBOARD_MAX_UPLOAD_BYTES: {raw_max_bytes!r}"
            ) from exc
        if max_upload_bytes <= 0:
            raise ValueError("SALES_DASHBOARD_MAX_UPLOAD_BYTES must be positive")
    else:
        max_upload_bytes = _DEFAULT_MAX_UPLOAD_BYTES

    return AppConfig(
        db_path=db_path,
        currency_code=currency_code,
        date_order=date_order,
        max_upload_bytes=max_upload_bytes,
    )
