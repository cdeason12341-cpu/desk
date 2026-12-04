"""Unrestricted RESEARCH scanner (DECISION 164, owner t917ua1). Research only: places NO orders, has no wallet and no
keys, makes no GMGN call, imports no desk module, opens desk.db read-only (mode=ro, query_only) and writes only
/opt/desk/data/research.db. Its own unit (desk-research.service); the desk never reads research.db.

Owner directive: stop restricting research data collection with trading-strategy filters. The ONLY admission rule is
liquidity >= $5,000. No market-cap, age, volume, buy-pressure, momentum/surge or dip requirement. Safety checks and
holder distribution are RECORDED, never used to reject. Failed coins, rugs and winners are all kept.

What it collects
  * Discovery (free feeds the desk already uses): every coin the desk scanner records in desk.db `coins` (pump.fun
    graduates / new pools from all launchpads, whatever the scanner verdict) plus DexScreener token-profiles/latest and
    token-boosts/latest (Solana only). Every discovered coin is logged in `coins` with its source.
  * Admission: DexScreener /tokens (30 mints per call). liq_adm = real pool depth = 2 x quote side in USD when the quote is
    SOL/USDC/USDT (DexScreener's own USD liquidity is used when smaller, or when the quote is another token: flagged
    liq_kind='reported'). Admitted when liq_adm >= RS_MIN_LIQ ($5,000). Each admission is logged in `admissions` with its
    stratum (liquidity band x age band x market-cap band).
  * Snapshots (`snaps`): price, mc/fdv, liquidity (usd + quote side + base side), DexScreener m5/h1 volume and buy/sell
    TRANSACTION COUNTS. These are DexScreener aggregate proxies: they are NOT unique wallets and NOT buy vs sell volume.
    Cadence after admission: 60 s for 2 h, 5 min to 48 h, 30 min to 14 d. A coin whose liq_adm stays < $1k (or whose pair
    vanishes) for 5 polls turns 'dormant' and is polled hourly until day 14, so rugs are recorded to the end.
    If the DexScreener budget cannot keep up, every coin is delayed in proportion (most-overdue first): no coin is
    preferred because of a strategy signal.
  * Safety / holders (`safety`): copied from what the desk already fetched (desk.db audits / coins / ypc_evals): mint and
    freeze authority, top-10 %, dev %, bundle %, holders, buy share, the auditor's verdict. No new GMGN / rugcheck load.
  * Individual swaps (`swaps`), a stratified rotating SAMPLE: pump-amm (pumpswap) SOL-quoted pools only. Each session
    watches one pool for RS_SESSION_S (30 min) over logsSubscribe on the public mainnet-beta websocket (few connections,
    many subscriptions). pump-amm writes its Buy/Sell event (amounts, pre-trade pool reserves, user wallet, fees) into
    the program logs, so no getTransaction call is needed per swap. Strata = liquidity band x age band x mc band; the
    sampler always fills the stratum with the fewest completed sessions first, picks a random coin in it, and does not
    resample a pool within 12 h. QEPE is watched as a permanent reference slot (cross-checked against tx_pilot.db).
  * Honest capture accounting: after each session the pool's signatures for the session's slot window are listed with
    getSignaturesForAddress (publicnode, <= RS_RPC_PER_MIN calls/min, 60 s pause on any 429) and compared with what the
    websocket delivered. coverage_raw = captured / on-chain successful. Up to RS_RECOVER_MAX missing or log-truncated
    transactions per session are recovered with getTransaction (event decoded from the inner self-CPI). A session is
    `complete` only if final coverage >= 99.5% and nothing stayed undecoded; everything else is kept but flagged.
  * Capacity (`capacity`, every 10 min): slots, sessions, raw and final coverage, ws msgs/s, API calls/min, coins
    discovered / admitted per hour, CPU, RSS, DB size, free disk. The slot count adapts: +2 when >= 90% of the last
    hour's busy sessions had raw coverage >= 99%, -2 when < 80% (bounds RS_SLOTS_MIN..RS_SLOTS_MAX).
Disk (measured on the first hour): swaps cost ~600 bytes/row with indexes and busy pools give ~40k rows/h at 4 slots, so swap
retention is short (RS_SWAP_DAYS) and RS_SLOTS_MAX is set for DISK, not for the free source's capacity.
Resource guards: Nice 15, CPUQuota, MemoryMax and OOMScoreAdjust in the unit; free disk < RS_SOFT_FREE_GB pauses swap
sampling and slows snapshots x5; < RS_HARD_FREE_GB stops snapshot/swap writes. Retention: snapshots older than
RS_SNAP_FULL_DAYS are thinned to one per 15 min; swaps older than RS_SWAP_DAYS are deleted."""
from __future__ import annotations
import asyncio, base64, collections, json, os, random, resource, shutil, sqlite3, struct, sys, time, traceback
import httpx, websockets

E = os.environ.get
DB = E("RS_DB", "/opt/desk/data/research.db")
DESK_DB = E("RS_DESK_DB", "/opt/desk/desk.db")
HTTP = E("RS_HTTP", "https://solana-rpc.publicnode.com")
WSS = E("RS_WSS", "wss://api.mainnet-beta.solana.com")
MIN_LIQ = float(E("RS_MIN_LIQ", 5000))
DEX_PER_MIN = int(E("RS_DEX_PER_MIN", 40))
RPC_PER_MIN = int(E("RS_RPC_PER_MIN", 60))
SESSION_S = float(E("RS_SESSION_S", 1800))
SLOTS_START, SLOTS_MIN, SLOTS_MAX = int(E("RS_SLOTS_START", 4)), int(E("RS_SLOTS_MIN", 2)), int(E("RS_SLOTS_MAX", 16))
SUBS_PER_CONN = int(E("RS_SUBS_PER_CONN", 10))
RECOVER_MAX = int(E("RS_RECOVER_MAX", 60))
RESAMPLE_H = float(E("RS_RESAMPLE_H", 12))
SOFT_FREE_GB, HARD_FREE_GB = float(E("RS_SOFT_FREE_GB", 2.0)), float(E("RS_HARD_FREE_GB", 1.4))
SNAP_FULL_DAYS, SWAP_DAYS = float(E("RS_SNAP_FULL_DAYS", 7)), float(E("RS_SWAP_DAYS", 30))
DISCOVERY_BACKFILL_H = float(E("RS_BACKFILL_H", 24))
WATCH_DAYS = float(E("RS_WATCH_DAYS", 7))
REF_POOLS = [p.split("=", 1) for p in E("RS_REF_POOLS", "QEPE=HcnmUwDt3bFLAQSyBbkaw7rN72KGH1pd6UnjxYjGiqjN").split(",") if "=" in p]
DEX_TOKENS = "https://api.dexscreener.com/tokens/v1/solana/"
DEX_LATEST = {"dex_profiles": "https://api.dexscreener.com/token-profiles/latest/v1", "dex_boosts": "https://api.dexscreener.com/token-boosts/latest/v1"}
SOL = "So11111111111111111111111111111111111111112"
STABLE = {"EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v", "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"}
PAMM = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"
D_BUY, D_SELL, D_CPI = bytes.fromhex("67f4521f2cf57777"), bytes.fromhex("3e2f370aa503dc2a"), bytes.fromhex("e445a52e51cb9a1d")
LIQ_B = [(15e3, "L1 5-15k"), (40e3, "L2 15-40k"), (150e3, "L3 40-150k"), (float("inf"), "L4 150k+")]
AGE_B = [(3600, "A1 <1h"), (6 * 3600, "A2 1-6h"), (48 * 3600, "A3 6-48h"), (float("inf"), "A4 48h+")]
MC_B = [(100e3, "M1 <100k"), (500e3, "M2 100-500k"), (2e6, "M3 0.5-2M"), (float("inf"), "M4 2M+")]

