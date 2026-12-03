"""Shadow-buy logger (DECISION 158, owner t894u). Research only: places NO orders, never touches the wallet, no keys.

Runs as its own systemd unit (desk-shadow.service), separate from desk.service. It tails the desk's existing decision
tables READ-ONLY (desk.db opened mode=ro) and, for every Wide Dip / Hot Dip / Young Coin candidate that reaches a
decision (bought, rejected by any gate, refused, missed), opens a VIRTUAL position at the signal price and samples it
at +0/5/15/30/60/120/180 s and 5/10/20 min:
  * pool price straight from the pool account over the public Solana RPC (poolprice.py, read-only), DexScreener fallback
  * SOL-side / token-side reserves for constant-product pools, and the AMM price impact of a $10 / $100 buy
  * a Jupiter lite-api buy+sell round-trip quote for priority candidates only (strict small budget, backs off on 429)
Writes only to /opt/desk/data/shadow.db (its own file, so no lock contention with desk.db). No GMGN calls."""
from __future__ import annotations
import asyncio, json, os, sqlite3, sys, time, traceback
import httpx

sys.path.insert(0, "/opt/desk")
import poolprice as pp  # read-only helpers (no network, no signing)

DESK_DB = os.environ.get("SHADOW_DESK_DB", "/opt/desk/desk.db")
SHADOW_DB = os.environ.get("SHADOW_DB", "/opt/desk/data/shadow.db")
RPC = "https://api.mainnet-beta.solana.com"     # same public RPC the desk uses; we stay far under its limits
JUP_QUOTE = "https://lite-api.jup.ag/swap/v1/quote"
DEX_TOKENS = "https://api.dexscreener.com/tokens/v1/solana/"
SOL = "So11111111111111111111111111111111111111112"
OFFSETS = [0, 5, 15, 30, 60, 120, 180, 300, 600, 1200]
JUP_OFFSETS = {5, 120}            # round-trip quotes for priority candidates at these offsets only
JUP_PER_MIN = 6                   # desk's own Jupiter budget is 50/min on the same IP; we take a small slice
RPC_MIN_GAP = 1.0                 # seconds between our RPC calls (public RPC: 100 req / 10 s per IP)
RPC_PER_MIN = 40
DEX_PER_MIN = 20
MAX_OPEN = 400                    # cap on concurrently tracked virtual positions
CP_FEE = 0.0025                   # LP fee used for AMM-math round trip (GMGN 1%/side fees are added in research)
POLL_S = 2.0

