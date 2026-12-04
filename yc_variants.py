"""DECISION 165 (owner t919ua0, Dec 4 2026): three extra Young Coin entry variants, PAPER ONLY, plus an in-engine control.

Owner directive: keep the original Young Coin (young_coin.py paper books + the $10 live side) unchanged as the control and run in
parallel on paper:
  YC Moderate        liquidity >= $25k, buy share >= 55%, flexible entry 3-8 min after migration, prior desk surge required.
  YC Aggressive      liquidity >= $20k, buy share >= 50%, flexible entry 2-10 min after migration, no surge required.
  YC Extended Window original liquidity / buy share (>= $30k, >= 60%), re-evaluated every 15 s from the original 5-minute signal
                     until 15 min after migration, so a coin that fails at first can qualify later (surge may arrive later too).
  YC Control         the original rules (5-minute signal, one evaluation, up to 180 s late, surge required) run by THIS engine,
                     so the variants compare against the original entry under exactly the same guards, fills and exits.
Everything except the entry is identical across the four and identical to young_coin.py: the safety flags (mint + freeze
revoked, top10 < 30% / bundles <= 10% / dev <= 5% when known), the constant-product fill read LAG_S after the signal with the
backtest slippage allowance and 1% + fixed SOL fee, the 4% fill guard, the tp12 / tp20 books (-40% stop confirmed 60 s, -60%
floor, 120 min max hold), max 3 open per book and the -$100 daily kill per book. The live side's pre-buy guards that need no
order are applied too (desk block list, DexScreener pair with liquidity > $0, DexScreener vs on-chain pool <= the desk's limit,
Jupiter sell-back >= desk.min_roundtrip_pct): a variant only "buys" what the live path would also let through.

Counting: one entry per coin per variant (both books open from that one entry). The headline is the tp12 book (the live exit)
counted in UNIQUE coins; tp20 is small print. Each position also carries a $10 result (same fill model at $10 plus the token
account rent of 0.00203928 SOL the live buys pay and never get back), so the owner sees realistic $10 numbers.

NO REAL ORDERS, BY CONSTRUCTION. PAPER_ONLY is a module constant; paper_guard() runs in __init__, the loop, every open and
every close. This file imports no trader, GMGN client, signing, key or secrets code and never touches ctx.gmgn or ctx.yc_live.
DECISION 167 (owner t920u): at the moment YC Aggressive's entry gate passes, handoff() passes the coin to ctx.yca_signal (the
separate LIVE module yc_aggressive_live.py, own guards, caps and orders). That is a sync notice; this file still places nothing.
Network reads only: Solana RPC getAccountInfo / getMultipleAccounts (batched, one call per tick for every watched pool),
GeckoTerminal 1m candles under this module's own budget (<= GECKO_RPM, never within GECKO_SPACING_S of Young Coin's own call,
cached CACHE_SHARE_S per pool, DexScreener m5 counts as the fallback), DexScreener /tokens and Jupiter lite-api quotes
(buy_guard.roundtrip, read-only) at a variant's buy moment only. Own tables yv_evals / yv_orders; nothing in the real P&L,
max-open, daily kill, balance or Strat tables reads or writes them.
"""
from __future__ import annotations
import asyncio, json, time
import poolprice as pp
import young_coin as Y
from ctx import iso, make_logger

PAPER_ONLY = True                 # hard-coded: there is no live path in this file
TICK_S = 15.0                     # owner: re-evaluate every 15 seconds
WATCH_S = 2.5                     # exit polling, as young_coin.py
RENT_SOL = 0.00203928             # token-account rent each live buy pays (seen on #487 / #488 / #490), not refunded on sell
GECKO_RPM = 4                     # this module's own GeckoTerminal budget (the desk-wide limit is ~20-30/min and already busy)
GECKO_SPACING_S = 3.0             # never right after Young Coin's own candle call
CACHE_SHARE_S = 60.0              # a buy share is reused this long per pool
FLAGS_TTL_S = 120.0
BAD_POOL_TTL_S = 60.0
GUARD_TTL_S = 30.0                # one dex / round-trip check serves every variant firing on the same coin
LOOKBACK_S = 15 * 60 + 120
VARIANTS = {
    "ctl": {"label": "YC Control", "min_liq": 30000.0, "share": 0.60, "start_s": 300, "end_s": 480, "base": "seen",
            "surge": True, "one_shot": True,
            "rule": "the original rules in this engine: 5 min after migration (up to 3 min late), surge seen, liquidity ≥ $30k, buy share ≥ 60%"},
    "mod": {"label": "YC Moderate", "min_liq": 25000.0, "share": 0.55, "start_s": 180, "end_s": 480, "base": "mig",
            "surge": True, "one_shot": False,
            "rule": "3–8 min after migration, surge seen, liquidity ≥ $25k, buy share ≥ 55%"},
    "agg": {"label": "YC Aggressive", "min_liq": 20000.0, "share": 0.50, "start_s": 120, "end_s": 600, "base": "mig",
            "surge": False, "one_shot": False, "max_open": 8,
            "rule": "2–10 min after migration, no surge needed, liquidity ≥ $20k, buy share ≥ 50%"},
    "ext": {"label": "YC Extended Window", "min_liq": 30000.0, "share": 0.60, "start_s": 300, "end_s": 900, "base": "seen",
            "end_base": "mig", "surge": True, "one_shot": False,
            "rule": "original gates (surge, liquidity ≥ $30k, buy share ≥ 60%) re-checked every 15 s from the 5-min signal until 15 min after migration"},
}
ORDER = ("ctl", "mod", "agg", "ext")


