"""DECISION 175 (owner t982u): Copy A7NPQ prices a coin without DexScreener.

The target's own buy tx (jsonParsed getTransaction, already fetched to classify it) names the pool: the pool-program instructions list
its accounts (pump.fun curve / PumpSwap / Raydium / Orca / Meteora). One free-RPC getMultipleAccounts on those candidates finds the pool
(poolprice.describe), reads its current USD price, an estimate of its liquidity and market cap, and the price HE paid is taken from the
pool's own balance change in that tx (SOL into the pool / tokens out), which is exact and has no fee / rent / tip noise.
Read-only: never signs or sends anything. No paid data."""
from __future__ import annotations
import poolprice as pp
from solana import WSOL

MAX_CANDS = 40
CHUNK = 10            # publicnode rejects getMultipleAccounts with more than 10 keys (HTTP 403); the official RPC takes 100
SKIP = {"11111111111111111111111111111111", WSOL, "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA", "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
        "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL", "ComputeBudget111111111111111111111111111111", "SysvarRent111111111111111111111111111111111",
        "SysvarC1ock11111111111111111111111111111111", "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr"}
SKIP |= set(pp.KIND_BY_PROGRAM)
RENT_TOKEN_ACCT = 2039280


def _keys(t) -> list[str]:
    return [k["pubkey"] if isinstance(k, dict) else k for k in t["transaction"]["message"]["accountKeys"]]


def candidates(t, mint, wallet=None) -> list[str]:
    """Pool-program accounts named in the tx (outer + inner instructions), the mint's pump.fun curve first."""
    out, seen = [], {mint, wallet} | SKIP
    cur = pp.curve_address(mint)
    if cur:
        out.append(cur); seen.add(cur)
    msg, meta = t["transaction"]["message"], t.get("meta") or {}
    ixs = list(msg.get("instructions") or []) + [i for g in meta.get("innerInstructions") or [] for i in g.get("instructions") or []]
    for ix in ixs:
        if ix.get("programId") in pp.KIND_BY_PROGRAM:
            for a in ix.get("accounts") or []:
                if a not in seen:
                    seen.add(a); out.append(a)
    return out[:MAX_CANDS]


def _set_decimals(spec, mint, dec):
    if spec["kind"] == "pump_curve":
        return
    for side in ("a", "b"):
        if f"dec_{side}" not in spec:
            m = spec.get(f"mint_{side}")
            spec[f"dec_{side}"] = dec if m == mint else (9 if m == WSOL else 6)


def _bal(arr, idx):
    for b in arr or []:
        if b.get("accountIndex") == idx:
            return int(b["uiTokenAmount"]["amount"])
    return 0


def exec_price(t, spec, mint, dec):
    """Quote-asset price (SOL or USD per whole token) of the swap in this tx, from the pool's own balance change. None if unclear."""
    try:
        keys, m = _keys(t), t["meta"]
        pre_t, post_t = m.get("preTokenBalances") or [], m.get("postTokenBalances") or []
        if spec["kind"] == "pump_curve":
            i = keys.index(spec["pool"])
            dq = (int(m["postBalances"][i]) - int(m["preBalances"][i])) / 1e9
            dt = sum(int(b["uiTokenAmount"]["amount"]) for b in post_t if b.get("owner") == spec["pool"] and b.get("mint") == mint) \
                - sum(int(b["uiTokenAmount"]["amount"]) for b in pre_t if b.get("owner") == spec["pool"] and b.get("mint") == mint)
            dt /= 10 ** dec
        else:
            ia, ib = keys.index(spec["vault_a"]), keys.index(spec["vault_b"])
            da = (_bal(post_t, ia) - _bal(pre_t, ia)) / 10 ** spec["dec_a"]
            db = (_bal(post_t, ib) - _bal(pre_t, ib)) / 10 ** spec["dec_b"]
            dt, dq = (da, db) if spec["a_is_mint"] else (db, da)
        if dq > 0 and dt < 0:
            return dq / -dt
    except Exception:
        pass
    return None


