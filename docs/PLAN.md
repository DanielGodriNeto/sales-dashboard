# Technical Plan: sales-dashboard

## 1. Problem & Target User
- **User:** Small business owners or operators who export messy order CSVs from spreadsheets, POS tools, or marketplaces.
- **Problem:** Manual spreadsheet cleanup drops bad rows silently, duplicates orders on re-import, and makes period-over-period comparisons slow and error-prone.
- **Solution:** A local-first Streamlit dashboard (`sales_dashboard`) that validates and cleans uploaded CSVs, logs every rejected row with a reason, stores valid orders idempotently in SQLite, computes pure-function metrics in integer cents, and renders a calm, filterable report.
- **Demo data notice:** All sample data is generated deterministically from a fixed seed and is entirely fictional. The README must state this explicitly.

## 2. Out of Scope
- Multi-currency conversion or FX rates (single configurable currency code, e.g. `USD`).
- Automatic status updates on re-import: import is insert-only and preserves the first valid record per `order_id` (later rows with the same `order_id`, e.g. `completed` changed to `returned`, are skipped).
- User authentication, multi-tenant accounts, or cloud database hosting.
- Direct third-party API integrations (Shopify, Stripe, QuickBooks).
- Order editing, deletion, or manual data entry inside the UI.
- Forecasting, ML predictions, or automated email alerts.

## 3. Architecture Diagrams

### Overview
```mermaid
flowchart LR
    CSV["Raw Order CSV"] --> ENV["cleaning.py<br/>decode_upload_bytes"]
    DEMO["demo.py<br/>Seeded Generator"] --> CSV
    ENV --> CLEAN["cleaning.py<br/>Parse & Validate"]
    CLEAN -->|"valid orders"| STORE["storage.py<br/>SQLite (Insert-Only)"]
    CLEAN -->|"rejected rows + reason"| STORE
    STORE -->|"orders & batch errors"| METRICS["metrics.py<br/>Pure Metric Functions"]
    METRICS --> UI["app.py<br/>Streamlit + Altair"]
    UI -->|"CSV download"| EXPORT["Sanitized CSV Export"]
```

### Main Import Flow (with Failure Path)
```mermaid
sequenceDiagram
    actor User
    participant UI as app.py
    participant Clean as cleaning.py
    participant DB as storage.py (SQLite)

    User->>UI: Select CSV and click "Import CSV"
    UI->>UI: Compute SHA-256 & check session_state
    alt Same file already imported in session
        UI-->>User: Show "Already imported" notice (skip re-import)
    else New file payload
        UI->>Clean: decode_upload_bytes(data, max_upload_bytes)
        alt Exceeds size limit, non-UTF-8, or empty
            Clean-->>UI: Raise CsvFormatError
            UI-->>User: Show actionable error banner (no DB write)
        else Valid UTF-8 envelope
            UI->>Clean: clean_orders_csv(raw_text, currency_code, date_order)
            alt Missing required headers or unreadable CSV
                Clean-->>UI: Raise CsvFormatError
                UI-->>User: Show expected columns banner (no DB write)
            else Parsed rows
                Clean-->>UI: CleanResult(valid_orders, rejected_rows)
                UI->>DB: import_orders(conn, filename, result)
                Note over DB: Single transaction:<br/>INSERT OR IGNORE by order_id<br/>Count inserts via total_changes delta<br/>Cap stored rejected_rows (1000 / 500 chars)
                DB-->>UI: ImportSummary(inserted, skipped_dups, rejected)
                UI->>UI: Record SHA-256 in session_state
                UI-->>User: Refresh KPIs, charts & batch quality notice
            end
        end
    end
```

## 4. Modules & Main Signatures
All modules live under `src/sales_dashboard/`, use strict typing without `Any`, follow Python 3.14 standards, and keep I/O at the edges (`storage.py`, `demo.py` CLI, `app.py`).

- **`config.py`** — Runtime configuration from defaults and environment variables.
  - `DateOrder = Literal["reject_ambiguous", "mdy", "dmy"]`
  - `class AppConfig(frozen=True)`: `db_path: Path`, `currency_code: str = "USD"`, `date_order: DateOrder = "reject_ambiguous"`, `max_upload_bytes: int = 10_485_760`.
  - `load_config() -> AppConfig` — reads `SALES_DASHBOARD_DB_PATH`, `SALES_DASHBOARD_CURRENCY`, `SALES_DASHBOARD_DATE_ORDER`, and `SALES_DASHBOARD_MAX_UPLOAD_BYTES`.
