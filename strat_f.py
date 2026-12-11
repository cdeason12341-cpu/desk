"""Wide Dip (DECISION 125, owner t663u 2026-12-02 11:30 AM CT "Send it live on real money"): surge-coin consolidation
breakout, LIVE with real money through GMGN on the main wallet. Untested on paper; the owner was told.

Research: /workspace/stopbt wr_steady.py / wr_surge2.py / fss_bt.py / est_bt.py, config
"mc>=1M | no steady filter | stop30@60s hold120 TP15". This module copies fss_bt.signals() and the est_bt.run() exit
rules; the numbers live in f.* settings.

Feed: every coin in the scanner's `surges` table (first surge in the last f.watch_h hours). Each minute the desk reads
DexScreener for the whole watch list (price, market cap, liquidity, txns) and, for coins near the window, pulls the
pool's 1-minute candles from GeckoTerminal (the same candles the backtest used), then checks the bar that just closed:
  * market cap f.min_mc_usd..f.max_mc_usd (close x supply), estimated liquidity >= f.min_liq_usd (liquidity at scan
    x sqrt(mc / mc at surge), as in the backtest), top-10 < f.max_top10_pct if known, bundles <= f.max_bundle_pct
    if known, coin age >= f.min_age_min;
  * close >= f.rise_pct above the low of the prior f.rise_win_min minutes;
  * a pullback of >= f.pull_pct from the prior f.brk_win_min-minute high, then a green close above that high on
    >= f.vol_x x the window's average volume, with >= f.buy_share of the last 5 bars' volume on up bars;
  * one signal per coin per f.cooldown_s (signals inside the cooldown are ignored, bought or not).
    When f.cooldown_after_loss_only is on (DECISION 136): the 1h cooldown starts only after a losing
    exit (stop, backstop, max-hold at a loss, or any close with negative realized P&L). After a
    take-profit (or any profitable close) the coin can be re-bought on the next signal, immediately.
  * DECISION 143: a shared 24h per-mint re-buy block across Wide Dip, Hot Dip and Quick Flip. Once any
    of those engines has a LIVE fill or close on a mint, none of them can buy it for 24 hours, measured
    from the later of the last fill and the last close. The per-engine cooldown still applies on top.
Buy right after the bar closes (GmgnTrader.f_buy: gmgn_orders a_kind='f'), with a resting GMGN take-profit
(profit_stop, 100%) and a -f.backstop_pct server-side loss_stop attached to the buy. The desk also sells:
+f.tp_pct (backup, only if GMGN's take-profit hasn't filled after f.tp_backup_s), -f.stop_pct after the price has
stayed below it for f.stop_confirm_s, and f.max_hold_min max hold.
Limits: ticket = min(f.max_trade_usd, f.liq_pct_size% of liq_est) (DECISION 133: 0.1% of the fss_bt / t716 estimate, capped at $200; then whatever the wallet covers down to f.min_trade_usd $10; skip below $10), f.max_open open, f.max_loss_usd realized net daily kill (8 AM-8 AM CT) with one
"Desk: Wide Dip kill hit" alert. A2.0 has priority on a mint; F never buys a coin another strategy holds or A2.0 traded
tonight, and (DECISION 143) never a mint Wide Dip, Hot Dip or Quick Flip filled or closed in the last 24h. Never places FOMO orders. Never signs anything itself."""
from __future__ import annotations
import asyncio, contextvars, json, math, time
from ctx import iso, make_logger
from dip_checks import buy_checks, checks_summary, hist_preview, rules_of, usd_short
from qf_trail import trail_cfg, trail_stop_px, check as trail_check   # DECISION 152
import near_ath                                                        # DECISION 157

LABEL = "Wide Dip"
SCHEMA = """CREATE TABLE IF NOT EXISTS strat_f_signals(id INTEGER PRIMARY KEY, ts REAL, night TEXT, mint TEXT, name TEXT,
  bar_ts REAL, px REAL, mc REAL, liq_est REAL, age_min REAL, rise_pct REAL, pull_pct REAL, hi REAL, vol_x REAL,
  up_share REAL, lag_s REAL, mode TEXT, action TEXT, reason TEXT, order_id INTEGER, info TEXT);
CREATE INDEX IF NOT EXISTS strat_f_signals_mint ON strat_f_signals(mint, ts);
CREATE TABLE IF NOT EXISTS strat_f_evals(id INTEGER PRIMARY KEY, ts REAL, night TEXT, mint TEXT, name TEXT, bar_ts REAL,
  px REAL, mc REAL, liq_est REAL, dex_liq REAL, age_min REAL, rise_pct REAL, pull_pct REAL, above_hi_pct REAL, green INTEGER,
  vol_x REAL, up_share REAL, top10 REAL, bp REAL, ok INTEGER, why TEXT);
CREATE INDEX IF NOT EXISTS strat_f_evals_ts ON strat_f_evals(ts);
CREATE TABLE IF NOT EXISTS strat_f_ws(id INTEGER PRIMARY KEY, ts REAL, night TEXT, mint TEXT, name TEXT, bar_ts REAL,
  o REAL, h REAL, l REAL, c REAL, ws_vol REAL, n INTEGER, rho REAL, n_cal INTEGER, est_volx REAL, path TEXT, ws_ok INTEGER,
  ws_why TEXT, detect_s REAL, action TEXT, gecko_ok INTEGER, gecko_why TEXT, gecko_px REAL, gecko_vol REAL, gecko_volx REAL,
  gecko_ts REAL);
CREATE INDEX IF NOT EXISTS strat_f_ws_mint ON strat_f_ws(mint, bar_ts);"""
EVAL_KEEP_S = 21 * 86400
WS_KEEP_S = 7 * 86400
WS_WANT_MAX = 12                  # DECISION 134: near-window coins per engine handed to the ws candle builder
WS_MAX_GAP_BARS = 3               # ws bars may fill at most this many minutes Gecko had not returned yet
WS_CONT_PCT = 8.0                 # ws bar open vs Gecko's last close: further apart = something is off -> Gecko path
WS_CONFIRM_GAP_S = 3.0            # Gecko re-asked this often while confirming volume (inside f.ws_confirm_s)
WALLET_WARM_S = 15.0
GECKO_GAP_S = 1.5                 # GeckoTerminal's free API 429s bursts from the droplet: space calls out
GECKO_429_BACKOFF = (2.0, 4.0)    # retry a 429 twice inside the same minute
FEAT_STALE_S = 180.0              # checklist only: drop Gecko candle features once the last bar is this old
TICK_OFFSET_S = 3.0               # DECISION 127: evaluate the closed candle 3 s after the minute (was 8 s)
PREARM_AT_S = 47.0                # DECISION 127: fetch armed coins' in-progress candle this far into the minute...
PREARM_MAX = 3                    # ...at most this many coins (Gecko answers take 4-7 s on a cache miss)
PRE_UNDER_HI = 0.04               # armed = price within 4% of the 15m high (or above it) and >= +10% over the 60m low
PRE_RISE = 0.10
SHARE_TTL_S = 8.0                 # DECISION 129: one engine reuses the other's candles fetched < 8 s ago in the same minute
TICK_BUDGET_S = 45.0              # candle fetches stop 45 s into the minute; the rest go next minute
PREFILTER_UNDER_HI = 0.08         # fetch candles only within 8% of the 15m high...
PREFILTER_RISE = 0.05             # ...and at least +5% over the 60m close low (signal needs >= +15% over the low)
TRIPPED, LAST = "f_kill_tripped", "f_kill_last_trip"
KILL_SQL = "mode='LIVE' AND a_kind='f' AND status='closed' AND closed_at IS NOT NULL"
GECKO = "https://api.geckoterminal.com/api/v2/networks/solana/pools/{pool}/ohlcv/minute"
GECKO_DAY = "https://api.geckoterminal.com/api/v2/networks/solana/pools/{pool}/ohlcv/day"   # DECISION 157: whole-pool-life daily highs
ATH_TTL_S = 600.0                 # DECISION 157: a pool's daily-candle ATH is reused this long (the desk's own 75 min of candle highs cover the gap)
ATH_STALE_OK_S = 7200.0           # ...and a failed refresh may fall back to an answer at most this old (a lower bound, so it can only skip more)
ATH_GATED = ("f", "hd")           # DECISION 157: Wide Dip and Hot Dip only (not Quick Flip / Young Coin)
ATH_WAIT_S = 3.0                  # the buy path waits at most this long for an ATH that is not cached yet, then fails open
REASON = {"tp": "f tp", "stop": "f stop", "maxhold": "f max hold"}
EXIT_TEXT = {"f tp": "take profit", "f stop": "stop", "f max hold": "max hold time"}


# ---------------- DECISION 129 (owner t678u/t681u): two engines share this module. Wide Dip = Inst F (f.* settings,
# a_kind 'f', strat_f_* tables). Hot Dip = Inst HD (hd.* settings, a_kind 'hd', strat_hd_* tables) in Strat A's old slot:
# the same entry/exit code with its own numbers (mc $300k+, liq $100k+ from DexScreener, 30-bar ATR >= 5%), kill and feed.
class Inst:
    def __init__(self, key, label, kind, a_kind, tbl, meta, hb, attr, strategy, reason):
        self.key, self.label, self.kind, self.a_kind, self.tbl = key, label, kind, a_kind, tbl
        self.meta, self.hb, self.attr, self.strategy, self.reason = meta, hb, attr, strategy, reason
        self.sp = key + "."
        self.tripped, self.last = f"{meta}_kill_tripped", f"{meta}_kill_last_trip"
        self.kill_sql = f"mode='LIVE' AND a_kind='{a_kind}' AND status='closed' AND closed_at IS NOT NULL"

    def schema(self) -> str:
        return SCHEMA.replace("strat_f_", self.tbl + "_")


F = Inst("f", LABEL, "strat_f", "f", "strat_f", "f", "strat_f", "strat_f", "F", REASON)
HD = Inst("hd", "Hot Dip", "strat_hd", "hd", "strat_hd", "hd", "hot_dip", "strat_hd", "HD",
          {"tp": "hd tp", "stop": "hd stop", "maxhold": "hd max hold"})
QF = Inst("qf", "Quick Flip", "strat_qf", "qf", "strat_qf", "qf", "quick_flip", "strat_qf", "QF",
          {"tp": "qf tp", "stop": "qf stop", "maxhold": "qf max hold", "trail": "qf trail"})        # DECISION 138 / 152
YC = Inst("yc", "Young Coin", "strat_yc", "yc", "strat_yc", "yc", "young_coin_live", "strat_yc", "YC",
          {"tp": "yc tp", "stop": "yc stop", "maxhold": "yc max hold"})       # DECISION 156: Young Coin LIVE (entries from young_coin_live.py)
YCA = Inst("yca", "YC Aggressive", "strat_yca", "yca", "strat_yca", "yca", "yc_aggressive_live", "strat_yca", "YCA",
           {"tp": "yca tp", "stop": "yca stop", "maxhold": "yca max hold"})    # DECISION 167: YC Aggressive LIVE (entries from yc_aggressive_live.py)
CPY = Inst("cpy", "Copy A7NPQ", "strat_cpy", "cpy", "strat_cpy", "cpy", "copy_a7nq", "strat_cpy", "CPY",
           {"tp": "cpy tp", "stop": "cpy stop", "maxhold": "cpy max hold", "trail": "cpy tp_trail"})   # DECISION 170 / 192: live copy of wallet A7NPQ (entries/sells from copy_a7nq.py)
MOM = Inst("momentum", "Momentum", "strat_mom", "mom", "strat_mom", "mom", "momentum_live", "strat_mom", "MOM",
           {"tp": "mom tp", "stop": "mom stop", "maxhold": "mom max hold", "trail": "mom trail"})   # DECISION 198: Momentum A / B LIVE (entries from momentum_live.py)
INSTS = {"f": F, "hd": HD, "qf": QF, "yc": YC, "yca": YCA, "cpy": CPY, "mom": MOM, "momentum": MOM}
A_KINDS = ("f", "hd", "qf", "yc", "yca", "cpy", "mom")         # gmgn_orders rows run by this module's exits
EXIT_TEXT.update({"hd tp": "take profit", "hd stop": "stop", "hd max hold": "max hold time",
                  "qf tp": "take profit", "qf stop": "stop", "qf max hold": "max hold time", "qf drain": "pool drained",
                  "qf trail": "trailing take-profit",
                  "yc tp": "take profit", "yc stop": "stop", "yc max hold": "max hold time",       # DECISION 156
                  "yca tp": "take profit", "yca stop": "stop", "yca max hold": "max hold time",   # DECISION 167
                  "cpy tp": "take profit", "cpy stop": "stop", "cpy max hold": "max hold time", "cpy mirror": "he sold", "cpy tp_trail": "trailing take profit", "cpy no price": "no price",
                  "mom tp": "take profit", "mom stop": "stop", "mom max hold": "max hold time", "mom trail": "trailing take profit"})   # DECISION 170 / 198


CPY_WALLET_LABEL = contextvars.ContextVar("cpy_wallet_label", default=None)   # DECISION 178: 'Copy 6WoM' while that wallet's buy is being made


