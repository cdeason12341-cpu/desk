"""DECISION 212 (owner t1123u): "Sniper (paper)" - PAPER ONLY, NO SAFETY CHECKS. Never signs or sends a transaction, never loads a
wallet or key, no GMGN, no Helius, no push / Telegram, no desk settings. Own DB (data/sniper_wait.db), own unit (desk-sniper-wait).

Rule (owner's words): buy every brand-new pump.fun coin as soon as possible, hold 20 seconds, sell if it is up; if it is not up,
wait until it is up and sell the first time it is net up.
  * Every create on the free PumpPortal data feed gets a paper buy. No filters of any kind (the only skips are mechanical: the
    position cap, a curve that cannot be read, or an entry read that came too late because the free RPC could not keep up).
  * Price source: the pump.fun bonding-curve account over free public RPC (batched getMultipleAccounts, two endpoints in turn).
    PumpPortal's subscribeTokenTrade is NOT free (needs a funded API key), so it is not used.
  * Fills (assumptions, also stored in meta 'assumptions'): entry = the first curve read at or after create + ENTRY_LAT_S (1.5 s),
    a $25 hypothetical ticket (TICKET_USD, stored per trade so it can be rescaled), 1% pump.fun fee each side, constant-product
    slippage on the virtual reserves for our own size, $0.14 tx/priority fee each side ($0.28 round trip, as the desk's sims).
    "Up" = net positive after the exit's fee, impact and both tx fees. The sell is decided on one read and FILLED on the first read
    at least EXIT_LAT_S (1.5 s) later, so a coin that dips in between fills at the worse price (no hindsight).
  * Stuck: reserves unchanged for DEAD_S (10 min) or the curve account gone for 60 s or 24 h old and still not up -> stuck, counted at
    its last mark-to-market net value (what a sell into the last curve state would return). Stuck bags stay in all statistics.
  * Net value if cut at +1m/+5m/+15m/+1h/+4h is recorded for every position so the summary can show cut-loss variants.
"""
from __future__ import annotations
import asyncio, base64, json, logging, logging.handlers, os, random, sqlite3, sys, time
from pathlib import Path
import httpx

E = lambda k, d: type(d)(os.environ.get(k, d))
ROOT = Path(__file__).resolve().parent
DB_PATH = E("SW_DB", str(ROOT / "data" / "sniper_wait.db"))
LOG_PATH = E("SW_LOG", str(ROOT / "logs" / "sniper_wait.log"))
FEED = "wss://pumpportal.fun/api/data"
RPCS = ("https://api.mainnet-beta.solana.com", "https://solana-rpc.publicnode.com")
TICKET_USD = E("SW_TICKET_USD", 25.0)
FEE_PCT = E("SW_FEE_PCT", 1.0)
TX_FEE_USD = E("SW_TX_FEE_USD", 0.14)             # per transaction (priority fee + base); two per round trip
ENTRY_LAT_S = E("SW_ENTRY_LAT_S", 1.5)
EXIT_LAT_S = E("SW_EXIT_LAT_S", 1.5)
HOLD_S = E("SW_HOLD_S", 20.0)
ENTRY_MAX_LATE_S = E("SW_ENTRY_MAX_LATE_S", 8.0)  # an entry read later than this after its target = free RPC could not keep up: no_entry
DEAD_S = E("SW_DEAD_S", 600.0)
GONE_S = E("SW_GONE_S", 60.0)
MAX_AGE_S = E("SW_MAX_AGE_S", 86400.0)
MAX_OPEN = E("SW_MAX_OPEN", 2500)                 # tracked positions; over it new creates are skipped (counted)
MIN_GAP_S = E("SW_MIN_GAP_S", 0.6)                # between RPC calls (alternating two endpoints: ~0.8 calls/s each at most)
BACKOFF_429_S = E("SW_BACKOFF_429_S", 30.0)
CUTS = (("v20s", 20), ("v1m", 60), ("v5m", 300), ("v15m", 900), ("v1h", 3600), ("v4h", 14400))
PUMP_CURVE_LEN = 49
WSOL = "So11111111111111111111111111111111111111112"
log = logging.getLogger("sniper_wait")


