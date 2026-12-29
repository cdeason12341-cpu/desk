"""Rules and paper accounting for desk-cbprem-paper (D224). PAPER ONLY.

Round 3 "coinbase prem 7d" (macro.py / final.py / lib.psim):
  hourly premium = Coinbase BTC-USD close / Binance BTCUSDT spot close - 1
  daily premium  = mean of the 24 hourly premiums of the UTC day
  m7 = 7-day mean of the daily premium; base = 90-day mean of m7
  long 1x if m7 > base, else short 1x
  signal at 00:00 UTC, filled at the open of the 01:00 UTC bar
  resize to 1x equity on a flip and every 7 days (Fridays 00:00 UTC, as in the backtest)
"""
import json
import math
import sqlite3

H = 3600
D = 86400
T0 = 1656633600          # 2022-07-01 00:00 UTC, anchor of the backtest's weekly rebalance
MA_DAYS = 7
BASE_DAYS = 90
NEED_DAYS = MA_DAYS + BASE_DAYS - 1   # 96
START_EQUITY = 1000.0
LEVERAGE = 1.0
COST_SIDE = 0.0010       # fee + slippage per side (backtest tier for >$100M/day)
MAINT = 0.025
FILL_LAG = H
FUNDING_GRACE = 20 * 60
DATA_GRACE = 30 * 60
GAP_GRACE = 2 * H
BAR_SETTLE = 60

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS spot(src TEXT, ts INTEGER, c REAL, PRIMARY KEY(src, ts));
CREATE TABLE IF NOT EXISTS perp(ts INTEGER PRIMARY KEY, o REAL, h REAL, l REAL, c REAL);
CREATE TABLE IF NOT EXISTS funding(ts INTEGER PRIMARY KEY, rate REAL);
CREATE TABLE IF NOT EXISTS funding_paid(ts INTEGER PRIMARY KEY, rate REAL, units REAL, px REAL, paid REAL, estimated INTEGER);
CREATE TABLE IF NOT EXISTS signals(day INTEGER PRIMARY KEY, prem REAL, m7 REAL, base REAL, z REAL, side INTEGER, hours INTEGER, computed INTEGER);
CREATE TABLE IF NOT EXISTS fills(id INTEGER PRIMARY KEY, ts INTEGER, reason TEXT, px REAL, u0 REAL, u1 REAL, cost REAL, equity REAL);
CREATE TABLE IF NOT EXISTS trades(id INTEGER PRIMARY KEY, side INTEGER, entry_ts INTEGER, entry_px REAL, exit_ts INTEGER, exit_px REAL,
    pnl REAL DEFAULT 0, fees REAL DEFAULT 0, funding REAL DEFAULT 0, status TEXT DEFAULT 'open');
