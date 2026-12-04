"""DECISION 167 (owner t920u): YC Aggressive LIVE next to live Young Coin. Its own cap (8 open), its own $50 daily loss limit,
per-coin dedupe across YC and YC Aggressive, the paper hand-off, labels, and the watch-list fix (owner t923u / t925u)."""
import asyncio, json, time
import pytest
import config
import strat_f as _f
import yc_aggressive_live as yal
import yc_variants as yv
import notif_label as nl
from agents import gmgn_trader as gt
from tests.helpers import make_ctx, pair

LIVE = {"yca.enabled": True, "yca.mode": "LIVE"}
M = "MintYcA11111111111111111111111111111111pump"


def test_settings_defaults_off_protected_and_yc_untouched():
    by = config.BY_KEY
    assert by["yca.enabled"].default is False and by["yca.mode"].default == "PAPER"
    assert by["yca.trade_usd"].default == 10.0 and by["yca.max_trade_usd"].default == 10.0 and by["yca.max_loss_usd"].default == 50.0
    assert by["yca.max_open"].default == 8 and by["yca.min_liq_usd"].default == 20000.0 and by["yca.dip_reserve_usd"].default == 100.0 and by["yc.dip_reserve_usd"].default == 100.0
    for k in ("tp_pct", "stop_pct", "stop_confirm_s", "backstop_pct", "max_hold_min", "max_entry_slip_pct", "swap_slippage_pct",
              "tp_backup_s", "max_detect_lag_s", "min_trade_usd", "ticket_tiers"):
        assert by["yca." + k].default == by["yc." + k].default, k            # the live Young Coin exits / guards, unchanged
    assert all(k in config.PROTECTED for k in by if k.startswith("yca.")) and "yca.enabled" in config.HOTLOAD_PROTECTED
    assert by["yc.max_open"].default == 3 and by["yc.min_liq_usd"].default == 30000.0       # live Young Coin defaults untouched
    assert config.resolve("yca max open").key == "yca.max_open" and config.resolve("yc max open").key == "yc.max_open"
    c, _ = make_ctx()
    with pytest.raises(config.SettingError):
        c.s.set("yca.mode", "LIVE")                                              # protected: owner command only (force)


def test_inst_caps_and_kinds():
    c, _ = make_ctx(**LIVE)
    assert _f.inst_of("yca") is _f.YCA and "yca" in _f.A_KINDS and "yca" in gt.F_KINDS
    assert gt.strategy_caps(c.s, "YCA") == (8, 300) and gt.f_trade_cap(c.s, "YCA") == 10.0
    assert gt.strategy_caps(c.s, "YC") == (3, 300)
    assert "'yca'" in gt.SQL_KIND["A"] and gt.SQL_KIND["YCA"] == " AND a_kind='yca'"
    v = _f.sv(c.s, _f.YCA)
    conds = _f.conditions(v, 50_000_000)
    assert [x["order_type"] for x in conds] == ["profit_stop", "loss_stop"] and conds[1]["price_scale"] == "60"
    assert _f.exits_text(v) == _f.exits_text(_f.sv(c.s, _f.YC))


def _order(c, mint, kind="yca", status="open", pnl=None, closed=None, night=None):
    c.db.x("INSERT INTO gmgn_orders(ts,night,mode,mint,name,status,size_usd,sol_usd,lamports,a_kind,pnl_usd,closed_at,filled_at) "
           "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
           (time.time(), night or c.night, "LIVE", mint, "X", status, 10.0, 64.0, 156_000_000, kind, pnl, closed, time.time()))


def test_live_path_respects_its_own_max_open():
    c, _ = make_ctx(**LIVE)
    for i in range(8):
        _order(c, f"Held{i}" + "1" * 38)
    with pytest.raises(gt.CapError) as e:
        gt.check_caps(c.s, c.db, c.night, "LIVE", 10.0, 156_000_000, 64.0, 50 * 10**9, strategy="YCA")
    assert "8/8" in str(e.value)
    gt.check_caps(c.s, c.db, c.night, "LIVE", 10.0, 156_000_000, 64.0, 50 * 10**9, strategy="YC")     # YC's own slots are free


def test_open_cap_counts_only_yca_rows():
    c, _ = make_ctx(**LIVE)
    for i in range(7):
        _order(c, f"Held{i}" + "1" * 38)
    for i in range(3):
        _order(c, f"YcHe{i}" + "1" * 38, kind="yc")
    assert gt.open_count(c.db, "LIVE", "YCA") == 7 and gt.open_count(c.db, "LIVE", "YC") == 3
    gt.check_caps(c.s, c.db, c.night, "LIVE", 10.0, 156_000_000, 64.0, 50 * 10**9, strategy="YCA")   # 7/8: one slot left


