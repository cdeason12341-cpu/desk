"""DECISION 156 (owner t881u "Put it live in place of quick fill", t881s3216 "Go live with TP12", Dec 3 2026): Young Coin LIVE.

The Young Coin signal (young_coin.py: ~5 min after a pump.fun -> PumpSwap migration, desk surge seen, on-chain liquidity >= $30k,
buy share >= 60%, mint + freeze revoked, top10 / bundles / dev limits when known) now also buys with real money, $10 a ticket.
young_coin.py stays paper-only by construction (its tp12 / tp20 paper books keep running for comparison); at the signal moment it
hands the coin to this module through ctx.yc_live, and this module buys through the SAME path as Wide Dip / Hot Dip / Quick Flip:
GmgnTrader.f_buy(inst='yc') -> gmgn_orders a_kind='yc'. That path already enforces, in order: already-held / shared 24h re-buy block,
yc daily loss kill, desk.blocked_pools / desk.blocked_creators (DECISION 155), the GMGN rate gate, the DexScreener-vs-pool gate,
max entry slip vs the signal price, per-strategy caps (yc.max_open, tickets, wallet share, yc.dip_reserve_usd), the Jupiter sell-quote
round trip (desk.min_roundtrip_pct, fail closed), the final pre-swap slippage guard, then the swap with a resting GMGN take-profit
(+yc.tp_pct) and a -yc.backstop_pct loss_stop. Exits run in GmgnTrader.trail_once like the other F_KINDS rows: desk backup TP,
-yc.stop_pct confirmed yc.stop_confirm_s, yc.max_hold_min max hold (the paper rules: TP12, -40% stop confirmed 60 s, -60% floor as the
GMGN backstop, 120 min max hold).
Extra gate here (owner t854u rule): a DexScreener liquidity of exactly $0 is a drained pool and fails; no DexScreener pair = skip.
Never signs anything itself; never places FOMO orders.
"""
from __future__ import annotations
import asyncio, json, time
from ctx import iso, make_logger
import fields
import strat_f as _f

PUSH_KIND = "strat_yc"
ANNOUNCE = "yc_online_announce"
PAIR_TRIES, PAIR_GAP_S = 3, 2.0
QUIET = ("already open", "already held", "positions already open", "budget", "keeping $", "night ticket", "night spend",
         "blocked by desk list", "already traded by", "share has", "not LIVE", "daily loss limit", "off for the day")


def num(v):
    try:
        v = float(v)
        return v if v == v else None
    except (TypeError, ValueError):
        return None


def dex_liq_block(pair) -> str | None:
    """DECISION 153 / 156: a DexScreener liquidity that is known and <= $0 is a drained pool, not missing data."""
    v = num(fields.get(pair, "liquidity.usd")) if pair else None
    if v is not None and v <= 0:
        return "DexScreener liquidity $0 (pool drained)"
    return None


