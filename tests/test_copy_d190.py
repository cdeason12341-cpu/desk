"""DECISION 190 (owner t1054u): a wallet on cpy.paper_wallets is watched, its buys are simulated only (never an order, push or live cap)."""
import asyncio, json, time
import config
import copy_a7nq as cq
from tests.test_copy_a7nq import _L, EV, W, W2, M


def _paper(L, c):
    c.s.set("cpy.paper_wallets", W, source="test", force=True)


def test_setting_defaults_empty_protected_hotload():
    sp = config.BY_KEY["cpy.paper_wallets"]
    assert sp.default == "" and "cpy.paper_wallets" in config.PROTECTED and "cpy.paper_wallets" in config.HOTLOAD_PROTECTED


def test_paper_wallet_buy_places_no_order_no_push_and_is_recorded_as_paper():
    c, L = _L(**{"cpy.wallet": W})
    _paper(L, c)
    assert L.is_paper() and cq.paper_list(c.s) == [W]
    asyncio.run(L.on_buy(EV()))
    assert c.gmgn.calls == []                                                  # never an order
    assert L.sent == []                                                        # never a push
    r = c.db.one("SELECT action, reason FROM strat_cpy_signals")
    assert r["action"] == "paper" and "(paper)" in r["reason"]
    m = c.db.one("SELECT * FROM cpy_missed")
    assert m["reason"].startswith("paper") and m["wallet"] == W and m["status"] == "tracking" and m["entry_ref"]
    assert c.db.one("SELECT COUNT(*) n FROM gmgn_orders WHERE a_kind='cpy'")["n"] == 0
    assert cq.missed_summary(c.db)["count"] == 0                               # paper rows stay out of the missed-copy stats
    assert cq.paper_summary(c.db)["count"] == 1


def test_non_paper_wallet_still_buys_live():
    c, L = _L(**{"cpy.wallet": W})
    c.s.set("cpy.paper_wallets", W2, source="test", force=True)
    assert not L.is_paper()
    asyncio.run(L.on_buy(EV()))
    assert len(c.gmgn.calls) == 1


def test_paper_wallet_ignores_live_loss_pause_and_never_alerts():
    c, L = _L(**{"cpy.wallet": W})
    _paper(L, c)
    info = json.dumps({"src": "copy_a7nq", "walletSrc": W, "walletLabel": "x"})
    c.db.x("INSERT INTO gmgn_orders(ts,night,mode,mint,name,status,a_kind,pnl_usd,closed_at,f_info,size_usd) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
           (time.time(), c.night, "LIVE", "Mx", "x", "closed", "cpy", -60.0, c.clock(), info, 50.0))
    assert cq.wallet_loss_today(c, W) == -60.0                                 # live loss stays on the live books
    asyncio.run(L.on_buy(EV()))
    assert c.db.one("SELECT action FROM strat_cpy_signals")["action"] == "paper"
    class N:
        sent = []
        async def push(self, *a, **k): self.sent.append(a)
    c.notifier = N()
    asyncio.run(L.wallet_pause_check())
    assert c.notifier.sent == []


def test_paper_guard_skip_is_tracked_but_quiet():
    c, L = _L(**{"cpy.wallet": W})
    _paper(L, c)
    # his fill is 100x lower than the pool price we would pay: the 5% guard refuses
    asyncio.run(L.on_buy(EV(tok=400_000_000_000_000)))
    assert c.gmgn.calls == [] and L.sent == []
    r = c.db.one("SELECT action, reason FROM strat_cpy_signals")
    assert r["action"] == "passed" and "(paper)" in r["reason"]


def test_paper_exit_on_his_sell_and_stop_and_summary():
    c, L = _L(**{"cpy.wallet": W})
    _paper(L, c)
    asyncio.run(L.on_buy(EV()))
    asyncio.run(L.on_sell(EV(side="sell")))
    m = c.db.one("SELECT * FROM cpy_missed")
    assert m["exit_ts"]                                                        # his sell = the paper exit
    # finish it through the tracker's maths
    c.db.x("UPDATE cpy_missed SET mirror_pct=10, mirror_usd=3.0, status='done'")
    ps = cq.paper_summary(c.db, W)
    assert ps["closed"] == 1 and ps["netUsd"] == 3.0 and ps["wins"] == 1
    assert cq.paper_summary(c.db, W2)["count"] == 0


def test_wallets_info_marks_paper():
    c, L = _L(**{"cpy.wallets": f"{W} {W2}"})
    c.s.set("cpy.paper_wallets", W, source="test", force=True)
    wi = cq.wallets_info(c)
    assert wi[0]["paper"] and "(paper)" in wi[0]["label"] and not wi[1]["paper"]
