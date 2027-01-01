import logging

import config
from core.base import DataProvider
from core.http import get_json
from core.parsers import first_value, roc_to_ymd, to_num_or_none

log = logging.getLogger(__name__)


class FinancialIncomeProvider(DataProvider):
    """上市公司綜合損益表-一般業(t187ap06_L_ci),僅取 config.WATCHLIST 內的公司。
    毛利率/營益率/淨利率由這支 provider 自行計算。注意這份報表是「年初至該季累計」,
    單季數字由 core/analysis.py single_quarter_income() 相減得出。"""

    name = "financial_income"
    pk = ["period", "stock_id"]
    schema = {
        "period": "TEXT",             # 例如 '2026Q1'
        "stock_id": "TEXT",
        "stock_name": "TEXT",
        "fiscal_year": "TEXT",
        "fiscal_quarter": "TEXT",
        "revenue": "REAL",             # 營業收入(仟元)
        "cost": "REAL",                # 營業成本(仟元)
        "gross_profit": "REAL",        # 營業毛利(毛損)淨額(仟元)
        "gross_margin": "REAL",        # 毛利率(%),自行計算
        "operating_income": "REAL",    # 營業利益(損失)(仟元)
        "operating_margin": "REAL",    # 營益率(%),自行計算
        "net_income": "REAL",          # 本期淨利(淨損)(仟元)
        "net_margin": "REAL",          # 淨利率(%),自行計算
        "eps": "REAL",                 # 基本每股盈餘(元)
        "report_date": "TEXT",         # 出表日期 YYYYMMDD
    }

    def fetch(self, date_str):
        url = "https://openapi.twse.com.tw/v1/opendata/t187ap06_L_ci"
        data = get_json(url, timeout=20)

        out = []
        for row in data:
            sid = str(row.get("公司代號", "")).strip()
            if sid not in config.WATCHLIST:
                continue
            fiscal_year_roc = str(row.get("年度", "")).strip()
            fiscal_quarter = str(row.get("季別", "")).strip()
            revenue = to_num_or_none(row.get("營業收入"))
            if not fiscal_year_roc or revenue is None:
                continue

            fiscal_year = str(int(fiscal_year_roc) + 1911)
            cost = to_num_or_none(row.get("營業成本"))
            gross_profit = to_num_or_none(
                first_value(row, "營業毛利（毛損）淨額", "營業毛利（毛損）")
            )
            operating_income = to_num_or_none(row.get("營業利益（損失）"))
            net_income = to_num_or_none(row.get("本期淨利（淨損）"))

            out.append({
                "period": f"{fiscal_year}Q{fiscal_quarter}",
                "stock_id": sid,
                "stock_name": config.WATCHLIST[sid],
                "fiscal_year": fiscal_year,
                "fiscal_quarter": fiscal_quarter,
                "revenue": revenue,
                "cost": cost,
                "gross_profit": gross_profit,
                "gross_margin": round(gross_profit / revenue * 100, 2)
                if gross_profit is not None and revenue
                else None,
                "operating_income": operating_income,
                "operating_margin": round(operating_income / revenue * 100, 2)
                if operating_income is not None and revenue
                else None,
                "net_income": net_income,
                "net_margin": round(net_income / revenue * 100, 2)
                if net_income is not None and revenue
                else None,
                "eps": to_num_or_none(row.get("基本每股盈餘（元）")),
                "report_date": roc_to_ymd(row.get("出表日期", "")),
            })
        return out

    def describe(self, rows):
        if not rows:
            return None
        return "\n".join(
            f"   {r['stock_name']}({r['stock_id']}) {r['period']} 累計毛利率 "
            f"{r['gross_margin']:.1f}%"
            if r["gross_margin"] is not None
            else f"   {r['stock_name']}({r['stock_id']}) {r['period']} 累計毛利率 —"
            for r in rows
        )
