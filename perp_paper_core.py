#!/usr/bin/env python3
"""Round 2 50/50 Blend perp PAPER engine (pure, no network, no orders).

Rules copied from /workspace/desk-backtests/new-strats (backtest_r2_perps.py, verify_r2_final.py):

Sleeve donchian_1x  (shadow donchian_2x): 1D Two-Way Donchian 30/15 L+S, PERP_42, 6 slots.
  * Daily bars = 24 consecutive 1H bars counted from the token's backtest data start
    (R1_12 tokens: 00:00 UTC; the other 30 PERP_42 tokens: 02:00 UTC). The Round 2 data for
    those 30 tokens began 2025-12-21 02:00 UTC and resample_bars() groups by array index,
    so their validated "daily" bars are 02:00->02:00 UTC. Reproduced here for zero drift.
  * Long entry:  close[i] > max(high[i-30:i]);  Short entry: close[i] < min(low[i-30:i]).
    strength = close/prev_hi - 1 (long) or 1 - close/prev_lo (short).
  * Exit long:  close[b] < min(low[b-15:b]);  exit short: close[b] > max(high[b-15:b]).
  * Backstop -15% from entry, checked on 1H intrabar low (long) / high (short); fill at the stop.
  * After any trade on a token the next daily bar of that token is not evaluated for entry
    (backtest: i = exit_bar + 1).
Sleeve panic_pump_2x: 4H Two-Way Panic+Pump dd12/pu22, tp8/sl6/h10, -12% backstop, R1_12, 4 slots, 2x.
  * 4H bars aligned to 00/04/08/12/16/20 UTC (R1_12 data starts 00:00 UTC).
  * lb=6 window INCLUDES the signal bar: hi = max(high[i-6..i]), lo = min(low[i-6..i]).
  * Long:  close/hi - 1 <= -0.12 and close > open.  Short (only if no long): close/lo - 1 >= 0.22 and close < open.
  * strength = |dd| (long) or pu (short).
  * Exit on 4H close: ret >= +8% TP, ret <= -6% SL, or 10th held 4H bar (40h).
  * Backstop -12% on 1H intrabar; fill at the stop. Token busy until exit hour + 1.
Portfolio (simulate_perp_portfolio): trades ordered by (entry_ts, -strength, sym); skip if slots full
  or token already open in that book; equity = cash + sum(open margins) (cost basis, not marked);
  margin = min(cash, equity/slots); skip if margin <= 1 or equity <= 10.
  net = gross - funding_cost - 0.0020 (RT); pnl = margin * max(-1, net*leverage).
  Liquidation: leverage > 1 and worst adverse <= -(1/lev - 0.025) -> lose whole margin.
  Funding: settlements with entry_ts < fundingTime <= exit_ts; long pays positive rate.

D222 short-only books: same rules with longs disabled (backtest allow_long=False). They run on their own
  sleeves (donchian_short, panic_pump_short) with separate busy/phantom state, so the two-way books are
  unaffected and a skipped long never blocks a later short.
"""
from __future__ import annotations

import json
import sqlite3
import time

H_MS = 3_600_000
D_MS = 86_400_000

R1_12 = ["SOL", "BTC", "ETH", "BONK", "JUP", "RAY", "PYTH", "FARTCOIN", "WIF", "RENDER", "POPCAT", "JTO"]
PERP_42 = ['AAVE', 'ACT', 'ADA', 'APT', 'ARB', 'AVAX', 'BOME', 'BONK', 'BTC', 'DOGE', 'ENA', 'ETH',
           'FARTCOIN', 'HYPE', 'INJ', 'JTO', 'JUP', 'KMNO', 'LINK', 'LTC', 'MEW', 'MOODENG', 'NEAR',
           'OP', 'PENGU', 'PEPE', 'POPCAT', 'PYTH', 'RAY', 'RENDER', 'SEI', 'SHIB', 'SOL', 'SPX',
           'SUI', 'TIA', 'TRUMP', 'UNI', 'VIRTUAL', 'W', 'WIF', 'XRP']

FEE_SIDE = 0.0010          # 0.10%/side taker = 0.20% RT on entry notional (backtest PERP_RT_COST)
RT_COST = 0.0020
MAINT_MARGIN = 0.025

DON_ENTRY_LB = 30
DON_EXIT_LB = 15
DON_BACKSTOP = 0.15
PP_LB = 6
PP_DROP = 0.12
PP_PUMP = 0.22
PP_TP = 0.08
PP_SL = 0.06
PP_MAX_HOLD = 10
PP_BACKSTOP = 0.12

BOOKS = {
    # book: (sleeve, leverage, slots, initial equity)
    "donchian_1x": ("donchian", 1.0, 6, 500.0),
    "panic_pump_2x": ("panic_pump", 2.0, 4, 500.0),
    "donchian_2x": ("donchian", 2.0, 6, 1000.0),   # shadow
    # D222 short-only books
    "short_donchian_1x": ("donchian_short", 1.0, 6, 1000.0),
    "short_panic_pump_2x": ("panic_pump_short", 2.0, 4, 1000.0),
    "short_blend_donchian_1x": ("donchian_short", 1.0, 6, 500.0),
    "short_blend_panic_pump_2x": ("panic_pump_short", 2.0, 4, 500.0),
}
BLEND_BOOKS = ("donchian_1x", "panic_pump_2x")
SHORT_BLEND_BOOKS = ("short_blend_donchian_1x", "short_blend_panic_pump_2x")
SHORT_SLEEVES = {"donchian_short": "donchian", "panic_pump_short": "panic_pump"}


