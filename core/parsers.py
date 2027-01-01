import re

_EMPTY_TOKENS = {"", "-", "--", "---", "N/A", "n/a", "null", "None"}


def to_num_or_none(value):
    """安全將數值字串轉成 float;空字串/'-'/'--'/None 回傳 None,不把缺值變成 0。"""
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).replace(",", "").strip()
    if s in _EMPTY_TOKENS:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def to_num(value, default=0.0):
    """安全將數值字串轉成 float;遇到空值或 '-'/'--' 回傳 default(預設 0.0),不丟 ValueError。"""
    n = to_num_or_none(value)
    return default if n is None else n


def roc_to_ymd(roc_date):
    """將常見民國年日期轉成西元 YYYYMMDD:
    - '115/07/09' -> '20260709'
    - '115/03/03 至 115/03/06' -> '20260303'
    - '1150716' -> '20260716'
    無法解析時回傳 None。
    """
    if not roc_date:
        return None
    s = str(roc_date).split(" 至 ")[0].strip()
    if "/" in s:
        parts = s.split("/")
        if len(parts) != 3:
            return None
        try:
            return f"{int(parts[0]) + 1911:04d}{int(parts[1]):02d}{int(parts[2]):02d}"
        except ValueError:
            return None
    digits = re.sub(r"\D", "", s)
    if len(digits) < 6:
        return None
    try:
        return f"{int(digits[:-4]) + 1911:04d}{int(digits[-4:-2]):02d}{int(digits[-2:]):02d}"
    except ValueError:
        return None


def roc_period_to_western(roc_period):
    """'11506' -> '202606'"""
    if not roc_period:
        return None
    s = str(roc_period).strip()
    if len(s) < 5:
        return None
    try:
        return f"{int(s[:-2]) + 1911:04d}{int(s[-2:]):02d}"
    except ValueError:
        return None


def first_value(row, *keys):
    """依序從 dict 取第一個存在鍵的值(應對 TWSE OpenAPI 欄位改名)。"""
    return next((row[k] for k in keys if k in row), None)


def field_index(fields, *candidates, contains=None, occurrence=0, fallback=None):
    """依表頭名稱解析 TWSE fields 陣列索引(精確比對優先,其次包含關鍵字)。
    occurrence 支援同名欄位(例如 MI_MARGN / TWT93U 的第二個 '前日餘額'),
    找不到時若提供 fallback 則退回 fallback。
    """
    if fields:
        normalized = [str(f).strip() for f in fields]
        for name in candidates:
            matches = [i for i, f in enumerate(normalized) if f == name]
            if len(matches) > occurrence:
                return matches[occurrence]
        if contains:
            matches = [
                i for i, f in enumerate(normalized)
                if all(token in f for token in contains)
            ]
            if len(matches) > occurrence:
                return matches[occurrence]
    return fallback
