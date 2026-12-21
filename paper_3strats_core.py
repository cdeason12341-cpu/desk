"""D218: three independent Solana PAPER strategies (owner spec t1138ua0, Dec 20 2026). Core logic, no network.

Strategies: pullback (Momentum Pullback, priority), reclaim (Liquidity Sweep Reversal), breakout (Volume Breakout).
signals(w) and run(b, i, delay) are copied verbatim from the owner's offline replay.py, so the rules are identical.
PAPER ONLY: no orders, no wallet, no signing, no GMGN, no Helius.
"""
from __future__ import annotations
import statistics as st

STRATS = ("pullback", "reclaim", "breakout")
MODES = ("forward_bar_1m", "forward_bar_2m", "forward_quote")
TICKET = 10.0
LATE_START = 1795996800          # Nov 30 2026 00:00 UTC, as in replay.py


def signals(w):
    # 11 completed consecutive minutes
    t,o,h,l,c,v=w[-1]
    prev=w[:-1]
    high=max(b[2] for b in prev)
    low=min(b[3] for b in prev)
    med=st.median(b[5] for b in prev)
    if min(b[5] for b in w)<=0 or v<1000 or med<500 or c<=o:return []
    names=[]
    if c>high and v>=1.5*med and c/o<1.20:names.append('breakout')
    if l<low<c and c>=l*1.08 and v>=med:names.append('reclaim')
    if w[5][4]>w[0][1]*1.15 and .75<=c/high<=.90 and c>w[-2][2]:names.append('pullback')
    return names


def run(b,i,delay):
    # wait one or two complete minutes after signal, then fill at open
    j=i+1+delay
    if j>=len(b) or b[j][0]!=b[i][0]+60*(delay+1):return None
    p=b[j][1]
    if p<b[i][4]*.95 or p>b[i][4]*1.05:return None
    peak=p
    for k in range(j,j+15):
        if k>=len(b) or b[k][0]!=b[j][0]+60*(k-j):return 0,'gap'
        c=b[k][4];peak=max(peak,c)
        reason='stop' if c<=p*.88 else 'trail' if peak>=p*1.20 and c<=peak*.90 else 'time' if k==j+14 else ''
        if reason:
            x=k+1+delay
            if x>=len(b) or b[x][0]!=b[k][0]+60*(delay+1):return 0,'gap'
            return min(b[x][1],c*1.05)/p,reason


def window_ok(b, i, migrated_at, first_seen):
    """Same window rule as replay.py main(): 11 consecutive bars, after migration AND discovery, within the first hour."""
    if i < 10:
        return False
    t = b[i][0]
    if t - 600 < max(migrated_at, first_seen if first_seen else migrated_at) or t - migrated_at > 3600:
        return False
    w = b[i - 10:i + 1]
    return not any(y[0] - x[0] != 60 for x, y in zip(w, w[1:]))


def first_signals(b, migrated_at, first_seen):
    """[(i, t, strategy)] first signal per strategy per mint, in bar order (replay.py semantics)."""
    seen, out = set(), []
    for i in range(10, len(b)):
        if not window_ok(b, i, migrated_at, first_seen):
            continue
        for s in signals(b[i - 10:i + 1]):
            if s in seen:
                continue
            seen.add(s)
            out.append((i, b[i][0], s))
    return out


def net_usd(r, cost):
    """replay.py cost math: $10 * (r * (1-cost)/(1+cost) - 1)."""
    return TICKET * (r * (1 - cost) / (1 + cost) - 1)


# ---------------------------------------------------------------- bar-delay scenario with skip reasons
def entry_eval(bars, t_sig, c_sig, delay):
    """bars: {minute_start: [t,o,h,l,c,v]}. Returns (status, info).
    status 'pending' (fill bar not final yet), 'skip', or 'filled'. Mirrors run()'s entry test."""
    t_fill = t_sig + 60 * (delay + 1)
    fb = bars.get(t_fill)
    # run() indexes j = i + 1 + delay in the list and checks its timestamp, so every bar from i+1 to j must exist
    if fb is None or any((t_sig + 60 * n) not in bars for n in range(1, delay + 2)):
        return "missing", {"reason": "missing_entry_bar", "t_fill": t_fill}
    p = fb[1]
    if p < c_sig * .95 or p > c_sig * 1.05:
        return "skip", {"reason": "entry_outside_5pct", "t_fill": t_fill, "fill_open": p,
                        "ratio": p / c_sig if c_sig else None}
    return "filled", {"t_fill": t_fill, "fill_open": p}


