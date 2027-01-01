import json
import sqlite3
from datetime import datetime

from core.analysis import (
    MIN_HISTORY_MONTHS,
    MIN_HISTORY_WEEKS,
    count_streak,
    dealer_streak,
    holder_history_count,
    holder_pct_streak,
    pe_river,
    revenue_history_count,
    revenue_streak,
    single_quarter_income,
    stop_decline_streak,
)
from core.calendar import is_trading_day, trading_days_between
from core.http import TW_TZ

# 每日更新的資料源落後超過這麼多個交易日,視為資料源失效而非正常延遲:數值改輸出 null、
# 從 verified 移到 unavailable——停更兩個月的融資餘額看起來跟真的一樣,
# 只在 stale 裡標註,讀取方漏看就會拿過期數字判讀(例如斷頭風險)。
MAX_DAILY_LAG = 5

# IMP-5:依台灣財報法定申報截止日(Q1 5/15、H1(Q2) 8/14、Q3 11/14、年報(Q4) 次年 3/31),
# 推算「目前 pe_river 用的 trailing EPS 分母」下一次會在哪個月被換血。
_NEXT_REBASE = {"Q1": ("08", "14", 0), "Q2": ("11", "14", 0), "Q3": ("03", "31", 1), "Q4": ("05", "15", 1)}


def _iso(date_str):
    """'20260709' -> '2026-07-09'"""
    return f"{date_str[0:4]}-{date_str[4:6]}-{date_str[6:8]}" if date_str else None


def _next_rebase_expected(period):
    """'2026Q1' -> '2026-08'"""
    if not period or len(period) < 6:
        return None
    year, q = int(period[:4]), period[4:]
    parts = _NEXT_REBASE.get(q)
    if not parts:
        return None
    month, _day, year_offset = parts
    return f"{year + year_offset}-{month}"


def _next_rebase_deadline_ymd(period):
    """'2026Q1' -> '20260814'(下一期財報法定申報截止日,YYYYMMDD)。"""
    if not period or len(period) < 6:
        return None
    year, q = int(period[:4]), period[4:]
    parts = _NEXT_REBASE.get(q)
    if not parts:
        return None
    month, day, year_offset = parts
    return f"{year + year_offset}{month}{day}"


def _max_quarter_for_date(date_str):
    """'20260713' -> '2026Q3'(用來在歷史重跑時避免混入未來季度的財報)。"""
    if not date_str or len(date_str) < 6:
        return None
    quarter = (int(date_str[4:6]) - 1) // 3 + 1
    return f"{date_str[:4]}Q{quarter}"


def _table_exists(conn, name):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _latest_trade_date(conn, table, bound=None):
    if bound:
        return conn.execute(
            f"SELECT MAX(trade_date) FROM {table} WHERE trade_date <= ?", (bound,)
        ).fetchone()[0]
    return conn.execute(f"SELECT MAX(trade_date) FROM {table}").fetchone()[0]


def _latest_row(conn, table, bound=None):
    if bound:
        return conn.execute(
            f"SELECT * FROM {table} WHERE trade_date <= ? ORDER BY trade_date DESC LIMIT 1",
            (bound,),
        ).fetchone()
    return conn.execute(
        f"SELECT * FROM {table} ORDER BY trade_date DESC LIMIT 1"
    ).fetchone()


def _latest_by_stock_period(conn, table, max_period=None):
    if max_period:
        rows = conn.execute(f"""
            SELECT * FROM {table} t
            WHERE period = (
                SELECT MAX(period) FROM {table}
                WHERE stock_id = t.stock_id AND period <= ?
            )
        """, (max_period,)).fetchall()
    else:
        rows = conn.execute(f"""
            SELECT * FROM {table} t
            WHERE period = (
                SELECT MAX(period) FROM {table}
                WHERE stock_id = t.stock_id
            )
        """).fetchall()
    return {r["stock_id"]: r for r in rows}


def _resolve_watchlist(watchlist):
    if watchlist is not None:
        return dict(watchlist)
    try:
        import config

        return dict(config.WATCHLIST)
    except Exception:
        return {}


def _add_stale(stale, field, data_date, as_of, reason):
    """IMP-1:data_date/as_of 都是原始 YYYYMMDD 格式(未轉 ISO)。
    lag_days 用交易日曆算(見 core/calendar.py trading_days_between)。"""
    if not data_date or not as_of or data_date == as_of:
        return
    lag = trading_days_between(data_date, as_of)
    if lag >= 1:
        stale.append({
            "field": field,
            "data_date": _iso(data_date),
            "as_of": _iso(as_of),
            "lag_days": lag,
            "reason": reason or "來源更新延遲",
        })


