"""Free transaction-level collector PILOT (DECISION 160 / 161). Research only.

Records every successful swap / LP event on the configured pool(s) so unique buyers, net SOL inflow,
buyer concentration and large-holder sells can be computed later. It places NO orders, has no wallet,
no keys, no GMGN calls, imports nothing from the desk, and never opens desk.db. It writes only
/opt/desk/data/tx_pilot.db (earlier runs are kept and tagged in the `runs` table / `run` column).

Sources (free, no signup, no key):
  * logsSubscribe(mentions=[pool], confirmed) on TXPILOT_WSS (default publicnode; the unit uses
    wss://api.mainnet-beta.solana.com for the websocket only — connections, not HTTP — because
    publicnode's websocket silently dropped some pools).
  * getTransaction(jsonParsed, maxSupportedTransactionVersion=1) on
    https://solana-rpc.publicnode.com, a separate endpoint, so the desk's mainnet-beta HTTP budget
    and the GMGN gate are untouched.
Politeness: global cap MAX_RPS getTransaction calls/s, debounced adaptive back-off on 429/5xx
(floor 6 req/s), bounded queue. Overflow is stored as status 'dropped', never silently lost.

Each run has its own deadline persisted in the `runs` table (a crash-restart of the same
labelled run does not extend it; a new label starts a fresh window).
DECISION 163 (owner t916s3447): TXPILOT_RUN_S=0 means no deadline (runs.end_ts NULL). The deadline is re-read from
the `runs` table every 60 s, so a stop time can be set or cleared hot with
  UPDATE runs SET end_ts=<epoch or NULL> WHERE run=<n>
without a restart. On start the last captured signature of the run is seeded per pool so the first websocket
connect backfills the restart gap (getSignaturesForAddress until=last). A disk guard ends the run cleanly if the
root filesystem has less than TXPILOT_MIN_FREE_GB (default 1.2) free."""
from __future__ import annotations
import asyncio, collections, json, math, os, shutil, sqlite3, sys, time, traceback
import httpx, websockets

DB = os.environ.get("TXPILOT_DB", "/opt/desk/data/tx_pilot.db")
HTTP = os.environ.get("TXPILOT_HTTP", "https://solana-rpc.publicnode.com")
WSS = os.environ.get("TXPILOT_WSS", "wss://solana-rpc.publicnode.com")
POOLS = [p.split("=", 1) for p in os.environ.get("TXPILOT_POOLS", "").split(",") if "=" in p]   # name=poolAddress
LABEL = os.environ.get("TXPILOT_RUN", "qepe24")
RUN_S = float(os.environ.get("TXPILOT_RUN_S", 86400))
MAX_RPS = float(os.environ.get("TXPILOT_MAX_RPS", 10))
WORKERS = int(os.environ.get("TXPILOT_WORKERS", 8))
MAXQ = int(os.environ.get("TXPILOT_MAXQ", 800))
MIN_FREE_GB = float(os.environ.get("TXPILOT_MIN_FREE_GB", 1.2))
RPS_FLOOR = 6.0
WSOL = "So11111111111111111111111111111111111111112"
LAMPORT = 1e9

SCHEMA = """
PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS pools(pool TEXT PRIMARY KEY, name TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS runs(
  run INTEGER PRIMARY KEY, label TEXT, start_ts REAL, end_ts REAL, pools TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS swaps(
  sig TEXT PRIMARY KEY, pool TEXT, recv_ts REAL, slot INTEGER, block_time INTEGER, status TEXT,
  side TEXT,            -- buy | sell | lp_add | lp_remove | other   (from the POOL vault deltas: token leaves pool = buy)
  sol REAL,             -- |pool WSOL vault delta| in SOL (excludes protocol fees paid to fee accounts)
  tok REAL,             -- |pool token vault delta|
  wallet TEXT,          -- fee payer / first signer
  wallet_tok_pre REAL, wallet_tok_post REAL,   -- signer's own balance of the coin before/after (NULL if it holds no token account entry)
  wallet_sol_delta REAL,                       -- signer lamport change in SOL (includes fee and tips)
  pool_sol_post REAL, pool_tok_post REAL, attempts INTEGER);
CREATE INDEX IF NOT EXISTS swaps_pool_bt ON swaps(pool, block_time);
CREATE INDEX IF NOT EXISTS swaps_pool_recv ON swaps(pool, recv_ts);
CREATE TABLE IF NOT EXISTS stats10s(bucket INTEGER, pool TEXT, ws_msgs INTEGER, seen_ok INTEGER, seen_fail INTEGER, fetched_ok INTEGER,
  dropped INTEGER, notfound INTEGER, parse_err INTEGER, queue_len INTEGER, rps REAL, PRIMARY KEY(bucket, pool));
CREATE TABLE IF NOT EXISTS events(ts REAL, kind TEXT, detail TEXT);
"""
INS_SWAPS = ("INSERT OR IGNORE INTO swaps(sig,pool,recv_ts,slot,block_time,status,side,sol,tok,wallet,"
             "wallet_tok_pre,wallet_tok_post,wallet_sol_delta,pool_sol_post,pool_tok_post,attempts,run) "
             "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)")