def exit_step(bars, t_fill, p, k_idx, peak):
    """Evaluate monitored bar k = t_fill + 60*k_idx (k_idx 0..14). Returns (state, info, peak).
    state: 'gap' (bar missing), 'hold', or 'trigger' with reason and trigger close."""
    tk = t_fill + 60 * k_idx
    bar = bars.get(tk)
    if bar is None:
        return "gap", {"reason": "gap", "gap_bar": tk}, peak
    c = bar[4]
    peak = max(peak, c)
    reason = 'stop' if c <= p * .88 else 'trail' if peak >= p * 1.20 and c <= peak * .90 else 'time' if k_idx == 14 else ''
    if reason:
        return "trigger", {"reason": reason, "k_bar": tk, "trigger_close": c, "k_idx": k_idx}, peak
    return "hold", {}, peak


def exit_fill(bars, k_bar, c_trig, p, delay):
    """Exit at open of bar x = k + 1 + delay, capped at +5% over the trigger close. Missing -> gap."""
    tx = k_bar + 60 * (delay + 1)
    xb = bars.get(tx)
    # same list-index semantics as run(): every bar from k+1 to x must exist
    if xb is None or any((k_bar + 60 * n) not in bars for n in range(1, delay + 2)):
        return "gap", {"reason": "gap", "gap_bar": tx}
    px = min(xb[1], c_trig * 1.05)
    return "closed", {"t_exit": tx, "exit_open": xb[1], "exit_px": px, "r": px / p}


def simulate_bar(bars, t_sig, c_sig, delay):
    """Whole bar-delay trade on a dict of finalized bars (used by tests / offline checks)."""
    stt, info = entry_eval(bars, t_sig, c_sig, delay)
    if stt != "filled":
        return {"status": "skipped", **info}
    p = info["fill_open"]; peak = p
    out = {"status": "closed", **info, "entry_px": p}
    for k_idx in range(15):
        s, inf, peak = exit_step(bars, info["t_fill"], p, k_idx, peak)
        if s == "gap":
            return {**out, "status": "closed", "exit_reason": "gap", "r": 0.0, **inf}
        if s == "trigger":
            s2, inf2 = exit_fill(bars, inf["k_bar"], inf["trigger_close"], p, delay)
            if s2 == "gap":
                return {**out, **inf, "exit_reason": "gap", "r": 0.0, **inf2}
            return {**out, **inf, **inf2, "exit_reason": inf["reason"]}
    return {**out, "status": "open"}


# ---------------------------------------------------------------- executable-quote scenario
def quote_net(sol_in_lamports, sol_out_lamports, fee_buy_lamports, fee_sell_lamports, sol_usd):
    """Net USD of a quote round trip. Jupiter outAmount already includes DEX/AMM fees and price impact, so only the
    explicit network + priority fees are subtracted (no extra percentage cost)."""
    spent = (sol_in_lamports + fee_buy_lamports) / 1e9 * sol_usd
    got = (sol_out_lamports - fee_sell_lamports) / 1e9 * sol_usd
    return got - spent


class QuoteMonitor:
    """Exit triggers for the real-time quote scenario, same rules as run(): monitored closes are the 15 minute bars
    starting with the first full minute after the signal bar (j = i + 1, i.e. delay 0); p = executable entry price
    (USD per token from the buy quote)."""
    def __init__(self, t_first, p):
        self.t_first, self.p, self.peak, self.k = t_first, p, p, 0

    def on_close(self, t_bar, close):
        """Feed the finalized bar for minute t_first + 60*k in order. Returns reason or '' (hold) or 'gap'."""
        if t_bar != self.t_first + 60 * self.k:
            return "gap"
        self.peak = max(self.peak, close)
        p = self.p
        reason = 'stop' if close <= p * .88 else 'trail' if self.peak >= p * 1.20 and close <= self.peak * .90 else 'time' if self.k == 14 else ''
        self.k += 1
        return reason


# ---------------------------------------------------------------- metrics
def max_drawdown(pnls):
    eq = peak = dd = 0.0
    for x in pnls:
        eq += x
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    return dd


def summarize(trades, pnl_key="net_025"):
    """trades: closed trades in exit order, each with pnl_key."""
    pn = [t[pnl_key] for t in trades]
    n = len(pn)
    if not n:
        return {"trades": 0, "wins": 0, "win_rate": None, "net": 0.0, "max_dd": 0.0, "net_ex_best": 0.0}
    wins = sum(1 for x in pn if x > 0)
    return {"trades": n, "wins": wins, "win_rate": wins / n, "net": sum(pn), "max_dd": max_drawdown(pn),
            "net_ex_best": sum(pn) - max(pn)}
