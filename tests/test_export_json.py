import sqlite3

from core import calendar
from core.export_json import build_weekly_scan


def _seed_db(db_path):
    conn = sqlite3.connect(db_path)
    conn.executescript("""
        CREATE TABLE market_chip (
            trade_date TEXT PRIMARY KEY, foreign_net REAL, trust_net REAL,
            dealer_self_net REAL, dealer_hedge_net REAL, dealer_total_net REAL
        );
        CREATE TABLE market_margin (
            trade_date TEXT PRIMARY KEY, margin_balance_lots INT, margin_balance_lots_chg INT,
            short_balance_lots INT, short_balance_lots_chg INT,
            margin_balance_yi REAL, margin_balance_yi_chg REAL
        );
        CREATE TABLE stock_chip (
            trade_date TEXT, stock_id TEXT, stock_name TEXT,
            foreign_net INT, trust_net INT, dealer_self_net INT, dealer_hedge_net INT,
            PRIMARY KEY (trade_date, stock_id)
        );
        CREATE TABLE stock_quote (
            trade_date TEXT, stock_id TEXT, stock_name TEXT,
            close REAL, dividend_yield REAL, pe REAL, pb REAL,
            PRIMARY KEY (trade_date, stock_id)
        );
        CREATE TABLE stock_price_action (
            trade_date TEXT, stock_id TEXT, stock_name TEXT,
            open REAL, high REAL, low REAL, close REAL,
            change_pts REAL, change_pct REAL, volume_lots REAL, turnover_yi REAL,
            PRIMARY KEY (trade_date, stock_id)
        );
        CREATE TABLE financial_income (
            period TEXT, stock_id TEXT, stock_name TEXT, fiscal_year TEXT, fiscal_quarter TEXT,
            revenue REAL, cost REAL, gross_profit REAL, gross_margin REAL,
            operating_income REAL, operating_margin REAL, net_income REAL, net_margin REAL,
            eps REAL, report_date TEXT,
            PRIMARY KEY (period, stock_id)
        );
        CREATE TABLE balance_sheet (
            period TEXT, stock_id TEXT, stock_name TEXT, fiscal_year TEXT, fiscal_quarter TEXT,
            current_assets REAL, total_assets REAL, current_liabilities REAL,
            total_liabilities REAL, total_equity REAL, debt_ratio REAL,
            book_value_per_share REAL, report_date TEXT,
            PRIMARY KEY (period, stock_id)
        );
        CREATE TABLE holder_distribution (
            trade_date TEXT, stock_id TEXT, stock_name TEXT,
            big_holder_count INT, big_holder_shares INT, big_holder_pct REAL, total_holders INT,
            PRIMARY KEY (trade_date, stock_id)
        );
    """)

    # 兩天大盤資料: 7/10 與 7/13(週一)
    conn.executemany(
        "INSERT INTO market_chip VALUES (?,?,?,?,?,?)",
        [
            ("20260710", 10.0, 2.0, 0.0, 1.0, 1.0),
            ("20260713", 50.0, 5.0, 15.0, 2.0, 17.0),
        ],
    )
    # 全市場融資停在 20260701(落後 > 5 交易日 -> 應判死並輸出 null)
    conn.execute("INSERT INTO market_margin VALUES ('20260701', 100, 1, 10, 0, 3000.0, 5.0)")

    # stock_chip 只含 2330,刻意缺 2317(模擬當天 T86 無法人進出)
    conn.execute("INSERT INTO stock_chip VALUES ('20260709', '2330', '台積電', 1000, 200, 50, 10)")

    # stock_quote 兩檔都有,且 2330 在 7/13 有更新但 7/10 舊資料不同
    conn.executemany(
        "INSERT INTO stock_quote VALUES (?,?,?,?,?,?,?)",
        [
            ("20260710", "2330", "台積電", 1000.0, 1.5, 22.0, 6.0),
            ("20260710", "2317", "鴻海", 200.0, 3.0, 15.0, 2.0),
            ("20260713", "2330", "台積電", 1050.0, 1.4, 23.0, 6.2),
        ],
    )
    # stock_price_action: 2330 在 7/10 收盤 1005.0(刻意與 quote 1000.0 不一致以測 inconsistent)
    conn.executemany(
        "INSERT INTO stock_price_action VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        [
            ("20260710", "2330", "台積電", 995.0, 1010.0, 990.0, 1005.0, 5.0, 0.5, 30000.0, 300.0),
            ("20260710", "2317", "鴻海", 198.0, 201.0, 197.0, 200.0, 2.0, 1.0, 50000.0, 100.0),
        ],
    )
    # 財報期別不同步(損益表 Q2 vs 資產負債表 Q1)
    conn.execute(
        "INSERT INTO financial_income VALUES "
        "('2026Q2','2330','台積電','2026','2',2000,1000,1000,50,800,40,700,35,20,'20260710')"
    )
    conn.execute(
        "INSERT INTO balance_sheet VALUES "
        "('2026Q1','2330','台積電','2026','1',100,200,20,50,150,25,100,'20260515')"
    )
    # 6 週大戶資料,最近兩週完全持平(85.0 -> 85.0),streak 應為 0 / None
    for idx, d in enumerate(["20260605", "20260612", "20260619", "20260626", "20260703", "20260710"]):
        pct = 85.0 if idx >= 4 else 80.0 + idx
        conn.execute(
            "INSERT INTO holder_distribution VALUES (?,?,?,?,?,?,?)",
            (d, "2330", "台積電", 1500, 1000000, pct, 1000000),
        )

    conn.commit()
    conn.close()