def base_sleeve(sleeve: str) -> str:
    """Rule set a sleeve follows ('donchian' or 'panic_pump')."""
    return SHORT_SLEEVES.get(sleeve, sleeve)


def side_allowed(sleeve: str, side: int) -> bool:
    return side == -1 if sleeve in SHORT_SLEEVES else side in (1, -1)


def daily_offset_ms(sym: str) -> int:
    """UTC offset of the token's daily-bar boundary (see module docstring)."""
    return 0 if sym in R1_12 else 2 * H_MS


def liq_threshold(leverage: float) -> float:
    return -(1.0 / leverage - MAINT_MARGIN) if leverage > 1.0 else -0.99


# ---------------------------------------------------------------- bars
def resample(h1: dict, hours: int, offset_ms: int = 0):
    """h1: {ts_ms: (o, h, l, c)} finalized 1H bars -> list of complete aggregated bars
    (start, o, h, l, c) aligned to offset + k*hours, oldest first. Incomplete groups are dropped."""
    span = hours * H_MS
    groups: dict[int, list] = {}
    for ts in sorted(h1):
        start = ts - ((ts - offset_ms) % span)
        groups.setdefault(start, []).append(ts)
    out = []
    for start in sorted(groups):
        tss = groups[start]
        if len(tss) != hours or tss[0] != start or tss[-1] != start + (hours - 1) * H_MS:
            continue
        rows = [h1[t] for t in tss]
        out.append((start, rows[0][0], max(r[1] for r in rows), min(r[2] for r in rows), rows[-1][3]))
    return out


# ---------------------------------------------------------------- signals
def donchian_entry(dbars, i=None):
    """Evaluate entry on daily bar index i (default last). Returns (side, strength) or None."""
    if i is None:
        i = len(dbars) - 1
    if i < DON_ENTRY_LB:
        return None
    prev_hi = max(b[2] for b in dbars[i - DON_ENTRY_LB:i])
    prev_lo = min(b[3] for b in dbars[i - DON_ENTRY_LB:i])
    c = dbars[i][4]
    if c > prev_hi:
        return 1, c / prev_hi - 1.0
    if c < prev_lo:
        return -1, 1.0 - c / prev_lo
    return None


def donchian_exit(dbars, side, b=None) -> bool:
    """Channel exit evaluated on daily bar index b (default last)."""
    if b is None:
        b = len(dbars) - 1
    if b < DON_EXIT_LB:
        return False
    c = dbars[b][4]
    if side == 1:
        return c < min(x[3] for x in dbars[b - DON_EXIT_LB:b])
    return c > max(x[2] for x in dbars[b - DON_EXIT_LB:b])


def panic_pump_entry(b4, i=None):
    if i is None:
        i = len(b4) - 1
    if i < PP_LB:
        return None
    hi = max(x[2] for x in b4[i - PP_LB:i + 1])
    lo = min(x[3] for x in b4[i - PP_LB:i + 1])
    c, o = b4[i][4], b4[i][1]
    dd = c / hi - 1.0
    pu = c / lo - 1.0
    if dd <= -PP_DROP and c > o:
        return 1, abs(dd)
    if pu >= PP_PUMP - 1e-12 and c < o:
        return -1, pu
    return None


def sleeve_entry(sleeve, bars):
    """Entry signal for a sleeve; short-only sleeves ignore long signals."""
    sig = donchian_entry(bars) if base_sleeve(sleeve) == "donchian" else panic_pump_entry(bars)
    if sig and not side_allowed(sleeve, sig[0]):
        return None
    return sig


def side_ret(side, px, entry) -> float:
    return (px / entry - 1.0) if side == 1 else (1.0 - px / entry)


def panic_pump_close_exit(side, close, entry, held_bars):
    """Exit reason on a completed held 4H bar close, or None."""
    r = side_ret(side, close, entry)
    if r >= PP_TP - 1e-12:
        return "tp"
    if r <= -PP_SL + 1e-12:
        return "sl"
    if held_bars >= PP_MAX_HOLD:
        return "time"
    return None


def adverse(side, entry, hi, lo) -> float:
    return (lo / entry - 1.0) if side == 1 else (1.0 - hi / entry)


def backstop_hit(side, entry, hi, lo, backstop) -> bool:
    return adverse(side, entry, hi, lo) <= -backstop + 1e-12


def backstop_price(side, entry, backstop) -> float:
    return entry * (1.0 - backstop) if side == 1 else entry * (1.0 + backstop)


def funding_cost_frac(side, rates) -> float:
    """rates: funding rates settled while held. >0 => cost (paid)."""
    return side * float(sum(rates))


