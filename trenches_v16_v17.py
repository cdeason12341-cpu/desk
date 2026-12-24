#!/usr/bin/env python3
"""Isolated paper runner for Trenches V16 (min 5s) and V17 (min 7s).

PAPER ONLY:
- Zero real orders, zero transaction signing, zero private-key access, zero auto-promotion.
- Free feeds only: PumpPortal WS (subscribeNewToken + subscribeMigration),
  Pump.fun public v3 trades API (per-swap ticks with trader.address),
  public Solana RPC (solana-rpc.publicnode.com getMultipleAccounts for bonding curves),
  Jupiter lite-api (migrated tokens), Coinbase SOL/USD spot, and RugCheck (informational metadata only).
- Does NOT use GMGN API or HELIUS_API_KEY.
- Persists full state across restarts in /opt/desk/data/trenches_v16_v17.db.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import signal
import sqlite3
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any

import websockets

import trenches_v16_v17_core as C

DB_PATH = os.environ.get("TRENCHES_V16_V17_DB", "/opt/desk/data/trenches_v16_v17.db")
PUMPPORTAL_WS = "wss://pumpportal.fun/api/data"
PUMPFUN_TRADES_URL = (
    "https://frontend-api-v3.pump.fun/trades/solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp/{mint}?limit=100"
)
RPC_HTTP_URLS = (
    "https://solana-rpc.publicnode.com",
    "https://api.mainnet-beta.solana.com",
)
JUP_LITE_QUOTE_URL = "https://lite-api.jup.ag/swap/v1/quote"
COINBASE_SOL_URL = "https://api.coinbase.com/v2/prices/SOL-USD/spot"
RUGCHECK_URL = "https://api.rugcheck.xyz/v1/tokens/{mint}/report"
SOL_MINT = "So11111111111111111111111111111111111111112"
BUYER_ID_SOURCE = "pumpfun_v3_trader_address"

MAX_ACTIVE_CANDIDATES = int(os.environ.get("V16_V17_MAX_CANDIDATES", "35"))
BACKFILL_AGE_MS = 30_000
NO_SWAP_EXPIRE_MS = 75_000
POLL_CONCURRENCY = 8

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;

CREATE TABLE IF NOT EXISTS config (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS candidates (
    mint TEXT PRIMARY KEY,
    symbol TEXT,
    name TEXT,
    launch_pool TEXT,
    creator TEXT,
    detected_ts_ms INTEGER NOT NULL,
    actual_launch_ts_ms INTEGER,
    first_swap_ts_ms INTEGER,
    buyer_id_source TEXT,
    status TEXT NOT NULL,
    v16_decision TEXT,
    v16_reason TEXT,
    v17_decision TEXT,
    v17_reason TEXT,
    safeguard_block TEXT,
    largest_non_pool_holder_pct REAL,
    dev_share_pct REAL,
    liquidity_usd REAL,
    market_cap_usd REAL,
    migrated INTEGER NOT NULL DEFAULT 0,
    updated_ts_ms INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS swaps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mint TEXT NOT NULL,
    pool_address TEXT,
    tx_id TEXT NOT NULL,
    swap_index INTEGER NOT NULL,
    block_time_ms INTEGER NOT NULL,
    received_ts_ms INTEGER NOT NULL,
    side TEXT NOT NULL,
    buyer_id TEXT,
    buyer_id_source TEXT,
    base_amount REAL NOT NULL,
    quote_amount REAL NOT NULL,
    price_sol REAL NOT NULL,
    venue TEXT,
    UNIQUE(mint, tx_id, swap_index)
);
CREATE INDEX IF NOT EXISTS idx_swaps_mint_time ON swaps(mint, block_time_ms);

CREATE TABLE IF NOT EXISTS quotes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy TEXT NOT NULL,
    mint TEXT NOT NULL,
    side TEXT NOT NULL,
    ts_ms INTEGER NOT NULL,
    source TEXT NOT NULL,
    sol_usd REAL NOT NULL,
    amount_in REAL NOT NULL,
    amount_out REAL NOT NULL,
    protocol_fee_sol REAL NOT NULL,
    tx_fee_sol REAL NOT NULL,
    total_usd REAL NOT NULL,
    price_impact_pct REAL NOT NULL,
    slippage_bps INTEGER NOT NULL,
    valid INTEGER NOT NULL,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_quotes_strat_mint ON quotes(strategy, mint, ts_ms);

CREATE TABLE IF NOT EXISTS signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy TEXT NOT NULL,
    mint TEXT NOT NULL,
    symbol TEXT,
    signal_second INTEGER NOT NULL,
    signal_ts_ms INTEGER NOT NULL,
    unique_buyers INTEGER NOT NULL,
    med_e4 REAL NOT NULL,
    med_e3 REAL NOT NULL,
    med_e2 REAL NOT NULL,
    med_e1 REAL NOT NULL,
    momentum_ratio REAL NOT NULL,
    buy_eligible_ts_ms INTEGER NOT NULL,
    latency_s REAL NOT NULL,
    latency_source TEXT NOT NULL,
    UNIQUE(strategy, mint)
);

CREATE TABLE IF NOT EXISTS positions (
    strategy TEXT NOT NULL,
    mint TEXT NOT NULL,
    symbol TEXT,
    status TEXT NOT NULL,
    signal_second INTEGER NOT NULL,
    signal_ts_ms INTEGER NOT NULL,
    buy_eligible_ts_ms INTEGER NOT NULL,
    latency_s REAL NOT NULL,
    latency_source TEXT NOT NULL,
    fill_ts_ms INTEGER,
    entry_quote_source TEXT,
    entry_sol_usd REAL,
    entry_sol_in REAL,
    entry_protocol_fee_sol REAL,
    entry_tx_fee_sol REAL,
    entry_cost_sol REAL,
    entry_cost_usd REAL,
    tokens_held REAL,
    entry_price_impact_pct REAL,
    active_stop_pct REAL NOT NULL,
    peak_net_ret_pct REAL NOT NULL,
    last_net_ret_pct REAL,
    last_quote_ts_ms INTEGER,
    exit_latched INTEGER NOT NULL DEFAULT 0,
    exit_reason TEXT,
    exit_trigger_ts_ms INTEGER,
    exit_trigger_ret_pct REAL,
    exit_eligible_ts_ms INTEGER,
    exit_fill_ts_ms INTEGER,
    exit_quote_source TEXT,
    exit_sol_usd REAL,
    exit_sol_gross REAL,
    exit_protocol_fee_sol REAL,
    exit_tx_fee_sol REAL,
    exit_sol_net REAL,
    exit_proceeds_usd REAL,
    exit_price_impact_pct REAL,
    realized_net_pnl_usd REAL,
    realized_net_ret_pct REAL,
    total_fees_usd REAL NOT NULL DEFAULT 0.0,
    buy_fail_count INTEGER NOT NULL DEFAULT 0,
    sell_fail_count INTEGER NOT NULL DEFAULT 0,
    missing_quote_ticks INTEGER NOT NULL DEFAULT 0,
    updated_ts_ms INTEGER NOT NULL,
    PRIMARY KEY (strategy, mint)
);

CREATE TABLE IF NOT EXISTS failed_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy TEXT NOT NULL,
    mint TEXT NOT NULL,
    side TEXT NOT NULL,
    ts_ms INTEGER NOT NULL,
    source TEXT NOT NULL,
    error TEXT NOT NULL
);
"""


