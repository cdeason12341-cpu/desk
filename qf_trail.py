"""DECISION 152 (owner t844u): Quick Flip trailing take-profit (T834 best cell: arm +45%, trail 10%, floor at the arm). Pure helpers.

qf.trail_arm_pct = A and qf.trail_pct = T (both > 0, hot-loaded). Once the LIVE pool / websocket price first reaches +A% over the entry
cost basis the fixed +qf.tp_pct sale (resting GMGN profit_stop and the desk backup) is out of the picture and the desk sells when the price
falls T% below the running peak, never below +A% (the floor). Either key 0 = off = the old fixed take-profit. The max-hold sell, the GMGN
-95% backstop, the drain exit and the $50 loss stop are untouched. DexScreener / quote prices never arm it, lift the peak or sell.
"""
from __future__ import annotations


def trail_cfg(s, o=None) -> tuple[float, float]:
    """(arm_pct, trail_pct); (0, 0) = off. Only Quick Flip has the keys. A sell-frozen bag never uses it."""
    try:
        arm, tr = float(s["f.trail_arm_pct"]), float(s["f.trail_pct"])
    except (KeyError, TypeError, ValueError):
        try:                                   # DECISION 192: Copy reads cpy.tp_pct (arm) and cpy.tp_trail_pct (the 'f.tp_trail_pct' twin)
            arm, tr = float(s["f.tp_pct"]), float(s["f.tp_trail_pct"])
        except (KeyError, TypeError, ValueError):
            return 0.0, 0.0
    if arm <= 0 or tr <= 0:
        return 0.0, 0.0
    if o is not None and "sell_frozen" in (o.get("repair") or ""):
        return 0.0, 0.0
    return arm, tr


def trail_stop_px(entry, peak, arm, tr):
    """Sell level of an armed trail: tr% under the running peak, never under the arm level (+arm% over the entry cost basis)."""
    return max(entry * (1 + arm / 100.0), peak * (1 - tr / 100.0))


def check(entry, price, arm, tr, st) -> str | None:
    """One tick. st = per-order memory {live, peak, armed}; the caller sets st['live'] (pool / ws price). -> 'trail' | None."""
    if st.get("live"):
        st["peak"] = max(st.get("peak") or 0.0, price)
    pk = st.get("peak") or 0.0
    if pk > 0 and pk >= entry * (1 + arm / 100.0) * (1 - 1e-12):          # compare price levels (float-safe at exactly +arm%)
        first = not st.get("armed")
        st["armed"] = True
        if first:
            return None                      # the tick that arms the trail never sells; selling starts on the next live tick
        if st.get("live") and price <= trail_stop_px(entry, pk, arm, tr):
            return "trail"
    return None
