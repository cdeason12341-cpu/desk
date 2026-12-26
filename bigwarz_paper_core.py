#!/usr/bin/env python3
"""Core logic, SQLite schema, swap parser, and scorecard for BIGWARZ paper copy-trader.

PAPER ONLY: zero real orders, zero wallet keys, zero GMGN/Helius calls.
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

WALLET = "FRT8YuLJ9q8PPX2o4RUiJ9hWL427hNmMJ2M6JdgGgzwK"
WALLET_SHORT = "FRT8...gzwK"

SOL_MINT = "So11111111111111111111111111111111111111112"
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
USDT_MINT = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"
QUOTE_MINTS = frozenset({SOL_MINT, USDC_MINT, USDT_MINT})

TICKET_USD = 25.0
COPY_LAG_S = 3.0
TX_FEE_SOL = 0.000205
DEXSCREENER_FALLBACK_SLIPPAGE_PCT = 1.5
MAX_OPEN_POSITIONS = 25
MAX_COST_PER_MINT_USD = 100.0
MIN_LEADER_BUY_USD = 2.0
MIN_LEADER_SELL_USD = 0.50
FULL_CLOSE_FRAC_THRESHOLD = 0.995
MIN_REMAINING_USD = 0.25

DEFAULT_DB_PATH = "/opt/desk/data/bigwarz_paper.db"
DEFAULT_SNAPSHOT_PATH = "/opt/desk/data/bigwarz_paper_state.json"
CT_TZ = ZoneInfo("America/Chicago")


def day_start_ct_s(now_s: float | None = None) -> float:
    """Most recent 8:00 AM America/Chicago timestamp in epoch seconds."""
    now_s = time.time() if now_s is None else float(now_s)
    dt = datetime.fromtimestamp(now_s, tz=CT_TZ)
    anchor = dt.replace(hour=8, minute=0, second=0, microsecond=0)
    if dt < anchor:
        anchor -= timedelta(days=1)
    return anchor.timestamp()


def open_db(db_path: str = DEFAULT_DB_PATH) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)
    con = sqlite3.connect(db_path, timeout=15.0)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA busy_timeout=5000")
    init_db(con)
    return con


def init_db(con: sqlite3.Connection) -> None:
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS seen_sigs (
            sig TEXT PRIMARY KEY,
            slot INTEGER,
            block_time REAL,
            seen_at REAL NOT NULL,
            parsed_action TEXT NOT NULL,
            note TEXT
        );

        CREATE TABLE IF NOT EXISTS positions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            mint TEXT NOT NULL,
            symbol TEXT NOT NULL,
            decimals INTEGER NOT NULL DEFAULT 6,
            status TEXT NOT NULL DEFAULT 'open',
            open_tokens REAL NOT NULL DEFAULT 0.0,
            cost_basis_usd REAL NOT NULL DEFAULT 0.0,
            total_bought_usd REAL NOT NULL DEFAULT 0.0,
            total_sold_usd REAL NOT NULL DEFAULT 0.0,
            realized_pnl_usd REAL NOT NULL DEFAULT 0.0,
            total_fees_usd REAL NOT NULL DEFAULT 0.0,
            avg_entry_price_usd REAL NOT NULL DEFAULT 0.0,
            last_price_usd REAL NOT NULL DEFAULT 0.0,
            last_mark_at REAL,
            opened_at REAL NOT NULL,
            closed_at REAL,
            buys_count INTEGER NOT NULL DEFAULT 0,
            sells_count INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_positions_mint_status ON positions(mint, status);

        CREATE TABLE IF NOT EXISTS trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            position_id INTEGER,
            ts REAL NOT NULL,
            block_time REAL,
            detected_at REAL NOT NULL,
            executed_at REAL NOT NULL,
            detect_lag_s REAL,
            exec_lag_s REAL,
            side TEXT NOT NULL,
            mint TEXT NOT NULL,
            symbol TEXT NOT NULL,
            decimals INTEGER NOT NULL DEFAULT 6,
            leader_sig TEXT NOT NULL,
            leader_notional_usd REAL,
            leader_price_usd REAL,
            leader_sell_frac REAL,
            quote_source TEXT NOT NULL,
            paper_price_usd REAL,
            slippage_vs_leader_pct REAL,
            tokens REAL NOT NULL DEFAULT 0.0,
            gross_usd REAL NOT NULL DEFAULT 0.0,
            tx_fee_sol REAL NOT NULL DEFAULT 0.0,
            tx_fee_usd REAL NOT NULL DEFAULT 0.0,
            net_usd REAL NOT NULL DEFAULT 0.0,
            realized_pnl_usd REAL,
            pnl_pct REAL,
            status TEXT NOT NULL,
            note TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_trades_ts ON trades(ts DESC);
        CREATE INDEX IF NOT EXISTS idx_trades_mint ON trades(mint);
        CREATE INDEX IF NOT EXISTS idx_trades_sig ON trades(leader_sig);
        """
    )
    con.commit()


