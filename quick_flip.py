"""Quick Flip (DECISION 138, owner t762s2649 + t763u, Dec 2 2026): LIVE real-money fast flip of freshly migrated coins.

Rule (T757 band result): buy every migrated coin at max(first_seen, migration + 5 min) when its market cap is
$9k-$30k (DECISION 140), $10 a ticket, SOL-side reserve at least $2,000 (DECISION 139). Exit: resting GMGN take-profit +15% (the desk sells as a backup),
or a market sell after 10 minutes held. No desk stop; GMGN gets a disaster backstop only (-95%, the widest it allows).

All the money plumbing is the Wide Dip / Hot Dip path (GmgnTrader.f_buy with inst 'qf', a_kind 'qf'): GMGN rate gate, wallet
caps, already-held-by-another-strategy refusals, the DECISION 143 24h shared re-buy block, final slippage guard, on-chain fill. This module only decides WHEN to call it
and enforces Quick Flip's own money limits:
  * $50 budget: at most qf.budget_usd of open cost (5 x $10) at once (check_caps, GmgnTrader);
  * loss stop: realized net P&L since the last re-enable at or below -qf.loss_stop_usd stops new buys until re-enabled
    (reenable() / the 'qf_loss_since' meta), not a daily reset;
  * dip priority: a buy is refused when it would leave less than qf.dip_reserve_usd free in the wallet for Hot / Wide Dip.

DECISION 147 (owner t828u / t829u, T816 frozen rule): with qf.watch_max_min > 0 a coin that is outside the band at decision time is not dropped:
it is watched (batched DexScreener reads every WATCH_S) and bought the FIRST time its market cap is inside the band, until migration + N
minutes. qf.watch_max_min = 0 keeps the old one-shot check. Stuck sell-frozen Quick Flip bags do not count against the slots / budget.
Never signs anything itself."""
from __future__ import annotations
import asyncio, json, time
from ctx import iso, make_logger
import fields
import strat_f as _f

SCAN_S = 2.0
RETRY_S = 4.0
WATCH_S = 15.0          # DECISION 147: first-cross watch poll interval
WATCH_BATCH = 30        # mints per DexScreener call
LOSS_SINCE, LOSS_TRIPPED = "qf_loss_since", "qf_loss_tripped"
PUSH_KIND = "strat_qf"


def num(v):
    try:
        v = float(v)
        return v if v == v else None
    except (TypeError, ValueError):
        return None


def decision_ts(migrated_at, first_seen, delay_s=300.0) -> float:
    """Owner t762: entry = max(first_seen, migration + 5 min)."""
    return max(float(first_seen or 0), float(migrated_at) + float(delay_s))


def in_band(mc, lo, hi) -> bool:
    return mc is not None and lo <= mc <= hi


def realized_net(c) -> dict:
    since = float(c.db.meta(LOSS_SINCE) or 0)
    rows = c.db.rows("SELECT pnl_usd FROM gmgn_orders WHERE mode='LIVE' AND a_kind='qf' AND status='closed' "
                     "AND closed_at IS NOT NULL AND closed_at>=?", (since,))
    return {"net": round(sum(float(r["pnl_usd"] or 0) for r in rows), 2), "closed": len(rows), "since": since}


def loss_limit(s) -> float:
    try:
        return max(0.0, float(s["qf.loss_stop_usd"] or 0))
    except Exception:
        return 0.0


def buy_block(c) -> str | None:
    """Reason Quick Flip may not buy right now (loss stop), else None."""
    lim = loss_limit(c.s)
    if lim <= 0:
        return None
    k = realized_net(c)
    if k["net"] <= -lim + 1e-9:
        return (f"Quick Flip is stopped: realized loss ${-k['net']:,.2f} reached its ${lim:,.0f} loss stop "
                f"(no new buys until you re-enable it)")
    return None


def reenable(c, now=None) -> dict:
    """Owner re-enable: the loss count restarts from now. Open positions and history stay."""
    now = float(now or time.time())
    c.db.set_meta(LOSS_SINCE, now)
    c.db.set_meta(LOSS_TRIPPED, None)
    return {"since": now}


