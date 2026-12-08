"""DECISION 196 (owner t1075u): PAPER-ONLY pump.fun sniper. Measures what our real speed would catch on brand-new launches.

Never signs or sends a transaction, never loads a wallet or key, no GMGN, no paid data, no push / Telegram. Own DB
(sniper_paper.db), own unit (desk-sniper-paper). Does not import config / db / secrets.

Feed
  * New coins: PumpPortal free data websocket (wss://pumpportal.fun/api/data, subscribeNewToken). Keyless.
    (subscribeTokenTrade now needs a funded API key, so trades are NOT taken from PumpPortal.)
  * Prices of tracked coins: the pump.fun bonding-curve account itself, read with ONE batched HTTP getMultipleAccounts
    (official public RPC, <=100 keys per call) on a small budget: at most 1 call per SNP_MIN_GAP_S (0.75 s), positions
    re-read every SNP_POLL_S (2 s), 60 s pause on any 429. No websocket, so the desk's RPC websocket hubs are untouched.
    Price = virtual SOL / virtual tokens (same decode as poolprice.price_in_quote 'pump_curve').

Simulation (per coin, two entries: 1.5 s and 3 s after PumpPortal delivered the create)
  * Entry = $25 of SOL (SOL/USD from Coinbase, Kraken fallback, every 10 min) bought INTO the curve read at that moment:
    1% fee in, constant-product impact on the virtual reserves. Exit = tokens sold back into the curve read at exit,
    1% fee out (2% round trip) + $0.28 network/priority fees per trade.
  * Exits, first hit: trailing take-profit (qf_trail: arm +20%, sell at max(peak -10%, +20%), never on the arming tick),
    stop -40%, dead (curve reserves unchanged for 3 min), max hold 10 min, migrated (curve complete -> last value).
    % levels are on the spot price vs the entry cost basis (as the desk does).
  * Every coin seen is logged with its filter decision; ALL coins get simulated entries (cap permitting) so the report
    can compare 'all' with 'filtered'. Cap: SNP_MAX_COINS tracked coins (default 40 coins = up to 80 positions; one
    batched read covers them all). Coins over the cap are logged as skipped_cap.
"""
from __future__ import annotations
import asyncio, base64, json, os, re, sqlite3, struct, time, logging
import httpx, websockets
from qf_trail import check as trail_check, trail_stop_px

E = lambda k, d: type(d)(os.environ.get(k, d))
DB_PATH = E("SNP_DB", "/opt/desk/sniper_paper.db")
FEED = E("SNP_FEED", "wss://pumpportal.fun/api/data")
RPC = E("SNP_RPC", "https://api.mainnet-beta.solana.com")
TICKET_USD = E("SNP_TICKET_USD", 25.0)
FEE_PCT = E("SNP_FEE_PCT", 1.0)            # each way -> 2% round trip
FIXED_FEE_USD = E("SNP_FIXED_FEE_USD", 0.28)
DELAYS = tuple(float(x) for x in E("SNP_DELAYS", "1.5,3").split(","))
ARM_PCT = E("SNP_ARM_PCT", 20.0)
TRAIL_PCT = E("SNP_TRAIL_PCT", 10.0)
STOP_PCT = E("SNP_STOP_PCT", 40.0)
MAX_HOLD_S = E("SNP_MAX_HOLD_S", 600.0)
DEAD_S = E("SNP_DEAD_S", 180.0)
MAX_COINS = E("SNP_MAX_COINS", 40)
POLL_S = E("SNP_POLL_S", 2.0)
MIN_GAP_S = E("SNP_MIN_GAP_S", 0.75)
BACKOFF_429_S = E("SNP_BACKOFF_429_S", 60.0)
ENTRY_LATE_S = E("SNP_ENTRY_LATE_S", 2.0)  # an entry read more than this late (rate limit / backoff) is recorded as no_entry
# filter thresholds (cheap, from the create event)
F_DEV_MAX_SOL = E("SNP_F_DEV_MAX_SOL", 2.0)
F_PUMP_MAX_PCT = E("SNP_F_PUMP_MAX_PCT", 100.0)   # at entry: spot already > +100% over the create price -> fail (curve state)
F_CREATOR_WINDOW_S = 3600.0

log = logging.getLogger("sniper")
PUMP_CURVE_LEN = 49
WSOL = "So11111111111111111111111111111111111111112"


# ---------------- pure helpers (tested in tests/test_sniper_paper.py)
def u64(d, off):
    return struct.unpack_from("<Q", d, off)[0]