def test_build_weekly_scan_date_bound_watchlist_and_quality_guards(tmp_path, monkeypatch):
    db_path = tmp_path / "chip.db"
    _seed_db(db_path)

    # 讓 2026 年平日皆為交易日(無休市)
    monkeypatch.setattr(calendar, "_load_typhoon_closures", lambda: set())
    monkeypatch.setattr(calendar, "_load_holidays", lambda year: {"20260101"})

    data = build_weekly_scan(
        str(db_path),
        date_str="20260710",
        watchlist={"2330": "台積電", "2317": "鴻海"},
    )

    # 1. 日期上限隔離: 即使 DB 有 20260713,傳 date_str='20260710' 時 as_of 仍是 2026-07-10
    assert data["as_of"] == "2026-07-10"
    assert data["market_closed"] is False

    # 2. 自營商當日淨額為 0.0 -> streak_days=0, direction=None(不可誤標為「賣」)
    assert data["dealer_self_streak"]["streak_days"] == 0
    assert data["dealer_self_streak"]["streak_direction"] is None

    # 3. 過期超過 5 交易日的 market_margin 強制為 null 並記入 unavailable
    assert data["market_margin"] is None
    assert any("market_margin" in u for u in data["data_quality"]["unavailable"])

    # 4. 2317 雖然缺 stock_chip(T86),仍保留在 watchlist 並保有 quote / price_action
    by_id = {w["id"]: w for w in data["watchlist"]}
    assert set(by_id.keys()) == {"2330", "2317"}
    assert by_id["2317"]["close"] == 200.0
    assert by_id["2330"]["close"] == 1000.0  # 不會混入 20260713 的 1050.0

    # 5. 大戶最新兩週持平(0.0) -> streak_weeks=0, streak_direction=None
    assert by_id["2330"]["holder_distribution"]["streak_weeks"] == 0
    assert by_id["2330"]["holder_distribution"]["streak_direction"] is None

    # 6. stock_chip 停在 20260709 vs anchor 20260710 -> 應記錄 stale
    stale_fields = {s["field"] for s in data["data_quality"]["stale"]}
    assert "stock_chip" in stale_fields

    # 7. inconsistent 應抓到收盤價不一致與財報/資產負債表期別不同步
    reasons = [item["reason"] for item in data["data_quality"]["inconsistent"]]
    assert any("收盤價不一致" in r for r in reasons)
    assert any("不同步" in r for r in reasons)