INS_STATS = ("INSERT OR REPLACE INTO stats10s(bucket,pool,ws_msgs,seen_ok,seen_fail,fetched_ok,dropped,"
             "notfound,parse_err,queue_len,rps,run) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)")

def log(*a): print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)

def f(x):
    try: return float(x)
    except Exception: return 0.0

def decode(tx: dict, pool: str):
    """-> dict of row fields from a jsonParsed getTransaction result, or raise ValueError."""
    meta = tx.get("meta") or {}
    if meta.get("err"): return {"status": "failed_tx"}
    pre = {b["accountIndex"]: b for b in meta.get("preTokenBalances") or []}
    post = {b["accountIndex"]: b for b in meta.get("postTokenBalances") or []}
    amt = lambda b: f((b or {}).get("uiTokenAmount", {}).get("uiAmountString") or 0)
    idx = set(pre) | set(post)
    d_sol = d_tok = ps = pt = 0.0; base = None; seen_pool = False
    for i in idx:
        b = post.get(i) or pre.get(i)
        if b.get("owner") != pool: continue
        seen_pool = True
        dv = amt(post.get(i)) - amt(pre.get(i))
        if b["mint"] == WSOL: d_sol += dv; ps += amt(post.get(i))
        else: d_tok += dv; pt += amt(post.get(i)); base = b["mint"]
    if not seen_pool or base is None: raise ValueError("no pool vault balances")
    keys = (tx.get("transaction") or {}).get("message", {}).get("accountKeys") or []
    signer = next((k["pubkey"] for k in keys if isinstance(k, dict) and k.get("signer")), None)
    wt_pre = wt_post = None
    if signer:
        pw = [amt(b) for b in pre.values() if b.get("owner") == signer and b["mint"] == base]
        qw = [amt(b) for b in post.values() if b.get("owner") == signer and b["mint"] == base]
        if pw or qw: wt_pre, wt_post = sum(pw), sum(qw)
    pb, qb = meta.get("preBalances") or [], meta.get("postBalances") or []
    wsd = (qb[0] - pb[0]) / LAMPORT if pb and qb else None
    eps = 1e-12
    if d_tok < -eps and d_sol > eps: side = "buy"
    elif d_tok > eps and d_sol < -eps: side = "sell"
    elif d_tok > eps and d_sol > eps: side = "lp_add"
    elif d_tok < -eps and d_sol < -eps: side = "lp_remove"
    else: side = "other"
    return dict(status="ok", side=side, sol=abs(d_sol), tok=abs(d_tok), wallet=signer, wallet_tok_pre=wt_pre, wallet_tok_post=wt_post,
                wallet_sol_delta=wsd, pool_sol_post=ps, pool_tok_post=pt)

def migrate(db):
    """Add the runs table and a `run` column; tag the first (untagged) pilot as run 1. Never deletes rows."""
    db.executescript(SCHEMA)
    cols = lambda t: {r[1] for r in db.execute(f"PRAGMA table_info({t})")}
    for t in ("swaps", "stats10s", "events"):
        if "run" not in cols(t):
            db.execute(f"ALTER TABLE {t} ADD COLUMN run INTEGER")
    if db.execute("SELECT 1 FROM runs WHERE run=1").fetchone() is None:
        st = db.execute("SELECT value FROM meta WHERE key='start_ts'").fetchone()
        et = db.execute("SELECT value FROM meta WHERE key='end_ts'").fetchone()
        if st and et:
            db.execute("INSERT INTO runs(run,label,start_ts,end_ts,pools,note) VALUES(1,'pilot3',?,?,?,?)",
                       (float(st[0]), float(et[0]), "QEPE,GCM,QCOMP", "first 3-pool attempt, stopped early"))
            for t in ("swaps", "stats10s", "events"):
                db.execute(f"UPDATE {t} SET run=1 WHERE run IS NULL")
    db.execute("CREATE INDEX IF NOT EXISTS swaps_run ON swaps(run, pool, block_time)")
    db.commit()