def test_dip_reserve_applies_to_yca():
    c, _ = make_ctx(**{**LIVE, "yca.dip_reserve_usd": 200.0})
    with pytest.raises(gt.CapError) as e:          # 3.25 SOL at $64 ~ $208: a $10 buy would leave < $200 for Hot / Wide Dip
        gt.check_caps(c.s, c.db, c.night, "LIVE", 10.0, 156_000_000, 64.0, 3_250_000_000, strategy="YCA")
    assert "keeping $200" in str(e.value)


def test_dip_reserve_100_lets_a_10_buy_through():   # DECISION 168 (owner t925s3528): reserve $200 -> $100
    for strat, key in (("YCA", "yca.dip_reserve_usd"), ("YC", "yc.dip_reserve_usd")):
        c, _ = make_ctx(**{**LIVE, "yc.enabled": True, "yc.mode": "LIVE"})
        assert float(c.s[key]) == 100.0
        try:
            gt.check_caps(c.s, c.db, c.night, "LIVE", 10.0, 156_000_000, 64.0, 3_250_000_000, strategy=strat)
        except gt.CapError as e:
            assert "Hot Dip / Wide Dip" not in str(e), str(e)


def test_daily_loss_limit_is_its_own():
    c, _ = make_ctx(**{**LIVE, "yc.enabled": True, "yc.mode": "LIVE"})
    now = c.clock()
    _order(c, "Lost1" + "1" * 39, status="closed", pnl=-30.0, closed=now)
    assert _f.buy_block(c, _f.YCA) is None
    _order(c, "Lost2" + "1" * 39, status="closed", pnl=-20.5, closed=now)
    why = _f.buy_block(c, _f.YCA)
    assert why and "YC Aggressive" in why and "$50" in why
    assert _f.buy_block(c, _f.YC) is None                                        # live Young Coin's kill is separate
    _order(c, "YcLo1" + "1" * 39, kind="yc", status="closed", pnl=-49.0, closed=now)
    c2, _ = make_ctx(**LIVE)
    now = c2.clock()
    _order(c2, "YcLo1" + "1" * 39, kind="yc", status="closed", pnl=-60.0, closed=now)
    assert _f.buy_block(c2, _f.YCA) is None                                      # a YC loss never stops YC Aggressive


def test_kill_headline_starts_with_strategy():
    c, _ = make_ctx(**LIVE)
    _order(c, "Lost1" + "1" * 39, status="closed", pnl=-55.0, closed=c.clock())
    sent = []

    async def push(t):
        sent.append(t)
    asyncio.run(_f.kill_check(c, push=push, inst=_f.YCA))
    assert sent and sent[0].startswith("YC Aggressive: daily loss limit hit\n")


class FakeG:
    def __init__(self, res=None):
        self.calls, self.res = [], res or {"status": "open", "order_id": 7}

    async def f_buy(self, mint, name, symbol, price, liq, mc=None, info=None, inst="f", pair=None):
        self.calls.append(dict(mint=mint, inst=inst, price=price, info=info))
        return self.res


def _live(g=None, pairs=None, **kw):
    c, _ = make_ctx(**{**LIVE, **kw})
    c.gmgn = g or FakeG()

    async def dex_tokens(mints):
        return pairs if pairs is not None else [pair(m, price=0.001, liq=40000) for m in mints]
    c.net.dex_tokens = dex_tokens
    c.db.c.executescript(_f.YC.schema())
    return c, yal.YCALive(c, log_files=False)


def R(m=M):
    return {"mint": m, "name": "Agg", "symbol": "AGG", "migrated_at": time.time() - 200, "first_seen": time.time() - 200}


async def _drain(L):
    for _ in range(50):
        if not L.tasks:
            return
        await asyncio.sleep(0.01)


def test_buys_through_f_buy_with_inst_yca_once_per_coin():
    c, L = _live()

    async def go():
        L.signal(R(), time.time(), 0.001, 40000, {"buy_share": 0.6})
        L.signal(R(), time.time(), 0.001, 40000, {"buy_share": 0.6})      # in flight: ignored
        await _drain(L)
        L.signal(R(), time.time(), 0.001, 40000, {"buy_share": 0.6})      # bought: never again
        await _drain(L)
    asyncio.run(go())
    assert len(c.gmgn.calls) == 1 and c.gmgn.calls[0]["inst"] == "yca"
    assert c.db.one("SELECT action FROM strat_yca_signals WHERE mint=?", (M,))["action"] == "bought"


def test_never_a_coin_live_yc_traded_or_holds():
    c, L = _live()
    _order(c, M, kind="yc", status="open")
    asyncio.run(L.process(R(), time.time(), time.time(), 0.001, 40000, {}))
    assert c.gmgn.calls == []
    r = c.db.one("SELECT action, reason FROM strat_yca_signals WHERE mint=?", (M,))
    assert r["action"] == "passed" and "Young Coin" in r["reason"]
    c, L = _live()
    c.db.x("INSERT INTO strat_yc_signals(ts,night,mint,name,action,reason) VALUES(?,?,?,?,?,?)", (time.time(), c.night, M, "Agg", "bought", "open"))
    asyncio.run(L.process(R(), time.time(), time.time(), 0.001, 40000, {}))
    assert c.gmgn.calls == []


