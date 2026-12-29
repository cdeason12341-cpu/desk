#!/usr/bin/env python3
"""Report for desk-perp-paper (D219): Round 2 50/50 Blend perp PAPER books + D222 short-only books."""
import os
import sys
import time
import json
import urllib.request
import datetime as dt

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import perp_paper_core as C

DB = os.environ.get("PERP_PAPER_DB", "/opt/desk/data/perp_paper.db")


def ct(ms):
    if not ms:
        return "-"
    return dt.datetime.fromtimestamp(ms / 1000).strftime("%b %d %H:%M CT")


def quote(sym):
    try:
        req = urllib.request.Request(f"https://www.okx.com/api/v5/market/ticker?instId={sym}-USDT-SWAP",
                                     headers={"User-Agent": "desk-perp-paper/1.0"})
        d = json.loads(urllib.request.urlopen(req, timeout=10).read())["data"][0]
        return float(d["bidPx"]), float(d["askPx"])
    except Exception:
        return None


def max_dd(series, initial):
    pk = initial
    mdd = 0.0
    for v in series:
        pk = max(pk, v)
        mdd = min(mdd, v / pk - 1.0)
    return mdd


def book_stats(con, name, quotes):
    sleeve, lev, slots, initial = C.BOOKS[name]
    cash = float(C.meta_get(con, f"cash:{name}", initial))
    closed = con.execute("SELECT * FROM positions WHERE book=? AND status IN ('closed','liquidated')", (name,)).fetchall()
    opens = con.execute("SELECT * FROM positions WHERE book=? AND status='open'", (name,)).fetchall()
    realized = sum(r["pnl"] or 0 for r in closed)
    fees = sum((r["entry_fee"] or 0) + (r["exit_fee"] or 0) for r in list(closed) + list(opens))
    funding = sum(r["funding"] or 0 for r in list(closed) + list(opens))
    unreal = 0.0
    olist = []
    for r in opens:
        q = quotes.get(r["sym"])
        u = C.unrealized(r, q[0], q[1]) if q else 0.0
        unreal += u
        olist.append((r, u))
    locked = sum(r["margin"] for r in opens)
    eq = cash + locked + unreal
    wins = sum(1 for r in closed if (r["pnl"] or 0) > 0)
    liqs = sum(1 for r in closed if r["status"] == "liquidated")
    snaps = [x[0] for x in con.execute("SELECT equity FROM equity WHERE book=? ORDER BY ts", (name,))]
    mdd = max_dd(snaps + [eq], initial)
    skipped = con.execute("SELECT COUNT(*) FROM positions WHERE book=? AND status='skipped'", (name,)).fetchone()[0]
    return dict(name=name, lev=lev, slots=slots, initial=initial, cash=cash, eq=eq, realized=realized, unreal=unreal,
                fees=fees, funding=funding, n=len(closed), wins=wins, liqs=liqs, mdd=mdd, opens=olist, skipped=skipped)


def m(x):
    return "$%.2f" % x


def print_books(stats, names):
    for n in names:
        s = stats[n]
        wr = 100.0 * s["wins"] / s["n"] if s["n"] else 0.0
        tag = " (shadow)" if n == "donchian_2x" else ""
        print(f"\n[{n}{tag}] {s['lev']:.0f}x, {s['slots']} slots")
        print(f"  equity {m(s['eq'])} (start {m(s['initial'])}, {(s['eq'] / s['initial'] - 1) * 100:+.2f}%) | "
              f"realized {s['realized']:+.2f} | unrealized {s['unreal']:+.2f}")
        print(f"  closed {s['n']} | win rate {wr:.1f}% | fees {m(s['fees'])} | net funding paid {s['funding']:+.2f} | "
              f"max DD {s['mdd'] * 100:+.2f}% | liquidations {s['liqs']} | skipped signals {s['skipped']}")
        for r, u in s["opens"]:
            print(f"    open {r['sym']} {'LONG' if r['side'] == 1 else 'SHORT'} entry {r['entry_px']:.6g} "
                  f"margin {m(r['margin'])} since {ct(r['entry_ts'])} uPnL {u:+.2f}")


def print_blend(con, stats, label, members, show_open=False):
    a, b = stats[members[0]], stats[members[1]]
    eq = a["eq"] + b["eq"]
    ts_all = sorted({x[0] for x in con.execute("SELECT ts FROM equity")})
    series = []
    for t in ts_all:
        v = 0.0
        for n in members:
            row = con.execute("SELECT equity FROM equity WHERE book=? AND ts<=? ORDER BY ts DESC LIMIT 1", (n, t)).fetchone()
            v += row[0] if row else C.BOOKS[n][3]
        series.append(v)
    mdd = max_dd(series + [eq], 1000.0)
    n = a["n"] + b["n"]
    wr = 100.0 * (a["wins"] + b["wins"]) / n if n else 0.0
    print(f"\n[{label}] {members[0]} + {members[1]}")
    print(f"  equity {m(eq)} (start {m(1000)}, {(eq / 1000 - 1) * 100:+.2f}%) | net P&L {eq - 1000:+.2f} | "
          f"realized {a['realized'] + b['realized']:+.2f} | unrealized {a['unreal'] + b['unreal']:+.2f}")
    print(f"  closed {n} | win rate {wr:.1f}% | fees {m(a['fees'] + b['fees'])} | net funding paid "
          f"{a['funding'] + b['funding']:+.2f} | max DD {mdd * 100:+.2f}% | liquidations {a['liqs'] + b['liqs']}")
    if show_open:
        for s in (a, b):
            for r, u in s["opens"]:
                print(f"    open [{s['name']}] {r['sym']} {'LONG' if r['side'] == 1 else 'SHORT'} entry {r['entry_px']:.6g} "
                      f"margin {m(r['margin'])} since {ct(r['entry_ts'])} uPnL {u:+.2f}")


def main():
    con = C.connect(DB)
    syms = sorted({r[0] for r in con.execute("SELECT DISTINCT sym FROM positions WHERE status='open'")})
    quotes = {s: quote(s) for s in syms}
    st = C.meta_get(con, "started_ms")
    print(f"desk-perp-paper (D219) PAPER ONLY | started {ct(st)} | now {ct(time.time() * 1000)}")
    stats = {n: book_stats(con, n, quotes) for n in C.BOOKS}
    print_books(stats, ("donchian_1x", "panic_pump_2x", "donchian_2x"))
    print_blend(con, stats, "blend_50_50", C.BLEND_BOOKS)
    print(f"\n==== SHORT-ONLY books (D222) | started {ct(C.meta_get(con, 'short_started_ms'))} ====")
    print_books(stats, ("short_donchian_1x", "short_panic_pump_2x"))
    print_blend(con, stats, "short_blend_50_50", C.SHORT_BLEND_BOOKS, show_open=True)
    sig = con.execute("SELECT COUNT(*) FROM positions WHERE book='phantom' AND sleeve IN ('donchian','panic_pump')").fetchone()[0]
    print(f"\nsignals tracked (phantom paths): {sig}")
    sig_s = con.execute("SELECT COUNT(*) FROM positions WHERE book='phantom' AND sleeve IN ('donchian_short','panic_pump_short')").fetchone()[0]
    print(f"short-only signals tracked (phantom paths): {sig_s}")
    for r in con.execute("SELECT ts, msg FROM events ORDER BY ts DESC LIMIT 8"):
        print(f"  {ct(r[0])} {r[1]}")


if __name__ == "__main__":
    main()
