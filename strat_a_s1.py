"""DECISION 118 (owner-chat t641u, Dec 1 2026): Strat A's PAPER track runs 'S1 no-chase 60s' (research: strat_a_next.json).

PAPER ONLY. This module never signs, never calls GMGN's trade endpoints, never places FOMO orders and never touches the
wallet: it imports no order code, and every buy goes through _paper_guard(), which refuses unless gmgn.mode is PAPER.
While gmgn.mode is PAPER and a.s1_enabled is on, the executor hands A's scanner passes here instead of
GmgnTrader.on_pass (A's old scanner/loop paper path is kept, switchable back with a.s1_enabled false).

Entry: every coin that passed the desk's Scanner, Auditor and Analyst (any m5), pool liquidity >= a.s1_min_liq_usd,
market cap <= a.s1_max_mc_usd, RugCheck bundles <= a.s1_max_bundle_pct (Auditor numbers; missing = fail open + logged).
Wait a.s1_delay_s (60 s) after the pass, re-read the DexScreener price, buy only if it is <= the pass price
(+a.s1_max_up_pct, default 0); otherwise skip 'no-chase: price up X% at +60s'. One row per coin per night, no buy-backs.
Exits (first wins, A2.0's exits): simulated GMGN -a.s1_backstop_pct loss stop from the market fill from 0 s;
-a.s1_floor_pct floor any time; after a.s1_grace_s the desk -a.s1_stop_pct stop and the simulated GMGN -a.s1_gstop_pct
stop placed a.s1_gstop_delay_s after the fill; trail armed at +a.s1_trail_start_pct sells a.s1_trail_pct under the peak,
never under +a.s1_trail_floor_pct; a.s1_max_hold_min max hold.
Size: a.s1_trade_usd ($75) paper, a.s1_stepdown_ticket_usd ($50) once tonight's realized S1 paper net <= -a.s1_stepdown_loss_usd,
no new buys once it is <= -a.s1_max_loss_usd. Night = the desk's 8 AM CT night. Paper costs = A2.0's (a.s1_slip_pct each way,
gmgn.fee_pct each way, priority fee + tip each way).
Shadow rule: S1 ignores gmgn_orders / strat_a2_orders (it may buy a coin A2.0 holds or traded) and keeps its rows in its own
table strat_a_s1_orders, which nothing in A2.0's or A's LIVE path reads, so S1 can never block A2.0.
"""
from __future__ import annotations
import asyncio, time
import fields
from ctx import iso, make_logger

LABEL = "Strat A"
STRATEGY = "no-chase 60s (paper)"
SCHEMA = """CREATE TABLE IF NOT EXISTS strat_a_s1_orders(id INTEGER PRIMARY KEY, ts REAL, night TEXT, mode TEXT, mint TEXT,
  name TEXT, symbol TEXT, status TEXT, size_usd REAL, sol_usd REAL, pass_price REAL, check_price REAL, chg_pct REAL,
  fill_price REAL, entry_price REAL, filled_at REAL, peak REAL, last_price REAL, liq REAL, m5 REAL, mc REAL, bundle_pct REAL,
  exit_reason TEXT, exit_price REAL, pnl_usd REAL, pct REAL, closed_at REAL, why TEXT);"""
REASONS = {"backstop": "GMGN -40% backstop (sim)", "floor": "hard floor", "stop": "stop", "gstop": "GMGN -15% stop (sim)",
           "trail": "trailing take-profit", "maxhold": "max hold time", "pulled": "liquidity pulled", "nodata": "no price"}


class NotPaper(RuntimeError):
    """Raised if anything tries to open an S1 position while Strat A is not PAPER."""


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def active(s) -> bool:
    """S1 owns A's scanner passes only while A is PAPER and the switch is on (DECISION 118)."""
    try:
        if s["a.retired"]:                                # DECISION 129: Strat A retired (Hot Dip took its slot)
            return False
        return bool(s["a.s1_enabled"]) and s["gmgn.mode"] == "PAPER"
    except Exception:
        return False


def _paper_guard(s):
    if s["gmgn.mode"] != "PAPER":
        raise NotPaper(f"Strat A S1 is PAPER only (gmgn.mode is {s['gmgn.mode']})")


def costs(s, sol_usd):
    fee = float(s["gmgn.fee_pct"]) / 100
    fixed = (float(s["gmgn.priority_fee_sol"]) + float(s["gmgn.tip_fee_sol"])) * float(sol_usd or 0)
    return fee, fixed


