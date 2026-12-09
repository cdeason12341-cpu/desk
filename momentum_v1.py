"""DECISION 197 (owner t1082u): MOMENTUM_V1 momentum-breakout research service. PAPER ONLY in this process.

Never signs or sends a transaction, never loads a wallet or key, does not import config / db / secrets / gmgn, no GMGN
calls, no paid data, no notifications. Own DB (momentum_v1.db), own unit (desk-momentum). The LIVE leg for Momentum A/B
(DECISION 198) runs inside desk.service (momentum_live.py) and only READS the `live_signals` table written here.

Data (all free, keyless)
  * Universe (every UNIVERSE_S = 60 s): the desk scanner's own coins / surges (desk.db, read-only, 150 a minute rotating), DexScreener token-boosts latest/top, token-profiles latest, community takeovers,
    rotating DexScreener searches, GeckoTerminal solana trending pools (every 5 min). Tokens are looked up in batches of
    30 (DexScreener /tokens/v1). Kept: SOL/USDC-quoted main pair, age 30 min..30 days (oldest pair of the token),
    liquidity >= $15k (D's floor; others need $25k), market cap >= $50k, not a stable/major.
  * Watchlist: a free DexScreener budget cannot poll a few hundred pairs every 5 s, so the universe is re-ranked each
    minute (5 m volume / liquidity, 5 m txns, 1 h change) and the top WATCH_N (default 60) pairs are polled every 5 s
    (DexScreener /latest/dex/pairs, 30 per call). The rest of the universe is refreshed once a minute. Coins outside the
    watchlist can only signal at the next re-rank (trade-off documented in DECISIONS D197).
  * Candles: rolling 1-minute OHLC per watched pair from the 5 s price samples (bars table). Volume, buy/sell volume and
    unique buyers/sellers are NOT estimated from DexScreener rolling windows: when a pair's price pre-triggers (above its
    sample 10-min high by >= 0.5% with a positive 5-min change), the pool's last 300 real swaps are pulled from
    GeckoTerminal (/pools/{pool}/trades) and the signal minute + the 10 completed minutes before it are rebuilt from those
    swaps (price, volume, buys/sells, unique wallets). If 300 swaps do not reach back 11 minutes, GeckoTerminal 1-minute
    OHLCV is used for the reference high/low/volume and buy/sell + unique counts are only used for the window covered.
    Anything not observed is NULL and scores 0. GeckoTerminal is rate limited hard from this droplet (and Wide Dip
    shares the IP): <= GT_PER_MIN calls/min, >= GT_GAP_S apart, 90 s pause on 429.
  * Safety (read-only): mint/freeze authority + Token-2022 extensions via public RPC getAccountInfo (jsonParsed);
    honeypot/sellability = Jupiter lite-api buy quote + immediate sell-back quote (no route = unsellable; price impact >
    MAX_IMPACT_PCT or round-trip loss > MAX_RT_LOSS_PCT = reject).
  * Fills: Jupiter buy quote taken AT each entry delay (1, 3, 5, 10 s after the signal), never the candle close; if the
    Jupiter budget is used up the fill is modelled from the DexScreener price read at that moment plus constant-product
    impact on the pool's quote reserve (fill_src='model'). Exits: price read about once a second (DexScreener batch of
    the held pairs); liquidation value = tokens x observed price x (1 - CP impact); the triggering exit takes a Jupiter
    sell quote when budget allows (exit_src='jup'). Stops fill at the observed price, not the stop level.
Costs: gross P&L is stored; fixed network+priority fees and the platform fee per side are stored per position; the
friction scenarios (1% / 2.5% / 5% per side) are applied in momentum_report.py on top. Jupiter quotes already contain
AMM impact and LP fees, so no impact is added on top of a quote (only model fills add CP impact).
"""
from __future__ import annotations
import asyncio, json, math, os, random, sqlite3, statistics, time, logging
from datetime import datetime
from zoneinfo import ZoneInfo

E = lambda k, d: type(d)(os.environ.get(k, d))
CT = ZoneInfo("America/Chicago")
DB_PATH = E("MOM_DB", "/opt/desk/momentum_v1.db")
DS = "https://api.dexscreener.com"
GT = "https://api.geckoterminal.com/api/v2/networks/solana"
JUP = "https://lite-api.jup.ag/swap/v1/quote"
RPC = E("MOM_RPC", "https://api.mainnet-beta.solana.com")
WSOL = "So11111111111111111111111111111111111111112"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
SKIP_BASE = {WSOL, USDC, "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB", "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN",
             "mSoLzYCxHdYgdzU16g5QSh3i5K3z3KZK7ytfqcJm7So", "J1toso1uCk3RLmjorhTtrVwY9HJ7X8V9yYac6Y7kGCPn",
             "7vfCXTUXx5WJV5JADk17DUJ4ksgau7utNKj4b963voxs", "3NZ9JMVBmGAqocybic2c7LQCJScmgsAZ6vQqTDzcqmJh"}

SCAN_S = E("MOM_SCAN_S", 5.0)
UNIVERSE_S = E("MOM_UNIVERSE_S", 60.0)
WATCH_N = E("MOM_WATCH_N", 60)
UNIVERSE_MAX = E("MOM_UNIVERSE_MAX", 400)
SEARCHES = E("MOM_SEARCHES", 6)
SEED_N = E("MOM_SEED_N", 150)
DESK_DB = E("MOM_DESK_DB", "/opt/desk/desk.db")
MONITOR_S = E("MOM_MONITOR_S", 1.0)
MIN_AGE_MIN = E("MOM_MIN_AGE_MIN", 30.0)
MAX_AGE_MIN = E("MOM_MAX_AGE_MIN", 30 * 1440.0)
MIN_LIQ = E("MOM_MIN_LIQ", 25000.0)
MIN_MC = E("MOM_MIN_MC", 50000.0)
POS_USD = E("MOM_POS_USD", 50.0)
MIRROR_USD = E("MOM_MIRROR_USD", 25.0)
MIRROR_DELAY = E("MOM_MIRROR_DELAY", 3.0)
MAX_OPEN = E("MOM_MAX_OPEN", 5)
COOLDOWN_S = E("MOM_COOLDOWN_S", 1800.0)
MAX_ABOVE_SIGNAL_PCT = E("MOM_MAX_ABOVE_SIGNAL_PCT", 4.0)
MAX_IMPACT_PCT = E("MOM_MAX_IMPACT_PCT", 3.0)
MAX_RT_LOSS_PCT = E("MOM_MAX_RT_LOSS_PCT", 8.0)
DELAYS = tuple(float(x) for x in E("MOM_DELAYS", "1,3,5,10").split(","))
MAX_HOLD_S = E("MOM_MAX_HOLD_S", 3600.0)
TRACK_S = E("MOM_TRACK_S", 3600.0)
TRACK_EVERY_S = E("MOM_TRACK_EVERY_S", 30.0)
PRE_BREAK_PCT = E("MOM_PRE_BREAK_PCT", 0.5)
EVAL_COOLDOWN_S = E("MOM_EVAL_COOLDOWN_S", 90.0)
GT_PER_MIN = E("MOM_GT_PER_MIN", 8)
GT_GAP_S = E("MOM_GT_GAP_S", 4.0)
JUP_PER_MIN = E("MOM_JUP_PER_MIN", 30)
DS_PER_MIN = E("MOM_DS_PER_MIN", 200)
FIXED_FEE_USD = E("MOM_FIXED_FEE_USD", 0.17)        # per side: GMGN priority 0.0002 + tip 0.001 + base fee, at ~$140/SOL
PLATFORM_FEE_PCT = E("MOM_PLATFORM_FEE_PCT", 1.0)   # per side: GMGN fee (the desk's live route)
LIQ_DRAIN_PCT = E("MOM_LIQ_DRAIN_PCT", 50.0)
RETEST_S = 300.0
RETEST_NEAR_PCT = 1.0
RETEST_CANCEL_PCT = 5.0

