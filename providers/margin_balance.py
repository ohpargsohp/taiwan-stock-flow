import logging

import config
from core.base import DataProvider
from core.parsers import field_index, to_num
from providers._mi_margn import fetch_mi_margn

log = logging.getLogger(__name__)


class MarginBalanceProvider(DataProvider):
    """個股融資融券餘額(MI_MARGN),僅取 config.WATCHLIST 內的股票。
    跟 market_margin.py 共用同一個 API 回應(見 providers/_mi_margn.py)。"""

    name = "margin_balance"
    pk = ["trade_date", "stock_id"]
    catchup_days = 10  # TWSE 約 21:00 後才公布,20:00 排程當天抓不到,隔天補抓(見 core/base.py)
    schema = {
        "trade_date": "TEXT",
        "stock_id": "TEXT",
        "stock_name": "TEXT",
        "margin_balance": "INTEGER",      # 融資今日餘額(張)
        "margin_balance_chg": "INTEGER",  # 融資餘額較前日增減(張)
        "short_balance": "INTEGER",       # 融券今日餘額(張)
        "short_balance_chg": "INTEGER",   # 融券餘額較前日增減(張)
    }

    def fetch(self, date_str):
        j = fetch_mi_margn(date_str)
        if j.get("stat") != "OK" or len(j.get("tables", [])) < 2:
            log.warning(f"{date_str} 融資融券無資料(可能休市)")
            return []

        table = j["tables"][1]
        fields = table.get("fields") or []
        id_idx = field_index(fields, "代號", "股票代號", "證券代號", fallback=0)
        # tables[1] 有兩組「前日餘額/今日餘額」:第 0 組是融資,第 1 組是融券
        m_prev_idx = field_index(fields, "前日餘額", occurrence=0, fallback=5)
        m_bal_idx = field_index(fields, "今日餘額", occurrence=0, fallback=6)
        s_prev_idx = field_index(fields, "前日餘額", occurrence=1, fallback=11)
        s_bal_idx = field_index(fields, "今日餘額", occurrence=1, fallback=12)

        out = []
        for row in table.get("data") or []:
            sid = str(row[id_idx]).strip()
            if sid in config.WATCHLIST:
                margin_prev, margin_bal = int(to_num(row[m_prev_idx])), int(to_num(row[m_bal_idx]))
                short_prev, short_bal = int(to_num(row[s_prev_idx])), int(to_num(row[s_bal_idx]))
                out.append({
                    "trade_date": date_str,
                    "stock_id": sid,
                    "stock_name": config.WATCHLIST[sid],
                    "margin_balance": margin_bal,
                    "margin_balance_chg": margin_bal - margin_prev,
                    "short_balance": short_bal,
                    "short_balance_chg": short_bal - short_prev,
                })
        return out

    def describe(self, rows):
        if not rows:
            return None
        return "\n".join(
            f"   {r['stock_name']}({r['stock_id']}) 融資餘額 {r['margin_balance']:,}張"
            f"({r['margin_balance_chg']:+d}) | 融券餘額 {r['short_balance']:,}張({r['short_balance_chg']:+d})"
            for r in rows
        )
