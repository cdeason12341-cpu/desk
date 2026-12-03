"""DECISION 155 (owner t871u): pre-buy guards shared by Wide Dip, Hot Dip and Quick Flip (all buy through GmgnTrader.f_buy).

1. Block list: a settings-driven list of pool types (desk.blocked_pools, e.g. "fluxbeam") and creator wallets
   (desk.blocked_creators). T868 found 511 of 549 desk-seen Fluxbeam coins come from one creator wallet and none of them can be sold.
2. Sell-quote round trip: before a live buy, quote buying the intended lamports and selling the tokens that buy returns, on
   Jupiter's read-only lite-api (NOT the GMGN rate gate). Skip when the round trip returns less than desk.min_roundtrip_pct
   (0 = off). A quote that fails, times out or has no buy route is UNKNOWN and the buy is skipped (fail closed), logged as such.

Pure helpers + one async quote function. Nothing here signs, sends or changes a position.
"""
from __future__ import annotations
import asyncio, time
import jupiter

SOL = "So11111111111111111111111111111111111111112"
DEFAULT_POOLS = "fluxbeam"
DEFAULT_CREATORS = "9xktsfVwZqWfCFYusFpWvYZYU9MZJXfPaYqYco3ckZyg"
OFF_WORDS = ("", "none", "off", "-", "no", "nothing")
CACHE_TTL_S = 600.0
_CACHE: dict = {}                     # mint -> (ts, result) last round-trip result, for the checklist rows


def _get(s, key, default):
    try:
        v = s[key]
    except Exception:
        return default
    return default if v is None else v


def split_list(raw) -> list[str]:
    out = []
    for p in str(raw or "").replace(";", ",").replace("\n", ",").replace(" ", ",").split(","):
        p = p.strip()
        if p.lower() in OFF_WORDS:
            continue
        out.append(p)
    return out


def blocked_pools(s) -> list[str]:
    return [p.lower() for p in split_list(_get(s, "desk.blocked_pools", DEFAULT_POOLS))]


def blocked_creators(s) -> list[str]:
    return split_list(_get(s, "desk.blocked_creators", DEFAULT_CREATORS))


def min_roundtrip_pct(s) -> float:
    try:
        return max(0.0, float(_get(s, "desk.min_roundtrip_pct", 80.0)))
    except (TypeError, ValueError):
        return 80.0


def roundtrip_timeout_s(s) -> float:
    try:
        return max(0.5, float(_get(s, "desk.roundtrip_timeout_s", 3.0)))
    except (TypeError, ValueError):
        return 3.0


def pool_matches(label, blocked) -> str | None:
    """'fluxbeam' matches pool_label 'fluxbeam' and 'dex:fluxbeam' (and a DexScreener dexId)."""
    lab = str(label or "").strip().lower()
    if not lab:
        return None
    for b in blocked:
        if lab == b or lab.endswith(":" + b) or lab.startswith(b + ":") or lab.startswith(b + "-"):
            return b
    return None


def short(addr, n=8) -> str:
    return (str(addr)[:n] + "…") if addr else "?"


def coin_row(db, mint) -> dict:
    if not mint:
        return {}
    try:
        return db.one("SELECT pool_label, creator, pool FROM coins WHERE mint=?", (mint,)) or {}
    except Exception:
        return {}


def block_reason(db, s, mint, pair=None, row=None) -> str | None:
    """None = not blocked. Otherwise the reason text. Looks at the desk coins row (pool_label, creator) and, when a
    DexScreener pair is at hand, its dexId. A coin with no row and no pair cannot be matched (the round-trip check covers it)."""
    pools, creators = blocked_pools(s), blocked_creators(s)
    if not pools and not creators:
        return None
    row = row if row is not None else coin_row(db, mint)
    hit = pool_matches((row or {}).get("pool_label"), pools)
    if not hit and isinstance(pair, dict):
        hit = pool_matches(pair.get("dexId"), pools)
    if hit:
        return f"blocked by desk list: {hit} pool"
    cr = (row or {}).get("creator")
    if cr and cr in creators:
        return f"blocked by desk list: creator {short(cr)}"
    return None


def blocklist_need_text(s) -> str:
    pools, creators = blocked_pools(s), blocked_creators(s)
    if not pools and not creators:
        return "off (no blocked pool types or creators)"
    bits = []
    if pools:
        bits.append("pool " + ", ".join(pools))
    if creators:
        bits.append(f"{len(creators)} creator wallet" + ("s" if len(creators) != 1 else ""))
    return "not on the blocked list: " + " · ".join(bits)


