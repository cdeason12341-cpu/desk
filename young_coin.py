"""DECISION 135 (owner-chat t736u, Dec 2 2026): 'Young Coin (paper)', the delayed graduation play, PAPER ONLY.
DECISION 156 (owner t881u / t881s3216, Dec 3 2026): Young Coin now ALSO trades LIVE at TP12, $10 a ticket. The live side is NOT in this
file: at the signal moment this module hands the coin to ctx.yc_live (young_coin_live.py), which buys through the desk's normal
Wide Dip / Hot Dip path. Everything below (the tp12 / tp20 paper books) stays paper-only and keeps running for comparison.

Research: stopbt/T735_NOTES.md. Entry ~5 min after a pump.fun -> PumpSwap migration, a desk surge already seen for the mint,
pool liquidity >= $30k, buy-volume share since migration >= 60% (GeckoTerminal 1m candles), safe flags (mint + freeze authority
revoked on-chain; top10 < 30%, bundles <= 10%, dev <= 5% when the Scanner / Auditor know them; unknown = pass, logged).
Two paper books fill from ONE real entry: tp12 (TP +12%) and tp20 (TP +20%), both with stop -40% confirmed 60 s, floor -60%,
max hold 120 min. $100 per book, max 3 open per book, one entry per coin, daily kill -$100 per book (8 AM CT night).

NO REAL ORDERS, BY CONSTRUCTION. This module imports no trader, no GMGN client, no signing / key / secrets code and makes no
GMGN call of any kind; its only network calls are read-only: Solana RPC reads (getAccountInfo / getMultipleAccounts), the
GeckoTerminal candle read and Jupiter's public SOL price. PAPER_ONLY is a module constant (not a setting), nothing here reads
a setting that could change it, and every position goes through paper_guard(). Own tables (ypc_evals, ypc_orders): nothing in
the real P&L, max-open, daily-kill, balance or Strat tables reads or writes them.
Paper fills: the pool's on-chain reserves are read when the signal fires and again LAG_S later; the fill is the constant-product
quote against the later reserves (real price impact) + the desk's fee model (1% + fixed SOL fee) + the same slippage allowance
the backtest used. A fill more than GUARD_PCT above the signal price is skipped ('guard').
"""
from __future__ import annotations
import asyncio, json, math, sqlite3, struct, sys, time
import poolprice as pp
from ctx import iso, make_logger

PAPER_ONLY = True                 # hard-coded: there is no live path in this file
LABEL = "Young Coin"                # DECISION 156: headline label (the paper book milestones say "paper book")
MIN_LIQ_USD = 30000.0
MIN_BUY_SHARE = 0.60
TOP10_MAX, BUNDLE_MAX, DEV_MAX = 30.0, 10.0, 5.0
DELAY_S = 300                      # signal = migration (or first_seen if later) + 5 min
PRE_S = 75                         # flags / candles are prepared this long before the signal
LATE_S = 180                       # a signal found more than this late is skipped
LAG_S = 10.0                       # signal -> fill (DECISION 134 target 2-15 s)
LAG_PROBES = (5, 15, 30)           # extra pool reads logged for lag sensitivity
GUARD_PCT = 4.0
SIZE_USD = 100.0
KILL_USD = 100.0
MAX_OPEN = 3
FEE, FIXED_SOL = 0.01, 0.0012      # the backtest / paper fee model
SL, SL_CONF_S, FLOOR, HOLD_S = 40.0, 60.0, 60.0, 120 * 60
BOOKS = {"tp12": 12.0, "tp20": 20.0}
POLL_S = 2.5
SCAN_S = 2.0
GECKO_GAP_S = 3.0
GECKO = "https://api.geckoterminal.com/api/v2/networks/solana/pools/{pool}/ohlcv/minute"
JUP_SOL = "https://lite-api.jup.ag/price/v3"
WSOL = pp.WSOL
PASS_BAR = {"trades": 100, "win_rate": 75.0, "worst_day": -100.0, "rug_pct": 3.0}
SCHEMA = """CREATE TABLE IF NOT EXISTS ypc_evals(id INTEGER PRIMARY KEY, ts REAL, mint TEXT UNIQUE, name TEXT, decision_ts REAL, sig_ts REAL,
  result TEXT, reason TEXT, liq REAL, sig_px REAL, buy_share REAL, top10 REAL, bundle_pct REAL, dev_pct REAL, flags_known INTEGER, detail TEXT);
CREATE TABLE IF NOT EXISTS ypc_orders(id INTEGER PRIMARY KEY, ts REAL, night TEXT, book TEXT, mint TEXT, name TEXT, status TEXT,
  size_usd REAL, tp_pct REAL, sol_usd REAL, sig_ts REAL, sig_px REAL, fill_ts REAL, fill_px REAL, mid_px REAL, basis_px REAL, tokens REAL,
  liq REAL, impact_pct REAL, guard_pct REAL, lag_json TEXT, peak_px REAL, min_ret_pct REAL, under_since REAL, last_px REAL, last_ok REAL,
  exit_reason TEXT, exit_px REAL, pnl_usd REAL, pct REAL, closed_at REAL, rug INTEGER DEFAULT 0, hold_s REAL);
CREATE INDEX IF NOT EXISTS ypc_orders_status ON ypc_orders(status);"""


class NotPaper(RuntimeError):
    pass


