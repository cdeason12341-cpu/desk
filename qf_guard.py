"""DECISION 139 (owner t768s2681): Quick Flip rug protection, plus the DECISION 154 name guard.

Drain/TP helpers are pure (no I/O). name_guard_blocked reads gmgn_orders.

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



def norm_text(s) -> str:
    """Case- and whitespace-insensitive key for a coin name or symbol."""
    return "".join((s or "").split()).casefold()


def name_or_symbol_match(name, symbol, other_name, other_symbol) -> str | None:
    """'name' or 'symbol' when the two coins share a non-empty normalized name or symbol."""
    n, sy = norm_text(name), norm_text(symbol)
    on, osy = norm_text(other_name), norm_text(other_symbol)
    if n and on and n == on:
        return "name"
    if sy and osy and sy == osy:
        return "symbol"
    return None


_QF_OPEN = ("submitting", "pending", "open", "exiting")


def is_sell_frozen(row) -> bool:
    return "sell_frozen" in (row.get("repair") or "")


def is_openish(row) -> bool:
    return (row.get("status") or "") in _QF_OPEN


def is_losing_closed(row) -> bool:
    if (row.get("status") or "") != "closed":
        return False
    pnl = row.get("pnl_usd")
    if pnl is not None:
        return float(pnl) < 0
    pct = row.get("pct")
    return pct is not None and float(pct) < 0


def _event_ts(row) -> float:
    if is_openish(row):
        return float(row.get("filled_at") or row.get("ts") or 0)
    return float(row.get("closed_at") or row.get("filled_at") or row.get("ts") or 0)


def name_guard_reason(row, which: str, now: float) -> str:
    label = row.get("name") or row.get("symbol") or (row.get("mint") or "")[:8]
    bits = []
    if row.get("id") is not None:
        bits.append(f"#{row['id']}")
    if is_openish(row):
        bits.append("open, sell-frozen" if is_sell_frozen(row) else "open")
    else:
        pnl = row.get("pnl_usd")
        ago = max(0.0, (now - _event_ts(row)) / 3600.0)
        bits.append(f"lost ${abs(float(pnl)):.2f}" if pnl is not None else "lost")
        bits.append(f"{ago:.1f}h ago")
    return f"same {which} as {label} ({', '.join(bits)})"


def name_guard_hit(rows, name, symbol, mint, now, hours) -> str | None:
    """First matching open/frozen (any age) or losing-closed (within hours) QF trade. hours<=0 is off. Same mint is ignored."""
    if hours is None or float(hours) <= 0:
        return None
    window = float(hours) * 3600.0
    now = float(now)
    loser = None
    for row in rows:
        if mint and row.get("mint") == mint:
            continue
        which = name_or_symbol_match(name, symbol, row.get("name"), row.get("symbol"))
        if not which:
            continue
        if is_openish(row):
            return name_guard_reason(row, which, now)
        if is_losing_closed(row) and (now - _event_ts(row)) <= window + 1e-9 and loser is None:
            loser = (row, which)
    if loser:
        return name_guard_reason(loser[0], loser[1], now)
    return None


def name_guard_blocked(db, name, symbol, mint, now, hours) -> str | None:
    """Look up live Quick Flip trades and return a skip reason, or None."""
    if hours is None or float(hours) <= 0:
        return None
    since = float(now) - float(hours) * 3600.0
    try:
        rows = db.rows(
            "SELECT id, mint, name, symbol, status, repair, pnl_usd, pct, ts, filled_at, closed_at "
            "FROM gmgn_orders WHERE a_kind='qf' AND mode='LIVE' AND status NOT IN ('refused','failed') "
            "AND (status IN ('submitting','pending','open','exiting') "
            "     OR (status='closed' AND COALESCE(closed_at, filled_at, ts) >= ?))",
            (since,),
        )
    except Exception:
        return None
    return name_guard_hit([dict(r) for r in (rows or [])], name, symbol, mint, now, hours)
