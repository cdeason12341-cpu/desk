"""Verification suite for Trenches V16 and V17 isolated Solana paper strategies (Section 5)."""
from __future__ import annotations

import ast
import csv
import io
import json
import os
import re
import zipfile

import pytest

import trenches_v16_v17_core as C
import trenches_v16_v17_replay as R
import trenches_v16_v17 as D
import trenches_v16_v17_report as REP

MINT_A = "HM2e9TMU2C4KBDMkvugifzk1CQ45sxJPt2sXDGeepump"
MINT_B = "Hp7yCjJw8kTUbnf87CatM9YYfitirb6hA2cq9co8khpE"
POOL_A = "7iAPnBkpaFZfEsFiko9TofzeKQTyQ5GEamY2XhbjWhJw"
T0_MS = 1_798_100_000_000


def _swap(
    sec: int,
    price_sol: float,
    buyer: str,
    idx: int = 0,
    side: str = "buy",
    mint: str = MINT_A,
    pool: str = POOL_A,
    tx_id: str | None = None,
    is_backfill: bool = False,
) -> C.SwapEvent:
    ts = T0_MS + sec * 1000 + 100
    return C.SwapEvent(
        mint=mint,
        pool_address=pool,
        tx_id=tx_id or f"tx_{sec}_{idx}_{buyer}",
        swap_index=idx,
        block_time_ms=ts,
        received_ts_ms=ts + 50,
        side=side,
        buyer_id=buyer,
        buyer_id_source="pumpfun_v3_trader_address",
        base_amount=1_000_000.0,
        quote_amount=1_000_000.0 * price_sol,
        price_sol=price_sol,
        venue="pump",
        is_backfill=is_backfill,
    )


def _sell_quote_for_net_pct(entry_cost_usd: float, net_ret_pct: float, ts_ms: int, valid: bool = True, error: str | None = None) -> C.SellQuote:
    proceeds = entry_cost_usd * (1.0 + net_ret_pct / 100.0)
    sol_usd = 100.0
    sol_net = max(0.0, proceeds / sol_usd)
    return C.SellQuote(
        ts_ms=ts_ms,
        source="pump_curve",
        sol_usd=sol_usd,
        tokens_in=1_000_000.0,
        sol_gross=sol_net / 0.99 if valid else 0.0,
        protocol_fee_sol=(sol_net / 0.99) * 0.01 if valid else 0.0,
        tx_fee_sol=C.TX_FEE_SOL,
        sol_net=sol_net if valid else 0.0,
        net_proceeds_usd=proceeds if valid else 0.0,
        valid=valid,
        error=error,
    )


def _filled_pos(strategy: str = "V16", mint: str = MINT_A, fill_ts_ms: int = T0_MS + 6000) -> C.PaperPosition:
    cfg = C.default_strategy_configs()[strategy]
    pos = C.create_pending_position(cfg, mint, "TEST", cfg.min_entry_s, fill_ts_ms - 1000)
    bq = C.BuyQuote(
        ts_ms=fill_ts_ms,
        source="pump_curve",
        sol_usd=100.0,
        sol_in=0.25,
        tokens_out=1_000_000.0,
        protocol_fee_sol=0.0025,
        tx_fee_sol=C.TX_FEE_SOL,
        total_cost_sol=0.25 + C.TX_FEE_SOL,
        total_cost_usd=(0.25 + C.TX_FEE_SOL) * 100.0,
        valid=True,
    )
    act = C.process_buy_quote(pos, bq, fill_ts_ms, cfg)
    assert act.kind == "buy_filled"
    return pos