def paper_guard():
    if PAPER_ONLY is not True:
        raise NotPaper("Young Coin is PAPER only")


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- pure helpers (unit-tested)
def slips(liq):
    f = min(1.0, 30000.0 / max(liq, 1.0))
    return 0.005 + 0.009 * f, 0.010 + 0.024 * f, 0.006 + 0.013 * f      # in, stop, tp (the backtest's allowances)


def read_reserves(spec, datas):
    """(price in SOL per token, quote reserve in SOL) from this poll's account bytes. PumpSwap, SOL-quoted only."""
    if spec.get("kind") != "pumpswap" or spec.get("quote") != WSOL:
        raise pp.Unsupported(f"pool kind {spec.get('kind')}/{(spec.get('quote') or '')[:4]}")
    price = pp.price_in_quote(spec, datas)
    pool = datas[0]
    ra, rb = pp.token_amount(datas[1]), pp.token_amount(datas[2])
    if ra is None or rb is None:
        raise pp.Unsupported("vault missing")
    q = rb if spec["a_is_mint"] else ra
    if len(pool) >= 253:
        q += struct.unpack_from("<q", pool, 245)[0]
    return price, q / 1e9


def buy_fill(price_sol, rq_sol, sol_usd, size, liq):
    """Constant-product buy of `size` USD. Returns dict(mid, fill, tokens, basis, impact_pct) in USD per token."""
    s_in, _, _ = slips(liq)
    mid = price_sol * sol_usd
    rq = rq_sol * sol_usd
    qin = size * (1 - FEE)
    rt = rq / mid                                   # token reserve (tokens), from reserve value / mid price
    out = rt * qin / (rq + qin)
    avg = qin / out                                 # price paid incl. impact
    fill = avg * (1 + s_in)
    tokens = size * (1 - FEE) / fill
    fixed = FIXED_SOL * sol_usd
    return dict(mid=mid, fill=fill, tokens=tokens, basis=(size + fixed) / tokens, impact_pct=100 * (avg / mid - 1))


def sell_value(tokens, price_sol, rq_sol, sol_usd, liq, why):
    """USD received for selling all tokens against the reserves read now, after slippage allowance, fee and fixed fee."""
    _, s_stop, s_tp = slips(liq)
    mid = price_sol * sol_usd
    rq = rq_sol * sol_usd
    rt = rq / mid
    out = rq * tokens / (rt + tokens)
    slip = s_tp if why == "tp" else s_stop
    return out * (1 - slip) * (1 - FEE) - FIXED_SOL * sol_usd


def buy_share(bars, migrated_at, sig_ts):
    """Volume-weighted share of volume in up bars (close >= open) from migration-1m to the last bar closed at the signal."""
    w = [b for b in bars if b[0] >= migrated_at - 60 and b[0] + 60 <= sig_ts + 1]
    tv = sum(float(b[5] or 0) for b in w)
    if not w or tv <= 0:
        return None
    return sum(float(b[5] or 0) for b in w if b[4] >= b[1]) / tv


def exit_check(o, price_usd, now, tp_pct):
    """(reason | None, new under_since) for an open row, price = pool mid in USD. Basis = cost per token incl. fees."""
    basis = float(o["basis_px"])
    ret = price_usd / basis - 1
    under = o["under_since"]
    under = (under if under else now) if ret <= -SL / 100 else None
    if ret <= -FLOOR / 100:
        return "floor", under
    if under is not None and now - under >= SL_CONF_S:
        return "stop", under
    if price_usd >= basis * (1 + tp_pct / 100):
        return "tp", under
    if now - float(o["fill_ts"]) >= HOLD_S:
        return "time", under
    return None, under


def parse_audit(js):
    """(top10, bundle_pct, dev_pct) from an Auditor json blob; None where unknown."""
    try:
        d = json.loads(js) if isinstance(js, str) else (js or {})
    except Exception:
        return None, None, None
    top10 = bund = dev = None
    for L in d.get("layers") or []:
        v = str(L.get("value") or "")
        try:
            if L.get("n") == 4 and v.endswith("%"):
                top10 = float(v.rstrip("%"))
            elif L.get("n") == 3:
                dev = float(v.split("%")[0])
        except ValueError:
            pass
    if d.get("bundle_pct") is not None:
        bund = num(d.get("bundle_pct"))
    return top10, bund, dev


def authorities_revoked(mint_acc_bytes):
    """(mint_revoked, freeze_revoked) from raw SPL Mint account bytes (Token and Token-2022 share this prefix)."""
    d = mint_acc_bytes
    if not d or len(d) < 82:
        return None, None
    return struct.unpack_from("<I", d, 0)[0] == 0, struct.unpack_from("<I", d, 46)[0] == 0


def flags_verdict(top10, bund, dev, mint_rev, freeze_rev, audit_failed):
    if audit_failed:
        return "audit failed"
    if mint_rev is False:
        return "mint authority not revoked"
    if freeze_rev is False:
        return "freeze authority not revoked"
    if mint_rev is None or freeze_rev is None:
        return "authorities unknown"
    if top10 is not None and top10 >= TOP10_MAX:
        return f"top10 {top10:.0f}%"
    if bund is not None and bund > BUNDLE_MAX:
        return f"bundles {bund:.0f}%"
    if dev is not None and dev > DEV_MAX:
        return f"dev holds {dev:.0f}%"
    return None