def decode_curve(data: bytes):
    """-> dict(vt, vs, complete, quote_ok) with vt/vs in whole tokens / SOL, or None. Layout as poolprice ('pump_curve')."""
    if not data or len(data) < PUMP_CURVE_LEN:
        return None
    vt, vs = u64(data, 8) / 1e6, u64(data, 16) / 1e9
    quote_ok = True
    if len(data) >= 115:                       # newer curves carry a quote mint at 83 (poolprice.curve_quote)
        from solana import b58encode
        q = b58encode(data[83:115])
        quote_ok = q in (WSOL, "11111111111111111111111111111111")
    return {"vt": vt, "vs": vs, "complete": bool(data[48]), "quote_ok": quote_ok}


def spot(c):
    return c["vs"] / c["vt"] if c and c["vt"] else 0.0


def buy_tokens(c, sol_in, fee_pct=FEE_PCT):
    x = sol_in * (1 - fee_pct / 100.0)
    k = c["vs"] * c["vt"]
    return c["vt"] - k / (c["vs"] + x)


def sell_sol(c, tokens, fee_pct=FEE_PCT):
    k = c["vs"] * c["vt"]
    out = c["vs"] - k / (c["vt"] + tokens)
    return out * (1 - fee_pct / 100.0)


def pnl(ticket_sol, sol_back, sol_usd, fixed=FIXED_FEE_USD):
    pct = (sol_back / ticket_sol - 1.0) * 100.0
    usd = (sol_back - ticket_sol) * sol_usd - fixed
    return pct, usd


def exit_check(p, c, now):
    """p = position dict (entry_px, entry_ts, st, last_change_ts); c = current curve. -> reason | None."""
    px = spot(c)
    if c["complete"]:
        return "migrated"
    p["st"]["live"] = True
    if trail_check(p["entry_px"], px, ARM_PCT, TRAIL_PCT, p["st"]):
        return "trail"
    if px <= p["entry_px"] * (1 - STOP_PCT / 100.0):
        return "stop"
    if now - p["last_change_ts"] >= DEAD_S:
        return "dead"
    if now - p["entry_ts"] >= MAX_HOLD_S:
        return "max_hold"
    return None


_SYM = re.compile(r"^[A-Za-z0-9$._-]{2,10}$")
_BAD = re.compile(r"(test|rug|scam|honeypot|airdrop|giveaway|free\s*sol)", re.I)


def filter_coin(ev, creator_recent: int, symbol_recent: int = 0) -> tuple[bool, str]:
    """Cheap create-event checks. -> (pass, why). The curve-state check is applied at entry (entry_filter)."""
    why = []
    if ev.get("pool", "pump") != "pump":
        why.append(f"pool={ev.get('pool')}")
    if ev.get("is_mayhem_mode"):
        why.append("mayhem")
    dev = float(ev.get("solAmount") or 0)
    if dev > F_DEV_MAX_SOL:
        why.append(f"dev_buy {dev:.2f}>{F_DEV_MAX_SOL:g} SOL")
    sym, name = str(ev.get("symbol") or ""), str(ev.get("name") or "")
    if not _SYM.match(sym):
        why.append("symbol")
    if not (2 <= len(name) <= 32) or not name.isprintable() or not name.isascii():
        why.append("name")
    if _BAD.search(name) or _BAD.search(sym):
        why.append("bad_word")
    if not ev.get("uri"):
        why.append("no_uri")
    if creator_recent > 0:
        why.append(f"serial_creator x{creator_recent}")
    if symbol_recent > 0:                      # copycat spam: same ticker launched again within the hour
        why.append(f"dup_symbol x{symbol_recent}")
    return (not why), ",".join(why) or "ok"


def entry_filter(create_px, px) -> tuple[bool, str]:
    if create_px and px > create_px * (1 + F_PUMP_MAX_PCT / 100.0):
        return False, f"already +{(px / create_px - 1) * 100:.0f}%"
    return True, "ok"


# ---------------- storage
SCHEMA = """
CREATE TABLE IF NOT EXISTS coins(mint TEXT PRIMARY KEY, seen_ts REAL, name TEXT, symbol TEXT, creator TEXT, dev_sol REAL,
  vs0 REAL, vt0 REAL, pool TEXT, mayhem INT, filter_pass INT, filter_why TEXT, tracked INT, skip_why TEXT, sig TEXT);
CREATE TABLE IF NOT EXISTS positions(id INTEGER PRIMARY KEY AUTOINCREMENT, mint TEXT, delay REAL, filter_pass INT, status TEXT,
  target_ts REAL, entry_ts REAL, entry_lag REAL, entry_px REAL, ticket_sol REAL, tokens REAL, sol_usd REAL, entry_why TEXT,
  exit_ts REAL, exit_px REAL, exit_reason TEXT, sol_back REAL, pnl_pct REAL, pnl_usd REAL, peak_pct REAL, hold_s REAL);
CREATE INDEX IF NOT EXISTS pos_mint ON positions(mint);
CREATE INDEX IF NOT EXISTS coins_ts ON coins(seen_ts);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
"""


