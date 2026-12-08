"""DECISION 196: summary of the PAPER-ONLY pump.fun sniper (sniper_paper.db). Read-only.

  .venv/bin/python sniper_paper_report.py            # last 24 h
  .venv/bin/python sniper_paper_report.py --hours 3
Simulated results, not real money. Times in America/Chicago."""
from __future__ import annotations
import argparse, sqlite3, statistics, time, json, os
from datetime import datetime
from zoneinfo import ZoneInfo

CT = ZoneInfo("America/Chicago")


def fmt_t(ts):
    return datetime.fromtimestamp(ts, CT).strftime("%b %d %I:%M %p CT") if ts else "-"


def block(rows, label):
    n = len(rows)
    if not n:
        return f"  {label}: no closed trades"
    pnl = [r["pnl_usd"] for r in rows]
    wins = sum(1 for x in pnl if x > 0)
    net = sum(pnl)
    best = max(rows, key=lambda r: r["pnl_usd"])
    worst = min(rows, key=lambda r: r["pnl_usd"])
    died = sum(1 for r in rows if r["exit_reason"] == "dead")
    reasons = {}
    for r in rows:
        reasons[r["exit_reason"]] = reasons.get(r["exit_reason"], 0) + 1
    out = [f"  {label}: {n} trades, win rate {wins / n * 100:.0f}%, net ${net:+,.2f}, without best ${net - best['pnl_usd']:+,.2f},"
           f" avg ${net / n:+.2f}, median hold {statistics.median(r['hold_s'] for r in rows):.0f}s,"
           f" died {died / n * 100:.0f}% ({died})",
           f"     exits: " + ", ".join(f"{k} {v}" for k, v in sorted(reasons.items(), key=lambda kv: -kv[1])),
           f"     best  ${best['pnl_usd']:+.2f} ({best['pnl_pct']:+.0f}%, peak {best['peak_pct']:+.0f}%) {best['symbol']} {best['mint'][:8]} {fmt_t(best['entry_ts'])} {best['exit_reason']}",
           f"     worst ${worst['pnl_usd']:+.2f} ({worst['pnl_pct']:+.0f}%) {worst['symbol']} {worst['mint'][:8]} {fmt_t(worst['entry_ts'])} {worst['exit_reason']}",
           f"     peaked >= +20%: {sum(1 for r in rows if (r['peak_pct'] or 0) >= 20)}; avg entry vs create price: "
           f"{statistics.mean(r['vs_create'] for r in rows):+.0f}%"]
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=float, default=24)
    ap.add_argument("--db", default=os.environ.get("SNP_DB", "/opt/desk/sniper_paper.db"))
    a = ap.parse_args()
    con = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    since = time.time() - a.hours * 3600
    c = con.execute("SELECT COUNT(*) n, SUM(filter_pass) f, SUM(tracked) t, SUM(skip_why='skipped_cap') cap, MIN(seen_ts) t0 FROM coins WHERE seen_ts>=?",
                    (since,)).fetchone()
    hb = con.execute("SELECT v FROM meta WHERE k='heartbeat'").fetchone()
    print(f"PAPER sniper (simulated, not real money) - last {a.hours:g} h, since {fmt_t(max(since, c['t0'] or since))}")
    print(f"coins seen {c['n'] or 0}, passed create filters {c['f'] or 0}, simulated {c['t'] or 0}, skipped (cap) {c['cap'] or 0}")
    ne = con.execute("SELECT entry_why, COUNT(*) n FROM positions p JOIN coins USING(mint) WHERE seen_ts>=? AND status='no_entry' GROUP BY 1",
                     (since,)).fetchall()
    op = con.execute("SELECT COUNT(*) FROM positions p JOIN coins USING(mint) WHERE seen_ts>=? AND status='open'", (since,)).fetchone()[0]
    if ne:
        print("no entry: " + ", ".join(f"{r['entry_why']} {r['n']}" for r in ne))
    print(f"open now: {op}")
    rows = [dict(r) for r in con.execute(
        "SELECT p.*, c.symbol, (p.entry_px / (c.vs0 / c.vt0) - 1) * 100 vs_create FROM positions p JOIN coins c USING(mint)"
        " WHERE c.seen_ts>=? AND p.status='closed'", (since,))]
    for d in sorted({r["delay"] for r in rows}):
        print(f"\nentry {d:g}s after launch")
        sub = [r for r in rows if r["delay"] == d]
        print(block(sub, "all     "))
        print(block([r for r in sub if r["filter_pass"]], "filtered"))
    if hb:
        h = json.loads(hb[0])
        print(f"\nheartbeat {fmt_t(h['ts'])}: tracked {h['tracked']}, open {h['open']}, rpc calls {h['calls']} (429s {h['429']}, errors {h['err']}),"
              f" feed reconnects {h['ws_reconnects']}, SOL ${h['sol_usd']:.2f}")


if __name__ == "__main__":
    main()
