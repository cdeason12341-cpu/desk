"""DECISION 162 (owner t907u): Young Coin buy checklist on the phone app. DISPLAY ONLY.

Nothing here places, blocks, delays or changes a buy. It reads rows the desk already writes (ypc_evals = the signal-stage
decisions of young_coin.py, strat_yc_signals = the live decisions of young_coin_live.py, plus the coins / surges tables) and
turns each coin into the ordered list of checks the code runs, in code order:

  Signal checks (young_coin.py, ~5 min after a pump.fun -> PumpSwap migration), then
  Live-buy checks (young_coin_live.py, then GmgnTrader.f_buy / live_buy in the order they run).

Thresholds come from young_coin.py's own constants and the live yc.* / desk.* / gmgn.* settings, never hardcoded copies.
A check before the one that stopped a coin passed; the stopping check is a FAIL with the coin's number; later checks are
"not reached" (pass = None). Where the desk keeps no number for a check that passed (e.g. mint authority, the halt flag),
the row says "cleared" and the note says it is inferred from the coin getting past it. No network or RPC call is made.
"""
from __future__ import annotations
import datetime as dt
import json, time
from zoneinfo import ZoneInfo
from dip_checks import _check, _fill_vs, usd_short, num

CT = ZoneInfo("America/Chicago")
SIGNAL, LIVE = "Signal checks", "Live-buy checks"

# (id, stage, short label). The order is the order the code runs the checks.
GATES = [
    ("mig", SIGNAL, "Pump.fun graduate"),
    ("surge", SIGNAL, "Desk surge seen"),
    ("found", SIGNAL, "Found in time"),
    ("sol", SIGNAL, "SOL price known"),
    ("pool", SIGNAL, "Pool readable on-chain"),
    ("liq", SIGNAL, "Pool liquidity"),
    ("audit", SIGNAL, "Audit not failed"),
    ("mint", SIGNAL, "Mint authority revoked"),
    ("freeze", SIGNAL, "Freeze authority revoked"),
    ("top10", SIGNAL, "Top-10 holders"),
    ("bundle", SIGNAL, "Bundled supply"),
    ("dev", SIGNAL, "Dev holding"),
    ("share", SIGNAL, "Buy share since migration"),
    ("ontime", SIGNAL, "Signal on time"),
    ("liq2", SIGNAL, "Liquidity at the signal"),
    ("live_on", LIVE, "Young Coin is LIVE"),
    ("blocklist", LIVE, "Blocked pool / creator"),
    ("pair", LIVE, "DexScreener pair"),
    ("dexliq", LIVE, "DexScreener liquidity"),
    ("held", LIVE, "Not already held"),
    ("rebuy", LIVE, "24h re-buy block"),
    ("halt", LIVE, "Desk halt"),
    ("kill", LIVE, "Daily loss limit"),
    ("gate", LIVE, "GMGN rate gate"),
    ("dexpool", LIVE, "DexScreener vs pool price"),
    ("slip", LIVE, "Price vs signal"),
    ("ticket", LIVE, "Ticket size"),
    ("roundtrip", LIVE, "Sell-quote round trip"),
    ("lag", LIVE, "Detect-lag cap"),
    ("slots", LIVE, "Open slots"),
    ("night", LIVE, "Tonight's tickets"),
    ("reserve", LIVE, "Wallet kept for dips"),
    ("final", LIVE, "Price right before the swap"),
]
ORDER = [g[0] for g in GATES]
NO = {g[0]: i + 1 for i, g in enumerate(GATES)}
STAGE = {g[0]: g[1] for g in GATES}
LABEL = {g[0]: g[2] for g in GATES}
SIGNAL_IDS = [g[0] for g in GATES if g[1] == SIGNAL]
LIVE_IDS = [g[0] for g in GATES if g[1] == LIVE]


def hm(ts, secs=True):
    ts = num(ts)
    return dt.datetime.fromtimestamp(ts, CT).strftime("%-I:%M:%S %p" if secs else "%-I:%M %p") if ts else "?"


def usd(v):
    v = num(v)
    return None if v is None else f"${v:,.0f}"


def _get(s, k, d=None):
    try:
        v = s[k]
        return d if v is None else v
    except Exception:
        return d


