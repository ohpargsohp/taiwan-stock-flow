import logging

from core.base import DataProvider
from core.parsers import field_index, to_num
from providers._mi_margn import fetch_mi_margn

log = logging.getLogger(__name__)


class MarketMarginProvider(DataProvider):
    """全市場融資融券餘額(散戶槓桿總量),同一支 MI_MARGN API 的 tables[0]
    (跟 providers/margin_balance.py 抓的 tables[1] 共用快取)。"""

    name = "market_margin"
    pk = ["trade_date"]
    catchup_days = 10  # TWSE 約 21:00 後才公布,20:00 排程當天抓不到,隔天補抓(見 core/base.py)
    schema = {
        "trade_date": "TEXT",
        "margin_balance_lots": "INTEGER",      # 融資今日餘額(張)
        "margin_balance_lots_chg": "INTEGER",  # 較前日增減(張)
        "short_balance_lots": "INTEGER",       # 融券今日餘額(張)
        "short_balance_lots_chg": "INTEGER",   # 較前日增減(張)
        "margin_balance_yi": "REAL",           # 融資金額今日餘額(億元)
        "margin_balance_yi_chg": "REAL",       # 較前日增減(億元)
    }

    def fetch(self, date_str):
        j = fetch_mi_margn(date_str)
        if j.get("stat") != "OK" or len(j.get("tables", [])) < 1:
            log.warning(f"{date_str} 全市場融資融券無資料(可能休市)")
            return []

        table = j["tables"][0]
        fields = table.get("fields") or []
        item_idx = field_index(fields, "項目", fallback=0)
        prev_idx = field_index(fields, "前日餘額", fallback=4)
        bal_idx = field_index(fields, "今日餘額", fallback=5)

        d = {str(row[item_idx]).strip(): row for row in table.get("data") or []}
        margin = d.get("融資(交易單位)")
        short = d.get("融券(交易單位)")
        amount = d.get("融資金額(仟元)")
        if not (margin and short and amount):
            return []

        margin_bal, margin_prev = to_num(margin[bal_idx]), to_num(margin[prev_idx])
        short_bal, short_prev = to_num(short[bal_idx]), to_num(short[prev_idx])
        amt_bal, amt_prev = to_num(amount[bal_idx]) / 1e5, to_num(amount[prev_idx]) / 1e5  # 仟元 -> 億元

        return [{
            "trade_date": date_str,
            "margin_balance_lots": int(margin_bal),
            "margin_balance_lots_chg": int(margin_bal - margin_prev),
            "short_balance_lots": int(short_bal),
            "short_balance_lots_chg": int(short_bal - short_prev),
            "margin_balance_yi": round(amt_bal, 2),
            "margin_balance_yi_chg": round(amt_bal - amt_prev, 2),
        }]

    def describe(self, rows):
        if not rows:
            return None
        m = rows[0]
        return (
            f"🏦 {m['trade_date']} 全市場融資餘額 {m['margin_balance_yi']:,.2f}億"
            f"({m['margin_balance_yi_chg']:+.2f}) | {m['margin_balance_lots']:,}張"
            f"({m['margin_balance_lots_chg']:+d})"
        )
