from core.parsers import (
    field_index,
    first_value,
    roc_period_to_western,
    roc_to_ymd,
    to_num,
    to_num_or_none,
)


def test_to_num_or_none_handles_empty_and_dashes():
    assert to_num_or_none("1,234.56") == 1234.56
    assert to_num_or_none(" -42.5 ") == -42.5
    assert to_num_or_none(0) == 0.0
    assert to_num_or_none("") is None
    assert to_num_or_none("-") is None
    assert to_num_or_none("--") is None
    assert to_num_or_none("N/A") is None
    assert to_num_or_none(None) is None
    assert to_num_or_none(True) is None
    assert to_num_or_none("abc") is None


def test_to_num_does_not_crash_on_dash():
    assert to_num("10,000") == 10000.0
    assert to_num("-") == 0.0
    assert to_num("--", default=-1.0) == -1.0
    assert to_num(None) == 0.0


def test_roc_to_ymd_variants():
    assert roc_to_ymd("115/07/09") == "20260709"
    assert roc_to_ymd("115/3/5") == "20260305"
    assert roc_to_ymd("115/03/03 至 115/03/06") == "20260303"
    assert roc_to_ymd("1150716") == "20260716"
    assert roc_to_ymd("") is None
    assert roc_to_ymd("invalid") is None


def test_roc_period_to_western():
    assert roc_period_to_western("11506") == "202606"
    assert roc_period_to_western("11512") == "202612"
    assert roc_period_to_western("123") is None
    assert roc_period_to_western(None) is None


def test_first_value():
    assert first_value({"資產總計": "100"}, "資產總額", "資產總計") == "100"
    assert first_value({"資產總額": "200"}, "資產總計", "資產總額") == "200"
    assert first_value({}, "a", "b") is None


def test_field_index_exact_occurrence_and_fallback():
    fields = ["代號", "名稱", "前日餘額", "今日餘額", "限額", "前日餘額", "今日餘額"]
    assert field_index(fields, "前日餘額", occurrence=0, fallback=99) == 2
    assert field_index(fields, "前日餘額", occurrence=1, fallback=99) == 5
    assert field_index(fields, "不存在", contains=("今日",), occurrence=1, fallback=99) == 6
    assert field_index(fields, "不存在", fallback=42) == 42
    assert field_index([], "代號", fallback=0) == 0
