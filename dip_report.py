"""DECISION 200: DIP_V1 paper report (read-only on dip_v1.db). Simulated, not real money.

  cd /opt/desk && .venv/bin/python dip_report.py --hours 24            # text
  cd /opt/desk && .venv/bin/python dip_report.py --hours 24 --json     # machine-readable
Options: --cost optimistic|standard|stress|all (default standard,stress), --all-delays (default shows both delays), --profile X1..X4.

One row per (book, entry delay, exit profile) and cost level: trades, trades/day, win %, net, avg / median per trade, profit factor,
max drawdown, average hold, best / worst trade, net without the best winner, failed / unsellable exits, in-sample / out-of-sample
(chronological halves; no parameter is tuned on the data). Book 'dip' = the strategy, 'random' = the baseline entry on a coin
matched by age and liquidity bucket at the same moment (same delay, profile and costs; X4 uses the matched dump's percent moves).
Net per trade = gross executable fills - fixed network / priority fees - platform fee - friction% x (entry + exit USD)
(the same model as momentum_report.py).
"""
from __future__ import annotations
import argparse, json, os, sqlite3, statistics, sys, time
from collections import Counter, defaultdict
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from momentum_report import COSTS, net_of, stats      # noqa: E402

CT = ZoneInfo("America/Chicago")


def norm_reason(w):
    w = (w or "").strip()
    for p in ("above_trigger", "impact", "safety"):
        if w.startswith(p):
            return p
    return w


