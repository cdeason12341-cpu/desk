"""DECISION 139 (owner t768s2681): Quick Flip rug protection. Pure helpers, no I/O.

1. Drain exit: a position whose pool lost its live price (pool/websocket read failed after it worked) and/or whose
   DexScreener SOL-side reserve collapsed is market-sold at once, confirmed on two sources at one tick or on
   one source over two ticks (DRAIN_TICK_GAP_S apart).
2. TP backup: the desk's +TP market sell may only fire on a live on-chain pool / websocket price. A DexScreener or
   GMGN-quote price (what the desk falls back to when the pool reads 'empty reserves') never triggers it.
"""
from __future__ import annotations

LIVE_SRC = ("pool", "ws")          # fastprice sources read straight from the pool account(s)
DRAIN_ABS_USD = 25.0               # SOL side under this is dust, whatever the entry size was
DRAIN_FRAC = 0.10                  # ...or under this share of the SOL side seen at entry
DRAIN_TICK_GAP_S = 4.0             # two ticks of one source must be at least this far apart
DEX_LIQ_MAX_AGE_S = 25.0           # a DexScreener reserve read older than this is not evidence


def live_src(src) -> bool:
    return bool(src) and str(src).split(":")[0] in LIVE_SRC


def tp_allowed(src) -> bool:
    """The desk's backup take-profit sell needs a live pool / websocket price."""
    return live_src(src)


def entry_sol_usd(o) -> float | None:
    """SOL-side pool reserve (USD) at entry: the buy's own reading, else half the DexScreener liquidity."""
    import json
    try:
        info = json.loads(o.get("f_info") or "{}")
    except (TypeError, ValueError):
        info = {}
    v = info.get("solReserveUsd")
    if v:
        return float(v)
    liq = info.get("dexLiq") or info.get("liqEst")
    return float(liq) / 2.0 if liq else None


def drain_check(st: dict, now: float, src, sol_usd_now, entry_usd) -> str | None:
    """Feed one tick into the per-order state `st`. -> reason text when the drain is confirmed, else None.
    Sources: 'pool' = the live pool price was readable earlier and is not now; 'liq' = DexScreener's SOL-side reserve
    is below max(DRAIN_ABS_USD, DRAIN_FRAC x entry reserve)."""
    if live_src(src):
        st["had_live"] = True
    bad = []
    if (not live_src(src)) and st.get("had_live"):
        bad.append("pool price lost")
    if sol_usd_now is not None:
        floor = max(DRAIN_ABS_USD, DRAIN_FRAC * (entry_usd or 0.0))
        if sol_usd_now < floor:
            bad.append(f"SOL side ${sol_usd_now:,.2f} under ${floor:,.2f}")
    if not bad:
        st["drain_first"] = None
        return None
    if len(bad) >= 2:
        return " + ".join(bad)
    first = st.get("drain_first")
    if first is None or first[0] != bad[0].split(" ")[0]:
        st["drain_first"] = (bad[0].split(" ")[0], now)
        return None
    if now - first[1] >= DRAIN_TICK_GAP_S:
        return f"{bad[0]} on 2 ticks"
    return None
