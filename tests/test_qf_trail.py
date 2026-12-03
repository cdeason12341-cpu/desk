"""DECISION 152 (owner t844u): Quick Flip trailing take-profit (T834 best cell: arm +45%, trail 10%, floor at the arm)."""
import asyncio
import config
import strat_f as SF
from tests.helpers import run
from tests.test_a_loop import _setup, _o, _sells, _yield, M
from tests.test_quick_flip import _qf_live, _qbuy

T20 = 1000.0 + 20 * 60
O = {"entry_price": 1.0, "filled_at": 1000.0, "ts": 990.0, "lamports": 140_000_000}


def _qf(arm=45, trail=10, band=0):
    c, *_ = _setup()
    _qf_live(c)
    for k, v in (("qf.max_hold_min", 20), ("qf.tp_pct", 30), ("qf.time_exit_hold_band_pct", band),
                 ("qf.trail_arm_pct", arm), ("qf.trail_pct", trail)):
        c.s.set(k, v, source="owner-chat t844u", force=True)
    return SF.sv(c.s, SF.QF)


def tick(s, px, now, st, live=True):
    st["live"] = live
    return SF.exit_check(s, O, px, now, st)


def test_settings_protected_hotloaded_default_off():
    c, *_ = _setup()
    assert c.s["qf.trail_arm_pct"] == 0 and c.s["qf.trail_pct"] == 10
    for k in ("qf.trail_arm_pct", "qf.trail_pct"):
        assert k in config.PROTECTED and k in config.HOTLOAD_PROTECTED
    assert SF.trail_cfg(SF.sv(c.s, SF.QF)) == (0.0, 0.0)
    assert SF.trail_cfg(SF.sv(c.s, SF.F)) == (0.0, 0.0)          # Wide Dip / Hot Dip have no such keys
    assert SF.trail_cfg(SF.sv(c.s, SF.HD)) == (0.0, 0.0)
    for v in (0, 45, 1000):
        c.s.set("qf.trail_arm_pct", v, source="owner-chat t844u", force=True)


def test_off_is_old_fixed_tp():
    for arm, tr in ((0, 10), (45, 0)):
        s = _qf(arm, tr)
        st = {}
        assert tick(s, 1.31, 1100, st) is None
        assert tick(s, 1.31, 1104, st) == "tp"                  # resting GMGN TP missed: desk backup at +30 as before


def test_on_no_sale_at_tp_pct_and_arms_at_arm():
    s = _qf()
    st = {}
    for i in range(30):                                          # +30..+44% for a long time: nothing sells, nothing armed
        assert tick(s, 1.30 + i * 0.004, 1100 + 10 * i, st) is None
    assert not st.get("armed")
    assert tick(s, 1.45, 1500, st) is None and st["armed"]       # first reach of +45%: armed, no sale


def test_floor_sells_at_arm_level_when_it_falls_back():
    s = _qf()
    st = {}
    tick(s, 1.47, 1500, st)
    assert tick(s, 1.46, 1501, st) is None                       # peak 1.47: trail level 1.323 < floor 1.45
    assert tick(s, 1.451, 1502, st) is None
    assert tick(s, 1.449, 1503, st) == "trail"                   # back through +45%: sell


def test_trail_is_10_pct_under_peak_above_floor():
    s = _qf()
    st = {}
    for px in (1.5, 1.8, 2.0):
        assert tick(s, px, 1500, st) is None
    assert SF.trail_stop_px(1.0, 2.0, 45, 10) == 1.8
    assert tick(s, 1.81, 1501, st) is None
    assert tick(s, 1.79, 1502, st) == "trail"
    st2 = {}
    tick(s, 3.0, 1500, st2)                                      # one jump straight to +200%: trail from there
    assert tick(s, 2.75, 1501, st2) is None and tick(s, 2.69, 1502, st2) == "trail"


def test_dex_or_quote_price_never_arms_raises_peak_or_sells():
    s = _qf()
    st = {}
    assert tick(s, 3.0, 1500, st, live=False) is None
    assert not st.get("armed") and not st.get("peak")
    assert tick(s, 1.0, 1501, st, live=False) is None
    tick(s, 1.5, 1502, st, live=True)
    assert tick(s, 5.0, 1503, st, live=False) is None            # a dex spike does not lift the peak
    assert st["peak"] == 1.5
    assert tick(s, 1.3, 1504, st, live=False) is None            # nor does a dex dip sell (the drain check handles a dead pool)
    assert tick(s, 1.3, 1505, st, live=True) == "trail"


