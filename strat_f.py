"""Strat F (DECISION 125, owner t663u 2026-12-02 11:30 AM CT "Send it live on real money"): surge-coin consolidation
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
Buy right after the bar closes (GmgnTrader.f_buy: gmgn_orders a_kind='f'), with a resting GMGN take-profit
(profit_stop, 100%) and a -f.backstop_pct server-side loss_stop attached to the buy. The desk also sells:
+f.tp_pct (backup, only if GMGN's take-profit hasn't filled after f.tp_backup_s), -f.stop_pct after the price has
stayed below it for f.stop_confirm_s, and f.max_hold_min max hold.
Limits: f.ticket_tiers (50,20, then whatever the wallet covers down to f.min_trade_usd $10; DECISION 126), f.max_open open, f.max_loss_usd realized net daily kill (8 AM-8 AM CT) with one
"Desk: Strat F kill hit" alert. A2.0 has priority on a mint; F never buys a coin another strategy holds or A2.0 traded
tonight. Never places FOMO orders. Never signs anything itself."""
from __future__ import annotations
import asyncio, json, math, time
from ctx import iso, make_logger

LABEL = "Strat F"
SCHEMA = """CREATE TABLE IF NOT EXISTS strat_f_signals(id INTEGER PRIMARY KEY, ts REAL, night TEXT, mint TEXT, name TEXT,
  bar_ts REAL, px REAL, mc REAL, liq_est REAL, age_min REAL, rise_pct REAL, pull_pct REAL, hi REAL, vol_x REAL,
  up_share REAL, lag_s REAL, mode TEXT, action TEXT, reason TEXT, order_id INTEGER, info TEXT);
CREATE INDEX IF NOT EXISTS strat_f_signals_mint ON strat_f_signals(mint, ts);
CREATE TABLE IF NOT EXISTS strat_f_evals(id INTEGER PRIMARY KEY, ts REAL, night TEXT, mint TEXT, name TEXT, bar_ts REAL,
  px REAL, mc REAL, liq_est REAL, dex_liq REAL, age_min REAL, rise_pct REAL, pull_pct REAL, above_hi_pct REAL, green INTEGER,
  vol_x REAL, up_share REAL, top10 REAL, bp REAL, ok INTEGER, why TEXT);
CREATE INDEX IF NOT EXISTS strat_f_evals_ts ON strat_f_evals(ts);"""
EVAL_KEEP_S = 21 * 86400
GECKO_GAP_S = 3.0                 # GeckoTerminal's free API 429s bursts from the droplet: space calls out
GECKO_429_BACKOFF = (4.0, 8.0)    # retry a 429 twice inside the same minute
TICK_BUDGET_S = 45.0              # candle fetches stop 45 s into the minute; the rest go next minute
PREFILTER_UNDER_HI = 0.08         # fetch candles only within 8% of the 15m high...
PREFILTER_RISE = 0.05             # ...and at least +5% over the 60m close low (signal needs >= +15% over the low)
TRIPPED, LAST = "f_kill_tripped", "f_kill_last_trip"
KILL_SQL = "mode='LIVE' AND a_kind='f' AND status='closed' AND closed_at IS NOT NULL"
GECKO = "https://api.geckoterminal.com/api/v2/networks/solana/pools/{pool}/ohlcv/minute"
REASON = {"tp": "f tp", "stop": "f stop", "maxhold": "f max hold"}
EXIT_TEXT = {"f tp": "take profit", "f stop": "stop", "f max hold": "max hold time"}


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
                vol_x=float(s["f.vol_x"]), buy_share=float(s["f.buy_share"]), cooldown=float(s["f.cooldown_s"]))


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
    lq = liq_est(coin.get("liq0"), coin.get("mc_from"), mc)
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
    return dict(bar_ts=ts, tclose=tclose, px=px, mc=mc, liq=lq, age=age, rise=100 * (px / lo - 1),
                pull=100 * (1 - low_after / hi), hi=hi, volx=(b[i][5] / avgv if avgv else None), up=upv / tv), ""