def setup_log(path=LOG_PATH):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    h = logging.handlers.RotatingFileHandler(path, maxBytes=5_000_000, backupCount=2)
    h.setFormatter(logging.Formatter("%(asctime)s\t%(message)s"))
    log.handlers[:] = [h]; log.setLevel(logging.INFO); log.propagate = False


# ---------------- pure helpers (tests/test_sniper_wait.py)
def decode_curve(data):
    """-> dict(vt, vs, complete, quote_ok) in whole tokens / SOL, or None (same layout as sniper_paper / poolprice 'pump_curve')."""
    import struct
    if not data or len(data) < PUMP_CURVE_LEN:
        return None
    vt, vs = struct.unpack_from("<Q", data, 8)[0] / 1e6, struct.unpack_from("<Q", data, 16)[0] / 1e9
    quote_ok = True
    if len(data) >= 115:
        from solana import b58encode
        quote_ok = b58encode(data[83:115]) in (WSOL, "11111111111111111111111111111111")
    return {"vt": vt, "vs": vs, "complete": bool(data[48]), "quote_ok": quote_ok}


def spot(c):
    return c["vs"] / c["vt"] if c and c["vt"] else 0.0


def buy_tokens(c, sol_in, fee_pct=FEE_PCT):
    x = sol_in * (1 - fee_pct / 100.0)
    return c["vt"] - c["vs"] * c["vt"] / (c["vs"] + x)


def sell_sol(c, tokens, fee_pct=FEE_PCT):
    return (c["vs"] - c["vs"] * c["vt"] / (c["vt"] + tokens)) * (1 - fee_pct / 100.0)


def net_pnl_usd(ticket_usd, sol_usd, tokens, c, tx_fee=TX_FEE_USD, fee_pct=FEE_PCT):
    """Net P&L in USD if the position were sold into curve state c now: 1% fee + impact + both tx fees."""
    back_usd = sell_sol(c, tokens, fee_pct) * sol_usd
    return back_usd - ticket_usd - 2 * tx_fee


def next_poll_s(age_s):
    return 1.0 if age_s < 60 else 4.0 if age_s < 600 else 20.0 if age_s < 3600 else 60.0


SCHEMA = """
CREATE TABLE IF NOT EXISTS trades(id INTEGER PRIMARY KEY AUTOINCREMENT, mint TEXT UNIQUE, name TEXT, symbol TEXT, creator TEXT, curve TEXT,
  create_ts REAL, create_px REAL, status TEXT, why TEXT,
  entry_ts REAL, entry_lag REAL, entry_px REAL, spot0 REAL, ticket_usd REAL, ticket_sol REAL, sol_usd REAL, tokens REAL,
  trig_ts REAL, trig_pnl REAL, trig_kind TEXT,
  exit_ts REAL, exit_px REAL, exit_reason TEXT, pnl_usd REAL, pnl_pct REAL, hold_s REAL, peak_pct REAL, trough_pct REAL, last_pnl REAL,
  v20s REAL, v1m REAL, v5m REAL, v15m REAL, v1h REAL, v4h REAL);
CREATE INDEX IF NOT EXISTS trades_status ON trades(status);
CREATE INDEX IF NOT EXISTS trades_ts ON trades(create_ts);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
"""
RESOLVED = ("sold", "stuck")


def open_db(path=DB_PATH):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    try:                                                  # DECISION 212: v20s (value if sold flat at 20 s) added after the first run
        con.execute("ALTER TABLE trades ADD COLUMN v20s REAL")
    except sqlite3.OperationalError:
        pass
    return con