def fill_buy(s, price, size, sol_usd):
    """(market fill price incl. slippage, cost basis per token incl. fee and fixed fees)."""
    fee, fixed = costs(s, sol_usd)
    px = price * (1 + float(s["a.s1_slip_pct"]) / 100)
    tokens = size * (1 - fee) / px
    return px, (size + fixed) / tokens


def sell_pnl(s, o, price):
    fee, fixed = costs(s, o["sol_usd"])
    size = float(o["size_usd"])
    tokens = (size + fixed) / float(o["entry_price"])
    out = tokens * price * (1 - float(s["a.s1_slip_pct"]) / 100) * (1 - fee) - fixed
    pnl = out - (size + fixed)
    return round(pnl, 2), round(100 * pnl / size, 2)


def no_chase(s, pass_price, now_price):
    """(skip reason | None, change %) for the +delay price check."""
    if not pass_price or not now_price:
        return f"no price at +{int(float(s['a.s1_delay_s']))}s", None
    chg = 100.0 * (now_price / pass_price - 1)
    if chg > float(s["a.s1_max_up_pct"]) + 1e-9:
        return f"no-chase: price up {chg:.1f}% at +{int(float(s['a.s1_delay_s']))}s", chg
    return None, chg


def exit_check(s, o, price, now):
    """(reason | None, peak) for an open S1 row. entry_price = paper cost basis; fill_price = simulated GMGN market fill."""
    e = float(o["entry_price"]); f = float(o["fill_price"] or e)
    peak = max(float(o["peak"] or e), price)
    age = now - float(o["filled_at"] or o["ts"])
    bs = float(s["a.s1_backstop_pct"] or 0)
    if bs > 0 and price <= f * (1 - bs / 100):
        return "backstop", peak
    if price <= e * (1 - float(s["a.s1_floor_pct"]) / 100):
        return "floor", peak
    if age >= float(s["a.s1_grace_s"]) and price <= e * (1 - float(s["a.s1_stop_pct"]) / 100):
        return "stop", peak
    gs = float(s["a.s1_gstop_pct"] or 0)
    if gs > 0 and age >= float(s["a.s1_gstop_delay_s"]) and price <= f * (1 - gs / 100):
        return "gstop", peak
    ts_ = float(s["a.s1_trail_start_pct"])
    if ts_ > 0 and peak >= e * (1 + ts_ / 100) and \
            price <= max(peak * (1 - float(s["a.s1_trail_pct"]) / 100), e * (1 + float(s["a.s1_trail_floor_pct"]) / 100)):
        return "trail", peak
    mh = float(s["a.s1_max_hold_min"])
    if mh > 0 and age >= mh * 60:
        return "maxhold", peak
    return None, peak


def day_net(db, night) -> float:
    r = db.one("SELECT COALESCE(SUM(pnl_usd),0) p FROM strat_a_s1_orders WHERE night=? AND status='closed'", (night,))
    return float((r or {}).get("p") or 0)


def pick_size(s, net):
    """(size | None, why). $75; $50 once tonight's paper net <= -$100; no buy once it is <= -$150."""
    kill = float(s["a.s1_max_loss_usd"] or 0)
    if kill > 0 and net <= -kill:
        return None, f"daily stop: A paper down ${-net:,.2f} today (limit -${kill:,.0f}, resets 8 AM CT)"
    step = float(s["a.s1_stepdown_loss_usd"] or 0)
    if step > 0 and net <= -step:
        return float(s["a.s1_stepdown_ticket_usd"]), None
    return float(s["a.s1_trade_usd"]), None


def exits_text(s) -> str:
    return (f"GMGN -{float(s['a.s1_backstop_pct']):g}% backstop from 0s (sim); -{float(s['a.s1_stop_pct']):g}% stop after "
            f"{float(s['a.s1_grace_s']):g}s + GMGN -{float(s['a.s1_gstop_pct']):g}% at {float(s['a.s1_gstop_delay_s']):g}s (sim); "
            f"-{float(s['a.s1_floor_pct']):g}% floor; trail at +{float(s['a.s1_trail_start_pct']):g}% sells "
            f"{float(s['a.s1_trail_pct']):g}% under the peak (floor +{float(s['a.s1_trail_floor_pct']):g}%); "
            f"sold after {float(s['a.s1_max_hold_min']):g} min; no buy-backs")