def now_ms() -> int:
    return int(time.time() * 1000)


def log(*args: Any) -> None:
    ts = C.utc_ms_iso(now_ms())
    print(f"[{ts}] [v16_v17]", *args, flush=True)


def init_db(db_path: str = DB_PATH) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    con = sqlite3.connect(db_path, timeout=30.0)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA_SQL)
    con.commit()
    return con


def save_position(con: sqlite3.Connection, pos: C.PaperPosition) -> None:
    ts = now_ms()
    con.execute(
        """
        INSERT INTO positions (
            strategy, mint, symbol, status, signal_second, signal_ts_ms, buy_eligible_ts_ms,
            latency_s, latency_source, fill_ts_ms, entry_quote_source, entry_sol_usd,
            entry_sol_in, entry_protocol_fee_sol, entry_tx_fee_sol, entry_cost_sol,
            entry_cost_usd, tokens_held, entry_price_impact_pct, active_stop_pct,
            peak_net_ret_pct, last_net_ret_pct, last_quote_ts_ms, exit_latched,
            exit_reason, exit_trigger_ts_ms, exit_trigger_ret_pct, exit_eligible_ts_ms,
            exit_fill_ts_ms, exit_quote_source, exit_sol_usd, exit_sol_gross,
            exit_protocol_fee_sol, exit_tx_fee_sol, exit_sol_net, exit_proceeds_usd,
            exit_price_impact_pct, realized_net_pnl_usd, realized_net_ret_pct,
            total_fees_usd, buy_fail_count, sell_fail_count, missing_quote_ticks, updated_ts_ms
        ) VALUES (
            ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
            ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
        )
        ON CONFLICT(strategy, mint) DO UPDATE SET
            status=excluded.status,
            fill_ts_ms=excluded.fill_ts_ms,
            entry_quote_source=excluded.entry_quote_source,
            entry_sol_usd=excluded.entry_sol_usd,
            entry_sol_in=excluded.entry_sol_in,
            entry_protocol_fee_sol=excluded.entry_protocol_fee_sol,
            entry_tx_fee_sol=excluded.entry_tx_fee_sol,
            entry_cost_sol=excluded.entry_cost_sol,
            entry_cost_usd=excluded.entry_cost_usd,
            tokens_held=excluded.tokens_held,
            entry_price_impact_pct=excluded.entry_price_impact_pct,
            active_stop_pct=excluded.active_stop_pct,
            peak_net_ret_pct=excluded.peak_net_ret_pct,
            last_net_ret_pct=excluded.last_net_ret_pct,
            last_quote_ts_ms=excluded.last_quote_ts_ms,
            exit_latched=excluded.exit_latched,
            exit_reason=excluded.exit_reason,
            exit_trigger_ts_ms=excluded.exit_trigger_ts_ms,
            exit_trigger_ret_pct=excluded.exit_trigger_ret_pct,
            exit_eligible_ts_ms=excluded.exit_eligible_ts_ms,
            exit_fill_ts_ms=excluded.exit_fill_ts_ms,
            exit_quote_source=excluded.exit_quote_source,
            exit_sol_usd=excluded.exit_sol_usd,
            exit_sol_gross=excluded.exit_sol_gross,
            exit_protocol_fee_sol=excluded.exit_protocol_fee_sol,
            exit_tx_fee_sol=excluded.exit_tx_fee_sol,
            exit_sol_net=excluded.exit_sol_net,
            exit_proceeds_usd=excluded.exit_proceeds_usd,
            exit_price_impact_pct=excluded.exit_price_impact_pct,
            realized_net_pnl_usd=excluded.realized_net_pnl_usd,
            realized_net_ret_pct=excluded.realized_net_ret_pct,
            total_fees_usd=excluded.total_fees_usd,
            buy_fail_count=excluded.buy_fail_count,
            sell_fail_count=excluded.sell_fail_count,
            missing_quote_ticks=excluded.missing_quote_ticks,
            updated_ts_ms=excluded.updated_ts_ms
        """,
        (
            pos.strategy, pos.mint, pos.symbol, pos.status, pos.signal_second, pos.signal_ts_ms,
            pos.buy_eligible_ts_ms, pos.latency_s, pos.latency_source, pos.fill_ts_ms,
            pos.entry_quote_source, pos.entry_sol_usd, pos.entry_sol_in,
            pos.entry_protocol_fee_sol, pos.entry_tx_fee_sol, pos.entry_cost_sol,
            pos.entry_cost_usd, pos.tokens_held, pos.entry_price_impact_pct,
            pos.active_stop_pct, pos.peak_net_ret_pct, pos.last_net_ret_pct,
            pos.last_quote_ts_ms, 1 if pos.exit_latched else 0, pos.exit_reason,
            pos.exit_trigger_ts_ms, pos.exit_trigger_ret_pct, pos.exit_eligible_ts_ms,
            pos.exit_fill_ts_ms, pos.exit_quote_source, pos.exit_sol_usd, pos.exit_sol_gross,
            pos.exit_protocol_fee_sol, pos.exit_tx_fee_sol, pos.exit_sol_net,
            pos.exit_proceeds_usd, pos.exit_price_impact_pct, pos.realized_net_pnl_usd,
            pos.realized_net_ret_pct, pos.total_fees_usd, pos.buy_fail_count,
            pos.sell_fail_count, pos.missing_quote_ticks, ts,
        ),
    )