def open_db(path=DB_PATH):
    con = sqlite3.connect(path, isolation_level=None)
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    return con


class Sniper:
    def __init__(self, con, http=None):
        self.con = con
        self.http = http
        self.coins = {}            # mint -> {curve, create_px, last_vs, last_vt, last_change_ts, positions: [p], pending: [p]}
        self.sol_usd = 0.0
        self.sol_usd_ts = 0.0
        self.last_call = 0.0
        self.last_poll = 0.0
        self.pause_until = 0.0
        self.stats = {"seen": 0, "calls": 0, "429": 0, "err": 0, "ws_reconnects": 0, "opened": 0, "closed": 0}
        self.creators = {}         # creator -> [ts]
        self.symbols = {}          # upper(symbol) -> [ts]

    # ----- feed
    def on_create(self, ev, now=None):
        now = now or time.time()
        mint = ev.get("mint")
        if not mint or ev.get("txType") != "create":
            return
        self.stats["seen"] += 1
        cr = ev.get("traderPublicKey") or ""
        recent = [t for t in self.creators.get(cr, []) if now - t < F_CREATOR_WINDOW_S]
        sk = str(ev.get("symbol") or "").strip().upper()
        srecent = [t for t in self.symbols.get(sk, []) if now - t < F_CREATOR_WINDOW_S]
        ok, why = filter_coin(ev, len(recent), len(srecent))
        self.creators[cr] = (recent + [now])[-5:]
        self.symbols[sk] = (srecent + [now])[-5:]
        if len(self.creators) > 20000 or len(self.symbols) > 20000:
            self.creators = {k: v for k, v in self.creators.items() if now - v[-1] < F_CREATOR_WINDOW_S}
            self.symbols = {k: v for k, v in self.symbols.items() if now - v[-1] < F_CREATOR_WINDOW_S}
        vs0, vt0 = float(ev.get("vSolInBondingCurve") or 0), float(ev.get("vTokensInBondingCurve") or 0)
        curve = ev.get("bondingCurveKey")
        tracked, skip = 1, None
        if ev.get("pool", "pump") != "pump" or not curve:
            tracked, skip = 0, "not_pump_curve"
        elif len(self.coins) >= MAX_COINS:
            tracked, skip = 0, "skipped_cap"
        self.con.execute("INSERT OR IGNORE INTO coins VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (mint, now, str(ev.get("name"))[:64], str(ev.get("symbol"))[:20], cr, float(ev.get("solAmount") or 0),
                          vs0, vt0, ev.get("pool", "pump"), int(bool(ev.get("is_mayhem_mode"))), int(ok), why, tracked, skip,
                          ev.get("signature")))
        if not tracked:
            return
        pend = []
        for d in DELAYS:
            cur = self.con.execute("INSERT INTO positions(mint, delay, filter_pass, status, target_ts) VALUES(?,?,?,?,?)",
                                   (mint, d, int(ok), "pending", now + d))
            pend.append({"id": cur.lastrowid, "delay": d, "target": now + d, "fpass": ok})
        self.coins[mint] = {"curve": curve, "create_px": vs0 / vt0 if vt0 else 0.0, "last": (vs0, vt0),
                            "last_change_ts": now, "seen_ts": now, "pending": pend, "open": [], "sym": ev.get("symbol")}

    # ----- price reads
    async def read_curves(self, keys):
        """-> {curve_key: bytes|None}. Batched, budgeted, 429 -> pause."""
        out = {}
        for i in range(0, len(keys), 100):
            chunk = keys[i:i + 100]
            body = {"jsonrpc": "2.0", "id": 1, "method": "getMultipleAccounts",
                    "params": [chunk, {"encoding": "base64", "commitment": "processed"}]}
            self.stats["calls"] += 1
            self.last_call = time.time()
            r = await self.http.post(RPC, json=body, timeout=6)
            if r.status_code == 429:
                self.stats["429"] += 1
                self.pause_until = time.time() + BACKOFF_429_S
                log.warning("rpc 429 -> pause %ss", BACKOFF_429_S)
                return out
            r.raise_for_status()
            vals = (r.json().get("result") or {}).get("value") or []
            for k, v in zip(chunk, vals):
                out[k] = base64.b64decode(v["data"][0]) if v else None
        return out

    async def refresh_sol(self):
        if time.time() - self.sol_usd_ts < 600 and self.sol_usd:
            return
        for url, f in (("https://api.coinbase.com/v2/prices/SOL-USD/spot", lambda j: j["data"]["amount"]),
                       ("https://api.kraken.com/0/public/Ticker?pair=SOLUSD", lambda j: list(j["result"].values())[0]["c"][0])):
            try:
                r = await self.http.get(url, timeout=6)
                v = float(f(r.json()))
                if v > 0:
                    self.sol_usd, self.sol_usd_ts = v, time.time()
                    return
            except Exception as e:  # noqa
                log.warning("sol price %s: %s", url[:30], type(e).__name__)

    def _due(self, now):
        entry_due = any(p["target"] <= now for c in self.coins.values() for p in c["pending"])
        pos_due = any(c["open"] for c in self.coins.values()) and now - self.last_poll >= POLL_S
        return entry_due or pos_due

    async def tick(self, now=None):
        now = now or time.time()
        if now < self.pause_until or now - self.last_call < MIN_GAP_S or not self._due(now) or not self.sol_usd:
            self._expire_late(now)
            return
        keys = [c["curve"] for c in self.coins.values() if c["open"] or any(p["target"] <= now for p in c["pending"])]
        try:
            datas = await self.read_curves(keys)
        except Exception as e:
            self.stats["err"] += 1
            log.warning("rpc %s %s", type(e).__name__, str(e)[:80])
            self.pause_until = time.time() + 5
            return
        if not datas:
            return
        self.apply(datas, time.time())

    def _expire_late(self, now):
        for mint, c in list(self.coins.items()):
            for p in list(c["pending"]):
                if now - p["target"] > ENTRY_LATE_S:
                    c["pending"].remove(p)
                    self.con.execute("UPDATE positions SET status='no_entry', entry_why='read too late (rate limit)' WHERE id=?", (p["id"],))
            self._gc(mint, c)

    def apply(self, datas, now):
        self.last_poll = now
        for mint, c in list(self.coins.items()):
            if c["curve"] not in datas:
                continue
            cv = decode_curve(datas[c["curve"]])
            if cv is None or not cv["vt"]:
                for p in c["pending"]:
                    if p["target"] <= now:
                        self.con.execute("UPDATE positions SET status='no_entry', entry_why='curve unreadable' WHERE id=?", (p["id"],))
                c["pending"] = [p for p in c["pending"] if p["target"] > now]
                for p in list(c["open"]):           # curve gone / unreadable: can't price it honestly -> abandoned after max hold
                    if now - p["entry_ts"] >= MAX_HOLD_S:
                        c["open"].remove(p)
                        self.con.execute("UPDATE positions SET status='abandoned', entry_why='curve unreadable' WHERE id=?", (p["id"],))
                self._gc(mint, c)
                continue
            if (cv["vs"], cv["vt"]) != c["last"]:
                c["last"], c["last_change_ts"] = (cv["vs"], cv["vt"]), now
            px = spot(cv)
            for p in [p for p in c["pending"] if p["target"] <= now]:
                c["pending"].remove(p)
                self._enter(mint, c, p, cv, px, now)
            for p in list(c["open"]):
                pk = max(p["peak"], px)
                p["peak"] = pk
                p["last_change_ts"] = c["last_change_ts"]
                r = exit_check(p, cv, now)
                if r:
                    self._exit(c, p, cv, px, now, r)
            self._gc(mint, c)

    def _enter(self, mint, c, p, cv, px, now):
        lag = now - (p["target"] - p["delay"])
        if cv["complete"] or not cv["quote_ok"]:
            self.con.execute("UPDATE positions SET status='no_entry', entry_ts=?, entry_lag=?, entry_why=? WHERE id=?",
                             (now, lag, "complete" if cv["complete"] else "non-SOL quote", p["id"]))
            return
        ok, why = entry_filter(c["create_px"], px)
        fpass = p["fpass"] and ok
        ticket = TICKET_USD / self.sol_usd
        toks = buy_tokens(cv, ticket)
        entry_px = ticket / toks
        self.con.execute("UPDATE positions SET status='open', entry_ts=?, entry_lag=?, entry_px=?, ticket_sol=?, tokens=?, sol_usd=?,"
                         " entry_why=?, filter_pass=? WHERE id=?",
                         (now, lag, entry_px, ticket, toks, self.sol_usd, why, int(fpass), p["id"]))
        p.update(entry_px=entry_px, entry_ts=now, ticket=ticket, tokens=toks, st={}, peak=px, last_change_ts=c["last_change_ts"],
                 spot0=px)
        c["open"].append(p)
        self.stats["opened"] += 1
        log.info("open #%s %s %s +%.1fs px=%.3g (create %+.0f%%) filter=%s", p["id"], c["sym"], mint[:6], lag, px,
                 (px / c["create_px"] - 1) * 100 if c["create_px"] else 0, int(fpass))

    def _exit(self, c, p, cv, px, now, reason):
        back = sell_sol(cv, p["tokens"])
        pct, usd = pnl(p["ticket"], back, self.sol_usd)
        peak_pct = (p["peak"] / p["entry_px"] - 1) * 100
        self.con.execute("UPDATE positions SET status='closed', exit_ts=?, exit_px=?, exit_reason=?, sol_back=?, pnl_pct=?, pnl_usd=?,"
                         " peak_pct=?, hold_s=? WHERE id=?",
                         (now, px, reason, back, pct, usd, peak_pct, now - p["entry_ts"], p["id"]))
        c["open"].remove(p)
        self.stats["closed"] += 1
        log.info("close #%s %s %s %s %+.1f%% $%+.2f peak %+.0f%% hold %.0fs", p["id"], c["sym"], reason, p["delay"], pct, usd,
                 peak_pct, now - p["entry_ts"])

    def _gc(self, mint, c):
        if not c["pending"] and not c["open"]:
            self.coins.pop(mint, None)

    def heartbeat(self):
        n_open = sum(len(c["open"]) for c in self.coins.values())
        hb = dict(self.stats, tracked=len(self.coins), open=n_open, sol_usd=self.sol_usd, ts=time.time())
        self.con.execute("INSERT OR REPLACE INTO meta VALUES('heartbeat', ?)", (json.dumps(hb),))
        return hb