log = logging.getLogger("momentum")

# ---------------- variants / profiles (owner spec t1082u)
VARIANTS = {
    "A": dict(brk=1.0, volx=1.5, score=60, liq=MIN_LIQ),
    "B": dict(brk=3.0, volx=2.0, score=70, liq=MIN_LIQ),
    "C": dict(brk=1.0, volx=1.5, score=60, liq=MIN_LIQ, retest=True),   # retest of a valid (A-grade) breakout
    "D": dict(brk=0.5, volx=1.25, score=50, liq=15000.0),
}
PROFILES = {
    "P1": dict(tp=10, sl=5),
    "P2": dict(tp=15, sl=8),
    "P3": dict(tp=25, sl=12),
    "P4": dict(part_at=12, part_frac=0.5, trail=7, sl=8),
    "P5": dict(arm=10, trail=5, sl=8),
    "MIRROR": dict(arm=10, trail=5, sl=8, floor=True),   # headline book = the live setup ($25, delay 3 s): desk trail never sells under +arm
}
MAX_ABOVE_LEVEL_PCT = 8.0
MAX_RANGE_PCT = 20.0


# ---------------- pure helpers (tests/test_momentum_v1.py)
def minute(ts):
    return int(ts // 60) * 60


def bars_from_trades(trades, now):
    """trades: [{ts, px, usd, side, wallet}] -> {minute_ts: dict(o,h,l,c,v,bv,sv,buyers:set,sellers:set)} (real swaps only)."""
    out = {}
    for t in sorted(trades, key=lambda x: x["ts"]):
        m = minute(t["ts"])
        b = out.get(m)
        if b is None:
            b = out[m] = dict(o=t["px"], h=t["px"], l=t["px"], c=t["px"], v=0.0, bv=0.0, sv=0.0, buyers=set(), sellers=set())
        b["h"], b["l"], b["c"] = max(b["h"], t["px"]), min(b["l"], t["px"]), t["px"]
        b["v"] += t["usd"]
        if t["side"] == "buy":
            b["bv"] += t["usd"]; b["buyers"].add(t["wallet"])
        else:
            b["sv"] += t["usd"]; b["sellers"].add(t["wallet"])
    return out


def window_stats(trades, now, covered_from):
    """Real-swap stats over trailing windows. Only windows fully inside [covered_from, now] are returned; else None."""
    def win(a, b):
        if covered_from > now - a:
            return None
        sel = [t for t in trades if now - a <= t["ts"] < now - b]
        return dict(v=sum(t["usd"] for t in sel), bv=sum(t["usd"] for t in sel if t["side"] == "buy"),
                    sv=sum(t["usd"] for t in sel if t["side"] != "buy"),
                    buyers=len({t["wallet"] for t in sel if t["side"] == "buy"}),
                    sellers=len({t["wallet"] for t in sel if t["side"] != "buy"}))
    return {"last60": win(60, 0), "last5m": win(300, 0), "prev5m": win(600, 300)}


def reference(completed):
    """completed: list of the last 10 COMPLETED 1-min bars (dicts with h,l,v), signal minute excluded."""
    if len(completed) < 10:
        return None
    c = completed[-10:]
    hi, lo = max(b["h"] for b in c), min(b["l"] for b in c)
    vols = [b.get("v") for b in c]
    avg_v = (sum(vols) / 10.0) if all(v is not None for v in vols) else None
    return dict(hi=hi, lo=lo, range_pct=(hi / lo - 1) * 100 if lo > 0 else None, avg_v=avg_v)


def score(f, brk_thr):
    """f: features dict (None = not observed). -> (score, components). Missing data scores 0, never guessed."""
    comp = {}
    brk = f.get("breakout_pct")
    comp["breakout"] = 30 if (brk is not None and brk >= brk_thr) else 0
    vx = f.get("vol_x")
    comp["vol_1_5x"] = 20 if (vx is not None and vx > 1.5) else 0
    comp["vol_2_5x"] = 10 if (vx is not None and vx > 2.5) else 0
    bs = f.get("buy_share")
    comp["buy_share"] = 10 if (bs is not None and bs > 55) else 0
    nb, pb = f.get("buyers"), f.get("buyers_prev")
    comp["buyers_rising"] = 10 if (nb is not None and pb is not None and nb > pb) else 0
    c5 = f.get("chg5")
    comp["trend5"] = 10 if (c5 is not None and c5 > 0) else 0
    lk = f.get("liq_k_chg")
    comp["liq_stable"] = 10 if (lk is not None and lk >= -1.0) else 0    # "stable" = invariant down <= 1% over ~10 min
    return sum(comp.values()), comp


def variant_check(f, v, safety_ok=None):
    """-> list of rejection reasons for variant config v (empty = pass). Breakout, liquidity, safety mandatory."""
    why = []
    brk = f.get("breakout_pct")
    if brk is None or brk < v["brk"]:
        why.append("no_breakout")
    elif brk > MAX_ABOVE_LEVEL_PCT:
        why.append("extended_gt8")
    if f.get("range_pct") is None or f["range_pct"] > MAX_RANGE_PCT:
        why.append("range_gt20" if f.get("range_pct") is not None else "no_ref_bars")
    vx = f.get("vol_x")
    if vx is None:
        why.append("vol_unobserved")
    elif vx < v["volx"]:
        why.append("vol_low")
    c5 = f.get("chg5")
    if c5 is None or c5 <= 0:
        why.append("chg5_not_pos")
    if (f.get("liq") or 0) < v["liq"]:
        why.append("liq_low")
    if (f.get("mc") or 0) < MIN_MC:
        why.append("mc_low")
    age = f.get("age_min")
    if age is None or age < MIN_AGE_MIN or age > MAX_AGE_MIN:
        why.append("age")
    sc, _ = score(f, v["brk"])
    if sc < v["score"]:
        why.append("score_low")
    if safety_ok is False:
        why.append("safety")
    return why


def cp_impact(usd, liq_usd):
    """Constant-product impact of a trade of `usd` against a pool with total liquidity liq_usd (half is the quote side)."""
    r = max(1.0, (liq_usd or 0) / 2.0)
    return usd / (r + usd)


class Exit:
    """One position's exit state for one profile. step(px, now) -> None or (reason, frac_sold, px) events."""
    def __init__(self, prof, entry_px, entry_ts):
        self.p, self.e, self.t0 = PROFILES[prof] if isinstance(prof, str) else prof, entry_px, entry_ts
        self.peak, self.armed, self.left, self.partial = entry_px, False, 1.0, False

    def step(self, px, now):
        p, r = self.p, (px / self.e - 1) * 100
        self.peak = max(self.peak, px)
        ev = []
        if "tp" in p:
            if r >= p["tp"]:
                return [("tp", self.left, px)]
            if r <= -p["sl"]:
                return [("stop", self.left, px)]
        elif "part_at" in p:
            if not self.partial:
                if r <= -p["sl"]:
                    return [("stop", self.left, px)]
                if r >= p["part_at"]:
                    self.partial = True
                    ev.append(("partial_tp", p["part_frac"], px)); self.left -= p["part_frac"]
                    return ev
            elif px <= self.peak * (1 - p["trail"] / 100):
                return [("trail", self.left, px)]
        else:
            if not self.armed and r >= p["arm"]:
                self.armed = True
                return []                                    # never sell on the arming tick
            lvl = self.peak * (1 - p["trail"] / 100)
            if p.get("floor"):
                lvl = max(lvl, self.e * (1 + p["arm"] / 100))
            if self.armed and px <= lvl:
                return [("trail", self.left, px)]
            if not self.armed and r <= -p["sl"]:
                return [("stop", self.left, px)]
        if now - self.t0 >= MAX_HOLD_S:
            return [("max_hold", self.left, px)]
        return ev


class Retest:
    """MOMENTUM_C: after a valid breakout at `level`, wait <= 5 min for a pullback to within 1% of the level, then enter
    when price is back above the level with buying resuming; cancel below level -5%."""
    def __init__(self, level, ts):
        self.level, self.t0, self.pulled, self.last = level, ts, False, None

    def step(self, px, now, buying):
        if now - self.t0 > RETEST_S:
            return "expired"
        if px < self.level * (1 - RETEST_CANCEL_PCT / 100):
            return "cancel_below"
        if px <= self.level * (1 + RETEST_NEAR_PCT / 100):
            self.pulled = True
        up = self.last is not None and px > self.last
        self.last = px
        if self.pulled and px > self.level * (1 + RETEST_NEAR_PCT / 100) and up and buying:
            return "enter"
        return None


def hour_ct(ts):
    return datetime.fromtimestamp(ts, CT).hour


# ---------------- DB
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS evals(id INTEGER PRIMARY KEY, ts REAL, mint TEXT, symbol TEXT, pair TEXT, dex TEXT,
  age_min REAL, mc REAL, liq REAL, ref_hi REAL, ref_lo REAL, range_pct REAL, avg_vol REAL, cur_vol REAL, vol_x REAL,
  chg5 REAL, chg15 REAL, buy_vol REAL, sell_vol REAL, buyers INTEGER, sellers INTEGER, buyers_prev INTEGER,
  buy_share REAL, liq_k_chg REAL, signal_px REAL, breakout_pct REAL, score INTEGER, comps TEXT, data_src TEXT,
  safety TEXT, variants TEXT, passed TEXT, reasons TEXT);
CREATE INDEX IF NOT EXISTS evals_ts ON evals(ts);
CREATE TABLE IF NOT EXISTS entries(id INTEGER PRIMARY KEY, eval_id INTEGER, variant TEXT, book TEXT, match_variant TEXT,
  delay_s REAL, mint TEXT, symbol TEXT, pair TEXT, ts_signal REAL, ts_entry REAL, signal_px REAL, exec_px REAL, usd REAL,
  tokens REAL, fill_src TEXT, impact_pct REAL, age_min REAL, liq REAL, status TEXT, reject_why TEXT);
CREATE TABLE IF NOT EXISTS positions(id INTEGER PRIMARY KEY, entry_id INTEGER, variant TEXT, book TEXT, match_variant TEXT,
  delay_s REAL, profile TEXT, mint TEXT, symbol TEXT, pair TEXT, usd REAL, tokens REAL, entry_ts REAL, entry_px REAL,
  entry_liq REAL, exit_ts REAL, exit_px REAL, exit_reason TEXT, exit_src TEXT, proceeds_usd REAL, legs TEXT, mfe_pct REAL,
  mae_pct REAL, gross_usd REAL, fixed_fee_usd REAL, platform_fee_usd REAL, flags TEXT, status TEXT, hour_ct INTEGER);
CREATE INDEX IF NOT EXISTS pos_status ON positions(status);
CREATE TABLE IF NOT EXISTS track(mint TEXT, ts REAL, px REAL, liq REAL);
CREATE INDEX IF NOT EXISTS track_mint ON track(mint, ts);
CREATE TABLE IF NOT EXISTS bars(pair TEXT, t REAL, o REAL, h REAL, l REAL, c REAL, liq REAL, mc REAL, age_min REAL, n INTEGER,
  PRIMARY KEY(pair, t));
CREATE TABLE IF NOT EXISTS shadow(id INTEGER PRIMARY KEY, ts REAL, tracker TEXT, mint TEXT, symbol TEXT, px REAL, info TEXT);
CREATE TABLE IF NOT EXISTS live_signals(id INTEGER PRIMARY KEY, ts REAL, variant TEXT, mint TEXT, symbol TEXT, pair TEXT,
  signal_px REAL, score INTEGER, liq REAL, mc REAL, age_min REAL, eval_id INTEGER, info TEXT);
CREATE TABLE IF NOT EXISTS api_stats(ts REAL, host TEXT, calls INTEGER, n429 INTEGER, err INTEGER, avg_ms REAL);
"""


def open_db(path=DB_PATH):
    con = sqlite3.connect(path, timeout=10, isolation_level=None)
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    return con


def ins(con, table, d):
    k = list(d)
    cur = con.execute(f"INSERT INTO {table}({','.join(k)}) VALUES({','.join('?' * len(k))})", [d[x] for x in k])
    return cur.lastrowid


# ---------------- rate-limited HTTP
class Gate:
    def __init__(self, name, per_min, gap=0.0, backoff=60.0):
        self.name, self.per_min, self.gap, self.backoff = name, per_min, gap, backoff
        self.stamps, self.pause_until, self.last = [], 0.0, 0.0
        self.calls = self.n429 = self.err = 0
        self.ms = []

    def free(self):
        now = time.time()
        self.stamps = [t for t in self.stamps if now - t < 60]
        return now >= self.pause_until and len(self.stamps) < self.per_min and now - self.last >= self.gap

    async def take(self, wait=True, max_wait=30.0):
        t0 = time.time()
        while not self.free():
            if not wait or time.time() - t0 > max_wait:
                return False
            await asyncio.sleep(0.2)
        self.stamps.append(time.time()); self.last = time.time()
        return True


class Net:
    def __init__(self):
        import httpx
        self.h = httpx.AsyncClient(timeout=10, headers={"User-Agent": "desk-momentum-paper/1", "Accept": "application/json"})
        self.g = {"ds": Gate("ds", DS_PER_MIN), "gt": Gate("gt", GT_PER_MIN, GT_GAP_S, 90.0),
                  "jup": Gate("jup", JUP_PER_MIN, 0.0, 60.0), "rpc": Gate("rpc", 40, 0.75, 60.0),
                  "cb": Gate("cb", 6)}

    async def get(self, gate, url, params=None, wait=True, max_wait=30.0):
        g = self.g[gate]
        if not await g.take(wait, max_wait):
            return None
        t0 = time.time()
        try:
            r = await self.h.get(url, params=params)
            g.calls += 1; g.ms.append((time.time() - t0) * 1000)
            if r.status_code == 429:
                g.n429 += 1; g.pause_until = time.time() + g.backoff
                return None
            if r.status_code != 200:
                g.err += 1
                return {"_status": r.status_code, "_body": r.text[:200]}
            return r.json()
        except Exception as e:
            g.err += 1
            log.debug("%s %s", gate, e)
            return None

    async def post_rpc(self, method, params):
        g = self.g["rpc"]
        if not await g.take(True, 20):
            return None
        t0 = time.time()
        try:
            r = await self.h.post(RPC, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
            g.calls += 1; g.ms.append((time.time() - t0) * 1000)
            if r.status_code == 429:
                g.n429 += 1; g.pause_until = time.time() + g.backoff
                return None
            return r.json().get("result")
        except Exception:
            g.err += 1
            return None


def fnum(x):
    try:
        return float(x)
    except Exception:
        return None


def pair_row(p):
    """DexScreener pair -> compact dict."""
    liq = p.get("liquidity") or {}
    tx = (p.get("txns") or {}).get("m5") or {}
    return dict(pair=p.get("pairAddress"), dex=p.get("dexId"), mint=(p.get("baseToken") or {}).get("address"),
                symbol=((p.get("baseToken") or {}).get("symbol") or "")[:20], quote=(p.get("quoteToken") or {}).get("address"),
                px=fnum(p.get("priceUsd")), liq=fnum(liq.get("usd")), lb=fnum(liq.get("base")), lq=fnum(liq.get("quote")),
                mc=fnum(p.get("marketCap") or p.get("fdv")), created=(p.get("pairCreatedAt") or 0) / 1000.0,
                v5=fnum((p.get("volume") or {}).get("m5")), b5=tx.get("buys"), s5=tx.get("sells"),
                c5=fnum((p.get("priceChange") or {}).get("m5")), c1h=fnum((p.get("priceChange") or {}).get("h1")))


# ---------------- service
class Momentum:
    def __init__(self, con, net):
        self.con, self.net = con, net
        self.universe = {}        # mint -> row (main pair) + first_seen created
        self.token_age = {}       # mint -> oldest pair created ts
        self.watch = []           # pair addresses polled every SCAN_S
        self.samples = {}         # pair -> list[(ts, px, liq, k)]
        self.cur_bar = {}         # pair -> dict(t,o,h,l,c,n)
        self.last_eval = {}       # pair -> ts
        self.retests = {}         # pair -> (Retest, eval_id, row)
        self.open = []            # dicts: position state
        self.cool = {}            # (variant, book, mint) -> ts of last entry
        self.safety = {}          # mint -> (ts, ok, why, decimals)
        self.track_until = {}     # mint -> (until, pair)
        self.sol_usd, self.sol_ts = None, 0.0
        self.search_i = 0
        self.gt_trend_ts = 0.0
        self.lg_last = {}
        self.seed_pool, self.seed_ts, self.seed_i = [], 0.0, 0
        self.stats = {"evals": 0, "pretrig": 0, "entries": 0, "closed": 0, "gt_skipped": 0}
        self.dip = None           # DECISION 200: DIP_V1 paper hooks (dip_v1.py); every call is isolated in try/except

    # ---- helpers
    def meta(self, k, v):
        self.con.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (k, json.dumps(v) if not isinstance(v, str) else v))

    async def sol_price(self):
        if self.sol_usd and time.time() - self.sol_ts < 300:
            return self.sol_usd
        j = await self.net.get("cb", "https://api.coinbase.com/v2/prices/SOL-USD/spot", wait=False)
        v = fnum(((j or {}).get("data") or {}).get("amount")) if j else None
        if v:
            self.sol_usd, self.sol_ts = v, time.time()
        return self.sol_usd

    async def ds_pairs(self, pairs, wait=True):
        out = []
        for i in range(0, len(pairs), 30):
            j = await self.net.get("ds", f"{DS}/latest/dex/pairs/solana/{','.join(pairs[i:i+30])}", wait=wait, max_wait=5)
            for p in (j or {}).get("pairs") or []:
                out.append(pair_row(p))
        return out

    # ---- universe
    async def refresh_universe(self):
        mints = set()
        for path in ("/token-boosts/latest/v1", "/token-boosts/top/v1", "/token-profiles/latest/v1", "/community-takeovers/latest/v1"):
            j = await self.net.get("ds", DS + path, wait=True, max_wait=10)
            for x in (j if isinstance(j, list) else []):
                if x.get("chainId") == "solana" and x.get("tokenAddress"):
                    mints.add(x["tokenAddress"])
        qs = ["solana", "pump", "pumpswap", "raydium", "meteora", "meme", "dog", "cat", "ai", "trump", "pepe", "sol", "inu",
              "coin", "moon", "frog", "baby", "elon", "bonk", "wif", "chill", "based", "gork", "agent", "token", "the"]
        for _ in range(SEARCHES):
            q = qs[self.search_i % len(qs)]; self.search_i += 1
            j = await self.net.get("ds", f"{DS}/latest/dex/search", params={"q": q}, wait=True, max_wait=10)
            for p in (j or {}).get("pairs") or []:
                if p.get("chainId") == "solana":
                    mints.add((p.get("baseToken") or {}).get("address"))
        if time.time() - self.gt_trend_ts > 55:          # one GeckoTerminal list page per minute, rotating
            gt_lists = [("trending_pools", {"page": 1}), ("trending_pools", {"page": 2}), ("trending_pools", {"page": 3}),
                        ("pools", {"page": 1, "sort": "h24_volume_usd_desc"}), ("pools", {"page": 2, "sort": "h24_volume_usd_desc"}),
                        ("pools", {"page": 3, "sort": "h24_volume_usd_desc"}), ("pools", {"page": 1, "sort": "h24_tx_count_desc"})]
            path, prm = gt_lists[self.search_i % len(gt_lists)]
            j = await self.net.get("gt", f"{GT}/{path}", params=prm, wait=False)
            if j and j.get("data"):
                self.gt_trend_ts = time.time()
                for d in j["data"]:
                    bid = (((d.get("relationships") or {}).get("base_token") or {}).get("data") or {}).get("id", "")
                    if bid.startswith("solana_"):
                        mints.add(bid[7:])
        mints |= self.desk_seeds()
        mints |= set(self.universe)
        if self.dip:
            mints |= set(self.dip.keep_mints())             # DECISION 200: re-fetch the dip universe with the same batches
        mints.discard(None)
        mints = [m for m in mints if m not in SKIP_BASE]
        rows = {}
        now = time.time()
        for i in range(0, len(mints), 30):
            j = await self.net.get("ds", f"{DS}/tokens/v1/solana/{','.join(mints[i:i+30])}", wait=True, max_wait=10)
            for p in (j if isinstance(j, list) else []):
                r = pair_row(p)
                if not r["mint"] or r["mint"] in SKIP_BASE:
                    continue
                if r["created"]:
                    self.token_age[r["mint"]] = min(self.token_age.get(r["mint"], 1e18), r["created"])
                if r["quote"] not in (WSOL, USDC) or not r["px"]:
                    continue
                if r["mint"] not in rows or (r["liq"] or 0) > (rows[r["mint"]]["liq"] or 0):
                    rows[r["mint"]] = r
        if self.dip:
            try:
                self.dip.on_rows(rows, self.token_age, now)  # DECISION 200: before momentum's own age <= 30 d cut
            except Exception:
                log.exception("dip on_rows")
        keep = {}
        for m, r in rows.items():
            created = self.token_age.get(m) or r["created"]
            r["age_min"] = (now - created) / 60 if created else None
            if r["age_min"] is None or not (MIN_AGE_MIN <= r["age_min"] <= MAX_AGE_MIN):
                continue
            if (r["liq"] or 0) < 15000 or (r["mc"] or 0) < MIN_MC:
                continue
            keep[m] = r
        if len(keep) > UNIVERSE_MAX:
            keep = dict(sorted(keep.items(), key=lambda kv: -(kv[1]["liq"] or 0))[:UNIVERSE_MAX])
        self.universe = keep
        for r in keep.values():
            self.sample(r, now)

        def rank(r):
            act = (r["v5"] or 0) / max(r["liq"] or 1, 1)
            tx = (r["b5"] or 0) + (r["s5"] or 0)
            return act * 100 + math.log1p(tx) + max(min(r["c1h"] or 0, 50), -50) / 25
        ranked = sorted(keep.values(), key=rank, reverse=True)
        must = {p["pair"] for p in self.open} | set(self.retests)
        self.watch = list(must) + [r["pair"] for r in ranked if r["pair"] not in must][:max(0, WATCH_N - len(must))]
        self.meta("universe", {"ts": now, "n": len(keep), "watch": len(self.watch), "candidates": len(mints)})
        log.info("universe %d (from %d mints), watch %d", len(keep), len(mints), len(self.watch))

    def desk_seeds(self):
        """Reuse the desk's own discovery (read-only desk.db): coins the scanner saw migrate / surge in the last 30 days.
        Only widens the candidate list; no surge or migration is required for a signal. Rotates SEED_N per refresh."""
        try:
            con = sqlite3.connect(f"file:{DESK_DB}?mode=ro", uri=True, timeout=2)
            now = time.time()
            if not self.seed_pool or now - self.seed_ts > 1800:
                rows = con.execute("SELECT DISTINCT mint FROM surges WHERE ts > ? ORDER BY ts DESC LIMIT 2000", (now - 3 * 86400,)).fetchall()
                rows += con.execute("SELECT mint FROM coins WHERE first_seen BETWEEN ? AND ? AND COALESCE(liq_at_scan,0) >= 15000 "
                                    "ORDER BY first_seen DESC LIMIT 2000", (now - 30 * 86400, now - 1800)).fetchall()
                self.seed_pool, self.seed_ts, self.seed_i = list(dict.fromkeys(r[0] for r in rows if r[0])), now, 0
            con.close()
        except Exception as e:
            log.debug("desk seeds %s", e)
            return set()
        if not self.seed_pool:
            return set()
        out = self.seed_pool[self.seed_i:self.seed_i + SEED_N]
        self.seed_i = (self.seed_i + SEED_N) % len(self.seed_pool)
        return set(out)

    # ---- samples / bars
    def sample(self, r, now):
        pa = r["pair"]
        if not r["px"]:
            return
        k = math.sqrt(r["lb"] * r["lq"]) if r.get("lb") and r.get("lq") else None
        s = self.samples.setdefault(pa, [])
        s.append((now, r["px"], r["liq"], k))
        while s and now - s[0][0] > 1200:
            s.pop(0)
        m = minute(now)
        b = self.cur_bar.get(pa)
        if b is None or b["t"] != m:
            if b is not None and b["n"] >= 2:
                self.con.execute("INSERT OR REPLACE INTO bars VALUES(?,?,?,?,?,?,?,?,?,?)",
                                 (pa, b["t"], b["o"], b["h"], b["l"], b["c"], r["liq"], r["mc"], r.get("age_min"), b["n"]))
            b = self.cur_bar[pa] = dict(t=m, o=r["px"], h=r["px"], l=r["px"], c=r["px"], n=0)
        b["h"], b["l"], b["c"], b["n"] = max(b["h"], r["px"]), min(b["l"], r["px"]), r["px"], b["n"] + 1

    def sample_hi10(self, pa, now):
        m = minute(now)
        s = [x for x in self.samples.get(pa, []) if m - 600 <= x[0] < m]
        if len(s) < 20 or s[0][0] > m - 540:
            return None
        return max(x[1] for x in s)

    def liq_k_chg(self, pa, now, back=600):
        s = [x for x in self.samples.get(pa, []) if x[3]]
        old = [x for x in s if x[0] <= now - back]
        if not s or not old:
            return None
        return (s[-1][3] / old[-1][3] - 1) * 100

    # ---- scan
    async def scan(self):
        now = time.time()
        rows = await self.ds_pairs(self.watch, wait=False)
        for r in rows:
            u = self.universe.get(r["mint"])
            if u:
                r["age_min"] = (now - (self.token_age.get(r["mint"]) or r["created"])) / 60
                u.update({k: r[k] for k in ("px", "liq", "lb", "lq", "mc", "v5", "b5", "s5", "c5", "c1h")})
            else:
                r["age_min"] = (now - r["created"]) / 60 if r["created"] else None
            self.sample(r, now)
            await self.on_tick(r, now)
        if self.dip:
            await self.dip_call(self.dip.scan(rows, now))

    async def dip_call(self, coro):
        """DECISION 200: DIP_V1 hooks can never break the momentum loop or its live_signals feed."""
        try:
            await asyncio.wait_for(coro, 20)
        except Exception:
            log.exception("dip hook")

    async def on_tick(self, r, now):
        pa = r["pair"]
        rt = self.retests.get(pa)
        if rt:
            buying = (r["b5"] or 0) > (r["s5"] or 0) if r["b5"] is not None else False
            res = rt[0].step(r["px"], now, buying)
            if res:
                self.retests.pop(pa, None)
                self.con.execute("UPDATE evals SET reasons=COALESCE(reasons,'')||? WHERE id=?", (f";C:{res}", rt[1]))
                if res == "enter":
                    await self.enter_variant("C", rt[2], rt[1], r["px"], now)
        if now - self.last_eval.get(pa, 0) < EVAL_COOLDOWN_S:
            return
        hi = self.sample_hi10(pa, now)
        if hi is None or r["px"] < hi * (1 + PRE_BREAK_PCT / 100) or (r["c5"] is not None and r["c5"] <= 0):
            return
        if (r.get("liq") or 0) < 15000 or (r.get("mc") or 0) < MIN_MC:
            return
        self.last_eval[pa] = now
        self.stats["pretrig"] += 1
        asyncio.create_task(self.evaluate(r, now))

    # ---- evaluation
    async def gt_trades(self, pa):
        j = await self.net.get("gt", f"{GT}/pools/{pa}/trades", wait=True, max_wait=20)
        if not j or "data" not in j:
            return None
        out = []
        for d in j["data"]:
            a = d.get("attributes") or {}
            try:
                ts = datetime.fromisoformat(a["block_timestamp"].replace("Z", "+00:00")).timestamp()
            except Exception:
                continue
            side = a.get("kind")
            px = fnum(a.get("price_to_in_usd") if side == "buy" else a.get("price_from_in_usd"))
            usd = fnum(a.get("volume_in_usd"))
            if not px or usd is None or a.get("is_anomalous"):
                continue
            out.append(dict(ts=ts, px=px, usd=usd, side=side, wallet=a.get("tx_from_address")))
        return out

    async def gt_ohlcv(self, pa):
        j = await self.net.get("gt", f"{GT}/pools/{pa}/ohlcv/minute", params={"aggregate": 1, "limit": 20, "currency": "usd"},
                               wait=True, max_wait=20)
        lst = (((j or {}).get("data") or {}).get("attributes") or {}).get("ohlcv_list") or []
        return {int(x[0]): dict(o=x[1], h=x[2], l=x[3], c=x[4], v=x[5]) for x in lst}

    async def evaluate(self, r, now):
        try:
            await self._evaluate(r, now)
        except Exception:
            log.exception("evaluate %s", r.get("symbol"))

    async def _evaluate(self, r, now):
        pa = r["pair"]
        trades = await self.gt_trades(pa)
        src = "gt_trades"
        t_eval = time.time()
        f = dict(mint=r["mint"], symbol=r["symbol"], pair=pa, dex=r["dex"], age_min=r.get("age_min"), mc=r["mc"],
                 liq=r["liq"], signal_px=r["px"])
        m = minute(t_eval)
        completed = None
        ws = {}
        if trades is None:
            self.stats["gt_skipped"] += 1
            src = "gt_unavailable"
            trades = []
        if trades:
            covered = min(t["ts"] for t in trades) if len(trades) >= 290 else t_eval - 3600   # <300 swaps = full 24h list
            ws = window_stats(trades, t_eval, covered)
            bars = bars_from_trades(trades, t_eval)
            if covered <= m - 660:
                completed, last_c = [], None
                for mm in range(m - 900, m, 60):          # 15 completed minutes; a minute with no swap = flat at last close, 0 volume
                    b = bars.get(mm)
                    if b is None:
                        if last_c is None:
                            continue
                        b = dict(h=last_c, l=last_c, c=last_c, v=0.0)
                    last_c = b["c"]
                    completed.append(dict(t=mm, h=b["h"], l=b["l"], c=b["c"], v=b["v"]))
                if len(completed) < 10 or completed[-10]["t"] != m - 600:
                    completed = None
        if completed is None:
            ohl = await self.gt_ohlcv(pa)
            if ohl:
                src += "+gt_ohlcv"
                completed = [dict(t=k, **v) for k, v in sorted(ohl.items()) if k < m][-15:]
        ref = reference(completed) if completed else None
        if ref:
            f.update(ref_hi=ref["hi"], ref_lo=ref["lo"], range_pct=ref["range_pct"], avg_vol=ref["avg_v"])
            f["breakout_pct"] = (r["px"] / ref["hi"] - 1) * 100
            closes = {b["t"]: b["c"] for b in completed}
            c5, c15 = closes.get(m - 300), closes.get(m - 900)
            f["chg5"] = (r["px"] / c5 - 1) * 100 if c5 else None
            f["chg15"] = (r["px"] / c15 - 1) * 100 if c15 else None
        l60 = ws.get("last60")
        if l60 is not None:
            f["cur_vol"] = l60["v"]
            if f.get("avg_vol"):
                f["vol_x"] = l60["v"] / f["avg_vol"]
        l5, p5 = ws.get("last5m"), ws.get("prev5m")
        if l5 is not None:
            f.update(buy_vol=l5["bv"], sell_vol=l5["sv"], buyers=l5["buyers"], sellers=l5["sellers"])
            f["buy_share"] = l5["bv"] / l5["v"] * 100 if l5["v"] > 0 else None
        if p5 is not None and l5 is not None:
            f["buyers_prev"] = p5["buyers"]
        f["liq_k_chg"] = self.liq_k_chg(pa, now)
        # variants (pre-safety)
        res = {v: variant_check(f, cfg) for v, cfg in VARIANTS.items()}
        sc, comp = score(f, 1.0)
        f["score"], f["comps"] = sc, comp
        pass_any = [v for v, why in res.items() if not why]
        safety = None
        if pass_any:
            safety = await self.safety_check(r["mint"], r["liq"])
            if not safety["ok"]:
                for v in pass_any:
                    res[v].append("safety:" + safety["why"])
                pass_any = []
        comps_v = {v: score(f, VARIANTS[v]["brk"]) for v in VARIANTS}
        row = dict(ts=t_eval, mint=r["mint"], symbol=r["symbol"], pair=pa, dex=r["dex"], age_min=f.get("age_min"),
                   mc=f.get("mc"), liq=f.get("liq"), ref_hi=f.get("ref_hi"), ref_lo=f.get("ref_lo"),
                   range_pct=f.get("range_pct"), avg_vol=f.get("avg_vol"), cur_vol=f.get("cur_vol"), vol_x=f.get("vol_x"),
                   chg5=f.get("chg5"), chg15=f.get("chg15"), buy_vol=f.get("buy_vol"), sell_vol=f.get("sell_vol"),
                   buyers=f.get("buyers"), sellers=f.get("sellers"), buyers_prev=f.get("buyers_prev"),
                   buy_share=f.get("buy_share"), liq_k_chg=f.get("liq_k_chg"), signal_px=r["px"],
                   breakout_pct=f.get("breakout_pct"), score=sc,
                   comps=json.dumps({v: {"score": s, **c} for v, (s, c) in comps_v.items()}), data_src=src,
                   safety=json.dumps(safety) if safety else None,
                   variants=json.dumps(res), passed=",".join(pass_any),
                   reasons=";".join(f"{v}:{'|'.join(w) or 'pass'}" for v, w in res.items()))
        eid = ins(self.con, "evals", row)
        log.info("eval %s brk=%s volx=%s score=%s src=%s pass=%s", r["symbol"], None if f.get("breakout_pct") is None else round(f["breakout_pct"], 2),
                 None if f.get("vol_x") is None else round(f["vol_x"], 2), sc, src, ",".join(pass_any) or "-")
        self.stats["evals"] += 1
        self.track_until[r["mint"]] = (time.time() + TRACK_S, pa)
        self.lg_check(f, pa)
        for v in pass_any:
            if v == "C":
                if pa not in self.retests:
                    self.retests[pa] = (Retest(f["ref_hi"], t_eval), eid, dict(f, safety=safety))
                    if pa not in self.watch:
                        self.watch.append(pa)
                continue
            if v in ("A", "B"):
                ins(self.con, "live_signals", dict(ts=t_eval, variant=v, mint=r["mint"], symbol=r["symbol"], pair=pa,
                    signal_px=r["px"], score=comps_v[v][0], liq=f["liq"], mc=f["mc"], age_min=f.get("age_min"), eval_id=eid,
                    info=json.dumps({"breakout_pct": f.get("breakout_pct"), "vol_x": f.get("vol_x"), "ref_hi": f.get("ref_hi")})))
            await self.enter_variant(v, dict(f, safety=safety), eid, r["px"], t_eval)

    def lg_check(self, f, pa):
        """LIQUIDITY_GROWTH shadow tracker (signals only)."""
        k15 = self.liq_k_chg(pa, time.time(), back=900)
        if k15 is None or k15 < 10 or (f.get("liq") or 0) < MIN_LIQ or (f.get("age_min") or 0) < MIN_AGE_MIN:
            return
        if f.get("buyers") is None or f.get("buyers_prev") is None or f["buyers"] <= f["buyers_prev"]:
            return
        if (f.get("buy_share") or 0) <= 55 or (f.get("chg5") or 0) <= 0:
            return
        if time.time() - self.lg_last.get(pa, 0) < 1800:
            return
        self.lg_last[pa] = time.time()
        ins(self.con, "shadow", dict(ts=time.time(), tracker="LIQUIDITY_GROWTH", mint=f["mint"], symbol=f["symbol"],
                                     px=f["signal_px"], info=json.dumps({"k15_pct": k15, "buyers": f["buyers"],
                                     "buyers_prev": f["buyers_prev"], "buy_share": f["buy_share"], "chg5": f["chg5"], "liq": f["liq"]})))

    async def safety_check(self, mint, liq):
        c = self.safety.get(mint)
        if c and time.time() - c["ts"] < 1800 and c.get("auth_done"):
            pass
        else:
            res = await self.net.post_rpc("getAccountInfo", [mint, {"encoding": "jsonParsed"}])
            v = (res or {}).get("value")
            if not v:
                return {"ok": False, "why": "mint_unreadable", "ts": time.time()}
            info = ((v.get("data") or {}).get("parsed") or {}).get("info") or {}
            why = []
            if info.get("mintAuthority"):
                why.append("mint_authority")
            if info.get("freezeAuthority"):
                why.append("freeze_authority")
            for ext in info.get("extensions") or []:
                e = ext.get("extension")
                if e in ("permanentDelegate", "nonTransferable", "transferHook", "pausableConfig"):
                    why.append(e)
                if e == "transferFeeConfig":
                    bps = (((ext.get("state") or {}).get("newerTransferFee") or {}).get("transferFeeBasisPoints") or 0)
                    if bps:
                        why.append(f"transfer_fee_{bps}bps")
            c = {"ts": time.time(), "auth_done": True, "auth_why": why, "dec": info.get("decimals")}
            self.safety[mint] = c
        if c["auth_why"]:
            return {"ok": False, "why": ",".join(c["auth_why"]), "ts": c["ts"]}
        q = await self.quote_buy(mint, POS_USD, c["dec"])
        if not q:
            return {"ok": False, "why": "no_buy_quote", "ts": time.time()}
        if q.get("no_route"):
            return {"ok": False, "why": "no_route", "ts": time.time()}
        s = await self.quote_sell(mint, q["raw"], c["dec"])
        if not s:
            return {"ok": False, "why": "no_sell_quote", "ts": time.time()}
        if s.get("no_route"):
            return {"ok": False, "why": "unsellable", "ts": time.time()}
        rt = (1 - s["usd"] / POS_USD) * 100
        imp = max(q["impact_pct"], s["impact_pct"])
        out = {"ok": True, "why": "ok", "ts": time.time(), "buy_impact_pct": q["impact_pct"], "sell_impact_pct": s["impact_pct"],
               "rt_loss_pct": rt, "quote_ms": q["ms"] + s["ms"]}
        if imp > MAX_IMPACT_PCT:
            out.update(ok=False, why=f"impact_{imp:.1f}pct")
        elif rt > MAX_RT_LOSS_PCT:
            out.update(ok=False, why=f"roundtrip_loss_{rt:.1f}pct")
        return out

    async def quote_buy(self, mint, usd, dec, wait=True):
        sol = await self.sol_price()
        if not sol or dec is None:
            return None
        lam = int(usd / sol * 1e9)
        t0 = time.time()
        j = await self.net.get("jup", JUP, params={"inputMint": WSOL, "outputMint": mint, "amount": lam, "slippageBps": 300},
                               wait=wait, max_wait=3)
        if j is None:
            return None
        if "_status" in j or "outAmount" not in j:
            return {"no_route": True} if ("_status" in j and j["_status"] in (400, 404)) else None
        raw = int(j["outAmount"]); tok = raw / 10 ** dec
        return {"raw": raw, "tokens": tok, "px": usd / tok if tok else None, "impact_pct": abs(fnum(j.get("priceImpactPct")) or 0) * 100,
                "ms": (time.time() - t0) * 1000}

    async def quote_sell(self, mint, raw, dec, wait=True):
        sol = await self.sol_price()
        t0 = time.time()
        j = await self.net.get("jup", JUP, params={"inputMint": mint, "outputMint": WSOL, "amount": int(raw), "slippageBps": 300},
                               wait=wait, max_wait=3)
        if j is None:
            return None
        if "_status" in j or "outAmount" not in j:
            return {"no_route": True} if ("_status" in j and j["_status"] in (400, 404)) else None
        usd = int(j["outAmount"]) / 1e9 * sol
        return {"usd": usd, "px": usd / (int(raw) / 10 ** dec), "impact_pct": abs(fnum(j.get("priceImpactPct")) or 0) * 100,
                "ms": (time.time() - t0) * 1000}

    # ---- entries
    def n_open(self, variant, book, delay, profile):
        return sum(1 for p in self.open if p["variant"] == variant and p["book"] == book and p["delay_s"] == delay and p["profile"] == profile)

    async def enter_variant(self, v, f, eid, signal_px, t_sig):
        mint = f["mint"]
        for book in ("grid", "mirror"):
            last = self.cool.get((v, book, mint))
            if last and t_sig - last < COOLDOWN_S:
                ins(self.con, "entries", dict(eval_id=eid, variant=v, book=book, delay_s=None, mint=mint, symbol=f["symbol"],
                    pair=f["pair"], ts_signal=t_sig, signal_px=signal_px, status="rejected", reject_why="cooldown_30m"))
                continue
            if any(p["mint"] == mint and p["variant"] == v and p["book"] == book for p in self.open):
                ins(self.con, "entries", dict(eval_id=eid, variant=v, book=book, delay_s=None, mint=mint, symbol=f["symbol"],
                    pair=f["pair"], ts_signal=t_sig, signal_px=signal_px, status="rejected", reject_why="duplicate"))
                continue
            self.cool[(v, book, mint)] = t_sig
            delays = DELAYS if book == "grid" else (MIRROR_DELAY,)
            for d in delays:
                asyncio.create_task(self.delayed_entry(v, book, d, f, eid, signal_px, t_sig))
        self.random_control(v, f, t_sig)

    def random_control(self, v, f, t_sig):
        """Random-timed entry matched by age bucket, liquidity bucket and time (same moment = same market)."""
        def ab(a):
            return 0 if (a or 0) < 1440 else 1 if a < 7 * 1440 else 2
        def lb(l):
            return 0 if (l or 0) < 50000 else 1 if l < 200000 else 2
        pool = [r for r in self.universe.values() if r["mint"] != f["mint"] and ab(r.get("age_min")) == ab(f.get("age_min"))
                and lb(r.get("liq")) == lb(f.get("liq")) and (r.get("liq") or 0) >= VARIANTS[v]["liq"]]
        if not pool:
            pool = [r for r in self.universe.values() if r["mint"] != f["mint"] and (r.get("liq") or 0) >= VARIANTS[v]["liq"]]
        if not pool:
            return
        r = random.choice(pool)
        g = dict(mint=r["mint"], symbol=r["symbol"], pair=r["pair"], age_min=r.get("age_min"), liq=r.get("liq"), mc=r.get("mc"))
        self.track_until[r["mint"]] = (time.time() + TRACK_S, r["pair"])
        asyncio.create_task(self.delayed_entry("RND", "random", MIRROR_DELAY, g, None, r["px"], t_sig, match=v))

    async def delayed_entry(self, v, book, d, f, eid, signal_px, t_sig, match=None):
        try:
            await asyncio.sleep(max(0.0, t_sig + d - time.time()))
            await self._delayed_entry(v, book, d, f, eid, signal_px, t_sig, match)
        except Exception:
            log.exception("entry")

    async def _delayed_entry(self, v, book, d, f, eid, signal_px, t_sig, match):
        usd = MIRROR_USD if book == "mirror" else POS_USD
        mint, pa = f["mint"], f["pair"]
        e = dict(eval_id=eid, variant=v, book=book, match_variant=match, delay_s=d, mint=mint, symbol=f["symbol"], pair=pa,
                 ts_signal=t_sig, signal_px=signal_px, usd=usd, age_min=f.get("age_min"), liq=f.get("liq"))
        profiles = ["MIRROR"] if book == "mirror" else ["P1", "P2", "P3", "P4", "P5"]
        if book == "random":
            profiles = ["P1", "P2", "P3", "P4", "P5", "MIRROR"]
        full = [p for p in profiles if self.n_open(v if book != "random" else "RND", book, d, p) >= MAX_OPEN
                and (book != "random" or True)]
        if len(full) == len(profiles):
            e.update(status="rejected", reject_why="max_open")
            ins(self.con, "entries", e); return
        dec = (self.safety.get(mint) or {}).get("dec")
        if dec is None and book == "random":
            sc = await self.safety_check(mint, f.get("liq"))
            dec = (self.safety.get(mint) or {}).get("dec")
        q = await self.quote_buy(mint, POS_USD, dec, wait=False) if dec is not None else None
        ts_entry = time.time()
        live = (await self.ds_pairs([pa], wait=True))
        lr = live[0] if live else None
        if q and q.get("px"):
            px, src, imp = q["px"], "jup", q["impact_pct"]
        elif lr and lr["px"]:
            imp = cp_impact(usd, lr["liq"]) * 100
            px, src = lr["px"] * (1 + imp / 100), "model"
        else:
            e.update(status="rejected", reject_why="no_price_at_delay", ts_entry=ts_entry)
            ins(self.con, "entries", e); return
        e.update(ts_entry=ts_entry, exec_px=px, tokens=usd / px, fill_src=src, impact_pct=imp)
        if book != "random" and px > signal_px * (1 + MAX_ABOVE_SIGNAL_PCT / 100):
            e.update(status="rejected", reject_why=f"above_signal_{(px / signal_px - 1) * 100:.1f}pct")
            ins(self.con, "entries", e); return
        if book != "random" and imp > MAX_IMPACT_PCT:
            e.update(status="rejected", reject_why=f"impact_{imp:.1f}pct")
            ins(self.con, "entries", e); return
        e["status"] = "filled"
        en = ins(self.con, "entries", e)
        self.stats["entries"] += 1
        vv = v if book != "random" else "RND"
        for pr in profiles:
            if pr in full:
                continue
            pos = dict(entry_id=en, variant=vv, book=book, match_variant=match, delay_s=d, profile=pr, mint=mint,
                       symbol=f["symbol"], pair=pa, usd=usd, tokens=usd / px, entry_ts=ts_entry, entry_px=px,
                       entry_liq=(lr or {}).get("liq") or f.get("liq"), status="open", hour_ct=hour_ct(ts_entry),
                       fixed_fee_usd=FIXED_FEE_USD, platform_fee_usd=usd * PLATFORM_FEE_PCT / 100)
            pid = ins(self.con, "positions", pos)
            pos.update(id=pid, ex=Exit(pr, px, ts_entry), legs=[], hi=px, lo=px, flags=set(), fail=0)
            self.open.append(pos)
        if pa not in self.watch:
            self.watch.append(pa)

    # ---- monitoring
    async def monitor(self):
        if not self.open:
            return
        pairs = list({p["pair"] for p in self.open})
        rows = {r["pair"]: r for r in await self.ds_pairs(pairs, wait=False)}
        now = time.time()
        quoted = {}
        for p in list(self.open):
            r = rows.get(p["pair"])
            if not r or not r["px"]:
                if now - p["entry_ts"] > MAX_HOLD_S + 300:
                    await self.close(p, 0.0, now, "no_price_max_hold", "none", 1.0, flag="unpriced")
                continue
            px = r["px"]
            p["hi"], p["lo"] = max(p["hi"], px), min(p["lo"], px)
            if p.get("entry_liq") and r["liq"] and r["liq"] < p["entry_liq"] * (1 - LIQ_DRAIN_PCT / 100):
                p["flags"].add("liq_drain")
                evs = [("liq_drain", p["ex"].left, px)]
            else:
                evs = p["ex"].step(px, now)
            for reason, frac, epx in evs:
                tok = p["tokens"] * frac
                key = (p["mint"], round(now))
                fill = quoted.get(key)
                if fill is None:
                    dec = (self.safety.get(p["mint"]) or {}).get("dec")
                    s = await self.quote_sell(p["mint"], p["tokens"] * 10 ** dec, dec, wait=False) if dec is not None else None
                    if s and s.get("no_route"):
                        fill = ("unsellable", None)
                    elif s and s.get("px"):
                        fill = ("jup", s["px"])
                    else:
                        fill = ("model", epx * (1 - cp_impact(tok * epx, r["liq"])))
                    quoted[key] = fill
                src, fpx = fill
                if src == "unsellable":
                    p["fail"] += 1; p["flags"].add("failed_exit")
                    if reason == "partial_tp":                 # undo: the half was not sold
                        p["ex"].partial, p["ex"].left = False, p["ex"].left + frac
                    if now - p["entry_ts"] >= MAX_HOLD_S + 600:  # still no route 10 min after max hold: written off at 0
                        await self.close(p, 0.0, now, "unsellable", "jup_no_route", p["ex"].left, flag="unsellable")
                    break
                if reason == "partial_tp":
                    p["legs"].append(dict(ts=now, frac=frac, px=fpx, usd=tok * fpx, why=reason, src=src))
                    continue
                await self.close(p, fpx, now, reason, src, frac)
                break

    async def close(self, p, fpx, now, reason, src, frac, flag=None):
        tok = p["tokens"] * frac
        p["legs"].append(dict(ts=now, frac=frac, px=fpx, usd=tok * fpx, why=reason, src=src))
        if flag:
            p["flags"].add(flag)
        proceeds = sum(l["usd"] for l in p["legs"])
        exit_px = proceeds / p["tokens"] if p["tokens"] else None
        gross = proceeds - p["usd"]
        plat = (p["usd"] + proceeds) * PLATFORM_FEE_PCT / 100
        fixed = FIXED_FEE_USD * (1 + len(p["legs"]))
        self.con.execute("""UPDATE positions SET exit_ts=?, exit_px=?, exit_reason=?, exit_src=?, proceeds_usd=?, legs=?,
            mfe_pct=?, mae_pct=?, gross_usd=?, fixed_fee_usd=?, platform_fee_usd=?, flags=?, status='closed' WHERE id=?""",
            (now, exit_px, reason, src, proceeds, json.dumps(p["legs"]), (p["hi"] / p["entry_px"] - 1) * 100,
             (p["lo"] / p["entry_px"] - 1) * 100, gross, fixed, plat, ",".join(sorted(p["flags"])), p["id"]))
        self.open.remove(p)
        self.stats["closed"] += 1

    # ---- rejected / all candidates: 60 min price follow-up
    async def track(self):
        now = time.time()
        live = {m: v for m, v in self.track_until.items() if v[0] > now}
        self.track_until = live
        pairs = [v[1] for v in live.values()]
        if not pairs:
            return
        for r in await self.ds_pairs(pairs, wait=True):
            if r["mint"] in live:
                self.con.execute("INSERT INTO track VALUES(?,?,?,?)", (r["mint"], now, r["px"], r["liq"]))

    def write_stats(self):
        now = time.time()
        for k, g in self.net.g.items():
            self.con.execute("INSERT INTO api_stats VALUES(?,?,?,?,?,?)", (now, k, g.calls, g.n429, g.err,
                             statistics.mean(g.ms) if g.ms else None))
            g.calls = g.n429 = g.err = 0; g.ms = []
        self.meta("heartbeat", {"ts": now, "open": len(self.open), "watch": len(self.watch), "universe": len(self.universe),
                                "retests": len(self.retests), **self.stats})

    # ---- loops
    async def run(self):
        self.meta("mode", "PAPER")
        self.meta("smart_accumulation", "disabled: no free data source identifies historically profitable wallets (no data)")
        log.info("SMART_ACCUMULATION disabled: no data (no free source of historically profitable wallets)")
        n = self.con.execute("UPDATE positions SET status='abandoned', exit_reason='restart' WHERE status='open'").rowcount
        if n:
            log.info("marked %d open positions abandoned after restart", n)
        await self.sol_price()
        try:                                                  # DECISION 200: DIP_V1 (paper), own DB dip_v1.db
            import dip_v1
            if dip_v1.ENABLED:
                self.dip = dip_v1.Dip(self)
                log.info("DIP_V1 paper enabled (db %s)", dip_v1.DB_PATH)
        except Exception:
            log.exception("dip init failed: momentum continues without it")
            self.dip = None
        await self.refresh_universe()
        t_uni = t_scan = t_mon = t_track = t_stats = time.time()
        while True:
            now = time.time()
            try:
                if now - t_uni >= UNIVERSE_S:
                    t_uni = now; await self.refresh_universe()
                if now - t_scan >= SCAN_S:
                    t_scan = now; await self.scan()
                if now - t_mon >= MONITOR_S:
                    t_mon = now; await self.monitor()
                if self.dip:
                    await self.dip_call(self.dip.monitor())
                if now - t_track >= TRACK_EVERY_S:
                    t_track = now; await self.track()
                if now - t_stats >= 300:
                    t_stats = now; self.write_stats()
                    if self.dip:
                        try:
                            self.dip.write_stats()
                        except Exception:
                            log.exception("dip stats")
                    self.con.execute("DELETE FROM track WHERE ts<?", (now - 30 * 86400,))
            except Exception:
                log.exception("loop")
            await asyncio.sleep(0.2)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    con = open_db(DB_PATH)
    asyncio.run(Momentum(con, Net()).run())


if __name__ == "__main__":
    main()