def _usd(spec, p, sol_usd):
    if spec["quote"] == WSOL:
        return p * sol_usd if sol_usd else None
    return p if spec["quote"] in pp.USD_MINTS else None


def _liq_mc(spec, datas, mint, p_usd, sol_usd):
    """(liquidity USD ~ both sides like DexScreener, market cap USD) where cheaply known, else None."""
    liq = mc = None
    try:
        if spec["kind"] == "pump_curve":
            liq = pp.u64(datas[0], 32) / 1e9 * sol_usd * 2
            mc = pp.u64(datas[0], 40) / 1e6 * p_usd
        elif spec["kind"] in pp.VAULT_KINDS:
            qi = 2 if spec["a_is_mint"] else 1
            q = pp.token_amount(datas[qi]) / 10 ** (spec["dec_b"] if spec["a_is_mint"] else spec["dec_a"])
            liq = q * (sol_usd if spec["quote"] == WSOL else 1.0) * 2
            if spec["kind"] == "pumpswap" and mint.endswith("pump"):
                mc = p_usd * 1e9
    except Exception:
        pass
    return liq, mc


async def _multi(net, keys):
    """getMultipleAccounts over keys in chunks of 10, in order. Missing / failed chunk -> None entries."""
    import asyncio

    async def one(ch):
        try:
            v = (await net.rpc("getMultipleAccounts", [ch, {"encoding": "base64", "commitment": "confirmed"}], timeout=5) or {}).get("value") or []
            return v if len(v) == len(ch) else [None] * len(ch)
        except Exception:
            return [None] * len(ch)
    parts = await asyncio.gather(*[one(keys[i:i + CHUNK]) for i in range(0, len(keys), CHUNK)])
    return [a for p in parts for a in p]


async def read(net, t, mint, dec, wallet, sol_usd):
    """-> {px, px_sol, his_px, liq, mc, kind, pool, spec} or None (no supported pool found / RPC trouble). Never raises."""
    try:
        cands = candidates(t, mint, wallet)
        if not cands or not sol_usd:
            return None
        vals = await _multi(net, cands)
        cur = pp.curve_address(mint)
        for addr, acc in zip(cands, vals):
            if not acc:
                continue
            if acc["owner"] == pp.PUMP_PROGRAM and addr != cur:
                continue
            try:
                data = pp.b64(acc)
                spec = pp.describe(addr, acc["owner"], data, mint)
                _set_decimals(spec, mint, dec)
                datas = [data]
                if len(spec["accounts"]) > 1:
                    vv = (await net.rpc("getMultipleAccounts", [spec["accounts"], {"encoding": "base64", "commitment": "confirmed"}], timeout=5) or {}).get("value") or []
                    if len(vv) != len(spec["accounts"]):
                        continue
                    datas = [pp.b64(v) for v in vv]
                p_q = pp.price_in_quote(spec, datas)
            except Exception:
                continue
            px = _usd(spec, p_q, sol_usd)
            if not px:
                continue
            ex = exec_price(t, spec, mint, dec)
            liq, mc = _liq_mc(spec, datas, mint, px, sol_usd)
            return {"px": px, "px_sol": p_q if spec["quote"] == WSOL else None, "his_px": _usd(spec, ex, sol_usd) if ex else None,
                    "liq": liq, "mc": mc, "kind": spec["kind"], "pool": addr, "spec": spec}
    except Exception:
        return None
    return None


async def fresh(net, spec, sol_usd):
    """Current USD price of an already-identified pool (one getMultipleAccounts); None if unreadable."""
    try:
        vals = (await net.rpc("getMultipleAccounts", [spec["accounts"], {"encoding": "base64", "commitment": "confirmed"}], timeout=4) or {}).get("value") or []
        if len(vals) != len(spec["accounts"]):
            return None
        return _usd(spec, pp.price_in_quote(spec, [pp.b64(v) for v in vals]), sol_usd)
    except Exception:
        return None
