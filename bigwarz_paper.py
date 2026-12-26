#!/usr/bin/env python3
"""Standalone ultra-lightweight PAPER copy-trading runner for BIGWARZ.

PAPER ONLY: watches FRT8YuLJ9q8PPX2o4RUiJ9hWL427hNmMJ2M6JdgGgzwK via free public
Solana RPC, enforces +3.0s copy lag, quotes live via Jupiter lite-api (with
DexScreener fallback), and writes data/bigwarz_paper.db + data/bigwarz_paper.json.
No real orders, no wallet keys, no GMGN, no Helius.
"""
from __future__ import annotations

import json
import os
import signal
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

import bigwarz_paper_core as core

RPC_URL = os.environ.get("BIGWARZ_RPC_URL", "https://api.mainnet-beta.solana.com")
JUP_QUOTE_URL = "https://lite-api.jup.ag/swap/v1/quote"
DEXSCREENER_TOKENS_URL = "https://api.dexscreener.com/latest/dex/tokens/"
USER_AGENT = "desk-bigwarz-paper/1.0"

POLL_INTERVAL_S = 4.0
MARK_INTERVAL_S = 60.0
SOL_PRICE_INTERVAL_S = 300.0
SNAPSHOT_INTERVAL_S = 30.0
MAX_BACKOFF_S = 60.0

_RUNNING = True


def _handle_signal(signum: int, _frame: Any) -> None:
    global _RUNNING
    print(f"[bigwarz] received signal {signum}, shutting down cleanly...", flush=True)
    _RUNNING = False


def _http_json(url: str, data: bytes | None = None, timeout: float = 12.0) -> Any:
    headers = {"User-Agent": USER_AGENT}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def rpc_call(method: str, params: list[Any], timeout: float = 15.0) -> Any:
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode("utf-8")
    res = _http_json(RPC_URL, data=payload, timeout=timeout)
    if isinstance(res, dict) and "error" in res:
        raise RuntimeError(f"RPC error: {res['error']}")
    return res.get("result") if isinstance(res, dict) else None


def fetch_sol_usd(fallback: float = 60.0) -> float:
    try:
        q = urllib.parse.urlencode({
            "inputMint": core.SOL_MINT,
            "outputMint": core.USDC_MINT,
            "amount": 100_000_000,
            "slippageBps": 100,
        })
        res = _http_json(f"{JUP_QUOTE_URL}?{q}", timeout=8.0)
        out_usdc = int(res.get("outAmount") or 0) / 1e6
        px = out_usdc * 10.0
        if 5.0 < px < 5000.0:
            return px
    except Exception:
        pass
    try:
        res = _http_json(f"{DEXSCREENER_TOKENS_URL}{core.SOL_MINT}", timeout=8.0)
        pairs = res.get("pairs") or []
        if pairs:
            px = float(pairs[0].get("priceUsd") or 0)
            if 5.0 < px < 5000.0:
                return px
    except Exception:
        pass
    return fallback


def fetch_dexscreener_tokens(mints: list[str]) -> dict[str, tuple[float, str | None]]:
    """Batch fetch spot priceUsd and symbol for up to 30 Solana mints per call."""
    out: dict[str, tuple[float, str | None]] = {}
    if not mints:
        return out
    for i in range(0, len(mints), 30):
        chunk = mints[i : i + 30]
        try:
            res = _http_json(f"{DEXSCREENER_TOKENS_URL}{','.join(chunk)}", timeout=10.0)
            pairs = res.get("pairs") or []
            best: dict[str, tuple[float, float, str | None]] = {}
            for p in pairs:
                if p.get("chainId") != "solana":
                    continue
                base = p.get("baseToken") or {}
                mint = base.get("address")
                if mint not in chunk:
                    continue
                try:
                    px = float(p.get("priceUsd") or 0)
                except (TypeError, ValueError):
                    continue
                if px <= 0:
                    continue
                liq = float((p.get("liquidity") or {}).get("usd") or 0)
                sym = base.get("symbol") or None
                prev = best.get(mint)
                if prev is None or liq > prev[0]:
                    best[mint] = (liq, px, sym)
            for mint, (_liq, px, sym) in best.items():
                out[mint] = (px, sym)
        except Exception as e:
            print(f"[bigwarz] dexscreener batch warn: {e}", flush=True)
    return out


