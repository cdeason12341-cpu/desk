"""Tests for the Round 2 50/50 Blend perp paper engine (D219)."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import perp_paper_core as C
import perp_paper as P

H = C.H_MS
DAY0 = 1_798_000_000_000 - (1_798_000_000_000 % C.D_MS)  # a UTC midnight


def mk_1h(start, n, price=100.0):
    return {start + k * H: (price, price * 1.01, price * 0.99, price) for k in range(n)}


def dbars(closes, highs=None, lows=None, opens=None):
    out = []
    for k, c in enumerate(closes):
        h = highs[k] if highs else c
        l = lows[k] if lows else c
        o = opens[k] if opens else c
        out.append((DAY0 + k * C.D_MS, o, h, l, c))
    return out


# ---------------- universes / alignment
def test_universes_and_daily_alignment():
    assert len(C.PERP_42) == 42 and len(set(C.PERP_42)) == 42
    assert len(C.R1_12) == 12 and set(C.R1_12) <= set(C.PERP_42)
    assert all(C.daily_offset_ms(s) == 0 for s in C.R1_12)
    assert C.daily_offset_ms("HYPE") == 2 * H
    assert sum(1 for s in C.PERP_42 if C.daily_offset_ms(s) == 2 * H) == 30


def test_resample_alignment_and_completeness():
    h1 = mk_1h(DAY0, 72)
    d0 = C.resample(h1, 24, 0)
    assert [b[0] for b in d0] == [DAY0, DAY0 + C.D_MS, DAY0 + 2 * C.D_MS]
    # 02:00 UTC alignment for offset tokens: first partial group dropped
    d2 = C.resample(h1, 24, 2 * H)
    assert [b[0] for b in d2] == [DAY0 + 2 * H, DAY0 + 26 * H]
    b4 = C.resample(h1, 4, 0)
    assert len(b4) == 18 and b4[1][0] == DAY0 + 4 * H
    # incomplete group dropped
    del h1[DAY0 + 5 * H]
    assert DAY0 + 4 * H not in [b[0] for b in C.resample(h1, 4, 0)]


# ---------------- Donchian
def test_donchian_long_and_short_entry():
    closes = [100.0] * 31
    bars = dbars(closes + [101.0])
    assert C.donchian_entry(bars) == (1, pytest.approx(0.01))
    bars = dbars(closes + [99.0])
    side, st = C.donchian_entry(bars)
    assert side == -1 and st == pytest.approx(0.01)
    # equal to prior high is not a breakout
    assert C.donchian_entry(dbars(closes + [100.0])) is None
    # not enough history
    assert C.donchian_entry(dbars([100.0] * 30)) is None


def test_donchian_entry_uses_prior_30_excluding_current_and_highs():
    highs = [100.0] * 31 + [200.0]
    closes = [100.0] * 31 + [150.0]
    # current bar's own high (200) must not count; prior high is 100 -> breakout
    assert C.donchian_entry(dbars(closes, highs=highs))[0] == 1
    highs = [100.0] * 31 + [200.0]
    highs[10] = 160.0  # within prior 30
    assert C.donchian_entry(dbars(closes, highs=highs)) is None
    # a high 31 bars back is outside the window
    highs = [100.0] * 32
    closes = [100.0] * 32
    highs[0] = 500.0
    closes[-1] = 101.0
    assert C.donchian_entry(dbars(closes, highs=highs))[0] == 1


def test_donchian_exits():
    base = dbars([100.0] * 16)
    # long exits when close < min low of prior 15
    bars = base[:-1] + [(0, 100, 100, 100, 99.0)]
    assert C.donchian_exit(bars, 1) is True
    assert C.donchian_exit(bars, -1) is False
    bars = base[:-1] + [(0, 100, 100, 100, 101.0)]
    assert C.donchian_exit(bars, -1) is True
    assert C.donchian_exit(bars, 1) is False
    assert C.donchian_exit(base, 1) is False


def test_backstops():
    assert C.backstop_hit(1, 100.0, 101.0, 85.0, C.DON_BACKSTOP)
    assert not C.backstop_hit(1, 100.0, 101.0, 85.1, C.DON_BACKSTOP)
    assert C.backstop_hit(-1, 100.0, 115.0, 99.0, C.DON_BACKSTOP)
    assert not C.backstop_hit(-1, 100.0, 114.9, 99.0, C.DON_BACKSTOP)
    assert C.backstop_hit(1, 100.0, 100.0, 88.0, C.PP_BACKSTOP)
    assert C.backstop_hit(-1, 100.0, 112.0, 100.0, C.PP_BACKSTOP)
    assert C.backstop_price(1, 100.0, 0.15) == pytest.approx(85.0)
    assert C.backstop_price(-1, 100.0, 0.12) == pytest.approx(112.0)


# ---------------- Panic + Pump
def b4(rows):
    return [(DAY0 + k * 4 * H, o, h, l, c) for k, (o, h, l, c) in enumerate(rows)]


def test_panic_long_signal_window_includes_current():
    rows = [(100, 100, 100, 100)] * 6 + [(86, 100, 85, 87)]  # green, close 87 vs high 100 = -13%
    sig = C.panic_pump_entry(b4(rows))
    assert sig[0] == 1 and sig[1] == pytest.approx(0.13)
    # red candle -> no long
    rows = [(100, 100, 100, 100)] * 6 + [(88, 100, 85, 87)]
    assert C.panic_pump_entry(b4(rows)) is None
    # only -11% -> no long
    rows = [(100, 100, 100, 100)] * 6 + [(88, 100, 88, 89)]
    assert C.panic_pump_entry(b4(rows)) is None


def test_pump_short_signal():
    rows = [(100, 100, 100, 100)] * 6 + [(124, 125, 100, 123)]  # red, close 123 vs low 100 = +23%
    sig = C.panic_pump_entry(b4(rows))
    assert sig[0] == -1 and sig[1] == pytest.approx(0.23)
    rows = [(100, 100, 100, 100)] * 6 + [(121, 125, 100, 123)]  # green -> no short
    assert C.panic_pump_entry(b4(rows)) is None
    rows = [(100, 100, 100, 100)] * 6 + [(122, 125, 100, 121)]  # +21% -> no short
    assert C.panic_pump_entry(b4(rows)) is None


def test_panic_pump_close_exits():
    assert C.panic_pump_close_exit(1, 108.0, 100.0, 1) == "tp"
    assert C.panic_pump_close_exit(1, 94.0, 100.0, 1) == "sl"
    assert C.panic_pump_close_exit(1, 101.0, 100.0, 9) is None
    assert C.panic_pump_close_exit(1, 101.0, 100.0, 10) == "time"
    assert C.panic_pump_close_exit(-1, 92.0, 100.0, 2) == "tp"
    assert C.panic_pump_close_exit(-1, 106.0, 100.0, 2) == "sl"
    assert C.panic_pump_close_exit(-1, 99.0, 100.0, 10) == "time"


# ---------------- liquidation, funding, fills
def test_liquidation_thresholds():
    assert C.liq_threshold(2.0) == pytest.approx(-0.475)
    assert C.liq_threshold(1.0) == pytest.approx(-0.99)
    assert C.adverse(1, 100.0, 105.0, 52.0) == pytest.approx(-0.48)
    assert C.adverse(-1, 100.0, 148.0, 95.0) == pytest.approx(-0.48)


def test_funding_sign():
    assert C.funding_cost_frac(1, [0.0001, 0.0002]) == pytest.approx(0.0003)    # long pays positive
    assert C.funding_cost_frac(-1, [0.0001, 0.0002]) == pytest.approx(-0.0003)   # short receives positive
    assert C.funding_cost_frac(-1, [-0.0001]) == pytest.approx(0.0001)           # short pays negative


def test_bid_ask_fills_no_double_count():
    assert C.entry_fill(1, 99.0, 101.0) == 101.0   # long buys at ask
    assert C.exit_fill(1, 99.0, 101.0) == 99.0     # long sells at bid
    assert C.entry_fill(-1, 99.0, 101.0) == 99.0   # short sells at bid
    assert C.exit_fill(-1, 99.0, 101.0) == 101.0   # short buys back at ask
    assert C.FEE_SIDE * 2 == pytest.approx(C.RT_COST) == 0.002


@pytest.fixture
def con(tmp_path):
    return C.connect(str(tmp_path / "t.db"))


def _open(con, book, sym, side, px, margin):
    notional = margin * book.lev
    fee = C.FEE_SIDE * notional
    book.cash = book.cash - margin - fee
    cur = con.execute("""INSERT INTO positions(book, sleeve, sym, side, status, boundary_ts, entry_ts, entry_px,
        margin, leverage, notional, entry_fee) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                      (book.name, book.sleeve, sym, side, "open", DAY0, DAY0, px, margin, book.lev, notional, fee))
    con.commit()
    return con.execute("SELECT * FROM positions WHERE id=?", (cur.lastrowid,)).fetchone()