def features(bars, i, P, coin) -> dict:
    """Every entry feature for bar i, without gating (logged to strat_f_evals so live data can tune the rules)."""
    b = bars; ts = b[i][0]; px = b[i][4]
    mc = px * (coin.get("k_mc") or 0)
    out = {"bar_ts": ts, "px": px, "mc": mc, "liq": liq_est(coin.get("liq0"), coin.get("mc_from"), mc) if mc else None,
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
        return "1 h cooldown after a signal"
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
    ret = price / e - 1
    if ret <= -float(s["f.stop_pct"]) / 100:
        st["under"] = st.get("under") or now
    else:
        st["under"] = None
    if st.get("under") is not None and now - st["under"] >= float(s["f.stop_confirm_s"]):
        return "stop"
    if ret >= float(s["f.tp_pct"]) / 100:
        st["tp_seen"] = st.get("tp_seen") or now
        if now - st["tp_seen"] >= float(s["f.tp_backup_s"]):
            return "tp"                       # GMGN's resting take-profit hasn't filled: the desk sells
    else:
        st["tp_seen"] = None
    if now - fill_ts(o) >= float(s["f.max_hold_min"]) * 60:
        return "maxhold"
    return None


def gmgn_tp_scale(s, lamports) -> float:
    """GMGN's profit_stop price_scale is a gain over GMGN's own fill price. The desk's +f.tp_pct is over the cost
    basis (1% GMGN fee + priority/tip on top, as in the backtest), so the resting order sits at the same price."""
    from agents.gmgn_trader import fee_lamports
    over = float(s["gmgn.fee_pct"]) / 100 + (fee_lamports(s) / lamports if lamports else 0.0)
    return round(((1 + float(s["f.tp_pct"]) / 100) * (1 + over) - 1) * 100, 1)


def conditions(s, lamports) -> list[dict]:
    return [{"order_type": "profit_stop", "side": "sell", "price_scale": f"{gmgn_tp_scale(s, lamports):g}", "sell_ratio": "100"},
            {"order_type": "loss_stop", "side": "sell", "price_scale": f"{float(s['f.backstop_pct']):g}", "sell_ratio": "100"}]


def exits_text(s) -> str:
    return (f"sell 100% at +{float(s['f.tp_pct']):g}% (resting GMGN take-profit) · stop -{float(s['f.stop_pct']):g}% "
            f"after {int(float(s['f.stop_confirm_s']))}s below · GMGN backstop -{float(s['f.backstop_pct']):g}% · "
            f"max hold {float(s['f.max_hold_min']):g} min")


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


def counted(c) -> dict:
    r = c.db.one("SELECT started_at FROM nights WHERE id=?", (c.night,))
    since = float((r or {}).get("started_at") or 0)
    rows = c.db.rows(f"SELECT pnl_usd FROM gmgn_orders WHERE {KILL_SQL} AND night=? AND closed_at>=?", (c.night, since))
    return {"net": round(sum(float(x["pnl_usd"] or 0) for x in rows), 2), "closed": len(rows), "since": since}


def tripped(c) -> dict | None:
    t = _meta_dict(c.db, TRIPPED)
    if t and t.get("night") != c.night:
        c.db.set_meta(LAST, t)
        c.db.set_meta(TRIPPED, None)
        return None
    return t


def buy_block(c) -> str | None:
    lim = limit(c.s)
    if lim <= 0:
        return None
    t = tripped(c)
    if t:
        return f"Strat F is off for the day: lost ${-float(t.get('net', 0)):,.2f} of its ${lim:,.0f} daily limit (resets 8 AM CT)"
    n = counted(c)["net"]
    if n <= -lim:
        return f"Strat F hit its ${lim:,.0f} daily loss limit (${n:+,.2f})"
    return None


def kill_note(c) -> str:
    lim = limit(c.s)
    if lim <= 0:
        return "fkill=off"
    t = tripped(c)
    if t:
        return f"fkill=TRIPPED ${float(t.get('net', 0)):+,.2f}/-${lim:g} (off until 8 AM CT)"
    k = counted(c)
    return f"fkill=armed -${lim:g} net=${k['net']:+,.2f} closed={k['closed']}"


async def kill_check(c, push=None) -> str | None:
    lim = limit(c.s)
    if lim <= 0 or tripped(c):
        return None
    k = counted(c)
    if k["net"] > -lim:
        return None
    c.db.set_meta(TRIPPED, {"night": c.night, "net": k["net"], "at": iso(c.clock()), "closed": k["closed"]})
    text = (f"Desk: Strat F kill hit\n"
            f"Strat F lost ${-k['net']:,.2f} today (limit ${lim:,.0f}, realized on-chain over {k['closed']} trade(s)). "
            "No new Strat F buys until the 8 AM CT reset. Open positions keep their take-profit, stop, GMGN backstop "
            "and max hold. A2.0, Strat A and B2.0 are not affected.")
    if push is not None:
        try:
            await push(text)
        except Exception:
            pass
    return text


def _tiers(s) -> str:
    from agents.gmgn_trader import f_tiers, tiers_text
    return tiers_text(f_tiers(s), s["f.min_trade_usd"])


# ---------------- the watcher
class StratF:
    name = "strat_f"

    def __init__(self, ctx, log_files=True, clock=None):
        self.c = ctx
        self.log = make_logger("strat_f", log_files)
        ctx.db.c.executescript(SCHEMA)
        self.last_note = ""
        self.watch: dict = {}            # mint -> coin dict
        self.last_eval: dict = {}        # mint -> last evaluated bar ts
        self.last_sig: dict = {}         # mint -> last signal close time (cooldown)
        self.near = 0
        self.fetched = 0
        self.gecko_stamps: list = []
        self.gecko_429 = 0
        self.last_gecko_err = ""
        self._sleep = asyncio.sleep
        self._wall = clock or time.time
        self.first_signals: list = []

    @property
    def s(self):
        return self.c.s

    def _log(self, *parts):
        self.log.info("\t".join([iso()] + [str(p) for p in parts]))

    def enabled(self) -> bool:
        return bool(self.s["f.enabled"])

    def opens(self):
        from agents.gmgn_trader import ACTIVE
        ph = ",".join("?" * len(ACTIVE))
        return self.c.db.rows(f"SELECT * FROM gmgn_orders WHERE a_kind='f' AND mode='LIVE' AND status IN ({ph}) ORDER BY id", ACTIVE)

    def hb_note(self) -> str:
        n = len(self.opens())
        state = (f"on {self.s['f.mode']}" if self.enabled() else "off (no new buys)")
        return (f"{state} open={n}/{int(self.s['f.max_open'])} tiers={_tiers(self.s)} {kill_note(self.c)} "
                f"watch={len(self.watch)} near={self.near} tp=+{float(self.s['f.tp_pct']):g}%(gmgn) "
                f"stop=-{float(self.s['f.stop_pct']):g}%@{int(float(self.s['f.stop_confirm_s']))}s "
                f"backstop=-{float(self.s['f.backstop_pct']):g}% hold={float(self.s['f.max_hold_min']):g}m"
                + f" candles={self.fetched} g429={self.gecko_429}"
                + (f" gecko_err={self.last_gecko_err[:40]}" if self.last_gecko_err else ""))

    async def push(self, text, mint=None, kind="strat_f"):
        try:
            await self.c.notifier.push(text, None, kind=kind, mint=mint)
        except Exception as e:
            self.c.error("strat_f", "push", str(e)[:200])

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
            for r in self.c.db.rows(f"SELECT mint, MAX(bar_ts) b FROM strat_f_signals WHERE mint IN ({ph}) GROUP BY mint", tuple(keep)):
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
        if liq_est(c.get("liq0"), c.get("mc_from"), mc) < 0.7 * P["liq_min"]:
            return False
        if c.get("top10") is not None and c["top10"] >= P["top10_max"]:
            return False
        if c.get("bp") is not None and c["bp"] > P["bp_max"]:
            return False
        if self.c.clock() - self.last_sig.get(c["mint"], -1e18) < P["cooldown"]:
            return False
        return True

    def _held(self, mint) -> bool:
        return bool(self.c.db.one("SELECT id FROM gmgn_orders WHERE mint=? AND a_kind='f' AND status IN ('submitting','pending','open','exiting')", (mint,)))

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
        if self.c.clock() - self.last_sig.get(c["mint"], -1e18) < P["cooldown"]:
            return "cooldown after a signal"
        return f"est. liq ${liq_est(c.get('liq0'), c.get('mc_from'), mc)/1e3:,.0f}K under ${P['liq_min']/1e3:g}K"

    def feed(self, now=None) -> list:
        """App scanner feed: every coin Strat F is watching, state + reason, mc, liq, time watched."""
        now = now or self.c.clock()
        out = []
        for c in self.watch.values():
            held = self._held(c["mint"])
            out.append({"mint": c["mint"], "name": c.get("name"), "state": "bought" if held else (c.get("state") or "watching"),
                        "why": c.get("why"), "mc": c.get("dex_mc"), "liq": c.get("dex_liq") or (liq_est(c.get("liq0"), c.get("mc_from"), c["dex_mc"]) if c.get("dex_mc") else None),
                        "liqEst": liq_est(c.get("liq0"), c.get("mc_from"), c["dex_mc"]) if c.get("dex_mc") else None,
                        "watchedMin": round((now - c["surge_ts"]) / 60, 1), "leftMin": round(float(self.s["f.watch_h"]) * 60 - (now - c["surge_ts"]) / 60, 1)})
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
            self.gecko_stamps = [t for t in self.gecko_stamps if now - t < 60]
            gap = (now - self.gecko_stamps[-1]) if self.gecko_stamps else 1e9
            if len(self.gecko_stamps) < rpm and gap >= GECKO_GAP_S:
                break
            await self._sleep(max(GECKO_GAP_S - gap, 60 - (now - self.gecko_stamps[0]) + 0.05 if len(self.gecko_stamps) >= rpm else 0, 0.05))
        self.gecko_stamps.append(self._wall())

    async def gecko_bars(self, pool) -> list:
        net = self.c.net
        for k, back in enumerate(GECKO_429_BACKOFF + (None,)):
            await self._gecko_slot()
            r = await net._send(net.http.get(GECKO.format(pool=pool), params={"aggregate": 1, "limit": 100, "currency": "usd", "token": "base"},
                                             headers={"Accept": "application/json"}, timeout=15), 17, "gecko ohlcv")
            if r.status_code == 429 and back is not None:
                self.gecko_429 += 1
                await self._sleep(back)
                continue
            break
        if r.status_code != 200:
            raise RuntimeError(f"gecko ohlcv {r.status_code}")
        d = r.json()
        return clean_bars((((d or {}).get("data") or {}).get("attributes") or {}).get("ohlcv_list") or [])

    async def check_coin(self, c, now):
        """Fetch candles and test every closed bar not yet tested. Returns a signal for the newest bar, if fresh."""
        bars = await self.gecko_bars(c["pool"])
        self.fetched += 1
        c["bars_seen"] = True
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
            sig, why = signal_at(closed, i, P, c, self.last_sig.get(c["mint"], -1e18))
            self._eval_row(c, closed, i, P, why, bool(sig))
            c["state"], c["why"] = ("signal", "breakout") if sig else (state_of(why), why_text(why, P))
            if sig:
                self.last_sig[c["mint"]] = sig["tclose"]      # backtest: the cooldown starts at every signal
                sig["lag"] = now - sig["tclose"]
                out = sig
        self.last_eval[c["mint"]] = closed[-1][0]
        if out and out["lag"] > float(self.s["f.max_signal_age_s"]):
            self._signal_row(c, out, "stale", f"bar closed {out['lag']:.0f}s ago")
            return None
        return out

    def _eval_row(self, c, bars, i, P, why, ok):
        try:
            f = features(bars, i, P, c)
            self.c.db.x("INSERT INTO strat_f_evals(ts,night,mint,name,bar_ts,px,mc,liq_est,dex_liq,age_min,rise_pct,pull_pct,above_hi_pct,"
                        "green,vol_x,up_share,top10,bp,ok,why) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (self.c.clock(), self.c.night, c["mint"], c["name"], f["bar_ts"], f["px"], f["mc"], f["liq"], c.get("dex_liq"),
                         f["age"], f["rise"], f["pull"], f["above"], f["green"], f["volx"], f["up"], c.get("top10"), c.get("bp"),
                         int(ok), why or "signal"))
        except Exception as e:
            self.c.error("strat_f", "eval log", str(e)[:200])

    def prune(self, now):
        if now - getattr(self, "_pruned", 0) > 3600:
            self._pruned = now
            self.c.db.x("DELETE FROM strat_f_evals WHERE ts<?", (now - EVAL_KEEP_S,))

    def _signal_row(self, c, sig, action, reason, oid=None, info=None):
        self.c.db.x("INSERT INTO strat_f_signals(ts,night,mint,name,bar_ts,px,mc,liq_est,age_min,rise_pct,pull_pct,hi,vol_x,up_share,"
                    "lag_s,mode,action,reason,order_id,info) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (self.c.clock(), self.c.night, c["mint"], c["name"], sig["bar_ts"], sig["px"], sig["mc"], sig["liq"], sig["age"],
                     sig["rise"], sig["pull"], sig["hi"], sig["volx"], sig["up"], sig.get("lag"), self.s["f.mode"], action, reason,
                     oid, json.dumps(info) if info else None))
        c["state"] = {"bought": "bought", "paper": "signal (paper)", "stale": "skipped", "off": "skipped"}.get(action, "skipped")
        c["why"] = reason if action != "bought" else f"order #{oid}"
        self._log("signal", c["mint"], c["name"], action, reason, f"px={sig['px']:.10g}", f"mc={sig['mc']:.0f}",
                  f"liq_est={sig['liq']:.0f}", f"rise={sig['rise']:.1f}%", f"pull={sig['pull']:.1f}%",
                  f"volx={(sig['volx'] or 0):.2f}", f"up={sig['up']:.2f}", f"lag={(sig.get('lag') or 0):.0f}s")

    def buy_info(self, c, sig) -> dict:
        """Cheap facts logged at buy time: DexScreener liquidity / txns, the auditor's mint, freeze and LP lock."""
        info = {"dexLiq": c.get("dex_liq"), "dexPx": c.get("dex_px"), "txns": c.get("txns"), "sigPx": sig["px"],
                "mc": sig["mc"], "liqEst": sig["liq"], "barTs": sig["bar_ts"], "lagS": round(sig.get("lag") or 0, 1)}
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
        why = buy_block(self.c)
        if why:
            return self._signal_row(c, sig, "refused", why)
        if len(self.opens()) >= int(s["f.max_open"]):
            return self._signal_row(c, sig, "refused", f"{int(s['f.max_open'])} Strat F positions already open")
        g = getattr(self.c, "gmgn", None)
        if g is None:
            return self._signal_row(c, sig, "refused", "no GMGN client")
        info = self.buy_info(c, sig)
        res = await g.f_buy(c["mint"], c["name"], c.get("symbol"), c.get("dex_px") or sig["px"], c.get("dex_liq"), sig["mc"], info)
        st = (res or {}).get("status")
        oid = (res or {}).get("order_id")
        if st in ("open", "pending"):
            o = self.c.db.one("SELECT * FROM gmgn_orders WHERE id=?", (oid,)) if oid else None
            fill = num((o or {}).get("entry_price"))
            if fill:
                info["fillPx"] = fill
                info["fillVsSignalPct"] = round(100 * (fill / sig["px"] - 1), 2)
                if o:
                    self.c.db.x("UPDATE gmgn_orders SET f_info=? WHERE id=?", (json.dumps(info), oid))
            self._signal_row(c, sig, "bought", st, oid, info)
            self._log("buy", c["mint"], c["name"], f"#{oid}", f"sig={sig['px']:.10g}", f"fill={fill or 0:.10g}",
                      f"vs_signal={info.get('fillVsSignalPct')}%", f"dex_liq={c.get('dex_liq')}", f"txns={c.get('txns')}",
                      f"mint={info.get('mintAuth')}", f"freeze={info.get('freezeAuth')}", f"lp={info.get('lpLockedPct')}")
        else:
            self._signal_row(c, sig, "refused", str((res or {}).get("reason") or st or "no result")[:200], oid, info)

    async def tick(self, now=None):
        now = now or self.c.clock()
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
        start = self._wall()
        for c in cands:
            ok, why = self.wants_bars(c, self.c.clock())
            if not ok:
                c["state"], c["why"] = ("waiting for breakout" if "15m high" in why else "waiting for rise"), why
                continue
            if self._wall() - start > TICK_BUDGET_S:
                c["state"], c["why"] = "watching", "candles next minute (Gecko rate limit)"
                continue
            try:
                sig = await self.check_coin(c, self.c.clock())
                self.last_gecko_err = ""
            except Exception as e:
                self.last_gecko_err = f"{type(e).__name__} {str(e)[:60]}"
                self._log("gecko", c["mint"], self.last_gecko_err)
                continue
            if sig:
                if self.s["f.mode"] == "LIVE" and self.enabled():
                    await self.push(f"Strat F · {c['name']} passed the scanner: breakout signal · LIVE\n"
                                    f"Up {sig['rise']:.0f}% from the {int(self.s['f.rise_win_min'])}m low, {sig['pull']:.1f}% pullback, green close "
                                    f"above the {int(self.s['f.brk_win_min'])}m high on {(sig['volx'] or 0):.1f}x volume · MC ${sig['mc']/1e6:.2f}M · "
                                    f"est. liq ${sig['liq']/1e3:.0f}K · buying at the next candle", mint=c["mint"])
                await self.act(c, sig)

    async def _announce_online(self):
        """One-shot 'Strat F online' push (meta f_online_announce), so the owner sees notifications work."""
        if not self.c.db.meta("f_online_announce"):
            return
        self.c.db.set_meta("f_online_announce", None)
        s = self.s
        await self.push(f"Strat F online · {'LIVE' if s['f.mode'] == 'LIVE' and self.enabled() else s['f.mode'] if self.enabled() else 'OFF'}\n"
                        f"Watching {len(self.watch)} surge coins. Tickets {_tiers(s)} (the first the wallet covers), max {int(s['f.max_open'])} open, "
                        f"daily loss limit ${limit(s):g}. {exits_text(s)}.")

    async def loop(self):
        while True:
            try:
                await kill_check(self.c, push=lambda t: self.push(t, kind="alert"))
                if self.enabled():
                    await self.tick()
                    self.c.db.set_meta("f_feed", {"ts": self.c.clock(), "near": self.near, "rows": self.feed()[:80]})
                self.last_note = self.hb_note()
                await self._announce_online()
                self.c.hb("strat_f", self.last_note)
            except Exception as e:
                self.c.error("strat_f", "loop", str(e)[:300])
                self.c.hb("strat_f", f"error {type(e).__name__}")
            now = self._wall()
            await self._sleep(60 - (now % 60) + 8)            # ~8 s after each minute closes


