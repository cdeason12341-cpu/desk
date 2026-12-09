"""DECISION 198 (owner t1082u, t1084u "Start em both with lower buy ins and add a trailing take", t1085u, t1086u, t1087u):
Momentum A and Momentum B LIVE with real money; Momentum C and D stay paper.

Signals: the desk-momentum paper service (momentum_v1.py, DECISION 197) writes a `live_signals` row the moment a MOMENTUM_A or
MOMENTUM_B breakout passes every entry gate there (prior 10-min high broken by >= 1% / 3%, real-swap volume >= 1.5x / 2x the
10-min average, 5-min change > 0, <= 8% over the level, 10-min range <= 20%, score >= 60 / 70, liquidity >= $25k, mc >= $50k,
age 30 min - 30 days, mint + freeze revoked, Jupiter buy + sell-back quote ok, impact <= 3%). This module reads that table
read-only once a second and buys through the desk's existing live path: GmgnTrader.f_buy(inst='mom') -> gmgn_orders a_kind='mom'
(the same path as Copy / YC Aggressive: GMGN rate gate, already-held check across every strategy, blocked pools / creators,
DexScreener-vs-pool gate, max 4% over the signal price, Jupiter round-trip sell-back check (fail closed), caps, 0.02 SOL reserve).
Own checks here: momentum.live on, variant in momentum.variants, signal younger than momentum.signal_max_age_s, 30-min re-buy
cooldown per coin across Momentum A and B, never a coin another strategy holds (f_buy), DexScreener liquidity > $0.
Caps: momentum.usd per buy (shrunk to free SOL, skipped under momentum.min_trade_usd $3), momentum.max_open combined A + B,
momentum.daily_loss realized (8 AM CT) -> no new buys until the reset. Exits (GmgnTrader.trail_once + strat_f.exit_check):
trailing take (arm +momentum.tp_pct, sell momentum.tp_trail_pct under the peak, never under the arm level), -momentum.stop_pct at
market (no confirm delay), momentum.max_hold_min max hold, GMGN -momentum.backstop_pct server-side backstop.
Never signs anything itself; never places FOMO orders. Pushes: 'Momentum A: bought X', 'Momentum A sold: ...', 'Momentum A stop hit'.
"""
from __future__ import annotations
import asyncio, json, os, sqlite3, statistics, time
from ctx import iso, make_logger
import fields
import strat_f as _f

I = _f.MOM
PUSH_KIND = "strat_mom"
MOM_DB = os.environ.get("MOM_DB", "/opt/desk/momentum_v1.db")
COOLDOWN_S = 1800
QUIET = ("already open", "already held", "positions already open", "night ticket", "night spend", "blocked by desk list",
         "share has", "not LIVE", "daily loss limit", "off for the day", "cooldown")


def num(v):
    try:
        v = float(v)
        return v if v == v else None
    except (TypeError, ValueError):
        return None


def label(variant) -> str:
    return f"Momentum {variant}"


def mom_db():
    return sqlite3.connect(f"file:{MOM_DB}?mode=ro", uri=True, timeout=2)


def cooldown_block(db, mint, now=None) -> str | None:
    """30-min re-buy cooldown per coin across Momentum A and B (from the last LIVE fill or close)."""
    now = float(now or time.time())
    r = db.one("SELECT MAX(COALESCE(closed_at, filled_at, ts)) t FROM gmgn_orders WHERE mint=? AND a_kind='mom' AND mode='LIVE' "
               "AND status NOT IN ('refused','failed')", (mint,))
    t = num((r or {}).get("t"))
    if t and now - t < COOLDOWN_S:
        return f"Momentum traded it {int((now - t) / 60)} min ago (30 min cooldown)"
    return None


