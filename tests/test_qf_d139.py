"""DECISION 139: Quick Flip rug protection wired into GmgnTrader.trail_once / desk_sell / process."""
import asyncio
import strat_f as SF
import quick_flip as QF
from tests.helpers import run, pair
from tests.test_a_loop import _setup, _o, _sells, _yield, M
from tests.test_quick_flip import _qf_live, _qbuy


def _open(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, ch = _setup()
    _qf_live(c)
    assert _qbuy(t)["status"] == "open"
    return c, clock, t, fc, _o(c)


def test_tp_backup_never_fires_on_a_dex_price(monkeypatch):
    c, clock, t, fc, o = _open(monkeypatch)
    e = o["entry_price"]
    for i in range(4):                                    # +16% on a DexScreener price for 20 s: no desk TP sell
        run(t.trail_once(pairs=[pair(M, price=e * 1.16)]))
        clock.t += 5
    assert _sells(fc) == [] and _o(c)["status"] == "open"


def test_drain_sells_on_two_sources(monkeypatch):
    c, clock, t, fc, o = _open(monkeypatch)
    e = o["entry_price"]
    t._f_state[o["id"]] = {"had_live": True}              # the pool price used to be live
    async def thin(_o):
        return 0.5                                        # DexScreener SOL side: $0.50
    monkeypatch.setattr(t, "_qf_dex_liq", thin)
    run(t.trail_once(pairs=[pair(M, price=e * 1.05)]))    # pool price lost + SOL side gone: one tick is enough
    assert len(_sells(fc)) == 1 and _o(c)["exit_reason"] == "qf drain"
    assert any(m["text"].startswith("Quick Flip: pool draining on Cat") for m in c.notifier.sent)


def test_drain_one_source_needs_two_ticks(monkeypatch):
    c, clock, t, fc, o = _open(monkeypatch)
    e = o["entry_price"]
    async def none(_o):
        return None
    monkeypatch.setattr(t, "_qf_dex_liq", none)
    t._f_state[o["id"]] = {"had_live": True}
    run(t.trail_once(pairs=[pair(M, price=e)]))
    assert _sells(fc) == []
    clock.t += 5
    run(t.trail_once(pairs=[pair(M, price=e)]))
    assert len(_sells(fc)) == 1 and _o(c)["exit_reason"] == "qf drain"


def test_no_route_sends_cant_sell_alert_once(monkeypatch):
    c, clock, t, fc, o = _open(monkeypatch)
    e = o["entry_price"]
    async def fail(oid, reason):
        t._no_route.add(oid)
        return "failed"
    monkeypatch.setattr(t, "safe_sell", fail)
    clock.t += 10 * 60 + 5                                # 10-minute time exit
    run(t.trail_once(pairs=[pair(M, price=e)]))
    clock.t += 400
    run(t.trail_once(pairs=[pair(M, price=e)]))
    msgs = [m["text"] for m in c.notifier.sent if m["text"].startswith("Quick Flip: can't sell Cat, pool empty")]
    assert len(msgs) == 1, [m["text"][:60] for m in c.notifier.sent]


def test_sol_side_floor_blocks_thin_pool_entry(monkeypatch):
    import time, agents.scanner as sc
    c, clock, t, fc, ch = _setup()
    _qf_live(c)
    assert float(c.s["qf.min_sol_reserve_usd"]) == 2000.0
    q = QF.QuickFlip(c, log_files=False)
    monkeypatch.setattr(sc, "market_cap", lambda p: 20000)
    now = time.time()
    r = {"mint": M, "name": "Cat", "symbol": "CAT", "migrated_at": now - 305, "first_seen": now - 200}
    for liq, want in ((3000, "passed"), (30000, "bought")):      # liq/2 is the fallback when the pair has no SOL quote
        async def dex(mints, liq=liq):
            p = pair(M, price=3.0e-05)
            p["liquidity"] = {"usd": liq}
            return [p]
        c.net.dex_tokens = dex
        c.db.x("DELETE FROM strat_qf_signals")
        run(q.process(r, now - 5))
        row = c.db.one("SELECT * FROM strat_qf_signals ORDER BY id DESC LIMIT 1")
        assert row["action"] == want, row["reason"]
        if want == "passed":
            assert "SOL-side pool reserve" in row["reason"]