# ---------------------------------------------------------------- read-only stats (pass bar)
def _chicago_day(ts):
    import datetime as dt
    from zoneinfo import ZoneInfo
    return (dt.datetime.fromtimestamp(ts, ZoneInfo("America/Chicago")) - dt.timedelta(hours=8)).date().isoformat()   # 8 AM CT day


def book_stats(rows):
    """rows: closed ypc_orders dicts of ONE book -> stats dict + pass-bar verdict."""
    n = len(rows)
    if not n:
        return {"trades": 0, "wins": 0, "win_rate": None, "net": 0.0, "worst_day": 0.0, "rugs": 0, "rug_pct": 0.0, "pass": False,
                "checks": {k: False for k in ("trades", "win_rate", "net", "worst_day", "rugs")}}
    pnl = [float(r["pnl_usd"] or 0) for r in rows]
    wins = sum(1 for p in pnl if p > 0)
    days = {}
    for r in rows:
        days[_chicago_day(r["closed_at"])] = days.get(_chicago_day(r["closed_at"]), 0.0) + float(r["pnl_usd"] or 0)
    rugs = sum(1 for r in rows if r["rug"])
    eq, peak, dd = 0.0, 0.0, 0.0
    for p in pnl:
        eq += p; peak = max(peak, eq); dd = max(dd, peak - eq)
    wr = 100.0 * wins / n
    rug_pct = 100.0 * rugs / n
    worst = min(days.values())
    checks = {"trades": n >= PASS_BAR["trades"], "win_rate": wr >= PASS_BAR["win_rate"], "net": sum(pnl) > 0,
              "worst_day": worst > PASS_BAR["worst_day"], "rugs": rug_pct <= PASS_BAR["rug_pct"]}
    return {"trades": n, "wins": wins, "win_rate": round(wr, 1), "net": round(sum(pnl), 2), "worst_day": round(worst, 2), "rugs": rugs,
            "rug_pct": round(rug_pct, 1), "max_dd": round(dd, 2), "avg_pnl": round(sum(pnl) / n, 2), "worst_trade": round(min(pnl), 2),
            "days": {k: round(v, 2) for k, v in sorted(days.items())}, "checks": checks, "pass": all(checks.values())}


def summary(conn):
    """Everything the pass bar needs, read-only. conn: sqlite3 connection (row_factory = sqlite3.Row)."""
    out = {"books": {}, "open": {}, "funnel": {}}
    for b in BOOKS:
        rows = [dict(r) for r in conn.execute("SELECT * FROM ypc_orders WHERE book=? AND status='closed' ORDER BY closed_at", (b,))]
        out["books"][b] = book_stats(rows)
        out["open"][b] = conn.execute("SELECT COUNT(*) FROM ypc_orders WHERE book=? AND status='open'", (b,)).fetchone()[0]
    for r in conn.execute("SELECT result, COALESCE(reason,'') reason, COUNT(*) n FROM ypc_evals GROUP BY 1,2 ORDER BY n DESC"):
        out["funnel"][f"{r['result']}: {r['reason']}"] = r["n"]
    return out


def format_summary(s) -> str:
    L = [f"{LABEL} · pass bar: >= {PASS_BAR['trades']} trades, win rate >= {PASS_BAR['win_rate']:g}%, net > 0, worst day > -${-PASS_BAR['worst_day']:g}, rugs <= {PASS_BAR['rug_pct']:g}%"]
    for b, st in s["books"].items():
        if not st["trades"]:
            L.append(f"  {b}: no closed paper trades yet (open {s['open'][b]})"); continue
        c = st["checks"]
        mark = lambda k: "ok" if c[k] else "NO"
        L.append(f"  {b}: {st['trades']} trades [{mark('trades')}], win {st['win_rate']}% [{mark('win_rate')}], net ${st['net']:+,.2f} [{mark('net')}], "
                 f"worst day ${st['worst_day']:+,.2f} [{mark('worst_day')}], rugs {st['rugs']} = {st['rug_pct']}% [{mark('rugs')}], "
                 f"max dd ${st['max_dd']:,.2f}, worst trade ${st['worst_trade']:+,.2f}, open {s['open'][b]} -> {'PASS' if st['pass'] else 'not yet'}")
    if s["funnel"]:
        L.append("  funnel: " + "; ".join(f"{k} x{v}" for k, v in list(s["funnel"].items())[:12]))
    return "\n".join(L)


BOOK_LABEL = {"tp12": "TP 12%", "tp20": "TP 20%"}


