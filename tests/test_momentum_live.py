"""DECISION 198: Momentum A / B LIVE leg wiring (no network, no orders)."""
import os, sys, json, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config, strat_f as _f, notif_label
from agents import gmgn_trader as gt


def test_settings_and_view():
    for k, v in {"momentum.live": False, "momentum.usd": 25.0, "momentum.max_open": 5, "momentum.daily_loss": 50.0,
                 "momentum.tp_pct": 10.0, "momentum.tp_trail_pct": 5.0, "momentum.stop_pct": 8.0, "momentum.stop_confirm_s": 0,
                 "momentum.max_hold_min": 60.0, "momentum.min_trade_usd": 3.0, "momentum.mode": "LIVE"}.items():
        assert config.BY_KEY[k].default == v, k
    assert "momentum.enabled" not in config.BY_KEY and "momentum.trade_usd" not in config.BY_KEY
    assert {"momentum.live", "momentum.usd", "momentum.max_open", "momentum.daily_loss"} <= config.HOTLOAD_PROTECTED
    assert "momentum.live" in config.PROTECTED
    d = {"momentum.live": True, "momentum.usd": 25.0, "momentum.daily_loss": 50.0, "momentum.tp_pct": 10.0, "momentum.tp_trail_pct": 5.0}
    v = _f.sv(d, _f.MOM)
    assert v["f.enabled"] is True and v["f.trade_usd"] == 25.0 and v["f.max_loss_usd"] == 50.0
    from qf_trail import trail_cfg
    assert trail_cfg(v) == (10.0, 5.0)


def test_inst_and_kinds():
    assert _f.inst_of("mom") is _f.MOM and _f.inst_of({"a_kind": "mom"}) is _f.MOM
    assert "mom" in gt.F_KINDS and "MOM" in gt.STRATEGIES
    assert "'mom'" in gt.SQL_KIND["A"] and gt.SQL_KIND["MOM"] == " AND a_kind='mom'"
    assert _f.row_label({"a_kind": "mom", "f_info": json.dumps({"walletLabel": "Momentum B"})}) == "Momentum B"
    s = {"momentum.usd": 25.0, "momentum.max_open": 5, "momentum.max_tickets_night": 200}
    assert gt.f_trade_cap(s, "MOM") == 25.0 and gt.strategy_caps(s, "MOM") == (5, 200)


def test_labels():
    assert notif_label.who("strat_mom", "Momentum A: bought FOO · LIVE") == "Momentum A"
    assert notif_label.who("strat_mom", "Momentum B stop hit: sold FOO -9.1%") == "Momentum B"
    assert notif_label.who("info", "Momentum C (paper): bought FOO") == "Momentum C (paper)"
    assert notif_label.is_labelled("Momentum A: bought FOO")
    t, k = gt.f_label("GMGN · Bought FOO · $25.00", "gmgn", "mom", "Momentum A")
    assert t.startswith("Momentum A: bought FOO") and k == "strat_mom"


# ---------------- desk harness (tests.helpers.make_ctx): caps, kill, buy hand-off
import asyncio, sqlite3
import pytest
from tests.helpers import make_ctx, pair
import momentum_live as ml

LIVE = {"momentum.live": True}
MM = "MintMom111111111111111111111111111111111pump"


def _order(c, mint, kind="mom", status="open", pnl=None, closed=None, variant="A"):
    c.db.x("INSERT INTO gmgn_orders(ts,night,mode,mint,name,status,size_usd,sol_usd,lamports,a_kind,pnl_usd,closed_at,filled_at,f_info) "
           "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
           (time.time(), c.night, "LIVE", mint, "X", status, 25.0, 140.0, 178_000_000, kind, pnl, closed, time.time(),
            json.dumps({"variant": variant, "walletLabel": f"Momentum {variant}"})))


def test_combined_max_open_and_not_counted_as_strat_a():
    c, _ = make_ctx(**LIVE)
    for i in range(5):
        _order(c, f"Held{i}" + "1" * 38, variant="A" if i % 2 else "B")
    assert gt.open_count(c.db, "LIVE", "MOM") == 5 and gt.open_count(c.db, "LIVE", "A") == 0 and gt.open_count(c.db, "LIVE", "CPY") == 0
    with pytest.raises(gt.CapError) as e:
        gt.check_caps(c.s, c.db, c.night, "LIVE", 25.0, 178_000_000, 140.0, 50 * 10**9, strategy="MOM")
    assert "5/5" in str(e.value)
    gt.check_caps(c.s, c.db, c.night, "LIVE", 8.0, 57_000_000, 140.0, 50 * 10**9, strategy="CPY")   # copy slots untouched


