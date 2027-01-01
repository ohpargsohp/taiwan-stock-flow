import logging
import time

from core.base import DataProvider
from core.http import get_json
from core.parsers import field_index, roc_to_ymd, to_num

log = logging.getLogger(__name__)

# FMTQIK 的成交金額官方註明「含大盤、零股、盤後定價及鉅額交易」,
# 扣除以下 5 張明細表的合計列即與中央社等媒體引用的「一般交易時段」口徑一致。
AFTER_HOURS_URL = "https://www.twse.com.tw/rwd/zh/afterTrading/BFT41U?response=json&date={date}&selectType=ALL"
INTRADAY_ODD_LOT_URL = "https://www.twse.com.tw/rwd/zh/afterTrading/TWTC7U?response=json&date={date}&selectType=ALL"
ODD_LOT_URL = "https://www.twse.com.tw/rwd/zh/afterTrading/TWT53U?response=json&date={date}&selectType=ALL"
BLOCK_TRADE_URL = "https://www.twse.com.tw/rwd/zh/block/BFIAUU?response=json&date={date}&selectType=S"
BLOCK_BASKET_URL = "https://www.twse.com.tw/rwd/zh/block/BFIAUU?response=json&date={date}&selectType=M"

# (網址, 成交金額欄位索引備援, 是否允許當天沒有任何成交)——鉅額交易可能整天掛零,零股/盤後定價不會
EXCLUDED_REPORTS = [
    (AFTER_HOURS_URL, 4, False),
    (INTRADAY_ODD_LOT_URL, 4, False),
    (ODD_LOT_URL, 4, False),
    (BLOCK_TRADE_URL, 5, True),
    (BLOCK_BASKET_URL, 5, True),
]

SUB_REQUEST_SLEEP_SEC = 1.0  # 連續打 5 張 TWSE 明細表之間的禮貌間隔,降低限流風險


def _fetch_total_value(date_str, url, value_idx, may_be_empty):
    """抓 TWSE 明細表,回傳表尾『合計/總計』列的成交金額(元)。
    抓不到回 None——當成 0 會讓 core 少扣一塊卻看不出來。"""
    try:
        j = get_json(url.format(date=date_str), timeout=20)
        fields = j.get("fields") or []
        idx = field_index(fields, "成交金額", contains=("成交金額",), fallback=value_idx)
        data = j.get("data") or []
        for row in data:
            if any(str(c).strip() in ("合計", "總計") for c in row[:2]):  # 序號欄是 int
                return to_num(row[idx])
    except Exception as e:
        log.warning(f"{date_str} 明細表抓取失敗({url}): {e}")
        return None
    if may_be_empty and not data:
        return 0.0
    log.warning(f"{date_str} 明細表找不到合計列({url})")
    return None


def fetch_core_volume_yi(date_str, volume_yi, sleep_sec=SUB_REQUEST_SLEEP_SEC):
    """總成交金額扣除零股(盤中+盤後)、盤後定價、鉅額(單一證券+股票組合),單位億元。
    任何一塊抓不到就回 None,不輸出口徑不完整的數字。"""
    parts = []
    for i, report in enumerate(EXCLUDED_REPORTS):
        if i > 0 and sleep_sec > 0:
            time.sleep(sleep_sec)
        parts.append(_fetch_total_value(date_str, *report))
    if None in parts:
        return None
    return round(volume_yi - sum(parts) / 1e8, 2)


class MarketIndexProvider(DataProvider):
    """大盤(發行量加權股價指數)收盤/漲跌/成交量(FMTQIK,月資料依日期過濾)。"""

    name = "market_index"
    pk = ["trade_date"]
    schema = {
        "trade_date": "TEXT",
        "close": "REAL",
        "change_pts": "REAL",
        "change_pct": "REAL",
        "volume_yi": "REAL",        # 成交金額,億元(FMTQIK 總額:大盤+零股+盤後定價+鉅額)
        "volume_yi_core": "REAL",   # 扣除零股(盤中+盤後)/盤後定價/鉅額(單一+組合),即媒體引用的口徑
    }

    def fetch(self, date_str):
        url = f"https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK?response=json&date={date_str}"
        j = get_json(url, timeout=20)
        if j.get("stat") != "OK" or not j.get("data"):
            log.warning(f"{date_str} 大盤指數無資料(可能休市)")
            return []

        fields = j.get("fields") or []
        date_idx = field_index(fields, "日期", fallback=0)
        val_idx = field_index(fields, "成交金額", fallback=2)
        close_idx = field_index(fields, "發行量加權股價指數", fallback=4)
        chg_idx = field_index(fields, "漲跌點數", fallback=5)

        row = next((r for r in j["data"] if roc_to_ymd(r[date_idx]) == date_str), None)
        if not row:
            return []

        close = to_num(row[close_idx])
        change_pts = to_num(row[chg_idx])
        prev_close = close - change_pts
        volume_yi = round(to_num(row[val_idx]) / 1e8, 2)

        return [{
            "trade_date": date_str,
            "close": close,
            "change_pts": change_pts,
            "change_pct": round(change_pts / prev_close * 100, 2) if prev_close else 0,
            "volume_yi": volume_yi,
            "volume_yi_core": fetch_core_volume_yi(date_str, volume_yi),
        }]

    def describe(self, rows):
        if not rows:
            return None
        m = rows[0]
        core = f"{m['volume_yi_core']:,.0f}億" if m["volume_yi_core"] is not None else "—"
        return (
            f"📈 {m['trade_date']} 大盤指數 {m['close']:,.2f} "
            f"({m['change_pts']:+.2f}, {m['change_pct']:+.2f}%) "
            f"成交金額 {m['volume_yi']:,.0f}億(媒體口徑 {core})"
        )
