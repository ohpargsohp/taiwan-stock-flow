# 連續趨勢訊號的最低歷史期數門檻(不足時不輸出 streak,避免資料不足被誤標成有效訊號)
MIN_HISTORY_MONTHS = 6   # 月營收 YoY 連續月數(monthly_revenue)
MIN_HISTORY_WEEKS = 6    # 千張大戶佔比連續週數(holder_distribution)


def count_streak(rows, pos_label, neg_label):
    """從「最新一期在前」的 (date_or_period, value) 序列算出連續同向期數。

    - 最新一期為 None 或 0 時(持平/無變化),回傳 (0, None),不把 0 誤歸為負向。
    - 往回遇到 None、0 或變號就立刻停止。
    """
    if not rows:
        return 0, None
    first = rows[0][1]
    if first is None or first == 0:
        return 0, None
    is_pos = first > 0
    direction = pos_label if is_pos else neg_label
    count = 1
    for _, v in rows[1:]:
        if v is None or v == 0 or (v > 0) != is_pos:
            break
        count += 1
    return count, direction


def dealer_streak(conn, days=6, as_of=None):
    """大盤自營商(自行買賣)近 N 日方向,判斷連續同向(核心指標)"""
    if as_of:
        return conn.execute("""
            SELECT trade_date, dealer_self_net FROM market_chip
            WHERE trade_date <= ?
            ORDER BY trade_date DESC LIMIT ?
        """, (as_of, days)).fetchall()
    return conn.execute("""
        SELECT trade_date, dealer_self_net FROM market_chip
        ORDER BY trade_date DESC LIMIT ?
    """, (days,)).fetchall()


def revenue_streak(conn, stock_id, periods=6, max_period=None):
    """個股近 N 期月營收 YoY 增減(%),用來判斷連續正/負成長(營收動能核心指標)。
    只回傳實際有 YoY 數字的期別,依 period DESC 排序(最新一期在前)。"""
    if max_period:
        return conn.execute("""
            SELECT period, revenue_yoy_pct FROM monthly_revenue
            WHERE stock_id = ? AND revenue_yoy_pct IS NOT NULL AND period <= ?
            ORDER BY period DESC LIMIT ?
        """, (stock_id, max_period, periods)).fetchall()
    return conn.execute("""
        SELECT period, revenue_yoy_pct FROM monthly_revenue
        WHERE stock_id = ? AND revenue_yoy_pct IS NOT NULL
        ORDER BY period DESC LIMIT ?
    """, (stock_id, periods)).fetchall()


def revenue_history_count(conn, stock_id, max_period=None):
    """個股目前累積了幾期有 YoY 數字的月營收,用來判斷 revenue_streak() 算出來的
    連續月數是否可信。"""
    if max_period:
        return conn.execute("""
            SELECT COUNT(*) FROM monthly_revenue
            WHERE stock_id = ? AND revenue_yoy_pct IS NOT NULL AND period <= ?
        """, (stock_id, max_period)).fetchone()[0]
    return conn.execute("""
        SELECT COUNT(*) FROM monthly_revenue
        WHERE stock_id = ? AND revenue_yoy_pct IS NOT NULL
    """, (stock_id,)).fetchone()[0]


def holder_history_count(conn, stock_id, as_of=None):
    """個股 holder_distribution 目前累積了幾週的快照,用來判斷 holder_pct_streak()
    算出來的連續加碼/派發週數是否可信。"""
    if as_of:
        return conn.execute(
            "SELECT COUNT(*) FROM holder_distribution "
            "WHERE stock_id = ? AND big_holder_pct IS NOT NULL AND trade_date <= ?",
            (stock_id, as_of),
        ).fetchone()[0]
    return conn.execute(
        "SELECT COUNT(*) FROM holder_distribution "
        "WHERE stock_id = ? AND big_holder_pct IS NOT NULL",
        (stock_id,),
    ).fetchone()[0]


def holder_pct_streak(conn, stock_id, weeks=6, as_of=None):
    """個股近 N 期千張大戶(TDCC 持股分級最高級距)佔集保庫存比例的週對週增減,
    回傳 (trade_date, 較前一期增減百分點)、最新一期在前。"""
    if as_of:
        rows = conn.execute("""
            SELECT trade_date, big_holder_pct FROM holder_distribution
            WHERE stock_id = ? AND big_holder_pct IS NOT NULL AND trade_date <= ?
            ORDER BY trade_date DESC LIMIT ?
        """, (stock_id, as_of, weeks + 1)).fetchall()
    else:
        rows = conn.execute("""
            SELECT trade_date, big_holder_pct FROM holder_distribution
            WHERE stock_id = ? AND big_holder_pct IS NOT NULL
            ORDER BY trade_date DESC LIMIT ?
        """, (stock_id, weeks + 1)).fetchall()
    return [(rows[i][0], round(rows[i][1] - rows[i + 1][1], 2)) for i in range(len(rows) - 1)]


