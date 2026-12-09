"""Buy-checklist numbers for Quick Flip (DECISION 150, owner t838u).

Display only: these functions never place, block, or change a trade. Thresholds come from live
qf.* settings, never hardcoded. The coin's own rules (market-cap first cross, watch window,
SOL-side reserve, pair known, decision time reached) are the "ready" set; desk gates (enabled,
loss stop, slots, budget, dip reserve, 24h re-buy, already held, halt, rate gate) sit beside them.
"""
from __future__ import annotations
import json, time
from dip_checks import _check, _fill_vs, usd_short, checks_summary, num

# Coin-side rules (can this mint be bought if the desk is clear?)
ENTRY_IDS = {"mc", "window", "sol", "delay", "pair"}
DESK_IDS = ("enabled", "loss", "slots", "budget", "reserve", "halted", "gate")

ACTIVE = ("submitting", "pending", "open", "exiting")
NOT_FROZEN = " AND COALESCE(repair,'') NOT LIKE '%sell_frozen%'"
SOL_MINT = "So11111111111111111111111111111111111111112"


def rules_of(s) -> dict:
    def g(k, d=None):
        try:
            return s[k]
        except Exception:
            return d
    return {
        "minMcUsd": float(g("qf.min_mc_usd") or 0), "maxMcUsd": float(g("qf.max_mc_usd") or 0),
        "watchMaxMin": float(g("qf.watch_max_min") or 0), "delayMin": float(g("qf.delay_min") or 0),
        "budgetUsd": float(g("qf.budget_usd") or 0), "tradeUsd": float(g("qf.trade_usd") or 0),
        "maxOpen": int(g("qf.max_open") or 0), "minSolReserveUsd": float(g("qf.min_sol_reserve_usd") or 0),
        "dipReserveUsd": float(g("qf.dip_reserve_usd") or 0), "lossStopUsd": float(g("qf.loss_stop_usd") or 0),
        "maxEntrySlipPct": float(g("qf.max_entry_slip_pct") or 0),
        "swapSlippagePct": float(g("qf.swap_slippage_pct") or 0),
        "maxSignalAgeS": float(g("qf.max_signal_age_s") or 0),
        "maxDetectLagS": float(g("qf.max_detect_lag_s") or 0),
        "maxTicketsNight": int(g("qf.max_tickets_night") or 0),
        "nameGuardHours": float(g("qf.name_guard_hours") or 0),
        "minRoundtripPct": float(g("desk.min_roundtrip_pct") or 0),
        "enabled": bool(g("qf.enabled")), "mode": g("qf.mode") or "PAPER",
    }


def opens_cost(c) -> tuple[int, float]:
    r = c.db.one("SELECT COUNT(*) n, COALESCE(SUM(size_usd),0) u FROM gmgn_orders WHERE mode='LIVE' AND a_kind='qf' "
                 f"AND status IN ({','.join('?' * len(ACTIVE))}){NOT_FROZEN}", ACTIVE)
    return int((r or {}).get("n") or 0), float((r or {}).get("u") or 0)


def _wallet_cache(c) -> dict:
    """Cached SOL price and wallet only — no RPC / GMGN call (live_api builder rule)."""
    g = getattr(c, "gmgn", None)
    out = {}
    if g is None:
        return out
    ts, lam = getattr(g, "_bal", (0, None))
    if lam is not None and time.time() - float(ts or 0) < 90:
        out["walletLamports"] = int(lam)
    ts, sol = getattr(g, "_sol", (0, None))
    if sol and time.time() - float(ts or 0) < 180:
        out["solUsd"] = float(sol)
    return out