def scorecard(c, limit_n=30) -> dict:
    """Read-only payload for the phone app's Paper tab (ypc.json). Never reads or writes real-order tables."""
    try:
        c.db.c.executescript(SCHEMA)
    except Exception:
        pass
    night, now = c.night, c.clock()

    def view(o):
        closed = o.get("status") == "closed"
        e, last = num(o.get("basis_px")), num(o.get("exit_px") if closed else (o.get("last_px") or o.get("mid_px")))
        fill = num(o.get("fill_ts")) or num(o.get("ts"))
        return {"id": o["id"], "book": o["book"], "label": BOOK_LABEL.get(o["book"], o["book"]), "mint": o["mint"],
                "name": o.get("name"), "status": o["status"], "sizeUsd": o.get("size_usd"), "tpPct": o.get("tp_pct"),
                "entry": e, "last": last, "openedAt": iso(fill) if fill else None,
                "closedAt": iso(o["closed_at"]) if o.get("closed_at") else None, "exit": o.get("exit_reason"),
                "pnlUsd": o.get("pnl_usd"), "pct": o.get("pct"),
                "openPct": round(100 * (last / e - 1), 1) if (e and last and not closed) else None,
                "holdMin": round(((o.get("closed_at") or now) - fill) / 60, 1) if fill else None,
                "rug": bool(o.get("rug")), "fillVsSig": o.get("guard_pct"), "impactPct": o.get("impact_pct")}

    books = {}
    for b, tp in BOOKS.items():
        closed_rows = c.db.rows("SELECT * FROM ypc_orders WHERE book=? AND status='closed' ORDER BY closed_at", (b,))
        st = book_stats(closed_rows)
        today = [r for r in closed_rows if r.get("night") == night]
        books[b] = {"label": BOOK_LABEL[b], "tpPct": tp, "trades": st["trades"], "wins": st["wins"], "winRate": st["win_rate"],
                    "net": st["net"], "todayNet": round(sum(float(r["pnl_usd"] or 0) for r in today), 2), "todayTrades": len(today),
                    "worstDay": st["worst_day"] if st["trades"] else None, "rugs": st["rugs"],
                    "rugPct": st["rug_pct"] if st["trades"] else None, "maxDd": st.get("max_dd") or 0,
                    "worstTrade": st.get("worst_trade") if st["trades"] else None,
                    "open": (c.db.one("SELECT COUNT(*) n FROM ypc_orders WHERE book=? AND status='open'", (b,)) or {}).get("n") or 0,
                    "checks": st["checks"], "pass": st["pass"],
                    "progress": round(min(100.0, 100.0 * st["trades"] / PASS_BAR["trades"]), 1)}
    opens = c.db.rows("SELECT * FROM ypc_orders WHERE status='open' ORDER BY fill_ts DESC")
    recent = c.db.rows("SELECT * FROM ypc_orders WHERE status='closed' ORDER BY closed_at DESC LIMIT ?", (limit_n,))
    funnel = [{"reason": (r["reason"] or r["result"]), "n": r["n"]} for r in c.db.rows(
        "SELECT result, COALESCE(reason,'') reason, COUNT(*) n FROM ypc_evals GROUP BY 1,2 ORDER BY n DESC LIMIT 12")]
    try:
        off = bool(c.db.meta("ypc_off", False))
    except Exception:
        off = False
    return {"v": 1, "ts": iso(), "name": "Young Coin", "mode": "PAPER", "paperOnly": True, "off": off,
            "note": "Paper money only. Not real value. Does not count toward wallet profit, max-open, or daily kills. Today resets at 8 AM CT.",
            "passBar": {"trades": PASS_BAR["trades"], "winRate": PASS_BAR["win_rate"], "worstDay": PASS_BAR["worst_day"], "rugPct": PASS_BAR["rug_pct"]},
            "entry": (f"~{DELAY_S // 60} min after a pump.fun → PumpSwap migration, a desk surge already seen, "
                      f"liquidity ≥ ${MIN_LIQ_USD:,.0f}, buy share ≥ {100 * MIN_BUY_SHARE:.0f}%, mint and freeze revoked, "
                      f"top10 < {TOP10_MAX:g}%, bundles ≤ {BUNDLE_MAX:g}%, dev ≤ {DEV_MAX:g}% when known"),
            "exits": (f"Two paper books from one entry, ${SIZE_USD:g} each: tp12 takes profit at +12%, tp20 at +20%; "
                      f"both use a −{SL:g}% stop confirmed {SL_CONF_S:g}s, a −{FLOOR:g}% floor, and a {HOLD_S // 60:g} min max hold. "
                      f"Max {MAX_OPEN} open per book, daily kill −${KILL_USD:g} (8 AM CT)."),
            "books": books, "open": [view(o) for o in opens], "closed": [view(o) for o in recent], "funnel": funnel}


