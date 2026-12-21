#!/usr/bin/env python3
"""D218 report for the three paper strategies. Reads /opt/desk/data/paper_3strats.db read-only.

Per strategy and scenario (forward_bar_1m, forward_bar_2m, forward_quote; never combined): trades, progress toward
200 fresh pullback trades, win rate, net profit, max drawdown, profit excluding the best trade, skipped-entry breakdown,
failed sells and unresolved exposure. Usage: .venv/bin/python paper_3strats_report.py [--json]
"""
from __future__ import annotations
import json, os, sqlite3, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import paper_3strats_core as C

DB = os.environ.get("P3_DB", "/opt/desk/data/paper_3strats.db")
TARGET = 200


def report(db_path=DB):
    db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    out = {"generated_at": time.time(), "db": db_path, "coins": {}, "strategies": {}}
    for st_, n in db.execute("SELECT status, COUNT(*) FROM coins GROUP BY status"):
        out["coins"][st_] = n
    out["bars"] = db.execute("SELECT COUNT(*) FROM bars").fetchone()[0]
    for s in C.STRATS:
        out["strategies"][s] = {"signals": db.execute("SELECT COUNT(*) FROM signals WHERE strategy=?", (s,)).fetchone()[0], "modes": {}}
        for mode in C.MODES:
            rows = db.execute("SELECT status, skip_reason, exit_reason, net_025, net_05, closed_at, tokens, entry_px FROM trades "
                              "WHERE strategy=? AND mode=? ORDER BY COALESCE(closed_at, 0), id", (s, mode)).fetchall()
            closed = [r for r in rows if r[0] == "closed"]
            skips = {}
            for r in rows:
                if r[0] == "skipped":
                    skips[r[1] or "?"] = skips.get(r[1] or "?", 0) + 1
            m = {"closed": len(closed), "open": sum(1 for r in rows if r[0] in ("open", "pending_entry", "pending_exit", "exit_pending", "quote_pending")),
                 "skipped": sum(skips.values()), "skip_reasons": skips,
                 "gaps": sum(1 for r in closed if r[2] == "gap"),
                 "exit_reasons": {}}
            for r in closed:
                m["exit_reasons"][r[2] or "?"] = m["exit_reasons"].get(r[2] or "?", 0) + 1
            if mode == "forward_quote":
                q = C.summarize([{"net": r[3]} for r in closed], "net")
                m["quote"] = q
                m["sell_failed_attempts"] = db.execute("SELECT COUNT(*) FROM quotes WHERE strategy=? AND side='sell' AND ok=0", (s,)).fetchone()[0]
                unres = [r for r in rows if r[0] == "unresolved"]
                m["unresolved"] = len(unres)
                m["unresolved_exposure_usd"] = round(sum(C.TICKET for _ in unres), 2)
                op = [r for r in rows if r[0] in ("open", "exit_pending")]
                m["open_exposure_usd"] = round(sum(C.TICKET for _ in op), 2)
                lat = db.execute("SELECT latency_ms FROM quotes WHERE strategy=? AND ok=1 ORDER BY latency_ms", (s,)).fetchall()
                m["median_quote_latency_ms"] = round(lat[len(lat) // 2][0], 0) if lat else None
            else:
                m["cost_2.5pct"] = C.summarize([{"net_025": r[3]} for r in closed], "net_025")
                m["cost_5pct"] = C.summarize([{"net_05": r[4]} for r in closed], "net_05")
            if s == "pullback":
                m["progress_to_200"] = f"{len(closed)}/{TARGET}"
            out["strategies"][s]["modes"][mode] = m
    out["delay_sensitivity"] = {}
    for s in C.STRATS:
        mm = out["strategies"][s]["modes"]
        out["delay_sensitivity"][s] = {
            "bar_1m_net_025": round(mm["forward_bar_1m"]["cost_2.5pct"]["net"], 2),
            "bar_2m_net_025": round(mm["forward_bar_2m"]["cost_2.5pct"]["net"], 2),
            "quote_net": round(mm["forward_quote"]["quote"]["net"], 2)}
    return out


def pct(x):
    return "-" if x is None else f"{100 * x:.0f}%"


def fmt(o):
    L = [f"paper_3strats report  coins={o['coins']}  bars={o['bars']}"]
    for s, d in o["strategies"].items():
        L.append(f"\n== {s}: signals {d['signals']}")
        for mode, m in d["modes"].items():
            base = f"  {mode:15s} closed {m['closed']:4d} open {m['open']:3d} skipped {m['skipped']:3d} {m['skip_reasons'] or ''} exits {m['exit_reasons'] or ''}"
            if "progress_to_200" in m:
                base += f"  progress {m['progress_to_200']}"
            L.append(base)
            if mode == "forward_quote":
                q = m["quote"]
                L.append(f"      quote net ${q['net']:.2f} wins {q['wins']}/{q['trades']} ({pct(q['win_rate'])}) maxDD ${q['max_dd']:.2f} ex-best ${q['net_ex_best']:.2f}"
                         f" | failed sell attempts {m['sell_failed_attempts']} unresolved {m['unresolved']} (${m['unresolved_exposure_usd']})"
                         f" open exposure ${m['open_exposure_usd']} median quote latency {m['median_quote_latency_ms']} ms")
            else:
                for k in ("cost_2.5pct", "cost_5pct"):
                    q = m[k]
                    L.append(f"      {k}: net ${q['net']:.2f} wins {q['wins']}/{q['trades']} ({pct(q['win_rate'])}) maxDD ${q['max_dd']:.2f} ex-best ${q['net_ex_best']:.2f} gaps {m['gaps']}")
    L.append("\ndelay sensitivity (net USD): " + json.dumps(o["delay_sensitivity"]))
    return "\n".join(L)


if __name__ == "__main__":
    o = report()
    print(json.dumps(o, indent=1) if "--json" in sys.argv else fmt(o))
