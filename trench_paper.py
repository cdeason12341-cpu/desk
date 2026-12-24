#!/usr/bin/env python3
"""D220 desk-trench-paper: standalone PAPER-ONLY runner for GMGN Trenches New Creations 15s-profit tactic.

PAPER ONLY. Zero real orders, zero wallet access, zero live setting changes, zero GMGN API, zero Helius API.
Writes only /opt/desk/data/trench_paper.db.

Free keyless data sources:
  * New launches + migrations: PumpPortal WS (wss://pumpportal.fun/api/data, subscribeNewToken + subscribeMigration)
  * Top non-curve holder check: RugCheck free public /v1/tokens/{mint}/report (with public Solana RPC fallback)
  * Live bonding-curve reserves: public Solana RPC accountSubscribe + batched getMultipleAccounts
  * SOL/USD spot price: Coinbase public API
"""
from __future__ import annotations

import asyncio
import base64
import collections
import json
import os
import resource
import signal
import sqlite3
import sys
import time
import traceback
from typing import Any

import httpx
import websockets

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trench_paper_core as C

DB_PATH = os.environ.get("TRENCH_DB", "/opt/desk/data/trench_paper.db")
PP_WS = "wss://pumpportal.fun/api/data"
RPC_WSS_LIST = (
    "wss://solana-rpc.publicnode.com",
    "wss://api.mainnet-beta.solana.com",
)
RPC_HTTP_LIST = (
    "https://solana-rpc.publicnode.com",
    "https://api.mainnet-beta.solana.com",
)
RUGCHECK_URL = "https://api.rugcheck.xyz/v1/tokens/{mint}/report"
COINBASE_SOL_URL = "https://api.coinbase.com/v2/prices/SOL-USD/spot"

