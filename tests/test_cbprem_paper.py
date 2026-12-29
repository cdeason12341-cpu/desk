"""Tests for the Coinbase premium paper engine (D224)."""
import math
import os
import random
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import cbprem_paper_core as C
import cbprem_paper as P
import cbprem_paper_report as R

H, D = C.H, C.D
FRI = 1798761600          # 2027-01-01 00:00 UTC, a Friday
TUE = FRI - 3 * D


@pytest.fixture
def con(tmp_path):
    c = C.connect(str(tmp_path / "t.db"))
    yield c
    c.close()


def fill_spot(con, end, prem_fn, days=110):
    """Spot history up to (excluding) 'end'. prem_fn(day_index_from_end) -> premium."""
    rows = []
    for k in range(days * 24):
        ts = end - days * D + k * H
        p = prem_fn((end - ts - 1) // D)
        rows += [("bn", ts, 100.0), ("cb", ts, 100.0 * (1 + p))]
    con.executemany("INSERT OR REPLACE INTO spot VALUES(?,?,?)", rows)
    for s in ("cb", "bn"):
        C.meta_set(con, "fetched:" + s, end + 10 * D)
    con.commit()


def rising(k):
    return 0.001 - k * 1e-5


def falling(k):
    return k * 1e-5


def bars(con, a, b, px=100.0, rate=0.0):
    for h in range(a, b, H):
        con.execute("INSERT OR REPLACE INTO perp VALUES(?,?,?,?,?)", (h, px, px, px, px))
        if rate is not None:
            con.execute("INSERT OR REPLACE INTO funding VALUES(?,?)", (h, rate))
    C.meta_set(con, "fetched:perp", b + 120)
    con.commit()


def force(con, day, side):
    con.execute("INSERT OR REPLACE INTO signals VALUES(?,0,0,0,0,?,24,0)", (day, side))
    con.commit()


def test_constants_match_backtest():
    assert (C.MA_DAYS, C.BASE_DAYS, C.NEED_DAYS) == (7, 90, 96)
    assert C.COST_SIDE == 0.001 and C.LEVERAGE == 1.0 and C.START_EQUITY == 1000 and C.MAINT == 0.025
    assert C.FILL_LAG == H


def test_weekly_rebalance_is_friday():
    assert C.is_rebalance(FRI) and C.is_rebalance(C.T0) and C.is_rebalance(FRI + 7 * D)
    assert not any(C.is_rebalance(FRI + k * D) for k in range(1, 7))


def test_daily_premium_mean_and_gaps():
    bn = {TUE + k * H: 100.0 for k in range(24)}
    cb = {TUE + k * H: 101.0 for k in range(24)}
    del cb[TUE + 5 * H]          # forward-filled
    del bn[TUE + 6 * H]          # skipped
    p, n = C.daily_premiums(cb, bn)[TUE]
    assert n == 23 and p == pytest.approx(0.01)


def test_signal_matches_reference():
    rnd = random.Random(7)
    p = [rnd.gauss(0, 1e-3) for _ in range(96)]
    daily = {TUE - (95 - i) * D: (v, 24) for i, v in enumerate(p)}
    m = [sum(p[i:i + 7]) / 7 for i in range(90)]
    mu = sum(m) / 90
    sd = math.sqrt(sum((x - mu) ** 2 for x in m) / 89)
    s = C.compute_signal(daily, TUE)
    assert s["m7"] == pytest.approx(m[-1]) and s["base"] == pytest.approx(mu)
    assert s["z"] == pytest.approx((m[-1] - mu) / sd)
    assert s["side"] == (1 if m[-1] > mu else -1)


def test_signal_needs_96_days_and_tie_is_short():
    daily = {TUE - i * D: (0.0, 24) for i in range(95)}
    assert C.compute_signal(daily, TUE) is None
    daily[TUE - 95 * D] = (0.0, 24)
    assert C.compute_signal(daily, TUE)["side"] == -1


def test_signal_waits_for_day_close_and_data(con):
    fill_spot(con, TUE, rising)
    assert C.ensure_signal(con, TUE - D, TUE - 1) is None
    C.meta_set(con, "fetched:bn", TUE - 10)
    assert C.ensure_signal(con, TUE - D, TUE + 300) is None
    C.meta_set(con, "fetched:bn", TUE + 300)
    con.execute("DELETE FROM spot WHERE src='cb' AND ts=?", (TUE - H,))
    assert C.ensure_signal(con, TUE - D, TUE + 300) is None
    assert C.ensure_signal(con, TUE - D, TUE + C.DATA_GRACE)["side"] == 1


def test_start_long_and_cost(con):
    fill_spot(con, TUE, rising)
    st = C.start(con, TUE + 5 * H + 100, 100.0)
    assert st["side"] == 1 and st["units"] == pytest.approx(10.0)
    assert st["eq"] == pytest.approx(999.0) and st["cursor"] == TUE + 6 * H


def test_funding_sign(con):
    fill_spot(con, TUE, falling)
    st = C.start(con, TUE + 5 * H, 100.0)
    assert st["side"] == -1
    bars(con, TUE + 6 * H, TUE + 7 * H, rate=0.0001)
    st = C.advance(con, TUE + 7 * H + 120)
    assert st["eq"] == pytest.approx(999.1)      # short receives positive funding
    assert con.execute("SELECT funding FROM trades").fetchone()[0] == pytest.approx(-0.1)


def test_missing_funding_waits_then_estimates(con):
    fill_spot(con, TUE, rising)
    C.start(con, TUE + 5 * H, 100.0)
    con.execute("INSERT INTO funding VALUES(?,?)", (TUE + 5 * H, 0.0002))
    bars(con, TUE + 6 * H, TUE + 7 * H, rate=None)
    st = C.advance(con, TUE + 6 * H + 120)
    assert not st["opened"]
    st = C.advance(con, TUE + 6 * H + C.FUNDING_GRACE)
    assert st["opened"] and st["eq"] == pytest.approx(998.8)
    assert con.execute("SELECT estimated FROM funding_paid").fetchone()[0] == 1


def test_flip_at_0100_utc(con):
    fill_spot(con, TUE, rising)
    C.start(con, TUE + 22 * H, 100.0)
    force(con, TUE, -1)
    bars(con, TUE + 23 * H, TUE + D + 3 * H, px=110.0)
    st = C.advance(con, TUE + D + 1800)
    assert st["side"] == 1                       # signal known, fill waits an hour
    st = C.advance(con, TUE + D + H + 120)
    eq = 1099.0
    assert st["side"] == -1 and st["units"] == pytest.approx(-eq / 110)
    assert st["eq"] == pytest.approx(eq - (1100 + eq) * 0.001)
    old, new = con.execute("SELECT * FROM trades ORDER BY id").fetchall()
    assert old["status"] == "closed" and old["exit_ts"] == TUE + D + H
    assert old["pnl"] == pytest.approx(100 - 1 - 1.1)
    assert old["pnl"] + new["pnl"] == pytest.approx(st["eq"] - 1000)


def test_hold_between_and_weekly_resize(con):
    fill_spot(con, FRI - D, rising)
    C.start(con, FRI - D - 2 * H, 100.0)
    force(con, FRI - 2 * D, 1)
    force(con, FRI - D, 1)
    bars(con, FRI - D - H, FRI + 3 * H, px=120.0)
    st = C.advance(con, FRI + 3 * H + 120)
    reasons = [r[0] for r in con.execute("SELECT reason FROM fills ORDER BY id")]
    assert reasons == ["start", "weekly"]
    assert st["units"] == pytest.approx(1199 / 120)
    assert con.execute("SELECT COUNT(*) FROM trades").fetchone()[0] == 1


def test_advance_is_idempotent(con):
    fill_spot(con, TUE, rising)
    C.start(con, TUE + 5 * H, 100.0)
    bars(con, TUE + 6 * H, TUE + 10 * H, px=105.0, rate=0.0001)
    a = C.advance(con, TUE + 10 * H + 120)
    b = C.advance(con, TUE + 10 * H + 120)
    assert a == b and con.execute("SELECT COUNT(*) FROM funding_paid").fetchone()[0] == 4


def test_gap_bar_carries_price(con):
    fill_spot(con, TUE, rising)
    C.start(con, TUE + 5 * H, 100.0)
    bars(con, TUE + 5 * H, TUE + 9 * H)
    con.execute("DELETE FROM perp WHERE ts=?", (TUE + 7 * H,))
    st = C.advance(con, TUE + 9 * H + 120)
    assert st["cursor"] == TUE + 9 * H and st["eq"] == pytest.approx(999.0)


def test_liquidation(con):
    fill_spot(con, TUE, falling)
    C.start(con, TUE + 5 * H, 100.0)
    bars(con, TUE + 6 * H, TUE + 8 * H)
    con.execute("UPDATE perp SET h=210 WHERE ts=?", (TUE + 6 * H,))
    st = C.advance(con, TUE + 8 * H + 120)
    assert st["liquidated"] and st["eq"] == 0 and st["units"] == 0


def test_parse_product():
    d = {"price": "100", "mid_market_price": "101",
         "future_product_details": {"funding_rate": "0.000015", "funding_time": "2027-01-01T00:00:00Z", "funding_interval": "3600s"}}
    assert P.parse_product(d) == (101.0, FRI, 0.000015)
    d["future_product_details"]["funding_rate"] = ""
    assert P.parse_product(d) == (101.0, None, None)


def test_fetchers_drop_open_and_empty_bars(monkeypatch):
    now = TUE + 2 * H + 100
    monkeypatch.setattr(P, "get", lambda u: [[(TUE + k * H) * 1000, "1", "1", "1", "100", v] for k, v in ((0, "5"), (1, "0"), (2, "5"))])
    assert P.fetch_bn(TUE, now) == {TUE: 100.0}
    monkeypatch.setattr(P, "get", lambda u: [[TUE + k * H, 1, 1, 1, 100, 1] for k in (2, 1, 0)])
    assert P.fetch_cb(TUE, now) == {TUE: 100.0, TUE + H: 100.0}
    monkeypatch.setattr(P, "get", lambda u: None)
    assert P.fetch_bn(TUE, now) is None


def test_step_end_to_end_and_report(con, monkeypatch):
    now = TUE + 5 * H + 100
    hours = range(TUE - 100 * D, TUE + 5 * H, H)
    monkeypatch.setattr(P, "fetch_bn", lambda s, n: {h: 100.0 for h in hours})
    monkeypatch.setattr(P, "fetch_cb", lambda s, n: {h: 100.0 * (1 + rising((TUE - h) // D)) for h in hours})
    monkeypatch.setattr(P, "fetch_perp", lambda s, n: {h: (100.0,) * 4 for h in range(s, n, H)})
    monkeypatch.setattr(P, "get", lambda u: {"price": "100", "future_product_details": {"funding_rate": "0.00001", "funding_time": P.iso(TUE + 5 * H)}})
    P.step(con, now)
    P.step(con, now + 300)
    assert con.execute("SELECT COUNT(*) FROM fills").fetchone()[0] == 1
    out = R.render(con, now + 300)
    assert "Signal: LONG" in out and "999.00" in out and "all-time -1.00" in out


def test_reset_8am_ct():
    assert R.reset_ts(FRI + 15 * H) == FRI + 14 * H      # 8 AM CST = 14:00 UTC
    assert R.reset_ts(FRI + 13 * H) == FRI - 10 * H


def test_no_trading_or_secret_imports():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for f in ("cbprem_paper.py", "cbprem_paper_core.py", "cbprem_paper_report.py"):
        src = open(os.path.join(root, f)).read().lower()
        for bad in ("import gmgn", "secrets_store", "import telegram", "import webpush", "import live_api", "api_key", "desk.db"):
            assert bad not in src