def summary(con, now=None):
    """The easy summary (also stored in meta 'summary' once a minute for the PWA)."""
    now = time.time() if now is None else now
    q = lambda s, a=(): [dict(r) for r in con.execute(s, a).fetchall()]
    rows = q("SELECT * FROM trades WHERE entry_ts IS NOT NULL")
    sold = [r for r in rows if r["status"] == "sold"]
    stuck = [r for r in rows if r["status"] == "stuck"]
    opn = [r for r in rows if r["status"] in ("open", "exiting")]
    s = lambda xs, k: sum((x[k] or 0.0) for x in xs)
    mtm = sum((r["last_pnl"] or 0.0) for r in opn)
    out = {"ts": now, "label": "Sniper (paper)", "ticket_usd": TICKET_USD,
           "coins_seen": q("SELECT COUNT(*) n FROM trades")[0]["n"], "entered": len(rows),
           "skipped": {r["why"] or r["status"]: r["n"] for r in q("SELECT status, why, COUNT(*) n FROM trades WHERE entry_ts IS NULL AND status!='pending' GROUP BY 1,2")},
           "sold": len(sold), "sold_wins": sum(1 for r in sold if r["pnl_usd"] > 0),
           "win_rate_sold_pct": round(100.0 * sum(1 for r in sold if r["pnl_usd"] > 0) / len(sold), 1) if sold else None,
           "avg_hold_sold_s": round(s(sold, "hold_s") / len(sold), 1) if sold else None,
           "net_sold_usd": round(s(sold, "pnl_usd"), 2),
           "stuck": len(stuck), "stuck_loss_usd": round(s(stuck, "pnl_usd"), 2),
           "still_open": len(opn), "open_mtm_usd": round(mtm, 2),
           "net_total_usd": round(s(sold, "pnl_usd") + s(stuck, "pnl_usd") + mtm, 2),
           "sold_in_20s": sum(1 for r in sold if r["trig_kind"] == "up20"), "sold_later": sum(1 for r in sold if r["trig_kind"] == "up_later")}
    out["win_rate_all_pct"] = round(100.0 * out["sold_wins"] / len(rows), 1) if rows else None
    later = [r for r in sold if r["trig_kind"] == "up_later"]
    out["later_avg_hold_s"] = round(s(later, "hold_s") / len(later), 1) if later else None
    cuts = {}
    for col, age in CUTS:
        actual = cut = 0.0
        n = 0
        for r in rows:
            if now - r["entry_ts"] < age:
                continue
            res = r["pnl_usd"] if r["status"] in RESOLVED else (r["last_pnl"] or 0.0)
            if r["status"] == "sold" and (r["hold_s"] or 0) <= age:
                c = r["pnl_usd"]
            elif r[col] is not None:
                c = r[col]
            else:
                continue                                      # no snapshot for this horizon (older rows): left out of this comparison
            n += 1; actual += res; cut += c
        if n:
            cuts[col[1:]] = {"n": n, "wait_forever_usd": round(actual, 2), "cut_at_usd": round(cut, 2)}
    out["cut_stuck_at"] = cuts
    return out


def format_summary(d):
    L = [f"{d['label']} - ${d['ticket_usd']:g} per buy, paper only",
         f"coins seen {d['coins_seen']} · entered {d['entered']} · skipped {d['skipped'] or 'none'}",
         f"SOLD {d['sold']} ({d['sold_in_20s']} at the 20 s check, {d['sold_later']} after waiting) · wins {d['sold_wins']} "
         f"· win rate of sold {d['win_rate_sold_pct']}% · of all entered {d['win_rate_all_pct']}%",
         f"avg hold of sold {d['avg_hold_sold_s']} s (waiters {d['later_avg_hold_s']} s) · net on sold ${d['net_sold_usd']:+.2f}",
         f"STUCK {d['stuck']} · loss ${d['stuck_loss_usd']:+.2f} · still open {d['still_open']} (mark-to-market ${d['open_mtm_usd']:+.2f})",
         f"NET PAPER P&L ${d['net_total_usd']:+.2f}"]
    for k, v in d["cut_stuck_at"].items():
        L.append(f"  if a not-up bag were cut at +{k}: ${v['cut_at_usd']:+.2f}  vs the actual wait-until-up rule ${v['wait_forever_usd']:+.2f}  ({v['n']} trades)")
    return "\n".join(L)