- **`models.py`** — Immutable data transfer objects.
  - `OrderStatus = Literal["completed", "returned"]`
  - `Order`: `order_id`, `order_date` (`date`), `product`, `category`, `channel`, `quantity` (`int`), `unit_price_cents` (`int`), `total_cents` (`int`), `status` (`OrderStatus`).
  - `RejectedRow`: `row_number` (`int`, 1-based starting file line number: header = line 1, first data row = line 2), `raw_data` (`str`), `reason` (`str`).
  - `CleanResult`: `valid_orders: tuple[Order, ...]`, `rejected_rows: tuple[RejectedRow, ...]`.
  - `ImportSummary`: `import_id: int`, `filename: str`, `inserted_count: int`, `skipped_duplicate_count: int`, `rejected_count: int`.
  - `FilterParams`: `start_date: date`, `end_date: date`, `categories: tuple[str, ...]`, `channels: tuple[str, ...]`.
  - `PeriodMetrics`: `revenue_cents: int`, `orders_count: int`, `aov_cents: int`, `returns_count: int`, `returned_cents: int`.
  - `MetricDelta`: `current: int`, `previous: int`, `diff: int`, `pct_change: float | None`.
  - `ComparisonMetrics`: `revenue`, `orders`, `aov`, `returns_count`, `returned_cents` (each `MetricDelta`).
  - `DailyRevenue`: `order_date: date`, `revenue_cents: int`, `orders_count: int`.
  - `TopProduct`: `product: str`, `category: str`, `revenue_cents: int`, `units_sold: int`.
- **`cleaning.py`** — Pure upload decoding, validation, and normalization (no filesystem or DB access).
  - `REQUIRED_COLUMNS: tuple[str, ...] = ("order_id", "order_date", "product", "category", "channel", "quantity", "unit_price", "status")`
  - `CURRENCY_TOKENS: dict[str, tuple[str, ...]]` — maps `USD` (`$`, `USD`), `EUR` (`€`, `EUR`), `GBP` (`£`, `GBP`), `BRL` (`R$`, `BRL`).
  - `class CsvFormatError(ValueError)` — raised for oversized/non-UTF-8/empty files, unreadable CSV, or missing required headers.
  - `decode_upload_bytes(data: bytes, max_bytes: int = 10_485_760) -> str` — checks byte length, decodes strict UTF-8, strips optional BOM, and rejects empty input.
  - `parse_price_cents(raw: str, currency_code: str = "USD") -> int` — uses `Decimal` (never `float`) quantized to `0.01` with `ROUND_HALF_UP`. Accepts bare numeric values or tokens matching `currency_code`; rejects symbols/codes belonging to other currencies. When both `,` and `.` appear, the last is the decimal separator and the other must be valid thousands grouping. When only one separator appears followed by exactly 3 digits (e.g. `1.234` or `1,234`), rejects as ambiguous. Rejects negative or non-numeric values.
  - `parse_iso_date(raw: str, date_order: DateOrder = "reject_ambiguous") -> date` — always accepts `YYYY-MM-DD` and `YYYY/MM/DD`. For slash dates `a/b/YYYY`, disambiguates when one part is `> 12`; when both are `<= 12`, rejects as ambiguous under `"reject_ambiguous"` or follows `date_order`.
  - `clean_orders_csv(raw_text: str, currency_code: str = "USD", date_order: DateOrder = "reject_ambiguous") -> CleanResult` — tracks starting file line numbers across multiline quoted fields via `csv.reader.line_num`, trims fields, computes `total_cents = quantity * unit_price_cents`, normalizes `status` (`completed`/`paid`/`shipped` -> `completed`; `returned`/`refunded` -> `returned`), rejects blank IDs/fields, `quantity <= 0`, bad/ambiguous/mismatched price, bad/ambiguous date, unknown status, and in-file duplicate `order_id`s (keeps first valid occurrence; logs duplicate with reason `"duplicate order_id in file"`).