def label_of(inst, info=None) -> str:
    """Headline label of an Inst; Copy rows/buys name the wallet they follow ('Copy A7NPQ' / 'Copy 6WoM')."""
    inst = inst_of(inst)
    if inst.key in ("cpy", "momentum"):                # DECISION 198: Momentum rows say 'Momentum A' / 'Momentum B'
        lab = (info or {}).get("walletLabel") or CPY_WALLET_LABEL.get()
        if lab:
            return lab
    return inst.label


def row_label(o) -> str:
    """Label for a gmgn_orders row (Copy rows carry walletLabel inside f_info)."""
    inst = inst_of(o)
    if inst.key in ("cpy", "momentum") and isinstance(o, dict):
        try:
            lab = json.loads(o.get("f_info") or "{}").get("walletLabel")
            if lab:
                return lab
        except Exception:
            pass
    return inst.label


def cpy_mint_label(db, mint, a_kind="cpy") -> str | None:
    try:
        r = db.one("SELECT f_info FROM gmgn_orders WHERE mint=? AND a_kind=? ORDER BY id DESC LIMIT 1", (mint, a_kind))
        return json.loads((r or {}).get("f_info") or "{}").get("walletLabel")
    except Exception:
        return None


def inst_of(x) -> Inst:
    """Inst for an a_kind / key string, a gmgn_orders row, or an Inst (default Wide Dip)."""
    if isinstance(x, Inst):
        return x
    if isinstance(x, dict):
        x = x.get("a_kind")
    return INSTS.get(x or "f", F)


# DECISION 143 (owner t788s2759): shared 24h re-buy block across Wide Dip, Hot Dip and Quick Flip.
SHARED_REBUY_S = 86400
SHARED_REBUY_KINDS = A_KINDS


def shared_rebuy_event(db, mint) -> tuple | None:
    """(ts, a_kind) of the latest LIVE fill or close on this mint across f/hd/qf, else None.
    Refused, failed, and paper rows do not count. An open fill counts (the clock starts at the buy;
    a later close moves it forward)."""
    rows = db.rows(
        "SELECT a_kind, filled_at, closed_at FROM gmgn_orders "
        "WHERE mint=? AND mode='LIVE' AND a_kind IN ('f','hd','qf','yc','yca','cpy') AND status NOT IN ('refused','failed')",
        (mint,))
    best = None
    for r in rows:
        for k in ("closed_at", "filled_at"):
            if r[k] is not None:
                ts = float(r[k])
                if best is None or ts > best[0]:
                    best = (ts, r["a_kind"])
    return best


def shared_rebuy_left(db, mint, now, window_s=SHARED_REBUY_S) -> float:
    ev = shared_rebuy_event(db, mint)
    if ev is None:
        return 0.0
    return max(0.0, float(window_s) - (float(now) - ev[0]))


def shared_rebuy_blocked(db, mint, now, window_s=SHARED_REBUY_S) -> str | None:
    """Reason this mint cannot be bought by f/hd/qf, or None if the shared block is clear."""
    ev = shared_rebuy_event(db, mint)
    if ev is None:
        return None
    ts, kind = ev
    if float(now) - ts >= float(window_s):
        return None
    label = INSTS.get(kind, F).label
    return f"already traded by {label} in the last 24h"


class View:
    """Settings seen by one engine: 'f.<x>' reads '<prefix>.<x>' (Hot Dip reads hd.*). Everything else passes through."""
    def __init__(self, s, sp):
        self._s, self._sp = s, sp

    MOM_OWN = {"f.enabled": "momentum.live", "f.trade_usd": "momentum.usd", "f.max_loss_usd": "momentum.daily_loss"}   # DECISION 198

    def _k(self, k):
        if self._sp == "momentum." and k in self.MOM_OWN:
            return self.MOM_OWN[k]
        return self._sp + k[2:] if isinstance(k, str) and k.startswith("f.") else k

    def __getitem__(self, k):
        return self._s[self._k(k)]

    def __contains__(self, k):
        return self._k(k) in self._s

    def get(self, k, d=None):
        try:
            return self[k]
        except KeyError:
            return d

    def __getattr__(self, n):
        return getattr(self._s, n)


def sv(s, inst=None):
    i = inst_of(inst)
    if i.key == "f" or isinstance(s, View):
        return s
    return View(s, i.sp)


def atr30(bars, i) -> float | None:
    """DECISION 129 (sf2.py 'atr'): mean of (high-low)/close over the 30 bars before bar i, in %."""
    w = [x for x in bars[max(0, i - 30):i] if x[4] > 0]
    return 100.0 * sum((x[2] - x[3]) / x[4] for x in w) / len(w) if w else None


def liq_of(coin, mc, P) -> float:
    """Liquidity the gate uses: DexScreener's pool liquidity when f.liq_source is 'dex' and it is known
    (including $0 — a drained pool is not missing data), else the estimate.
    A known DexScreener $0 also wins on the estimate source so both Wide Dip and Hot Dip fail the liq gate
    (DECISION 153, owner t854u). Only a truly absent/None value falls back."""
    dex = coin.get("dex_liq")
    if dex is not None:
        dex = float(dex)
        if P.get("liq_src") == "dex" or dex <= 0:
            return dex
    return liq_est(coin.get("liq0"), coin.get("mc_from"), mc)


def num(v):
    try:
        v = float(v)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def params(s) -> dict:
    """fss_bt.E_DEF with the wr_steady overrides, from f.* settings."""
    return dict(mc_lo=float(s["f.min_mc_usd"]), mc_hi=float(s["f.max_mc_usd"]), liq_min=float(s["f.min_liq_usd"]),
                liq_mc=0.0, top10_max=float(s["f.max_top10_pct"]), bp_max=float(s["f.max_bundle_pct"]),
                age_min=float(s["f.min_age_min"]), age_max=10 ** 9, valid_rise=float(s["f.rise_pct"]),
                valid_win=int(s["f.rise_win_min"]), pull=float(s["f.pull_pct"]), brk_win=int(s["f.brk_win_min"]),
                vol_x=float(s["f.vol_x"]), buy_share=float(s["f.buy_share"]), cooldown=float(s["f.cooldown_s"]),
                cd_after_loss=bool(s["f.cooldown_after_loss_only"]),
                atr_min=float(s["f.min_atr_pct"] or 0), liq_src=str(s["f.liq_source"] or "est"))


def clean_bars(raw) -> list:
    """fss_bt data hygiene: ascending [ts, o, h, l, c, v]; drop non-positive closes, one-bar >5x upward glitches,
    clamp >3x spike wicks."""
    bars = []
    for b in sorted((list(map(float, x[:6])) for x in raw or [] if len(x) >= 6), key=lambda x: x[0]):
        if not b[4] or b[4] <= 0:
            continue
        if bars:
            pc = bars[-1][4]
            if b[4] > 5 * pc or b[1] > 5 * pc:
                continue
            if b[2] > 3 * max(b[1], b[4], pc):
                b[2] = max(b[1], b[4])
        bars.append(b)
    return bars


def liq_est(liq0, mc_from, mc) -> float:
    """fss_bt.liq_est: constant-product, liquidity ~ sqrt(price), anchored on liquidity at scan and mc at the surge."""
    if liq0 and liq0 > 1000 and mc_from:
        return liq0 * math.sqrt(max(mc, 1) / max(mc_from, 1))
    return 12000 * math.sqrt(max(mc, 1) / 69000)


def signal_at(bars, i, P, coin, last_signal=-1e18) -> tuple[dict | None, str]:
    """fss_bt.signals() for one bar index i (the bar that just closed). coin: k_mc, born, liq0, mc_from, top10, bp.
    -> (signal dict, '') or (None, why)."""
    b = bars
    if i < P["brk_win"] + 5 or i >= len(b):
        return None, "history"
    ts = b[i][0]; tclose = ts + 60
    if tclose - last_signal < P["cooldown"]:
        return None, "cooldown"
    age = (tclose - coin["born"]) / 60
    if age < P["age_min"] or age > P["age_max"]:
        return None, f"age {age:.0f}m"
    px = b[i][4]; mc = px * coin["k_mc"]
    if not (P["mc_lo"] <= mc <= P["mc_hi"]):
        return None, f"mc ${mc:,.0f}"
    lq = liq_of(coin, mc, P)
    if lq < P["liq_min"] or lq / mc < P["liq_mc"]:
        return None, f"liq est ${lq:,.0f}"
    if coin.get("top10") is not None and coin["top10"] >= P["top10_max"]:
        return None, f"top10 {coin['top10']:.0f}%"
    if coin.get("bp") is not None and coin["bp"] > P["bp_max"]:
        return None, f"bundles {coin['bp']:.0f}%"
    win = [x for x in b[:i] if x[0] >= ts - P["valid_win"] * 60]
    if len(win) < 5:
        return None, "rise window"
    lo = min(x[3] for x in win)
    if px < lo * (1 + P["valid_rise"] / 100):
        return None, f"rise {100 * (px / lo - 1):.0f}%"
    prior = [x for x in b[:i] if x[0] >= ts - P["brk_win"] * 60]
    if len(prior) < 4:
        return None, "breakout window"
    hi = max(x[2] for x in prior); hi_idx = max(range(len(prior)), key=lambda j: prior[j][2])
    low_after = min(x[3] for x in prior[hi_idx:]) if hi_idx < len(prior) else hi
    if low_after > hi * (1 - P["pull"] / 100):
        return None, f"pullback {100 * (1 - low_after / hi):.1f}%"
    if not (b[i][4] > hi and b[i][4] > b[i][1]):
        return None, "no green close above high"
    avgv = sum(x[5] for x in prior) / len(prior)
    if b[i][5] < P["vol_x"] * avgv:
        return None, f"volume {b[i][5] / avgv if avgv else 0:.1f}x"
    last5 = b[max(0, i - 4): i + 1]
    upv = sum(x[5] for x in last5 if x[4] >= x[1]); tv = sum(x[5] for x in last5) or 1
    if upv / tv < P["buy_share"]:
        return None, f"up share {upv / tv:.2f}"
    atr = atr30(b, i)
    if P.get("atr_min", 0) > 0 and (atr is None or atr < P["atr_min"]):      # DECISION 129: Hot Dip skips calm coins
        return None, f"atr {atr or 0:.1f}%"
    return dict(bar_ts=ts, tclose=tclose, px=px, mc=mc, liq=lq, age=age, rise=100 * (px / lo - 1),
                pull=100 * (1 - low_after / hi), hi=hi, volx=(b[i][5] / avgv if avgv else None), up=upv / tv, atr=atr), ""


def features(bars, i, P, coin) -> dict:
    """Every entry feature for bar i, without gating (logged to strat_f_evals so live data can tune the rules)."""
    b = bars; ts = b[i][0]; px = b[i][4]
    mc = px * (coin.get("k_mc") or 0)
    out = {"bar_ts": ts, "px": px, "mc": mc, "liq": liq_of(coin, mc, P) if mc else None, "atr": atr30(b, i),
           "age": (ts + 60 - coin["born"]) / 60, "rise": None, "pull": None, "above": None, "green": int(b[i][4] > b[i][1]),
           "volx": None, "up": None}
    win = [x for x in b[:i] if x[0] >= ts - P["valid_win"] * 60]
    if win:
        out["rise"] = 100 * (px / min(x[3] for x in win) - 1)
    prior = [x for x in b[:i] if x[0] >= ts - P["brk_win"] * 60]
    if prior:
        hi = max(x[2] for x in prior); hi_idx = max(range(len(prior)), key=lambda j: prior[j][2])
        out["pull"] = 100 * (1 - min(x[3] for x in prior[hi_idx:]) / hi)
        out["above"] = 100 * (px / hi - 1)
        avgv = sum(x[5] for x in prior) / len(prior)
        out["volx"] = b[i][5] / avgv if avgv else None
    last5 = b[max(0, i - 4): i + 1]
    tv = sum(x[5] for x in last5)
    out["up"] = (sum(x[5] for x in last5 if x[4] >= x[1]) / tv) if tv else None
    return out


def live_feat(feat, now, stale_s=FEAT_STALE_S) -> dict:
    """Candle features for the app checklist. A last bar that closed more than stale_s ago (a drained pool
    with no new 1m candles) must not look like a current setup. Buy/skip still uses signal_at on freshly
    fetched bars, not this. Missing bar_ts is treated as live so older callers keep working."""
    feat = feat or {}
    ts = feat.get("bar_ts")
    if ts is None:
        return feat
    try:
        closed = float(ts) + 60.0
    except (TypeError, ValueError):
        return feat
    if now - closed > stale_s:
        return {}
    return feat


def why_text(why, P) -> str:
    """Plain-English reason for the app's scanner feed (the raw reason stays in strat_f_evals.why)."""
    w = why or ""
    if w in ("history", "rise window", "breakout window"):
        return "not enough 1-minute candles yet"
    if w.startswith("rise "):
        return f"up {w[5:]} from the {P['valid_win']}m low (needs {P['valid_rise']:g}%)"
    if w.startswith("pullback "):
        return f"pulled back {w[9:]} from the {P['brk_win']}m high (needs {P['pull']:g}%)"
    if w == "no green close above high":
        return f"no green close above the {P['brk_win']}m high yet"
    if w.startswith("volume "):
        return f"breakout volume {w[7:]} (needs {P['vol_x']:g}x)"
    if w.startswith("up share "):
        return f"up-candle volume share {w[9:]} (needs {P['buy_share']:g})"
    if w.startswith("liq est "):
        return f"est. liquidity {w[8:]} under ${P['liq_min']/1e3:g}K"
    if w == "cooldown":
        hours = P["cooldown"] / 3600
        unit = f"{hours:g} h" if hours >= 1 and abs(hours - round(hours)) < 1e-9 else f"{P['cooldown']/60:g} m"
        return f"{unit} cooldown after a losing exit" if P.get("cd_after_loss") else f"{unit} cooldown after a signal"
    if w.startswith("atr "):
        return f"too calm: 1-minute range averages {w[4:]} over 30 min (needs {P.get('atr_min', 0):g}%)"
    return w