# ---------------- the process
class SniperWait:
    def __init__(self, con, http=None, now=time.time):
        self.con, self.http, self.now = con, http, now
        self.pos: dict = {}            # mint -> live position dict (pending / open / exiting)
        self.sol_usd = 0.0
        self.sol_ts = 0.0
        self.last_call = 0.0
        self.pause = {u: 0.0 for u in RPCS}
        self.rr = 0
        self.stats = {"seen": 0, "calls": 0, "429": 0, "err": 0, "reconnects": 0, "late": 0, "cap": 0, "entered": 0, "sold": 0, "stuck": 0}

    def on_create(self, ev, now=None):
        now = self.now() if now is None else now
        mint = ev.get("mint")
        if not mint or ev.get("txType") != "create":
            return
        self.stats["seen"] += 1
        curve = ev.get("bondingCurveKey")
        vs0, vt0 = float(ev.get("vSolInBondingCurve") or 0), float(ev.get("vTokensInBondingCurve") or 0)
        status, why = "pending", None
        if not curve or ev.get("pool", "pump") != "pump":
            status, why = "no_entry", "not a pump.fun curve"
        elif len(self.pos) >= MAX_OPEN:
            status, why = "no_entry", "position cap"; self.stats["cap"] += 1
        cur = self.con.execute("INSERT OR IGNORE INTO trades(mint,name,symbol,creator,curve,create_ts,create_px,status,why) VALUES(?,?,?,?,?,?,?,?,?)",
                               (mint, str(ev.get("name"))[:64], str(ev.get("symbol"))[:20], ev.get("traderPublicKey"), curve, now,
                                vs0 / vt0 if vt0 else None, status, why))
        if status != "pending" or not cur.rowcount:
            return
        self.pos[mint] = {"id": cur.lastrowid, "mint": mint, "curve": curve, "state": "pending", "create_ts": now,
                          "target": now + ENTRY_LAT_S, "next": now + ENTRY_LAT_S, "name": ev.get("name")}

    # --- reads
    async def read_curves(self, keys):
        for _ in range(len(RPCS)):
            url = RPCS[self.rr % len(RPCS)]; self.rr += 1
            if time.time() < self.pause[url]:
                continue
            self.stats["calls"] += 1
            self.last_call = time.time()
            r = await self.http.post(url, json={"jsonrpc": "2.0", "id": 1, "method": "getMultipleAccounts",
                                                "params": [keys, {"encoding": "base64", "commitment": "processed"}]}, timeout=6)
            if r.status_code in (403, 429) or r.status_code >= 500:     # rate limited / blocked / down: rest this endpoint, use the other
                self.stats["429"] += 1; self.pause[url] = time.time() + BACKOFF_429_S
                if time.time() - self.__dict__.get("_pause_log", 0) > 60:
                    self._pause_log = time.time()
                    log.info(f"http {r.status_code} {url.split('//')[1]} pause {BACKOFF_429_S:g}s")
                continue
            r.raise_for_status()
            vals = (r.json().get("result") or {}).get("value") or []
            return {k: (base64.b64decode(v["data"][0]) if v else None) for k, v in zip(keys, vals)}
        return None

    async def refresh_sol(self):
        if time.time() - self.sol_ts < 600 and self.sol_usd:
            return
        for url, f in (("https://api.coinbase.com/v2/prices/SOL-USD/spot", lambda j: j["data"]["amount"]),
                       ("https://api.kraken.com/0/public/Ticker?pair=SOLUSD", lambda j: list(j["result"].values())[0]["c"][0])):
            try:
                v = float(f((await self.http.get(url, timeout=6)).json()))
                if v > 0:
                    self.sol_usd, self.sol_ts = v, time.time(); return
            except Exception as e:
                log.info(f"sol price {type(e).__name__}")

    def due_keys(self, now, limit=100):
        d = [(0 if p["state"] == "pending" else 1 if p["state"] == "exiting" else 2, p["next"], p["curve"])
             for p in self.pos.values() if p["next"] <= now]
        d.sort()
        return [c for _, _, c in d[:limit]]

    async def tick(self):
        now = self.now()
        if not self.sol_usd or now - self.last_call < MIN_GAP_S:
            return
        keys = self.due_keys(now)
        if not keys:
            return
        try:
            datas = await self.read_curves(keys)
        except Exception as e:
            self.stats["err"] += 1; log.info(f"rpc {type(e).__name__} {str(e)[:80]}")
            await asyncio.sleep(2); return
        if datas:
            self.apply(datas, self.now())

    # --- the rule
    def apply(self, datas, now):
        by_curve = {p["curve"]: p for p in self.pos.values()}
        self.con.execute("BEGIN")
        try:
            for curve, data in datas.items():
                p = by_curve.get(curve)
                if p is None:
                    continue
                cv = decode_curve(data)
                if p["state"] == "pending":
                    self._enter(p, cv, now)
                else:
                    self._manage(p, cv, now)
        finally:
            self.con.execute("COMMIT")

    def _end(self, p):
        self.pos.pop(p["mint"], None)

    def _enter(self, p, cv, now):
        lag = now - p["create_ts"]
        if now - p["target"] > ENTRY_MAX_LATE_S:
            self.stats["late"] += 1
            self.con.execute("UPDATE trades SET status='no_entry', why=?, entry_lag=? WHERE id=?",
                             ("read too late: free RPC could not keep up", lag, p["id"])); return self._end(p)
        if cv is None or not cv["vt"]:
            p["next"] = now + 1.0                  # account not visible yet: try again until it is too late
            return
        if cv["complete"] or not cv["quote_ok"]:
            self.con.execute("UPDATE trades SET status='no_entry', why=?, entry_lag=? WHERE id=?",
                             ("curve complete" if cv["complete"] else "non-SOL quote", lag, p["id"])); return self._end(p)
        sol_usd = self.sol_usd
        ticket_sol = TICKET_USD / sol_usd
        toks = buy_tokens(cv, ticket_sol)
        px = spot(cv)
        p.update(state="open", entry_ts=now, ticket_usd=TICKET_USD, ticket_sol=ticket_sol, sol_usd=sol_usd, tokens=toks, entry_px=ticket_sol / toks,
                 peak=px, trough=px, spot0=px, last=(cv["vs"], cv["vt"]), last_change=now, cut={}, miss_since=None, next=now + 1.0)
        self.con.execute("UPDATE trades SET status='open', entry_ts=?, entry_lag=?, entry_px=?, spot0=?, ticket_usd=?, ticket_sol=?, sol_usd=?, tokens=? WHERE id=?",
                         (now, lag, p["entry_px"], px, TICKET_USD, ticket_sol, sol_usd, toks, p["id"]))
        self.stats["entered"] += 1

    def _manage(self, p, cv, now):
        age = now - p["entry_ts"]
        if cv is None or not cv["vt"]:
            p["miss_since"] = p.get("miss_since") or now
            p["next"] = now + 5.0
            if now - p["miss_since"] >= GONE_S or age >= MAX_AGE_S:
                self._stuck(p, now, "gone")
            return
        p["miss_since"] = None
        if (cv["vs"], cv["vt"]) != p["last"]:
            p["last"], p["last_change"] = (cv["vs"], cv["vt"]), now
        px = spot(cv)
        p["peak"], p["trough"] = max(p["peak"], px), min(p["trough"], px)
        pnl = net_pnl_usd(p["ticket_usd"], p["sol_usd"], p["tokens"], cv)
        p["pnl"], p["cv"] = pnl, cv
        for col, a in CUTS:                                   # net value if we had cut here
            if col not in p["cut"] and age >= a:
                p["cut"][col] = pnl
        if p["state"] == "exiting":
            p["next"] = now + 1.0
            if now >= p["exit_at"]:
                return self._sell(p, cv, px, pnl, now)
            return
        if cv["complete"]:
            return self._stuck(p, now, "migrated") if pnl <= 0 else self._trigger(p, pnl, now)
        if age >= HOLD_S and pnl > 0:
            return self._trigger(p, pnl, now)
        if age >= HOLD_S and p.get("first_check") is None:
            p["first_check"] = now
        if now - p["last_change"] >= DEAD_S:
            return self._stuck(p, now, "dead")
        if age >= MAX_AGE_S:
            return self._stuck(p, now, "max_age")
        p["next"] = now + next_poll_s(age)
        if now - p.get("saved_at", 0) >= 60:                  # mark-to-market for the summary (batched in one transaction per read)
            p["saved_at"] = now
            self.con.execute("UPDATE trades SET last_pnl=? WHERE id=?", (pnl, p["id"]))
        self._save_cuts(p)

    def _save_cuts(self, p):
        new = {c: v for c, v in p["cut"].items() if not p.get("saved", {}).get(c)}
        if new:
            sets = ",".join(f"{c}=?" for c in new)
            self.con.execute(f"UPDATE trades SET {sets} WHERE id=?", list(new.values()) + [p["id"]])
            p.setdefault("saved", {}).update({c: True for c in new})

    def _trigger(self, p, pnl, now):
        kind = "up20" if p.get("first_check") is None else "up_later"
        p.update(state="exiting", exit_at=now + EXIT_LAT_S, trig_kind=kind, trig_pnl=pnl, trig_ts=now, next=now + EXIT_LAT_S)
        self.con.execute("UPDATE trades SET status='exiting', trig_ts=?, trig_pnl=?, trig_kind=? WHERE id=?", (now, pnl, kind, p["id"]))

    def _finish(self, p, status, reason, px, pnl, now):
        age = now - p["entry_ts"]
        for col, _a in CUTS:                                  # cut variants after a final value: realized / frozen mark
            if col not in p["cut"]:
                p["cut"][col] = pnl
        self.con.execute("UPDATE trades SET status=?, exit_ts=?, exit_px=?, exit_reason=?, pnl_usd=?, pnl_pct=?, hold_s=?, peak_pct=?, trough_pct=?,"
                         " last_pnl=?, v20s=?, v1m=?, v5m=?, v15m=?, v1h=?, v4h=?, trig_kind=COALESCE(trig_kind, ?) WHERE id=?",
                         (status, now, px, reason, pnl, 100.0 * pnl / p["ticket_usd"], age,
                          100.0 * (p["peak"] / p["spot0"] - 1), 100.0 * (p["trough"] / p["spot0"] - 1), pnl,
                          *[p["cut"].get(c) for c, _ in CUTS], None, p["id"]))
        self.stats["sold" if status == "sold" else "stuck"] += 1
        self._end(p)

    def _sell(self, p, cv, px, pnl, now):
        # cut values recorded before the sell stay as they were; later ones equal the realized result (we are out)
        self._finish(p, "sold", p["trig_kind"], px, pnl, now)

    def _stuck(self, p, now, why):
        cv = p.get("cv")
        pnl = net_pnl_usd(p["ticket_usd"], p["sol_usd"], p["tokens"], cv) if cv else -p["ticket_usd"] - 2 * TX_FEE_USD
        px = spot(cv) if cv else 0.0
        self._finish(p, "stuck", why, px, pnl, now)

    def heartbeat(self):
        hb = dict(self.stats, tracked=len(self.pos), sol_usd=self.sol_usd, ts=time.time())
        self.con.execute("INSERT OR REPLACE INTO meta VALUES('heartbeat', ?)", (json.dumps(hb),))
        self.con.execute("INSERT OR REPLACE INTO meta VALUES('summary', ?)", (json.dumps(summary(self.con)),))
        return hb

    def prune(self, now, days=60):
        self.con.execute("DELETE FROM trades WHERE status IN ('no_entry') AND create_ts<?", (now - 7 * 86400,))
        self.con.execute("DELETE FROM trades WHERE create_ts<?", (now - days * 86400,))


