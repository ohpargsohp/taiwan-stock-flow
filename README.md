# taiwan-stock-flow

**English** | [繁體中文](README.zh-TW.md)

[![CI](https://github.com/ohpargsohp/taiwan-stock-flow/actions/workflows/ci.yml/badge.svg)](https://github.com/ohpargsohp/taiwan-stock-flow/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)

Daily Taiwan stock market positioning & chip-flow tracker. Collects institutional flows, margin/short balances, securities lending, futures OI, large holders, prices, and financials from official public sources (TWSE, TAIFEX, TDCC, MOPS, FRED), stores history in SQLite, and outputs **Excel reports** and **AI-ready JSON** with explicit data-quality guards.

> Console messages, Excel headers, and JSON notes are in Traditional Chinese; JSON keys and database columns are in English. For deep design details and API quirks, see [ARCHITECTURE.md](ARCHITECTURE.md).

## How It Works

![How taiwan-stock-flow works](docs/images/workflow.svg)

## Key Highlights

- **Data-quality first**: Missing values are never replaced with `0`. `data_quality` explicitly splits `verified`, `stale` (in trading days), `unavailable`, and `inconsistent`. Daily sources lagging > 5 trading days are nulled out automatically.
- **Built-in signals**: Proprietary-dealer streaks, YoY revenue streaks, 1,000-lot holder streaks, self-built PE percentile river (with earnings rebase dates), single-quarter margin derivation, and stop-decline gate.
- **Resilient & idempotent**: Safe to re-run (SQLite upserts), automatic HTTP retry/backoff, per-source fault isolation, and 10–60 trading-day catch-up for late-publishing APIs.
- **Lightweight**: Only 6 runtime dependencies, zero paid feeds, automatic plugin discovery under `providers/`.

## Quick Start

Requires **Python 3.10+**.

```bash
git clone https://github.com/ohpargsohp/taiwan-stock-flow.git
cd taiwan-stock-flow

python -m venv venv
venv\Scripts\activate          # Windows
# source venv/bin/activate     # macOS / Linux

pip install -r requirements.txt
```

1. **Create your watchlist (required, git-ignored)**:
   ```bash
   copy watchlist.example.py watchlist.py   # Windows
   # cp watchlist.example.py watchlist.py   # macOS / Linux
   ```
   Edit `watchlist.py` as `{ticker: name}` (TWSE main-board general-industry stocks; ETFs skip revenue/financials/IR automatically).

2. **Configure optional email & VIX (git-ignored)**:
   Copy `.env.example` to `.env` and fill in Gmail App Password (`SENDER_EMAIL`, `SENDER_APP_PASSWORD`, `EMAIL_TO`) and/or free [FRED API key](https://fredaccount.stlouisfed.org/apikeys) (`FRED_API_KEY`). Unset features are skipped cleanly.

3. **Run**:
   ```bash
   python main.py            # today (Taiwan time, UTC+8)
   python main.py 20260713   # specific date (YYYYMMDD)
   ```

## Dual-Schedule Workflow

Some official feeds publish late at night (margin/SBL ~21:00) or T+1 (TAIFEX futures OI, FRED VIX). Running twice daily produces a complete record automatically:

![Dual-schedule draft to final workflow](docs/images/schedule.svg)

| OS | Evening (`20:00`, `draft`) | Morning (`08:30`, `final`) |
| --- | --- | --- |
| **Windows** | `schtasks /create /tn "StockChipTracker" /tr "C:\path\run_daily.bat" /sc daily /st 20:00` | `schtasks /create /tn "StockChipTrackerMorning" /tr "C:\path\run_morning.bat" /sc daily /st 08:30` |
| **macOS / Linux** | `0 20 * * 1-5 cd /path && venv/bin/python main.py` | `30 8 * * 1-5 cd /path && venv/bin/python scripts/run_morning.py` |

> On Windows, run `python main.py` once manually first so the `data\` folder exists for `run_daily.bat` logs.

## One-Time Backfills

| Script | Purpose | Example |
| --- | --- | --- |
| `scripts/backfill_pe_history.py` | Historical daily PE (resumable, skips holidays & existing dates) | `python scripts/backfill_pe_history.py --years 3` |
| `scripts/backfill_revenue_history.py` | Historical monthly revenue via MOPS | `python scripts/backfill_revenue_history.py --start 202401` |
| `scripts/backfill_volume_core.py` | Recompute `volume_yi_core` (v1.1.0 upgrades only) | `python scripts/backfill_volume_core.py` |

## Data Sources & Outputs

| Category | Feeds | Source |
| --- | --- | --- |
| Market daily | Index, total & media-basis turnover, institutional flows, margin/short | TWSE |
| Stock daily | Institutional flows, margin/short, SBL short sales, OHLCV, PE/PB | TWSE |
| Derivatives & macro | Institutional futures OI (T+1), CBOE VIX (T+1) | TAIFEX / FRED |
| Fundamentals & events | Monthly revenue, income statement, balance sheet, 1,000-lot holders, IR dates | TWSE OpenAPI / TDCC / MOPS |
| Trading calendar | Annual holiday schedule + Taipei City typhoon closures | TWSE / NCDR |

All outputs go to `data/` (git-ignored): `chip.db`, `chip_report_YYYYMMDD.xlsx` (last 90 trading days per daily sheet by default), `weekly_scan_YYYYMMDD.json`, and rotating `app.log`.

## Configuration, Extending & Testing

- **Config** (`config.py`): `DB_PATH`, `EXCEL_PATH`, `JSON_PATH`, `LOG_PATH`, `SLEEP_SEC`, `EXCEL_RECENT_DAYS` (set `None` for full Excel history).
- **Add a data source**: Drop a `DataProvider` subclass into `providers/` with `name`, `pk`, `schema`, and `fetch(date_str)` — auto-discovered with zero changes to `main.py` or `storage.py`.
- **Tests & SBOM**:
  ```bash
  pip install -r requirements-dev.txt
  pytest -v
  python sbom.py   # outputs CycloneDX 1.5 JSON + human-readable Excel to dist/
  ```

## Disclaimer & License

For informational and research purposes only; not investment advice. Not affiliated with TWSE, TAIFEX, TDCC, MOPS, or FRED.

Code is released under the [MIT License](LICENSE). Market data remains subject to each source's terms of use.