def state_of(why) -> str:
    """Scanner-feed state for a coin from the last check's reason."""
    w = why or ""
    if w in ("history", "rise window", "breakout window"):
        return "watching"
    if w.startswith(("pullback",)):
        return "waiting for pullback"
    if w.startswith(("no green close", "volume", "up share")):
        return "waiting for breakout"
    if w.startswith("rise"):
        return "waiting for rise"
    if w.startswith("cooldown"):
        return "cooldown"
    if w.startswith("atr "):
        return "too calm"
    return "skipped"


# ---------------- exits (GmgnTrader.trail_once, gmgn_orders a_kind='f')
def fill_ts(o) -> float:
    return float(o.get("filled_at") or o.get("ts") or 0)


def exit_check(s, o, price, now, st: dict) -> str | None:
    """est_bt.run() exit order for one price tick. st is per-order memory {under, tp_seen}.
    -> 'stop' | 'tp' | 'maxhold' | None. Entry = the on-chain cost basis (fees included), like the backtest basis."""
    e = num(o.get("entry_price"))
    if not e or price is None:
        return None
    arm, tr = trail_cfg(s, o)             # DECISION 152: Quick Flip trailing take-profit (0, 0 = off)
    ret = price / e - 1
    if ret <= -float(s["f.stop_pct"]) / 100:
        st["under"] = st.get("under") or now
    else:
        st["under"] = None
    if st.get("under") is not None and now - st["under"] >= float(s["f.stop_confirm_s"]):
        return "stop"
    if arm > 0:                           # DECISION 152: no fixed +tp_pct sale; the live-price trail replaces it (see qf_trail.py)
        if trail_check(e, price, arm, tr, st):
            return "trail"
    elif no_tp(s):
        pass
    elif ret >= float(s["f.tp_pct"]) / 100:
        st["tp_seen"] = st.get("tp_seen") or now
        if now - st["tp_seen"] >= float(s["f.tp_backup_s"]):
            return "tp"                       # GMGN's resting take-profit hasn't filled: the desk sells
    else:
        st["tp_seen"] = None
    if now - fill_ts(o) >= float(s["f.max_hold_min"]) * 60:
        band = hold_band_pct(s)
        if band <= 0:
            return "maxhold"
        # DECISION 149 (owner t831u-t833u): at the max hold a trade between -band% and break-even (after fees) keeps holding; it
        # sells the first tick it is in profit after fees, or the first tick it is worse than -band% after fees.
        net = net_ret_after_fees(s, o, price)
        if net is None or net >= 0 or net <= -band / 100:
            return "maxhold"
        return None
    return None


def hold_band_pct(s) -> float:
    try:
        return max(0.0, float(s["f.time_exit_hold_band_pct"]))
    except (KeyError, TypeError, ValueError):
        return 0.0                              # Wide Dip / Hot Dip have no such setting: old behavior


def net_ret_after_fees(s, o, price):
    """Estimated net return of selling now vs the cost of buying: GMGN fee_pct each side plus the priority/tip lamports each swap."""
    e, lam = num(o.get("entry_price")), num(o.get("lamports"))
    if not e or not lam or price is None:
        return None
    from agents.gmgn_trader import fee_lamports
    f, fl = float(s["gmgn.fee_pct"]) / 100.0, float(fee_lamports(s))
    cost = lam * (1 + f) + fl
    value = lam * (price / e) * (1 - f) - fl
    return value / cost - 1


def gmgn_tp_scale(s, lamports) -> float:
    """GMGN's profit_stop price_scale is a gain over GMGN's own fill price. The desk's +f.tp_pct is over the cost
    basis (1% GMGN fee + priority/tip on top, as in the backtest), so the resting order sits at the same price."""
    from agents.gmgn_trader import fee_lamports
    over = float(s["gmgn.fee_pct"]) / 100 + (fee_lamports(s) / lamports if lamports else 0.0)
    return round(((1 + float(s["f.tp_pct"]) / 100) * (1 + over) - 1) * 100, 1)


def no_tp(s) -> bool:
    """DECISION 170: Copy A7NPQ has no take-profit (it sells when the copied wallet sells)."""
    try:
        return bool(s["f.no_tp"])
    except KeyError:
        return False


def conditions(s, lamports) -> list[dict]:
    back = {"order_type": "loss_stop", "side": "sell", "price_scale": f"{float(s['f.backstop_pct']):g}", "sell_ratio": "100"}
    if no_tp(s):
        return [back]
    if trail_cfg(s)[0] > 0:                   # DECISION 152: no resting take-profit; it would sell at +tp_pct before the trail arms
        return [back]
    return [{"order_type": "profit_stop", "side": "sell", "price_scale": f"{gmgn_tp_scale(s, lamports):g}", "sell_ratio": "100"}, back]


def exits_text(s) -> str:
    if no_tp(s) and trail_cfg(s)[0] <= 0:
        return (f"sells when the copied wallet sells · stop -{float(s['f.stop_pct']):g}% after {int(float(s['f.stop_confirm_s']))}s below · "
                f"GMGN backstop -{float(s['f.backstop_pct']):g}% · max hold {float(s['f.max_hold_min']):g} min")
    arm, tr = trail_cfg(s)
    if arm > 0:
        return (f"trailing take-profit: arms at +{arm:g}%, sells {tr:g}% under the peak (never under +{arm:g}%, desk-side) · "
                f"GMGN backstop -{float(s['f.backstop_pct']):g}% · max hold {float(s['f.max_hold_min']):g} min")
    return (f"sell 100% at +{float(s['f.tp_pct']):g}% (resting GMGN take-profit) · stop -{float(s['f.stop_pct']):g}% "
            f"after {int(float(s['f.stop_confirm_s']))}s below · GMGN backstop -{float(s['f.backstop_pct']):g}% · "
            f"max hold {float(s['f.max_hold_min']):g} min")


CPY_RESET_SINCE, CPY_RESET_NIGHT = "cpy_kill_reset_since", "cpy_kill_reset_night"


def cpy_reset_since(c) -> float:
    """DECISION 189 (owner t1049u): a tonight-only reset of the copy daily loss counter. Meta cpy_kill_reset_since (unix ts) counts
    only while cpy_kill_reset_night is the current 8 AM CT night; at the next 8 AM reset the normal daily kill starts fresh.
    Trade rows and the cap cpy.max_loss_usd are not touched."""
    try:
        if c.db.meta(CPY_RESET_NIGHT) != c.night:
            return 0.0
        return float(c.db.meta(CPY_RESET_SINCE) or 0)
    except Exception:
        return 0.0


# ---------------- daily kill (8 AM-8 AM CT, the desk night)
def limit(s) -> float:
    try:
        return max(0.0, float(s["f.max_loss_usd"] or 0))
    except Exception:
        return 0.0


def _meta_dict(db, key):
    v = db.meta(key)
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return None
    return v if isinstance(v, dict) else None


def counted(c, inst=None) -> dict:
    I = inst_of(inst)
    r = c.db.one("SELECT started_at FROM nights WHERE id=?", (c.night,))
    since = float((r or {}).get("started_at") or 0)
    if I.key == "cpy":                                   # DECISION 189 (owner t1049u): tonight-only owner reset of the copy daily kill
        since = max(since, cpy_reset_since(c))
    rows = c.db.rows(f"SELECT pnl_usd FROM gmgn_orders WHERE {I.kill_sql} AND night=? AND closed_at>=?", (c.night, since))
    return {"net": round(sum(float(x["pnl_usd"] or 0) for x in rows), 2), "closed": len(rows), "since": since}


def tripped(c, inst=None) -> dict | None:
    I = inst_of(inst)
    t = _meta_dict(c.db, I.tripped)
    if t and t.get("night") != c.night:
        c.db.set_meta(I.last, t)
        c.db.set_meta(I.tripped, None)
        return None
    return t


def cpy_total(c) -> float:
    r = c.db.one("SELECT COALESCE(SUM(pnl_usd),0) p FROM gmgn_orders WHERE a_kind='cpy' AND mode='LIVE' AND status='closed' AND closed_at IS NOT NULL")
    return round(float(r["p"] or 0), 2)


def cpy_total_block(c) -> str | None:
    try:
        lim = float(c.s["cpy.max_total_loss_usd"] or 0)
    except (KeyError, TypeError, ValueError):
        return None
    if lim > 0 and cpy_total(c) <= -lim + 1e-9:
        return f"Copy A7NPQ total loss limit hit (${cpy_total(c):+,.2f} all-time, cap -${lim:,.0f}): off until the owner re-enables it"
    return None


def buy_block(c, inst=None) -> str | None:
    I = inst_of(inst)
    if I.key == "qf":                          # DECISION 138: Quick Flip's loss stop (realized, until re-enabled), not a daily kill
        import quick_flip
        return quick_flip.buy_block(c)
    if I.key == "cpy":                         # DECISION 170 / t945u: all-time realized loss cap, before the daily one
        why = cpy_total_block(c)
        if why:
            return why
    lim = limit(sv(c.s, I))
    if lim <= 0:
        return None
    t = tripped(c, I)
    if t:
        return f"{I.label} is off for the day: lost ${-float(t.get('net', 0)):,.2f} of its ${lim:,.0f} daily limit (resets 8 AM CT)"
    n = counted(c, I)["net"]
    if n <= -lim:
        return f"{I.label} hit its ${lim:,.0f} daily loss limit (${n:+,.2f})"
    return None


def kill_note(c, inst=None) -> str:
    I = inst_of(inst)
    lim = limit(sv(c.s, I))
    if lim <= 0:
        return f"{I.key}kill=off"
    t = tripped(c, I)
    if t:
        return f"{I.key}kill=TRIPPED ${float(t.get('net', 0)):+,.2f}/-${lim:g} (off until 8 AM CT)"
    k = counted(c, I)
    return f"{I.key}kill=armed -${lim:g} net=${k['net']:+,.2f} closed={k['closed']}"


async def kill_check(c, push=None, inst=None) -> str | None:
    I = inst_of(inst)
    lim = limit(sv(c.s, I))
    if lim <= 0 or tripped(c, I):
        return None
    k = counted(c, I)
    if k["net"] > -lim:
        return None
    c.db.set_meta(I.tripped, {"night": c.night, "net": k["net"], "at": iso(c.clock()), "closed": k["closed"]})
    others = ("Hot Dip, A2.0 and B2.0" if I.key == "f" else "Wide Dip and Hot Dip" if I.key == "yc"
              else "Young Coin, Wide Dip and Hot Dip" if I.key in ("yca", "cpy")
              else "Strat A/B, Copy and every other strategy" if I.key == "momentum"
              else "Wide Dip, A2.0 and B2.0")   # (Quick Flip has its own loss stop)
    head = f"{I.label}: daily loss limit hit" if I.key in ("yca", "cpy", "momentum") else f"Desk: {I.label} kill hit"   # DECISION 167: headline starts with the strategy
    text = (f"{head}\n"
            f"{I.label} lost ${-k['net']:,.2f} today (limit ${lim:,.0f}, realized on-chain over {k['closed']} trade(s)). "
            f"No new {I.label} buys until the 8 AM CT reset. Open positions keep their take-profit, stop, GMGN backstop "
            f"and max hold. {others} are not affected.")
    if push is not None:
        try:
            await push(text)
        except Exception:
            pass
    return text


def _tiers(s) -> str:
    from agents.gmgn_trader import f_liq_text, f_liq_tiers, f_tiers, f_liq_pct, f_liq_size_text, tiers_text
    if f_liq_pct(s) > 0:
        return f_liq_size_text(s, s["f.min_trade_usd"])
    t = f_liq_tiers(s)
    if len(t) == 1 and t[0][0] == 0:          # leftover flat ladder (Hot Dip before DECISION 133)
        return tiers_text(f_tiers(s), s["f.min_trade_usd"])
    return f_liq_text(s, s["f.min_trade_usd"])



def loss_exit(o) -> bool:
    """True when a closed trade should start the per-coin cooldown (DECISION 136).
    Any close with negative realized P&L counts; if P&L is missing, stop / backstop / floor / rug do too.
    A take-profit or other profitable close does not."""
    pnl = num(o.get("pnl_usd"))
    if pnl is not None:
        return pnl < 0
    er = (o.get("exit_reason") or "").lower()
    if "take profit" in er or er in ("tp", "trail", "desk trail"):
        return False
    return any(k in er for k in ("stop", "backstop", "floor", "honeypot", "rug"))


