"""Candidate research dataset export (DECISION 158, owner t894u). Read-only on desk.db and data/shadow.db.
Writes CSVs to the output dir (default /opt/desk/data/shadow_export):
  candidates.csv  one row per candidate decision (bought / signal / refused / rejected / missed / skip) from the desk's
                  decision tables since they began, with the original observation time (obs_ts), when the input data
                  was available (data_ts: bar close for candle strategies, signal time for Young Coin), when the shadow
                  logger saw it (seen_ts), the gate that failed, features, the linked live order P&L, and shadow-sample
                  outcomes (has_shadow=1 only for candidates seen after the logger started).
  samples.csv     long format: every shadow sample (cand_id, offset, price, returns, reserves, liquidity, impact, Jupiter round trip).
All times are unix seconds (UTC epoch); *_ct columns are America/Chicago text."""
import csv, json, os, sqlite3, sys, time
os.environ["TZ"] = "America/Chicago"; time.tzset()
OUT = sys.argv[1] if len(sys.argv) > 1 else "/opt/desk/data/shadow_export"
os.makedirs(OUT, exist_ok=True)
desk = sqlite3.connect("file:/opt/desk/desk.db?mode=ro", uri=True); desk.row_factory = sqlite3.Row
sh = sqlite3.connect("file:/opt/desk/data/shadow.db?mode=ro", uri=True); sh.row_factory = sqlite3.Row
OFFS = [0, 5, 15, 30, 60, 120, 180, 300, 600, 1200]
ct = lambda t: time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)) if t else ""

samples = {}
for s in sh.execute("SELECT * FROM shadow_samples"):
    samples.setdefault(s["cand_id"], {})[s["off_s"]] = dict(s)
shadow = {(c["src"], c["src_id"]): dict(c) for c in sh.execute("SELECT * FROM shadow_cands")}
orders = {o["id"]: dict(o) for o in desk.execute("SELECT id,status,size_usd,entry_price,exit_price,pnl_usd,pct,exit_reason,f_info FROM gmgn_orders")}
coins = {}
def coin(m):
    if m not in coins:
        r = desk.execute("SELECT pool,pool_label,migrated_at,first_seen,creator FROM coins WHERE mint=?", (m,)).fetchone()
        coins[m] = dict(r) if r else {}
    return coins[m]

rows = []
def add(src, strat, r, outcome, gate, sig_px, data_ts, feats, order_id=None, decision_ts=None):
    c = coin(r["mint"]); s = shadow.get((src, r["id"])) or {}
    row = dict(src=src, src_id=r["id"], strategy=strat, mint=r["mint"], name=r["name"] if "name" in r.keys() else None,
               obs_ts=r["ts"], obs_ct=ct(r["ts"]), data_ts=data_ts, decision_ts=decision_ts, seen_ts=s.get("seen_ts"),
               outcome=outcome, gate=gate, sig_px=sig_px, pool=c.get("pool"), pool_label=c.get("pool_label"),
               migrated_at=c.get("migrated_at"), first_seen=c.get("first_seen"),
               age_min_at_obs=round((r["ts"] - c["migrated_at"]) / 60, 1) if c.get("migrated_at") else None,
               order_id=order_id, has_shadow=int(bool(s)), shadow_id=s.get("id"), pool_kind=s.get("pool_kind"), t0_px=s.get("t0_px"))
    row.update({f"f_{k}": v for k, v in feats.items()})
    o = orders.get(order_id) if order_id else None
    if o:
        fi = json.loads(o["f_info"] or "{}")
        row.update(order_status=o["status"], order_size=o["size_usd"], order_fill_px=fi.get("fillPx") or o["entry_price"],
                   order_exit_px=o["exit_price"], order_pnl_usd=o["pnl_usd"], order_pct=o["pct"], order_exit=o["exit_reason"],
                   fill_vs_sig_pct=fi.get("fillVsSignalPct") or fi.get("fillVsQuotePct"))
    sm = samples.get(s.get("id"), {})
    rets = [v["ret_vs_t0"] for v in sm.values() if v.get("ret_vs_t0") is not None]
    for off in OFFS:
        v = sm.get(off) or {}
        row[f"ret_sig_{off}"] = v.get("ret_vs_sig"); row[f"ret_t0_{off}"] = v.get("ret_vs_t0")
        row[f"liq_{off}"] = v.get("liq_usd"); row[f"solres_{off}"] = v.get("sol_reserve")
        if off in (5, 120):
            row[f"jup_rt_{off}"] = v.get("jup_rt_pct")
    row["ret_t0_max"] = max(rets) if rets else None; row["ret_t0_min"] = min(rets) if rets else None
    rows.append(row)