def held_why(c, mint) -> str | None:
    """Same refusals f_buy makes before the swap, minus the shared 24h block (that has its own row)."""
    if not mint:
        return None
    ph = ",".join("?" * len(ACTIVE))
    r = c.db.one(f"SELECT id, a_kind, name FROM gmgn_orders WHERE mint=? AND mode='LIVE' AND status IN ({ph})",
                 (mint, *ACTIVE))
    if r:
        kind = {"f": "Wide Dip", "hd": "Hot Dip", "qf": "Quick Flip", "yc": "Young Coin", "yca": "YC Aggressive", "cpy": "Copy A7NPQ", "mom": "Momentum", "a2": "A2.0"}.get(r["a_kind"], r["a_kind"] or "another strategy")
        return f"already held by {kind}"
    try:
        if c.db.one(f"SELECT id FROM strat_b_orders WHERE mode='LIVE' AND mint=? AND status IN ({ph})", (mint, *ACTIVE)):
            return "held by Strategy B"
    except Exception:
        pass
    try:
        if c.db.one("SELECT id FROM gmgn_orders WHERE mint=? AND night=? AND a_kind='a2' AND status NOT IN ('refused','failed')",
                    (mint, c.night)):
            return "A2.0 traded it tonight"
    except Exception:
        pass
    return None


def desk_of(c) -> dict:
    import quick_flip as QF
    s = c.s
    ru = rules_of(s)
    n, held = opens_cost(c)
    mx, bud, ticket = ru["maxOpen"], ru["budgetUsd"], ru["tradeUsd"]
    k = QF.realized_net(c)
    lim = QF.loss_limit(s)
    tripped = bool(QF.buy_block(c))
    g = getattr(c, "gmgn", None)
    halted = bool(g.halted()) if g is not None and hasattr(g, "halted") else bool(c.db.meta("gmgn_halted", False))
    gated = None
    try:
        import gmgn
        gated = gmgn.GATE.buy_blocked()
    except Exception:
        pass
    gmgn_on = True
    try:
        gmgn_on = bool(s["gmgn.enabled"])
    except Exception:
        pass
    live = bool(ru["enabled"]) and ru["mode"] == "LIVE"
    wal = _wallet_cache(c)
    left_usd = None
    if wal.get("walletLamports") is not None and wal.get("solUsd"):
        try:
            from agents.gmgn_trader import buy_cost_lamports, committed_lamports, free_lamports, LAMPORTS
            sol, lamports_sz = wal["solUsd"], int(round(ticket / wal["solUsd"] * 1_000_000_000))
            cost = buy_cost_lamports(s, lamports_sz)
            free = free_lamports(s, wal["walletLamports"], committed_lamports(c.db, "LIVE"))
            left_usd = (free - cost) / 1_000_000_000 * sol
        except Exception:
            left_usd = None
    night_n = 0
    try:
        night_n = int((c.db.one("SELECT COUNT(*) n FROM gmgn_orders WHERE night=? AND mode='LIVE' AND a_kind='qf' "
                                "AND status NOT IN ('refused','failed')", (c.night,)) or {}).get("n") or 0)
    except Exception:
        pass
    return {
        "open": n, "maxOpen": mx, "slotsLeft": max(0, mx - n), "slotsOk": n < mx,
        "heldUsd": held, "budgetUsd": bud, "tradeUsd": ticket,
        "budgetOk": held + ticket <= bud + 1e-6 if bud else True,
        "killLimitUsd": lim, "killNetUsd": k["net"], "killClosed": k["closed"],
        "killOk": not tripped, "killTripped": tripped, "killSince": k["since"],
        "enabled": live, "mode": ru["mode"] if ru["enabled"] else "OFF", "gmgnOn": gmgn_on,
        "halted": halted, "gate": gated, "dipReserveUsd": ru["dipReserveUsd"],
        "freeAfterUsd": left_usd, "reserveOk": (left_usd is None) or (left_usd >= ru["dipReserveUsd"] - 1e-9),
        "nightN": night_n, "nightMax": ru["maxTicketsNight"],
        "solUsd": wal.get("solUsd"), "walletLamports": wal.get("walletLamports"),
    }


