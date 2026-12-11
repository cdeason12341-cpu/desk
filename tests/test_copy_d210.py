"""DECISION 210: an open copy position with no usable price for cpy.no_price_exit_min (5) minutes is market-sold; one alert."""
import asyncio
from tests.helpers import run
from tests.test_gmgn import FakeClient, trader, go_live, M, _nosleep


def _make(monkeypatch, a_kind="cpy", sell="sent"):
    monkeypatch.setattr(asyncio, "sleep", _nosleep)
    fc = FakeClient(plan_blocked=False, strategy_id=None, strat_fail=True)
    c, _, t = trader(fc)
    go_live(c)
    c.s.set("risk.grace_min", 0, source="test")
    run(t.on_pass(M, "Gm", "GM", 1.0, 50000, 80))
    oid = c.db.one("SELECT id FROM gmgn_orders ORDER BY id DESC LIMIT 1")["id"]
    c.db.x("UPDATE gmgn_orders SET a_kind=?, status='open', exit_reason=NULL, sell_order_id=NULL, repair='' WHERE id=?", (a_kind, oid))
    c.db.x("DELETE FROM meta WHERE key LIKE 'alert_once:%'")
    c.notifier.sent.clear()
    c.s.set("cpy.no_price_exit_min", 5, source="owner-chat t1119u", force=True)
    calls = []
    outcome = {"v": sell}

    async def safe_sell(oid_, reason):
        calls.append((oid_, reason))
        return outcome["v"]
    monkeypatch.setattr(t, "safe_sell", safe_sell)

    async def nocancel(o):
        return None
    monkeypatch.setattr(t, "_cancel_mint_strategies", nocancel)
    return c, t, oid, calls, outcome


def _rows(c, oid):
    return c.db.rows("SELECT * FROM gmgn_orders WHERE id=?", (oid,))


def _tick(t, c, oid, now, seen_at):
    t.__dict__["_px_seen"] = {oid: seen_at}
    run(t._no_price_exits(_rows(c, oid), {}, now))


def _np_alerts(c):
    return [m for m in c.notifier.sent if "no price" in m["text"]]


def test_default_setting_is_five_minutes():
    c, _, _ = trader(FakeClient())
    assert c.s["cpy.no_price_exit_min"] == 5


def test_sells_after_five_minutes_without_a_price_and_alerts_once(monkeypatch):
    c, t, oid, calls, _ = _make(monkeypatch)
    _tick(t, c, oid, 1000 + 299, 1000)
    assert calls == []                                       # 4 min 59 s: not yet
    _tick(t, c, oid, 1000 + 301, 1000)
    assert calls == [(oid, "cpy no price")]
    assert len(_np_alerts(c)) == 1 and "no price for 5 min" in _np_alerts(c)[0]["text"]
    assert _np_alerts(c)[0]["text"].startswith("Copy ") or "selling" in _np_alerts(c)[0]["text"]
    for i in range(5):                                       # even if the tick repeats, no second alert
        c.db.x("UPDATE gmgn_orders SET sell_order_id=NULL WHERE id=?", (oid,))
        _tick(t, c, oid, 1400 + 60 * i, 1000)
    assert len(_np_alerts(c)) == 1


def test_price_present_or_setting_off_or_other_kinds_are_never_sold(monkeypatch):
    c, t, oid, calls, _ = _make(monkeypatch)
    t.__dict__["_px_seen"] = {oid: 0}
    run(t._no_price_exits(_rows(c, oid), {oid: (1.0, "pool")}, 10_000))
    assert calls == []                                       # has a price
    c.s.set("cpy.no_price_exit_min", 0, source="test", force=True)
    _tick(t, c, oid, 10_000, 0)
    assert calls == []                                       # off
    c.s.set("cpy.no_price_exit_min", 5, source="test", force=True)
    c.db.x("UPDATE gmgn_orders SET repair='market_sell failed sell_frozen' WHERE id=?", (oid,))
    _tick(t, c, oid, 10_000, 0)
    assert calls == []                                       # frozen bags are excluded
    for kind in ("qf", "yca"):
        c.db.x("UPDATE gmgn_orders SET a_kind=?, repair='' WHERE id=?", (kind, oid))
        _tick(t, c, oid, 10_000, 0)
        assert calls == []                                   # Quick Flip / YC Aggressive bags are excluded


def test_failed_sell_backs_off_alerts_once_then_one_follow_up(monkeypatch):
    c, t, oid, calls, outcome = _make(monkeypatch, sell="failed")
    now = 1000.0
    for _ in range(40):                                      # 40 ticks, one every 30 s (20 minutes)
        now += 30
        _tick(t, c, oid, now, 1000.0)
    assert 3 <= len(calls) <= 8                              # backoff 60 s, 120 s, 300 s, 600 s ... not 40 attempts
    assert len(_np_alerts(c)) == 1 and "ALERT" in _np_alerts(c)[0]["text"]
    outcome["v"] = "sent"
    now += 3600
    _tick(t, c, oid, now, 1000.0)
    assert len(_np_alerts(c)) == 2 and "selling" in _np_alerts(c)[1]["text"]


def test_unreadable_balance_is_never_sold_blind(monkeypatch):
    c, t, oid, calls, _ = _make(monkeypatch)
    monkeypatch.undo()                                       # real safe_sell this time
    monkeypatch.setattr(asyncio, "sleep", _nosleep)

    async def unknown(mint):
        return None
    monkeypatch.setattr(t, "token_balance", unknown)
    sent = []

    async def swap(body):
        sent.append(body)
        return {"order_id": "x"}
    monkeypatch.setattr(t.client, "swap", swap)
    _tick(t, c, oid, 5000, 1000.0)
    assert sent == []
    assert len(_np_alerts(c)) == 1


def test_balance_read_falls_back_to_public_rpc_when_exit_lane_errors(monkeypatch):
    c, t, oid, calls, _ = _make(monkeypatch)
    monkeypatch.undo()
    monkeypatch.setattr(asyncio, "sleep", _nosleep)
    acct = {"value": [{"account": {"data": {"parsed": {"info": {"tokenAmount": {"amount": "1234"}}}}}}]}

    async def boom(*a, **k):
        raise RuntimeError("timeout")

    async def fast(method, params, timeout=8, skip_none=False):
        assert method == "getTokenAccountsByOwner"
        return acct
    monkeypatch.setattr(c.net, "rpc_exit", boom, raising=False)
    monkeypatch.setattr(c.net, "rpc_fast", fast, raising=False)
    assert run(t.token_balance(M)) == 1234
    monkeypatch.setattr(c.net, "rpc_fast", boom, raising=False)

    async def nohold():
        return {"list": []}
    monkeypatch.setattr(t.client, "wallet_holdings", nohold)
    assert run(t.token_balance(M)) is None                   # still unknown (never a guessed 0)
