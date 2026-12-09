"""DECISION 145: detect-lag buy cap and sell-retry / 429 robustness. Pure helpers, no I/O.

1. Refuse a Wide Dip / Hot Dip buy when seconds since the signal candle closed already exceed
   f.max_detect_lag_s / hd.max_detect_lag_s (default 15; 0 = off). Does not change TP, stop, vx, guard, or size.
2. Sell-retry cap: honor a 429 / rate-limit ban (no tight retry), check the token balance before
   another market_sell, cap the loop at N attempts or M seconds, then at most one wider-slip sell,
   then freeze further automatic sells on that mint and page a human. Repair notes stay short.
   A pre-existing runaway repair log (the still-open Quick Flip loops) is frozen immediately;
   it does not get a burst of "final" sells after a restart.
   DECISION 148: the sell-frozen page is persisted per position and sent only once.
"""
from __future__ import annotations
import re

DEFAULT_MAX_DETECT_LAG_S = 15.0
DEFAULT_SELL_RETRY_MAX = 5
DEFAULT_SELL_RETRY_MAX_S = 180.0
DEFAULT_SELL_FINAL_SLIPPAGE_PCT = 40
REPAIR_LOG_MAX = 500
EXHAUSTED_REPAIR_LEN = 2000
DUST_DIV = 1000

FROZEN_MARK = "sell_frozen"
FINAL_MARK = "sell_final_attempt"
DUST_MARK = "closed_dust"
SELL_SINCE_RE = re.compile(r"sell_fail_since=(\d+(?:\.\d+)?)")
FAILED_RE = re.compile(r"market_sell failed| sell failed", re.I)

INSUFFICIENT_MARKERS = ("InsufficientBalance", "insufficient balance", "Insufficient balance")
RATE_LIMIT_MARKERS = (
    "RATE_LIMIT_BANNED", "RATE_LIMIT", "GateClosed", "GATE_CLOSED",
    "Too Many Requests", "status 429", "HTTP 429", " 429 ",
)

LABEL = {"f": "Wide Dip", "hd": "Hot Dip", "qf": "Desk", "yc": "Young Coin", "yca": "YC Aggressive", "cpy": "Copy A7NPQ", "mom": "Momentum"}   # DECISION 156 / 167 / 170


def alert_label(a_kind) -> str:
    return LABEL.get(a_kind or "", "Desk")


def detect_lag_s(info, now=None) -> float | None:
    """Seconds after the signal candle closed, measured at `now`. None if unknown (do not refuse)."""
    import time
    now = time.time() if now is None else float(now)
    info = info or {}
    t = info.get("t") or {}
    lag_s = info.get("lagS")
    if t.get("detect") is not None and lag_s is not None:
        return (now - float(t["detect"])) + float(lag_s)
    if info.get("barTs") is not None:
        return now - (float(info["barTs"]) + 60.0)
    if lag_s is not None:
        return float(lag_s)
    return None


def detect_lag_blocked(lag, limit) -> str | None:
    """Reason to refuse the buy, or None. limit <= 0 disables the cap. Unknown lag is not a refuse."""
    try:
        lim = float(limit or 0)
    except (TypeError, ValueError):
        return None
    if lim <= 0 or lag is None:
        return None
    try:
        lag = float(lag)
    except (TypeError, ValueError):
        return None
    if lag > lim + 1e-9:
        return f"detect lag {lag:.0f}s over the {lim:g}s limit"
    return None


def lag_skip_alert(label, name, why) -> str:
    return f"{label}: skipped {name}: {why}"


def first_fail_ts(repair, mem_ts=None) -> float | None:
    m = SELL_SINCE_RE.search(repair or "")
    if m:
        return float(m.group(1))
    return mem_ts


def failed_sell_count(repair) -> int:
    return len(FAILED_RE.findall(repair or ""))


def already_frozen(repair) -> bool:
    return FROZEN_MARK in (repair or "")


def already_alerted(row) -> bool:
    """True if this position has already been paged for a sell-freeze (persisted, survives restarts)."""
    try:
        v = (row or {}).get("frozen_alerted_at")
        return v is not None and v != "" and float(v) > 0
    except (TypeError, ValueError):
        return False


def should_page_freeze(row) -> bool:
    """Alert only the first time a position becomes frozen. Never again, including after a restart.

    Bags already marked sell_frozen without a stamp (pre-DECISION 148) are treated as already paged
    so a deploy or restart does not re-flood the owner.
    """
    if already_alerted(row):
        return False
    if already_frozen((row or {}).get("repair") or ""):
        return False
    return True


def already_final(repair) -> bool:
    return FINAL_MARK in (repair or "")