# ---- round trip ----------------------------------------------------------------------------------------------

def remember(mint, res) -> None:
    if mint and isinstance(res, dict):
        _CACHE[mint] = (time.time(), dict(res))
        if len(_CACHE) > 400:
            for k in sorted(_CACHE, key=lambda k: _CACHE[k][0])[:100]:
                _CACHE.pop(k, None)


def recall(mint, now=None) -> dict | None:
    v = _CACHE.get(mint)
    if not v:
        return None
    if float(now or time.time()) - v[0] > CACHE_TTL_S:
        return None
    return {**v[1], "ageS": round(float(now or time.time()) - v[0], 1)}


async def roundtrip(mint, lamports, min_pct, timeout_s=3.0, quote=None) -> dict:
    """Quote buy `lamports` of SOL -> mint, then sell exactly the tokens that returns -> SOL.
    status: 'off' | 'pass' | 'fail' | 'unknown'. pct = SOL back / SOL in x 100. Never raises."""
    q = quote or jupiter.quote
    res = {"status": "off", "pct": None, "min": float(min_pct or 0), "lamports": int(lamports or 0), "src": "jupiter"}
    if not min_pct or float(min_pct) <= 0:
        res["reason"] = "round-trip check off"
        return res
    if not lamports or int(lamports) <= 0:
        res.update(status="unknown", reason="no buy size to quote")
        return res
    t0 = time.time()
    try:
        buy = await asyncio.wait_for(q(SOL, mint, int(lamports)), timeout=timeout_s)
    except asyncio.TimeoutError:
        res.update(status="unknown", reason=f"buy quote timed out after {timeout_s:g}s")
        return res
    except Exception as e:
        res.update(status="unknown", reason=f"buy quote failed ({type(e).__name__})")
        return res
    if not (buy or {}).get("ok"):
        err = str((buy or {}).get("error") or "no answer")[:80]
        res.update(status="unknown", reason=("no buy route on Jupiter yet, cannot verify a sell: " if (buy or {}).get("no_route") else "buy quote failed: ") + err)
        return res
    tokens = int(buy.get("out") or 0)
    res["tokens"] = tokens
    if tokens <= 0:
        res.update(status="unknown", reason="buy quote returned 0 tokens")
        return res
    left = max(0.3, timeout_s - (time.time() - t0))
    try:
        sell = await asyncio.wait_for(q(mint, SOL, tokens), timeout=left)
    except asyncio.TimeoutError:
        res.update(status="unknown", reason=f"sell quote timed out after {timeout_s:g}s")
        return res
    except Exception as e:
        res.update(status="unknown", reason=f"sell quote failed ({type(e).__name__})")
        return res
    if not (sell or {}).get("ok"):
        err = str((sell or {}).get("error") or "no answer")[:80]
        if (sell or {}).get("no_route"):
            res.update(status="fail", pct=0.0, reason=f"no sell route on Jupiter: {err}")
        else:
            res.update(status="unknown", reason=f"sell quote failed: {err}")
        return res
    back = int(sell.get("out") or 0)
    pct = 100.0 * back / int(lamports)
    res.update(pct=round(pct, 3), back=back, impact_pct=sell.get("impact_pct"), route=sell.get("route"))
    if pct + 1e-9 >= float(min_pct):
        res.update(status="pass", reason=f"sell-back returns {pct:.1f}% of the buy-in (min {float(min_pct):g}%)")
    else:
        res.update(status="fail", reason=f"sell-back returns only {pct:.3g}% of the buy-in (min {float(min_pct):g}%)")
    return res


def skip_reason(res) -> str | None:
    """Reason text when this result must stop the buy, else None."""
    st = (res or {}).get("status")
    if st == "fail":
        return "sell-quote check failed: " + str(res.get("reason"))
    if st == "unknown":
        return "sell-quote check unknown, skipped for safety: " + str(res.get("reason"))
    return None


def roundtrip_row_value(res, min_pct) -> tuple[str, bool | None]:
    """(value text, pass) for the checklist row from the last remembered result."""
    if not min_pct or float(min_pct) <= 0:
        return "off", True
    if not res:
        return "checked at buy", None
    st = res.get("status")
    if st == "pass":
        return f"{res.get('pct'):.1f}% back", True
    if st == "fail":
        return (f"{res.get('pct'):.2f}% back" if res.get("pct") is not None else "no sell route"), False
    if st == "unknown":
        return "unknown · " + str(res.get("reason"))[:60], False
    return "checked at buy", None