def rules_of(s) -> dict:
    """Live thresholds. Signal-stage numbers are young_coin.py's module constants (they are code, not settings)."""
    import young_coin as Y
    return {
        "minLiqUsd": Y.MIN_LIQ_USD, "minBuyShare": Y.MIN_BUY_SHARE, "top10Max": Y.TOP10_MAX, "bundleMax": Y.BUNDLE_MAX,
        "devMax": Y.DEV_MAX, "delayS": Y.DELAY_S, "lateS": Y.LATE_S,
        "tradeUsd": float(_get(s, "yc.trade_usd", 10) or 0), "minTradeUsd": float(_get(s, "yc.min_trade_usd", 10) or 0),
        "maxOpen": int(_get(s, "yc.max_open", 3) or 0), "maxTicketsNight": int(_get(s, "yc.max_tickets_night", 0) or 0),
        "maxLossUsd": float(_get(s, "yc.max_loss_usd", 0) or 0), "dipReserveUsd": float(_get(s, "yc.dip_reserve_usd", 0) or 0),
        "maxEntrySlipPct": float(_get(s, "yc.max_entry_slip_pct", 0) or 0),
        "maxDetectLagS": float(_get(s, "yc.max_detect_lag_s", 0) or 0),
        "minRoundtripPct": float(_get(s, "desk.min_roundtrip_pct", 0) or 0),
        "maxDexPoolDiffPct": float(_get(s, "gmgn.max_dex_pool_diff_pct", 0) or 0),
        "tpPct": float(_get(s, "yc.tp_pct", 0) or 0),
        "enabled": bool(_get(s, "yc.enabled", False)), "mode": _get(s, "yc.mode", "PAPER"),
    }


# ---------------------------------------------------------------- which check stopped the coin
def eval_stop(result, reason, buy_share=None):
    """(gate id(s) that failed, True if the signal-stage checks all passed) from a ypc_evals row."""
    r = str(reason or "")
    if result == "paper_buy" or r.startswith("guard:") or r.startswith("books blocked"):
        return [], True                                  # paper-book guards come AFTER the live hand-off: not live gates
    if r.startswith("late "):
        return (["ontime"] if buy_share is not None else ["found"]), False
    if r.startswith("no SOL"):
        return ["sol"], False
    if r.startswith("pool:") or r.startswith("error"):
        return ["pool"], False
    if r.startswith("liquidity") and r.rstrip().endswith("at signal"):
        return ["liq2"], False
    if r.startswith("liquidity"):
        return ["liq"], False
    if r.startswith("audit failed"):
        return ["audit"], False
    if r.startswith("mint authority"):
        return ["mint"], False
    if r.startswith("freeze authority"):
        return ["freeze"], False
    if r.startswith("authorities unknown"):
        return ["mint", "freeze"], False
    if r.startswith("top10"):
        return ["top10"], False
    if r.startswith("bundles"):
        return ["bundle"], False
    if r.startswith("dev holds"):
        return ["dev"], False
    if r.startswith("no buy-share") or r.startswith("buy share"):
        return ["share"], False
    return ["pool"], False                               # unknown reason: shown on the first data check with its own text


def live_stop(action, reason):
    """Gate id that stopped a live decision (young_coin_live.py row.action / reason), or None when it bought."""
    a, r = str(action or ""), str(reason or "").lower()
    if a == "bought":
        return None
    if a == "off" or "not live" in r:
        return "live_on"
    if "blocked by desk list" in r:
        return "blocklist"
    if "no dexscreener pair" in r:
        return "pair"
    if "dexscreener liquidity $0" in r:
        return "dexliq"
    if "already held" in r or "held by strategy b" in r or "a2.0 traded" in r:
        return "held"
    if "already traded by" in r:
        return "rebuy"
    if r.strip() == "halted" or "halted" in r and "gmgn" not in r:
        return "halt"
    if "off for the day" in r or "daily loss limit" in r:
        return "kill"
    if "gmgn rate-limit" in r or "gmgn ban" in r or "gmgn sell queued" in r:
        return "gate"
    if "off the on-chain pool price" in r:
        return "dexpool"
    if "right before the swap" in r:
        return "final"
    if "above the signal" in r:
        return "slip"
    if "sell-quote" in r:
        return "roundtrip"
    if "detect" in r and "lag" in r:
        return "lag"
    if "positions already open" in r or "already open" in r and "positions" in r:
        return "slots"
    if "night ticket" in r or "night spend" in r:
        return "night"
    if "keeping $" in r or "share has" in r or "wallet has" in r:
        return "reserve"
    if "ticket $" in r or "per-trade cap" in r or "minimum" in r:
        return "ticket"
    return "other"