# ---------------------------------------------------------------- the strategy
class YoungCoin:

    name = "young_coin"

    def __init__(self, ctx, log_files=True):
        paper_guard()
        self.c = ctx
        self.log = make_logger("young_coin", log_files)
        ctx.db.c.executescript(SCHEMA)
        self.tasks: set = set()
        self.inflight: set = set()
        self.specs: dict = {}              # mint -> pool spec (pumpswap)
        self.sol = (0.0, None)
        self.gecko_at = 0.0
        self.gecko_lock = asyncio.Lock()
        self.state: dict = {}              # order id -> {"saved": ts}
        self.stats_at = 0.0
        self.counts = {"evals": 0, "bought": 0, "gecko_err": 0, "rpc_err": 0}
        self.notified: set = set(ctx.db.meta("ypc_notified", []) or [])

    def _log(self, *parts):
        self.log.info("\t".join([iso()] + [str(p) for p in parts]))

    def off(self) -> bool:
        try:
            return bool(self.c.db.meta("ypc_off", False))        # owner/maintainer stop switch (can only turn the paper feed off)
        except Exception:
            return False

    # ---- reads (RPC / Gecko / Jupiter)
    async def sol_usd(self):
        ts, v = self.sol
        now = time.time()
        if v and now - ts < 120:
            return v
        try:
            http = self.c.net.http
            r = await asyncio.wait_for(http.get(JUP_SOL, params={"ids": WSOL}, timeout=8), 10)
            x = ((r.json() or {}).get(WSOL) or {}).get("usdPrice") if r.status_code == 200 else None
            if x:
                self.sol = (now, float(x)); return float(x)
        except Exception as e:
            self._log("sol_usd", type(e).__name__)
        return v if v and now - ts < 3600 else None

    async def _accounts(self, keys):
        r = await self.c.net.rpc("getMultipleAccounts", [keys, {"encoding": "base64", "commitment": "confirmed"}], timeout=6)
        v = (r or {}).get("value") if isinstance(r, dict) else None
        if v is None or len(v) != len(keys):
            raise RuntimeError("getMultipleAccounts bad result")
        return [pp.b64(x) for x in v]

    async def resolve(self, mint, pool):
        spec = self.specs.get(mint)
        if spec:
            return spec
        addr = pool
        if not addr:
            from agents.scanner import pick_pair
            import fields
            pairs = await self.c.net.dex_tokens([mint])
            pair = pick_pair(pairs, mint)
            addr = fields.get(pair, "pairAddress") if pair else None
        if not addr:
            raise pp.Unsupported("no pool")
        acc = ((await self.c.net.rpc("getAccountInfo", [addr, {"encoding": "base64", "commitment": "confirmed"}], timeout=6)) or {}).get("value")
        if not acc:
            raise pp.Unsupported("pool account missing")
        spec = pp.describe(addr, acc["owner"], pp.b64(acc), mint)
        need = pp.needs_decimals(spec)
        if need:
            ms = ((await self.c.net.rpc("getMultipleAccounts", [need, {"encoding": "base64"}], timeout=6)) or {}).get("value") or []
            for m_, a in zip(need, ms):
                spec["dec_a" if m_ == spec.get("mint_a") else "dec_b"] = pp.mint_decimals(pp.b64(a) if a else None)
        if spec["kind"] != "pump_curve":
            spec["dec_mint"] = spec.get("dec_a") if spec["a_is_mint"] else spec.get("dec_b")
        if spec["kind"] != "pumpswap" or spec["quote"] != WSOL:
            raise pp.Unsupported(f"pool kind {spec['kind']}")
        self.specs[mint] = spec
        return spec

    async def read_pool(self, spec):
        datas = await self._accounts(spec["accounts"])
        return read_reserves(spec, datas)

    async def gecko_bars(self, pool):
        async with self.gecko_lock:                                   # own gate: <= 1 call / 3 s, nothing shared with the live engines
            wait = GECKO_GAP_S - (time.time() - self.gecko_at)
            if wait > 0:
                await asyncio.sleep(wait)
            self.gecko_at = time.time()
        url = GECKO.format(pool=pool)
        r = await asyncio.wait_for(self.c.net.http.get(url, params={"aggregate": 1, "limit": 30, "currency": "usd", "token": "base"},
                                                       headers={"Accept": "application/json"}, timeout=12), 14)
        if r.status_code != 200:
            raise RuntimeError(f"gecko {r.status_code}")
        return sorted(r.json()["data"]["attributes"]["ohlcv_list"])

    # ---- entries
    def candidates(self, now):
        c = self.c
        rows = c.db.rows(
            "SELECT c.mint,c.name,c.symbol,c.pool,c.pool_label,c.migrated_at,c.first_seen,c.top10,"
            "(SELECT MIN(s.ts) FROM surges s WHERE s.mint=c.mint) surge_ts FROM coins c "
            "WHERE c.migrated_at BETWEEN ? AND ? AND c.pool_label LIKE '%pump%' "
            "AND NOT EXISTS(SELECT 1 FROM ypc_evals e WHERE e.mint=c.mint)", (now - DELAY_S - 1800, now - DELAY_S + PRE_S))
        out = []
        for r in rows:
            dts = max(float(r["migrated_at"]), float(r["first_seen"] or 0)) + DELAY_S
            if dts - PRE_S <= now and r["surge_ts"] is not None and float(r["surge_ts"]) <= now:
                out.append((dict(r), dts))
        return out

    def eval_row(self, r, dts, sig_ts, result, reason, **kw):
        c = self.c
        self.counts["evals"] += 1
        c.db.x("INSERT OR IGNORE INTO ypc_evals(ts,mint,name,decision_ts,sig_ts,result,reason,liq,sig_px,buy_share,top10,bundle_pct,dev_pct,flags_known,detail)"
               " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (time.time(), r["mint"], r.get("name"), dts, sig_ts, result, reason, kw.get("liq"), kw.get("sig_px"), kw.get("buy_share"),
                kw.get("top10"), kw.get("bundle"), kw.get("dev"), 1 if kw.get("known") else 0, json.dumps(kw.get("detail") or {})))
        self._log("eval", r["mint"], r.get("name"), result, reason or "")

    def audit_info(self, mint):
        row = self.c.db.one("SELECT passed, json FROM audits WHERE mint=? ORDER BY ts DESC LIMIT 1", (mint,))
        if not row:
            return None, None, None, False
        t, b, d = parse_audit(row["json"])
        return t, b, d, (row["passed"] == 0)

    async def dex_buy_share(self, mint):
        """Fallback when GeckoTerminal is rate limiting: buys / (buys + sells) over DexScreener's last 5 min (~the time since migration)."""
        from agents.scanner import pick_pair
        import fields
        pairs = await self.c.net.dex_tokens([mint])
        pair = pick_pair(pairs, mint)
        b, sl = num(fields.get(pair, "txns.m5.buys")) if pair else None, num(fields.get(pair, "txns.m5.sells")) if pair else None
        if b is None or sl is None or b + sl < 5:
            return None
        return b / (b + sl)

    async def prepare(self, r, dts):
        """Phase A (starts PRE_S before the signal so nothing slow is left for the signal moment): flags, liquidity, buy share.
        Returns (spec, extras dict) or None after writing a skip row."""
        mint = r["mint"]
        t10, bund, dev, afail = self.audit_info(mint)
        t10 = t10 if t10 is not None else num(r.get("top10"))
        known = t10 is not None and bund is not None and dev is not None
        kw = dict(top10=t10, bundle=bund, dev=dev, known=known, detail={})
        sol = await self.sol_usd()
        if not sol:
            self.eval_row(r, dts, time.time(), "skip", "no SOL price", **kw); return None
        try:
            spec = await self.resolve(mint, r.get("pool"))
            price0, rq0 = await self.read_pool(spec)
        except pp.Unsupported as e:
            self.eval_row(r, dts, time.time(), "skip", f"pool: {e}", **kw); return None
        kw.update(liq=2 * rq0 * sol, sig_px=price0 * sol)
        if kw["liq"] < MIN_LIQ_USD:
            self.eval_row(r, dts, time.time(), "skip", f"liquidity ${kw['liq']:,.0f}", **kw); return None
        ma = await self._accounts([mint])
        mrev, frev = authorities_revoked(ma[0])
        why = flags_verdict(t10, bund, dev, mrev, frev, afail)
        if why:
            self.eval_row(r, dts, time.time(), "skip", why, **kw); return None
        share, src = None, "gecko"
        for attempt in range(3):
            try:
                bars = await self.gecko_bars(spec["pool"])
                share = buy_share(bars, float(r["migrated_at"]), time.time()); break
            except Exception as e:
                self.counts["gecko_err"] += 1
                self._log("gecko", mint, type(e).__name__, str(e)[:60])
                await asyncio.sleep(2.0 * (attempt + 1))
        if share is None:
            try:
                share, src = await self.dex_buy_share(mint), "dex_m5_counts"
            except Exception as e:
                self._log("dex share", mint, type(e).__name__)
        kw["buy_share"] = share
        kw["detail"]["share_src"] = src
        if share is None:
            self.eval_row(r, dts, time.time(), "skip", "no buy-share data", **kw); return None
        if share < MIN_BUY_SHARE:
            self.eval_row(r, dts, time.time(), "skip", f"buy share {100 * share:.0f}% ({src})", **kw); return None
        return spec, kw

    async def process(self, r, dts):
        """One candidate: prepare (flags, candles) -> wait for the signal moment -> signal read -> lagged fill read -> paper rows."""
        paper_guard()
        c = self.c
        mint = r["mint"]
        try:
            if time.time() - dts > LATE_S:
                return self.eval_row(r, dts, time.time(), "skip", f"late {time.time() - dts:.0f}s")
            prep = await self.prepare(r, dts)
            if prep is None:
                return
            spec, kw = prep
            w = dts - time.time()
            if w > 0:
                await asyncio.sleep(w)
            sig_ts = time.time()
            late = sig_ts - dts
            if late > LATE_S:
                return self.eval_row(r, dts, sig_ts, "skip", f"late {late:.0f}s", **kw)
            sol = await self.sol_usd()
            price0, rq0 = await self.read_pool(spec)              # the real quote at the moment the signal fires
            liq = 2 * rq0 * sol
            sig_px = price0 * sol
            kw.update(liq=liq, sig_px=sig_px)
            if liq < MIN_LIQ_USD:
                return self.eval_row(r, dts, sig_ts, "skip", f"liquidity ${liq:,.0f} at signal", **kw)
            hook = getattr(self.c, "yc_live", None)               # DECISION 156: the live buy starts now (its own task, own guards)
            if hook is not None:
                try:
                    hook.signal(r, dts, sig_ts, sig_px, liq, kw)
                except Exception as e:
                    self.c.error("young_coin", "live hook", f"{type(e).__name__} {str(e)[:160]}")
            # ---- real latency: wait until sig + LAG_S, then read the pool again and fill against THAT state
            wait = sig_ts + LAG_S - time.time()
            if wait > 0:
                await asyncio.sleep(wait)
            fill_ts = time.time()
            price1, rq1 = await self.read_pool(spec)
            sol = await self.sol_usd() or sol
            liq1 = 2 * rq1 * sol
            f = buy_fill(price1, rq1, sol, SIZE_USD, liq1)
            gpct = 100 * (f["fill"] / sig_px - 1)
            kw["detail"].update({"lag_s": round(fill_ts - sig_ts, 1), "late_s": round(late, 1), "fill_vs_sig_pct": round(gpct, 2),
                                 "impact_pct": round(f["impact_pct"], 3), "liq_at_fill": round(liq1)})
            if gpct > GUARD_PCT:
                return self.eval_row(r, dts, sig_ts, "skip", f"guard: fill {gpct:+.1f}% vs signal", **kw)
            opened = []
            for book, tp in BOOKS.items():
                why_no = self.book_blocked(book)
                if why_no:
                    self._log("book blocked", book, mint, why_no)
                    continue
                c.db.x(
                    "INSERT INTO ypc_orders(ts,night,book,mint,name,status,size_usd,tp_pct,sol_usd,sig_ts,sig_px,fill_ts,fill_px,mid_px,basis_px,tokens,liq,"
                    "impact_pct,guard_pct,lag_json,peak_px,min_ret_pct,last_px,last_ok) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (fill_ts, c.night, book, mint, r.get("name"), "open", SIZE_USD, tp, sol, sig_ts, sig_px, fill_ts, f["fill"], f["mid"], f["basis"],
                     f["tokens"], liq1, f["impact_pct"], gpct, json.dumps({"0": round(sig_px, 12), "fill": round(f["mid"], 12)}), f["mid"], 0.0, f["mid"], fill_ts))
                opened.append(book)
            if opened:
                self.counts["bought"] += 1
                self.eval_row(r, dts, sig_ts, "paper_buy", "+".join(opened), **kw)
                t = asyncio.create_task(self.probe_lags(mint, spec, sig_ts, sig_px), name=f"ypc_probe_{mint[:6]}")
                self.tasks.add(t); t.add_done_callback(self.tasks.discard)
            else:
                self.eval_row(r, dts, sig_ts, "skip", "books blocked (kill / max open)", **kw)
        except Exception as e:
            self.counts["rpc_err"] += 1
            self.c.error("young_coin", "process", f"{mint} {type(e).__name__} {str(e)[:160]}")
            self.eval_row(r, dts, time.time(), "skip", f"error {type(e).__name__}")

    def book_blocked(self, book):
        db, n = self.c.db, self.c.night
        if db.one("SELECT COUNT(*) n FROM ypc_orders WHERE book=? AND status='open'", (book,))["n"] >= MAX_OPEN:
            return "max open"
        net = db.one("SELECT COALESCE(SUM(pnl_usd),0) p FROM ypc_orders WHERE book=? AND night=? AND status='closed'", (book, n))["p"]
        if float(net) <= -KILL_USD:
            return f"daily kill (${net:.2f})"
        return None

    async def probe_lags(self, mint, spec, sig_ts, sig_px):
        """Log the pool mid at sig+5/15/30 s so the lag assumption can be checked against reality (sensitivity, no effect on fills)."""
        got = {}
        try:
            for off in LAG_PROBES:
                w = sig_ts + off - time.time()
                if w > 0:
                    await asyncio.sleep(w)
                elif w < -3:
                    continue
                p, _ = await self.read_pool(spec)
                sol = self.sol[1] or 0
                got[str(off)] = round(p * sol / sig_px - 1, 4) if sig_px and sol else None
            if got:
                for r in self.c.db.rows("SELECT id, lag_json FROM ypc_orders WHERE mint=? AND status IN ('open','closed') AND sig_ts=?", (mint, sig_ts)):
                    d = json.loads(r["lag_json"] or "{}"); d["vs_sig"] = got
                    self.c.db.x("UPDATE ypc_orders SET lag_json=? WHERE id=?", (json.dumps(d), r["id"]))
        except Exception as e:
            self._log("probe", mint, type(e).__name__)

    # ---- exits
    async def watch_once(self):
        c, db = self.c, self.c.db
        opens = db.rows("SELECT * FROM ypc_orders WHERE status='open' ORDER BY id")
        if not opens:
            return
        sol = await self.sol_usd()
        mints = sorted({o["mint"] for o in opens})
        keys = []
        for m in mints:
            spec = self.specs.get(m)
            if spec is None:
                try:
                    spec = await self.resolve(m, None)
                except Exception:
                    continue
            for k in spec["accounts"]:
                if k not in keys:
                    keys.append(k)
        data = {}
        try:
            for i in range(0, len(keys), 100):
                vals = await self._accounts(keys[i:i + 100])
                data.update(dict(zip(keys[i:i + 100], vals)))
        except Exception as e:
            self.counts["rpc_err"] += 1
            self._log("watch rpc", type(e).__name__)
        now = time.time()
        for o in opens:
            spec = self.specs.get(o["mint"])
            px = None
            if spec and data and sol:
                try:
                    px, rq = read_reserves(spec, [data.get(k) for k in spec["accounts"]])
                except Exception as e:
                    self._log("watch read", o["mint"], type(e).__name__, str(e)[:60])
            if px is None:
                if now - float(o["last_ok"] or o["fill_ts"]) > 600:               # 10 min with no pool read: close at the last price
                    self.close(o, float(o["last_px"] or o["mid_px"]), "nodata", now, sol or o["sol_usd"], None, None)
                continue
            usd = px * sol
            ret = usd / float(o["basis_px"]) - 1
            peak = max(float(o["peak_px"] or usd), usd)
            minret = min(float(o["min_ret_pct"] or 0), 100 * ret)
            why, under = exit_check(o, usd, now, float(o["tp_pct"]))
            if why:
                liq = 2 * rq * sol
                self.close(o, usd, why, now, sol, px, rq, liq=liq, minret=minret, peak=peak)
                continue
            st = self.state.setdefault(o["id"], {"saved": 0.0})
            if under != o["under_since"] or now - st["saved"] > 15:
                st["saved"] = now
                db.x("UPDATE ypc_orders SET peak_px=?,min_ret_pct=?,under_since=?,last_px=?,last_ok=? WHERE id=?", (peak, minret, under, usd, now, o["id"]))

    def close(self, o, usd, why, now, sol, px, rq, liq=None, minret=None, peak=None):
        paper_guard()
        db = self.c.db
        size = float(o["size_usd"])
        fixed = FIXED_SOL * float(o["sol_usd"])
        if px is not None and rq is not None:
            cash = sell_value(float(o["tokens"]), px, rq, sol, liq or float(o["liq"]), why)
        else:
            cash = float(o["tokens"]) * usd * 0.9                                  # no-data close: last mark minus a 10% haircut
        pnl = cash - (size + fixed)
        minret = float(o["min_ret_pct"] or 0) if minret is None else minret
        rug = 1 if (minret <= -FLOOR or why == "floor") else 0
        db.x("UPDATE ypc_orders SET status='closed',exit_reason=?,exit_px=?,pnl_usd=?,pct=?,closed_at=?,rug=?,min_ret_pct=?,peak_px=?,hold_s=?,last_px=?,under_since=NULL WHERE id=? AND status='open'",
             (why, usd, round(pnl, 4), round(100 * pnl / size, 3), now, rug, minret, peak or o["peak_px"], now - float(o["fill_ts"]), usd, o["id"]))
        self.state.pop(o["id"], None)
        self._log("closed", o["book"], o["mint"], o["name"], why, f"pnl={pnl:+.2f}", f"hold={now - float(o['fill_ts']):.0f}s")

    # ---- notifications (milestone only: low noise) and summary
    async def housekeeping(self):
        now = time.time()
        if now - self.stats_at < 60:
            return
        self.stats_at = now
        hook = getattr(self.c, "yc_live", None)                   # DECISION 156: the live side's daily-kill alert
        if hook is not None:
            try:
                await hook.housekeeping()
            except Exception as e:
                self.c.error("young_coin", "live housekeeping", str(e)[:160])
        conn = self.c.db.c
        old = conn.row_factory
        try:
            s = summary(conn)
        finally:
            conn.row_factory = old
        self.c.db.set_meta("ypc_summary", {"ts": now, "books": {b: {k: v for k, v in st.items() if k != "days"} for b, st in s["books"].items()}, "open": s["open"]})
        for b, st in s["books"].items():
            if st["trades"] >= PASS_BAR["trades"] and b not in self.notified:
                self.notified.add(b)
                self.c.db.set_meta("ypc_notified", sorted(self.notified))
                verdict = "PASSED the pass bar" if st["pass"] else "did NOT pass the pass bar"
                text = (f"{LABEL}: paper book {b} reached {st['trades']} trades and {verdict}\n"
                        f"Win rate {st['win_rate']}% · net ${st['net']:+,.2f} · worst day ${st['worst_day']:+,.2f} · rugs {st['rugs']} ({st['rug_pct']}%). Paper money only.")
                try:
                    await self.c.notifier.push(text, None, kind="young_paper")
                except Exception as e:
                    self.c.error("young_coin", "push", str(e)[:200])

    async def loop(self):
        paper_guard()
        self._log("start", "PAPER books", f"books={','.join(BOOKS)}", "live hook " + ("on" if getattr(self.c, "yc_live", None) is not None else "off"))
        last_watch = 0.0
        while True:
            try:
                if not self.off():
                    now = time.time()
                    for r, dts in self.candidates(now):
                        if len(self.tasks) >= 8:
                            break
                        if r["mint"] in self.inflight or self.c.db.one("SELECT id FROM ypc_orders WHERE mint=? LIMIT 1", (r["mint"],)):
                            continue
                        self.inflight.add(r["mint"])
                        t = asyncio.create_task(self.process(r, dts), name=f"ypc_{r['mint'][:6]}")
                        self.tasks.add(t)
                        t.add_done_callback(lambda _t, m=r["mint"]: (self.tasks.discard(_t), self.inflight.discard(m)))
                    if now - last_watch >= POLL_S:
                        last_watch = now
                        await self.watch_once()
                    await self.housekeeping()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.c.error("young_coin", "loop", f"{type(e).__name__} {str(e)[:160]}")
            await asyncio.sleep(SCAN_S)


if __name__ == "__main__":                       # read-only CLI:  .venv/bin/python young_coin.py stats
    from pathlib import Path
    cmd = sys.argv[1] if len(sys.argv) > 1 else "stats"
    db_path = Path(__file__).resolve().parent / "desk.db"
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        s = summary(conn)
    except sqlite3.OperationalError:
        print("no Young Coin tables yet"); sys.exit(0)
    if cmd == "json":
        print(json.dumps(s, indent=1))
    elif cmd == "trades":
        for r in conn.execute("SELECT id,book,name,datetime(fill_ts,'unixepoch','-6 hours') fill_ct,status,exit_reason,round(pnl_usd,2) pnl,round(pct,1) pct,round(hold_s) hold_s,round(impact_pct,2) imp,round(guard_pct,2) fill_vs_sig FROM ypc_orders ORDER BY id DESC LIMIT 40"):
            print(dict(r))
    else:
        print(format_summary(s))
