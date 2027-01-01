import sqlite3

from openpyxl import load_workbook

from core.report import export_excel


def test_export_excel_respects_recent_days(tmp_path):
    db_path = tmp_path / "chip.db"
    out_path = tmp_path / "report.xlsx"

    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE stock_quote (trade_date TEXT, stock_id TEXT, close REAL)")
    conn.executemany(
        "INSERT INTO stock_quote VALUES (?,?,?)",
        [
            ("20260701", "2330", 900.0),
            ("20260702", "2330", 910.0),
            ("20260703", "2330", 920.0),
            ("20260706", "2330", 930.0),
        ],
    )
    conn.execute("CREATE TABLE monthly_revenue (period TEXT, stock_id TEXT, revenue REAL)")
    conn.executemany(
        "INSERT INTO monthly_revenue VALUES (?,?,?)",
        [
            ("202604", "2330", 100.0),
            ("202605", "2330", 110.0),
            ("202606", "2330", 120.0),
        ],
    )
    conn.commit()
    conn.close()

    export_excel(str(db_path), str(out_path), recent_days=2)
    wb = load_workbook(out_path)

    # 逐日表只保留最近 2 天(+1 表頭 = 3 列)
    ws_quote = wb["個股收盤價"]
    assert ws_quote.max_row == 3
    assert ws_quote.cell(2, 1).value == "20260706"
    assert ws_quote.cell(3, 1).value == "20260703"

    # 低頻月營收表維持全量(3 筆 + 1 表頭 = 4 列)
    ws_rev = wb["月營收動能"]
    assert ws_rev.max_row == 4
