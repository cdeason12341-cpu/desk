"""DECISION 125 (owner t663u / t664u): Wide Dip surge breakout, LIVE via GMGN with a resting take-profit."""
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
    g = getattr(c, "gmgn", None)
    if g is not None and getattr(g, "client", None) is not None:
        g.client.wallet_sol = 3.0          # DECISION 132: test wallet must cover the $100 ticket (SameClient is 1 SOL)


def _fbuy(t, mint=M, liq=150000):
    return run(t.f_buy(mint, "Cat", "CAT", 3.0e-05, liq, 2_000_000, {"sigPx": 3.0e-05}))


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
    assert s["f.enabled"] is False and s["f.mode"] == "PAPER" and s["f.trade_usd"] == 100 and s["f.max_loss_usd"] == 100
    assert s["f.liq_pct_size"] == 0.1 and s["f.max_trade_usd"] == 200 and s["f.min_trade_usd"] == 10
    assert s["f.max_open"] == 3 and s["f.tp_pct"] == 12 and s["f.stop_pct"] == 40 and s["f.backstop_pct"] == 60     # DECISION 131: TP +12%
    assert s["f.stop_confirm_s"] == 60 and s["f.rise_pct"] == 15 and s["f.max_hold_min"] == 120
    assert s["f.max_entry_slip_pct"] == 4 and s["f.swap_slippage_pct"] == 3 and s["f.prearm"] is True
    for k in ("f.max_entry_slip_pct", "f.swap_slippage_pct", "f.prearm"):
        assert k in config.PROTECTED
    assert s["f.cooldown_after_loss_only"] is False and s["hd.cooldown_after_loss_only"] is False
    assert s["f.cooldown_s"] == 3600 and s["hd.cooldown_s"] == 3600
    for k in ("f.cooldown_after_loss_only", "hd.cooldown_after_loss_only"):
        assert k in config.PROTECTED and k in config.HOTLOAD_PROTECTED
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
    assert SF.exit_check(s, o, 0.59, 1010, st) is None          # -41%: under, not confirmed
    assert SF.exit_check(s, o, 0.59, 1069, st) is None
    assert SF.exit_check(s, o, 0.59, 1070, st) == "stop"        # 60 s below -40%
    st = {}
    SF.exit_check(s, o, 0.59, 1010, st)
    assert SF.exit_check(s, o, 0.65, 1040, st) is None and st["under"] is None   # back above resets
    st = {}
    assert SF.exit_check(s, o, 1.13, 1100, st) is None          # +13%: GMGN's resting take-profit first
    assert SF.exit_check(s, o, 1.13, 1104, st) == "tp"          # not filled after 4 s: desk backup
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
    assert 12 < float(conds[0]["price_scale"]) < 15                 # +12% over the cost basis (fees on top, ~13.5)
    assert conds[1] == {"order_type": "loss_stop", "side": "sell", "price_scale": "60", "sell_ratio": "100"}   # DECISION 127: -60% backstop
    assert json.loads(o["body"])["slippage"] == 3                   # DECISION 134: the swap aborts past 3% (was 6; guard is 4%)
    assert o["size_usd"] == 150.0 and json.loads(o["f_info"])["sigPx"] == 3.0e-05   # DECISION 133: 0.1% of $150k liq
    heads = [m["text"].split("\n")[0] for m in c.notifier.sent]
    assert any(h.startswith("Wide Dip: buying Cat") for h in heads) and any(h.startswith("Wide Dip: bought Cat") for h in heads)
    assert not any(h.startswith("GMGN · ") for h in heads)
    assert gt.open_count(c.db, "LIVE", "F") == 1 and gt.open_count(c.db, "LIVE", "A") == 0 and gt.open_count(c.db, "LIVE", "A2") == 0
    assert gt.mint_held_live(c.db, M) == "Wide Dip"


