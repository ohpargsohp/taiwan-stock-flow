from types import SimpleNamespace

import pytest
import requests

import config
from core.storage import Storage
from providers import _mi_margn
from providers.balance_sheet import BalanceSheetProvider
from providers.holder_distribution import HolderDistributionProvider
from providers.margin_balance import MarginBalanceProvider
from providers.market_index import fetch_core_volume_yi
from providers.market_margin import MarketMarginProvider
from providers.market_vix import MarketVixProvider
from providers.sbl_balance import SblBalanceProvider
from providers.stock_inst import StockInstProvider


def test_balance_sheet_fetches_when_new_stock_added_to_watchlist(tmp_path, monkeypatch):
    db_path = str(tmp_path / "chip.db")
    monkeypatch.setattr(config, "DB_PATH", db_path)
    monkeypatch.setattr(config, "WATCHLIST", {"2330": "台積電", "2317": "鴻海", "0050": "元大台灣50"})

    p = BalanceSheetProvider()
    store = Storage(db_path)
    store.ensure_table(p)
    # 資料庫只有 2330 的 2026Q1,尚缺新加入的 2317
    store.upsert(p, [{
        "period": "2026Q1", "stock_id": "2330", "stock_name": "台積電",
        "fiscal_year": "2026", "fiscal_quarter": "1",
        "current_assets": 100.0, "total_assets": 200.0,
        "current_liabilities": 20.0, "total_liabilities": 50.0,
        "total_equity": 150.0, "debt_ratio": 25.0,
        "book_value_per_share": 100.0, "report_date": "20260515",
    }])
    store.close()

    called = {"count": 0}

    def fake_get_json(url, timeout=20):
        called["count"] += 1
        return [
            {
                "公司代號": "2330", "年度": "115", "季別": "1",
                "流動資產": "100", "資產總計": "200", "流動負債": "20",
                "負債總計": "50", "權益總計": "150", "每股參考淨值": "100", "出表日期": "1150515",
            },
            {
                "公司代號": "2317", "年度": "115", "季別": "1",
                "流動資產": "300", "資產總計": "500", "流動負債": "100",
                "負債總計": "250", "權益總計": "250", "每股參考淨值": "110", "出表日期": "1150515",
            },
        ]

    monkeypatch.setattr("providers.balance_sheet.get_json", fake_get_json)

    rows = p.fetch("20260710")
    assert called["count"] == 1
    assert {r["stock_id"] for r in rows} == {"2330", "2317"}

    # 把兩檔寫回資料庫後,同一期內再呼叫就應該跳過 API
    store = Storage(db_path)
    store.upsert(p, rows)
    store.close()
    rows2 = p.fetch("20260711")
    assert called["count"] == 1
    assert {r["stock_id"] for r in rows2} == {"2330", "2317"}


def test_stock_inst_uses_header_fields_and_handles_dash(monkeypatch):
    monkeypatch.setattr(config, "WATCHLIST", {"2330": "台積電"})
    # 故意把欄位順序往前移/加插一欄,驗證不會因硬編碼索引而抓錯欄
    fake_resp = {
        "stat": "OK",
        "fields": [
            "額外欄",
            "證券代號",
            "證券名稱",
            "外陸資買賣超股數(不含外資自營商)",
            "投信買賣超股數",
            "自營商買賣超股數(自行買賣)",
            "自營商買賣超股數(避險)",
        ],
        "data": [["x", "2330", "台積電", "5,000,000", "-", "-2,000,000", "--"]],
    }
    monkeypatch.setattr("providers.stock_inst.get_json", lambda url, timeout=20: fake_resp)

    rows = StockInstProvider().fetch("20260710")
    assert rows == [{
        "trade_date": "20260710",
        "stock_id": "2330",
        "stock_name": "台積電",
        "foreign_net": 5000,
        "trust_net": 0,
        "dealer_self_net": -2000,
        "dealer_hedge_net": 0,
    }]


