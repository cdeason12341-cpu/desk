"""Separate historical replay module for Trenches V16 and V17 (Section 4).

Strictly separate from forward paper results. Uses the exact historical formula:
    dollar_pnl = $25 * (0.97 * exit_median / entry_median - 1)
    net_ret_pct = (0.97 * exit_median / entry_median - 1) * 100

Provides both:
  1. Strict replay: marks trades with missing exit observations (gaps) as unresolved.
  2. Isolated-gap sensitivity run: allows isolated missing exit observations without
     inventing prices.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from trenches_v16_v17_core import (
    BREAKEVEN_STOP_PCT,
    BREAKEVEN_TRIGGER_PCT,
    INITIAL_STOP_PCT,
    MAX_ENTRY_S,
    MAX_HOLD_S,
    STRATEGIES,
    TAKE_PROFIT_PCT,
    TICKET_USD,
    TRAIL_STOP_PCT,
    TRAIL_TRIGGER_PCT,
    LaunchStreamState,
    StrategyConfig,
    SwapEvent,
)

HISTORICAL_HAIR_CUT_MULT = 0.97  # 3% round-trip retrospective haircut from Section 4


@dataclass(frozen=True)
class ReplayTrade:
    strategy: str
    mint: str
    mode: str                    # "strict" or "isolated_gaps"
    status: str                  # "resolved" | "unresolved" | "no_signal"
    entry_second: int | None = None
    entry_median: float | None = None
    exit_second: int | None = None
    exit_median: float | None = None
    exit_reason: str | None = None
    net_ret_pct: float | None = None
    pnl_usd: float | None = None
    gap_seconds: tuple[int, ...] = ()


def historical_net_return_pct(entry_median: float, exit_median: float) -> float:
    return ((HISTORICAL_HAIR_CUT_MULT * (exit_median / entry_median)) - 1.0) * 100.0


def historical_pnl_usd(entry_median: float, exit_median: float, ticket_usd: float = TICKET_USD) -> float:
    return ticket_usd * ((HISTORICAL_HAIR_CUT_MULT * (exit_median / entry_median)) - 1.0)


def replay_coin(
    mint: str,
    swaps: Iterable[SwapEvent],
    cfg: StrategyConfig,
    allow_isolated_gaps: bool = False,
) -> ReplayTrade:
    """Replay a single coin historically for one strategy (V16 or V17)."""
    mode = "isolated_gaps" if allow_isolated_gaps else "strict"
    stream = LaunchStreamState(mint=mint)
    ordered = sorted(swaps, key=lambda s: (s.block_time_ms, s.swap_index, s.tx_id))
    for sw in ordered:
        stream.ingest_swap(sw)

    if stream.first_swap_ts_ms is None:
        return ReplayTrade(cfg.name, mint, mode, "no_signal", exit_reason="no_swaps")

    # Find first qualifying signal in [min_entry_s, 60]
    entry_sec: int | None = None
    for e in range(cfg.min_entry_s, cfg.max_entry_s + 1):
        ev = stream.evaluate_entry(e, cfg)
        if ev.qualified:
            entry_sec = e
            break

    if entry_sec is None:
        return ReplayTrade(cfg.name, mint, mode, "no_signal", exit_reason="no_qualifying_signal")

    entry_med = stream.bucket_median(entry_sec)
    if entry_med is None or entry_med <= 0:
        return ReplayTrade(
            cfg.name, mint, mode, "unresolved",
            entry_second=entry_sec, exit_reason="missing_entry_second_median",
        )

    active_stop = cfg.initial_stop_pct
    max_exit_sec = entry_sec + int(cfg.max_hold_s)
    gaps: list[int] = []
    consecutive_gaps = 0

    for t in range(entry_sec + 1, max_exit_sec + 1):
        med_t = stream.bucket_median(t)
        if med_t is None or med_t <= 0:
            gaps.append(t)
            consecutive_gaps += 1
            if not allow_isolated_gaps:
                return ReplayTrade(
                    cfg.name, mint, mode, "unresolved",
                    entry_second=entry_sec, entry_median=entry_med,
                    exit_reason="missing_exit_observation_gap",
                    gap_seconds=tuple(gaps),
                )
            # Isolated gaps only: 2+ consecutive missing seconds or missing timeout second remain unresolved
            if consecutive_gaps >= 2 or t == max_exit_sec:
                return ReplayTrade(
                    cfg.name, mint, mode, "unresolved",
                    entry_second=entry_sec, entry_median=entry_med,
                    exit_reason="multi_gap_or_missing_timeout",
                    gap_seconds=tuple(gaps),
                )
            continue

        consecutive_gaps = 0
        ret_pct = historical_net_return_pct(entry_med, med_t)
        if ret_pct >= cfg.trail_trigger_pct:
            active_stop = max(active_stop, cfg.trail_stop_pct)
        elif ret_pct >= cfg.breakeven_trigger_pct:
            active_stop = max(active_stop, cfg.breakeven_stop_pct)

        reason: str | None = None
        if ret_pct >= cfg.take_profit_pct:
            reason = "take_profit_40"
        elif ret_pct <= active_stop:
            if active_stop >= cfg.trail_stop_pct:
                reason = "protected_stop_10"
            elif active_stop >= cfg.breakeven_stop_pct:
                reason = "protected_stop_0"
            else:
                reason = "stop_loss_8"
        elif t >= max_exit_sec:
            reason = "timeout_30s"

        if reason is not None:
            pnl = historical_pnl_usd(entry_med, med_t, cfg.ticket_usd)
            return ReplayTrade(
                strategy=cfg.name,
                mint=mint,
                mode=mode,
                status="resolved",
                entry_second=entry_sec,
                entry_median=entry_med,
                exit_second=t,
                exit_median=med_t,
                exit_reason=reason,
                net_ret_pct=ret_pct,
                pnl_usd=pnl,
                gap_seconds=tuple(gaps),
            )

    return ReplayTrade(
        cfg.name, mint, mode, "unresolved",
        entry_second=entry_sec, entry_median=entry_med,
        exit_reason="no_exit_reached",
        gap_seconds=tuple(gaps),
    )


def run_historical_comparison(
    coins_swaps: dict[str, Iterable[SwapEvent]],
) -> dict[str, dict[str, dict[str, object]]]:
    """Run strict and isolated-gap historical replays for V16 and V17 separately."""
    out: dict[str, dict[str, dict[str, object]]] = {}
    for strat_name, min_s in STRATEGIES.items():
        cfg = StrategyConfig(name=strat_name, min_entry_s=min_s)
        out[strat_name] = {}
        for allow_gaps in (False, True):
            mode = "isolated_gaps" if allow_gaps else "strict"
            trades = [
                replay_coin(mint, swaps, cfg, allow_isolated_gaps=allow_gaps)
                for mint, swaps in coins_swaps.items()
            ]
            resolved = [t for t in trades if t.status == "resolved"]
            unresolved = [t for t in trades if t.status == "unresolved"]
            out[strat_name][mode] = {
                "trades": trades,
                "resolved_count": len(resolved),
                "unresolved_count": len(unresolved),
                "resolved_pnl_usd": round(sum(t.pnl_usd or 0.0 for t in resolved), 4),
                "wins": sum(1 for t in resolved if (t.pnl_usd or 0.0) > 0),
            }
    return out