def test_max_hold_backstop_unchanged_with_trail_on():
    s = _qf()
    st = {}
    assert tick(s, 0.9, T20 - 1, st) is None
    assert tick(s, 0.9, T20, st) == "maxhold"                    # band 0: the 20m sell is the old one, whatever the P&L
    st = {}
    tick(s, 1.8, 1500, st)
    assert tick(s, 1.8, T20, st) == "maxhold"                    # still the 20m time sell (in profit) even when armed


def test_sell_frozen_bag_never_uses_trail():
    s = _qf()
    o = dict(O, repair="market_sell failed ... sell_frozen")
    assert SF.trail_cfg(s, o) == (0.0, 0.0)
    st = {"live": True}
    assert SF.exit_check(s, o, 9.0, 1500, st) is None and not st.get("armed")


def test_conditions_resting_tp_removed_only_when_trail_on():
    on = _qf()
    kinds = [x["order_type"] for x in SF.conditions(on, 140_000_000)]
    assert kinds == ["loss_stop"]                                # the -95% backstop stays; no resting +30% profit_stop
    off = _qf(0, 10)
    assert [x["order_type"] for x in SF.conditions(off, 140_000_000)] == ["profit_stop", "loss_stop"]
    assert "trailing take-profit" in SF.exits_text(on) and "resting GMGN take-profit" in SF.exits_text(off)


def _open(monkeypatch, arm=45, trail=10):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, ch = _setup()
    _qf_live(c)
    for k, v in (("qf.tp_pct", 30), ("qf.trail_arm_pct", arm), ("qf.trail_pct", trail)):
        c.s.set(k, v, source="owner-chat t844u", force=True)
    assert _qbuy(t)["status"] == "open"
    return c, clock, t, fc, _o(c)


def _feed(t, o, mult, src="pool"):
    async def px(rows, pairs=None):
        return {r["id"]: (o["entry_price"] * mult, src) for r in rows}
    t.exit_prices = px


def test_trader_arms_notifies_once_then_floor_sells(monkeypatch):
    c, clock, t, fc, o = _open(monkeypatch)
    for m in (1.31, 1.36):                                       # old TP zone: no sell
        _feed(t, o, m); run(t.trail_once()); clock.t += 5
    assert _sells(fc) == [] and not [x for x in c.notifier.sent if "armed" in x["text"]]
    for m in (1.46, 1.55, 1.52):
        _feed(t, o, m); run(t.trail_once()); clock.t += 2
    armed = [x["text"] for x in c.notifier.sent if x["text"].startswith("Quick Flip: trailing TP armed on")]
    assert len(armed) == 1 and _sells(fc) == []                  # one push, still holding
    assert _o(c)["peak"] >= o["entry_price"] * 1.55 - 1e-12      # peak persisted from live ticks
    _feed(t, o, 1.40); run(t.trail_once())                       # 1.55 * 0.9 = 1.395 and floor 1.45: below the floor -> sell
    assert len(_sells(fc)) == 1 and _o(c)["exit_reason"] == "qf trail"
    sold = [x["text"] for x in c.notifier.sent if x["text"].startswith("Quick Flip: trailing TP sold Cat")]
    assert len(sold) == 1


def test_trader_dex_spike_does_not_arm(monkeypatch):
    c, clock, t, fc, o = _open(monkeypatch)
    for m in (2.0, 2.0, 0.5):
        _feed(t, o, m, src="dex"); run(t.trail_once()); clock.t += 5
    assert _sells(fc) == [] and not [x for x in c.notifier.sent if "armed" in x["text"]]


def test_trader_armed_push_not_repeated_after_restart(monkeypatch):
    c, clock, t, fc, o = _open(monkeypatch)
    _feed(t, o, 1.5); run(t.trail_once())
    t._f_state.clear(); t._trail_seen.clear()                    # what a restart forgets
    _feed(t, o, 1.5); run(t.trail_once())
    assert len([x for x in c.notifier.sent if "trailing TP armed" in x["text"]]) == 1