def quote_buy_live(
    mint: str,
    decimals: int,
    ticket_usd: float,
    sol_usd: float,
) -> tuple[float | None, str]:
    """Get live executable BUY price_usd via Jupiter lite-api, falling back to DexScreener."""
    # Primary: USDC -> token for exact ticket_usd
    try:
        q = urllib.parse.urlencode({
            "inputMint": core.USDC_MINT,
            "outputMint": mint,
            "amount": max(1, int(round(ticket_usd * 1e6))),
            "slippageBps": 500,
        })
        res = _http_json(f"{JUP_QUOTE_URL}?{q}", timeout=8.0)
        out_raw = int(res.get("outAmount") or 0)
        if out_raw > 0:
            tokens_out = out_raw / (10 ** decimals)
            if tokens_out > 0:
                return (ticket_usd / tokens_out, "jupiter")
    except Exception:
        pass

    # Secondary Jupiter route: SOL -> token
    try:
        lamports = max(1, int(round((ticket_usd / sol_usd) * 1e9)))
        q = urllib.parse.urlencode({
            "inputMint": core.SOL_MINT,
            "outputMint": mint,
            "amount": lamports,
            "slippageBps": 500,
        })
        res = _http_json(f"{JUP_QUOTE_URL}?{q}", timeout=8.0)
        out_raw = int(res.get("outAmount") or 0)
        if out_raw > 0:
            tokens_out = out_raw / (10 ** decimals)
            if tokens_out > 0:
                return (ticket_usd / tokens_out, "jupiter")
    except Exception:
        pass

    # Fallback: DexScreener spot + explicit adverse slippage
    ds = fetch_dexscreener_tokens([mint]).get(mint)
    if ds and ds[0] > 0:
        return (core.apply_dexscreener_fallback_price("BUY", ds[0]), "dexscreener_est")

    return (None, "none")


def quote_sell_live(
    mint: str,
    decimals: int,
    tokens_to_sell: float,
    sol_usd: float,
) -> tuple[float | None, str]:
    """Get live executable SELL price_usd via Jupiter lite-api, falling back to DexScreener."""
    raw_in = int(round(tokens_to_sell * (10 ** decimals)))
    if raw_in > 0:
        # Primary: token -> USDC
        try:
            q = urllib.parse.urlencode({
                "inputMint": mint,
                "outputMint": core.USDC_MINT,
                "amount": raw_in,
                "slippageBps": 500,
            })
            res = _http_json(f"{JUP_QUOTE_URL}?{q}", timeout=8.0)
            out_usdc = int(res.get("outAmount") or 0) / 1e6
            if out_usdc > 0 and tokens_to_sell > 0:
                return (out_usdc / tokens_to_sell, "jupiter")
        except Exception:
            pass

        # Secondary Jupiter route: token -> SOL
        try:
            q = urllib.parse.urlencode({
                "inputMint": mint,
                "outputMint": core.SOL_MINT,
                "amount": raw_in,
                "slippageBps": 500,
            })
            res = _http_json(f"{JUP_QUOTE_URL}?{q}", timeout=8.0)
            out_sol = int(res.get("outAmount") or 0) / 1e9
            if out_sol > 0 and tokens_to_sell > 0:
                return ((out_sol * sol_usd) / tokens_to_sell, "jupiter")
        except Exception:
            pass

    # Fallback: DexScreener spot + explicit adverse slippage
    ds = fetch_dexscreener_tokens([mint]).get(mint)
    if ds and ds[0] > 0:
        return (core.apply_dexscreener_fallback_price("SELL", ds[0]), "dexscreener_est")

    return (None, "none")