def cur_of(c, r, now=None, px=None, mc=None, liq=None, sol_side=None, dts=None, info=None) -> dict:
    """Per-coin snapshot from a watch row, a signal row, or explicit quote fields. No network."""
    now = float(now or time.time())
    info = info or {}
    mint = r.get("mint")
    mig = num(r.get("migrated_at") or r.get("migratedAt") or info.get("migratedAt"))
    first = num(r.get("first_seen") or r.get("firstSeen") or info.get("firstSeen"))
    if dts is None:
        dts = num(r.get("bar_ts") or r.get("decisionTs") or info.get("decisionTs"))
    delay = float(c.s["qf.delay_min"] or 0) * 60
    import quick_flip as QF
    if dts is None and mig is not None:
        dts = QF.decision_ts(mig, first, delay)
    mc = num(mc if mc is not None else r.get("dex_mc") or r.get("mc") or info.get("mc"))
    px = num(px if px is not None else r.get("dex_px") or r.get("px") or info.get("dexPx") or info.get("sigPx"))
    liq = num(liq if liq is not None else r.get("dex_liq") or r.get("liq_est") or info.get("dexLiq") or info.get("liqEst"))
    sol_side = num(sol_side if sol_side is not None else r.get("sol_side") or info.get("solReserveUsd"))
    left = 0.0
    try:
        import strat_f as _f
        left = _f.shared_rebuy_left(c.db, mint, now) if mint else 0.0
        rebuy = _f.shared_rebuy_blocked(c.db, mint, now) if mint else None
    except Exception:
        left, rebuy = 0.0, None
    slip = num(info.get("preBuySlipPct"))
    lag = num((info.get("lagS") if info.get("lagS") is not None else None))
    if lag is None and dts is not None:
        lag = max(0.0, now - dts)
    ng = None
    try:
        hours = float(c.s["qf.name_guard_hours"] or 0)
        if hours > 0:
            import qf_guard as _qg
            ng = _qg.name_guard_blocked(c.db, r.get("name"), r.get("symbol"), mint, now, hours)
    except Exception:
        ng = None
    blk, rt = None, None
    try:
        import buy_guard as _bg
        blk = _bg.block_reason(c.db, c.s, mint)
        rt = (info.get("roundTrip") if isinstance(info.get("roundTrip"), dict) else None) or _bg.recall(mint, now)
    except Exception:
        blk, rt = None, None
    return {
        "mint": mint, "name": r.get("name"), "symbol": r.get("symbol"), "blocked": blk, "roundTrip": rt,
        "mc": mc, "px": px, "liq": liq, "solSide": sol_side,
        "migratedAt": mig, "firstSeen": first, "decisionTs": dts, "now": now,
        "rebuy": rebuy, "rebuyLeftS": left, "held": held_why(c, mint),
        "nameGuard": ng, "slipPct": slip, "lagS": lag,
        "quoteAt": num(r.get("quote_at")),
    }


def guard_rows(cur, s) -> list:
    """DECISION 155: the blocked pool / creator row and the sell-quote round-trip row (desk gates, not coin entry rules)."""
    import buy_guard as _bg
    rows = []
    why = cur.get("blocked")
    need = _bg.blocklist_need_text(s)
    if not _bg.blocked_pools(s) and not _bg.blocked_creators(s):
        rows.append(_check("blocklist", "Blocked pool / creator", "off", need, True, kind="flag"))
    else:
        rows.append(_check("blocklist", "Blocked pool / creator", (why or "clear").replace("blocked by desk list: ", ""), need, why is None, kind="flag"))
    mn = _bg.min_roundtrip_pct(s)
    val, ok = _bg.roundtrip_row_value(cur.get("roundTrip"), mn)
    need = "off" if mn <= 0 else f"selling back what the buy returns gives at least {mn:g}% of the buy-in (Jupiter quote)"
    rows.append(_check("roundtrip", "Sell-quote round trip", val, need, ok, kind="flag",
                       note=None if mn <= 0 else "checked right before each live buy; an unknown quote skips the buy"))
    return rows


