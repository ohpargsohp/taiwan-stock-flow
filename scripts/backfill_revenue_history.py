"""IMP-4:一次性回補觀察名單個股的歷史月營收,讓 core/analysis.py 的
revenue_streak()「YoY 連續成長/衰退月數」一開始就有真正的歷史月數可用。

providers/monthly_revenue.py 背後的 TWSE OpenAPI(t187ap05_L)端點沒有回溯查詢
能力,這支腳本改用 MOPS「上市公司每月營業收入彙總表」的歷史靜態頁面(t21sc03)。

用法:
    python scripts/backfill_revenue_history.py                 # 回補到 202401(預設)
    python scripts/backfill_revenue_history.py --start 202301  # 自訂起始年月(YYYYMM)
"""
import argparse
import os
import sys
import time
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8")

import requests
from bs4 import BeautifulSoup

import config
from core.http import TW_TZ, get_session, init_ssl
from core.logging_setup import setup_logging
from core.parsers import to_num_or_none
from core.storage import Storage
from providers.monthly_revenue import MonthlyRevenueProvider


def _periods_from(start_period):
    """'202401' -> 逐月產生到「上個月」為止的 'YYYYMM' 字串。"""
    now = datetime.now(TW_TZ)
    year, month = int(start_period[:4]), int(start_period[4:])
    periods = []
    while (year, month) < (now.year, now.month):
        periods.append(f"{year:04d}{month:02d}")
        month += 1
        if month > 12:
            month = 1
            year += 1
    return periods


def fetch_month(period):
    """period 是 'YYYYMM',回傳該月觀察名單個股的月營收 list[dict]。"""
    year, month = int(period[:4]), int(period[4:])
    roc_year = year - 1911
    url = f"https://mopsov.twse.com.tw/nas/t21/sii/t21sc03_{roc_year}_{month}.html"
    try:
        r = get_session().get(url, timeout=20)
    except requests.RequestException as e:
        print(f"⚠️ {period} 抓取失敗: {e}")
        return []
    if r.status_code != 200:
        return []
    r.encoding = "cp950"

    soup = BeautifulSoup(r.text, "lxml")
    tables = soup.find_all("table")
    if not tables:
        return []

    out = []
    for row in tables[0].find_all("tr"):
        cells = [c.get_text(strip=True) for c in row.find_all(["td", "th"])]
        if len(cells) < 10 or cells[0] not in config.WATCHLIST:
            continue
        out.append({
            "period": period,
            "stock_id": cells[0],
            "stock_name": config.WATCHLIST[cells[0]],
            "industry": None,
            "revenue": to_num_or_none(cells[2]),
            "revenue_prev_month": to_num_or_none(cells[3]),
            "revenue_last_year_month": to_num_or_none(cells[4]),
            "revenue_mom_pct": to_num_or_none(cells[5]),
            "revenue_yoy_pct": to_num_or_none(cells[6]),
            "report_date": None,
        })
    return out


def backfill(start_period="202401", sleep_sec=None):
    setup_logging(getattr(config, "LOG_PATH", None))
    init_ssl()

    sleep_sec = config.SLEEP_SEC if sleep_sec is None else sleep_sec
    store = Storage(config.DB_PATH)
    provider = MonthlyRevenueProvider()
    store.ensure_table(provider)

    periods = _periods_from(start_period)
    fetched, skipped = 0, 0
    for period in periods:
        rows = fetch_month(period)
        if rows:
            store.upsert(provider, rows)
            fetched += 1
            print(f"   ...{period} 回補 {len(rows)} 檔")
        else:
            skipped += 1
            print(f"   ...{period} 無資料(頁面不存在或格式不符,略過)")
        time.sleep(sleep_sec)

    store.close()
    print(
        f"✅ 月營收歷史回補完成:共 {len(periods)} 個月,成功 {fetched} 個月,"
        f"略過 {skipped} 個月"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", default="202401", help="回補起始年月 YYYYMM(預設 202401)")
    args = parser.parse_args()
    backfill(start_period=args.start)