def test_f_buy_refusals(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, ch = _setup()
    assert _fbuy(t)["status"] == "refused"                          # off by default
    c.s.set("f.enabled", True, source="t", force=True)
    assert _fbuy(t)["reason"] == "Wide Dip not LIVE"                 # PAPER never buys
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
    run(t.trail_once(pairs=[pair(M, price=e * 0.55)]))
    assert not _sells(fc)
    clock.t = t0 + 75
    run(t.trail_once(pairs=[pair(M, price=e * 0.55)]))               # 65 s under -40%: desk stop
    assert len(_sells(fc)) == 1 and _o(c)["exit_reason"] == "f stop"
    assert any(m["text"].startswith("Wide Dip: selling Cat") for m in c.notifier.sent)
    ch.add("SELLtx", int(t0 + 76), SELL_SOL / 20, -TOK)            # big loss
    ch.balance = 0
    clock.t = t0 + 90
    run(t.watch_once(pairs=[], strategies={}))
    o = _o(c)
    assert o["status"] == "closed" and o["pnl_usd"] < -40
    sold = [m for m in c.notifier.sent if m["text"].startswith("Wide Dip: sold Cat")]
    assert sold and "Exit: Wide Dip stop" in sold[-1]["text"]
    assert notif_label.who(sold[-1]["kind"], sold[-1]["text"]) == "Wide Dip"
    c.db.x("UPDATE gmgn_orders SET pnl_usd=-105 WHERE id=1")
    txt = run(SF.kill_check(c, push=None))
    assert txt and txt.startswith("Desk: Wide Dip kill hit") and "limit $100" in txt and "lost $105.00" in txt
    assert SF.buy_block(c) and run(SF.kill_check(c)) is None        # one alert
    assert "fkill=TRIPPED" in SF.kill_note(c)


def test_notifications_never_muted():
    c, *_ = _setup()
    c.s.set("gmgn.mode", "PAPER", source="t", force=True)
    c.s.set("gmgn.notify_when_paper", False, source="t", force=True)
    for kind, text in (("gmgn", "Wide Dip: bought Cat · $50.00 · LIVE"), ("strat_f", "Wide Dip: sold Cat +12.0% · +$5.10 · LIVE"),
                       ("alert", "Desk: Wide Dip kill hit\nx"), ("strat_f", "Wide Dip · Cat passed the scanner: breakout signal · LIVE\nUp 20%"),
                       ("strat_f", "Wide Dip: online · LIVE\nWatching")):
        assert not notif_label.mute_paper_a(c.s, kind, text), text
        assert notif_label.is_labelled(text)
    w = webpush.labelled("strat_f", "Wide Dip: bought Cat · $50.00 · LIVE\nexits", "MINT")
    assert w["cat"] == "trades" and w["url"] == "#/strf" and w["title"].startswith("Wide Dip: bought")
    assert webpush.labelled("gmgn_alert", "Wide Dip: ALERT Cat: x · LIVE", "MINT")["cat"] == "alerts"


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
    assert any(h.startswith("Wide Dip · Cat passed the scanner") for h in heads)
    assert sf.feed()[0]["state"] == "bought"
    run(sf.tick())                                                 # same bar again: no second signal (cooldown + evaluated)
    assert c.db.one("SELECT COUNT(*) n FROM strat_f_signals")["n"] == 1


def test_online_announce_once(monkeypatch):
    c, clock, t, fc, sf = _feed_setup("LIVE")
    c.db.set_meta("f_online_announce", 1)
    run(sf._announce_online())
    run(sf._announce_online())
    on = [m for m in c.notifier.sent if m["text"].startswith("Wide Dip: online")]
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


def test_f_ticket_tiers_then_wallet_min10():
    """DECISION 132 (owner t710u): liq ticket $100 / $60 / $40, then wallet steps, then down to $10."""
    import math
    c, *_ = _setup()
    s = c.s
    assert s["f.ticket_tiers"] == "100,60,40" and s["f.min_trade_usd"] == 10 and "f.ticket_tiers" in config.PROTECTED
    assert gt.f_tiers(s) == [100.0, 60.0, 40.0] and SF._tiers(s) == "0.1% of liq, max $200, min $10"
    sol = 200.0
    need = lambda usd: gt.buy_cost_lamports(s, int(math.floor(usd / sol * gt.LAMPORTS)))
    assert gt.pick_a2_size(s, need(100), sol, None, tiers=gt.f_tiers(s), low=10)[0] == 100
    assert gt.pick_a2_size(s, need(100) - 1, sol, None, tiers=gt.f_tiers(s), low=10)[0] == 60
    assert gt.pick_a2_size(s, need(60) - 1, sol, None, tiers=gt.f_tiers(s), low=10)[0] == 40
    usd = gt.pick_a2_size(s, need(15), sol, None, tiers=gt.f_tiers(s), low=10)[0]
    assert 10 <= usd < 40
    r = gt.pick_a2_size(s, need(9), sol, None, tiers=gt.f_tiers(s), low=10)
    assert r[0] is None and "$10.00 minimum" in r[2]
    try:
        s.set("f.ticket_tiers", "100,60,x", source="owner-chat t710u", force=True)
        assert False
    except config.SettingError:
        pass
    s.set("f.ticket_tiers", "40,60,100", source="owner-chat t710u", force=True)
    assert s["f.ticket_tiers"] == "100,60,40"


def test_f_buy_sizes_down_when_wallet_short(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, ch = _setup()
    _f_live(c)
    async def wl(fresh=False):
        return gt.buy_cost_lamports(c.s, int(50 / 150.0 * gt.LAMPORTS)) + int(c.s["gmgn.sol_reserve"] * gt.LAMPORTS)
    async def su():
        return 150.0
    t.wallet_lamports = wl
    t.sol_usd = su
    res = _fbuy(t)
    assert res["status"] == "open", res
    assert 10 <= _o(c)["size_usd"] <= 50      # 0.1% of $150k is $150; wallet covers $50 so it shrinks to ~$50



# ---------------------------------------------------------------- DECISION 127: V1 exits, entry speed, slippage guard
def _pool(monkeypatch, px):
    import fastprice

    async def gate(c, mint, dex_usd, **k):
        return {"blocked": False, "reason": None, "dex_usd": dex_usd, "pool_usd": px, "diff_pct": 0.0, "error": None, "max_pct": 30}
    monkeypatch.setattr(fastprice, "check_buy_dex_pool", gate)


def test_slippage_guard_skips_over_4pct_and_allows_under(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, ch = _setup()
    _f_live(c)
    info = {"sigPx": 3.0e-05}
    _pool(monkeypatch, 3.0e-05 * 1.05)
    r = run(t.f_buy(M, "Cat", "CAT", 3.0e-05, 150000, 2_000_000, info))
    assert r["status"] == "refused" and r.get("slip") and "5.0% above the signal price (limit 4%)" in r["reason"]
    assert not [1 for k, b in fc.calls if k == "swap"] and info["preBuySlipPct"] == 5.0
    c.s.set("f.max_entry_slip_pct", 6.0, source="owner-chat t670s2269", force=True)       # looser limit lets it through
    r = run(t.f_buy(M, "Cat", "CAT", 3.0e-05, 150000, 2_000_000, {"sigPx": 3.0e-05}))
    assert r["status"] == "open"


def test_slippage_skip_shows_in_feed_with_reason(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, sf = _feed_setup("LIVE")
    _pool(monkeypatch, _bars()[-1][4] * 1.08)
    run(sf.tick())
    r = c.db.one("SELECT * FROM strat_f_signals")
    assert r["action"] == "slippage" and "above the signal price (limit 4%)" in r["reason"]
    f = sf.feed()[0]
    assert f["state"] == "skipped" and "above the signal price" in f["why"]
    assert not [1 for k, b in fc.calls if k == "swap"]
    assert any(m["text"].startswith(f"Wide Dip: skipped Cat") for m in c.notifier.sent)
    assert c.db.one("SELECT COUNT(*) n FROM gmgn_orders WHERE a_kind='f'")["n"] == 0


def test_lag_path_recorded_on_the_buy(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, sf = _feed_setup("LIVE")
    _pool(monkeypatch, _bars()[-1][4] * 1.01)
    run(sf.tick())
    o = _o(c)
    path = json.loads(o["f_info"])["lagPath"]
    assert {"detect", "act", "buy_enter", "gate_done", "swap_call", "swap_ok"} <= set(path)
    assert path["buy_enter"] >= path["detect"] and path["swap_call"] >= path["gate_done"]
    assert "lag=" in sf.hb_note() and "slip<=4%" in sf.hb_note() and "prearm=on" in sf.hb_note()
    assert json.loads(o["f_info"])["preBuySlipPct"] == 1.0


def test_buy_path_reads_wallet_once_and_pings_in_background(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, ch = _setup()
    _f_live(c)
    n = {"w": 0}
    orig = t.wallet_lamports

    async def wl(fresh=False):
        n["w"] += 1 if fresh else 0
        return await orig(fresh=fresh)
    t.wallet_lamports = wl
    assert _fbuy(t)["status"] == "open"
    assert n["w"] == 1                                              # was 2 sequential fresh GMGN balance reads


def _prearm_setup(monkeypatch, close_above=True):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, sf = _feed_setup("LIVE")
    cur = int(clock.t // 60 * 60)
    bars = _bars(n=41, t0=cur - 60 * 40)                           # last bar = the in-progress minute, breaking out
    assert bars[-1][0] == cur
    sf.refresh_watch(clock.t)
    run(sf.dex_pass())
    coin = sf.watch[M]
    px = bars[-1][4]
    coin.update(bars_seen=True, pool="POOL1", hist=[(clock.t - 600, px * 0.8, px * 0.8), (clock.t - 60, px * 0.98, px * 0.99), (clock.t, px * 0.99, px * 0.99)])

    async def gb(pool, bust=True):
        return bars
    sf.gecko_bars = gb
    return c, clock, t, fc, sf, coin, bars, cur


def test_prearm_then_fire_at_the_close_and_confirm(monkeypatch):
    import fastprice
    c, clock, t, fc, sf, coin, bars, cur = _prearm_setup(monkeypatch)
    clock.t = cur + 50
    assert sf._armable(coin, clock.t)
    run(sf.prearm())
    a = coin["armed"]
    assert a and a["bar_ts"] == cur and a["hi"] < bars[-1][4]
    # the minute rolls: pool price still above the 15m high and the candle's open -> buy now, not after Gecko answers
    clock.t = cur + 60.4

    async def rp(net, mint, pair=None, sol_usd=None):
        return bars[-1][4] * 1.002, None
    monkeypatch.setattr(fastprice, "read_pool_usd", rp)
    _pool(monkeypatch, bars[-1][4] * 1.004)
    run(sf.fire_early())
    r = c.db.one("SELECT * FROM strat_f_signals")
    assert r["action"] == "bought" and json.loads(r["info"])["early"] is True
    assert _o(c)["a_kind"] == "f" and sf.last_sig[M] == cur + 60 and sf.early[M]["bar_ts"] == cur
    assert any(m["text"].startswith("Wide Dip · Cat passed the scanner") and "right at the close" in m["text"] for m in c.notifier.sent)
    # no second signal when the closed candle is evaluated: it only confirms (or not) the early buy
    clock.t = cur + 63
    assert run(sf.check_coin(coin, clock.t)) is None
    assert c.db.one("SELECT COUNT(*) n FROM strat_f_signals")["n"] == 1
    assert json.loads(c.db.one("SELECT info FROM strat_f_signals")["info"])["confirmed"] == 1
    ev = c.db.one("SELECT ok, why FROM strat_f_evals ORDER BY id DESC LIMIT 1")
    assert ev["ok"] == 1


def test_early_fire_skipped_when_close_does_not_hold(monkeypatch):
    import fastprice
    c, clock, t, fc, sf, coin, bars, cur = _prearm_setup(monkeypatch)
    clock.t = cur + 50
    run(sf.prearm())
    assert coin["armed"]
    clock.t = cur + 60.4
    hi = coin["armed"]["hi"]

    async def rp(net, mint, pair=None, sol_usd=None):
        return hi * 0.99, None                                     # fell back under the 15m high at the close
    monkeypatch.setattr(fastprice, "read_pool_usd", rp)
    run(sf.fire_early())
    assert not [1 for k, b in fc.calls if k == "swap"] and c.db.one("SELECT COUNT(*) n FROM strat_f_signals")["n"] == 0
    assert "did not close above" in sf.feed()[0]["why"]


def test_prearm_off_or_paper_does_nothing(monkeypatch):
    c, clock, t, fc, sf, coin, bars, cur = _prearm_setup(monkeypatch)
    clock.t = cur + 50
    c.s.set("f.prearm", False, source="owner-chat t670s2269", force=True)
    run(sf.prearm())
    assert not coin.get("armed")


def test_gecko_calls_bust_the_cloudflare_cache():
    c, clock, t, fc, sf = _feed_setup("PAPER")
    seen = []

    class R:
        status_code = 200
        def json(s): return {"data": {"attributes": {"ohlcv_list": []}}}

    class H:
        def get(self, url, params=None, **k):
            seen.append(dict(params)); return None

    class N:
        http = H()
        async def _send(self, req, to, label): return R()
    c.net = N()
    w = {"t": 1_800_000_000.123}
    sf._wall = lambda: w["t"]

    async def adv(sec):
        w["t"] += sec
    sf._sleep = adv
    run(SF.StratF.gecko_bars(sf, "POOL"))
    run(SF.StratF.gecko_bars(sf, "POOL", bust=False))
    assert seen[0]["_"] == 1_800_000_000_123 and "_" not in seen[1]


def test_gecko_429_falls_back_to_cdn_cache(monkeypatch):
    """After busted 429 retries, one uncached call can still return candles (checklist volume)."""
    c, clock, t, fc, sf = _feed_setup("PAPER")
    seen = []
    codes = [429, 429, 429, 200]
    bars = [[1_800_000_000, 1, 1, 1, 1, 10]]

    class R:
        def __init__(s, code):
            s.status_code = code
        def json(s):
            return {"data": {"attributes": {"ohlcv_list": bars}}}

    class H:
        def get(self, url, params=None, **k):
            seen.append(dict(params or {}))
            return None

    class N:
        http = H()
        async def _send(self, req, to, label):
            return R(codes.pop(0))
    c.net = N()
    w = {"t": 1_800_000_000.0}
    sf._wall = lambda: w["t"]

    async def adv(sec):
        w["t"] += float(sec or 0)
    sf._sleep = adv
    out = run(SF.StratF.gecko_bars(sf, "POOL"))
    assert out == [list(map(float, bars[0]))]
    assert sf.gecko_429 == 3
    assert len(seen) == 4 and "_" in seen[0] and "_" in seen[2] and "_" not in seen[3]


def test_live_feat_drops_stale_candles_for_checklist():
    """A last Gecko bar closed hours ago must not show as current volume (TRAINIUM TOASTER, t843u)."""
    now = 1_800_000_000.0
    fresh = {"bar_ts": now - 90, "volx": 0.0, "up": 1.0, "green": 1, "rise": 314.0, "pull": 15.0, "above": 25.8}
    assert SF.live_feat(fresh, now)["volx"] == 0.0
    stale = {"bar_ts": now - 5 * 3600, "volx": 1.04e-6, "up": 1.0, "green": 1, "rise": 314.0, "pull": 15.0, "above": 25.8}
    assert SF.live_feat(stale, now) == {}
    assert SF.live_feat({"volx": 1.2}, now)["volx"] == 1.2
    c, clock, t, fc, sf = _feed_setup("PAPER")
    coin = {"feat": stale, "mint": M, "dex_mc": 96_000_000, "dex_liq": 108_000, "top10": None, "bp": None, "hist": []}
    cur = sf._cur_of(coin, now, _P())
    assert cur["volx"] is None and cur["green"] is None and cur["up"] is None
    assert cur["volText"] == "no new 1m candles"
    by = {r["id"]: r for r in SF.buy_checks(cur, _P())}
    assert by["vol"]["value"] == "no new 1m candles" and by["vol"]["pass"] is None
    # fresh feat still shows 0.0x (a real last-bar zero), which still fails the 2.3x gate
    coin["feat"] = fresh
    cur2 = sf._cur_of(coin, now, _P())
    assert cur2["volx"] == 0.0 and not cur2.get("volText")
    by2 = {r["id"]: r for r in SF.buy_checks(cur2, _P())}
    assert by2["vol"]["value"] == "0.0x" and by2["vol"]["pass"] is False


def test_dex_liq_zero_is_real_and_fails_the_gate():
    """DECISION 153 (owner t854u): DexScreener liquidity 0 is $0, not a missing value that falls back to the estimate."""
    Pw, Ph = _P(), SF.params(SF.sv(_setup()[0].s, SF.HD))
    assert Pw["liq_src"] == "est" and Ph["liq_src"] == "dex"
    coin = dict(COIN, dex_liq=0)
    mc = 96_705_474
    est = SF.liq_est(coin.get("liq0"), coin.get("mc_from"), mc)
    assert est > 50_000
    assert SF.liq_of(coin, mc, Pw) == 0
    assert SF.liq_of(coin, mc, Ph) == 0
    assert SF.liq_of(dict(COIN, dex_liq=None), mc, Pw) == est
    assert SF.liq_of(dict(COIN, dex_liq=None), mc, Ph) == est
    # positive DexScreener liq: Hot Dip uses it; Wide Dip keeps the estimate (liq_source=est)
    assert SF.liq_of(dict(COIN, dex_liq=80_000), mc, Ph) == 80_000
    assert SF.liq_of(dict(COIN, dex_liq=80_000), mc, Pw) == est
    # checklist / signal: a drained pool fails liquidity on both strategies
    cur = dict(mc=mc, liq=0, top10=None, bp=None)
    assert {r["id"]: r for r in SF.buy_checks(cur, Pw)}["liq"]["pass"] is False
    assert {r["id"]: r for r in SF.buy_checks(cur, Pw)}["liq"]["value"] == "$0"
    assert {r["id"]: r for r in SF.buy_checks(cur, Ph)}["liq"]["pass"] is False
    bars = _bars()
    why_w = SF.signal_at(bars, len(bars) - 1, Pw, coin)[1]
    why_h = SF.signal_at(bars, len(bars) - 1, Ph, coin)[1]
    assert why_w.startswith("liq"), why_w
    assert why_h.startswith("liq"), why_h
    # feed publishes 0 instead of substituting the estimate
    c, clock, t, fc, sf = _feed_setup("PAPER")
    now = clock.t
    drained = {"mint": M, "name": "TRAINIUM TOASTER", "dex_mc": mc, "dex_liq": 0,
               "top10": None, "bp": None, "feat": {}, "hist": [], "surge_ts": now - 600, "why": None, "state": "watching"}
    sf.watch = {M: drained}
    sf._held = lambda mint: False
    sf.opens = lambda: []
    row = sf.feed(now)[0]
    assert row["liq"] == 0
    by = {r["id"]: r for r in row["checks"]}
    assert by["liq"]["value"] == "$0" and by["liq"]["pass"] is False
    assert row["ready"] is False and row["canBuy"] is False


def test_phases_schedule_prearm_fire_then_next_tick(monkeypatch):

    c, clock, t, fc, sf = _feed_setup("LIVE")
    now = {"t": 1_800_000_020.0}
    log = []
    sf._wall = lambda: now["t"]

    async def sl(sec):
        now["t"] += sec; log.append(("sleep", round(now["t"] % 60, 1)))
    sf._sleep = sl

    async def pa(): log.append(("prearm", round(now["t"] % 60, 1)))
    async def fe(): log.append(("fire", round(now["t"] % 60, 1)))
    sf.prearm, sf.fire_early = pa, fe
    run(sf._phases())
    assert [x for x in log if x[0] != "sleep"] == [("prearm", 47.0), ("fire", 0.2)]
    assert log[-1] == ("sleep", 3.0)                                # next tick 3 s after the minute (was 8 s)


def test_liquidity_tiered_ticket_and_wide_dip_defaults():
    """DECISION 133 (owner t717s2471): ticket = min($200, 0.1% of liq_est); leftover liq_tiers apply only when pct is 0."""
    import config
    from agents import gmgn_trader as gt
    c, *_ = _setup()
    s = c.s
    assert s["f.min_mc_usd"] == 1_000_000 and s["f.min_liq_usd"] == 50_000
    assert s["f.liq_pct_size"] == 0.1 and s["f.max_trade_usd"] == 200
    assert {"f.liq_pct_size", "f.max_trade_usd"} <= config.PROTECTED
    for liq, want in ((80_000, 80), (150_000, 150), (250_000, 200), (199_999, 199.99), (10_000, 10), (9_000, 9), (None, 0), (0, 0)):
        assert gt.f_ticket_for(s, liq) == want, (liq, gt.f_ticket_for(s, liq))
    assert SF._tiers(s) == "0.1% of liq, max $200, min $10"
    # leftover bands still work when the pct is turned off
    s.set("f.liq_pct_size", 0, source="owner-chat t717s2471", force=True)
    assert s["f.liq_tiers"] == "100000:100,75000:60,0:40" and "f.liq_tiers" in config.PROTECTED
    for liq, want in ((250_000, 100), (100_000, 100), (99_999, 60), (75_000, 60), (74_999, 40), (50_000, 40), (None, 40), (0, 40)):
        assert gt.f_ticket_for(s, liq) == want, liq
    sol = 100.0
    need = lambda usd: gt.buy_cost_lamports(s, int(usd / sol * gt.LAMPORTS))
    for top, free_usd, want in ((100, 120, 100), (60, 120, 60), (40, 120, 40), (60, 50, 40), (100, 50, 40), (60, 25, None), (40, 15, None)):
        tiers = [float(top)] + [x for x in gt.f_tiers(s) if x < top]
        got = gt.pick_a2_size(s, need(free_usd), sol, None, tiers=tiers, low=10)[0]
        if want is None:
            assert got is not None and 10 <= got <= free_usd             # steps down to what the wallet covers
        else:
            assert got == want, (top, free_usd, got)
    for bad in ("100000:50,75000:30", "x:50,0:20"):                    # needs a 0 floor / numbers
        try:
            s.set("f.liq_tiers", bad, source="owner-chat t680u", force=True)
            assert False, bad
        except config.SettingError:
            pass
    s.set("f.liq_tiers", "0:20,75k:30,100000:50", source="owner-chat t680u", force=True)
    assert s["f.liq_tiers"] == "100000:50,75000:30,0:20"


def test_f_buy_uses_liquidity_tier_and_records_it(monkeypatch):
    """A $85k-liquidity coin buys 0.1% = $85; the order's f_info records the liquidity that set the ticket."""
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, ch = _setup()
    _f_live(c)
    r = _fbuy(t, liq=85_000)
    assert r.get("status") != "refused", r
    row = c.db.one("SELECT size_usd, f_info FROM gmgn_orders WHERE a_kind='f' ORDER BY id DESC LIMIT 1")
    info = json.loads(row["f_info"])
    assert abs(row["size_usd"] - 85) < 0.5 and info["liqTicket"] == 85 and info["sizeLiq"] == 85_000


def test_wide_dip_name_everywhere_and_hot_dip_untouched():
    """Owner t681u: display name is Wide Dip (tab, badge, heartbeat, push prefix); internal f.* keys stay."""
    import notif_label, webpush
    html = open("web/index.html").read(); js = open("web/app.js").read()
    assert "<span>Wide Dip</span>" not in html and "Strat F" not in html and "Strat F" not in js
    assert notif_label.who("strat_f", "Wide Dip: bought Cat · $30.00 · LIVE") == "Wide Dip"
    assert notif_label.who("alert", "Hot Dip: bought Cat") != "Wide Dip"
    assert notif_label.is_labelled("Wide Dip: bought Cat") and notif_label.who("alert", "Hot Dip: bought Cat") == "Hot Dip"   # DECISION 129
    w = webpush.labelled("strat_f", "Wide Dip: bought Cat · $30.00 · LIVE\nexits", "M")
    assert w["url"] == "#/strf" and w["title"].startswith("Wide Dip: bought")

def test_buy_checks_use_live_settings_not_hardcoded():
    """Checklist thresholds come from f.* settings, including after a settings change."""
    c, *_ = _setup()
    s = c.s
    P = SF.params(s)
    cur = dict(mc=2_000_000, liq=180_000, top10=20.0, bp=2.0, rise=20.0, pull=8.0,
               above=1.5, green=1, volx=2.0, up=0.7, coolLeftS=0)
    desk = dict(open=0, maxOpen=int(s["f.max_open"]), slotsLeft=int(s["f.max_open"]),
                slotsOk=True, killLimitUsd=float(s["f.max_loss_usd"]), killNetUsd=0,
                killClosed=0, killOk=True, killTripped=False)
    rows = SF.buy_checks(cur, P, desk)
    by = {r["id"]: r for r in rows}
    assert by["mc"]["pass"] is True
    assert by["mc"]["needText"] == f"{SF.usd_short(s['f.min_mc_usd'])}–{SF.usd_short(s['f.max_mc_usd'])}"
    assert by["liq"]["pass"] is True and by["liq"]["needText"] == f"at least {SF.usd_short(s['f.min_liq_usd'])}"
    assert "atr" not in by
    assert by["rise"]["pass"] is True and f"+{s['f.rise_pct']:g}%" in by["rise"]["needText"]
    assert f"{int(s['f.rise_win_min'])}m" in by["rise"]["label"]
    assert by["pull"]["pass"] is True and f"{s['f.pull_pct']:g}%" in by["pull"]["needText"]
    assert f"{int(s['f.brk_win_min'])}m" in by["pull"]["label"] and "15m" in by["breakout"]["needText"]
    assert by["vol"]["pass"] is True and f"{s['f.vol_x']:g}x" in by["vol"]["needText"]
    assert by["up"]["pass"] is True and "50%" in by["up"]["needText"]
    assert by["top10"]["pass"] is True and "50%" in by["top10"]["needText"]
    assert by["bundles"]["pass"] is True and "15%" in by["bundles"]["needText"]
    assert by["cooldown"]["pass"] is True and by["slots"]["pass"] is True and by["kill"]["pass"] is True
    assert SF.checks_summary(rows)["ready"] is True
    assert all(r.get("fill") is None or 0 <= r["fill"] <= 100 for r in rows)

    s.set("f.rise_pct", 50, source="t", force=True)
    s.set("f.pull_pct", 12, source="t", force=True)
    s.set("f.vol_x", 3, source="t", force=True)
    s.set("f.min_liq_usd", 250_000, source="t", force=True)
    s.set("f.max_top10_pct", 10, source="t", force=True)
    s.set("f.max_bundle_pct", 1, source="t", force=True)
    s.set("f.buy_share", 0.8, source="t", force=True)
    s.set("f.min_mc_usd", 5_000_000, source="t", force=True)
    s.set("f.max_mc_usd", 20_000_000, source="t", force=True)
    P2 = SF.params(s)
    rows2 = SF.buy_checks(cur, P2, desk)
    by2 = {r["id"]: r for r in rows2}
    assert by2["rise"]["pass"] is False and "+50%" in by2["rise"]["needText"]
    assert by2["pull"]["pass"] is False and "12%" in by2["pull"]["needText"]
    assert by2["vol"]["pass"] is False and "3x" in by2["vol"]["needText"]
    assert by2["liq"]["pass"] is False and "250K" in by2["liq"]["needText"]
    assert by2["top10"]["pass"] is False and "10%" in by2["top10"]["needText"]
    assert by2["bundles"]["pass"] is False and "1%" in by2["bundles"]["needText"]
    assert by2["up"]["pass"] is False and "80%" in by2["up"]["needText"]
    assert by2["mc"]["pass"] is False and "5M" in by2["mc"]["needText"] and "20M" in by2["mc"]["needText"]
    assert SF.checks_summary(rows2)["ready"] is False and SF.checks_summary(rows2)["failed"] >= 7


def test_buy_checks_unknown_top10_bundles_fail_open_and_missing_candles():
    c, *_ = _setup()
    P = SF.params(c.s)
    rows = SF.buy_checks(dict(mc=2_000_000, liq=180_000, top10=None, bp=None), P)
    by = {r["id"]: r for r in rows}
    assert by["top10"]["pass"] is True and "not known" in by["top10"]["value"]
    assert by["bundles"]["pass"] is True and "not known" in by["bundles"]["value"]
    assert by["rise"]["pass"] is None and by["vol"]["pass"] is None and by["breakout"]["pass"] is None
    assert "not known yet" in by["rise"]["value"]


def test_buy_checks_desk_slots_and_kill():
    c, *_ = _setup()
    P = SF.params(c.s)
    cur = dict(mc=2_000_000, liq=180_000, coolLeftS=1800)
    blocked = dict(open=3, maxOpen=3, slotsLeft=0, slotsOk=False,
                   killLimitUsd=50, killNetUsd=-50, killClosed=2, killOk=False, killTripped=True)
    by = {r["id"]: r for r in SF.buy_checks(cur, P, blocked)}
    assert by["slots"]["pass"] is False and "3 of 3" in by["slots"]["value"]
    assert by["kill"]["pass"] is False and "hit" in by["kill"]["value"].lower()
    assert by["cooldown"]["pass"] is False and "until the next buy" in by["cooldown"]["value"]


def test_scorecard_and_feed_export_checks_and_keep_old_fields(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, sf = _feed_setup("PAPER")
    run(sf.tick())
    feed = sf.feed()
    x = feed[0]
    assert x["mint"] == M and x["state"] == "signal (paper)" and x["mc"] and x["watchedMin"] == 60.0
    assert x["liq"] and "why" in x and "leftMin" in x and "liqEst" in x
    ids = [r["id"] for r in x["checks"]]
    assert ids == ["mc", "liq", "top10", "bundles", "rise", "pull", "breakout", "vol", "up", "cooldown", "blocklist", "roundtrip", "nearath", "slots", "kill"]
    by = {r["id"]: r for r in x["checks"]}
    assert by["mc"]["pass"] is True and by["rise"]["pass"] is True and by["breakout"]["pass"] is True
    assert by["vol"]["pass"] is True and by["pull"]["pass"] is True and by["up"]["pass"] is True
    assert x["ready"] is True
    assert by["cooldown"]["pass"] is False and "until the next buy" in by["cooldown"]["value"]
    assert x["canBuy"] is False
    card = SF.scorecard(c)
    assert card["feed"][0]["mint"] == M and card["feed"][0]["checks"][0]["id"] == "mc"
    assert card["rules"]["risePct"] == c.s["f.rise_pct"] and card["rules"]["minMcUsd"] == c.s["f.min_mc_usd"]
    assert card["rules"]["volX"] == c.s["f.vol_x"] and card["rules"]["pullPct"] == c.s["f.pull_pct"]
    assert card["desk"]["maxOpen"] == c.s["f.max_open"] and card["desk"]["slotsOk"] is True
    assert "on PAPER" in sf.hb_note()
    # existing scorecard keys stay put
    for k in ("enabled", "mode", "live", "tradeUsd", "tiers", "maxOpen", "today", "all", "open",
              "closed", "kill", "exits", "entry", "signals", "feed", "watching", "near", "note"):
        assert k in card


def test_buy_checks_atr_gate_only_when_present():
    """Hot Dip adds an ATR floor; Wide Dip has none. The row appears only when the threshold (or a value) is present."""
    c, *_ = _setup()
    P = SF.params(c.s)
    cur = dict(mc=2_000_000, liq=180_000, top10=20.0, bp=2.0, rise=20.0, pull=8.0,
               above=1.5, green=1, volx=2.0, up=0.7, coolLeftS=0)
    assert "atr" not in {r["id"] for r in SF.buy_checks(cur, P)}
    P2 = dict(P, atr_min=5)
    by = {r["id"]: r for r in SF.buy_checks(dict(cur, atr=7.2), P2)}
    assert by["atr"]["pass"] is True and by["atr"]["needText"] == "at least 5%" and by["atr"]["value"] == "7.2%"
    assert {r["id"]: r for r in SF.buy_checks(dict(cur, atr=3), P2)}["atr"]["pass"] is False
    miss = {r["id"]: r for r in SF.buy_checks(cur, P2)}
    assert miss["atr"]["pass"] is None and "not known" in miss["atr"]["value"]


def test_liq_pct_ticket_function_and_text():
    """DECISION 133: min($200, 0.1% of liq_est); skip under $10; app text; leftover tiers if pct is 0."""
    from agents import gmgn_trader as gt
    c, *_ = _setup()
    s = c.s
    assert gt.f_ticket_for(s, 80_000) == 80
    assert gt.f_ticket_for(s, 150_000) == 150
    assert gt.f_ticket_for(s, 250_000) == 200
    assert gt.f_liq_size_text(s) == "0.1% of liq, max $200, min $10" == SF._tiers(s)
    s.set("f.liq_pct_size", 0.2, source="owner-chat t717s2471", force=True)
    s.set("f.max_trade_usd", 150, source="owner-chat t717s2471", force=True)
    assert gt.f_ticket_for(s, 80_000) == 150 and gt.f_ticket_for(s, 40_000) == 80
    assert "0.2% of liq, max $150, min $10" == SF._tiers(s)


def test_liq_pct_ticket_uses_liq_est_not_dex(monkeypatch):
    """Sizing uses the t716 / fss_bt estimate (info.liqEst), not DexScreener dex_liq, when both are present."""
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, ch = _setup()
    _f_live(c)
    info = {"sigPx": 3.0e-05, "liqEst": 80_000, "dexLiq": 250_000}
    r = run(t.f_buy(M, "Cat", "CAT", 3.0e-05, 250_000, 2_000_000, info))
    assert r.get("status") != "refused", r
    row = c.db.one("SELECT size_usd, f_info FROM gmgn_orders WHERE a_kind='f' ORDER BY id DESC LIMIT 1")
    got = json.loads(row["f_info"])
    assert abs(row["size_usd"] - 80) < 0.5 and got["liqTicket"] == 80 and got["sizeLiq"] == 80_000
    # below the $10 floor (liq_est $5k -> $5) the buy is skipped
    r = run(t.f_buy("OTHERMINT", "Dog", "DOG", 3.0e-05, 250_000, 2_000_000, {"sigPx": 3.0e-05, "liqEst": 5_000}))
    assert r["status"] == "refused" and ("minimum" in (r.get("reason") or "") or "too thin" in (r.get("reason") or ""))

def _close_f(c, mint, pnl, reason, closed_at, a_kind="f"):
    c.db.x(
        "INSERT INTO gmgn_orders(ts,night,mode,mint,name,status,size_usd,pnl_usd,exit_reason,closed_at,a_kind) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (closed_at - 60, c.night, "LIVE", mint, "Cat", "closed", 100, pnl, reason, closed_at, a_kind))


def test_cooldown_after_loss_only_hotloads_and_is_protected():
    c, *_ = _setup()
    s = c.s
    try:
        s.set("f.cooldown_after_loss_only", True, source="x")
        assert False
    except config.SettingError:
        pass
    other = config.Settings(c.db)
    other.set("f.cooldown_after_loss_only", True, source="owner-chat t741u", force=True)
    other.set("hd.cooldown_after_loss_only", True, source="owner-chat t741u", force=True)
    assert "f.cooldown_after_loss_only" in s.sync() and s["f.cooldown_after_loss_only"] is True
    s.sync()
    assert s["hd.cooldown_after_loss_only"] is True
    other.set("f.cooldown_after_loss_only", "off", source="owner-chat t741u", force=True)
    s.sync()
    assert s["f.cooldown_after_loss_only"] is False


def test_cooldown_after_loss_only_rebuy_after_tp_and_blocks_after_loss():
    """DECISION 136: after a TP the coin can fire again immediately; after a losing exit the 1h cooldown applies."""
    c, clock, *_ = _setup()
    c.s.set("f.cooldown_after_loss_only", True, source="owner-chat t741u", force=True)
    P = SF.params(c.s)
    assert P["cd_after_loss"] is True
    b = _bars()
    sig, why = SF.signal_at(b, len(b) - 1, P, COIN)
    assert sig and why == ""
    # a recent signal would have blocked under the old rule; with the flag it does not
    sig2, w2 = SF.signal_at(b, len(b) - 1, P, COIN, last_signal=b[-1][0] + 60)
    # last_signal is still honoured by signal_at itself; the engine passes _cd_anchor instead, which is None here
    assert sig2 is None and w2 == "cooldown"
    sf = SF.StratF(c, log_files=False)
    assert sf._cd_anchor(M) is None and sf._cd_blocked(M, clock.t) is False
    # profitable take-profit: no cooldown
    _close_f(c, M, 12.5, "server-side take profit", clock.t - 10)
    sf._sync_last_exit()
    assert sf.last_exit[M][1] is False
    assert sf._cd_blocked(M, clock.t) is False
    assert sf._cd_left(M, clock.t) == 0
    # losing stop (later than the TP): 1h cooldown from closed_at
    loss_at = clock.t - 5
    _close_f(c, M, -40.0, "stop", loss_at)
    sf._sync_last_exit()
    assert sf.last_exit[M][1] is True and sf.last_exit[M][0] == loss_at
    assert sf._cd_blocked(M, clock.t) is True
    assert 3590 <= sf._cd_left(M, clock.t) <= 3600
    assert sf._cd_blocked(M, loss_at + 3600 - 1) is True
    assert sf._cd_blocked(M, loss_at + 3600) is False
    # a later take-profit on the same mint clears the loss cooldown
    _close_f(c, M, 8.0, "server-side take profit", clock.t)
    sf._sync_last_exit()
    assert sf.last_exit[M][1] is False
    assert sf._cd_blocked(M, clock.t) is False
    # max-hold at a loss counts; max-hold in profit does not
    m2 = "LossMint1111111111111111111111111111111"
    _close_f(c, m2, -3.2, "max hold", clock.t - 30)
    sf._sync_last_exit()
    assert sf._cd_blocked(m2, clock.t) is True
    m3 = "WinMint11111111111111111111111111111111"
    _close_f(c, m3, 2.0, "max hold", clock.t - 30)
    sf._sync_last_exit()
    assert sf._cd_blocked(m3, clock.t) is False
    # missing P&L + stop still counts; missing P&L + take profit does not
    m4 = "NoPnlStop111111111111111111111111111111"
    _close_f(c, m4, None, "desk stop", clock.t - 30)
    sf._sync_last_exit()
    assert sf._cd_blocked(m4, clock.t) is True
    m5 = "NoPnlTp11111111111111111111111111111111"
    _close_f(c, m5, None, "server-side take profit", clock.t - 30)
    sf._sync_last_exit()
    assert sf._cd_blocked(m5, clock.t) is False
    # a close loaded after a restart
    sf2 = SF.StratF(c, log_files=False)
    assert sf2._cd_blocked(M, clock.t) is False
    assert sf2._cd_blocked(m2, clock.t) is True


def test_cooldown_after_loss_only_feed_allows_next_bar_after_tp(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, sf = _feed_setup("PAPER")
    c.s.set("f.cooldown_after_loss_only", True, source="owner-chat t741u", force=True)
    _close_f(c, M, 9.0, "server-side take profit", clock.t - 30)
    run(sf.tick())
    feed = sf.feed()
    by = {r["id"]: r for r in feed[0]["checks"]}
    # DECISION 143: a LIVE close starts the shared 24h block, even when the per-engine
    # cooldown-after-loss-only flag would have allowed an immediate re-buy after a TP.
    assert by["cooldown"]["pass"] is False
    assert sf._cd_blocked(M, clock.t) is False
    assert sf._entry_blocked(M, clock.t) is True
    # per-engine cooldown still does not start from this TP (last_sig must not lock)
    assert sf._cd_anchor(M) is None
    # a fresh engine (restart) with a losing close an hour minus 1s ago is still blocked
    c.s.set("f.cooldown_after_loss_only", True, source="owner-chat t741u", force=True)
    m = "RestartMint111111111111111111111111111"
    _close_f(c, m, -12.0, "backstop", clock.t - 3599)
    sf3 = SF.StratF(c, log_files=False)
    assert sf3._cd_blocked(m, clock.t) is True
    assert "losing exit" in SF.why_text("cooldown", SF.params(c.s))


def test_cooldown_after_loss_only_off_still_blocks_on_signal():
    c, clock, *_ = _setup()
    assert c.s["f.cooldown_after_loss_only"] is False
    sf = SF.StratF(c, log_files=False)
    sf.last_sig[M] = clock.t - 10
    assert sf._cd_blocked(M, clock.t) is True
    P = SF.params(c.s)
    assert P["cd_after_loss"] is False
    assert "after a signal" in SF.why_text("cooldown", P)
    # checklist copy stays "since the last signal"
    rows = SF.buy_checks(dict(mc=2_000_000, liq=180_000, coolLeftS=1800), P)
    by = {r["id"]: r for r in rows}
    assert "since the last signal" in by["cooldown"]["needText"]