def test_books_initial_and_blend(con):
    b = {n: C.Book(con, n) for n in C.BOOKS}
    assert b["donchian_1x"].cash == 500 and b["panic_pump_2x"].cash == 500
    assert b["donchian_2x"].cash == 1000 and b["donchian_2x"].shadow == 1
    assert b["donchian_1x"].slots == 6 and b["panic_pump_2x"].slots == 4
    assert b["panic_pump_2x"].lev == 2.0 and b["donchian_1x"].lev == 1.0
    assert sum(b[n].cash for n in C.BLEND_BOOKS) == 1000


def test_long_pnl_fees_and_funding_accrual(con):
    bk = C.Book(con, "donchian_1x")
    row = _open(con, bk, "SOL", 1, 100.0, 80.0)       # notional 80
    assert bk.cash == pytest.approx(500 - 80 - 0.08)
    pay = C.settle_funding(con, bk, row, DAY0 + 8 * H, 0.001)   # long pays
    assert pay == pytest.approx(0.08)
    row = con.execute("SELECT * FROM positions WHERE id=?", (row["id"],)).fetchone()
    pnl = C.close_position(con, bk, row, 110.0, "channel", DAY0 + C.D_MS)
    # gross +8, fees 0.16, funding 0.08 -> +7.76
    assert pnl == pytest.approx(8 - 0.16 - 0.08)
    assert bk.cash == pytest.approx(500 + pnl)
    r = con.execute("SELECT * FROM positions WHERE id=?", (row["id"],)).fetchone()
    assert r["status"] == "closed" and r["pnl"] == pytest.approx(pnl)


