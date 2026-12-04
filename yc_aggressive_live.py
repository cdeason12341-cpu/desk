"""DECISION 167 (owner t920u "Put aggressive live next to yc and make sure to add it to the app", Dec 4 2026): YC Aggressive LIVE.

Entry: the YC Aggressive paper gate in yc_variants.py (DECISION 165 / 166): a pump.fun -> PumpSwap graduate 2-10 min after migration,
on-chain liquidity >= $20k, buy share >= 50%, mint + freeze revoked, top10 / bundles / dev limits when known, no desk surge needed.
At the moment that gate passes, yc_variants.handoff() calls ctx.yca_signal = YCALive.signal (sync); this module then buys with
real money through the SAME path as live Young Coin: GmgnTrader.f_buy(inst='yca') -> gmgn_orders a_kind='yca'. That path enforces,
in order: already-held (one live position per coin across every strategy) / shared 24h re-buy block (now incl. 'yca'), the yca daily
loss kill (yca.max_loss_usd, 8 AM CT), desk.blocked_pools / blocked_creators, the GMGN rate gate, the DexScreener-vs-pool gate, max
entry slip vs the signal price (yca.max_entry_slip_pct 4%), caps (yca.max_open, tickets, wallet share, yca.dip_reserve_usd), the
Jupiter sell-quote round trip (desk.min_roundtrip_pct, fail closed), then the swap with a resting GMGN take-profit (+yca.tp_pct) and a
-yca.backstop_pct loss_stop. Exits run in GmgnTrader.trail_once like every F_KINDS row (TP12 desk backup, -40% stop confirmed 60 s,
-60% GMGN backstop, 120 min max hold): the live Young Coin rules.

Extra per-coin dedupe here (owner t920u): never a coin YC Aggressive already traded live, never a coin live Young Coin traded or holds,
and DexScreener liquidity of exactly $0 = drained pool = skip; no DexScreener pair = skip (the young_coin_live.py rules).
A coin the gate re-passes while still in its window may be retried (max ATTEMPTS, never while a try is in flight, never once bought).
Never signs anything itself; never places FOMO orders. The paper YC Aggressive book keeps running for comparison.
"""
from __future__ import annotations
import asyncio, json, time
from ctx import iso, make_logger
import fields
import strat_f as _f

I = _f.YCA
LABEL = I.label                      # "YC Aggressive": every push headline starts with it
PUSH_KIND = "strat_yca"
PAIR_TRIES, PAIR_GAP_S = 3, 2.0
ATTEMPTS = 6                         # live tries per coin while the paper gate keeps passing inside its window
WINDOW_END_S = 600                   # the Aggressive window ends 10 min after migration (yc_variants VARIANTS['agg']['end_s'])
QUIET = ("already open", "already held", "positions already open", "budget", "keeping $", "night ticket", "night spend",
         "blocked by desk list", "already traded by", "share has", "not LIVE", "daily loss limit", "off for the day")


def num(v):
    try:
        v = float(v)
        return v if v == v else None
    except (TypeError, ValueError):
        return None


def dex_liq_block(pair) -> str | None:
    v = num(fields.get(pair, "liquidity.usd")) if pair else None
    if v is not None and v <= 0:
        return "DexScreener liquidity $0 (pool drained)"
    return None


def traded_block(db, mint) -> str | None:
    """Per-coin dedupe (owner t920u): YC Aggressive never re-buys a coin it traded, nor one live Young Coin traded or holds."""
    if db.one("SELECT id FROM gmgn_orders WHERE mint=? AND a_kind='yca' AND mode='LIVE' AND status NOT IN ('refused','failed') LIMIT 1", (mint,)):
        return "already traded by YC Aggressive"
    if db.one(f"SELECT id FROM {I.tbl}_signals WHERE mint=? AND action IN ('bought','buying') LIMIT 1", (mint,)):
        return "already traded by YC Aggressive"
    if db.one("SELECT id FROM gmgn_orders WHERE mint=? AND a_kind='yc' AND mode='LIVE' AND status NOT IN ('refused','failed') LIMIT 1", (mint,)):
        return "already traded by Young Coin (live)"
    try:
        if db.one("SELECT id FROM strat_yc_signals WHERE mint=? AND action IN ('bought','buying') LIMIT 1", (mint,)):
            return "already traded by Young Coin (live)"
    except Exception:
        pass
    return None


