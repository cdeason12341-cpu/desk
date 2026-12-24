"""Pure testable logic for D220 desk-trench-paper (GMGN Trenches New Creations 15s-profit paper test).

PAPER ONLY. Zero orders, zero wallet access, zero network calls in this module.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import struct
from typing import Any

# Strategy constants
PUMP_FEE_RATE = 0.01              # 1.0% Pump.fun bonding-curve fee per side
BASE_FEE_SOL = 0.000005           # 5,000 lamports base signature fee
PRIO_FEE_SOL = 0.000100           # 100,000 lamports priority fee estimate
TX_FEE_SOL = BASE_FEE_SOL + PRIO_FEE_SOL  # 0.000105 SOL per tx
TRADE_SIZE_USD = 10.0
START_BANKROLL_USD = 1000.0
TOP_HOLDER_MAX_PCT = 60.0
PROFIT_STREAK_S = 15.0
ENTRY_LATENCY_S = 2.0
EXIT_LATENCY_S = 1.0
DEFAULT_TOTAL_SUPPLY = 1_000_000_000.0


@dataclass(frozen=True)
class BondingCurveState:
    v_sol: float
    v_tokens: float
    r_sol: float = 0.0
    r_tokens: float = 0.0
    total_supply: float = DEFAULT_TOTAL_SUPPLY
    complete: bool = False
    ts: float = 0.0


def decode_bonding_curve_account(raw: bytes, ts: float = 0.0) -> BondingCurveState | None:
    """Decode Pump.fun BondingCurve account data (8-byte disc + 5x u64 + 1-byte bool complete)."""
    if not raw or len(raw) < 49:
        return None
    v_tok_raw, v_sol_raw, r_tok_raw, r_sol_raw, tsup_raw, complete = struct.unpack_from("<5Q?", raw, 8)
    v_tokens = v_tok_raw / 1e6
    v_sol = v_sol_raw / 1e9
    r_tokens = r_tok_raw / 1e6
    r_sol = r_sol_raw / 1e9
    total_supply = tsup_raw / 1e6 if tsup_raw > 0 else DEFAULT_TOTAL_SUPPLY
    if v_sol <= 0 or v_tokens <= 0:
        return None
    return BondingCurveState(
        v_sol=v_sol,
        v_tokens=v_tokens,
        r_sol=r_sol,
        r_tokens=r_tokens,
        total_supply=total_supply,
        complete=bool(complete),
        ts=ts,
    )


@dataclass(frozen=True)
class BuyFill:
    sol_in: float
    sol_eff: float
    tokens_out: float
    sol_in_total: float
    pump_fee_sol: float
    tx_fee_sol: float
    eff_price_sol: float


@dataclass(frozen=True)
class SellQuote:
    sol_gross: float
    sol_net: float
    pump_fee_sol: float
    tx_fee_sol: float


@dataclass(frozen=True)
class MarkToMarket:
    sol_gross: float
    sol_net: float
    gross_pnl_sol: float
    net_pnl_sol: float
    gross_pnl_usd: float
    net_pnl_usd: float
    net_pnl_pct: float
    fees_usd: float
    exit_pump_fee_sol: float
    exit_tx_fee_sol: float


def simulate_buy(
    v_sol: float,
    v_tokens: float,
    sol_in: float,
    tx_fee_sol: float = TX_FEE_SOL,
    fee_rate: float = PUMP_FEE_RATE,
) -> BuyFill:
    """Exact Pump.fun constant-product buy fill with 1% protocol fee + tx fee."""
    if v_sol <= 0 or v_tokens <= 0 or sol_in <= 0:
        raise ValueError("v_sol, v_tokens, and sol_in must be positive")
    pump_fee_sol = sol_in * fee_rate
    sol_eff = sol_in * (1.0 - fee_rate)
    tokens_out = v_tokens - (v_sol * v_tokens) / (v_sol + sol_eff)
    sol_in_total = sol_in + tx_fee_sol
    eff_price_sol = sol_in_total / tokens_out if tokens_out > 0 else 0.0
    return BuyFill(
        sol_in=sol_in,
        sol_eff=sol_eff,
        tokens_out=tokens_out,
        sol_in_total=sol_in_total,
        pump_fee_sol=pump_fee_sol,
        tx_fee_sol=tx_fee_sol,
        eff_price_sol=eff_price_sol,
    )


def simulate_sell(
    v_sol: float,
    v_tokens: float,
    tokens_held: float,
    tx_fee_sol: float = TX_FEE_SOL,
    fee_rate: float = PUMP_FEE_RATE,
) -> SellQuote:
    """Exact Pump.fun constant-product sell proceeds net of 1% protocol fee + tx fee."""
    if v_sol <= 0 or v_tokens <= 0 or tokens_held <= 0:
        return SellQuote(sol_gross=0.0, sol_net=0.0, pump_fee_sol=0.0, tx_fee_sol=tx_fee_sol)
    sol_gross = v_sol - (v_sol * v_tokens) / (v_tokens + tokens_held)
    pump_fee_sol = sol_gross * fee_rate
    sol_net = max(0.0, sol_gross * (1.0 - fee_rate) - tx_fee_sol)
    return SellQuote(
        sol_gross=sol_gross,
        sol_net=sol_net,
        pump_fee_sol=pump_fee_sol,
        tx_fee_sol=tx_fee_sol,
    )


def mark_to_market(
    entry_sol_in: float,
    entry_sol_in_total: float,
    entry_pump_fee_sol: float,
    entry_tx_fee_sol: float,
    tokens_held: float,
    v_sol: float,
    v_tokens: float,
    sol_usd: float,
    tx_fee_sol: float = TX_FEE_SOL,
    fee_rate: float = PUMP_FEE_RATE,
) -> MarkToMarket:
    """Mark an open bonding-curve position to market in SOL and USD."""
    sq = simulate_sell(v_sol, v_tokens, tokens_held, tx_fee_sol=tx_fee_sol, fee_rate=fee_rate)
    gross_pnl_sol = sq.sol_gross - entry_sol_in
    net_pnl_sol = sq.sol_net - entry_sol_in_total
    gross_pnl_usd = gross_pnl_sol * sol_usd
    net_pnl_usd = net_pnl_sol * sol_usd
    net_pnl_pct = (net_pnl_sol / entry_sol_in_total) * 100.0 if entry_sol_in_total > 0 else 0.0
    total_fees_sol = entry_pump_fee_sol + entry_tx_fee_sol + sq.pump_fee_sol + sq.tx_fee_sol
    fees_usd = total_fees_sol * sol_usd
    return MarkToMarket(
        sol_gross=sq.sol_gross,
        sol_net=sq.sol_net,
        gross_pnl_sol=gross_pnl_sol,
        net_pnl_sol=net_pnl_sol,
        gross_pnl_usd=gross_pnl_usd,
        net_pnl_usd=net_pnl_usd,
        net_pnl_pct=net_pnl_pct,
        fees_usd=fees_usd,
        exit_pump_fee_sol=sq.pump_fee_sol,
        exit_tx_fee_sol=sq.tx_fee_sol,
    )


@dataclass(frozen=True)
class TopHolderResult:
    passed: bool
    top_holder_pct: float | None
    top_holder_owner: str | None
    bc_excluded: bool
    n_holders: int
    skip_reason: str | None = None


def evaluate_top_holder(
    holders: list[dict[str, Any]],
    bonding_curve_key: str,
    total_supply: float | None = None,
    max_pct: float = TOP_HOLDER_MAX_PCT,
) -> TopHolderResult:
    """Evaluate whether the top non-bonding-curve wallet holds < max_pct of total supply.

    Each holder dict should have 'owner' (wallet/PDA pubkey) and either 'pct' (0..100)
    or 'ui_amount' (token units, requiring total_supply > 0).
    Only accounts whose owner == bonding_curve_key are excluded; normal wallets are never excluded.
    """
    if not bonding_curve_key:
        return TopHolderResult(
            passed=False,
            top_holder_pct=None,
            top_holder_owner=None,
            bc_excluded=False,
            n_holders=len(holders or []),
            skip_reason="missing_bonding_curve",
        )
    if not holders:
        return TopHolderResult(
            passed=False,
            top_holder_pct=None,
            top_holder_owner=None,
            bc_excluded=False,
            n_holders=0,
            skip_reason="holder_check_empty",
        )

    bc_excluded = False
    owner_pcts: dict[str, float] = {}
    for idx, h in enumerate(holders):
        owner = h.get("owner")
        if owner == bonding_curve_key:
            bc_excluded = True
            continue
        pct = h.get("pct")
        if pct is None:
            ui_amt = h.get("ui_amount")
            if ui_amt is None or not total_supply or total_supply <= 0:
                continue
            pct = (float(ui_amt) / float(total_supply)) * 100.0
        else:
            pct = float(pct)
        key = owner if owner else (h.get("address") or f"unknown_{idx}")
        owner_pcts[key] = owner_pcts.get(key, 0.0) + pct

    if not owner_pcts:
        if bc_excluded:
            return TopHolderResult(
                passed=True,
                top_holder_pct=0.0,
                top_holder_owner=None,
                bc_excluded=True,
                n_holders=len(holders),
                skip_reason=None,
            )
        return TopHolderResult(
            passed=False,
            top_holder_pct=None,
            top_holder_owner=None,
            bc_excluded=False,
            n_holders=len(holders),
            skip_reason="holder_parse_failed",
        )

    top_owner, top_pct = max(owner_pcts.items(), key=lambda kv: kv[1])
    passed = top_pct < max_pct
    return TopHolderResult(
        passed=passed,
        top_holder_pct=top_pct,
        top_holder_owner=top_owner,
        bc_excluded=bc_excluded,
        n_holders=len(holders),
        skip_reason=None if passed else "top_holder_gte_60",
    )


@dataclass(frozen=True)
class RuleConfig:
    name: str
    profit_streak_s: float = PROFIT_STREAK_S
    stop_loss_pct: float = -30.0
    max_hold_s: float = 120.0
    exit_latency_s: float = EXIT_LATENCY_S

    @property
    def stop_loss_reason(self) -> str:
        return f"stop_loss_{int(round(abs(self.stop_loss_pct)))}"

    @property
    def timeout_reason(self) -> str:
        mins = int(round(self.max_hold_s / 60.0))
        return f"timeout_{mins}m"


PRIMARY_RULE = RuleConfig(
    name="primary",
    profit_streak_s=PROFIT_STREAK_S,
    stop_loss_pct=-30.0,
    max_hold_s=120.0,
    exit_latency_s=EXIT_LATENCY_S,
)

SHADOW_RULE = RuleConfig(
    name="shadow",
    profit_streak_s=PROFIT_STREAK_S,
    stop_loss_pct=-50.0,
    max_hold_s=300.0,
    exit_latency_s=EXIT_LATENCY_S,
)


@dataclass
class RuleState:
    rule: RuleConfig
    status: str = "open"  # open | pending_exit | closed
    profit_streak_start: float | None = None
    max_profit_streak_s: float = 0.0
    peak_net_pnl_pct: float = -1e9
    trough_net_pnl_pct: float = 1e9
    n_ticks: int = 0
    trigger_ts: float | None = None
    trigger_reason: str | None = None
    exit_ts: float | None = None
    exit_reason: str | None = None
    exit_sol_usd: float | None = None
    exit_v_sol: float | None = None
    exit_v_tokens: float | None = None
    exit_sol_gross: float | None = None
    exit_sol_net: float | None = None
    exit_pump_fee_sol: float | None = None
    exit_tx_fee_sol: float | None = None
    gross_pnl_usd: float | None = None
    net_pnl_usd: float | None = None
    fees_usd: float | None = None
    net_pnl_pct: float | None = None


def _finalize_exit(
    state: RuleState,
    entry_sol_in: float,
    entry_sol_in_total: float,
    entry_pump_fee_sol: float,
    entry_tx_fee_sol: float,
    tokens_held: float,
    curve: BondingCurveState,
    sol_usd: float,
    now: float,
    reason: str,
) -> None:
    mtm = mark_to_market(
        entry_sol_in=entry_sol_in,
        entry_sol_in_total=entry_sol_in_total,
        entry_pump_fee_sol=entry_pump_fee_sol,
        entry_tx_fee_sol=entry_tx_fee_sol,
        tokens_held=tokens_held,
        v_sol=curve.v_sol,
        v_tokens=curve.v_tokens,
        sol_usd=sol_usd,
    )
    state.status = "closed"
    state.exit_ts = now
    state.exit_reason = reason
    state.exit_sol_usd = sol_usd
    state.exit_v_sol = curve.v_sol
    state.exit_v_tokens = curve.v_tokens
    state.exit_sol_gross = mtm.sol_gross
    state.exit_sol_net = mtm.sol_net
    state.exit_pump_fee_sol = mtm.exit_pump_fee_sol
    state.exit_tx_fee_sol = mtm.exit_tx_fee_sol
    state.gross_pnl_usd = mtm.gross_pnl_usd
    state.net_pnl_usd = mtm.net_pnl_usd
    state.fees_usd = mtm.fees_usd
    state.net_pnl_pct = mtm.net_pnl_pct
    if mtm.net_pnl_pct > state.peak_net_pnl_pct:
        state.peak_net_pnl_pct = mtm.net_pnl_pct
    if mtm.net_pnl_pct < state.trough_net_pnl_pct:
        state.trough_net_pnl_pct = mtm.net_pnl_pct


def step_rule(
    state: RuleState,
    entry_ts: float,
    entry_sol_in: float,
    entry_sol_in_total: float,
    entry_pump_fee_sol: float,
    entry_tx_fee_sol: float,
    tokens_held: float,
    curve: BondingCurveState,
    sol_usd: float,
    now: float,
) -> bool:
    """Advance one rule state machine by one tick. Returns True if the rule just closed."""
    if state.status == "closed":
        return False

    state.n_ticks += 1

    if state.status == "pending_exit":
        assert state.trigger_ts is not None and state.trigger_reason is not None
        if curve.complete or (now - state.trigger_ts >= state.rule.exit_latency_s):
            _finalize_exit(
                state,
                entry_sol_in,
                entry_sol_in_total,
                entry_pump_fee_sol,
                entry_tx_fee_sol,
                tokens_held,
                curve,
                sol_usd,
                now,
                state.trigger_reason,
            )
            return True
        return False

    # Open state: check migration first (curve graduated & locked)
    if curve.complete:
        state.trigger_ts = now
        state.trigger_reason = "migrated"
        _finalize_exit(
            state,
            entry_sol_in,
            entry_sol_in_total,
            entry_pump_fee_sol,
            entry_tx_fee_sol,
            tokens_held,
            curve,
            sol_usd,
            now,
            "migrated",
        )
        return True

    mtm = mark_to_market(
        entry_sol_in=entry_sol_in,
        entry_sol_in_total=entry_sol_in_total,
        entry_pump_fee_sol=entry_pump_fee_sol,
        entry_tx_fee_sol=entry_tx_fee_sol,
        tokens_held=tokens_held,
        v_sol=curve.v_sol,
        v_tokens=curve.v_tokens,
        sol_usd=sol_usd,
    )
    if mtm.net_pnl_pct > state.peak_net_pnl_pct:
        state.peak_net_pnl_pct = mtm.net_pnl_pct
    if mtm.net_pnl_pct < state.trough_net_pnl_pct:
        state.trough_net_pnl_pct = mtm.net_pnl_pct

    # 1. Continuous net-profit streak > 15.0s
    if mtm.net_pnl_usd > 0.0:
        if state.profit_streak_start is None:
            state.profit_streak_start = now
        streak = now - state.profit_streak_start
        if streak > state.max_profit_streak_s:
            state.max_profit_streak_s = streak
        if streak > state.rule.profit_streak_s:
            state.status = "pending_exit"
            state.trigger_ts = now
            state.trigger_reason = "profit_15s"
            return False
    else:
        state.profit_streak_start = None

    # 2. Net stop-loss
    if mtm.net_pnl_pct <= state.rule.stop_loss_pct:
        state.status = "pending_exit"
        state.trigger_ts = now
        state.trigger_reason = state.rule.stop_loss_reason
        return False

    # 3. Max hold timeout
    if (now - entry_ts) >= state.rule.max_hold_s:
        state.status = "pending_exit"
        state.trigger_ts = now
        state.trigger_reason = state.rule.timeout_reason
        return False

    return False


@dataclass
class PositionTracker:
    mint: str
    symbol: str
    bonding_curve: str
    entry_ts: float
    entry_delay_s: float
    entry_sol_usd: float
    entry_v_sol: float
    entry_v_tokens: float
    buy_fill: BuyFill
    primary: RuleState = field(default_factory=lambda: RuleState(rule=PRIMARY_RULE))
    shadow: RuleState = field(default_factory=lambda: RuleState(rule=SHADOW_RULE))

    @property
    def all_closed(self) -> bool:
        return self.primary.status == "closed" and self.shadow.status == "closed"

    def step(self, curve: BondingCurveState, sol_usd: float, now: float) -> list[str]:
        """Step both primary and shadow rules; return list of rule names that just closed."""
        closed: list[str] = []
        for st in (self.primary, self.shadow):
            if step_rule(
                state=st,
                entry_ts=self.entry_ts,
                entry_sol_in=self.buy_fill.sol_in,
                entry_sol_in_total=self.buy_fill.sol_in_total,
                entry_pump_fee_sol=self.buy_fill.pump_fee_sol,
                entry_tx_fee_sol=self.buy_fill.tx_fee_sol,
                tokens_held=self.buy_fill.tokens_out,
                curve=curve,
                sol_usd=sol_usd,
                now=now,
            ):
                closed.append(st.rule.name)
        return closed


def compute_drawdown(
    pnl_series: list[float],
    start_bankroll: float = START_BANKROLL_USD,
) -> tuple[float, float]:
    """Return (max_drawdown_usd, max_drawdown_pct) as non-negative numbers."""
    equity = start_bankroll
    peak = start_bankroll
    max_dd_usd = 0.0
    max_dd_pct = 0.0
    for pnl in pnl_series:
        equity += pnl
        if equity > peak:
            peak = equity
        dd_usd = peak - equity
        dd_pct = (dd_usd / peak) * 100.0 if peak > 0 else 0.0
        if dd_usd > max_dd_usd:
            max_dd_usd = dd_usd
        if dd_pct > max_dd_pct:
            max_dd_pct = dd_pct
    return max_dd_usd, max_dd_pct