- **`storage.py`** — SQLite adapter using parameterized queries only.
  - `MAX_RAW_DATA_CHARS = 500`, `MAX_STORED_REJECTED_ROWS = 1000`.
  - `connect(db_path: Path) -> sqlite3.Connection` — creates parent directory if needed and enables `PRAGMA foreign_keys = ON`.
  - `init_schema(conn: sqlite3.Connection) -> None`
  - `import_orders(conn: sqlite3.Connection, filename: str, result: CleanResult) -> ImportSummary` — single transaction; runs per-row `INSERT OR IGNORE` by `order_id` and computes `inserted_count` from the delta of `conn.total_changes`; `skipped_duplicate_count = len(result.valid_orders) - inserted_count` (existing DB duplicates only, distinct from in-file duplicates logged in `rejected_rows`). Stores exact total `rejected_count` in `imports`, persists up to `MAX_STORED_REJECTED_ROWS` entries in `rejected_rows`, and truncates each `raw_data` to `MAX_RAW_DATA_CHARS`.
  - `load_orders(conn: sqlite3.Connection) -> list[Order]`
  - `load_rejected_rows(conn: sqlite3.Connection, import_id: int | None = None, limit: int = 200) -> list[RejectedRow]` — filters by `import_id` when supplied so batches never mix.
  - `load_latest_import(conn: sqlite3.Connection) -> ImportSummary | None`
- **`metrics.py`** — Pure aggregation and export helpers.
  - `filter_orders(orders: Sequence[Order], filters: FilterParams) -> list[Order]`
  - `previous_period(start_date: date, end_date: date) -> tuple[date, date]` — equal-length window ending the day before `start_date`; raises `ValueError` if `start_date > end_date`.
  - `compute_period_metrics(orders: Sequence[Order]) -> PeriodMetrics` — `revenue_cents`, `orders_count`, and `aov_cents` cover `status == "completed"` only (`aov_cents = round(revenue_cents / orders_count)` or `0` when empty); `returns_count` and `returned_cents` cover `status == "returned"`.
  - `compute_comparison(orders: Sequence[Order], filters: FilterParams) -> ComparisonMetrics`
  - `compute_revenue_series(orders: Sequence[Order], start_date: date, end_date: date) -> tuple[list[DailyRevenue], Literal["Daily", "Weekly"]]` — `status == "completed"` only, fills missing buckets with zero (daily up to 45 days, Monday-aligned weekly beyond 45 days), so series sum equals KPI `revenue_cents`.
  - `compute_top_products(orders: Sequence[Order], limit: int = 10) -> list[TopProduct]` — `status == "completed"` only, ordered by `revenue_cents` desc then `product` asc, so uncapped sum equals KPI `revenue_cents`.
  - `format_money(cents: int, currency_code: str) -> str`
  - `sanitize_csv_cell(value: str) -> str` — prefixes cells starting with `=`, `+`, `-`, `@`, `\t`, or `\r` with `'`.
  - `orders_to_csv_bytes(orders: Sequence[Order], currency_code: str) -> bytes`
- **`demo.py`** — Deterministic fictional dataset generator (stdlib only).
  - `generate_demo_csv(seed: int = 42, valid_count: int = 180) -> str` — creates realistic orders across categories/channels and injects known messy rows (missing `order_id`, duplicate `order_id`, bad date, negative quantity, currency symbols matching active currency, invalid status, extra whitespace).
  - CLI: `python -m sales_dashboard.demo --seed 42 --out demo_orders.csv`.
- **`app.py`** — Thin Streamlit UI layer.
  - Calls `cleaning`, `storage`, and `metrics`; no business math inline.
  - Sidebar: CSV uploader with explicit `"Import CSV"` button (guarded by SHA-256 in `st.session_state` to prevent rerun re-imports), `"Load demo data"` button, date range, category and channel multiselects.
  - Main area: data-quality notice banner scoped to the latest import (clearly distinguishing in-file rejected rows, stored-cap notice when `rejected_count > 1000`, and DB skipped duplicates), 4 KPI `st.metric` cards (Revenue, Orders, Average Order Value, and Returns displaying `returns_count` with `returned_cents` formatted below and `delta_color="inverse"`), Altair revenue-over-time line chart, Altair top-products horizontal bar chart, tabular orders view with sanitized CSV download button.
  - Visual theme in `.streamlit/config.toml`: warm light background (`#FAF8F5`), secondary surface (`#F2EFE9`), dark-green primary accent (`#1F513B`), dark neutral text (`#1E2421`), clean sans-serif font, tabular aligned numerals via minimal CSS. No purple/blue gradients, no glass cards, no decorative emojis.

