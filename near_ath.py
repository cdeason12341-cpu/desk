"""DECISION 157 (owner t890s3262): Wide Dip and Hot Dip skip a buy when the signal price is within desk.near_ath_skip_pct of the
coin's all-time high. Matches the T873 backtest rule (/workspace/stopbt/t873/df.py near_high(kind="ath")):

    skip when  signal price >= ATH x (1 - pct/100)

  signal price = the signal bar's CLOSE (live: sig["px"], the pool price at the close for an early buy)
  ATH          = the highest HIGH the coin has printed up to and including the signal bar. The backtest took it over the coin's whole
                 1m history; live it is the highest daily-candle high of the pool (GeckoTerminal ohlcv/day, one call, whole pool life)
                 combined with the recent 1m candle highs the desk already holds and the signal price itself.
  NOT the 60-bar-high variant ("recent60"), which the T873 notes show is weaker.

Missing data: the backtest never traded a coin without bars, and for short histories it used whatever history existed. Live, if the
daily candles cannot be fetched (Gecko 429 / timeout / no data) and no recent cache exists, the ATH is UNKNOWN and the gate FAILS OPEN:
the buy proceeds exactly as before this rule and the unknown is logged. A partial (100-minute) ATH is never used on its own, because a
breakout bar is almost always near its own 100-minute high and would skip nearly every signal.

Pure helpers only; the fetch and the gate wiring live in strat_f.StratF.
"""
from __future__ import annotations
import math

SETTING = "desk.near_ath_skip_pct"
DEFAULT_PCT = 10.0
REASON_PREFIX = "near all-time high"


def skip_pct(s) -> float:
    try:
        v = float(s[SETTING])
    except Exception:
        return DEFAULT_PCT
    return v if math.isfinite(v) and v > 0 else 0.0


def _f(v):
    try:
        v = float(v)
        return v if math.isfinite(v) and v > 0 else None
    except (TypeError, ValueError):
        return None


def day_high(ohlcv) -> float | None:
    """Highest high in a GeckoTerminal ohlcv list ([ts, o, h, l, c, v] rows). Unknown (None) when there is no usable row.
    No wick clamp: a real intraday spike that fell back is the all-time high, and a bad tick only makes the ATH higher, which
    can only let a buy through (the same as before this rule)."""
    hs = [_f(r[2]) for r in ohlcv or [] if isinstance(r, (list, tuple)) and len(r) >= 3]
    hs = [h for h in hs if h]
    return max(hs) if hs else None


def recent_high(hist) -> float | None:
    """Highest high in the desk's recent candle history c['hist'] = [(ts, close, high), ...]."""
    hs = [_f(x[2]) for x in hist or [] if len(x) >= 3]
    hs = [h for h in hs if h]
    return max(hs) if hs else None


def verdict(px, day_hi, hist, pct, src="") -> dict:
    """status: 'off' | 'pass' | 'skip' | 'unknown'. Unknown (no daily-candle ATH) never blocks."""
    res = {"status": "off", "pct": float(pct or 0), "src": src}
    if not pct or float(pct) <= 0:
        return res
    px = _f(px)
    if not px:
        res.update(status="unknown", reason="no signal price")
        return res
    if not _f(day_hi):
        res.update(status="unknown", px=px, reason="all-time high unknown (no daily candles); not blocking")
        return res
    hi = max(_f(day_hi), recent_high(hist) or 0.0, px)
    below = 100.0 * (1.0 - px / hi)
    res.update(px=px, athHi=hi, belowPct=round(below, 2))
    if px >= hi * (1.0 - float(pct) / 100.0):
        res.update(status="skip", reason=f"{REASON_PREFIX}: price is {below:.1f}% below the high, needs more than {float(pct):g}%")
    else:
        res.update(status="pass", reason=f"{below:.1f}% below the all-time high (needs more than {float(pct):g}%)")
    return res


def skip_reason(res) -> str | None:
    return str(res.get("reason")) if (res or {}).get("status") == "skip" else None


def need_text(pct) -> str:
    if not pct or float(pct) <= 0:
        return "off"
    return f"more than {float(pct):g}% below the all-time high"


def row_value(res, pct) -> tuple[str, bool | None, float | None]:
    """(value text, pass, below-% for the bar) for the checklist row."""
    if not pct or float(pct) <= 0:
        return "off", True, None
    if not res:
        return "checked at buy", None, None
    st = res.get("status")
    if st in ("pass", "skip"):
        b = float(res.get("belowPct") or 0.0)
        return f"{b:.1f}% below the all-time high", st == "pass", max(0.0, b)
    return "unknown, not blocking", None, None
