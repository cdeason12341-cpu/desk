"""Unit tests for BIGWARZ isolated paper copy-trader (bigwarz_paper_core)."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

import bigwarz_paper_core as core

CT = ZoneInfo("America/Chicago")
TOKEN_A = "HZ3aCE11m5TestMintAAAAAAAAAAAAAAAAAAAAAAAAA"
TOKEN_B = "G83NWQGJAbTestMintBBBBBBBBBBBBBBBBBBBBBBBBB"


def _make_tx(
    *,
    pre_tok: list[tuple[str, str, int]],
    post_tok: list[tuple[str, str, int]],
    pre_sol: int = 1_000_000_000,
    post_sol: int = 1_000_000_000,
    fee: int = 21945,
    wallet_is_fee_payer: bool = False,
    err=None,
    block_time: int = 1798315700,
):
    keys = (
        [{"pubkey": core.WALLET}, {"pubkey": "Relayer1111111111111111111111111111111111"}]
        if wallet_is_fee_payer
        else [{"pubkey": "Relayer1111111111111111111111111111111111"}, {"pubkey": core.WALLET}]
    )
    pre_bals = [pre_sol, 500_000_000] if wallet_is_fee_payer else [500_000_000, pre_sol]
    post_bals = [post_sol, 500_000_000] if wallet_is_fee_payer else [500_000_000, post_sol]
    return {
        "slot": 486324630,
        "blockTime": block_time,
        "transaction": {"message": {"accountKeys": keys}},
        "meta": {
            "err": err,
            "fee": fee,
            "preBalances": pre_bals,
            "postBalances": post_bals,
            "preTokenBalances": [
                {"owner": core.WALLET, "mint": m, "uiTokenAmount": {"uiAmountString": amt, "decimals": dec}}
                for m, amt, dec in pre_tok
            ],
            "postTokenBalances": [
                {"owner": core.WALLET, "mint": m, "uiTokenAmount": {"uiAmountString": amt, "decimals": dec}}
                for m, amt, dec in post_tok
            ],
        },
    }


def test_parse_usdc_buy_and_sell_like_real_bigwarz():
    # Mirrors BIGWARZ real USDC buy: -200 USDC -> +29,805,622.214307 tokens, dSOL == 0
    buy_tx = _make_tx(
        pre_tok=[(core.USDC_MINT, "4080.298605", 6)],
        post_tok=[(TOKEN_A, "29805622.214307", 6), (core.USDC_MINT, "3880.298605", 6)],
    )
    swaps = core.parse_leader_swaps(buy_tx, sol_usd=60.0)
    assert len(swaps) == 1
    sw = swaps[0]
    assert sw["side"] == "BUY"
    assert sw["mint"] == TOKEN_A
    assert sw["quote_asset"] == "USDC"
    assert sw["leader_notional_usd"] == pytest.approx(200.0, rel=1e-5)
    assert sw["leader_price_usd"] == pytest.approx(200.0 / 29805622.214307, rel=1e-5)

    # Mirrors BIGWARZ 50% partial sell
    sell_half = _make_tx(
        pre_tok=[(TOKEN_B, "30279284.254559", 6), (core.USDC_MINT, "3084.972549", 6)],
        post_tok=[(TOKEN_B, "15139642.12728", 6), (core.USDC_MINT, "3663.822113", 6)],
    )
    swaps2 = core.parse_leader_swaps(sell_half, sol_usd=60.0)
    assert len(swaps2) == 1
    s2 = swaps2[0]
    assert s2["side"] == "SELL"
    assert s2["sell_fraction"] == pytest.approx(0.5, rel=1e-4)
    assert s2["leader_notional_usd"] == pytest.approx(578.849564, rel=1e-5)


def test_parse_sol_swap_and_ignore_transfers_and_errors():
    # Native SOL buy where wallet is fee payer (fee added back cleanly)
    sol_buy = _make_tx(
        pre_tok=[],
        post_tok=[(TOKEN_A, "1000000", 6)],
        pre_sol=2_000_000_000,
        post_sol=1_000_000_000 - 5000,
        fee=5000,
        wallet_is_fee_payer=True,
    )
    sw = core.parse_leader_swaps(sol_buy, sol_usd=60.0)
    assert len(sw) == 1 and sw[0]["side"] == "BUY" and sw[0]["quote_asset"] == "SOL"
    assert sw[0]["leader_notional_usd"] == pytest.approx(60.0, rel=1e-5)

    # Pure SOL transfer -> ignored
    xfer = _make_tx(pre_tok=[], post_tok=[], pre_sol=2_000_000_000, post_sol=1_000_000_000)
    assert core.parse_leader_swaps(xfer) == []

    # Spam airdrop (tokens received, zero quote spent) -> ignored
    airdrop = _make_tx(pre_tok=[], post_tok=[(TOKEN_A, "500", 6)])
    assert core.parse_leader_swaps(airdrop) == []

    # Failed tx -> ignored
    failed = _make_tx(pre_tok=[(core.USDC_MINT, "100", 6)], post_tok=[(TOKEN_A, "100", 6), (core.USDC_MINT, "50", 6)], err={"InstructionError": [0, "Custom"]})
    assert core.parse_leader_swaps(failed) == []


def test_copy_lag_and_slippage_math():
    # Detected 1.2s after block_time -> must wait 1.8s to hit +3.0s
    detect_lag, wait_s = core.compute_copy_lag_wait(1000.0, 1001.2, target_lag_s=3.0)
    assert detect_lag == pytest.approx(1.2)
    assert wait_s == pytest.approx(1.8)

    # Already 5.5s late -> no extra wait
    detect_lag2, wait_s2 = core.compute_copy_lag_wait(1000.0, 1005.5, target_lag_s=3.0)
    assert detect_lag2 == pytest.approx(5.5)
    assert wait_s2 == 0.0

    # Slippage: positive = adverse for both BUY and SELL
    assert core.compute_slippage_vs_leader_pct("BUY", 1.00, 1.04) == pytest.approx(4.0)
    assert core.compute_slippage_vs_leader_pct("SELL", 1.00, 0.96) == pytest.approx(4.0)
    assert core.compute_slippage_vs_leader_pct("BUY", 1.00, 0.98) == pytest.approx(-2.0)


def test_paper_buy_proportional_sell_and_reentry(tmp_path):
    db_path = str(tmp_path / "bw.db")
    con = core.open_db(db_path)
    sol_usd = 100.0  # tx_fee_usd = 0.000205 * 100 = $0.0205 per side

    # Buy $25 at $1.00 (leader bought at $0.95 -> +5.26% adverse slippage)
    b = core.execute_paper_buy(
        con,
        mint=TOKEN_A,
        symbol="TESTA",
        decimals=6,
        leader_sig="sig1",
        block_time=1000.0,
        detected_at=1001.0,
        executed_at=1003.0,
        leader_notional_usd=500.0,
        leader_price_usd=0.95,
        paper_price_usd=1.00,
        quote_source="jupiter",
        sol_usd=sol_usd,
    )
    assert b["status"] == "filled"
    assert b["tokens"] == pytest.approx(25.0)
    assert b["tx_fee_usd"] == pytest.approx(0.0205)

    # Partial 50% sell at $1.50 -> gross $18.75, net $18.7295, cost released $12.51025
    s1 = core.execute_paper_sell(
        con,
        mint=TOKEN_A,
        symbol="TESTA",
        decimals=6,
        leader_sig="sig2",
        block_time=1100.0,
        detected_at=1101.0,
        executed_at=1103.0,
        leader_notional_usd=400.0,
        leader_price_usd=1.55,
        sell_fraction=0.5,
        paper_price_usd=1.50,
        quote_source="jupiter",
        sol_usd=sol_usd,
    )
    assert s1["status"] == "filled"
    assert s1["position_status"] == "open"
    assert s1["tokens_sold"] == pytest.approx(12.5)
    assert s1["realized_pnl_usd"] == pytest.approx(18.75 - 0.0205 - (25.0205 * 0.5), rel=1e-5)

    # Mark remaining 12.5 tokens to $2.00 -> unrealized = 25.00 - 12.51025 = +12.48975
    assert core.mark_open_positions(con, {TOKEN_A: (2.00, "TESTA")}, now_s=1150.0) == 1
    sc_mid = core.build_scorecard(db_path, now_s=1150.0)
    assert sc_mid["all"]["openPositions"] == 1
    assert sc_mid["all"]["unrealizedUsd"] == pytest.approx(12.49, abs=0.02)

    # Remaining 100% sell at $1.20 -> closes position
    s2 = core.execute_paper_sell(
        con,
        mint=TOKEN_A,
        symbol="TESTA",
        decimals=6,
        leader_sig="sig3",
        block_time=1200.0,
        detected_at=1201.0,
        executed_at=1203.0,
        leader_notional_usd=300.0,
        leader_price_usd=1.20,
        sell_fraction=1.0,
        paper_price_usd=1.20,
        quote_source="dexscreener_est",
        sol_usd=sol_usd,
    )
    assert s2["status"] == "filled"
    assert s2["position_status"] == "closed"

    # Selling again with no open position -> skipped_no_pos
    s3 = core.execute_paper_sell(
        con,
        mint=TOKEN_A,
        symbol="TESTA",
        decimals=6,
        leader_sig="sig4",
        block_time=1250.0,
        detected_at=1251.0,
        executed_at=1253.0,
        leader_notional_usd=100.0,
        leader_price_usd=1.10,
        sell_fraction=1.0,
        paper_price_usd=1.10,
        quote_source="jupiter",
        sol_usd=sol_usd,
    )
    assert s3["status"] == "skipped_no_pos"

    # Re-entry creates a fresh position cleanly
    b2 = core.execute_paper_buy(
        con,
        mint=TOKEN_A,
        symbol="TESTA",
        decimals=6,
        leader_sig="sig5",
        block_time=1300.0,
        detected_at=1301.0,
        executed_at=1303.0,
        leader_notional_usd=200.0,
        leader_price_usd=1.00,
        paper_price_usd=1.00,
        quote_source="jupiter",
        sol_usd=sol_usd,
    )
    assert b2["status"] == "filled" and b2["position_id"] != b["position_id"]
    con.close()


def test_caps_and_8am_ct_daily_reset(tmp_path):
    db_path = str(tmp_path / "reset.db")
    con = core.open_db(db_path)

    # 7:30 AM CT on Dec 26, 2026 (before 8 AM CT reset)
    t_before = datetime(2026, 12, 26, 7, 30, tzinfo=CT).timestamp()
    # 8:30 AM CT on Dec 26, 2026 (after 8 AM CT reset)
    t_after = datetime(2026, 12, 26, 8, 30, tzinfo=CT).timestamp()

    core.execute_paper_buy(
        con, mint=TOKEN_A, symbol="OLD", decimals=6, leader_sig="s1",
        block_time=t_before - 10, detected_at=t_before - 9, executed_at=t_before - 5,
        leader_notional_usd=100, leader_price_usd=1.0, paper_price_usd=1.0,
        quote_source="jupiter", sol_usd=60.0,
    )
    core.execute_paper_sell(
        con, mint=TOKEN_A, symbol="OLD", decimals=6, leader_sig="s2",
        block_time=t_before - 3, detected_at=t_before - 2, executed_at=t_before,
        leader_notional_usd=120, leader_price_usd=1.2, sell_fraction=1.0,
        paper_price_usd=1.2, quote_source="jupiter", sol_usd=60.0,
    )

    # After 8 AM CT, Today should be $0.00 while All-time retains the ~$4.98 profit
    sc = core.build_scorecard(db_path, now_s=t_after)
    assert sc["today"]["trades"] == 0
    assert sc["today"]["realizedUsd"] == 0.0
    assert sc["all"]["closedPositions"] == 1
    assert sc["all"]["realizedUsd"] == pytest.approx(4.98, abs=0.05)
    assert sc["all"]["winRatePct"] == 100.0

    # Per-mint cap test (max_cost_per_mint_usd=50 -> 3rd $25 buy skipped)
    r1 = core.execute_paper_buy(
        con, mint=TOKEN_B, symbol="CAP", decimals=6, leader_sig="c1",
        block_time=t_after, detected_at=t_after + 1, executed_at=t_after + 3,
        leader_notional_usd=100, leader_price_usd=1.0, paper_price_usd=1.0,
        quote_source="jupiter", sol_usd=60.0, max_cost_per_mint_usd=50.0,
    )
    r2 = core.execute_paper_buy(
        con, mint=TOKEN_B, symbol="CAP", decimals=6, leader_sig="c2",
        block_time=t_after + 5, detected_at=t_after + 6, executed_at=t_after + 8,
        leader_notional_usd=100, leader_price_usd=1.0, paper_price_usd=1.0,
        quote_source="jupiter", sol_usd=60.0, max_cost_per_mint_usd=50.0,
    )
    r3 = core.execute_paper_buy(
        con, mint=TOKEN_B, symbol="CAP", decimals=6, leader_sig="c3",
        block_time=t_after + 10, detected_at=t_after + 11, executed_at=t_after + 13,
        leader_notional_usd=100, leader_price_usd=1.0, paper_price_usd=1.0,
        quote_source="jupiter", sol_usd=60.0, max_cost_per_mint_usd=50.0,
    )
    assert r1["status"] == "filled"
    assert r2["status"] == "filled"
    assert r3["status"] == "skipped_cap"
    con.close()
