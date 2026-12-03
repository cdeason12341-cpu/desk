"""DECISION 156 (owner t881u / t881s3216): Young Coin LIVE at TP12, $10, through the f_buy path (a_kind 'yc')."""
import asyncio
import config
import strat_f as _f
import young_coin_live as ycl
import notif_label as nl
from agents import gmgn_trader as gt
from tests.helpers import make_ctx, pair


def test_settings_defaults_off_and_protected():
    by = config.BY_KEY
    assert by["yc.enabled"].default is False and by["yc.mode"].default == "PAPER"
    assert by["yc.tp_pct"].default == 12.0 and by["yc.trade_usd"].default == 10.0 and by["yc.max_trade_usd"].default == 10.0
    assert by["yc.stop_pct"].default == 40.0 and by["yc.stop_confirm_s"].default == 60 and by["yc.backstop_pct"].default == 60.0
    assert by["yc.max_hold_min"].default == 120.0 and by["yc.max_open"].default == 3 and by["yc.max_entry_slip_pct"].default == 4.0
    assert all(k in config.PROTECTED for k in by if k.startswith("yc."))
    assert "yc.enabled" in config.HOTLOAD_PROTECTED
    assert config.resolve("young coin").key == "yc.enabled" and config.resolve("yc tp").key == "yc.tp_pct"
    assert config.resolve("young").key == "scanner.young_priority_min"          # the old scanner alias is untouched


def test_inst_view_and_caps():
    c, _ = make_ctx(**{"yc.enabled": True, "yc.mode": "LIVE"})
    I = _f.inst_of("yc")
    assert I is _f.YC and I.label == "Young Coin" and "yc" in _f.A_KINDS and "yc" in gt.F_KINDS
    v = _f.sv(c.s, I)
    assert v["f.tp_pct"] == 12.0 and v["f.enabled"] is True and v["f.mode"] == "LIVE"
    assert _f.trail_cfg(v) == (0.0, 0.0)                                       # no Quick Flip trail on Young Coin
    assert gt.strategy_caps(c.s, "YC") == (3, 300) and gt.f_trade_cap(c.s, "YC") == 10.0
    assert "YC" in gt.STRATEGIES and gt.STRATEGY_SHARE_KEY["YC"] == "yc.live_wallet_share_pct"
    assert "'yc'" in gt.SQL_KIND["A"] and gt.SQL_KIND["YC"] == " AND a_kind='yc'"
    conds = _f.conditions(v, 50_000_000)
    assert [x["order_type"] for x in conds] == ["profit_stop", "loss_stop"] and conds[1]["price_scale"] == "60"
    assert "+12%" in _f.exits_text(v) and "max hold 120 min" in _f.exits_text(v)


def test_exit_rules_tp_stop_maxhold():
    c, _ = make_ctx()
    v = _f.sv(c.s, _f.YC)
    o = {"entry_price": 1.0, "filled_at": 1000.0, "ts": 1000.0}
    st = {}
    assert _f.exit_check(v, o, 1.13, 1010, st) is None                          # TP seen, desk backup waits tp_backup_s
    assert _f.exit_check(v, o, 1.13, 1015, st) == "tp"
    st = {}
    assert _f.exit_check(v, o, 0.59, 1100, st) is None and _f.exit_check(v, o, 0.59, 1161, st) == "stop"
    assert _f.exit_check(v, o, 1.05, 1000 + 120 * 60, {}) == "maxhold"


def test_labels():
    assert nl.who("strat_yc", "Young Coin: bought Foo · $10.00 · LIVE") == "Young Coin"
    assert nl.is_labelled("Young Coin: sold Foo +12.0% · +$1.10 · LIVE")
    assert nl.who("young_paper", "Young Coin: paper book tp12 reached 100 trades") == "Young Coin"
    t, k = gt.f_label("GMGN · Bought Foo · $10.00 · 1 open", "gmgn", "yc")
    assert t.startswith("Young Coin: bought Foo") and k == "strat_yc"


class FakeG:
    def __init__(self, res=None):
        self.calls, self.res = [], res or {"status": "open", "order_id": 7}

    async def f_buy(self, mint, name, symbol, price, liq, mc=None, info=None, inst="f", pair=None):
        self.calls.append(dict(mint=mint, inst=inst, price=price, info=info, pair=pair))
        return self.res


