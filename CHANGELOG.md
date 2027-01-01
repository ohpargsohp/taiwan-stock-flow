# Changelog

All notable changes to `taiwan-stock-flow` are documented here.

## v1.3.0

Changes since v1.2.0:

### Fixed
- **Balance sheet skip logic**: `BalanceSheetProvider` now skips the API only when all expected non-ETF watchlist stocks already have the current period stored, preventing newly added or late-filing companies from being skipped for the entire quarter.
- **Lunar New Year & multi-day typhoon calendar handling**: `previous_trading_day()` now looks back up to 25 calendar days (covering 11–12 day CNY closures), and `_load_typhoon_closures()` parses all dates in multi-day notices plus Dec→Jan year rollovers.
- **Silent provider error swallowing**: All single-endpoint providers now propagate HTTP/parse failures to `main.py` so `data_quality.unavailable` reliably records outages; `catchup()` catches per-day errors into `p.errors` without aborting remaining catch-up days.
- **Zero-value streaks & console threshold parity**: `count_streak()` now treats `0` / flat deltas (such as unchanged weekly 1,000-lot holder share) as neutral `(0, None)` instead of negative; console alerts in `main.py` now enforce the same `MIN_HISTORY_MONTHS` / `MIN_HISTORY_WEEKS` guards as JSON.
- **Historical JSON date isolation & watchlist completeness**: `build_weekly_scan()` bounds all queries by `<= date_str` when regenerating past dates, drives `watchlist` from `config.WATCHLIST` so stocks with zero T86 institutional volume do not vanish, adds `stale` checks for `stock_chip`, `stock_quote`, and `stock_price_action`, and adds cross-table `inconsistent` checks (same-day close mismatch & income-statement/balance-sheet period mismatch).
- **TWSE column-index fragility & `"-"` parsing crashes**: Replaced hardcoded column indices across TWSE providers with `fields` header-name lookup (`core/parsers.py`) and safe numeric conversion that handles `"-"` / `"--"`.

### Added
- **Shared HTTP, parser & logging layers**: `core/http.py` (reusable `Session` with `429/5xx` retry/backoff, `raise_for_status()`, `TW_TZ`, explicit `init_ssl()`), `core/parsers.py`, and `core/logging_setup.py` (timestamped rotating `data/app.log`). Added polite sub-request delay between the 5 `market_index` turnover sub-reports.
- **Atomic SQLite schema migration**: `Storage.ensure_table()` detects added/removed columns and primary-key changes, migrating via a temporary table with rollback protection.
- **Automated test suite & GitHub Actions CI/Release**: 27 offline `pytest` unit tests under `tests/`, `pyproject.toml`, `requirements-dev.txt`, `.env.example`, `.github/workflows/ci.yml` (Python 3.10 & 3.12), and tag-based `.github/workflows/release.yml`.
- **Operational controls**: `EXCEL_RECENT_DAYS = 90` in `config.py` keeps daily Excel attachments compact; `scripts/backfill_pe_history.py` now skips holidays and already-complete dates (resumable, with `--force` override).
- **Project polish**: Renamed to `taiwan-stock-flow`, added MIT license, pinned dependency version ranges, and rewrote concise bilingual READMEs (`README.md` / `README.zh-TW.md`) with Mermaid architecture and dual-schedule diagrams.

### Upgrading
1. Run `pip install -r requirements.txt` to sync pinned dependency ranges (and `pip install -r requirements-dev.txt` if running `pytest`).
2. Daily Excel reports now default to the most recent 90 trading days per daily sheet (`EXCEL_RECENT_DAYS = 90` in `config.py`); set it to `None` to restore full-history Excel exports.

---

### 繁體中文重點摘要
- **P0 資料正確性修復**：修正資產負債表季中加股／晚申報被整季略過；春節回溯交易日拉長至 25 天並支援多日／跨年颱風假；8 支 provider 改統一回報失敗不靜默吞例外；修正 `0` 值被誤判負向連續訊號；JSON 補齊 `<= date_str` 歷史日期邊界、`WATCHLIST` 驅動防 T86 消失，以及個股 `stale` 與跨表 `inconsistent` 檢查；全面改用 TWSE 表頭名稱取欄與安全數值解析防 `"-"` 崩潰。
- **P1 架構與工程化**：抽出共用 `core/http.py`（重試退避與顯式 TLS）、`core/parsers.py`、`core/logging_setup.py`（自動輪替日誌）與統一 `TW_TZ` 時區；強化 SQLite 原子 Schema 搬遷；新增 27 項 `pytest` 單元測試與 GitHub Actions CI／自動發版；Excel 預設限制近 90 個交易日；PE 回補支援斷點續跑與跳過休市；精簡雙語 README 並加入 Mermaid 架構與雙排程圖。
