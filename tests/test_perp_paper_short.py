"""Tests for the D222 short-only perp paper books."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import perp_paper_core as C
import perp_paper as P
import perp_paper_report as R

H, D = C.H_MS, C.D_MS
DAY0 = 1_798_000_000_000 - (1_798_000_000_000 % D)


@pytest.fixture
def env(tmp_path, monkeypatch):
    path = str(tmp_path / "s.db")
    con = C.connect(path)
    st = {"now": DAY0 + 60_000, "px": 100.0, "path": path}
    monkeypatch.setattr(P, "now_ms", lambda: st["now"])
    monkeypatch.setattr(P, "ticker", lambda s: (st["px"], st["px"], 0))
    monkeypatch.setattr(P, "fetch_funding", lambda s, limit=20: {})
    eng = P.Engine(con)
    return con, eng, st


def put(con, sym, start, hours, o, h, l, c):
    P.store_bars(con, sym, {start + k * H: (o, h, l, c) for k in range(hours)})


def rows(con, book, status="open"):
    return con.execute("SELECT * FROM positions WHERE book=? AND status=?", (book, status)).fetchall()


def don_setup(con, eng, st, sym, last):
    for k in range(32):
        put(con, sym, DAY0 - (32 - k) * D, 24, 100, 101, 99, 100)
    for sl in ("donchian", "donchian_short"):
        C.meta_set(con, f"lastbar:{sl}:{sym}", DAY0 - D)
    put(con, sym, DAY0, 24, 100, max(101, last), min(99, last), last)
    st["now"], st["px"] = DAY0 + D + 30_000, last


def pp_setup(con, eng, st, sym, bar):
    put(con, sym, DAY0 - 32 * H, 32, 100, 100, 100, 100)
    for sl in ("panic_pump", "panic_pump_short"):
        C.meta_set(con, f"lastbar:{sl}:{sym}", DAY0 - 4 * H)
    put(con, sym, DAY0, 4, *bar)
    st["now"], st["px"] = DAY0 + 4 * H + 30_000, bar[3]


def test_short_books_config(env):
    con, eng, st = env
    b = eng.books
    assert b["short_donchian_1x"].cash == 1000 and b["short_donchian_1x"].lev == 1.0 and b["short_donchian_1x"].slots == 6
    assert b["short_panic_pump_2x"].cash == 1000 and b["short_panic_pump_2x"].lev == 2.0 and b["short_panic_pump_2x"].slots == 4
    assert sum(b[n].cash for n in C.SHORT_BLEND_BOOKS) == 1000
    # original books unchanged
    assert C.BOOKS["donchian_1x"] == ("donchian", 1.0, 6, 500.0)
    assert C.BOOKS["panic_pump_2x"] == ("panic_pump", 2.0, 4, 500.0)
    assert C.BOOKS["donchian_2x"] == ("donchian", 2.0, 6, 1000.0)
    assert C.BLEND_BOOKS == ("donchian_1x", "panic_pump_2x")


def test_side_filter():
    assert C.side_allowed("donchian", 1) and C.side_allowed("panic_pump", -1)
    for sl in C.SHORT_SLEEVES:
        assert C.side_allowed(sl, -1) and not C.side_allowed(sl, 1)


def test_open_signal_refuses_long_on_short_sleeve(env):
    con, eng, st = env
    eng.open_signal("donchian_short", "SOL", 1, 0.1, DAY0 - D, DAY0)
    eng.open_signal("panic_pump_short", "SOL", 1, 0.1, DAY0 - 4 * H, DAY0)
    assert con.execute("SELECT COUNT(*) FROM positions").fetchone()[0] == 0


def test_donchian_long_ignored_short_taken(env):
    con, eng, st = env
    don_setup(con, eng, st, "SOL", 105)
    don_setup(con, eng, st, "BTC", 95)
    eng.process_bars()
    assert {(r["sym"], r["side"]) for r in rows(con, "donchian_1x")} == {("SOL", 1), ("BTC", -1)}
    for n in ("short_donchian_1x", "short_blend_donchian_1x"):
        assert [(r["sym"], r["side"]) for r in rows(con, n)] == [("BTC", -1)]
    assert rows(con, "short_donchian_1x")[0]["margin"] == pytest.approx(1000 / 6)


def test_short_sleeve_independent_of_two_way_busy(env):
    con, eng, st = env
    don_setup(con, eng, st, "SOL", 95)
    eng.set_busy("donchian", "SOL", DAY0 + 5 * D)
    eng.process_bars()
    assert rows(con, "donchian_1x") == []
    assert len(rows(con, "short_donchian_1x")) == 1


def test_donchian_short_channel_exit(env):
    con, eng, st = env
    don_setup(con, eng, st, "SOL", 95)
    eng.process_bars()
    put(con, "SOL", DAY0 + D, 24, 95, 103, 95, 102)
    st["now"], st["px"] = DAY0 + 2 * D + 30_000, 102
    eng.process_bars()
    r = rows(con, "short_donchian_1x", "closed")[0]
    assert r["exit_reason"] == "channel" and r["pnl"] < 0
    assert eng.busy_until("donchian_short", "SOL") > DAY0 + 3 * D


def test_donchian_short_uses_15pct_backstop(env):
    con, eng, st = env
    don_setup(con, eng, st, "SOL", 95)
    eng.process_bars()
    put(con, "SOL", DAY0 + D, 1, 95, 95 * 1.13, 95, 100)   # -13%: inside the 15% Donchian stop
    eng.check_intrabar()
    assert len(rows(con, "short_donchian_1x")) == 1
    put(con, "SOL", DAY0 + D + H, 1, 100, 95 * 1.16, 100, 105)
    eng.check_intrabar()
    r = rows(con, "short_donchian_1x", "closed")[0]
    assert r["exit_reason"] == "backstop" and r["exit_px"] == pytest.approx(95 * 1.15)
    assert eng.busy_until("donchian_short", "SOL") == DAY0 + 2 * D


def test_pump_short_taken_and_tp(env):
    con, eng, st = env
    pp_setup(con, eng, st, "WIF", (126, 127, 100, 125))
    eng.process_bars()
    r = rows(con, "short_panic_pump_2x")[0]
    assert r["side"] == -1 and r["margin"] == pytest.approx(250) and r["notional"] == pytest.approx(500)
    assert eng.busy_until("panic_pump_short", "WIF") == 10**15
    put(con, "WIF", DAY0 + 4 * H, 4, 125, 125, 110, 110)
    st["now"], st["px"] = DAY0 + 8 * H + 30_000, 110
    eng.process_bars()
    r = rows(con, "short_panic_pump_2x", "closed")[0]
    assert r["exit_reason"] == "tp" and r["pnl"] == pytest.approx(500 * (0.12 - 0.002))
    assert eng.busy_until("panic_pump_short", "WIF") == DAY0 + 9 * H


def test_panic_long_ignored(env):
    con, eng, st = env
    pp_setup(con, eng, st, "WIF", (85, 100, 84, 86))
    eng.process_bars()
    assert rows(con, "panic_pump_2x")[0]["side"] == 1
    assert rows(con, "short_panic_pump_2x") == []
    assert eng.busy_until("panic_pump_short", "WIF") == 0


def test_pump_short_12pct_backstop(env):
    con, eng, st = env
    pp_setup(con, eng, st, "WIF", (126, 127, 100, 125))
    eng.process_bars()
    put(con, "WIF", DAY0 + 4 * H, 1, 125, 141, 125, 130)
    eng.check_intrabar()
    assert rows(con, "short_panic_pump_2x", "closed")[0]["exit_px"] == pytest.approx(140)


def test_no_replay_of_old_bars_on_upgrade(env):
    con, eng, st = env
    don_setup(con, eng, st, "SOL", 95)
    con.execute("DELETE FROM meta WHERE k='lastbar:donchian_short:SOL'")
    st["now"] = DAY0 + D + 5 * H
    C.meta_set(con, "short_started_ms", st["now"])
    eng.process_bars()
    assert rows(con, "short_donchian_1x") == []
    assert C.meta_get(con, "lastbar:donchian_short:SOL") == DAY0


def test_funding_and_snapshot_for_new_books(env):
    con, eng, st = env
    don_setup(con, eng, st, "SOL", 95)
    eng.process_bars()
    hour = st["now"] - st["now"] % H
    con.execute("INSERT INTO equity VALUES(?,?,?,?,?)", (hour, "donchian_1x", 123.0, 1.0, 0.0))
    eng.snapshot()
    snaps = dict(con.execute("SELECT book, equity FROM equity WHERE ts=?", (hour,)).fetchall())
    assert set(snaps) == set(C.BOOKS) and snaps["donchian_1x"] == 123.0
    con.execute("INSERT INTO funding VALUES('SOL', ?, 0.001)", (DAY0 + D + 8 * H,))
    st["now"] = DAY0 + D + 9 * H
    eng.apply_funding()
    assert rows(con, "short_donchian_1x")[0]["funding"] == pytest.approx(-1000 / 6 * 0.001)


def test_report_lists_short_books(env, monkeypatch, capsys):
    con, eng, st = env
    don_setup(con, eng, st, "SOL", 95)
    eng.process_bars()
    eng.snapshot()
    monkeypatch.setattr(R, "DB", st["path"])
    monkeypatch.setattr(R, "quote", lambda s: (95.0, 95.0))
    R.main()
    out = capsys.readouterr().out
    for n in ("[blend_50_50]", "[short_donchian_1x]", "[short_panic_pump_2x]", "[short_blend_50_50]",
              "open [short_blend_donchian_1x] SOL SHORT"):
        assert n in out
