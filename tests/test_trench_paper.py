"""Unit tests for trench_paper_core.py (D220 desk-trench-paper)."""
import struct
import pytest

import trench_paper_core as C


def make_curve_bytes(
    v_tokens: float,
    v_sol: float,
    r_tokens: float = 793_100_000.0,
    r_sol: float = 0.0,
    total_supply: float = 1_000_000_000.0,
    complete: bool = False,
) -> bytes:
    disc = b"\x17\xb7\xf8\x37\x60\xd8\xac\x60"
    body = struct.pack(
        "<5Q?",
        int(round(v_tokens * 1e6)),
        int(round(v_sol * 1e9)),
        int(round(r_tokens * 1e6)),
        int(round(r_sol * 1e9)),
        int(round(total_supply * 1e6)),
        complete,
    )
    return disc + body + b"\x00" * 32


def test_decode_bonding_curve_account():
    raw = make_curve_bytes(1_073_000_000.0, 30.0, 793_100_000.0, 0.5, 1_000_000_000.0, False)
    st = C.decode_bonding_curve_account(raw, ts=100.0)
    assert st is not None
    assert st.v_tokens == pytest.approx(1_073_000_000.0)
    assert st.v_sol == pytest.approx(30.0)
    assert st.r_sol == pytest.approx(0.5)
    assert st.complete is False
    assert st.ts == 100.0

    raw_done = make_curve_bytes(279_900_000.0, 115.0, 0.0, 85.0, 1_000_000_000.0, True)
    st2 = C.decode_bonding_curve_account(raw_done)
    assert st2 is not None and st2.complete is True

    assert C.decode_bonding_curve_account(b"short") is None
    assert C.decode_bonding_curve_account(make_curve_bytes(0.0, 30.0)) is None


def test_curve_buy_and_sell_round_trip_fees():
    v_sol, v_tok = 30.0, 1_000_000_000.0
    sol_in = 0.1
    bf = C.simulate_buy(v_sol, v_tok, sol_in)
    assert bf.sol_eff == pytest.approx(0.099)
    assert bf.pump_fee_sol == pytest.approx(0.001)
    assert bf.tx_fee_sol == pytest.approx(0.000105)
    assert bf.sol_in_total == pytest.approx(0.100105)
    expected_tok = v_tok - (v_sol * v_tok) / (v_sol + 0.099)
    assert bf.tokens_out == pytest.approx(expected_tok)

    mtm = C.mark_to_market(
        entry_sol_in=bf.sol_in,
        entry_sol_in_total=bf.sol_in_total,
        entry_pump_fee_sol=bf.pump_fee_sol,
        entry_tx_fee_sol=bf.tx_fee_sol,
        tokens_held=bf.tokens_out,
        v_sol=v_sol,
        v_tokens=v_tok,
        sol_usd=100.0,
    )
    assert mtm.net_pnl_usd < 0.0
    assert -3.0 < mtm.net_pnl_pct < -2.0
    assert mtm.fees_usd > 0.20


def test_top_holder_excludes_only_bonding_curve():
    bc = "BondingCurvePDA1111111111111111111111111111"
    holders = [
        {"owner": bc, "address": "ata_bc", "pct": 85.0},
        {"owner": "WalletA", "address": "ata_a", "pct": 10.0},
        {"owner": "WalletB", "address": "ata_b", "pct": 5.0},
    ]
    res = C.evaluate_top_holder(holders, bc)
    assert res.passed is True
    assert res.bc_excluded is True
    assert res.top_holder_pct == pytest.approx(10.0)
    assert res.top_holder_owner == "WalletA"
    assert res.skip_reason is None

    whale_holders = [
        {"owner": "WhaleWallet", "address": "ata_w", "pct": 60.0},
        {"owner": bc, "address": "ata_bc", "pct": 35.0},
    ]
    res2 = C.evaluate_top_holder(whale_holders, bc)
    assert res2.passed is False
    assert res2.top_holder_pct == pytest.approx(60.0)
    assert res2.skip_reason == "top_holder_gte_60"

    just_under = [
        {"owner": bc, "address": "ata_bc", "pct": 40.01},
        {"owner": "WalletA", "address": "ata_a", "pct": 59.99},
    ]
    assert C.evaluate_top_holder(just_under, bc).passed is True

    split_whale = [
        {"owner": bc, "address": "ata_bc", "pct": 30.0},
        {"owner": "SplitWhale", "address": "ata_1", "pct": 35.0},
        {"owner": "SplitWhale", "address": "ata_2", "pct": 30.0},
    ]
    res3 = C.evaluate_top_holder(split_whale, bc)
    assert res3.passed is False
    assert res3.top_holder_pct == pytest.approx(65.0)

    res_empty = C.evaluate_top_holder([], bc)
    assert res_empty.passed is False
    assert res_empty.skip_reason == "holder_check_empty"

    mayhem_holders = [
        {"owner": bc, "address": "ata_bc", "ui_amount": 1_000_000_000.0},
        {"owner": "MayhemVault", "address": "ata_m", "ui_amount": 998_000_000.0},
    ]
    res_m = C.evaluate_top_holder(mayhem_holders, bc, total_supply=2_000_000_000.0)
    assert res_m.passed is True
    assert res_m.top_holder_pct == pytest.approx(49.9)


