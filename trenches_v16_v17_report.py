#!/usr/bin/env python3
"""Read-only reporter, PWA scorecard builder, and zip exporter for Trenches V16 & V17.

Usage:
  .venv/bin/python /opt/desk/trenches_v16_v17_report.py
  .venv/bin/python /opt/desk/trenches_v16_v17_report.py --export /opt/desk/data/Trenches_V16_V17_results.zip
"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timedelta
import io
import json
import os
import sqlite3
import time
from typing import Any
import zipfile
from zoneinfo import ZoneInfo

import trenches_v16_v17_core as C

DB_PATH = os.environ.get("TRENCHES_V16_V17_DB", "/opt/desk/data/trenches_v16_v17.db")
CT_TZ = ZoneInfo("America/Chicago")
SECRET_SUBSTRINGS = (
    "APP_TOKEN",
    "TG_TOKEN",
    "VAPID_PRIVATE_KEY",
    "GMGN_API_KEY",
    "GMGN_SIGNING_KEY",
    "HELIUS_API_KEY",
    "DO_ROOT_PASSWORD",
    "TYPESAFE_API_KEY",
    "PRIVATE_KEY",
    "SECRET_KEY",
    "BEGIN " + "PRIVATE KEY",
)


def day_start_ct_ms(now_s: float | None = None) -> int:
    """Most recent 8:00 AM America/Chicago timestamp in epoch milliseconds."""
    now_s = time.time() if now_s is None else now_s
    dt = datetime.fromtimestamp(now_s, tz=CT_TZ)
    anchor = dt.replace(hour=8, minute=0, second=0, microsecond=0)
    if dt < anchor:
        anchor -= timedelta(days=1)
    return int(anchor.timestamp() * 1000)


def _connect_ro(db_path: str) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _compute_strategy_summary(
    strategy: str,
    candidates: list[dict[str, Any]],
    signals: list[dict[str, Any]],
    positions: list[dict[str, Any]],
    day_start_ms: int,
) -> dict[str, Any]:
    col_dec = "v16_decision" if strategy == "V16" else "v17_decision"
    col_rsn = "v16_reason" if strategy == "V16" else "v17_reason"

    rejections: dict[str, int] = {}
    for c in candidates:
        if c.get(col_dec) == "rejected":
            r = c.get(col_rsn) or "unknown"
            rejections[r] = rejections.get(r, 0) + 1

    strat_signals = [s for s in signals if s["strategy"] == strategy]
    strat_pos = [p for p in positions if p["strategy"] == strategy]

    filled = [p for p in strat_pos if p["fill_ts_ms"] is not None]
    closed = sorted(
        [p for p in strat_pos if p["status"] == "closed"],
        key=lambda p: (p["exit_fill_ts_ms"] or 0, p["signal_ts_ms"] or 0),
    )
    open_pos = [p for p in strat_pos if p["status"] == "open"]
    pending_buy = [p for p in strat_pos if p["status"] == "pending_buy"]
    pending_exit = [p for p in strat_pos if p["status"] == "pending_exit"]
    unsellable = [p for p in strat_pos if p["status"] == "unsellable"]
    buy_failed = [p for p in strat_pos if p["status"] == "buy_failed"]

    pnls = [float(p["realized_net_pnl_usd"] or 0.0) for p in closed]
    wins = sum(1 for x in pnls if x > 0)
    net_pnl = sum(pnls)
    avg_net = (net_pnl / len(closed)) if closed else 0.0
    win_rate = (wins / len(closed) * 100.0) if closed else 0.0
    total_fees = sum(float(p["total_fees_usd"] or 0.0) for p in filled)
    max_dd = C.compute_max_drawdown(pnls)
    best_win = max((x for x in pnls if x > 0), default=0.0)
    pnl_ex_best = net_pnl - best_win

    unresolved_pos = open_pos + pending_exit + unsellable
    unresolved_exposure = sum(float(p["entry_cost_usd"] or 0.0) for p in unresolved_pos)
    unsellable_cost = sum(float(p["entry_cost_usd"] or 0.0) for p in unsellable)
    unsellable_at_zero_pnl = net_pnl - unsellable_cost

    closed_today = [p for p in closed if (p["exit_fill_ts_ms"] or 0) >= day_start_ms]
    today_pnls = [float(p["realized_net_pnl_usd"] or 0.0) for p in closed_today]
    today_wins = sum(1 for x in today_pnls if x > 0)
    today_net = sum(today_pnls)
    today_fees = sum(float(p["total_fees_usd"] or 0.0) for p in closed_today)

    open_mtm_usd = 0.0
    for p in open_pos + pending_exit:
        if p["last_net_ret_pct"] is not None and p["entry_cost_usd"]:
            open_mtm_usd += float(p["entry_cost_usd"]) * (float(p["last_net_ret_pct"]) / 100.0)

    recent = []
    for p in sorted(
        filled,
        key=lambda x: -(x["exit_fill_ts_ms"] or x["fill_ts_ms"] or x["signal_ts_ms"] or 0),
    )[:10]:
        recent.append({
            "mint": p["mint"],
            "symbol": p["symbol"] or p["mint"][:6],
            "status": p["status"],
            "exitReason": p["exit_reason"],
            "entryUsd": round(float(p["entry_cost_usd"] or 0.0), 2),
            "netUsd": round(float(p["realized_net_pnl_usd"]), 2) if p["realized_net_pnl_usd"] is not None else None,
            "netPct": round(float(p["realized_net_ret_pct"]), 2) if p["realized_net_ret_pct"] is not None else (
                round(float(p["last_net_ret_pct"]), 2) if p["last_net_ret_pct"] is not None else None
            ),
            "ts": (p["exit_fill_ts_ms"] or p["fill_ts_ms"] or p["signal_ts_ms"] or 0) / 1000.0,
            "tsUtc": C.utc_ms_iso(p["exit_fill_ts_ms"] or p["fill_ts_ms"] or p["signal_ts_ms"]),
        })

    return {
        "strategy": strategy,
        "minEntryS": C.STRATEGIES[strategy],
        "signals": len(strat_signals),
        "fills": len(filled),
        "buyFailed": len(buy_failed),
        "completedTrades": len(closed),
        "reviewTarget": C.REVIEW_TRADE_TARGET,
        "openPositions": len(open_pos),
        "pendingBuyPositions": len(pending_buy),
        "pendingExitPositions": len(pending_exit),
        "unsellablePositions": len(unsellable),
        "winRatePct": round(win_rate, 2),
        "wins": wins,
        "netPnlUsd": round(net_pnl, 4),
        "avgNetProfitUsd": round(avg_net, 4),
        "totalFeesUsd": round(total_fees, 4),
        "maxDrawdownUsd": round(max_dd, 4),
        "pnlExBiggestWinnerUsd": round(pnl_ex_best, 4),
        "biggestWinnerUsd": round(best_win, 4),
        "unresolvedExposureUsd": round(unresolved_exposure, 4),
        "unsellableCostUsd": round(unsellable_cost, 4),
        "unsellableAtZeroPnlUsd": round(unsellable_at_zero_pnl, 4),
        "openMtmUsd": round(open_mtm_usd, 4),
        "rejectionReasons": rejections,
        "today": {
            "trades": len(closed_today),
            "wins": today_wins,
            "winRatePct": round((today_wins / len(closed_today) * 100.0) if closed_today else 0.0, 2),
            "netUsd": round(today_net, 2),
            "feesUsd": round(today_fees, 2),
        },
        "all": {
            "trades": len(closed),
            "wins": wins,
            "winRatePct": round(win_rate, 2),
            "netUsd": round(net_pnl, 2),
            "avgNetUsd": round(avg_net, 2),
            "feesUsd": round(total_fees, 2),
            "maxDdUsd": round(max_dd, 2),
            "pnlExBestUsd": round(pnl_ex_best, 2),
            "unsellableAtZeroUsd": round(unsellable_at_zero_pnl, 2),
        },
        "recent": recent,
    }


def build_report(db_path: str = DB_PATH, now_s: float | None = None) -> dict[str, Any]:
    now_s = time.time() if now_s is None else now_s
    day_ms = day_start_ct_ms(now_s)
    if not os.path.exists(db_path):
        return {
            "generatedAtUtc": C.utc_ms_iso(int(now_s * 1000)),
            "dbExists": False,
            "scannedLaunches": 0,
            "sharedMints": 0,
            "v16OnlyMints": 0,
            "v17OnlyMints": 0,
            "V16": _compute_strategy_summary("V16", [], [], [], day_ms),
            "V17": _compute_strategy_summary("V17", [], [], [], day_ms),
            "config": {},
        }

    con = _connect_ro(db_path)
    try:
        cfg_rows = {r["key"]: r["value"] for r in con.execute("SELECT key, value FROM config").fetchall()}
        candidates = [dict(r) for r in con.execute("SELECT * FROM candidates").fetchall()]
        signals = [dict(r) for r in con.execute("SELECT * FROM signals").fetchall()]
        positions = [dict(r) for r in con.execute("SELECT * FROM positions").fetchall()]
    finally:
        con.close()

    v16_mints = {p["mint"] for p in positions if p["strategy"] == "V16" and p["fill_ts_ms"] is not None}
    v17_mints = {p["mint"] for p in positions if p["strategy"] == "V17" and p["fill_ts_ms"] is not None}
    shared = v16_mints & v17_mints
    v16_only = v16_mints - v17_mints
    v17_only = v17_mints - v16_mints

    return {
        "generatedAtUtc": C.utc_ms_iso(int(now_s * 1000)),
        "dayStartUtc": C.utc_ms_iso(day_ms),
        "dbExists": True,
        "scannedLaunches": len(candidates),
        "sharedMints": len(shared),
        "v16OnlyMints": len(v16_only),
        "v17OnlyMints": len(v17_only),
        "sharedMintList": sorted(shared),
        "V16": _compute_strategy_summary("V16", candidates, signals, positions, day_ms),
        "V17": _compute_strategy_summary("V17", candidates, signals, positions, day_ms),
        "config": cfg_rows,
    }


def scorecard(db_path: str = DB_PATH, now: float | None = None) -> dict[str, Any]:
    """PWA JSON payload for web/app.js (v16_v17.json)."""
    now_s = time.time() if now is None else now
    rep = build_report(db_path=db_path, now_s=now_s)
    cfg = rep.get("config") or {}
    return {
        "v": 1,
        "ts": now_s,
        "tsUtc": rep["generatedAtUtc"],
        "dayStart": day_start_ct_ms(now_s) / 1000.0,
        "label": "Trenches V16 / V17 (PAPER)",
        "ticketUsd": C.TICKET_USD,
        "reviewTarget": C.REVIEW_TRADE_TARGET,
        "latencyS": float(cfg.get("latency_s") or C.DEFAULT_LATENCY_S),
        "latencySource": cfg.get("latency_source") or C.DEFAULT_LATENCY_SOURCE,
        "scannedLaunches": rep["scannedLaunches"],
        "sharedMints": rep["sharedMints"],
        "v16OnlyMints": rep["v16OnlyMints"],
        "v17OnlyMints": rep["v17OnlyMints"],
        "strats": [
            {
                "key": "V16",
                "name": "V16 (min 5s)",
                **rep["V16"],
            },
            {
                "key": "V17",
                "name": "V17 (min 7s)",
                **rep["V17"],
            },
        ],
    }


def _assert_no_secrets(text: str, label: str) -> None:
    upper = text.upper()
    for pat in SECRET_SUBSTRINGS:
        if pat in upper:
            raise ValueError(f"Secret pattern {pat!r} detected in export artifact {label}")


def _rows_to_csv(columns: list[str], rows: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    for r in rows:
        writer.writerow(r)
    return buf.getvalue()


def export_zip(db_path: str, zip_path: str) -> str:
    """Export Trenches_V16_V17_results.zip with UTC ms timestamps, full mints, and zero secrets."""
    rep = build_report(db_path=db_path)
    con = _connect_ro(db_path)
    try:
        candidates = [dict(r) for r in con.execute("SELECT * FROM candidates ORDER BY detected_ts_ms ASC").fetchall()]
        swaps = [dict(r) for r in con.execute("SELECT * FROM swaps ORDER BY block_time_ms ASC, id ASC").fetchall()]
        quotes = [dict(r) for r in con.execute("SELECT * FROM quotes ORDER BY ts_ms ASC, id ASC").fetchall()]
        signals = [dict(r) for r in con.execute("SELECT * FROM signals ORDER BY signal_ts_ms ASC, id ASC").fetchall()]
        positions = [dict(r) for r in con.execute("SELECT * FROM positions ORDER BY signal_ts_ms ASC").fetchall()]
        failed = [dict(r) for r in con.execute("SELECT * FROM failed_attempts ORDER BY ts_ms ASC, id ASC").fetchall()]
    finally:
        con.close()

    cand_rows = [
        {
            "mint": c["mint"],
            "symbol": c["symbol"],
            "name": c["name"],
            "launch_pool": c["launch_pool"],
            "creator": c["creator"],
            "detected_utc": C.utc_ms_iso(c["detected_ts_ms"]),
            "actual_launch_utc": C.utc_ms_iso(c["actual_launch_ts_ms"]),
            "first_swap_utc": C.utc_ms_iso(c["first_swap_ts_ms"]),
            "buyer_id_source": c["buyer_id_source"],
            "status": c["status"],
            "v16_decision": c["v16_decision"],
            "v16_reason": c["v16_reason"],
            "v17_decision": c["v17_decision"],
            "v17_reason": c["v17_reason"],
            "safeguard_block": c["safeguard_block"],
            "largest_non_pool_holder_pct": c["largest_non_pool_holder_pct"],
            "dev_share_pct": c["dev_share_pct"],
            "liquidity_usd": c["liquidity_usd"],
            "market_cap_usd": c["market_cap_usd"],
            "migrated": c["migrated"],
        }
        for c in candidates
    ]

    swap_rows = [
        {
            "mint": s["mint"],
            "pool_address": s["pool_address"],
            "tx_id": s["tx_id"],
            "swap_index": s["swap_index"],
            "block_time_utc": C.utc_ms_iso(s["block_time_ms"]),
            "received_utc": C.utc_ms_iso(s["received_ts_ms"]),
            "side": s["side"],
            "buyer_id": s["buyer_id"],
            "buyer_id_source": s["buyer_id_source"],
            "base_amount": s["base_amount"],
            "quote_amount": s["quote_amount"],
            "price_sol": s["price_sol"],
            "venue": s["venue"],
        }
        for s in swaps
    ]

    quote_rows = [
        {
            "strategy": q["strategy"],
            "mint": q["mint"],
            "side": q["side"],
            "ts_utc": C.utc_ms_iso(q["ts_ms"]),
            "source": q["source"],
            "sol_usd": q["sol_usd"],
            "amount_in": q["amount_in"],
            "amount_out": q["amount_out"],
            "protocol_fee_sol": q["protocol_fee_sol"],
            "tx_fee_sol": q["tx_fee_sol"],
            "total_usd": q["total_usd"],
            "price_impact_pct": q["price_impact_pct"],
            "slippage_bps": q["slippage_bps"],
            "valid": q["valid"],
            "error": q["error"],
        }
        for q in quotes
    ]

    signal_rows = [
        {
            "strategy": s["strategy"],
            "mint": s["mint"],
            "symbol": s["symbol"],
            "signal_second": s["signal_second"],
            "signal_utc": C.utc_ms_iso(s["signal_ts_ms"]),
            "unique_buyers": s["unique_buyers"],
            "med_e4": s["med_e4"],
            "med_e3": s["med_e3"],
            "med_e2": s["med_e2"],
            "med_e1": s["med_e1"],
            "momentum_ratio": s["momentum_ratio"],
            "buy_eligible_utc": C.utc_ms_iso(s["buy_eligible_ts_ms"]),
            "latency_s": s["latency_s"],
            "latency_source": s["latency_source"],
        }
        for s in signals
    ]

    fill_rows = []
    fees_latency_rows = []
    exit_reason_rows = []
    unresolved_rows = []
    for p in positions:
        fill_rows.append({
            "strategy": p["strategy"],
            "mint": p["mint"],
            "symbol": p["symbol"],
            "status": p["status"],
            "signal_second": p["signal_second"],
            "signal_utc": C.utc_ms_iso(p["signal_ts_ms"]),
            "buy_fill_utc": C.utc_ms_iso(p["fill_ts_ms"]),
            "entry_quote_source": p["entry_quote_source"],
            "entry_cost_usd": p["entry_cost_usd"],
            "tokens_held": p["tokens_held"],
            "exit_trigger_utc": C.utc_ms_iso(p["exit_trigger_ts_ms"]),
            "exit_trigger_ret_pct": p["exit_trigger_ret_pct"],
            "exit_fill_utc": C.utc_ms_iso(p["exit_fill_ts_ms"]),
            "exit_quote_source": p["exit_quote_source"],
            "exit_proceeds_usd": p["exit_proceeds_usd"],
            "realized_net_pnl_usd": p["realized_net_pnl_usd"],
            "realized_net_ret_pct": p["realized_net_ret_pct"],
            "exit_reason": p["exit_reason"],
        })
        fees_latency_rows.append({
            "strategy": p["strategy"],
            "mint": p["mint"],
            "latency_s": p["latency_s"],
            "latency_source": p["latency_source"],
            "entry_protocol_fee_sol": p["entry_protocol_fee_sol"],
            "entry_tx_fee_sol": p["entry_tx_fee_sol"],
            "entry_price_impact_pct": p["entry_price_impact_pct"],
            "exit_protocol_fee_sol": p["exit_protocol_fee_sol"],
            "exit_tx_fee_sol": p["exit_tx_fee_sol"],
            "exit_price_impact_pct": p["exit_price_impact_pct"],
            "total_fees_usd": p["total_fees_usd"],
        })
        exit_reason_rows.append({
            "strategy": p["strategy"],
            "mint": p["mint"],
            "status": p["status"],
            "exit_reason": p["exit_reason"],
            "active_stop_pct": p["active_stop_pct"],
            "peak_net_ret_pct": p["peak_net_ret_pct"],
            "exit_trigger_ret_pct": p["exit_trigger_ret_pct"],
            "realized_net_ret_pct": p["realized_net_ret_pct"],
        })
        if p["status"] in ("open", "pending_buy", "pending_exit", "unsellable"):
            unresolved_rows.append({
                "strategy": p["strategy"],
                "mint": p["mint"],
                "symbol": p["symbol"],
                "status": p["status"],
                "signal_utc": C.utc_ms_iso(p["signal_ts_ms"]),
                "buy_fill_utc": C.utc_ms_iso(p["fill_ts_ms"]),
                "entry_cost_usd": p["entry_cost_usd"],
                "last_net_ret_pct": p["last_net_ret_pct"],
                "exit_reason": p["exit_reason"],
                "sell_fail_count": p["sell_fail_count"],
                "missing_quote_ticks": p["missing_quote_ticks"],
            })

    failed_rows = [
        {
            "strategy": f["strategy"],
            "mint": f["mint"],
            "side": f["side"],
            "ts_utc": C.utc_ms_iso(f["ts_ms"]),
            "source": f["source"],
            "error": f["error"],
        }
        for f in failed
    ]

    artifacts: dict[str, str] = {
        "config.json": json.dumps(rep.get("config") or {}, indent=2, sort_keys=True),
        "summary.json": json.dumps(rep, indent=2, sort_keys=True),
        "candidate_decisions.csv": _rows_to_csv(
            [
                "mint", "symbol", "name", "launch_pool", "creator", "detected_utc",
                "actual_launch_utc", "first_swap_utc", "buyer_id_source", "status",
                "v16_decision", "v16_reason", "v17_decision", "v17_reason",
                "safeguard_block", "largest_non_pool_holder_pct", "dev_share_pct",
                "liquidity_usd", "market_cap_usd", "migrated",
            ],
            cand_rows,
        ),
        "swaps.csv": _rows_to_csv(
            [
                "mint", "pool_address", "tx_id", "swap_index", "block_time_utc",
                "received_utc", "side", "buyer_id", "buyer_id_source",
                "base_amount", "quote_amount", "price_sol", "venue",
            ],
            swap_rows,
        ),
        "quotes.csv": _rows_to_csv(
            [
                "strategy", "mint", "side", "ts_utc", "source", "sol_usd",
                "amount_in", "amount_out", "protocol_fee_sol", "tx_fee_sol",
                "total_usd", "price_impact_pct", "slippage_bps", "valid", "error",
            ],
            quote_rows,
        ),
        "signals.csv": _rows_to_csv(
            [
                "strategy", "mint", "symbol", "signal_second", "signal_utc",
                "unique_buyers", "med_e4", "med_e3", "med_e2", "med_e1",
                "momentum_ratio", "buy_eligible_utc", "latency_s", "latency_source",
            ],
            signal_rows,
        ),
        "simulated_fills.csv": _rows_to_csv(
            [
                "strategy", "mint", "symbol", "status", "signal_second", "signal_utc",
                "buy_fill_utc", "entry_quote_source", "entry_cost_usd", "tokens_held",
                "exit_trigger_utc", "exit_trigger_ret_pct", "exit_fill_utc",
                "exit_quote_source", "exit_proceeds_usd", "realized_net_pnl_usd",
                "realized_net_ret_pct", "exit_reason",
            ],
            fill_rows,
        ),
        "fees_latency.csv": _rows_to_csv(
            [
                "strategy", "mint", "latency_s", "latency_source",
                "entry_protocol_fee_sol", "entry_tx_fee_sol", "entry_price_impact_pct",
                "exit_protocol_fee_sol", "exit_tx_fee_sol", "exit_price_impact_pct",
                "total_fees_usd",
            ],
            fees_latency_rows,
        ),
        "failed_attempts.csv": _rows_to_csv(
            ["strategy", "mint", "side", "ts_utc", "source", "error"],
            failed_rows,
        ),
        "exit_reasons.csv": _rows_to_csv(
            [
                "strategy", "mint", "status", "exit_reason", "active_stop_pct",
                "peak_net_ret_pct", "exit_trigger_ret_pct", "realized_net_ret_pct",
            ],
            exit_reason_rows,
        ),
        "unresolved_positions.csv": _rows_to_csv(
            [
                "strategy", "mint", "symbol", "status", "signal_utc", "buy_fill_utc",
                "entry_cost_usd", "last_net_ret_pct", "exit_reason",
                "sell_fail_count", "missing_quote_ticks",
            ],
            unresolved_rows,
        ),
    }

    os.makedirs(os.path.dirname(os.path.abspath(zip_path)), exist_ok=True)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for fname, content in artifacts.items():
            _assert_no_secrets(content, fname)
            zf.writestr(fname, content)
    return zip_path


def format_report(rep: dict[str, Any]) -> str:
    cfg = rep.get("config") or {}
    lines = [
        f"=== TRENCHES V16 & V17 PAPER REPORT ({rep['generatedAtUtc']}) ===",
        f"Paper only: true | Ticket: ${C.TICKET_USD:.2f} | Latency: {cfg.get('latency_s', C.DEFAULT_LATENCY_S)}s ({cfg.get('latency_source', C.DEFAULT_LATENCY_SOURCE)}) | Buyer ID: {cfg.get('buyer_id_source', 'pumpfun_v3_trader_address')}",
        f"Scanned launches: {rep['scannedLaunches']} | Shared mints: {rep['sharedMints']} | V16-only entries: {rep['v16OnlyMints']} | V17-only entries: {rep['v17OnlyMints']}",
        "",
    ]
    for key in ("V16", "V17"):
        s = rep[key]
        lines.extend([
            f"--- {key} (min entry {s['minEntryS']}s | review progress {s['completedTrades']}/{s['reviewTarget']}) ---",
            f"  Signals: {s['signals']} | Fills: {s['fills']} | Buy failed: {s['buyFailed']} | Completed: {s['completedTrades']}",
            f"  Open: {s['openPositions']} | Pending buy: {s['pendingBuyPositions']} | Pending exit: {s['pendingExitPositions']} | Unsellable: {s['unsellablePositions']}",
            f"  Win rate: {s['winRatePct']:.2f}% ({s['wins']}/{s['completedTrades']}) | Net P&L: ${s['netPnlUsd']:+.2f} | Avg/trade: ${s['avgNetProfitUsd']:+.2f}",
            f"  Today (since 8 AM CT): {s['today']['trades']} trades, ${s['today']['netUsd']:+.2f} net ({s['today']['winRatePct']:.1f}% WR)",
            f"  Fees: ${s['totalFeesUsd']:.2f} | Max DD: ${s['maxDrawdownUsd']:.2f} | P&L ex-biggest winner: ${s['pnlExBiggestWinnerUsd']:+.2f}",
            f"  Unresolved exposure: ${s['unresolvedExposureUsd']:.2f} | Unsellable-at-zero P&L: ${s['unsellableAtZeroPnlUsd']:+.2f}",
            f"  Rejections: {json.dumps(s['rejectionReasons'], sort_keys=True)}",
            "",
        ])
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description="Trenches V16 & V17 paper report and zip exporter")
    ap.add_argument("--db", default=DB_PATH, help="Path to trenches_v16_v17.db")
    ap.add_argument("--export", default="", help="Path to export Trenches_V16_V17_results.zip")
    ap.add_argument("--json", action="store_true", help="Print raw JSON report")
    args = ap.parse_args()

    rep = build_report(db_path=args.db)
    if args.json:
        print(json.dumps(rep, indent=2, sort_keys=True))
    else:
        print(format_report(rep))

    if args.export:
        out = export_zip(args.db, args.export)
        print(f"Exported zip: {out}")


if __name__ == "__main__":
    main()