def fmt_push(kind: str, name: str, detail: str) -> str:
    """Headline 'YC Aggressive: <event> <coin>', details on the next line (kind: bought / sold / skipped)."""
    return f"{LABEL}: {kind} {name}\n{detail}"


class YCALive:
    name = "yc_aggressive_live"
    watch = False                    # strat_f.scorecard: no own candle feed (the paper engine watches)

    def __init__(self, ctx, log_files=True):
        self.c = ctx
        self.log = make_logger("yc_aggressive_live", log_files)
        ctx.db.c.executescript(I.schema())
        self.tasks: set = set()
        self.busy: set = set()
        self.tries: dict = {}
        self.pushed: set = set()
        self.near = 0
        self.counts = {"signals": 0, "bought": 0, "passed": 0}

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

    def row(self, r, dts, action, reason, px=None, mc=None, liq=None, oid=None, info=None):
        c = self.c
        self.counts["signals"] += 1
        c.db.x(f"INSERT INTO {I.tbl}_signals(ts,night,mint,name,bar_ts,px,mc,liq_est,lag_s,mode,action,reason,order_id,info)"
               " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (time.time(), c.night, r["mint"], r.get("name"), dts, px, mc, liq, round(time.time() - float(dts or time.time()), 1),
                "LIVE", action, (reason or "")[:300], oid, json.dumps(info, default=str) if info else None))
        self._log(action, r["mint"], r.get("name"), reason or "", f"liq={liq}")

    async def push(self, text, mint):
        try:
            await self.c.notifier.push(text, None, kind=PUSH_KIND, mint=mint)
        except Exception as e:
            self.c.error("yc_aggressive_live", "push", str(e)[:160])

    def signal(self, r, sig_ts, sig_px, liq, kw=None):
        """ctx.yca_signal: called by yc_variants.handoff() when YC Aggressive's gate passes (sync, never blocks the paper engine)."""
        m = r.get("mint")
        if not m or m in self.busy:
            return
        n = self.tries.get(m, 0)
        if n >= ATTEMPTS or n < 0:                      # n < 0 = done for this coin (bought, or a final skip)
            return
        mig = num(r.get("migrated_at"))
        if mig and time.time() - mig > WINDOW_END_S + 30:
            return
        self.tries[m] = n + 1
        if len(self.tries) > 5000:
            for k in list(self.tries)[:2000]:
                self.tries.pop(k, None)
        self.busy.add(m)
        t = asyncio.ensure_future(self.process(dict(r), sig_ts, sig_ts, sig_px, liq, dict(kw or {})))
        self.tasks.add(t)

        def done(_t, m=m):
            self.tasks.discard(_t)
            self.busy.discard(m)
            if not _t.cancelled() and _t.exception():
                self.c.error("yc_aggressive_live", "process", repr(_t.exception())[:200])
        t.add_done_callback(done)

    async def process(self, r, dts, sig_ts, sig_px, liq, kw):
        from agents.scanner import pick_pair, market_cap
        import buy_guard as _bg
        c = self.c
        mint, name = r["mint"], r.get("name") or r["mint"][:6]
        if not self.live():
            self.tries[mint] = -1
            self.row(r, dts, "off", f"{LABEL} LIVE is off or not LIVE", sig_px, None, liq)
            return
        why = traded_block(c.db, mint)                               # per-coin dedupe, before any network call
        if why:
            self.tries[mint] = -1
            self.row(r, dts, "passed", why, sig_px, None, liq)
            self.counts["passed"] += 1
            return
        why = _bg.block_reason(c.db, c.s, mint)                      # DECISION 155
        if why:
            self.tries[mint] = -1
            self.row(r, dts, "passed", why, sig_px, None, liq)
            self.counts["passed"] += 1
            return
        g = getattr(c, "gmgn", None)
        if g is None:
            self.row(r, dts, "refused", "no GMGN client", sig_px, None, liq)
            return
        pair = None
        for i in range(PAIR_TRIES):
            try:
                pair = pick_pair(await c.net.dex_tokens([mint]), mint)
            except Exception as e:
                self._log("dex", mint, type(e).__name__)
            if pair:
                break
            await asyncio.sleep(PAIR_GAP_S)
        if not pair:
            self.row(r, dts, "passed", "no DexScreener pair yet (cannot check liquidity): skipped", sig_px, None, liq)
            self.counts["passed"] += 1
            return
        dex_px = num(fields.get(pair, "priceUsd"))
        dex_liq = num(fields.get(pair, "liquidity.usd"))
        mc = market_cap(pair)
        why = dex_liq_block(pair) or _bg.block_reason(c.db, c.s, mint, pair=pair)
        if why:
            self.tries[mint] = -1
            self.row(r, dts, "passed", why, sig_px, mc, liq)
            self.counts["passed"] += 1
            await self.skip_push(name, mint, why, mc)
            return
        info = {"src": "yc_aggressive", "sigPx": sig_px, "sigTs": sig_ts, "dexPx": dex_px, "dexLiq": dex_liq, "liqEst": liq,
                "mc": mc, "decisionTs": dts, "migratedAt": r.get("migrated_at"), "firstSeen": r.get("first_seen"),
                "buyShare": kw.get("buy_share"), "shareSrc": kw.get("share_src"), "top10": kw.get("top10"), "bundle": kw.get("bundle"),
                "dev": kw.get("dev"), "ageS": round(time.time() - float(r["migrated_at"])) if r.get("migrated_at") else None,
                "t": {"act": time.time()}}
        res = await g.f_buy(mint, name, r.get("symbol"), dex_px or sig_px, dex_liq if dex_liq is not None else liq, mc, info,
                            inst="yca", pair=pair)
        st, oid = (res or {}).get("status"), (res or {}).get("order_id")
        if st in ("open", "pending"):
            self.tries[mint] = -1
            self.row(r, dts, "bought", st, sig_px, mc, liq, oid, info)
            self.counts["bought"] += 1
            return
        why = str((res or {}).get("reason") or st or "no result")[:200]
        if st != "refused" or "already" in why:
            self.tries[mint] = -1                                    # a failed / unknown / no-result swap or a held coin is never retried
        self.row(r, dts, "passed", why, sig_px, mc, liq, oid, info)
        self.counts["passed"] += 1
        if not any(k in why for k in QUIET):
            await self.skip_push(name, mint, why, mc)

    async def skip_push(self, name, mint, why, mc=None):
        if mint in self.pushed:                                      # one skip notice per coin, not one per 15 s retry
            return
        self.pushed.add(mint)
        if len(self.pushed) > 3000:
            self.pushed = set(list(self.pushed)[-1000:])
        await self.push(fmt_push("skipped", name, why + (f" · MC ${mc:,.0f}" if mc else "")), mint)

    async def loop(self):
        """Daily loss limit alert (8 AM CT reset) and a heartbeat; buys come only through signal()."""
        while True:
            try:
                await _f.kill_check(self.c, push=lambda t: self.c.notifier.push(t, None, kind=PUSH_KIND), inst=I)
                self.c.hb(self.name, f"{'LIVE' if self.live() else 'off'} {_f.kill_note(self.c, I)} "
                                     f"signals={self.counts['signals']} bought={self.counts['bought']} passed={self.counts['passed']}")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.c.error("yc_aggressive_live", "loop", str(e)[:160])
            await asyncio.sleep(30)