class YoungCoinLive:
    name = "young_coin_live"

    def __init__(self, ctx, log_files=True):
        self.c = ctx
        self.log = make_logger("young_coin_live", log_files)
        ctx.db.c.executescript(_f.YC.schema())
        self.tasks: set = set()
        self.seen: set = set()
        self.counts = {"signals": 0, "bought": 0, "passed": 0}

    def _log(self, *parts):
        self.log.info("\t".join([iso()] + [str(p) for p in parts]))

    @property
    def s(self):
        return _f.sv(self.c.s, _f.YC)

    def live(self) -> bool:
        s = self.s
        return bool(s["f.enabled"]) and s["f.mode"] == "LIVE"

    def row(self, r, dts, action, reason, px=None, mc=None, liq=None, oid=None, info=None):
        c = self.c
        self.counts["signals"] += 1
        c.db.x(f"INSERT INTO {_f.YC.tbl}_signals(ts,night,mint,name,bar_ts,px,mc,liq_est,lag_s,mode,action,reason,order_id,info)"
               " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (time.time(), c.night, r["mint"], r.get("name"), dts, px, mc, liq, round(time.time() - float(dts or time.time()), 1),
                "LIVE", action, (reason or "")[:300], oid, json.dumps(info, default=str) if info else None))
        self._log(action, r["mint"], r.get("name"), reason or "", f"liq={liq}")

    async def push(self, text, mint):
        try:
            await self.c.notifier.push(text, None, kind=PUSH_KIND, mint=mint)
        except Exception as e:
            self.c.error("young_coin_live", "push", str(e)[:160])

    def signal(self, r, dts, sig_ts, sig_px, liq, kw=None):
        """Called by young_coin.py at the signal moment (sync, never blocks the paper path)."""
        m = r.get("mint")
        if not m or m in self.seen:
            return
        self.seen.add(m)
        if len(self.seen) > 5000:
            self.seen = set(list(self.seen)[-2000:])
        t = asyncio.ensure_future(self.process(dict(r), dts, sig_ts, sig_px, liq, dict(kw or {})))
        self.tasks.add(t)
        t.add_done_callback(lambda _t: (self.tasks.discard(_t),
                                        _t.cancelled() or (_t.exception() and self.c.error("young_coin_live", "process", repr(_t.exception())[:200]))))

    async def process(self, r, dts, sig_ts, sig_px, liq, kw):
        from agents.scanner import pick_pair, market_cap
        import buy_guard as _bg
        c = self.c
        mint, name = r["mint"], r.get("name") or r["mint"][:6]
        if not self.live():
            self.row(r, dts, "off", "Young Coin LIVE is off or not LIVE", sig_px, None, liq)
            return
        if c.db.one(f"SELECT id FROM {_f.YC.tbl}_signals WHERE mint=? AND action IN ('bought','buying') LIMIT 1", (mint,)):
            return                                                   # one live entry per coin
        why = _bg.block_reason(c.db, c.s, mint)                      # DECISION 155, before any network call
        if why:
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
            self.row(r, dts, "passed", why, sig_px, mc, liq)
            self.counts["passed"] += 1
            await self.push(f"Young Coin: passed {name}\n{why}", mint)
            return
        info = {"src": "young_coin", "sigPx": sig_px, "sigTs": sig_ts, "dexPx": dex_px, "dexLiq": dex_liq, "liqEst": liq,
                "mc": mc, "decisionTs": dts, "migratedAt": r.get("migrated_at"), "firstSeen": r.get("first_seen"),
                "buyShare": kw.get("buy_share"), "top10": kw.get("top10"), "bundle": kw.get("bundle"), "dev": kw.get("dev"),
                "t": {"act": time.time()}}
        res = await g.f_buy(mint, name, r.get("symbol"), dex_px or sig_px, dex_liq if dex_liq is not None else liq, mc, info,
                            inst="yc", pair=pair)
        st, oid = (res or {}).get("status"), (res or {}).get("order_id")
        if st in ("open", "pending"):
            self.row(r, dts, "bought", st, sig_px, mc, liq, oid, info)
            self.counts["bought"] += 1
            return
        why = str((res or {}).get("reason") or st or "no result")[:200]
        self.row(r, dts, "passed", why, sig_px, mc, liq, oid, info)
        self.counts["passed"] += 1
        if not any(k in why for k in QUIET):
            await self.push(f"Young Coin: passed {name}\n{why}" + (f" · MC ${mc:,.0f}" if mc else ""), mint)

    async def announce(self):
        """One-shot Desk notice (meta yc_online_announce = the text), sent once after a restart, then cleared."""
        text = self.c.db.meta(ANNOUNCE)
        if not text:
            return
        self.c.db.set_meta(ANNOUNCE, None)
        s = self.s
        body = (f"{'LIVE' if self.live() else 'not live'} · ${float(s['f.trade_usd']):g} a buy, max {int(s['f.max_open'])} open, "
                f"daily loss limit ${float(s['f.max_loss_usd']):g} (8 AM CT). {_f.exits_text(s)}. "
                "Same honeypot / sell-quote / Fluxbeam / creator checks as Wide Dip and Hot Dip. The tp12 / tp20 paper books keep running.")
        await self.c.notifier.push(f"{text}\n{body}", None, kind="alert")
        self._log("announce", text)

    async def housekeeping(self):
        """Daily kill alert (8 AM CT reset): one 'Desk: Young Coin kill hit' push, like Wide Dip / Hot Dip."""
        try:
            await self.announce()
        except Exception as e:
            self.c.error("young_coin_live", "announce", str(e)[:160])
        try:
            await _f.kill_check(self.c, push=lambda t: self.c.notifier.push(t, None, kind="alert"), inst=_f.YC)
        except Exception as e:
            self.c.error("young_coin_live", "kill", str(e)[:160])


def scorecard(c, limit_n=30) -> dict:
    """liveBook inside ypc.json: the Wide Dip / Hot Dip scorecard shape for a_kind='yc' rows, Young Coin's own text."""
    c.db.c.executescript(_f.YC.schema())
    s = _f.sv(c.s, _f.YC)
    try:
        d = _f.scorecard(c, limit_n=limit_n, inst=_f.YC)
    except Exception as e:
        c.error("young_coin_live", "scorecard", repr(e)[:200])
        d = {"name": "Young Coin", "key": "yc", "open": [], "closed": [], "today": {}, "all": {}}
    d.update({"name": "Young Coin", "key": "yc", "enabled": bool(s["f.enabled"]), "mode": s["f.mode"],
              "live": bool(s["f.enabled"]) and s["f.mode"] == "LIVE", "tradeUsd": float(s["f.trade_usd"]),
              "maxOpen": int(s["f.max_open"]),
              "entry": ("~5 min after a pump.fun → PumpSwap migration with a desk surge already seen, on-chain liquidity ≥ $30k, "
                        "buy share ≥ 60%, mint and freeze revoked, top10 < 30% / bundles ≤ 10% / dev ≤ 5% when known; "
                        f"${float(s['f.trade_usd']):g} a buy, max {int(s['f.max_open'])} open; skipped on a Fluxbeam pool or blocked creator, "
                        "a failed or unknown Jupiter sell-quote, DexScreener liquidity $0, or a price more than "
                        f"{float(s['f.max_entry_slip_pct']):g}% above the signal"),
              "feed": [], "watching": 0, "near": 0,
              "note": "Real money. Closed P&L from the chain; open % is a price estimate. Today resets at 8 AM CT. "
                      "The tp12 / tp20 paper books below keep running for comparison and are not real money."})
    try:                                           # DECISION 162 (owner t907u): display-only buy checklist (feed, deskChecks, funnel)
        import yc_checks
        d.update(yc_checks.payload(c))
    except Exception as e:
        c.error("young_coin_live", "checks", repr(e)[:200])
    return d
