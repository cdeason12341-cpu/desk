"""DECISION 149 (owner t831u-t833u): Quick Flip 20-minute exit keeps holding inside the -band%..break-even window; frozen bags are not Open."""
import config
import strat_f as SF
from tests.helpers import run
from tests.test_a_loop import _setup
from tests.test_quick_flip import _qf_live

T20 = 1000.0 + 20 * 60
O = {"entry_price": 1.0, "filled_at": 1000.0, "ts": 990.0, "lamports": 140_000_000}


def _qf(band):
    c, *_ = _setup()
    _qf_live(c)
    c.s.set("qf.max_hold_min", 20, source="owner-chat t833u", force=True)
    c.s.set("qf.tp_pct", 30, source="owner-chat t833u", force=True)
    c.s.set("qf.time_exit_hold_band_pct", band, source="owner-chat t833u", force=True)
    return SF.sv(c.s, SF.QF)


def test_setting_default_zero_protected_hotloaded():
    c, *_ = _setup()
    assert c.s["qf.time_exit_hold_band_pct"] == 0
    assert "qf.time_exit_hold_band_pct" in config.PROTECTED and "qf.time_exit_hold_band_pct" in config.HOTLOAD_PROTECTED
    assert config.ALIASES["qf hold band"] == "qf.time_exit_hold_band_pct"


def test_off_is_old_behavior():
    s = _qf(0)
    for px in (0.5, 0.95, 1.0, 1.2):
        assert SF.exit_check(s, O, px, T20, {}) == "maxhold"


def test_fee_estimate_breakeven_above_zero():
    s = _qf(10)
    assert SF.net_ret_after_fees(s, O, 1.0) < -0.035            # fees both sides + 2 swaps' priority/tip: price flat is about -3.7% net
    assert SF.net_ret_after_fees(s, O, 1.04) > 0 > SF.net_ret_after_fees(s, O, 1.03)


def test_band_holds_then_sells_on_profit_or_deep_drop():
    s = _qf(10)
    st = {}
    assert SF.exit_check(s, O, 0.97, T20 - 1, st) is None        # before 20m: nothing
    assert SF.exit_check(s, O, 0.97, T20, st) is None            # -3% price (~-6.6% net): inside the band, keep holding
    assert SF.exit_check(s, O, 0.94, T20 + 60, st) is None       # ~-9.5% net still inside
    assert SF.exit_check(s, O, 1.05, T20 + 120, st) == "maxhold"   # in profit after fees: sell
    st = {}
    assert SF.exit_check(s, O, 0.97, T20 + 5, st) is None
    assert SF.exit_check(s, O, 0.92, T20 + 65, st) == "maxhold"  # crossed -10% net after the 20 min: sell
    assert SF.exit_check(s, O, 0.80, T20, {}) == "maxhold"       # worse than -10% at 20m: sell as now
    assert SF.exit_check(s, O, 1.03, T20, {}) is None            # +3% price is still negative after fees: hold
    assert SF.exit_check(s, O, 1.05, T20, {}) == "maxhold"       # in profit at 20m: sell as now


def test_tp_and_stop_unchanged_with_band():
    s = _qf(10)
    st = {}
    assert SF.exit_check(s, O, 1.31, 1100, st) is None
    assert SF.exit_check(s, O, 1.31, 1104, st) == "tp"


def test_hot_and_wide_dip_never_see_the_band():
    c, *_ = _setup()
    assert SF.hold_band_pct(SF.sv(c.s, SF.HD)) == 0 and SF.hold_band_pct(c.s) == 0


def test_frozen_bags_are_not_open_in_scorecard():
    c, *_ = _setup()
    _qf_live(c)
    import quick_flip as QF
    c.db.c.executescript(SF.QF.schema())
    for i, rep in ((1, "market_sell failed: x sell_frozen"), (2, None)):
        c.db.c.execute("INSERT INTO gmgn_orders (id, ts, night, mode, mint, name, status, size_usd, entry_price, a_kind, repair, lamports) "
                       "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (i, 1000.0 + i, c.night, "LIVE", f"m{i}", f"c{i}", "open", 10, 1.0, "qf", rep, 1))
    d = QF.scorecard(c)
    assert [o["id"] for o in d["open"]] == [2] and [o["id"] for o in d["frozen"]] == [1]
    assert d["openCostUsd"] == 10