def set_meta(con: sqlite3.Connection, key: str, value: Any) -> None:
    con.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, json.dumps(value) if not isinstance(value, str) else value),
    )


def get_meta(con: sqlite3.Connection, key: str, default: Any = None) -> Any:
    row = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    if row is None:
        return default
    raw = row["value"]
    try:
        return json.loads(raw)
    except Exception:
        return raw


def _ui_amount(entry: dict[str, Any]) -> tuple[float, int]:
    amt = entry.get("uiTokenAmount") or {}
    decimals = int(amt.get("decimals") or 0)
    raw_str = amt.get("uiAmountString")
    if raw_str is not None:
        try:
            return float(raw_str), decimals
        except ValueError:
            pass
    ui = amt.get("uiAmount")
    if ui is not None:
        return float(ui), decimals
    raw_amt = amt.get("amount")
    if raw_amt is not None:
        try:
            return float(int(raw_amt)) / (10 ** decimals), decimals
        except ValueError:
            pass
    return 0.0, decimals


def parse_leader_swaps(
    tx: dict[str, Any] | None,
    wallet: str = WALLET,
    sol_usd: float = 60.0,
    min_buy_usd: float = MIN_LEADER_BUY_USD,
    min_sell_usd: float = MIN_LEADER_SELL_USD,
) -> list[dict[str, Any]]:
    """Parse a Solana jsonParsed getTransaction result for SPL swaps by wallet.

    Handles v0 and v1 transactions, USDC/USDT/WSOL/native-SOL quote legs,
    relayer fee-payers (dSOL == 0), and partial/full sells.
    Returns a list of swap dicts (empty for failed txs, transfers, or dust).
    """
    if not tx or not isinstance(tx, dict):
        return []
    meta = tx.get("meta") or {}
    if meta.get("err") is not None:
        return []

    block_time = tx.get("blockTime")
    slot = tx.get("slot")
    msg = (tx.get("transaction") or {}).get("message") or {}
    raw_keys = msg.get("accountKeys") or []
    keys = [k.get("pubkey") if isinstance(k, dict) else str(k) for k in raw_keys]

    w_idx = next((i for i, pk in enumerate(keys) if pk == wallet), None)
    d_native_sol = 0.0
    if w_idx is not None:
        pre_bals = meta.get("preBalances") or []
        post_bals = meta.get("postBalances") or []
        if w_idx < len(pre_bals) and w_idx < len(post_bals):
            lamports_delta = int(post_bals[w_idx]) - int(pre_bals[w_idx])
            if w_idx == 0:
                lamports_delta += int(meta.get("fee") or 0)
            d_native_sol = lamports_delta / 1e9

    pre_map: dict[str, float] = {}
    post_map: dict[str, float] = {}
    decimals_map: dict[str, int] = {}

    for b in meta.get("preTokenBalances") or []:
        if b.get("owner") != wallet:
            continue
        mint = b.get("mint")
        if not mint:
            continue
        val, dec = _ui_amount(b)
        pre_map[mint] = pre_map.get(mint, 0.0) + val
        decimals_map[mint] = dec

    for b in meta.get("postTokenBalances") or []:
        if b.get("owner") != wallet:
            continue
        mint = b.get("mint")
        if not mint:
            continue
        val, dec = _ui_amount(b)
        post_map[mint] = post_map.get(mint, 0.0) + val
        decimals_map[mint] = dec

    all_mints = set(pre_map.keys()) | set(post_map.keys())
    d_usdc = post_map.get(USDC_MINT, 0.0) - pre_map.get(USDC_MINT, 0.0)
    d_usdt = post_map.get(USDT_MINT, 0.0) - pre_map.get(USDT_MINT, 0.0)
    d_wsol = post_map.get(SOL_MINT, 0.0) - pre_map.get(SOL_MINT, 0.0)
    d_sol_total = d_native_sol + d_wsol

    # Guard against tiny SOL rent changes (< 0.003 SOL) distorting USDC swaps
    effective_d_sol = d_sol_total if abs(d_sol_total) >= 0.003 else 0.0
    quote_usd_delta = d_usdc + d_usdt + (effective_d_sol * sol_usd)

    quote_mags = [
        ("USDC", abs(d_usdc)),
        ("USDT", abs(d_usdt)),
        ("SOL", abs(effective_d_sol * sol_usd)),
    ]
    quote_asset = max(quote_mags, key=lambda x: x[1])[0]

    non_quote_changes: list[tuple[str, float, float, float, int]] = []
    for mint in sorted(all_mints):
        if mint in QUOTE_MINTS:
            continue
        pre_v = pre_map.get(mint, 0.0)
        post_v = post_map.get(mint, 0.0)
        delta = post_v - pre_v
        if abs(delta) <= 1e-12:
            continue
        non_quote_changes.append((mint, pre_v, post_v, delta, decimals_map.get(mint, 6)))

    if not non_quote_changes:
        return []

    swaps: list[dict[str, Any]] = []

    if len(non_quote_changes) == 1:
        mint, pre_v, post_v, delta, dec = non_quote_changes[0]
        if delta > 0 and quote_usd_delta <= -min_buy_usd:
            notional = abs(quote_usd_delta)
            swaps.append(
                {
                    "side": "BUY",
                    "mint": mint,
                    "decimals": dec,
                    "tokens": delta,
                    "pre_tokens": pre_v,
                    "post_tokens": post_v,
                    "sell_fraction": None,
                    "leader_notional_usd": notional,
                    "leader_price_usd": notional / delta,
                    "quote_asset": quote_asset,
                    "block_time": block_time,
                    "slot": slot,
                }
            )
        elif delta < 0 and pre_v > 0 and quote_usd_delta >= min_sell_usd:
            tokens_sold = abs(delta)
            frac = min(1.0, max(0.0, tokens_sold / pre_v))
            notional = quote_usd_delta
            swaps.append(
                {
                    "side": "SELL",
                    "mint": mint,
                    "decimals": dec,
                    "tokens": tokens_sold,
                    "pre_tokens": pre_v,
                    "post_tokens": post_v,
                    "sell_fraction": frac,
                    "leader_notional_usd": notional,
                    "leader_price_usd": notional / tokens_sold,
                    "quote_asset": quote_asset,
                    "block_time": block_time,
                    "slot": slot,
                }
            )
    else:
        sells = [c for c in non_quote_changes if c[3] < 0 and c[1] > 0]
        buys = [c for c in non_quote_changes if c[3] > 0]
        if sells and buys:
            for mint, pre_v, post_v, delta, dec in sells:
                tokens_sold = abs(delta)
                frac = min(1.0, max(0.0, tokens_sold / pre_v))
                swaps.append(
                    {
                        "side": "SELL",
                        "mint": mint,
                        "decimals": dec,
                        "tokens": tokens_sold,
                        "pre_tokens": pre_v,
                        "post_tokens": post_v,
                        "sell_fraction": frac,
                        "leader_notional_usd": None,
                        "leader_price_usd": None,
                        "quote_asset": "TOKEN",
                        "block_time": block_time,
                        "slot": slot,
                    }
                )
            for mint, pre_v, post_v, delta, dec in buys:
                swaps.append(
                    {
                        "side": "BUY",
                        "mint": mint,
                        "decimals": dec,
                        "tokens": delta,
                        "pre_tokens": pre_v,
                        "post_tokens": post_v,
                        "sell_fraction": None,
                        "leader_notional_usd": None,
                        "leader_price_usd": None,
                        "quote_asset": "TOKEN",
                        "block_time": block_time,
                        "slot": slot,
                    }
                )

    return swaps


