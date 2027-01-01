import logging

import config
from core.base import DataProvider
from core.http import get_json
from core.parsers import field_index, to_num_or_none

log = logging.getLogger(__name__)


class StockQuoteProvider(DataProvider):
    """個股收盤價 + 本益比 + 股價淨值比(BWIBBU_d),僅取 config.WATCHLIST 內的股票。
    無獲利公司本益比為'-',會存成 NULL,不是 0——別把「沒有」讀成「PE=0」。"""

    name = "stock_quote"
    pk = ["trade_date", "stock_id"]
    schema = {
        "trade_date": "TEXT",
        "stock_id": "TEXT",
        "stock_name": "TEXT",
        "close": "REAL",
        "dividend_yield": "REAL",
        "pe": "REAL",
        "pb": "REAL",
    }

    def fetch(self, date_str):
        url = (
            f"https://www.twse.com.tw/rwd/zh/afterTrading/BWIBBU_d"
            f"?response=json&date={date_str}&selectType=ALL"
        )
        j = get_json(url, timeout=20)
        if j.get("stat") != "OK" or not j.get("data"):
            log.warning(f"{date_str} 個股股價/本益比無資料(可能休市)")
            return []

        fields = j.get("fields") or []
        id_idx = field_index(fields, "證券代號", "股票代號", fallback=0)
        close_idx = field_index(fields, "收盤價", fallback=2)
        yield_idx = field_index(fields, "殖利率(%)", contains=("殖利率",), fallback=3)
        pe_idx = field_index(fields, "本益比", fallback=5)
        pb_idx = field_index(fields, "股價淨值比", fallback=6)

        out = []
        for row in j["data"]:
            sid = str(row[id_idx]).strip()
            if sid in config.WATCHLIST:
                out.append({
                    "trade_date": date_str,
                    "stock_id": sid,
                    "stock_name": config.WATCHLIST[sid],
                    "close": to_num_or_none(row[close_idx]),
                    "dividend_yield": to_num_or_none(row[yield_idx]),
                    "pe": to_num_or_none(row[pe_idx]),
                    "pb": to_num_or_none(row[pb_idx]),
                })
        return out

    def describe(self, rows):
        if not rows:
            return None
        return "\n".join(
            f"   {r['stock_name']}({r['stock_id']}) 收盤 {r['close']} "
            f"| PE {r['pe'] if r['pe'] is not None else '—'} "
            f"| PB {r['pb'] if r['pb'] is not None else '—'}"
            for r in rows
        )
