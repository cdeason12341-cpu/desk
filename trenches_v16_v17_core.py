"""Pure deterministic engine for Trenches V16 and V17 isolated Solana paper strategies.

PAPER ONLY. Zero real orders, zero transaction signing, zero private-key access,
zero network calls, and zero auto-promotion.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from statistics import median
import struct
from typing import Any

# Protocol & execution constants (included once each; never layered with a flat haircut)
PUMP_FEE_RATE = 0.01              # 1.0% Pump.fun bonding-curve protocol fee per side
BASE_FEE_SOL = 0.000005           # 5,000 lamports base signature fee
PRIO_FEE_SOL = 0.000100           # 100,000 lamports priority fee estimate
TX_FEE_SOL = BASE_FEE_SOL + PRIO_FEE_SOL  # 0.000105 SOL per tx
DEFAULT_TOTAL_SUPPLY = 1_000_000_000.0

TICKET_USD = 25.0
MIN_UNIQUE_BUYERS = 10
MOMENTUM_RATIO = 1.05
MAX_ENTRY_S = 60

INITIAL_STOP_PCT = -8.0
BREAKEVEN_TRIGGER_PCT = 20.0
BREAKEVEN_STOP_PCT = 0.0
TRAIL_TRIGGER_PCT = 30.0
TRAIL_STOP_PCT = 10.0
TAKE_PROFIT_PCT = 40.0
MAX_HOLD_S = 30.0

DEFAULT_LATENCY_S = 1.0
DEFAULT_LATENCY_SOURCE = "assumed_1s"
DEFAULT_UNSELLABLE_TIMEOUT_S = 120.0
DEFAULT_BUY_TIMEOUT_S = 10.0
REVIEW_TRADE_TARGET = 100

STRATEGIES: dict[str, int] = {
    "V16": 5,
    "V17": 7,
}


def utc_ms_iso(ts_ms: int | float | None) -> str | None:
    """Format epoch milliseconds as UTC ISO-8601 with millisecond precision."""
    if ts_ms is None:
        return None
    dt = datetime.fromtimestamp(float(ts_ms) / 1000.0, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


@dataclass(frozen=True)
class StrategyConfig:
    name: str
    min_entry_s: int
    max_entry_s: int = MAX_ENTRY_S
    ticket_usd: float = TICKET_USD
    min_unique_buyers: int = MIN_UNIQUE_BUYERS
    momentum_ratio: float = MOMENTUM_RATIO
    initial_stop_pct: float = INITIAL_STOP_PCT
    breakeven_trigger_pct: float = BREAKEVEN_TRIGGER_PCT
    breakeven_stop_pct: float = BREAKEVEN_STOP_PCT
    trail_trigger_pct: float = TRAIL_TRIGGER_PCT
    trail_stop_pct: float = TRAIL_STOP_PCT
    take_profit_pct: float = TAKE_PROFIT_PCT
    max_hold_s: float = MAX_HOLD_S
    latency_s: float = DEFAULT_LATENCY_S
    latency_source: str = DEFAULT_LATENCY_SOURCE
    buy_timeout_s: float = DEFAULT_BUY_TIMEOUT_S
    unsellable_timeout_s: float = DEFAULT_UNSELLABLE_TIMEOUT_S
    review_trade_target: int = REVIEW_TRADE_TARGET

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "min_entry_s": self.min_entry_s,
            "max_entry_s": self.max_entry_s,
            "ticket_usd": self.ticket_usd,
            "min_unique_buyers": self.min_unique_buyers,
            "momentum_ratio": self.momentum_ratio,
            "initial_stop_pct": self.initial_stop_pct,
            "breakeven_trigger_pct": self.breakeven_trigger_pct,
            "breakeven_stop_pct": self.breakeven_stop_pct,
            "trail_trigger_pct": self.trail_trigger_pct,
            "trail_stop_pct": self.trail_stop_pct,
            "take_profit_pct": self.take_profit_pct,
            "max_hold_s": self.max_hold_s,
            "latency_s": self.latency_s,
            "latency_source": self.latency_source,
            "buy_timeout_s": self.buy_timeout_s,
            "unsellable_timeout_s": self.unsellable_timeout_s,
            "review_trade_target": self.review_trade_target,
            "paper_only": True,
            "auto_promote": False,
        }


def default_strategy_configs(
    latency_s: float = DEFAULT_LATENCY_S,
    latency_source: str = DEFAULT_LATENCY_SOURCE,
) -> dict[str, StrategyConfig]:
    return {
        name: StrategyConfig(
            name=name,
            min_entry_s=min_s,
            latency_s=latency_s,
            latency_source=latency_source,
        )
        for name, min_s in STRATEGIES.items()
    }


@dataclass(frozen=True)
class BondingCurveState:
    v_sol: float
    v_tokens: float
    r_sol: float = 0.0
    r_tokens: float = 0.0
    total_supply: float = DEFAULT_TOTAL_SUPPLY
    complete: bool = False
    ts_ms: int = 0


def decode_bonding_curve_account(raw: bytes, ts_ms: int = 0) -> BondingCurveState | None:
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
        ts_ms=ts_ms,
    )


@dataclass(frozen=True)
class SwapEvent:
    mint: str
    pool_address: str
    tx_id: str
    swap_index: int
    block_time_ms: int
    received_ts_ms: int
    side: str                  # "buy" or "sell"
    buyer_id: str              # trader / fee-payer wallet address
    buyer_id_source: str       # e.g. "pumpfun_v3_trader_address"
    base_amount: float         # tokens
    quote_amount: float        # SOL
    price_sol: float           # SOL per token
    venue: str = "pump"
    is_backfill: bool = False

    @property
    def dedup_key(self) -> tuple[str, int]:
        return (self.tx_id, self.swap_index)


@dataclass(frozen=True)
class BuyQuote:
    ts_ms: int
    source: str                # "pump_curve" or "jupiter_lite"
    sol_usd: float
    sol_in: float
    tokens_out: float
    protocol_fee_sol: float
    tx_fee_sol: float
    total_cost_sol: float
    total_cost_usd: float
    price_impact_pct: float = 0.0
    slippage_bps: int = 0
    valid: bool = True
    error: str | None = None


@dataclass(frozen=True)
class SellQuote:
    ts_ms: int
    source: str                # "pump_curve" or "jupiter_lite"
    sol_usd: float
    tokens_in: float
    sol_gross: float
    protocol_fee_sol: float
    tx_fee_sol: float
    sol_net: float
    net_proceeds_usd: float
    price_impact_pct: float = 0.0
    slippage_bps: int = 0
    valid: bool = True
    error: str | None = None


def quote_buy_pump_curve(
    curve: BondingCurveState,
    ticket_usd: float,
    sol_usd: float,
    ts_ms: int,
    tx_fee_sol: float = TX_FEE_SOL,
    fee_rate: float = PUMP_FEE_RATE,
) -> BuyQuote:
    """Size-specific $25 buy quote on Pump.fun constant-product curve.

    Includes 1% protocol fee + price impact + tx/priority fee once each.
    """
    if curve.complete:
        return BuyQuote(
            ts_ms=ts_ms, source="pump_curve", sol_usd=sol_usd, sol_in=0.0, tokens_out=0.0,
            protocol_fee_sol=0.0, tx_fee_sol=tx_fee_sol, total_cost_sol=0.0, total_cost_usd=0.0,
            valid=False, error="curve_complete_migrated",
        )
    if curve.v_sol <= 0 or curve.v_tokens <= 0 or sol_usd <= 0 or ticket_usd <= 0:
        return BuyQuote(
            ts_ms=ts_ms, source="pump_curve", sol_usd=sol_usd, sol_in=0.0, tokens_out=0.0,
            protocol_fee_sol=0.0, tx_fee_sol=tx_fee_sol, total_cost_sol=0.0, total_cost_usd=0.0,
            valid=False, error="invalid_curve_or_price",
        )
    sol_in = ticket_usd / sol_usd
    protocol_fee_sol = sol_in * fee_rate
    sol_eff = sol_in * (1.0 - fee_rate)
    spot_price = curve.v_sol / curve.v_tokens
    tokens_out = curve.v_tokens - (curve.v_sol * curve.v_tokens) / (curve.v_sol + sol_eff)
    if tokens_out <= 0:
        return BuyQuote(
            ts_ms=ts_ms, source="pump_curve", sol_usd=sol_usd, sol_in=sol_in, tokens_out=0.0,
            protocol_fee_sol=protocol_fee_sol, tx_fee_sol=tx_fee_sol, total_cost_sol=0.0, total_cost_usd=0.0,
            valid=False, error="zero_tokens_out",
        )
    exec_price = sol_eff / tokens_out
    impact_pct = max(0.0, ((exec_price / spot_price) - 1.0) * 100.0) if spot_price > 0 else 0.0
    total_cost_sol = sol_in + tx_fee_sol
    total_cost_usd = total_cost_sol * sol_usd
    return BuyQuote(
        ts_ms=ts_ms,
        source="pump_curve",
        sol_usd=sol_usd,
        sol_in=sol_in,
        tokens_out=tokens_out,
        protocol_fee_sol=protocol_fee_sol,
        tx_fee_sol=tx_fee_sol,
        total_cost_sol=total_cost_sol,
        total_cost_usd=total_cost_usd,
        price_impact_pct=impact_pct,
        slippage_bps=0,
        valid=True,
    )


def quote_sell_pump_curve(
    curve: BondingCurveState,
    tokens_in: float,
    sol_usd: float,
    ts_ms: int,
    tx_fee_sol: float = TX_FEE_SOL,
    fee_rate: float = PUMP_FEE_RATE,
) -> SellQuote:
    """Size-specific full-position sell quote on Pump.fun constant-product curve."""
    if curve.complete:
        return SellQuote(
            ts_ms=ts_ms, source="pump_curve", sol_usd=sol_usd, tokens_in=tokens_in,
            sol_gross=0.0, protocol_fee_sol=0.0, tx_fee_sol=tx_fee_sol,
            sol_net=0.0, net_proceeds_usd=0.0, valid=False, error="curve_complete_migrated",
        )
    if curve.v_sol <= 0 or curve.v_tokens <= 0 or sol_usd <= 0 or tokens_in <= 0:
        return SellQuote(
            ts_ms=ts_ms, source="pump_curve", sol_usd=sol_usd, tokens_in=tokens_in,
            sol_gross=0.0, protocol_fee_sol=0.0, tx_fee_sol=tx_fee_sol,
            sol_net=0.0, net_proceeds_usd=0.0, valid=False, error="invalid_curve_or_size",
        )
    spot_price = curve.v_sol / curve.v_tokens
    sol_gross = curve.v_sol - (curve.v_sol * curve.v_tokens) / (curve.v_tokens + tokens_in)
    protocol_fee_sol = sol_gross * fee_rate
    sol_net = max(0.0, sol_gross * (1.0 - fee_rate) - tx_fee_sol)
    net_proceeds_usd = sol_net * sol_usd
    exec_price = sol_gross / tokens_in if tokens_in > 0 else 0.0
    impact_pct = max(0.0, (1.0 - (exec_price / spot_price)) * 100.0) if spot_price > 0 else 0.0
    return SellQuote(
        ts_ms=ts_ms,
        source="pump_curve",
        sol_usd=sol_usd,
        tokens_in=tokens_in,
        sol_gross=sol_gross,
        protocol_fee_sol=protocol_fee_sol,
        tx_fee_sol=tx_fee_sol,
        sol_net=sol_net,
        net_proceeds_usd=net_proceeds_usd,
        price_impact_pct=impact_pct,
        slippage_bps=0,
        valid=True,
    )


def compute_net_return_pct(net_proceeds_usd: float, entry_cost_usd: float) -> float:
    """Exact spec formula: (estimated net USD liquidation proceeds - total USD entry cost) / total USD entry cost * 100."""
    if entry_cost_usd <= 0:
        return 0.0
    return ((net_proceeds_usd - entry_cost_usd) / entry_cost_usd) * 100.0


@dataclass
class EntryEvalResult:
    qualified: bool
    eval_second: int
    unique_buyers: int
    bucket_medians: dict[int, float]
    momentum_ratio: float | None
    reason: str


@dataclass
class LaunchStreamState:
    """Causal per-mint swap stream state shared cleanly by V16 and V17 without signal consumption."""
    mint: str
    symbol: str = ""
    name: str = ""
    launch_pool: str = ""
    detected_ts_ms: int = 0
    actual_launch_ts_ms: int | None = None
    first_swap_ts_ms: int | None = None
    buyer_id_source: str = ""
    seen_swaps: set[tuple[str, int]] = field(default_factory=set)
    bucket_prices: dict[int, list[float]] = field(default_factory=dict)
    buyers_by_second: dict[int, set[str]] = field(default_factory=dict)
    swap_count: int = 0

    def ingest_swap(self, swap: SwapEvent) -> tuple[bool, str]:
        """Ingest one swap event causally. Returns (accepted, reason)."""
        if swap.mint != self.mint:
            return False, "wrong_mint"
        if swap.is_backfill:
            return False, "backfill_swap"
        if swap.dedup_key in self.seen_swaps:
            return False, "duplicate_swap"
        if self.launch_pool and swap.pool_address and swap.pool_address != self.launch_pool:
            return False, "non_launch_pool"
        if swap.price_sol <= 0 or swap.base_amount <= 0 or swap.quote_amount <= 0:
            return False, "invalid_swap_price"

        if not self.launch_pool and swap.pool_address:
            self.launch_pool = swap.pool_address
        if self.first_swap_ts_ms is None:
            self.first_swap_ts_ms = swap.block_time_ms
        if not self.buyer_id_source and swap.buyer_id_source:
            self.buyer_id_source = swap.buyer_id_source

        rel_ms = swap.block_time_ms - self.first_swap_ts_ms
        if rel_ms < 0:
            # Older swap predating our observed second zero; do not rewrite second zero retroactively
            self.seen_swaps.add(swap.dedup_key)
            return False, "predates_second_zero"

        sec = int(rel_ms // 1000)
        self.seen_swaps.add(swap.dedup_key)
        self.swap_count += 1
        self.bucket_prices.setdefault(sec, []).append(float(swap.price_sol))
        if swap.side.lower() == "buy" and swap.buyer_id:
            self.buyers_by_second.setdefault(sec, set()).add(swap.buyer_id)
        return True, "accepted"

    def unique_buyers_through(self, max_second_inclusive: int) -> int:
        buyers: set[str] = set()
        for s, wallets in self.buyers_by_second.items():
            if 0 <= s <= max_second_inclusive:
                buyers.update(wallets)
        return len(buyers)

    def bucket_median(self, sec: int) -> float | None:
        prices = self.bucket_prices.get(sec)
        if not prices:
            return None
        return float(median(prices))

    def evaluate_entry(self, eval_second: int, cfg: StrategyConfig) -> EntryEvalResult:
        """Evaluate Section 2 entry conditions at whole second e (causal: uses buckets <= e-1)."""
        if self.first_swap_ts_ms is None:
            return EntryEvalResult(False, eval_second, 0, {}, None, "no_swaps")
        if eval_second < cfg.min_entry_s:
            return EntryEvalResult(False, eval_second, self.unique_buyers_through(eval_second - 1), {}, None, "before_min_entry")
        if eval_second > cfg.max_entry_s:
            return EntryEvalResult(False, eval_second, self.unique_buyers_through(eval_second - 1), {}, None, "expired_60s")

        buyers = self.unique_buyers_through(eval_second - 1)
        needed = (eval_second - 4, eval_second - 3, eval_second - 2, eval_second - 1)
        medians: dict[int, float] = {}
        missing: list[int] = []
        for b in needed:
            m = self.bucket_median(b)
            if m is None or m <= 0:
                missing.append(b)
            else:
                medians[b] = m

        if buyers < cfg.min_unique_buyers:
            return EntryEvalResult(False, eval_second, buyers, medians, None, "insufficient_buyers")
        if missing:
            return EntryEvalResult(False, eval_second, buyers, medians, None, "missing_momentum_bucket")

        ratio = medians[eval_second - 1] / medians[eval_second - 4]
        if ratio + 1e-12 < cfg.momentum_ratio:
            return EntryEvalResult(False, eval_second, buyers, medians, ratio, "momentum_below_5pct")

        return EntryEvalResult(True, eval_second, buyers, medians, ratio, "qualified")


@dataclass
class PaperPosition:
    strategy: str
    mint: str
    symbol: str = ""
    status: str = "pending_buy"  # pending_buy | open | pending_exit | closed | buy_failed | unsellable
    signal_second: int = 0
    signal_ts_ms: int = 0
    buy_eligible_ts_ms: int = 0
    latency_s: float = DEFAULT_LATENCY_S
    latency_source: str = DEFAULT_LATENCY_SOURCE

    # Buy fill fields
    fill_ts_ms: int | None = None
    entry_quote_source: str = ""
    entry_sol_usd: float = 0.0
    entry_sol_in: float = 0.0
    entry_protocol_fee_sol: float = 0.0
    entry_tx_fee_sol: float = 0.0
    entry_cost_sol: float = 0.0
    entry_cost_usd: float = 0.0
    tokens_held: float = 0.0
    entry_price_impact_pct: float = 0.0

    # Exit ladder state
    active_stop_pct: float = INITIAL_STOP_PCT
    peak_net_ret_pct: float = 0.0
    last_net_ret_pct: float | None = None
    last_quote_ts_ms: int | None = None
    exit_latched: bool = False
    exit_reason: str | None = None
    exit_trigger_ts_ms: int | None = None
    exit_trigger_ret_pct: float | None = None
    exit_eligible_ts_ms: int | None = None

    # Sell fill fields
    exit_fill_ts_ms: int | None = None
    exit_quote_source: str = ""
    exit_sol_usd: float = 0.0
    exit_sol_gross: float = 0.0
    exit_protocol_fee_sol: float = 0.0
    exit_tx_fee_sol: float = 0.0
    exit_sol_net: float = 0.0
    exit_proceeds_usd: float = 0.0
    exit_price_impact_pct: float = 0.0

    # Realized results
    realized_net_pnl_usd: float | None = None
    realized_net_ret_pct: float | None = None
    total_fees_usd: float = 0.0

    # Retry counters
    buy_fail_count: int = 0
    sell_fail_count: int = 0
    missing_quote_ticks: int = 0

    def to_state_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)

    @classmethod
    def from_state_dict(cls, data: dict[str, Any]) -> "PaperPosition":
        return cls(**data)


@dataclass(frozen=True)
class PositionAction:
    kind: str  # "none" | "buy_filled" | "buy_failed_attempt" | "buy_aborted" | "exit_latched" | "sell_filled" | "sell_failed_attempt" | "marked_unsellable"
    detail: str = ""
    net_ret_pct: float | None = None


def create_pending_position(
    cfg: StrategyConfig,
    mint: str,
    symbol: str,
    signal_second: int,
    signal_ts_ms: int,
) -> PaperPosition:
    delay_ms = int(round(cfg.latency_s * 1000))
    return PaperPosition(
        strategy=cfg.name,
        mint=mint,
        symbol=symbol,
        status="pending_buy",
        signal_second=signal_second,
        signal_ts_ms=signal_ts_ms,
        buy_eligible_ts_ms=signal_ts_ms + delay_ms,
        latency_s=cfg.latency_s,
        latency_source=cfg.latency_source,
        active_stop_pct=cfg.initial_stop_pct,
    )


def process_buy_quote(
    pos: PaperPosition,
    quote: BuyQuote | None,
    now_ms: int,
    cfg: StrategyConfig,
) -> PositionAction:
    """Process a fresh buy quote for a pending_buy position.

    Never fills before buy_eligible_ts_ms (strict latency modeling; never fills at signal price).
    """
    if pos.status != "pending_buy":
        return PositionAction("none", "not_pending_buy")

    if quote is None:
        if now_ms >= pos.buy_eligible_ts_ms + int(round(cfg.buy_timeout_s * 1000)):
            pos.status = "buy_failed"
            pos.exit_reason = "buy_quote_timeout"
            return PositionAction("buy_aborted", "buy_quote_timeout")
        return PositionAction("none", "awaiting_buy_quote")

    if quote.ts_ms < pos.buy_eligible_ts_ms:
        return PositionAction("none", "quote_before_latency_delay")

    if not quote.valid or quote.tokens_out <= 0 or quote.total_cost_usd <= 0:
        pos.buy_fail_count += 1
        if now_ms >= pos.buy_eligible_ts_ms + int(round(cfg.buy_timeout_s * 1000)):
            pos.status = "buy_failed"
            pos.exit_reason = quote.error or "buy_quote_invalid"
            return PositionAction("buy_aborted", quote.error or "buy_quote_invalid")
        return PositionAction("buy_failed_attempt", quote.error or "buy_quote_invalid")

    pos.status = "open"
    pos.fill_ts_ms = quote.ts_ms
    pos.entry_quote_source = quote.source
    pos.entry_sol_usd = quote.sol_usd
    pos.entry_sol_in = quote.sol_in
    pos.entry_protocol_fee_sol = quote.protocol_fee_sol
    pos.entry_tx_fee_sol = quote.tx_fee_sol
    pos.entry_cost_sol = quote.total_cost_sol
    pos.entry_cost_usd = quote.total_cost_usd
    pos.tokens_held = quote.tokens_out
    pos.entry_price_impact_pct = quote.price_impact_pct
    pos.active_stop_pct = cfg.initial_stop_pct
    pos.total_fees_usd = (quote.protocol_fee_sol + quote.tx_fee_sol) * quote.sol_usd
    return PositionAction("buy_filled", f"source={quote.source}")


def _raise_stop_upward_only(pos: PaperPosition, net_ret_pct: float, cfg: StrategyConfig) -> None:
    if net_ret_pct >= cfg.trail_trigger_pct:
        pos.active_stop_pct = max(pos.active_stop_pct, cfg.trail_stop_pct)
    elif net_ret_pct >= cfg.breakeven_trigger_pct:
        pos.active_stop_pct = max(pos.active_stop_pct, cfg.breakeven_stop_pct)


def _latch_exit(
    pos: PaperPosition,
    reason: str,
    trigger_ts_ms: int,
    trigger_ret_pct: float | None,
    cfg: StrategyConfig,
) -> PositionAction:
    pos.exit_latched = True
    pos.status = "pending_exit"
    pos.exit_reason = reason
    pos.exit_trigger_ts_ms = trigger_ts_ms
    pos.exit_trigger_ret_pct = trigger_ret_pct
    pos.exit_eligible_ts_ms = trigger_ts_ms + int(round(cfg.latency_s * 1000))
    return PositionAction("exit_latched", reason, net_ret_pct=trigger_ret_pct)


def step_open_position(
    pos: PaperPosition,
    quote: SellQuote | None,
    now_ms: int,
    cfg: StrategyConfig,
) -> PositionAction:
    """Advance an open or pending_exit position by one quote/clock observation.

    - Evaluates exit ladder on fresh sell quotes (stops move upward only).
    - Latches exit once triggered (no duplicate exit orders).
    - Fills exit on the first fresh valid sell quote at or after exit_eligible_ts_ms.
    - Records actual fill return, never a guaranteed target/stop price.
    - Keeps failed sells open/pending and retries until resolved or explicitly marked unsellable.
    """
    if pos.status not in ("open", "pending_exit") or pos.fill_ts_ms is None:
        return PositionAction("none", "not_active")

    # 1. If exit is already latched, attempt to fill on the first fresh quote >= exit_eligible_ts_ms
    if pos.exit_latched:
        assert pos.exit_trigger_ts_ms is not None and pos.exit_eligible_ts_ms is not None
        unsellable_deadline = pos.exit_trigger_ts_ms + int(round(cfg.unsellable_timeout_s * 1000))

        if quote is None:
            pos.missing_quote_ticks += 1
            if now_ms >= unsellable_deadline:
                pos.status = "unsellable"
                return PositionAction("marked_unsellable", "missing_sell_quotes_timeout")
            return PositionAction("none", "exit_pending_missing_quote")

        if quote.ts_ms < pos.exit_eligible_ts_ms:
            return PositionAction("none", "sell_quote_before_latency_delay")

        if not quote.valid:
            pos.sell_fail_count += 1
            if now_ms >= unsellable_deadline:
                pos.status = "unsellable"
                return PositionAction("marked_unsellable", quote.error or "sell_quote_failed_timeout")
            return PositionAction("sell_failed_attempt", quote.error or "sell_quote_invalid")

        # Execute simulated full-position sell at actual modeled proceeds
        net_ret_pct = compute_net_return_pct(quote.net_proceeds_usd, pos.entry_cost_usd)
        pnl_usd = quote.net_proceeds_usd - pos.entry_cost_usd
        exit_fees_usd = (quote.protocol_fee_sol + quote.tx_fee_sol) * quote.sol_usd
        entry_fees_usd = (pos.entry_protocol_fee_sol + pos.entry_tx_fee_sol) * pos.entry_sol_usd

        pos.status = "closed"
        pos.exit_fill_ts_ms = quote.ts_ms
        pos.exit_quote_source = quote.source
        pos.exit_sol_usd = quote.sol_usd
        pos.exit_sol_gross = quote.sol_gross
        pos.exit_protocol_fee_sol = quote.protocol_fee_sol
        pos.exit_tx_fee_sol = quote.tx_fee_sol
        pos.exit_sol_net = quote.sol_net
        pos.exit_proceeds_usd = quote.net_proceeds_usd
        pos.exit_price_impact_pct = quote.price_impact_pct
        pos.realized_net_pnl_usd = pnl_usd
        pos.realized_net_ret_pct = net_ret_pct
        pos.last_net_ret_pct = net_ret_pct
        pos.last_quote_ts_ms = quote.ts_ms
        pos.total_fees_usd = entry_fees_usd + exit_fees_usd
        return PositionAction("sell_filled", pos.exit_reason or "closed", net_ret_pct=net_ret_pct)

    # 2. Exit not yet latched: handle missing/invalid quote (still enforce 30s timeout!)
    hold_ms = now_ms - pos.fill_ts_ms
    timeout_ms = int(round(cfg.max_hold_s * 1000))

    if quote is None or not quote.valid:
        pos.missing_quote_ticks += 1
        if quote is not None and not quote.valid:
            pos.sell_fail_count += 1
        if hold_ms >= timeout_ms:
            return _latch_exit(pos, "timeout_30s", now_ms, pos.last_net_ret_pct, cfg)
        return PositionAction("none", "missing_or_invalid_quote")

    # Ignore stale/older quotes already processed
    if pos.last_quote_ts_ms is not None and quote.ts_ms <= pos.last_quote_ts_ms:
        if hold_ms >= timeout_ms:
            return _latch_exit(pos, "timeout_30s", now_ms, pos.last_net_ret_pct, cfg)
        return PositionAction("none", "stale_quote")

    net_ret_pct = compute_net_return_pct(quote.net_proceeds_usd, pos.entry_cost_usd)
    pos.last_net_ret_pct = net_ret_pct
    pos.last_quote_ts_ms = quote.ts_ms
    if net_ret_pct > pos.peak_net_ret_pct:
        pos.peak_net_ret_pct = net_ret_pct

    # Raise stop upward-only BEFORE checking exit triggers
    _raise_stop_upward_only(pos, net_ret_pct, cfg)

    # Check exit conditions in strict priority order
    if net_ret_pct >= cfg.take_profit_pct:
        return _latch_exit(pos, "take_profit_40", quote.ts_ms, net_ret_pct, cfg)

    if net_ret_pct <= pos.active_stop_pct:
        if pos.active_stop_pct >= cfg.trail_stop_pct:
            reason = "protected_stop_10"
        elif pos.active_stop_pct >= cfg.breakeven_stop_pct:
            reason = "protected_stop_0"
        else:
            reason = "stop_loss_8"
        return _latch_exit(pos, reason, quote.ts_ms, net_ret_pct, cfg)

    if (quote.ts_ms - pos.fill_ts_ms) >= timeout_ms or hold_ms >= timeout_ms:
        return _latch_exit(pos, "timeout_30s", max(quote.ts_ms, now_ms), net_ret_pct, cfg)

    return PositionAction("none", "holding", net_ret_pct=net_ret_pct)


def compute_max_drawdown(pnls_in_order: list[float]) -> float:
    """Compute maximum peak-to-trough drawdown in USD (returned as a positive magnitude)."""
    equity = 0.0
    peak = 0.0
    max_dd = 0.0
    for pnl in pnls_in_order:
        equity += pnl
        if equity > peak:
            peak = equity
        dd = peak - equity
        if dd > max_dd:
            max_dd = dd
    return max_dd