def recover(con, now):
    """Restart: unfilled pending entries cannot be priced honestly -> no_entry; open/exiting positions are reloaded (see load_open)."""
    con.execute("UPDATE trades SET status='no_entry', why='restart before entry' WHERE status='pending'")


def load_open(sw, now):
    for r in sw.con.execute("SELECT * FROM trades WHERE status IN ('open','exiting')").fetchall():
        r = dict(r)
        cut = {c: r[c] for c, _ in CUTS if r.get(c) is not None}
        sw.pos[r["mint"]] = {"id": r["id"], "mint": r["mint"], "curve": r["curve"], "state": "open", "create_ts": r["create_ts"], "name": r["name"],
                             "entry_ts": r["entry_ts"], "ticket_usd": r["ticket_usd"], "ticket_sol": r["ticket_sol"], "sol_usd": r["sol_usd"],
                             "tokens": r["tokens"], "peak": r["spot0"], "trough": r["spot0"], "spot0": r["spot0"], "last": None,
                             "last_change": now, "cut": cut, "saved": {c: True for c in cut}, "miss_since": None, "next": now + 2.0,
                             "first_check": now}


async def feed_loop(sw):
    import websockets
    back = 2
    while True:
        try:
            async with websockets.connect(FEED, max_size=2 ** 20, open_timeout=15, ping_interval=20, ping_timeout=20) as ws:
                await ws.send(json.dumps({"method": "subscribeNewToken"}))
                log.info("feed connected"); back = 2
                async for raw in ws:
                    try:
                        ev = json.loads(raw)
                    except ValueError:
                        continue
                    if ev.get("txType") == "create":
                        sw.on_create(ev)
        except Exception as e:
            sw.stats["reconnects"] += 1
            log.info(f"feed {type(e).__name__}; reconnect in {back}s")
        await asyncio.sleep(back); back = min(back * 2, 60)