## 5. Data Model (SQLite)
```sql
CREATE TABLE IF NOT EXISTS imports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filename TEXT NOT NULL,
    imported_at TEXT NOT NULL,          -- UTC ISO-8601
    inserted_count INTEGER NOT NULL,
    skipped_duplicate_count INTEGER NOT NULL,
    rejected_count INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY,          -- insert-only idempotency key
    order_date TEXT NOT NULL,           -- ISO YYYY-MM-DD
    product TEXT NOT NULL,
    category TEXT NOT NULL,
    channel TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    unit_price_cents INTEGER NOT NULL CHECK (unit_price_cents >= 0),
    total_cents INTEGER NOT NULL CHECK (total_cents >= 0),
    status TEXT NOT NULL CHECK (status IN ('completed', 'returned')),
    import_id INTEGER NOT NULL REFERENCES imports(id)
);

CREATE TABLE IF NOT EXISTS rejected_rows (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    import_id INTEGER NOT NULL REFERENCES imports(id),
    row_number INTEGER NOT NULL,
    raw_data TEXT NOT NULL,
    reason TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_orders_date ON orders(order_date);
CREATE INDEX IF NOT EXISTS idx_orders_cat_chan ON orders(category, channel);
CREATE INDEX IF NOT EXISTS idx_rejected_import ON rejected_rows(import_id);
```

## 6. Error Handling
- **File envelope errors** (`> max_upload_bytes`, non-UTF-8 bytes, empty file, missing required headers): abort before DB transaction and show a clear Streamlit error banner listing expected columns.
- **Row-level errors** (missing required values, malformed or ambiguous date, invalid/negative/ambiguous/mismatched-currency amount, `quantity <= 0`, unknown status, in-file duplicate `order_id`): never silently dropped; captured in `RejectedRow` with 1-based file line number and specific reason, persisted up to `MAX_STORED_REJECTED_ROWS` per batch with exact `rejected_count` in `imports`, and surfaced in the UI quality banner.
- **Empty states:** when DB has no orders, show a clean onboarding panel with upload instructions and the `"Load demo data"` button. When filters match zero rows, show `"No orders match these filters"` without crashing charts.
- **Division by zero:** `aov_cents` returns `0` when `orders_count == 0`; `pct_change` returns `None` when `previous == 0` (rendered as `N/A`).
- **Database errors:** catch `sqlite3.Error`, roll back transaction, and render a concise non-technical error message (no raw stack traces in UI).

## 7. Security
- **Parameterized SQL only:** zero string interpolation in SQL statements.
- **Upload limits:** enforce `max_upload_bytes` (10 MB default) before decoding; handle only in-memory UTF-8 text and cap stored `rejected_rows` / `raw_data` to prevent DB bloat.
- **CSV formula injection prevention:** `sanitize_csv_cell` neutralizes leading `=`, `+`, `-`, `@`, `\t`, `\r` on exported CSV downloads.
- **Path safety:** default DB path (`data/sales.db`, git-ignored) resolved via `Path` or `SALES_DASHBOARD_DB_PATH`, never built from uploaded filenames.
- **No secrets or personal data:** fictional demo data only; no tokens, no `eval`/`exec`, no external network calls.

## 8. Test Strategy by Milestone
All tests run offline with `pytest` in under 30 seconds (in-memory SQLite `:memory:` or `tmp_path`).

