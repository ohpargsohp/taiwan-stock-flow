import logging
import time
from datetime import datetime
from itertools import product

import requests
from bs4 import BeautifulSoup

import config
from core.base import DataProvider
from core.http import TW_TZ, post_response
from core.parsers import roc_to_ymd

log = logging.getLogger(__name__)


class IRConferenceProvider(DataProvider):
    """觀察名單個股法人說明會(法說會)日期(MOPS t100sb02_1)。

    改走鏡像網域 mopsov.twse.com.tw 避免 WAF 擋下。Q4 起連次年度一起查。
    目前只用 TYPEK=sii(上市)查詢;ETF 本身不開法說會,查無資料屬正常現象。
    """

    name = "ir_conference"
    pk = ["stock_id", "conf_date"]
    schema = {
        "stock_id": "TEXT",
        "stock_name": "TEXT",
        "conf_date": "TEXT",  # 法說會日期(起始日),西元 YYYYMMDD
        "conf_time": "TEXT",
        "location": "TEXT",
        "summary": "TEXT",
    }

    def fetch(self, date_str):
        roc_year = int(date_str[:4]) - 1911
        years = [roc_year, roc_year + 1] if date_str[4:6] >= "10" else [roc_year]
        out = []
        for (sid, name), year in product(config.WATCHLIST.items(), years):
            try:
                r = post_response(
                    "https://mopsov.twse.com.tw/mops/web/ajax_t100sb02_1",
                    data={
                        "encodeURIComponent": "1",
                        "step": "1",
                        "firstin": "1",
                        "off": "1",
                        "TYPEK": "sii",
                        "year": str(year),
                        "month": "",
                        "co_id": sid,
                    },
                    timeout=20,
                    encoding="utf-8",
                )
            except requests.RequestException as e:
                log.warning(f"{name}({sid}) 法說會抓取失敗: {e}")
                self.errors.append(f"{name}({sid}) {year}年 {type(e).__name__}")
                time.sleep(config.SLEEP_SEC)
                continue

            soup = BeautifulSoup(r.text, "html.parser")
            body_rows = soup.select("table#myTable tr[data-type='body']")
            if not body_rows and "查無" not in r.text:
                log.warning(f"{name}({sid}) {year}年 法說會回應無法辨識(HTTP {r.status_code})")
                self.errors.append(f"{name}({sid}) {year}年 回應無法辨識")
            for row in body_rows:
                cells = row.find_all("td")
                if len(cells) < 6:
                    continue
                raw_date = cells[2].get_text(strip=True)
                if not raw_date:
                    continue
                conf_date = roc_to_ymd(raw_date)
                if not conf_date:
                    log.warning(f"{name}({sid}) 法說會日期格式無法解析: {raw_date!r}")
                    continue
                out.append({
                    "stock_id": sid,
                    "stock_name": name,
                    "conf_date": conf_date,
                    "conf_time": cells[3].get_text(strip=True),
                    "location": cells[4].get_text(strip=True),
                    "summary": cells[5].get_text(strip=True),
                })
            time.sleep(config.SLEEP_SEC)
        return out

    def describe(self, rows):
        if not rows:
            return None
        today = datetime.now(TW_TZ).strftime("%Y%m%d")
        upcoming = sorted(
            (r for r in rows if r["conf_date"] >= today),
            key=lambda r: r["conf_date"],
        )
        if not upcoming:
            return None
        return "\n".join(
            f"   {r['stock_name']}({r['stock_id']}) 法說會 {r['conf_date']} {r['conf_time']} {r['location']}"
            for r in upcoming[:5]
        )
