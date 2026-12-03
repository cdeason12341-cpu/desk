"""Reusable buy-checklist numbers for Wide Dip (Strat F) and Hot Dip.

Thresholds are read from live settings (rules_of / params), never hardcoded.
buy_checks() adds an ATR row only when P["atr_min"] or a current ATR is present,
so Hot Dip (atr >= 5) can use the same chart as Wide Dip.
"""
from __future__ import annotations
import math


def num(v):
    try:
        v = float(v)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def usd_short(v):
    """Plain money for the app checklist ($2.4M, $180K, $50)."""
    v = num(v)
    if v is None:
        return None
    av = abs(v)
    if av >= 1_000_000:
        s = f"{v / 1_000_000:.2f}".rstrip("0").rstrip(".")
        return f"${s}M"
    if av >= 1000:
        return f"${v / 1000:.0f}K"
    return f"${v:,.0f}"


def rules_of(s, prefix="f") -> dict:
    """Live buy thresholds from settings (prefix f.* today; Hot Dip can pass its own prefix). Never hardcode these in the UI."""
    def get(key, default=None):
        k = f"{prefix}.{key}"
        try:
            return s[k]
        except Exception:
            return default
    out = {
        "minMcUsd": float(get("min_mc_usd")), "maxMcUsd": float(get("max_mc_usd")),
        "minLiqUsd": float(get("min_liq_usd")), "maxTop10Pct": float(get("max_top10_pct")),
        "maxBundlePct": float(get("max_bundle_pct")), "risePct": float(get("rise_pct")),
        "riseWinMin": int(get("rise_win_min")), "pullPct": float(get("pull_pct")),
        "brkWinMin": int(get("brk_win_min")), "volX": float(get("vol_x")),
        "buyShare": float(get("buy_share")), "cooldownS": float(get("cooldown_s")),
        "maxOpen": int(get("max_open")), "killLimitUsd": float(get("max_loss_usd")),
    }
    for src in ("min_atr_pct", "min_atr", "atr_min"):         # DECISION 129: Hot Dip's hd.min_atr_pct (0 = no gate, no row)
        v = get(src, None)
        if v is not None:
            if float(v) > 0:
                out["atrMin"] = float(v)
            break
    return out


def _fill_vs(cur, need, cap=1.5, lower=False):
    """Bar fill 0-100, with the required mark at 100/cap (66.7% when cap=1.5).
    lower=True: a 'at most' check (top-10, bundles, kill used)."""
    if cur is None or not need:
        return None, None
    mark = 100.0 / cap
    if lower:
        fill = min(100.0, 100.0 * float(cur) / (float(need) * cap))
    else:
        fill = min(100.0, 100.0 * float(cur) / (float(need) * cap))
    return round(max(0.0, fill), 1), round(mark, 1)


def _check(cid, label, value, need_text, ok, fill=None, mark=None, marks=None, note=None, kind="min"):
    row = {"id": cid, "label": label, "value": value, "needText": need_text, "pass": ok, "kind": kind}
    if fill is not None:
        row["fill"] = fill
    if mark is not None:
        row["mark"] = mark
    if marks:
        row["marks"] = marks
    if note:
        row["note"] = note
    return row


def hist_preview(c, now, P) -> dict:
    """Rough rise/pull from DexScreener + earlier candle highs when Gecko features aren't in yet."""
    h = c.get("hist") or []
    if not h:
        return {}
    px = num(h[-1][1])
    if not px:
        return {}
    out = {}
    win = [x for x in h if x[0] >= now - P["valid_win"] * 60]
    if win:
        lo = min(num(x[1]) or 1e18 for x in win)
        if lo and lo < 1e18:
            out["rise"] = 100 * (px / lo - 1)
    prior = [x for x in h if x[0] >= now - P["brk_win"] * 60]
    if prior:
        hi = max((num(x[2]) or 0) for x in prior)
        if hi:
            hi_idx = max(range(len(prior)), key=lambda j: num(prior[j][2]) or 0)
            low_after = min((num(x[1]) or hi) for x in prior[hi_idx:])
            out["pull"] = 100 * (1 - low_after / hi)
            out["above"] = 100 * (px / hi - 1)
    return out


