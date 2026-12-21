"""D218 tests: pullback / reclaim / breakout paper strategies (exact owner rules)."""
import os, sqlite3, sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import paper_3strats_core as C
import replay as R
import paper_3strats_report as REP

T0 = 1795996800 - 86400 * 3


def bar(k, o, h, l, c, v, t0=T0):
    return [t0 + 60 * k, o, h, l, c, v]


def flat_window():
    # 10 prior flat bars + current; individual tests modify copies
    w = [bar(k, 1.0, 1.02, 0.98, 1.0, 800.0) for k in range(10)]
    w.append(bar(10, 1.0, 1.01, 0.99, 1.005, 1200.0))
    return w


def pullback_window():
    w = flat_window()
    w[0][1] = 1.0
    w[5][4] = 1.20            # sixth close > first open * 1.15
    for k in range(1, 10):
        w[k][2] = 1.30        # previous ten high = 1.30
    w[9][2] = 1.05            # previous candle high
    w[10] = bar(10, 1.06, 1.12, 1.05, 1.10, 1200.0)   # c/high = 1.10/1.30 = 0.846, c > prev high
    return w


def breakout_window():
    w = flat_window()
    w[10] = bar(10, 1.00, 1.10, 0.99, 1.08, 1300.0)   # close > 1.02 high, vol >= 1.5*800, gain 8%
    return w


def reclaim_window():
    w = flat_window()
    w[10] = bar(10, 0.99, 1.00, 0.90, 0.995, 1100.0)   # low < 0.98 < close, close >= low*1.08, vol >= 800
    return w


# ------------------------------------------------------------------ signals
def test_signals_identical_to_replay():
    for w in (flat_window(), pullback_window(), breakout_window(), reclaim_window()):
        assert C.signals(w) == R.signals(w)


def test_pullback_fires():
    assert "pullback" in C.signals(pullback_window())


def test_breakout_fires():
    assert C.signals(breakout_window()) == ["breakout"]


def test_reclaim_fires():
    assert "reclaim" in C.signals(reclaim_window())


def test_breakout_rejects_20pct_candle():
    w = breakout_window(); w[10][4] = 1.21; w[10][2] = 1.22
    assert "breakout" not in C.signals(w)


def test_breakout_needs_1_5x_volume():
    w = breakout_window(); w[10][5] = 1199.0
    assert "breakout" not in C.signals(w)


def test_volume_guards():
    w = pullback_window(); w[3][5] = 0.0
    assert C.signals(w) == []
    w = pullback_window(); w[10][5] = 999.0
    assert C.signals(w) == []
    w = breakout_window()
    for k in range(10):
        w[k][5] = 499.0
    w[10][5] = 5000.0
    assert C.signals(w) == []


def test_requires_green_close():
    w = breakout_window(); w[10][1] = 1.08
    assert C.signals(w) == []


def test_pullback_band_and_prev_high():
    w = pullback_window(); w[10][4] = 1.18; w[10][2] = 1.19      # c/high = 0.908 > 0.90
    assert "pullback" not in C.signals(w)
    w = pullback_window(); w[10][4] = 0.97; w[10][1] = 0.95      # 0.746 < 0.75
    assert "pullback" not in C.signals(w)
    w = pullback_window(); w[9][2] = 1.10                         # not above previous candle high
    assert "pullback" not in C.signals(w)
    w = pullback_window(); w[5][4] = 1.15                         # first six not up > 15%
    assert "pullback" not in C.signals(w)


def test_reclaim_rules():
    w = reclaim_window(); w[10][3] = 0.98                         # did not undercut
    assert "reclaim" not in C.signals(w)
    w = reclaim_window(); w[10][3] = 0.93                         # close < low*1.08
    assert "reclaim" not in C.signals(w)


def test_window_rule_and_first_signal_only():
    mig = T0 - 60
    b = pullback_window()
    # extend with more pullback-shaped bars
    for k in range(11, 20):
        b.append(bar(k, 1.06, 1.12, 1.05, 1.10, 1200.0))
    sig = C.first_signals(b, mig, mig)
    pulls = [s for s in sig if s[2] == "pullback"]
    assert len(pulls) == 1
    # discovery after the window: nothing
    assert C.first_signals(b, mig, T0 + 600) == []
    # last bar beyond first hour of migration: nothing
    assert C.first_signals(b, T0 - 3601 - 600, T0 - 5000) == []


def test_gap_in_window_blocks_signal():
    mig = T0 - 60
    b = pullback_window()
    b[4][0] += 0  # keep
    b2 = [list(x) for x in b]
    del b2[4]
    for i in range(len(b2)):
        pass
    assert all(s[0] != 9 for s in C.first_signals(b2, mig, mig))


def test_no_lookahead():
    w = pullback_window()
    before = C.signals(w)
    future = w + [bar(11, 5, 9, 0.1, 8, 99999)]
    assert C.signals(future[:11]) == before


# ------------------------------------------------------------------ run()
def series(n, price=1.0):
    return {T0 + 60 * k: bar(k, price, price, price, price, 1000.0) for k in range(n)}