def compute_copy_lag_wait(
    block_time: float | None,
    detected_at: float,
    target_lag_s: float = COPY_LAG_S,
) -> tuple[float, float]:
    """Return (detect_lag_s, sleep_needed_s) enforcing at least target_lag_s after block_time."""
    if block_time is None or block_time <= 0:
        return (0.0, max(0.0, target_lag_s))
    detect_lag = max(0.0, detected_at - float(block_time))
    wait_s = max(0.0, target_lag_s - detect_lag)
    return (detect_lag, wait_s)


def compute_slippage_vs_leader_pct(
    side: str,
    leader_price_usd: float | None,
    paper_price_usd: float | None,
) -> float | None:
    """Positive % means adverse fill slippage vs BIGWARZ (worse fill for us)."""
    if not leader_price_usd or not paper_price_usd or leader_price_usd <= 0 or paper_price_usd <= 0:
        return None
    if side.upper() == "BUY":
        return ((paper_price_usd - leader_price_usd) / leader_price_usd) * 100.0
    return ((leader_price_usd - paper_price_usd) / leader_price_usd) * 100.0


def apply_dexscreener_fallback_price(
    side: str,
    spot_price_usd: float,
    slippage_pct: float = DEXSCREENER_FALLBACK_SLIPPAGE_PCT,
) -> float:
    """Apply explicit adverse slippage to DexScreener spot when Jupiter quote is unavailable."""
    mult = (1.0 + slippage_pct / 100.0) if side.upper() == "BUY" else max(0.01, 1.0 - slippage_pct / 100.0)
    return spot_price_usd * mult


def _get_open_position(con: sqlite3.Connection, mint: str) -> sqlite3.Row | None:
    return con.execute(
        "SELECT * FROM positions WHERE mint=? AND status='open' ORDER BY id DESC LIMIT 1",
        (mint,),
    ).fetchone()