# ---------------------------------------------------------------- one coin -> 33 rows
def coin_checks(d, ru) -> list:
    """d: values known for one coin. d['stops'] = set of gate ids that failed; d['upto'] = last gate id that was evaluated
    (everything after it is 'not reached'); d['live_ran'] True when the live path got past its own checks (bought)."""
    stops, upto = set(d.get("stops") or ()), d.get("upto")
    cut = ORDER.index(upto) if upto in ORDER else len(ORDER) - 1
    rows = []
    for gid in ORDER:
        i = ORDER.index(gid)
        v, need, ok, note = _row(gid, d, ru)
        if gid in stops:
            ok = False
            v = d.get("stop_value", {}).get(gid) or v or "failed"
        elif i > cut:
            v, ok, note = "not reached", None, None
        elif ok is None and d.get("inferred", True):
            v, ok = (v if v and v != "cleared" else "cleared"), True        # "cleared" = no number kept; the coin got past it
        r = _check(gid, f"{NO[gid]} · {LABEL[gid]}", v, need, ok, note=note)
        if gid in (SIGNAL_IDS[0], LIVE_IDS[0]):
            r["stage"] = STAGE[gid]                                          # heading shown above the first row of each stage
        r.pop("kind", None)
        if r.get("fill") is None:
            r.pop("fill", None)
        rows.append(r)
    if d.get("extra_fail"):
        r = _check("other", f"{len(ORDER) + 1} · Other refusal", str(d["extra_fail"])[:90], "no refusal", False)
        r.pop("kind", None)
        rows.append(r)
    return rows