class QuickFlip:
    name = "quick_flip"

    def __init__(self, ctx, log_files=True):
        self.c = ctx
        self.log = make_logger("quick_flip", log_files)
        ctx.db.c.executescript(_f.QF.schema())
        self.tasks: set = set()
        self.inflight: set = set()
        self.next_try: dict = {}
        self.counts = {"signals": 0, "bought": 0, "passed": 0}
        self.watch: dict = {}            # DECISION 147: mint -> coin row, outside the band so far
        self.next_watch = 0.0

    def _log(self, *parts):
        self.log.info("\t".join([iso()] + [str(p) for p in parts]))

    @property
    def s(self):
        return _f.sv(self.c.s, _f.QF)

    def live(self) -> bool:
        s = self.s
        return bool(s["f.enabled"]) and s["f.mode"] == "LIVE"

    def candidates(self, now):
        c, s = self.c, self.s
        try:
            delay = float(c.s["qf.delay_min"]) * 60
        except KeyError:
            delay = 300.0
        rows = c.db.rows(
            "SELECT c.mint,c.name,c.symbol,c.pool,c.migrated_at,c.first_seen FROM coins c "
            "WHERE c.migrated_at IS NOT NULL AND c.migrated_at BETWEEN ? AND ? "
            "AND NOT EXISTS(SELECT 1 FROM strat_qf_signals e WHERE e.mint=c.mint)", (now - 7200, now))
        out = []
        for r in rows:
            dts = decision_ts(r["migrated_at"], r["first_seen"], delay)
            if dts <= now:
                out.append((dict(r), dts))
        out.sort(key=lambda x: x[1])
        return out

    def watch_s(self) -> float:
        """Seconds after migration the first-cross watch lasts; 0 = off."""
        try:
            return max(0.0, float(self.c.s["qf.watch_max_min"])) * 60.0
        except (KeyError, TypeError, ValueError):
            return 0.0

    def row(self, r, dts, action, reason, px=None, mc=None, liq=None, oid=None, info=None, sol_side=None):
        c = self.c
        self.watch.pop(r["mint"], None)
        self.counts["signals"] += 1
        # DECISION 150: log the buy-checklist snapshot at decision time (display only; does not change the action).
        try:
            import qf_checks as qc
            info = dict(info or {})
            if "checks" not in info:
                cur = qc.cur_of(c, r, now=time.time(), px=px, mc=mc, liq=liq,
                                sol_side=sol_side if sol_side is not None else info.get("solReserveUsd"),
                                dts=dts, info=info)
                info = qc.info_payload(qc.buy_checks(cur, c.s, qc.desk_of(c)), info)
        except Exception as e:
            c.error("quick_flip", "checks", str(e)[:160])
        c.db.x("INSERT INTO strat_qf_signals(ts,night,mint,name,bar_ts,px,mc,liq_est,lag_s,mode,action,reason,order_id,info)"
               " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (time.time(), c.night, r["mint"], r.get("name"), dts, px, mc, liq, round(time.time() - dts, 1), "LIVE",
                action, (reason or "")[:300], oid, json.dumps(info) if info else None))
        self._log(action, r["mint"], r.get("name"), reason or "", f"mc={mc}")

    async def push(self, text, mint):
        try:
            await self.c.notifier.push(text, None, kind=PUSH_KIND, mint=mint)
        except Exception as e:
            self.c.error("quick_flip", "push", str(e)[:160])

    async def process(self, r, dts):
        from agents.scanner import pick_pair, market_cap
        c, s = self.c, self.s
        mint, name = r["mint"], r.get("name") or r["mint"][:6]
        now = time.time()
        max_age = float(s["f.max_signal_age_s"])
        if now - dts > max_age:
            self.row(r, dts, "stale", f"decision time passed {now - dts:.0f}s ago (limit {max_age:.0f}s): not chased")
            return
        if not self.live():
            self.row(r, dts, "off", "Quick Flip is off or not LIVE")
            return
        import buy_guard as _bg                               # DECISION 155: blocked pool types / creator wallets, before any network call
        why = _bg.block_reason(c.db, c.s, mint)
        if why:
            self.row(r, dts, "passed", why)
            self.counts["passed"] += 1
            self._log("blocked_list", mint, name, why)
            return
        why = _f.shared_rebuy_blocked(c.db, mint, c.clock())
        if why:
            self.row(r, dts, "passed", why)
            self.counts["passed"] += 1
            return
        try:
            hours = float(c.s["qf.name_guard_hours"] or 0)
        except (KeyError, TypeError, ValueError):
            hours = 0.0
        if hours > 0:
            import qf_guard as _qg
            why = _qg.name_guard_blocked(c.db, name, r.get("symbol"), mint, c.clock(), hours)
            if why:
                self.row(r, dts, "passed", why)
                self.counts["passed"] += 1
                self._log("name_guard", mint, name, why)
                return
        g = getattr(c, "gmgn", None)
        if g is None:
            self.row(r, dts, "refused", "no GMGN client")
            return
        pairs = await c.net.dex_tokens([mint])
        pair = pick_pair(pairs, mint)
        if not pair:
            self.next_try[mint] = time.time() + RETRY_S
            return
        px = num(fields.get(pair, "priceUsd"))
        mc = market_cap(pair)
        liq = num(fields.get(pair, "liquidity.usd"))
        lo, hi = float(s["f.min_mc_usd"]), float(s["f.max_mc_usd"])
        if not px or mc is None:
            self.next_try[mint] = time.time() + RETRY_S
            return
        if not in_band(mc, lo, hi):
            if mint in self.watch:      # DECISION 147: not crossed yet, keep watching (the scan writes the final row)
                return
            self.row(r, dts, "passed", f"market cap ${mc:,.0f} outside ${lo:,.0f}-${hi:,.0f}", px, mc, liq)
            self.counts["passed"] += 1
            return
        # DECISION 139: the SOL side of the pool is what a sell can actually draw on (USD liquidity can be mostly token)
        solq = num(fields.get(pair, "liquidity.quote"))
        sol_px = await g.sol_usd()
        if (pair.get("quoteToken") or {}).get("address") == "So11111111111111111111111111111111111111112" and solq is not None and sol_px:
            sol_side = solq * float(sol_px)
        else:
            sol_side = (liq / 2.0) if liq else None
        floor = float(c.s["qf.min_sol_reserve_usd"])
        if sol_side is not None and sol_side < floor:
            self.row(r, dts, "passed", f"SOL-side pool reserve ${sol_side:,.0f} under ${floor:,.0f}", px, mc, liq)
            self.counts["passed"] += 1
            return
        info = {"solReserveUsd": round(sol_side, 2) if sol_side is not None else None, "dexLiq": liq, "dexPx": px, "sigPx": px, "mc": mc, "liqEst": liq, "decisionTs": dts,
                "lagS": round(time.time() - dts, 1), "migratedAt": r["migrated_at"], "firstSeen": r.get("first_seen"),
                "quoteMc": mc, "t": {"act": time.time()}}
        res = await g.f_buy(mint, name, r.get("symbol"), px, liq, mc, info, inst="qf", pair=pair)
        st, oid = (res or {}).get("status"), (res or {}).get("order_id")
        if st in ("open", "pending"):
            o = c.db.one("SELECT * FROM gmgn_orders WHERE id=?", (oid,)) if oid else None
            fill = num((o or {}).get("entry_price"))
            if fill:
                info["fillPx"] = fill
                info["fillVsQuotePct"] = round(100 * (fill / px - 1), 2)
            if o:
                c.db.x("UPDATE gmgn_orders SET f_info=? WHERE id=?", (json.dumps(info), oid))
            self.row(r, dts, "bought", st, px, mc, liq, oid, info)
            self.counts["bought"] += 1
        else:
            why = str((res or {}).get("reason") or st or "no result")[:200]
            self.row(r, dts, "passed", why, px, mc, liq, oid, info)
            self.counts["passed"] += 1
            if not any(k in why for k in ("already open", "budget", "keeping $", "night ticket", "blocked by desk list")):   # DECISION 147: no push for every cap refusal
                await self.push(f"Quick Flip: passed {name}\n{why} · MC ${mc:,.0f}", mint)

    def spawn(self, r, dts):
        m = r["mint"]
        self.inflight.add(m)
        t = asyncio.create_task(self.process(r, dts), name=f"qf_{m[:6]}")
        self.tasks.add(t)
        t.add_done_callback(lambda _t, m=m: (self.tasks.discard(_t), self.inflight.discard(m),
                                             _t.cancelled() or (_t.exception() and self.c.error("quick_flip", "process", repr(_t.exception())[:200]))))

    async def watch_scan(self, now):
        """DECISION 147: batch-read every watched coin; spawn a buy for the first one whose market cap is in the band; expire old ones."""
        from agents.scanner import pick_pair, market_cap
        c, s = self.c, self.s
        win = self.watch_s()
        lo, hi = float(s["f.min_mc_usd"]), float(s["f.max_mc_usd"])
        for m, r in list(self.watch.items()):
            if m in self.inflight:
                continue
            if win <= 0 or now > float(r["migrated_at"]) + win:
                self.row(r, now, "passed", f"never inside ${lo:,.0f}-${hi:,.0f} within {win / 60:g} min of migration" if win > 0 else "first-cross watch off")
                self.counts["passed"] += 1
        todo = [m for m in self.watch if m not in self.inflight and self.next_try.get(m, 0) <= now]
        for i in range(0, len(todo), WATCH_BATCH):
            chunk = todo[i:i + WATCH_BATCH]
            try:
                pairs = await c.net.dex_tokens(chunk)
            except Exception as e:
                c.error("quick_flip", "watch", f"{type(e).__name__} {str(e)[:120]}")
                continue
            for m in chunk:
                r = self.watch.get(m)
                if r is None or m in self.inflight or len(self.tasks) >= 6:
                    continue
                pair = pick_pair(pairs, m)
                if not pair:
                    continue
                mc = market_cap(pair)
                # DECISION 150: cache the quote for the buy checklist (no change to when a buy is spawned).
                r["dex_mc"], r["dex_px"] = mc, num(fields.get(pair, "priceUsd"))
                r["dex_liq"] = num(fields.get(pair, "liquidity.usd"))
                r["quote_at"] = now
                solq = num(fields.get(pair, "liquidity.quote"))
                sol_px = None
                g = getattr(c, "gmgn", None)
                if g is not None:
                    sol_px = (getattr(g, "_sol", (0, None)) or (0, None))[1]
                if (pair.get("quoteToken") or {}).get("address") == "So11111111111111111111111111111111111111112" and solq is not None and sol_px:
                    r["sol_side"] = solq * float(sol_px)
                elif r["dex_liq"]:
                    r["sol_side"] = r["dex_liq"] / 2.0
                if mc is not None and in_band(mc, lo, hi):
                    self.spawn(r, time.time())

    def feed(self, now=None, limit_n=40) -> list:
        """strat_qf.json buy checklist: watched coins plus recent decisions. Sync, no network."""
        import qf_checks as qc
        return qc.build_feed(self.c, watch=self.watch, now=now, limit_n=limit_n)

    async def loss_watch(self):
        c = self.c
        why = buy_block(c)
        if why and not c.db.meta(LOSS_TRIPPED):
            k = realized_net(c)
            c.db.set_meta(LOSS_TRIPPED, {"at": iso(c.clock()), "net": k["net"], "closed": k["closed"]})
            await self.push(f"Quick Flip: stopped buying\nRealized loss ${-k['net']:,.2f} hit the ${loss_limit(c.s):,.0f} loss stop "
                            f"over {k['closed']} trades. Open positions keep their exits. Say 're-enable Quick Flip' to restart.", None)

    async def loop(self):
        self._log("start", "LIVE" if self.live() else "off")
        while True:
            try:
                now = time.time()
                if self.live():
                    await self.loss_watch()
                    wmode = self.watch_s() > 0
                    for r, dts in self.candidates(now):
                        m = r["mint"]
                        if wmode:                # DECISION 147: first-cross watch instead of the one-shot check
                            self.watch.setdefault(m, r)
                            continue
                        if len(self.tasks) >= 6:
                            break
                        if m in self.inflight or self.next_try.get(m, 0) > now:
                            continue
                        self.inflight.add(m)
                        t = asyncio.create_task(self.process(r, dts), name=f"qf_{m[:6]}")
                        self.tasks.add(t)
                        t.add_done_callback(lambda _t, m=m: (self.tasks.discard(_t), self.inflight.discard(m),
                                                           _t.cancelled() or (_t.exception() and self.c.error("quick_flip", "process", repr(_t.exception())[:200]))))
                    if (wmode or self.watch) and now >= self.next_watch:
                        self.next_watch = now + WATCH_S
                        await self.watch_scan(now)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.c.error("quick_flip", "loop", f"{type(e).__name__} {str(e)[:160]}")
            await asyncio.sleep(SCAN_S)