# ---------------------------------------------------------------------------
# 1. V16 signals at s=5, V17 waits until s=7 and rechecks (never queues V16)
# ---------------------------------------------------------------------------
def test_v16_signals_at_5_v17_waits_to_7_and_rechecks():
    cfgs = C.default_strategy_configs()
    stream = C.LaunchStreamState(mint=MINT_A, launch_pool=POOL_A)
    # Seconds 0..4: 10 unique buyers, prices rise +6% from s=1 (1.00) to s=4 (1.06)
    prices = {0: 0.99, 1: 1.00, 2: 1.02, 3: 1.04, 4: 1.06}
    buyer_num = 0
    for sec, px in prices.items():
        for k in range(2):
            buyer_num += 1
            stream.ingest_swap(_swap(sec, px, f"wallet_{buyer_num}", idx=k))

    # At second 5: V16 qualifies, V17 must NOT qualify yet
    r16_5 = stream.evaluate_entry(5, cfgs["V16"])
    r17_5 = stream.evaluate_entry(5, cfgs["V17"])
    assert r16_5.qualified is True
    assert r16_5.unique_buyers == 10
    assert r16_5.momentum_ratio is not None and r16_5.momentum_ratio >= 1.05
    assert r17_5.qualified is False
    assert r17_5.reason == "before_min_entry"

    # At seconds 5 and 6, price cools off so median(6)/median(3) < 1.05 -> V17 rechecks at 7 and FAILS
    stream.ingest_swap(_swap(5, 1.05, "wallet_11"))
    stream.ingest_swap(_swap(6, 1.05, "wallet_12"))
    r17_7_fail = stream.evaluate_entry(7, cfgs["V17"])
    assert r17_7_fail.qualified is False
    assert r17_7_fail.reason == "momentum_below_5pct"

    # At second 7, price rallies to 1.15 -> at second 8 median(7)/median(4) = 1.15/1.06 > 1.05 -> V17 qualifies
    stream.ingest_swap(_swap(7, 1.15, "wallet_13"))
    r17_8_ok = stream.evaluate_entry(8, cfgs["V17"])
    assert r17_8_ok.qualified is True


# ---------------------------------------------------------------------------
# 2. Missing momentum bucket blocks entry (never forward-fill stale price)
# ---------------------------------------------------------------------------
def test_missing_momentum_bucket_blocks_entry():
    cfg = C.default_strategy_configs()["V16"]
    stream = C.LaunchStreamState(mint=MINT_A, launch_pool=POOL_A)
    # 10 unique buyers across s=0,1,3,4 — bucket s=2 is MISSING!
    for i in range(4):
        stream.ingest_swap(_swap(0, 1.00, f"w{i}", idx=i))
    for i in range(4, 6):
        stream.ingest_swap(_swap(1, 1.00, f"w{i}", idx=i))
    for i in range(6, 8):
        stream.ingest_swap(_swap(3, 1.06, f"w{i}", idx=i))
    for i in range(8, 10):
        stream.ingest_swap(_swap(4, 1.10, f"w{i}", idx=i))

    res = stream.evaluate_entry(5, cfg)
    assert res.qualified is False
    assert res.reason == "missing_momentum_bucket"


# ---------------------------------------------------------------------------
# 3. Nine buyers fail; repeated buys by one wallet count once
# ---------------------------------------------------------------------------
def test_nine_buyers_fail_and_repeated_wallet_counts_once():
    cfg = C.default_strategy_configs()["V16"]
    stream = C.LaunchStreamState(mint=MINT_A, launch_pool=POOL_A)
    # 9 unique wallets, plus wallet_1 buys 5 extra times -> still only 9 unique buyers!
    for i in range(1, 10):
        sec = (i - 1) % 5
        px = 1.00 if sec <= 1 else 1.10
        stream.ingest_swap(_swap(sec, px, f"wallet_{i}", idx=i))
    for extra in range(5):
        stream.ingest_swap(_swap(4, 1.12, "wallet_1", idx=100 + extra))

    res = stream.evaluate_entry(5, cfg)
    assert res.unique_buyers == 9
    assert res.qualified is False
    assert res.reason == "insufficient_buyers"

    # Adding 10th distinct wallet at s=4 makes it qualify
    stream.ingest_swap(_swap(4, 1.12, "wallet_10", idx=200))
    res2 = stream.evaluate_entry(5, cfg)
    assert res2.unique_buyers == 10
    assert res2.qualified is True


# ---------------------------------------------------------------------------
# 4. Deduplication by (tx_id, swap_index), non-launch pool & backfill ignored
# ---------------------------------------------------------------------------
def test_dedup_pool_and_backfill_rules():
    stream = C.LaunchStreamState(mint=MINT_A, launch_pool=POOL_A)
    s1 = _swap(0, 1.0, "w1", idx=1, tx_id="same_tx")
    assert stream.ingest_swap(s1)[0] is True
    assert stream.ingest_swap(s1)[0] is False  # exact duplicate
    assert stream.ingest_swap(_swap(0, 1.0, "w2", idx=2, tx_id="same_tx"))[0] is True  # different swap_index
    assert stream.ingest_swap(_swap(1, 1.0, "w3", pool="OTHER_POOL"))[0] is False
    assert stream.ingest_swap(_swap(1, 1.0, "w4", is_backfill=True))[0] is False