def test_short_2x_pnl_and_funding_received(con):
    bk = C.Book(con, "panic_pump_2x")
    row = _open(con, bk, "WIF", -1, 100.0, 100.0)      # notional 200
    C.settle_funding(con, bk, row, DAY0 + 8 * H, 0.001)  # short receives positive funding
    row = con.execute("SELECT * FROM positions WHERE id=?", (row["id"],)).fetchone()
    assert row["funding"] == pytest.approx(-0.2)
    pnl = C.close_position(con, bk, row, 95.0, "tp", DAY0 + 4 * H)
    # gross +5% * 200 = +10, fees 0.4, funding -0.2 -> +9.8
    assert pnl == pytest.approx(10 - 0.4 + 0.2)
    assert bk.cash == pytest.approx(500 + pnl)


def test_liquidation_loses_margin(con):
    bk = C.Book(con, "panic_pump_2x")
    row = _open(con, bk, "BONK", 1, 100.0, 100.0)
    before = bk.cash
    pnl = C.close_position(con, bk, row, 52.0, "liquidation", DAY0 + H, liquidated=True)
    assert pnl == pytest.approx(-100.0)
    assert bk.cash == pytest.approx(before)
    assert con.execute("SELECT status FROM positions WHERE id=?", (row["id"],)).fetchone()[0] == "liquidated"