def _row(gid, d, ru):
    """(value text or None, need text, pass or None, note) for one gate from the values known for this coin."""
    liq = num(d.get("liq"))
    if gid == "mig":
        lab = d.get("pool_label")
        return (f"{lab} · {hm(d.get('migrated_at'), False)}" if d.get("migrated_at") else (lab or None)), "pump.fun → PumpSwap", True if d.get("migrated_at") else None, None
    if gid == "surge":
        return (f"seen {hm(d.get('surge_ts'))}" if d.get("surge_ts") else "none yet"), "a desk surge", True if d.get("surge_ts") else None, None
    if gid == "found":
        late = num(d.get("late_s"))
        txt = None if late is None else (f"{late:.0f}s after the mark" if late > 0 else "checked before the mark")
        return txt, f"≤ {ru['lateS']:g}s after the {ru['delayS'] / 60:g}-min mark", (None if late is None else late <= ru["lateS"]), None
    if gid == "sol":
        return None, "SOL price available", None, None
    if gid == "pool":
        return None, "pool readable on-chain", None, None
    if gid == "liq":
        return (usd(liq) if "liq" in (d.get("stops") or ()) else None), f"≥ {usd(ru['minLiqUsd'])} (2 × SOL side)", \
            (liq >= ru["minLiqUsd"] if (liq is not None and "liq" in (d.get("stops") or ())) else None), \
            (None if "liq" in (d.get("stops") or ()) else "first read; the number is not kept once it passes (see check 15)")
    if gid == "audit":
        return None, "no failed audit", None, None
    if gid in ("mint", "freeze"):
        return None, "revoked on-chain", None, None
    if gid in ("top10", "bundle", "dev"):
        key, lim, txt = {"top10": ("top10", ru["top10Max"], "< {:g}%"), "bundle": ("bundle", ru["bundleMax"], "≤ {:g}%"),
                         "dev": ("dev", ru["devMax"], "≤ {:g}%")}[gid]
        v = num(d.get(key))
        need = txt.format(lim) + " (unknown passes)"
        if v is None:
            return "unknown (counts as a pass)", need, None, "the desk has no holder data for this coin yet; unknown passes by design"
        ok = v < lim if gid == "top10" else v <= lim
        fill, mark = _fill_vs(v, lim, lower=True)
        return f"{v:.1f}%", need, ok, None
    if gid == "share":
        sh = num(d.get("buy_share"))
        if sh is None:
            return None, f"≥ {ru['minBuyShare'] * 100:g}% of volume in up-candles", None, None
        return f"{sh * 100:.0f}% ({d.get('share_src') or 'candles'})", f"≥ {ru['minBuyShare'] * 100:g}% of volume in up-candles", sh >= ru["minBuyShare"], None
    if gid == "ontime":
        late = num(d.get("late_s"))
        return (f"{late:.0f}s after the mark" if late is not None else None), f"≤ {ru['lateS']:g}s after the mark", \
            (None if late is None else late <= ru["lateS"]), None
    if gid == "liq2":
        return (usd(liq) if d.get("sig_reached") else None), f"≥ {usd(ru['minLiqUsd'])} at the signal", \
            (liq >= ru["minLiqUsd"] if (liq is not None and d.get("sig_reached")) else None), None
    if gid == "live_on":
        return ("LIVE" if d.get("live_on") else None), "LIVE", (True if d.get("live_on") else None), None
    if gid == "blocklist":
        import buy_guard as _bg
        return (d.get("blocked") or ("clear" if d.get("blocked") is None and d.get("info") else None)), \
            _bg.blocklist_need_text(d["s"]) if d.get("s") is not None else "not on the blocked list", \
            (False if d.get("blocked") else (True if d.get("info") else None)), None
    if gid == "pair":
        px = num((d.get("info") or {}).get("dexPx"))
        return (f"price {px:.6g}" if px else None), "a pair (3 tries)", (True if px else None), None
    if gid == "dexliq":
        v = num((d.get("info") or {}).get("dexLiq"))
        return (usd(v) if v is not None else None), "above $0", (v > 0 if v is not None else None), None
    if gid == "held":
        return d.get("held_text"), "not held by another strategy", d.get("held_ok"), None
    if gid == "rebuy":
        return d.get("rebuy_text"), "no desk fill on it in 24h", d.get("rebuy_ok"), None
    if gid == "halt":
        return None, "not halted", None, None
    if gid == "kill":
        lim = ru["maxLossUsd"]
        return ("off" if lim <= 0 else None), (f"above -{usd_short(lim)} today (8 AM CT)" if lim > 0 else "no daily loss limit"), (True if lim <= 0 else None), None
    if gid == "gate":
        return None, "gate clear", None, None
    if gid == "dexpool":
        info = d.get("info") or {}
        dex, pool = num(info.get("dexPx")), num(info.get("preBuyPx"))
        lim = ru["maxDexPoolDiffPct"]
        if lim <= 0:
            return "off", "off", True, None
        need = f"within {lim:g}% of the pool"
        if dex and pool:
            diff = 100 * (pool / dex - 1)
            return f"{diff:+.1f}% vs pool", need, abs(diff) <= lim, f"DexScreener {dex:.6g} vs on-chain pool {pool:.6g}"
        return None, need, None, None
    if gid == "slip":
        info = d.get("info") or {}
        v, lim = num(info.get("preBuySlipPct")), ru["maxEntrySlipPct"]
        need = f"≤ {lim:g}% over the signal" if lim > 0 else "off"
        if v is None:
            return None, need, None, None
        return f"{v:+.2f}% vs signal", need, (True if lim <= 0 else v <= lim + 1e-9), None
    if gid == "ticket":
        t = num((d.get("info") or {}).get("liqTicket"))
        need = f"≥ {usd_short(ru['minTradeUsd'])} minimum"
        return (f"${t:g} ticket" if t is not None else None), need, (t >= ru["minTradeUsd"] - 1e-9 if t is not None else None), None
    if gid == "roundtrip":
        import buy_guard as _bg
        mn = ru["minRoundtripPct"]
        rt = (d.get("info") or {}).get("roundTrip")
        v, ok = _bg.roundtrip_row_value(rt, mn)
        need = "off" if mn <= 0 else f"≥ {mn:g}% back (Jupiter quote)"
        return (None if v == "checked at buy" else v), need, ok, "checked right before the buy; an unknown quote skips it"
    if gid == "lag":
        lim = ru["maxDetectLagS"]
        return ("off (0)" if lim <= 0 else None), ("no cap set" if lim <= 0 else f"≤ {lim:g}s after the signal"), (True if lim <= 0 else None), None
    if gid == "slots":
        mx = ru["maxOpen"]
        return d.get("slots_text"), f"fewer than {mx} open", d.get("slots_ok"), None
    if gid == "night":
        mx = ru["maxTicketsNight"]
        return None, (f"under {mx} tonight" if mx else "no ticket cap"), None, None
    if gid == "reserve":
        keep = ru["dipReserveUsd"]
        return ("off" if keep <= 0 else None), (f"keep {usd_short(keep)} free for the dips" if keep > 0 else "no reserve"), (True if keep <= 0 else None), None
    if gid == "final":
        info = d.get("info") or {}
        v, lim = num(info.get("finalSlipPct")), ru["maxEntrySlipPct"]
        need = f"≤ {lim:g}% over the signal" if lim > 0 else "off"
        if v is None:
            return None, need, None, None
        return f"{v:+.2f}% vs signal", need, (True if lim <= 0 else v <= lim + 1e-9), None
    return None, "", None, None