# ---------------------------------------------------------------------------
# 5. Protected exit ladder: +21%, +32%, +18%, +9% triggers exit; later fill at +6% records +6%
# ---------------------------------------------------------------------------
def test_protected_stop_sequence_and_worse_actual_fill():
    cfg = C.default_strategy_configs()["V16"]
    pos = _filled_pos("V16", MINT_A, fill_ts_ms=T0_MS + 6000)

    # +21% -> raises stop to 0%
    a1 = C.step_open_position(pos, _sell_quote_for_net_pct(pos.entry_cost_usd, 21.0, T0_MS + 7000), T0_MS + 7000, cfg)
    assert a1.kind == "none"
    assert pos.active_stop_pct == 0.0

    # +32% -> raises stop to +10%
    a2 = C.step_open_position(pos, _sell_quote_for_net_pct(pos.entry_cost_usd, 32.0, T0_MS + 8000), T0_MS + 8000, cfg)
    assert a2.kind == "none"
    assert pos.active_stop_pct == 10.0

    # +18% -> still above +10% stop, stop stays +10% (never moves downward)
    a3 = C.step_open_position(pos, _sell_quote_for_net_pct(pos.entry_cost_usd, 18.0, T0_MS + 9000), T0_MS + 9000, cfg)
    assert a3.kind == "none"
    assert pos.active_stop_pct == 10.0

    # +9% -> <= +10% stop -> latches protected exit
    a4 = C.step_open_position(pos, _sell_quote_for_net_pct(pos.entry_cost_usd, 9.0, T0_MS + 10000), T0_MS + 10000, cfg)
    assert a4.kind == "exit_latched"
    assert pos.exit_latched is True
    assert pos.exit_reason == "protected_stop_10"
    assert pos.exit_eligible_ts_ms == T0_MS + 11000

    # Quote before latency delay (10500) must NOT fill
    a_early = C.step_open_position(pos, _sell_quote_for_net_pct(pos.entry_cost_usd, 9.5, T0_MS + 10500), T0_MS + 10500, cfg)
    assert a_early.kind == "none"
    assert pos.status == "pending_exit"

    # Later fill at +6% (after 1s delay) MUST record +6%, never +10% or +9%
    a5 = C.step_open_position(pos, _sell_quote_for_net_pct(pos.entry_cost_usd, 6.0, T0_MS + 11000), T0_MS + 11000, cfg)
    assert a5.kind == "sell_filled"
    assert pos.status == "closed"
    assert pos.realized_net_ret_pct == pytest.approx(6.0, abs=1e-6)

    # Latched exit cannot trigger duplicate orders
    a_dup = C.step_open_position(pos, _sell_quote_for_net_pct(pos.entry_cost_usd, -50.0, T0_MS + 12000), T0_MS + 12000, cfg)
    assert a_dup.kind == "none"


def test_direct_jump_to_32_raises_stop_to_10():
    cfg = C.default_strategy_configs()["V16"]
    pos = _filled_pos("V16", MINT_A, fill_ts_ms=T0_MS + 6000)
    assert pos.active_stop_pct == -8.0
    C.step_open_position(pos, _sell_quote_for_net_pct(pos.entry_cost_usd, 32.0, T0_MS + 7000), T0_MS + 7000, cfg)
    assert pos.active_stop_pct == 10.0


# ---------------------------------------------------------------------------
# 6. -8% stop, +40% target, 30s timeout, missing quotes, failed sells, unsellable
# ---------------------------------------------------------------------------
def test_initial_stop_minus_8():
    cfg = C.default_strategy_configs()["V16"]
    pos = _filled_pos("V16", MINT_A, fill_ts_ms=T0_MS + 6000)
    a1 = C.step_open_position(pos, _sell_quote_for_net_pct(pos.entry_cost_usd, -8.1, T0_MS + 7000), T0_MS + 7000, cfg)
    assert a1.kind == "exit_latched"
    assert pos.exit_reason == "stop_loss_8"
    a2 = C.step_open_position(pos, _sell_quote_for_net_pct(pos.entry_cost_usd, -11.5, T0_MS + 8000), T0_MS + 8000, cfg)
    assert a2.kind == "sell_filled"
    assert pos.realized_net_ret_pct == pytest.approx(-11.5, abs=1e-6)


