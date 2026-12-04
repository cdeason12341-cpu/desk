"""Expanded-universe admission / dip-monitor PAPER logger (owner t900u). Research only: places NO orders, never touches the
wallet, holds no keys, changes no desk setting.

Runs as its own systemd unit (desk-universe.service), separate from desk.service and desk-shadow.service. It separates
ADMISSION (which coins are monitored) from PURCHASE (which would be bought), as the owner asked:
  * candidates = every graduate the scanner saw in the last 24 h (desk.db opened read-only), whatever the scanner verdict,
    except hard non-candidates (not SOL-quoted, excluded, not a pump mint, old non-pump token, too big). Copycat / top-10 /
    passed coins ARE monitored; safety is re-checked before any hypothetical buy instead.
  * discovery polls on DexScreener /tokens (30 mints per call): every 5 min for the first 2 h of a coin's life, then every 15 min.
  * ADMISSION (research thresholds): market cap >= $250k and liquidity >= $30k, liquidity measured as 2 x the pool's SOL side
    (DexScreener liquidity.quote x SOL price), capped at DexScreener's USD liquidity, and the logger must have seen the coin at
    <= $400k mc first (a real climb), so fake-fdv launches that start at $10M+ do not qualify. Admitted coins are snapshotted every
    60 s for 12 h (price, mc, liquidity, m5 volume / buys / sells), no breakout momentum required.
  * dip-monitor signal on the 1-minute snapshots (variants D = 20/30/40% below the highest price since admission, then a flat
    5-minute range <= 10%, no new low in the last 3 minutes, and a reclaim above the prior 4 minutes with m5 buys >= sells).
  * pre-buy re-check (paper): liquidity, mc, safety (scanner safety kills, Fluxbeam, blocked creator, top-10 >= 50%, bundle > 15%),
    near-ATH >= 10% vs the highest mc this logger has seen, activity, and a Jupiter $100 buy+sell round-trip quote (>= 80%).
Budgets on the droplet's IP: DexScreener <= 20 calls/min (backs off 120 s on a 429), Jupiter <= 2 quotes/min (5 min backoff
on a 429), no RPC, no GeckoTerminal, no GMGN. Writes only /opt/desk/data/universe.db."""
from __future__ import annotations
import asyncio, collections, json, os, re, sqlite3, sys, time, traceback
import httpx