def summarize(rows) -> dict:
    known = [r for r in rows if r["pass"] is not None]
    fails = [r for r in known if r["pass"] is False]
    return {"passed": sum(1 for r in known if r["pass"] is True), "failed": len(fails), "known": len(known), "total": len(rows),
            "ready": bool(rows) and not fails and len(known) == len(rows)}


def _loads(s):
    try:
        v = json.loads(s) if isinstance(s, str) else s
        return v if isinstance(v, dict) else {}
    except Exception:
        return {}


# ---------------------------------------------------------------- feed
def coin_meta(c, mint) -> dict:
    row = c.db.one("SELECT pool_label, migrated_at, first_seen, symbol, name, creator FROM coins WHERE mint=?", (mint,)) or {}
    sg = c.db.one("SELECT MIN(ts) t FROM surges WHERE mint=?", (mint,)) or {}
    return {"pool_label": row.get("pool_label"), "migrated_at": row.get("migrated_at"), "first_seen": row.get("first_seen"),
            "symbol": row.get("symbol"), "surge_ts": sg.get("t"), "creator": row.get("creator")}


def build_one(c, ru, mint, name, ev=None, sig=None, now=None):
    """One feed row from an ypc_evals row and / or a strat_yc_signals row."""
    ev, sig = ev or {}, sig or {}
    info = _loads(sig.get("info"))
    det = _loads(ev.get("detail"))
    meta = coin_meta(c, mint)

    def pick(*vals):
        return next((v for v in vals if v is not None), None)
    d = {"s": c.s, "pool_label": meta["pool_label"], "migrated_at": pick(meta["migrated_at"], info.get("migratedAt")),
         "surge_ts": meta["surge_ts"], "liq": pick(ev.get("liq"), sig.get("liq_est"), info.get("liqEst")),
         "top10": pick(ev.get("top10"), info.get("top10")), "bundle": pick(ev.get("bundle_pct"), info.get("bundle")),
         "dev": pick(ev.get("dev_pct"), info.get("dev")), "buy_share": pick(ev.get("buy_share"), info.get("buyShare")),
         "share_src": det.get("share_src"), "info": info, "live_on": bool(sig) and sig.get("action") != "off",
         "sig_reached": bool(sig), "inferred": True}
    dts = num(pick(ev.get("decision_ts"), info.get("decisionTs"), sig.get("bar_ts")))
    sig_ts = num(pick(ev.get("sig_ts"), info.get("sigTs")))
    late = det.get("late_s")
    if late is None and sig_ts and dts:
        late = sig_ts - dts
    if late is None and dts and ev.get("ts"):
        late = float(ev["ts"]) - dts
    d["late_s"] = late
    stops, sv_, state, why = [], {}, "skipped", ""
    if ev:
        stops, sig_ok = eval_stop(ev.get("result"), ev.get("reason"), ev.get("buy_share"))
        r0 = str(ev.get("reason") or "")
        d["sig_reached"] = d["sig_reached"] or sig_ok or "liq2" in stops
        if stops:
            sh = num(ev.get("buy_share"))
            sec = r0.replace("late ", "").strip()
            sv_ = {"liq": usd(ev.get("liq")), "liq2": usd(ev.get("liq")),
                   "top10": f"{num(ev.get('top10')):.0f}%" if num(ev.get("top10")) is not None else r0,
                   "bundle": r0.replace("bundles", "").strip(), "dev": r0.replace("dev holds", "").strip(),
                   "share": (r0 if sh is None else f"{sh * 100:.0f}% ({det.get('share_src') or 'candles'})"),
                   "found": f"{sec} after the 5-min mark", "ontime": f"{sec} after the 5-min mark"}
            for g in ("sol", "pool", "audit", "mint", "freeze"):
                sv_[g] = r0
            if stops[0] in ("found", "ontime"):
                d["late_s"] = num(sec.rstrip("s"))
            sv_ = {g: sv_[g] for g in stops if sv_.get(g)}
    d["stops"], d["stop_value"] = list(stops), sv_
    if stops:
        d["upto"] = stops[-1]
        why = f"Stopped at check {NO[stops[0]]}: {LABEL[stops[0]]} · {sv_.get(stops[0]) or 'failed'}"
    elif sig:
        d["upto"] = ORDER[-1]
        lg = live_stop(sig.get("action"), sig.get("reason"))
        reason = str(sig.get("reason") or "")[:90]
        if lg is None:
            state = "bought"
            why = f"Bought · all {len(ORDER)} checks passed"
            d["held_text"], d["held_ok"] = "not held by anyone else", True
            d["rebuy_text"], d["rebuy_ok"] = "this buy starts the 24h block", True
        else:
            state = "passed"
            if lg == "other":
                d["upto"], d["extra_fail"] = "live_on", reason
            else:
                d["stops"], d["upto"], d["stop_value"] = [lg], lg, {lg: reason}
            why = f"Live buy stopped at check {NO.get(lg, '')}: {LABEL.get(lg, 'Other refusal')} · {reason}".replace("check : ", "")
    elif ev:
        state = "signal"
        d["upto"] = "liq2"
        why = "Signal checks passed. No live decision was recorded (Young Coin went live later, or only the paper books ran)"
    ts = num(pick(sig.get("ts"), ev.get("ts")))
    rows = coin_checks(d, ru)
    return {"mint": mint, "name": name, "symbol": meta.get("symbol"), "state": state, "why": why, "ready": state == "bought", "collapsed": True,
            "mc": num(pick(sig.get("mc"), info.get("mc"))), "liq": num(d.get("liq")), "at": iso_(ts), "checks": rows,
            "summary": summarize(rows), "orderId": sig.get("order_id")}


