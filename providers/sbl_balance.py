import logging

import config
from core.base import DataProvider
from core.http import get_json
from core.parsers import field_index, to_num

log = logging.getLogger(__name__)


class SblBalanceProvider(DataProvider):
    """個股借券賣出餘額(TWT93U),僅取 config.WATCHLIST 內的股票。
    同一列前半段是融券,後半段才是借券賣出——這支只取後半段,單位為「股」。"""

    name = "sbl_balance"
    pk = ["trade_date", "stock_id"]
    catchup_days = 10  # TWSE 約 21:00 後才公布,20:00 排程當天抓不到,隔天補抓(見 core/base.py)
    schema = {
        "trade_date": "TEXT",
        "stock_id": "TEXT",
        "stock_name": "TEXT",
        "sbl_balance": "INTEGER",      # 借券賣出今日餘額(股)
        "sbl_balance_chg": "INTEGER",  # 較前日增減(股)
        "sbl_sell": "INTEGER",         # 當日借券賣出(股)
        "sbl_return": "INTEGER",       # 當日還券(股)
    }

    def fetch(self, date_str):
        url = f"https://www.twse.com.tw/rwd/zh/marginTrading/TWT93U?date={date_str}&response=json"
        j = get_json(url, timeout=20)
        if j.get("stat") != "OK":
            log.warning(f"{date_str} 借券賣出餘額無資料(可能休市)")
            return []

        fields = j.get("fields") or []
        id_idx = field_index(fields, "股票代號", "證券代號", "代號", fallback=0)
        # TWT93U 有兩個「前日餘額」:第 0 個是融券,第 1 個是借券賣出
        prev_idx = field_index(fields, "前日餘額", occurrence=1, fallback=8)
        sell_idx = field_index(fields, "當日賣出", fallback=9)
        ret_idx = field_index(fields, "當日還券", fallback=10)
        bal_idx = field_index(fields, "當日餘額", fallback=12)

        out = []
        for row in j.get("data") or []:
            sid = str(row[id_idx]).strip()
            if sid not in config.WATCHLIST:
                continue
            sbl_prev = int(to_num(row[prev_idx]))
            sbl_sell = int(to_num(row[sell_idx]))
            sbl_return = int(to_num(row[ret_idx]))
            sbl_bal = int(to_num(row[bal_idx]))
            out.append({
                "trade_date": date_str,
                "stock_id": sid,
                "stock_name": config.WATCHLIST[sid],
                "sbl_balance": sbl_bal,
                "sbl_balance_chg": sbl_bal - sbl_prev,
                "sbl_sell": sbl_sell,
                "sbl_return": sbl_return,
            })
        return out

    def describe(self, rows):
        if not rows:
            return None
        return "\n".join(
            f"   {r['stock_name']}({r['stock_id']}) 借券賣出餘額 {r['sbl_balance']:,}股"
            f"({r['sbl_balance_chg']:+,})"
            for r in rows
        )
