import sqlite3

from core import calendar
from core.analysis import (
    count_streak,
    holder_pct_streak,
    pe_river,
    single_quarter_income,
    stop_decline_streak,
)


def test_count_streak_handles_zero_and_sign_changes():
    assert count_streak([], "買", "賣") == (0, None)
    assert count_streak([("20260710", 0.0), ("20260709", -1.0)], "增", "減") == (0, None)
    assert count_streak([("20260710", None), ("20260709", 1.0)], "增", "減") == (0, None)
    assert count_streak(
        [("20260710", 1.5), ("20260709", 0.5), ("20260708", 0.0), ("20260707", 2.0)],
        "買",
        "賣",
    ) == (2, "買")
    assert count_streak(
        [("20260710", -0.2), ("20260709", -0.1), ("20260708", 0.3)],
        "增",
        "減",
    ) == (2, "減")


def test_single_quarter_income_q1_q2_and_missing_prev():
    conn = sqlite3.connect(":memory:")
    conn.execute("""
        CREATE TABLE financial_income (
            period TEXT, stock_id TEXT,
            revenue REAL, gross_profit REAL, operating_income REAL, net_income REAL, eps REAL
        )
    """)
    conn.executemany(
        "INSERT INTO financial_income VALUES (?,?,?,?,?,?,?)",
        [
            ("2026Q1", "2330", 1000.0, 500.0, 400.0, 350.0, 10.0),
            ("2026Q2", "2330", 2500.0, 1400.0, 1150.0, 950.0, 27.5),
            ("2026Q3", "2317", 3000.0, 300.0, 150.0, 100.0, 5.0),  # 缺 Q2
        ],
    )

    q1 = single_quarter_income(conn, "2330", "2026Q1")
    assert q1 == {"gross_margin_pct": 50.0, "operating_margin_pct": 40.0, "net_margin_pct": 35.0, "eps": 10.0}

    q2 = single_quarter_income(conn, "2330", "2026Q2")
    # 單季營收 1500, 毛利 900 (60%), 營益 750 (50%), 淨利 600 (40%), EPS 17.5
    assert q2 == {"gross_margin_pct": 60.0, "operating_margin_pct": 50.0, "net_margin_pct": 40.0, "eps": 17.5}

    assert single_quarter_income(conn, "2317", "2026Q3") is None
    conn.close()


def test_pe_river_respects_as_of():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE stock_quote (trade_date TEXT, stock_id TEXT, pe REAL)")
    conn.executemany(
        "INSERT INTO stock_quote VALUES (?,?,?)",
        [
            ("20260701", "2330", 10.0),
            ("20260702", "2330", 20.0),
            ("20260703", "2330", 30.0),
            ("20260704", "2330", 40.0),
        ],
    )
    river = pe_river(conn, "2330", as_of="20260702")
    assert river["as_of"] == "20260702"
    assert river["sample_days"] == 2
    assert river["current_pe"] == 20.0
    assert river["max_pe"] == 20.0
    conn.close()


def test_holder_pct_streak_ignores_nulls():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE holder_distribution (trade_date TEXT, stock_id TEXT, big_holder_pct REAL)")
    conn.executemany(
        "INSERT INTO holder_distribution VALUES (?,?,?)",
        [
            ("20260703", "2330", 85.0),
            ("20260710", "2330", 85.0),
            ("20260717", "2330", None),
        ],
    )
    rows = holder_pct_streak(conn, "2330", weeks=6)
    assert rows == [("20260710", 0.0)]
    assert count_streak(rows, "增", "減") == (0, None)
    conn.close()


def test_stop_decline_streak_checks_adjacent_trading_days(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE stock_price_action (trade_date TEXT, stock_id TEXT, close REAL, low REAL)")
    conn.executemany(
        "INSERT INTO stock_price_action VALUES (?,?,?,?)",
        [
            ("20260708", "2330", 100.0, 98.0),
            ("20260709", "2330", 102.0, 99.0),
            ("20260710", "2330", 105.0, 101.0),
        ],
    )
    prev_map = {"20260710": "20260709", "20260709": "20260708", "20260708": "20260707"}
    monkeypatch.setattr(calendar, "previous_trading_day", lambda d: prev_map.get(d))

    prev, streak = stop_decline_streak(conn, "2330", as_of="20260710")
    assert prev["trade_date"] == "20260709"
    assert streak == 2

    # 測試有缺日(刪除 20260709)時不應產生假訊號
    conn.execute("DELETE FROM stock_price_action WHERE trade_date = '20260709'")
    prev, streak = stop_decline_streak(conn, "2330", as_of="20260710")
    assert prev is None and streak is None
    conn.close()