def test_take_profit_plus_40():
    cfg = C.default_strategy_configs()["V17"]
    pos = _filled_pos("V17", MINT_A, fill_ts_ms=T0_MS + 8000)
    a1 = C.step_open_position(pos, _sell_quote_for_net_pct(pos.entry_cost_usd, 42.0, T0_MS + 9000), T0_MS + 9000, cfg)
    assert a1.kind == "exit_latched"
    assert pos.exit_reason == "take_profit_40"
    a2 = C.step_open_position(pos, _sell_quote_for_net_pct(pos.entry_cost_usd, 38.5, T0_MS + 10000), T0_MS + 10000, cfg)
    assert a2.kind == "sell_filled"
    assert pos.realized_net_ret_pct == pytest.approx(38.5, abs=1e-6)


def test_30s_timeout_missing_quotes_failed_sells_and_unsellable():
    cfg = C.StrategyConfig(name="V16", min_entry_s=5, unsellable_timeout_s=10.0)
    pos = _filled_pos("V16", MINT_A, fill_ts_ms=T0_MS + 6000)

    # At 30s with NO quote, timeout still latches and stays pending_exit
    a_to = C.step_open_position(pos, None, T0_MS + 36000, cfg)
    assert a_to.kind == "exit_latched"
    assert pos.exit_reason == "timeout_30s"
    assert pos.status == "pending_exit"

    # Failed sell quote at 37s keeps position pending_exit and increments sell_fail_count
    bad_q = _sell_quote_for_net_pct(pos.entry_cost_usd, 0.0, T0_MS + 37000, valid=False, error="rpc_503")
    a_fail = C.step_open_position(pos, bad_q, T0_MS + 37000, cfg)
    assert a_fail.kind == "sell_failed_attempt"
    assert pos.status == "pending_exit"
    assert pos.sell_fail_count == 1

    # Missing quote at 38s keeps pending_exit
    a_miss = C.step_open_position(pos, None, T0_MS + 38000, cfg)
    assert a_miss.kind == "none"
    assert pos.status == "pending_exit"

    # Past unsellable_timeout_s (36000 + 10000 = 46000), explicitly classified as unsellable
    a_uns = C.step_open_position(pos, None, T0_MS + 46000, cfg)
    assert a_uns.kind == "marked_unsellable"
    assert pos.status == "unsellable"


# ---------------------------------------------------------------------------
# 7. Restart recovery + independent V16 & V17 positions in the same mint
# ---------------------------------------------------------------------------
def test_restart_recovery_and_independent_v16_v17_same_mint(tmp_path):
    db_file = str(tmp_path / "v16_v17_test.db")
    d1 = D.TrenchesV16V17Daemon(db_path=db_file)
    d1.on_new_launch({"mint": MINT_A, "symbol": "DUAL", "name": "Dual", "bondingCurveKey": POOL_A})

    p16 = _filled_pos("V16", MINT_A, fill_ts_ms=T0_MS + 6000)
    p17 = _filled_pos("V17", MINT_A, fill_ts_ms=T0_MS + 8000)
    # Raise V16 stop to +10% while V17 stays at -8%
    C.step_open_position(p16, _sell_quote_for_net_pct(p16.entry_cost_usd, 31.0, T0_MS + 7000), T0_MS + 7000, d1.configs["V16"])
    assert p16.active_stop_pct == 10.0
    assert p17.active_stop_pct == -8.0

    D.save_position(d1.con, p16)
    D.save_position(d1.con, p17)
    d1.con.commit()
    d1.con.close()

    # Restart daemon from same SQLite DB
    d2 = D.TrenchesV16V17Daemon(db_path=db_file)
    assert ("V16", MINT_A) in d2.positions
    assert ("V17", MINT_A) in d2.positions
    r16 = d2.positions[("V16", MINT_A)]
    r17 = d2.positions[("V17", MINT_A)]
    assert r16.active_stop_pct == 10.0
    assert r17.active_stop_pct == -8.0
    assert d2.mint_pools[MINT_A] == POOL_A

    # At +5%, V16 exits on protected_stop_10 while V17 stays open!
    a16 = C.step_open_position(r16, _sell_quote_for_net_pct(r16.entry_cost_usd, 5.0, T0_MS + 9000), T0_MS + 9000, d2.configs["V16"])
    a17 = C.step_open_position(r17, _sell_quote_for_net_pct(r17.entry_cost_usd, 5.0, T0_MS + 9000), T0_MS + 9000, d2.configs["V17"])
    assert a16.kind == "exit_latched" and r16.exit_reason == "protected_stop_10"
    assert a17.kind == "none" and r17.status == "open"
    d2.con.close()