SCHEMA = """
PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;
CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS events(ts REAL, kind TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS coins(mint TEXT PRIMARY KEY, src TEXT, disc_ts REAL, desk_first_seen REAL, name TEXT, symbol TEXT,
  desk_pool TEXT, pool_label TEXT, creator TEXT, migrated_at REAL, scan_status TEXT, scan_reason TEXT, surge_ts REAL,
  state TEXT, polls INTEGER DEFAULT 0, last_poll REAL, pair TEXT, dex TEXT, quote TEXT, pair_created REAL, liq_kind TEXT,
  first_liq REAL, first_mc REAL, max_liq REAL, max_mc REAL, min_mc REAL, last_liq REAL, last_mc REAL, last_px REAL, peak_px REAL,
  admit_ts REAL, admit_liq REAL, admit_mc REAL, admit_age_s REAL, admit_stratum TEXT, dormant_ts REAL, end_ts REAL, end_why TEXT);
CREATE INDEX IF NOT EXISTS coins_state ON coins(state);
CREATE TABLE IF NOT EXISTS admissions(id INTEGER PRIMARY KEY, ts REAL, mint TEXT, src TEXT, liq_adm REAL, liq_usd REAL, liq_kind TEXT,
  mc REAL, age_s REAL, age_basis TEXT, liq_band TEXT, age_band TEXT, mc_band TEXT, stratum TEXT, pair TEXT, dex TEXT, quote TEXT);
CREATE TABLE IF NOT EXISTS snaps(mint TEXT, ts REAL, px REAL, px_native REAL, mc REAL, fdv REAL, liq_usd REAL, liq_quote REAL, liq_base REAL,
  liq_adm REAL, vol_m5 REAL, vol_h1 REAL, buys_m5 INTEGER, sells_m5 INTEGER, buys_h1 INTEGER, sells_h1 INTEGER, chg_m5 REAL, chg_h1 REAL,
  n_pairs INTEGER, PRIMARY KEY(mint, ts)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS snaps_ts ON snaps(ts);
CREATE TABLE IF NOT EXISTS safety(mint TEXT PRIMARY KEY, ts REAL, mint_auth TEXT, freeze_auth TEXT, top10 REAL, dev_pct REAL, bundle_pct REAL,
  holders INTEGER, buy_share REAL, audit_passed INTEGER, audit_reason TEXT, scan_status TEXT, scan_reason TEXT, layers TEXT);
CREATE TABLE IF NOT EXISTS sessions(id INTEGER PRIMARY KEY, pool TEXT, mint TEXT, name TEXT, kind TEXT, stratum TEXT, liq_band TEXT, age_band TEXT,
  mc_band TEXT, liq REAL, mc REAL, age_s REAL, start_ts REAL, end_ts REAL, start_slot INTEGER, end_slot INTEGER, slots_active INTEGER,
  ws_msgs INTEGER DEFAULT 0, seen_ok INTEGER DEFAULT 0, seen_fail INTEGER DEFAULT 0, events INTEGER DEFAULT 0, noevent INTEGER DEFAULT 0,
  truncated INTEGER DEFAULT 0, reconnects INTEGER DEFAULT 0, chain_ok INTEGER, captured_chain INTEGER, missing INTEGER, recovered INTEGER,
  undecoded INTEGER, coverage_raw REAL, coverage_final REAL, complete INTEGER, status TEXT, note TEXT, base_mint TEXT, quote_mint TEXT,
  coin_is_base INTEGER, window_start_slot INTEGER);
CREATE TABLE IF NOT EXISTS swaps(sig TEXT, ix INTEGER, pool TEXT, session INTEGER, slot INTEGER, recv_ts REAL, ev_ts INTEGER, side TEXT,
  base_amt INTEGER, quote_amt INTEGER, user_quote INTEGER, user TEXT, pool_base_pre INTEGER, pool_quote_pre INTEGER, lp_fee INTEGER,
  proto_fee INTEGER, creator_fee INTEGER, src TEXT, coin_side TEXT, sol_lamports INTEGER, tok_raw INTEGER, PRIMARY KEY(sig, ix)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS session_missing(session INTEGER, sig TEXT, slot INTEGER, kind TEXT, recovered INTEGER, PRIMARY KEY(session, sig)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS swaps_pool ON swaps(pool, ev_ts);
DROP INDEX IF EXISTS swaps_session;
CREATE TABLE IF NOT EXISTS capacity(ts REAL PRIMARY KEY, slots INTEGER, active INTEGER, sessions_1h INTEGER, busy_1h INTEGER, complete_1h INTEGER,
  cov_raw_1h REAL, cov_final_1h REAL, ws_msgs_s REAL, swaps_1h INTEGER, dex_calls_min REAL, rpc_calls_min REAL, rpc_429 INTEGER, dex_429 INTEGER,
  discovered_1h INTEGER, admitted_1h INTEGER, tracked INTEGER, snap_lag_med REAL, snap_lag_p90 REAL, cpu_pct REAL, rss_mb REAL, db_mb REAL, free_gb REAL, note TEXT);
"""
INS_SWAP = "INSERT OR IGNORE INTO swaps VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
EDGE_SLOTS = int(E("RS_EDGE_SLOTS", 25))   # verification window starts this many slots after the subscribe request (subscription set-up time)
INS_SNAP = "INSERT OR IGNORE INTO snaps VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"

def log(*a): print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)
def num(x):
    try:
        v = float(x); return v if v == v else None
    except (TypeError, ValueError):
        return None
def band(v, bands):
    for hi, name in bands:
        if v is not None and v < hi: return name
    return bands[-1][1] if v is not None else "?"
