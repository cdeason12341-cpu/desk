"""DECISION 192 (owner t1057u / t1058u / t1059u): copy TRAILING take-profit. cpy.tp_pct = arm level (+20%), cpy.tp_trail_pct = 10% under the peak,
never under the arm level. Exit reason 'cpy tp_trail'. Mirror sell, -40% stop and 120 min max hold still apply."""
import asyncio, json, time
import config, notif_label
import copy_a7nq as cq
import strat_f as SF
from tests.helpers import run
from tests.test_a_loop import _setup, _o, _sells, _yield, M
from tests.test_quick_flip import _qf_live, _qbuy
from tests.test_copy_a7nq import _L, EV, W
from tests.test_gmgn_chain_close import TOK, SELL_SOL

O = {"entry_price": 1.0, "filled_at": 1000.0, "ts": 990.0, "lamports": 140_000_000}


def _s(arm=20, trail=10):
    c, *_ = _setup()
    for k, v in (("cpy.tp_pct", arm), ("cpy.tp_trail_pct", trail)):
        c.s.set(k, v, source="owner-chat t1058u", force=True)
    return SF.sv(c.s, SF.CPY)


def tick(s, px, now, st, live=True, o=O):
    st["live"] = live
    return SF.exit_check(s, o, px, now, st)


def test_settings_protected_hotload_and_default_off():
    c, *_ = _setup()
    assert c.s["cpy.tp_trail_pct"] == 0 and c.s["cpy.no_tp"] is True
    assert SF.trail_cfg(SF.sv(c.s, SF.CPY)) == (0.0, 0.0)                    # off until the owner command
    for k in ("cpy.tp_pct", "cpy.tp_trail_pct"):
        assert k in config.PROTECTED and k in config.HOTLOAD_PROTECTED
    for i in (SF.F, SF.HD, SF.YC, SF.YCA):
        assert SF.trail_cfg(SF.sv(c.s, i)) == (0.0, 0.0)                     # nobody else is affected
    s = _s()
    assert SF.trail_cfg(s) == (20.0, 10.0)
    assert SF.trail_cfg(s, dict(O, repair="x sell_frozen")) == (0.0, 0.0)


def test_below_arm_never_triggers_and_arm_tick_never_sells():
    s = _s()
    st = {}
    for i in range(40):
        assert tick(s, 1.0 + i * 0.0049, 1100 + i, st) is None               # up to +19.6%, long holds: nothing
    assert not st.get("armed")
    assert tick(s, 1.20, 1200, st) is None and st["armed"]


def test_trail_10_pct_under_peak_and_floor_at_arm():
    s = _s()
    st = {}
    for px in (1.25, 1.6, 2.0):
        assert tick(s, px, 1500, st) is None
    assert tick(s, 1.81, 1501, st) is None and tick(s, 1.79, 1502, st) == "trail"    # peak 2.0 -> 1.80
    st = {}
    tick(s, 1.25, 1500, st)
    assert tick(s, 1.205, 1501, st) is None                                  # trail level 1.125 < floor 1.20
    assert tick(s, 1.199, 1502, st) == "trail"                               # never gives back the +20%


def test_peak_survives_restart_via_db_state():
    s = _s()
    st = {"peak": 2.0}                                                       # what trail_once re-seeds from gmgn_orders.peak after a restart
    st["live"] = True
    assert tick(s, 1.95, 1500, st) is None                                   # re-arms on the first tick, never sells that tick
    assert tick(s, 1.79, 1501, st) == "trail"


def test_dex_price_never_arms_or_sells():
    s = _s()
    st = {}
    assert tick(s, 3.0, 1500, st, live=False) is None and not st.get("armed")
    tick(s, 1.3, 1501, st)
    assert tick(s, 0.9, 1502, st, live=False) is None


def test_first_exit_wins_stop_and_maxhold_still_apply():
    s = _s()
    st = {}
    assert tick(s, 0.55, 1100, st) is None
    assert tick(s, 0.55, 1161, st) == "stop"                                 # -40% held 60 s
    st = {}
    tick(s, 1.5, 1100, st)
    assert tick(s, 1.5, 1000 + 120 * 60, st) == "maxhold"                    # still the 120 min time sell


def test_conditions_no_resting_tp_and_text():
    s = _s()
    assert [x["order_type"] for x in SF.conditions(s, 140_000_000)] == ["loss_stop"]
    assert "trailing take-profit" in SF.exits_text(s)
    assert "copied wallet sells" in SF.exits_text(SF.sv(_setup()[0].s, SF.CPY))