def followup(con, since):
    """Rejected / cancelled candidates: price move over the 60-min follow-up (first tracked price -> last / max / min)."""
    out = {"n": 0, "median_final_pct": None, "median_max_pct": None, "median_min_pct": None}
    fin, mx, mn = [], [], []
    for (cid,) in con.execute("SELECT id FROM cands WHERE ts>=? AND status IN ('rejected','cancelled','expired')", (since,)).fetchall():
        pts = [r[0] for r in con.execute("SELECT px FROM track WHERE cand_id=? AND px>0 ORDER BY ts", (cid,))]
        if len(pts) < 5:
            continue
        fin.append((pts[-1] / pts[0] - 1) * 100); mx.append((max(pts) / pts[0] - 1) * 100); mn.append((min(pts) / pts[0] - 1) * 100)
    out["n"] = len(fin)
    if fin:
        out.update(median_final_pct=round(statistics.median(fin), 1), median_max_pct=round(statistics.median(mx), 1),
                   median_min_pct=round(statistics.median(mn), 1))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=float, default=24)
    ap.add_argument("--db", default=os.environ.get("DIP_DB", "/opt/desk/dip_v1.db"))
    ap.add_argument("--cost", default="standard,stress")
    ap.add_argument("--profile")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    con = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    since = time.time() - a.hours * 3600
    costs = list(COSTS) if a.cost == "all" else a.cost.split(",")
    rows = [dict(r) for r in con.execute("SELECT * FROM positions WHERE status='closed' AND entry_ts>=? ORDER BY entry_ts", (since,))]
    t0 = min([r["entry_ts"] for r in rows], default=time.time())
    days = (time.time() - max(since, t0)) / 86400
    out = {"mode": "PAPER (simulated)", "hours": a.hours, "books": [], "hourly_ct": {}, "rejections": {}}
    groups = defaultdict(list)
    for r in rows:
        if a.profile and r["profile"] != a.profile:
            continue
        groups[(r["book"], r["delay_s"], r["profile"])].append(r)
    for (book, d, prof), rs in sorted(groups.items(), key=lambda kv: (kv[0][0] != "dip", kv[0][2], kv[0][1])):
        half = len(rs) // 2
        b = {"book": book, "delay_s": d, "profile": prof, "exit_mix": dict(Counter(r["exit_reason"] for r in rs))}
        for c in costs:
            b[c] = stats(rs, COSTS[c], days)
            b[c + "_in_sample"] = stats(rs[:half], COSTS[c], days / 2) if half else {"trades": 0}
            b[c + "_out_of_sample"] = stats(rs[half:], COSTS[c], days / 2) if half else {"trades": 0}
        out["books"].append(b)
    for r in rows:
        if r["book"] == "dip":
            out["hourly_ct"].setdefault(r["profile"], Counter())[str(r["hour_ct"])] += 1
    rej = Counter()
    n = Counter()
    for r in con.execute("SELECT status, reasons FROM cands WHERE ts>=?", (since,)):
        n[r["status"]] += 1
        for w in (r["reasons"] or "").split(";"):
            if w:
                rej["cand:" + norm_reason(w)] += 1
    for r in con.execute("SELECT reject_why, COUNT(*) c FROM entries WHERE status='rejected' AND ts_signal>=? GROUP BY 1", (since,)):
        rej["entry:" + norm_reason(r["reject_why"])] += r["c"]
    out["rejections"] = dict(rej.most_common())
    out["candidates"] = dict(n)
    hb = con.execute("SELECT v FROM meta WHERE k='heartbeat'").fetchone()
    out["heartbeat"] = json.loads(hb[0]) if hb else None
    out["open_positions"] = con.execute("SELECT COUNT(*) FROM positions WHERE status='open'").fetchone()[0]
    out["followup_rejected_60min"] = followup(con, since)
    out["signals"] = con.execute("SELECT COUNT(*) FROM cands WHERE status='triggered' AND ts>=?", (since,)).fetchone()[0]
    out["since_ct"] = datetime.fromtimestamp(since, CT).strftime("%b %d %I:%M %p CT")
    if a.json:
        print(json.dumps(out, indent=1, default=str)); return
    hb = out["heartbeat"] or {}
    print(f"DIP_V1 PAPER (simulated, not real money) - last {a.hours:g} h, since {out['since_ct']}")
    print(f"universe {hb.get('universe')} coins (age>=24h, liq>=$100k, mc>=$250k), re-polled every 5 s now {hb.get('watch')}, price series {hb.get('tracked_series')};"
          f" candidates {out['candidates']}; signals with entries {out['signals']}; open positions {out['open_positions']}")
    c0 = costs[0]
    print(f"\nBooks (dip vs random baseline; sorted by profile then delay). Net in $; '{c0}' = {COSTS[c0]}% friction per side.")
    hdr = f"{'book':7}{'dly':>4} {'prof':5}" + "".join(f"| {c[:4]:4} n  win%   net  ex-best  avg   med    PF   maxDD hold fail " for c in costs) + "| IS/OOS net (std)"
    print(hdr)
    for b in out["books"]:
        line = f"{b['book']:7}{b['delay_s'] or 0:>4g} {b['profile']:5}"
        for c in costs:
            s = b[c]
            if not s.get("trades"):
                line += "|" + " " * 67; continue
            pf = f"{s['profit_factor']:.2f}" if s["profit_factor"] is not None else "  - "
            line += f"| {s['trades']:4d} {s['win_pct']:5.1f} {s['net']:7.2f} {s['net_ex_best']:7.2f} {s['avg']:5.2f} {s['median']:5.2f} {pf:>5} {s['max_dd']:6.2f} {s['avg_hold_min']:4.0f} {s['failed_exits']:4d} "
        st = b.get("standard_in_sample") or b.get(c0 + "_in_sample", {})
        so = b.get("standard_out_of_sample") or b.get(c0 + "_out_of_sample", {})
        line += f"| {st.get('net', '-')} / {so.get('net', '-')}"
        print(line)
    if not out["books"]:
        print("  (no closed paper trades yet in this window)")
    print("\nExit reasons per book are in --json (exit_mix). Best / worst trade, liquidity drains and model fills are in --json.")
    print("\nRejections / cancellations by reason (every candidate; cand: = drop stage, entry: = fill stage):")
    print("  " + (", ".join(f"{k} {v}" for k, v in list(out['rejections'].items())[:24]) or "none yet"))
    print("\nHourly entries, Central Time (profile X1 book):")
    for p, cnt in out["hourly_ct"].items():
        print(f"  {p}: " + " ".join(f"{h}h:{n}" for h, n in sorted(cnt.items(), key=lambda kv: int(kv[0]))))
    f = out["followup_rejected_60min"]
    print(f"\nRejected / cancelled candidates, 60-min follow-up ({f['n']} with data): median final {f['median_final_pct']}%, "
          f"median best {f['median_max_pct']}%, median worst {f['median_min_pct']}% from the first tracked price.")
    print("In-sample / out-of-sample: first half vs second half of each book's trades, chronological (no tuning is done).")
    print("Random baseline: book 'random' = same moment, a random coin from the dip universe matched by age and liquidity bucket.")


if __name__ == "__main__":
    main()
