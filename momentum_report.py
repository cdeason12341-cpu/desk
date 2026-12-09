"""DECISION 197: MOMENTUM_V1 paper report (read-only on momentum_v1.db). Simulated, not real money.

  cd /opt/desk && .venv/bin/python momentum_report.py --hours 24            # text
  cd /opt/desk && .venv/bin/python momentum_report.py --hours 24 --json     # machine-readable (for the app later)
Options: --variant A|B|C|D, --cost optimistic|standard|stress|all (default standard,stress), --all-delays.

Net per trade = gross (executable fills) - fixed network/priority fees - platform fee - friction% x (entry + exit USD).
Never ranks by win rate; the headline order is by standard-cost net with the largest winner removed.
"""
from __future__ import annotations
import argparse, json, os, random, sqlite3, statistics, time
from collections import Counter, defaultdict
from datetime import datetime
from zoneinfo import ZoneInfo

CT = ZoneInfo("America/Chicago")
COSTS = {"optimistic": 1.0, "standard": 2.5, "stress": 5.0}


def net_of(r, fric):
    proceeds = r["proceeds_usd"] or 0.0
    return (r["gross_usd"] or 0.0) - (r["fixed_fee_usd"] or 0.0) - (r["platform_fee_usd"] or 0.0) - fric / 100 * (r["usd"] + proceeds)