def test_reason_labels():
    assert SF.CPY.reason["trail"] == "cpy tp_trail"
    from agents import gmgn_trader as gt
    assert gt.EXIT_LABEL["cpy tp_trail"] == "trailing take profit"


def _open(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, ch = _setup()
    _qf_live(c)
    assert _qbuy(t)["status"] == "open"
    c.db.x("UPDATE gmgn_orders SET a_kind='cpy', f_info=? WHERE id=1", (json.dumps({"walletLabel": "Copy 57CL", "walletSrc": W}),))
    for k, v in (("cpy.tp_pct", 20), ("cpy.tp_trail_pct", 10)):
        c.s.set(k, v, source="owner-chat t1058u", force=True)
    return c, clock, t, fc, ch, _o(c)


def _feed(t, o, mult, src="pool"):
    async def px(rows, pairs=None):
        return {r["id"]: (o["entry_price"] * mult, src) for r in rows}
    t.exit_prices = px


def test_trader_arms_persists_peak_trails_and_pushes(monkeypatch):
    c, clock, t, fc, ch, o = _open(monkeypatch)
    for m in (1.10, 1.19):
        _feed(t, o, m); run(t.trail_once()); clock.t += 5
    assert _sells(fc) == []
    for m in (1.22, 1.40, 1.35):
        _feed(t, o, m); run(t.trail_once()); clock.t += 2
    assert _sells(fc) == [] and _o(c)["peak"] >= o["entry_price"] * 1.40 - 1e-12      # peak stored per position in the DB
    assert not [x for x in c.notifier.sent if "armed" in x["text"]]                  # arming is logged, not pushed
    t._f_state.clear(); t._trail_seen.clear()                                        # restart: peak comes back from the DB
    _feed(t, o, 1.30); run(t.trail_once()); clock.t += 2
    assert _sells(fc) == []                                                          # 1.30 > 1.40*0.9 = 1.26
    _feed(t, o, 1.25); run(t.trail_once())
    assert len(_sells(fc)) == 1 and _o(c)["exit_reason"] == "cpy tp_trail"


def test_paper_trailing_rule():
    c, L = _L(**{"cpy.wallet": W})
    c.s.set("cpy.tp_pct", 20, source="t", force=True)
    assert cq.tp_trail_hit(c.s, 1.0, 1.5, 1.0) is False                      # trail off (0) -> never
    c.s.set("cpy.tp_trail_pct", 10, source="t", force=True)
    assert cq.tp_trail_hit(c.s, 1.0, 1.1, 1.05) is False                     # never armed
    assert cq.tp_trail_hit(c.s, 1.0, 1.1, 1.3) is False                      # the arming sample never sells
    assert cq.tp_trail_hit(c.s, 1.0, 1.5, 1.4) is False                      # 1.35 trail level
    assert cq.tp_trail_hit(c.s, 1.0, 1.5, 1.34) is True
    assert cq.tp_trail_hit(c.s, 1.0, 1.25, 1.19) is True                     # floor at +20%
    assert cq.tp_trail_hit(c.s, 1.0, 1.25, 1.21) is False


def test_mirror_sell_after_trail_exit_is_noop():
    c, L = _L(**{"cpy.wallet": W})
    asyncio.run(L.on_buy(EV()))
    c.db.x("UPDATE gmgn_orders SET status='closed' WHERE a_kind='cpy'")
    n = len(c.gmgn.calls)
    asyncio.run(L.on_sell(EV(side="sell")))
    assert len(c.gmgn.calls) == n and c.db.one("SELECT COUNT(*) n FROM gmgn_orders WHERE sell_order_id IS NOT NULL")["n"] == 0


def test_close_push_headline_has_peak_and_exit(monkeypatch):
    c, clock, t, fc, ch, o = _open(monkeypatch)
    for m in (1.25, 1.40):
        _feed(t, o, m); run(t.trail_once()); clock.t += 2
    _feed(t, o, 1.25); run(t.trail_once())
    assert _o(c)["exit_reason"] == "cpy tp_trail"
    ch.add("SELLtx", int(clock.t), SELL_SOL, -TOK)
    ch.balance = 0
    clock.t += 15
    run(t.watch_once(pairs=[], strategies={}))
    sold = [x for x in c.notifier.sent if x["text"].startswith("Copy 57CL sold: trailing take profit")]
    assert len(sold) == 1, repr([x["text"][:90] for x in c.notifier.sent][-2:])
    first, second = sold[0]["text"].split("\n")[:2]
    assert "peak +40.0%" in second and "exit " in second and "Exit: trailing take profit" in sold[0]["text"]
    assert notif_label.who(sold[0]["kind"], sold[0]["text"]) == "Copy 57CL"