def buy_checks(cur, s, desk=None) -> list:
    """One row per live Quick Flip buy gate: current value, the setting it is judged against, pass/fail."""
    ru = rules_of(s)
    rows = []
    desk = desk or {}

    live, mode, gmgn_on = bool(desk.get("enabled")), desk.get("mode") or ru["mode"], desk.get("gmgnOn", True)
    if not ru["enabled"]:
        val, ok = "off", False
    elif ru["mode"] != "LIVE":
        val, ok = f"on, {ru['mode']} (not LIVE)", False
    elif not gmgn_on:
        val, ok = "Quick Flip is LIVE, but GMGN is off", False
    else:
        val, ok = "LIVE", True
    rows.append(_check("enabled", "Quick Flip is on", val, "LIVE", ok, kind="flag"))

    lim, net, tripped = float(desk.get("killLimitUsd") or ru["lossStopUsd"] or 0), float(desk.get("killNetUsd") or 0), bool(desk.get("killTripped"))
    if lim <= 0:
        rows.append(_check("loss", "Loss stop", "off", "no loss stop", True, kind="flag"))
    else:
        used = max(0.0, -net) if net < 0 else 0.0
        fill, mark = _fill_vs(used if used else 0.0, lim, lower=True)
        val = ("hit, no new buys until re-enabled" if tripped else f"used {usd_short(used)} of {usd_short(lim)} · realized {usd_short(net)}")
        rows.append(_check("loss", "Loss stop", val, f"stay above -{usd_short(lim)} until re-enabled",
                           not tripped, fill=fill, mark=mark, kind="max"))

    mx, n = int(desk.get("maxOpen") if desk.get("maxOpen") is not None else ru["maxOpen"]), int(desk.get("open") or 0)
    left_s = max(0, mx - n)
    fill = None if not mx else round(100.0 * left_s / mx, 1)
    rows.append(_check("slots", "Open slots", f"{n} of {mx} used · {left_s} free",
                       "at least one free slot (frozen bags do not count)", bool(desk.get("slotsOk", n < mx)),
                       fill=fill, kind="flag"))

    bud, held, ticket = float(desk.get("budgetUsd") if desk.get("budgetUsd") is not None else ru["budgetUsd"]), float(desk.get("heldUsd") or 0), float(desk.get("tradeUsd") or ru["tradeUsd"] or 0)
    room = max(0.0, bud - held)
    fill, mark = _fill_vs(held, bud, lower=True) if bud else (None, None)
    ok = bool(desk.get("budgetOk", held + ticket <= bud + 1e-6 if bud else True))
    rows.append(_check("budget", "Budget", f"{usd_short(held)} of {usd_short(bud)} open · {usd_short(room)} free",
                       f"room for a {usd_short(ticket)} buy, max {usd_short(bud)}", ok, fill=fill, mark=mark, kind="max"))

    keep = float(desk.get("dipReserveUsd") if desk.get("dipReserveUsd") is not None else ru["dipReserveUsd"])
    left = num(desk.get("freeAfterUsd"))
    if keep <= 0:
        rows.append(_check("reserve", "Wallet kept for dips", "off", "no reserve", True, kind="flag"))
    elif left is None:
        rows.append(_check("reserve", "Wallet kept for dips", "not known yet",
                           f"keep at least {usd_short(keep)} free after this buy", None,
                           note="shown when a recent wallet balance is already cached"))
    else:
        fill, mark = _fill_vs(left, keep)
        rows.append(_check("reserve", "Wallet kept for dips", f"{usd_short(left)} would be left",
                           f"keep at least {usd_short(keep)} free for Hot Dip / Wide Dip",
                           left >= keep - 1e-9, fill=fill, mark=mark))

    if desk.get("halted"):
        rows.append(_check("halted", "Desk halt", "halted", "not halted", False, kind="flag"))
    else:
        rows.append(_check("halted", "Desk halt", "clear", "not halted", True, kind="flag"))
    gated = desk.get("gate")
    if gated:
        rows.append(_check("gate", "GMGN rate gate", str(gated)[:80], "gate clear", False, kind="flag"))
    else:
        rows.append(_check("gate", "GMGN rate gate", "clear", "gate clear", True, kind="flag"))

    nmax = int(desk.get("nightMax") or ru["maxTicketsNight"] or 0)
    nn = int(desk.get("nightN") or 0)
    if nmax:
        fill, mark = _fill_vs(nn, nmax, lower=True)
        rows.append(_check("night", "Tonight's tickets", f"{nn} of {nmax} used",
                           f"under {nmax}", nn < nmax, fill=fill, mark=mark, kind="max"))

    lo, hi = ru["minMcUsd"], ru["maxMcUsd"]
    mc = num(cur.get("mc"))
    span = hi * 1.15 if hi else None
    fill = None if (mc is None or not span) else max(0.0, min(100.0, 100.0 * mc / span))
    marks = [round(100.0 * lo / span, 1), round(100.0 * hi / span, 1)] if span else None
    ok = None if mc is None else (lo <= mc <= hi)
    rows.append(_check("mc", "Market cap (first cross)", usd_short(mc) or "not known yet",
                       f"{usd_short(lo)}–{usd_short(hi)}, first time inside the band", ok,
                       fill=None if fill is None else round(fill, 1), marks=marks, kind="band"))

    win_m = ru["watchMaxMin"]
    mig, now = num(cur.get("migratedAt")), float(cur.get("now") or time.time())
    if win_m <= 0:
        rows.append(_check("window", "Watch window", "one-shot at decision time (watch off)",
                           "checked once at decision time", True, kind="flag"))
        left_m, age_m = None, None if mig is None else (now - mig) / 60
    elif mig is None:
        rows.append(_check("window", "Watch window", "migration time not known",
                           f"within {win_m:g} min of migration", None, kind="flag"))
        left_m, age_m = None, None
    else:
        age_m = (now - mig) / 60
        left_m = win_m - age_m
        ok = left_m >= -1e-9
        val = (f"{age_m:.0f}m since migration · {max(0, left_m):.0f}m left" if ok
               else f"{age_m:.0f}m since migration · window closed")
        fill = max(0.0, min(100.0, 100.0 * max(0.0, left_m) / win_m))
        rows.append(_check("window", "Watch window", val, f"within {win_m:g} min of migration", ok,
                           fill=round(fill, 1), mark=0.0, kind="flag"))

    delay_m = ru["delayMin"]
    dts = num(cur.get("decisionTs"))
    if dts is None:
        rows.append(_check("delay", "Decision time", "not known yet",
                           f"at max(first seen, migration + {delay_m:g} min)", None, kind="flag"))
    else:
        wait = dts - now
        ok = wait <= 1e-9
        val = "reached" if ok else f"in {wait / 60:.1f} min"
        rows.append(_check("delay", "Decision time", val,
                           f"at max(first seen, migration + {delay_m:g} min)", ok, kind="flag"))

    floor = ru["minSolReserveUsd"]
    sol = num(cur.get("solSide"))
    if floor <= 0:
        rows.append(_check("sol", "SOL-side pool reserve", "off", "no floor", True, kind="flag"))
    elif sol is None:
        rows.append(_check("sol", "SOL-side pool reserve", "not known yet", f"at least {usd_short(floor)}", None))
    else:
        fill, mark = _fill_vs(sol, floor)
        rows.append(_check("sol", "SOL-side pool reserve", usd_short(sol),
                           f"at least {usd_short(floor)}", sol >= floor - 1e-9, fill=fill, mark=mark))

    px, liq = num(cur.get("px")), num(cur.get("liq"))
    if px and (mc is not None or liq is not None):
        rows.append(_check("pair", "Price feed", "DexScreener pair in" + (f" · liq {usd_short(liq)}" if liq else ""),
                           "a live pair and a price", True, kind="flag"))
    else:
        rows.append(_check("pair", "Price feed", "no pair or price yet",
                           "a live pair and a price", False if cur.get("mint") else None, kind="flag"))

    why, left_r = cur.get("rebuy"), float(cur.get("rebuyLeftS") or 0)
    if why:
        h = left_r / 3600
        val = f"{why} · {h:.1f}h left" if h >= 0.1 else why
        rows.append(_check("rebuy", "24h re-buy block", val, "no Wide Dip, Hot Dip, or Quick Flip trade on this mint in 24h",
                           False, kind="flag"))
    else:
        rows.append(_check("rebuy", "24h re-buy block", "clear", "no Wide Dip, Hot Dip, or Quick Flip trade on this mint in 24h",
                           True, kind="flag"))

    hours_ng = ru["nameGuardHours"]
    ng_why = cur.get("nameGuard")
    need_ng = (f"no open, frozen, or losing Quick Flip with the same name or symbol in {hours_ng:g}h"
               if hours_ng > 0 else "off")
    if hours_ng <= 0:
        rows.append(_check("nameguard", "Name guard", "off", "off", True, kind="flag"))
    elif ng_why:
        rows.append(_check("nameguard", "Name guard", ng_why, need_ng, False, kind="flag"))
    else:
        rows.append(_check("nameguard", "Name guard", "clear", need_ng, True, kind="flag"))

    rows.extend(guard_rows(cur, s))

    held = cur.get("held")
    rows.append(_check("held", "Already in the wallet", held or "clear",
                       "not already held by another strategy", held is None, kind="flag"))

    slip_lim = ru["maxEntrySlipPct"]
    slip = num(cur.get("slipPct"))
    if slip_lim <= 0:
        rows.append(_check("slip", "Entry slippage", "off", "no desk limit", True, kind="flag"))
    elif slip is None:
        rows.append(_check("slip", "Entry slippage", "checked at buy",
                           f"pool no more than {slip_lim:g}% above the signal price", None, kind="flag"))
    else:
        fill, mark = _fill_vs(max(slip, 0), slip_lim, lower=True)
        rows.append(_check("slip", "Entry slippage", f"{slip:+.1f}% vs the signal",
                           f"no more than +{slip_lim:g}%", slip <= slip_lim + 1e-9, fill=fill, mark=mark, kind="max"))

    lag_lim = ru["maxDetectLagS"]
    lag = num(cur.get("lagS"))
    if lag_lim <= 0:
        rows.append(_check("lag", "Detect lag cap", "off", "no cap", True, kind="flag"))
    elif lag is None:
        rows.append(_check("lag", "Detect lag cap", "checked at buy", f"under {lag_lim:g}s", None, kind="flag"))
    else:
        ok = lag <= lag_lim + 1e-9
        rows.append(_check("lag", "Detect lag cap", f"{lag:.0f}s", f"under {lag_lim:g}s", ok, kind="flag"))

    return rows