def _make_tracker(entry_ts: float = 1000.0, v_sol: float = 30.0, v_tok: float = 1_000_000_000.0, sol_usd: float = 100.0):
    sol_in = C.TRADE_SIZE_USD / sol_usd
    bf = C.simulate_buy(v_sol, v_tok, sol_in)
    return C.PositionTracker(
        mint="Mint111",
        symbol="TEST",
        bonding_curve="BC111",
        entry_ts=entry_ts,
        entry_delay_s=2.0,
        entry_sol_usd=sol_usd,
        entry_v_sol=v_sol,
        entry_v_tokens=v_tok,
        buy_fill=bf,
    )


def test_profit_15s_streak_and_reset_on_dip_and_exit_latency():
    tr = _make_tracker(entry_ts=1000.0)
    up_curve = C.BondingCurveState(v_sol=36.0, v_tokens=833_333_333.0)
    flat_curve = C.BondingCurveState(v_sol=30.0, v_tokens=1_000_000_000.0)

    for t in range(1001, 1016):
        assert tr.step(up_curve, 100.0, float(t)) == []
    assert tr.primary.status == "open"
    assert tr.primary.profit_streak_start == 1001.0

    assert tr.step(flat_curve, 100.0, 1016.0) == []
    assert tr.primary.profit_streak_start is None
    assert tr.shadow.profit_streak_start is None

    for t in range(1020, 1036):
        assert tr.step(up_curve, 100.0, float(t)) == []
    assert tr.primary.status == "open"

    assert tr.step(up_curve, 100.0, 1035.1) == []
    assert tr.primary.status == "pending_exit"
    assert tr.primary.trigger_reason == "profit_15s"
    assert tr.shadow.status == "pending_exit"

    assert tr.step(up_curve, 100.0, 1035.6) == []
    assert tr.primary.status == "pending_exit"

    fill_curve = C.BondingCurveState(v_sol=33.0, v_tokens=909_090_909.0)
    closed = tr.step(fill_curve, 100.0, 1036.1)
    assert set(closed) == {"primary", "shadow"}
    assert tr.all_closed is True
    assert tr.primary.exit_reason == "profit_15s"
    assert tr.primary.exit_v_sol == pytest.approx(33.0)
    assert tr.primary.net_pnl_usd is not None and tr.primary.net_pnl_usd > 0.0


def test_primary_stop_loss_30_and_shadow_divergence_recovery():
    tr = _make_tracker(entry_ts=1000.0)
    drop35 = C.BondingCurveState(v_sol=24.0, v_tokens=1_250_000_000.0)
    tr.step(drop35, 100.0, 1010.0)
    assert tr.primary.status == "pending_exit"
    assert tr.primary.trigger_reason == "stop_loss_30"
    assert tr.shadow.status == "open"

    closed = tr.step(drop35, 100.0, 1011.0)
    assert closed == ["primary"]
    assert tr.primary.exit_reason == "stop_loss_30"
    assert tr.primary.net_pnl_pct is not None and tr.primary.net_pnl_pct <= -30.0
    assert tr.shadow.status == "open"
    assert tr.all_closed is False

    rebound = C.BondingCurveState(v_sol=38.0, v_tokens=790_000_000.0)
    for t in range(1020, 1036):
        assert tr.step(rebound, 100.0, float(t)) == []
    tr.step(rebound, 100.0, 1035.5)
    assert tr.shadow.status == "pending_exit"
    assert tr.shadow.trigger_reason == "profit_15s"
    closed2 = tr.step(rebound, 100.0, 1036.5)
    assert closed2 == ["shadow"]
    assert tr.shadow.exit_reason == "profit_15s"
    assert tr.shadow.net_pnl_usd is not None and tr.shadow.net_pnl_usd > 0.0
    assert tr.all_closed is True


def test_timeouts_2m_and_5m():
    tr = _make_tracker(entry_ts=1000.0)
    flat = C.BondingCurveState(v_sol=30.0, v_tokens=1_000_000_000.0)

    tr.step(flat, 100.0, 1119.0)
    assert tr.primary.status == "open"
    tr.step(flat, 100.0, 1120.0)
    assert tr.primary.status == "pending_exit"
    assert tr.primary.trigger_reason == "timeout_2m"
    assert tr.shadow.status == "open"

    assert tr.step(flat, 100.0, 1121.0) == ["primary"]
    assert tr.primary.exit_reason == "timeout_2m"

    tr.step(flat, 100.0, 1300.0)
    assert tr.shadow.status == "pending_exit"
    assert tr.shadow.trigger_reason == "timeout_5m"
    assert tr.step(flat, 100.0, 1301.0) == ["shadow"]
    assert tr.shadow.exit_reason == "timeout_5m"


def test_migration_closes_immediately():
    tr = _make_tracker(entry_ts=1000.0)
    grad = C.BondingCurveState(v_sol=115.0, v_tokens=279_900_000.0, complete=True)
    closed = tr.step(grad, 100.0, 1005.0)
    assert set(closed) == {"primary", "shadow"}
    assert tr.primary.exit_reason == "migrated"
    assert tr.shadow.exit_reason == "migrated"
    assert tr.primary.net_pnl_usd is not None and tr.primary.net_pnl_usd > 0.0


def test_compute_drawdown():
    dd_usd, dd_pct = C.compute_drawdown([10.0, -5.0, -15.0, 30.0, -20.0], start_bankroll=1000.0)
    assert dd_usd == pytest.approx(20.0)
    assert dd_pct == pytest.approx((20.0 / 1010.0) * 100.0)
