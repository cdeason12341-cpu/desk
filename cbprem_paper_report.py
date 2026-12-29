#!/usr/bin/env python3
"""Report for desk-cbprem-paper (D224). Reads data/cbprem_paper.db read-only."""
import datetime as dt
import os
import sqlite3
import sys
import time
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cbprem_paper_core as C

DB = os.environ.get("CBPREM_PAPER_DB", "/opt/desk/data/cbprem_paper.db")
CT = ZoneInfo("America/Chicago")


def ct(ts):
    return dt.datetime.fromtimestamp(ts, CT).strftime("%b %d %I:%M %p CT")


def uday(ts):
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%b %d")


def pct(x):
    return f"{x * 100:+.4f}%"


def side(s):
    return {1: "LONG", -1: "SHORT"}.get(s, "FLAT")


def reset_ts(now):
    """Most recent 8 AM CT."""
    t = dt.datetime.fromtimestamp(now, CT)
    r = t.replace(hour=8, minute=0, second=0, microsecond=0)
    if t < r:
        r = (t - dt.timedelta(days=1)).replace(hour=8, minute=0, second=0, microsecond=0)
    return int(r.timestamp())


def render(con, now):
    L = [f"desk-cbprem-paper (D224) PAPER ONLY | Coinbase premium on BTC, 1x | now {ct(now)}"]
    hb = C.meta_get(con, "heartbeat")
    L.append(f"last update: {ct(hb) if hb else 'never'}")
    s = con.execute("SELECT * FROM signals ORDER BY day DESC LIMIT 1").fetchone()
    if s:
        L += ["", f"Signal: {side(s['side'])}  (from UTC day {uday(s['day'])}, closed {ct(s['day'] + C.D)})",
              f"  daily premium   {pct(s['prem'])}  ({s['hours']} hours)",
              f"  7-day average   {pct(s['m7'])}",
              f"  90-day average  {pct(s['base'])}",
              f"  difference      {pct(s['m7'] - s['base'])}  (z {s['z']:+.2f})"]
        today = now // C.D * C.D
        daily = C.load_daily(con, today - C.NEED_DAYS * C.D)
        p = C.compute_signal(daily, today)
        if p:
            L.append(f"  today so far    {pct(p['prem'])}  ({p['hours']} hours; provisional next signal {side(p['side'])})")
        nxt = today + C.D
        fill = today + C.FILL_LAG
        L.append(f"  next check {ct(nxt)}, next fill window {ct(fill if fill > now else fill + C.D)}")
    else:
        L.append("Signal: not ready")
    st = C.meta_get(con, "state")
    if not st:
        L.append("Book not started yet.")
        return "\n".join(L)
    q = C.meta_get(con, "quote") or [now, st["ref"]]
    px = q[1]
    eq = st["eq"] + st["units"] * (px - st["ref"])
    r = con.execute("SELECT equity FROM equity WHERE ts<=? ORDER BY ts DESC LIMIT 1", (reset_ts(now),)).fetchone()
    base = r[0] if r else C.START_EQUITY
    pk, mdd = C.START_EQUITY, 0.0
    for v in [x[0] for x in con.execute("SELECT equity FROM equity ORDER BY ts")] + [eq]:
        pk = max(pk, v)
        mdd = min(mdd, v / pk - 1)
    fees = con.execute("SELECT COALESCE(SUM(cost),0) FROM fills").fetchone()[0]
    fund, nf, est = con.execute("SELECT COALESCE(SUM(paid),0), COUNT(*), COALESCE(SUM(estimated),0) FROM funding_paid").fetchone()
    closed = [x[0] for x in con.execute("SELECT pnl FROM trades WHERE status!='open'")]
    wins = sum(1 for x in closed if x > 0)
    L += ["", f"Book started {ct(st['started'])}",
          f"  equity ${eq:,.2f} (start ${C.START_EQUITY:,.2f})",
          f"  profit since 8 AM CT {eq - base:+.2f}   (all-time {eq - C.START_EQUITY:+.2f}, {(eq / C.START_EQUITY - 1) * 100:+.2f}%)",
          f"  position {side(st['side'])} {abs(st['units']):.6f} BTC (${abs(st['units']) * px:,.2f}) | mark ${px:,.2f} at {ct(q[0])}",
          f"  costs paid ${fees:.2f} | net funding paid {fund:+.4f} over {nf} hours ({est} estimated)",
          f"  closed trades {len(closed)} | wins {wins} | max drawdown {mdd * 100:.2f}%" + (" | LIQUIDATED" if st["liquidated"] else "")]
    f = con.execute("SELECT ts, rate FROM funding ORDER BY ts DESC LIMIT 1").fetchone()
    if f:
        L.append(f"  latest funding {f[1] * 100:+.4f}%/hour ({f[1] * 8760 * 100:+.1f}%/yr) at {ct(f[0])}")
    L += ["", "Recent trades:"]
    for t in con.execute("SELECT * FROM trades ORDER BY id DESC LIMIT 10"):
        pnl = t["pnl"] + (st["units"] * (px - st["ref"]) if t["status"] == "open" else 0)
        end = f"-> {ct(t['exit_ts'])} @ {t['exit_px']:,.2f}" if t["exit_ts"] else "-> open"
        L.append(f"  {side(t['side']):5s} {ct(t['entry_ts'])} @ {t['entry_px']:,.2f} {end}  pnl {pnl:+.2f}")
    L += ["", "Assumptions: 0.10% per side (fee + slippage, as in the backtest). Fills and marks use Coinbase US",
          "nano BTC perp (BIP-20DEC30-CDE) hourly prices; funding is that contract's actual hourly rate.",
          "Missed funding hours reuse the last seen rate. Position size is fractional (real contracts are 0.01 BTC)."]
    return "\n".join(L)


def main():
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=30)
    con.row_factory = sqlite3.Row
    print(render(con, int(time.time())))


if __name__ == "__main__":
    main()