def sell_retry_phase(repair="", attempts=0, first_fail_ts=None, now=None, max_n=DEFAULT_SELL_RETRY_MAX,
                     max_s=DEFAULT_SELL_RETRY_MAX_S) -> str:
    """'ok' (retry with backoff), 'final' (one wider-slip sell), or 'frozen' (no more automatic sells).

    A pre-D145 runaway repair (already long, or already at/over max_n logged failures) is frozen
    immediately so a restart does not fire a burst of final sells on every stuck mint.
    """
    repair = repair or ""
    if already_frozen(repair) or already_final(repair):
        return "frozen"
    # Pre-D145 runaway logs (tens of thousands of characters) skip the final sell so a
    # restart does not burst swaps on every stuck mint. A short log that already hit
    # max_n failures (or the time window, or the in-memory attempt count) gets one final.
    if len(repair) >= EXHAUSTED_REPAIR_LEN:
        return "frozen"
    elapsed = (float(now) - float(first_fail_ts)) if (now is not None and first_fail_ts is not None) else 0.0
    n_logged = failed_sell_count(repair)
    if int(attempts or 0) >= int(max_n) or n_logged >= int(max_n) or elapsed >= float(max_s):
        return "final"
    return "ok"


def _trim(text, max_len=REPAIR_LOG_MAX) -> str:
    text = text or ""
    if len(text) <= max_len:
        return text
    keep = max(40, max_len // 5)
    return text[:keep] + " … " + text[-(max_len - keep - 3):]


def repair_append(old, note, now=None, max_len=REPAIR_LOG_MAX) -> str:
    """Append a short note at most once; never grow past max_len. Stamps sell_fail_since= on the first fail."""
    old = old or ""
    note = (note or "").strip()
    if note and note in old:
        out = old
    else:
        out = (old + (" " if old and not old.endswith(" ") else "") + note).strip() if note else old
    if now is not None and "sell_fail_since=" not in out:
        out = (out + f" sell_fail_since={int(float(now))}").strip()
    return _trim(out, max_len)


def mark_final(repair, now=None) -> str:
    if already_final(repair) or already_frozen(repair):
        return repair_append(repair, "", now=now)
    return repair_append(repair, FINAL_MARK, now=now)


def mark_frozen(repair, now=None) -> str:
    if already_frozen(repair):
        return repair_append(repair, "", now=now)
    return repair_append(repair, FROZEN_MARK, now=now)


def mark_dust(repair, now=None) -> str:
    return repair_append(repair, DUST_MARK, now=now)


def is_dust(held, bought=None, dust_div=DUST_DIV) -> bool:
    if held is None:
        return False
    try:
        held = int(held)
    except (TypeError, ValueError):
        return False
    if held <= 0:
        return True
    if bought:
        try:
            bought = int(bought)
        except (TypeError, ValueError):
            return False
        if bought > 0:
            return held <= max(1, bought // int(dust_div))
    return False


def balance_before_retry(held, bought=None, dust_div=DUST_DIV) -> str:
    """'unknown' | 'none_held' | 'dust' | 'held'. Never treat a missing read as flat."""
    if held is None:
        return "unknown"
    try:
        held = int(held)
    except (TypeError, ValueError):
        return "unknown"
    if held <= 0:
        return "none_held"
    if is_dust(held, bought, dust_div):
        return "dust"
    return "held"


def is_insufficient(err) -> bool:
    s = str(err or "")
    return any(m in s for m in INSUFFICIENT_MARKERS)


def is_rate_limited(err) -> bool:
    s = str(err or "")
    if any(m in s for m in RATE_LIMIT_MARKERS):
        return True
    # bare "429" only when it looks like an HTTP / GMGN rate-limit, not a random id
    if re.search(r"(?:status|http|error|code)[^\d]{0,8}429\b", s, re.I):
        return True
    return False


def after_sell_failure(err, held, bought=None) -> str:
    """What to do after a failed market_sell. Paper / dry-run against recorded error strings.

    closed_dust: wallet is empty or dust — stop retrying, do not assume a missing read is flat.
    honor_429: stop the tight loop; sleep the advertised / gate window; do not send another sell in it.
    retry: a real position is still held (or the error is a plain swap fail).
    """
    state = balance_before_retry(held, bought)
    if is_insufficient(err) or state in ("none_held", "dust"):
        if state in ("none_held", "dust"):
            return "closed_dust"
        if state == "unknown":
            return "honor_429" if is_rate_limited(err) else "retry"
        return "retry"
    if is_rate_limited(err):
        return "honor_429"
    if state == "unknown":
        return "retry"
    return "retry"


def freeze_alert(label, name, reason=None) -> str:
    """New alerts use the Wide Dip / Hot Dip / Desk prefix plus the event headline."""
    headline = f"{label}: sell frozen on {name}"
    extra = f" {reason}" if reason else ""
    return (headline + "\nMarket sells failed or ran past the retry cap." + extra +
            " The wallet may still hold it. Sell it on GMGN; automatic sells on this mint are frozen.")


def final_sell_slippage(s, default=DEFAULT_SELL_FINAL_SLIPPAGE_PCT) -> int:
    try:
        v = int(float((s or {}).get("risk.sell_final_slippage_pct") or default))
    except (TypeError, ValueError):
        v = int(default)
    return max(1, min(90, v))
