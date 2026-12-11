"""DECISION 209: a repeating repair failure alerts once (per position + event type), with at most one follow-up."""
import asyncio
import gmgn
from tests.helpers import run
from tests.test_gmgn import FakeClient, trader, go_live, M, _nosleep


def _make(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _nosleep)
    fc = FakeClient(plan_blocked=False, strategy_id=None, strat_fail=True)
    c, _, t = trader(fc)
    go_live(c)
    c.s.set("risk.grace_min", 0, source="test")
    run(t.on_pass(M, "Gm", "GM", 1.0, 50000, 80))
    oid = c.db.one("SELECT id FROM gmgn_orders ORDER BY id DESC LIMIT 1")["id"]
    c.notifier.sent.clear()
    c.db.x("DELETE FROM meta WHERE key LIKE 'alert_once:%'")      # the on_pass above already ran one repair

    async def failed(oid_, reason):
        return "failed"
    monkeypatch.setattr(t, "safe_sell", failed)
    return c, t, oid


def _alerts(c):
    return [m for m in c.notifier.sent if "couldn't attach a stop" in m["text"]]


def test_repeating_unreadable_balance_failure_alerts_once(monkeypatch):
    c, t, oid = _make(monkeypatch)

    async def unknown(mint):
        return None
    monkeypatch.setattr(t, "token_balance", unknown)
    for _ in range(12):                                        # the live tick calls repair() about once a minute
        run(t.repair(oid))
    assert len(_alerts(c)) == 1 and "can't read your balance" in _alerts(c)[0]["text"]


def test_state_change_gets_one_follow_up_then_silence(monkeypatch):
    c, t, oid = _make(monkeypatch)
    bal = {"v": None}

    async def tb(mint):
        return bal["v"]
    monkeypatch.setattr(t, "token_balance", tb)
    for _ in range(4):
        run(t.repair(oid))
    bal["v"] = 5000                                            # now the wallet is readable and still holds it: a new state
    for _ in range(6):
        run(t.repair(oid))
    bal["v"] = None
    for _ in range(6):
        run(t.repair(oid))
    texts = [m["text"] for m in _alerts(c)]
    assert len(texts) == 2 and "can't read your balance" in texts[0] and "still holds it" in texts[1]


def test_alert_is_per_position_and_survives_restart(monkeypatch):
    c, t, oid = _make(monkeypatch)
    run(t.alert_once(oid, "sell_failed_unknown", "GMGN · ALERT X: couldn't attach a stop and the market sell failed", "m"))
    run(t.alert_once(oid, "sell_failed_unknown", "GMGN · ALERT X: couldn't attach a stop and the market sell failed", "m"))
    run(t.alert_once(oid + 1, "sell_failed_unknown", "GMGN · ALERT Y: couldn't attach a stop and the market sell failed", "m"))
    assert len(_alerts(c)) == 2                                # one per position
    t2 = type(t)(c, t.client)                                  # a fresh trader (restart) reads the persisted marker
    run(t2.alert_once(oid, "sell_failed_unknown", "GMGN · ALERT X: couldn't attach a stop and the market sell failed", "m"))
    assert len(_alerts(c)) == 2