def iso_(ts):
    ts = num(ts)
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if ts else None


FEED_KEEP_S = 15 * 60          # DECISION 167 (owner t923u / t925u): a coin leaves the watch list 15 min after migration


def traded_mints(c) -> set:
    """Every coin live Young Coin or YC Aggressive bought (open or closed, any day). Those show under Open / Closed only."""
    out = set()
    for q in ("SELECT DISTINCT mint FROM strat_yc_signals WHERE action IN ('bought','buying')",
              "SELECT DISTINCT mint FROM strat_yca_signals WHERE action IN ('bought','buying')",
              "SELECT DISTINCT mint FROM gmgn_orders WHERE mode='LIVE' AND a_kind IN ('yc','yca') AND status NOT IN ('refused','failed')"):
        try:
            out |= {r["mint"] for r in c.db.rows(q)}
        except Exception:
            pass
    return out


def _fresh(c, mint, ts, now) -> bool:
    """Still inside the Young Coin window: migrated (or, unknown, decided) less than FEED_KEEP_S ago."""
    row = c.db.one("SELECT migrated_at FROM coins WHERE mint=?", (mint,)) or {}
    t0 = num(row.get("migrated_at")) or num(ts)
    return t0 is not None and now - t0 < FEED_KEEP_S


def feed(c, limit_n=18, now=None) -> list:
    """Coins still in play, newest decision first: live decisions and signal-stage skips from the last FEED_KEEP_S.
    DECISION 167 (owner t923u / t925u): bought coins (open or closed, any day) and expired entries are dropped; before, every
    bought row ranked first forever (rank 'bought' = 0) and the list had no age limit, so old buys stayed pinned at the top."""
    s = c.s
    ru = rules_of(s)
    now = float(now or c.clock())
    done = traded_mints(c)
    sigs = c.db.rows("SELECT * FROM strat_yc_signals WHERE ts>? ORDER BY id DESC LIMIT 30", (now - FEED_KEEP_S,))
    evs = c.db.rows("SELECT * FROM ypc_evals WHERE ts>? ORDER BY id DESC LIMIT 120", (now - FEED_KEEP_S,))
    by_ev = {e["mint"]: e for e in evs}
    out, seen = [], set(done)
    for sg in sigs:
        if sg["mint"] in seen or not _fresh(c, sg["mint"], sg.get("ts"), now):
            continue
        seen.add(sg["mint"])
        out.append(build_one(c, ru, sg["mint"], sg.get("name"), by_ev.get(sg["mint"]), sg, now))
    for e in evs:
        if e["mint"] in seen or not _fresh(c, e["mint"], e.get("ts"), now):
            continue
        seen.add(e["mint"])
        out.append(build_one(c, ru, e["mint"], e.get("name"), e, None, now))
        if len(out) >= limit_n:
            break
    out = [x for x in out if x["state"] != "bought"]
    rank = {"passed": 1, "signal": 2, "skipped": 3}
    out.sort(key=lambda x: x["at"] or "", reverse=True)          # newest first ...
    out.sort(key=lambda x: rank.get(x["state"], 4))              # ... then live stops, the rest (stable)
    return out[:limit_n]