class Pilot:
    def __init__(self):
        self.db = sqlite3.connect(DB, timeout=30)
        migrate(self.db)
        self.pools = {addr: name for name, addr in POOLS}
        self.pending = 0; self.q = collections.deque()                # (sig, pool, recv_ts, attempts)
        self.seen = {p: collections.OrderedDict() for p in self.pools}
        self.rows = []; self.stat = collections.defaultdict(lambda: collections.Counter())
        self.rps = MAX_RPS; self.last_err = 0.0; self.tokens = 0.0; self.last_fill = time.time(); self.fetch_t = collections.deque()
        self.last_sig = {}; self.stop = False; self.last_ws_msg = time.time()
        for n, a in POOLS: self.db.execute("INSERT OR IGNORE INTO pools(pool,name,note) VALUES(?,?,?)", (a, n, "pilot pool"))
        now = time.time()
        row = self.db.execute("SELECT run, end_ts FROM runs WHERE label=? ORDER BY run DESC LIMIT 1", (LABEL,)).fetchone()
        if row and (row[1] is None or float(row[1]) > now):
            self.run_id = int(row[0]); self.end_ts = math.inf if row[1] is None else float(row[1])
        else:
            end = None if RUN_S <= 0 else now + RUN_S
            self.db.execute("INSERT INTO runs(label,start_ts,end_ts,pools,note) VALUES(?,?,?,?,?)",
                            (LABEL, now, end, ",".join(n for n, _ in POOLS), "free run" + (" (no deadline)" if end is None else f" {RUN_S/3600:g}h")))
            self.run_id = self.db.execute("SELECT last_insert_rowid()").fetchone()[0]
            self.end_ts = math.inf if end is None else end
        for a in self.pools:   # seed the gap backfill with the last signature this run already stored for the pool
            r = self.db.execute("SELECT sig FROM swaps WHERE run=? AND pool=? AND status='ok' AND slot IS NOT NULL ORDER BY slot DESC, block_time DESC LIMIT 1",
                                (self.run_id, a)).fetchone()
            if r: self.last_sig[a] = r[0]
        self.db.commit()
    def reload_deadline(self):
        r = self.db.execute("SELECT end_ts FROM runs WHERE run=?", (self.run_id,)).fetchone()
        new = math.inf if (r is None or r[0] is None) else float(r[0])
        if new != self.end_ts:
            self.ev("deadline", "none" if new == math.inf else time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(new))); self.end_ts = new
    def ev(self, kind, detail=""):
        self.db.execute("INSERT INTO events(ts,kind,detail,run) VALUES(?,?,?,?)", (time.time(), kind, str(detail)[:300], self.run_id)); self.db.commit(); log(kind, detail)
    def srow(self, sig, pool, ts, slot, bt, status, side=None, sol=None, tok=None, wallet=None, wpre=None, wpost=None, wsd=None, psol=None, ptok=None, att=0):
        return (sig, pool, ts, slot, bt, status, side, sol, tok, wallet, wpre, wpost, wsd, psol, ptok, att, self.run_id)
    # ---------- rate limiter ----------
    async def take(self):
        while True:
            now = time.time(); self.tokens = min(self.rps, self.tokens + (now - self.last_fill) * self.rps); self.last_fill = now
            if self.tokens >= 1: self.tokens -= 1; return
            await asyncio.sleep(0.02)
    def back_off(self, why):
        now = time.time()
        if now - self.last_err < 5: return
        self.rps = max(RPS_FLOOR, self.rps * 0.5); self.last_err = now
        self.ev("backoff", f"{why} rps->{self.rps:.1f}")
    # ---------- intake ----------
    def enqueue(self, sig, pool, ts, attempts=0, front=False):
        if sig in self.seen[pool]: return
        self.seen[pool][sig] = 1
        if len(self.seen[pool]) > 20000: self.seen[pool].popitem(last=False)
        (self.q.appendleft if front else self.q.append)((sig, pool, ts, attempts))
        while len(self.q) > MAXQ:
            s, p, t, a = self.q.popleft()
            self.rows.append(self.srow(s, p, t, None, None, "dropped", att=a)); self.stat[p]["dropped"] += 1
    async def on_log(self, pool, val):
        self.stat[pool]["ws_msgs"] += 1
        self.last_sig[pool] = val["signature"]
        if val.get("err"): self.stat[pool]["seen_fail"] += 1; return
        self.stat[pool]["seen_ok"] += 1
        self.enqueue(val["signature"], pool, time.time())
    async def ws_loop(self, paddr):
        backoff = 1
        while not self.stop:
            try:
                async with websockets.connect(WSS, max_size=2 ** 23, ping_interval=20, ping_timeout=30, open_timeout=15) as ws:
                    subs = {}
                    for i, addr in enumerate([paddr], 1):
                        await ws.send(json.dumps({"jsonrpc": "2.0", "id": i, "method": "logsSubscribe", "params": [{"mentions": [addr]}, {"commitment": "confirmed"}]}))
                    self.ev("ws_connected", self.pools[paddr]); backoff = 1; self.last_ws_msg = time.time()
                    idmap = {i: addr for i, addr in enumerate([paddr], 1)}
                    await self.backfill(paddr)
                    while not self.stop:
                        raw = await asyncio.wait_for(ws.recv(), timeout=90)
                        m = json.loads(raw); self.last_ws_msg = time.time()
                        if "id" in m and "result" in m and m["id"] in idmap: subs[m["result"]] = idmap[m["id"]]; continue
                        if m.get("method") == "logsNotification":
                            p = m["params"]; pool = subs.get(p["subscription"])
                            if pool: await self.on_log(pool, p["result"]["value"])
            except asyncio.CancelledError: raise
            except Exception as e:
                if self.stop: break
                self.ev("ws_down", f"{type(e).__name__}: {str(e)[:120]}"); await asyncio.sleep(backoff); backoff = min(30, backoff * 2)
    async def backfill(self, only):
        """After (re)connect, fill the gap since the last signature seen per pool using getSignaturesForAddress (cheap, 1 call per pool)."""
        async with httpx.AsyncClient(timeout=20) as c:
            for pool, last in [(k, v) for k, v in self.last_sig.items() if k == only]:
                try:
                    await self.take()
                    r = (await c.post(HTTP, json={"jsonrpc": "2.0", "id": 1, "method": "getSignaturesForAddress", "params": [pool, {"limit": 300, "until": last, "commitment": "confirmed"}]})).json()
                    n = 0
                    for x in reversed(r.get("result") or []):
                        if not x.get("err"): self.enqueue(x["signature"], pool, time.time()); n += 1
                    if n: self.ev("backfill", f"{self.pools[pool]} +{n} sigs")
                except Exception as e: self.ev("backfill_err", e)
    def requeue(self, item):
        self.pending -= 1; self.q.append(item)
    # ---------- fetch ----------
    async def worker(self, wid):
        async with httpx.AsyncClient(timeout=20, limits=httpx.Limits(max_connections=WORKERS + 2)) as c:
            while not self.stop or self.q or self.pending:
                if not self.q: await asyncio.sleep(0.05); continue
                sig, pool, ts, att = self.q.popleft()
                await self.take()
                try:
                    resp = await c.post(HTTP, json={"jsonrpc": "2.0", "id": 1, "method": "getTransaction", "params": [sig, {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 1, "commitment": "confirmed"}]})
                    if resp.status_code in (429, 500, 502, 503, 504): self.back_off(resp.status_code); self.q.appendleft((sig, pool, ts, att)); await asyncio.sleep(1.0); continue
                    r = resp.json()
                except Exception as e:
                    att += 1
                    if att < 4: self.q.appendleft((sig, pool, ts, att))
                    else: self.stat[pool]["parse_err"] += 1; self.rows.append(self.srow(sig, pool, ts, None, None, "fetch_err", att=att))
                    await asyncio.sleep(0.5); continue
                if r.get("error"):
                    if r["error"].get("code") == 429 or "rate" in str(r["error"]).lower(): self.back_off("rpc-error"); self.q.appendleft((sig, pool, ts, att)); await asyncio.sleep(1.0); continue
                tx = r.get("result")
                if r.get("error") and not tx:
                    self.ev("rpc_err", str(r["error"])[:160]); self.stat[pool]["parse_err"] += 1
                    self.rows.append(self.srow(sig, pool, ts, None, None, "fetch_err", att=att)); continue
                if not tx:
                    att += 1
                    if att < 6:
                        self.pending += 1; asyncio.get_running_loop().call_later(1.5, self.requeue, (sig, pool, ts, att))
                    else: self.stat[pool]["notfound"] += 1; self.rows.append(self.srow(sig, pool, ts, None, None, "notfound", att=att))
                    continue
                try:
                    d = decode(tx, pool)
                except Exception as e:
                    self.stat[pool]["parse_err"] += 1; self.rows.append(self.srow(sig, pool, ts, tx.get("slot"), tx.get("blockTime"), "parse_err", att=att)); continue
                if d["status"] == "failed_tx": self.stat[pool]["seen_fail"] += 1; continue
                self.stat[pool]["fetched_ok"] += 1; self.fetch_t.append(time.time())
                self.rows.append(self.srow(sig, pool, ts, tx.get("slot"), tx.get("blockTime"), "ok", d["side"], d["sol"], d["tok"], d["wallet"], d["wallet_tok_pre"], d["wallet_tok_post"],
                                  d["wallet_sol_delta"], d["pool_sol_post"], d["pool_tok_post"], att))
    # ---------- writer ----------
    async def writer(self):
        last_stat = int(time.time() // 10)
        while True:
            await asyncio.sleep(1.0)
            rows, self.rows = self.rows, []
            if rows:
                self.db.executemany(INS_SWAPS, rows); self.db.commit()
            b = int(time.time() // 10)
            if b != last_stat:
                while self.fetch_t and self.fetch_t[0] < time.time() - 10: self.fetch_t.popleft()
                for pool in self.pools:
                    c = self.stat.pop(pool, collections.Counter())
                    self.db.execute(INS_STATS, (last_stat * 10, pool, c["ws_msgs"], c["seen_ok"], c["seen_fail"], c["fetched_ok"],
                                    c["dropped"], c["notfound"], c["parse_err"], len(self.q), self.rps, self.run_id))
                self.db.commit(); last_stat = b
                if time.time() - self.last_err > 30 and self.rps < MAX_RPS: self.rps = min(MAX_RPS, self.rps + 1.0)
            if b % 6 == 0 and b != getattr(self, "_dl_b", None):
                self._dl_b = b; self.reload_deadline()
                if shutil.disk_usage("/").free < MIN_FREE_GB * 1e9:
                    self.ev("disk_guard", f"free disk below {MIN_FREE_GB} GB; ending run"); self.db.execute("UPDATE runs SET end_ts=? WHERE run=?", (time.time(), self.run_id)); self.db.commit(); self.stop = True; return
            if time.time() > self.end_ts: self.stop = True; return
            if time.time() - self.last_ws_msg > 120: self.ev("ws_silent", ">120s without any notification; reconnect"); self.last_ws_msg = time.time()
    async def run(self):
        if not self.pools: raise SystemExit("no pools configured")
        if time.time() > self.end_ts: log("deadline already passed; exiting"); return
        endtxt = "none" if self.end_ts == math.inf else time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(self.end_ts))
        self.ev("start", f"run={self.run_id}/{LABEL} pools={[n for n,_ in POOLS]} end={endtxt} max_rps={MAX_RPS} src={HTTP} wss={WSS} seeded={len(self.last_sig)}")
        wst = [asyncio.create_task(self.ws_loop(a)) for a in self.pools]; ws = [asyncio.create_task(self.worker(i)) for i in range(WORKERS)]
        await self.writer()
        for t in wst: t.cancel()
        await asyncio.gather(*ws, return_exceptions=True)
        rows, self.rows = self.rows, []
        if rows: self.db.executemany(INS_SWAPS, rows)
        self.ev("end", "run window complete; exiting"); self.db.commit()

if __name__ == "__main__":
    try: asyncio.run(Pilot().run())
    except SystemExit: raise
    except Exception: traceback.print_exc(); sys.exit(1)