# ---------------- app
def scorecard(c, limit_n=30) -> dict:
    s = c.s
    rows = c.db.rows("SELECT * FROM gmgn_orders WHERE mode='LIVE' AND a_kind='f' AND status NOT IN ('refused','failed') ORDER BY id DESC LIMIT 400")
    closed = [r for r in rows if r["status"] == "closed" and r.get("pnl_usd") is not None]
    opens = [r for r in rows if r["status"] in ("submitting", "pending", "open", "exiting")]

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
    k = counted(c)
    t = tripped(c) if limit(s) > 0 else None
    sig = c.db.rows("SELECT ts, mint, name, action, reason, px, mc FROM strat_f_signals ORDER BY id DESC LIMIT 15")
    sf = getattr(c, "strat_f", None)
    fm = _meta_dict(c.db, "f_feed") or {}
    fresh = bool(s["f.enabled"]) and c.clock() - float(fm.get("ts") or 0) < 300
    feed = sf.feed() if sf is not None and sf.watch else (fm.get("rows") or [] if fresh else [])
    return {"enabled": bool(s["f.enabled"]), "mode": s["f.mode"],
            "live": bool(s["f.enabled"]) and s["f.mode"] == "LIVE",
            "tradeUsd": float(s["f.trade_usd"]), "tiers": _tiers(s), "maxOpen": int(s["f.max_open"]),
            "today": stats([r for r in closed if r["night"] == c.night]), "all": stats(closed),
            "open": [view(o) for o in opens], "closed": [view(o) for o in closed[:limit_n]],
            "kill": {"limitUsd": limit(s), "netUsd": k["net"], "closed": k["closed"], "tripped": t,
                     "since": iso(k["since"]) if k.get("since") else None},
            "exits": exits_text(s),
            "entry": (f"surge coins, mc ${float(s['f.min_mc_usd'])/1e6:g}M-${float(s['f.max_mc_usd'])/1e6:g}M, est. liquidity "
                      f"${float(s['f.min_liq_usd'])/1e3:g}k+, up {float(s['f.rise_pct']):g}% from the {int(s['f.rise_win_min'])}m low, "
                      f"{float(s['f.pull_pct']):g}% pullback, green 1m close above the {int(s['f.brk_win_min'])}m high on "
                      f"{float(s['f.vol_x']):g}x volume"),
            "signals": [{"ts": iso(r["ts"]), "mint": r["mint"], "name": r["name"], "action": r["action"],
                         "reason": r["reason"], "px": r["px"], "mc": r["mc"]} for r in sig],
            "feed": feed[:60], "watching": len(feed), "near": sf.near if sf is not None and sf.watch else (fm.get("near") or 0 if fresh else 0),
            "feedAt": iso(fm["ts"]) if fm.get("ts") else None,
            "note": "Real money. Closed P&L from the chain; open % is a price estimate. Today resets at 8 AM CT."}
