"""DECISION 125 (owner t663u / t664u): Strat F surge breakout, LIVE via GMGN with a resting take-profit."""
import asyncio, json, os, sys
import config, notif_label, webpush
import strat_f as SF
from agents import gmgn_trader as gt
from tests.helpers import run, pair
from tests.test_a_loop import _setup, _o, _sells, _yield, M
from tests.test_a2_live import _a2, _live
from tests.test_gmgn_chain_close import TOK, SELL_SOL


def _f_live(c):
    for k, v in (("f.enabled", True), ("f.mode", "LIVE")):
        c.s.set(k, v, source="owner-chat t663u", force=True)


def _fbuy(t, mint=M):
    return run(t.f_buy(mint, "Cat", "CAT", 3.0e-05, 150000, 2_000_000, {"sigPx": 3.0e-05}))


def _bars(n=40, t0=1_799_990_000):
    """A coin that rose, pulled back, then broke out on volume on the last bar."""
    bars, px = [], 1.0
    for k in range(n - 1):
        o = px
        px = px * (1.02 if k < n - 12 else (0.985 if k < n - 6 else 1.004))
        bars.append([t0 + 60 * k, o, max(o, px) * 1.001, min(o, px) * 0.999, px, 100.0])
    hi = max(b[2] for b in bars[-15:])
    bars.append([t0 + 60 * (n - 1), px, hi * 1.03, px * 0.999, hi * 1.02, 400.0])
    return bars


COIN = dict(k_mc=1_500_000, born=1_799_000_000, liq0=30000, mc_from=60000, top10=20.0, bp=2.0)


def _P():
    c, *_ = _setup()
    return SF.params(c.s)


def test_settings_protected_and_hotload():
    for k in ("f.enabled", "f.mode", "f.trade_usd", "f.max_loss_usd", "f.max_open"):
        assert k in config.PROTECTED
    assert "f.enabled" in config.HOTLOAD_PROTECTED
    c, *_ = _setup()
    s = c.s
    assert s["f.enabled"] is False and s["f.mode"] == "PAPER" and s["f.trade_usd"] == 50 and s["f.max_loss_usd"] == 50
    assert s["f.max_open"] == 3 and s["f.tp_pct"] == 15 and s["f.stop_pct"] == 30 and s["f.backstop_pct"] == 40
    try:
        s.set("f.mode", "LIVE", source="x")
        assert False
    except config.SettingError:
        pass
    other = config.Settings(c.db)                       # a second process writes f.enabled -> the running one hot-loads it
    other.set("f.enabled", True, source="owner-chat t663u", force=True)
    assert "f.enabled" in s.sync() and s["f.enabled"] is True
    other.set("f.mode", "LIVE", source="owner-chat t663u", force=True)
    s.sync()
    assert s["f.mode"] == "PAPER"                       # protected mode still needs a restart


def test_signal_fires_on_breakout_and_matches_rules():
    P = _P()
    b = _bars()
    sig, why = SF.signal_at(b, len(b) - 1, P, COIN)
    assert sig and why == "", why
    assert sig["rise"] >= 15 and sig["pull"] >= 5 and sig["volx"] >= 1.5 and sig["up"] >= 0.5
    s2, w2 = SF.signal_at(b, len(b) - 1, P, COIN, last_signal=b[-1][0])
    assert s2 is None and w2 == "cooldown"
    low = dict(COIN, k_mc=100_000)
    assert SF.signal_at(b, len(b) - 1, P, low)[1].startswith("mc")
    assert SF.signal_at(b, len(b) - 1, P, dict(COIN, top10=60.0))[1].startswith("top10")
    assert SF.signal_at(b, len(b) - 1, P, dict(COIN, bp=20.0))[1].startswith("bundles")
    weak = [x[:] for x in b]; weak[-1][5] = 110.0
    assert SF.signal_at(weak, len(b) - 1, P, COIN)[1].startswith("volume")
    f = SF.features(b, len(b) - 1, P, COIN)
    assert f["green"] == 1 and f["above"] > 0 and f["volx"] >= 1.5


def test_backtest_parity_when_research_files_exist():
    if not os.path.exists("/workspace/stopbt/fss_bt.py"):
        return                                            # research box only
    sys.path.insert(0, "/workspace/stopbt")
    import fss_bt as F
    P = dict(F.E_DEF, mc_lo=1e6, mc_hi=1e8, liq_min=1e5, liq_mc=0.0, valid_rise=15, pull=5, age_max=10**9)
    n = 0
    for c in F.COINS:
        ref = [x["i"] - 1 for x in F.signals(c, P)]
        coin = dict(k_mc=c["k_mc"], born=c["born"], liq0=c["liq0"], mc_from=c["surges"][0][2], top10=c.get("top10"), bp=c.get("a_bp"))
        mine, last = [], -1e18
        for i in range(len(c["bars"]) - 2):
            if c["bars"][i][0] + 60 > F.END_T:
                break
            sg, _ = SF.signal_at(c["bars"], i, P, coin, last)
            if sg:
                mine.append(i); last = sg["tclose"]
        assert ref == mine
        n += len(ref)
    assert n > 0