def hold_note(c) -> str:
    b = float(c.s["qf.time_exit_hold_band_pct"] or 0)
    return (f" (a trade down {b:g}% or less after fees keeps holding until it is in profit or worse than -{b:g}%)" if b > 0 else "")


def scorecard(c, limit_n=30) -> dict:
    """strat_qf.json for the phone app: the Hot Dip scorecard shape (today resets 8 AM CT, all time, open / closed) with Quick
    Flip's own text, its $50 budget and its realized loss stop."""
    s = _f.sv(c.s, _f.QF)
    c.db.c.executescript(_f.QF.schema())
    try:
        d = _f.scorecard(c, limit_n=limit_n, inst=_f.QF)
    except Exception as e:
        c.error("quick_flip", "scorecard", repr(e)[:200])
        d = {"name": "Quick Flip", "key": "qf", "enabled": bool(s["f.enabled"]), "mode": s["f.mode"],
             "live": bool(s["f.enabled"]) and s["f.mode"] == "LIVE", "open": [], "closed": [], "today": {}, "all": {}}
    k = realized_net(c)
    lim = loss_limit(c.s)
    held = float((c.db.one("SELECT COALESCE(SUM(size_usd),0) u FROM gmgn_orders WHERE mode='LIVE' AND a_kind='qf' "
                           "AND status IN ('submitting','pending','open','exiting') "
                           "AND COALESCE(repair,'') NOT LIKE '%sell_frozen%'") or {}).get("u") or 0)
    sig = c.db.rows("SELECT action, COUNT(*) n FROM strat_qf_signals WHERE night=? GROUP BY action", (c.night,))
    d.update({"tradeUsd": float(s["f.trade_usd"]), "tiers": f"${float(s['f.trade_usd']):g} flat", "maxOpen": int(s["f.max_open"]),
              "budgetUsd": float(c.s["qf.budget_usd"]), "openCostUsd": round(held, 2),
              "kill": {"limitUsd": lim, "netUsd": k["net"], "closed": k["closed"], "tripped": bool(buy_block(c)),
                       "since": iso(k["since"]) if k["since"] else None, "kind": "loss stop"},
              "entry": (f"every migrated coin at max(first seen, migration + {float(c.s['qf.delay_min']):g} min) when market cap is "
                        f"${float(s['f.min_mc_usd']):,.0f}-${float(s['f.max_mc_usd']):,.0f}; ${float(s['f.trade_usd']):g} a buy, "
                        f"max {int(s['f.max_open'])} open / ${float(c.s['qf.budget_usd']):g} at once, swap slippage {float(s['f.swap_slippage_pct']):g}%"),
              "exits": (f"sell 100% at +{float(s['f.tp_pct']):g}% (resting GMGN take-profit) or market sell after "
                        f"{float(s['f.max_hold_min']):g} min held" + hold_note(c) + f"; no stop, GMGN disaster backstop -{float(s['f.backstop_pct']):g}%"),
              "note": ("Real money. Closed P&L from the chain; open % is a price estimate. Today resets at 8 AM CT. "
                       f"Loss stop: stops buying at -${lim:g} realized until re-enabled."),
              "funnel": {r["action"]: r["n"] for r in sig}})
    import qf_checks as qc
    q = getattr(c, "quick_flip", None)
    feed = q.feed() if q is not None else qc.build_feed(c)
    desk = qc.desk_of(c)
    d.update({"feed": feed, "watching": len(q.watch) if q is not None else 0,
              "near": sum(1 for x in feed if x.get("ready") or x.get("state") in ("signal", "waiting for first cross")),
              "rules": qc.rules_of(c.s), "desk": desk,
              "deskChecks": qc.desk_checks(feed[0]["checks"] if feed else qc.buy_checks({}, c.s, desk))})
    return d
