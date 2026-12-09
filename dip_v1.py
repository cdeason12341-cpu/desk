"""DECISION 200 (owner t1092u "And do dip buy"): DIP_V1 dip-buy research strategy. PAPER ONLY.

Runs INSIDE the desk-momentum process (momentum_v1.py calls the hooks below inside try/except, so a dip bug can never stop the
momentum scanner or the live_signals feed that desk.service reads). It never signs or sends anything, loads no wallet or key,
imports no config / db / secrets / gmgn, makes no GMGN call, buys no data, sends no notification. Own DB: dip_v1.db.

Idea: a coin that is already established (age >= 24 h, liquidity >= $100k, market cap >= $250k) falls 20-30% from its 60-minute
high within 30 minutes on heavy selling (sell volume >= 60%, peak 1-min volume >= 2x its 30-min average) with no LP pull (the
pool invariant k = sqrt(base*quote) did not fall > 15%) and no rug-size drop (> 40%). We wait for the selling to dry up:
>= 2 completed 1-min bars under 50% of the dump's peak minute volume, buy share back >= 50%, price >= 1% off the low and no new
low; give up 20 min after the low. Entry <= 3% above the trigger price, Jupiter buy quote + immediate sell-back quote, impact
< 3%, $25, one position per coin and book, 60 min cooldown, 5 open max per book.
Exit profiles on the SAME entries: X1 +10% / -8%; X2 +15% / -10%; X3 trail armed +8%, 4% trail, -10% stop; X4 target = 50%
retrace of the dump (low + 0.5 * (high - low)), stop = dump low - 3%. All: 60 min max hold; stops fill at the observed price.
Entry delays 3 s and 10 s (separate books). Costs: same model as momentum_report (gross executable fills - fixed network /
priority fee - platform fee - 1% / 2.5% / 5% friction per side, applied in dip_report.py). Random baseline: at each signal a
random coin from the dip universe matched by age bucket and liquidity bucket enters at the same moment (delay 3 s).

Data reuse (no new API hosts): the dip universe is carved out of the rows momentum's refresh_universe() ALREADY fetches each
minute from DexScreener /tokens/v1 (price, pool reserves, liquidity, market cap), before momentum's own age <= 30 d filter. Cost of
the wider universe: up to DIP_UNIVERSE_MAX (200) extra mints are re-fetched each minute (about 7 more DexScreener batch calls a
minute). Light re-rank: coins already >= DIP_WATCH_DROP (12%) under their 60-min high (cap DIP_WATCH_N = 15) and live candidates
are re-polled every 5 s (one extra DexScreener call per scan). GeckoTerminal is rate limited from this droplet and shared with
momentum, so dip uses it only at two moments per candidate (1-min OHLCV + last swaps when the drop first reaches 20%; last swaps
when the quiet-down check is due) and leaves GT_RESERVE (3) of momentum's 8 calls a minute alone. Anything not observed is
recorded as such and rejects the candidate (never guessed).
Limits: a fresh start needs DIP_MIN_HIST_MIN (45) minutes of price history (persisted in dip_v1.db, seeded from momentum's bars).
"""
from __future__ import annotations
import asyncio, json, math, os, random, sqlite3, statistics, time, logging
from datetime import datetime
from zoneinfo import ZoneInfo

E = lambda k, d: type(d)(os.environ.get(k, d))
CT = ZoneInfo("America/Chicago")
DB_PATH = E("DIP_DB", "/opt/desk/dip_v1.db")
DS = "https://api.dexscreener.com"
GT = "https://api.geckoterminal.com/api/v2/networks/solana"
WSOL = "So11111111111111111111111111111111111111112"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"

ENABLED = E("DIP_ENABLED", 1)
USD = E("DIP_USD", 25.0)
MIN_AGE_H = E("DIP_MIN_AGE_H", 24.0)
MIN_LIQ = E("DIP_MIN_LIQ", 100000.0)
MIN_MC = E("DIP_MIN_MC", 250000.0)
MIN_DROP = E("DIP_MIN_DROP", 20.0)
MAX_DROP = E("DIP_MAX_DROP", 30.0)
RUG_DROP = E("DIP_RUG_DROP", 40.0)
DUMP_MAX_MIN = E("DIP_DUMP_MAX_MIN", 30.0)
SELL_SHARE = E("DIP_SELL_SHARE", 60.0)
VOLX = E("DIP_VOLX", 2.0)
LP_PULL = E("DIP_LP_PULL", 15.0)
QUIET_BARS = E("DIP_QUIET_BARS", 2)
QUIET_FRAC = E("DIP_QUIET_FRAC", 0.5)
BUY_SHARE = E("DIP_BUY_SHARE", 50.0)
OFF_LOW = E("DIP_OFF_LOW", 1.0)
GIVEUP_MIN = E("DIP_GIVEUP_MIN", 20.0)
MAX_ABOVE_TRIG = E("DIP_MAX_ABOVE_TRIG", 3.0)
MAX_IMPACT = E("DIP_MAX_IMPACT", 3.0)
MAX_OPEN = E("DIP_MAX_OPEN", 5)
COOLDOWN_S = E("DIP_COOLDOWN_S", 3600.0)
DELAYS = tuple(float(x) for x in E("DIP_DELAYS", "3,10").split(","))
MAX_HOLD_S = E("DIP_MAX_HOLD_S", 3600.0)
MIN_HIST_MIN = E("DIP_MIN_HIST_MIN", 45.0)
UNIVERSE_MAX = E("DIP_UNIVERSE_MAX", 200)
WATCH_N = E("DIP_WATCH_N", 15)
WATCH_DROP = E("DIP_WATCH_DROP", 12.0)
GT_RESERVE = E("DIP_GT_RESERVE", 3)
MONITOR_S = E("DIP_MONITOR_S", 2.0)
TRACK_S = E("DIP_TRACK_S", 3600.0)
TRIG_CHECK_S = E("DIP_TRIG_CHECK_S", 45.0)
TRIG_TRIES = E("DIP_TRIG_TRIES", 8)
REEVAL_S = E("DIP_REEVAL_S", 1800.0)
LIQ_DRAIN_PCT = E("DIP_LIQ_DRAIN_PCT", 50.0)
FIXED_FEE_USD = E("MOM_FIXED_FEE_USD", 0.17)          # same cost model as momentum (per side)
PLATFORM_FEE_PCT = E("MOM_PLATFORM_FEE_PCT", 1.0)

