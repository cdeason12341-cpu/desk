"""DECISION 143 (owner t788s2759): shared 24h per-mint re-buy block across Wide Dip, Hot Dip and Quick Flip."""
import strat_f as SF
from tests.helpers import run
from tests.test_a_loop import _setup, _o, M
from tests.test_strat_f import _f_live, _fbuy
from tests.test_hot_dip import _hd_live, _hdbuy
from tests.test_quick_flip import _qf_live, _qbuy


def _row(c, a_kind, status, filled_at=None, closed_at=None, mode="LIVE", mint=M, name="Cat"):
    c.db.x(
        "INSERT INTO gmgn_orders(ts,night,mode,mint,name,status,a_kind,size_usd,filled_at,closed_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (filled_at or closed_at or c.clock(), c.night, mode, mint, name, status, a_kind, 10,
         filled_at, closed_at),
    )


def test_shared_rebuy_ignores_refused_failed_and_paper():
    c, clock, *_ = _setup()
    now = clock.t
    _row(c, "f", "refused", filled_at=now - 10)
    _row(c, "hd", "failed", filled_at=now - 10)
    _row(c, "qf", "closed", filled_at=now - 100, closed_at=now - 50, mode="PAPER")
    assert SF.shared_rebuy_event(c.db, M) is None
    assert SF.shared_rebuy_blocked(c.db, M, now) is None
    assert SF.shared_rebuy_left(c.db, M, now) == 0


def test_shared_rebuy_uses_later_of_fill_and_close():
    c, clock, *_ = _setup()
    now = clock.t
    _row(c, "f", "closed", filled_at=now - 200, closed_at=now - 40)
    ev = SF.shared_rebuy_event(c.db, M)
    assert ev and ev[0] == now - 40 and ev[1] == "f"
    why = SF.shared_rebuy_blocked(c.db, M, now)
    assert why == "already traded by Wide Dip in the last 24h"
    assert abs(SF.shared_rebuy_left(c.db, M, now) - (86400 - 40)) < 1e-6
    # 24h after the close, not the fill: still blocked 24h-40s after fill, clear 24h after close
    assert SF.shared_rebuy_blocked(c.db, M, now - 40 + 86400 - 1)
    assert SF.shared_rebuy_blocked(c.db, M, now - 40 + 86400) is None


def test_shared_rebuy_open_fill_starts_the_clock():
    c, clock, *_ = _setup()
    now = clock.t
    _row(c, "hd", "open", filled_at=now - 10)
    ev = SF.shared_rebuy_event(c.db, M)
    assert ev and ev[0] == now - 10 and ev[1] == "hd"
    assert SF.shared_rebuy_blocked(c.db, M, now) == "already traded by Hot Dip in the last 24h"
    assert SF.shared_rebuy_blocked(c.db, M, now - 10 + 86400) is None


def test_shared_rebuy_latest_event_wins_across_engines():
    c, clock, *_ = _setup()
    now = clock.t
    _row(c, "qf", "closed", filled_at=now - 1000, closed_at=now - 900)
    _row(c, "hd", "closed", filled_at=now - 100, closed_at=now - 20)
    ev = SF.shared_rebuy_event(c.db, M)
    assert ev and ev[0] == now - 20 and ev[1] == "hd"
    assert "Hot Dip" in SF.shared_rebuy_blocked(c.db, M, now)


def test_wide_dip_and_quick_flip_cannot_buy_after_hot_dip_close(monkeypatch):
    import asyncio
    from tests.test_a_loop import _yield
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, ch = _setup()
    _f_live(c)
    _hd_live(c)
    _qf_live(c)
    _row(c, "hd", "closed", filled_at=clock.t - 100, closed_at=clock.t - 50)
    r = _fbuy(t)
    assert r["status"] == "refused" and "already traded by Hot Dip" in r["reason"]
    r = _qbuy(t)
    assert r["status"] == "refused" and "already traded by Hot Dip" in r["reason"]
    # a different mint is still buyable
    other = "9" * 44
    assert _fbuy(t, mint=other)["status"] == "open"


def test_open_position_is_already_held_and_cannot_be_added_to(monkeypatch):
    import asyncio
    from tests.test_a_loop import _yield
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, ch = _setup()
    _f_live(c)
    _hd_live(c)
    _hd = _hdbuy(t)
    assert _hd["status"] == "open"
    # stamp the fill onto the test clock so the shared window is well-defined
    oid = _hd["order_id"] if isinstance(_hd, dict) and _hd.get("order_id") else _o(c)["id"]
    c.db.x("UPDATE gmgn_orders SET filled_at=? WHERE id=?", (clock.t, oid))
    r = _fbuy(t)
    assert r["status"] == "refused" and r["reason"] == "already held in the wallet by another strategy"
    # after the Hot Dip position closes, the 24h shared block remains
    c.db.x("UPDATE gmgn_orders SET status='closed', closed_at=? WHERE id=?", (clock.t + 1, oid))
    r = _fbuy(t)
    assert r["status"] == "refused" and "already traded by Hot Dip" in r["reason"]


def test_shared_block_expires_after_24h_then_buy_is_allowed(monkeypatch):
    import asyncio
    from tests.test_a_loop import _yield
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, ch = _setup()
    _f_live(c)
    _row(c, "qf", "closed", filled_at=clock.t - 10, closed_at=clock.t - 5)
    assert _fbuy(t)["status"] == "refused"
    clock.t = clock.t - 5 + 86400
    assert _fbuy(t)["status"] == "open"


def test_per_engine_cooldown_still_applies_on_top():
    """A Wide Dip signal still blocks Wide Dip even if the shared 24h window (buy/close only) has not started."""
    c, clock, *_ = _setup()
    now = clock.t
    sf = SF.StratF(c, log_files=False, clock=clock, inst=SF.F)
    sf.last_sig[M] = now - 10
    assert sf._cd_blocked(M, now) is True
    assert sf._cd_blocked(M, now + 3600) is False
    assert sf._entry_blocked(M, now) is True
    # a later Hot Dip close keeps the shared block after the 1h per-engine signal cooldown
    _row(c, "hd", "closed", filled_at=now - 100, closed_at=now)
    assert sf._cd_blocked(M, now + 3600) is False          # per-engine 1h is over
    assert sf._entry_blocked(M, now + 3600) is True        # shared 24h still on
    assert sf._entry_blocked(M, now + 86400) is False
    assert "Hot Dip" in (sf._far_why({"mint": M, "pool": "x", "dex_mc": 2_000_000, "top10": 1, "bp": 0}) or "")


def test_engine_cd_left_uses_the_longer_of_per_engine_and_shared():
    c, clock, *_ = _setup()
    now = clock.t
    sf = SF.StratF(c, log_files=False, clock=clock, inst=SF.F)
    sf.last_sig[M] = now - 3500                         # ~100 s of the 1h per-engine cooldown left
    _row(c, "hd", "closed", filled_at=now - 10, closed_at=now - 10)
    assert 90 <= sf._cd_left(M, now) <= 100             # per-engine window unchanged
    left = sf._entry_left(M, now)
    assert left >= 86400 - 10 - 1
    assert left > 100