def summary(rows) -> dict:
    """ready = this coin's own rules pass. canBuy also needs the desk gates."""
    # checks_summary treats only dip ENTRY_IDS as entry; use QF's set.
    known = [r for r in rows if r["pass"] is not None]
    fails = [r for r in known if r["pass"] is False]
    entry = [r for r in rows if r["id"] in ENTRY_IDS]
    gates = [r for r in rows if r["id"] not in ENTRY_IDS]
    ready = bool(entry) and all(r["pass"] is True for r in entry)
    can = ready and all(r["pass"] is not False for r in gates)
    return {"passed": sum(1 for r in known if r["pass"] is True), "failed": len(fails),
            "known": len(known), "total": len(rows), "ready": ready, "canBuy": can}


def desk_checks(rows) -> list:
    by = {r["id"]: r for r in rows}
    return [by[i] for i in DESK_IDS if i in by]


def state_of(action=None, watching=False, in_band=None, can_buy=False) -> str:
    if action == "bought" or action in ("open", "pending"):
        return "bought"
    if action == "off":
        return "off"
    if action in ("stale", "refused"):
        return action
    if action == "passed":
        return "passed"
    if watching:
        if in_band is True:
            return "signal"
        if in_band is False:
            return "waiting for first cross"
        return "watching"
    if can_buy:
        return "signal"
    return "watching"


