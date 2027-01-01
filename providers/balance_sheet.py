import logging
import sqlite3
from datetime import date, datetime

import config
from core.base import DataProvider
from core.http import get_json
from core.parsers import first_value, roc_to_ymd, to_num_or_none

log = logging.getLogger(__name__)


def _expected_period(date_str):
    """t187ap07_L_ci 沒有日期參數,永遠只回傳「目前已揭露的最新一期」,
    依台灣財報法定申報截止日(Q1 5/15、H1(Q2) 8/14、Q3 11/14、年報(Q4) 次年 3/31)
    反推 date_str 當下「應該」是哪一期。"""
    d = datetime.strptime(date_str, "%Y%m%d").date()
    y = d.year
    if d <= date(y, 3, 31):
        return f"{y - 1}Q3"
    if d <= date(y, 5, 15):
        return f"{y - 1}Q4"
    if d <= date(y, 8, 14):
        return f"{y}Q1"
    if d <= date(y, 11, 14):
        return f"{y}Q2"
    return f"{y}Q3"


class BalanceSheetProvider(DataProvider):
    """上市公司資產負債表-一般業(t187ap07_L_ci),僅取 config.WATCHLIST 內的公司。
    負債比率由這支 provider 自行計算。金融、證券期貨、保險、金控等特殊產業暫不支援,
    ETF(如 0050)不編製財報。"""

    name = "balance_sheet"
    pk = ["period", "stock_id"]
    schema = {
        "period": "TEXT",               # 例如 '2026Q1'
        "stock_id": "TEXT",
        "stock_name": "TEXT",
        "fiscal_year": "TEXT",
        "fiscal_quarter": "TEXT",
        "current_assets": "REAL",       # 流動資產(仟元)
        "total_assets": "REAL",         # 資產總額(仟元)
        "current_liabilities": "REAL",  # 流動負債(仟元)
        "total_liabilities": "REAL",    # 負債總額(仟元)
        "total_equity": "REAL",         # 權益總額(仟元)
        "debt_ratio": "REAL",           # 負債比率(%),自行計算 = 負債總額/資產總額
        "book_value_per_share": "REAL", # 每股參考淨值(元)
        "report_date": "TEXT",          # 出表日期 YYYYMMDD
    }

    def _existing_rows(self, period):
        """用獨立唯讀連線查詢資料庫是否已涵蓋觀察名單當期資料。"""
        if not config.WATCHLIST:
            return []
        conn = sqlite3.connect(config.DB_PATH)
        conn.row_factory = sqlite3.Row
        try:
            placeholders = ",".join("?" * len(config.WATCHLIST))
            rows = conn.execute(
                f"SELECT * FROM {self.name} WHERE period = ? AND stock_id IN ({placeholders})",
                [period, *config.WATCHLIST.keys()],
            ).fetchall()
            return [dict(r) for r in rows]
        except sqlite3.OperationalError:
            return []
        finally:
            conn.close()

    def _expected_filer_ids(self):
        """估算觀察名單中預期會編製資產負債表的標的(排除 00 開頭的 ETF)。"""
        return {sid for sid in config.WATCHLIST if not sid.startswith("00")}

    def fetch(self, date_str):
        expected_period = _expected_period(date_str)
        existing = self._existing_rows(expected_period)
        existing_ids = {r["stock_id"] for r in existing}
        expected_filers = self._expected_filer_ids()

        # 只有當觀察名單所有預期會編製財報的個股皆已有當期資料時才略過 API 呼叫,
        # 避免季中新增觀察名單個股、或部分公司晚申報一兩天時被整季靜默跳過。
        if existing and expected_filers and expected_filers.issubset(existing_ids):
            log.info(f"資產負債表已齊全({expected_period}),資料庫已有資料,略過抓取")
            return existing

        url = "https://openapi.twse.com.tw/v1/opendata/t187ap07_L_ci"
        data = get_json(url, timeout=20)

        out = []
        for row in data:
            sid = str(row.get("公司代號", "")).strip()
            if sid not in config.WATCHLIST:
                continue
            fiscal_year_roc = str(row.get("年度", "")).strip()
            fiscal_quarter = str(row.get("季別", "")).strip()
            total_assets = to_num_or_none(first_value(row, "資產總計", "資產總額"))
            if not fiscal_year_roc or total_assets is None:
                continue

            fiscal_year = str(int(fiscal_year_roc) + 1911)
            total_liabilities = to_num_or_none(first_value(row, "負債總計", "負債總額"))

            out.append({
                "period": f"{fiscal_year}Q{fiscal_quarter}",
                "stock_id": sid,
                "stock_name": config.WATCHLIST[sid],
                "fiscal_year": fiscal_year,
                "fiscal_quarter": fiscal_quarter,
                "current_assets": to_num_or_none(row.get("流動資產")),
                "total_assets": total_assets,
                "current_liabilities": to_num_or_none(row.get("流動負債")),
                "total_liabilities": total_liabilities,
                "total_equity": to_num_or_none(first_value(row, "權益總計", "權益總額")),
                "debt_ratio": round(total_liabilities / total_assets * 100, 2)
                if total_liabilities is not None and total_assets
                else None,
                "book_value_per_share": to_num_or_none(row.get("每股參考淨值")),
                "report_date": roc_to_ymd(row.get("出表日期", "")),
            })
        if not out and expected_filers:
            log.warning("資產負債表 API 有回應但解析不到任何觀察名單個股,可能是欄位又改名了")
            self.errors.append("解析不到任何觀察名單個股")
        return out

    def describe(self, rows):
        if not rows:
            return None
        return "\n".join(
            f"   {r['stock_name']}({r['stock_id']}) {r['period']} 負債比率 "
            f"{r['debt_ratio']:.1f}% | 每股淨值 {r['book_value_per_share']}"
            if r["debt_ratio"] is not None
            else f"   {r['stock_name']}({r['stock_id']}) {r['period']} 負債比率 —"
            for r in rows
        )