def execute_paper_buy(
    con: sqlite3.Connection,
    *,
    mint: str,
    symbol: str,
    decimals: int,
    leader_sig: str,
    block_time: float | None,
    detected_at: float,
    executed_at: float,
    leader_notional_usd: float | None,
    leader_price_usd: float | None,
    paper_price_usd: float | None,
    quote_source: str,
    sol_usd: float,
    ticket_usd: float = TICKET_USD,
    tx_fee_sol: float = TX_FEE_SOL,
    max_open_positions: int = MAX_OPEN_POSITIONS,
    max_cost_per_mint_usd: float = MAX_COST_PER_MINT_USD,
) -> dict[str, Any]:
    """Execute (or skip on cap/quote failure) a fixed-$25 paper copy buy."""
    detect_lag_s = max(0.0, detected_at - float(block_time)) if block_time else None
    exec_lag_s = max(0.0, executed_at - float(block_time)) if block_time else None

    pos = _get_open_position(con, mint)
    if pos is None:
        open_cnt = con.execute("SELECT COUNT(*) FROM positions WHERE status='open'").fetchone()[0]
        if open_cnt >= max_open_positions:
            note = f"max_open_positions={max_open_positions}"
            con.execute(
                """INSERT INTO trades(
                    position_id, ts, block_time, detected_at, executed_at, detect_lag_s, exec_lag_s,
                    side, mint, symbol, decimals, leader_sig, leader_notional_usd, leader_price_usd,
                    leader_sell_frac, quote_source, paper_price_usd, slippage_vs_leader_pct,
                    tokens, gross_usd, tx_fee_sol, tx_fee_usd, net_usd, realized_pnl_usd, pnl_pct, status, note
                ) VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,?,?,NULL,0,0,0,0,0,NULL,NULL,'skipped_cap',?)""",
                (
                    executed_at, block_time, detected_at, executed_at, detect_lag_s, exec_lag_s,
                    "BUY", mint, symbol, decimals, leader_sig, leader_notional_usd, leader_price_usd,
                    quote_source, paper_price_usd, note,
                ),
            )
            con.commit()
            return {"status": "skipped_cap", "note": note}
    else:
        if float(pos["total_bought_usd"]) + ticket_usd > max_cost_per_mint_usd + 1e-6:
            note = f"max_cost_per_mint_usd={max_cost_per_mint_usd:.0f}"
            con.execute(
                """INSERT INTO trades(
                    position_id, ts, block_time, detected_at, executed_at, detect_lag_s, exec_lag_s,
                    side, mint, symbol, decimals, leader_sig, leader_notional_usd, leader_price_usd,
                    leader_sell_frac, quote_source, paper_price_usd, slippage_vs_leader_pct,
                    tokens, gross_usd, tx_fee_sol, tx_fee_usd, net_usd, realized_pnl_usd, pnl_pct, status, note
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,?,?,NULL,0,0,0,0,0,NULL,NULL,'skipped_cap',?)""",
                (
                    pos["id"], executed_at, block_time, detected_at, executed_at, detect_lag_s, exec_lag_s,
                    "BUY", mint, symbol, decimals, leader_sig, leader_notional_usd, leader_price_usd,
                    quote_source, paper_price_usd, note,
                ),
            )
            con.commit()
            return {"status": "skipped_cap", "note": note}

    if not paper_price_usd or paper_price_usd <= 0:
        note = "no_live_quote"
        con.execute(
            """INSERT INTO trades(
                position_id, ts, block_time, detected_at, executed_at, detect_lag_s, exec_lag_s,
                side, mint, symbol, decimals, leader_sig, leader_notional_usd, leader_price_usd,
                leader_sell_frac, quote_source, paper_price_usd, slippage_vs_leader_pct,
                tokens, gross_usd, tx_fee_sol, tx_fee_usd, net_usd, realized_pnl_usd, pnl_pct, status, note
            ) VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,?,NULL,NULL,0,0,0,0,0,NULL,NULL,'quote_failed',?)""",
            (
                executed_at, block_time, detected_at, executed_at, detect_lag_s, exec_lag_s,
                "BUY", mint, symbol, decimals, leader_sig, leader_notional_usd, leader_price_usd,
                quote_source, note,
            ),
        )
        con.commit()
        return {"status": "quote_failed", "note": note}

    tx_fee_usd = tx_fee_sol * sol_usd
    tokens = ticket_usd / paper_price_usd
    total_cost = ticket_usd + tx_fee_usd
    slip_pct = compute_slippage_vs_leader_pct("BUY", leader_price_usd, paper_price_usd)

    if pos is None:
        cur = con.execute(
            """INSERT INTO positions(
                mint, symbol, decimals, status, open_tokens, cost_basis_usd,
                total_bought_usd, total_sold_usd, realized_pnl_usd, total_fees_usd,
                avg_entry_price_usd, last_price_usd, last_mark_at, opened_at, closed_at,
                buys_count, sells_count
            ) VALUES(?, ?, ?, 'open', ?, ?, ?, 0.0, 0.0, ?, ?, ?, ?, ?, NULL, 1, 0)""",
            (
                mint, symbol, decimals, tokens, total_cost,
                ticket_usd, tx_fee_usd, paper_price_usd, paper_price_usd,
                executed_at, executed_at,
            ),
        )
        pos_id = cur.lastrowid
    else:
        pos_id = pos["id"]
        new_tokens = float(pos["open_tokens"]) + tokens
        new_cost = float(pos["cost_basis_usd"]) + total_cost
        new_bought = float(pos["total_bought_usd"]) + ticket_usd
        new_fees = float(pos["total_fees_usd"]) + tx_fee_usd
        new_avg = new_cost / new_tokens if new_tokens > 0 else paper_price_usd
        con.execute(
            """UPDATE positions
               SET symbol=?, decimals=?, open_tokens=?, cost_basis_usd=?,
                   total_bought_usd=?, total_fees_usd=?, avg_entry_price_usd=?,
                   last_price_usd=?, last_mark_at=?, buys_count=buys_count+1
               WHERE id=?""",
            (
                symbol, decimals, new_tokens, new_cost,
                new_bought, new_fees, new_avg,
                paper_price_usd, executed_at, pos_id,
            ),
        )

    con.execute(
        """INSERT INTO trades(
            position_id, ts, block_time, detected_at, executed_at, detect_lag_s, exec_lag_s,
            side, mint, symbol, decimals, leader_sig, leader_notional_usd, leader_price_usd,
            leader_sell_frac, quote_source, paper_price_usd, slippage_vs_leader_pct,
            tokens, gross_usd, tx_fee_sol, tx_fee_usd, net_usd, realized_pnl_usd, pnl_pct, status, note
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,?,?,?,?,?,?,?,?,NULL,NULL,'filled',?)""",
        (
            pos_id, executed_at, block_time, detected_at, executed_at, detect_lag_s, exec_lag_s,
            "BUY", mint, symbol, decimals, leader_sig, leader_notional_usd, leader_price_usd,
            quote_source, paper_price_usd, slip_pct,
            tokens, ticket_usd, tx_fee_sol, tx_fee_usd, total_cost,
            f"ticket=${ticket_usd:.2f}",
        ),
    )
    con.commit()
    return {
        "status": "filled",
        "position_id": pos_id,
        "tokens": tokens,
        "paper_price_usd": paper_price_usd,
        "tx_fee_usd": tx_fee_usd,
        "slippage_vs_leader_pct": slip_pct,
    }