class MomentumLive:
    name = "momentum_live"
    watch = False

    def __init__(self, ctx, log_files=True):
        self.c = ctx
        self.log = make_logger("momentum_live", log_files)
        ctx.db.c.executescript(I.schema())
        self.last_id = None
        self.busy: set = set()
        self.tasks: set = set()
        self.counts = {"signals": 0, "bought": 0, "passed": 0}
        self.last_poll = 0.0
        self.db_err = None

    def feed(self):
        return []

    def _log(self, *parts):
        self.log.info("\t".join([iso()] + [str(p) for p in parts]))

    @property
    def s(self):
        return _f.sv(self.c.s, I)

    def live(self) -> bool:
        s = self.s
        return bool(s["f.enabled"]) and s["f.mode"] == "LIVE"

    def variants(self) -> set:
        return {x.strip().upper() for x in str(self.c.s["momentum.variants"] or "").split(",") if x.strip()}

    def status(self) -> str:
        """'armed' | 'paused (loss cap)' | 'off' for the app."""
        if not self.live():
            return "off"
        if _f.buy_block(self.c, I):
            return "paused (loss cap)"
        return "armed"

    def row(self, sig, action, reason, oid=None, info=None, mc=None):
        c = self.c
        c.db.x(f"INSERT INTO {I.tbl}_signals(ts,night,mint,name,bar_ts,px,mc,liq_est,lag_s,mode,action,reason,order_id,info)"
               " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (time.time(), c.night, sig["mint"], sig.get("symbol"), sig["ts"], sig.get("signal_px"), mc or sig.get("mc"), sig.get("liq"),
                round(time.time() - float(sig["ts"]), 1), "LIVE", action, (f"{label(sig['variant'])}: " + (reason or ""))[:300], oid,
                json.dumps(info, default=str) if info else None))
        self._log(action, sig["variant"], sig["mint"], sig.get("symbol"), reason or "")

    async def push(self, text, mint=None):
        try:
            await self.c.notifier.push(text, None, kind=PUSH_KIND, mint=mint)
        except Exception as e:
            self.c.error("momentum_live", "push", str(e)[:160])

    def poll(self) -> list:
        try:
            con = mom_db()
            try:
                if self.last_id is None:                       # start after the newest signal: never replay old ones
                    self.last_id = con.execute("SELECT COALESCE(MAX(id),0) FROM live_signals").fetchone()[0]
                    return []
                cols = ("id", "ts", "variant", "mint", "symbol", "pair", "signal_px", "score", "liq", "mc", "age_min", "eval_id", "info")
                rows = [dict(zip(cols, r)) for r in con.execute(f"SELECT {','.join(cols)} FROM live_signals WHERE id>? ORDER BY id", (self.last_id,))]
            finally:
                con.close()
            self.db_err = None
        except Exception as e:                                 # momentum DB missing / locked: no signals, never an error loop
            self.db_err = str(e)[:120]
            return []
        if rows:
            self.last_id = rows[-1]["id"]
        return rows

    async def process(self, sig):
        from agents.scanner import pick_pair, market_cap
        import buy_guard as _bg
        c, mint, v = self.c, sig["mint"], sig["variant"]
        lab = label(v)
        self.counts["signals"] += 1
        if not self.live():
            return self.row(sig, "off", "Momentum LIVE is off (momentum.live)")
        if v not in self.variants():
            return self.row(sig, "passed", f"{lab} is not a live variant (momentum.variants)")
        age = time.time() - float(sig["ts"])
        if age > float(c.s["momentum.signal_max_age_s"]):
            return self.row(sig, "passed", f"signal {age:.0f}s old (limit {float(c.s['momentum.signal_max_age_s']):g}s)")
        why = cooldown_block(c.db, mint) or _f.buy_block(c, I) or _bg.block_reason(c.db, c.s, mint)
        if why:
            self.counts["passed"] += 1
            return self.row(sig, "passed", why)
        g = getattr(c, "gmgn", None)
        if g is None:
            return self.row(sig, "refused", "no GMGN client")
        pair = None
        try:
            pair = pick_pair(await c.net.dex_tokens([mint]), mint)
        except Exception as e:
            self._log("dex", mint, type(e).__name__)
        if not pair:
            self.counts["passed"] += 1
            return self.row(sig, "passed", "no DexScreener pair: skipped")
        dex_px, dex_liq, mc = num(fields.get(pair, "priceUsd")), num(fields.get(pair, "liquidity.usd")), market_cap(pair)
        if dex_liq is not None and dex_liq <= 0:
            self.counts["passed"] += 1
            return self.row(sig, "passed", "DexScreener liquidity $0 (pool drained)", mc=mc)
        try:
            extra = json.loads(sig.get("info") or "{}")
        except ValueError:
            extra = {}
        info = {"src": "momentum_v1", "walletLabel": lab, "variant": v, "sigPx": sig["signal_px"], "sigTs": sig["ts"],
                "lagS": round(age, 2), "t": {"detect": time.time()}, "dexPx": dex_px, "dexLiq": dex_liq, "liqEst": sig.get("liq"),
                "mc": mc, "score": sig.get("score"), "evalId": sig.get("eval_id"), **{k: extra.get(k) for k in ("breakout_pct", "vol_x", "ref_hi")}}
        tok = _f.CPY_WALLET_LABEL.set(lab)                      # the buy's pushes / refusals say 'Momentum A' / 'Momentum B'
        try:
            res = await g.f_buy(mint, sig.get("symbol") or mint[:6], sig.get("symbol"), dex_px or sig["signal_px"],
                                dex_liq if dex_liq is not None else sig.get("liq"), mc, info, inst="mom", pair=pair)
        finally:
            _f.CPY_WALLET_LABEL.reset(tok)
        st, oid = (res or {}).get("status"), (res or {}).get("order_id")
        if st in ("open", "pending"):
            self.counts["bought"] += 1
            return self.row(sig, "bought", st, oid, info, mc)
        why = str((res or {}).get("reason") or st or "no result")[:200]
        self.counts["passed"] += 1
        self.row(sig, "passed", why, oid, info, mc)

    def spawn(self, sig):
        m = sig["mint"]
        if m in self.busy:
            return
        self.busy.add(m)
        t = asyncio.ensure_future(self.process(sig))
        self.tasks.add(t)

        def done(_t, m=m):
            self.tasks.discard(_t)
            self.busy.discard(m)
            if not _t.cancelled() and _t.exception():
                self.c.error("momentum_live", "process", repr(_t.exception())[:200])
        t.add_done_callback(done)

    async def loop(self):
        last_hb = 0.0
        while True:
            try:
                for sig in self.poll():
                    self.spawn(sig)
                if time.time() - last_hb >= 30:
                    last_hb = time.time()
                    await _f.kill_check(self.c, push=lambda t: self.c.notifier.push(t, None, kind=PUSH_KIND), inst=I)
                    self.c.hb(self.name, f"{self.status()} {_f.kill_note(self.c, I)} signals={self.counts['signals']} "
                                         f"bought={self.counts['bought']} passed={self.counts['passed']}"
                                         + (f" db_err={self.db_err}" if self.db_err else ""))
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.c.error("momentum_live", "loop", str(e)[:160])
            await asyncio.sleep(1.0)