# ---------------------------------------------------------------------------
# 8. Assert zero live order / signing / wallet / secret calls in V16/V17 code
# ---------------------------------------------------------------------------
def test_zero_live_order_calls_and_strict_paper_isolation():
    forbidden_modules = {"executor", "gmgn", "copytrade", "wallet", "solders", "solana", "strat_b_live"}
    forbidden_calls = {"send_transaction", "sign_transaction", "place_order", "execute_swap", "buy_live", "sell_live"}
    base_dir = os.path.dirname(os.path.abspath(C.__file__))
    for fname in ("trenches_v16_v17_core.py", "trenches_v16_v17_replay.py", "trenches_v16_v17.py", "trenches_v16_v17_report.py"):
        path = os.path.join(base_dir, fname)
        with open(path, encoding="utf-8") as f:
            src = f.read()
        tree = ast.parse(src, filename=fname)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in forbidden_modules, f"Forbidden import {alias.name} in {fname}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in forbidden_modules, f"Forbidden import {node.module} in {fname}"
            elif isinstance(node, ast.Call):
                if isinstance(node.func, ast.Attribute):
                    assert node.func.attr not in forbidden_calls, f"Forbidden call {node.func.attr} in {fname}"
                elif isinstance(node.func, ast.Name):
                    assert node.func.id not in forbidden_calls, f"Forbidden call {node.func.id} in {fname}"


# ---------------------------------------------------------------------------
# 9. Historical replay (Section 4): formula + strict gap vs isolated-gap sensitivity
# ---------------------------------------------------------------------------
def test_historical_replay_strict_vs_isolated_gaps():
    assert R.historical_pnl_usd(1.0, 1.0) == pytest.approx(-0.75, abs=1e-9)  # $25 * (0.97 - 1)
    assert R.historical_pnl_usd(1.0, 1.5) == pytest.approx(25.0 * (0.97 * 1.5 - 1.0), abs=1e-9)

    swaps: list[C.SwapEvent] = []
    # Seconds 0..4: 10 unique buyers, s=1 at 1.00, s=4 at 1.10 -> V16 signals at s=5
    for i in range(10):
        sec = i % 5
        px = 1.00 if sec <= 1 else (1.03 if sec == 2 else (1.06 if sec == 3 else 1.10))
        swaps.append(_swap(sec, px, f"b{i}", idx=i))
    # Entry median at s=5 = 1.10
    swaps.append(_swap(5, 1.10, "b10", idx=10))
    # Isolated gap at s=6 (missing), then s=7 jumps to +50% (1.70 -> 0.97*1.70/1.10 - 1 = +49.9%)
    swaps.append(_swap(7, 1.70, "b11", idx=11))

    cfg16 = C.default_strategy_configs()["V16"]
    strict = R.replay_coin(MINT_A, swaps, cfg16, allow_isolated_gaps=False)
    sens = R.replay_coin(MINT_A, swaps, cfg16, allow_isolated_gaps=True)

    assert strict.status == "unresolved"
    assert strict.gap_seconds == (6,)
    assert sens.status == "resolved"
    assert sens.exit_reason == "take_profit_40"
    assert sens.exit_second == 7
    assert sens.pnl_usd == pytest.approx(R.historical_pnl_usd(1.10, 1.70), abs=1e-9)