for t, strat in (("strat_f_evals", "wide_dip"), ("strat_hd_evals", "hot_dip")):
    for r in desk.execute(f"SELECT * FROM {t}"):
        add(t, strat, r, "signal" if r["ok"] else "rejected", None if r["ok"] else r["why"], r["px"], (r["bar_ts"] or 0) + 60,
            {k: r[k] for k in ("mc", "liq_est", "dex_liq", "age_min", "rise_pct", "pull_pct", "above_hi_pct", "green", "vol_x", "up_share", "top10", "bp")})
for t, strat in (("strat_f_signals", "wide_dip"), ("strat_hd_signals", "hot_dip")):
    for r in desk.execute(f"SELECT * FROM {t}"):
        fi = json.loads(r["info"] or "{}")
        add(t, strat, r, r["action"], None if r["action"] == "bought" else r["reason"], fi.get("sigPx") or r["px"], (r["bar_ts"] or 0) + 60,
            {**{k: r[k] for k in ("mc", "liq_est", "age_min", "rise_pct", "pull_pct", "hi", "vol_x", "up_share", "lag_s")},
             "m5_buys": ((fi.get("txns") or {}).get("m5") or {}).get("buys"), "m5_sells": ((fi.get("txns") or {}).get("m5") or {}).get("sells"),
             "roundtrip": (fi.get("roundTrip") or {}).get("pct"),
             **{f"near_ath_{k}": (fi.get("nearAth") or {}).get(k) for k in ("status", "belowPct", "athHi", "src", "reason")}},
            order_id=r["order_id"])
for t, strat in (("strat_f_ws", "wide_dip"), ("strat_hd_ws", "hot_dip")):
    for r in desk.execute(f"SELECT * FROM {t} WHERE action != 'no signal'"):
        add(t, strat, r, "signal" if r["action"] == "buy" else "missed", f"{r['action']}: {r['ws_why'] or ''} {r['gecko_why'] or ''}".strip(),
            r["c"], (r["bar_ts"] or 0) + 60, {k: r[k] for k in ("o", "h", "l", "c", "ws_vol", "n", "path", "detect_s")})
for r in desk.execute("SELECT * FROM ypc_evals"):
    add("ypc_evals", "young_coin", r, r["result"], r["reason"] if r["result"] == "skip" else None, r["sig_px"], r["sig_ts"],
        {k: r[k] for k in ("liq", "buy_share", "top10", "bundle_pct", "dev_pct", "flags_known")}, decision_ts=r["decision_ts"])
keys = []
for r in rows:
    for k in r:
        if k not in keys: keys.append(k)
with open(f"{OUT}/candidates.csv", "w", newline="") as f:
    w = csv.DictWriter(f, keys); w.writeheader(); w.writerows(rows)
scols = None
with open(f"{OUT}/samples.csv", "w", newline="") as f:
    w = None
    for s in sh.execute("SELECT s.*, c.strategy, c.mint, c.src, c.src_id, c.outcome FROM shadow_samples s JOIN shadow_cands c ON c.id=s.cand_id ORDER BY s.cand_id, s.off_s"):
        d = dict(s)
        if w is None:
            w = csv.DictWriter(f, list(d)); w.writeheader()
        w.writerow(d)
print(json.dumps({"candidates": len(rows), "with_shadow": sum(r["has_shadow"] for r in rows),
                  "samples": sum(len(v) for v in samples.values()), "out": OUT}))