def why_of(checks, state, reason=None) -> str:
    if reason:
        return reason
    fails = [r for r in checks if r["pass"] is False and r["id"] in ENTRY_IDS]
    if state == "bought":
        return "bought"
    if state == "waiting for first cross":
        mc = next((r for r in checks if r["id"] == "mc"), None)
        return f"waiting for the first cross into the band" + (f" (now {mc['value']})" if mc and mc.get("value") else "")
    if state == "watching":
        return "watching for a DexScreener price"
    if fails:
        return "; ".join(f"{r['label']} {r['value']}" for r in fails[:2])
    gates = [r for r in checks if r["pass"] is False]
    if gates:
        return "; ".join(f"{r['label']} {r['value']}" for r in gates[:2])
    if state == "signal":
        return "inside the band, all checks clear"
    return ""


def view(r, cur, checks, now, state, reason=None) -> dict:
    s = summary(checks)
    mig = num(cur.get("migratedAt"))
    win_m = None
    # left/watched from the window row when possible
    age = None if mig is None else (now - mig) / 60
    left = None
    w = next((x for x in checks if x["id"] == "window"), None)
    if w and "m left" in (w.get("value") or ""):
        try:
            left = float(w["value"].split("·")[-1].replace("m left", "").strip())
        except Exception:
            left = None
    return {"mint": r.get("mint") or cur.get("mint"), "name": r.get("name") or cur.get("name"),
            "symbol": r.get("symbol") or cur.get("symbol"), "state": state,
            "why": why_of(checks, state, reason), "mc": cur.get("mc"), "liq": cur.get("solSide") or cur.get("liq"),
            "watchedMin": None if age is None else round(max(0.0, age), 1),
            "leftMin": None if left is None else round(left, 1),
            "checks": checks, "passed": s["passed"], "failed": s["failed"], "ready": s["ready"], "canBuy": s["canBuy"]}