# ---------------- the watcher
class StratF:
    name = "strat_f"

    def __init__(self, ctx, log_files=True, clock=None, inst=None, share=None):
        """inst: F (Wide Dip, default) or HD (Hot Dip). share: another engine whose GeckoTerminal rate gate and candle
        cache this one uses (DECISION 129: both engines together stay inside f.gecko_rpm and fetch a pool once a minute)."""
        self.c = ctx
        self.I = inst_of(inst)
        self.name = self.I.hb if self.I.key != "f" else "strat_f"
        self.log = make_logger(self.I.hb if self.I.key != "f" else "strat_f", log_files)
        ctx.db.c.executescript(self.I.schema())
        self.last_note = ""
        self.watch: dict = {}            # mint -> coin dict
        self.last_eval: dict = {}        # mint -> last evaluated bar ts
        self.last_sig: dict = {}         # mint -> last signal close time (cooldown when flag is off)
        self.last_exit: dict = {}        # mint -> (closed_at, is_loss); DECISION 136
        self.near = 0
        self.fetched = 0
        self.gecko_stamps: list = []
        self.gecko_429 = 0
        self.early: dict = {}            # mint -> {bar_ts, fired, confirmed}: buys fired at the close (DECISION 127)
        self.last_lag = ""
        self._tick_t0 = 0.0
        self._tick_min = -1
        self._bg: set = set()
        self.last_gecko_err = ""
        self._sleep = asyncio.sleep
        self._wall = clock or time.time
        self.first_signals: list = []
        self.ws_rows: dict = {}          # (mint, bar_ts) -> strat_*_ws row id (Gecko's verdict is added when it decides the bar)
        self.ws_n = {"eval": 0, "fired": 0, "shadow": 0, "no": 0, "fallback": 0, "confirm_timeout": 0, "confirmed": 0}
        self._sync_last_exit()
        self.ws_last = ""
        self.shared = None                                    # set only while two engines share (a lone engine fetches as before)
        if share is not None:
            share.shared = share.shared or {"bars": {}, "inflight": {}}
            self.shared = share.shared
            self.gecko_stamps = share.gecko_stamps            # the same list object: one rate gate for both engines

    @property
    def s(self):
        return sv(self.c.s, self.I)

    def _log(self, *parts):
        self.log.info("\t".join([iso()] + [str(p) for p in parts]))

    def enabled(self) -> bool:
        return bool(self.s["f.enabled"])

    def opens(self):
        from agents.gmgn_trader import ACTIVE
        ph = ",".join("?" * len(ACTIVE))
        return self.c.db.rows(f"SELECT * FROM gmgn_orders WHERE a_kind='{self.I.a_kind}' AND mode='LIVE' AND status IN ({ph}) ORDER BY id", ACTIVE)

    def hb_note(self) -> str:
        n = len(self.opens())
        state = (f"on {self.s['f.mode']}" if self.enabled() else "off (no new buys)")
        return (f"{self.I.label} {state} open={n}/{int(self.s['f.max_open'])} tiers={_tiers(self.s)} {kill_note(self.c, self.I)} "
                f"watch={len(self.watch)} near={self.near} tp=+{float(self.s['f.tp_pct']):g}%(gmgn) "
                f"stop=-{float(self.s['f.stop_pct']):g}%@{int(float(self.s['f.stop_confirm_s']))}s "
                f"backstop=-{float(self.s['f.backstop_pct']):g}% hold={float(self.s['f.max_hold_min']):g}m"
                + f" slip<={float(self.s['f.max_entry_slip_pct']):g}%(swap {float(self.s['f.swap_slippage_pct']):g}%)"
                + f" prearm={'on' if self.s['f.prearm'] else 'off'}" + (f" {self.last_lag}" if self.last_lag else "")
                + self._gate_note()
                + self._ws_note()
                + f" candles={self.fetched} g429={self.gecko_429}"
                + (f" gecko_err={self.last_gecko_err[:40]}" if self.last_gecko_err else ""))

    def ws_mode(self) -> str:
        return str(self.s.get("f.ws_detect") or "off")

    def _ws_note(self) -> str:
        m = self.ws_mode()
        if m == "off":
            return " ws=off"
        n = self.ws_n
        return (f" ws={m} ws_eval={n['eval']} fired={n['fired']} shadow={n['shadow']} no={n['no']} fb={n['fallback']} "
                f"confirm={n['confirmed']}/{n['confirm_timeout']}to" + (f" last={self.ws_last}" if self.ws_last else ""))

    def bg(self, coro):
        """Fire-and-forget (a Telegram send must never sit between a signal and the swap)."""
        f = asyncio.ensure_future(coro)
        self._bg.add(f)
        f.add_done_callback(self._bg.discard)

    def _gate_note(self) -> str:
        """DECISION 129: the entry floors differ per engine, so the heartbeat says which ones this engine uses."""
        P = params(self.s)
        out = f" mc>=${P['mc_lo']/1e3:g}k liq>=${P['liq_min']/1e3:g}k({P['liq_src']})"
        return out + (f" atr>={P['atr_min']:g}%" if P["atr_min"] > 0 else "")

    async def push(self, text, mint=None, kind=None):
        try:
            await self.c.notifier.push(text, None, kind=kind or self.I.kind, mint=mint)
        except Exception as e:
            self.c.error(self.name, "push", str(e)[:200])

    # ---- watch list from the surge feed
    def refresh_watch(self, now):
        horizon = now - float(self.s["f.watch_h"]) * 3600
        rows = self.c.db.rows("SELECT s.mint, s.ts, s.mc_from, s.mc_to FROM surges s JOIN (SELECT mint, MIN(ts) t FROM surges "
                              "GROUP BY mint) f ON f.mint=s.mint AND f.t=s.ts WHERE s.ts>=?", (horizon,))
        keep = {}
        for r in rows:
            m = r["mint"]
            co = self.c.db.one("SELECT name, symbol, pool, migrated_at, first_seen, liq_at_scan, top10 FROM coins WHERE mint=?", (m,)) or {}
            old = self.watch.get(m) or {}
            born = min([x for x in (co.get("migrated_at"), co.get("first_seen")) if x] or [r["ts"]])
            bp = old.get("bp")
            if "bp" not in old:
                try:
                    a = self.c.db.one("SELECT json FROM audits WHERE mint=? ORDER BY ts DESC LIMIT 1", (m,))
                    bp = num((json.loads(a["json"]) or {}).get("bundle_pct")) if a and a.get("json") else None
                except Exception:
                    bp = None
            keep[m] = {**old, "mint": m, "name": co.get("name") or old.get("name") or m[:6], "symbol": co.get("symbol"),
                       "pool": co.get("pool") or old.get("pool"), "surge_ts": r["ts"], "mc_from": num(r["mc_from"]),
                       "mc_to": num(r["mc_to"]), "liq0": num(co.get("liq_at_scan")), "top10": num(co.get("top10")),
                       "bp": bp, "born": born}
        for m in list(self.last_eval):
            if m not in keep:
                self.last_eval.pop(m, None)
        if keep:                                             # cooldown survives a restart: last signal close per mint
            ph = ",".join("?" * len(keep))
            for r in self.c.db.rows(f"SELECT mint, MAX(bar_ts) b FROM {self.I.tbl}_signals WHERE mint IN ({ph}) GROUP BY mint", tuple(keep)):
                if r["b"] is not None:
                    self.last_sig[r["mint"]] = max(self.last_sig.get(r["mint"], -1e18), float(r["b"]) + 60)
        self.watch = keep
        return keep

    def _near(self, c) -> bool:
        """Cheap pre-filter on the DexScreener market cap before spending a GeckoTerminal call."""
        P = params(self.s)
        mc = c.get("dex_mc")
        if not mc or not c.get("pool"):
            return False
        if not (0.7 * P["mc_lo"] <= mc <= 1.3 * P["mc_hi"]):
            return False
        if liq_of(c, mc, P) < 0.7 * P["liq_min"]:
            return False
        if c.get("top10") is not None and c["top10"] >= P["top10_max"]:
            return False
        if c.get("bp") is not None and c["bp"] > P["bp_max"]:
            return False
        if self._entry_blocked(c["mint"], self.c.clock()):
            return False
        return True

    def _held(self, mint) -> bool:
        return bool(self.c.db.one(f"SELECT id FROM gmgn_orders WHERE mint=? AND a_kind='{self.I.a_kind}' AND status IN ('submitting','pending','open','exiting')", (mint,)))

    def _sync_last_exit(self):
        """Each mint's latest closed trade for this engine, so cooldown-after-loss survives a restart."""
        rows = self.c.db.rows(
            "SELECT mint, closed_at, pnl_usd, exit_reason FROM gmgn_orders "
            "WHERE a_kind=? AND status='closed' AND closed_at IS NOT NULL ORDER BY closed_at",
            (self.I.a_kind,))
        for r in rows:
            self.last_exit[r["mint"]] = (float(r["closed_at"]), loss_exit(r))

    def _cd_anchor(self, mint):
        """Timestamp the per-coin cooldown is measured from, or None if the coin is not in cooldown."""
        if self.s.get("f.cooldown_after_loss_only"):
            ev = self.last_exit.get(mint)
            return ev[0] if ev and ev[1] else None
        t = self.last_sig.get(mint)
        return None if t is None or t <= -1e17 else float(t)

    def _cd_blocked(self, mint, now) -> bool:
        a = self._cd_anchor(mint)
        return bool(a is not None and now - a < float(self.s["f.cooldown_s"]))

    def _cd_left(self, mint, now) -> float:
        a = self._cd_anchor(mint)
        if a is None:
            return 0.0
        return max(0.0, float(self.s["f.cooldown_s"]) - (now - a))

    def _entry_blocked(self, mint, now) -> bool:
        """Per-engine cooldown or the DECISION 143 shared 24h re-buy block."""
        return self._cd_blocked(mint, now) or bool(shared_rebuy_blocked(self.c.db, mint, now))

    def _entry_left(self, mint, now) -> float:
        return max(self._cd_left(mint, now), shared_rebuy_left(self.c.db, mint, now))


    def _far_why(self, c) -> str:
        P = params(self.s); mc = c.get("dex_mc")
        if not c.get("pool"):
            return "no pool"
        if not mc:
            return "no DexScreener price"
        if mc < 0.7 * P["mc_lo"]:
            return f"mc ${mc/1e3:,.0f}K under ${P['mc_lo']/1e6:g}M"
        if mc > 1.3 * P["mc_hi"]:
            return f"mc over ${P['mc_hi']/1e6:g}M"
        if c.get("top10") is not None and c["top10"] >= P["top10_max"]:
            return f"top10 {c['top10']:.0f}%"
        if c.get("bp") is not None and c["bp"] > P["bp_max"]:
            return f"bundles {c['bp']:.0f}%"
        why = shared_rebuy_blocked(self.c.db, c["mint"], self.c.clock())
        if why:
            return why
        if self._cd_blocked(c["mint"], self.c.clock()):
            return "cooldown after a losing exit" if P.get("cd_after_loss") else "cooldown after a signal"
        return f"{'liq' if (P['liq_src'] == 'dex' and c.get('dex_liq') is not None) or (c.get('dex_liq') is not None and float(c.get('dex_liq')) <= 0) else 'est. liq'} ${liq_of(c, mc, P)/1e3:,.0f}K under ${P['liq_min']/1e3:g}K"

    def _cur_of(self, c, now, P) -> dict:
        """Current numbers for the app checklist: last Gecko features, else a DexScreener preview."""
        raw = c.get("feat") or {}
        feat = live_feat(raw, now)
        stale = bool(raw) and feat is not raw and not feat
        prev = hist_preview(c, now, P)

        def pick(key):
            v = feat.get(key)
            return v if v is not None else prev.get(key)

        mc = c.get("dex_mc") if c.get("dex_mc") is not None else feat.get("mc")
        liq = liq_of(c, mc, P) if mc else feat.get("liq")       # DECISION 129: Hot Dip shows DexScreener liquidity
        left = self._entry_left(c["mint"], now)
        atr = (feat.get("atr") if feat.get("atr") is not None else c.get("atr")) if P.get("atr_min") else None   # ATR row: Hot Dip only
        vol_text = "no new 1m candles" if stale else None
        blk, rt = None, None
        try:
            import buy_guard as _bg                              # DECISION 155
            blk = _bg.block_reason(self.c.db, self.c.s, c["mint"], pair=c.get("pair"))
            rt = _bg.recall(c["mint"], now)
        except Exception:
            blk, rt = None, None
        na = None
        try:
            na = self.near_ath_view(c, now) if self.I.key in ATH_GATED else None   # DECISION 157: cache only, never a network call here
        except Exception:
            na = None
        out = {"mc": mc, "liq": liq, "top10": c.get("top10"), "bp": c.get("bp"),
               "rise": pick("rise"), "pull": pick("pull"), "above": pick("above"),
               "green": feat.get("green"), "volx": feat.get("volx"), "up": feat.get("up"),
               "atr": atr, "coolLeftS": left if left > 0 else 0, "volText": vol_text,
               "blocked": blk, "roundTrip": rt}
        if self.I.key in ATH_GATED:
            out["nearAth"] = na                                      # DECISION 157: the row exists for Wide Dip / Hot Dip only
        return out

    def feed(self, now=None) -> list:
        """App scanner feed: every coin watched, state + reason, mc, liq, time watched,
        plus a buy-checklist (live settings, current numbers, pass/fail) for the app chart."""
        now = now or self.c.clock()
        P = dict(params(self.s))
        ru = rules_of(self.s)
        if ru.get("atrMin") is not None:
            P["atr_min"] = ru["atrMin"]
        if not P.get("atr_min"):                              # DECISION 129: no ATR gate (Wide Dip) = no ATR row
            P.pop("atr_min", None)
        try:
            import buy_guard as _bg                              # DECISION 155: thresholds for the blocklist / round-trip rows
            P["rt_min"] = _bg.min_roundtrip_pct(self.c.s)
            P["block_need"] = _bg.blocklist_need_text(self.c.s)
        except Exception:
            pass
        if self.I.key in ATH_GATED:
            P["near_ath_pct"] = self._ath_pct()                   # DECISION 157
        desk = desk_gate(self.c, n_open=len(self.opens()), inst=self.I)
        out = []
        for c in self.watch.values():
            held = self._held(c["mint"])
            cur = self._cur_of(c, now, P)
            checks = buy_checks(cur, P, desk)
            summ = checks_summary(checks)
            out.append({"mint": c["mint"], "name": c.get("name"), "state": "bought" if held else (c.get("state") or "watching"),
                        "why": c.get("why"), "mc": c.get("dex_mc"), "liq": c["dex_liq"] if c.get("dex_liq") is not None else cur.get("liq"),
                        "liqEst": cur.get("liq"),
                        "watchedMin": round((now - c["surge_ts"]) / 60, 1), "leftMin": round(float(self.s["f.watch_h"]) * 60 - (now - c["surge_ts"]) / 60, 1),
                        "checks": checks, "passed": summ["passed"], "failed": summ["failed"], "ready": summ["ready"], "canBuy": summ["canBuy"]})
        rank = {"bought": 0, "signal": 1, "signal (paper)": 1, "waiting for breakout": 2, "waiting for pullback": 3,
                "waiting for rise": 4, "cooldown": 5, "skipped": 6, "watching": 7}
        out.sort(key=lambda x: (rank.get(x["state"], 8), -(x["mc"] or 0)))
        return out

    async def dex_pass(self):
        from agents.scanner import pick_pair, market_cap
        import fields
        mints = sorted(self.watch)
        if not mints:
            return
        pairs = await self.c.net.dex_tokens(mints)
        for m in mints:
            c = self.watch[m]
            pair = pick_pair(pairs, m)
            if not pair:
                c["dex_mc"] = None
                continue
            px = num(fields.get(pair, "priceUsd"))
            mc = market_cap(pair)
            c["dex_px"], c["dex_mc"] = px, mc
            c["k_mc"] = (mc / px) if (mc and px) else c.get("k_mc")
            c["dex_liq"] = num(fields.get(pair, "liquidity.usd"))
            c["txns"] = {k: (pair.get("txns") or {}).get(k) for k in ("m5", "h1")}
            c["pool"] = c.get("pool") or pair.get("pairAddress")
            c["pair"] = pair
            if px:
                h = c.setdefault("hist", [])
                h.append((self.c.clock(), px, px))
                cut = self.c.clock() - 75 * 60
                c["hist"] = [x for x in h if x[0] >= cut]

    def wants_bars(self, c, now) -> tuple[bool, str]:
        """Gecko budget saver: candles are fetched only when the price could be breaking out now.
        A signal needs the close above the 15m high and >= 15% over the 60m low, so a coin whose latest
        price (DexScreener + earlier Gecko closes/highs) is well under its 15m high or barely above its 60m low
        cannot signal this minute. Margins are wide (DexScreener lags 20-80 s)."""
        h = c.get("hist") or []
        if not c.get("bars_seen") or len(h) < 2:
            return True, "first candles"
        px = h[-1][1]
        hi15 = max(x[2] for x in h if x[0] >= now - 16 * 60)
        lo60 = min(x[1] for x in h if x[0] >= now - 61 * 60)
        if px < hi15 * (1 - PREFILTER_UNDER_HI):
            return False, f"price {100 * (1 - px / hi15):.0f}% under the 15m high"
        if lo60 and px < lo60 * (1 + PREFILTER_RISE):
            return False, f"up {100 * (px / lo60 - 1):.0f}% from the 60m low (needs 15%)"
        return True, ""

    async def _gecko_slot(self):
        rpm = int(self.s["f.gecko_rpm"])
        while True:
            now = self._wall()
            self.gecko_stamps[:] = [t for t in self.gecko_stamps if now - t < 60]
            gap = (now - self.gecko_stamps[-1]) if self.gecko_stamps else 1e9
            if len(self.gecko_stamps) < rpm and gap >= GECKO_GAP_S:
                break
            await self._sleep(max(GECKO_GAP_S - gap, 60 - (now - self.gecko_stamps[0]) + 0.05 if len(self.gecko_stamps) >= rpm else 0, 0.05))
        self.gecko_stamps.append(self._wall())

    async def gecko_bars(self, pool, bust=True, fresh=False) -> list:
        """DECISION 129: Wide Dip and Hot Dip share one fetch per pool: a fetch already in flight is awaited, and an answer
        fetched in this same minute less than SHARE_TTL_S ago is reused (both engines run their phases at the same seconds)."""
        sh = self.shared
        if sh is None:
            return await self._gecko_fetch(pool, bust)
        now = self._wall()
        hit = sh["bars"].get(pool)
        if hit and not fresh and int(hit[0] // 60) == int(now // 60) and now - hit[0] < SHARE_TTL_S:
            return [b[:] for b in hit[1]]
        fut = sh["inflight"].get(pool)
        if fut is not None and not fut.done() and not fresh:
            return [b[:] for b in await asyncio.shield(fut)]
        fut = asyncio.get_event_loop().create_future()
        sh["inflight"][pool] = fut
        try:
            bars = await self._gecko_fetch(pool, bust)
        except BaseException as e:
            if not fut.done():
                fut.set_exception(e)
                fut.exception()                               # retrieved: no "never retrieved" warning
            sh["inflight"].pop(pool, None)
            raise
        sh["bars"][pool] = (self._wall(), bars)
        if len(sh["bars"]) > 400:
            for k in sorted(sh["bars"], key=lambda k: sh["bars"][k][0])[:200]:
                sh["bars"].pop(k, None)
        fut.set_result(bars)
        sh["inflight"].pop(pool, None)
        return [b[:] for b in bars]

    async def _gecko_fetch(self, pool, bust=True) -> list:
        """bust: a changing query value. Cloudflare caches this endpoint (s-maxage=60), so a plain call can return candles
        up to a minute old and miss the bar that just closed (measured 12-02: age 52-55 s HITs).
        After the usual busted 429 retries still fail, one uncached (no bust) try can still get a CDN HIT
        and publish volume; it is not used to change the vol_x gate."""
        net = self.c.net

        async def once(use_bust):
            await self._gecko_slot()
            q = {"aggregate": 1, "limit": 100, "currency": "usd", "token": "base"}
            if use_bust:
                q["_"] = int(self._wall() * 1000)
            return await net._send(net.http.get(GECKO.format(pool=pool), params=q,
                                                headers={"Accept": "application/json"}, timeout=15), 17, "gecko ohlcv")

        r = None
        for k, back in enumerate(GECKO_429_BACKOFF + (None,)):
            r = await once(bust)
            if r.status_code == 429 and back is not None:
                self.gecko_429 += 1
                await self._sleep(back)
                continue
            break
        if r.status_code == 429 and bust:
            self.gecko_429 += 1
            r = await once(False)
        if r.status_code != 200:
            raise RuntimeError(f"gecko ohlcv {r.status_code}")
        d = r.json()
        return clean_bars((((d or {}).get("data") or {}).get("attributes") or {}).get("ohlcv_list") or [])

    async def check_coin(self, c, now):
        """Fetch candles and test every closed bar not yet tested. Returns a signal for the newest bar, if fresh."""
        bars = await self.gecko_bars(c["pool"])
        self.fetched += 1
        c["bars_seen"] = True
        self._gecko_seen(c, bars)
        if bars:
            h = [x for x in (c.get("hist") or []) if x[0] > bars[-1][0] + 60]
            c["hist"] = [(b[0] + 60, b[4], b[2]) for b in bars if b[0] >= now - 75 * 60] + h
        closed = [b for b in bars if b[0] + 60 <= now - 1]
        if not closed or not c.get("k_mc"):
            return None
        P = params(self.s)
        last = self.last_eval.get(c["mint"])
        out = None
        start = len(closed) - 1 if last is None else next((j for j, b in enumerate(closed) if b[0] > last), len(closed))
        for i in range(start, len(closed)):
            sig, why = signal_at(closed, i, P, c, self._cd_anchor(c["mint"]) or -1e18)
            e = self.early.get(c["mint"])
            if e and not sig and e["bar_ts"] == closed[i][0]:     # DECISION 127: the early buy's candle has closed: did it confirm?
                sig2, why2 = signal_at(closed, i, P, c, -1e18)
                self._confirm_early(c, e, sig2, why2)
                self._ws_gecko_verdict(c, closed, i, P, sig2, why2)
                why = why2
                self._eval_row(c, closed, i, P, why2 or "confirmed (bought at the close)", bool(sig2))
                continue
            self._eval_row(c, closed, i, P, why, bool(sig))
            self._ws_gecko_verdict(c, closed, i, P, sig, why)
            c["state"], c["why"] = ("signal", "breakout") if sig else (state_of(why), why_text(why, P))
            if sig:
                if (block := shared_rebuy_blocked(self.c.db, c["mint"], now)):
                    c["state"], c["why"] = "cooldown", block
                else:
                    self.last_sig[c["mint"]] = sig["tclose"]      # backtest: the cooldown starts at every signal
                    sig["lag"] = self.c.clock() - sig["tclose"]
                    sig["t_detect"] = time.time()
                    out = sig
        self.last_eval[c["mint"]] = closed[-1][0]
        if out and out["lag"] > float(self.s["f.max_signal_age_s"]):
            self._signal_row(c, out, "stale", f"bar closed {out['lag']:.0f}s ago")
            return None
        return out

    def _confirm_early(self, c, e, sig2, why2):
        e["confirmed"] = bool(sig2)
        try:
            self.c.db.x(f"UPDATE {self.I.tbl}_signals SET info=json_set(COALESCE(info,'{{}}'),'$.confirmed',?,'$.confirmWhy',?) WHERE mint=? AND bar_ts=?",
                        (1 if sig2 else 0, why2 or "", c["mint"], e["bar_ts"]))
        except Exception as ex:
            self.c.error(self.name, "confirm", str(ex)[:200])
        self._log("early confirm", c["mint"], c["name"], "closed bar confirms the signal" if sig2 else f"closed bar did NOT confirm: {why2}")

    def _eval_row(self, c, bars, i, P, why, ok):
        try:
            f = features(bars, i, P, c)
            c["feat"] = f
            self.c.db.x(f"INSERT INTO {self.I.tbl}_evals(ts,night,mint,name,bar_ts,px,mc,liq_est,dex_liq,age_min,rise_pct,pull_pct,above_hi_pct,"
                        "green,vol_x,up_share,top10,bp,ok,why) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (self.c.clock(), self.c.night, c["mint"], c["name"], f["bar_ts"], f["px"], f["mc"], f["liq"], c.get("dex_liq"),
                         f["age"], f["rise"], f["pull"], f["above"], f["green"], f["volx"], f["up"], c.get("top10"), c.get("bp"),
                         int(ok), why or "signal"))
        except Exception as e:
            self.c.error(self.name, "eval log", str(e)[:200])

    def prune(self, now):
        if now - getattr(self, "_pruned", 0) > 3600:
            self._pruned = now
            self.c.db.x(f"DELETE FROM {self.I.tbl}_evals WHERE ts<?", (now - EVAL_KEEP_S,))
            self.c.db.x(f"DELETE FROM {self.I.tbl}_ws WHERE ts<?", (now - WS_KEEP_S,))
            for k in [k for k in self.ws_rows if k[1] < now - 3600]:
                self.ws_rows.pop(k, None)

    def _signal_row(self, c, sig, action, reason, oid=None, info=None):
        self.c.db.x(f"INSERT INTO {self.I.tbl}_signals(ts,night,mint,name,bar_ts,px,mc,liq_est,age_min,rise_pct,pull_pct,hi,vol_x,up_share,"
                    "lag_s,mode,action,reason,order_id,info) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (self.c.clock(), self.c.night, c["mint"], c["name"], sig["bar_ts"], sig["px"], sig["mc"], sig["liq"], sig["age"],
                     sig["rise"], sig["pull"], sig["hi"], sig["volx"], sig["up"], sig.get("lag"), self.s["f.mode"], action, reason,
                     oid, json.dumps(info) if info else None))
        c["state"] = {"bought": "bought", "paper": "signal (paper)", "stale": "skipped", "off": "skipped", "slippage": "skipped"}.get(action, "skipped")
        c["why"] = reason if action != "bought" else f"order #{oid}"
        self._log("signal", c["mint"], c["name"], action, reason, f"px={sig['px']:.10g}", f"mc={sig['mc']:.0f}",
                  f"liq_est={sig['liq']:.0f}", f"rise={sig['rise']:.1f}%", f"pull={sig['pull']:.1f}%",
                  f"volx={(sig['volx'] or 0):.2f}", f"up={sig['up']:.2f}", f"lag={(sig.get('lag') or 0):.0f}s")

    def buy_info(self, c, sig) -> dict:
        """Cheap facts logged at buy time: DexScreener liquidity / txns, the auditor's mint, freeze and LP lock."""
        # DECISION 133: liqEst is always the fss_bt estimate (the t716 sizing measure), even when the
        # Hot Dip gate used DexScreener dex_liq. sig["liq"] stays the gate's measure.
        info = {"dexLiq": c.get("dex_liq"), "dexPx": c.get("dex_px"), "txns": c.get("txns"), "sigPx": sig["px"],
                "mc": sig["mc"], "liqEst": liq_est(c.get("liq0"), c.get("mc_from"), sig["mc"]),
                "barTs": sig["bar_ts"], "lagS": round(sig.get("lag") or 0, 1)}
        try:
            a = self.c.db.one("SELECT json FROM audits WHERE mint=? ORDER BY ts DESC LIMIT 1", (c["mint"],))
            d = json.loads(a["json"]) if a and a.get("json") else {}
            L = {l.get("n"): l.get("value") for l in d.get("layers") or []}
            info.update(mintAuth=L.get(1), freezeAuth=L.get(2), lpLockedPct=d.get("lpLockedPct"), bundlePct=d.get("bundle_pct"))
        except Exception:
            pass
        return info

    async def act(self, c, sig):
        s = self.s
        if not self.enabled():
            return self._signal_row(c, sig, "off", "f.enabled is false")
        if s["f.mode"] != "LIVE":
            return self._signal_row(c, sig, "paper", "f.mode PAPER: signal only, nothing bought", info=self.buy_info(c, sig))
        why = buy_block(self.c, self.I)
        if why:
            return self._signal_row(c, sig, "refused", why)
        if len(self.opens()) >= int(s["f.max_open"]):
            return self._signal_row(c, sig, "refused", f"{int(s['f.max_open'])} {self.I.label} positions already open")
        g = getattr(self.c, "gmgn", None)
        if g is None:
            return self._signal_row(c, sig, "refused", "no GMGN client")
        info = self.buy_info(c, sig)
        info["early"] = bool(sig.get("early"))
        if sig.get("src"):
            info["src"] = sig["src"]                                  # DECISION 134: 'ws' (calibrated) | 'ws+gecko' (Gecko volume)
        info["t"] = {"tick": (None if sig.get("src") else self._tick_t0) or None, "ws_close": sig.get("t_ws"),
                     "detect": sig.get("t_detect"), "act": time.time()}
        # DECISION 157 (owner t890s3262): skip a buy within desk.near_ath_skip_pct of the all-time high (T873 near-ATH rule).
        na = await self.near_ath_gate(c, sig)
        if na.get("status") != "off":
            info["nearAth"] = {k: na.get(k) for k in ("status", "pct", "px", "athHi", "belowPct", "src", "reason")}
        if na.get("status") == "skip":
            why_na = near_ath.skip_reason(na)
            self._lag_path(info, sig, None)
            self._signal_row(c, sig, "refused", why_na, info=info)
            self._log("near_ath skip", c["mint"], c["name"], f"px={na.get('px'):.10g}", f"ath={na.get('athHi'):.10g}",
                      f"below={na.get('belowPct')}%", f"need>{na.get('pct'):g}%", f"src={na.get('src')}")
            return
        if na.get("status") == "unknown":
            self._log("near_ath unknown", c["mint"], c["name"], na.get("reason"), "(buy not blocked)")
        # DECISION 145: refuse before taking the buy lock when detect lag is already over the cap.
        import sell_guard as _sg
        why_lag = _sg.detect_lag_blocked(_sg.detect_lag_s(info, time.time()), self.s["f.max_detect_lag_s"])
        if why_lag:
            self._lag_path(info, sig, None)
            self._signal_row(c, sig, "stale", why_lag, info=info)
            self.bg(self.push(_sg.lag_skip_alert(self.I.label, c["name"], why_lag), mint=c["mint"]))
            return
        res = await g.f_buy(c["mint"], c["name"], c.get("symbol"), c.get("dex_px") or sig["px"], c.get("dex_liq"), sig["mc"], info,
                            inst=self.I.key, pair=c.get("pair"))
        st = (res or {}).get("status")
        oid = (res or {}).get("order_id")
        if st in ("open", "pending"):
            o = self.c.db.one("SELECT * FROM gmgn_orders WHERE id=?", (oid,)) if oid else None
            fill = num((o or {}).get("entry_price"))
            if fill:
                info["fillPx"] = fill
                info["fillVsSignalPct"] = round(100 * (fill / sig["px"] - 1), 2)
            self._lag_path(info, sig, o)
            if o:
                self.c.db.x("UPDATE gmgn_orders SET f_info=? WHERE id=?", (json.dumps(info), oid))
            self._signal_row(c, sig, "bought", st, oid, info)
            self._log("buy", c["mint"], c["name"], f"#{oid}", f"sig={sig['px']:.10g}", f"fill={fill or 0:.10g}",
                      f"vs_signal={info.get('fillVsSignalPct')}%", f"dex_liq={c.get('dex_liq')}", f"txns={c.get('txns')}",
                      f"mint={info.get('mintAuth')}", f"freeze={info.get('freezeAuth')}", f"lp={info.get('lpLockedPct')}")
        else:
            why = str((res or {}).get("reason") or st or "no result")[:200]
            slip = bool((res or {}).get("slip"))
            lag = bool((res or {}).get("lag"))
            self._lag_path(info, sig, None)
            self._signal_row(c, sig, "slippage" if slip else ("stale" if lag else "refused"), why, oid, info)
            if slip:
                self.bg(self.push(f"{self.I.label}: skipped {c['name']}: {why}\nSignal price {sig['px']:.6g}, pool price now {info.get('preBuyPx', 0):.6g} "
                                  f"· MC ${sig['mc']/1e6:.2f}M", mint=c["mint"]))
            elif lag:
                self.bg(self.push(f"{self.I.label}: skipped {c['name']}: {why}", mint=c["mint"]))

    # ---------------- DECISION 157: near-all-time-high buy gate (near_ath.py)
    def _ath_pct(self) -> float:
        """desk.near_ath_skip_pct for Wide Dip / Hot Dip; 0 (off) for any other engine that shares this class."""
        return near_ath.skip_pct(self.c.s) if self.I.key in ATH_GATED else 0.0

    def _ath_store(self):
        """(cache, in-flight) shared by Wide Dip and Hot Dip when they share candles, else private."""
        sh = self.shared
        if sh is not None:
            return sh.setdefault("ath", {}), sh.setdefault("ath_fly", {})
        if not hasattr(self, "_ath_priv"):
            self._ath_priv = ({}, {})
        return self._ath_priv

    async def _ath_fetch(self, pool) -> float | None:
        """Highest high of the pool's daily candles (GeckoTerminal, one call, up to 1000 days = the pool's whole life). Raises on failure."""
        net = self.c.net
        r = None
        for back in GECKO_429_BACKOFF + (None,):
            await self._gecko_slot()
            q = {"aggregate": 1, "limit": 1000, "currency": "usd", "token": "base"}
            r = await net._send(net.http.get(GECKO_DAY.format(pool=pool), params=q, headers={"Accept": "application/json"}, timeout=15),
                                17, "gecko ohlcv day")
            if r.status_code == 429 and back is not None:
                self.gecko_429 += 1
                await self._sleep(back)
                continue
            break
        if r.status_code != 200:
            raise RuntimeError(f"gecko ohlcv day {r.status_code}")
        d = r.json()
        return near_ath.day_high((((d or {}).get("data") or {}).get("attributes") or {}).get("ohlcv_list") or [])

    def ath_task(self, pool):
        """The (single) in-flight refresh future for this pool, started now if there is none. Both engines share it. Result: the
        daily-candle ATH, or None on failure (logged). Registered synchronously so two callers in the same tick make one fetch."""
        cache, fly = self._ath_store()
        fut = fly.get(pool)
        if fut is not None and not fut.done():
            return fut
        fut = asyncio.get_event_loop().create_future()
        fly[pool] = fut
        self.bg(self._ath_run(pool, fut))
        return fut

    async def _ath_run(self, pool, fut):
        cache, fly = self._ath_store()
        hi = None
        try:
            hi = await self._ath_fetch(pool)
            if hi:
                cache[pool] = {"hi": hi, "ts": self._wall()}
                if len(cache) > 400:
                    for k in sorted(cache, key=lambda k: cache[k]["ts"])[:200]:
                        cache.pop(k, None)
        except Exception as e:
            self._log("near_ath fetch", pool, f"{type(e).__name__} {str(e)[:80]}")
            hi = None
        finally:
            if fly.get(pool) is fut:
                fly.pop(pool, None)
            if not fut.done():
                fut.set_result(hi)

    def ath_prefetch(self, c):
        """Background refresh of a coin's ATH when the gate is on and the cached one is older than ATH_TTL_S. Never raises, never waits."""
        try:
            pool = c.get("pool")
            if not pool or self._ath_pct() <= 0:
                return
            cache, fly = self._ath_store()
            ent = cache.get(pool)
            if (ent and self._wall() - ent["ts"] < ATH_TTL_S) or pool in fly:
                return
            self.ath_task(pool)
        except Exception as e:
            self._log("near_ath prefetch", str(e)[:80])

    def _ath_hi(self, c, now=None):
        """(daily-candle ATH, age s, source) from the cache: fresh, or stale up to ATH_STALE_OK_S. (None, None, '') when unknown."""
        cache, _ = self._ath_store()
        ent = cache.get(c.get("pool"))
        if not ent:
            return None, None, ""
        age = (now or self._wall()) - ent["ts"]
        if age > ATH_STALE_OK_S:
            return None, age, ""
        return ent["hi"], age, "gecko day" + ("" if age <= ATH_TTL_S * 2 else " (stale)")

    def near_ath_view(self, c, now=None) -> dict | None:
        """Checklist: where the coin sits against its all-time high right now, from the cache only (None = not looked up yet)."""
        pct = self._ath_pct()
        if pct <= 0:
            return {"status": "off", "pct": 0.0}
        hi, age, src = self._ath_hi(c)
        h = c.get("hist") or []
        px = (h[-1][1] if h else None) or c.get("dex_px")
        if not hi or not px:
            return None
        return near_ath.verdict(px, hi, h, pct, src)

    async def near_ath_gate(self, c, sig) -> dict:
        """Verdict for this signal: skip when its price is within desk.near_ath_skip_pct of the all-time high. Fails open (status
        'unknown', buy proceeds) when no daily-candle ATH is available. Never raises."""
        pct = self._ath_pct()
        if pct <= 0:
            return {"status": "off", "pct": 0.0}
        try:
            hi, age, src = self._ath_hi(c)
            if hi is None or age is None or age > ATH_TTL_S * 2:          # not cached (or a stale entry): ask now, but not for long
                if c.get("pool"):
                    try:
                        await asyncio.wait_for(asyncio.shield(self.ath_task(c["pool"])), timeout=ATH_WAIT_S)   # keeps running if we stop waiting
                    except Exception:
                        pass
                hi, age, src = self._ath_hi(c)
            return near_ath.verdict(sig.get("px"), hi, c.get("hist"), pct, src)
        except Exception as e:
            self._log("near_ath error", c.get("mint"), f"{type(e).__name__} {str(e)[:80]}")
            return {"status": "unknown", "pct": pct, "reason": "near-ATH check failed, not blocking"}

    def _lag_path(self, info, sig, order):
        """Seconds after the signal candle closed: tick start, detection, buy entry, price gate done, swap sent, swap accepted, fill."""
        t = info.pop("t", None) or {}
        if order and order.get("filled_at"):
            t["filled"] = float(order["filled_at"])
        tc = float(sig["tclose"])
        path = {k: round(float(v) - tc, 1) for k, v in t.items() if v}
        info["lagPath"] = path
        if path:
            sent = path.get("swap_call")
            self.last_lag = (f"lag={path.get('detect', 0):+.0f}s→swap {sent:+.0f}s" if sent is not None else f"lag detect {path.get('detect', 0):+.0f}s (not bought)")
        self._log("lag_path", sig.get("early") and "early" or "late", json.dumps(path))

    async def tick(self, now=None):
        now = now or self.c.clock()
        self._tick_min = int(self._wall() // 60)
        self._sync_last_exit()
        self.refresh_watch(now)
        if not self.watch:
            self.near = 0
            return
        await self.dex_pass()
        cands = []
        for c in self.watch.values():
            if self._near(c):
                cands.append(c)
                c.setdefault("state", "watching")
            elif c.get("state") not in ("bought",) or not self._held(c["mint"]):
                c["state"], c["why"] = "watching", self._far_why(c)
        self.near = len(cands)
        self.prune(now)
        start = self._tick_t0 = self._wall()
        cands.sort(key=self._breakout_rank)                 # DECISION 127: closest to the 15m high first
        self._ws_want(cands)
        for c in cands:
            ok, why = self.wants_bars(c, self.c.clock())
            if not ok:
                c["state"], c["why"] = ("waiting for breakout" if "15m high" in why else "waiting for rise"), why
                continue
            if self._wall() - start > TICK_BUDGET_S:
                c["state"], c["why"] = "watching", "candles next minute (Gecko rate limit)"
                continue
            self.ath_prefetch(c)                                  # DECISION 157: warm the all-time-high cache for a coin near a breakout
            try:
                sig = await self.check_coin(c, self.c.clock())
                self.last_gecko_err = ""
            except Exception as e:
                self.last_gecko_err = f"{type(e).__name__} {str(e)[:60]}"
                self._log("gecko", c["mint"], self.last_gecko_err)
                continue
            if sig:
                self._passed_push(c, sig)
                await self.act(c, sig)

    def _breakout_rank(self, c) -> float:
        h = c.get("hist") or []
        if len(h) < 2:
            return 1.0
        hi15 = max(x[2] for x in h)
        return -(h[-1][1] / hi15) if hi15 else 1.0

    def _passed_push(self, c, sig):
        if self.s["f.mode"] == "LIVE" and self.enabled():
            self.bg(self.push(f"{self.I.label} · {c['name']} passed the scanner: breakout signal · LIVE\n"
                              f"Up {sig['rise']:.0f}% from the {int(self.s['f.rise_win_min'])}m low, {sig['pull']:.1f}% pullback, green close "
                              f"above the {int(self.s['f.brk_win_min'])}m high on {(sig['volx'] or 0):.1f}x volume · MC ${sig['mc']/1e6:.2f}M · "
                              f"{'liq' if params(self.s)['liq_src'] == 'dex' else 'est. liq'} ${sig['liq']/1e3:.0f}K"
                              + (f" · 30m ATR {sig['atr']:.1f}%" if sig.get("atr") is not None and params(self.s)["atr_min"] > 0 else "")
                              + " · buying " + ("right at the close" if sig.get("early") else "at the next candle"),
                              mint=c["mint"]))

    def _armable(self, c, now) -> bool:
        """Close enough to a breakout that the next candle could close above the 15m high (price from DexScreener + candles)."""
        if not (c.get("pool") and c.get("bars_seen")) or not self._near(c):
            return False
        h = c.get("hist") or []
        if len(h) < 2:
            return False
        px = h[-1][1]
        hi15 = max(x[2] for x in h if x[0] >= now - 16 * 60)
        lo60 = min(x[1] for x in h if x[0] >= now - 61 * 60)
        return px >= hi15 * (1 - PRE_UNDER_HI) and bool(lo60) and px >= lo60 * (1 + PRE_RISE)

    async def prearm(self):
        """DECISION 127: ~13 s before the candle closes, fetch the in-progress candle of the few coins sitting at their 15m high
        and test the signal on it (volume scaled up to a full minute). A coin that passes is 'armed': fire_early() buys it the
        moment the minute rolls if the pool price is still above that high, instead of waiting for Gecko's answer after the close."""
        if not (self.enabled() and self.s["f.prearm"] and self.s["f.mode"] == "LIVE"):
            return
        now = self.c.clock()
        cur = int(now // 60 * 60)
        P = params(self.s)
        cands = sorted([c for c in self.watch.values() if self._armable(c, now)], key=self._breakout_rank)[:PREARM_MAX]
        for c in cands:
            c["armed"] = None
            self.ath_prefetch(c)                                  # DECISION 157
        await asyncio.gather(*[self._arm_one(c, cur, P) for c in cands])

    async def _arm_one(self, c, cur, P):
        try:
            bars = await self.gecko_bars(c["pool"])
        except Exception as e:
            self._log("prearm gecko", c["mint"], f"{type(e).__name__} {str(e)[:60]}")
            return
        got = self.c.clock()
        if not bars or bars[-1][0] != cur:
            return                                            # no trades yet in this minute
        part = bars[-1][:]
        elapsed = min(60.0, max(30.0, got - cur))
        part[5] = part[5] * 60.0 / elapsed                    # a full minute's volume at this pace
        test = bars[:-1] + [part]
        sig, why = signal_at(test, len(test) - 1, P, c, self._cd_anchor(c["mint"]) or -1e18)
        if sig:
            c["armed"] = {"bar_ts": cur, "hi": sig["hi"], "open": part[1], "sig": sig}
            self._log("armed", c["mint"], c["name"], f"hi={sig['hi']:.10g}", f"partial_close={part[4]:.10g}",
                      f"volx={(sig['volx'] or 0):.2f}", f"elapsed={elapsed:.0f}s")

    async def fire_early(self):
        """The minute just rolled: for each armed coin read the pool price now (RPC, ~0.3 s) and buy if it is above the 15m high and
        above the candle's open (a green close above the high, as the backtest wants). The post-close check later confirms or not."""
        g = getattr(self.c, "gmgn", None)
        if g is None or not self.enabled() or self.s["f.mode"] != "LIVE":
            return
        import fastprice as fp
        end = int(self.c.clock() // 60 * 60)
        for c in sorted([x for x in self.watch.values() if x.get("armed")], key=lambda x: x["armed"]["sig"].get("volx") or 0, reverse=True):
            a, c["armed"] = c["armed"], None
            if a["bar_ts"] != end - 60:
                continue
            try:
                sol = await g.sol_usd()
                px, err = await fp.read_pool_usd(self.c.net, c["mint"], pair=c.get("pair"), sol_usd=sol)
            except Exception as e:
                px, err = None, str(e)[:60]
            if not px:
                self._log("early skip", c["mint"], c["name"], f"no pool price ({err})")
                continue
            if not (px > a["hi"] and px > a["open"]):
                c["state"], c["why"] = "waiting for breakout", "armed, but the candle did not close above the 15m high"
                self._log("early skip", c["mint"], c["name"], f"pool={px:.10g} hi={a['hi']:.10g} open={a['open']:.10g}")
                continue
            if self._entry_blocked(c["mint"], self.c.clock()):
                why = shared_rebuy_blocked(self.c.db, c["mint"], self.c.clock()) or "cooldown"
                c["state"], c["why"] = "cooldown", why
                self._log("early skip", c["mint"], c["name"], why)
                continue
            sig = dict(a["sig"], px=px, mc=px * (c.get("k_mc") or 0), tclose=end, bar_ts=a["bar_ts"], early=True,
                       lag=self.c.clock() - end, t_detect=time.time())
            self.last_sig[c["mint"]] = end
            self.early[c["mint"]] = {"bar_ts": a["bar_ts"], "fired": time.time()}
            c["state"], c["why"] = "signal", "breakout at the close"
            self._passed_push(c, sig)
            await self.act(c, sig)

    # ---------------- DECISION 134: the websocket candle builder (wsbars.py)
    def _wallet_warm(self):
        """Keep GmgnTrader's cached wallet balance under 30 s old across the minute close, so the buy path doesn't spend a
        GMGN round trip on it. One user_info call a minute at most (both engines share the cache)."""
        g = getattr(self.c, "gmgn", None)
        if g is None or not (self.enabled() and self.s["f.mode"] == "LIVE") or not self.near:
            return
        if g.bal_fresh(WALLET_WARM_S):
            return
        self.bg(g.wallet_lamports(fresh=True))

    def _ws_want(self, cands):
        wb = getattr(self.c, "wsbars", None)
        if wb is None or self.ws_mode() == "off":
            return
        wb.want(self.I.key, [(c["mint"], c.get("pair")) for c in cands if c.get("pool") or c.get("pair")][:WS_WANT_MAX])

    def _gecko_seen(self, c, bars, at=None):
        """Every Gecko answer: keep it for the ws path's history and pair finished bars for the volume calibration."""
        at = self._wall() if at is None else at
        if bars:
            c["gbars"] = (at, [b[:] for b in bars])
        wb = getattr(self.c, "wsbars", None)
        if wb is not None and bars:
            try:
                wb.calibrate(c["mint"], bars, at)
            except Exception as e:
                self.c.error(self.name, "ws calibrate", str(e)[:200])

    def _ws_history(self, c, bar_ts, wb, rho, cur_open=None):
        """Gecko's closed bars before bar_ts, plus ws bars for the (at most WS_MAX_GAP_BARS) minutes Gecko had not returned yet.
        -> (bars, filled, why). A filled bar's volume is ws/rho, or None when uncalibrated."""
        g = c.get("gbars")
        if not g:
            return None, 0, "no Gecko history yet"
        at, gb = g
        hist = [b[:] for b in gb if b[0] + 60 <= at - 1 and b[0] < bar_ts]
        if not hist:
            return None, 0, "no Gecko history yet"
        filled = 0
        ts = hist[-1][0] + 60
        if (bar_ts - ts) / 60 > WS_MAX_GAP_BARS:
            return None, int((bar_ts - ts) / 60), "Gecko history too old"
        while ts < bar_ts:
            filled += 1
            w = wb.bar(c["mint"], ts)
            if not w:
                return None, filled, "history gap not covered by ws"
            hist.append([ts, w[1], w[2], w[3], w[4], (w[5] / rho) if rho else None])
            ts += 60
        first = hist[len(hist) - filled] if filled else None
        ref = hist[len(hist) - filled - 1][4]
        o = first[1] if first else cur_open
        if ref and o and abs(o / ref - 1) * 100 > WS_CONT_PCT:
            return None, filled, f"ws open {100 * (o / ref - 1):+.1f}% off Gecko's last close"
        return hist, filled, ""

    async def on_ws_close(self, mint, bar_ts, wbar):
        """The ws builder finished the minute starting bar_ts for mint (wbar = [ts, o, h, l, c, ws_vol, n]).
        Volume rule (owner t726u: never buy on uncalibrated ws volume): price gates use the ws bar; the volume gates use
          * calibrated pool (>= 4 ws/Gecko bar pairs agreeing within 2x): ws_vol / rho, cut by f.ws_vol_margin_pct; a bar
            that passes only without the cut is ambiguous and goes to Gecko confirmation;
          * otherwise Gecko's own volume for this bar, if Gecko returns it within f.ws_confirm_s of the close.
        Anything unusable (ws stale/down, no pool spec, not subscribed for the whole bar, Gecko history gap) = no ws
        decision: the Gecko path decides the bar exactly as before."""
        try:
            await self._on_ws_close(mint, bar_ts, wbar)
        except Exception as e:
            self.c.error(self.name, "ws close", f"{mint} {str(e)[:250]}")

    async def _on_ws_close(self, mint, bar_ts, wbar):
        mode = self.ws_mode()
        if mode not in ("live", "shadow") or not self.enabled():
            return
        c = self.watch.get(mint)
        wb = getattr(self.c, "wsbars", None)
        if not c or wb is None or not c.get("k_mc") or not self._near(c):
            return
        P = params(self.s)
        tclose = bar_ts + 60
        if self._entry_blocked(mint, tclose) or (self.last_eval.get(mint) or -1e18) >= bar_ts or self._held(mint):
            return
        if not wbar[6]:
            return                                            # no trade in the minute: cannot be a green breakout
        t_ws = time.time()
        self.ws_n["eval"] += 1
        row = {"o": wbar[1], "h": wbar[2], "l": wbar[3], "c": wbar[4], "ws_vol": wbar[5], "n": wbar[6]}
        ok, why = wb.usable(mint, bar_ts)
        if not ok:
            wb.unusable(why)
            self.ws_n["fallback"] += 1
            return self._ws_row(c, bar_ts, row, "fallback", 0, why, t_ws, "gecko path")
        cal = wb.rho(mint)
        rho = cal[0] if cal else None
        row.update(rho=rho, n_cal=cal[1] if cal else len(wb.cal.get(mint) or []))
        hist, filled, why = self._ws_history(c, bar_ts, wb, rho, wbar[1])
        if hist is None:
            wb.unusable(why)
            self.ws_n["fallback"] += 1
            return self._ws_row(c, bar_ts, row, "fallback", 0, why, t_ws, "gecko path")
        last = self._cd_anchor(mint) or -1e18
        cur = [bar_ts, wbar[1], wbar[2], wbar[3], wbar[4]]
        h0 = [b[:5] + [b[5] or 0.0] for b in hist]
        sig, why = signal_at(h0 + [cur + [1e30]], len(h0), P, c, last)          # price gates only
        if not sig:
            self.ws_n["no"] += 1
            return self._ws_row(c, bar_ts, row, "price", 0, why, t_ws, "no signal")
        src = None
        if rho and all(b[5] is not None for b in hist):
            margin = float(self.s.get("f.ws_vol_margin_pct") or 0) / 100
            est = wbar[5] / rho
            sig, why = signal_at(hist + [cur + [est * (1 - margin)]], len(hist), P, c, last)
            row["est_volx"] = sig["volx"] if sig else None
            if sig:
                src = "ws"
            else:
                hi_sig, _w = signal_at(hist + [cur + [est * (1 + margin)]], len(hist), P, c, last)
                if not hi_sig:
                    self.ws_n["no"] += 1
                    return self._ws_row(c, bar_ts, row, "calibrated", 0, why, t_ws, "no signal")
        if src is None:                                       # uncalibrated or ambiguous: Gecko's volume decides
            sig, why, gvol = await self._ws_confirm(c, bar_ts, cur, P)
            row["gecko_vol"] = gvol
            if sig is None and why == "timeout":
                self.ws_n["confirm_timeout"] += 1
                return self._ws_row(c, bar_ts, row, "confirm", 0, f"Gecko had no bar within {float(self.s['f.ws_confirm_s']):g}s",
                                    t_ws, "gecko path")
            if not sig:
                self.ws_n["no"] += 1
                return self._ws_row(c, bar_ts, row, "confirm", 0, why, t_ws, "no signal")
            self.ws_n["confirmed"] += 1
            src = "ws+gecko"
        # re-check after the awaits: the Gecko path may have signalled this coin meanwhile
        if self._entry_blocked(mint, tclose) or (self.last_eval.get(mint) or -1e18) >= bar_ts:
            return self._ws_row(c, bar_ts, row, src, 1, "", t_ws, "already decided by the Gecko path")
        sig.update(px=wbar[4], mc=wbar[4] * c["k_mc"], lag=self.c.clock() - tclose, t_detect=time.time(), early=True, src=src,
                   t_ws=t_ws)
        self.ws_last = f"{c['name'][:12]} {src} +{sig['lag']:.1f}s"
        if mode == "shadow":
            self.ws_n["shadow"] += 1
            self._log("ws signal (shadow)", mint, c["name"], src, f"px={wbar[4]:.10g}", f"lag={sig['lag']:.1f}s")
            return self._ws_row(c, bar_ts, row, src, 1, "", t_ws, "shadow: not bought")
        self.ws_n["fired"] += 1
        self.last_sig[mint] = tclose
        self.early[mint] = {"bar_ts": bar_ts, "fired": time.time(), "src": src}
        c["state"], c["why"] = "signal", "breakout (pool websocket candle)"
        self._ws_row(c, bar_ts, row, src, 1, "", t_ws, "buy")
        self._log("ws signal", mint, c["name"], src, f"px={wbar[4]:.10g}", f"rho={rho}", f"lag={sig['lag']:.1f}s")
        self._passed_push(c, sig)
        await self.act(c, sig)

    async def _ws_confirm(self, c, bar_ts, cur, P):
        """Ask Gecko (fresh, cache-busted, inside the shared rate gate) for the bar just closed until f.ws_confirm_s after the
        close. -> (sig, why, gecko_vol) with ws prices + Gecko's volume, or (None, 'timeout', None)."""
        wait = float(self.s.get("f.ws_confirm_s") or 0)
        deadline = bar_ts + 60 + wait
        if wait <= 0:
            return None, "timeout", None
        while True:
            try:
                bars = await self.gecko_bars(c["pool"], fresh=True)
                self.fetched += 1
                self._gecko_seen(c, bars)
            except Exception as e:
                self._log("ws confirm gecko", c["mint"], f"{type(e).__name__} {str(e)[:60]}")
                bars = []
            g = next((b for b in bars if b[0] == bar_ts), None)
            if g is not None:
                prior = [b for b in bars if b[0] < bar_ts]
                test = prior + [cur + [g[5]]]
                sig, why = signal_at(test, len(test) - 1, P, c, self._cd_anchor(c["mint"]) or -1e18)
                return sig, why, g[5]
            if self._wall() + WS_CONFIRM_GAP_S > deadline:
                return None, "timeout", None
            await self._sleep(WS_CONFIRM_GAP_S)

    def _ws_row(self, c, bar_ts, row, path, ok, why, t_ws, action):
        try:
            cur = self.c.db.x(f"INSERT INTO {self.I.tbl}_ws(ts,night,mint,name,bar_ts,o,h,l,c,ws_vol,n,rho,n_cal,est_volx,path,ws_ok,"
                              "ws_why,detect_s,action,gecko_vol) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                              (self.c.clock(), self.c.night, c["mint"], c["name"], bar_ts, row.get("o"), row.get("h"), row.get("l"),
                               row.get("c"), row.get("ws_vol"), row.get("n"), row.get("rho"), row.get("n_cal"), row.get("est_volx"),
                               path, int(ok), why or ("signal" if ok else ""), round(t_ws - (bar_ts + 60), 2), action, row.get("gecko_vol")))
            rid = getattr(cur, "lastrowid", None)
            if rid:
                self.ws_rows[(c["mint"], bar_ts)] = rid
        except Exception as e:
            self.c.error(self.name, "ws row", str(e)[:200])

    def _ws_gecko_verdict(self, c, bars, i, P, sig, why):
        """Gecko decided bar i: add its verdict next to the ws one (shadow comparison)."""
        rid = self.ws_rows.pop((c["mint"], bars[i][0]), None)
        if not rid:
            return
        try:
            f = features(bars, i, P, c)
            self.c.db.x(f"UPDATE {self.I.tbl}_ws SET gecko_ok=?, gecko_why=?, gecko_px=?, gecko_vol=?, gecko_volx=?, gecko_ts=? WHERE id=?",
                        (int(bool(sig)), why or "signal", bars[i][4], bars[i][5], f.get("volx"), self.c.clock(), rid))
        except Exception as e:
            self.c.error(self.name, "ws verdict", str(e)[:200])

    async def _announce_online(self):
        """One-shot 'Wide Dip online' push (meta f_online_announce), so the owner sees notifications work."""
        if not self.c.db.meta(f"{self.I.meta}_online_announce"):
            return
        self.c.db.set_meta(f"{self.I.meta}_online_announce", None)
        s = self.s
        await self.push(f"{self.I.label}: online · {'LIVE' if s['f.mode'] == 'LIVE' and self.enabled() else s['f.mode'] if self.enabled() else 'OFF'}\n"
                        f"Watching {len(self.watch)} surge coins. Tickets {_tiers(s)} (the first the wallet covers), max {int(s['f.max_open'])} open, "
                        f"daily loss limit ${limit(s):g}. {exits_text(s)}.")

    async def loop(self):
        while True:
            try:
                await kill_check(self.c, push=lambda t: self.push(t, kind="alert"), inst=self.I)
                if self.enabled():
                    await self.tick()
                    self.c.db.set_meta(f"{self.I.meta}_feed", {"ts": self.c.clock(), "near": self.near, "rows": self.feed()[:80]})
                self.last_note = self.hb_note()
                await self._announce_online()
                self.c.hb(self.name, self.last_note)
            except Exception as e:
                self.c.error(self.name, "loop", str(e)[:300])
                self.c.hb(self.name, f"error {type(e).__name__}")
            await self._phases()

    async def _sleep_to(self, ts):
        await self._sleep(max(0.0, ts - self._wall()))

    async def _phases(self):
        """DECISION 127: minute+3 s tick (closed candles), minute+47 s pre-arm, minute+0.2 s early fire (buy at the close)."""
        now = self._wall()
        m = int(now // 60 * 60)
        if now < m + PREARM_AT_S + 5:
            await self._sleep_to(m + PREARM_AT_S)
            self._wallet_warm()
            try:
                await asyncio.wait_for(self.prearm(), max(1.0, m + 59.7 - self._wall()))
            except asyncio.TimeoutError:
                self._log("prearm", "timeout: Gecko answered too late")
            except Exception as e:
                self.c.error(self.name, "prearm", str(e)[:300])
            await self._sleep_to(m + 60.2)                    # the candle closes; the armed coins are checked at once
            try:
                await self.fire_early()
            except Exception as e:
                self.c.error(self.name, "fire_early", str(e)[:300])
        now = self._wall()
        m = int(now // 60 * 60)
        due_now = int(now // 60) != self._tick_min and now - m < 25      # a fire_early that ran long: tick right away
        await self._sleep_to(max(now, m + TICK_OFFSET_S) if due_now else m + 60 + TICK_OFFSET_S if now - m >= TICK_OFFSET_S else m + TICK_OFFSET_S)


# ---------------- app

def desk_gate(c, n_open=None, inst=None) -> dict:
    """Open-slot and daily-kill status for this strategy's scorecard and feed."""
    I = inst_of(inst)
    s = sv(c.s, I)
    if n_open is None:
        n_open = len(c.db.rows(
            "SELECT id FROM gmgn_orders WHERE a_kind=? AND mode='LIVE' AND status IN "
            "('submitting','pending','open','exiting')", (I.a_kind,)))
    k = counted(c, I)
    t = tripped(c, I) if limit(s) > 0 else None
    mx = int(s["f.max_open"])
    return {"open": n_open, "maxOpen": mx, "slotsLeft": max(0, mx - n_open),
            "slotsOk": n_open < mx, "killLimitUsd": limit(s), "killNetUsd": k["net"],
            "killClosed": k["closed"], "killOk": not t, "killTripped": bool(t)}


def scorecard(c, limit_n=30, inst=None) -> dict:
    I = inst_of(inst)
    s = sv(c.s, I)
    rows = c.db.rows(f"SELECT * FROM gmgn_orders WHERE mode='LIVE' AND a_kind='{I.a_kind}' AND status NOT IN ('refused','failed') ORDER BY id DESC LIMIT 400")
    closed = [r for r in rows if r["status"] == "closed" and r.get("pnl_usd") is not None]
    opens = [r for r in rows if r["status"] in ("submitting", "pending", "open", "exiting")]
    frozen = [r for r in opens if "sell_frozen" in (r.get("repair") or "")]       # DECISION 149: stuck bags are not Open
    opens = [r for r in opens if r not in frozen]

    def stats(rs):
        p = [float(r["pnl_usd"] or 0) for r in rs]
        return {"trades": len(p), "netUsd": round(sum(p), 2), "wins": sum(1 for v in p if v > 0),
                "winRatePct": round(100 * sum(1 for v in p if v > 0) / len(p), 1) if p else None}

    def view(o):
        e, last = num(o.get("entry_price")), num(o.get("last_price"))
        return {"id": o["id"], "mint": o["mint"], "name": o["name"], "symbol": o.get("symbol"), "status": o["status"],
                "sizeUsd": o.get("size_usd"), "entry": e, "last": last, "openedAt": iso(o["ts"]),
                "closedAt": iso(o["closed_at"]) if o.get("closed_at") else None, "exit": o.get("exit_reason"),
                "pnlUsd": o.get("pnl_usd"), "pct": o.get("pct"),
                "openPct": round(100 * (last / e - 1), 1) if (e and last and o["status"] in ("open", "exiting")) else None,
                "holdMin": round(((o.get("closed_at") or c.clock()) - (o.get("filled_at") or o["ts"])) / 60, 1)}
    k = counted(c, I)
    t = tripped(c, I) if limit(s) > 0 else None
    sig = c.db.rows(f"SELECT ts, mint, name, action, reason, px, mc FROM {I.tbl}_signals ORDER BY id DESC LIMIT 15")
    sf = getattr(c, I.attr, None)
    fm = _meta_dict(c.db, f"{I.meta}_feed") or {}
    fresh = bool(s["f.enabled"]) and c.clock() - float(fm.get("ts") or 0) < 300
    feed = sf.feed() if sf is not None and sf.watch else (fm.get("rows") or [] if fresh else [])
    P = params(s)
    desk = desk_gate(c, n_open=len(opens), inst=I)
    return {"name": I.label, "key": I.key, "enabled": bool(s["f.enabled"]), "mode": s["f.mode"],
            "live": bool(s["f.enabled"]) and s["f.mode"] == "LIVE",
            "tradeUsd": float(s["f.trade_usd"]), "tiers": _tiers(s), "maxOpen": int(s["f.max_open"]),
            "today": stats([r for r in closed if r["night"] == c.night]), "all": stats(closed),
            "open": [view(o) for o in opens], "frozen": [view(o) for o in frozen], "closed": [view(o) for o in closed[:limit_n]],
            "kill": {"limitUsd": limit(s), "netUsd": k["net"], "closed": k["closed"], "tripped": t,
                     "since": iso(k["since"]) if k.get("since") else None},
            "rules": rules_of(s), "desk": desk,
            "exits": exits_text(s),
            "entry": (f"surge coins, mc ${float(s['f.min_mc_usd'])/1e6:g}M-${float(s['f.max_mc_usd'])/1e6:g}M, "
                      f"{'liquidity' if P['liq_src'] == 'dex' else 'est. liquidity'} "
                      f"${float(s['f.min_liq_usd'])/1e3:g}k+, "
                      + (f"1m range averaging {P['atr_min']:g}%+ over 30 min (no slow, flat coins), " if P["atr_min"] > 0 else "")
                      + f"up {float(s['f.rise_pct']):g}% from the {int(s['f.rise_win_min'])}m low, "
                      f"{float(s['f.pull_pct']):g}% pullback, green 1m close above the {int(s['f.brk_win_min'])}m high on "
                      f"{float(s['f.vol_x']):g}x volume; ticket by liquidity ({_tiers(s)}); buys right at the candle close; skips if the price is more than "
                      f"{float(s['f.max_entry_slip_pct']):g}% above the signal price"),
            "signals": [{"ts": iso(r["ts"]), "mint": r["mint"], "name": r["name"], "action": r["action"],
                         "reason": r["reason"], "px": r["px"], "mc": r["mc"]} for r in sig],
            "feed": feed[:60], "watching": len(feed), "near": sf.near if sf is not None and sf.watch else (fm.get("near") or 0 if fresh else 0),
            "feedAt": iso(fm["ts"]) if fm.get("ts") else None, "lastLag": getattr(sf, "last_lag", "") if sf is not None else "",
            "note": "Real money. Closed P&L from the chain; open % is a price estimate. Today resets at 8 AM CT."}
