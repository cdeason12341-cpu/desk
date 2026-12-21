#!/usr/bin/env python3
"""D218 desk-pullback-paper: forward PAPER test of pullback / reclaim / breakout (owner spec t1138ua0).

PAPER ONLY. No orders, no wallet, no signing, no GMGN, no Helius, no push. Writes only /opt/desk/data/paper_3strats.db.
desk.db is opened read-only (migration backfill).

Data (all free / keyless):
  * Discovery: PumpPortal websocket subscribeMigration (pump.fun graduations; message has mint, no pool address) plus a
    read-only backfill from desk.db coins (pool_label 'pump-amm') for migrations missed while disconnected.
    Pool = canonical PumpSwap pool PDA ["pool", 0u16, pool-authority(mint), mint, WSOL]; verified with getAccountInfo.
  * 1m bars: public Solana RPC websocket logsSubscribe(mentions=[pool]); pump-amm Buy/Sell events in the program logs
    give pre-trade reserves and amounts -> post-trade price (SOL per token) and SOL volume. USD = x SOL/USD (Coinbase spot).
    Bars are built only from minutes with >= 1 swap (a minute without swaps has no bar, like trade-based OHLCV).
  * Executable quotes: Jupiter lite-api quote (SOL -> token for $10, token -> SOL), timestamped.
"""
from __future__ import annotations
import asyncio, base64, collections, json, os, resource, sqlite3, struct, sys, time, traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import paper_3strats_core as C

DB = os.environ.get("P3_DB", "/opt/desk/data/paper_3strats.db")
DESK_DB = "/opt/desk/desk.db"
PP_WS = "wss://pumpportal.fun/api/data"
RPC_WSS = ("wss://solana-rpc.publicnode.com", "wss://api.mainnet-beta.solana.com")
RPC_HTTP = "https://solana-rpc.publicnode.com"
JUP = "https://lite-api.jup.ag/swap/v1/quote"
SOL = "So11111111111111111111111111111111111111112"
PUMP = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
PAMM = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"
D_BUY, D_SELL = bytes.fromhex("67f4521f2cf57777"), bytes.fromhex("3e2f370aa503dc2a")
CLOSE_AFTER_S = 3.0            # finalize minute m at m+60+3s (log arrival lag)
MAX_POOLS = int(os.environ.get("P3_MAX_POOLS", 150))
TRACK_AFTER_MIG_S = 3600 + 23 * 60 + 120   # last signal at +60m, +2 delay, 15 bars, +2 delay exit
BASE_FEE_LAMPORTS = 5000       # one signature
PRIO_FEE_LAMPORTS = int(os.environ.get("P3_PRIO_LAMPORTS", 100000))   # assumed priority fee per tx (estimate, ~0.0001 SOL)
SELL_RETRY_MAX = 10
QUOTE_GAP_WAIT_S = 45          # quote scenario: a monitored bar still missing this long after its minute ended -> gap

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS coins(mint TEXT PRIMARY KEY, pool TEXT, name TEXT, source TEXT, migrated_at REAL, first_seen REAL,
  status TEXT, note TEXT, coin_is_base INTEGER, dec_mint INTEGER, n_swaps INTEGER DEFAULT 0, n_bars INTEGER DEFAULT 0,
  subscribed_at REAL, ended_at REAL);
CREATE TABLE IF NOT EXISTS bars(mint TEXT, t INTEGER, o REAL, h REAL, l REAL, c REAL, v REAL, n INTEGER, o_sol REAL, c_sol REAL,
  sol_usd REAL, finalized_at REAL, PRIMARY KEY(mint, t)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS signals(id INTEGER PRIMARY KEY, mint TEXT, strategy TEXT, signal_bar INTEGER, signal_close_ts INTEGER,
  detected_at REAL, detect_lag_s REAL, o REAL, h REAL, l REAL, c REAL, v REAL, window_json TEXT, UNIQUE(mint, strategy));
CREATE TABLE IF NOT EXISTS trades(id INTEGER PRIMARY KEY, signal_id INTEGER, mint TEXT, strategy TEXT, mode TEXT, status TEXT,
  skip_reason TEXT, delay INTEGER, t_fill INTEGER, entry_px REAL, entry_ts REAL, tokens REAL, peak REAL, k_next INTEGER DEFAULT 0,
  trigger_reason TEXT, trigger_bar INTEGER, trigger_close REAL, t_exit INTEGER, exit_px REAL, exit_ts REAL, exit_reason TEXT,
  r REAL, net_025 REAL, net_05 REAL, closed_at REAL, UNIQUE(signal_id, mode));
CREATE TABLE IF NOT EXISTS quotes(id INTEGER PRIMARY KEY, trade_id INTEGER, signal_id INTEGER, mint TEXT, strategy TEXT, side TEXT,
  attempt INTEGER, req_ts REAL, resp_ts REAL, latency_ms REAL, http_status INTEGER, ok INTEGER, in_mint TEXT, out_mint TEXT,
  in_amount TEXT, out_amount TEXT, price_impact_pct REAL, route TEXT, eff_price_usd REAL, sol_usd REAL, base_fee_lamports INTEGER,
  prio_fee_lamports INTEGER, error TEXT);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, ts REAL, kind TEXT, detail TEXT);