CREATE TABLE IF NOT EXISTS equity(ts INTEGER PRIMARY KEY, equity REAL, px REAL);
"""


def connect(path):
    con = sqlite3.connect(path, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.executescript(SCHEMA)
    return con


def meta_get(con, k, default=None):
    r = con.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return json.loads(r[0]) if r else default


def meta_set(con, k, v):
    con.execute("INSERT OR REPLACE INTO meta(k, v) VALUES(?, ?)", (k, json.dumps(v)))


# ------------------------------------------------------------------ signal
def daily_premiums(cb, bn):
    """cb, bn: {hour_ts: close}. Coinbase gaps are forward-filled; missing Binance hours are skipped."""
    if not cb or not bn:
        return {}
    last = None
    acc = {}
    for ts in range(min(cb), max(bn) + H, H):
        if ts in cb:
            last = cb[ts]
        b = bn.get(ts)
        if b and last:
            a = acc.setdefault(ts - ts % D, [0.0, 0])
            a[0] += last / b - 1.0
            a[1] += 1
    return {d: (s / n, n) for d, (s, n) in acc.items()}


def compute_signal(daily, day):
    """Signal from the 96 daily premiums ending on 'day' (inclusive). None if history is short."""
    days = [day - k * D for k in range(NEED_DAYS - 1, -1, -1)]
    if any(d not in daily for d in days):
        return None
    p = [daily[d][0] for d in days]
    m = [sum(p[i - MA_DAYS + 1:i + 1]) / MA_DAYS for i in range(MA_DAYS - 1, NEED_DAYS)]
    base = sum(m) / BASE_DAYS
    sd = math.sqrt(sum((x - base) ** 2 for x in m) / (BASE_DAYS - 1))
    z = (m[-1] - base) / sd if sd > 0 else 0.0
    return dict(day=day, prem=p[-1], m7=m[-1], base=base, z=z, side=1 if z > 0 else -1, hours=daily[day][1])


def is_rebalance(t):
    """t = 00:00 UTC signal time."""
    return ((t - T0) // D) % 7 == 0


def load_spot(con, src, since):
    return {r[0]: r[1] for r in con.execute("SELECT ts, c FROM spot WHERE src=? AND ts>=?", (src, since))}


def load_daily(con, since):
    return daily_premiums(load_spot(con, "cb", since), load_spot(con, "bn", since))


def ensure_signal(con, day, now):
    r = con.execute("SELECT * FROM signals WHERE day=?", (day,)).fetchone()
    if r:
        return dict(r)
    end = day + D
    if now < end:
        return None
    for src in ("cb", "bn"):
        if meta_get(con, "fetched:" + src, 0) < end + BAR_SETTLE:
            return None
    since = day - NEED_DAYS * D
    cb, bn = load_spot(con, "cb", since), load_spot(con, "bn", since)
    if now < end + DATA_GRACE and ((end - H) not in cb or (end - H) not in bn):
        return None
    s = compute_signal(daily_premiums(cb, bn), day)
    if s is None:
        return None
    s["computed"] = int(now)
    con.execute("INSERT INTO signals(day, prem, m7, base, z, side, hours, computed) "
                "VALUES(:day,:prem,:m7,:base,:z,:side,:hours,:computed)", s)
    return s


# ------------------------------------------------------------------ accounting
def _book(con, st, pnl=0.0, fee=0.0, fund=0.0):
    st["eq"] += pnl - fee - fund
    if st["trade"]:
        con.execute("UPDATE trades SET pnl=pnl+?, fees=fees+?, funding=funding+? WHERE id=?",
                    (pnl - fee - fund, fee, fund, st["trade"]))


def mark(con, st, px):
    if st["units"]:
        _book(con, st, pnl=st["units"] * (px - st["ref"]))
    st["ref"] = px


def settle_funding(con, st, ts, rate, estimated=False):
    """Positive rate: longs pay shorts. Charged on position value at settlement."""
    if not st["units"]:
        return 0.0
    paid = st["units"] * st["ref"] * rate
    _book(con, st, fund=paid)
    con.execute("INSERT OR REPLACE INTO funding_paid VALUES(?,?,?,?,?,?)",
                (ts, rate, st["units"], st["ref"], paid, int(estimated)))
    return paid


def rebalance(con, st, ts, side, px, reason):
    mark(con, st, px)
    u0 = st["units"]
    u1 = side * LEVERAGE * st["eq"] / px
    cost = abs(u1 - u0) * px * COST_SIDE
    rest = cost
    if st["trade"] and side != st["side"]:
        c0 = abs(u0) * px * COST_SIDE
        _book(con, st, fee=c0)
        rest -= c0
        con.execute("UPDATE trades SET exit_ts=?, exit_px=?, status='closed' WHERE id=?", (ts, px, st["trade"]))
        st["trade"] = None
    if side and not st["trade"]:
        st["trade"] = con.execute("INSERT INTO trades(side, entry_ts, entry_px) VALUES(?,?,?)", (side, ts, px)).lastrowid
    _book(con, st, fee=rest)
    st["units"], st["side"] = u1, side
    con.execute("INSERT INTO fills(ts, reason, px, u0, u1, cost, equity) VALUES(?,?,?,?,?,?,?)",
                (ts, reason, px, u0, u1, cost, st["eq"]))


def check_liquidation(con, st, ts, bar):
    u = st["units"]
    if not u:
        return False
    worst = bar[2] if u > 0 else bar[1]
    if st["eq"] + u * (worst - st["ref"]) <= MAINT * abs(u) * bar[3]:
        _book(con, st, pnl=-st["eq"])
        con.execute("UPDATE trades SET exit_ts=?, exit_px=?, status='liquidated' WHERE id=?", (ts, worst, st["trade"]))
        st.update(eq=0.0, units=0.0, trade=None, side=0, liquidated=True)
        return True
    return False


def get_bar(con, h, now):
    r = con.execute("SELECT o, h, l, c FROM perp WHERE ts=?", (h,)).fetchone()
    if r:
        return tuple(r)
    later = con.execute("SELECT 1 FROM perp WHERE ts>? LIMIT 1", (h,)).fetchone()
    if later or meta_get(con, "fetched:perp", 0) >= h + GAP_GRACE:
        p = con.execute("SELECT c FROM perp WHERE ts<? ORDER BY ts DESC LIMIT 1", (h,)).fetchone()
        if p:
            return (p[0],) * 4
    return None


def get_funding(con, h, now):
    r = con.execute("SELECT rate FROM funding WHERE ts=?", (h,)).fetchone()
    if r:
        return r[0], False
    if now < h + FUNDING_GRACE:
        return None
    p = con.execute("SELECT rate FROM funding WHERE ts<? ORDER BY ts DESC LIMIT 1", (h,)).fetchone()
    return (p[0] if p else 0.0), True


def start(con, now, px):
    """Open the book at the live price with the latest completed day's signal."""
    now = int(now)
    s = ensure_signal(con, now // D * D - D, now)
    if s is None:
        return None
    st = dict(eq=START_EQUITY, units=0.0, ref=px, cursor=(now // H + 1) * H, opened=False,
              trade=None, side=0, liquidated=False, started=now)
    rebalance(con, st, now, s["side"], px, "start")
    con.execute("INSERT OR REPLACE INTO equity VALUES(?,?,?)", (now, st["eq"], px))
    meta_set(con, "state", st)
    con.commit()
    return st


def advance(con, now, log=None):
    """Process hourly steps in order. Each step commits atomically."""
    st = meta_get(con, "state")
    while st and not st["liquidated"]:
        h = st["cursor"]
        if now < h + BAR_SETTLE:
            break
        bar = get_bar(con, h, now)
        if bar is None:
            break
        if not st["opened"]:
            f = get_funding(con, h, now)
            if f is None:
                break
            sig = None
            if h % D == FILL_LAG:
                sig = ensure_signal(con, h - FILL_LAG - D, now)
                if sig is None:
                    break
            mark(con, st, bar[0])
            settle_funding(con, st, h, f[0], f[1])
            if sig is not None:
                reason = "flip" if sig["side"] != st["side"] else ("weekly" if is_rebalance(h - FILL_LAG) else None)
                if reason:
                    rebalance(con, st, h, sig["side"], bar[0], reason)
                    if log:
                        log("%s to %+d at %.2f equity %.2f" % (reason, sig["side"], bar[0], st["eq"]))
            st["opened"] = True
            meta_set(con, "state", st)
            con.commit()
        if now < h + H + BAR_SETTLE or meta_get(con, "fetched:perp", 0) < h + H + BAR_SETTLE:
            break
        if check_liquidation(con, st, h, bar):
            if log:
                log("LIQUIDATED")
        else:
            mark(con, st, bar[3])
        con.execute("INSERT OR REPLACE INTO equity VALUES(?,?,?)", (h + H, st["eq"], bar[3]))
        st["cursor"], st["opened"] = h + H, False
        meta_set(con, "state", st)
        con.commit()
    return st