# ---------------------------------------------------------------------------
# 10. Report, PWA scorecard (8 AM CT reset), and zip export (UTC ms, full mints, no secrets)
# ---------------------------------------------------------------------------
def test_report_scorecard_and_zip_export(tmp_path):
    db_file = str(tmp_path / "export_test.db")
    zip_file = str(tmp_path / "Trenches_V16_V17_results.zip")
    d = D.TrenchesV16V17Daemon(db_path=db_file)
    d.on_new_launch({"mint": MINT_A, "symbol": "ALPHA", "name": "Alpha", "bondingCurveKey": POOL_A})
    d.on_new_launch({"mint": MINT_B, "symbol": "BETA", "name": "Beta", "bondingCurveKey": "PoolB11111111111111111111111111111111111111"})

    # V16 closed winner on MINT_A, V17 closed loser on MINT_A (shared mint), V16 unsellable on MINT_B
    p16_win = _filled_pos("V16", MINT_A, fill_ts_ms=T0_MS + 6000)
    C.step_open_position(p16_win, _sell_quote_for_net_pct(p16_win.entry_cost_usd, 45.0, T0_MS + 8000), T0_MS + 8000, d.configs["V16"])
    C.step_open_position(p16_win, _sell_quote_for_net_pct(p16_win.entry_cost_usd, 40.0, T0_MS + 9000), T0_MS + 9000, d.configs["V16"])

    p17_loss = _filled_pos("V17", MINT_A, fill_ts_ms=T0_MS + 8000)
    C.step_open_position(p17_loss, _sell_quote_for_net_pct(p17_loss.entry_cost_usd, -9.0, T0_MS + 10000), T0_MS + 10000, d.configs["V17"])
    C.step_open_position(p17_loss, _sell_quote_for_net_pct(p17_loss.entry_cost_usd, -10.0, T0_MS + 11000), T0_MS + 11000, d.configs["V17"])

    p16_uns = _filled_pos("V16", MINT_B, fill_ts_ms=T0_MS + 6000)
    p16_uns.status = "unsellable"
    p16_uns.exit_reason = "timeout_30s"

    for p in (p16_win, p17_loss, p16_uns):
        D.save_position(d.con, p)
    d.con.commit()
    d.con.close()

    rep = REP.build_report(db_path=db_file, now_s=(T0_MS + 20_000) / 1000.0)
    assert rep["scannedLaunches"] == 2
    assert rep["sharedMints"] == 1
    assert rep["v16OnlyMints"] == 1
    assert rep["v17OnlyMints"] == 0
    assert rep["V16"]["completedTrades"] == 1
    assert rep["V16"]["unsellablePositions"] == 1
    assert rep["V16"]["unsellableAtZeroPnlUsd"] < rep["V16"]["netPnlUsd"]
    assert rep["V17"]["completedTrades"] == 1
    assert rep["V17"]["netPnlUsd"] < 0

    sc = REP.scorecard(db_path=db_file, now=(T0_MS + 20_000) / 1000.0)
    assert len(sc["strats"]) == 2
    assert sc["strats"][0]["key"] == "V16"
    assert sc["strats"][1]["key"] == "V17"
    assert sc["strats"][0]["today"]["trades"] == 1

    out_zip = REP.export_zip(db_file, zip_file)
    assert os.path.exists(out_zip)
    utc_ms_re = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")
    with zipfile.ZipFile(out_zip, "r") as zf:
        names = set(zf.namelist())
        expected = {
            "config.json", "summary.json", "candidate_decisions.csv", "swaps.csv",
            "quotes.csv", "signals.csv", "simulated_fills.csv", "fees_latency.csv",
            "failed_attempts.csv", "exit_reasons.csv", "unresolved_positions.csv",
        }
        assert expected.issubset(names)
        fills_csv = zf.read("simulated_fills.csv").decode("utf-8")
        rows = list(csv.DictReader(io.StringIO(fills_csv)))
        assert len(rows) == 3
        mints_in_csv = {r["mint"] for r in rows}
        assert MINT_A in mints_in_csv and MINT_B in mints_in_csv  # full mint addresses
        for r in rows:
            assert utc_ms_re.match(r["signal_utc"])
            assert utc_ms_re.match(r["buy_fill_utc"])
        # Zero secrets
        for name in names:
            txt = zf.read(name).decode("utf-8").upper()
            for pat in REP.SECRET_SUBSTRINGS:
                assert pat not in txt
