"""DECISION 138 (owner t762s2649 / t763u): Quick Flip, LIVE, $10 buys of fresh migrations in a $9k-$50k market-cap band."""
import asyncio, json, time
import config, notif_label, webpush
import strat_f as SF
import quick_flip as QF
from agents import gmgn_trader as gt
from tests.helpers import run, pair
from tests.test_a_loop import _setup, _o, _sells, _yield, M


def _qf_live(c, reserve=0.0):
    for k, v in (("qf.enabled", True), ("qf.mode", "LIVE"), ("qf.dip_reserve_usd", reserve)):
        c.s.set(k, v, source="owner-chat card t762s2649", force=True)
    g = getattr(c, "gmgn", None)
    if g is not None and getattr(g, "client", None) is not None:
        g.client.wallet_sol = 3.0


def _qbuy(t, mint=M, liq=30000, mc=20000):
    return run(t.f_buy(mint, "Cat", "CAT", 3.0e-05, liq, mc, {"sigPx": 3.0e-05}, inst="qf"))


def test_settings_defaults_and_protected():
    c, *_ = _setup()
    s = c.s
    assert s["qf.enabled"] is False and s["qf.mode"] == "PAPER"          # off until the owner command
    assert (s["qf.trade_usd"], s["qf.max_open"], s["qf.budget_usd"], s["qf.loss_stop_usd"]) == (10, 5, 50, 50)
    assert (s["qf.min_mc_usd"], s["qf.max_mc_usd"], s["qf.tp_pct"], s["qf.max_hold_min"], s["qf.delay_min"]) == (9000, 50000, 15, 10, 5)
    assert s["qf.swap_slippage_pct"] == 5 and s["qf.backstop_pct"] == 95 and s["qf.stop_pct"] == 100
    for k in ("qf.enabled", "qf.mode", "qf.trade_usd", "qf.budget_usd", "qf.loss_stop_usd", "qf.max_open", "qf.min_mc_usd"):
        assert k in config.PROTECTED
    assert "qf.enabled" in config.HOTLOAD_PROTECTED
    assert s["f.mode"] == "PAPER" and s["hd.mode"] == "PAPER"            # nothing else moved


def test_entry_time_and_band():
    assert QF.decision_ts(1000, 0) == 1300                               # migration + 5 min
    assert QF.decision_ts(1000, 1200) == 1300
    assert QF.decision_ts(1000, 1500) == 1500                            # first seen later than migration + 5 min: first_seen
    assert QF.in_band(9000, 9000, 50000) and QF.in_band(50000, 9000, 50000)
    assert not QF.in_band(8999, 9000, 50000) and not QF.in_band(50001, 9000, 50000) and not QF.in_band(None, 9000, 50000)


def test_band_filter_in_process(monkeypatch):
    c, clock, t, fc, ch = _setup()
    _qf_live(c)
    q = QF.QuickFlip(c, log_files=False)
    import agents.scanner as sc
    seen = {}

    async def dex(mints):
        return [pair(M, price=3.0e-05)]
    c.net.dex_tokens = dex
    monkeypatch.setattr(sc, "market_cap", lambda p: seen["mc"])
    now = time.time()
    r = {"mint": M, "name": "Cat", "symbol": "CAT", "migrated_at": now - 305, "first_seen": now - 200}
    for mc, want in ((8000, "passed"), (60000, "passed")):
        seen["mc"] = mc
        c.db.x("DELETE FROM strat_qf_signals")
        run(q.process(r, now - 5))
        row = c.db.one("SELECT * FROM strat_qf_signals ORDER BY id DESC LIMIT 1")
        assert row["action"] == want and "outside" in row["reason"]
        assert not c.db.one("SELECT id FROM gmgn_orders WHERE a_kind='qf'")
    seen["mc"] = 9000
    c.db.x("DELETE FROM strat_qf_signals")
    run(q.process(r, now - 5))
    row = c.db.one("SELECT * FROM strat_qf_signals ORDER BY id DESC LIMIT 1")
    assert row["action"] == "bought"
    o = c.db.one("SELECT * FROM gmgn_orders WHERE a_kind='qf'")
    assert o and abs(o["size_usd"] - 10) < 0.01
    info = json.loads(o["f_info"])
    assert "fillVsQuotePct" in info and info["sigPx"] == 3.0e-05            # fill vs quote recorded on every trade