def buy_checks(cur, P, desk=None) -> list:
    """One row per buy requirement: live threshold, current value, pass/fail, optional bar fill.
    cur keys: mc, liq, top10, bp, rise, pull, above, green, volx, up, coolLeftS.
    Unknown top-10 / bundles fail open (same as the live signal)."""
    rows = []
    lo, hi = P["mc_lo"], P["mc_hi"]
    mc = num(cur.get("mc"))
    ok = None if mc is None else (lo <= mc <= hi)
    span = hi * 1.15 if hi else None
    fill = None if (mc is None or not span) else max(0.0, min(100.0, 100.0 * mc / span))
    marks = [round(100.0 * lo / span, 1), round(100.0 * hi / span, 1)] if span else None
    rows.append(_check("mc", "Market cap", usd_short(mc) or "not known yet",
                       f"{usd_short(lo)}–{usd_short(hi)}", ok,
                       fill=None if fill is None else round(fill, 1), marks=marks, kind="band"))

    lq, need_lq = num(cur.get("liq")), P["liq_min"]
    fill, mark = _fill_vs(lq, need_lq)
    ok = None if lq is None else lq >= need_lq
    rows.append(_check("liq", "Liquidity", usd_short(lq) or "not known yet",
                       f"at least {usd_short(need_lq)}", ok, fill=fill, mark=mark))

    t10, cap10 = num(cur.get("top10")), P["top10_max"]
    if t10 is None:
        rows.append(_check("top10", "Top 10 holders", "not known · allowed",
                           f"under {cap10:g}%", True, note="unknown is allowed"))
    else:
        fill, mark = _fill_vs(t10, cap10, lower=True)
        rows.append(_check("top10", "Top 10 holders", f"{t10:.0f}%",
                           f"under {cap10:g}%", t10 < cap10, fill=fill, mark=mark, kind="max"))

    bp, cap_bp = num(cur.get("bp")), P["bp_max"]
    if bp is None:
        rows.append(_check("bundles", "Bundles", "not known · allowed",
                           f"{cap_bp:g}% or less", True, note="unknown is allowed"))
    else:
        fill, mark = _fill_vs(bp, cap_bp, lower=True)
        rows.append(_check("bundles", "Bundles", f"{bp:.0f}%",
                           f"{cap_bp:g}% or less", bp <= cap_bp, fill=fill, mark=mark, kind="max"))

    rise, need_r = num(cur.get("rise")), P["valid_rise"]
    fill, mark = _fill_vs(rise if rise is not None and rise > 0 else (0.0 if rise is not None else None), need_r)
    ok = None if rise is None else rise >= need_r
    rows.append(_check("rise", f"Rise from the {P['valid_win']}m low",
                       "not known yet" if rise is None else f"+{rise:.0f}%",
                       f"at least +{need_r:g}%", ok, fill=fill, mark=mark))

    pull, need_p = num(cur.get("pull")), P["pull"]
    fill, mark = _fill_vs(pull if pull is not None and pull > 0 else (0.0 if pull is not None else None), need_p)
    ok = None if pull is None else pull >= need_p
    rows.append(_check("pull", f"Pullback from the {P['brk_win']}m high",
                       "not known yet" if pull is None else f"{pull:.1f}%",
                       f"at least {need_p:g}%", ok, fill=fill, mark=mark))

    above, green = num(cur.get("above")), cur.get("green")
    brk = P["brk_win"]
    if above is None and green is None:
        val, ok, fill, mark = "not known yet", None, None, None
    else:
        ok = bool(green) and above is not None and above > 0
        if ok:
            val = f"green close, {above:.1f}% above the {brk}m high"
        elif green == 0 or green is False:
            val = "last 1m candle was red" + (f", {above:.1f}% vs the {brk}m high" if above is not None else "")
        elif above is not None and above <= 0:
            val = f"close is {abs(above):.1f}% under the {brk}m high"
        else:
            val = f"{above:.1f}% vs the {brk}m high"
        # map -10% .. +10% so 0% (the high) sits at 50%
        fill = None if above is None else max(0.0, min(100.0, 50.0 + 5.0 * above))
        mark = 50.0
    rows.append(_check("breakout", "Breakout", val,
                       f"green 1m close above the {brk}m high", ok, fill=fill, mark=mark, kind="flag"))

    volx, need_v = num(cur.get("volx")), P["vol_x"]
    fill, mark = _fill_vs(volx, need_v)
    ok = None if volx is None else volx >= need_v
    vol_val = cur.get("volText") if volx is None and cur.get("volText") else ("not known yet" if volx is None else f"{volx:.1f}x")
    rows.append(_check("vol", "Volume", vol_val,
                       f"at least {need_v:g}x", ok, fill=fill, mark=mark))

    up, need_u = num(cur.get("up")), P["buy_share"]
    up_pct = None if up is None else 100.0 * up
    need_u_pct = 100.0 * need_u
    fill, mark = _fill_vs(up_pct, need_u_pct)
    ok = None if up is None else up >= need_u
    rows.append(_check("up", "Up-candle volume", "not known yet" if up is None else f"{up_pct:.0f}%",
                       f"at least {need_u_pct:g}%", ok, fill=fill, mark=mark))

    atr_min = num(P.get("atr_min")) or None                   # DECISION 129: 0 = no ATR gate (Wide Dip)
    atr = num(cur.get("atr"))
    if atr_min is not None or atr is not None:
        need = atr_min
        if need is None:
            rows.append(_check("atr", "ATR", "not known yet" if atr is None else f"{atr:.1f}",
                               "—", None, kind="min"))
        else:
            fill, mark = _fill_vs(atr if atr is not None and atr > 0 else (0.0 if atr is not None else None), need)
            ok = None if atr is None else atr >= need
            rows.append(_check("atr", "Volatility (avg 1m range, 30m)", "not known yet" if atr is None else f"{atr:.1f}%",
                               f"at least {need:g}%", ok, fill=fill, mark=mark))   # DECISION 129: Hot Dip ATR gate

    left = num(cur.get("coolLeftS"))
    cool = P["cooldown"]
    if left is None or left <= 0:
        val, ok, fill = "clear", True, 100.0
    else:
        m = left / 60
        just = cool and left >= cool - 120
        val = (("just signaled · " if just else "") + (f"{m:.0f} min until the next buy" if m >= 1 else "under 1 min left"))
        ok, fill = False, max(0.0, min(100.0, 100.0 * (1 - left / cool))) if cool else 0.0
    since = "since the last losing exit" if P.get("cd_after_loss") else "since the last signal"
    if cool >= 3600 and cool % 3600 == 0:
        need_c = f"{cool / 3600:g}h {since}"
    elif cool >= 60 and cool % 60 == 0:
        need_c = f"{cool / 60:g}m {since}"
    else:
        need_c = f"{cool:g}s {since}"
    rows.append(_check("cooldown", "Cooldown", val, need_c, ok, fill=fill, mark=100.0, kind="flag"))

    if "blocked" in cur or "roundTrip" in cur or P.get("rt_min") is not None:        # DECISION 155: buy guards (strat_f passes both)
        why = cur.get("blocked")
        rows.append(_check("blocklist", "Blocked pool / creator", (why or "clear").replace("blocked by desk list: ", ""),
                           P.get("block_need") or "not on the blocked pool / creator list", why is None, kind="flag"))
        import buy_guard as _bg
        mn = float(P.get("rt_min") or 0)
        val, ok = _bg.roundtrip_row_value(cur.get("roundTrip"), mn)
        need = "off" if mn <= 0 else f"selling back what the buy returns gives at least {mn:g}% of the buy-in (Jupiter quote)"
        rows.append(_check("roundtrip", "Sell-quote round trip", val, need, ok, kind="flag",
                           note=None if mn <= 0 else "checked right before each live buy; an unknown quote skips the buy"))

    if "nearAth" in cur or P.get("near_ath_pct") is not None:                       # DECISION 157: skip buys near the all-time high
        import near_ath as _na
        pct = float(P.get("near_ath_pct") or 0)
        val, ok, below = _na.row_value(cur.get("nearAth"), pct)
        fill, mark = _fill_vs(below, pct) if below is not None else (None, None)
        rows.append(_check("nearath", "Near all-time high", val, _na.need_text(pct), ok, fill=fill, mark=mark, kind="min",
                           note=None if pct <= 0 else "desk gate checked right before each buy; an unknown all-time high does not block"))

    if desk is not None:
        mx, n = int(desk["maxOpen"]), int(desk["open"])
        left_s = max(0, mx - n)
        ok = bool(desk["slotsOk"])
        fill, mark = _fill_vs(mx - n if mx else 0, 1 if mx else 1, cap=1.0) if mx else (None, None)
        # slots: fill = remaining / max
        fill = None if not mx else round(100.0 * left_s / mx, 1)
        rows.append(_check("slots", "Open slots", f"{n} of {mx} used · {left_s} free",
                           "at least one free slot", ok, fill=fill, mark=None, kind="flag"))
        lim = float(desk["killLimitUsd"] or 0)
        net = float(desk["killNetUsd"] or 0)
        tripped = bool(desk["killTripped"])
        if lim <= 0:
            rows.append(_check("kill", "Daily loss limit", "off", "no daily limit", True, kind="flag"))
        else:
            used = max(0.0, -net) if net < 0 else 0.0
            fill, mark = _fill_vs(used, lim, lower=True)
            val = ("hit, off until 8 AM CT" if tripped else f"used {usd_short(used)} of {usd_short(lim)}")
            rows.append(_check("kill", "Daily loss limit", val, f"stay above -{usd_short(lim)} until 8 AM CT",
                               not tripped, fill=fill, mark=mark, kind="max"))
    return rows


ENTRY_IDS = {"mc", "liq", "top10", "bundles", "rise", "pull", "breakout", "vol", "up", "atr"}


def checks_summary(rows) -> dict:
    """ready = the coin's own buy rules all pass (not cooldown / slots / kill). canBuy includes those gates."""
    known = [r for r in rows if r["pass"] is not None]
    fails = [r for r in known if r["pass"] is False]
    entry = [r for r in rows if r["id"] in ENTRY_IDS]
    gates = [r for r in rows if r["id"] not in ENTRY_IDS]
    ready = bool(entry) and all(r["pass"] is True for r in entry)
    can = ready and all(r["pass"] is not False for r in gates)
    return {"passed": sum(1 for r in known if r["pass"] is True), "failed": len(fails),
            "known": len(known), "total": len(rows), "ready": ready, "canBuy": can}