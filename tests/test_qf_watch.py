"""DECISION 147 (owner t828u / t829u): Quick Flip first-cross watch, frozen bags off the slots / budget, T816 frozen-rule values."""
import asyncio, time
import config
import quick_flip as QF
from tests.helpers import run, pair
from tests.test_a_loop import _setup, _yield, M
from tests.test_quick_flip import _qf_live, _qbuy


def _rule(c):
    for k, v in (("qf.min_mc_usd", 200000), ("qf.max_mc_usd", 400000), ("qf.tp_pct", 30), ("qf.max_hold_min", 20), ("qf.watch_max_min", 95)):
        c.s.set(k, v, source="owner-chat t829u", force=True)


def test_watch_setting_default_off_and_protected():
    c, *_ = _setup()
    assert c.s["qf.watch_max_min"] == 0
    assert "qf.watch_max_min" in config.PROTECTED
    assert (c.s["qf.trade_usd"], c.s["qf.max_open"], c.s["qf.budget_usd"]) == (10, 5, 50)


def test_first_cross_buys_when_band_entered_later(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, ch = _setup()
    _qf_live(c)
    _rule(c)
    q = QF.QuickFlip(c, log_files=False)
    import agents.scanner as sc
    seen = {"mc": 150000}

    async def dex(mints):
        return [pair(M, price=3.0e-05)]
    c.net.dex_tokens = dex
    monkeypatch.setattr(sc, "market_cap", lambda p: seen["mc"])
    now = time.time()
    r = {"mint": M, "name": "Cat", "symbol": "CAT", "migrated_at": now - 600, "first_seen": now - 590}
    q.watch[M] = r
    run(q.watch_scan(now))                       # below the band: nothing happens, no row
    assert M in q.watch and not c.db.one("SELECT id FROM strat_qf_signals")
    seen["mc"] = 450000                          # above the band: still watching (a fall back in counts as a first cross)
    run(q.watch_scan(now + 15))
    assert M in q.watch and not c.db.one("SELECT id FROM strat_qf_signals")
    seen["mc"] = 250000                          # first cross
    async def go():
        await q.watch_scan(now + 30)
        await asyncio.gather(*list(q.tasks))
    run(go())
    row = c.db.one("SELECT * FROM strat_qf_signals ORDER BY id DESC LIMIT 1")
    assert row["action"] == "bought" and M not in q.watch
    o = c.db.one("SELECT * FROM gmgn_orders WHERE a_kind='qf'")
    assert o and abs(o["size_usd"] - 10) < 0.01


def test_watch_expires_with_a_row(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, ch = _setup()
    _qf_live(c)
    _rule(c)
    q = QF.QuickFlip(c, log_files=False)

    async def dex(mints):
        return []
    c.net.dex_tokens = dex
    now = time.time()
    r = {"mint": M, "name": "Cat", "symbol": "CAT", "migrated_at": now - 96 * 60, "first_seen": now - 96 * 60}
    q.watch[M] = r
    run(q.watch_scan(now))
    row = c.db.one("SELECT * FROM strat_qf_signals ORDER BY id DESC LIMIT 1")
    assert row["action"] == "passed" and "never inside" in row["reason"] and M not in q.watch


def test_frozen_bags_do_not_take_slots_or_budget(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, ch = _setup()
    _qf_live(c)
    now = time.time()
    for i in range(5):                            # five stuck, sell-frozen bags
        c.db.x("INSERT INTO gmgn_orders(ts,night,mode,mint,name,status,a_kind,size_usd,repair) VALUES(?,?,?,?,?,?,?,?,?)",
               (now - 5000, c.night, "LIVE", f"FRZ{i:041d}"[:44], f"Frozen{i}", "open", "qf", 10, "market_sell failed ... sell_frozen"))
    from agents.gmgn_trader import open_count
    assert open_count(c.db, "LIVE", "QF") == 0
    assert open_count(c.db, "LIVE", None) >= 5     # the global view still sees them
    for i in range(7):
        _qbuy(t, mint=f"MINT{i:040d}"[:44])
    opened = c.db.rows("SELECT * FROM gmgn_orders WHERE a_kind='qf' AND status IN ('open','pending','submitting') AND COALESCE(repair,'') NOT LIKE '%sell_frozen%'")
    assert len(opened) == 5 and abs(sum(o["size_usd"] for o in opened) - 50) < 0.1   # new exposure still capped at 5 x $10 = $50
    # a non-frozen stuck bag still counts
    assert open_count(c.db, "LIVE", "QF") == 5