def test_never_rebuys_its_own_closed_coin():
    c, L = _live()
    _order(c, M, kind="yca", status="closed", pnl=1.0, closed=time.time() - 3 * 86400)
    asyncio.run(L.process(R(), time.time(), time.time(), 0.001, 40000, {}))
    assert c.gmgn.calls == []


def test_soft_refusal_retries_inside_window_but_capped():
    g = FakeG({"status": "refused", "reason": "Jupiter sell-quote failed"})
    c, L = _live(g=g)

    async def go():
        for _ in range(yal.ATTEMPTS + 3):
            L.signal(R(), time.time(), 0.001, 40000, {})
            await _drain(L)
    asyncio.run(go())
    assert len(g.calls) == yal.ATTEMPTS
    assert len(c.notifier.sent if hasattr(c.notifier, "sent") else []) <= 1


def test_drained_pool_and_no_pair_skip():
    c, L = _live(pairs=[pair(M, price=0.001, liq=0)])
    asyncio.run(L.process(R(), time.time(), time.time(), 0.001, 40000, {}))
    assert c.gmgn.calls == [] and "drained" in c.db.one("SELECT reason FROM strat_yca_signals")["reason"]


def test_off_means_no_order():
    c, _ = make_ctx()
    c.gmgn = FakeG()
    L = yal.YCALive(c, log_files=False)
    asyncio.run(L.process(R(), time.time(), time.time(), 0.001, 40000, {}))
    assert c.gmgn.calls == []


def test_window_expired_signal_ignored():
    c, L = _live()
    r = R(); r["migrated_at"] = time.time() - 2000
    L.signal(r, time.time(), 0.001, 40000, {})
    assert not L.tasks and c.gmgn.calls == []


def test_paper_handoff_is_a_sync_notice_and_failure_safe():
    c, _ = make_ctx()
    got = []
    c.yca_signal = lambda *a: got.append(a)
    V = yv.YCVariants.__new__(yv.YCVariants)
    V.c = c
    V.log = type("L", (), {"info": lambda *a, **k: None})()
    V.handoff({"mint": M, "name": "Agg"}, 1.0, 0.002, 30000, {"share": 0.55, "src": "gecko", "flags": {"top10": 12.0}})
    assert got and got[0][0]["mint"] == M and got[0][2] == 0.002 and got[0][4]["buy_share"] == 0.55 and got[0][4]["top10"] == 12.0

    def boom(*a):
        raise RuntimeError("x")
    c.yca_signal = boom
    V.handoff({"mint": M}, 1.0, 0.002, 30000, {})                               # never raises into the paper engine
    assert yv.PAPER_ONLY is True


def test_labels_and_push_format():
    assert nl.who("strat_yca", "YC Aggressive: bought Foo · $10.00 · LIVE") == "YC Aggressive"
    assert nl.is_labelled("YC Aggressive: sold Foo +12.0% · +$1.10 · LIVE")
    assert nl.telegram("strat_yca", "YC Aggressive: skipped Foo\nwhy") == "YC Aggressive: skipped Foo\nwhy"
    assert nl.who("strat_yc", "Young Coin: bought Foo") == "Young Coin"
    t, k = gt.f_label("GMGN · Bought Foo · $10.00 · 1 open", "gmgn", "yca")
    assert t.startswith("YC Aggressive: bought Foo") and k == "strat_yca"
    assert yal.fmt_push("skipped", "Foo", "price ran").startswith("YC Aggressive: skipped Foo\n")
    import webpush
    assert "strat_yca" in open(webpush.__file__).read()


def test_scorecard_shape_and_watch_list_drops_traded():
    c, _ = make_ctx(**LIVE)
    c.db.c.executescript(yv.SCHEMA)
    c.db.c.executescript(_f.YC.schema())
    now = time.time()
    for m, mig in (("Watch1" + "1" * 38, now - 200), ("Old111" + "1" * 38, now - 86400), ("Bought" + "1" * 38, now - 300)):
        c.db.x("INSERT INTO yv_evals(variant,mint,name,migrated_at,first_ts,last_ts,n,state,cats) VALUES(?,?,?,?,?,?,?,?,?)",
               ("agg", m, m[:6], mig, mig, now, 1, "watching", "{}"))
    _order(c, "Bought" + "1" * 38, kind="yca", status="closed", pnl=1.0, closed=now)
    d = yal.scorecard(c)
    assert d["key"] == "yca" and d["live"] is True and d["maxOpen"] == 8 and d["kill"]["limitUsd"] == 50.0
    assert [x["mint"][:6] for x in d["watchList"]] == ["Watch1"]
    assert d["today"]["trades"] == 1 and "skips" in d