class BigwarzPaperRunner:
    def __init__(
        self,
        db_path: str = core.DEFAULT_DB_PATH,
        snapshot_path: str = core.DEFAULT_SNAPSHOT_PATH,
    ) -> None:
        self.db_path = db_path
        self.snapshot_path = snapshot_path
        self.con = core.open_db(db_path)
        self.symbol_cache: dict[str, str] = {}
        self.sol_usd = float(core.get_meta(self.con, "last_sol_usd", 60.0) or 60.0)
        self.last_sol_at = 0.0
        self.last_mark_at = 0.0
        self.last_snap_at = 0.0
        self.backoff_s = 0.0
        now = time.time()
        if core.get_meta(self.con, "started_at") is None:
            core.set_meta(self.con, "started_at", now)
            core.set_meta(self.con, "polls", 0)
            core.set_meta(self.con, "rpc_errors", 0)
            core.set_meta(self.con, "swaps_seen", 0)
        core.set_meta(self.con, "last_heartbeat", now)
        self.con.commit()

    def resolve_symbol(self, mint: str) -> str:
        if mint in self.symbol_cache:
            return self.symbol_cache[mint]
        ds = fetch_dexscreener_tokens([mint]).get(mint)
        if ds and ds[1]:
            self.symbol_cache[mint] = ds[1]
            return ds[1]
        short = f"{mint[:4]}..{mint[-4:]}"
        return short

    def _seed_if_fresh(self) -> None:
        """On first boot with no seen_sigs, seed latest signatures without backfilling old trades."""
        cnt = self.con.execute("SELECT COUNT(*) FROM seen_sigs").fetchone()[0]
        if cnt > 0:
            return
        sigs = rpc_call("getSignaturesForAddress", [core.WALLET, {"limit": 10}]) or []
        now = time.time()
        for s in sigs:
            self.con.execute(
                "INSERT OR IGNORE INTO seen_sigs(sig, slot, block_time, seen_at, parsed_action, note) "
                "VALUES(?,?,?,?,?,?)",
                (s.get("signature"), s.get("slot"), s.get("blockTime"), now, "seed", "startup_baseline"),
            )
        if sigs:
            core.set_meta(self.con, "last_sig", sigs[0].get("signature"))
        self.con.commit()
        print(f"[bigwarz] seeded {len(sigs)} baseline signatures (forward paper copy starts now)", flush=True)

    def _process_signature(self, sig_info: dict[str, Any]) -> bool:
        sig = sig_info.get("signature")
        if not sig:
            return False
        exists = self.con.execute("SELECT 1 FROM seen_sigs WHERE sig=?", (sig,)).fetchone()
        if exists:
            return False

        slot = sig_info.get("slot")
        bt = sig_info.get("blockTime")
        detected_at = time.time()

        if sig_info.get("err") is not None:
            self.con.execute(
                "INSERT OR IGNORE INTO seen_sigs(sig, slot, block_time, seen_at, parsed_action, note) VALUES(?,?,?,?,?,?)",
                (sig, slot, bt, detected_at, "ignored_err", "tx_err"),
            )
            self.con.commit()
            return False

        tx = rpc_call(
            "getTransaction",
            [sig, {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 1}],
        )
        if tx is None:
            # RPC node may not have indexed the tx yet; retry next poll
            return False

        swaps = core.parse_leader_swaps(tx, wallet=core.WALLET, sol_usd=self.sol_usd)
        if not swaps:
            self.con.execute(
                "INSERT OR IGNORE INTO seen_sigs(sig, slot, block_time, seen_at, parsed_action, note) VALUES(?,?,?,?,?,?)",
                (sig, slot, bt, detected_at, "ignored", "not_spl_swap"),
            )
            self.con.commit()
            return False

        swaps_seen = int(core.get_meta(self.con, "swaps_seen", 0) or 0) + len(swaps)
        core.set_meta(self.con, "swaps_seen", swaps_seen)

        # Enforce +3.0s copy lag before quoting
        effective_bt = swaps[0].get("block_time") or bt
        detect_lag, wait_s = core.compute_copy_lag_wait(effective_bt, detected_at, core.COPY_LAG_S)
        if wait_s > 0:
            time.sleep(wait_s)

        actions = []
        for sw in swaps:
            mint = sw["mint"]
            decimals = int(sw.get("decimals") or 6)
            sym = self.resolve_symbol(mint)
            side = sw["side"]
            if side == "BUY":
                px, src = quote_buy_live(mint, decimals, core.TICKET_USD, self.sol_usd)
                exec_at = time.time()
                res = core.execute_paper_buy(
                    self.con,
                    mint=mint,
                    symbol=sym,
                    decimals=decimals,
                    leader_sig=sig,
                    block_time=effective_bt,
                    detected_at=detected_at,
                    executed_at=exec_at,
                    leader_notional_usd=sw.get("leader_notional_usd"),
                    leader_price_usd=sw.get("leader_price_usd"),
                    paper_price_usd=px,
                    quote_source=src,
                    sol_usd=self.sol_usd,
                )
                actions.append(f"BUY:{sym}:{res['status']}")
                print(
                    f"[bigwarz] BUY {sym} ({mint[:6]}..) status={res['status']} src={src} "
                    f"px={px} leader_px={sw.get('leader_price_usd')} slip={res.get('slippage_vs_leader_pct')} "
                    f"detect_lag={detect_lag:.2f}s",
                    flush=True,
                )
            elif side == "SELL":
                pos = core._get_open_position(self.con, mint)
                frac = float(sw.get("sell_fraction") or 1.0)
                if pos is not None and float(pos["open_tokens"]) > 0:
                    est_tokens = float(pos["open_tokens"]) * min(1.0, max(0.0, frac))
                    px, src = quote_sell_live(mint, decimals, est_tokens, self.sol_usd)
                else:
                    px, src = (None, "none")
                exec_at = time.time()
                res = core.execute_paper_sell(
                    self.con,
                    mint=mint,
                    symbol=sym,
                    decimals=decimals,
                    leader_sig=sig,
                    block_time=effective_bt,
                    detected_at=detected_at,
                    executed_at=exec_at,
                    leader_notional_usd=sw.get("leader_notional_usd"),
                    leader_price_usd=sw.get("leader_price_usd"),
                    sell_fraction=frac,
                    paper_price_usd=px,
                    quote_source=src,
                    sol_usd=self.sol_usd,
                )
                actions.append(f"SELL:{sym}:{res['status']}")
                print(
                    f"[bigwarz] SELL {sym} ({mint[:6]}..) frac={frac*100:.1f}% status={res['status']} src={src} "
                    f"pnl={res.get('realized_pnl_usd')} slip={res.get('slippage_vs_leader_pct')}",
                    flush=True,
                )

        self.con.execute(
            "INSERT OR IGNORE INTO seen_sigs(sig, slot, block_time, seen_at, parsed_action, note) VALUES(?,?,?,?,?,?)",
            (sig, slot, bt, detected_at, "swap", ",".join(actions)),
        )
        self.con.commit()
        return True

    def _mark_positions(self) -> None:
        rows = self.con.execute("SELECT DISTINCT mint FROM positions WHERE status='open'").fetchall()
        mints = [r["mint"] for r in rows]
        if not mints:
            return
        pmap = fetch_dexscreener_tokens(mints)
        for m, (_px, sym) in pmap.items():
            if sym:
                self.symbol_cache[m] = sym
        core.mark_open_positions(self.con, pmap)

    def poll_once(self) -> None:
        now = time.time()
        if now - self.last_sol_at >= SOL_PRICE_INTERVAL_S:
            self.sol_usd = fetch_sol_usd(self.sol_usd)
            self.last_sol_at = now
            core.set_meta(self.con, "last_sol_usd", self.sol_usd)

        self._seed_if_fresh()

        last_sig = core.get_meta(self.con, "last_sig", None)
        params: dict[str, Any] = {"limit": 15}
        if last_sig:
            params["until"] = last_sig
        sigs = rpc_call("getSignaturesForAddress", [core.WALLET, params]) or []

        traded = False
        if sigs:
            # Process oldest -> newest
            newest_sig = sigs[0].get("signature")
            all_handled = True
            for s in reversed(sigs):
                did_trade = self._process_signature(s)
                if did_trade:
                    traded = True
                # Check if signature is now recorded in seen_sigs
                if not self.con.execute("SELECT 1 FROM seen_sigs WHERE sig=?", (s.get("signature"),)).fetchone():
                    all_handled = False
                    break
                time.sleep(0.25)  # gentle pacing for public RPC
            if all_handled and newest_sig:
                core.set_meta(self.con, "last_sig", newest_sig)

        polls = int(core.get_meta(self.con, "polls", 0) or 0) + 1
        core.set_meta(self.con, "polls", polls)
        core.set_meta(self.con, "last_heartbeat", time.time())
        core.set_meta(self.con, "last_rpc_ok", time.time())
        self.con.commit()

        if now - self.last_mark_at >= MARK_INTERVAL_S:
            self._mark_positions()
            self.last_mark_at = now

        if traded or (now - self.last_snap_at >= SNAPSHOT_INTERVAL_S):
            core.write_snapshot(self.db_path, self.snapshot_path)
            self.last_snap_at = now

    def run_forever(self) -> None:
        print(
            f"[bigwarz] starting PAPER copy-trader for {core.WALLET} "
            f"(ticket=${core.TICKET_USD:.0f}, lag=+{core.COPY_LAG_S:.1f}s, db={self.db_path})",
            flush=True,
        )
        while _RUNNING:
            try:
                self.poll_once()
                self.backoff_s = 0.0
                sleep_s = POLL_INTERVAL_S
            except urllib.error.HTTPError as e:
                errs = int(core.get_meta(self.con, "rpc_errors", 0) or 0) + 1
                core.set_meta(self.con, "rpc_errors", errs)
                core.set_meta(self.con, "last_heartbeat", time.time())
                self.con.commit()
                self.backoff_s = min(MAX_BACKOFF_S, max(5.0, self.backoff_s * 2.0 or 5.0))
                print(f"[bigwarz] HTTP {e.code} backoff {self.backoff_s:.1f}s: {e.reason}", flush=True)
                sleep_s = self.backoff_s
            except Exception as e:
                errs = int(core.get_meta(self.con, "rpc_errors", 0) or 0) + 1
                core.set_meta(self.con, "rpc_errors", errs)
                core.set_meta(self.con, "last_heartbeat", time.time())
                self.con.commit()
                self.backoff_s = min(MAX_BACKOFF_S, max(5.0, self.backoff_s * 2.0 or 5.0))
                print(f"[bigwarz] poll error backoff {self.backoff_s:.1f}s: {e}", flush=True)
                sleep_s = self.backoff_s

            # Interruptible sleep
            end = time.time() + sleep_s
            while _RUNNING and time.time() < end:
                time.sleep(min(0.5, max(0.05, end - time.time())))

        core.write_snapshot(self.db_path, self.snapshot_path)
        self.con.close()
        print("[bigwarz] exited cleanly.", flush=True)


def main() -> int:
    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)
    runner = BigwarzPaperRunner()
    runner.run_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