B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"; B58I = {c: i for i, c in enumerate(B58)}
def b58e(b: bytes) -> str:
    n = int.from_bytes(b, "big"); s = ""
    while n: n, r = divmod(n, 58); s = B58[r] + s
    return "1" * (len(b) - len(b.lstrip(b"\0"))) + s
def b58d(s: str) -> bytes:
    n = 0
    for c in s: n = n * 58 + B58I[c]
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    return b"\0" * (len(s) - len(s.lstrip("1"))) + raw

def decode_event(raw: bytes):
    """pump-amm BuyEvent / SellEvent -> dict, else None. Reserves are PRE-trade; quote_amt = pool quote-vault delta (lamports)."""
    if len(raw) < 8 + 14 * 8 + 7 * 32 + 16: return None
    d = raw[:8]
    if d not in (D_BUY, D_SELL): return None
    u = struct.unpack_from("<q13Q", raw, 8); off = 8 + 14 * 8
    k = lambda i: b58e(raw[off + 32 * i: off + 32 * (i + 1)])
    cfee = struct.unpack_from("<QQ", raw, off + 32 * 7)[1]
    return dict(side="buy" if d == D_BUY else "sell", ev_ts=u[0], base_amt=u[1], pool_base_pre=u[5], pool_quote_pre=u[6], quote_amt=u[12],
                user_quote=u[13], lp_fee=u[9], proto_fee=u[11], creator_fee=cfee, pool=k(0), user=k(1))

def events_from_logs(logs):
    out = []
    for l in logs or []:
        if l.startswith("Program data: "):
            try: e = decode_event(base64.b64decode(l[14:]))
            except Exception: e = None
            if e: out.append(e)
    return out

def events_from_tx(tx):
    """From a getTransaction(json) result: inner self-CPI event instructions first (survive log truncation), logs as fallback."""
    out = []
    for grp in (tx.get("meta") or {}).get("innerInstructions") or []:
        for ix in grp.get("instructions") or []:
            try: raw = b58d(ix.get("data") or "")
            except Exception: continue
            if raw[:8] == D_CPI:
                e = decode_event(raw[8:])
                if e: out.append(e)
    return out or events_from_logs((tx.get("meta") or {}).get("logMessages"))

def swap_row(s, sig, ix, slot, recv, e, src):
    """Event side is in pool terms (buy = base leaves the pool). coin_side is in coin terms: for pools whose BASE is WSOL
    (some user-created pump-amm pools) a pool 'buy' is a coin SELL."""
    if s.coin_is_base: cs, sol, tok = e["side"], e["quote_amt"], e["base_amt"]
    else: cs, sol, tok = ("sell" if e["side"] == "buy" else "buy"), e["base_amt"], e["quote_amt"]
    return (sig, ix, s.pool, s.id, slot, recv, e["ev_ts"], e["side"], e["base_amt"], e["quote_amt"], e["user_quote"], e["user"],
            e["pool_base_pre"], e["pool_quote_pre"], e["lp_fee"], e["proto_fee"], e["creator_fee"], src, cs, sol, tok)

class Bucket:
    def __init__(self, per_min, gap=0.0): self.per_min, self.gap, self.st, self.pause, self.n429 = per_min, gap, collections.deque(), 0.0, 0
    def ok(self):
        now = time.time()
        while self.st and now - self.st[0] >= 60: self.st.popleft()
        return now >= self.pause and len(self.st) < self.per_min and (not self.st or now - self.st[-1] >= self.gap)
    async def take(self):
        while not self.ok(): await asyncio.sleep(0.2)
        self.st.append(time.time())
    def backoff(self, s): self.pause = time.time() + s; self.n429 += 1
    def rate(self):
        now = time.time(); return sum(1 for t in self.st if now - t < 60)

class Session:
    def __init__(self, sid, pool, mint, name, kind):
        self.id, self.pool, self.mint, self.name, self.kind = sid, pool, mint, name, kind
        self.start = time.time(); self.end = self.start + SESSION_S; self.seen_ok = set(); self.c = collections.Counter()
        self.trunc = set(); self.subscribed = False; self.start_slot = None; self.done = False; self.coin_is_base = True