def single_quarter_income(conn, stock_id, period):
    """個股單季損益(毛利率/營益率/淨利率/EPS)。TWSE t187ap06 是年初至該季累計,
    Q2~Q4 要減掉同年度前一季的累計才是單季;Q1 累計就是單季。
    資料庫缺前一季時回 None,不拿累計數字充當單季。
    EPS 相減是近似值:各期加權平均股數不同,與公司自結的單季 EPS 可能有些微差異。"""
    cols = ("revenue", "gross_profit", "operating_income", "net_income", "eps")

    def cumulative(p):
        return conn.execute(
            f"SELECT {', '.join(cols)} FROM financial_income WHERE stock_id = ? AND period = ?",
            (stock_id, p),
        ).fetchone()

    year, quarter = period[:4], int(period[5:])
    cur = cumulative(period)
    prev = cumulative(f"{year}Q{quarter - 1}") if quarter > 1 else (0,) * len(cols)
    if not cur or not prev:
        return None

    revenue, gross, operating, net, eps = (
        c - p if c is not None and p is not None else None for c, p in zip(cur, prev)
    )

    def pct(v):
        return round(v / revenue * 100, 2) if v is not None and revenue else None

    return {
        "gross_margin_pct": pct(gross),
        "operating_margin_pct": pct(operating),
        "net_margin_pct": pct(net),
        "eps": round(eps, 2) if eps is not None else None,
    }


def pe_river(conn, stock_id, as_of=None):
    """個股歷史 PE 統計(自建版河流圖):用累積的 stock_quote.pe 算出目前 PE
    落在歷史分布的第幾百分位、歷史最小/最大值。"""
    if as_of:
        rows = conn.execute("""
            SELECT trade_date, pe FROM stock_quote
            WHERE stock_id = ? AND pe IS NOT NULL AND trade_date <= ?
            ORDER BY trade_date
        """, (stock_id, as_of)).fetchall()
    else:
        rows = conn.execute("""
            SELECT trade_date, pe FROM stock_quote
            WHERE stock_id = ? AND pe IS NOT NULL
            ORDER BY trade_date
        """, (stock_id,)).fetchall()
    if not rows:
        return None

    pes_sorted = sorted(r[1] for r in rows)
    since, _ = rows[0]
    latest_date, latest_pe = rows[-1]
    n = len(pes_sorted)
    rank = sum(1 for v in pes_sorted if v <= latest_pe)
    return {
        "sample_days": n,
        "since": since,
        "as_of": latest_date,
        "current_pe": latest_pe,
        "min_pe": pes_sorted[0],
        "max_pe": pes_sorted[-1],
        "percentile": round(rank / n * 100, 1),
    }


def stop_decline_streak(conn, stock_id, days=20, as_of=None):
    """個股止跌訊號:「收盤 > 前一交易日收盤 且 盤中低 > 前一交易日盤中低」。
    回傳 (prev_row, streak):prev_row 是最新一天的前一交易日那筆 stock_price_action
    (不相鄰或查無則為 None),streak 是從最新一天往回連續符合止跌條件的天數(0 = 今天不符合)。"""
    from core.calendar import previous_trading_day

    if as_of:
        rows = conn.execute("""
            SELECT trade_date, close, low FROM stock_price_action
            WHERE stock_id = ? AND trade_date <= ?
            ORDER BY trade_date DESC LIMIT ?
        """, (stock_id, as_of, days + 1)).fetchall()
    else:
        rows = conn.execute("""
            SELECT trade_date, close, low FROM stock_price_action
            WHERE stock_id = ? ORDER BY trade_date DESC LIMIT ?
        """, (stock_id, days + 1)).fetchall()
    if len(rows) < 2 or previous_trading_day(rows[0][0]) != rows[1][0]:
        return None, None

    streak = 0
    for i in range(len(rows) - 1):
        (d, close, low), (pd, prev_close, prev_low) = rows[i], rows[i + 1]
        if i > 0 and previous_trading_day(d) != pd:
            break
        if None in (close, low, prev_close, prev_low) or not (close > prev_close and low > prev_low):
            break
        streak += 1
    return rows[1], streak