def load_active_positions(con: sqlite3.Connection) -> list[C.PaperPosition]:
    rows = con.execute(
        "SELECT * FROM positions WHERE status IN ('pending_buy', 'open', 'pending_exit')"
    ).fetchall()
    out: list[C.PaperPosition] = []
    for r in rows:
        out.append(
            C.PaperPosition(
                strategy=r["strategy"],
                mint=r["mint"],
                symbol=r["symbol"] or "",
                status=r["status"],
                signal_second=int(r["signal_second"]),
                signal_ts_ms=int(r["signal_ts_ms"]),
                buy_eligible_ts_ms=int(r["buy_eligible_ts_ms"]),
                latency_s=float(r["latency_s"]),
                latency_source=r["latency_source"] or C.DEFAULT_LATENCY_SOURCE,
                fill_ts_ms=r["fill_ts_ms"],
                entry_quote_source=r["entry_quote_source"] or "",
                entry_sol_usd=float(r["entry_sol_usd"] or 0.0),
                entry_sol_in=float(r["entry_sol_in"] or 0.0),
                entry_protocol_fee_sol=float(r["entry_protocol_fee_sol"] or 0.0),
                entry_tx_fee_sol=float(r["entry_tx_fee_sol"] or 0.0),
                entry_cost_sol=float(r["entry_cost_sol"] or 0.0),
                entry_cost_usd=float(r["entry_cost_usd"] or 0.0),
                tokens_held=float(r["tokens_held"] or 0.0),
                entry_price_impact_pct=float(r["entry_price_impact_pct"] or 0.0),
                active_stop_pct=float(r["active_stop_pct"]),
                peak_net_ret_pct=float(r["peak_net_ret_pct"]),
                last_net_ret_pct=r["last_net_ret_pct"],
                last_quote_ts_ms=r["last_quote_ts_ms"],
                exit_latched=bool(r["exit_latched"]),
                exit_reason=r["exit_reason"],
                exit_trigger_ts_ms=r["exit_trigger_ts_ms"],
                exit_trigger_ret_pct=r["exit_trigger_ret_pct"],
                exit_eligible_ts_ms=r["exit_eligible_ts_ms"],
                exit_fill_ts_ms=r["exit_fill_ts_ms"],
                exit_quote_source=r["exit_quote_source"] or "",
                exit_sol_usd=float(r["exit_sol_usd"] or 0.0),
                exit_sol_gross=float(r["exit_sol_gross"] or 0.0),
                exit_protocol_fee_sol=float(r["exit_protocol_fee_sol"] or 0.0),
                exit_tx_fee_sol=float(r["exit_tx_fee_sol"] or 0.0),
                exit_sol_net=float(r["exit_sol_net"] or 0.0),
                exit_proceeds_usd=float(r["exit_proceeds_usd"] or 0.0),
                exit_price_impact_pct=float(r["exit_price_impact_pct"] or 0.0),
                realized_net_pnl_usd=r["realized_net_pnl_usd"],
                realized_net_ret_pct=r["realized_net_ret_pct"],
                total_fees_usd=float(r["total_fees_usd"] or 0.0),
                buy_fail_count=int(r["buy_fail_count"] or 0),
                sell_fail_count=int(r["sell_fail_count"] or 0),
                missing_quote_ticks=int(r["missing_quote_ticks"] or 0),
            )
        )
    return out


def _http_get_json(url: str, timeout: float = 6.0) -> Any:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _http_post_json(url: str, payload: dict[str, Any], timeout: float = 6.0) -> Any:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "User-Agent": "Mozilla/5.0",
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def parse_pumpfun_v3_trade(mint: str, raw: dict[str, Any], received_ts_ms: int) -> C.SwapEvent | None:
    """Parse one trade dict from frontend-api-v3.pump.fun/trades into a SwapEvent."""
    if not isinstance(raw, dict):
        return None
    if raw.get("kind") and raw.get("kind") != "swap":
        return None
    tx_id = str(raw.get("txId") or "")
    if not tx_id:
        return None
    event_idx = int(raw.get("eventIndex") if raw.get("eventIndex") is not None else raw.get("legIndex", 0))
    block_time_ms = int(raw.get("blockTimeMs") or 0)
    if block_time_ms <= 0:
        return None
    side = str(raw.get("side") or "").lower()
    if side not in ("buy", "sell"):
        return None

    base_obj = raw.get("baseAmount") or {}
    quote_obj = raw.get("quoteAmount") or {}
    try:
        base_dec = int(base_obj.get("decimals", 6))
        quote_dec = int(quote_obj.get("decimals", 9))
        base_amt = float(base_obj.get("raw", 0)) / (10 ** base_dec)
        quote_amt = float(quote_obj.get("raw", 0)) / (10 ** quote_dec)
    except (TypeError, ValueError):
        return None
    if base_amt <= 0 or quote_amt <= 0:
        return None

    price_quote = raw.get("priceQuote")
    try:
        price_sol = float(price_quote) if price_quote is not None else (quote_amt / base_amt)
    except (TypeError, ValueError):
        price_sol = quote_amt / base_amt
    if price_sol <= 0:
        return None

    pool_addr = str((raw.get("pool") or {}).get("address") or "")
    trader_addr = str((raw.get("trader") or {}).get("address") or "")
    return C.SwapEvent(
        mint=mint,
        pool_address=pool_addr,
        tx_id=tx_id,
        swap_index=event_idx,
        block_time_ms=block_time_ms,
        received_ts_ms=received_ts_ms,
        side=side,
        buyer_id=trader_addr,
        buyer_id_source=BUYER_ID_SOURCE,
        base_amount=base_amt,
        quote_amount=quote_amt,
        price_sol=price_sol,
        venue=str(raw.get("venue") or "pump"),
        is_backfill=bool(raw.get("isBackfill", False)),
    )