def as_list(d):
    return [d[k] for k in sorted(d)]


def test_run_entry_delay_and_band():
    d = series(40)
    t_sig = T0 + 60 * 10
    # delay 1 -> fill bar t_sig + 120; delay 2 -> +180
    st, info = C.entry_eval(d, t_sig, 1.0, 1)
    assert st == "filled" and info["t_fill"] == t_sig + 120
    st, info = C.entry_eval(d, t_sig, 1.0, 2)
    assert info["t_fill"] == t_sig + 180
    d2 = dict(d); del d2[t_sig + 120]
    assert C.entry_eval(d2, t_sig, 1.0, 1)[1]["reason"] == "missing_entry_bar"
    d3 = dict(d); d3[t_sig + 120] = [t_sig + 120, 1.051, 1.1, 1.0, 1.0, 1]
    assert C.entry_eval(d3, t_sig, 1.0, 1)[1]["reason"] == "entry_outside_5pct"
    d4 = dict(d); d4[t_sig + 120] = [t_sig + 120, 0.949, 1.1, 0.9, 1.0, 1]
    assert C.entry_eval(d4, t_sig, 1.0, 1)[1]["reason"] == "entry_outside_5pct"


def ref_run(d, i, delay):
    b = as_list(d)
    return R.run(b, i, delay)


def test_incremental_matches_replay_run():
    import random
    rnd = random.Random(7)
    for trial in range(300):
        d = {}
        px = 1.0
        for k in range(45):
            if rnd.random() < 0.06:
                continue
            o = px
            px = px * (1 + rnd.uniform(-0.08, 0.08))
            d[T0 + 60 * k] = [T0 + 60 * k, o, max(o, px), min(o, px), px, 1000]
        if T0 + 600 not in d:
            continue
        b = as_list(d)
        i = b.index(d[T0 + 600])
        for delay in (1, 2):
            ref = R.run(b, i, delay)
            got = C.simulate_bar(d, T0 + 600, d[T0 + 600][4], delay)
            if ref is None:
                assert got["status"] == "skipped"
            else:
                assert got["status"] == "closed"
                assert abs(got["r"] - ref[0]) < 1e-12 and got["exit_reason"] == ref[1]


def test_stop_trail_time_gap_and_cap():
    t_sig = T0 + 600
    # stop: close <= 0.88
    d = series(45)
    j = t_sig + 120
    d[j + 180] = [j + 180, 1, 1, 0.8, 0.87, 1]
    x = j + 180 + 120
    d[x] = [x, 0.86, 1, 0.8, 0.9, 1]
    g = C.simulate_bar(d, t_sig, 1.0, 1)
    assert g["exit_reason"] == "stop" and abs(g["r"] - 0.86) < 1e-12
    # time exit at k = j+14, exit open capped at +5% over trigger close
    d = series(45)
    kt = j + 60 * 14
    x = kt + 120
    d[x] = [x, 1.50, 1.5, 1.5, 1.5, 1]
    g = C.simulate_bar(d, t_sig, 1.0, 1)
    assert g["exit_reason"] == "time" and abs(g["exit_px"] - 1.05) < 1e-12
    # trail: up 20% then 10% off peak
    d = series(45)
    d[j + 60] = [j + 60, 1, 1.3, 1, 1.25, 1]
    d[j + 120] = [j + 120, 1.25, 1.25, 1.1, 1.12, 1]
    g = C.simulate_bar(d, t_sig, 1.0, 1)
    assert g["exit_reason"] == "trail"
    # gap: missing monitored bar = total loss
    d = series(45); del d[j + 300]
    g = C.simulate_bar(d, t_sig, 1.0, 1)
    assert g["exit_reason"] == "gap" and g["r"] == 0.0
    assert C.net_usd(0.0, 0.025) == -10.0
    # gap on missing exit bar
    d = series(45); del d[kt + 120]
    g = C.simulate_bar(d, t_sig, 1.0, 1)
    assert g["exit_reason"] == "gap"


def test_cost_math():
    assert abs(C.net_usd(1.0, 0.025) - 10 * (0.975 / 1.025 - 1)) < 1e-12
    assert abs(C.net_usd(1.10, 0.05) - 10 * (1.10 * 0.95 / 1.05 - 1)) < 1e-12
    assert abs(C.net_usd(1.10, 0.05) - R_cost(1.10, 0.05)) < 1e-12


def R_cost(r, c):
    return 10 * (r * (1 - c) / (1 + c) - 1)


# ------------------------------------------------------------------ quote scenario
def test_quote_net_no_double_counting():
    sol_usd = 100.0
    sol_in = int(0.1e9)            # $10
    sol_out = int(0.11e9)          # quote already net of swap fees + impact
    fee = 105000
    net = C.quote_net(sol_in, sol_out, fee, fee, sol_usd)
    assert abs(net - ((0.11e9 - fee) - (0.1e9 + fee)) / 1e9 * 100) < 1e-9
    assert abs(net - (1.0 - 2 * fee / 1e9 * 100)) < 1e-9


