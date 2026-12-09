"""DECISION 197: MOMENTUM_V1 pure logic (no network)."""
import os, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("MOM_DB", ":memory:")
import momentum_v1 as M


def bars10(hi=1.0, lo=0.9, v=100.0):
    return [dict(h=hi, l=lo, c=(hi + lo) / 2, v=v) for _ in range(10)]


def test_reference_excludes_signal_and_range():
    r = M.reference(bars10(1.0, 0.9))
    assert r["hi"] == 1.0 and abs(r["range_pct"] - 11.11) < 0.1 and r["avg_v"] == 100.0
    assert M.reference(bars10()[:9]) is None


def feat(**k):
    f = dict(breakout_pct=2.0, range_pct=10.0, vol_x=2.0, chg5=1.0, liq=30000, mc=100000, age_min=120,
             buy_share=60, buyers=10, buyers_prev=5, liq_k_chg=0.5)
    f.update(k)
    return f


def test_score_components_and_missing_data():
    s, c = M.score(feat(), 1.0)
    assert s == 90 and c["vol_2_5x"] == 0
    s, c = M.score(feat(vol_x=3.0), 1.0)
    assert s == 100
    s, c = M.score(feat(buy_share=None, buyers=None, liq_k_chg=None), 1.0)
    assert s == 60 and c["buy_share"] == 0 and c["buyers_rising"] == 0 and c["liq_stable"] == 0


def test_variants():
    assert M.variant_check(feat(), M.VARIANTS["A"]) == []
    assert "no_breakout" in M.variant_check(feat(), M.VARIANTS["B"])          # B needs 3%
    assert M.variant_check(feat(breakout_pct=3.5, vol_x=2.1), M.VARIANTS["B"]) == []
    assert "extended_gt8" in M.variant_check(feat(breakout_pct=9), M.VARIANTS["A"])
    assert "range_gt20" in M.variant_check(feat(range_pct=25), M.VARIANTS["A"])
    assert "vol_unobserved" in M.variant_check(feat(vol_x=None), M.VARIANTS["A"])
    assert "liq_low" in M.variant_check(feat(liq=20000), M.VARIANTS["A"])
    assert M.variant_check(feat(liq=20000, breakout_pct=0.6, vol_x=1.3), M.VARIANTS["D"]) == []
    assert "safety" in M.variant_check(feat(), M.VARIANTS["A"], safety_ok=False)


def test_trades_to_bars_and_windows():
    now = 10_000.0
    tr = [dict(ts=now - 30, px=1.0, usd=10, side="buy", wallet="a"), dict(ts=now - 20, px=1.1, usd=5, side="sell", wallet="b"),
          dict(ts=now - 400, px=0.9, usd=7, side="buy", wallet="c")]
    b = M.bars_from_trades(tr, now)
    m = M.minute(now - 30)
    assert b[M.minute(now - 20)]["v"] >= 5
    w = M.window_stats(tr, now, now - 700)
    assert w["last60"]["v"] == 15 and w["last60"]["buyers"] == 1 and w["prev5m"]["buyers"] == 1
    assert M.window_stats(tr, now, now - 100)["last5m"] is None      # not covered -> None, never guessed


def test_exit_profiles():
    t = 0
    e = M.Exit("P1", 1.0, t)
    assert e.step(1.05, 1) == [] and e.step(1.11, 2)[0][0] == "tp"
    e = M.Exit("P1", 1.0, t)
    r = e.step(0.80, 1)[0]
    assert r[0] == "stop" and r[2] == 0.80            # fills at the observed crash price, not -5%
    e = M.Exit("P5", 1.0, t)
    assert e.step(1.10, 1) == []                       # arming tick never sells
    assert e.step(1.20, 2) == [] and e.step(1.13, 3)[0][0] == "trail"
    e = M.Exit("P4", 1.0, t)
    ev = e.step(1.12, 1)
    assert ev[0][0] == "partial_tp" and abs(e.left - 0.5) < 1e-9
    assert e.step(1.30, 2) == [] and e.step(1.20, 3)[0][:2] == ("trail", 0.5)
    e = M.Exit("MIRROR", 1.0, t)
    assert e.step(1.0, M.MAX_HOLD_S + 1)[0][0] == "max_hold"
    e = M.Exit("MIRROR", 1.0, t)                       # live desk trail: never sells under +10% once armed
    assert e.step(1.11, 1) == [] and e.step(1.12, 2) == [] and e.step(1.099, 3)[0][0] == "trail"


def test_retest():
    r = M.Retest(1.0, 0)
    assert r.step(1.04, 1, True) is None
    assert r.step(1.005, 2, True) is None              # pulled back to the level
    assert r.step(1.02, 3, True) == "enter"
    r = M.Retest(1.0, 0)
    assert r.step(0.94, 1, True) == "cancel_below"
    r = M.Retest(1.0, 0)
    assert r.step(1.03, 301, True) == "expired"


def test_db_schema():
    con = M.open_db(":memory:")
    M.ins(con, "evals", {"ts": 1.0, "mint": "x", "variants": "{}"})
    assert con.execute("SELECT COUNT(*) FROM evals").fetchone()[0] == 1