def test_daily_loss_is_its_own_and_status():
    c, _ = make_ctx(**LIVE)
    now = c.clock()
    _order(c, "Lost1" + "1" * 39, status="closed", pnl=-30.0, closed=now)
    assert _f.buy_block(c, _f.MOM) is None
    _order(c, "Lost2" + "1" * 39, status="closed", pnl=-20.5, closed=now)
    why = _f.buy_block(c, _f.MOM)
    assert why and "Momentum" in why and "$50" in why
    assert _f.buy_block(c, _f.CPY) is None                                    # copy's kill is separate
    sent = []

    async def push(t):
        sent.append(t)
    asyncio.run(_f.kill_check(c, push=push, inst=_f.MOM))
    assert sent and sent[0].startswith("Momentum: daily loss limit hit\n")
    L = ml.MomentumLive(c, log_files=False)
    assert L.status() == "paused (loss cap)"
    c2, _ = make_ctx()
    assert ml.MomentumLive(c2, log_files=False).status() == "off"             # ships off until the owner command


class FakeG:
    def __init__(self):
        self.calls = []

    async def f_buy(self, mint, name, symbol, price, liq, mc=None, info=None, inst="f", pair=None):
        self.calls.append(dict(mint=mint, inst=inst, info=dict(info), label=_f.CPY_WALLET_LABEL.get()))
        return {"status": "open", "order_id": 9}


def _mdb(tmp_path, rows):
    p = str(tmp_path / "m.db")
    con = sqlite3.connect(p)
    con.execute("CREATE TABLE live_signals(id INTEGER PRIMARY KEY, ts REAL, variant TEXT, mint TEXT, symbol TEXT, pair TEXT, "
                "signal_px REAL, score INTEGER, liq REAL, mc REAL, age_min REAL, eval_id INTEGER, info TEXT)")
    for r in rows:
        con.execute("INSERT INTO live_signals(ts,variant,mint,symbol,pair,signal_px,score,liq,mc,age_min,eval_id,info) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", r)
    con.commit(); con.close()
    return p


def test_signal_handoff_buys_with_inst_mom_and_label(tmp_path, monkeypatch):
    c, _ = make_ctx(**LIVE)
    c.gmgn = FakeG()

    async def dex_tokens(mints):
        return [pair(m, price=0.001, liq=40000) for m in mints]
    c.net.dex_tokens = dex_tokens
    p = _mdb(tmp_path, [])
    monkeypatch.setattr(ml, "MOM_DB", p)
    L = ml.MomentumLive(c, log_files=False)
    assert L.poll() == [] and L.last_id == 0                               # starts after the newest row: no replay
    now = time.time()
    con = sqlite3.connect(p)
    for r in [(now, "A", MM, "MOMA", "P", 0.001, 70, 40000, 90000, 120, 1, "{}"),
              (now, "C", "MintC" + "1" * 39, "C", "P", 0.001, 70, 40000, 90000, 120, 2, "{}"),
              (now - 120, "B", "MintOld" + "1" * 37, "O", "P", 0.001, 70, 40000, 90000, 120, 3, "{}")]:
        con.execute("INSERT INTO live_signals(ts,variant,mint,symbol,pair,signal_px,score,liq,mc,age_min,eval_id,info) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", r)
    con.commit(); con.close()
    sigs = L.poll()
    assert len(sigs) == 3
    for s_ in sigs:
        asyncio.run(L.process(s_))
    assert len(c.gmgn.calls) == 1 and c.gmgn.calls[0]["inst"] == "mom" and c.gmgn.calls[0]["label"] == "Momentum A"
    assert c.gmgn.calls[0]["info"]["walletLabel"] == "Momentum A" and c.gmgn.calls[0]["info"]["variant"] == "A"
    acts = {r["mint"]: (r["action"], r["reason"]) for r in c.db.rows("SELECT mint, action, reason FROM strat_mom_signals")}
    assert acts[MM][0] == "bought" and "not a live variant" in acts["MintC" + "1" * 39][1] and "old" in acts["MintOld" + "1" * 37][1]
    _order(c, MM, status="closed", pnl=1.0, closed=time.time() - 60)
    assert "cooldown" in ml.cooldown_block(c.db, MM)


def test_scorecard_shape(tmp_path, monkeypatch):
    c, _ = make_ctx(**LIVE)
    monkeypatch.setattr(ml, "MOM_DB", str(tmp_path / "missing.db"))
    _order(c, MM, variant="B")
    _order(c, "Clos1" + "1" * 39, status="closed", pnl=2.5, closed=c.clock(), variant="A")
    d = ml.scorecard(c)
    assert d["status"] == "armed" and d["live"] and d["tradeUsd"] == 25.0 and d["maxOpen"] == 5
    assert len(d["books"]["B"]["open"]) == 1 and d["books"]["A"]["today"]["netUsd"] == 2.5 and d["books"]["A"]["all"]["trades"] == 1
    json.dumps(d)