def entry_text(s) -> str:
    return (f"desk Scanner/Auditor/Analyst passes (any m5), liquidity ≥ ${float(s['a.s1_min_liq_usd']):,.0f}, "
            f"market cap ≤ ${float(s['a.s1_max_mc_usd']):,.0f}, bundles ≤ {float(s['a.s1_max_bundle_pct']):g}%; wait "
            f"{int(float(s['a.s1_delay_s']))}s, buy only if the price is not above the pass price")


def size_text(s) -> str:
    return (f"${float(s['a.s1_trade_usd']):g} paper, ${float(s['a.s1_stepdown_ticket_usd']):g} after a "
            f"-${float(s['a.s1_stepdown_loss_usd']):g} day, stops for the day at -${float(s['a.s1_max_loss_usd']):g} (8 AM CT reset)")


class StratAS1:
    name = "strat_a_s1"

    def __init__(self, ctx, log_files=True):
        self.c = ctx
        self.log = make_logger("strat_a_s1", log_files)
        ctx.db.c.executescript(SCHEMA)
        self.tasks: set = set()
        self.last_note = ""

    @property
    def s(self):
        return self.c.s

    def _log(self, *parts):
        self.log.info("\t".join([iso()] + [str(p) for p in parts]))

    def opens(self):
        return self.c.db.rows("SELECT * FROM strat_a_s1_orders WHERE status='open' ORDER BY id")

    async def push(self, text, mint=None):
        """Muted while A is PAPER and gmgn.notify_when_paper is false (also muted again in the notifier, D114)."""
        if not self.s["gmgn.notify_when_paper"]:
            return
        try:
            await self.c.notifier.push(text, None, kind="gmgn", mint=mint)
        except Exception as e:
            self.c.error("strat_a_s1", "push", str(e)[:200])

    # ---- entries
    def on_pass(self, mint, name, symbol, price, liq, mc=None, pair=None, wait=True):
        """Called by the executor for A's scanner passes while active(). Filters now, then checks the price after the
        delay in its own task (never blocks the executor or A2.0). Returns the row id or None."""
        try:
            return self._on_pass(mint, name, symbol, price, liq, mc, pair, wait)
        except Exception as e:
            self.c.error("strat_a_s1", "on_pass", f"{mint} {str(e)[:200]}")
            return None

    def _on_pass(self, mint, name, symbol, price, liq, mc, pair, wait):
        c, s = self.c, self.s
        if not active(s):
            return None
        if c.db.one("SELECT id FROM strat_a_s1_orders WHERE mint=? AND night=?", (mint, c.night)):
            return None                                                   # one try per coin per night: no buy-backs
        px = num(fields.get(pair, "priceUsd")) if pair else None
        price = px or num(price)
        liq = (num(fields.get(pair, "liquidity.usd")) if pair else None) or num(liq)
        mc = (num(fields.get(pair, "marketCap")) if pair else None) or num(mc)
        m5 = num(fields.get(pair, "priceChange.m5")) if pair else None
        bp = None
        try:
            import strat_a2
            bp = num((strat_a2.audit_of(c.db, mint) or {}).get("bundle_pct"))
        except Exception:
            bp = None
        why = None
        if price is None or price <= 0:
            why = "no price at the pass"
        elif (liq or 0) < float(s["a.s1_min_liq_usd"]):
            why = f"liquidity ${liq or 0:,.0f} < ${float(s['a.s1_min_liq_usd']):,.0f}"
        elif float(s["a.s1_max_mc_usd"] or 0) > 0 and (mc is None or mc > float(s["a.s1_max_mc_usd"])):
            why = f"market cap {'unknown' if mc is None else f'${mc:,.0f}'} > ${float(s['a.s1_max_mc_usd']):,.0f}"
        elif float(s["a.s1_max_bundle_pct"] or 0) > 0 and bp is not None and bp > float(s["a.s1_max_bundle_pct"]):
            why = f"rug filter: bundles hold {bp:.1f}% > {float(s['a.s1_max_bundle_pct']):g}%"
        if bp is None and float(s["a.s1_max_bundle_pct"] or 0) > 0 and why is None:
            self._log("rug-nodata", mint, name, "fail open: no bundles")
        now = c.clock()
        oid = c.db.x("INSERT INTO strat_a_s1_orders(ts,night,mode,mint,name,symbol,status,pass_price,liq,m5,mc,bundle_pct,why) "
                     "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (now, c.night, "PAPER", mint, name, symbol, "skipped" if why else "waiting", price, liq, m5, mc, bp,
                      why)).lastrowid
        if why:
            self._log("skip", mint, name, why)
            return oid
        self._log("wait", mint, name, f"#{oid}", f"pass={price:.6g}", f"liq={liq or 0:,.0f}", f"mc={mc or 0:,.0f}")
        if wait:
            t = asyncio.ensure_future(self._after_delay(oid))
            self.tasks.add(t); t.add_done_callback(self.tasks.discard)
        return oid

    async def _after_delay(self, oid):
        try:
            await asyncio.sleep(float(self.s["a.s1_delay_s"]))
            await self.check(oid)
        except Exception as e:
            self.c.error("strat_a_s1", "check", f"#{oid} {str(e)[:200]}")

    async def check(self, oid, pairs=None):
        """The +60s no-chase check and the paper buy."""
        c, s = self.c, self.s
        o = c.db.one("SELECT * FROM strat_a_s1_orders WHERE id=? AND status='waiting'", (oid,))
        if not o:
            return None
        from agents.scanner import pick_pair
        if pairs is None:
            pairs = await c.net.dex_tokens([o["mint"]])
        pair = pick_pair(pairs, o["mint"])
        now_px = num(fields.get(pair, "priceUsd")) if pair else None
        liq = num(fields.get(pair, "liquidity.usd")) if pair else None
        why, chg = no_chase(s, o["pass_price"], now_px)
        if why is None and liq is not None and liq <= 0:
            why = "liquidity pulled before the buy"
        if why is None and not active(s):
            why = "Strat A is not PAPER (S1 is paper only)"
        size = None
        if why is None:
            size, why = pick_size(s, day_net(c.db, c.night))
        if why:
            c.db.x("UPDATE strat_a_s1_orders SET status='skipped', why=?, check_price=?, chg_pct=? WHERE id=?",
                   (why, now_px, chg, oid))
            self._log("skip", o["mint"], o["name"], why)
            return {"status": "skipped", "reason": why}
        _paper_guard(s)                                                   # hard guard: PAPER only, never a real order
        sol_usd = None
        try:
            sol_usd = await c.gmgn.sol_usd() if getattr(c, "gmgn", None) is not None else None
        except Exception:
            sol_usd = None
        sol_usd = sol_usd or float(c.db.meta("a2_last_sol_usd", 0) or 0) or 70.0
        fill, basis = fill_buy(s, now_px, size, sol_usd)
        now = c.clock()
        c.db.x("UPDATE strat_a_s1_orders SET status='open', mode='PAPER', size_usd=?, sol_usd=?, check_price=?, chg_pct=?, "
               "fill_price=?, entry_price=?, filled_at=?, peak=?, last_price=?, liq=COALESCE(?,liq) WHERE id=?",
               (size, sol_usd, now_px, chg, fill, basis, now, now_px, now_px, liq, oid))
        self._log("buy", o["mint"], o["name"], f"#{oid}", f"${size:.2f}", f"pass={o['pass_price']:.6g}",
                  f"+{int(float(s['a.s1_delay_s']))}s={now_px:.6g} ({chg:+.1f}%)", f"basis={basis:.6g}")
        await self.push(f"{LABEL} bought {o['name']} · PAPER · {STRATEGY}\n${size:,.2f} @ ${now_px:.6g} "
                        f"({chg:+.1f}% vs the pass, {int(float(s['a.s1_delay_s']))}s later) · paper money, not real", mint=o["mint"])
        return {"status": "paper", "id": oid}

    # ---- exits
    async def loop(self):
        await self._resume()
        while True:
            t0 = time.time()
            try:
                n = await self.tick()
                net = day_net(self.c.db, self.c.night)
                self.last_note = (f"{'on' if active(self.s) else 'retired' if self.s['a.retired'] else 'off'} PAPER s1 open={n} waiting={len(self.tasks)} "
                                  f"day={net:+.2f} size=${pick_size(self.s, net)[0] or 0:g}")
                self.c.hb("strat_a_s1", self.last_note)
            except Exception as e:
                self.c.error("strat_a_s1", "tick", str(e)[:300])
                self.c.hb("strat_a_s1", f"error {type(e).__name__}")
            await asyncio.sleep(max(1.0, float(self.s["a.s1_poll_s"]) - (time.time() - t0)))

    async def _resume(self):
        """After a restart: waiting rows past their check time get checked now (late check = still no-chase vs the pass);
        rows far past it are skipped as stale."""
        c = self.c
        for o in c.db.rows("SELECT * FROM strat_a_s1_orders WHERE status='waiting'"):
            late = c.clock() - float(o["ts"]) - float(self.s["a.s1_delay_s"])
            if late > 120:
                c.db.x("UPDATE strat_a_s1_orders SET status='skipped', why=? WHERE id=?", ("restart: missed the +60s check", o["id"]))
                continue
            t = asyncio.ensure_future(self._after_delay_left(o["id"], max(0.0, -late)))
            self.tasks.add(t); t.add_done_callback(self.tasks.discard)

    async def _after_delay_left(self, oid, left):
        await asyncio.sleep(left)
        await self.check(oid)

    async def tick(self, pairs=None, now=None) -> int:
        rows = self.opens()
        if not rows:
            return 0
        from agents.scanner import pick_pair
        c, s = self.c, self.s
        now = c.clock() if now is None else now
        if pairs is None:
            pairs = await c.net.dex_tokens(sorted({r["mint"] for r in rows}))
        for o in rows:
            pair = pick_pair(pairs, o["mint"])
            price = num(fields.get(pair, "priceUsd")) if pair else None
            liq = num(fields.get(pair, "liquidity.usd")) if pair else None
            if liq is not None and liq <= 0:
                await self.close(o, "pulled", float(o["last_price"] or o["entry_price"]) * 0.05, now)
                continue
            if not price:
                if now - float(o["filled_at"] or o["ts"]) > 2 * 60 * max(1.0, float(s["a.s1_max_hold_min"])):
                    await self.close(o, "nodata", float(o["last_price"] or 0) * 0.5, now)
                continue
            reason, peak = exit_check(s, o, price, now)
            c.db.x("UPDATE strat_a_s1_orders SET peak=?, last_price=? WHERE id=?", (peak, price, o["id"]))
            if reason:
                await self.close(dict(o, peak=peak), reason, price, now)
        return len(self.opens())

    async def close(self, o, reason, price, now):
        s = self.s
        pnl, pct = sell_pnl(s, o, price)
        self.c.db.x("UPDATE strat_a_s1_orders SET status='closed', exit_reason=?, exit_price=?, pnl_usd=?, pct=?, closed_at=? "
                    "WHERE id=?", (reason, price, pnl, pct, now, o["id"]))
        hold = (now - float(o["filled_at"] or o["ts"])) / 60
        self._log("sell", o["mint"], o["name"], f"#{o['id']}", reason, f"price={price:.6g}", f"pnl={pnl:+.2f}", f"hold={hold:.1f}m")
        sign = "+" if pnl >= 0 else "-"
        await self.push(f"{LABEL} sold {o['name']} {sign}${abs(pnl):,.2f} ({pct:+.1f}%) ({REASONS.get(reason, reason)}) · PAPER\n"
                        f"held {hold:.1f} min · {STRATEGY} · paper money, not real", mint=o["mint"])