@dataclass
class CandidateTracker:
    stream: C.LaunchStreamState
    creator: str = ""
    migrated: bool = False
    last_eval_second: dict[str, int] = field(default_factory=lambda: {"V16": -1, "V17": -1})
    signaled: dict[str, bool] = field(default_factory=lambda: {"V16": False, "V17": False})
    done: dict[str, bool] = field(default_factory=lambda: {"V16": False, "V17": False})
    last_reason: dict[str, str] = field(default_factory=lambda: {"V16": "pending", "V17": "pending"})
    last_poll_ts_ms: int = 0
    meta_fetched: bool = False


class TrenchesV16V17Daemon:
    """Isolated side-by-side paper worker for V16 and V17."""

    def __init__(self, db_path: str = DB_PATH) -> None:
        self.db_path = db_path
        self.con = init_db(db_path)
        self.configs = C.default_strategy_configs(
            latency_s=C.DEFAULT_LATENCY_S,
            latency_source=C.DEFAULT_LATENCY_SOURCE,
        )
        self.candidates: dict[str, CandidateTracker] = {}
        self.positions: dict[tuple[str, str], C.PaperPosition] = {}
        self.mint_pools: dict[str, str] = {}
        self.mint_migrated: dict[str, bool] = {}
        self.sol_usd: float = 0.0
        self.sol_usd_ts: float = 0.0
        self._stop = asyncio.Event()
        self._http_sem = asyncio.Semaphore(POLL_CONCURRENCY)
        self._rugcheck_queue: asyncio.Queue[str] = asyncio.Queue()
        self._rpc_idx = 0
        self._write_config()
        self._recover_positions()

    def _write_config(self) -> None:
        meta = {
            "paper_only": "true",
            "auto_promote": "false",
            "strategies_json": json.dumps({k: v.to_dict() for k, v in self.configs.items()}),
            "buyer_id_source": BUYER_ID_SOURCE,
            "latency_s": str(C.DEFAULT_LATENCY_S),
            "latency_source": C.DEFAULT_LATENCY_SOURCE,
            "launch_feed": PUMPPORTAL_WS,
            "swap_feed": PUMPFUN_TRADES_URL,
            "curve_rpc": RPC_HTTP_URLS[0],
            "migrated_quote_feed": JUP_LITE_QUOTE_URL,
            "sol_usd_feed": COINBASE_SOL_URL,
            "metadata_feed": RUGCHECK_URL,
            "started_at_utc": C.utc_ms_iso(now_ms()) or "",
        }
        for k, v in meta.items():
            self.con.execute(
                "INSERT INTO config(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (k, v),
            )
        self.con.commit()

    def _recover_positions(self) -> None:
        active = load_active_positions(self.con)
        for pos in active:
            self.positions[(pos.strategy, pos.mint)] = pos
            row = self.con.execute(
                "SELECT launch_pool, migrated FROM candidates WHERE mint=?", (pos.mint,)
            ).fetchone()
            if row:
                if row["launch_pool"]:
                    self.mint_pools[pos.mint] = row["launch_pool"]
                self.mint_migrated[pos.mint] = bool(row["migrated"])
        if active:
            log(f"Recovered {len(active)} active position(s) from {self.db_path}")

    async def refresh_sol_usd(self) -> float:
        now = time.time()
        if self.sol_usd > 0 and (now - self.sol_usd_ts) < 30.0:
            return self.sol_usd
        try:
            data = await asyncio.to_thread(_http_get_json, COINBASE_SOL_URL, 5.0)
            px = float(data["data"]["amount"])
            if px > 0:
                self.sol_usd = px
                self.sol_usd_ts = now
        except Exception as e:
            if self.sol_usd <= 0:
                log("Coinbase SOL/USD fetch error:", e)
        return self.sol_usd

    async def fetch_curves_batch(self, pool_addrs: list[str]) -> dict[str, C.BondingCurveState]:
        if not pool_addrs:
            return {}
        unique = list(dict.fromkeys(pool_addrs))
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "getMultipleAccounts",
            "params": [unique, {"encoding": "base64", "commitment": "processed"}],
        }
        ts = now_ms()
        for attempt in range(len(RPC_HTTP_URLS)):
            url = RPC_HTTP_URLS[(self._rpc_idx + attempt) % len(RPC_HTTP_URLS)]
            try:
                data = await asyncio.to_thread(_http_post_json, url, payload, 5.0)
                vals = (data.get("result") or {}).get("value") or []
                out: dict[str, C.BondingCurveState] = {}
                for addr, val in zip(unique, vals):
                    if not val or not val.get("data"):
                        continue
                    raw_b64 = val["data"][0] if isinstance(val["data"], list) else val["data"]
                    st = C.decode_bonding_curve_account(base64.b64decode(raw_b64), ts_ms=ts)
                    if st is not None:
                        out[addr] = st
                self._rpc_idx = (self._rpc_idx + attempt) % len(RPC_HTTP_URLS)
                return out
            except Exception:
                continue
        return {}

    async def fetch_jupiter_buy_quote(self, mint: str, ticket_usd: float, sol_usd: float) -> C.BuyQuote:
        ts = now_ms()
        if sol_usd <= 0:
            return C.BuyQuote(ts, "jupiter_lite", 0.0, 0.0, 0.0, 0.0, C.TX_FEE_SOL, 0.0, 0.0, valid=False, error="no_sol_usd")
        sol_in = ticket_usd / sol_usd
        lamports = max(1, int(round(sol_in * 1e9)))
        qs = urllib.parse.urlencode({
            "inputMint": SOL_MINT,
            "outputMint": mint,
            "amount": str(lamports),
            "slippageBps": "500",
        })
        try:
            data = await asyncio.to_thread(_http_get_json, f"{JUP_LITE_QUOTE_URL}?{qs}", 5.0)
            out_raw = float(data.get("outAmount") or 0.0)
            tokens_out = out_raw / 1e6
            if tokens_out <= 0:
                return C.BuyQuote(ts, "jupiter_lite", sol_usd, sol_in, 0.0, 0.0, C.TX_FEE_SOL, 0.0, 0.0, valid=False, error="jup_zero_out")
            impact = abs(float(data.get("priceImpactPct") or 0.0)) * 100.0
            total_sol = sol_in + C.TX_FEE_SOL
            return C.BuyQuote(
                ts_ms=ts, source="jupiter_lite", sol_usd=sol_usd, sol_in=sol_in,
                tokens_out=tokens_out, protocol_fee_sol=0.0, tx_fee_sol=C.TX_FEE_SOL,
                total_cost_sol=total_sol, total_cost_usd=total_sol * sol_usd,
                price_impact_pct=impact, slippage_bps=500, valid=True,
            )
        except Exception as e:
            return C.BuyQuote(ts, "jupiter_lite", sol_usd, sol_in, 0.0, 0.0, C.TX_FEE_SOL, 0.0, 0.0, valid=False, error=f"jup_buy_err:{type(e).__name__}")

    async def fetch_jupiter_sell_quote(self, mint: str, tokens_in: float, sol_usd: float) -> C.SellQuote:
        ts = now_ms()
        if sol_usd <= 0 or tokens_in <= 0:
            return C.SellQuote(ts, "jupiter_lite", sol_usd, tokens_in, 0.0, 0.0, C.TX_FEE_SOL, 0.0, 0.0, valid=False, error="invalid_sell_args")
        raw_tokens = max(1, int(round(tokens_in * 1e6)))
        qs = urllib.parse.urlencode({
            "inputMint": mint,
            "outputMint": SOL_MINT,
            "amount": str(raw_tokens),
            "slippageBps": "500",
        })
        try:
            data = await asyncio.to_thread(_http_get_json, f"{JUP_LITE_QUOTE_URL}?{qs}", 5.0)
            out_lamports = float(data.get("outAmount") or 0.0)
            sol_gross = out_lamports / 1e9
            if sol_gross <= 0:
                return C.SellQuote(ts, "jupiter_lite", sol_usd, tokens_in, 0.0, 0.0, C.TX_FEE_SOL, 0.0, 0.0, valid=False, error="jup_zero_out")
            sol_net = max(0.0, sol_gross - C.TX_FEE_SOL)
            impact = abs(float(data.get("priceImpactPct") or 0.0)) * 100.0
            return C.SellQuote(
                ts_ms=ts, source="jupiter_lite", sol_usd=sol_usd, tokens_in=tokens_in,
                sol_gross=sol_gross, protocol_fee_sol=0.0, tx_fee_sol=C.TX_FEE_SOL,
                sol_net=sol_net, net_proceeds_usd=sol_net * sol_usd,
                price_impact_pct=impact, slippage_bps=500, valid=True,
            )
        except Exception as e:
            return C.SellQuote(ts, "jupiter_lite", sol_usd, tokens_in, 0.0, 0.0, C.TX_FEE_SOL, 0.0, 0.0, valid=False, error=f"jup_sell_err:{type(e).__name__}")

    def _record_quote_buy(self, strategy: str, mint: str, q: C.BuyQuote) -> None:
        self.con.execute(
            """INSERT INTO quotes(strategy, mint, side, ts_ms, source, sol_usd, amount_in, amount_out,
               protocol_fee_sol, tx_fee_sol, total_usd, price_impact_pct, slippage_bps, valid, error)
               VALUES (?, ?, 'buy', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (strategy, mint, q.ts_ms, q.source, q.sol_usd, q.sol_in, q.tokens_out,
             q.protocol_fee_sol, q.tx_fee_sol, q.total_cost_usd, q.price_impact_pct,
             q.slippage_bps, 1 if q.valid else 0, q.error),
        )

    def _record_quote_sell(self, strategy: str, mint: str, q: C.SellQuote) -> None:
        self.con.execute(
            """INSERT INTO quotes(strategy, mint, side, ts_ms, source, sol_usd, amount_in, amount_out,
               protocol_fee_sol, tx_fee_sol, total_usd, price_impact_pct, slippage_bps, valid, error)
               VALUES (?, ?, 'sell', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (strategy, mint, q.ts_ms, q.source, q.sol_usd, q.tokens_in, q.sol_net,
             q.protocol_fee_sol, q.tx_fee_sol, q.net_proceeds_usd, q.price_impact_pct,
             q.slippage_bps, 1 if q.valid else 0, q.error),
        )

    def _record_failed(self, strategy: str, mint: str, side: str, ts_ms: int, source: str, error: str) -> None:
        self.con.execute(
            "INSERT INTO failed_attempts(strategy, mint, side, ts_ms, source, error) VALUES (?, ?, ?, ?, ?, ?)",
            (strategy, mint, side, ts_ms, source, error),
        )

    def on_new_launch(self, msg: dict[str, Any]) -> None:
        mint = str(msg.get("mint") or "")
        if not mint or mint in self.candidates:
            return
        ts = now_ms()
        pool = str(msg.get("bondingCurveKey") or "")
        symbol = str(msg.get("symbol") or "")[:32]
        name = str(msg.get("name") or "")[:64]
        creator = str(msg.get("traderPublicKey") or "")
        actual_launch_ms = int(msg["timestamp"]) if msg.get("timestamp") else None
        if actual_launch_ms and actual_launch_ms < 10_000_000_000:
            actual_launch_ms *= 1000
        mcap_sol = float(msg.get("marketCapSol") or 0.0)
        mcap_usd = (mcap_sol * self.sol_usd) if (mcap_sol > 0 and self.sol_usd > 0) else None
        v_sol = float(msg.get("vSolInBondingCurve") or 0.0)
        liq_usd = (v_sol * 2.0 * self.sol_usd) if (v_sol > 0 and self.sol_usd > 0) else None

        if len(self.candidates) >= MAX_ACTIVE_CANDIDATES:
            self.con.execute(
                """INSERT OR IGNORE INTO candidates(
                    mint, symbol, name, launch_pool, creator, detected_ts_ms, actual_launch_ts_ms,
                    buyer_id_source, status, v16_decision, v16_reason, v17_decision, v17_reason,
                    safeguard_block, liquidity_usd, market_cap_usd, updated_ts_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'blocked', 'rejected', 'safeguard_max_active',
                          'rejected', 'safeguard_max_active', 'max_active_candidates', ?, ?, ?)""",
                (mint, symbol, name, pool, creator, ts, actual_launch_ms, BUYER_ID_SOURCE, liq_usd, mcap_usd, ts),
            )
            self.con.commit()
            return

        stream = C.LaunchStreamState(
            mint=mint,
            symbol=symbol,
            name=name,
            launch_pool=pool,
            detected_ts_ms=ts,
            actual_launch_ts_ms=actual_launch_ms,
            buyer_id_source=BUYER_ID_SOURCE,
        )
        self.candidates[mint] = CandidateTracker(stream=stream, creator=creator)
        if pool:
            self.mint_pools[mint] = pool
        self.con.execute(
            """INSERT OR IGNORE INTO candidates(
                mint, symbol, name, launch_pool, creator, detected_ts_ms, actual_launch_ts_ms,
                buyer_id_source, status, v16_decision, v16_reason, v17_decision, v17_reason,
                liquidity_usd, market_cap_usd, updated_ts_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'watching', 'pending', 'pending', 'pending', 'pending', ?, ?, ?)""",
            (mint, symbol, name, pool, creator, ts, actual_launch_ms, BUYER_ID_SOURCE, liq_usd, mcap_usd, ts),
        )
        self.con.commit()

    def on_migration(self, msg: dict[str, Any]) -> None:
        mint = str(msg.get("mint") or "")
        if not mint:
            return
        self.mint_migrated[mint] = True
        if mint in self.candidates:
            self.candidates[mint].migrated = True
        self.con.execute(
            "UPDATE candidates SET migrated=1, updated_ts_ms=? WHERE mint=?", (now_ms(), mint)
        )
        self.con.commit()

    async def _pumpportal_loop(self) -> None:
        backoff = 2.0
        while not self._stop.is_set():
            try:
                async with websockets.connect(PUMPPORTAL_WS, ping_interval=20, ping_timeout=20) as ws:
                    await ws.send(json.dumps({"method": "subscribeNewToken"}))
                    await ws.send(json.dumps({"method": "subscribeMigration"}))
                    log("Connected to PumpPortal WS (subscribeNewToken + subscribeMigration)")
                    backoff = 2.0
                    async for raw in ws:
                        if self._stop.is_set():
                            break
                        try:
                            msg = json.loads(raw)
                        except Exception:
                            continue
                        tx_type = msg.get("txType")
                        if tx_type == "create" or (msg.get("mint") and msg.get("bondingCurveKey") and tx_type != "migrate"):
                            self.on_new_launch(msg)
                        elif tx_type == "migrate":
                            self.on_migration(msg)
            except Exception as e:
                log(f"PumpPortal WS reconnect in {backoff:.0f}s: {e}")
                await asyncio.sleep(backoff)
                backoff = min(backoff * 1.5, 30.0)

    async def _poll_one_candidate(self, mint: str, tr: CandidateTracker) -> None:
        async with self._http_sem:
            url = PUMPFUN_TRADES_URL.format(mint=mint)
            try:
                data = await asyncio.to_thread(_http_get_json, url, 4.0)
            except Exception:
                return
            recv_ms = now_ms()
            tr.last_poll_ts_ms = recv_ms
            raw_trades = data.get("trades") if isinstance(data, dict) else (data if isinstance(data, list) else [])
            if not raw_trades:
                return

            if self.sol_usd <= 0:
                qpx = raw_trades[0].get("quotePriceUsd")
                if qpx:
                    try:
                        self.sol_usd = float(qpx)
                        self.sol_usd_ts = time.time()
                    except (TypeError, ValueError):
                        pass

            parsed: list[C.SwapEvent] = []
            for item in raw_trades:
                sw = parse_pumpfun_v3_trade(mint, item, recv_ms)
                if sw is not None:
                    parsed.append(sw)
            parsed.sort(key=lambda s: (s.block_time_ms, s.swap_index, s.tx_id))

            if tr.stream.first_swap_ts_ms is None and parsed:
                earliest_ms = parsed[0].block_time_ms
                if earliest_ms < tr.stream.detected_ts_ms - BACKFILL_AGE_MS:
                    for sname in ("V16", "V17"):
                        tr.done[sname] = True
                        tr.last_reason[sname] = "backfill_ignored"
                    self.con.execute(
                        """UPDATE candidates SET status='rejected', v16_decision='rejected',
                           v16_reason='backfill_ignored', v17_decision='rejected',
                           v17_reason='backfill_ignored', updated_ts_ms=? WHERE mint=?""",
                        (recv_ms, mint),
                    )
                    self.con.commit()
                    return

            inserted = False
            for sw in parsed:
                ok, _ = tr.stream.ingest_swap(sw)
                if ok:
                    self.con.execute(
                        """INSERT OR IGNORE INTO swaps(
                            mint, pool_address, tx_id, swap_index, block_time_ms, received_ts_ms,
                            side, buyer_id, buyer_id_source, base_amount, quote_amount, price_sol, venue
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            sw.mint, sw.pool_address, sw.tx_id, sw.swap_index,
                            sw.block_time_ms, sw.received_ts_ms, sw.side, sw.buyer_id,
                            sw.buyer_id_source, sw.base_amount, sw.quote_amount, sw.price_sol, sw.venue,
                        ),
                    )
                    inserted = True
            if inserted and tr.stream.first_swap_ts_ms is not None:
                self.con.execute(
                    "UPDATE candidates SET first_swap_ts_ms=?, launch_pool=?, updated_ts_ms=? WHERE mint=?",
                    (tr.stream.first_swap_ts_ms, tr.stream.launch_pool, recv_ms, mint),
                )
                self.con.commit()

    def _evaluate_candidate(self, mint: str, tr: CandidateTracker, ts_ms: int) -> bool:
        stream = tr.stream
        if stream.first_swap_ts_ms is None:
            if ts_ms - stream.detected_ts_ms >= NO_SWAP_EXPIRE_MS:
                self.con.execute(
                    """UPDATE candidates SET status='expired', v16_decision='rejected', v16_reason='no_swaps',
                       v17_decision='rejected', v17_reason='no_swaps', updated_ts_ms=? WHERE mint=?""",
                    (ts_ms, mint),
                )
                self.con.commit()
                return True
            return False

        elapsed_s = int((ts_ms - stream.first_swap_ts_ms) // 1000)
        max_eval_e = min(elapsed_s, C.MAX_ENTRY_S)

        for sname, cfg in self.configs.items():
            if tr.done[sname]:
                continue
            start_e = max(cfg.min_entry_s, tr.last_eval_second[sname] + 1)
            for e in range(start_e, max_eval_e + 1):
                res = stream.evaluate_entry(e, cfg)
                tr.last_eval_second[sname] = e
                tr.last_reason[sname] = res.reason
                if res.qualified:
                    tr.signaled[sname] = True
                    tr.done[sname] = True
                    pos = C.create_pending_position(cfg, mint, stream.symbol, e, ts_ms)
                    self.positions[(sname, mint)] = pos
                    self.con.execute(
                        """INSERT OR IGNORE INTO signals(
                            strategy, mint, symbol, signal_second, signal_ts_ms, unique_buyers,
                            med_e4, med_e3, med_e2, med_e1, momentum_ratio, buy_eligible_ts_ms,
                            latency_s, latency_source
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            sname, mint, stream.symbol, e, ts_ms, res.unique_buyers,
                            res.bucket_medians[e - 4], res.bucket_medians[e - 3],
                            res.bucket_medians[e - 2], res.bucket_medians[e - 1],
                            res.momentum_ratio or 0.0, pos.buy_eligible_ts_ms,
                            cfg.latency_s, cfg.latency_source,
                        ),
                    )
                    save_position(self.con, pos)
                    col_dec = "v16_decision" if sname == "V16" else "v17_decision"
                    col_rsn = "v16_reason" if sname == "V16" else "v17_reason"
                    self.con.execute(
                        f"UPDATE candidates SET status='signaled', {col_dec}='signaled', {col_rsn}='qualified_s{e}', updated_ts_ms=? WHERE mint=?",
                        (ts_ms, mint),
                    )
                    self.con.commit()
                    if not tr.meta_fetched:
                        tr.meta_fetched = True
                        self._rugcheck_queue.put_nowait(mint)
                    log(f"SIGNAL {sname} {stream.symbol or mint[:8]} ({mint[:8]}) at s={e} buyers={res.unique_buyers} mom={(res.momentum_ratio or 1.0):.3f}x")
                    break

            if not tr.done[sname] and elapsed_s > cfg.max_entry_s:
                tr.done[sname] = True
                col_dec = "v16_decision" if sname == "V16" else "v17_decision"
                col_rsn = "v16_reason" if sname == "V16" else "v17_reason"
                reason = tr.last_reason[sname] if tr.last_reason[sname] != "pending" else "expired_60s"
                self.con.execute(
                    f"UPDATE candidates SET {col_dec}='rejected', {col_rsn}=?, updated_ts_ms=? WHERE mint=?",
                    (reason, ts_ms, mint),
                )
                self.con.commit()

        if tr.done["V16"] and tr.done["V17"]:
            if not tr.signaled["V16"] and not tr.signaled["V17"]:
                self.con.execute(
                    "UPDATE candidates SET status='expired', updated_ts_ms=? WHERE mint=?", (ts_ms, mint)
                )
                self.con.commit()
            return True
        return False

    async def _candidate_loop(self) -> None:
        while not self._stop.is_set():
            t0 = time.monotonic()
            mints = list(self.candidates.keys())
            if mints:
                await asyncio.gather(
                    *(self._poll_one_candidate(m, self.candidates[m]) for m in mints if m in self.candidates),
                    return_exceptions=True,
                )
                ts = now_ms()
                to_prune: list[str] = []
                for m in list(self.candidates.keys()):
                    tr = self.candidates[m]
                    if self._evaluate_candidate(m, tr, ts):
                        to_prune.append(m)
                for m in to_prune:
                    self.candidates.pop(m, None)
            dt = time.monotonic() - t0
            await asyncio.sleep(max(0.15, 1.0 - dt))

    async def _position_loop(self) -> None:
        while not self._stop.is_set():
            t0 = time.monotonic()
            active_keys = [
                k for k, p in self.positions.items()
                if p.status in ("pending_buy", "open", "pending_exit")
            ]
            if active_keys:
                sol_usd = await self.refresh_sol_usd()
                pools_needed = [
                    self.mint_pools[mint]
                    for (_, mint) in active_keys
                    if mint in self.mint_pools and not self.mint_migrated.get(mint, False)
                ]
                curves = await self.fetch_curves_batch(pools_needed)
                ts = now_ms()

                for key in active_keys:
                    pos = self.positions.get(key)
                    if pos is None:
                        continue
                    cfg = self.configs[pos.strategy]
                    pool = self.mint_pools.get(pos.mint, "")
                    curve = curves.get(pool) if pool else None
                    migrated = self.mint_migrated.get(pos.mint, False) or (curve is not None and curve.complete)
                    if curve is not None and curve.complete:
                        self.mint_migrated[pos.mint] = True

                    if pos.status == "pending_buy":
                        if ts < pos.buy_eligible_ts_ms:
                            continue
                        bquote: C.BuyQuote | None = None
                        if not migrated and curve is not None and sol_usd > 0:
                            bquote = C.quote_buy_pump_curve(curve, cfg.ticket_usd, sol_usd, ts)
                        elif sol_usd > 0:
                            bquote = await self.fetch_jupiter_buy_quote(pos.mint, cfg.ticket_usd, sol_usd)
                        if bquote is not None:
                            self._record_quote_buy(pos.strategy, pos.mint, bquote)
                            if not bquote.valid:
                                self._record_failed(pos.strategy, pos.mint, "buy", bquote.ts_ms, bquote.source, bquote.error or "invalid")
                        act = C.process_buy_quote(pos, bquote, ts, cfg)
                        save_position(self.con, pos)
                        self.con.commit()
                        if act.kind == "buy_filled":
                            log(f"BUY FILL {pos.strategy} {pos.symbol or pos.mint[:8]} cost=${pos.entry_cost_usd:.2f} tokens={pos.tokens_held:.1f} src={pos.entry_quote_source}")
                        elif act.kind == "buy_aborted":
                            log(f"BUY ABORT {pos.strategy} {pos.symbol or pos.mint[:8]} reason={act.detail}")

                    elif pos.status in ("open", "pending_exit"):
                        squote: C.SellQuote | None = None
                        if not migrated and curve is not None and sol_usd > 0:
                            squote = C.quote_sell_pump_curve(curve, pos.tokens_held, sol_usd, ts)
                        elif sol_usd > 0:
                            squote = await self.fetch_jupiter_sell_quote(pos.mint, pos.tokens_held, sol_usd)
                        if squote is not None:
                            self._record_quote_sell(pos.strategy, pos.mint, squote)
                            if not squote.valid:
                                self._record_failed(pos.strategy, pos.mint, "sell", squote.ts_ms, squote.source, squote.error or "invalid")
                        act = C.step_open_position(pos, squote, ts, cfg)
                        save_position(self.con, pos)
                        self.con.commit()
                        if act.kind == "exit_latched":
                            log(f"EXIT LATCH {pos.strategy} {pos.symbol or pos.mint[:8]} reason={act.detail} ret={act.net_ret_pct}")
                        elif act.kind == "sell_filled":
                            log(f"SELL FILL {pos.strategy} {pos.symbol or pos.mint[:8]} reason={pos.exit_reason} pnl=${pos.realized_net_pnl_usd:+.2f} ({pos.realized_net_ret_pct:+.2f}%)")
                        elif act.kind == "marked_unsellable":
                            log(f"UNSELLABLE {pos.strategy} {pos.symbol or pos.mint[:8]} reason={act.detail}")

                for key in list(self.positions.keys()):
                    if self.positions[key].status in ("closed", "buy_failed", "unsellable"):
                        self.positions.pop(key, None)

            dt = time.monotonic() - t0
            await asyncio.sleep(max(0.15, 1.0 - dt))

    async def _rugcheck_loop(self) -> None:
        """Informational-only metadata logger (largest non-pool holder, dev share). NEVER filters entries."""
        while not self._stop.is_set():
            try:
                mint = await asyncio.wait_for(self._rugcheck_queue.get(), timeout=2.0)
            except asyncio.TimeoutError:
                continue
            await asyncio.sleep(1.0)
            try:
                data = await asyncio.to_thread(_http_get_json, RUGCHECK_URL.format(mint=mint), 6.0)
                top = data.get("topHolders") or []
                creator = str(data.get("creator") or "")
                known_accounts = data.get("knownAccounts") or {}
                largest_non_pool: float | None = None
                dev_share: float | None = None
                for h in top:
                    addr = str(h.get("address") or h.get("owner") or "")
                    pct = float(h.get("pct") or 0.0)
                    if creator and addr == creator:
                        dev_share = pct
                    acct_type = str((known_accounts.get(addr) or {}).get("type") or "").lower()
                    if h.get("insider") is False and "amm" not in acct_type and "pool" not in acct_type and "curve" not in acct_type:
                        if addr != self.mint_pools.get(mint):
                            if largest_non_pool is None or pct > largest_non_pool:
                                largest_non_pool = pct
                self.con.execute(
                    """UPDATE candidates SET largest_non_pool_holder_pct=?, dev_share_pct=?,
                       updated_ts_ms=? WHERE mint=?""",
                    (largest_non_pool, dev_share, now_ms(), mint),
                )
                self.con.commit()
            except Exception:
                pass

    async def run(self) -> None:
        await self.refresh_sol_usd()
        log(
            f"Starting Trenches V16/V17 PAPER daemon | db={self.db_path} | sol_usd=${self.sol_usd:.2f} | "
            f"latency={C.DEFAULT_LATENCY_S}s ({C.DEFAULT_LATENCY_SOURCE}) | ticket=$25 | PAPER ONLY"
        )
        tasks = [
            asyncio.create_task(self._pumpportal_loop(), name="pumpportal"),
            asyncio.create_task(self._candidate_loop(), name="candidates"),
            asyncio.create_task(self._position_loop(), name="positions"),
            asyncio.create_task(self._rugcheck_loop(), name="rugcheck"),
        ]
        try:
            await self._stop.wait()
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.con.commit()
            self.con.close()
            log("Stopped cleanly")

    def request_stop(self) -> None:
        self._stop.set()


def main() -> None:
    daemon = TrenchesV16V17Daemon(DB_PATH)
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, daemon.request_stop)
        except NotImplementedError:
            pass
    try:
        loop.run_until_complete(daemon.run())
    finally:
        loop.close()


if __name__ == "__main__":
    main()