def max_open(c, v) -> int:
    """Per-variant paper cap, unique coins per book. Default 3 (the original book). YC Aggressive is 8 (DECISION 166,
    owner t918s3493). Hot-settable without a restart: db meta yv_max_open = {"agg": 10} overrides the default for that
    key only. Clamped 1–30. Live Young Coin and the other paper variants are unaffected."""
    n = int(VARIANTS[v].get("max_open") or Y.MAX_OPEN)
    try:
        raw = (c.db.meta("yv_max_open") or {}) if c is not None else {}
        if isinstance(raw, dict) and v in raw and raw[v] is not None:
            n = int(raw[v])
    except Exception:
        pass
    return max(1, min(30, n))


CATS = {"liq": "liquidity too low", "share": "buy share too low", "surge": "no desk surge yet", "pool": "pool unreadable / empty",
        "flags": "mint / freeze / holder flags", "data": "no buy-share data", "late": "not reached in time", "dex": "no DexScreener pair",
        "dexliq": "DexScreener liquidity $0", "dexgap": "DexScreener vs pool gap", "sellq": "sell-quote check", "block": "desk block list",
        "guard": "fill > 4% over signal", "books": "max open / daily kill", "error": "error"}
SCHEMA = """CREATE TABLE IF NOT EXISTS yv_evals(id INTEGER PRIMARY KEY, variant TEXT, mint TEXT, name TEXT, migrated_at REAL, first_ts REAL,
  last_ts REAL, n INTEGER DEFAULT 0, state TEXT, cat TEXT, reason TEXT, first_cat TEXT, cats TEXT, night TEXT, closed_ts REAL, detail TEXT,
  UNIQUE(variant, mint));
CREATE INDEX IF NOT EXISTS yv_evals_state ON yv_evals(variant, state);
CREATE TABLE IF NOT EXISTS yv_orders(id INTEGER PRIMARY KEY, ts REAL, night TEXT, variant TEXT, book TEXT, mint TEXT, name TEXT, status TEXT,
  size_usd REAL, tp_pct REAL, sol_usd REAL, sig_ts REAL, sig_px REAL, fill_ts REAL, fill_px REAL, mid_px REAL, basis_px REAL, tokens REAL,
  tokens10 REAL, basis10 REAL, liq REAL, impact_pct REAL, guard_pct REAL, age_s REAL, buy_share REAL, peak_px REAL, min_ret_pct REAL,
  under_since REAL, last_px REAL, last_ok REAL, exit_reason TEXT, exit_px REAL, pnl_usd REAL, pct REAL, pnl10 REAL, pct10 REAL,
  closed_at REAL, rug INTEGER DEFAULT 0, hold_s REAL, detail TEXT);
CREATE INDEX IF NOT EXISTS yv_orders_status ON yv_orders(status);
CREATE INDEX IF NOT EXISTS yv_orders_vm ON yv_orders(variant, mint);"""


class NotPaper(RuntimeError):
    pass


def paper_guard():
    if PAPER_ONLY is not True or Y.PAPER_ONLY is not True:
        raise NotPaper("Young Coin variants are PAPER only")


# ---------------------------------------------------------------- pure helpers (unit-tested)
def window(v, migrated_at, first_seen):
    """(start, end) epoch seconds of a variant's entry window for one coin."""
    V = VARIANTS[v]
    mig = float(migrated_at)
    seen = max(mig, float(first_seen or 0))
    start = (seen if V["base"] == "seen" else mig) + V["start_s"]
    if V.get("end_base") == "mig":
        end = mig + V["end_s"]
    elif V["one_shot"]:
        end = start + Y.LATE_S
    else:
        end = mig + V["end_s"]
    return max(start, seen), end


def gate(v, now, start, end, surged, liq, flags_why, share):
    """(cat, reason) of the first entry gate that fails for variant v, or (None, None) when every entry gate passes.
    liq None = pool unreadable; share None = no data yet. The caller handles 'not in the window'."""
    V = VARIANTS[v]
    if V["surge"] and not surged:
        return "surge", "no desk surge yet"
    if liq is None:
        return "pool", "pool unreadable"
    if liq < V["min_liq"]:
        return "liq", f"liquidity ${liq:,.0f} < ${V['min_liq']:,.0f}"
    if flags_why:
        return "flags", flags_why
    if share is None:
        return "data", "no buy-share data"
    if share < V["share"]:
        return "share", f"buy share {100 * share:.0f}% < {100 * V['share']:.0f}%"
    return None, None


def needs_share(v, surged, liq, flags_why):
    V = VARIANTS[v]
    return (surged or not V["surge"]) and liq is not None and liq >= V["min_liq"] and not flags_why


def dex_pool_diff_pct(dex_usd, pool_usd):
    try:
        d, p = float(dex_usd), float(pool_usd)
    except (TypeError, ValueError):
        return None
    if d <= 0 or p <= 0:
        return None
    return 100.0 * (p / d - 1.0)


def pnl_10(tokens10, cash10, sol_usd):
    """$10 result: cash back minus the $10 + the fixed buy fee + the unrefunded token-account rent."""
    return cash10 - (10.0 + Y.FIXED_SOL * sol_usd) - RENT_SOL * sol_usd