def info_payload(checks, extra=None) -> dict:
    """Logged on the signal row at decision time."""
    s = summary(checks)
    out = dict(extra or {})
    out["checks"] = checks
    out["checkSummary"] = {k: s[k] for k in ("passed", "failed", "ready", "canBuy", "total")}
    return out


def build_feed(c, watch=None, now=None, limit_n=40) -> list:
    """Watched coins first (live cached quotes), then recent signal rows. Sync, no network."""
    import quick_flip as QF
    now = float(now or time.time())
    s, desk, out, seen = c.s, desk_of(c), [], set()
    lo, hi = float(s["qf.min_mc_usd"]), float(s["qf.max_mc_usd"])
    for r in (watch or {}).values():
        cur = cur_of(c, r, now)
        checks = buy_checks(cur, s, desk)
        mc = num(cur.get("mc"))
        inside = None if mc is None else (lo <= mc <= hi)
        st = state_of(watching=True, in_band=inside, can_buy=summary(checks)["canBuy"])
        out.append(view(r, cur, checks, now, st))
        if r.get("mint"):
            seen.add(r["mint"])
    try:
        rows = c.db.rows("SELECT * FROM strat_qf_signals WHERE ts>=? ORDER BY id DESC LIMIT 80", (now - 6 * 3600,))
    except Exception:
        rows = []
    for r in rows:
        if r["mint"] in seen:
            continue
        seen.add(r["mint"])
        try:
            info = json.loads(r["info"] or "null") or {}
        except Exception:
            info = {}
        cur = cur_of(c, r, now, px=r.get("px"), mc=r.get("mc"), liq=r.get("liq_est"), dts=r.get("bar_ts"), info=info)
        checks = info.get("checks") if isinstance(info.get("checks"), list) and info.get("checks") else buy_checks(cur, s, desk)
        st = state_of(action=r["action"])
        if st == "bought":
            checks = _soften_bought(checks)
        out.append(view(r, cur, checks, now, st, reason=r.get("reason")))
    rank = {"signal": 0, "waiting for first cross": 1, "watching": 2, "bought": 3, "passed": 4,
            "stale": 5, "refused": 6, "off": 7}
    def keep(x):
        if x["state"] != "passed":
            return True
        if x.get("mc") or x.get("ready") or x.get("failed"):
            why = (x.get("why") or "")
            if why.startswith("never inside"):
                return False
            return True
        return False
    kept = [x for x in out if keep(x)]
    expiry = [x for x in out if x["state"] == "passed" and (x.get("why") or "").startswith("never inside")][:8]
    out = kept + expiry
    out.sort(key=lambda x: (rank.get(x["state"], 8), -(x.get("mc") or 0)))
    return out[:limit_n]


def _soften_bought(checks) -> list:
    """A bought coin is obviously held by Quick Flip and starts the 24h block — those are not failed buy checks."""
    out = []
    for r in checks:
        if r["id"] == "held" and r.get("pass") is False:
            r = {**r, "pass": True, "value": "this Quick Flip position", "note": "the open bag; it does not block this trade"}
        elif r["id"] == "rebuy" and r.get("pass") is False and "Quick Flip" in (r.get("value") or ""):
            r = {**r, "pass": True, "value": "this buy starts the 24h block", "note": "the 24h re-buy block begins at this fill"}
        out.append(r)
    return out
