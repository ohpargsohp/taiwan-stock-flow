from types import SimpleNamespace

import pytest

from core import calendar


@pytest.fixture(autouse=True)
def clean_calendar_cache():
    calendar.reset_cache()
    yield
    calendar.reset_cache()


def test_previous_trading_day_spans_long_cny_holiday(monkeypatch):
    # 模擬農曆春節 12 個連續非交易日(20260212 ~ 20260223)
    cny_closed = {f"202602{day:02d}" for day in range(12, 24)}
    monkeypatch.setattr(calendar, "_load_typhoon_closures", lambda: set())
    monkeypatch.setattr(calendar, "_load_holidays", lambda year: cny_closed)

    assert calendar.previous_trading_day("20260224") == "20260211"


def test_load_holidays_excludes_trading_day_markers(monkeypatch):
    monkeypatch.setattr(
        calendar,
        "get_json",
        lambda url, timeout=20: {
            "stat": "OK",
            "data": [
                ["2026-01-01", "中華民國開國紀念日"],
                ["2026-02-11", "農曆春節前最後交易日"],
                ["2026-02-23", "農曆春節後開始交易日"],
                ["2026-02-12", "僅辦理結算交割作業"],
            ],
        },
    )
    holidays = calendar._load_holidays("2026")
    assert "20260101" in holidays
    assert "20260212" in holidays
    assert "20260211" not in holidays
    assert "20260223" not in holidays


def test_typhoon_closures_parses_multi_day_and_year_rollover(monkeypatch):
    atom_xml = """<?xml version="1.0" encoding="utf-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <updated>2026-07-23T20:00:00+08:00</updated>
        <summary>[停班停課通知]臺北市:7/24、7/25停止上班、停止上課。</summary>
      </entry>
      <entry>
        <updated>2026-07-23T18:00:00+08:00</updated>
        <summary>[停班停課通知]臺北市:7/26已達停止上班及上課標準。</summary>
      </entry>
      <entry>
        <updated>2026-07-23T20:00:00+08:00</updated>
        <summary>[停班停課通知]高雄市:7/27停止上班、停止上課。</summary>
      </entry>
      <entry>
        <updated>2026-12-31T21:00:00+08:00</updated>
        <summary>[停班停課通知]台北市:1/1停止上班、停止上課。</summary>
      </entry>
    </feed>
    """.encode("utf-8")

    monkeypatch.setattr(calendar, "get_response", lambda url, timeout=20: SimpleNamespace(content=atom_xml))
    closures = calendar._load_typhoon_closures()
    assert closures == {"20260724", "20260725", "20270101"}


def test_trading_days_between_fails_safe_when_calendar_unavailable(monkeypatch):
    # 當日曆無法取得時,平日回傳 None,trading_days_between 應仍計入(週末不計入)
    monkeypatch.setattr(calendar, "_load_typhoon_closures", lambda: set())
    monkeypatch.setattr(calendar, "_load_holidays", lambda year: set())

    # 2026-07-10(五) -> 2026-07-13(一): 六日略過,週一計入 = 1
    assert calendar.is_trading_day("20260713") is None
    assert calendar.trading_days_between("20260710", "20260713") == 1
    assert calendar.trading_days_between("20260713", "20260710") == 0