def watching(c, ru, now=None, limit_n=6) -> list:
    """Graduates the desk has seen a surge on that are waiting for the 5-minute mark (not yet evaluated)."""
    now = float(now or c.clock())
    rows = c.db.rows(
        "SELECT c.mint,c.name,c.symbol,c.pool_label,c.migrated_at,c.first_seen,"
        "(SELECT MIN(s.ts) FROM surges s WHERE s.mint=c.mint) surge_ts FROM coins c "
        "WHERE c.migrated_at BETWEEN ? AND ? AND c.pool_label LIKE '%pump%' "
        "AND NOT EXISTS(SELECT 1 FROM ypc_evals e WHERE e.mint=c.mint) ORDER BY c.migrated_at DESC LIMIT 40",
        (now - ru["delayS"] - 600, now))
    out = []
    done = traded_mints(c)                                         # DECISION 167: never a coin already bought live
    for r in rows:
        if r["surge_ts"] is None or r["mint"] in done:
            continue
        dts = max(float(r["migrated_at"]), float(r["first_seen"] or 0)) + ru["delayS"]
        d = {"s": c.s, "pool_label": r["pool_label"], "migrated_at": r["migrated_at"], "surge_ts": r["surge_ts"], "stops": [], "upto": "surge",
             "inferred": False}
        rows_ = coin_checks(d, ru)
        left = dts - now
        out.append({"mint": r["mint"], "name": r["name"], "symbol": r["symbol"], "state": "watching",
                    "why": (f"Waiting for the 5-minute mark ({hm(dts)}), {max(0, round(left))}s left" if left > 0 else "At the 5-minute mark, being checked now"),
                    "ready": False, "mc": None, "liq": None, "at": iso_(now), "checks": rows_, "summary": summarize(rows_)})
        if len(out) >= limit_n:
            break
    return out


def funnel(c, ru, now=None) -> dict:
    """Last 24 hours: how many graduates reached each stage, and which check stopped the rest (counts by check)."""
    now = float(now or c.clock())
    since = now - 86400
    one = lambda q, a=(): int((c.db.one(q, a) or {}).get("n") or 0)
    mig = one("SELECT COUNT(*) n FROM coins WHERE migrated_at>? AND pool_label LIKE '%pump%'", (since,))
    surged = one("SELECT COUNT(*) n FROM coins c WHERE c.migrated_at>? AND c.pool_label LIKE '%pump%' AND EXISTS(SELECT 1 FROM surges s WHERE s.mint=c.mint)", (since,))
    evs = c.db.rows("SELECT result, reason, buy_share FROM ypc_evals WHERE ts>?", (since,))
    stops, cleared = {}, 0
    for e in evs:
        g, ok = eval_stop(e["result"], e["reason"], e.get("buy_share"))
        if ok:
            cleared += 1
        else:
            k = g[0]
            stops[k] = stops.get(k, 0) + 1
    bought = one("SELECT COUNT(*) n FROM strat_yc_signals WHERE ts>? AND action='bought'", (since,))
    live_pass = c.db.rows("SELECT action, reason FROM strat_yc_signals WHERE ts>? AND action!='bought'", (since,))
    for r in live_pass:
        k = live_stop(r["action"], r["reason"])
        stops[k] = stops.get(k, 0) + 1
    stop_rows = [{"id": k, "no": NO.get(k), "label": LABEL.get(k, "Other"), "n": n} for k, n in stops.items()]
    stop_rows.sort(key=lambda r: (-r["n"], r["no"] or 99))
    return {"migrated": mig, "surged": surged, "evaluated": len(evs), "cleared": cleared, "bought": bought, "stops": stop_rows}


