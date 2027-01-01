import logging
import os
import sys
import time
from datetime import datetime

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8")  # Windows 主控台預設 cp950,印中文/emoji 會炸

from dotenv import load_dotenv

load_dotenv()

import config
from core.analysis import (
    MIN_HISTORY_MONTHS,
    MIN_HISTORY_WEEKS,
    count_streak,
    dealer_streak,
    holder_history_count,
    holder_pct_streak,
    pe_river,
    revenue_history_count,
    revenue_streak,
)
from core.calendar import is_trading_day, previous_trading_day
from core.export_json import export_weekly_scan
from core.http import TW_TZ, init_ssl
from core.logging_setup import setup_logging
from core.mailer import send_report
from core.registry import load_providers
from core.report import export_excel
from core.storage import Storage

log = logging.getLogger(__name__)


def _with_date(path, date_str):
    root, ext = os.path.splitext(path)
    return f"{root}_{date_str}{ext}"


MAX_CATCHUP_DAYS = 60  # 單次補抓最多往回幾個交易日,避免久未執行時一次打太多 API


def missing_days(store, p, date_str, days):
    """列出 p 的資料表在 date_str 之前缺的交易日(由舊到新)。至少檢查前 days 個交易日;
    資料表最後一筆比這更舊(停更超過窗口)時,繼續往回找到最後一筆為止,上限 MAX_CATCHUP_DAYS。
    由舊到新補,中途失敗時下次才能從斷點接續,不會留下補不到的缺口。"""
    latest = store.conn.execute(
        f"SELECT MAX(trade_date) FROM {p.name} WHERE trade_date < ?", (date_str,)
    ).fetchone()[0]
    missing = []
    d = date_str
    for i in range(MAX_CATCHUP_DAYS):
        d = previous_trading_day(d)
        if d is None:
            print(f"⚠️ {p.name}: 交易日曆無法判斷,補抓檢查提前停止")
            break
        if i >= days and (latest is None or d <= latest):
            break
        if not store.conn.execute(
            f"SELECT 1 FROM {p.name} WHERE trade_date = ? LIMIT 1", (d,)
        ).fetchone():
            missing.append(d)
    return missing[::-1]


def catchup(store, p, date_str, days):
    """補抓 missing_days() 列出的日期(見 core/base.py catchup_days)。
    單一歷史日失敗時記入 p.errors 並繼續補其餘日期,不中斷整個回補。"""
    filled = []
    for d in missing_days(store, p, date_str, days):
        try:
            rows = p.fetch(d)
            store.upsert(p, rows)
            if rows:
                filled.append(d)
        except Exception as e:
            log.warning(f"{p.name} 補抓 {d} 失敗: {e}")
            p.errors.append(f"補抓 {d} 失敗({type(e).__name__})")
        time.sleep(config.SLEEP_SEC)
    if filled:
        print(f"🔁 {p.name}: 補抓 {len(filled)} 個交易日 {min(filled)}~{max(filled)}")
    return filled


def run(date_str=None):
    setup_logging(getattr(config, "LOG_PATH", None))
    init_ssl()

    date_str = date_str or datetime.now(TW_TZ).strftime("%Y%m%d")

    trading_day = is_trading_day(date_str)
    if trading_day is False:
        print(f"📅 {date_str} 為休市日(週末/國定假日/臺北市天然災害停止上班),當天各資料源預期不會有新資料")
    elif trading_day is None:
        print(f"📅 {date_str} 是否為交易日目前無法判斷(交易日曆抓取失敗或不涵蓋此年度)")

    store = Storage(config.DB_PATH)

    # 單一資料源失敗(例如 TWSE 逾時)不中斷其他資料源與報表輸出,
    # 失敗原因收集起來寫進 JSON 的 data_quality.unavailable。
    fetch_errors = {}
    for p in load_providers():
        store.ensure_table(p)
        try:
            rows = p.fetch(date_str)
            store.upsert(p, rows)
            msg = p.describe(rows)
            print(msg if msg else f"✅ {p.name}: {len(rows)} 筆")
            time.sleep(config.SLEEP_SEC)
            if p.catchup_days:
                catchup(store, p, date_str, p.catchup_days)
        except Exception as e:
            log.exception(f"{p.name} 抓取失敗")
            print(f"❌ {p.name}: 抓取失敗({type(e).__name__}),略過並繼續其他資料源")
            p.errors.append(type(e).__name__)
        if p.errors:
            fetch_errors[p.name] = p.errors

    streak = dealer_streak(store.conn, 6, as_of=date_str)
    if streak:
        signs = ["買" if v > 0 else ("賣" if v < 0 else "平") for _, v in streak]
        print(f"\n🆕 自營商(自行買賣)近{len(signs)}日:{' '.join(signs)}")
        streak_days, direction = count_streak(streak, "買", "賣")
        if streak_days >= 5 and direction:
            print(f"⚠️ 連{streak_days}日同向{direction}超 = 強烈訊號")

    vix_row = store.conn.execute(
        "SELECT trade_date, vix FROM market_vix WHERE trade_date <= ? ORDER BY trade_date DESC LIMIT 1",
        (date_str,),
    ).fetchone()
    if vix_row and vix_row[1] > 35:
        print(f"🚨 VIX {vix_row[1]:.2f} > 35,市場極度恐慌")

    max_rev_period = date_str[:6]
    for sid, name in config.WATCHLIST.items():
        if revenue_history_count(store.conn, sid, max_period=max_rev_period) >= MIN_HISTORY_MONTHS:
            rev_rows = revenue_streak(store.conn, sid, 6, max_period=max_rev_period)
            months, direction = count_streak(rev_rows, "正", "負")
            if months >= 3 and direction:
                print(f"📈 {name}({sid}) 月營收YoY連續{months}個月{direction}成長")

        river = pe_river(store.conn, sid, as_of=date_str)
        if river and river["sample_days"] >= 60:
            pct = river["percentile"]
            if pct <= 10 or pct >= 90:
                zone = "低檔" if pct <= 10 else "高檔"
                print(
                    f"📊 {name}({sid}) PE {river['current_pe']} 落在自建歷史第{pct}百分位"
                    f"({zone},樣本{river['sample_days']}天)"
                )

        if holder_history_count(store.conn, sid, as_of=date_str) >= MIN_HISTORY_WEEKS:
            holder_rows = holder_pct_streak(store.conn, sid, 6, as_of=date_str)
            weeks, direction = count_streak(holder_rows, "增", "減")
            if weeks >= 3 and direction:
                print(f"👥 {name}({sid}) 千張大戶佔比連續{weeks}週{direction}")

    store.close()

    excel_path = _with_date(config.EXCEL_PATH, date_str)
    export_excel(
        config.DB_PATH,
        excel_path,
        recent_days=getattr(config, "EXCEL_RECENT_DAYS", None),
    )
    print(f"📊 報表已輸出: {excel_path}")

    json_path = _with_date(config.JSON_PATH, date_str)
    export_weekly_scan(config.DB_PATH, json_path, date_str, fetch_errors)
    print(f"🧾 判讀用 JSON 已輸出: {json_path}")

    try:
        send_report([json_path, excel_path])
    except Exception as e:
        print(f"⚠️ 寄信失敗,但資料已正確寫入 {excel_path} / {json_path}:{e}")


if __name__ == "__main__":
    # 用法:python main.py            → 抓今天
    #       python main.py 20260713   → 抓指定日(revision draft/final 由
    #                                    export_json.py 自動比對執行日與 as_of 推算,
    #                                    不需要手動指定,見 core/export_json.py)
    run(sys.argv[1] if len(sys.argv) > 1 else None)