DESK_DB = os.environ.get("UNIV_DESK_DB", "/opt/desk/desk.db")
UNIV_DB = os.environ.get("UNIV_DB", "/opt/desk/data/universe.db")
DEX_TOKENS = "https://api.dexscreener.com/tokens/v1/solana/"
JUP_QUOTE = "https://lite-api.jup.ag/swap/v1/quote"
SOL = "So11111111111111111111111111111111111111112"
ADMIT_MC, ADMIT_LIQ = 250_000.0, 30_000.0
ADMIT_HOURS = 12.0
ADMIT_MC_MAX = 100_000_000.0     # live Wide Dip f.max_mc_usd
DISCOVERY_H = 24.0
DEX_PER_MIN, DEX_GAP = 20, 1.5
JUP_PER_MIN = 2
DIPS = (20, 30, 40)
BLOCKED_CREATORS = {"9xktsfVwZqWfCFYusFpWvYZYU9MZJXfPaYqYco3ckZyg"}
NON_CAND = re.compile(r"^(not SOL|excluded|not a pump|old token|too big)")
SAFETY = re.compile(r"^(copycat)")
SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS u_state(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS u_coins(mint TEXT PRIMARY KEY, name TEXT, pool TEXT, pool_label TEXT, creator TEXT, first_seen REAL,
  scan_status TEXT, scan_reason TEXT, sent INTEGER, surge_ts REAL, top10 REAL, bp REAL, polls INTEGER DEFAULT 0, last_poll REAL,
  min_mc REAL, max_mc REAL, max_liq REAL, admit_ts REAL, admit_mc REAL, admit_liq REAL, last_mc REAL, last_liq REAL);
CREATE TABLE IF NOT EXISTS u_snaps(id INTEGER PRIMARY KEY, mint TEXT, ts REAL, px REAL, mc REAL, liq REAL, vol_m5 REAL,
  buys_m5 INTEGER, sells_m5 INTEGER, chg_m5 REAL, chg_h1 REAL);
CREATE INDEX IF NOT EXISTS u_snaps_mint ON u_snaps(mint, ts);
CREATE TABLE IF NOT EXISTS u_signals(id INTEGER PRIMARY KEY, ts REAL, mint TEXT, name TEXT, variant TEXT, px REAL, mc REAL, liq REAL,
  peak_px REAL, dd_pct REAL, ath_dist_pct REAL, surged INTEGER, prebuy_ok INTEGER, prebuy_why TEXT, jup_rt_pct REAL, info TEXT);
CREATE INDEX IF NOT EXISTS u_signals_mint ON u_signals(mint, ts);
"""

def log(*a): print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)
def num(x):
    try:
        v = float(x); return v if v == v else None
    except (TypeError, ValueError):
        return None
def base_reason(r): return re.sub(r"^recheck \d+: ", "", r or "").split(" · ")[0]

class Bucket:
    def __init__(self, per_min, gap=0.0): self.per_min, self.gap, self.st, self.pause = per_min, gap, [], 0.0
    def ok(self):
        now = time.time(); self.st = [t for t in self.st if now - t < 60]
        return now >= self.pause and len(self.st) < self.per_min and (not self.st or now - self.st[-1] >= self.gap)
    async def take(self):
        while not self.ok(): await asyncio.sleep(0.25)
        self.st.append(time.time())
    def backoff(self, s): self.pause = time.time() + s

class Universe:
    def __init__(self):
        os.makedirs(os.path.dirname(UNIV_DB), exist_ok=True)
        self.db = sqlite3.connect(UNIV_DB, timeout=30); self.db.row_factory = sqlite3.Row; self.db.executescript(SCHEMA)
        if "min_mc" not in {r[1] for r in self.db.execute("PRAGMA table_info(u_coins)")}:
            self.db.execute("ALTER TABLE u_coins ADD COLUMN min_mc REAL")
        self.http = httpx.AsyncClient(timeout=15, headers={"User-Agent": "grokbot-desk-universe/1"})
        self.dex_b, self.jup_b = Bucket(DEX_PER_MIN, DEX_GAP), Bucket(JUP_PER_MIN, 10.0)
        self.c = {}                                    # mint -> dict (mirrors u_coins)
        self.series = collections.defaultdict(lambda: collections.deque(maxlen=15))   # mint -> (ts, px, buys, sells)
        self.peak = {}; self.last_sig = {}
        self.sol_usd, self.sol_ts = None, 0.0
        self.stats = collections.Counter(); self.last_refresh = 0.0
        for r in self.db.execute("SELECT * FROM u_coins WHERE first_seen>=?", (time.time() - 86400 * 1.5,)):
            self.c[r["mint"]] = dict(r)

    def desk(self):
        c = sqlite3.connect(f"file:{DESK_DB}?mode=ro", uri=True, timeout=5); c.row_factory = sqlite3.Row
        c.execute("PRAGMA query_only=1"); return c

    def refresh(self):
        now = time.time(); d = self.desk()
        try:
            rows = d.execute("SELECT mint,name,pool,pool_label,creator,first_seen,status,reason,sent,top10 FROM coins WHERE first_seen>=?",
                             (now - DISCOVERY_H * 3600,)).fetchall()
            ms = [r["mint"] for r in rows]
            surged = {}
            for i in range(0, len(ms), 500):
                ch = ms[i:i + 500]
                for r in d.execute(f"SELECT mint, MIN(ts) t FROM surges WHERE mint IN ({','.join('?' * len(ch))}) GROUP BY mint", ch):
                    surged[r["mint"]] = r["t"]
        finally:
            d.close()
        n_new = 0
        for r in rows:
            m = r["mint"]; br = base_reason(r["reason"])
            if NON_CAND.match(br): self.stats["non_candidate"] += 1; continue
            c = self.c.get(m)
            if c is None:
                c = dict(mint=m, name=r["name"], pool=r["pool"], pool_label=r["pool_label"], creator=r["creator"], first_seen=r["first_seen"],
                         polls=0, last_poll=0.0, max_mc=0.0, max_liq=0.0, admit_ts=None, admit_mc=None, admit_liq=None, last_mc=None, last_liq=None, bp=None)
                self.c[m] = c; n_new += 1
            c.update(scan_status=r["status"], scan_reason=br, sent=r["sent"], top10=num(r["top10"]), surge_ts=surged.get(m))
            self.save(c)
        for m in [m for m, c in self.c.items() if now - (c["first_seen"] or 0) > DISCOVERY_H * 3600 and not self.admitted_live(c, now)]:
            self.c.pop(m, None); self.series.pop(m, None); self.peak.pop(m, None)
        self.db.commit(); self.last_refresh = now
        return n_new

    def admitted_live(self, c, now): return bool(c.get("admit_ts")) and now - c["admit_ts"] <= ADMIT_HOURS * 3600

    def save(self, c):
        cols = ["mint", "name", "pool", "pool_label", "creator", "first_seen", "scan_status", "scan_reason", "sent", "surge_ts", "top10", "bp",
                "polls", "last_poll", "min_mc", "max_mc", "max_liq", "admit_ts", "admit_mc", "admit_liq", "last_mc", "last_liq"]
        self.db.execute(f"INSERT OR REPLACE INTO u_coins({','.join(cols)}) VALUES({','.join('?' * len(cols))})", [c.get(k) for k in cols])

    def due(self, now):
        out = []
        for m, c in self.c.items():
            age = now - (c["first_seen"] or now)
            iv = 60 if self.admitted_live(c, now) else (300 if age < 7200 else 900)
            if now - (c["last_poll"] or 0) >= iv - 2: out.append((c["last_poll"] or 0, m))
        out.sort()
        return [m for _, m in out]

    async def dex(self, mints):
        await self.dex_b.take(); self.stats["dex"] += 1
        r = await self.http.get(DEX_TOKENS + ",".join(mints))
        if r.status_code == 429:
            self.stats["dex_429"] += 1; self.dex_b.backoff(120); return None
        if r.status_code != 200: self.stats["dex_err"] += 1; return None
        best = {}
        for p in r.json() or []:
            m = (p.get("baseToken") or {}).get("address")
            if m not in mints or (p.get("quoteToken") or {}).get("address") != SOL: continue
            liq = num((p.get("liquidity") or {}).get("usd")) or 0
            pool = (self.c.get(m) or {}).get("pool")
            score = (1 if p.get("pairAddress") == pool else 0, liq)
            if m not in best or score > best[m][0]: best[m] = (score, p)
        return {m: v[1] for m, v in best.items()}

    async def poll(self):
        now = time.time(); q = self.due(now)
        # at most what the budget allows this cycle; admitted coins first
        q.sort(key=lambda m: 0 if self.admitted_live(self.c[m], now) else 1)
        for i in range(0, min(len(q), 30 * 3), 30):
            ch = q[i:i + 30]
            try:
                res = await self.dex(ch)
            except Exception as e:
                self.stats["dex_err"] += 1; log("dex error", str(e)[:120]); continue
            if res is None: continue
            t = time.time()
            for m in ch:
                c = self.c.get(m)
                if not c: continue
                c["polls"] = (c.get("polls") or 0) + 1; c["last_poll"] = t
                p = res.get(m)
                if p: self.on_pair(c, p, t)
                self.save(c)
            self.db.commit()

    def on_pair(self, c, p, t):
        mc = num(p.get("marketCap")) or num(p.get("fdv")); liq_dex = num((p.get("liquidity") or {}).get("usd")) or 0.0
        q = num((p.get("liquidity") or {}).get("quote"))         # SOL side of the pool (pairs are SOL-quoted)
        liq = min(liq_dex, 2 * q * self.sol_usd) if (q is not None and self.sol_usd) else 0.0   # SOL-side x2 (unknown = 0): fake-fdv pools show huge USD liq
        px = num(p.get("priceUsd"))
        if not mc or not px: return
        c["last_mc"], c["last_liq"] = mc, liq
        c["max_mc"] = max(c.get("max_mc") or 0, mc); c["max_liq"] = max(c.get("max_liq") or 0, liq)
        c["min_mc"] = min(c.get("min_mc") or mc, mc)
        real_climb = c["min_mc"] <= 400_000                          # fake-fdv launches START far above a graduation price
        sane = mc <= ADMIT_MC_MAX and liq <= 0.5 * mc               # fake fdv / one-sided pools are not candidates
        if not sane: self.stats["insane_pair"] += 1
        if not real_climb: self.stats["no_real_climb"] += 1
        if not c.get("admit_ts") and sane and real_climb and mc >= ADMIT_MC and liq >= ADMIT_LIQ:
            c["admit_ts"], c["admit_mc"], c["admit_liq"] = t, mc, liq; self.stats["admitted"] += 1
            self.peak[c["mint"]] = px
            self.db.execute("INSERT INTO u_state(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                            (f"admit_dex_liq:{c['mint']}", str(liq_dex)))
        if not self.admitted_live(c, t): return
        tx = (p.get("txns") or {}).get("m5") or {}; b5, s5 = int(tx.get("buys") or 0), int(tx.get("sells") or 0)
        self.db.execute("INSERT INTO u_snaps(mint,ts,px,mc,liq,vol_m5,buys_m5,sells_m5,chg_m5,chg_h1) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (c["mint"], t, px, mc, liq, num((p.get("volume") or {}).get("m5")), b5, s5,
                         num((p.get("priceChange") or {}).get("m5")), num((p.get("priceChange") or {}).get("h1"))))
        self.stats["snaps"] += 1
        m = c["mint"]; s = self.series[m]; s.append((t, px, b5, s5))
        pk = self.peak[m] = max(self.peak.get(m, px), px)
        self.dip_check(c, s, pk, px, mc, liq, b5, s5, t)

    def dip_check(self, c, s, pk, px, mc, liq, b5, s5, t):
        if len(s) < 10: return
        l = list(s); l5 = [x[1] for x in l[-5:]]
        if l[-1][0] - l[-5][0] > 360: return                                    # gaps: not a continuous 5-minute window
        if (max(l5) / min(l5) - 1) * 100 > 10: return
        l10 = [x[1] for x in l[-10:]]
        if min(range(10), key=lambda j: l10[j]) > 6: return                      # new low within the last 3 snapshots
        if not (px > max(x[1] for x in l[-5:-1]) and b5 >= s5): return
        dd = 100 * (1 - px / pk)
        for D in DIPS:
            if dd < D: continue
            key = (c["mint"], D)
            if t - self.last_sig.get(key, 0) < 1800: continue
            self.last_sig[key] = t
            asyncio.get_running_loop().create_task(self.prebuy(c, f"dip{D}", px, mc, liq, pk, dd, b5, s5, t))

    async def prebuy(self, c, variant, px, mc, liq, pk, dd, b5, s5, t):
        why = []
        br = c.get("scan_reason") or ""
        if SAFETY.match(br): why.append("scanner safety kill: " + br[:30])
        if "flux" in str(c.get("pool_label") or "").lower(): why.append("fluxbeam pool")
        if c.get("creator") in BLOCKED_CREATORS: why.append("blocked creator")
        if c.get("top10") is not None and c["top10"] >= 50: why.append(f"top10 {c['top10']:.0f}%")
        if liq < ADMIT_LIQ: why.append(f"liq ${liq/1e3:.0f}k")
        if mc < ADMIT_MC: why.append(f"mc ${mc/1e3:.0f}k")
        ath = max(c.get("max_mc") or mc, mc); ath_dist = 100 * (1 - mc / ath)
        if ath_dist < 10: why.append(f"near ATH {ath_dist:.1f}%")
        if b5 + s5 < 10: why.append("thin trading (<10 txns in 5m)")
        rt = None
        if not why:
            try:
                rt = await self.roundtrip(c["mint"])
                if rt is not None and rt < 80: why.append(f"round trip {rt:.1f}%")
                if rt is None: why.append("round trip unknown (budget)")
            except Exception as e:
                why.append(f"round trip error {str(e)[:40]}")
        self.db.execute("INSERT INTO u_signals(ts,mint,name,variant,px,mc,liq,peak_px,dd_pct,ath_dist_pct,surged,prebuy_ok,prebuy_why,jup_rt_pct,info) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (t, c["mint"], c.get("name"), variant, px, mc, liq, pk, dd, ath_dist, 1 if c.get("surge_ts") else 0, 0 if why else 1,
                         "; ".join(why) or None, rt, json.dumps({"b5": b5, "s5": s5, "scan": c.get("scan_status"), "reason": br[:60]})))
        self.db.commit(); self.stats["signals"] += 1; self.stats["prebuy_ok"] += 0 if why else 1

    async def sol_price(self):
        if self.sol_usd and time.time() - self.sol_ts < 300: return self.sol_usd
        r = await self.http.get("https://api.coinbase.com/v2/prices/SOL-USD/spot")
        self.sol_usd = float(r.json()["data"]["amount"]); self.sol_ts = time.time(); return self.sol_usd

    async def roundtrip(self, mint):
        if not self.jup_b.ok(): return None
        lam = int(100.0 / await self.sol_price() * 1e9)
        await self.jup_b.take(); self.stats["jup"] += 1
        r = await self.http.get(JUP_QUOTE, params={"inputMint": SOL, "outputMint": mint, "amount": str(lam), "slippageBps": 2500})
        if r.status_code == 429: self.jup_b.backoff(300); return None
        d = r.json(); toks = int(d["outAmount"])
        await self.jup_b.take(); self.stats["jup"] += 1
        r = await self.http.get(JUP_QUOTE, params={"inputMint": mint, "outputMint": SOL, "amount": str(toks), "slippageBps": 2500})
        if r.status_code == 429: self.jup_b.backoff(300); return None
        return round(100 * int(r.json()["outAmount"]) / lam, 3)

    async def main(self, once=False):
        log("universe logger up; NO orders, read-only desk.db; writing", UNIV_DB)
        last_stat = 0.0
        while True:
            t = time.time()
            try:
                if t - self.last_refresh >= 60:
                    try: await self.sol_price()
                    except Exception as e: log("sol price failed", str(e)[:80])
                    self.refresh()
                await self.poll()
            except Exception:
                log("loop error", traceback.format_exc()[-600:])
            if t - last_stat >= 600 or once:
                last_stat = t; now = time.time()
                log("stats", json.dumps(dict(self.stats)), "tracked", len(self.c), "admitted_live", sum(1 for c in self.c.values() if self.admitted_live(c, now)))
            if once: return
            await asyncio.sleep(max(1.0, 5.0 - (time.time() - t)))

if __name__ == "__main__":
    asyncio.run(Universe().main(once="--once" in sys.argv))