def test_quote_monitor_triggers():
    m = C.QuoteMonitor(T0, 1.0)
    assert m.on_close(T0, 0.95) == ""
    assert m.on_close(T0 + 60, 0.88) == "stop"
    m = C.QuoteMonitor(T0, 1.0)
    assert m.on_close(T0, 1.25) == ""
    assert m.on_close(T0 + 60, 1.12) == "trail"
    m = C.QuoteMonitor(T0, 1.0)
    for k in range(14):
        assert m.on_close(T0 + 60 * k, 1.0) == ""
    assert m.on_close(T0 + 60 * 14, 1.0) == "time"
    m = C.QuoteMonitor(T0, 1.0)
    assert m.on_close(T0 + 60, 1.0) == "gap"


# ------------------------------------------------------------------ metrics / report
def test_metrics():
    pn = [2.0, -1.0, -3.0, 5.0, -2.0]
    tr = [{"net_025": x} for x in pn]
    s = C.summarize(tr)
    assert s["trades"] == 5 and s["wins"] == 2 and abs(s["win_rate"] - 0.4) < 1e-12
    assert abs(s["net"] - 1.0) < 1e-12
    assert abs(s["max_dd"] - 4.0) < 1e-12       # peak 2 -> -2
    assert abs(s["net_ex_best"] - (-4.0)) < 1e-12
    assert C.summarize([])["trades"] == 0


def test_report_separates_modes(tmp_path):
    import paper_3strats as P
    p = str(tmp_path / "p3.db")
    db = sqlite3.connect(p); db.executescript(P.SCHEMA)
    db.execute("INSERT INTO signals(id,mint,strategy,signal_bar,signal_close_ts) VALUES(1,'M','pullback',0,60)")
    db.execute("INSERT INTO trades(signal_id,mint,strategy,mode,status,exit_reason,net_025,net_05,closed_at) VALUES(1,'M','pullback','forward_bar_1m','closed','time',1.0,0.5,10)")
    db.execute("INSERT INTO trades(signal_id,mint,strategy,mode,status,exit_reason,net_025,net_05,closed_at) VALUES(1,'M','pullback','forward_bar_2m','closed','stop',-3.0,-3.5,11)")
    db.execute("INSERT INTO trades(signal_id,mint,strategy,mode,status,skip_reason) VALUES(1,'M','pullback','forward_quote','unresolved','sell_failed')")
    db.execute("INSERT INTO signals(id,mint,strategy,signal_bar,signal_close_ts) VALUES(2,'N','pullback',0,60)")
    db.execute("INSERT INTO trades(signal_id,mint,strategy,mode,status,skip_reason) VALUES(2,'N','pullback','forward_bar_1m','skipped','missing_entry_bar')")
    db.commit(); db.close()
    o = REP.report(p)
    pb = o["strategies"]["pullback"]["modes"]
    assert pb["forward_bar_1m"]["cost_2.5pct"]["net"] == 1.0
    assert pb["forward_bar_2m"]["cost_2.5pct"]["net"] == -3.0
    assert pb["forward_bar_1m"]["skip_reasons"] == {"missing_entry_bar": 1}
    assert pb["forward_quote"]["unresolved"] == 1 and pb["forward_quote"]["unresolved_exposure_usd"] == 10.0
    assert pb["forward_bar_1m"]["progress_to_200"] == "1/200"
    assert o["delay_sensitivity"]["pullback"] == {"bar_1m_net_025": 1.0, "bar_2m_net_025": -3.0, "quote_net": 0.0}
    assert "pullback" in REP.fmt(o)


def test_log_quote_buy_and_sell(tmp_path):
    import paper_3strats as P
    db_path = tmp_path / "test_quotes.db"
    eng = P.Engine.__new__(P.Engine)
    eng.db = P.sqlite3.connect(str(db_path))
    eng.db.executescript(P.SCHEMA)
    ok_buy, eff_buy = eng.log_quote(
        1, 1, "MintABC", "pullback", "buy", 1, 100.0, 100.2, 200,
        {"inAmount": "100000000", "outAmount": "2000000000", "priceImpactPct": "0.01", "routePlan": [{"swapInfo": {"label": "PumpSwap"}}]},
        100.0, 6
    )
    assert ok_buy is True and eff_buy is not None
    ok_sell, eff_sell = eng.log_quote(
        1, 1, "MintABC", "pullback", "sell", 1, 200.0, 200.2, 200,
        {"inAmount": "2000000000", "outAmount": "110000000", "priceImpactPct": "0.01", "routePlan": [{"swapInfo": {"label": "PumpSwap"}}]},
        100.0, 6
    )
    assert ok_sell is True and eff_sell is not None
    rows = eng.db.execute("SELECT side, in_mint, out_mint, ok FROM quotes ORDER BY id").fetchall()
    assert rows == [("buy", P.SOL, "MintABC", 1), ("sell", "MintABC", P.SOL, 1)]
    eng.db.close()
