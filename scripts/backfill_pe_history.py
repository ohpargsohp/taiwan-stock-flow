"""一次性回補觀察名單個股的歷史 PE(股價/本益比/淨值比),讓
core/analysis.py 的 pe_river()「自建河流圖」一開始就有足夠樣本可用。

支援斷點續跑:預設會自動略過「資料庫已涵蓋所有觀察名單非 ETF 標的」的日期與
TWSE 官方休市日;若要強制重抓已存在日期可加上 --force。

用法:
    python scripts/backfill_pe_history.py            # 回補近 3 年
    python scripts/backfill_pe_history.py --years 5  # 回補近 5 年
    python scripts/backfill_pe_history.py --force    # 強制重抓已存在日期
"""
import argparse
import os
import sys
import time
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8")

import config
from core.calendar import is_trading_day
from core.http import TW_TZ, init_ssl
from core.logging_setup import setup_logging
from core.storage import Storage
from providers.stock_quote import StockQuoteProvider


def _existing_complete_dates(conn, watchlist):
    """回傳 stock_quote 中已包含所有預期個股(排除 00 開頭 ETF)的日期 set。"""
    expected = {sid for sid in watchlist if not sid.startswith("00")}
    if not expected:
        return {
            r[0] for r in conn.execute("SELECT DISTINCT trade_date FROM stock_quote")
        }
    placeholders = ",".join("?" * len(expected))
    rows = conn.execute(
        f"SELECT trade_date, COUNT(DISTINCT stock_id) FROM stock_quote "
        f"WHERE stock_id IN ({placeholders}) GROUP BY trade_date",
        list(expected),
    ).fetchall()
    return {d for d, cnt in rows if cnt >= len(expected)}


def backfill(years=3, sleep_sec=None, force=False):
    setup_logging(getattr(config, "LOG_PATH", None))
    init_ssl()

    sleep_sec = config.SLEEP_SEC if sleep_sec is None else sleep_sec
    store = Storage(config.DB_PATH)
    provider = StockQuoteProvider()
    store.ensure_table(provider)

    done_dates = set() if force else _existing_complete_dates(store.conn, config.WATCHLIST)

    end = datetime.now(TW_TZ)
    start = end - timedelta(days=365 * years)

    fetched, skipped_existing, skipped_holiday, skipped_empty = 0, 0, 0, 0
    d = start
    while d <= end:
        date_str = d.strftime("%Y%m%d")
        if d.weekday() >= 5 or is_trading_day(date_str) is False:
            skipped_holiday += 1
            d += timedelta(days=1)
            continue
        if date_str in done_dates:
            skipped_existing += 1
            d += timedelta(days=1)
            continue

        try:
            rows = provider.fetch(date_str)
        except Exception as e:
            print(f"⚠️ {date_str} 抓取失敗: {e}")
            rows = []
        if rows:
            store.upsert(provider, rows)
            fetched += 1
            if fetched % 20 == 0:
                print(f"   ...已回補 {fetched} 個交易日(最新處理: {date_str})")
        else:
            skipped_empty += 1
        time.sleep(sleep_sec)
        d += timedelta(days=1)

    store.close()
    print(
        f"✅ PE 歷史回補完成:新回補 {fetched} 個交易日,"
        f"已存在略過 {skipped_existing} 天,休市略過 {skipped_holiday} 天,"
        f"無資料/失敗 {skipped_empty} 天"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--years", type=int, default=3, help="回補幾年歷史(預設 3)")
    parser.add_argument("--force", action="store_true", help="強制重抓已存在於資料庫的日期")
    args = parser.parse_args()
    backfill(years=args.years, force=args.force)