# ---------------------------------------------------------------- fills
def entry_fill(side, bid, ask) -> float:
    return ask if side == 1 else bid


def exit_fill(side, bid, ask) -> float:
    return bid if side == 1 else ask


# ---------------------------------------------------------------- DB
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS bars1h(sym TEXT, ts INTEGER, o REAL, h REAL, l REAL, c REAL, PRIMARY KEY(sym, ts));
CREATE TABLE IF NOT EXISTS funding(sym TEXT, ts INTEGER, rate REAL, PRIMARY KEY(sym, ts));
CREATE TABLE IF NOT EXISTS positions(
  id INTEGER PRIMARY KEY AUTOINCREMENT, book TEXT, sleeve TEXT, sym TEXT, side INTEGER,
  status TEXT, shadow INTEGER DEFAULT 0, strength REAL, signal_bar_ts INTEGER, boundary_ts INTEGER,
  entry_ts INTEGER, entry_px REAL, entry_bid REAL, entry_ask REAL, entry_mid REAL, entry_latency_s REAL,
  margin REAL, leverage REAL, notional REAL, entry_fee REAL, funding REAL DEFAULT 0,
  last_checked_hour INTEGER, worst_adv REAL DEFAULT 0,
  exit_due_ts INTEGER, exit_reason TEXT,
  exit_ts INTEGER, exit_px REAL, exit_bid REAL, exit_ask REAL, exit_mid REAL, exit_latency_s REAL,
  exit_fee REAL, gross_ret REAL, net_ret_margin REAL, pnl REAL, skip_reason TEXT);
CREATE TABLE IF NOT EXISTS equity(ts INTEGER, book TEXT, equity REAL, cash REAL, unreal REAL, PRIMARY KEY(ts, book));
CREATE TABLE IF NOT EXISTS events(ts INTEGER, level TEXT, msg TEXT);
"""


def connect(path: str) -> sqlite3.Connection:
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


def log_event(con, level, msg, ts=None):
    con.execute("INSERT INTO events(ts, level, msg) VALUES(?, ?, ?)", (int(ts or time.time() * 1000), level, msg))


class Book:
    """One simulated isolated-margin book."""

    def __init__(self, con, name):
        self.con = con
        self.name = name
        self.sleeve, self.lev, self.slots, self.initial = BOOKS[name]
        self.shadow = 1 if name == "donchian_2x" else 0
        if meta_get(con, f"cash:{name}") is None:
            meta_set(con, f"cash:{name}", self.initial)
            meta_set(con, f"peak:{name}", self.initial)

    @property
    def cash(self):
        return float(meta_get(self.con, f"cash:{self.name}"))

    @cash.setter
    def cash(self, v):
        meta_set(self.con, f"cash:{self.name}", float(v))

    def open_rows(self):
        return self.con.execute("SELECT * FROM positions WHERE book=? AND status='open' ORDER BY id", (self.name,)).fetchall()

    def equity_cost(self):
        return self.cash + sum(r["margin"] for r in self.open_rows())


def unrealized(row, bid, ask):
    """Mark-to-market PnL of an open position if closed now at bid/ask, incl. exit fee & funding so far."""
    px = exit_fill(row["side"], bid, ask)
    g = side_ret(row["side"], px, row["entry_px"])
    net = g - FEE_SIDE - (row["funding"] or 0.0) / row["notional"]
    return row["margin"] * max(-1.0, net * row["leverage"])


def close_position(con, book: Book, row, px, reason, ts, bid=None, ask=None, latency=None, liquidated=False):
    notional = row["notional"]
    if liquidated:
        pnl = -row["margin"]
        net_m = -1.0
        exit_fee = 0.0
        g = side_ret(row["side"], px, row["entry_px"])
    else:
        g = side_ret(row["side"], px, row["entry_px"])
        exit_fee = FEE_SIDE * notional
        fund_frac = (row["funding"] or 0.0) / notional
        net_m = max(-1.0, (g - fund_frac - RT_COST) * row["leverage"])
        pnl = row["margin"] * net_m
    # cash: margin back + gross - exit fee - funding (funding was charged from cash when settled)
    if not liquidated:
        # loss on an isolated slot is capped at its margin
        book.cash = book.cash + max(0.0, row["margin"] + g * notional - exit_fee)
    con.execute("""UPDATE positions SET status=?, exit_ts=?, exit_px=?, exit_bid=?, exit_ask=?, exit_mid=?,
                   exit_latency_s=?, exit_fee=?, gross_ret=?, net_ret_margin=?, pnl=?, exit_reason=? WHERE id=?""",
                ("liquidated" if liquidated else "closed", int(ts), px, bid, ask,
                 (bid + ask) / 2 if bid and ask else None, latency, exit_fee, g, net_m, pnl, reason, row["id"]))
    con.commit()
    return pnl


def settle_funding(con, book: Book, row, fts, rate):
    """Apply one funding settlement to an open position (long pays positive rate)."""
    pay = row["side"] * rate * row["notional"]
    book.cash = book.cash - pay
    con.execute("UPDATE positions SET funding=COALESCE(funding,0)+? WHERE id=?", (pay, row["id"]))
    con.commit()
    return pay