def watching(c, now=None, limit_n=12) -> list:
    """Coins the YC Aggressive gate is still checking: paper eval state 'watching', inside the 2-10 min window, never traded live
    (owner t923u / t925u: a bought / sold coin or an expired entry never stays in this list)."""
    now = float(now or time.time())
    try:
        rows = c.db.rows("SELECT e.mint, e.name, e.migrated_at, e.last_ts, e.cat, e.reason, e.n, e.detail FROM yv_evals e "
                         "WHERE e.variant='agg' AND e.state='watching' AND e.migrated_at > ? ORDER BY e.migrated_at DESC LIMIT 60",
                         (now - WINDOW_END_S,))
    except Exception:
        return []
    out = []
    for e in rows:
        m = e["mint"]
        if traded_block(c.db, m) or c.db.one("SELECT id FROM gmgn_orders WHERE mint=? AND mode='LIVE' AND status IN "
                                             "('submitting','pending','open','exiting')", (m,)):
            continue
        try:
            d = json.loads(e["detail"] or "{}")
        except ValueError:
            d = {}
        age = now - float(e["migrated_at"])
        out.append({"mint": m, "name": e["name"], "ageS": round(age), "leftS": max(0, round(WINDOW_END_S - age)),
                    "why": e["reason"] or "waiting for the 2-minute mark", "checks": e["n"], "liq": d.get("liq"), "share": d.get("share")})
        if len(out) >= limit_n:
            break
    return out