MAX_OPEN_POSITIONS = int(os.environ.get("TRENCH_MAX_OPEN", "10"))
MAX_PENDING_CHECKS = int(os.environ.get("TRENCH_MAX_PENDING", "15"))
RUGCHECK_FIRST_WAIT_S = float(os.environ.get("TRENCH_HOLDER_WAIT_S", "6.0"))
RUGCHECK_RETRY_WAIT_S = float(os.environ.get("TRENCH_HOLDER_RETRY_S", "5.0"))
RUGCHECK_MIN_INTERVAL_S = 0.55
RPC_MIN_INTERVAL_S = 0.25
POLL_STALE_AFTER_S = 3.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(
    k TEXT PRIMARY KEY,
    v TEXT
);
CREATE TABLE IF NOT EXISTS launches(
    mint TEXT PRIMARY KEY,
    symbol TEXT,
    name TEXT,
    creator TEXT,
    bonding_curve TEXT,
    pool TEXT,
    is_mayhem INTEGER DEFAULT 0,
    initial_buy_tokens REAL,
    initial_buy_sol REAL,
    dev_buy_pct REAL,
    total_supply REAL,
    top_holder_pct REAL,
    top_holder_owner TEXT,
    bc_excluded INTEGER DEFAULT 0,
    holder_source TEXT,
    created_ts REAL,
    checked_ts REAL,
    status TEXT,
    skip_reason TEXT
);
CREATE TABLE IF NOT EXISTS trades(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mint TEXT NOT NULL,
    symbol TEXT,
    rule TEXT NOT NULL,
    status TEXT NOT NULL,
    entry_ts REAL,
    entry_delay_s REAL,
    entry_sol_usd REAL,
    entry_sol_in REAL,
    entry_sol_total REAL,
    entry_v_sol REAL,
    entry_v_tokens REAL,
    tokens_held REAL,
    entry_pump_fee_sol REAL,
    entry_tx_fee_sol REAL,
    trigger_ts REAL,
    trigger_reason TEXT,
    exit_ts REAL,
    exit_reason TEXT,
    exit_sol_usd REAL,
    exit_v_sol REAL,
    exit_v_tokens REAL,
    exit_sol_gross REAL,
    exit_sol_net REAL,
    exit_pump_fee_sol REAL,
    exit_tx_fee_sol REAL,
    gross_pnl_usd REAL,
    net_pnl_usd REAL,
    fees_usd REAL,
    net_pnl_pct REAL,
    hold_s REAL,
    max_profit_streak_s REAL,
    peak_net_pnl_pct REAL,
    trough_net_pnl_pct REAL,
    n_ticks INTEGER DEFAULT 0,
    UNIQUE(mint, rule)
);
CREATE TABLE IF NOT EXISTS events(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL,
    kind TEXT,
    detail TEXT
);
CREATE INDEX IF NOT EXISTS idx_launches_status ON launches(status, skip_reason);
CREATE INDEX IF NOT EXISTS idx_trades_rule_status ON trades(rule, status);
"""


def log(*args: Any) -> None:
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *args, flush=True)


class TrenchPaperEngine:
    def __init__(self, db_path: str = DB_PATH) -> None:
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self.db_path = db_path
        self.db = sqlite3.connect(db_path, timeout=30)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.db.commit()

        self.started_ts = time.time()
        self.stop_event = asyncio.Event()
        self.http: httpx.AsyncClient | None = None

        self.sol_usd: float | None = None
        self.sol_ts: float = 0.0

        self.seen_mints: set[str] = set()
        self.seen_deque: collections.deque[str] = collections.deque(maxlen=5000)
        self.pending_checks: set[str] = set()
        self.positions: dict[str, C.PositionTracker] = {}
        self.bc_to_mint: dict[str, str] = {}
        self.latest_curves: dict[str, C.BondingCurveState] = {}

        # RPC WebSocket subscription tracking
        self.rpc_ws: Any = None
        self.rpc_req_id = 0
        self.pending_subs: dict[int, str] = {}    # req_id -> bc
        self.bc_to_sub_id: dict[str, int] = {}    # bc -> sub_id
        self.sub_id_to_bc: dict[int, str] = {}    # sub_id -> bc
        self.rpc_ws_send_lock = asyncio.Lock()

        # Pacing locks
        self.rugcheck_lock = asyncio.Lock()
        self.last_rugcheck_ts = 0.0
        self.rpc_http_lock = asyncio.Lock()
        self.last_rpc_http_ts = 0.0

        self.stats = collections.Counter()
        self.tasks: set[asyncio.Task[Any]] = set()

        self._mark_stale_open_trades()
        self._set_meta("started_ts", str(self.started_ts))
        self._set_meta("start_bankroll_usd", str(C.START_BANKROLL_USD))
        self._set_meta("trade_size_usd", str(C.TRADE_SIZE_USD))

    def _mark_stale_open_trades(self) -> None:
        cur = self.db.execute(
            "UPDATE trades SET status='interrupted', exit_reason='service_restart', exit_ts=? WHERE status IN ('open','pending_exit')",
            (time.time(),),
        )
        if cur.rowcount:
            self.db.commit()
            self._ev("restart_cleanup", f"marked {cur.rowcount} prior open trades interrupted")

    def _set_meta(self, k: str, v: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta(k, v) VALUES(?, ?)", (k, v))
        self.db.commit()

    def _ev(self, kind: str, detail: str = "") -> None:
        self.db.execute(
            "INSERT INTO events(ts, kind, detail) VALUES(?, ?, ?)",
            (time.time(), kind, str(detail)[:500]),
        )
        self.db.commit()
        log(f"[{kind}]", detail)

    def spawn(self, coro: Any) -> asyncio.Task[Any]:
        t = asyncio.create_task(coro)
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)
        return t

    def _remember_mint(self, mint: str) -> bool:
        if mint in self.seen_mints:
            return False
        if len(self.seen_deque) == self.seen_deque.maxlen:
            old = self.seen_deque.popleft()
            self.seen_mints.discard(old)
        self.seen_deque.append(mint)
        self.seen_mints.add(mint)
        row = self.db.execute("SELECT 1 FROM launches WHERE mint=?", (mint,)).fetchone()
        return row is None

    # ------------------------------------------------------------------ HTTP helpers
    async def get_sol_usd(self) -> float | None:
        now = time.time()
        if self.sol_usd and (now - self.sol_ts) < 60.0:
            return self.sol_usd
        assert self.http is not None
        try:
            r = await self.http.get(COINBASE_SOL_URL)
            if r.status_code == 200:
                val = float(r.json()["data"]["amount"])
                if val > 0:
                    self.sol_usd = val
                    self.sol_ts = now
                    return self.sol_usd
        except Exception as e:
            log("sol_usd fetch err:", type(e).__name__, str(e)[:120])
        return self.sol_usd

    async def _rpc_post(self, method: str, params: list[Any], urls: tuple[str, ...] = RPC_HTTP_LIST) -> Any:
        assert self.http is not None
        for rpc_url in urls:
            async with self.rpc_http_lock:
                wait = RPC_MIN_INTERVAL_S - (time.time() - self.last_rpc_http_ts)
                if wait > 0:
                    await asyncio.sleep(wait)
                self.last_rpc_http_ts = time.time()
            try:
                r = await self.http.post(
                    rpc_url,
                    json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                )
                if r.status_code == 200:
                    data = r.json()
                    if "error" not in data:
                        return data.get("result")
            except Exception:
                continue
        return None

    async def fetch_curve_state(self, bonding_curve: str) -> C.BondingCurveState | None:
        res = await self._rpc_post("getAccountInfo", [bonding_curve, {"encoding": "base64", "commitment": "processed"}])
        val = (res or {}).get("value") if isinstance(res, dict) else None
        if not val or not val.get("data"):
            return None
        try:
            raw = base64.b64decode(val["data"][0])
            return C.decode_bonding_curve_account(raw, ts=time.time())
        except Exception:
            return None

    async def fetch_curves_batch(self, bonding_curves: list[str]) -> dict[str, C.BondingCurveState]:
        if not bonding_curves:
            return {}
        res = await self._rpc_post("getMultipleAccounts", [bonding_curves, {"encoding": "base64", "commitment": "processed"}])
        vals = (res or {}).get("value") if isinstance(res, dict) else None
        out: dict[str, C.BondingCurveState] = {}
        if not isinstance(vals, list):
            return out
        now = time.time()
        for bc, val in zip(bonding_curves, vals):
            if not val or not val.get("data"):
                continue
            try:
                raw = base64.b64decode(val["data"][0])
                st = C.decode_bonding_curve_account(raw, ts=now)
                if st is not None:
                    out[bc] = st
            except Exception:
                continue
        return out

    async def _fetch_holders_rugcheck(self, mint: str) -> tuple[list[dict[str, Any]], float | None]:
        assert self.http is not None
        async with self.rugcheck_lock:
            wait = RUGCHECK_MIN_INTERVAL_S - (time.time() - self.last_rugcheck_ts)
            if wait > 0:
                await asyncio.sleep(wait)
            self.last_rugcheck_ts = time.time()
        try:
            r = await self.http.get(RUGCHECK_URL.format(mint=mint))
            if r.status_code != 200:
                return [], None
            data = r.json()
            th = data.get("topHolders") or []
            tok = data.get("token") or {}
            sup_raw = tok.get("supply")
            dec = int(tok.get("decimals") or 6)
            total_supply = (float(sup_raw) / (10 ** dec)) if sup_raw else None
            holders = []
            for h in th:
                holders.append({
                    "owner": h.get("owner"),
                    "address": h.get("address"),
                    "pct": h.get("pct"),
                    "ui_amount": h.get("uiAmount"),
                })
            return holders, total_supply
        except Exception:
            return [], None

    async def _fetch_holders_rpc_fallback(self, mint: str) -> tuple[list[dict[str, Any]], float | None]:
        res = await self._rpc_post("getTokenLargestAccounts", [mint], urls=("https://api.mainnet-beta.solana.com",))
        vals = (res or {}).get("value") if isinstance(res, dict) else None
        if not vals:
            return [], None
        addrs = [v["address"] for v in vals[:10] if v.get("address")]
        if not addrs:
            return [], None
        mres = await self._rpc_post("getMultipleAccounts", [addrs, {"encoding": "jsonParsed"}])
        accs = (mres or {}).get("value") if isinstance(mres, dict) else None
        if not isinstance(accs, list):
            return [], None
        holders: list[dict[str, Any]] = []
        for addr, v, acc in zip(addrs, vals[:10], accs):
            info = (((acc or {}).get("data") or {}).get("parsed") or {}).get("info") or {}
            owner = info.get("owner")
            ui_amt = (info.get("tokenAmount") or {}).get("uiAmount")
            if ui_amt is None:
                ui_amt = v.get("uiAmount")
            holders.append({"owner": owner, "address": addr, "ui_amount": ui_amt})
        sres = await self._rpc_post("getAccountInfo", [mint, {"encoding": "jsonParsed"}])
        sval = (sres or {}).get("value") if isinstance(sres, dict) else None
        sinfo = (((sval or {}).get("data") or {}).get("parsed") or {}).get("info") or {}
        sup_raw = sinfo.get("supply")
        dec = int(sinfo.get("decimals") or 6)
        total_supply = (float(sup_raw) / (10 ** dec)) if sup_raw else None
        return holders, total_supply

    # ------------------------------------------------------------------ Launch & Entry
    def _record_launch(
        self,
        msg: dict[str, Any],
        created_ts: float,
        status: str,
        skip_reason: str | None = None,
        total_supply: float | None = None,
        top_holder_pct: float | None = None,
        top_holder_owner: str | None = None,
        bc_excluded: bool = False,
        holder_source: str | None = None,
    ) -> None:
        is_mayhem = 1 if msg.get("is_mayhem_mode") else 0
        init_buy = float(msg.get("initialBuy") or 0.0)
        init_sol = float(msg.get("solAmount") or 0.0)
        eff_supply = total_supply if (total_supply and total_supply > 0) else (2_000_000_000.0 if is_mayhem else C.DEFAULT_TOTAL_SUPPLY)
        dev_buy_pct = (init_buy / eff_supply) * 100.0 if eff_supply > 0 else 0.0
        self.db.execute(
            """INSERT OR REPLACE INTO launches(
                mint, symbol, name, creator, bonding_curve, pool, is_mayhem,
                initial_buy_tokens, initial_buy_sol, dev_buy_pct, total_supply,
                top_holder_pct, top_holder_owner, bc_excluded, holder_source,
                created_ts, checked_ts, status, skip_reason
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                msg.get("mint"),
                (msg.get("symbol") or "")[:32],
                (msg.get("name") or "")[:80],
                msg.get("traderPublicKey"),
                msg.get("bondingCurveKey"),
                msg.get("pool") or "pump",
                is_mayhem,
                init_buy,
                init_sol,
                dev_buy_pct,
                total_supply,
                top_holder_pct,
                top_holder_owner,
                1 if bc_excluded else 0,
                holder_source,
                created_ts,
                time.time(),
                status,
                skip_reason,
            ),
        )
        self.db.commit()

    def _insert_open_trades(self, tracker: C.PositionTracker) -> None:
        bf = tracker.buy_fill
        for rule_name in ("primary", "shadow"):
            self.db.execute(
                """INSERT OR IGNORE INTO trades(
                    mint, symbol, rule, status, entry_ts, entry_delay_s, entry_sol_usd,
                    entry_sol_in, entry_sol_total, entry_v_sol, entry_v_tokens, tokens_held,
                    entry_pump_fee_sol, entry_tx_fee_sol
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    tracker.mint,
                    tracker.symbol,
                    rule_name,
                    "open",
                    tracker.entry_ts,
                    tracker.entry_delay_s,
                    tracker.entry_sol_usd,
                    bf.sol_in,
                    bf.sol_in_total,
                    tracker.entry_v_sol,
                    tracker.entry_v_tokens,
                    bf.tokens_out,
                    bf.pump_fee_sol,
                    bf.tx_fee_sol,
                ),
            )
        self.db.commit()

    def _persist_closed_rule(self, tracker: C.PositionTracker, st: C.RuleState) -> None:
        hold_s = (st.exit_ts - tracker.entry_ts) if st.exit_ts is not None else 0.0
        peak = st.peak_net_pnl_pct if st.peak_net_pnl_pct > -1e8 else st.net_pnl_pct
        trough = st.trough_net_pnl_pct if st.trough_net_pnl_pct < 1e8 else st.net_pnl_pct
        self.db.execute(
            """UPDATE trades SET
                status='closed', trigger_ts=?, trigger_reason=?, exit_ts=?, exit_reason=?,
                exit_sol_usd=?, exit_v_sol=?, exit_v_tokens=?, exit_sol_gross=?, exit_sol_net=?,
                exit_pump_fee_sol=?, exit_tx_fee_sol=?, gross_pnl_usd=?, net_pnl_usd=?,
                fees_usd=?, net_pnl_pct=?, hold_s=?, max_profit_streak_s=?,
                peak_net_pnl_pct=?, trough_net_pnl_pct=?, n_ticks=?
               WHERE mint=? AND rule=?""",
            (
                st.trigger_ts,
                st.trigger_reason,
                st.exit_ts,
                st.exit_reason,
                st.exit_sol_usd,
                st.exit_v_sol,
                st.exit_v_tokens,
                st.exit_sol_gross,
                st.exit_sol_net,
                st.exit_pump_fee_sol,
                st.exit_tx_fee_sol,
                st.gross_pnl_usd,
                st.net_pnl_usd,
                st.fees_usd,
                st.net_pnl_pct,
                hold_s,
                st.max_profit_streak_s,
                peak,
                trough,
                st.n_ticks,
                tracker.mint,
                st.rule.name,
            ),
        )
        self.db.commit()
        self.stats[f"closed_{st.rule.name}"] += 1
        net_u = st.net_pnl_usd or 0.0
        net_p = st.net_pnl_pct or 0.0
        log(
            f"CLOSE {st.rule.name} {tracker.symbol} ({tracker.mint[:8]}) "
            f"reason={st.exit_reason} net=$" f"{net_u:+.2f} ({net_p:+.1f}%) "
            f"hold={hold_s:.1f}s streak={st.max_profit_streak_s:.1f}s"
        )

    async def _evaluate_and_enter(self, msg: dict[str, Any], created_ts: float) -> None:
        mint = msg["mint"]
        bc = msg.get("bondingCurveKey") or ""
        sym = (msg.get("symbol") or mint[:6])[:32]
        self.pending_checks.add(mint)
        try:
            w1 = RUGCHECK_FIRST_WAIT_S - (time.time() - created_ts)
            if w1 > 0:
                await asyncio.sleep(w1)
            if self.stop_event.is_set():
                return

            holders, total_supply = await self._fetch_holders_rugcheck(mint)
            source = "rugcheck"
            if not holders:
                await asyncio.sleep(RUGCHECK_RETRY_WAIT_S)
                if self.stop_event.is_set():
                    return
                holders, total_supply = await self._fetch_holders_rugcheck(mint)

            if not holders:
                holders, total_supply = await self._fetch_holders_rpc_fallback(mint)
                source = "rpc_fallback" if holders else "unavailable"

            if not holders:
                self.stats["skip_holder_unavailable"] += 1
                self._record_launch(
                    msg, created_ts, status="skipped", skip_reason="holder_check_unavailable",
                    total_supply=total_supply, holder_source=source,
                )
                return

            res = C.evaluate_top_holder(holders, bc, total_supply=total_supply, max_pct=C.TOP_HOLDER_MAX_PCT)
            if not res.passed:
                self.stats[f"skip_{res.skip_reason}"] += 1
                self._record_launch(
                    msg, created_ts, status="skipped", skip_reason=res.skip_reason,
                    total_supply=total_supply, top_holder_pct=res.top_holder_pct,
                    top_holder_owner=res.top_holder_owner, bc_excluded=res.bc_excluded,
                    holder_source=source,
                )
                return

            if len(self.positions) >= MAX_OPEN_POSITIONS:
                self.stats["skip_cap"] += 1
                self._record_launch(
                    msg, created_ts, status="skipped", skip_reason="position_cap_reached",
                    total_supply=total_supply, top_holder_pct=res.top_holder_pct,
                    top_holder_owner=res.top_holder_owner, bc_excluded=res.bc_excluded,
                    holder_source=source,
                )
                return

            # Filter passed: apply realistic 2.0s entry latency before filling on live curve
            filter_pass_ts = time.time()
            await asyncio.sleep(C.ENTRY_LATENCY_S)
            if self.stop_event.is_set():
                return

            if len(self.positions) >= MAX_OPEN_POSITIONS:
                self.stats["skip_cap"] += 1
                self._record_launch(
                    msg, created_ts, status="skipped", skip_reason="position_cap_reached",
                    total_supply=total_supply, top_holder_pct=res.top_holder_pct,
                    top_holder_owner=res.top_holder_owner, bc_excluded=res.bc_excluded,
                    holder_source=source,
                )
                return

            sol_usd = await self.get_sol_usd()
            curve = await self.fetch_curve_state(bc)
            if not sol_usd or sol_usd <= 0:
                self.stats["skip_no_sol_usd"] += 1
                self._record_launch(
                    msg, created_ts, status="skipped", skip_reason="sol_usd_unavailable",
                    total_supply=total_supply, top_holder_pct=res.top_holder_pct,
                    top_holder_owner=res.top_holder_owner, bc_excluded=res.bc_excluded,
                    holder_source=source,
                )
                return
            if curve is None:
                self.stats["skip_no_curve"] += 1
                self._record_launch(
                    msg, created_ts, status="skipped", skip_reason="curve_fetch_failed",
                    total_supply=total_supply, top_holder_pct=res.top_holder_pct,
                    top_holder_owner=res.top_holder_owner, bc_excluded=res.bc_excluded,
                    holder_source=source,
                )
                return
            if curve.complete:
                self.stats["skip_migrated"] += 1
                self._record_launch(
                    msg, created_ts, status="skipped", skip_reason="curve_migrated_before_entry",
                    total_supply=total_supply, top_holder_pct=res.top_holder_pct,
                    top_holder_owner=res.top_holder_owner, bc_excluded=res.bc_excluded,
                    holder_source=source,
                )
                return

            entry_ts = time.time()
            sol_in = C.TRADE_SIZE_USD / sol_usd
            bf = C.simulate_buy(curve.v_sol, curve.v_tokens, sol_in)
            tracker = C.PositionTracker(
                mint=mint,
                symbol=sym,
                bonding_curve=bc,
                entry_ts=entry_ts,
                entry_delay_s=entry_ts - filter_pass_ts,
                entry_sol_usd=sol_usd,
                entry_v_sol=curve.v_sol,
                entry_v_tokens=curve.v_tokens,
                buy_fill=bf,
            )

            self._record_launch(
                msg, created_ts, status="entered", skip_reason=None,
                total_supply=total_supply, top_holder_pct=res.top_holder_pct,
                top_holder_owner=res.top_holder_owner, bc_excluded=res.bc_excluded,
                holder_source=source,
            )
            self._insert_open_trades(tracker)
            self.positions[mint] = tracker
            self.bc_to_mint[bc] = mint
            self.latest_curves[mint] = curve
            self.stats["entered"] += 1

            log(
                f"ENTER {sym} ({mint[:8]}) top_holder={res.top_holder_pct:.2f}% "
                f"vSol={curve.v_sol:.3f} sol_in={sol_in:.5f} ($" f"{C.TRADE_SIZE_USD:.2f} @ SOL=$" f"{sol_usd:.2f}) "
                f"age={entry_ts - created_ts:.1f}s open={len(self.positions)}"
            )
            await self._subscribe_bc(bc)
        except Exception as e:
            log("eval_enter err:", mint[:8], type(e).__name__, str(e)[:150])
        finally:
            self.pending_checks.discard(mint)

    # ------------------------------------------------------------------ Position stepping
    async def _step_position(self, mint: str, curve: C.BondingCurveState, now: float) -> None:
        tracker = self.positions.get(mint)
        if tracker is None:
            return
        sol_usd = self.sol_usd or tracker.entry_sol_usd
        closed_rules = tracker.step(curve, sol_usd, now)
        for rname in closed_rules:
            st = tracker.primary if rname == "primary" else tracker.shadow
            self._persist_closed_rule(tracker, st)
        if tracker.all_closed:
            bc = tracker.bonding_curve
            self.positions.pop(mint, None)
            self.bc_to_mint.pop(bc, None)
            self.latest_curves.pop(mint, None)
            await self._unsubscribe_bc(bc)

    # ------------------------------------------------------------------ Solana RPC WS
    async def _subscribe_bc(self, bc: str) -> None:
        ws = self.rpc_ws
        if ws is None or bc in self.bc_to_sub_id:
            return
        async with self.rpc_ws_send_lock:
            self.rpc_req_id += 1
            rid = self.rpc_req_id
            self.pending_subs[rid] = bc
            try:
                await ws.send(json.dumps({
                    "jsonrpc": "2.0",
                    "id": rid,
                    "method": "accountSubscribe",
                    "params": [bc, {"encoding": "base64", "commitment": "processed"}],
                }))
            except Exception:
                self.pending_subs.pop(rid, None)

    async def _unsubscribe_bc(self, bc: str) -> None:
        sub_id = self.bc_to_sub_id.pop(bc, None)
        if sub_id is None:
            return
        self.sub_id_to_bc.pop(sub_id, None)
        ws = self.rpc_ws
        if ws is None:
            return
        async with self.rpc_ws_send_lock:
            self.rpc_req_id += 1
            try:
                await ws.send(json.dumps({
                    "jsonrpc": "2.0",
                    "id": self.rpc_req_id,
                    "method": "accountUnsubscribe",
                    "params": [sub_id],
                }))
            except Exception:
                pass

    async def _rpc_ws_loop(self) -> None:
        idx = 0
        while not self.stop_event.is_set():
            url = RPC_WSS_LIST[idx % len(RPC_WSS_LIST)]
            idx += 1
            try:
                async with websockets.connect(url, ping_interval=20, ping_timeout=20, max_size=2**22) as ws:
                    self.rpc_ws = ws
                    self.pending_subs.clear()
                    self.bc_to_sub_id.clear()
                    self.sub_id_to_bc.clear()
                    log("rpc_ws connected:", url)
                    for bc in list(self.bc_to_mint.keys()):
                        await self._subscribe_bc(bc)
                    async for raw in ws:
                        if self.stop_event.is_set():
                            break
                        msg = json.loads(raw)
                        if "id" in msg and msg["id"] in self.pending_subs:
                            bc = self.pending_subs.pop(msg["id"])
                            res = msg.get("result")
                            if isinstance(res, int):
                                self.bc_to_sub_id[bc] = res
                                self.sub_id_to_bc[res] = bc
                        elif msg.get("method") == "accountNotification":
                            params = msg.get("params") or {}
                            sub_id = params.get("subscription")
                            bc = self.sub_id_to_bc.get(sub_id)
                            if not bc:
                                continue
                            mint = self.bc_to_mint.get(bc)
                            if not mint:
                                continue
                            val = (params.get("result") or {}).get("value") or {}
                            data_field = val.get("data")
                            if not data_field or not isinstance(data_field, list):
                                continue
                            try:
                                raw_bytes = base64.b64decode(data_field[0])
                                curve = C.decode_bonding_curve_account(raw_bytes, ts=time.time())
                                if curve is not None:
                                    self.latest_curves[mint] = curve
                                    self.stats["ws_curve_updates"] += 1
                                    await self._step_position(mint, curve, time.time())
                            except Exception:
                                continue
            except Exception as e:
                log("rpc_ws disconnected:", url, type(e).__name__, str(e)[:120])
            finally:
                self.rpc_ws = None
                self.pending_subs.clear()
                self.bc_to_sub_id.clear()
                self.sub_id_to_bc.clear()
            if not self.stop_event.is_set():
                await asyncio.sleep(3.0)

    # ------------------------------------------------------------------ PumpPortal WS
    async def _pumpportal_loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                async with websockets.connect(PP_WS, ping_interval=20, ping_timeout=20, max_size=2**22) as ws:
                    await ws.send(json.dumps({"method": "subscribeNewToken"}))
                    await ws.send(json.dumps({"method": "subscribeMigration"}))
                    log("pumpportal connected & subscribed")
                    async for raw in ws:
                        if self.stop_event.is_set():
                            break
                        msg = json.loads(raw)
                        tx_type = msg.get("txType")
                        mint = msg.get("mint")
                        if tx_type == "create" and mint:
                            await self._on_new_token(msg)
                        elif tx_type == "migrate" and mint and mint in self.positions:
                            cur = self.latest_curves.get(mint)
                            if cur is not None:
                                grad = C.BondingCurveState(
                                    v_sol=cur.v_sol,
                                    v_tokens=cur.v_tokens,
                                    r_sol=cur.r_sol,
                                    r_tokens=cur.r_tokens,
                                    total_supply=cur.total_supply,
                                    complete=True,
                                    ts=time.time(),
                                )
                                self.latest_curves[mint] = grad
                                await self._step_position(mint, grad, time.time())
            except Exception as e:
                log("pumpportal disconnected:", type(e).__name__, str(e)[:120])
            if not self.stop_event.is_set():
                await asyncio.sleep(3.0)

    async def _on_new_token(self, msg: dict[str, Any]) -> None:
        mint = msg["mint"]
        if not self._remember_mint(mint):
            return
        self.stats["seen_launches"] += 1
        now = time.time()
        bc = msg.get("bondingCurveKey")
        pool = msg.get("pool") or "pump"
        if pool != "pump":
            self.stats["skip_non_pump"] += 1
            self._record_launch(msg, now, status="skipped", skip_reason=f"non_pump_pool:{pool}")
            return
        if not bc:
            self.stats["skip_no_bc"] += 1
            self._record_launch(msg, now, status="skipped", skip_reason="missing_bonding_curve")
            return
        if len(self.positions) >= MAX_OPEN_POSITIONS:
            self.stats["skip_cap"] += 1
            self._record_launch(msg, now, status="skipped", skip_reason="position_cap_reached")
            return
        if len(self.pending_checks) >= MAX_PENDING_CHECKS:
            self.stats["skip_queue"] += 1
            self._record_launch(msg, now, status="skipped", skip_reason="check_queue_full")
            return
        self.spawn(self._evaluate_and_enter(msg, now))

    # ------------------------------------------------------------------ 1s Tick & Backup Poll
    async def _tick_loop(self) -> None:
        last_poll_ts = 0.0
        last_hb_ts = time.time()
        while not self.stop_event.is_set():
            try:
                now = time.time()
                if self.positions:
                    await self.get_sol_usd()
                    for mint in list(self.positions.keys()):
                        curve = self.latest_curves.get(mint)
                        if curve is not None:
                            await self._step_position(mint, curve, now)

                    if now - last_poll_ts >= POLL_STALE_AFTER_S:
                        stale_bcs = [
                            tr.bonding_curve
                            for m, tr in self.positions.items()
                            if (now - (self.latest_curves[m].ts if m in self.latest_curves else 0.0)) >= POLL_STALE_AFTER_S
                        ]
                        if stale_bcs:
                            last_poll_ts = now
                            fetched = await self.fetch_curves_batch(stale_bcs)
                            for bc, curve in fetched.items():
                                mint = self.bc_to_mint.get(bc)
                                if mint and mint in self.positions:
                                    self.latest_curves[mint] = curve
                                    self.stats["poll_curve_updates"] += 1
                                    await self._step_position(mint, curve, time.time())

                if now - last_hb_ts >= 60.0:
                    last_hb_ts = now
                    rss_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0
                    sol_val = self.sol_usd or 0.0
                    log(
                        f"HEARTBEAT seen={self.stats['seen_launches']} entered={self.stats['entered']} "
                        f"open={len(self.positions)} pending={len(self.pending_checks)} "
                        f"closed_p={self.stats['closed_primary']} closed_s={self.stats['closed_shadow']} "
                        f"ws_upd={self.stats['ws_curve_updates']} poll_upd={self.stats['poll_curve_updates']} "
                        f"sol=$" f"{sol_val:.2f} rss={rss_mb:.1f}MB"
                    )
            except Exception as e:
                log("tick_loop err:", type(e).__name__, str(e)[:150])
            await asyncio.sleep(1.0)

    async def run(self) -> None:
        self._ev("startup", f"db={self.db_path} max_open={MAX_OPEN_POSITIONS} trade_usd={C.TRADE_SIZE_USD}")
        async with httpx.AsyncClient(timeout=10.0, headers={"User-Agent": "Mozilla/5.0"}) as client:
            self.http = client
            sol = await self.get_sol_usd()
            log(f"initial SOL/USD={sol}")
            loops = [
                asyncio.create_task(self._pumpportal_loop()),
                asyncio.create_task(self._rpc_ws_loop()),
                asyncio.create_task(self._tick_loop()),
            ]
            await self.stop_event.wait()
            for t in loops:
                t.cancel()
            for t in list(self.tasks):
                t.cancel()
            await asyncio.gather(*loops, *self.tasks, return_exceptions=True)
        self._ev("shutdown", "clean exit")
        self.db.close()


def main() -> None:
    eng = TrenchPaperEngine()
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, eng.stop_event.set)
        except NotImplementedError:
            pass
    try:
        loop.run_until_complete(eng.run())
    except Exception:
        traceback.print_exc()
        sys.exit(1)
    finally:
        loop.close()


if __name__ == "__main__":
    main()
