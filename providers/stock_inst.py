import logging

import config
from core.base import DataProvider
from core.http import get_json
from core.parsers import field_index, to_num

log = logging.getLogger(__name__)


def _to_lots(s):
    """T86 回傳單位是「股」,個股慣例以「張」(1張=1000股)呈現。"""
    return int(round(to_num(s) / 1000))


class StockInstProvider(DataProvider):
    """個股三大法人買賣超(T86),僅取 config.WATCHLIST 內的股票。"""

    name = "stock_chip"
    pk = ["trade_date", "stock_id"]
    schema = {
        "trade_date": "TEXT",
        "stock_id": "TEXT",
        "stock_name": "TEXT",
        "foreign_net": "INTEGER",
        "trust_net": "INTEGER",
        "dealer_self_net": "INTEGER",
        "dealer_hedge_net": "INTEGER",
    }

    def fetch(self, date_str):
        url = f"https://www.twse.com.tw/rwd/zh/fund/T86?response=json&date={date_str}&selectType=ALL"
        j = get_json(url, timeout=20)
        if j.get("stat") != "OK" or not j.get("data"):
            log.warning(f"{date_str} 個股無資料(可能休市)")
            return []

        fields = j.get("fields") or []
        id_idx = field_index(fields, "證券代號", "股票代號", fallback=0)
        foreign_idx = field_index(
            fields,
            "外陸資買賣超股數(不含外資自營商)",
            contains=("外陸資", "買賣超", "不含外資自營商"),
            fallback=4,
        )
        trust_idx = field_index(
            fields, "投信買賣超股數", contains=("投信", "買賣超"), fallback=10
        )
        dealer_self_idx = field_index(
            fields, "自營商買賣超股數(自行買賣)", contains=("自營商", "買賣超", "自行買賣"), fallback=14
        )
        dealer_hedge_idx = field_index(
            fields, "自營商買賣超股數(避險)", contains=("自營商", "買賣超", "避險"), fallback=17
        )

        out = []
        for row in j["data"]:
            sid = str(row[id_idx]).strip()
            if sid in config.WATCHLIST:
                out.append({
                    "trade_date": date_str,
                    "stock_id": sid,
                    "stock_name": config.WATCHLIST[sid],
                    "foreign_net": _to_lots(row[foreign_idx]),
                    "trust_net": _to_lots(row[trust_idx]),
                    "dealer_self_net": _to_lots(row[dealer_self_idx]),
                    "dealer_hedge_net": _to_lots(row[dealer_hedge_idx]),
                })
        return out

    def describe(self, rows):
        if not rows:
            return None
        return "\n".join(
            f"   {r['stock_name']}({r['stock_id']}) 自營自行 {r['dealer_self_net']:+d}張"
            for r in rows
        )