# ---------------------------------------------------------------- desk-wide "can it buy right now?"
def desk_checks(c, ru) -> list:
    import strat_f as _f
    import qf_checks as qc
    s = c.s
    I = _f.YC
    rows = []
    live = ru["enabled"] and ru["mode"] == "LIVE"
    gm_on = bool(_get(s, "gmgn.enabled", True))
    val = "off" if not ru["enabled"] else (f"on, {ru['mode']} (not LIVE)" if ru["mode"] != "LIVE" else ("LIVE" if gm_on else "LIVE, but GMGN is off"))
    rows.append(_check("live_on", "Young Coin is on", val, "LIVE", live and gm_on, kind="flag"))
    dg = _f.desk_gate(c, inst=I)
    lim, net = dg["killLimitUsd"], dg["killNetUsd"]
    if lim <= 0:
        rows.append(_check("kill", "Daily loss limit", "off", "no daily loss limit", True, kind="flag"))
    else:
        used = max(0.0, -net)
        fill, mark = _fill_vs(used, lim, lower=True)
        rows.append(_check("kill", "Daily loss limit", ("hit, off until 8 AM CT" if dg["killTripped"] else f"used {usd_short(used)} of {usd_short(lim)} · realized {usd_short(net)}"),
                           f"stay above -{usd_short(lim)} today (resets 8 AM CT)", not dg["killTripped"], fill=fill, mark=mark, kind="max"))
    mx, n = dg["maxOpen"], dg["open"]
    rows.append(_check("slots", "Open slots", f"{n} of {mx} used · {max(0, mx - n)} free", "at least one free slot", n < mx,
                       fill=None if not mx else round(100.0 * max(0, mx - n) / mx, 1), kind="flag"))
    g = getattr(c, "gmgn", None)
    halted = bool(g.halted()) if g is not None and hasattr(g, "halted") else bool(c.db.meta("gmgn_halted", False))
    rows.append(_check("halt", "Desk halt", "halted" if halted else "clear", "not halted", not halted, kind="flag"))
    gated = None
    try:
        import gmgn
        gated = gmgn.GATE.buy_blocked()
    except Exception:
        pass
    rows.append(_check("gate", "GMGN rate gate", str(gated)[:80] if gated else "clear", "gate clear", not gated, kind="flag"))
    nmax = ru["maxTicketsNight"]
    if nmax:
        nn = int((c.db.one("SELECT COUNT(*) n FROM gmgn_orders WHERE night=? AND mode='LIVE' AND a_kind='yc' AND status NOT IN ('refused','failed')", (c.night,)) or {}).get("n") or 0)
        rows.append(_check("night", "Tonight's tickets", f"{nn} of {nmax} used", f"under {nmax}", nn < nmax, kind="max"))
    keep = ru["dipReserveUsd"]
    wal = qc._wallet_cache(c)
    left = None
    if keep > 0 and wal.get("walletLamports") is not None and wal.get("solUsd"):
        try:
            from agents.gmgn_trader import buy_cost_lamports, committed_lamports, free_lamports, LAMPORTS
            lam = int(round(ru["tradeUsd"] / wal["solUsd"] * 1_000_000_000))
            cost = buy_cost_lamports(s, lam)
            free = free_lamports(s, wal["walletLamports"], committed_lamports(c.db, "LIVE"))
            left = (free - cost) / 1_000_000_000 * wal["solUsd"]
        except Exception:
            left = None
    if keep <= 0:
        rows.append(_check("reserve", "Wallet kept for dips", "off", "no reserve", True, kind="flag"))
    elif left is None:
        rows.append(_check("reserve", "Wallet kept for dips", "not known yet", f"keep at least {usd_short(keep)} free after this buy", None,
                           note="shown when a recent wallet balance is already cached"))
    else:
        fill, mark = _fill_vs(left, keep)
        rows.append(_check("reserve", "Wallet kept for dips", f"{usd_short(left)} would be left", f"keep at least {usd_short(keep)} free for Hot Dip / Wide Dip",
                           left >= keep - 1e-9, fill=fill, mark=mark))
    return rows


def payload(c, limit_n=18) -> dict:
    """Everything the app's Young Coin checklist needs; merged into ypc.json liveBook. Never raises."""
    ru = rules_of(c.s)
    out = {"ycRules": ru, "checkOrder": [{"id": g[0], "no": i + 1, "stage": g[1], "label": g[2]} for i, g in enumerate(GATES)]}
    try:
        wt = watching(c, ru)
        fd = feed(c, limit_n=limit_n)
        out["feed"] = wt + fd
        out["watching"] = len(out["feed"])
        out["near"] = sum(1 for x in fd if x["state"] == "passed")
    except Exception as e:
        out.update(feed=[], watching=0, near=0)
        c.error("yc_checks", "feed", repr(e)[:200])
    try:
        out["deskChecks"] = desk_checks(c, ru)
    except Exception as e:
        out["deskChecks"] = []
        c.error("yc_checks", "desk", repr(e)[:200])
    try:
        out["funnel"] = funnel(c, ru)
    except Exception as e:
        c.error("yc_checks", "funnel", repr(e)[:200])
    return out