# ---- app views (publisher). Paper only, never real money.
def _row_view(s, o, now):
    st = o["status"]
    return {"id": o["id"], "source": "GMGN", "mode": "PAPER", "tag": "S1", "label": "PAPER · no-chase 60s",
            "mint": o["mint"], "name": o["name"], "symbol": o["symbol"], "open": st == "open",
            "sizeUsd": o["size_usd"], "entry": o["entry_price"], "entryPrice": o["entry_price"], "signal": o["pass_price"],
            "last": o["last_price"], "peak": o["peak"],
            "openedAt": iso(o["filled_at"] or o["ts"]), "closedAt": iso(o["closed_at"]) if o["closed_at"] else None,
            "exit": REASONS.get(o["exit_reason"] or "", o["exit_reason"]), "reason": REASONS.get(o["exit_reason"] or "", o["exit_reason"]),
            "pnlUsd": o["pnl_usd"] if st == "closed" else (sell_pnl(s, o, float(o["last_price"]))[0] if o["last_price"] else None),
            "pct": o["pct"] if st == "closed" else (sell_pnl(s, o, float(o["last_price"]))[1] if o["last_price"] else None),
            "exitReason": REASONS.get(o["exit_reason"] or "", o["exit_reason"]), "status": st,
            "exits": {"label": "no-chase 60s · A2.0 exits (paper)", "attached": True},
            "holdMin": round(((o["closed_at"] or now) - (o["filled_at"] or o["ts"])) / 60, 1)}