async def feed_loop(sn: Sniper):
    backoff = 2
    while True:
        try:
            async with websockets.connect(FEED, max_size=2 ** 20, open_timeout=15, ping_interval=20, ping_timeout=20) as ws:
                await ws.send(json.dumps({"method": "subscribeNewToken"}))
                log.info("feed connected")
                backoff = 2
                async for raw in ws:
                    try:
                        ev = json.loads(raw)
                    except ValueError:
                        continue
                    if ev.get("txType") == "create":
                        sn.on_create(ev)
                    elif ev.get("message") or ev.get("errors"):
                        log.info("feed: %s", str(ev)[:160])
        except Exception as e:
            sn.stats["ws_reconnects"] += 1
            log.warning("feed %s %s; reconnect in %ss", type(e).__name__, str(e)[:80], backoff)
        await asyncio.sleep(backoff)
        backoff = min(backoff * 2, 60)


async def price_loop(sn: Sniper):
    while True:
        try:
            await sn.refresh_sol()
            await sn.tick()
        except Exception as e:  # never die
            log.exception("tick: %s", e)
            await asyncio.sleep(2)
        await asyncio.sleep(0.25)


async def hb_loop(sn: Sniper):
    while True:
        await asyncio.sleep(60)
        hb = sn.heartbeat()
        log.info("hb seen=%s tracked=%s open=%s opened=%s closed=%s calls=%s 429=%s err=%s reconnects=%s sol=$%.2f",
                 hb["seen"], hb["tracked"], hb["open"], hb["opened"], hb["closed"], hb["calls"], hb["429"], hb["err"],
                 hb["ws_reconnects"], hb["sol_usd"])


def recover(con):
    """Positions left pending/open by a restart can't be priced honestly -> mark them abandoned (excluded from the report)."""
    con.execute("UPDATE positions SET status='abandoned' WHERE status IN ('pending','open')")


async def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    for n in ("httpx", "httpcore", "websockets"):
        logging.getLogger(n).setLevel(logging.WARNING)
    con = open_db()
    recover(con)
    async with httpx.AsyncClient(headers={"User-Agent": "desk-sniper-paper/1"}) as http:
        sn = Sniper(con, http)
        log.info("start: paper only, ticket $%g, delays %s, arm %g trail %g stop %g max_hold %gs dead %gs cap %s rpc %s",
                 TICKET_USD, DELAYS, ARM_PCT, TRAIL_PCT, STOP_PCT, MAX_HOLD_S, DEAD_S, MAX_COINS, RPC)
        await asyncio.gather(feed_loop(sn), price_loop(sn), hb_loop(sn))


if __name__ == "__main__":
    asyncio.run(main())