def test_mi_margn_shared_cache_and_duplicate_field_names(monkeypatch):
    _mi_margn.clear_cache()
    monkeypatch.setattr(config, "WATCHLIST", {"2330": "台積電"})
    calls = {"n": 0}

    def fake_get_json(url, timeout=20):
        calls["n"] += 1
        return {
            "stat": "OK",
            "tables": [
                {
                    "fields": ["項目", "買進", "賣出", "償還", "前日餘額", "今日餘額"],
                    "data": [
                        ["融資(交易單位)", "1", "1", "0", "100,000", "105,000"],
                        ["融券(交易單位)", "1", "1", "0", "20,000", "19,000"],
                        ["融資金額(仟元)", "1", "1", "0", "300,000,000", "302,000,000"],
                    ],
                },
                {
                    "fields": [
                        "代號", "名稱", "買進", "賣出", "現金償還", "前日餘額", "今日餘額", "限額",
                        "買進", "賣出", "現券償還", "前日餘額", "今日餘額", "限額", "資券互抵", "註記",
                    ],
                    "data": [[
                        "2330", "台積電", "10", "5", "0", "1,000", "1,050", "9999",
                        "1", "2", "0", "200", "180", "9999", "0", "",
                    ]],
                },
            ],
        }

    monkeypatch.setattr("providers._mi_margn.get_json", fake_get_json)

    mm = MarketMarginProvider().fetch("20260710")
    mb = MarginBalanceProvider().fetch("20260710")
    assert calls["n"] == 1  # 共用快取只打一次 API
    assert mm[0]["margin_balance_lots_chg"] == 5000
    assert mm[0]["margin_balance_yi"] == 3020.0
    assert mb[0]["margin_balance_chg"] == 50
    assert mb[0]["short_balance_chg"] == -20


def test_sbl_balance_propagates_network_error(monkeypatch):
    monkeypatch.setattr(config, "WATCHLIST", {"2330": "台積電"})

    def boom(url, timeout=20):
        raise requests.Timeout("timed out")

    monkeypatch.setattr("providers.sbl_balance.get_json", boom)
    with pytest.raises(requests.Timeout):
        SblBalanceProvider().fetch("20260710")


def test_market_index_core_volume_returns_none_if_subreport_fails(monkeypatch):
    responses = [
        {"fields": ["序號", "名稱", "成交股數", "筆數", "成交金額"], "data": [["合計", "", "", "", "1,000,000,000"]]},
        {"fields": ["序號", "名稱", "成交股數", "筆數", "成交金額"], "data": [["合計", "", "", "", "2,000,000,000"]]},
        {"fields": ["序號", "名稱", "成交股數", "筆數", "成交金額"], "data": [["合計", "", "", "", "500,000,000"]]},
        {"fields": [], "data": []},  # 鉅額單一允許空
        {"fields": [], "data": []},  # 鉅額組合允許空
    ]
    it = iter(responses)
    monkeypatch.setattr("providers.market_index.get_json", lambda url, timeout=20: next(it))
    assert fetch_core_volume_yi("20260710", 5000.0, sleep_sec=0) == 4965.0

    # 其中一張失敗應回傳 None,不可少扣
    def fail_one(url, timeout=20):
        raise requests.ConnectionError("down")

    monkeypatch.setattr("providers.market_index.get_json", fail_one)
    assert fetch_core_volume_yi("20260710", 5000.0, sleep_sec=0) is None


def test_market_vix_skips_without_key_and_records_api_error(monkeypatch):
    monkeypatch.delenv("FRED_API_KEY", raising=False)
    p = MarketVixProvider()
    assert p.fetch("20260710") == []
    assert p.errors == []

    monkeypatch.setenv("FRED_API_KEY", "dummy-key")
    monkeypatch.setattr(
        "providers.market_vix.get_json",
        lambda url, params=None, timeout=20: {"error_message": "Bad API key"},
    )
    assert p.fetch("20260710") == []
    assert p.errors == ["Bad API key"]


def test_holder_distribution_parses_csv(monkeypatch):
    monkeypatch.setattr(config, "WATCHLIST", {"2330": "台積電"})
    csv_text = (
        "資料日期,證券代號,持股分級,人數,股數,佔集保庫存數比例%\n"
        "20260710,2330,15,1500,20000000000,85.50\n"
        "20260710,2330,17,1200000,25000000000,100.00\n"
    )
    monkeypatch.setattr(
        "providers.holder_distribution.get_response",
        lambda url, timeout=30, encoding="utf-8-sig": SimpleNamespace(text=csv_text),
    )
    rows = HolderDistributionProvider().fetch("20260710")
    assert rows == [{
        "trade_date": "20260710",
        "stock_id": "2330",
        "stock_name": "台積電",
        "big_holder_count": 1500,
        "big_holder_shares": 20000000000,
        "big_holder_pct": 85.5,
        "total_holders": 1200000,
    }]