def _lag(data_date, as_of):
    return trading_days_between(data_date, as_of) if data_date and as_of else 0


def _dead_source(unavailable, field, label, data_date, lag):
    unavailable.append(
        f"{field}({label})——最新資料停在 {_iso(data_date)},落後 {lag} 個交易日"
        f"(> {MAX_DAILY_LAG}),視為資料源抓取失效,數值改為 null 避免誤用過期數字"
    )


def _check_quarter(stale, table, row, ref_date_str, impact):
    """財報/資產負債表:已過下一期法定申報截止日卻還停在舊一期時,列入 stale。"""
    deadline = _next_rebase_deadline_ymd(row["period"])
    if deadline and ref_date_str > deadline:
        _add_stale(
            stale, f"{table}[{row['stock_id']}]", deadline, ref_date_str,
            f"{row['stock_name']} 最新一期仍是 {row['period']},已超過下一期"
            f"法定申報截止日({_iso(deadline)})卻未換新一期,{impact}",
        )


def build_weekly_scan(db_path, date_str=None, fetch_errors=None, watchlist=None):
    """把 SQLite 裡的資料組成給 AI 判讀用的正規化 JSON。
    只放實際有抓到的資料;抓不到的欄位一律列在 data_quality.unavailable,不用假數字填充。

    date_str 是這次 main.py 執行時實際要抓的日期(YYYYMMDD),同時作為所有查詢的日期上限
    (trade_date <= date_str),確保重跑歷史日期時不會混入該日之後才寫入的資料。
    """
    fetch_errors = fetch_errors or {}
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    verified = []
    stale = []
    inconsistent = []
    unavailable = [
        "market_pb(大盤股價淨值比)——TWSE 沒有官方每日 API,要算需自行對全市場個股做市值加權,"
        "目前沒有流通股數/市值資料源可用,故不提供(不做未加權簡易平均,避免誤導)",
        "industry_avg_pe(同業估值比較)——觀察名單每個產業通常只有 2~3 檔標的,"
        "屬極小樣本,對照組不具統計意義,直接拿來判斷個股「相對同業低估/高估」會誤導;"
        "需要全市場同產業成分股 + 市值加權才有參考價值,目前沒有全市場 PE + 產業對照表資料源,故不提供",
    ]

    for name, errors in fetch_errors.items():
        unavailable.append(
            f"{name}——本次抓取失敗或不完整({'; '.join(errors)}),"
            "若仍有輸出數值則是先前存檔的資料,請核對該區塊自己的日期"
        )

    bound = date_str
    anchor = _latest_trade_date(conn, "market_chip", bound) if _table_exists(conn, "market_chip") else None

    today_str = datetime.now(TW_TZ).strftime("%Y%m%d")
    effective_date = date_str or today_str
    revision = "final" if anchor and today_str > anchor else "draft"

    result = {
        "report_type": "weekly_scan",
        "as_of": _iso(anchor),
        "revision": revision,
        "generated_at": datetime.now(TW_TZ).isoformat(),
    }

    trading_day = is_trading_day(effective_date)
    if trading_day is None:
        unavailable.append(
            "market_closed 明確標記——TWSE 官方休市日曆本次無法取得,或該年度尚未公告,"
            "暫時無法判斷『當天沒有資料』是休市還是抓取失敗;stale 的 lag_days 會把國定假日"
            "也當成交易日計算,可能略為高估"
        )
    else:
        result["market_closed"] = not trading_day
        verified.append("market_closed")

    # 大盤指數(收盤/漲跌/成交量)
    if _table_exists(conn, "market_index"):
        r = _latest_row(conn, "market_index", bound)
        if r:
            result["market_index"] = {
                "trade_date": _iso(r["trade_date"]),
                "source": "TWSE-FMTQIK",
                "close": r["close"],
                "change_pts": r["change_pts"],
                "change_pct": r["change_pct"],
                "volume_yi": r["volume_yi"],
                "volume_yi_core": r["volume_yi_core"],
                "unit_volume": "億元",
                "volume_note": "volume_yi = TWSE 總額(含零股、盤後定價、鉅額);"
                               "volume_yi_core = 扣除上述項目,與中央社等媒體報導口徑相同",
            }
            if r["volume_yi_core"] is None:
                unavailable.append(
                    "market_index.volume_yi_core(媒體口徑成交金額)——零股/盤後定價/鉅額"
                    "明細本次未能全部取得,不輸出口徑不完整的數字"
                )
            _add_stale(stale, "market_index", r["trade_date"], anchor, "TWSE 來源更新延遲")
            verified.append("market_index")

    # VIX 恐慌指數(FRED VIXCLS)
    if _table_exists(conn, "market_vix"):
        r = _latest_row(conn, "market_vix", bound)
        if r:
            result["market_vix"] = {
                "trade_date": _iso(r["trade_date"]),
                "source": "FRED-VIXCLS",
                "vix": r["vix"],
                "signal": "extreme_fear(VIX>35)" if r["vix"] > 35 else None,
            }
            verified.append("market_vix")
            _add_stale(stale, "market_vix", r["trade_date"], anchor, "FRED T+1")

    # 全市場融資融券餘額(散戶槓桿總量)
    if _table_exists(conn, "market_margin"):
        r = _latest_row(conn, "market_margin", bound)
        lag = _lag(r["trade_date"], anchor) if r else 0
        if r and lag > MAX_DAILY_LAG:
            result["market_margin"] = None
            _dead_source(unavailable, "market_margin", "全市場融資融券", r["trade_date"], lag)
        elif r:
            result["market_margin"] = {
                "trade_date": _iso(r["trade_date"]),
                "source": "TWSE-MI_MARGN",
                "unit_lots": "張",
                "unit_amount": "億元",
                "margin_balance_lots": r["margin_balance_lots"],
                "margin_balance_lots_chg": r["margin_balance_lots_chg"],
                "short_balance_lots": r["short_balance_lots"],
                "short_balance_lots_chg": r["short_balance_lots_chg"],
                "margin_balance_yi": r["margin_balance_yi"],
                "margin_balance_yi_chg": r["margin_balance_yi_chg"],
            }
            verified.append("market_margin")
            _add_stale(stale, "market_margin", r["trade_date"], anchor, "TWSE 約 21:00 後公布")

    # 大盤三大法人近 5 日
    if _table_exists(conn, "market_chip"):
        if bound:
            rows = conn.execute("""
                SELECT trade_date, foreign_net, trust_net, dealer_self_net,
                       dealer_hedge_net, dealer_total_net
                FROM market_chip WHERE trade_date <= ? ORDER BY trade_date DESC LIMIT 5
            """, (bound,)).fetchall()
        else:
            rows = conn.execute("""
                SELECT trade_date, foreign_net, trust_net, dealer_self_net,
                       dealer_hedge_net, dealer_total_net
                FROM market_chip ORDER BY trade_date DESC LIMIT 5
            """).fetchall()
        if rows:
            result["institutional_5d"] = [{
                "trade_date": _iso(r["trade_date"]),
                "source": "TWSE-BFI82U",
                "unit": "億元",
                "foreign_net": r["foreign_net"],
                "trust_net": r["trust_net"],
                "dealer_self_net": r["dealer_self_net"],
                "dealer_hedge_net": r["dealer_hedge_net"],
                "dealer_total_net": r["dealer_total_net"],
            } for r in rows]
            verified.append("institutional_5d")

    # 自營商(自行買賣)連續方向——核心指標
    if _table_exists(conn, "market_chip"):
        streak = dealer_streak(conn, 6, as_of=bound)
        if streak:
            streak_days, direction = count_streak(streak, "買", "賣")
            result["dealer_self_streak"] = {
                "target": "market_dealer_self",
                "source": "TWSE-BFI82U",
                "unit": "億元",
                "recent": [{"trade_date": _iso(d), "net": v} for d, v in streak],
                "streak_days": streak_days,
                "streak_direction": direction,
                "signal": f"連{streak_days}{direction}超" if streak_days >= 5 and direction else None,
            }
            verified.append("dealer_self_streak")

    # 三大法人期貨未平倉
    if _table_exists(conn, "foreign_futures_oi"):
        fut_latest = _latest_trade_date(conn, "foreign_futures_oi", bound)
        if fut_latest:
            rows = conn.execute("""
                SELECT contract_code, institution_type, oi_long, oi_short, oi_net
                FROM foreign_futures_oi WHERE trade_date = ?
            """, (fut_latest,)).fetchall()
            headline = next((
                r for r in rows
                if r["contract_code"] == "臺股期貨" and r["institution_type"] == "外資及陸資"
            ), None)
            result["foreign_futures_oi"] = {
                "as_of": _iso(fut_latest),
                "source": "TAIFEX-MarketDataOfMajorInstitutionalTradersDetailsOfFuturesContractsBytheDate",
                "unit": "口",
                "headline_contract": "臺股期貨",
                "headline_institution": "外資及陸資",
                "headline_net": headline["oi_net"] if headline else None,
                "by_contract": [{
                    "contract_code": r["contract_code"],
                    "institution_type": r["institution_type"],
                    "oi_long": r["oi_long"],
                    "oi_short": r["oi_short"],
                    "oi_net": r["oi_net"],
                } for r in rows],
            }
            verified.append("foreign_futures_oi")
            _add_stale(stale, "foreign_futures_oi", fut_latest, anchor, "TAIFEX T+1 公布")

    # 觀察名單個股法說會(MOPS t100sb02_1),只列 effective_date 以後的場次
    if _table_exists(conn, "ir_conference"):
        rows = conn.execute("""
            SELECT * FROM ir_conference WHERE conf_date >= ? ORDER BY conf_date
        """, (effective_date,)).fetchall()
        result["ir_conferences_upcoming"] = [{
            "stock_id": r["stock_id"],
            "stock_name": r["stock_name"],
            "source": "MOPS-t100sb02_1",
            "conf_date": _iso(r["conf_date"]),
            "conf_time": r["conf_time"],
            "location": r["location"],
            "summary": r["summary"],
        } for r in rows]
        if "ir_conference" not in fetch_errors:
            verified.append("ir_conferences_upcoming")

    # watchlist:以 WATCHLIST 為主鍵驅動(避免個股當日三大法人進出為 0 沒出現在 T86 時
    # 整檔從 JSON 消失),並對所有逐日表補齊 stale 與 MAX_DAILY_LAG 檢查。
    stock_chip_by_id = {}
    stock_latest = None
    if _table_exists(conn, "stock_chip"):
        stock_latest = _latest_trade_date(conn, "stock_chip", bound)
        if stock_latest:
            stock_chip_by_id = {
                r["stock_id"]: r for r in conn.execute(
                    "SELECT * FROM stock_chip WHERE trade_date = ?", (stock_latest,)
                ).fetchall()
            }

    margin_by_id = {}
    margin_latest = None
    if _table_exists(conn, "margin_balance"):
        margin_latest = _latest_trade_date(conn, "margin_balance", bound)
        margin_lag = _lag(margin_latest, anchor)
        if margin_latest and margin_lag > MAX_DAILY_LAG:
            _dead_source(
                unavailable, "watchlist[].margin_balance", "個股融資融券",
                margin_latest, margin_lag,
            )
            margin_latest = None
        elif margin_latest:
            margin_by_id = {
                r["stock_id"]: r for r in conn.execute(
                    "SELECT * FROM margin_balance WHERE trade_date = ?", (margin_latest,)
                ).fetchall()
            }

    sbl_by_id = {}
    sbl_latest = None
    sbl_dead = False
    if _table_exists(conn, "sbl_balance"):
        sbl_latest = _latest_trade_date(conn, "sbl_balance", bound)
        sbl_lag = _lag(sbl_latest, anchor)
        if sbl_latest and sbl_lag > MAX_DAILY_LAG:
            sbl_dead = True
            _dead_source(
                unavailable, "watchlist[].sbl_balance", "個股借券賣出餘額",
                sbl_latest, sbl_lag,
            )
            sbl_latest = None
        elif sbl_latest:
            sbl_by_id = {
                r["stock_id"]: r for r in conn.execute(
                    "SELECT * FROM sbl_balance WHERE trade_date = ?", (sbl_latest,)
                ).fetchall()
            }

    quote_by_id = {}
    quote_latest = None
    if _table_exists(conn, "stock_quote"):
        quote_latest = _latest_trade_date(conn, "stock_quote", bound)
        if quote_latest:
            quote_by_id = {
                r["stock_id"]: r for r in conn.execute(
                    "SELECT * FROM stock_quote WHERE trade_date = ?", (quote_latest,)
                ).fetchall()
            }

    max_rev_period = bound[:6] if bound else None
    max_quarter = _max_quarter_for_date(bound) if bound else None

    revenue_by_id = _latest_by_stock_period(conn, "monthly_revenue", max_rev_period) \
        if _table_exists(conn, "monthly_revenue") else {}
    financial_by_id = _latest_by_stock_period(conn, "financial_income", max_quarter) \
        if _table_exists(conn, "financial_income") else {}
    balance_sheet_by_id = _latest_by_stock_period(conn, "balance_sheet", max_quarter) \
        if _table_exists(conn, "balance_sheet") else {}

    holder_by_id = {}
    holder_latest = None
    if _table_exists(conn, "holder_distribution"):
        holder_latest = _latest_trade_date(conn, "holder_distribution", bound)
        if holder_latest:
            holder_by_id = {
                r["stock_id"]: r for r in conn.execute(
                    "SELECT * FROM holder_distribution WHERE trade_date = ?", (holder_latest,)
                ).fetchall()
            }

    price_action_by_id = {}
    price_latest = None
    if _table_exists(conn, "stock_price_action"):
        price_latest = _latest_trade_date(conn, "stock_price_action", bound)
        if price_latest:
            price_action_by_id = {
                r["stock_id"]: r for r in conn.execute(
                    "SELECT * FROM stock_price_action WHERE trade_date = ?", (price_latest,)
                ).fetchall()
            }

    target_stocks = _resolve_watchlist(watchlist)
    if not target_stocks:
        # 若未傳入 watchlist 且環境無 watchlist.py,退回從資料庫各個股表收集標的
        for mapping in (stock_chip_by_id, price_action_by_id, quote_by_id, margin_by_id, revenue_by_id):
            for sid, row in mapping.items():
                target_stocks.setdefault(sid, row["stock_name"])

    if target_stocks:
        has_stock_chip = has_revenue_momentum = has_gross_margin = has_pe_river = False
        has_price_action = has_balance_sheet = has_sbl_balance = has_holder_distribution = False
        has_margin_balance = has_quote = False
        watchlist_out = []

        for sid, wl_name in target_stocks.items():
            sc = stock_chip_by_id.get(sid)
            m = margin_by_id.get(sid)
            sbl = sbl_by_id.get(sid)
            hd = holder_by_id.get(sid)
            q = quote_by_id.get(sid)
            pa = price_action_by_id.get(sid)
            rev = revenue_by_id.get(sid)
            fin = financial_by_id.get(sid)
            bs = balance_sheet_by_id.get(sid)
            river = pe_river(conn, sid, as_of=bound) if _table_exists(conn, "stock_quote") else None

            if not any((sc, m, sbl, hd, q, pa, rev, fin, bs, river)):
                unavailable.append(f"watchlist[{sid}]({wl_name})——資料庫尚無此標的資料")
                continue

            entry = {
                "id": sid,
                "name": sc["stock_name"] if sc else wl_name,
            }

            if sc:
                has_stock_chip = True
                entry.update({
                    "trade_date": _iso(sc["trade_date"]),
                    "source": "TWSE-T86",
                    "unit_institutional": "張",
                    "foreign_net": sc["foreign_net"],
                    "trust_net": sc["trust_net"],
                    "dealer_self_net": sc["dealer_self_net"],
                    "dealer_hedge_net": sc["dealer_hedge_net"],
                })

            if m:
                has_margin_balance = True
                entry.update({
                    "margin_trade_date": _iso(m["trade_date"]),
                    "unit_margin": "張",
                    "margin_balance": m["margin_balance"],
                    "margin_balance_chg": m["margin_balance_chg"],
                    "short_balance": m["short_balance"],
                    "short_balance_chg": m["short_balance_chg"],
                })

            if sbl:
                entry["sbl_balance"] = {
                    "trade_date": _iso(sbl["trade_date"]),
                    "source": "TWSE-TWT93U",
                    "unit": "股",
                    "sbl_balance": sbl["sbl_balance"],
                    "sbl_balance_chg": sbl["sbl_balance_chg"],
                    "sbl_sell": sbl["sbl_sell"],
                    "sbl_return": sbl["sbl_return"],
                }
                has_sbl_balance = True
            elif sbl_dead:
                entry["sbl_balance"] = None

            if hd:
                holder_entry = {
                    "trade_date": _iso(hd["trade_date"]),
                    "source": "TDCC-OpenData-1-5",
                    "note": "TDCC 每週公布一次(以週五庫存為基準),非每日資料",
                    "big_holder_count": hd["big_holder_count"],
                    "big_holder_pct": hd["big_holder_pct"],
                    "total_holders": hd["total_holders"],
                }
                history_weeks = holder_history_count(conn, sid, as_of=bound)
                if history_weeks < MIN_HISTORY_WEEKS:
                    holder_entry["streak_weeks"] = None
                    holder_entry["streak_direction"] = None
                    holder_entry["streak_note"] = f"history_insufficient({history_weeks}/{MIN_HISTORY_WEEKS})"
                else:
                    streak_rows = holder_pct_streak(conn, sid, 6, as_of=bound)
                    streak_weeks, direction = count_streak(streak_rows, "增", "減")
                    holder_entry["streak_weeks"] = streak_weeks
                    holder_entry["streak_direction"] = direction
                entry["holder_distribution"] = holder_entry
                has_holder_distribution = True

            if q:
                has_quote = True
                entry.update({
                    "quote_trade_date": _iso(q["trade_date"]),
                    "close": q["close"],
                    "dividend_yield": q["dividend_yield"],
                    "pe": q["pe"],
                    "pb": q["pb"],
                })

            if pa:
                prev, sd_count = stop_decline_streak(conn, sid, as_of=bound)
                entry["price_action"] = {
                    "trade_date": _iso(pa["trade_date"]),
                    "source": "TWSE-MI_INDEX",
                    "open": pa["open"],
                    "high": pa["high"],
                    "low": pa["low"],
                    "close": pa["close"],
                    "change_pts": pa["change_pts"],
                    "change_pct": pa["change_pct"],
                    "unit_volume": "張",
                    "volume_lots": pa["volume_lots"],
                    "unit_turnover": "億元",
                    "turnover_yi": pa["turnover_yi"],
                    "prev_trade_date": _iso(prev["trade_date"]) if prev else None,
                    "prev_close": prev["close"] if prev else None,
                    "prev_low": prev["low"] if prev else None,
                    "stop_decline": sd_count > 0 if sd_count is not None else None,
                    "stop_decline_count": sd_count,
                    "stop_decline_rule": "close > prev_close 且 low > prev_low;"
                                         "count = 從 trade_date 往回連續符合的交易日數",
                }
                has_price_action = True

                if q and q["trade_date"] == pa["trade_date"] and q["close"] is not None and pa["close"] is not None:
                    if abs(q["close"] - pa["close"]) > 0.01:
                        inconsistent.append({
                            "stock_id": sid,
                            "stock_name": entry["name"],
                            "trade_date": _iso(pa["trade_date"]),
                            "stock_quote_close": q["close"],
                            "price_action_close": pa["close"],
                            "reason": "stock_quote 與 stock_price_action 同日收盤價不一致",
                        })

            if rev:
                momentum = {
                    "period": rev["period"],
                    "source": "TWSE-t187ap05_L",
                    "unit": "仟元",
                    "revenue": rev["revenue"],
                    "revenue_mom_pct": rev["revenue_mom_pct"],
                    "revenue_yoy_pct": rev["revenue_yoy_pct"],
                }
                history_count = revenue_history_count(conn, sid, max_period=max_rev_period)
                if history_count < MIN_HISTORY_MONTHS:
                    momentum["yoy_streak_months"] = None
                    momentum["yoy_streak_direction"] = None
                    momentum["streak_note"] = f"history_insufficient({history_count}/{MIN_HISTORY_MONTHS})"
                else:
                    streak_rows = revenue_streak(conn, sid, 6, max_period=max_rev_period)
                    streak_months, direction = count_streak(streak_rows, "正", "負")
                    momentum["yoy_streak_months"] = streak_months
                    momentum["yoy_streak_direction"] = direction
                entry["revenue_momentum"] = momentum
                has_revenue_momentum = True

            if fin:
                single = single_quarter_income(conn, sid, fin["period"])
                year, quarter = fin["period"][:4], fin["period"][4:]
                entry["gross_margin"] = {
                    "period": fin["period"],
                    "source": "TWSE-t187ap06_L_ci",
                    "basis": "single_quarter",
                    **(single or dict.fromkeys(
                        ("gross_margin_pct", "operating_margin_pct", "net_margin_pct", "eps"))),
                    "note": "單季 = 本期累計 - 前一季累計;eps 為相減近似值" if single else
                            "資料庫缺同年度前一季累計,無法推算單季,只提供 ytd 累計",
                    "ytd": {
                        "period_range": f"{year}Q1" if quarter == "Q1" else f"{year}Q1-{quarter}",
                        "gross_margin_pct": fin["gross_margin"],
                        "operating_margin_pct": fin["operating_margin"],
                        "net_margin_pct": fin["net_margin"],
                        "eps": fin["eps"],
                    },
                }
                has_gross_margin = True

            if bs:
                entry["balance_sheet"] = {
                    "period": bs["period"],
                    "source": "TWSE-t187ap07_L_ci",
                    "unit": "仟元",
                    "total_assets": bs["total_assets"],
                    "total_liabilities": bs["total_liabilities"],
                    "total_equity": bs["total_equity"],
                    "debt_ratio_pct": bs["debt_ratio"],
                    "book_value_per_share": bs["book_value_per_share"],
                }
                has_balance_sheet = True
                _check_quarter(stale, "balance_sheet", bs, effective_date, "負債比率/每股淨值可能已過期")

            if fin and bs and fin["period"] != bs["period"]:
                inconsistent.append({
                    "stock_id": sid,
                    "stock_name": entry["name"],
                    "financial_income_period": fin["period"],
                    "balance_sheet_period": bs["period"],
                    "reason": "損益表(financial_income)與資產負債表(balance_sheet)最新期別不同步",
                })

            if river:
                river = dict(river)
                river["note"] = (
                    "自建歷史資料庫統計,非官方河流圖;樣本數 < 60 天時百分位不具參考意義"
                    if river["sample_days"] < 60
                    else "自建歷史資料庫統計,非官方河流圖"
                )
                river["eps_basis"] = "trailing_4q_reported"
                river["latest_quarter_included"] = fin["period"] if fin else None
                river["next_rebase_expected"] = _next_rebase_expected(fin["period"]) if fin else None
                entry["pe_river"] = river
                has_pe_river = True

                if fin:
                    gm_period = entry.get("gross_margin", {}).get("period")
                    if gm_period != river["latest_quarter_included"]:
                        inconsistent.append({
                            "stock_id": sid,
                            "stock_name": entry["name"],
                            "gross_margin_period": gm_period,
                            "pe_river_latest_quarter_included": river["latest_quarter_included"],
                            "reason": "gross_margin.period 與 pe_river.latest_quarter_included "
                                      "本應同源卻不同,export_json.py 的計算邏輯有誤",
                        })
                    _check_quarter(
                        stale, "financial_income", fin, effective_date,
                        "gross_margin/pe_river 用的 trailing EPS 分母可能已過期",
                    )

            watchlist_out.append(entry)

        if watchlist_out:
            result["watchlist"] = watchlist_out
            verified.append("watchlist")
            if has_stock_chip:
                _add_stale(stale, "stock_chip", stock_latest, anchor, "TWSE T86 更新延遲")
            if has_quote:
                _add_stale(stale, "stock_quote", quote_latest, anchor, "TWSE BWIBBU_d 更新延遲")
            if has_revenue_momentum:
                verified.append("watchlist[].revenue_momentum")
            if has_gross_margin:
                verified.append("watchlist[].gross_margin")
            if has_pe_river:
                verified.append("watchlist[].pe_river")
            if has_price_action:
                verified.append("watchlist[].price_action")
                _add_stale(stale, "stock_price_action", price_latest, anchor, "TWSE MI_INDEX 更新延遲")
            if has_balance_sheet:
                verified.append("watchlist[].balance_sheet")
            if has_margin_balance:
                verified.append("watchlist[].margin_balance")
                _add_stale(stale, "margin_balance", margin_latest, anchor, "TWSE 約 21:00 後公布")
            if has_sbl_balance:
                verified.append("watchlist[].sbl_balance")
                _add_stale(stale, "sbl_balance", sbl_latest, anchor, "TWSE 約 21:00 後公布")
            if has_holder_distribution:
                verified.append("watchlist[].holder_distribution")
                _add_stale(stale, "holder_distribution", holder_latest, anchor, "TDCC 週更")

    result["data_quality"] = {
        "verified": verified,
        "stale": stale,
        "unavailable": unavailable,
        "inconsistent": inconsistent,
    }

    conn.close()
    return result


def export_weekly_scan(db_path, out_path, date_str=None, fetch_errors=None, watchlist=None):
    data = build_weekly_scan(db_path, date_str, fetch_errors, watchlist=watchlist)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return out_path