def stats(rows):
    """rows: closed yv_orders dicts of ONE variant and ONE book -> counts, win rate, nets ($100 and $10), profit factor at $10."""
    n = len(rows)
    p100 = [float(r.get("pnl_usd") or 0) for r in rows]
    p10 = [float(r.get("pnl10") or 0) for r in rows if r.get("pnl10") is not None]
    wins = sum(1 for p in p10 if p > 0) if len(p10) == n else sum(1 for p in p100 if p > 0)
    gw, gl = sum(p for p in p10 if p > 0), -sum(p for p in p10 if p < 0)
    pf = (round(gw / gl, 2) if gl > 0 else ("inf" if gw > 0 else None))
    return {"closed": n, "wins": wins, "winRate": round(100.0 * wins / n, 1) if n else None,
            "net100": round(sum(p100), 2), "net10": round(sum(p10), 2), "pf": pf,
            "rugs": sum(1 for r in rows if r.get("rug"))}


def scorecard(c) -> dict:
    """Read-only payload for the phone app (rides inside ypc.json as 'variants'). Never reads or writes real-order tables."""
    try:
        c.db.c.executescript(SCHEMA)
    except Exception:
        pass
    night = c.night
    out = {"v": 1, "paperOnly": True, "night": night, "rows": [],
           "note": ("Paper only, not real money. One buy per coin; the headline is the TP 12% book in unique coins, "
                    "shown at a realistic $10 ticket (fees + token-account rent). Today resets at 8 AM CT.")}
    for v in ORDER:
        V = VARIANTS[v]
        allc = c.db.rows("SELECT * FROM yv_orders WHERE variant=? AND book='tp12' AND status='closed'", (v,))
        a20 = c.db.rows("SELECT * FROM yv_orders WHERE variant=? AND book='tp20' AND status='closed'", (v,))
        today = [r for r in allc if r.get("night") == night]
        t20 = [r for r in a20 if r.get("night") == night]
        buys_all = (c.db.one("SELECT COUNT(DISTINCT mint) n FROM yv_orders WHERE variant=?", (v,)) or {}).get("n") or 0
        buys_today = (c.db.one("SELECT COUNT(DISTINCT mint) n FROM yv_orders WHERE variant=? AND night=?", (v, night)) or {}).get("n") or 0
        t0 = (c.db.one("SELECT MIN(first_ts) t FROM yv_evals", ()) or {}).get("t")
        days = round(max(0.0, (time.time() - float(t0)) / 86400.0), 2) if t0 else 0.0
        opened = (c.db.one("SELECT COUNT(DISTINCT mint) n FROM yv_orders WHERE variant=? AND status='open'", (v,)) or {}).get("n") or 0
        rej = c.db.rows("SELECT cat, COUNT(*) n FROM yv_evals WHERE variant=? AND state='rejected' AND night=? GROUP BY cat ORDER BY n DESC LIMIT 4",
                        (v, night))
        rej_all = c.db.rows("SELECT cat, COUNT(*) n FROM yv_evals WHERE variant=? AND state='rejected' GROUP BY cat ORDER BY n DESC LIMIT 6", (v,))
        watching = (c.db.one("SELECT COUNT(*) n FROM yv_evals WHERE variant=? AND state='watching' AND migrated_at>?",     # DECISION 167:
                             (v, time.time() - V["end_s"] - 60)) or {}).get("n") or 0                                   # expired rows never count
        st_t, st_a = stats(today), stats(allc)
        out["rows"].append({
            "key": v, "label": V["label"], "rule": V["rule"], "open": opened, "maxOpen": max_open(c, v), "watching": watching,
            "today": {**st_t, "buys": buys_today, "tp20net10": stats(t20)["net10"],
                      "rejects": [{"cat": r["cat"], "label": CATS.get(r["cat"], r["cat"]), "n": r["n"]} for r in rej]},
            "all": {**st_a, "buys": buys_all, "days": days, "perDay": round(buys_all / days, 1) if days >= 0.25 else None, "tp20net10": stats(a20)["net10"], "tp20net100": stats(a20)["net100"],
                    "rejects": [{"cat": r["cat"], "label": CATS.get(r["cat"], r["cat"]), "n": r["n"]} for r in rej_all]},
        })
    try:
        o = c.db.rows("SELECT mint, night, status, pnl_usd FROM ypc_orders WHERE book='tp12'")
        out["original"] = {"buysToday": len({r["mint"] for r in o if r["night"] == night}), "buysAll": len({r["mint"] for r in o}),
                           "net100Today": round(sum(float(r["pnl_usd"] or 0) for r in o if r["night"] == night and r["status"] == "closed"), 2)}
    except Exception:
        out["original"] = None
    return out