def test_budget_caps_open_cost_at_50(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, ch = _setup()
    _qf_live(c)
    c.s.set("qf.max_open", 20, source="t", force=True)                    # isolate the dollar budget from the slot count
    mints = [f"MINT{i:040d}"[:44] for i in range(7)]
    res = []
    for m in mints:
        res.append(_qbuy(t, mint=m))
    opened = c.db.rows("SELECT * FROM gmgn_orders WHERE a_kind='qf' AND status IN ('open','pending','submitting')")
    assert len(opened) == 5 and abs(sum(o["size_usd"] for o in opened) - 50) < 0.1
    assert any("budget" in str(r.get("reason")) for r in res if r and r.get("status") == "refused")


def test_max_five_open(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, ch = _setup()
    _qf_live(c)
    c.s.set("qf.budget_usd", 500, source="t", force=True)
    for i in range(7):
        _qbuy(t, mint=f"MINT{i:040d}"[:44])
    assert len(c.db.rows("SELECT id FROM gmgn_orders WHERE a_kind='qf' AND status IN ('open','pending','submitting')")) == 5


def test_dip_reserve_keeps_wallet_free(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, ch = _setup()
    _qf_live(c, reserve=100000.0)
    r = _qbuy(t)
    assert r["status"] == "refused" and "Hot Dip / Wide Dip" in r["reason"]


def test_loss_stop_until_reenabled(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, ch = _setup()
    _qf_live(c)
    assert QF.buy_block(c) is None
    now = time.time()
    c.db.x("INSERT INTO gmgn_orders(ts,night,mode,mint,name,status,a_kind,pnl_usd,closed_at,size_usd) VALUES(?,?,?,?,?,?,?,?,?,?)",
           (now - 100, c.night, "LIVE", "X" * 44, "Old", "closed", "qf", -49.0, now - 50, 10))
    assert QF.buy_block(c) is None                                        # -$49: still trading
    c.db.x("INSERT INTO gmgn_orders(ts,night,mode,mint,name,status,a_kind,pnl_usd,closed_at,size_usd) VALUES(?,?,?,?,?,?,?,?,?,?)",
           (now - 90, c.night, "LIVE", "Y" * 44, "Old2", "closed", "qf", -1.0, now - 40, 10))
    why = QF.buy_block(c)
    assert why and "loss stop" in why and "re-enable" in why
    assert SF.buy_block(c, "qf") == why
    r = _qbuy(t)
    assert r["status"] == "refused" and "loss stop" in r["reason"]
    # not a daily reset: still stopped after the night rolls
    c.night = "next-night"
    assert QF.buy_block(c)
    QF.reenable(c, now=now)
    assert QF.buy_block(c) is None
    assert _qbuy(t)["status"] == "open"


def test_ten_minute_time_exit_and_backup_take_profit(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, ch = _setup()
    _qf_live(c)
    t0 = clock.t
    assert _qbuy(t)["status"] == "open"
    e = _o(c)["entry_price"]
    o = _o(c)
    assert o["a_kind"] == "qf"
    s = SF.sv(c.s, SF.QF)
    st = {}
    assert SF.exit_check(s, o, e * 1.0, t0 + 9 * 60, st) is None          # 9 min flat: held
    assert SF.exit_check(s, o, e * 1.0, t0 + 10 * 60 + 1, st) == "maxhold"   # 10 min: market sell
    assert SF.QF.reason["maxhold"] == "qf max hold"
    st = {}
    assert SF.exit_check(s, o, e * 0.30, t0 + 120, st) is None            # no stop: -70% is held (GMGN -95% backstop only)
    assert SF.exit_check(s, o, e * 1.16, t0 + 100, st) is None and SF.exit_check(s, o, e * 1.16, t0 + 105, st) == "tp"
    cond = SF.conditions(s, 1_000_000_000)
    assert [x["order_type"] for x in cond] == ["profit_stop", "loss_stop"] and cond[1]["price_scale"] == "95"
    run(t.trail_once(pairs=[pair(M, price=e)]))
    clock.t = t0 + 10 * 60 + 5
    run(t.trail_once(pairs=[pair(M, price=e)]))
    assert len(_sells(fc)) == 1 and _o(c)["exit_reason"] == "qf max hold"
    assert any(m["text"].startswith("Quick Flip: selling Cat") for m in c.notifier.sent), [m["text"][:80] for m in c.notifier.sent]


def test_labels_and_routing():
    c, *_ = _setup()
    assert notif_label.who("strat_qf", "Quick Flip: bought Cat · $10.00 · LIVE") == "Quick Flip"
    assert notif_label.who("gmgn", "Quick Flip: sold Cat +15.0%") == "Quick Flip"
    assert not notif_label.mute_paper_a(c.s, "strat_qf", "Quick Flip: bought Cat · $10.00 · LIVE")
    w = webpush.labelled("strat_qf", "Quick Flip: bought Cat · $10.00 · LIVE\nexits", "MINT")
    assert w["url"] == "#/strqf" and w["title"].startswith("Quick Flip: bought")
    assert gt.f_label("GMGN · Bought Cat · $10", "gmgn", "qf")[0].startswith("Quick Flip: bought Cat")
    assert "'qf'" in gt.SQL_KIND["A"]


def test_scorecard_separate_and_not_in_a(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, ch = _setup()
    _qf_live(c)
    d = QF.scorecard(c)
    assert d["name"] == "Quick Flip" and d["budgetUsd"] == 50 and d["tradeUsd"] == 10 and d["maxOpen"] == 5
    assert "9,000" in d["entry"] and "50,000" in d["entry"] and "+15%" in d["exits"] and "10 min" in d["exits"]
    assert d["kill"]["limitUsd"] == 50
