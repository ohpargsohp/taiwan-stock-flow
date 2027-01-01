import csv
import io
import logging

import config
from core.base import DataProvider
from core.http import get_response
from core.parsers import to_num

log = logging.getLogger(__name__)

BIG_HOLDER_LEVEL = "15"  # TDCC 持股分級 15 = 持股 1,000,001 股(1,000張)以上,市場慣稱「千張大戶」
TOTAL_LEVEL = "17"       # TDCC 持股分級 17 = 合計(全體集保股數,比例固定 100%)


class HolderDistributionProvider(DataProvider):
    """集保戶股權分散表(TDCC OpenData id=1-5),取千張大戶(分級15)佔集保庫存比例。
    SSL 信任庫由 core.http.init_ssl() 統一初始化(不再於 import 階段全域注入)。"""

    name = "holder_distribution"
    pk = ["trade_date", "stock_id"]
    schema = {
        "trade_date": "TEXT",
        "stock_id": "TEXT",
        "stock_name": "TEXT",
        "big_holder_count": "INTEGER",   # 千張大戶人數
        "big_holder_shares": "INTEGER",  # 千張大戶合計股數
        "big_holder_pct": "REAL",        # 千張大戶佔集保庫存比例(%)
        "total_holders": "INTEGER",      # 全體集保人數
    }

    def fetch(self, date_str):
        url = "https://opendata.tdcc.com.tw/getOD.ashx?id=1-5"
        r = get_response(url, timeout=30, encoding="utf-8-sig")

        by_stock = {}
        reader = csv.reader(io.StringIO(r.text))
        next(reader, None)  # header
        for row in reader:
            if len(row) < 6:
                continue
            data_date, sid, level, count, shares, pct = row[:6]
            sid = sid.strip()
            if sid not in config.WATCHLIST:
                continue
            by_stock.setdefault(sid, {"_date": data_date.strip()})[level.strip()] = {
                "count": int(to_num(count)),
                "shares": int(to_num(shares)),
                "pct": to_num(pct),
            }

        if not by_stock:
            log.warning("集保股權分散表無觀察名單資料")
            return []

        actual_date = next(iter(by_stock.values()))["_date"]
        if actual_date != date_str:
            log.warning(
                f"集保股權分散表僅提供最新一期({actual_date}),"
                f"與請求日期({date_str})不同,已依實際日期存檔"
            )

        out = []
        for sid, levels in by_stock.items():
            big = levels.get(BIG_HOLDER_LEVEL)
            total = levels.get(TOTAL_LEVEL)
            if not big or not total:
                continue
            out.append({
                "trade_date": actual_date,
                "stock_id": sid,
                "stock_name": config.WATCHLIST[sid],
                "big_holder_count": big["count"],
                "big_holder_shares": big["shares"],
                "big_holder_pct": big["pct"],
                "total_holders": total["count"],
            })
        return out

    def describe(self, rows):
        if not rows:
            return None
        return "\n".join(
            f"   {r['stock_name']}({r['stock_id']}) 千張大戶佔比 {r['big_holder_pct']:.2f}%"
            f"(人數 {r['big_holder_count']:,})"
            for r in rows
        )