- **M1 — Demo, Cleaning, Storage (`tests/test_cleaning.py`, `tests/test_storage.py`, `tests/test_demo.py`):**
  - *Envelope:* `decode_upload_bytes` accepts valid UTF-8 and BOM; rejects oversized payload, invalid bytes, and empty input.
  - *Happy path:* clean CSV parses into exact `Order` objects with `total_cents = quantity * unit_price_cents`; `Decimal` cents exact; demo generator is deterministic for the same seed and includes intentional bad rows.
  - *Edge cases:* whitespace trimming, matching currency symbols (`$`, `€`, `£`, `R$`), US/EU separators when unambiguous, `YYYY-MM-DD`/`YYYY/MM/DD`, `date_order` options (`reject_ambiguous`, `mdy`, `dmy`), status aliases (`paid`/`shipped` -> `completed`, `refunded` -> `returned`), zero-price valid order, header-only CSV returns empty `CleanResult`, multiline quoted field line numbers match file lines (header = 1, first data row = 2).
  - *Idempotency & batch isolation:* importing the same CSV twice inserts rows once and counts all as `skipped_duplicate_count` on second run (via `total_changes` delta); re-importing an existing `order_id` with a changed status preserves the original record; in-file duplicate `order_id` keeps first and logs second in `rejected_rows`; `load_rejected_rows(..., import_id=...)` isolates batches; capping at `MAX_STORED_REJECTED_ROWS` and `MAX_RAW_DATA_CHARS` preserves exact `rejected_count`.
  - *Error cases:* missing header or empty string raises `CsvFormatError`; ambiguous slash dates, ambiguous 3-digit single-separator prices (`1.234`, `1,234`), mismatched currency symbols (e.g. `£` under `USD`), blank `order_id`, negative price, `quantity <= 0`, unknown status all appear in `rejected_rows`; SQLite rollback on simulated error.
- **M2 — Pure Metrics (`tests/test_metrics.py`):**
  - *Happy path:* hand-calculated 2-period fixture verifies `revenue_cents`, `orders_count`, `aov_cents`, `returns_count`, `returned_cents`, `diff`, `pct_change`, daily revenue series, and top products; confirms sum of daily revenue and uncapped top products equals KPI `revenue_cents` (returns excluded from both).
  - *Edge cases:* single-day previous period = day before; empty slice returns zeros and `pct_change=None`; tie-breaking (revenue desc, product asc); currency formatting (`USD`/`EUR`/`GBP`/`BRL`); `sanitize_csv_cell` escapes formula prefixes.
  - *Error cases:* `start_date > end_date` raises `ValueError`; CSV export handles commas, quotes, and Unicode safely.
- **M3 — UI & Theme (`tests/test_app.py` via `streamlit.testing.v1.AppTest`):**
  - *Isolation:* every test sets `SALES_DASHBOARD_DB_PATH` to `tmp_path / "test.db"` via `monkeypatch` so `data/sales.db` is never touched.
  - *Happy path:* app renders empty state cleanly; clicking `"Load demo data"` populates 4 KPI cards (Returns shows count, formatted value, and `delta_color="inverse"`), charts, table, and quality notice; changing filters updates KPIs without re-importing.
  - *Edge cases:* filter combination matching zero rows shows empty-filter notice cleanly.
  - *Error cases:* invalid DB path renders error banner instead of uncaught exception; upload envelope validation is covered by `decode_upload_bytes` unit tests.

## 9. Milestones & Exact Files
- **M1 — Generator, Cleaning & SQLite Storage:** `pyproject.toml`, `.gitignore`, `src/sales_dashboard/__init__.py`, `src/sales_dashboard/config.py`, `src/sales_dashboard/models.py`, `src/sales_dashboard/cleaning.py`, `src/sales_dashboard/storage.py`, `src/sales_dashboard/demo.py`, `tests/test_cleaning.py`, `tests/test_storage.py`, `tests/test_demo.py`.
- **M2 — Pure Metrics & Export Helpers:** `src/sales_dashboard/metrics.py`, `tests/test_metrics.py`.
- **M3 — Streamlit UI, Theme & Final README:** `.streamlit/config.toml`, `src/sales_dashboard/app.py`, `tests/test_app.py`, `README.md` (setup, run command, insert-only import note, fictional demo disclaimer, tests).

## 10. Decisions
- **Accepted strict rules over silent guesses:** all proposed safeguards (session-guarded import button, rejecting ambiguous slash dates and 3-digit single-separator prices, strict currency token checks, `Decimal` parsing, batch-scoped/capped rejection storage, `total_changes` insert counting, file-line numbering, `completed`-only revenue charts, `delta_color="inverse"` on returns, and `SALES_DASHBOARD_DB_PATH` isolation) were adopted directly in the plan.
- **Insert-only idempotency (kept over upsert):** `INSERT OR IGNORE` preserves the first valid record per `order_id` to keep import behavior simple and predictable for a small-business MVP. Status mutation across subsequent CSVs is explicitly documented in **Out of Scope** and tested.
- **Rejection storage caps:** persisting at most 1,000 `rejected_rows` (500 chars `raw_data` each) prevents unbounded SQLite growth on large bad files while preserving the exact `rejected_count` in `imports`.
- **No declined items.**