PROFILES = {                                           # kind: tp/sl % from entry | trail | retrace target + low stop
    "X1": dict(tp=10.0, sl=8.0),
    "X2": dict(tp=15.0, sl=10.0),
    "X3": dict(arm=8.0, trail=4.0, sl=10.0),
    "X4": dict(retrace=0.5, low_stop=3.0),
}
if os.environ.get("DIP_PROFILES"):
    PROFILES = json.loads(os.environ["DIP_PROFILES"])

log = logging.getLogger("dip")


# ---------------- pure helpers (tests/test_dip_v1.py)
def minute(ts):
    return int(ts // 60) * 60


def fnum(x):
    try:
        return float(x)
    except Exception:
        return None


def hour_ct(ts):
    return datetime.fromtimestamp(ts, CT).hour


def cp_impact(usd, liq_usd):
    return usd / (max(1.0, (liq_usd or 0) / 2.0) + usd)


def age_bucket(age_min):
    a = (age_min or 0) / 1440.0
    return 0 if a < 7 else 1 if a < 30 else 2


def liq_bucket(liq):
    return 0 if (liq or 0) < 250000 else 1 if liq < 1000000 else 2


def trim(series, now, keep_s=3900):
    while series and now - series[0][0] > keep_s:
        series.pop(0)


def find_dip(series, now, min_hist_min=None):
    """series: ascending [(ts, px, k, liq)]. 60-minute window ending now.
    -> dict(hist_min, hi, hi_ts, low, low_ts, drop_pct, dump_s, px) or None when there is no usable history."""
    pts = [p for p in series if now - 3600 <= p[0] <= now and p[1]]
    if len(pts) < 5:
        return None
    hist = (now - pts[0][0]) / 60.0
    if hist < (MIN_HIST_MIN if min_hist_min is None else min_hist_min):
        return {"short_history": True, "hist_min": hist}
    hi_ts, hi = max(((p[0], p[1]) for p in pts), key=lambda x: (x[1], x[0]))      # ties: the LATEST time at the high
    after = [p for p in pts if p[0] >= hi_ts]
    low_ts, low = min(((p[0], p[1]) for p in after), key=lambda x: (x[1], x[0]))   # ties: the earliest low
    return dict(hist_min=hist, hi=hi, hi_ts=hi_ts, low=low, low_ts=low_ts, px=pts[-1][1],
                drop_pct=(1 - low / hi) * 100, now_drop_pct=(1 - pts[-1][1] / hi) * 100, dump_s=low_ts - hi_ts)


def k_change(series, hi_ts, now):
    """Pool invariant change (%) from around the high to now. k = sqrt(base*quote) falls only when liquidity is REMOVED
    (a price drop by selling leaves k flat). None when not observed at both ends."""
    ks = [(p[0], p[2]) for p in series if p[2]]
    if not ks:
        return None
    a = [x for x in ks if hi_ts - 180 <= x[0] <= hi_ts + 300]
    b = [x for x in ks if x[0] >= now - 180]
    if not a or not b:
        return None
    return (b[-1][1] / a[0][1] - 1) * 100


def dump_features(ohlcv, trades, hi_ts, now, cfg=None):
    """ohlcv {minute_ts: dict(v)} ; trades [dict(ts, usd, side)] newest-first or any. Peak 1-min volume since the high versus
    the mean of the 30 minutes before that peak minute (missing minute = 0 volume; unobserved if the list does not reach back),
    and sell share over [peak minute .. now] from real swaps (partial coverage flagged)."""
    out = dict(peak_vol=None, peak_min=None, avg30=None, vol_x=None, sell_share=None, trade_cov="none", n_trades=0)
    if not ohlcv:
        return out
    first = min(ohlcv)
    cand = {m: o["v"] for m, o in ohlcv.items() if m >= minute(hi_ts) and m <= minute(now) and o.get("v") is not None}
    if not cand:
        return out
    pm = max(cand, key=lambda m: cand[m])
    out["peak_vol"], out["peak_min"] = cand[pm], pm
    if first <= pm - 1800:
        vs = [ohlcv.get(m, {}).get("v") or 0.0 for m in range(pm - 1800, pm, 60)]
        out["avg30"] = sum(vs) / 30.0
        if out["avg30"] > 0:
            out["vol_x"] = cand[pm] / out["avg30"]
    if trades:
        ts0 = min(t["ts"] for t in trades)
        win = [t for t in trades if pm <= t["ts"] <= now]
        out["n_trades"] = len(win)
        if ts0 <= pm + 5:
            out["trade_cov"] = "full"
        elif (now - ts0) >= 120 and len([t for t in trades if t["ts"] >= ts0]) >= 20:
            win = [t for t in trades if ts0 <= t["ts"] <= now]; out["trade_cov"] = "partial"
        else:
            win = []
        tot = sum(t["usd"] for t in win)
        if win and tot > 0:
            out["sell_share"] = 100.0 * sum(t["usd"] for t in win if t["side"] != "buy") / tot
    return out


def dump_reasons(feat, drop_pct, dump_s, kchg):
    """Rejection reasons for the dump stage (empty = a valid dump). Mandatory: heavy selling and no LP pull."""
    why = []
    if dump_s > DUMP_MAX_MIN * 60:
        why.append("slow_bleed_gt30m")
    if drop_pct > RUG_DROP:
        why.append("drop_gt40_rug")
    elif drop_pct > MAX_DROP:
        why.append("drop_gt30")
    if feat.get("vol_x") is None:
        why.append("vol_unobserved")
    elif feat["vol_x"] < VOLX:
        why.append("vol_x_low")
    if feat.get("sell_share") is None:
        why.append("sell_share_unobserved")
    elif feat["sell_share"] < SELL_SHARE:
        why.append("sell_share_low")
    if kchg is None:
        why.append("liq_k_unobserved")
    elif kchg < -LP_PULL:
        why.append("lp_pull")
    return why


def quiet_check(trades, now, peak_vol):
    """Entry trigger data: the last QUIET_BARS completed 1-min bars each under QUIET_FRAC x the dump peak minute and the buy
    share over the last QUIET_BARS minutes >= BUY_SHARE. -> (ok, why, info). Needs swaps reaching back over those bars."""
    m = minute(now)
    t0 = m - 60 * QUIET_BARS
    if not trades:
        return None, "trades_unobserved", {}
    if min(t["ts"] for t in trades) > t0:
        return None, "trades_not_covering", {}
    vols = [sum(t["usd"] for t in trades if mm <= t["ts"] < mm + 60) for mm in range(t0, m, 60)]
    win = [t for t in trades if t0 <= t["ts"] <= now]
    tot = sum(t["usd"] for t in win)
    bs = 100.0 * sum(t["usd"] for t in win if t["side"] == "buy") / tot if tot > 0 else None
    info = dict(bar_vols=[round(v, 1) for v in vols], buy_share=bs, peak_vol=peak_vol)
    if not peak_vol:
        return None, "peak_unobserved", info
    if any(v >= QUIET_FRAC * peak_vol for v in vols):
        return False, "bars_not_quiet", info
    if bs is None or bs < BUY_SHARE:
        return False, "buy_share_low", info
    return True, "ok", info


def trigger_ready(c, px, now):
    """Price side of the entry trigger. c: dict(low, low_ts). -> (ok, why)."""
    if now - c["low_ts"] > GIVEUP_MIN * 60:
        return False, "giveup"
    if now < minute(c["low_ts"]) + 60 + 60 * QUIET_BARS:
        return False, "wait_bars"
    if px < c["low"] * (1 + OFF_LOW / 100):
        return False, "not_off_low"
    return True, "ok"


class DipExit:
    """One position's exit state for profile `prof` (dict from PROFILES). step(px, now) -> None | (reason, px)."""
    def __init__(self, prof, entry_px, entry_ts, tp_px=None, sl_px=None):
        self.p, self.e, self.t0 = PROFILES[prof] if isinstance(prof, str) else prof, entry_px, entry_ts
        self.peak, self.armed = entry_px, False
        self.tp_px, self.sl_px = tp_px, sl_px          # X4 absolute levels

    def step(self, px, now):
        p, r = self.p, round((px / self.e - 1) * 100, 6)
        self.peak = max(self.peak, px)
        if "retrace" in p:
            if self.tp_px and px >= self.tp_px:
                return ("tp_retrace", px)
            if self.sl_px and px <= self.sl_px:
                return ("stop_new_low", px)
        elif "tp" in p:
            if r >= p["tp"]:
                return ("tp", px)
            if r <= -p["sl"]:
                return ("stop", px)
        else:
            if not self.armed and r >= p["arm"]:
                self.armed = True
                return None                                  # never sell on the arming tick
            if self.armed and px <= self.peak * (1 - p["trail"] / 100):
                return ("trail", px)
            if not self.armed and r <= -p["sl"]:
                return ("stop", px)
        if now - self.t0 >= MAX_HOLD_S:
            return ("max_hold", px)
        return None


def x4_levels(prof, hi, low, entry_px):
    """X4 absolute target / stop from the dump geometry."""
    p = PROFILES[prof] if isinstance(prof, str) else prof
    return low + p["retrace"] * (hi - low), low * (1 - p["low_stop"] / 100)


def random_profile_levels(hi, low, entry_px, rnd_px):
    """X4 for a random-baseline coin: the matched dump's target / stop as PERCENT moves from the entry, applied to rnd_px."""
    tp, sl = x4_levels("X4", hi, low, entry_px)
    return rnd_px * tp / entry_px, rnd_px * sl / entry_px


SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS px(mint TEXT, ts REAL, px REAL, liq REAL, k REAL, mc REAL);
CREATE INDEX IF NOT EXISTS px_m ON px(mint, ts);
CREATE TABLE IF NOT EXISTS uni(mint TEXT PRIMARY KEY, symbol TEXT, pair TEXT, age_min REAL, liq REAL, mc REAL, ts REAL);
CREATE TABLE IF NOT EXISTS cands(id INTEGER PRIMARY KEY, ts REAL, mint TEXT, symbol TEXT, pair TEXT, age_min REAL, liq REAL, mc REAL,
  hi REAL, hi_ts REAL, low REAL, low_ts REAL, drop_pct REAL, dump_s REAL, hist_min REAL, peak_vol REAL, avg30 REAL, vol_x REAL,
  sell_share REAL, k_chg REAL, trade_cov TEXT, status TEXT, reasons TEXT, trig_ts REAL, trig_px REAL, quiet TEXT, safety TEXT,
  hour_ct INTEGER, end_ts REAL);
CREATE INDEX IF NOT EXISTS cands_ts ON cands(ts);
CREATE TABLE IF NOT EXISTS entries(id INTEGER PRIMARY KEY, cand_id INTEGER, book TEXT, match_of INTEGER, delay_s REAL, mint TEXT,
  symbol TEXT, pair TEXT, ts_signal REAL, ts_entry REAL, signal_px REAL, exec_px REAL, usd REAL, tokens REAL, fill_src TEXT,
  impact_pct REAL, age_min REAL, liq REAL, status TEXT, reject_why TEXT);
CREATE TABLE IF NOT EXISTS positions(id INTEGER PRIMARY KEY, entry_id INTEGER, cand_id INTEGER, book TEXT, delay_s REAL, profile TEXT,
  mint TEXT, symbol TEXT, pair TEXT, usd REAL, tokens REAL, entry_ts REAL, entry_px REAL, entry_liq REAL, tp_px REAL, sl_px REAL,
  exit_ts REAL, exit_px REAL, exit_reason TEXT, exit_src TEXT, proceeds_usd REAL, legs TEXT, mfe_pct REAL, mae_pct REAL,
  gross_usd REAL, fixed_fee_usd REAL, platform_fee_usd REAL, flags TEXT, status TEXT, hour_ct INTEGER);
CREATE INDEX IF NOT EXISTS pos_status ON positions(status);
CREATE TABLE IF NOT EXISTS track(cand_id INTEGER, mint TEXT, ts REAL, px REAL, liq REAL);
CREATE INDEX IF NOT EXISTS track_c ON track(cand_id, ts);
"""


def open_db(path=DB_PATH):
    con = sqlite3.connect(path, timeout=10, isolation_level=None)
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    return con


def ins(con, table, d):
    k = list(d)
    return con.execute(f"INSERT INTO {table}({','.join(k)}) VALUES({','.join('?' * len(k))})", [d[x] for x in k]).lastrowid


def _stats(nets):
    if not nets:
        return {"n": 0, "net": 0.0, "wins": 0}
    return {"n": len(nets), "net": round(sum(nets), 2), "wins": sum(1 for x in nets if x > 0)}


def iso(ts):
    return datetime.fromtimestamp(ts, ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%M:%SZ")


def scorecard_paper(night_start, limit_n=20, db_path=None):
    """Read-only 'Dip (paper)' book for the phone app, in the same shape as Momentum C / D (momentum_live.paper_books): headline
    = delay DELAYS[0], first profile (X1); every profile's today / all-time net sits in `profiles`. Net = gross - fixed fees -
    platform fee - 2.5% x (entry + exit USD) (the standard cost case). Never raises."""
    out = {"name": "Dip (paper)", "live": False, "status": "paper", "profiles": {}, "open": [], "closed": [],
           "today": {"trades": 0, "netUsd": 0.0, "wins": 0, "winRatePct": None}, "all": {"trades": 0, "netUsd": 0.0, "wins": 0, "winRatePct": None}}
    try:
        con = sqlite3.connect(f"file:{db_path or DB_PATH}?mode=ro", uri=True, timeout=2)
        con.row_factory = sqlite3.Row
    except Exception as e:
        out["_error"] = str(e)[:100]
        return out

    def st(p):
        return {"trades": len(p), "netUsd": round(sum(p), 2), "wins": sum(1 for v in p if v > 0),
                "winRatePct": round(100 * sum(1 for v in p if v > 0) / len(p), 1) if p else None}

    def net(r):
        return (r["gross_usd"] or 0) - (r["fixed_fee_usd"] or 0) - (r["platform_fee_usd"] or 0) - 0.025 * (r["usd"] + (r["proceeds_usd"] or 0))
    try:
        rows = [dict(r) for r in con.execute("SELECT * FROM positions WHERE book='dip' AND delay_s=? AND status IN ('open','closed') "
                                             "ORDER BY id DESC LIMIT 800", (DELAYS[0],))]
        for pr in PROFILES:
            cl = [r for r in rows if r["profile"] == pr and r["status"] == "closed"]
            out["profiles"][pr] = {"today": st([net(r) for r in cl if (r["exit_ts"] or 0) >= night_start]), "all": st([net(r) for r in cl]),
                                   "open": sum(1 for r in rows if r["profile"] == pr and r["status"] == "open")}
        hp = next(iter(PROFILES))
        hr = [r for r in rows if r["profile"] == hp]
        cl = [r for r in hr if r["status"] == "closed"]
        out["headline"] = hp
        out["today"], out["all"] = out["profiles"][hp]["today"], out["profiles"][hp]["all"]
        out["open"] = [{"name": r["symbol"], "mint": r["mint"], "sizeUsd": r["usd"], "entry": r["entry_px"], "openedAt": iso(r["entry_ts"])}
                       for r in hr if r["status"] == "open"]
        out["closed"] = [{"name": r["symbol"], "mint": r["mint"], "sizeUsd": r["usd"], "openedAt": iso(r["entry_ts"]), "closedAt": iso(r["exit_ts"]),
                          "exit": r["exit_reason"], "pnlUsd": round(net(r), 2), "pct": round(100 * net(r) / r["usd"], 1) if r["usd"] else None,
                          "holdMin": round((r["exit_ts"] - r["entry_ts"]) / 60, 1)} for r in cl[:limit_n]]
        hb = con.execute("SELECT v FROM meta WHERE k='heartbeat'").fetchone()
        out["heartbeat"] = json.loads(hb[0]) if hb else None
        out["candidates"] = {"today": con.execute("SELECT COUNT(*) FROM cands WHERE ts>=?", (night_start,)).fetchone()[0],
                             "signals": con.execute("SELECT COUNT(*) FROM cands WHERE status='triggered' AND ts>=?", (night_start,)).fetchone()[0]}
    except Exception as e:
        out["_error"] = str(e)[:100]
    finally:
        con.close()
    return out


# ---------------- service (hooks called from momentum_v1.Momentum)
class Dip:
    def __init__(self, m, con=None):
        self.m, self.net = m, m.net
        self.con = con or open_db()
        self.series = {}          # mint -> [(ts, px, k, liq)]
        self.uni = {}             # mint -> row (dip universe)
        self.last_px_db = {}      # mint -> ts last persisted
        self.cands = {}           # mint -> active candidate (state need_data | wait)
        self.evald = {}           # mint -> ts of last dump evaluation (cooldown)
        self.cool = {}            # mint -> ts of last entry (60 min cooldown)
        self.open = []
        self.trk = {}             # mint -> (cand_id, until, last_ts)
        self.watch = []
        self.t_mon = 0.0
        self.seeded = set()
        self.stats = dict(universe=0, watch=0, cands=0, rejected=0, waiting=0, triggered=0, entries=0, closed=0, short_hist=0,
                          gt_deferred=0, ds_extra=0)
        n = self.con.execute("UPDATE positions SET status='abandoned', exit_reason='restart' WHERE status='open'").rowcount
        if n:
            log.info("dip: marked %d open positions abandoned after restart", n)
        self.con.execute("UPDATE cands SET status='abandoned', end_ts=? WHERE status IN ('need_data','wait')", (time.time(),))
        now = time.time()                                  # reload the persisted price history + universe
        for mint, ts, px, liq, k in self.con.execute("SELECT mint, ts, px, liq, k FROM px WHERE ts>? ORDER BY ts", (now - 3700,)):
            self.series.setdefault(mint, []).append((ts, px, k, liq))
        for r in self.con.execute("SELECT mint, symbol, pair, age_min, liq, mc, ts FROM uni WHERE ts>?", (now - 6 * 3600,)):
            self.uni[r[0]] = dict(mint=r[0], symbol=r[1], pair=r[2], age_min=r[3], liq=r[4], mc=r[5], seen=r[6])

    def meta(self, k, v):
        self.con.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (k, json.dumps(v) if not isinstance(v, str) else v))

    def now(self):
        return time.time()

    # ---- universe (hook 1: from refresh_universe, rows = every parsed DexScreener row of that refresh, before momentum's age cap)
    def keep_mints(self):
        return list(self.uni)

    def on_rows(self, rows, token_age, now):
        if not ENABLED:
            return
        cand = {}
        for m, r in rows.items():
            r = dict(r)
            created = token_age.get(m) or r.get("created")
            age = (now - created) / 60 if created else None
            r["age_min"] = age
            if age is None or age < MIN_AGE_H * 60 or (r.get("liq") or 0) < MIN_LIQ or (r.get("mc") or 0) < MIN_MC:
                continue
            cand[m] = r
        for m in list(self.uni):                           # keep known ones for 6 h even if they vanish from a batch
            if m not in cand and now - self.uni[m].get("seen", 0) > 6 * 3600:
                self.uni.pop(m, None)
        if len(cand) > UNIVERSE_MAX:
            cand = dict(sorted(cand.items(), key=lambda kv: -(kv[1]["liq"] or 0))[:UNIVERSE_MAX])
        for m, r in cand.items():
            self.uni[m] = dict(r, seen=now)
        for m in [m for m in self.uni if m not in cand and (self.uni[m].get("liq") or 0) < MIN_LIQ * 0.8]:
            self.uni.pop(m, None)                          # fell well below the floor: drop
        if len(self.uni) > UNIVERSE_MAX + 50:
            keep = sorted(self.uni.values(), key=lambda r: -(r.get("liq") or 0))[:UNIVERSE_MAX]
            self.uni = {r["mint"]: r for r in keep}
        self.seed_from_bars(now)
        for m, r in cand.items():
            self.on_tick(r, now, source="uni")
        self.stats["universe"] = len(self.uni)
        for m, r in self.uni.items():
            self.con.execute("INSERT OR REPLACE INTO uni VALUES(?,?,?,?,?,?,?)", (m, r.get("symbol"), r.get("pair"), r.get("age_min"),
                                                                                  r.get("liq"), r.get("mc"), r.get("seen") or now))
        self.rerank(now)

    def seed_from_bars(self, now):
        """Warm the 60-min history from momentum's persisted 1-min bars (watched coins only), once per pair."""
        pairs = {r["pair"]: m for m, r in self.uni.items() if r.get("pair") and m not in self.seeded}
        if not pairs:
            return
        try:
            mc = sqlite3.connect(f"file:{self.m_db_path()}?mode=ro", uri=True, timeout=2)
            for pa, m in pairs.items():
                self.seeded.add(m)
                rows = mc.execute("SELECT t, h, l, c, liq FROM bars WHERE pair=? AND t>? ORDER BY t", (pa, now - 3700)).fetchall()
                if not rows:
                    continue
                s = self.series.setdefault(m, [])
                have = {int(x[0]) for x in s}
                add = []
                for t, h, l, c, liq in rows:                 # no k in bars: hi/lo/close become samples (k unobserved there)
                    for dt, v in ((5, h), (25, l), (55, c)):
                        if int(t + dt) not in have:
                            add.append((t + dt, v, None, liq))
                s.extend(add); s.sort(key=lambda x: x[0])
            mc.close()
        except Exception as e:
            log.debug("dip seed %s", e)

    def m_db_path(self):
        return os.environ.get("MOM_DB", "/opt/desk/momentum_v1.db")

    def rerank(self, now):
        scored = []
        for m, r in self.uni.items():
            if m in self.cands:
                scored.append((1e9, r["pair"])); continue
            d = find_dip(self.series.get(m, []), now)
            if d and not d.get("short_history") and RUG_DROP >= d["now_drop_pct"] >= WATCH_DROP:
                scored.append((d["now_drop_pct"], r["pair"]))
        scored.sort(reverse=True)
        self.watch = [p for _, p in scored[:WATCH_N] if p]
        self.stats["watch"] = len(self.watch)

    # ---- hook 2: every momentum scan (5 s). rows = momentum's watched-pair rows (reused); extras fetched in one extra call
    async def scan(self, rows, now):
        if not ENABLED:
            return
        have = set()
        for r in rows:
            if r["mint"] in self.uni:
                have.add(r["pair"])
                self.on_tick(dict(self.uni[r["mint"]], **{k: r[k] for k in ("px", "liq", "lb", "lq", "mc", "v5", "b5", "s5") if k in r}), now, source="watch")
        extra = [p for p in self.watch if p not in have]
        if extra:
            self.stats["ds_extra"] += 1
            for r in await self.m.ds_pairs(extra, wait=False):
                u = self.uni.get(r["mint"])
                if u:
                    u.update({k: r[k] for k in ("px", "liq", "lb", "lq", "mc", "v5", "b5", "s5") if r.get(k) is not None})
                    self.on_tick(dict(u), now, source="extra")

    def on_tick(self, r, now, source=""):
        m, px = r.get("mint"), r.get("px")
        if not m or not px:
            return
        s = self.series.setdefault(m, [])
        k = math.sqrt(r["lb"] * r["lq"]) if r.get("lb") and r.get("lq") else None
        if s and now - s[-1][0] < 4.0:
            return
        s.append((now, px, k, r.get("liq")))
        trim(s, now)
        if now - self.last_px_db.get(m, 0) >= 30:
            self.last_px_db[m] = now
            self.con.execute("INSERT INTO px VALUES(?,?,?,?,?,?)", (m, now, px, r.get("liq"), k, r.get("mc")))
        t = self.trk.get(m)
        if t and now < t[1] and now - t[2] >= 30:
            self.trk[m] = (t[0], t[1], now)
            self.con.execute("INSERT INTO track VALUES(?,?,?,?,?)", (t[0], m, now, px, r.get("liq")))
        elif t and now >= t[1]:
            self.trk.pop(m, None)
        c = self.cands.get(m)
        if c:
            self.advance(c, r, now)
        else:
            self.detect(m, r, now)

    # ---- dump detection
    def detect(self, m, r, now):
        if now - self.evald.get(m, 0) < REEVAL_S or m in self.cands:
            return
        d = find_dip(self.series.get(m, []), now)
        if not d:
            return
        if d.get("short_history"):
            self.stats["short_hist"] += 1
            return
        if d["now_drop_pct"] < MIN_DROP:
            return
        self.evald[m] = now
        if d["now_drop_pct"] > RUG_DROP:                     # already past rug size when first seen: record + track
            return self.new_cand(m, r, now, d, status="rejected", reasons=["drop_gt40_rug"])
        if d["dump_s"] > DUMP_MAX_MIN * 60:                  # slow bleed: no GeckoTerminal call spent on it
            return self.new_cand(m, r, now, d, status="rejected", reasons=["slow_bleed_gt30m"])
        c = self.new_cand(m, r, now, d, status="need_data", reasons=[])
        self.cands[m] = c
        asyncio.create_task(self.eval_dump(c))

    def new_cand(self, m, r, now, d, status, reasons):
        c = dict(ts=now, mint=m, symbol=r.get("symbol"), pair=r.get("pair"), age_min=r.get("age_min"), liq=r.get("liq"), mc=r.get("mc"),
                 hi=d["hi"], hi_ts=d["hi_ts"], low=d["low"], low_ts=d["low_ts"], drop_pct=d["drop_pct"], dump_s=d["dump_s"],
                 hist_min=d["hist_min"], status=status, reasons=";".join(reasons), hour_ct=hour_ct(now))
        c["id"] = ins(self.con, "cands", c)
        self.stats["cands"] += 1
        c.update(busy=False, tries=0, last_chk=0.0, t_data=now, peak_vol=None, quiet_n=0)
        if status == "rejected":
            self.finish(c, "rejected", reasons)
        return c

    def finish(self, c, status, reasons=None):
        """Close a candidate: write status; rejected / cancelled ones keep 60-min price tracking."""
        now = self.now()
        why = ";".join(reasons or [])
        c["status"] = status
        self.con.execute("UPDATE cands SET status=?, reasons=CASE WHEN ?='' THEN reasons WHEN COALESCE(reasons,'')='' THEN ? "
                         "ELSE reasons||';'||? END, end_ts=?, low=?, low_ts=? WHERE id=?",
                         (status, why, why, why, now, c.get("low"), c.get("low_ts"), c["id"]))
        self.cands.pop(c["mint"], None)
        if status in ("rejected", "cancelled", "expired"):
            self.stats["rejected"] += 1
        self.trk[c["mint"]] = (c["id"], now + TRACK_S, 0.0)        # every candidate keeps 60 min of price follow-up

    def gt_ok(self):
        g = self.net.g["gt"]
        now = time.time()
        stamps = [t for t in g.stamps if now - t < 60]
        return now >= g.pause_until and len(stamps) < g.per_min - GT_RESERVE and now - g.last >= g.gap

    async def gt_get(self, path, params):
        if not self.gt_ok():
            self.stats["gt_deferred"] += 1
            return None
        return await self.net.get("gt", f"{GT}/{path}", params=params, wait=False)

    async def gt_trades(self, pa):
        j = await self.gt_get(f"pools/{pa}/trades", None)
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
            usd = fnum(a.get("volume_in_usd"))
            if usd is None or a.get("is_anomalous") or side not in ("buy", "sell"):
                continue
            out.append(dict(ts=ts, usd=usd, side=side))
        return out

    async def gt_ohlcv(self, pa):
        j = await self.gt_get(f"pools/{pa}/ohlcv/minute", {"aggregate": 1, "limit": 70, "currency": "usd"})
        if not j:
            return None
        lst = (((j or {}).get("data") or {}).get("attributes") or {}).get("ohlcv_list") or []
        return {int(x[0]): dict(o=x[1], h=x[2], l=x[3], c=x[4], v=x[5]) for x in lst}

    async def eval_dump(self, c):
        """Stage 1 (once per drop): heavy-selling + LP-pull checks from real data. Retries for up to 150 s if GT has no budget."""
        try:
            oh = tr = None
            while self.now() - c["t_data"] < 150:
                if oh is None:
                    oh = await self.gt_ohlcv(c["pair"])
                if oh is not None and tr is None:
                    tr = await self.gt_trades(c["pair"])
                if oh is not None and tr is not None:
                    break
                await asyncio.sleep(8)
            now = self.now()
            s = self.series.get(c["mint"], [])
            d = find_dip(s, now) or {}
            if d and not d.get("short_history"):
                c.update(hi=d["hi"], hi_ts=d["hi_ts"], low=d["low"], low_ts=d["low_ts"], drop_pct=d["drop_pct"], dump_s=d["dump_s"])
            kchg = k_change(s, c["hi_ts"], now)
            feat = dump_features(oh or {}, tr or [], c["hi_ts"], now)
            why = dump_reasons(feat, c["drop_pct"], c["dump_s"], kchg)
            if oh is None or tr is None:
                why = [w for w in why if w not in ("vol_unobserved", "sell_share_unobserved")] + ["gt_unavailable"]
            c.update(peak_vol=feat["peak_vol"], avg30=feat["avg30"], vol_x=feat["vol_x"], sell_share=feat["sell_share"], k_chg=kchg,
                     trade_cov=feat["trade_cov"])
            self.con.execute("UPDATE cands SET peak_vol=?, avg30=?, vol_x=?, sell_share=?, k_chg=?, trade_cov=?, hi=?, hi_ts=?, low=?, "
                             "low_ts=?, drop_pct=?, dump_s=? WHERE id=?", (c["peak_vol"], c["avg30"], c["vol_x"], c["sell_share"], kchg,
                             c["trade_cov"], c["hi"], c["hi_ts"], c["low"], c["low_ts"], c["drop_pct"], c["dump_s"], c["id"]))
            if why:
                return self.finish(c, "rejected", why)
            c["status"] = "wait"
            c["state_ts"] = now
            self.stats["waiting"] += 1
            self.con.execute("UPDATE cands SET status='wait' WHERE id=?", (c["id"],))
        except Exception:
            log.exception("dip eval_dump")
            self.finish(c, "rejected", ["error"])

    # ---- entry trigger (selling dries up)
    def advance(self, c, r, now):
        if c["status"] != "wait":
            return
        px = r["px"]
        if px < c["low"]:                                    # new low: reset the clock
            c["low"], c["low_ts"], c["tries"] = px, now, 0
            dp = (1 - px / c["hi"]) * 100
            c["drop_pct"] = dp
            if dp > RUG_DROP:
                return self.finish(c, "cancelled", ["drop_gt40_rug"])
            if dp > MAX_DROP:
                return self.finish(c, "cancelled", ["drop_gt30"])
            return
        ok, why = trigger_ready(c, px, now)
        if why == "giveup":
            return self.finish(c, "expired", ["giveup_20m"])
        if not ok or c["busy"] or now - c["last_chk"] < TRIG_CHECK_S:
            return
        c["busy"] = True
        c["last_chk"] = now
        asyncio.create_task(self.eval_trigger(c, dict(r), now))

    async def eval_trigger(self, c, r, now):
        try:
            tr = await self.gt_trades(c["pair"])
            if tr is None:
                return
            ok, why, info = quiet_check(tr, self.now(), c.get("peak_vol"))
            c["tries"] += 1
            c["quiet_n"] += 1
            if ok is None and c["tries"] >= TRIG_TRIES:
                return self.finish(c, "expired", [f"trigger_{why}"])
            if not ok or c["status"] != "wait":
                return
            # re-check the price side right now: no new low and still >= 1% off it
            cur = self.series.get(c["mint"], [])[-1:]
            px = cur[0][1] if cur else r["px"]
            if px < c["low"] or px < c["low"] * (1 + OFF_LOW / 100):
                return
            c["status"] = "triggered"
            self.stats["triggered"] += 1
            self.con.execute("UPDATE cands SET trig_ts=?, trig_px=?, quiet=?, status='triggered' WHERE id=?",
                             (self.now(), px, json.dumps(info), c["id"]))
            await self.on_trigger(c, px, self.now(), info)
        except Exception:
            log.exception("dip eval_trigger")
        finally:
            c["busy"] = False

    async def on_trigger(self, c, px, now, info):
        mint = c["mint"]
        last = self.cool.get(mint)
        sf = await self.m.safety_check(mint, c.get("liq"))
        self.con.execute("UPDATE cands SET safety=? WHERE id=?", (json.dumps(sf, default=str)[:400], c["id"]))
        if last and now - last < COOLDOWN_S:
            ins(self.con, "entries", dict(cand_id=c["id"], book="dip", mint=mint, symbol=c["symbol"], pair=c["pair"], ts_signal=now,
                                          signal_px=px, status="rejected", reject_why="cooldown_60m"))
            return self.finish(c, "triggered")
        if not sf.get("ok"):
            ins(self.con, "entries", dict(cand_id=c["id"], book="dip", mint=mint, symbol=c["symbol"], pair=c["pair"], ts_signal=now,
                                          signal_px=px, status="rejected", reject_why="safety:" + str(sf.get("why"))))
            return self.finish(c, "triggered")
        self.cool[mint] = now
        for d in DELAYS:
            asyncio.create_task(self.delayed_entry(c, "dip", d, px, now, mint, c["symbol"], c["pair"], c.get("liq"), c.get("age_min"), None))
        self.random_control(c, px, now)
        self.finish(c, "triggered")

    def random_control(self, c, px, now):
        pool = [r for r in self.uni.values() if r["mint"] != c["mint"] and r.get("px") and age_bucket(r.get("age_min")) == age_bucket(c.get("age_min"))
                and liq_bucket(r.get("liq")) == liq_bucket(c.get("liq"))]
        if not pool:
            pool = [r for r in self.uni.values() if r["mint"] != c["mint"] and r.get("px")]
        if not pool:
            return
        r = random.choice(pool)
        self.trk[r["mint"]] = (c["id"], now + TRACK_S, 0.0)
        asyncio.create_task(self.delayed_entry(c, "random", DELAYS[0], r["px"], now, r["mint"], r["symbol"], r["pair"], r.get("liq"),
                                               r.get("age_min"), c["id"]))

    async def delayed_entry(self, c, book, d, sig_px, t_sig, mint, symbol, pair, liq, age, match):
        try:
            await asyncio.sleep(max(0.0, t_sig + d - self.now()))
            await self._entry(c, book, d, sig_px, t_sig, mint, symbol, pair, liq, age, match)
        except Exception:
            log.exception("dip entry")

    async def _entry(self, c, book, d, sig_px, t_sig, mint, symbol, pair, liq, age, match):
        e = dict(cand_id=c["id"], book=book, match_of=match, delay_s=d, mint=mint, symbol=symbol, pair=pair, ts_signal=t_sig,
                 signal_px=sig_px, usd=USD, age_min=age, liq=liq)
        full = [p for p in PROFILES if self.n_open(book, d, p) >= MAX_OPEN or any(
            x["mint"] == mint and x["book"] == book and x["delay_s"] == d and x["profile"] == p for x in self.open)]
        if len(full) == len(PROFILES):
            e.update(status="rejected", reject_why="max_open_or_dup")
            ins(self.con, "entries", e); return
        dec = (self.m.safety.get(mint) or {}).get("dec")
        if dec is None and book == "random":
            await self.m.safety_check(mint, liq)
            dec = (self.m.safety.get(mint) or {}).get("dec")
        q = await self.m.quote_buy(mint, USD, dec, wait=False) if dec is not None else None
        ts_entry = self.now()
        live = await self.m.ds_pairs([pair], wait=True)
        lr = live[0] if live else None
        if q and q.get("px"):
            px, src, imp = q["px"], "jup", q["impact_pct"]
        elif lr and lr["px"]:
            imp = cp_impact(USD, lr["liq"]) * 100
            px, src = lr["px"] * (1 + imp / 100), "model"
        else:
            e.update(status="rejected", reject_why="no_price_at_delay", ts_entry=ts_entry)
            ins(self.con, "entries", e); return
        e.update(ts_entry=ts_entry, exec_px=px, tokens=USD / px, fill_src=src, impact_pct=imp)
        if book == "dip" and px > sig_px * (1 + MAX_ABOVE_TRIG / 100):
            e.update(status="rejected", reject_why=f"above_trigger_{(px / sig_px - 1) * 100:.1f}pct")
            ins(self.con, "entries", e); return
        if book == "dip" and imp >= MAX_IMPACT:
            e.update(status="rejected", reject_why=f"impact_{imp:.1f}pct")
            ins(self.con, "entries", e); return
        e["status"] = "filled"
        en = ins(self.con, "entries", e)
        self.stats["entries"] += 1
        for pr in PROFILES:
            if pr in full:
                continue
            tp_px = sl_px = None
            if "retrace" in PROFILES[pr]:
                if book == "dip":
                    tp_px, sl_px = x4_levels(pr, c["hi"], c["low"], px)
                else:
                    tp_px, sl_px = random_profile_levels(c["hi"], c["low"], sig_px, px)
            pos = dict(entry_id=en, cand_id=c["id"], book=book, delay_s=d, profile=pr, mint=mint, symbol=symbol, pair=pair, usd=USD,
                       tokens=USD / px, entry_ts=ts_entry, entry_px=px, entry_liq=(lr or {}).get("liq") or liq, tp_px=tp_px, sl_px=sl_px,
                       status="open", hour_ct=hour_ct(ts_entry), fixed_fee_usd=FIXED_FEE_USD, platform_fee_usd=USD * PLATFORM_FEE_PCT / 100)
            pid = ins(self.con, "positions", pos)
            pos.update(id=pid, ex=DipExit(pr, px, ts_entry, tp_px, sl_px), legs=[], hi=px, lo=px, flags=set())
            self.open.append(pos)

    def n_open(self, book, d, prof):
        return sum(1 for p in self.open if p["book"] == book and p["delay_s"] == d and p["profile"] == prof)

    # ---- hook 3: exits (own ~2 s DexScreener poll of the held pairs)
    async def monitor(self):
        now = time.time()
        if not self.open or now - self.t_mon < MONITOR_S:
            return
        self.t_mon = now
        rows = {r["pair"]: r for r in await self.m.ds_pairs(list({p["pair"] for p in self.open}), wait=False)}
        now = time.time()
        quoted = {}
        for p in list(self.open):
            r = rows.get(p["pair"])
            if not r or not r["px"]:
                if now - p["entry_ts"] > MAX_HOLD_S + 300:
                    self.close(p, 0.0, now, "no_price_max_hold", "none", flag="unpriced")
                continue
            px = r["px"]
            p["hi"], p["lo"] = max(p["hi"], px), min(p["lo"], px)
            if p.get("entry_liq") and r["liq"] and r["liq"] < p["entry_liq"] * (1 - LIQ_DRAIN_PCT / 100):
                p["flags"].add("liq_drain")
                ev = ("liq_drain", px)
            else:
                ev = p["ex"].step(px, now)
            if not ev:
                continue
            reason, epx = ev
            fill = quoted.get(p["mint"])
            if fill is None:
                dec = (self.m.safety.get(p["mint"]) or {}).get("dec")
                s = await self.m.quote_sell(p["mint"], p["tokens"] * 10 ** dec, dec, wait=False) if dec is not None else None
                if s and s.get("no_route"):
                    fill = ("unsellable", None)
                elif s and s.get("px"):
                    fill = ("jup", s["px"])
                else:
                    fill = ("model", epx * (1 - cp_impact(p["tokens"] * epx, r["liq"])))
                quoted[p["mint"]] = fill
            src, fpx = fill
            if src == "unsellable":
                p["flags"].add("failed_exit")
                if now - p["entry_ts"] >= MAX_HOLD_S + 600:
                    self.close(p, 0.0, now, "unsellable", "jup_no_route", flag="unsellable")
                continue
            self.close(p, fpx, now, reason, src)

    def close(self, p, fpx, now, reason, src, flag=None):
        p["legs"].append(dict(ts=now, frac=1.0, px=fpx, usd=p["tokens"] * fpx, why=reason, src=src))
        if flag:
            p["flags"].add(flag)
        proceeds = sum(l["usd"] for l in p["legs"])
        gross = proceeds - p["usd"]
        plat = (p["usd"] + proceeds) * PLATFORM_FEE_PCT / 100
        self.con.execute("""UPDATE positions SET exit_ts=?, exit_px=?, exit_reason=?, exit_src=?, proceeds_usd=?, legs=?, mfe_pct=?,
            mae_pct=?, gross_usd=?, fixed_fee_usd=?, platform_fee_usd=?, flags=?, status='closed' WHERE id=?""",
                         (now, proceeds / p["tokens"] if p["tokens"] else None, reason, src, proceeds, json.dumps(p["legs"]),
                          (p["hi"] / p["entry_px"] - 1) * 100, (p["lo"] / p["entry_px"] - 1) * 100, gross, FIXED_FEE_USD * 2, plat,
                          ",".join(sorted(p["flags"])), p["id"]))
        self.open.remove(p)
        self.stats["closed"] += 1

    def write_stats(self):
        now = time.time()
        self.meta("heartbeat", {"ts": now, "open": len(self.open), "universe": len(self.uni), "watch": len(self.watch),
                                "active_cands": len(self.cands), "tracked_series": len(self.series), **self.stats})
        self.meta("settings", {k: v for k, v in globals().items() if k.isupper() and isinstance(v, (int, float, str, tuple, dict))})
        self.con.execute("DELETE FROM px WHERE ts<?", (now - 3 * 3600,))
        self.con.execute("DELETE FROM track WHERE ts<?", (now - 30 * 86400,))
        for m in [m for m in self.series if not self.series[m] or now - self.series[m][-1][0] > 4000]:
            self.series.pop(m, None)