def test_exit_rules():
    c, *_ = _setup()
    s = c.s
    o = {"entry_price": 1.0, "filled_at": 1000.0, "ts": 990.0}
    st = {}
    assert SF.exit_check(s, o, 0.69, 1010, st) is None          # -31%: under, not confirmed
    assert SF.exit_check(s, o, 0.69, 1069, st) is None
    assert SF.exit_check(s, o, 0.69, 1070, st) == "stop"        # 60 s below -30%
    st = {}
    SF.exit_check(s, o, 0.69, 1010, st)
    assert SF.exit_check(s, o, 0.75, 1040, st) is None and st["under"] is None   # back above resets
    st = {}
    assert SF.exit_check(s, o, 1.16, 1100, st) is None          # +16%: GMGN's resting take-profit first
    assert SF.exit_check(s, o, 1.16, 1104, st) == "tp"          # not filled after 4 s: desk backup
    assert SF.exit_check(s, o, 1.05, 1000 + 120 * 60, {}) == "maxhold"
    assert all(r in gt.EXIT_LABEL for r in SF.REASON.values())


def test_f_buy_live_resting_tp_and_backstop(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, ch = _setup()
    _f_live(c)
    res = _fbuy(t)
    assert res["status"] == "open" and res["order_id"] == 1
    o = _o(c)
    assert o["a_kind"] == "f" and o["no_surge"] == 1 and o["mode"] == "LIVE" and o["exits_phase"] is None
    conds = json.loads(o["conditions"])
    assert conds[0]["order_type"] == "profit_stop" and conds[0]["sell_ratio"] == "100"
    assert 15 < float(conds[0]["price_scale"]) < 18                 # +15% over the cost basis
    assert conds[1] == {"order_type": "loss_stop", "side": "sell", "price_scale": "40", "sell_ratio": "100"}
    assert o["size_usd"] == 50.0 and json.loads(o["f_info"])["sigPx"] == 3.0e-05
    heads = [m["text"].split("\n")[0] for m in c.notifier.sent]
    assert any(h.startswith("Strat F buying Cat") for h in heads) and any(h.startswith("Strat F bought Cat") for h in heads)
    assert not any(h.startswith("GMGN · ") for h in heads)
    assert gt.open_count(c.db, "LIVE", "F") == 1 and gt.open_count(c.db, "LIVE", "A") == 0 and gt.open_count(c.db, "LIVE", "A2") == 0
    assert gt.mint_held_live(c.db, M) == "Strat F"


def test_f_buy_refusals(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, ch = _setup()
    assert _fbuy(t)["status"] == "refused"                          # off by default
    c.s.set("f.enabled", True, source="t", force=True)
    assert _fbuy(t)["reason"] == "Strat F not LIVE"                 # PAPER never buys
    _f_live(c)
    c.db.set_meta(SF.TRIPPED, {"night": c.night, "net": -55.0})
    assert "off for the day" in _fbuy(t)["reason"]
    c.db.set_meta(SF.TRIPPED, None)
    c.s.set("f.enabled", False, source="owner-chat t663u", force=True)
    assert _fbuy(t)["status"] == "refused"
    assert not [1 for k, b in fc.calls if k == "swap"]


def test_a2_priority_and_f_never_blocks_a2(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, ch = _setup()
    _live(c); _f_live(c)
    assert _a2(c, t)["status"] == "open"
    r = _fbuy(t)
    assert r["status"] == "refused"                                 # A2.0 holds it
    c.db.x("UPDATE gmgn_orders SET status='closed' WHERE id=1")
    assert "A2.0" in _fbuy(t)["reason"]                             # A2.0 traded it tonight: priority
    # F traded and closed a coin tonight -> A2.0 can still buy it
    c2, clock2, t2, fc2, ch2 = _setup()
    _live(c2); _f_live(c2)
    assert _fbuy(t2)["status"] == "open"
    c2.db.x("UPDATE gmgn_orders SET status='closed', closed_at=?, pnl_usd=1 WHERE id=1", (clock2.t,))
    assert _a2(c2, t2)["status"] == "open"


def test_f_stop_sell_close_and_kill(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, ch = _setup()
    _f_live(c)
    t0 = clock.t
    assert _fbuy(t)["status"] == "open"
    e = _o(c)["entry_price"]
    clock.t = t0 + 10
    run(t.trail_once(pairs=[pair(M, price=e * 0.65)]))
    assert not _sells(fc)
    clock.t = t0 + 75
    run(t.trail_once(pairs=[pair(M, price=e * 0.65)]))               # 65 s under -30%: desk stop
    assert len(_sells(fc)) == 1 and _o(c)["exit_reason"] == "f stop"
    assert any(m["text"].startswith("Strat F selling Cat") for m in c.notifier.sent)
    ch.add("SELLtx", int(t0 + 76), SELL_SOL / 20, -TOK)            # big loss
    ch.balance = 0
    clock.t = t0 + 90
    run(t.watch_once(pairs=[], strategies={}))
    o = _o(c)
    assert o["status"] == "closed" and o["pnl_usd"] < -40
    sold = [m for m in c.notifier.sent if m["text"].startswith("Strat F sold Cat")]
    assert sold and "Exit: Strat F stop" in sold[-1]["text"]
    assert notif_label.who(sold[-1]["kind"], sold[-1]["text"]) == "Strat F"
    c.db.x("UPDATE gmgn_orders SET pnl_usd=-55 WHERE id=1")
    txt = run(SF.kill_check(c, push=None))
    assert txt and txt.startswith("Desk: Strat F kill hit")
    assert SF.buy_block(c) and run(SF.kill_check(c)) is None        # one alert
    assert "fkill=TRIPPED" in SF.kill_note(c)


def test_notifications_never_muted():
    c, *_ = _setup()
    c.s.set("gmgn.mode", "PAPER", source="t", force=True)
    c.s.set("gmgn.notify_when_paper", False, source="t", force=True)
    for kind, text in (("gmgn", "Strat F bought Cat · $50.00 · LIVE"), ("strat_f", "Strat F sold Cat +12.0% · +$5.10 · LIVE"),
                       ("alert", "Desk: Strat F kill hit\nx"), ("strat_f", "Strat F · Cat passed the scanner: breakout signal · LIVE\nUp 20%"),
                       ("strat_f", "Strat F online · LIVE\nWatching")):
        assert not notif_label.mute_paper_a(c.s, kind, text), text
        assert notif_label.is_labelled(text)
    w = webpush.labelled("strat_f", "Strat F bought Cat · $50.00 · LIVE\nexits", "MINT")
    assert w["cat"] == "trades" and w["url"] == "#/strf" and w["title"].startswith("Strat F bought")
    assert webpush.labelled("gmgn_alert", "Strat F ALERT Cat: x · LIVE", "MINT")["cat"] == "alerts"


class _Net:
    def __init__(self, pairs):
        self.pairs = pairs

    async def dex_tokens(self, mints):
        return [self.pairs[m] for m in mints if m in self.pairs]


def _feed_setup(mode):
    c, clock, t, fc, ch = _setup()
    c.s.set("f.enabled", True, source="t", force=True)
    if mode == "LIVE":
        c.s.set("f.mode", "LIVE", source="t", force=True)
    b = _bars(t0=clock.t - 60 * 41)
    c.db.x("INSERT INTO surges(ts,mint,pct,mc_from,mc_to,secs,window_s,status,night) VALUES(?,?,?,?,?,?,?,?,?)",
           (clock.t - 3600, M, 60, 60000, 96000, 30, 60, "room", c.night))
    c.db.x("INSERT INTO coins(mint,name,symbol,pool,migrated_at,first_seen,liq_at_scan,top10,night) VALUES(?,?,?,?,?,?,?,?,?)",
           (M, "Cat", "CAT", "POOL1", clock.t - 86400, clock.t - 86400, 30000, 20.0, c.night))
    px = b[-1][4]
    p = pair(M, price=px, liq=160000)
    p["marketCap"] = px * 1_500_000
    c.net = _Net({M: p})
    sf = SF.StratF(c, log_files=False)
    c.strat_f = sf

    async def bars(pool):
        return b
    sf.gecko_bars = bars
    return c, clock, t, fc, sf


def test_feed_paper_signal_logged_not_bought(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, sf = _feed_setup("PAPER")
    run(sf.tick())
    r = c.db.one("SELECT * FROM strat_f_signals")
    assert r and r["action"] == "paper" and r["mint"] == M
    assert c.db.one("SELECT COUNT(*) n FROM strat_f_evals")["n"] >= 1
    assert not [1 for k, b in fc.calls if k == "swap"]
    feed = sf.feed()
    assert feed[0]["mint"] == M and feed[0]["state"] == "signal (paper)" and feed[0]["mc"] and feed[0]["watchedMin"] == 60.0
    card = SF.scorecard(c)
    assert card["feed"][0]["mint"] == M and card["watching"] == 1 and card["live"] is False
    assert "on PAPER" in sf.hb_note()


def test_feed_live_signal_buys_and_pings(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, sf = _feed_setup("LIVE")
    run(sf.tick())
    r = c.db.one("SELECT * FROM strat_f_signals")
    assert r["action"] == "bought", r["reason"]
    o = _o(c)
    assert o["a_kind"] == "f" and json.loads(o["f_info"])["dexLiq"] == 160000
    heads = [m["text"].split("\n")[0] for m in c.notifier.sent]
    assert any(h.startswith("Strat F · Cat passed the scanner") for h in heads)
    assert sf.feed()[0]["state"] == "bought"
    run(sf.tick())                                                 # same bar again: no second signal (cooldown + evaluated)
    assert c.db.one("SELECT COUNT(*) n FROM strat_f_signals")["n"] == 1


def test_online_announce_once(monkeypatch):
    c, clock, t, fc, sf = _feed_setup("LIVE")
    c.db.set_meta("f_online_announce", 1)
    run(sf._announce_online())
    run(sf._announce_online())
    on = [m for m in c.notifier.sent if m["text"].startswith("Strat F online")]
    assert len(on) == 1 and "LIVE" in on[0]["text"].split("\n")[0]


def test_gecko_prefilter_and_429_retry(monkeypatch):
    c, clock, t, fc, sf = _feed_setup("PAPER")
    now = clock.t
    coin = {"bars_seen": True, "hist": [(now - 600, 1.0, 1.0), (now - 60, 1.30, 1.32), (now, 1.10, 1.10)]}
    ok, why = sf.wants_bars(coin, now)
    assert not ok and "under the 15m high" in why
    coin["hist"][-1] = (now, 1.29, 1.29)
    assert sf.wants_bars(coin, now)[0]
    assert sf.wants_bars({"hist": []}, now) == (True, "first candles")
    codes = [429, 429, 200]
    class R:
        def __init__(s, code): s.status_code = code
        def json(s): return {"data": {"attributes": {"ohlcv_list": []}}}
    class N:
        http = type("H", (), {"get": lambda self, *a, **k: None})()
        async def _send(self, req, to, label):
            return R(codes.pop(0))
    c.net = N()
    async def nosleep(s): return None
    sf._sleep = nosleep
    assert run(SF.StratF.gecko_bars(sf, "POOL")) == [] and sf.gecko_429 == 2


def test_f_ticket_tiers_50_20_then_wallet_min10():
    """DECISION 126 (owner t668u): $50 if the wallet covers it with fees/reserve, else $20, else what it covers down to $10."""
    import math
    c, *_ = _setup()
    s = c.s
    assert s["f.ticket_tiers"] == "50,20" and s["f.min_trade_usd"] == 10 and "f.ticket_tiers" in config.PROTECTED
    assert gt.f_tiers(s) == [50.0, 20.0] and SF._tiers(s) == "$50>$20>min$10"
    sol = 200.0
    need = lambda usd: gt.buy_cost_lamports(s, int(math.floor(usd / sol * gt.LAMPORTS)))
    assert gt.pick_a2_size(s, need(50), sol, None, tiers=gt.f_tiers(s), low=10)[0] == 50
    assert gt.pick_a2_size(s, need(50) - 1, sol, None, tiers=gt.f_tiers(s), low=10)[0] == 20
    usd = gt.pick_a2_size(s, need(15), sol, None, tiers=gt.f_tiers(s), low=10)[0]
    assert 10 <= usd < 20
    r = gt.pick_a2_size(s, need(9), sol, None, tiers=gt.f_tiers(s), low=10)
    assert r[0] is None and "$10.00 minimum" in r[2]
    try:
        s.set("f.ticket_tiers", "50,20,x", source="owner-chat t668u", force=True)
        assert False
    except config.SettingError:
        pass
    s.set("f.ticket_tiers", "20,50", source="owner-chat t668u", force=True)
    assert s["f.ticket_tiers"] == "50,20"


def test_f_buy_sizes_down_when_wallet_short(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, ch = _setup()
    _f_live(c)
    async def wl(fresh=False):
        return gt.buy_cost_lamports(c.s, int(30 / 150.0 * gt.LAMPORTS)) + int(c.s["gmgn.sol_reserve"] * gt.LAMPORTS)
    async def su():
        return 150.0
    t.wallet_lamports = wl
    t.sol_usd = su
    res = _fbuy(t)
    assert res["status"] == "open", res
    assert _o(c)["size_usd"] == 20.0