# ---------------- app book (ypc.json momBook): live A/B from gmgn_orders, paper C/D (and A/B mirror) from momentum_v1.db
def _stats(p):
    return {"trades": len(p), "netUsd": round(sum(p), 2), "wins": sum(1 for v in p if v > 0),
            "winRatePct": round(100 * sum(1 for v in p if v > 0) / len(p), 1) if p else None}


def paper_books(night_start: float, limit_n=20) -> dict:
    """Headline paper books (book='mirror': $25, trail +10%/5%, -8% stop, 60 min max, 3 s entry delay) per variant.
    Net = gross executable fills - fixed fees - platform fee - 2.5% friction per side (the standard cost case)."""
    out = {}
    try:
        con = mom_db()
        con.row_factory = sqlite3.Row
    except Exception:
        return out
    try:
        for v in ("A", "B", "C", "D"):
            rows = [dict(r) for r in con.execute("SELECT * FROM positions WHERE book='mirror' AND variant=? AND status IN ('open','closed') "
                                                 "ORDER BY id DESC LIMIT 400", (v,))]
            closed = [r for r in rows if r["status"] == "closed"]

            def net(r):
                pr = r["proceeds_usd"] or 0.0
                return (r["gross_usd"] or 0) - (r["fixed_fee_usd"] or 0) - (r["platform_fee_usd"] or 0) - 0.025 * (r["usd"] + pr)
            out[v] = {"name": f"Momentum {v} (paper)", "today": _stats([net(r) for r in closed if (r["exit_ts"] or 0) >= night_start]),
                      "all": _stats([net(r) for r in closed]),
                      "open": [{"name": r["symbol"], "mint": r["mint"], "sizeUsd": r["usd"], "entry": r["entry_px"],
                                "openedAt": iso(r["entry_ts"])} for r in rows if r["status"] == "open"],
                      "closed": [{"name": r["symbol"], "mint": r["mint"], "sizeUsd": r["usd"], "openedAt": iso(r["entry_ts"]),
                                  "closedAt": iso(r["exit_ts"]), "exit": r["exit_reason"], "pnlUsd": round(net(r), 2),
                                  "pct": round(100 * net(r) / r["usd"], 1) if r["usd"] else None,
                                  "holdMin": round((r["exit_ts"] - r["entry_ts"]) / 60, 1)} for r in closed[:limit_n]]}
        hb = con.execute("SELECT v FROM meta WHERE k='heartbeat'").fetchone()
        out["_heartbeat"] = json.loads(hb[0]) if hb else None
    except Exception as e:
        out["_error"] = str(e)[:120]
    finally:
        con.close()
    return out