# ---------------------------------------------------------------- the engine
class YCVariants:
    name = "yc_variants"

    def __init__(self, ctx, log_files=True, reader=None):
        paper_guard()
        self.c = ctx
        self.log = make_logger("yc_variants", log_files)
        ctx.db.c.executescript(Y.SCHEMA)
        ctx.db.c.executescript(SCHEMA)
        self._reader = reader                     # young_coin.YoungCoin (its SOL price cache); never its hooks
        self.specs: dict = {}                     # mint -> pool spec
        self.bad: dict = {}                       # mint -> (ts, reason) pool unsupported / unreadable
        self.flags: dict = {}                     # mint -> (ts, verdict or None)
        self.shares: dict = {}                    # pool -> (ts, share, src)
        self.guards: dict = {}                    # mint -> (ts, reason or None, detail)
        self.gecko_stamps: list = []
        self.gecko_at = 0.0
        self.busy: set = set()                    # (variant, mint) buy tasks in flight
        self.tasks: set = set()
        self.counts = {"ticks": 0, "evals": 0, "buys": 0, "gecko": 0, "gecko_err": 0, "dex_share": 0, "rpc_err": 0}
        self.last_tick = 0.0
        self.last_watch = 0.0
        self.started = time.time()

    def _log(self, *parts):
        self.log.info("\t".join([iso()] + [str(p) for p in parts]))

    @property
    def reader(self):
        if self._reader is None:
            self._reader = getattr(self.c, "young_coin", None) or Y.YoungCoin(self.c, log_files=False)
        return self._reader

    async def sol_usd(self):
        return await self.reader.sol_usd()

    def off(self) -> bool:
        try:
            return bool(self.c.db.meta("yv_off", False))     # stop switch for the variants only (paper)
        except Exception:
            return False

    # ---- reads
    async def accounts(self, keys):
        out = {}
        for i in range(0, len(keys), 100):
            part = keys[i:i + 100]
            r = await self.c.net.rpc("getMultipleAccounts", [part, {"encoding": "base64", "commitment": "confirmed"}], timeout=8)
            v = (r or {}).get("value") if isinstance(r, dict) else None
            if v is None or len(v) != len(part):
                raise RuntimeError("getMultipleAccounts bad result")
            out.update({k: pp.b64(x) for k, x in zip(part, v)})
        return out

    async def resolve(self, mint, pool):
        spec = self.specs.get(mint)
        if spec:
            return spec
        b = self.bad.get(mint)
        if b and time.time() - b[0] < BAD_POOL_TTL_S:
            raise pp.Unsupported(b[1])
        try:
            if not pool:
                raise pp.Unsupported("no pool")
            acc = ((await self.c.net.rpc("getAccountInfo", [pool, {"encoding": "base64", "commitment": "confirmed"}], timeout=8)) or {}).get("value")
            if not acc:
                raise pp.Unsupported("pool account missing")
            spec = pp.describe(pool, acc["owner"], pp.b64(acc), mint)
            need = pp.needs_decimals(spec)
            if need:
                ms = ((await self.c.net.rpc("getMultipleAccounts", [need, {"encoding": "base64"}], timeout=8)) or {}).get("value") or []
                for m_, a in zip(need, ms):
                    spec["dec_a" if m_ == spec.get("mint_a") else "dec_b"] = pp.mint_decimals(pp.b64(a) if a else None)
            if spec["kind"] != "pump_curve":
                spec["dec_mint"] = spec.get("dec_a") if spec["a_is_mint"] else spec.get("dec_b")
            if spec["kind"] != "pumpswap" or spec["quote"] != Y.WSOL:
                raise pp.Unsupported(f"pool kind {spec['kind']}")
        except pp.Unsupported as e:
            self.bad[mint] = (time.time(), str(e))
            raise
        self.specs[mint] = spec
        return spec

    async def gecko_share(self, pool, migrated_at, now):
        """Buy share from GeckoTerminal 1m candles under this module's budget; None when the budget is used or the call fails."""
        now_ = time.time()
        self.gecko_stamps[:] = [t for t in self.gecko_stamps if now_ - t < 60]
        yc_at = float(getattr(self.reader, "gecko_at", 0.0) or 0.0)
        if len(self.gecko_stamps) >= GECKO_RPM or now_ - yc_at < GECKO_SPACING_S or now_ - self.gecko_at < GECKO_SPACING_S:
            return None
        self.gecko_stamps.append(now_)
        self.gecko_at = now_
        self.counts["gecko"] += 1
        try:
            r = await asyncio.wait_for(self.c.net.http.get(Y.GECKO.format(pool=pool), params={"aggregate": 1, "limit": 30, "currency": "usd", "token": "base"},
                                                           headers={"Accept": "application/json"}, timeout=12), 14)
            if r.status_code != 200:
                raise RuntimeError(f"gecko {r.status_code}")
            bars = sorted(r.json()["data"]["attributes"]["ohlcv_list"])
            return Y.buy_share(bars, float(migrated_at), now)
        except Exception as e:
            self.counts["gecko_err"] += 1
            self._log("gecko", pool, type(e).__name__, str(e)[:60])
            return None

    async def dex_shares(self, mints):
        """Fallback buy share: DexScreener m5 buy / (buy + sell) counts, one batched call (<= 30 mints)."""
        from agents.scanner import pick_pair
        import fields
        out = {}
        if not mints:
            return out
        try:
            pairs = await self.c.net.dex_tokens(list(mints)[:30])
        except Exception as e:
            self._log("dex share", type(e).__name__)
            return out
        for m in mints:
            p = pick_pair(pairs, m)
            b, s_ = (Y.num(fields.get(p, "txns.m5.buys")), Y.num(fields.get(p, "txns.m5.sells"))) if p else (None, None)
            if b is not None and s_ is not None and b + s_ >= 5:
                out[m] = b / (b + s_)
        self.counts["dex_share"] += 1
        return out

    def audit_flags(self, mint, row, mint_bytes):
        t10, bund, dev, afail = self.reader.audit_info(mint)
        t10 = t10 if t10 is not None else Y.num(row.get("top10"))
        mrev, frev = Y.authorities_revoked(mint_bytes)
        return Y.flags_verdict(t10, bund, dev, mrev, frev, afail), {"top10": t10, "bundle": bund, "dev": dev}

    # ---- evaluation state
    def ev(self, v, mint):
        return self.c.db.one("SELECT * FROM yv_evals WHERE variant=? AND mint=?", (v, mint))

    def ensure_ev(self, v, r, now):
        e = self.ev(v, r["mint"])
        if e is None:
            self.c.db.x("INSERT OR IGNORE INTO yv_evals(variant,mint,name,migrated_at,first_ts,last_ts,n,state,cat,reason,first_cat,cats,detail)"
                 " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (v, r["mint"], r.get("name"), r.get("migrated_at"), now, now, 0, "watching", None, None, None, "{}", None))
            e = self.ev(v, r["mint"])
        return e

    def note(self, v, r, now, cat, reason, final=False, detail=None):
        """Record one evaluation result for (variant, coin): last reason, first reason and counts per reason; final closes the row."""
        db = self.c.db
        e = self.ensure_ev(v, r, now)
        if e["state"] != "watching":
            return
        cats = json.loads(e["cats"] or "{}")
        if cat:
            cats[cat] = cats.get(cat, 0) + 1
        state = "rejected" if final else "watching"
        db.x("UPDATE yv_evals SET last_ts=?, n=n+1, state=?, cat=COALESCE(?,cat), reason=COALESCE(?,reason), first_cat=COALESCE(first_cat,?),"
             " cats=?, night=?, closed_ts=?, detail=COALESCE(?,detail) WHERE id=?",
             (now, state, cat, reason, cat, json.dumps(cats), self.c.night if final else None, now if final else None,
              json.dumps(detail, default=str) if detail else None, e["id"]))
        self.counts["evals"] += 1
        if final:
            self._log("rejected", v, r["mint"], r.get("name"), cat or e["cat"], reason or e["reason"])

    def mark_bought(self, v, r, now, detail):
        mint = r["mint"]
        self.ensure_ev(v, r, now)
        self.c.db.x("UPDATE yv_evals SET state='bought', last_ts=?, closed_ts=?, night=?, cat=NULL, reason='bought', detail=? WHERE variant=? AND mint=?",
                    (now, now, self.c.night, json.dumps(detail, default=str), v, mint))

    def candidates(self, now):
        return self.c.db.rows(
            "SELECT c.mint,c.name,c.symbol,c.pool,c.pool_label,c.migrated_at,c.first_seen,c.top10,"
            "(SELECT MIN(s.ts) FROM surges s WHERE s.mint=c.mint) surge_ts FROM coins c "
            "WHERE c.migrated_at BETWEEN ? AND ? AND c.pool_label LIKE '%pump%'", (now - LOOKBACK_S, now - 60))

    # ---- one 15 s tick
    async def tick(self):
        paper_guard()
        c, db = self.c, self.c.db
        now = time.time()
        self.counts["ticks"] += 1
        work = []                                                  # (row, [variants in window and still watching])
        for r in self.candidates(now):
            r = dict(r)
            vs = []
            for v in ORDER:
                start, end = window(v, r["migrated_at"], r["first_seen"])
                e = self.ev(v, r["mint"])
                if e is not None and e["state"] != "watching":
                    continue
                if (v, r["mint"]) in self.busy:
                    continue
                if now > end:
                    if e is None:                                  # never reached inside its window (first seen late)
                        if end > self.started + 2 * TICK_S:        # a window that closed while the desk was down is not counted
                            self.note(v, r, now, "late", "window passed before a check", final=True)
                    else:
                        self.note(v, r, now, None, None, final=True)
                    continue
                if now < start:
                    continue
                vs.append(v)
            if vs:
                work.append((r, vs))
        # forget pools no longer in any window
        live = {r["mint"] for r, _ in work} | {m for _, m in self.busy} | {
            x["mint"] for x in db.rows("SELECT DISTINCT mint FROM yv_orders WHERE status='open'")}
        for d in (self.specs, self.flags, self.bad):
            for m in [m for m in d if m not in live]:
                if d is self.bad and now - d[m][0] < BAD_POOL_TTL_S:
                    continue
                d.pop(m, None)
        if not work:
            return
        sol = await self.sol_usd()
        if not sol:
            for r, vs in work:
                for v in vs:
                    self.note(v, r, now, "error", "no SOL price")
            return
        specs = {}
        for r, vs in work:
            try:
                specs[r["mint"]] = await self.resolve(r["mint"], r.get("pool"))
            except pp.Unsupported as e:
                for v in vs:
                    self.note(v, r, now, "pool", f"pool: {e}", final=VARIANTS[v]["one_shot"])
            except Exception as e:
                self.counts["rpc_err"] += 1
                for v in vs:
                    self.note(v, r, now, "error", f"pool read {type(e).__name__}")
        keys = []
        for r, _ in work:
            sp = specs.get(r["mint"])
            if not sp:
                continue
            keys += [k for k in sp["accounts"] if k not in keys]
            f = self.flags.get(r["mint"])
            if f is None or now - f[0] > FLAGS_TTL_S:
                keys.append(r["mint"])
        try:
            data = await self.accounts(keys) if keys else {}
        except Exception as e:
            self.counts["rpc_err"] += 1
            self._log("tick rpc", type(e).__name__, str(e)[:80])
            return
        now = time.time()
        rows = []
        for r, vs in work:
            m = r["mint"]
            sp = specs.get(m)
            if not sp:
                continue
            liq = px = None
            pool_err = None
            try:
                px, rq = Y.read_reserves(sp, [data.get(k) for k in sp["accounts"]])
                liq = 2 * rq * sol
            except pp.Unsupported as e:
                pool_err = f"pool: {e}"
            if m in data:
                why, info = self.audit_flags(m, r, data.get(m))
                self.flags[m] = (now, why, info)
            fw = (self.flags.get(m) or (0, None, {}))[1]
            surged = r.get("surge_ts") is not None and float(r["surge_ts"]) <= now
            rows.append((r, vs, sp, px, liq, pool_err, fw, surged))
        # buy shares only where some variant needs one (budgeted Gecko, then one batched DexScreener call)
        want = {}
        for r, vs, sp, px, liq, pool_err, fw, surged in rows:
            if any(needs_share(v, surged, liq, fw) for v in vs):
                want[r["mint"]] = (sp["pool"], r["migrated_at"])
        shares = {}
        miss = []
        for m, (pool, mig) in want.items():
            s0 = self.shares.get(pool)
            if s0 and now - s0[0] < CACHE_SHARE_S:
                shares[m] = (s0[1], s0[2]); continue
            sh = await self.gecko_share(pool, mig, time.time())
            if sh is not None:
                self.shares[pool] = (time.time(), sh, "gecko"); shares[m] = (sh, "gecko")
            else:
                miss.append(m)
        if miss:
            got = await self.dex_shares(miss)
            for m in miss:
                if m in got:
                    self.shares[want[m][0]] = (time.time(), got[m], "dex_m5_counts"); shares[m] = (got[m], "dex_m5_counts")
        for k in [k for k, x in self.shares.items() if now - x[0] > 600]:
            self.shares.pop(k, None)
        # per variant verdicts
        for r, vs, sp, px, liq, pool_err, fw, surged in rows:
            m = r["mint"]
            sh, src = shares.get(m, (None, None))
            fire = []
            for v in vs:
                if pool_err:
                    cat, why = "pool", pool_err
                else:
                    cat, why = gate(v, now, *window(v, r["migrated_at"], r["first_seen"]), surged, liq, fw, sh)
                if cat:
                    self.note(v, r, now, cat, why, final=VARIANTS[v]["one_shot"] and cat != "surge",   # the control waits for a surge until its end
                              detail={"liq": round(liq) if liq else liq, "share": sh, "src": src, "age_s": round(now - float(r["migrated_at"]))})
                else:
                    fire.append(v)
            if fire:
                for v in fire:
                    self.busy.add((v, m))
                kw = {"liq": liq, "px": px, "sol": sol, "share": sh, "src": src, "flags": (self.flags.get(m) or (0, None, {}))[2]}
                if "agg" in fire:
                    self.handoff(r, now, px * sol, liq, kw)
                t = asyncio.create_task(self.buy(r, fire, sp, kw), name=f"yv_{m[:6]}")
                self.tasks.add(t)
                t.add_done_callback(lambda _t, m=m, fire=tuple(fire): (self.tasks.discard(_t), [self.busy.discard((v, m)) for v in fire]))

    # ---- DECISION 167: hand-off of a YC Aggressive gate pass to the separate live module (yc_aggressive_live.py)
    def handoff(self, r, sig_ts, sig_px_usd, liq, kw):
        """Sync notice only: ctx.yca_signal (set by main.py) gets the coin and starts its own task with its own guards and caps.
        This engine places nothing, waits for nothing and never reads the result; a missing or failing hook changes nothing here."""
        hook = getattr(self.c, "yca_signal", None)
        if hook is None:
            return
        try:
            hook(dict(r), sig_ts, sig_px_usd, liq, {"buy_share": kw.get("share"), "share_src": kw.get("src"), **(kw.get("flags") or {})})
        except Exception as e:
            self._log("handoff", r.get("mint"), type(e).__name__, str(e)[:80])

    # ---- the paper buy (live-side pre-buy guards, then the young_coin.py fill)
    def books_blocked(self, v, book):
        db, n = self.c.db, self.c.night
        if db.one("SELECT COUNT(*) n FROM yv_orders WHERE variant=? AND book=? AND status='open'", (v, book))["n"] >= max_open(self.c, v):
            return "max open"
        net = db.one("SELECT COALESCE(SUM(pnl_usd),0) p FROM yv_orders WHERE variant=? AND book=? AND night=? AND status='closed'", (v, book, n))["p"]
        if float(net) <= -Y.KILL_USD:
            return f"daily kill (${net:.2f})"
        return None

    async def live_guards(self, r, px_usd, sol):
        """The live pre-buy checks that need no order: block list, DexScreener pair + liquidity, DexScreener vs pool, Jupiter sell-back.
        (cat, reason) or (None, detail). Shared by every variant firing on the coin within GUARD_TTL_S."""
        m = r["mint"]
        g = self.guards.get(m)
        if g and time.time() - g[0] < GUARD_TTL_S:
            return g[1], g[2]
        import buy_guard as bg
        from agents.scanner import pick_pair
        import fields
        s = self.c.s
        res = (None, {})
        why = bg.block_reason(self.c.db, s, m)
        if why:
            res = ("block", why)
        else:
            pair = None
            try:
                pair = pick_pair(await self.c.net.dex_tokens([m]), m)
            except Exception as e:
                self._log("dex", m, type(e).__name__)
            if not pair:
                res = ("dex", "no DexScreener pair yet")
            else:
                dliq = Y.num(fields.get(pair, "liquidity.usd"))
                dpx = Y.num(fields.get(pair, "priceUsd"))
                why = bg.block_reason(self.c.db, s, m, pair=pair)
                try:
                    lim = float(s["gmgn.max_dex_pool_diff_pct"] or 0)
                except Exception:
                    lim = 30.0
                diff = dex_pool_diff_pct(dpx, px_usd)
                if why:
                    res = ("block", why)
                elif dliq is not None and dliq <= 0:
                    res = ("dexliq", "DexScreener liquidity $0 (pool drained)")
                elif lim > 0 and diff is not None and abs(diff) > lim:
                    res = ("dexgap", f"DexScreener is {abs(diff):.0f}% off the on-chain pool price (dex={dpx:.6g}, pool={px_usd:.6g})")
                else:
                    rt_min = bg.min_roundtrip_pct(s)
                    rt = await bg.roundtrip(m, int(10.0 / sol * 1e9), rt_min, bg.roundtrip_timeout_s(s))
                    why = bg.skip_reason(rt)
                    if why:
                        res = ("sellq", why)
                    else:
                        res = (None, {"dexPx": dpx, "dexLiq": dliq, "dexDiffPct": round(diff, 2) if diff is not None else None,
                                      "roundTrip": {k: rt.get(k) for k in ("status", "pct", "min")}})
        self.guards[m] = (time.time(), res[0], res[1])
        if len(self.guards) > 300:
            for k in sorted(self.guards, key=lambda k: self.guards[k][0])[:100]:
                self.guards.pop(k, None)
        return res

    async def buy(self, r, variants, spec, kw):
        paper_guard()
        m = r["mint"]
        try:
            now = time.time()
            todo = []
            for v in variants:
                open_b = [b for b in Y.BOOKS if not self.books_blocked(v, b)]
                if not open_b:
                    self.note(v, r, now, "books", "books blocked (max open / daily kill)", final=VARIANTS[v]["one_shot"])
                else:
                    todo.append((v, open_b))
            if not todo:
                return
            sig_ts = time.time()
            sol = kw["sol"]
            sig_px = kw["px"] * sol
            cat, info = await self.live_guards(r, sig_px, sol)
            if cat:
                for v, _ in todo:
                    self.note(v, r, time.time(), cat, info, final=VARIANTS[v]["one_shot"])
                return
            wait = sig_ts + Y.LAG_S - time.time()
            if wait > 0:
                await asyncio.sleep(wait)
            fill_ts = time.time()
            datas = await self.accounts(spec["accounts"])
            price1, rq1 = Y.read_reserves(spec, [datas.get(k) for k in spec["accounts"]])
            sol = await self.sol_usd() or sol
            liq1 = 2 * rq1 * sol
            f = Y.buy_fill(price1, rq1, sol, Y.SIZE_USD, liq1)
            f10 = Y.buy_fill(price1, rq1, sol, 10.0, liq1)
            gpct = 100 * (f["fill"] / sig_px - 1)
            if gpct > Y.GUARD_PCT:
                for v, _ in todo:
                    self.note(v, r, time.time(), "guard", f"guard: fill {gpct:+.1f}% vs signal", final=VARIANTS[v]["one_shot"])
                return
            age = fill_ts - float(r["migrated_at"])
            det = {**(info or {}), "share": kw.get("share"), "shareSrc": kw.get("src"), "liqSig": round(kw["liq"]), "liqFill": round(liq1),
                   "lagS": round(fill_ts - sig_ts, 1), "flags": kw.get("flags"), "surged": r.get("surge_ts") is not None}
            for v, books in todo:
                books = [b for b in books if not self.books_blocked(v, b)]      # re-checked at the fill, as young_coin.py does
                if not books:
                    self.note(v, r, time.time(), "books", "books blocked (max open / daily kill)", final=VARIANTS[v]["one_shot"])
                    continue
                for book in books:
                    self.open(v, book, r, sol, sig_ts, sig_px, fill_ts, f, f10, liq1, gpct, age, kw.get("share"), det)
                self.mark_bought(v, r, fill_ts, {**det, "books": books})
                self.counts["buys"] += 1
                self._log("paper_buy", v, m, r.get("name"), "+".join(books), f"age={age:.0f}s", f"liq={liq1:,.0f}", f"share={kw.get('share')}",
                          f"fill_vs_sig={gpct:+.2f}%")
        except Exception as e:
            self.counts["rpc_err"] += 1
            self.c.error("yc_variants", "buy", f"{m} {type(e).__name__} {str(e)[:160]}")
            for v in variants:
                self.note(v, r, time.time(), "error", f"error {type(e).__name__}", final=VARIANTS[v]["one_shot"])

    def open(self, v, book, r, sol, sig_ts, sig_px, fill_ts, f, f10, liq, gpct, age, share, det):
        paper_guard()
        self.c.db.x(
            "INSERT INTO yv_orders(ts,night,variant,book,mint,name,status,size_usd,tp_pct,sol_usd,sig_ts,sig_px,fill_ts,fill_px,mid_px,basis_px,tokens,"
            "tokens10,basis10,liq,impact_pct,guard_pct,age_s,buy_share,peak_px,min_ret_pct,last_px,last_ok,detail) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (fill_ts, self.c.night, v, book, r["mint"], r.get("name"), "open", Y.SIZE_USD, Y.BOOKS[book], sol, sig_ts, sig_px, fill_ts, f["fill"],
             f["mid"], f["basis"], f["tokens"], f10["tokens"], f10["basis"], liq, f["impact_pct"], gpct, age, share, f["mid"], 0.0, f["mid"], fill_ts,
             json.dumps(det, default=str)))

    # ---- exits (young_coin.py rules, one batched read for every open pool)
    async def watch_once(self):
        db = self.c.db
        opens = db.rows("SELECT * FROM yv_orders WHERE status='open' ORDER BY id")
        if not opens:
            return
        sol = await self.sol_usd()
        keys, specs = [], {}
        for m in sorted({o["mint"] for o in opens}):
            sp = self.specs.get(m)
            if sp is None:
                row = db.one("SELECT pool FROM coins WHERE mint=?", (m,)) or {}
                try:
                    sp = await self.resolve(m, row.get("pool"))
                except Exception:
                    sp = None
            if sp:
                specs[m] = sp
                keys += [k for k in sp["accounts"] if k not in keys]
        data = {}
        try:
            data = await self.accounts(keys) if keys else {}
        except Exception as e:
            self.counts["rpc_err"] += 1
            self._log("watch rpc", type(e).__name__)
        now = time.time()
        for o in opens:
            sp = specs.get(o["mint"])
            px = rq = None
            if sp and data and sol:
                try:
                    px, rq = Y.read_reserves(sp, [data.get(k) for k in sp["accounts"]])
                except Exception as e:
                    self._log("watch read", o["mint"], type(e).__name__, str(e)[:60])
            if px is None:
                if now - float(o["last_ok"] or o["fill_ts"]) > 600:
                    self.close(o, float(o["last_px"] or o["mid_px"]), "nodata", now, sol or o["sol_usd"], None, None)
                continue
            usd = px * sol
            ret = usd / float(o["basis_px"]) - 1
            peak = max(float(o["peak_px"] or usd), usd)
            minret = min(float(o["min_ret_pct"] or 0), 100 * ret)
            why, under = Y.exit_check(o, usd, now, float(o["tp_pct"]))
            if why:
                self.close(o, usd, why, now, sol, px, rq, liq=2 * rq * sol, minret=minret, peak=peak)
                continue
            if under != o["under_since"] or now - float(o["last_ok"] or 0) > 15:
                db.x("UPDATE yv_orders SET peak_px=?,min_ret_pct=?,under_since=?,last_px=?,last_ok=? WHERE id=?", (peak, minret, under, usd, now, o["id"]))

    def close(self, o, usd, why, now, sol, px, rq, liq=None, minret=None, peak=None):
        paper_guard()
        size = float(o["size_usd"])
        fixed = Y.FIXED_SOL * float(o["sol_usd"])
        liq = liq or float(o["liq"])
        if px is not None and rq is not None:
            cash = Y.sell_value(float(o["tokens"]), px, rq, sol, liq, why)
            cash10 = Y.sell_value(float(o["tokens10"] or 0), px, rq, sol, liq, why)
        else:
            cash = float(o["tokens"]) * usd * 0.9
            cash10 = float(o["tokens10"] or 0) * usd * 0.9
        pnl = cash - (size + fixed)
        p10 = pnl_10(o["tokens10"], cash10, float(o["sol_usd"]))
        minret = float(o["min_ret_pct"] or 0) if minret is None else minret
        rug = 1 if (minret <= -Y.FLOOR or why == "floor") else 0
        self.c.db.x("UPDATE yv_orders SET status='closed',exit_reason=?,exit_px=?,pnl_usd=?,pct=?,pnl10=?,pct10=?,closed_at=?,rug=?,min_ret_pct=?,"
                    "peak_px=?,hold_s=?,last_px=?,under_since=NULL WHERE id=? AND status='open'",
                    (why, usd, round(pnl, 4), round(100 * pnl / size, 3), round(p10, 4), round(10 * p10, 3), now, rug, minret,
                     peak or o["peak_px"], now - float(o["fill_ts"]), usd, o["id"]))
        self._log("closed", o["variant"], o["book"], o["mint"], o["name"], why, f"pnl100={pnl:+.2f}", f"pnl10={p10:+.2f}",
                  f"hold={now - float(o['fill_ts']):.0f}s")

    async def loop(self):
        paper_guard()
        self._log("start", "PAPER variants", ",".join(VARIANTS[v]["label"] for v in ORDER))
        while True:
            try:
                now = time.time()
                if not self.off() and now - self.last_tick >= TICK_S:
                    self.last_tick = now
                    await self.tick()
                if time.time() - self.last_watch >= WATCH_S:
                    self.last_watch = time.time()
                    await self.watch_once()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.c.error("yc_variants", "loop", f"{type(e).__name__} {str(e)[:160]}")
            await asyncio.sleep(1.0)
