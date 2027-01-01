import logging

from core.base import DataProvider
from core.http import get_json
from core.parsers import field_index, to_num

log = logging.getLogger(__name__)


class MarketInstProvider(DataProvider):
    """大盤三大法人買賣超(BFI82U)。★ 自營商(自行買賣)是核心指標。"""

    name = "market_chip"
    pk = ["trade_date"]
    schema = {
        "trade_date": "TEXT",
        "foreign_net": "REAL",
        "trust_net": "REAL",
        "dealer_self_net": "REAL",
        "dealer_hedge_net": "REAL",
        "dealer_total_net": "REAL",
    }

    def fetch(self, date_str):
        url = f"https://www.twse.com.tw/rwd/zh/fund/BFI82U?response=json&dayDate={date_str}"
        j = get_json(url, timeout=15)
        if j.get("stat") != "OK" or not j.get("data"):
            log.warning(f"{date_str} 大盤無資料(可能休市)")
            return []

        fields = j.get("fields") or []
        name_idx = field_index(fields, "單位名稱", fallback=0)
        diff_idx = field_index(fields, "買賣差額", fallback=3)
        d = {str(row[name_idx]).strip(): row for row in j["data"]}

        def net(key):
            row = d.get(key)
            return round(to_num(row[diff_idx]) / 1e8, 2) if row else 0.0

        self_net = net("自營商(自行買賣)")
        hedge_net = net("自營商(避險)")
        foreign = d.get("外資及陸資(不含外資自營商)") or d.get("外資及陸資")
        foreign_net = round(to_num(foreign[diff_idx]) / 1e8, 2) if foreign else 0.0
        return [{
            "trade_date": date_str,
            "foreign_net": foreign_net,
            "trust_net": net("投信"),
            "dealer_self_net": self_net,
            "dealer_hedge_net": hedge_net,
            "dealer_total_net": round(self_net + hedge_net, 2),
        }]

    def describe(self, rows):
        if not rows:
            return None
        m = rows[0]
        return (
            f"✅ {m['trade_date']} 大盤:自營商(自行買賣) {m['dealer_self_net']:+.2f}億 "
            f"| 避險 {m['dealer_hedge_net']:+.2f}億"
        )