def rows_view(c, limit=40):
    """(open, closed) S1 rows shaped for trades.json paper side."""
    try:
        c.db.c.executescript(SCHEMA)
        now = c.clock()
        op = c.db.rows("SELECT * FROM strat_a_s1_orders WHERE status='open' ORDER BY id DESC")
        cl = c.db.rows("SELECT * FROM strat_a_s1_orders WHERE status='closed' ORDER BY closed_at DESC LIMIT ?", (limit,))
        return [_row_view(c.s, o, now) for o in op], [_row_view(c.s, o, now) for o in cl]
    except Exception:
        return [], []


def pipeline(c, limit=40) -> list:
    """S1's scanner steps per coin tonight, newest first (same shape as strat_a2.pipeline)."""
    s, db = c.s, c.db
    try:
        rows = db.rows("SELECT * FROM strat_a_s1_orders WHERE night=? ORDER BY id DESC LIMIT ?", (c.night, limit))
    except Exception:
        return []
    out = []
    d = int(float(s["a.s1_delay_s"]))
    for r in rows:
        mint = r["mint"]
        def last(sql):
            try:
                return db.one(sql, (c.night, mint, r["ts"] + 5))
            except Exception:
                return None
        sc = last("SELECT ts FROM scans WHERE night=? AND mint=? AND verdict='pass' AND ts<=? ORDER BY ts DESC LIMIT 1")
        au = last("SELECT ts, passed FROM audits WHERE night=? AND mint=? AND ts<=? ORDER BY ts DESC LIMIT 1")
        an = last("SELECT ts, score, passed FROM analyses WHERE night=? AND mint=? AND ts<=? ORDER BY ts DESC LIMIT 1")
        why = r["why"] or ""
        bought = r["status"] in ("open", "closed")
        waiting = r["status"] == "waiting"
        liqlim, mclim, bplim = float(s["a.s1_min_liq_usd"]), float(s["a.s1_max_mc_usd"]), float(s["a.s1_max_bundle_pct"])
        steps = [
            {"k": "Scanner", "ok": True, "at": iso(sc["ts"]) if sc else None},
            {"k": "Auditor", "ok": True if au is None else bool(au["passed"]), "at": iso(au["ts"]) if au else None},
            {"k": "Analyst", "ok": True if an is None else bool(an["passed"]), "at": iso(an["ts"]) if an else None,
             "v": f"score {an['score']}" if an and an.get("score") is not None else None},
            {"k": f"Liquidity ≥ ${liqlim / 1000:g}k", "ok": None if r["liq"] is None else r["liq"] >= liqlim,
             "v": None if r["liq"] is None else f"${r['liq']:,.0f}"},
            {"k": f"Market cap ≤ ${mclim / 1000:g}k", "ok": None if r["mc"] is None else r["mc"] <= mclim,
             "v": None if r["mc"] is None else f"${r['mc']:,.0f}"},
            {"k": f"Rug filter: bundles ≤ {bplim:g}%", "ok": None if r["bundle_pct"] is None else r["bundle_pct"] <= bplim,
             "v": "no data (not blocked)" if r["bundle_pct"] is None else f"{r['bundle_pct']:.1f}%"},
        ]
        if r["check_price"] is not None or r["chg_pct"] is not None or "no-chase" in why or bought or waiting:
            steps.append({"k": f"No-chase: price at +{d}s ≤ pass price",
                          "ok": None if waiting or r["chg_pct"] is None else r["chg_pct"] <= float(s["a.s1_max_up_pct"]) + 1e-9,
                          "v": "waiting" if waiting else (None if r["chg_pct"] is None else f"{r['chg_pct']:+.1f}%")})
        if "daily stop" in why:
            steps.append({"k": f"Paper day above -${float(s['a.s1_max_loss_usd']):g}", "ok": False})
        out.append({"mint": mint, "name": r["name"], "symbol": r["symbol"], "mode": "PAPER", "at": iso(r["ts"]),
                    "result": "bought" if bought else ("waiting" if waiting else "skipped"),
                    "reason": None if bought else ("waiting for the +%ds price check" % d if waiting else why), "steps": steps})
    return out


def card(c) -> dict:
    """trades.json / state: what A's tab shows about S1."""
    s = c.s
    net = 0.0
    try:
        net = day_net(c.db, c.night)
    except Exception:
        pass
    size, why = pick_size(s, net)
    return {"on": active(s), "strategy": STRATEGY, "entry": entry_text(s), "exits": exits_text(s), "sizing": size_text(s),
            "dayNetUsd": round(net, 2), "sizeUsd": size, "stopped": why, "paperNote": "Paper money only. Not real value."}