def test_loss_capped_at_margin(con):
    bk = C.Book(con, "panic_pump_2x")
    row = _open(con, bk, "BONK", 1, 100.0, 100.0)
    before = bk.cash
    pnl = C.close_position(con, bk, row, 10.0, "backstop", DAY0 + H)
    assert pnl == pytest.approx(-100.0)
    assert bk.cash == pytest.approx(before)


def test_slot_limits_and_tiebreak_order(con, monkeypatch):
    eng = P.Engine(con)
    monkeypatch.setattr(P, "ticker", lambda s: (99.9, 100.1, 0))
    syms = ["SOL", "BTC", "ETH", "BONK", "JUP", "RAY", "PYTH"]
    # equal boundary; higher strength first; 7 signals for 6 Donchian slots
    entries = sorted([(DAY0, -st, s) for s, st in zip(syms, [0.01, 0.02, 0.03, 0.04, 0.05, 0.06, 0.07])])
    for boundary, negs, s in entries:
        eng.open_signal("donchian", s, 1, -negs, boundary - C.D_MS, boundary)
    bk = eng.books["donchian_1x"]
    opens = bk.open_rows()
    assert len(opens) == 6
    assert "SOL" not in [r["sym"] for r in opens]       # weakest breakout skipped
    sk = con.execute("SELECT sym, skip_reason FROM positions WHERE book='donchian_1x' AND status='skipped'").fetchall()
    assert [tuple(x) for x in sk] == [("SOL", "slots_full")]
    # equal-weight: margin = equity/6
    assert opens[0]["margin"] == pytest.approx((500 - 0) / 6, rel=0.01)
    # shadow 2x book has its own $1,000 and 2x notional
    sh = eng.books["donchian_2x"].open_rows()
    assert len(sh) == 6 and sh[0]["notional"] == pytest.approx(2 * sh[0]["margin"])
    # phantom path recorded for every signal
    assert con.execute("SELECT COUNT(*) FROM positions WHERE book='phantom'").fetchone()[0] == 7
    # same token cannot be opened twice in a book
    eng.open_signal("donchian", "BTC", 1, 0.5, DAY0, DAY0)
    assert len(bk.open_rows()) == 6


def test_persistence_roundtrip(tmp_path):
    p = str(tmp_path / "p.db")
    con = C.connect(p)
    bk = C.Book(con, "panic_pump_2x")
    _open(con, bk, "JTO", -1, 2.0, 50.0)
    cash = bk.cash
    con.close()
    con2 = C.connect(p)
    bk2 = C.Book(con2, "panic_pump_2x")
    assert bk2.cash == pytest.approx(cash)
    assert len(bk2.open_rows()) == 1
    assert con2.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"


def test_donchian_busy_after_exit(con):
    eng = P.Engine(con)
    # channel exit at the open of a daily bar -> the bar opening then is skipped
    eng.after_sleeve_exit({"book": "phantom", "sleeve": "donchian", "sym": "SOL", "exit_reason": "channel"}, DAY0)
    assert eng.busy_until("donchian", "SOL") > DAY0 + C.D_MS
    # backstop mid-day -> busy until that daily bar ends
    eng.after_sleeve_exit({"book": "phantom", "sleeve": "donchian", "sym": "BTC", "exit_reason": "backstop"}, DAY0 + 5 * H)
    assert eng.busy_until("donchian", "BTC") == DAY0 + C.D_MS
    # offset token (02:00 UTC days): backstop at 03:00 -> busy until next 02:00
    eng.after_sleeve_exit({"book": "phantom", "sleeve": "donchian", "sym": "HYPE", "exit_reason": "backstop"}, DAY0 + 3 * H)
    assert eng.busy_until("donchian", "HYPE") == DAY0 + 26 * H
    eng.after_sleeve_exit({"book": "phantom", "sleeve": "panic_pump", "sym": "SOL", "exit_reason": "tp"}, DAY0 + 4 * H)
    assert eng.busy_until("panic_pump", "SOL") == DAY0 + 5 * H