class RS:
    def __init__(self):
        os.makedirs(os.path.dirname(DB), exist_ok=True)
        self.db = sqlite3.connect(DB, timeout=30); self.db.row_factory = sqlite3.Row; self.db.executescript(SCHEMA)
        self.http = httpx.AsyncClient(timeout=20, headers={"User-Agent": "grokbot-desk-research/1"})
        self.dex_b, self.rpc_b = Bucket(DEX_PER_MIN, 1.0), Bucket(RPC_PER_MIN, 0.3)
        self.c = {}; self.stats = collections.Counter(); self.sol_usd = None; self.sol_ts = 0.0
        self.sessions = {}; self.swap_rows = []; self.bad_pools = set(); self.slots = int(self.get_state("slots", SLOTS_START))
        self.conns = []; self.disk_mode = "ok"; self.lags = collections.deque(maxlen=5000); self.ws_msgs = collections.deque()
        self.last_desk_rowid = float(self.get_state("desk_cursor", time.time() - DISCOVERY_BACKFILL_H * 3600))
        self.cpu0 = (time.time(), sum(resource.getrusage(resource.RUSAGE_SELF)[:2]))
        for r in self.db.execute("SELECT * FROM coins WHERE state IN ('pending','admitted','dormant')"):
            self.c[r["mint"]] = dict(r); self.c[r["mint"]]["low"] = 0; self.c[r["mint"]]["due"] = 0.0
        for r in self.db.execute("SELECT id FROM sessions WHERE status='open'"):
            self.db.execute("UPDATE sessions SET status='aborted', complete=0, note='process restarted mid-session' WHERE id=?", (r[0],))
        self.db.commit()
    # ---------- helpers ----------
    def get_state(self, k, d=None):
        r = self.db.execute("SELECT value FROM state WHERE key=?", (k,)).fetchone(); return r[0] if r else d
    def set_state(self, k, v): self.db.execute("INSERT OR REPLACE INTO state VALUES(?,?)", (k, str(v)))
    def ev(self, kind, detail=""):
        self.db.execute("INSERT INTO events VALUES(?,?,?)", (time.time(), kind, str(detail)[:400])); self.db.commit(); log(kind, detail)
    def desk(self):
        d = sqlite3.connect(f"file:{DESK_DB}?mode=ro", uri=True, timeout=5); d.row_factory = sqlite3.Row; d.execute("PRAGMA query_only=1"); return d
    def dex_429(self):
        """Back off 120 s; a second 429 within 30 min halves this unit's DexScreener budget for good (protects the desk's share)."""
        now = time.time(); self.dex_b.backoff(120); self.d429 = [x for x in getattr(self, "d429", []) if now - x < 1800] + [now]
        if len(self.d429) >= 2 and self.dex_b.per_min > 10:
            self.dex_b.per_min = max(10, self.dex_b.per_min // 2); self.d429 = []
        self.ev("dex_429", f"backoff 120s; budget now {self.dex_b.per_min}/min")
    async def sol_price(self):
        if self.sol_usd and time.time() - self.sol_ts < 300: return self.sol_usd
        try:
            r = await self.http.get("https://api.coinbase.com/v2/prices/SOL-USD/spot")
            self.sol_usd = float(r.json()["data"]["amount"]); self.sol_ts = time.time()
        except Exception as e:
            log("sol price failed", str(e)[:80])
        return self.sol_usd
    def add_coin(self, mint, src, **kw):
        if mint in self.c or self.db.execute("SELECT 1 FROM coins WHERE mint=?", (mint,)).fetchone(): return False
        now = time.time()
        row = dict(mint=mint, src=src, disc_ts=now, state="pending", polls=0, low=0, due=0.0); row.update(kw)
        cols = [k for k in row if k not in ("low", "due")]
        self.db.execute(f"INSERT OR IGNORE INTO coins({','.join(cols)}) VALUES({','.join('?' * len(cols))})", [row[k] for k in cols])
        self.c[mint] = row; self.stats["discovered"] += 1; return True
    # ---------- discovery ----------
    def refresh_desk(self):
        d = self.desk(); n = 0
        try:
            rows = d.execute("SELECT mint,name,symbol,pool,pool_label,creator,migrated_at,first_seen,status,reason,raw FROM coins WHERE first_seen>? ORDER BY first_seen",
                             (self.last_desk_rowid,)).fetchall()
            for r in rows:
                pool = r["pool"]
                if not pool and r["raw"]:
                    try: pool = json.loads(r["raw"]).get("pool")
                    except Exception: pass
                if self.add_coin(r["mint"], "desk_" + (json.loads(r["raw"]).get("source", "scanner") if r["raw"] else "scanner"),
                                 desk_first_seen=r["first_seen"], name=r["name"], symbol=r["symbol"], desk_pool=pool, pool_label=r["pool_label"],
                                 creator=r["creator"], migrated_at=r["migrated_at"], scan_status=r["status"], scan_reason=(r["reason"] or "")[:120]):
                    n += 1
                self.last_desk_rowid = max(self.last_desk_rowid, r["first_seen"] or 0)
            # verdict updates (the scanner re-labels coins later); recorded, never used to reject
            mints = [m for m, c in self.c.items() if c.get("desk_first_seen") and time.time() - (c.get("disc_ts") or 0) < 6 * 3600]
            for i in range(0, len(mints), 500):
                ch = mints[i:i + 500]
                for r in d.execute(f"SELECT mint,status,reason FROM coins WHERE mint IN ({','.join('?' * len(ch))})", ch):
                    c = self.c[r["mint"]]
                    if r["status"] != c.get("scan_status"):
                        c["scan_status"], c["scan_reason"] = r["status"], (r["reason"] or "")[:120]
                        self.db.execute("UPDATE coins SET scan_status=?, scan_reason=? WHERE mint=?", (r["status"], c["scan_reason"], r["mint"]))
                for r in d.execute(f"SELECT mint, MIN(ts) t FROM surges WHERE mint IN ({','.join('?' * len(ch))}) GROUP BY mint", ch):
                    if self.c[r["mint"]].get("surge_ts") is None:
                        self.c[r["mint"]]["surge_ts"] = r["t"]; self.db.execute("UPDATE coins SET surge_ts=? WHERE mint=?", (r["t"], r["mint"]))
        finally:
            d.close()
        self.set_state("desk_cursor", self.last_desk_rowid); self.db.commit()
        if n: self.stats["disc_desk"] += n
    async def dex_latest(self):
        for src, url in DEX_LATEST.items():
            try:
                await self.dex_b.take(); self.stats["dex_calls"] += 1
                r = await self.http.get(url)
                if r.status_code == 429: self.dex_429(); return
                for x in r.json() if isinstance(r.json(), list) else []:
                    if x.get("chainId") == "solana" and x.get("tokenAddress"):
                        if self.add_coin(x["tokenAddress"], src): self.stats["disc_" + src] += 1
            except Exception as e:
                log("dex latest err", src, str(e)[:100])
        self.db.commit()
    # ---------- schedule ----------
    def interval(self, c, now):
        st = c["state"]
        if st == "pending":
            age = now - (c.get("disc_ts") or now)
            return 180 if age < 7200 else 1200 if age < 86400 else 6 * 3600
        if st == "dormant": return 6 * 3600
        a = now - (c.get("admit_ts") or now)
        iv = 60 if a < 7200 else 300 if a < 86400 else 1800 if a < 3 * 86400 else 7200
        return iv * (5 if self.disk_mode != "ok" else 1)
    def weight(self, c, now):
        """Young admitted coins are served first when the budget is short (equal treatment within a tier, no strategy signal)."""
        if c["state"] != "admitted": return 1.0
        a = now - (c.get("admit_ts") or now)
        return 3.0 if a < 7200 else 2.0 if a < 86400 else 1.0
    def expire(self, now):
        for m, c in list(self.c.items()):
            st = c["state"]
            if st == "pending" and now - (c.get("disc_ts") or now) > 3 * 86400: why, new = "never reached liquidity $5k in 3 days", "never"
            elif st in ("admitted", "dormant") and now - (c.get("admit_ts") or now) > WATCH_DAYS * 86400: why, new = f"{WATCH_DAYS:g}-day watch complete", "expired"
            else: continue
            self.db.execute("UPDATE coins SET state=?, end_ts=?, end_why=? WHERE mint=?", (new, now, why, m)); del self.c[m]
        self.db.commit()
    # ---------- polling ----------
    async def poll_loop(self):
        while True:
            try:
                now = time.time()
                due = []
                for m, c in self.c.items():
                    iv = self.interval(c, now); last = c.get("last_poll") or 0
                    over = (now - last) / iv
                    if over >= 1: due.append((-over * self.weight(c, now), m))
                if not due: await asyncio.sleep(1.0); continue
                due.sort(); batch = [m for _, m in due[:30]]
                await self.dex_b.take(); self.stats["dex_calls"] += 1
                r = await self.http.get(DEX_TOKENS + ",".join(batch))
                if r.status_code == 429: self.dex_429(); continue
                if r.status_code != 200: self.stats["dex_err"] += 1; await asyncio.sleep(2); continue
                pairs = collections.defaultdict(list)
                for p in r.json() or []:
                    a = (p.get("baseToken") or {}).get("address")
                    if a in self.c: pairs[a].append(p)
                sol = await self.sol_price(); t = time.time()
                for m in batch:
                    self.process(m, pairs.get(m, []), t, sol)
                self.db.commit()
            except Exception:
                log("poll error", traceback.format_exc()[-500:]); await asyncio.sleep(5)
    def process(self, m, ps, t, sol):
        c = self.c.get(m)
        if c is None: return
        if c["state"] == "admitted" and c.get("last_poll"):
            self.lags.append(t - c["last_poll"] - self.interval(c, t))
        c["last_poll"] = t; c["polls"] = (c.get("polls") or 0) + 1
        best = None; liq_adm = 0.0; kind = None
        for p in ps:
            liq = p.get("liquidity") or {}; lu = num(liq.get("usd")) or 0.0; lq = num(liq.get("quote")); q = (p.get("quoteToken") or {}).get("address")
            if q == SOL and lq is not None and sol: la, k = min(lu, 2 * lq * sol) if lu else 2 * lq * sol, "sol_side"
            elif q in STABLE and lq is not None: la, k = min(lu, 2 * lq) if lu else 2 * lq, "stable_side"
            else: la, k = lu, "reported"
            if best is None or la > liq_adm: best, liq_adm, kind = p, la, k
        if best is None:
            c["low"] = c.get("low", 0) + 1
            if c["state"] == "admitted":
                if self.disk_mode != "hard":
                    self.db.execute(INS_SNAP, (m, round(t, 1), None, None, None, None, None, None, None, 0.0, None, None, None, None, None, None, None, None, 0))
                self.dormancy(m, c, t, "pair missing")
            self.db.execute("UPDATE coins SET polls=?, last_poll=? WHERE mint=?", (c["polls"], t, m)); return
        px = num(best.get("priceUsd")); mc = num(best.get("marketCap")) or num(best.get("fdv")); liq = best.get("liquidity") or {}
        tx = best.get("txns") or {}; vol = best.get("volume") or {}; chg = best.get("priceChange") or {}
        created = (num(best.get("pairCreatedAt")) or 0) / 1000 or None
        upd = dict(pair=best.get("pairAddress"), dex=best.get("dexId"), quote=(best.get("quoteToken") or {}).get("address"), pair_created=created,
                   liq_kind=kind, last_liq=liq_adm, last_mc=mc, last_px=px, polls=c["polls"], last_poll=t,
                   name=c.get("name") or (best.get("baseToken") or {}).get("name"), symbol=c.get("symbol") or (best.get("baseToken") or {}).get("symbol"))
        if c.get("first_liq") is None: upd["first_liq"], upd["first_mc"] = liq_adm, mc
        upd["max_liq"] = max(c.get("max_liq") or 0, liq_adm); upd["max_mc"] = max(c.get("max_mc") or 0, mc or 0)
        upd["min_mc"] = min(c.get("min_mc") or float("inf"), mc or float("inf")) if mc else c.get("min_mc")
        if px: upd["peak_px"] = max(c.get("peak_px") or 0, px)
        if c["state"] == "pending" and liq_adm >= MIN_LIQ:
            basis_t = c.get("migrated_at") or created or c.get("desk_first_seen") or c.get("disc_ts")
            basis = "migrated_at" if c.get("migrated_at") else "pair_created" if created else "first_seen"
            age = max(0.0, t - basis_t); lb, ab, mb = band(liq_adm, LIQ_B), band(age, AGE_B), band(mc, MC_B)
            st = f"{lb}|{ab}|{mb}"
            upd.update(state="admitted", admit_ts=t, admit_liq=liq_adm, admit_mc=mc, admit_age_s=age, admit_stratum=st)
            self.db.execute("INSERT INTO admissions(ts,mint,src,liq_adm,liq_usd,liq_kind,mc,age_s,age_basis,liq_band,age_band,mc_band,stratum,pair,dex,quote) "
                            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (t, m, c.get("src"), liq_adm, num(liq.get("usd")), kind, mc, age, basis, lb, ab, mb, st,
                                                                      upd["pair"], upd["dex"], upd["quote"]))
            self.stats["admitted"] += 1; c["low"] = 0
        c.update(upd)
        if c["state"] in ("admitted", "dormant") and self.disk_mode != "hard":
            self.db.execute(INS_SNAP, (m, round(t, 1), px, num(best.get("priceNative")), mc, num(best.get("fdv")), num(liq.get("usd")), num(liq.get("quote")),
                                       num(liq.get("base")), liq_adm, num(vol.get("m5")), num(vol.get("h1")), (tx.get("m5") or {}).get("buys"),
                                       (tx.get("m5") or {}).get("sells"), (tx.get("h1") or {}).get("buys"), (tx.get("h1") or {}).get("sells"),
                                       num(chg.get("m5")), num(chg.get("h1")), len(ps)))
            self.stats["snaps"] += 1
            h1 = tx.get("h1") or {}
            if liq_adm < 1000: self.dormancy(m, c, t, f"liq ${liq_adm:,.0f}")
            elif (h1.get("buys") or 0) + (h1.get("sells") or 0) == 0 and (c["state"] == "dormant" or t - (c.get("admit_ts") or t) > 7200):
                self.dormancy(m, c, t, "no trades in 1h")
            else:
                c["low"] = 0
                if c["state"] == "dormant":
                    c["state"] = "admitted"; upd["state"] = "admitted"; self.stats["revived"] += 1
        sets = ",".join(f"{k}=?" for k in upd)
        self.db.execute(f"UPDATE coins SET {sets} WHERE mint=?", list(upd.values()) + [m])
    def dormancy(self, m, c, t, why):
        c["low"] = c.get("low", 0) + 1
        if c["state"] == "admitted" and c["low"] >= 5:
            c["state"] = "dormant"; self.db.execute("UPDATE coins SET state='dormant', dormant_ts=?, end_why=? WHERE mint=?", (t, why, m)); self.stats["dormant"] += 1
    # ---------- safety / holders (copied from desk.db, no new API load) ----------
    def refresh_safety(self):
        mints = [m for m, c in self.c.items() if c["state"] in ("admitted", "dormant")]
        if not mints: return
        d = self.desk(); now = time.time(); n = 0
        try:
            for i in range(0, len(mints), 400):
                ch = mints[i:i + 400]; q = ",".join("?" * len(ch)); info = collections.defaultdict(dict)
                for r in d.execute(f"SELECT mint,status,reason,top10,holders FROM coins WHERE mint IN ({q})", ch):
                    info[r["mint"]].update(scan_status=r["status"], scan_reason=(r["reason"] or "")[:120], top10=r["top10"], holders=r["holders"])
                for r in d.execute(f"SELECT mint,top10,bundle_pct,dev_pct,buy_share FROM ypc_evals WHERE mint IN ({q})", ch):
                    x = info[r["mint"]]
                    x.update(bundle_pct=r["bundle_pct"], dev_pct=r["dev_pct"], buy_share=r["buy_share"])
                    if x.get("top10") is None: x["top10"] = r["top10"]
                for r in d.execute(f"SELECT a.mint, a.passed, a.reason, a.json FROM audits a JOIN (SELECT mint, MAX(id) mid FROM audits WHERE mint IN ({q}) GROUP BY mint) b ON a.id=b.mid", ch):
                    x = info[r["mint"]]; x.update(audit_passed=r["passed"], audit_reason=(r["reason"] or "")[:120])
                    try:
                        j = json.loads(r["json"] or "{}"); lay = {l.get("name"): l.get("value") for l in j.get("layers") or []}
                        x.update(mint_auth=lay.get("Mint authority"), freeze_auth=lay.get("Freeze authority"), layers=json.dumps(lay)[:1500])
                        if x.get("holders") is None and j.get("holders") is not None: x["holders"] = j.get("holders")
                    except Exception: pass
                for m, x in info.items():
                    self.db.execute("INSERT OR REPLACE INTO safety(mint,ts,mint_auth,freeze_auth,top10,dev_pct,bundle_pct,holders,buy_share,audit_passed,audit_reason,scan_status,scan_reason,layers) "
                                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (m, now, x.get("mint_auth"), x.get("freeze_auth"), x.get("top10"), x.get("dev_pct"), x.get("bundle_pct"),
                                                                           x.get("holders"), x.get("buy_share"), x.get("audit_passed"), x.get("audit_reason"), x.get("scan_status"),
                                                                           x.get("scan_reason"), x.get("layers"))); n += 1
        finally:
            d.close()
        self.db.commit(); self.stats["safety_rows"] = n
    # ---------- swap sampler ----------
    def strata_counts(self):
        cnt = collections.Counter()
        for r in self.db.execute("SELECT stratum, COUNT(*) FROM sessions WHERE complete=1 AND kind='sample' GROUP BY stratum"): cnt[r[0]] = r[1]
        return cnt
    def pick(self):
        now = time.time(); busy = {s.pool for s in self.sessions.values()}
        recent = {r[0] for r in self.db.execute("SELECT pool FROM sessions WHERE start_ts>?", (now - RESAMPLE_H * 3600,))}
        by = collections.defaultdict(list)
        for m, c in self.c.items():
            if c["state"] != "admitted" or c.get("dex") != "pumpswap" or c.get("quote") != SOL: continue
            if not c.get("pair") or c["pair"] in busy or c["pair"] in recent or c["pair"] in self.bad_pools: continue
            if now - (c.get("last_poll") or 0) > 900 or (c.get("last_liq") or 0) < MIN_LIQ: continue
            basis = c.get("migrated_at") or c.get("pair_created") or c.get("desk_first_seen") or c.get("disc_ts")
            age = now - basis; st = (band(c["last_liq"], LIQ_B), band(age, AGE_B), band(c.get("last_mc"), MC_B))
            by[st].append((m, c, age))
        if not by: return None
        cnt = self.strata_counts(); lo = min(cnt.get("|".join(k), 0) for k in by)
        st = random.choice([k for k in by if cnt.get("|".join(k), 0) == lo]); m, c, age = random.choice(by[st])
        return dict(pool=c["pair"], mint=m, name=c.get("name"), stratum="|".join(st), bands=st, liq=c["last_liq"], mc=c.get("last_mc"), age=age)
    async def get_slot(self):
        try:
            await self.rpc_b.take(); self.stats["rpc_calls"] += 1
            r = await self.http.post(HTTP, json={"jsonrpc": "2.0", "id": 1, "method": "getSlot", "params": [{"commitment": "confirmed"}]})
            if r.status_code == 429: self.rpc_b.backoff(60); return None
            return r.json().get("result")
        except Exception: return None
    async def pool_mints(self, pool):
        j = await self.rpc("getAccountInfo", [pool, {"encoding": "base64", "commitment": "confirmed"}])
        v = ((j or {}).get("result") or {}).get("value")
        if not v or v.get("owner") != PAMM: return None
        raw = base64.b64decode(v["data"][0])
        return (b58e(raw[43:75]), b58e(raw[75:107])) if len(raw) >= 107 else None
    async def open_session(self, pool, mint, name, kind, stratum, bands, liq, mc, age):
        pm = await self.pool_mints(pool)
        if not pm or SOL not in pm:
            self.bad_pools.add(pool); self.ev("pool_skip", f"{name} {pool}: {'not a pump-amm pool' if not pm else 'no WSOL side'}"); return None
        cur = self.db.execute("INSERT INTO sessions(pool,mint,name,kind,stratum,liq_band,age_band,mc_band,liq,mc,age_s,start_ts,slots_active,status) "
                              "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,'open')", (pool, mint, name, kind, stratum, bands[0], bands[1], bands[2], liq, mc, age, time.time(), self.slots))
        s = Session(cur.lastrowid, pool, mint, name, kind); s.coin_is_base = pm[1] == SOL
        self.db.execute("UPDATE sessions SET base_mint=?, quote_mint=?, coin_is_base=? WHERE id=?", (pm[0], pm[1], 1 if s.coin_is_base else 0, s.id)); self.db.commit()
        s.start_slot = await self.get_slot()
        self.sessions[s.id] = s
        if s.start_slot is None: s.c["note_noslot"] = 1
        self.db.execute("UPDATE sessions SET start_slot=? WHERE id=?", (s.start_slot, s.id)); self.db.commit()
        return s
    async def sampler_loop(self):
        await asyncio.sleep(90)    # let the first polls admit coins
        while True:
            try:
                now = time.time()
                for s in list(self.sessions.values()):
                    if now >= s.end and not getattr(s, "closing", False):
                        s.closing = True; asyncio.create_task(self.close_session(s))
                active = [s for s in self.sessions.values() if not getattr(s, "closing", False)]
                if self.disk_mode == "ok":
                    for name, pool in REF_POOLS:
                        if not any(s.pool == pool for s in active):
                            await self.open_session(pool, None, name, "ref", "REF", ("REF", "REF", "REF"), None, None, None)
                    n_sample = sum(1 for s in active if s.kind == "sample")
                    while n_sample < self.slots:
                        p = self.pick()
                        if not p: break
                        if await self.open_session(p["pool"], p["mint"], p["name"], "sample", p["stratum"], p["bands"], p["liq"], p["mc"], p["age"]): n_sample += 1
            except Exception:
                log("sampler error", traceback.format_exc()[-500:])
            await asyncio.sleep(5)
    def assign(self):
        """pool -> connection index, packing <= SUBS_PER_CONN pools per websocket connection."""
        want = [s.pool for s in self.sessions.values() if not s.done]
        need = max(1, -(-len(want) // SUBS_PER_CONN))
        while len(self.conns) < need:
            i = len(self.conns); self.conns.append({"pools": set()}); asyncio.create_task(self.ws_conn(i))
        cur = {p: i for i, cn in enumerate(self.conns) for p in cn["pools"]}
        for cn in self.conns: cn["pools"] &= set(want)
        for p in want:
            if p in cur and p in self.conns[cur[p]]["pools"]: continue
            i = min(range(len(self.conns)), key=lambda j: len(self.conns[j]["pools"]))
            self.conns[i]["pools"].add(p)
    async def ws_conn(self, i):
        backoff = 1; rid = 1000 * (i + 1)
        while True:
            cn = self.conns[i]
            if not cn["pools"]: await asyncio.sleep(2); continue
            try:
                async with websockets.connect(WSS, max_size=2 ** 23, ping_interval=20, ping_timeout=30, open_timeout=15) as ws:
                    subs, pend, live = {}, {}, {}   # sub id -> pool, req id -> pool, pool -> sub id
                    self.stats["ws_connects"] += 1; backoff = 1; last_msg = time.time()
                    while True:
                        for p in list(cn["pools"] - set(live) - set(pend.values())):
                            rid += 1; pend[rid] = p
                            await ws.send(json.dumps({"jsonrpc": "2.0", "id": rid, "method": "logsSubscribe", "params": [{"mentions": [p]}, {"commitment": "confirmed"}]}))
                        for p in list(set(live) - cn["pools"]):
                            rid += 1; sid = live.pop(p); subs.pop(sid, None)
                            await ws.send(json.dumps({"jsonrpc": "2.0", "id": rid, "method": "logsUnsubscribe", "params": [sid]}))
                        try: raw = await asyncio.wait_for(ws.recv(), timeout=1.0)
                        except asyncio.TimeoutError:
                            if live and time.time() - last_msg > 120: raise RuntimeError("ws silent 120s")
                            continue
                        last_msg = time.time(); m = json.loads(raw)
                        if "id" in m and m["id"] in pend:
                            p = pend.pop(m["id"])
                            if "result" in m: subs[m["result"]] = p; live[p] = m["result"]
                            continue
                        if m.get("method") == "logsNotification":
                            prm = m["params"]; p = subs.get(prm["subscription"])
                            if p: self.on_log(p, prm["result"])
            except asyncio.CancelledError: raise
            except Exception as e:
                self.stats["ws_drops"] += 1
                for s in self.sessions.values():
                    if s.pool in cn["pools"] and not s.done: s.c["reconnects"] += 1
                log("ws_down", i, type(e).__name__, str(e)[:100]); await asyncio.sleep(backoff); backoff = min(30, backoff * 2)
    def on_log(self, pool, res):
        val = res.get("value") or {}; slot = (res.get("context") or {}).get("slot"); now = time.time()
        self.ws_msgs.append(now)
        s = next((x for x in self.sessions.values() if x.pool == pool and not x.done), None)
        if s is None: return
        s.c["ws_msgs"] += 1; sig = val.get("signature")
        if val.get("err"): s.c["seen_fail"] += 1; return
        s.c["seen_ok"] += 1; s.seen_ok.add(sig)
        logs = val.get("logs") or []
        evs = [e for e in events_from_logs(logs) if e["pool"] == pool]
        if not evs:
            if any("Log truncated" in l for l in logs): s.c["truncated"] += 1; s.trunc.add(sig)
            else: s.c["noevent"] += 1
            return
        for ix, e in enumerate(evs):
            s.c["events"] += 1
            if self.disk_mode != "hard":
                self.swap_rows.append(swap_row(s, sig, ix, slot, now, e, "ws"))
    async def rpc(self, method, params):
        for _ in range(3):
            await self.rpc_b.take(); self.stats["rpc_calls"] += 1
            try:
                r = await self.http.post(HTTP, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
                if r.status_code in (429, 503): self.rpc_b.backoff(60); self.ev("rpc_429", method); continue
                j = r.json()
                if j.get("error") and "rate" in str(j["error"]).lower(): self.rpc_b.backoff(60); continue
                return j
            except Exception:
                await asyncio.sleep(2)
        return None
    async def close_session(self, s):
        try:
            end_slot = await self.get_slot(); s_end = time.time()
            await asyncio.sleep(6)                        # keep listening past end_slot (websocket lag ~1-2 s), then drop the subscription
            s.done = True
            await asyncio.sleep(40)                       # let confirmed signatures settle
            chain, before, pages, capped = {}, None, 0, False
            w0 = (s.start_slot + EDGE_SLOTS) if s.start_slot else None
            while w0 and end_slot:
                prm = {"limit": 1000, "commitment": "confirmed"}
                if before: prm["before"] = before
                j = await self.rpc("getSignaturesForAddress", [s.pool, prm]); pages += 1
                res = (j or {}).get("result")
                if res is None: capped = True; break
                for x in res:
                    if w0 < x["slot"] <= end_slot and not x.get("err"): chain[x["signature"]] = x["slot"]
                if len(res) < 1000 or res[-1]["slot"] <= w0: break
                before = res[-1]["signature"]
                if pages >= 15: capped = True; break
            # ws events after end_slot are outside the window; count only window sigs
            captured = sum(1 for x in chain if x in s.seen_ok and x not in s.trunc)
            missing = [x for x in chain if x not in s.seen_ok] + [x for x in s.trunc if x in chain]
            recovered = 0; undecoded = 0
            self.db.executemany("INSERT OR IGNORE INTO session_missing VALUES(?,?,?,?,0)",
                                [(s.id, x, chain.get(x), "truncated" if x in s.trunc else "ws_missed") for x in missing])
            for sig in missing[:RECOVER_MAX]:
                j = await self.rpc("getTransaction", [sig, {"encoding": "json", "maxSupportedTransactionVersion": 1, "commitment": "confirmed"}])
                tx = (j or {}).get("result")
                if not tx: undecoded += 1; continue
                evs = [e for e in events_from_tx(tx) if e["pool"] == s.pool]
                for ix, e in enumerate(evs):
                    self.swap_rows.append(swap_row(s, sig, ix, tx.get("slot"), None, e, "recovered"))
                recovered += 1; self.db.execute("UPDATE session_missing SET recovered=1 WHERE session=? AND sig=?", (s.id, sig))
            undecoded += max(0, len(missing) - RECOVER_MAX)
            n = len(chain); cov_raw = (captured / n) if n else None
            cov_final = ((n - undecoded) / n) if n else None
            ok = (not capped) and s.start_slot is not None and end_slot is not None and (n == 0 or (cov_final or 0) >= 0.995) and undecoded == 0
            note = "verify capped/failed" if capped else ("no start slot" if not s.start_slot else "")
            self.db.execute("UPDATE sessions SET end_ts=?, end_slot=?, ws_msgs=?, seen_ok=?, seen_fail=?, events=?, noevent=?, truncated=?, reconnects=?, chain_ok=?, "
                            "captured_chain=?, missing=?, recovered=?, undecoded=?, coverage_raw=?, coverage_final=?, complete=?, status=?, note=?, window_start_slot=? WHERE id=?",
                            (s_end, end_slot, s.c["ws_msgs"], s.c["seen_ok"], s.c["seen_fail"], s.c["events"], s.c["noevent"], s.c["truncated"], s.c["reconnects"],
                             n, captured, len(missing), recovered, undecoded, cov_raw, cov_final, 1 if ok else 0, "complete" if ok else "incomplete", note, w0, s.id))
            self.db.commit(); self.stats["sessions_done"] += 1
        except Exception:
            log("close_session error", traceback.format_exc()[-500:])
            self.db.execute("UPDATE sessions SET status='error', complete=0 WHERE id=?", (s.id,)); self.db.commit()
        finally:
            self.sessions.pop(s.id, None)
    # ---------- housekeeping ----------
    def adapt_slots(self):
        rows = self.db.execute("SELECT coverage_raw FROM sessions WHERE kind='sample' AND end_ts>? AND chain_ok>=20 AND coverage_raw IS NOT NULL", (time.time() - 3600,)).fetchall()
        if len(rows) < 4: return
        good = sum(1 for r in rows if r[0] >= 0.99) / len(rows); old = self.slots
        if good >= 0.9: self.slots = min(SLOTS_MAX, self.slots + 2)
        elif good < 0.8: self.slots = max(SLOTS_MIN, self.slots - 2)
        if self.slots != old: self.ev("slots", f"{old}->{self.slots} (busy sessions last 1h with raw coverage >=99%: {good:.0%} of {len(rows)})"); self.set_state("slots", self.slots)
    def capacity(self):
        now = time.time(); h = now - 3600
        r = self.db.execute("SELECT COUNT(*), SUM(chain_ok>=20), SUM(complete), AVG(coverage_raw), AVG(coverage_final), SUM(events) FROM sessions WHERE end_ts>? AND kind='sample'", (h,)).fetchone()
        while self.ws_msgs and now - self.ws_msgs[0] > 600: self.ws_msgs.popleft()
        lags = sorted(self.lags); med = lags[len(lags) // 2] if lags else None; p90 = lags[int(len(lags) * .9)] if lags else None
        disc = self.db.execute("SELECT COUNT(*) FROM coins WHERE disc_ts>?", (h,)).fetchone()[0]
        adm = self.db.execute("SELECT COUNT(*) FROM admissions WHERE ts>?", (h,)).fetchone()[0]
        t1, c1 = time.time(), sum(resource.getrusage(resource.RUSAGE_SELF)[:2]); cpu = 100 * (c1 - self.cpu0[1]) / max(1e-6, t1 - self.cpu0[0]); self.cpu0 = (t1, c1)
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
        try:
            with open("/proc/self/status") as f: rss = next(int(l.split()[1]) / 1024 for l in f if l.startswith("VmRSS"))
        except Exception: pass
        dbmb = sum(os.path.getsize(DB + x) for x in ("", "-wal") if os.path.exists(DB + x)) / 1e6
        free = shutil.disk_usage("/").free / 1e9
        self.db.execute("INSERT OR REPLACE INTO capacity VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (now, self.slots, sum(1 for s in self.sessions.values() if not s.done), r[0], r[1], r[2], r[3], r[4], len(self.ws_msgs) / 600, r[5],
                         self.dex_b.rate(), self.rpc_b.rate(), self.rpc_b.n429, self.dex_b.n429, disc, adm, len(self.c), med, p90, cpu, rss, dbmb, free, self.disk_mode))
        self.db.commit(); self.lags.clear()
        log("capacity", json.dumps(dict(slots=self.slots, tracked=len(self.c), disc_1h=disc, adm_1h=adm, sessions_1h=r[0], complete_1h=r[2], cov_raw=r[3],
                                        cpu=round(cpu, 1), rss=round(rss), db_mb=round(dbmb), free_gb=round(free, 2), stats=dict(self.stats))))
    def disk_guard(self):
        free = shutil.disk_usage("/").free / 1e9
        mode = "hard" if free < HARD_FREE_GB else "soft" if free < SOFT_FREE_GB else "ok"
        if mode != self.disk_mode: self.ev("disk_mode", f"{self.disk_mode}->{mode} free={free:.2f}GB"); self.disk_mode = mode
    def retention(self):
        now = time.time(); cut = now - SNAP_FULL_DAYS * 86400
        rows = self.db.execute("SELECT mint, ts FROM snaps WHERE ts<? AND ts>=?", (cut, cut - 3 * 3600)).fetchall()
        keep = {}; drop = []
        for m, ts in rows:
            k = (m, int(ts // 900))
            if k in keep: drop.append((m, ts))
            else: keep[k] = ts
        self.db.executemany("DELETE FROM snaps WHERE mint=? AND ts=?", drop)
        n2 = self.db.execute("DELETE FROM swaps WHERE ev_ts<?", (now - SWAP_DAYS * 86400,)).rowcount
        self.db.commit()
        if drop or n2: self.ev("retention", f"thinned {len(drop)} snaps, deleted {n2} swaps")
    async def house_loop(self):
        last_cap = last_ret = last_saf = last_disc = last_lat = 0.0
        while True:
            now = time.time()
            try:
                if self.swap_rows:
                    rows, self.swap_rows = self.swap_rows, []; self.db.executemany(INS_SWAP, rows); self.db.commit()
                self.assign()
                if now - last_disc >= 60: last_disc = now; self.refresh_desk(); self.disk_guard(); self.expire(now)
                if now - last_lat >= 300: last_lat = now; await self.dex_latest()
                if now - last_saf >= 300: last_saf = now; self.refresh_safety()
                if now - last_cap >= 600:
                    if last_cap: self.adapt_slots(); self.capacity()
                    last_cap = now
                if now - last_ret >= 3600: last_ret = now; self.retention()
            except Exception:
                log("house error", traceback.format_exc()[-500:])
            await asyncio.sleep(2)
    async def main(self):
        self.ev("start", f"research scanner up: NO orders, desk.db read-only, writing {DB}; min_liq={MIN_LIQ} dex/min={DEX_PER_MIN} rpc/min={RPC_PER_MIN} slots={self.slots} "
                         f"session={SESSION_S}s wss={WSS} tracked={len(self.c)}")
        await self.sol_price(); self.refresh_desk()
        await asyncio.gather(self.poll_loop(), self.house_loop(), self.sampler_loop())

def selftest():
    import json as _j
    logs = _j.load(open(sys.argv[2])) if len(sys.argv) > 2 else []
    for e in events_from_logs(logs): print(e)

if __name__ == "__main__":
    if "--selftest" in sys.argv: selftest(); sys.exit(0)
    try: asyncio.run(RS().main())
    except Exception: traceback.print_exc(); sys.exit(1)
