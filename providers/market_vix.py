import logging
import os

from core.base import DataProvider
from core.http import get_json
from core.parsers import to_num_or_none

log = logging.getLogger(__name__)


class MarketVixProvider(DataProvider):
    """CBOE VIX 恐慌指數(FRED 官方序列 VIXCLS),用來判斷「VIX > 35」這類
    極端恐慌的總經條件單訊號。

    需在 .env 設定 FRED_API_KEY,未設定則印警告並略過,不中斷主流程。
    實際存檔日期依 FRED 回傳的 observation date 為準,不強求等於 date_str。
    """

    name = "market_vix"
    pk = ["trade_date"]
    schema = {
        "trade_date": "TEXT",
        "vix": "REAL",
    }

    def fetch(self, date_str):
        api_key = os.environ.get("FRED_API_KEY")
        if not api_key:
            log.warning("未設定 FRED_API_KEY,略過 VIX 抓取")
            return []

        url = "https://api.stlouisfed.org/fred/series/observations"
        params = {
            "series_id": "VIXCLS",
            "api_key": api_key,
            "file_type": "json",
            "sort_order": "desc",
            "limit": 5,
        }
        data = get_json(url, params=params, timeout=20)

        obs = next(
            (o for o in data.get("observations", []) if o.get("value") not in (None, ".")),
            None,
        )
        if not obs:
            err = data.get("error_message") or "無有效觀測值"
            log.warning(f"VIX 無有效資料: {err}")
            self.errors.append(str(err))
            return []

        vix_val = to_num_or_none(obs.get("value"))
        if vix_val is None:
            self.errors.append(f"無法解析數值({obs.get('value')!r})")
            return []

        return [{
            "trade_date": obs["date"].replace("-", ""),
            "vix": vix_val,
        }]

    def describe(self, rows):
        if not rows:
            return None
        r = rows[0]
        alert = " 🚨 VIX>35 極端恐慌" if r["vix"] > 35 else ""
        return f"   VIX {r['vix']:.2f}{alert}"
