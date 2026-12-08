"""DECISION 175 (owner t982u): Copy A7NPQ prices a coin without DexScreener.

The target's own buy tx (jsonParsed getTransaction, already fetched to classify it) names the pool: the pool-program instructions list
its accounts (pump.fun curve / PumpSwap / Raydium / Orca / Meteora). One free-RPC getMultipleAccounts on those candidates finds the pool
(poolprice.describe), reads its current USD price, an estimate of its liquidity and market cap, and the price HE paid is taken from the
pool's own balance change in that tx (SOL into the pool / tokens out), which is exact and has no fee / rent / tip noise.

DECISION 179 (owner t1000u): on a pump.fun curve, HIS price is the TradeEvent sol_amount / token_amount from the tx log
(the official curve trade size). The curve account's lamport change is ~0.775% higher because 77.5 bps of fees stay on the
account; if the log is missing, that delta is divided by CURVE_ACCT_FEE (1.00775). DexScreener is not a guard fallback
(see copy_a7nq). Read-only: never signs or sends anything. No paid data."""
from __future__ import annotations
import base64, struct
import poolprice as pp
from solana import WSOL, b58encode

MAX_CANDS = 40
CHUNK = 10            # publicnode rejects getMultipleAccounts with more than 10 keys (HTTP 403); the official RPC takes 100
SKIP = {"11111111111111111111111111111111", WSOL, "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA", "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
        "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL", "ComputeBudget111111111111111111111111111111", "SysvarRent111111111111111111111111111111111",
        "SysvarC1ock11111111111111111111111111111111", "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr"}
SKIP |= set(pp.KIND_BY_PROGRAM)
RENT_TOKEN_ACCT = 2039280
TRADE_DISC = bytes([189, 219, 127, 211, 78, 230, 97, 238])  # sha256("event:TradeEvent")[:8]
CURVE_ACCT_FEE = 1.00775  # DECISION 179: fraction of trade SOL that stays on the curve account (77.5 bps of fees)


def trade_sol_tok(t, mint, wallet=None):
    """(sol_lamports, tok_raw) from a pump.fun TradeEvent log for this mint, else None.
    Prefers the copied wallet's own buy when the tx has several events."""
    pick = _pick_event(t, mint, wallet)
    return (pick[0], pick[1]) if pick else None


def _pick_event(t, mint, wallet=None):
    found = []
    for line in (t.get("meta") or {}).get("logMessages") or []:
        if not line.startswith("Program data: "):
            continue
        try:
            b = base64.b64decode(line[14:])
        except Exception:
            continue
        if len(b) < 57 or b[:8] != TRADE_DISC:
            continue
        if b58encode(b[8:40]) != mint:
            continue
        sol, tok = struct.unpack_from("<QQ", b, 40)
        is_buy = bool(b[56])
        user = b58encode(b[57:89]) if len(b) >= 89 else None
        vs = vt = None
        if len(b) >= 113:                                  # DECISION 187: TradeEvent also carries the curve's virtual reserves AFTER this trade
            vs, vt = struct.unpack_from("<QQ", b, 97)
        found.append((sol, tok, is_buy, user, vs, vt))
    if not found:
        return None
    if wallet:
        own = [e for e in found if e[3] == wallet]
        if own:
            found = own
    buys = [e for e in found if e[2] and e[0] > 0 and e[1] > 0]
    return buys[-1] if buys else next((e for e in reversed(found) if e[0] > 0 and e[1] > 0), None)


def post_buy_quote_price(t, spec, datas, p_now, mint, dec, wallet=None):
    """DECISION 187 (owner t1043u): quote-asset price of the pool right AFTER the copied wallet's own trade in tx t (SOL or USD per whole
    token), i.e. without his own price impact. Curve: the TradeEvent's virtual reserves. Vault pools (PumpSwap / Raydium): the current price
    scaled by (post-tx vault ratio / current vault ratio). None when it cannot be read: the caller keeps the average-fill guard."""
    try:
        if spec["kind"] == "pump_curve":
            ev = _pick_event(t, mint, wallet)
            if not ev or not ev[4] or not ev[5]:
                return None
            return (ev[4] / 1e9) / (ev[5] / 10 ** dec)
        if spec["kind"] in pp.VAULT_KINDS:
            keys, m = _keys(t), t["meta"]
            post_t = m.get("postTokenBalances") or []
            ra_p, rb_p = _bal(post_t, keys.index(spec["vault_a"])), _bal(post_t, keys.index(spec["vault_b"]))
            ra_n, rb_n = pp.token_amount(datas[1]), pp.token_amount(datas[2])
            if not (ra_p > 0 and rb_p > 0 and ra_n and rb_n and ra_n > 0 and rb_n > 0 and p_now and p_now > 0):
                return None
            f = (rb_p / ra_p) / (rb_n / ra_n)
            return p_now * (f if spec["a_is_mint"] else 1.0 / f)
    except Exception:
        return None
    return None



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


def exec_price(t, spec, mint, dec, wallet=None):
    """Quote-asset price (SOL or USD per whole token) of the swap in this tx. None if unclear.
    On a pump.fun curve: TradeEvent sol/tok when the log is present, else the curve lamport
    change divided by CURVE_ACCT_FEE (the account also keeps 77.5 bps of fees)."""
    try:
        keys, m = _keys(t), t["meta"]
        pre_t, post_t = m.get("preTokenBalances") or [], m.get("postTokenBalances") or []
        if spec["kind"] == "pump_curve":
            ev = trade_sol_tok(t, mint, wallet)
            if ev:
                return (ev[0] / 1e9) / (ev[1] / 10 ** dec)
            i = keys.index(spec["pool"])
            dq = (int(m["postBalances"][i]) - int(m["preBalances"][i])) / 1e9 / CURVE_ACCT_FEE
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
            ex = exec_price(t, spec, mint, dec, wallet)
            post_q = post_buy_quote_price(t, spec, datas, p_q, mint, dec, wallet)
            liq, mc = _liq_mc(spec, datas, mint, px, sol_usd)
            return {"px": px, "px_sol": p_q if spec["quote"] == WSOL else None, "his_px": _usd(spec, ex, sol_usd) if ex else None, "post_px": _usd(spec, post_q, sol_usd) if post_q else None,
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
