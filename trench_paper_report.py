#!/usr/bin/env python3
"""Concise CLI report for D220 desk-trench-paper (/opt/desk/data/trench_paper.db)."""
from __future__ import annotations

import os
import sqlite3
import sys
import time
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trench_paper_core as C

DB_PATH = os.environ.get("TRENCH_DB", "/opt/desk/data/trench_paper.db")


def fmt_ts(ts: float | None) -> str:
    if not ts:
        return "-"
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def print_rule_stats(db: sqlite3.Connection, rule: str, label: str) -> None:
    open_cnt = db.execute("SELECT COUNT(*) FROM trades WHERE rule=? AND status IN ('open','pending_exit')", (rule,)).fetchone()[0]
    rows = db.execute(
        """SELECT mint, symbol, exit_reason, gross_pnl_usd, net_pnl_usd, fees_usd, net_pnl_pct,
                  hold_s, max_profit_streak_s, exit_ts
           FROM trades WHERE rule=? AND status='closed' ORDER BY exit_ts ASC""",
        (rule,),
    ).fetchall()
    n = len(rows)
    print(f"\n--- {label} (rule={rule}) ---")
    print(f"Open: {open_cnt} | Closed: {n}")
    if n == 0:
        print(f"Bankroll: $" f"{C.START_BANKROLL_USD:,.2f} (no closed trades yet)")
        return

    net_pnls = [r[4] or 0.0 for r in rows]
    gross_total = sum(r[3] or 0.0 for r in rows)
    net_total = sum(net_pnls)
    fees_total = sum(r[5] or 0.0 for r in rows)
    wins = sum(1 for x in net_pnls if x > 0)
    losses = n - wins
    win_rate = (wins / n) * 100.0
    bankroll = C.START_BANKROLL_USD + net_total
    dd_usd, dd_pct = C.compute_drawdown(net_pnls, C.START_BANKROLL_USD)
    best_trade = max(net_pnls)
    net_ex_best = net_total - best_trade
    avg_hold = sum(r[7] or 0.0 for r in rows) / n
    avg_streak = sum(r[8] or 0.0 for r in rows) / n

    reasons: dict[str, list[float]] = {}
    for r in rows:
        rsn = r[2] or "unknown"
        reasons.setdefault(rsn, []).append(r[4] or 0.0)

    print(f"Win Rate:   {win_rate:.1f}% ({wins}W / {losses}L)")
    print(f"Gross PnL:  $" f"{gross_total:+.2f} | Fees: $" f"{fees_total:.2f} | Net PnL: $" f"{net_total:+.2f}")
    print(f"Bankroll:   $" f"{bankroll:,.2f} ({(net_total / C.START_BANKROLL_USD) * 100.0:+.2f}%)")
    print(f"Max DD:     $" f"{dd_usd:.2f} ({dd_pct:.2f}%) | Net ex-best: $" f"{net_ex_best:+.2f} (best $" f"{best_trade:+.2f})")
    print(f"Avg Hold:   {avg_hold:.1f}s | Avg Max Profit Streak: {avg_streak:.1f}s")
    print("Exit Reasons:")
    for rsn, vals in sorted(reasons.items(), key=lambda kv: -len(kv[1])):
        s = sum(vals)
        print(f"  {rsn:16s}: {len(vals):4d} trades | net $" f"{s:+.2f}")


def main() -> None:
    db_path = sys.argv[1] if len(sys.argv) > 1 else DB_PATH
    if not os.path.exists(db_path):
        print(f"DB not found: {db_path}")
        sys.exit(1)

    db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    meta = dict(db.execute("SELECT k, v FROM meta").fetchall())
    started = float(meta["started_ts"]) if "started_ts" in meta else None
    uptime_s = (time.time() - started) if started else 0.0

    print("=== DESK TRENCH PAPER REPORT (D220) ===")
    print(f"DB: {db_path} | Started: {fmt_ts(started)} | Uptime: {uptime_s/60.0:.1f}m | Size: $" f"{C.TRADE_SIZE_USD:.2f}/trade")

    total_launches = db.execute("SELECT COUNT(*) FROM launches").fetchone()[0]
    entered = db.execute("SELECT COUNT(*) FROM launches WHERE status='entered'").fetchone()[0]
    skipped = db.execute("SELECT COUNT(*) FROM launches WHERE status='skipped'").fetchone()[0]
    avgs = db.execute(
        "SELECT AVG(dev_buy_pct), AVG(top_holder_pct) FROM launches WHERE top_holder_pct IS NOT NULL"
    ).fetchone()
    avg_dev = avgs[0] if avgs and avgs[0] is not None else 0.0
    avg_top = avgs[1] if avgs and avgs[1] is not None else 0.0

    print(f"\nLaunches Evaluated: {total_launches} | Entered: {entered} | Skipped: {skipped}")
    print(f"Checked Averages:   Dev Buy {avg_dev:.2f}% | Top Non-Curve Holder {avg_top:.2f}%")

    skip_rows = db.execute(
        "SELECT COALESCE(skip_reason, 'unknown'), COUNT(*) FROM launches WHERE status='skipped' GROUP BY skip_reason ORDER BY COUNT(*) DESC"
    ).fetchall()
    if skip_rows:
        print("Skip Breakdown:")
        for rsn, cnt in skip_rows:
            print(f"  {rsn:28s}: {cnt}")

    print_rule_stats(db, "primary", "PRIMARY (-30% SL / 2m max / >15s net profit)")
    print_rule_stats(db, "shadow", "SHADOW  (-50% SL / 5m max / >15s net profit)")

    recent = db.execute(
        """SELECT symbol, mint, rule, exit_reason, net_pnl_usd, net_pnl_pct, hold_s, exit_ts
           FROM trades WHERE status='closed' ORDER BY exit_ts DESC LIMIT 8"""
    ).fetchall()
    if recent:
        print("\nRecent Closed Trades:")
        for sym, mint, rule, rsn, net_u, net_p, hold_s, ets in recent:
            nu = net_u or 0.0
            np = net_p or 0.0
            hs = hold_s or 0.0
            print(
                f"  {fmt_ts(ets)} | {rule:7s} | {sym[:10]:10s} ({mint[:6]}) | "
                f"{(rsn or '-'):13s} | $" f"{nu:+.2f} ({np:+.1f}%) | {hs:.1f}s"
            )

    open_rows = db.execute(
        """SELECT symbol, mint, rule, entry_ts, entry_v_sol
           FROM trades WHERE status IN ('open','pending_exit') ORDER BY entry_ts DESC"""
    ).fetchall()
    if open_rows:
        print("\nCurrently Open:")
        now = time.time()
        for sym, mint, rule, ets, vsol in open_rows:
            print(f"  {rule:7s} | {sym[:10]:10s} ({mint[:6]}) | age={now-(ets or now):.0f}s | entry_vSol={(vsol or 0):.2f}")

    db.close()


if __name__ == "__main__":
    main()