async def price_loop(sw):
    while True:
        try:
            await sw.refresh_sol()
            await sw.tick()
        except Exception as e:
            log.info(f"tick error {type(e).__name__}: {str(e)[:120]}")
            await asyncio.sleep(2)
        await asyncio.sleep(0.2)


async def hb_loop(sw):
    n = 0
    while True:
        await asyncio.sleep(60)
        n += 1
        hb = sw.heartbeat()
        log.info("hb " + " ".join(f"{k}={v}" for k, v in hb.items() if k != "ts"))
        if n % 60 == 0:
            sw.prune(time.time())


async def main():
    setup_log()
    con = open_db()
    con.execute("INSERT OR REPLACE INTO meta VALUES('assumptions', ?)", (json.dumps(
        {"ticket_usd": TICKET_USD, "fee_pct_each_side": FEE_PCT, "tx_fee_usd_each": TX_FEE_USD, "entry_latency_s": ENTRY_LAT_S,
         "exit_latency_s": EXIT_LAT_S, "hold_s": HOLD_S, "dead_s": DEAD_S, "max_age_s": MAX_AGE_S, "price": "bonding-curve reads, public RPC"}),))
    recover(con, time.time())
    async with httpx.AsyncClient(headers={"User-Agent": "desk-sniper-wait/1"}) as http:
        sw = SniperWait(con, http)
        load_open(sw, time.time())
        log.info(f"start paper only ticket ${TICKET_USD:g} hold {HOLD_S:g}s entry_lat {ENTRY_LAT_S}s reloaded={len(sw.pos)}")
        await asyncio.gather(feed_loop(sw), price_loop(sw), hb_loop(sw))


if __name__ == "__main__":
    if "--summary" in sys.argv:
        print(format_summary(summary(open_db())))
    else:
        asyncio.run(main())