def execute_paper_sell(
    con: sqlite3.Connection,
    *,
    mint: str,
    symbol: str,
    decimals: int,
    leader_sig: str,
    block_time: float | None,
    detected_at: float,
    executed_at: float,
    leader_notional_usd: float | None,
    leader_price_usd: float | None,
    sell_fraction: float,
    paper_price_usd: float | None,
    quote_source: str,
    sol_usd: float,
    tx_fee_sol: float = TX_FEE_SOL,
) -> dict[str, Any]:
    """Mirror BIGWARZ exact proportional sell fraction on our open paper position."""
    detect_lag_s = max(0.0, detected_at - float(block_time)) if block_time else None
    exec_lag_s = max(0.0, executed_at - float(block_time)) if block_time else None
    frac = min(1.0, max(0.0, float(sell_fraction)))

    pos = _get_open_position(con, mint)
    if pos is None or float(pos["open_tokens"]) <= 0:
        con.execute(
            """INSERT INTO trades(
                position_id, ts, block_time, detected_at, executed_at, detect_lag_s, exec_lag_s,
                side, mint, symbol, decimals, leader_sig, leader_notional_usd, leader_price_usd,
                leader_sell_frac, quote_source, paper_price_usd, slippage_vs_leader_pct,
                tokens, gross_usd, tx_fee_sol, tx_fee_usd, net_usd, realized_pnl_usd, pnl_pct, status, note
            ) VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,0,0,0,0,0,NULL,NULL,'skipped_no_pos','no_open_position')""",
            (
                executed_at, block_time, detected_at, executed_at, detect_lag_s, exec_lag_s,
                "SELL", mint, symbol, decimals, leader_sig, leader_notional_usd, leader_price_usd,
                frac, quote_source, paper_price_usd,
            ),
        )
        con.commit()
        return {"status": "skipped_no_pos"}

    if not paper_price_usd or paper_price_usd <= 0:
        con.execute(
            """INSERT INTO trades(
                position_id, ts, block_time, detected_at, executed_at, detect_lag_s, exec_lag_s,
                side, mint, symbol, decimals, leader_sig, leader_notional_usd, leader_price_usd,
                leader_sell_frac, quote_source, paper_price_usd, slippage_vs_leader_pct,
                tokens, gross_usd, tx_fee_sol, tx_fee_usd, net_usd, realized_pnl_usd, pnl_pct, status, note
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,NULL,0,0,0,0,0,NULL,NULL,'quote_failed','no_live_quote')""",
            (
                pos["id"], executed_at, block_time, detected_at, executed_at, detect_lag_s, exec_lag_s,
                "SELL", mint, symbol, decimals, leader_sig, leader_notional_usd, leader_price_usd,
                frac, quote_source,
            ),
        )
        con.commit()
        return {"status": "quote_failed"}

    open_tokens = float(pos["open_tokens"])
    cost_basis = float(pos["cost_basis_usd"])
    remaining_est_usd = open_tokens * (1.0 - frac) * paper_price_usd
    if frac >= FULL_CLOSE_FRAC_THRESHOLD or remaining_est_usd < MIN_REMAINING_USD:
        frac = 1.0

    tokens_sold = open_tokens * frac
    cost_released = cost_basis * frac
    gross_usd = tokens_sold * paper_price_usd
    tx_fee_usd = tx_fee_sol * sol_usd
    net_proceeds = gross_usd - tx_fee_usd
    realized_pnl = net_proceeds - cost_released
    pnl_pct = (realized_pnl / cost_released * 100.0) if cost_released > 0 else 0.0
    slip_pct = compute_slippage_vs_leader_pct("SELL", leader_price_usd, paper_price_usd)

    new_open_tokens = max(0.0, open_tokens - tokens_sold) if frac < 1.0 else 0.0
    new_cost_basis = max(0.0, cost_basis - cost_released) if frac < 1.0 else 0.0
    new_status = "closed" if frac >= 1.0 else "open"
    closed_at = executed_at if new_status == "closed" else None

    con.execute(
        """UPDATE positions
           SET symbol=?, status=?, open_tokens=?, cost_basis_usd=?,
               total_sold_usd=total_sold_usd+?, realized_pnl_usd=realized_pnl_usd+?,
               total_fees_usd=total_fees_usd+?, last_price_usd=?, last_mark_at=?,
               closed_at=?, sells_count=sells_count+1
           WHERE id=?""",
        (
            symbol or pos["symbol"], new_status, new_open_tokens, new_cost_basis,
            gross_usd, realized_pnl, tx_fee_usd, paper_price_usd, executed_at,
            closed_at, pos["id"],
        ),
    )

    note = f"sell {frac*100:.1f}% ({'close' if new_status == 'closed' else 'partial'})"
    con.execute(
        """INSERT INTO trades(
            position_id, ts, block_time, detected_at, executed_at, detect_lag_s, exec_lag_s,
            side, mint, symbol, decimals, leader_sig, leader_notional_usd, leader_price_usd,
            leader_sell_frac, quote_source, paper_price_usd, slippage_vs_leader_pct,
            tokens, gross_usd, tx_fee_sol, tx_fee_usd, net_usd, realized_pnl_usd, pnl_pct, status, note
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'filled',?)""",
        (
            pos["id"], executed_at, block_time, detected_at, executed_at, detect_lag_s, exec_lag_s,
            "SELL", mint, symbol or pos["symbol"], decimals, leader_sig, leader_notional_usd, leader_price_usd,
            frac, quote_source, paper_price_usd, slip_pct,
            tokens_sold, gross_usd, tx_fee_sol, tx_fee_usd, net_proceeds, realized_pnl, pnl_pct, note,
        ),
    )
    con.commit()
    return {
        "status": "filled",
        "position_id": pos["id"],
        "position_status": new_status,
        "sell_fraction": frac,
        "tokens_sold": tokens_sold,
        "gross_usd": gross_usd,
        "net_proceeds": net_proceeds,
        "realized_pnl_usd": realized_pnl,
        "pnl_pct": pnl_pct,
        "slippage_vs_leader_pct": slip_pct,
    }