def scorecard(c, limit_n=30) -> dict:
    """ycaBook inside ypc.json: the Wide Dip / Hot Dip scorecard shape for a_kind='yca' rows, plus its watch list and skips."""
    c.db.c.executescript(I.schema())
    s = _f.sv(c.s, I)
    try:
        d = _f.scorecard(c, limit_n=limit_n, inst=I)
    except Exception as e:
        c.error("yc_aggressive_live", "scorecard", repr(e)[:200])
        d = {"open": [], "closed": [], "today": {}, "all": {}, "signals": []}
    sk = c.db.rows(f"SELECT ts, mint, name, action, reason FROM {I.tbl}_signals WHERE action!='bought' ORDER BY id DESC LIMIT 15")
    wt = watching(c)
    d.update({"name": LABEL, "key": "yca", "enabled": bool(s["f.enabled"]), "mode": s["f.mode"],
              "live": bool(s["f.enabled"]) and s["f.mode"] == "LIVE", "tradeUsd": float(s["f.trade_usd"]),
              "maxOpen": int(s["f.max_open"]), "dipReserveUsd": float(c.s["yca.dip_reserve_usd"]),
              "entry": ("2–10 min after a pump.fun → PumpSwap migration (no surge needed), on-chain liquidity ≥ $20k, buy share ≥ 50%, "
                        "mint and freeze revoked, top10 < 30% / bundles ≤ 10% / dev ≤ 5% when known; "
                        f"${float(s['f.trade_usd']):g} a buy, max {int(s['f.max_open'])} open; one buy per coin, never a coin live "
                        "Young Coin traded or holds; skipped on a Fluxbeam pool or blocked creator, a failed or unknown Jupiter sell-quote, "
                        f"DexScreener liquidity $0, a DexScreener / pool price gap, or a price more than {float(s['f.max_entry_slip_pct']):g}% above the signal"),
              "skips": [{"ts": iso(r["ts"]), "mint": r["mint"], "name": r["name"], "action": r["action"], "reason": r["reason"]} for r in sk],
              "feed": [], "watchList": wt, "watching": len(wt), "near": 0,
              "note": "Real money, $10 a ticket. Closed P&L from the chain; open % is a price estimate. Today resets at 8 AM CT. "
                      "The YC Aggressive paper book (Young Coin tab, variants) keeps running for comparison and is not real money."})
    return d