CREATE INDEX IF NOT EXISTS trades_mode ON trades(strategy, mode, status);
"""


def log(*a):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)


B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"; B58I = {c: i for i, c in enumerate(B58)}


def b58e(b: bytes) -> str:
    n = int.from_bytes(b, "big"); s = ""
    while n:
        n, r = divmod(n, 58); s = B58[r] + s
    return "1" * (len(b) - len(b.lstrip(b"\0"))) + s


def decode_event(raw: bytes):
    if len(raw) < 8 + 14 * 8 + 7 * 32 + 16:
        return None
    d = raw[:8]
    if d not in (D_BUY, D_SELL):
        return None
    u = struct.unpack_from("<q13Q", raw, 8); off = 8 + 14 * 8
    pool = b58e(raw[off: off + 32])
    is_buy = d == D_BUY
    vq = 0
    try:                                   # appended virtual_quote_reserves (i128): effective quote = vault quote + vq
        p = off + 32 * 7 + 16              # after coin_creator + creator fee bps/fee
        if is_buy:
            p += 1 + 8 * 4                 # track_volume, total_unclaimed, total_claimed, current_sol_volume, last_update
            p += 8                         # min_base_amount_out
            ln = struct.unpack_from("<I", raw, p)[0]
            p += 4 + ln                    # ix_name string
        p += 32                            # cashback bps/fee, buyback bps/fee
        if len(raw) >= p + 16:
            vq = int.from_bytes(raw[p:p + 16], "little", signed=True)
    except Exception:
        vq = 0
    return dict(side="buy" if is_buy else "sell", ev_ts=u[0], base_amt=u[1], pool_base_pre=u[5], pool_quote_pre=u[6],
                quote_amt=u[12], pool=pool, vq=vq)


class Coin:
    def __init__(self, mint, pool, migrated_at, first_seen, name=None):
        self.mint, self.pool, self.migrated_at, self.first_seen, self.name = mint, pool, migrated_at, first_seen, name
        self.bars = {}                  # t -> [t,o,h,l,c,v]  (USD)
        self.cur = {}                   # t -> building bar dict
        self.final_upto = 0             # last finalized minute start
        self.coin_is_base = None
        self.dec_mint = 6
        self.seen_sigs = collections.deque(maxlen=4000); self.seen_set = set()
        self.n_swaps = 0
        self.subscribed_at = None
        self.last_close_checked = 0
        self.dirty_signals = []


class Engine:
    def __init__(self):
        os.makedirs(os.path.dirname(DB), exist_ok=True)
        self.db = sqlite3.connect(DB, timeout=30)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.coins: dict[str, Coin] = {}
        self.pool2mint: dict[str, str] = {}
        self.want_pools: set[str] = set()
        self.sol_usd = None; self.sol_ts = 0.0
        self.stats = collections.Counter()
        self.http = None
        self.started = time.time()
        self.quote_lock = asyncio.Lock()
        self.last_quote = 0.0
        self.tasks = set()
        self.pending_quotes = []

    # ------------------------------------------------------------ db helpers
    def ev(self, kind, detail=""):
        self.db.execute("INSERT INTO events(ts,kind,detail) VALUES(?,?,?)", (time.time(), kind, str(detail)[:500]))
        self.db.commit(); log(kind, detail)

    def meta(self, k, v=None):
        if v is None:
            r = self.db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone(); return r[0] if r else None
        self.db.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (k, str(v))); self.db.commit()

    def spawn(self, coro):
        t = asyncio.create_task(coro); self.tasks.add(t); t.add_done_callback(self.tasks.discard); return t

    # ------------------------------------------------------------ discovery
    def add_coin(self, mint, migrated_at, source, name=None, pool=None):
        if mint in self.coins or self.db.execute("SELECT 1 FROM coins WHERE mint=?", (mint,)).fetchone():
            return False
        now = time.time()
        if now - migrated_at > 900:       # too late to build the first-hour windows from scratch
            self.db.execute("INSERT OR IGNORE INTO coins(mint,pool,name,source,migrated_at,first_seen,status,note) VALUES(?,?,?,?,?,?,?,?)",
                            (mint, pool, name, source, migrated_at, now, "skipped", "discovered >15 min after migration"))
            self.db.commit(); self.stats["late_discovery"] += 1
            return False
        if len(self.want_pools) >= MAX_POOLS:
            self.db.execute("INSERT OR IGNORE INTO coins(mint,pool,name,source,migrated_at,first_seen,status,note) VALUES(?,?,?,?,?,?,?,?)",
                            (mint, pool, name, source, migrated_at, now, "skipped", "pool cap reached"))
            self.db.commit(); self.stats["cap_skip"] += 1
            return False
        if pool is None:
            import solana as S
            auth = S.find_program_address([b"pool-authority", S.b58decode(mint)], PUMP)
            pool = S.find_program_address([b"pool", (0).to_bytes(2, "little"), S.b58decode(auth), S.b58decode(mint), S.b58decode(SOL)], PAMM)
        c = Coin(mint, pool, migrated_at, now, name)
        self.coins[mint] = c; self.pool2mint[pool] = mint; self.want_pools.add(pool)
        self.db.execute("INSERT OR IGNORE INTO coins(mint,pool,name,source,migrated_at,first_seen,status) VALUES(?,?,?,?,?,?,?)",
                        (mint, pool, name, source, migrated_at, now, "tracking"))
        self.db.commit(); self.stats["discovered"] += 1
        log("discovered", source, mint, "migrated_at", int(migrated_at))
        return True

    async def pumpportal(self):
        import websockets
        back = 5
        while True:
            try:
                async with websockets.connect(PP_WS, max_size=2 ** 20, ping_interval=20, ping_timeout=20) as ws:
                    await ws.send(json.dumps({"method": "subscribeMigration"}))
                    log("pumpportal connected"); back = 5
                    async for raw in ws:
                        try:
                            m = json.loads(raw)
                        except Exception:
                            continue
                        if m.get("txType") == "migrate" and m.get("mint"):
                            self.add_coin(m["mint"], time.time(), "pumpportal", m.get("name"))
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.stats["pp_drops"] += 1
                log("pumpportal down", type(e).__name__, str(e)[:100], "retry", back)
                await asyncio.sleep(back); back = min(60, back * 2)

    def backfill_desk(self):
        """Migrations recorded by the desk scanner while our PumpPortal socket was down (read-only)."""
        try:
            d = sqlite3.connect(f"file:{DESK_DB}?mode=ro", uri=True, timeout=5)
            rows = d.execute("SELECT mint,pool,name,migrated_at,first_seen FROM coins WHERE pool_label='pump-amm' AND migrated_at>? ",
                             (max(self.started - 600, time.time() - 900),)).fetchall()
            d.close()
        except Exception as e:
            log("desk backfill error", type(e).__name__); return
        for mint, pool, name, mig, fs in rows:
            if mint in self.coins:
                continue
            if self.add_coin(mint, float(mig), "desk_db_backfill", name, pool):
                self.stats["backfilled"] += 1

    # ------------------------------------------------------------ pool verification
    async def verify_pools(self):
        import httpx
        while True:
            todo = [c for c in self.coins.values() if c.coin_is_base is None and c.pool]
            for k in range(0, len(todo), 10):     # publicnode allows <= 10 accounts per getMultipleAccounts
                chunk = todo[k:k + 10]
                try:
                    r = await self.http.post(RPC_HTTP, json={"jsonrpc": "2.0", "id": 1, "method": "getMultipleAccounts",
                                                             "params": [[c.pool for c in chunk], {"encoding": "base64", "commitment": "confirmed"}]})
                    vals = r.json()["result"]["value"]
                except Exception as e:
                    log("pool verify error", type(e).__name__); break
                for c, v in zip(chunk, vals):
                    if not v or v.get("owner") != PAMM:
                        if time.time() - c.first_seen > 120:
                            c.coin_is_base = -1
                            self.want_pools.discard(c.pool)
                            self.db.execute("UPDATE coins SET status='skipped', note='no canonical SOL-quoted PumpSwap pool (e.g. token-quoted pool)' WHERE mint=?", (c.mint,))
                            self.stats["pool_missing"] += 1
                        continue
                    raw = base64.b64decode(v["data"][0])
                    base, quote = b58e(raw[43:75]), b58e(raw[75:107])
                    if c.mint == base and quote == SOL:
                        c.coin_is_base = 1
                    elif c.mint == quote and base == SOL:
                        c.coin_is_base = 0
                    else:
                        c.coin_is_base = -1; self.want_pools.discard(c.pool)
                        self.db.execute("UPDATE coins SET status='skipped', note='pool not coin/SOL' WHERE mint=?", (c.mint,))
                        continue
                    self.db.execute("UPDATE coins SET coin_is_base=? WHERE mint=?", (c.coin_is_base, c.mint))
                self.db.commit()
                await asyncio.sleep(0.5)
            await asyncio.sleep(10)

    # ------------------------------------------------------------ swaps -> bars
    def on_log(self, pool, res):
        mint = self.pool2mint.get(pool)
        c = self.coins.get(mint) if mint else None
        if c is None:
            return
        val = res.get("value") or {}
        if val.get("err"):
            return
        sig = val.get("signature")
        if sig in c.seen_set:
            return
        if len(c.seen_sigs) == c.seen_sigs.maxlen:
            c.seen_set.discard(c.seen_sigs[0])
        c.seen_sigs.append(sig); c.seen_set.add(sig)
        now = time.time()
        logs = val.get("logs") or []
        for l in logs:
            if not l.startswith("Program data: "):
                continue
            try:
                e = decode_event(base64.b64decode(l[14:]))
            except Exception:
                e = None
            if not e or e["pool"] != pool:
                continue
            self.on_swap(c, e, now)

    def on_swap(self, c: Coin, e, now):
        if c.coin_is_base in (None, -1):
            return
        b0, q0, ba, qa = e["pool_base_pre"], e["pool_quote_pre"], e["base_amt"], e["quote_amt"]
        if e["side"] == "buy":      # pool terms: base leaves pool, quote enters pool
            b1, q1 = b0 - ba, q0 + qa
        else:
            b1, q1 = b0 + ba, q0 - qa
        if min(b1, q1, b0, q0) <= 0:
            return
        dm = 10 ** c.dec_mint
        if c.coin_is_base == 1:
            qe = q1 + (e.get("vq") or 0)    # effective quote reserves (PumpSwap virtual_quote_reserves, can be negative)
            if qe <= 0:
                return
            px_sol = (qe / 1e9) / (b1 / dm); sol_amt = qa / 1e9
        else:
            return
        if px_sol <= 0:
            return
        ts = e["ev_ts"] if e["ev_ts"] and abs(e["ev_ts"] - now) < 300 else now
        t = int(ts) // 60 * 60
        if t <= c.final_upto and c.final_upto:
            self.stats["late_swap"] += 1
            return
        su = self.sol_usd or 0.0
        px = px_sol * su; vol = sol_amt * su
        bar = c.cur.get(t)
        if bar is None:
            c.cur[t] = {"o": px, "h": px, "l": px, "c": px, "v": vol, "n": 1, "o_sol": px_sol, "c_sol": px_sol, "sol_usd": su}
        else:
            bar["h"] = max(bar["h"], px); bar["l"] = min(bar["l"], px); bar["c"] = px; bar["v"] += vol; bar["n"] += 1
            bar["c_sol"] = px_sol
        c.n_swaps += 1

    def finalize(self, now):
        last_final = int(now - CLOSE_AFTER_S) // 60 * 60 - 60     # minute starts that have ended + grace
        for c in list(self.coins.values()):
            if c.final_upto >= last_final:
                continue
            start = c.final_upto + 60 if c.final_upto else (int(c.first_seen) // 60 * 60)
            t = start
            new = []
            while t <= last_final:
                b = c.cur.pop(t, None)
                if b is not None:
                    row = [t, b["o"], b["h"], b["l"], b["c"], b["v"]]
                    c.bars[t] = row; new.append(t)
                    self.db.execute("INSERT OR REPLACE INTO bars VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                                    (c.mint, t, b["o"], b["h"], b["l"], b["c"], b["v"], b["n"], b["o_sol"], b["c_sol"], b["sol_usd"], now))
                c.final_upto = t
                t += 60
            if new:
                self.db.execute("UPDATE coins SET n_bars=n_bars+?, n_swaps=? WHERE mint=?", (len(new), c.n_swaps, c.mint))
            self.db.commit()
            self.evaluate(c, now)

    # ------------------------------------------------------------ signals & scenarios
    def evaluate(self, c: Coin, now):
        # signals: check every finalized bar as the 11th of a window (first signal only per strategy)
        for t in sorted(c.bars):
            if t <= c.last_close_checked:
                continue
            c.last_close_checked = t
            if t - 600 < max(c.migrated_at, c.first_seen) or t - c.migrated_at > 3600:
                continue
            w = [c.bars.get(t - 60 * k) for k in range(10, -1, -1)]
            if any(x is None for x in w):
                continue
            for s in C.signals(w):
                if self.db.execute("SELECT 1 FROM signals WHERE mint=? AND strategy=?", (c.mint, s)).fetchone():
                    continue
                lag = now - (t + 60)
                cur = self.db.execute("INSERT INTO signals(mint,strategy,signal_bar,signal_close_ts,detected_at,detect_lag_s,o,h,l,c,v,window_json) "
                                      "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (c.mint, s, t, t + 60, now, lag, *w[-1][1:], json.dumps(w)))
                sid = cur.lastrowid
                for mode, d in (("forward_bar_1m", 1), ("forward_bar_2m", 2), ("forward_quote", 0)):
                    self.db.execute("INSERT OR IGNORE INTO trades(signal_id,mint,strategy,mode,status,delay,peak) VALUES(?,?,?,?,?,?,?)",
                                    (sid, c.mint, s, mode, "pending_entry" if d else "quote_pending", d, None))
                self.db.commit()
                self.stats["signals"] += 1
                log("signal", s, c.mint, "bar", t, "lag_s", round(lag, 1))
                self.spawn(self.quote_entry(sid, c.mint, s, t, w[-1][4]))
        self.advance_bar_trades(c, now)
        self.advance_quote_trades(c, now)

    def advance_bar_trades(self, c: Coin, now):
        rows = self.db.execute("SELECT tr.id,tr.mode,tr.status,tr.delay,tr.t_fill,tr.entry_px,tr.peak,tr.k_next,tr.trigger_reason,tr.trigger_bar,"
                               "tr.trigger_close,s.signal_bar,s.c FROM trades tr JOIN signals s ON s.id=tr.signal_id "
                               "WHERE tr.mint=? AND tr.mode IN ('forward_bar_1m','forward_bar_2m') AND tr.status IN ('pending_entry','open','pending_exit')",
                               (c.mint,)).fetchall()
        for (tid, mode, status, d, t_fill, p, peak, k_next, treason, tbar, tclose, t_sig, c_sig) in rows:
            if status == "pending_entry":
                tf = t_sig + 60 * (d + 1)
                if c.final_upto < tf:
                    continue          # decide once the fill minute itself is finalized
                stt, info = C.entry_eval(c.bars, t_sig, c_sig, d)
                if stt != "filled":
                    self.db.execute("UPDATE trades SET status='skipped', skip_reason=?, t_fill=?, entry_px=?, closed_at=? WHERE id=?",
                                    (info["reason"], tf, info.get("fill_open"), now, tid))
                    self.stats["skipped"] += 1
                    continue
                p = info["fill_open"]
                self.db.execute("UPDATE trades SET status='open', t_fill=?, entry_px=?, entry_ts=?, peak=?, k_next=0 WHERE id=?",
                                (tf, p, now, p, tid))
                status, t_fill, peak, k_next = "open", tf, p, 0
            if status == "open":
                while True:
                    tk = t_fill + 60 * k_next
                    if c.final_upto < tk:
                        break
                    s, inf, peak = C.exit_step(c.bars, t_fill, p, k_next, peak)
                    if s == "gap":
                        self.close_bar(tid, "gap", None, None, 0.0, now); status = "closed"; break
                    if s == "trigger":
                        self.db.execute("UPDATE trades SET status='pending_exit', trigger_reason=?, trigger_bar=?, trigger_close=?, peak=?, k_next=? WHERE id=?",
                                        (inf["reason"], inf["k_bar"], inf["trigger_close"], peak, k_next, tid))
                        status, treason, tbar, tclose = "pending_exit", inf["reason"], inf["k_bar"], inf["trigger_close"]
                        break
                    k_next += 1
                    self.db.execute("UPDATE trades SET peak=?, k_next=? WHERE id=?", (peak, k_next, tid))
            if status == "pending_exit":
                tx = tbar + 60 * (d + 1)
                if c.final_upto < tx and not any(c.final_upto >= tbar + 60 * n and (tbar + 60 * n) not in c.bars for n in range(1, d + 2)):
                    continue
                s2, inf2 = C.exit_fill(c.bars, tbar, tclose, p, d)
                if s2 == "gap":
                    self.close_bar(tid, "gap", None, None, 0.0, now)
                else:
                    self.close_bar(tid, treason, tx, inf2["exit_px"], inf2["r"], now)
        self.db.commit()

    def close_bar(self, tid, reason, t_exit, exit_px, r, now):
        self.db.execute("UPDATE trades SET status='closed', exit_reason=?, t_exit=?, exit_px=?, exit_ts=?, r=?, net_025=?, net_05=?, closed_at=? WHERE id=?",
                        (reason, t_exit, exit_px, now, r, C.net_usd(r, 0.025), C.net_usd(r, 0.05), now, tid))
        self.stats["closed_bar"] += 1

    # ------------------------------------------------------------ quote scenario
    async def sol_price(self):
        if self.sol_usd and time.time() - self.sol_ts < 60:
            return self.sol_usd
        try:
            r = await self.http.get("https://api.coinbase.com/v2/prices/SOL-USD/spot")
            self.sol_usd = float(r.json()["data"]["amount"]); self.sol_ts = time.time()
        except Exception as e:
            log("sol price failed", type(e).__name__)
        return self.sol_usd

    async def jup_quote(self, in_mint, out_mint, amount):
        async with self.quote_lock:            # <= 2 requests / s, far below the free limit
            wait = self.last_quote + 0.5 - time.time()
            if wait > 0:
                await asyncio.sleep(wait)
            self.last_quote = time.time()
            req = time.time()
            try:
                r = await self.http.get(JUP, params={"inputMint": in_mint, "outputMint": out_mint, "amount": str(int(amount)),
                                                     "slippageBps": "2500", "swapMode": "ExactIn"}, timeout=10)
                resp = time.time()
                try:
                    dd = r.json()
                except Exception:
                    dd = {"error": "non-json"}
                return req, resp, r.status_code, dd if isinstance(dd, dict) else {"error": "bad shape"}
            except Exception as e:
                return req, time.time(), 0, {"error": f"jupiter {type(e).__name__}"}

    def log_quote(self, trade_id, sid, mint, strat, side, attempt, req, resp, st, dd, sol_usd, dec):
        in_mint, out_mint = (SOL, mint) if side == "buy" else (mint, SOL)
        ok = st == 200 and "outAmount" in dd and int(dd.get("outAmount") or 0) > 0
        route = "+".join(((p.get("swapInfo") or {}).get("label") or "?") for p in (dd.get("routePlan") or []))
        eff = None
        if ok and sol_usd:
            ia, oa = int(dd["inAmount"]), int(dd["outAmount"])
            if side == "buy":
                eff = (ia / 1e9 * sol_usd) / (oa / 10 ** dec)
            else:
                eff = (oa / 1e9 * sol_usd) / (ia / 10 ** dec)
        self.db.execute("INSERT INTO quotes(trade_id,signal_id,mint,strategy,side,attempt,req_ts,resp_ts,latency_ms,http_status,ok,in_mint,out_mint,"
                        "in_amount,out_amount,price_impact_pct,route,eff_price_usd,sol_usd,base_fee_lamports,prio_fee_lamports,error) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (trade_id, sid, mint, strat, side, attempt, req, resp, (resp - req) * 1000, st, 1 if ok else 0,
                         in_mint, out_mint, dd.get("inAmount"), dd.get("outAmount"),
                         100 * float(dd.get("priceImpactPct") or 0) if ok else None, route or None, eff, sol_usd,
                         BASE_FEE_LAMPORTS, PRIO_FEE_LAMPORTS, None if ok else str(dd.get("errorCode") or dd.get("error") or st)[:160]))
        self.db.commit()
        return ok, eff

    async def quote_entry(self, sid, mint, strat, t_sig, c_sig):
        tid = self.db.execute("SELECT id FROM trades WHERE signal_id=? AND mode='forward_quote'", (sid,)).fetchone()[0]
        su = await self.sol_price()
        if not su:
            self.db.execute("UPDATE trades SET status='skipped', skip_reason='no_sol_price', closed_at=? WHERE id=?", (time.time(), tid)); self.db.commit(); return
        lamports = int(C.TICKET / su * 1e9)
        c = self.coins.get(mint); dec = c.dec_mint if c else 6
        req, resp, st, dd = await self.jup_quote(SOL, mint, lamports)
        ok, eff = self.log_quote(tid, sid, mint, strat, "buy", 1, req, resp, st, dd, su, dec)
        if not ok:
            self.db.execute("UPDATE trades SET status='skipped', skip_reason='buy_quote_failed', closed_at=? WHERE id=?", (time.time(), tid)); self.db.commit()
            self.stats["buy_quote_failed"] += 1; return
        tokens = int(dd["outAmount"])
        self.db.execute("UPDATE trades SET status='open', entry_px=?, entry_ts=?, tokens=?, peak=?, k_next=0, t_fill=? WHERE id=?",
                        (eff, resp, tokens, eff, t_sig + 60, tid))
        self.db.commit()
        self.stats["quote_entries"] += 1

    def advance_quote_trades(self, c: Coin, now):
        rows = self.db.execute("SELECT tr.id,tr.signal_id,tr.strategy,tr.status,tr.entry_px,tr.peak,tr.k_next,tr.t_fill,tr.trigger_reason "
                               "FROM trades tr WHERE tr.mint=? AND tr.mode='forward_quote' AND tr.status IN ('open','exit_pending')", (c.mint,)).fetchall()
        for tid, sid, strat, status, p, peak, k_next, t_first, treason in rows:
            if status != "open":
                continue
            while True:
                tk = t_first + 60 * k_next
                if c.final_upto < tk:
                    # bar missing? only if its minute ended long ago and it is still absent -> gap
                    if now > tk + 60 + QUOTE_GAP_WAIT_S and c.final_upto >= tk:
                        pass
                    break
                bar = c.bars.get(tk)
                if bar is None:
                    self.db.execute("UPDATE trades SET trigger_reason='gap', trigger_bar=? WHERE id=?", (tk, tid))
                    self.spawn(self.quote_exit(tid, sid, c.mint, strat, "gap"))
                    break
                peak = max(peak, bar[4])
                reason = 'stop' if bar[4] <= p * .88 else 'trail' if peak >= p * 1.20 and bar[4] <= peak * .90 else 'time' if k_next == 14 else ''
                k_next += 1
                self.db.execute("UPDATE trades SET peak=?, k_next=?, trigger_close=? WHERE id=?", (peak, k_next, bar[4], tid))
                if reason:
                    self.db.execute("UPDATE trades SET trigger_reason=?, trigger_bar=? WHERE id=?", (reason, tk, tid))
                    self.spawn(self.quote_exit(tid, sid, c.mint, strat, reason))
                    break
        self.db.commit()

    async def quote_exit(self, tid, sid, mint, strat, reason):
        row = self.db.execute("SELECT tokens, status FROM trades WHERE id=?", (tid,)).fetchone()
        if not row or row[1] != "open":
            return
        self.db.execute("UPDATE trades SET status='exit_pending' WHERE id=?", (tid,)); self.db.commit()
        tokens = int(row[0])
        c = self.coins.get(mint); dec = c.dec_mint if c else 6
        for attempt in range(1, SELL_RETRY_MAX + 1):
            su = await self.sol_price()
            req, resp, st, dd = await self.jup_quote(mint, SOL, tokens)
            ok, eff = self.log_quote(tid, sid, mint, strat, "sell", attempt, req, resp, st, dd, su, dec)
            if ok and su:
                q = self.db.execute("SELECT in_amount, sol_usd FROM quotes WHERE trade_id=? AND side='buy' AND ok=1 ORDER BY id LIMIT 1", (tid,)).fetchone()
                sol_in = int(q[0])
                fee = BASE_FEE_LAMPORTS + PRIO_FEE_LAMPORTS
                out = int(dd["outAmount"])
                # value both legs in USD at their own quote-time SOL price
                spent = (sol_in + fee) / 1e9 * q[1]
                got = (out - fee) / 1e9 * su
                net = got - spent
                self.db.execute("UPDATE trades SET status='closed', exit_reason=?, exit_px=?, exit_ts=?, t_exit=?, r=?, net_025=?, net_05=?, closed_at=? WHERE id=?",
                                (reason, eff, resp, resp, got / spent if spent else None, net, net, time.time(), tid))
                self.db.commit(); self.stats["quote_closed"] += 1
                return
            self.stats["sell_quote_failed"] += 1
            self.db.execute("UPDATE trades SET status='exit_pending', skip_reason='sell_failed' WHERE id=?", (tid,)); self.db.commit()
            await asyncio.sleep(15)
        self.db.execute("UPDATE trades SET status='unresolved', exit_reason=?, skip_reason='sell_failed', closed_at=? WHERE id=?", (reason, time.time(), tid))
        self.db.commit(); self.stats["unresolved"] += 1
        self.ev("unresolved", f"{strat} {mint} sell quote failed {SELL_RETRY_MAX}x; exposure {tokens} raw tokens")

    # ------------------------------------------------------------ housekeeping
    async def sol_loop(self):
        while True:
            await self.sol_price(); await asyncio.sleep(30)

    async def clock_loop(self):
        last_bf = last_stat = 0
        while True:
            now = time.time()
            try:
                self.finalize(now)
                if now - last_bf > 60:
                    last_bf = now; self.backfill_desk()
                self.retire(now)
                if now - last_stat > 300:
                    last_stat = now
                    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
                    log("stats", json.dumps(dict(self.stats)), "coins", len(self.coins), "pools", len(self.want_pools), "rss_mb", round(rss, 1),
                        "sol_usd", self.sol_usd)
            except Exception:
                log("clock error", traceback.format_exc()[-800:])
            await asyncio.sleep(1)

    def retire(self, now):
        for mint, c in list(self.coins.items()):
            if now - c.migrated_at < TRACK_AFTER_MIG_S:
                continue
            busy = self.db.execute("SELECT COUNT(*) FROM trades WHERE mint=? AND status IN ('pending_entry','open','pending_exit','exit_pending','quote_pending')",
                                   (mint,)).fetchone()[0]
            if busy and now - c.migrated_at < TRACK_AFTER_MIG_S + 1800:
                continue
            # anything still open after the horizon: bar trades -> gap (missing bars), quote trades -> try to sell / unresolved
            for tid, mode, status in self.db.execute("SELECT id,mode,status FROM trades WHERE mint=? AND status IN ('pending_entry','open','pending_exit','exit_pending','quote_pending')", (mint,)).fetchall():
                if mode == "forward_quote":
                    if status == "open":
                        self.spawn(self.quote_exit(tid, None, mint, "", "horizon"))
                    elif status == "quote_pending":
                        self.db.execute("UPDATE trades SET status='skipped', skip_reason='buy_quote_missing', closed_at=? WHERE id=?", (now, tid))
                elif status == "pending_entry":
                    self.db.execute("UPDATE trades SET status='skipped', skip_reason='missing_entry_bar', closed_at=? WHERE id=?", (now, tid))
                else:
                    self.close_bar(tid, "gap", None, None, 0.0, now)
            self.want_pools.discard(c.pool)
            self.db.execute("UPDATE coins SET status='done', ended_at=?, n_swaps=? WHERE mint=? AND status='tracking'", (now, c.n_swaps, mint))
            self.db.commit()
            self.coins.pop(mint, None); self.pool2mint.pop(c.pool, None)

    def recover(self):
        """After a restart: reload coins still inside their horizon and their finalized bars."""
        now = time.time()
        n = 0
        for mint, pool, name, mig, fs, status, cib in self.db.execute(
                "SELECT mint,pool,name,migrated_at,first_seen,status,coin_is_base FROM coins WHERE status='tracking'").fetchall():
            if now - mig >= TRACK_AFTER_MIG_S + 1800:
                continue
            c = Coin(mint, pool, mig, fs, name)
            for t, o, h, l, cl, v in self.db.execute("SELECT t,o,h,l,c,v FROM bars WHERE mint=? ORDER BY t", (mint,)):
                c.bars[t] = [t, o, h, l, cl, v]
            c.final_upto = int(now - CLOSE_AFTER_S) // 60 * 60 - 60
            r = self.db.execute("SELECT MAX(signal_bar) FROM signals WHERE mint=?", (mint,)).fetchone()
            c.last_close_checked = 0   # re-scan; UNIQUE(mint,strategy) prevents duplicate signals
            self.coins[mint] = c; self.pool2mint[pool] = mint; self.want_pools.add(pool); n += 1
        # quote entries interrupted before the buy quote returned
        for tid, sid, mint, strat, t_sig, cs, det in self.db.execute(
                "SELECT tr.id,tr.signal_id,tr.mint,tr.strategy,s.signal_bar,s.c,s.detected_at FROM trades tr JOIN signals s ON s.id=tr.signal_id "
                "WHERE tr.mode='forward_quote' AND tr.status='quote_pending'").fetchall():
            if time.time() - det > 90:
                self.db.execute("UPDATE trades SET status='skipped', skip_reason='buy_quote_interrupted_by_restart', closed_at=? WHERE id=?", (time.time(), tid))
            else:
                self.pending_quotes.append((sid, mint, strat, t_sig, cs))
        # quote exits interrupted by the restart
        for (tid,) in self.db.execute("SELECT id FROM trades WHERE mode='forward_quote' AND status='exit_pending'").fetchall():
            self.db.execute("UPDATE trades SET status='open' WHERE id=?", (tid,))
        self.db.commit()
        if n:
            self.ev("recover", f"reloaded {n} tracked coins")

    # ------------------------------------------------------------ rpc ws
    async def rpc_ws(self):
        import websockets
        back = 2; which = 0
        while True:
            url = RPC_WSS[which % len(RPC_WSS)]
            try:
                async with websockets.connect(url, max_size=2 ** 23, ping_interval=20, ping_timeout=30, open_timeout=15) as ws:
                    subs, pend, live, unpend = {}, {}, {}, {}
                    rid = 10; last_msg = time.time(); last_slot = time.time()
                    await ws.send(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "slotSubscribe"}))
                    log("rpc ws connected", url)
                    back = 2
                    while True:
                        want = {p for p in self.want_pools}
                        for p in list(want - set(live) - set(pend.values())):
                            rid += 1; pend[rid] = p
                            await ws.send(json.dumps({"jsonrpc": "2.0", "id": rid, "method": "logsSubscribe",
                                                      "params": [{"mentions": [p]}, {"commitment": "confirmed"}]}))
                        for p in list(set(live) - want):
                            rid += 1; unpend[rid] = p
                            await ws.send(json.dumps({"jsonrpc": "2.0", "id": rid, "method": "logsUnsubscribe", "params": [live[p]]}))
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=1.0)
                        except asyncio.TimeoutError:
                            if time.time() - last_slot > 90:
                                raise RuntimeError("no slot updates 90s")
                            continue
                        last_msg = time.time(); m = json.loads(raw)
                        if "id" in m:
                            i = m["id"]
                            if i in pend:
                                p = pend.pop(i)
                                if "result" in m:
                                    subs[m["result"]] = p; live[p] = m["result"]
                                    mint = self.pool2mint.get(p); c = self.coins.get(mint)
                                    if c and c.subscribed_at is None:
                                        c.subscribed_at = time.time()
                                        self.db.execute("UPDATE coins SET subscribed_at=? WHERE mint=?", (c.subscribed_at, mint)); self.db.commit()
                                else:
                                    self.stats["sub_err"] += 1; log("subscribe error", str(m.get("error"))[:120])
                            elif i in unpend:
                                p = unpend.pop(i); sid = live.pop(p, None); subs.pop(sid, None)
                            continue
                        meth = m.get("method")
                        if meth == "slotNotification":
                            last_slot = time.time(); continue
                        if meth == "logsNotification":
                            prm = m["params"]; p = subs.get(prm["subscription"])
                            if p:
                                self.stats["ws_logs"] += 1
                                self.on_log(p, prm["result"])
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.stats["rpc_ws_drops"] += 1
                log("rpc ws down", url, type(e).__name__, str(e)[:100])
                which += 1
                await asyncio.sleep(back); back = min(30, back * 2)

    async def main(self):
        import httpx
        self.http = httpx.AsyncClient(timeout=15, headers={"User-Agent": "desk-pullback-paper/1"})
        self.recover()
        self.ev("start", f"desk-pullback-paper up: PAPER ONLY, no orders/wallet/GMGN/Helius; db {DB}")
        for sid, mint, strat, t_sig, cs in self.pending_quotes:
            self.spawn(self.quote_entry(sid, mint, strat, t_sig, cs))
        self.pending_quotes = []
        await asyncio.gather(self.pumpportal(), self.rpc_ws(), self.clock_loop(), self.sol_loop(), self.verify_pools())


if __name__ == "__main__":
    asyncio.run(Engine().main())