def _ctx(live=True, pairs=None, g=None):
    kw = {"yc.enabled": True, "yc.mode": "LIVE"} if live else {}
    c, _ = make_ctx(**kw)
    c.gmgn = g or FakeG()

    async def dex_tokens(mints):
        return pairs or []
    c.net.dex_tokens = dex_tokens
    return c


R = {"mint": "MintYc111111111111111111111111111111111pump", "name": "Yc", "symbol": "YC", "migrated_at": 1.0, "first_seen": 1.0}


def test_off_never_buys():
    c = _ctx(live=False)
    y = ycl.YoungCoinLive(c, log_files=False)
    asyncio.run(y.process(dict(R), 1.0, 2.0, 0.001, 60000, {}))
    assert c.gmgn.calls == [] and c.db.one("SELECT action FROM strat_yc_signals")["action"] == "off"


def test_dex_liq_zero_and_no_pair_skip():
    p = pair(R["mint"], price=0.001, liq=0)
    c = _ctx(pairs=[p])
    y = ycl.YoungCoinLive(c, log_files=False)
    asyncio.run(y.process(dict(R), 1.0, 2.0, 0.001, 60000, {}))
    assert c.gmgn.calls == [] and "liquidity $0" in c.db.one("SELECT reason FROM strat_yc_signals")["reason"]
    c = _ctx(pairs=[])
    ycl.PAIR_GAP_S = 0
    y = ycl.YoungCoinLive(c, log_files=False)
    asyncio.run(y.process(dict(R), 1.0, 2.0, 0.001, 60000, {}))
    assert c.gmgn.calls == [] and "no DexScreener pair" in c.db.one("SELECT reason FROM strat_yc_signals")["reason"]


def test_blocked_pool_skips_before_buy():
    p = pair(R["mint"], price=0.001, liq=60000)
    c = _ctx(pairs=[p])
    c.db.x("INSERT INTO coins(mint,name,pool_label,first_seen) VALUES(?,?,?,?)", (R["mint"], "Yc", "fluxbeam", 1.0))
    y = ycl.YoungCoinLive(c, log_files=False)
    asyncio.run(y.process(dict(R), 1.0, 2.0, 0.001, 60000, {}))
    assert c.gmgn.calls == [] and "blocked by desk list" in c.db.one("SELECT reason FROM strat_yc_signals")["reason"]


def test_live_buys_through_f_buy_inst_yc_once():
    p = pair(R["mint"], price=0.00102, liq=61000)
    c = _ctx(pairs=[p])
    y = ycl.YoungCoinLive(c, log_files=False)
    asyncio.run(y.process(dict(R), 1.0, 2.0, 0.001, 60000, {"buy_share": 0.7}))
    assert len(c.gmgn.calls) == 1
    call = c.gmgn.calls[0]
    assert call["inst"] == "yc" and call["info"]["sigPx"] == 0.001 and call["info"]["liqEst"] == 60000 and call["pair"] is p
    assert c.db.one("SELECT action FROM strat_yc_signals")["action"] == "bought"
    asyncio.run(y.process(dict(R), 1.0, 2.0, 0.001, 60000, {}))                 # one live entry per coin
    assert len(c.gmgn.calls) == 1


def test_scorecard_live_book():
    c = _ctx()
    d = ycl.scorecard(c)
    assert d["name"] == "Young Coin" and d["key"] == "yc" and d["live"] is True and d["tradeUsd"] == 10.0 and d["maxOpen"] == 3
    assert "+12%" in d["exits"] and "Real money" in d["note"]


def test_announce_once():
    sent = []

    class N:
        async def push(self, text, buttons=None, kind="info", mint=None):
            sent.append((text, kind))
    c = _ctx()
    c.notifier = N()
    c.db.set_meta(ycl.ANNOUNCE, "Desk: Young Coin is live (TP12, $10) — Quick Flip stays paused")
    y = ycl.YoungCoinLive(c, log_files=False)
    asyncio.run(y.housekeeping()); asyncio.run(y.housekeeping())
    assert len(sent) == 1 and sent[0][0].startswith("Desk: Young Coin is live (TP12, $10)") and "LIVE · $10 a buy" in sent[0][0]
    assert nl.who(sent[0][1], sent[0][0]) == "Desk" and c.db.meta(ycl.ANNOUNCE) is None