def scorecard(c, limit_n=30) -> dict:
    """momBook inside ypc.json: Momentum A / B LIVE (real money, one shared $50 daily loss cap and 5 open max) + C / D paper."""
    c.db.c.executescript(I.schema())
    s = _f.sv(c.s, I)
    rows = c.db.rows("SELECT * FROM gmgn_orders WHERE mode='LIVE' AND a_kind='mom' AND status NOT IN ('refused','failed') ORDER BY id DESC LIMIT 400")
    k = _f.counted(c, I)
    night_start = float(k.get("since") or 0)

    def var_of(o):
        try:
            return json.loads(o.get("f_info") or "{}").get("variant") or "?"
        except ValueError:
            return "?"

    def view(o):
        e, last = num(o.get("entry_price")), num(o.get("last_price"))
        return {"id": o["id"], "variant": var_of(o), "label": label(var_of(o)), "mint": o["mint"], "name": o["name"], "status": o["status"],
                "sizeUsd": o.get("size_usd"), "entry": e, "last": last, "openedAt": iso(o["ts"]),
                "closedAt": iso(o["closed_at"]) if o.get("closed_at") else None, "exit": o.get("exit_reason"), "pnlUsd": o.get("pnl_usd"),
                "pct": o.get("pct"), "openPct": round(100 * (last / e - 1), 1) if (e and last and o["status"] in ("open", "exiting")) else None,
                "holdMin": round(((o.get("closed_at") or c.clock()) - (o.get("filled_at") or o["ts"])) / 60, 1)}
    live_obj = getattr(c, "momentum_live", None)
    status = live_obj.status() if live_obj is not None else ("off" if not (bool(s["f.enabled"]) and s["f.mode"] == "LIVE") else "armed")
    books = {}
    for v in ("A", "B"):
        rs = [r for r in rows if var_of(r) == v]
        closed = [r for r in rs if r["status"] == "closed" and r.get("pnl_usd") is not None]
        opens = [r for r in rs if r["status"] in ("submitting", "pending", "open", "exiting")]
        books[v] = {"name": label(v), "live": True, "status": status,
                    "today": _stats([float(r["pnl_usd"] or 0) for r in closed if r["night"] == c.night]),
                    "all": _stats([float(r["pnl_usd"] or 0) for r in closed]),
                    "open": [view(o) for o in opens], "closed": [view(o) for o in closed[:limit_n]]}
    paper = paper_books(night_start)
    for v in ("C", "D"):
        if v in paper:
            books[v] = dict(paper[v], live=False, status="paper")
    try:                                         # DECISION 200: Dip (paper) rides in the same book list (dip_v1.db, stdlib only)
        import dip_v1
        dp = dip_v1.scorecard_paper(night_start)
        if dp.get("headline"):
            books["DIP"] = dp
    except Exception:
        pass
    sig = c.db.rows(f"SELECT ts, mint, name, action, reason, px, mc FROM {I.tbl}_signals ORDER BY id DESC LIMIT 20")
    t = _f.tripped(c, I) if _f.limit(s) > 0 else None
    return {"name": "Momentum", "key": "mom", "status": status, "live": status != "off",
            "tradeUsd": float(c.s["momentum.usd"]), "maxOpen": int(c.s["momentum.max_open"]),
            "dailyLossUsd": float(c.s["momentum.daily_loss"]), "variantsLive": sorted(live_obj.variants()) if live_obj else ["A", "B"],
            "kill": {"limitUsd": _f.limit(s), "netUsd": k["net"], "closed": k["closed"], "tripped": t},
            "books": books, "paperMirror": {v: paper[v] for v in ("A", "B") if v in paper},
            "scanner": paper.get("_heartbeat"),
            "signals": [{"ts": iso(r["ts"]), "mint": r["mint"], "name": r["name"], "action": r["action"], "reason": r["reason"],
                         "px": r["px"], "mc": r["mc"]} for r in sig],
            "exits": (f"trailing take: arms at +{float(s['f.tp_pct']):g}%, sells {float(c.s['momentum.tp_trail_pct']):g}% under the peak "
                      f"(never under +{float(s['f.tp_pct']):g}%); -{float(s['f.stop_pct']):g}% stop at market; "
                      f"{float(s['f.max_hold_min']):g} min max hold; GMGN -{float(s['f.backstop_pct']):g}% backstop"),
            "entry": "10-min breakout on real-swap volume (A: +1% / 1.5x / score 60; B: +3% / 2x / score 70), liquidity $25k+, mc $50k+, "
                     "age 30 min-30 days, mint + freeze revoked, Jupiter sell-back ok; max 4% over the signal price; 30 min cooldown per coin",
            "note": "Momentum A and B are real money ($25 a buy, 5 open max combined, $50 daily loss cap, resets 8 AM CT). "
                    "Momentum C and D are paper (simulated, not real money): $25, same trailing take, 3 s entry delay, standard 2.5% costs."}