def stats(rows, fric, days):
    nets = [net_of(r, fric) for r in rows]
    if not nets:
        return {"trades": 0}
    wins = [x for x in nets if x > 0]
    loss = [x for x in nets if x <= 0]
    eq = peak = dd = 0.0
    for x in nets:
        eq += x; peak = max(peak, eq); dd = max(dd, peak - eq)
    best = max(nets)
    no_best = sum(nets) - best if len(nets) > 1 else 0.0
    holds = [(r["exit_ts"] - r["entry_ts"]) / 60 for r in rows]
    return {"trades": len(nets), "per_day": round(len(nets) / max(days, 1 / 24), 1), "win_pct": round(100 * len(wins) / len(nets), 1),
            "net": round(sum(nets), 2), "avg": round(statistics.mean(nets), 3), "median": round(statistics.median(nets), 3),
            "profit_factor": round(sum(wins) / -sum(loss), 2) if loss and sum(loss) < 0 else None,
            "max_dd": round(dd, 2), "avg_hold_min": round(statistics.mean(holds), 1), "best": round(best, 2), "worst": round(min(nets), 2),
            "net_ex_best": round(no_best, 2),
            "failed_exits": sum(1 for r in rows if "failed_exit" in (r["flags"] or "") or "unsellable" in (r["flags"] or "")),
            "liq_drains": sum(1 for r in rows if "liq_drain" in (r["flags"] or "")),
            "model_fills": sum(1 for r in rows if r["exit_src"] == "model")}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=float, default=24)
    ap.add_argument("--db", default=os.environ.get("MOM_DB", "/opt/desk/momentum_v1.db"))
    ap.add_argument("--variant")
    ap.add_argument("--cost", default="standard,stress")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    con = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    since = time.time() - a.hours * 3600
    costs = list(COSTS) if a.cost == "all" else a.cost.split(",")
    rows = [dict(r) for r in con.execute("SELECT p.*, e.fill_src FROM positions p LEFT JOIN entries e ON e.id=p.entry_id "
                                         "WHERE p.status='closed' AND p.entry_ts>=? ORDER BY p.entry_ts", (since,))]
    t0 = min([r["entry_ts"] for r in rows], default=time.time())
    days = (time.time() - max(since, t0)) / 86400
    out = {"mode": "PAPER (simulated)", "since_ct": datetime.fromtimestamp(max(since, t0), CT).strftime("%b %d %I:%M %p CT"),
           "hours": a.hours, "books": [], "rejections": {}, "baseline": [], "hourly_ct": {}}
    groups = defaultdict(list)
    for r in rows:
        if a.variant and r["variant"] != a.variant and r["match_variant"] != a.variant:
            continue
        groups[(r["variant"], r["book"], r["delay_s"], r["profile"], r["match_variant"])].append(r)
    for (v, book, d, prof, mv), rs in sorted(groups.items(), key=lambda kv: tuple(str(x) for x in kv[0])):
        half = len(rs) // 2
        b = {"variant": v, "book": book, "delay_s": d, "profile": prof, "match_variant": mv}
        for c in costs:
            b[c] = stats(rs, COSTS[c], days)
            b[c + "_in_sample"] = stats(rs[:half], COSTS[c], days / 2) if half else {"trades": 0}
            b[c + "_out_of_sample"] = stats(rs[half:], COSTS[c], days / 2) if half else {"trades": 0}
        b["exit_mix"] = dict(Counter(r["exit_reason"] for r in rs))
        out["books"].append(b)
    for r in rows:
        if r["book"] == "mirror":
            out["hourly_ct"].setdefault(r["variant"], Counter())[str(r["hour_ct"])] += 1
    # rejections: per-variant reasons from every evaluated candidate + entry-time rejections
    rej = defaultdict(Counter)
    n_eval = 0
    for r in con.execute("SELECT variants FROM evals WHERE ts>=?", (since,)):
        n_eval += 1
        for v, why in json.loads(r["variants"] or "{}").items():
            for w in (why or ["pass"]):
                rej[v][w.split(":")[0] if w.startswith("safety:") else w] += 1
    for r in con.execute("SELECT variant, reject_why, COUNT(*) n FROM entries WHERE status='rejected' AND ts_signal>=? GROUP BY 1,2", (since,)):
        k = (r["reject_why"] or "").split("_")[0] if (r["reject_why"] or "").startswith(("above", "impact")) else r["reject_why"]
        rej[r["variant"]]["entry:" + k] += r["n"]
    out["rejections"] = {v: dict(c.most_common()) for v, c in rej.items()}
    out["evaluated"] = n_eval
    out["signals"] = {r["variant"]: r["n"] for r in con.execute("SELECT variant, COUNT(DISTINCT eval_id) n FROM entries WHERE status='filled' "
                                                                 "AND book!='random' AND ts_signal>=? GROUP BY 1", (since,))}
    out["shadow"] = {r["tracker"]: r["n"] for r in con.execute("SELECT tracker, COUNT(*) n FROM shadow WHERE ts>=? GROUP BY 1", (since,))}
    sa = con.execute("SELECT v FROM meta WHERE k='smart_accumulation'").fetchone()
    out["smart_accumulation"] = sa[0] if sa else None
    hb = con.execute("SELECT v FROM meta WHERE k='heartbeat'").fetchone()
    out["heartbeat"] = json.loads(hb[0]) if hb else None
    out["open_positions"] = con.execute("SELECT COUNT(*) FROM positions WHERE status='open'").fetchone()[0]
    out["api"] = {r["host"]: {"calls": r["c"], "429": r["n4"], "err": r["e"], "avg_ms": round(r["ms"] or 0)} for r in con.execute(
        "SELECT host, SUM(calls) c, SUM(n429) n4, SUM(err) e, AVG(avg_ms) ms FROM api_stats WHERE ts>=? GROUP BY 1", (since,))}
    if a.json:
        print(json.dumps(out, indent=1, default=str)); return
    print(f"MOMENTUM_V1 PAPER (simulated, not real money) - last {a.hours:g} h, since {out['since_ct']}")
    print(f"evaluated {n_eval} candidates; signals with fills {out['signals']}; open now {out['open_positions']}; shadow {out['shadow']}")
    print(f"SMART_ACCUMULATION: {out['smart_accumulation']}")
    c0 = costs[0]
    key = lambda b: -(b[c0].get("net_ex_best") or -1e9) if b[c0].get("trades") else 1e9
    print(f"\nBooks (sorted by {c0}-cost net with the largest winner removed; never by win rate). Net in $ per book.")
    hdr = f"{'var':4}{'book':7}{'dly':>4} {'prof':7}" + "".join(f"| {c[:4]:4} n  win%   net  ex-best  avg   med    PF   maxDD hold " for c in costs) + "| OOS(std) net"
    print(hdr)
    for b in sorted(out["books"], key=key):
        line = f"{b['variant'] + ('~' + b['match_variant'] if b['match_variant'] else ''):4}{b['book']:7}{b['delay_s'] or 0:>4g} {b['profile']:7}"
        for c in costs:
            s = b[c]
            if not s.get("trades"):
                line += "|" + " " * 63; continue
            pf = f"{s['profit_factor']:.2f}" if s["profit_factor"] is not None else "  - "
            line += f"| {s['trades']:4d} {s['win_pct']:5.1f} {s['net']:7.2f} {s['net_ex_best']:7.2f} {s['avg']:5.2f} {s['median']:5.2f} {pf:>5} {s['max_dd']:6.2f} {s['avg_hold_min']:4.0f} "
        oos = b.get("standard_out_of_sample", {})
        line += f"| {oos.get('net', '-')}"
        print(line)
    print("\nFailed/unsellable exits, liquidity drains, best/worst trade per book are in --json.")
    print("\nRejections by reason (every evaluated candidate, per variant):")
    for v, c in out["rejections"].items():
        print(f"  {v}: " + ", ".join(f"{k} {n}" for k, n in list(c.items())[:12]))
    print("\nHourly entries, Central Time (headline mirror books):")
    for v, c in out["hourly_ct"].items():
        print(f"  {v}: " + " ".join(f"{h}h:{n}" for h, n in sorted(c.items(), key=lambda kv: int(kv[0]))))
    print("\nRandom baseline: book 'random' rows (variant RND~X) are entries on a random coin matched by age and liquidity "
          "bucket at the same moment as X's signal, same delay/profiles/costs. Compare each X row against RND~X.")
    print("In-sample / out-of-sample: first half vs second half of each book's trades, chronological (no tuning is done).")
    print(f"\nAPI (calls, 429s, errors, avg ms): {out['api']}")


if __name__ == "__main__":
    main()