SOURCES = [  # (table, strategy, kind)
    ("strat_f_evals", "wide_dip", "eval"), ("strat_hd_evals", "hot_dip", "eval"),
    ("strat_f_signals", "wide_dip", "signal"), ("strat_hd_signals", "hot_dip", "signal"),
    ("strat_f_ws", "wide_dip", "ws"), ("strat_hd_ws", "hot_dip", "ws"),
    ("ypc_evals", "young_coin", "ypc"), ("skips", "executor", "skip"),
]

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS shadow_state(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS shadow_cands(
  id INTEGER PRIMARY KEY, src TEXT, src_id INTEGER, strategy TEXT, mint TEXT, name TEXT,
  obs_ts REAL, bar_ts REAL, sig_ts REAL, decision_ts REAL, seen_ts REAL,
  outcome TEXT, gate TEXT, priority INTEGER, sig_px REAL, mc REAL, liq_est REAL, dex_liq REAL, order_id INTEGER,
  pool TEXT, pool_label TEXT, pool_kind TEXT, pool_err TEXT, t0_px REAL, status TEXT, info TEXT, near_ath TEXT,
  UNIQUE(src, src_id));
CREATE INDEX IF NOT EXISTS shadow_cands_mint ON shadow_cands(mint, obs_ts);
CREATE INDEX IF NOT EXISTS shadow_cands_status ON shadow_cands(status);
CREATE TABLE IF NOT EXISTS shadow_samples(
  id INTEGER PRIMARY KEY, cand_id INTEGER, off_s INTEGER, ts REAL, dt_s REAL,
  px_usd REAL, px_sol REAL, px_src TEXT, ret_vs_sig REAL, ret_vs_t0 REAL,
  sol_reserve REAL, tok_reserve REAL, liq_usd REAL, imp10_pct REAL, imp100_pct REAL,
  jup_rt_pct REAL, jup_route TEXT, jup_impact REAL, err TEXT, UNIQUE(cand_id, off_s));
CREATE INDEX IF NOT EXISTS shadow_samples_cand ON shadow_samples(cand_id);
"""


def log(*a):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)


def num(x):
    try:
        v = float(x)
        return v if v == v else None
    except (TypeError, ValueError):
        return None


class Bucket:
    def __init__(self, per_min, min_gap=0.0):
        self.per_min, self.min_gap, self.st, self.pause_until = per_min, min_gap, [], 0.0

    def ok(self):
        now = time.time()
        self.st = [t for t in self.st if now - t < 60]
        return now >= self.pause_until and len(self.st) < self.per_min and (not self.st or now - self.st[-1] >= self.min_gap)

    async def take(self):
        while not self.ok():
            await asyncio.sleep(0.25)
        self.st.append(time.time())

    def backoff(self, s):
        self.pause_until = time.time() + s


class Shadow:
    def __init__(self):
        os.makedirs(os.path.dirname(SHADOW_DB), exist_ok=True)
        self.db = sqlite3.connect(SHADOW_DB, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(shadow_cands)")}
        if "near_ath" not in cols:                       # DECISION 158 follow-up: near-ATH verdict per signal
            self.db.execute("ALTER TABLE shadow_cands ADD COLUMN near_ath TEXT")
        self.http = httpx.AsyncClient(timeout=12, headers={"User-Agent": "grokbot-desk-shadow/1"})
        self.rpc_b, self.jup_b, self.dex_b = Bucket(RPC_PER_MIN, RPC_MIN_GAP), Bucket(JUP_PER_MIN, 2.0), Bucket(DEX_PER_MIN, 1.0)
        self.specs = {}        # mint -> spec | {"err": str}
        self.dec = {}          # mint -> decimals
        self.sol_usd, self.sol_usd_ts = None, 0.0
        self.jq: asyncio.Queue = asyncio.Queue(maxsize=200)
        self.stats = {"rpc": 0, "rpc_err": 0, "jup": 0, "jup_err": 0, "dex": 0, "samples": 0, "cands": 0}

    # ---------- desk.db read-only tail
    def desk(self):
        c = sqlite3.connect(f"file:{DESK_DB}?mode=ro", uri=True, timeout=5)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA query_only=1")
        return c

    def state(self, k, default=None):
        r = self.db.execute("SELECT value FROM shadow_state WHERE key=?", (k,)).fetchone()
        return r[0] if r else default

    def set_state(self, k, v):
        self.db.execute("INSERT OR REPLACE INTO shadow_state(key,value) VALUES(?,?)", (k, str(v)))

    def init_cursors(self):
        c = self.desk()
        try:
            for t, _, _ in SOURCES:
                if self.state(f"last:{t}") is None:
                    mx = c.execute(f"SELECT COALESCE(MAX(id),0) FROM {t}").fetchone()[0]
                    self.set_state(f"last:{t}", max(0, mx - int(os.environ.get("SHADOW_BACKFILL", "0"))))
            self.db.commit()
        finally:
            c.close()

    def to_cand(self, t, strat, kind, r, c):
        d = dict(r)
        base = {"src": t, "src_id": d["id"], "strategy": strat, "mint": d.get("mint"), "name": d.get("name"),
                "obs_ts": num(d.get("ts")), "bar_ts": num(d.get("bar_ts")), "sig_ts": None, "decision_ts": None,
                "mc": num(d.get("mc")), "liq_est": num(d.get("liq_est")), "dex_liq": num(d.get("dex_liq")),
                "order_id": None, "sig_px": num(d.get("px")), "priority": 0, "info": {}}
        if kind == "eval":
            ok = int(d.get("ok") or 0)
            base.update(outcome="signal" if ok else "rejected", gate=None if ok else d.get("why"), priority=1 if ok else 0)
            base["info"] = {k: d.get(k) for k in ("age_min", "rise_pct", "pull_pct", "above_hi_pct", "green", "vol_x", "up_share", "top10", "bp")}
        elif kind == "signal":
            act = d.get("action")
            base.update(outcome=act, gate=None if act == "bought" else d.get("reason"), order_id=d.get("order_id"), priority=2)
            base["info"] = {k: d.get(k) for k in ("age_min", "rise_pct", "pull_pct", "hi", "vol_x", "up_share", "lag_s", "mode", "reason")}
            try:
                fi = json.loads(d.get("info") or "{}")
                base["sig_px"] = num(fi.get("sigPx")) or base["sig_px"]
                base["info"]["f_info"] = {k: fi.get(k) for k in ("dexLiq", "txns", "lagS", "roundTrip", "bundlePct") if k in fi}
                na = fi.get("nearAth")                    # DECISION 157 verdict: pass / skip / unknown
                base["info"]["nearAth"] = na
                base["near_ath"] = (na or {}).get("status") or ("absent" if na is None else None)
            except Exception:
                pass
        elif kind == "ws":
            act = d.get("action") or ""
            if act == "no signal":
                return None                     # per-bar rejects are already covered by the *_evals rows
            base.update(sig_px=num(d.get("c")), outcome="missed" if act != "buy" else "signal",
                        gate=f"{act}: {d.get('ws_why') or ''} {d.get('gecko_why') or ''}".strip(), priority=1)
            base["info"] = {k: d.get(k) for k in ("o", "h", "l", "c", "ws_vol", "n", "path", "detect_s", "action", "ws_why", "gecko_why")}
        elif kind == "ypc":
            res = d.get("result") or ""
            base.update(sig_px=num(d.get("sig_px")), sig_ts=num(d.get("sig_ts")), decision_ts=num(d.get("decision_ts")),
                        dex_liq=num(d.get("liq")), outcome="bought" if res in ("buy", "live_buy", "bought") else res,
                        gate=None if res != "skip" else d.get("reason"), priority=2 if res != "skip" else (1 if (num(d.get("liq")) or 0) > 0 else 0))
            base["info"] = {k: d.get(k) for k in ("result", "reason", "buy_share", "top10", "bundle_pct", "dev_pct", "flags_known", "detail")}
        elif kind == "skip":
            base.update(outcome="missed", gate=f"{d.get('agent')}: {d.get('reason')}", priority=0)
            base["strategy"] = "executor"
        return base

    def tail(self):
        try:
            c = self.desk()
        except Exception as e:
            log("desk.db open failed", e); return
        try:
            n_open = self.db.execute("SELECT COUNT(*) FROM shadow_cands WHERE status='open'").fetchone()[0]
            for t, strat, kind in SOURCES:
                last = int(self.state(f"last:{t}", 0))
                rows = c.execute(f"SELECT * FROM {t} WHERE id>? ORDER BY id LIMIT 500", (last,)).fetchall()
                for r in rows:
                    last = r["id"]
                    cd = self.to_cand(t, strat, kind, r, c)
                    if not cd or not cd["mint"]:
                        continue
                    co = c.execute("SELECT pool, pool_label FROM coins WHERE mint=?", (cd["mint"],)).fetchone()
                    status = "open"
                    if n_open >= MAX_OPEN and cd["priority"] == 0:
                        status = "cap_skipped"
                    self.db.execute(
                        "INSERT OR IGNORE INTO shadow_cands(src,src_id,strategy,mint,name,obs_ts,bar_ts,sig_ts,decision_ts,seen_ts,outcome,gate,"
                        "priority,sig_px,mc,liq_est,dex_liq,order_id,pool,pool_label,status,info,near_ath) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (t, cd["src_id"], cd["strategy"], cd["mint"], cd["name"], cd["obs_ts"], cd["bar_ts"], cd["sig_ts"],
                         cd["decision_ts"], time.time(), cd["outcome"], cd["gate"], cd["priority"], cd["sig_px"], cd["mc"],
                         cd["liq_est"], cd["dex_liq"], cd["order_id"], co["pool"] if co else None,
                         co["pool_label"] if co else None, status, json.dumps(cd["info"], default=str), cd.get("near_ath")))
                    self.stats["cands"] += 1
                    n_open += status == "open"
                self.set_state(f"last:{t}", last)
            self.db.commit()
        finally:
            c.close()

    # ---------- network (read-only)
    async def rpc(self, method, params):
        await self.rpc_b.take()
        self.stats["rpc"] += 1
        try:
            r = await self.http.post(RPC, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
            if r.status_code == 429:
                self.rpc_b.backoff(20); raise RuntimeError("rpc 429")
            d = r.json()
            if "error" in d:
                raise RuntimeError(f"rpc error {str(d['error'])[:80]}")
            return d["result"]
        except Exception:
            self.stats["rpc_err"] += 1
            raise

    async def accounts(self, keys):
        out = {}
        for i in range(0, len(keys), 100):
            ch = keys[i:i + 100]
            res = await self.rpc("getMultipleAccounts", [ch, {"encoding": "base64", "commitment": "confirmed"}])
            for k, v in zip(ch, res["value"]):
                out[k] = v
        return out

    async def sol_price(self):
        if self.sol_usd and time.time() - self.sol_usd_ts < 300:
            return self.sol_usd
        try:
            r = await self.http.get("https://api.coinbase.com/v2/prices/SOL-USD/spot")
            self.sol_usd = float(r.json()["data"]["amount"]); self.sol_usd_ts = time.time()
        except Exception as e:
            log("sol price failed", e)
            if not self.sol_usd:
                c = self.desk()
                try:
                    v = c.execute("SELECT sol_usd FROM gmgn_orders WHERE sol_usd>0 ORDER BY id DESC LIMIT 1").fetchone()
                    self.sol_usd = v[0] if v else None
                finally:
                    c.close()
        return self.sol_usd

    async def resolve_specs(self, mints_pools):
        need = [(m, p) for m, p in mints_pools if m not in self.specs]
        if not need:
            return
        lookups = [(m, p) for m, p in need if p]
        for m, p in need:
            if not p:
                self.specs[m] = {"err": "no pool in coins"}
        if not lookups:
            return
        try:
            accs = await self.accounts([p for _, p in lookups])
        except Exception as e:
            log("pool describe failed", e); return
        dec_need = set()
        for m, p in lookups:
            a = accs.get(p)
            try:
                if not a:
                    raise pp.Unsupported("pool account missing")
                spec = pp.describe(p, a["owner"], pp.b64(a), m)
                self.specs[m] = spec
                dec_need.update(x for x in pp.needs_decimals(spec) if x not in self.dec)
            except pp.Unsupported as e:
                self.specs[m] = {"err": f"unsupported: {e}"}
            except Exception as e:
                self.specs[m] = {"err": f"describe: {e}"}
        if dec_need:
            try:
                da = await self.accounts(sorted(dec_need))
                for k, v in da.items():
                    d = pp.mint_decimals(pp.b64(v))
                    if d is not None:
                        self.dec[k] = d
            except Exception as e:
                log("decimals failed", e)
        for m, _ in lookups:
            s = self.specs.get(m)
            if s and "kind" in s:
                for mk, dk in (("mint_a", "dec_a"), ("mint_b", "dec_b")):
                    if s.get(mk) and dk not in s and s[mk] in self.dec:
                        s[dk] = self.dec[s[mk]]
        for m, p in lookups:
            s = self.specs.get(m) or {}
            self.db.execute("UPDATE shadow_cands SET pool_kind=COALESCE(?,pool_kind), pool_err=? WHERE mint=? AND status='open'",
                            (s.get("kind"), s.get("err"), m))
        self.db.commit()

    @staticmethod
    def reserves(spec, datas):
        """(token_reserve, quote_reserve) in whole units for constant-product vault pools, else (None, None)."""
        if spec["kind"] == "pump_curve":
            pool = datas[0]
            return pp.u64(pool, 8) / 1e6, pp.u64(pool, 16) / 1e9
        if spec["kind"] not in pp.VAULT_KINDS:
            return None, None
        pool, ra, rb = datas[0], pp.token_amount(datas[1]), pp.token_amount(datas[2])
        if None in (pool, ra, rb):
            return None, None
        if spec["kind"] == "pumpswap" and len(pool) >= 253:
            adj = pp.struct.unpack_from("<q", pool, 245)[0]
            if spec["a_is_mint"]:
                rb += adj
            else:
                ra += adj
        if spec["kind"] == "raydium_v4":
            ra -= pp.u64(pool, 192); rb -= pp.u64(pool, 200)
        elif spec["kind"] == "raydium_cpmm":
            ra -= pp.u64(pool, 341) + pp.u64(pool, 357); rb -= pp.u64(pool, 349) + pp.u64(pool, 365)
            if len(pool) >= 413:
                ra -= pp.u64(pool, 397); rb -= pp.u64(pool, 405)
        da, db = spec.get("dec_a"), spec.get("dec_b")
        if da is None or db is None:
            return None, None
        a, b = ra / 10 ** da, rb / 10 ** db
        return (a, b) if spec["a_is_mint"] else (b, a)

    @staticmethod
    def imp_amm(quote, x):
        """Price impact % (avg fill vs mid, before fees) of buying with x quote units on a constant-product pool = x/Q.
        (An instant CP buy+sell round trip loses only fees; the real round-trip loss is price drift, which the samples show.)"""
        if not quote or quote <= 0 or not x:
            return None
        return round(100 * x * (1 - CP_FEE) / quote, 4)

    async def dex_prices(self, mints):
        out = {}
        for i in range(0, len(mints), 30):
            ch = mints[i:i + 30]
            await self.dex_b.take()
            self.stats["dex"] += 1
            try:
                r = await self.http.get(DEX_TOKENS + ",".join(ch))
                if r.status_code == 429:
                    self.dex_b.backoff(60); continue
                for p in r.json() or []:
                    m = (p.get("baseToken") or {}).get("address")
                    liq = num((p.get("liquidity") or {}).get("usd")) or 0
                    if m in ch and (m not in out or liq > out[m][1]):
                        out[m] = (num(p.get("priceUsd")), liq, num(p.get("priceNative")))
            except Exception as e:
                log("dex failed", e)
        return out

    # ---------- sampling
    def due(self, now):
        rows = self.db.execute("SELECT c.*, (SELECT COUNT(*) FROM shadow_samples s WHERE s.cand_id=c.id) n FROM shadow_cands c "
                               "WHERE status='open' ORDER BY priority DESC, id").fetchall()
        due = []
        for r in rows:
            n = r["n"]
            if n >= len(OFFSETS):
                self.db.execute("UPDATE shadow_cands SET status='done' WHERE id=?", (r["id"],)); continue
            off = OFFSETS[n]
            if now - r["obs_ts"] > OFFSETS[-1] + 120:      # far too old (service was down): close it
                self.db.execute("UPDATE shadow_cands SET status='expired' WHERE id=?", (r["id"],)); continue
            if n == 0 or now >= r["obs_ts"] + off:
                # skip offsets we already overshot by a lot so later ones stay on time
                while n + 1 < len(OFFSETS) and now >= r["obs_ts"] + OFFSETS[n + 1] and n > 0:
                    self.db.execute("INSERT OR IGNORE INTO shadow_samples(cand_id,off_s,ts,err) VALUES(?,?,?,?)",
                                    (r["id"], off, now, "missed (late)"))
                    n += 1; off = OFFSETS[n]
                due.append((r, off))
        self.db.commit()
        return due

    async def sample_once(self):
        now = time.time()
        due = self.due(now)
        if not due:
            return
        await self.resolve_specs(list({(r["mint"], r["pool"]) for r, _ in due}))
        sol = await self.sol_price()
        keys, chain_m, dex_m = [], [], []
        for r, _ in due:
            s = self.specs.get(r["mint"]) or {}
            if "kind" in s and not pp.needs_decimals(s) or (s.get("kind") == "pump_curve"):
                if r["mint"] not in chain_m:
                    chain_m.append(r["mint"]); keys.extend(k for k in s["accounts"] if k not in keys)
            elif r["mint"] not in dex_m:
                dex_m.append(r["mint"])
        accs, px = {}, {}
        if keys:
            try:
                accs = await self.accounts(keys)
            except Exception as e:
                log("sample rpc failed", e)
                dex_m += chain_m; chain_m = []
        for m in chain_m:
            s = self.specs[m]
            datas = [pp.b64(accs.get(k)) for k in s["accounts"]]
            try:
                pq = pp.price_in_quote(s, datas)
                tok, quo = self.reserves(s, datas)
                quote_is_sol = s["quote"] == SOL
                usd = pq * sol if (quote_is_sol and sol) else (pq if not quote_is_sol else None)
                liq = (quo * (sol if quote_is_sol else 1) * 2) if (quo and (sol or not quote_is_sol)) else None
                x10 = (10 / sol if quote_is_sol else 10) if sol else None
                px[m] = dict(px_usd=usd, px_sol=pq if quote_is_sol else (pq / sol if sol else None), px_src="pool",
                             sol_reserve=quo if quote_is_sol else None, tok_reserve=tok, liq_usd=liq,
                             imp10_pct=self.imp_amm(quo, x10) if x10 else None,
                             imp100_pct=self.imp_amm(quo, x10 * 10) if x10 else None, err=None)
            except Exception as e:
                px[m] = dict(err=f"pool: {e}"[:120])
                dex_m.append(m)
        if dex_m:
            dp = await self.dex_prices(dex_m)
            for m in dex_m:
                if m in dp:
                    e = (px.get(m) or {}).get("err")
                    px[m] = dict(px_usd=dp[m][0], px_sol=dp[m][2], px_src="dex", liq_usd=dp[m][1], err=e)
                elif m not in px:
                    px[m] = dict(err="no price")
        ts = time.time()
        for r, off in due:
            p = px.get(r["mint"]) or {"err": "no price"}
            t0 = r["t0_px"]
            if off == 0 and p.get("px_usd"):
                t0 = p["px_usd"]
                self.db.execute("UPDATE shadow_cands SET t0_px=? WHERE id=?", (t0, r["id"]))
            pu = p.get("px_usd")
            rs = round(100 * (pu / r["sig_px"] - 1), 3) if pu and r["sig_px"] else None
            r0 = round(100 * (pu / t0 - 1), 3) if pu and t0 else None
            self.db.execute("INSERT OR IGNORE INTO shadow_samples(cand_id,off_s,ts,dt_s,px_usd,px_sol,px_src,ret_vs_sig,ret_vs_t0,"
                            "sol_reserve,tok_reserve,liq_usd,imp10_pct,imp100_pct,err) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (r["id"], off, ts, round(ts - r["obs_ts"], 2) if r["obs_ts"] else None, pu, p.get("px_sol"),
                             p.get("px_src"), rs, r0, p.get("sol_reserve"), p.get("tok_reserve"), p.get("liq_usd"),
                             p.get("imp10_pct"), p.get("imp100_pct"), p.get("err")))
            self.stats["samples"] += 1
            if off in JUP_OFFSETS and r["priority"] >= 1 and pu and sol:
                try:
                    self.jq.put_nowait((r["id"], off, r["mint"], int(10 / sol * 1e9), r["priority"]))
                except asyncio.QueueFull:
                    pass
        self.db.commit()

    async def jup_quote(self, inp, out, amount):
        await self.jup_b.take()
        self.stats["jup"] += 1
        r = await self.http.get(JUP_QUOTE, params={"inputMint": inp, "outputMint": out, "amount": str(amount), "slippageBps": 2500})
        if r.status_code == 429:
            self.jup_b.backoff(300); raise RuntimeError("jupiter 429 (backing off 5 min)")
        d = r.json()
        if r.status_code != 200 or "outAmount" not in d:
            raise RuntimeError(f"jupiter {r.status_code} {str(d.get('error') or d.get('errorCode'))[:60]}")
        rp = d.get("routePlan") or []
        return int(d["outAmount"]), num(d.get("priceImpactPct")), ",".join(sorted({(x.get("swapInfo") or {}).get("label") or "?" for x in rp}))

    async def jup_worker(self):
        while True:
            cid, off, mint, lam, prio = await self.jq.get()
            if time.time() - (self.db.execute("SELECT ts FROM shadow_samples WHERE cand_id=? AND off_s=?", (cid, off)).fetchone() or [0])[0] > 45:
                continue                                    # too stale to describe that moment; skip
            if prio < 2 and self.jq.qsize() > 20:
                continue
            try:
                toks, imp1, route = await self.jup_quote(SOL, mint, lam)
                back, imp2, _ = await self.jup_quote(mint, SOL, toks)
                rt, err = round(100 * back / lam, 3), None
            except Exception as e:
                self.stats["jup_err"] += 1
                rt, imp1, route, err = None, None, None, f"jup: {e}"[:120]
            self.db.execute("UPDATE shadow_samples SET jup_rt_pct=?, jup_route=?, jup_impact=?, err=COALESCE(err||'; ','')||COALESCE(?, '') "
                            "WHERE cand_id=? AND off_s=?", (rt, route, imp1, err, cid, off))
            self.db.commit()

    async def main(self):
        self.init_cursors()
        log("shadow logger up; NO orders, read-only desk.db; writing", SHADOW_DB)
        asyncio.create_task(self.jup_worker())
        last_stat = 0
        while True:
            t = time.time()
            try:
                self.tail()
                await self.sample_once()
            except Exception:
                log("loop error", traceback.format_exc()[-600:])
            if t - last_stat > 600:
                last_stat = t
                o = self.db.execute("SELECT COUNT(*) FROM shadow_cands WHERE status='open'").fetchone()[0]
                log("stats", json.dumps(self.stats), "open", o)
            await asyncio.sleep(max(0.2, POLL_S - (time.time() - t)))


if __name__ == "__main__":
    asyncio.run(Shadow().main())