def mark_open_positions(
    con: sqlite3.Connection,
    price_map: dict[str, tuple[float, str | None]],
    now_s: float | None = None,
) -> int:
    """Update last_price_usd (and symbol if known) on open paper positions."""
    now_s = time.time() if now_s is None else float(now_s)
    rows = con.execute("SELECT id, mint, symbol FROM positions WHERE status='open'").fetchall()
    updated = 0
    for r in rows:
        item = price_map.get(r["mint"])
        if not item:
            continue
        px, sym = item
        if px and px > 0:
            con.execute(
                "UPDATE positions SET last_price_usd=?, last_mark_at=?, symbol=? WHERE id=?",
                (float(px), now_s, sym or r["symbol"], r["id"]),
            )
            updated += 1
    if updated:
        con.commit()
    return updated


def build_scorecard(db_path: str = DEFAULT_DB_PATH, now_s: float | None = None) -> dict[str, Any]:
    """Read-only scorecard for publisher.py -> bigwarz_paper.json and the app tab."""
    now_s = time.time() if now_s is None else float(now_s)
    reset_s = day_start_ct_s(now_s)

    if not os.path.exists(db_path):
        return {
            "wallet": WALLET,
            "walletShort": WALLET_SHORT,
            "status": "starting",
            "heartbeatAt": None,
            "startedAt": None,
            "ticketUsd": TICKET_USD,
            "copyLagS": COPY_LAG_S,
            "txFeeSol": TX_FEE_SOL,
            "maxOpenPositions": MAX_OPEN_POSITIONS,
            "maxCostPerMintUsd": MAX_COST_PER_MINT_USD,
            "today": {"realizedUsd": 0.0, "unrealizedUsd": 0.0, "netUsd": 0.0, "trades": 0, "wins": 0, "losses": 0, "winRatePct": None, "resetAt": reset_s},
            "all": {"realizedUsd": 0.0, "unrealizedUsd": 0.0, "netUsd": 0.0, "closedPositions": 0, "openPositions": 0, "wins": 0, "losses": 0, "winRatePct": None, "totalTrades": 0, "buyTrades": 0, "sellTrades": 0, "skippedTrades": 0, "feesUsd": 0.0, "avgDetectLagS": None, "avgExecLagS": None, "avgSlippagePct": None, "jupiterFills": 0, "dexscreenerFallbacks": 0},
            "openList": [],
            "recent": [],
        }

    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
    con.row_factory = sqlite3.Row
    try:
        hb = get_meta(con, "last_heartbeat", None)
        started_at = get_meta(con, "started_at", None)
        sol_usd = get_meta(con, "last_sol_usd", None)
        polls = int(get_meta(con, "polls", 0) or 0)
        rpc_errors = int(get_meta(con, "rpc_errors", 0) or 0)
        swaps_seen = int(get_meta(con, "swaps_seen", 0) or 0)

        if hb is None:
            status = "starting"
        elif (now_s - float(hb)) <= 90.0:
            status = "running"
        else:
            status = "stale"

        pos_rows = con.execute("SELECT * FROM positions ORDER BY id DESC").fetchall()
        open_list = []
        all_realized = 0.0
        all_unrealized = 0.0
        today_unrealized = 0.0
        closed_positions = 0
        open_positions = 0
        closed_wins = 0
        closed_losses = 0
        all_fees = 0.0

        for p in pos_rows:
            all_realized += float(p["realized_pnl_usd"] or 0.0)
            all_fees += float(p["total_fees_usd"] or 0.0)
            if p["status"] == "open":
                open_positions += 1
                tokens = float(p["open_tokens"] or 0.0)
                last_px = float(p["last_price_usd"] or 0.0)
                cost = float(p["cost_basis_usd"] or 0.0)
                mark_val = tokens * last_px
                unrl = mark_val - cost
                unrl_pct = (unrl / cost * 100.0) if cost > 0 else 0.0
                all_unrealized += unrl
                if float(p["opened_at"] or 0.0) >= reset_s:
                    today_unrealized += unrl
                open_list.append(
                    {
                        "id": p["id"],
                        "mint": p["mint"],
                        "symbol": p["symbol"],
                        "costBasisUsd": round(cost, 2),
                        "markValueUsd": round(mark_val, 2),
                        "unrealizedUsd": round(unrl, 2),
                        "unrealizedPct": round(unrl_pct, 1),
                        "avgEntryPriceUsd": p["avg_entry_price_usd"],
                        "lastPriceUsd": last_px,
                        "openedAt": p["opened_at"],
                        "lastMarkAt": p["last_mark_at"],
                        "buysCount": p["buys_count"],
                        "sellsCount": p["sells_count"],
                    }
                )
            else:
                closed_positions += 1
                if float(p["realized_pnl_usd"] or 0.0) > 0:
                    closed_wins += 1
                else:
                    closed_losses += 1

        trade_rows = con.execute("SELECT * FROM trades ORDER BY ts DESC").fetchall()
        buy_trades = 0
        sell_trades = 0
        skipped_trades = 0
        jup_fills = 0
        ds_fills = 0
        detect_lags = []
        exec_lags = []
        slippages = []

        today_realized = 0.0
        today_sell_trades = 0
        today_wins = 0
        today_losses = 0

        for t in trade_rows:
            st = t["status"]
            if st == "filled":
                if t["side"] == "BUY":
                    buy_trades += 1
                elif t["side"] == "SELL":
                    sell_trades += 1
                if t["quote_source"] == "jupiter":
                    jup_fills += 1
                elif t["quote_source"] == "dexscreener_est":
                    ds_fills += 1
                if t["detect_lag_s"] is not None:
                    detect_lags.append(float(t["detect_lag_s"]))
                if t["exec_lag_s"] is not None:
                    exec_lags.append(float(t["exec_lag_s"]))
                if t["slippage_vs_leader_pct"] is not None:
                    slippages.append(float(t["slippage_vs_leader_pct"]))
                if t["side"] == "SELL" and float(t["ts"] or 0.0) >= reset_s:
                    rpnl = float(t["realized_pnl_usd"] or 0.0)
                    today_realized += rpnl
                    today_sell_trades += 1
                    if rpnl > 0:
                        today_wins += 1
                    else:
                        today_losses += 1
            else:
                skipped_trades += 1

        all_wr = round(100.0 * closed_wins / closed_positions, 1) if closed_positions else None
        today_wr = round(100.0 * today_wins / today_sell_trades, 1) if today_sell_trades else None

        recent = []
        for t in trade_rows[:30]:
            recent.append(
                {
                    "id": t["id"],
                    "ts": t["ts"],
                    "side": t["side"],
                    "mint": t["mint"],
                    "symbol": t["symbol"],
                    "grossUsd": round(float(t["gross_usd"] or 0.0), 2),
                    "netUsd": round(float(t["net_usd"] or 0.0), 2),
                    "realizedPnlUsd": round(float(t["realized_pnl_usd"]), 2) if t["realized_pnl_usd"] is not None else None,
                    "pnlPct": round(float(t["pnl_pct"]), 1) if t["pnl_pct"] is not None else None,
                    "leaderPriceUsd": t["leader_price_usd"],
                    "paperPriceUsd": t["paper_price_usd"],
                    "slippagePct": round(float(t["slippage_vs_leader_pct"]), 2) if t["slippage_vs_leader_pct"] is not None else None,
                    "execLagS": round(float(t["exec_lag_s"]), 2) if t["exec_lag_s"] is not None else None,
                    "quoteSource": t["quote_source"],
                    "sellFrac": round(float(t["leader_sell_frac"]) * 100.0, 1) if t["leader_sell_frac"] is not None else None,
                    "status": t["status"],
                    "note": t["note"],
                }
            )

        return {
            "wallet": WALLET,
            "walletShort": WALLET_SHORT,
            "status": status,
            "heartbeatAt": hb,
            "startedAt": started_at,
            "solUsd": round(float(sol_usd), 2) if sol_usd else None,
            "polls": polls,
            "rpcErrors": rpc_errors,
            "swapsSeen": swaps_seen,
            "ticketUsd": TICKET_USD,
            "copyLagS": COPY_LAG_S,
            "txFeeSol": TX_FEE_SOL,
            "maxOpenPositions": MAX_OPEN_POSITIONS,
            "maxCostPerMintUsd": MAX_COST_PER_MINT_USD,
            "today": {
                "realizedUsd": round(today_realized, 2),
                "unrealizedUsd": round(today_unrealized, 2),
                "netUsd": round(today_realized + today_unrealized, 2),
                "trades": today_sell_trades,
                "wins": today_wins,
                "losses": today_losses,
                "winRatePct": today_wr,
                "resetAt": reset_s,
            },
            "all": {
                "realizedUsd": round(all_realized, 2),
                "unrealizedUsd": round(all_unrealized, 2),
                "netUsd": round(all_realized + all_unrealized, 2),
                "closedPositions": closed_positions,
                "openPositions": open_positions,
                "wins": closed_wins,
                "losses": closed_losses,
                "winRatePct": all_wr,
                "totalTrades": buy_trades + sell_trades,
                "buyTrades": buy_trades,
                "sellTrades": sell_trades,
                "skippedTrades": skipped_trades,
                "feesUsd": round(all_fees, 3),
                "avgDetectLagS": round(sum(detect_lags) / len(detect_lags), 2) if detect_lags else None,
                "avgExecLagS": round(sum(exec_lags) / len(exec_lags), 2) if exec_lags else None,
                "avgSlippagePct": round(sum(slippages) / len(slippages), 2) if slippages else None,
                "jupiterFills": jup_fills,
                "dexscreenerFallbacks": ds_fills,
            },
            "openList": open_list,
            "recent": recent,
        }
    finally:
        con.close()


def write_snapshot(
    db_path: str = DEFAULT_DB_PATH,
    snapshot_path: str = DEFAULT_SNAPSHOT_PATH,
    now_s: float | None = None,
) -> dict[str, Any]:
    data = build_scorecard(db_path=db_path, now_s=now_s)
    os.makedirs(os.path.dirname(snapshot_path) or ".", exist_ok=True)
    tmp = f"{snapshot_path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, separators=(",", ":"))
    os.replace(tmp, snapshot_path)
    return data
