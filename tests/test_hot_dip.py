"""DECISION 129 (owner t678u + t681u): Hot Dip, a second Wide Dip engine in Strat A's old slot, LIVE with its own
hd.* settings (mc $300k+, DexScreener liquidity $100k+, 30-bar ATR >= 7%), own kill, rows (a_kind 'hd') and feed."""
import asyncio, json
import config, notif_label, webpush
import strat_f as SF
import strat_a_s1
from agents import gmgn_trader as gt
from tests.helpers import run, pair
from tests.test_a_loop import _setup, _o, _sells, _yield, M
from tests.test_gmgn_chain_close import TOK, SELL_SOL
from tests.test_strat_f import _bars, COIN, _f_live, _fbuy, _Net


def _hd_live(c):
    for k, v in (("hd.enabled", True), ("hd.mode", "LIVE")):
        c.s.set(k, v, source="owner-chat t678u", force=True)
    g = getattr(c, "gmgn", None)
    if g is not None and getattr(g, "client", None) is not None:
        g.client.wallet_sol = 3.0          # DECISION 132: test wallet must cover the $100 ticket (SameClient is 1 SOL)


def _hdbuy(t, mint=M, liq=150000):
    return run(t.f_buy(mint, "Cat", "CAT", 3.0e-05, liq, 2_000_000, {"sigPx": 3.0e-05}, inst="hd"))


def _wild(n=40, t0=1_799_990_000):
    """_bars() with 8% wicks on every bar: same breakout, but a 30-bar ATR well over 7%."""
    out = []
    for b in _bars(n, t0):
        o, h, l, cl, v = b[1], b[2], b[3], b[4], b[5]
        out.append([b[0], o, max(h, max(o, cl) * 1.04), min(l, min(o, cl) * 0.96), cl, v])
    hi = max(x[2] for x in out[-16:-1])
    out[-1][4] = hi * 1.02
    out[-1][2] = max(out[-1][2], out[-1][4])
    return out


def test_hd_settings_own_defaults_protected_hotload():
    c, *_ = _setup()
    s = c.s
    v = SF.sv(s, SF.HD)
    assert s["hd.enabled"] is False and s["hd.mode"] == "PAPER"
    assert s["hd.min_mc_usd"] == 300_000 and s["hd.max_mc_usd"] == 100_000_000 and s["hd.min_liq_usd"] == 100_000
    assert s["hd.min_atr_pct"] == 7 and s["hd.liq_source"] == "dex" and s["hd.liq_tiers"] == "0:100"
    assert s["hd.tp_pct"] == 12 and s["hd.stop_pct"] == 40 and s["hd.stop_confirm_s"] == 60 and s["hd.backstop_pct"] == 60
    assert s["hd.max_hold_min"] == 120 and s["hd.max_open"] == 3 and s["hd.cooldown_s"] == 3600 and s["hd.max_loss_usd"] == 100
    assert s["hd.ticket_tiers"] == "100,40" and s["hd.min_trade_usd"] == 10 and s["hd.max_entry_slip_pct"] == 4
    assert s["hd.liq_pct_size"] == 0.1 and s["hd.max_trade_usd"] == 200 and s["hd.max_loss_usd"] == 100
    # Wide Dip untouched: its own floors, no ATR gate, the estimate
    assert s["f.min_mc_usd"] == 1_000_000 and s["f.min_liq_usd"] == 50_000 and s["f.min_atr_pct"] == 0 and s["f.liq_source"] == "est"
    assert v["f.min_mc_usd"] == 300_000 and v["gmgn.mode"] == s["gmgn.mode"]           # the view maps f.* -> hd.* only
    for k in ("hd.enabled", "hd.mode", "hd.trade_usd", "hd.max_loss_usd", "hd.max_open", "hd.min_mc_usd", "hd.min_liq_usd",
              "hd.min_atr_pct", "hd.ticket_tiers", "hd.liq_tiers", "hd.tp_pct", "hd.stop_pct", "hd.backstop_pct", "a.retired"):
        assert k in config.PROTECTED, k
    assert "hd.enabled" in config.HOTLOAD_PROTECTED and "f.enabled" in config.HOTLOAD_PROTECTED
    try:
        s.set("hd.mode", "LIVE", source="x")
        assert False
    except config.SettingError:
        pass
    c.s.set("f.min_mc_usd", 900_000, source="owner-chat t1", force=True)                # Wide Dip changes never leak into Hot Dip
    assert v["f.min_mc_usd"] == 300_000
    P = SF.params(v)
    assert P["mc_lo"] == 300_000 and P["liq_min"] == 100_000 and P["atr_min"] == 7 and P["liq_src"] == "dex"


def test_atr_gate_and_dex_liquidity():
    c, *_ = _setup()
    PF, PH = SF.params(c.s), SF.params(SF.sv(c.s, SF.HD))
    calm = _bars()
    coin = dict(COIN, dex_liq=150_000)
    assert SF.signal_at(calm, len(calm) - 1, PF, coin)[0]                               # Wide Dip: calm breakout is fine
    sig, why = SF.signal_at(calm, len(calm) - 1, PH, coin)
    assert sig is None and why.startswith("atr "), why                                    # Hot Dip: too calm
    assert SF.state_of(why) == "too calm" and "needs 7%" in SF.why_text(why, PH)
    wild = _wild()
    a = SF.atr30(wild, len(wild) - 1)
    assert a >= 7
    sig, why = SF.signal_at(wild, len(wild) - 1, PH, coin)
    assert sig and sig["atr"] >= 7 and sig["liq"] == 150_000, why                         # DexScreener liquidity used
    sig, why = SF.signal_at(wild, len(wild) - 1, PH, dict(coin, dex_liq=90_000))
    assert sig is None and why.startswith("liq")                                         # under $100k
    sig, why = SF.signal_at(wild, len(wild) - 1, PH, dict(coin, dex_liq=0))
    assert sig is None and why.startswith("liq")                                         # DECISION 153: $0 is real, not a fallback
    low = dict(coin, k_mc=200_000 / wild[-1][4])
    assert SF.signal_at(wild, len(wild) - 1, PH, low)[1].startswith("mc")                # under $300k
    mid = dict(coin, k_mc=400_000 / wild[-1][4])
    assert SF.signal_at(wild, len(wild) - 1, PH, mid)[0]                                  # $400k: Hot Dip yes
    assert SF.signal_at(wild, len(wild) - 1, PF, mid)[1].startswith("mc")                # Wide Dip no ($1M floor)


def test_hd_buy_live_rows_labels_and_strategy(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, ch = _setup()
    _hd_live(c)
    res = _hdbuy(t)
    assert res["status"] == "open" and res["order_id"] == 1
    o = _o(c)
    assert o["a_kind"] == "hd" and o["mode"] == "LIVE" and o["size_usd"] == 150.0 and o["exits_phase"] is None  # 0.1% of $150k
    conds = json.loads(o["conditions"])
    assert conds[0]["order_type"] == "profit_stop" and 12 < float(conds[0]["price_scale"]) < 15  # +12% net, fees on top (~13.5)
    assert conds[1] == {"order_type": "loss_stop", "side": "sell", "price_scale": "60", "sell_ratio": "100"}
    heads = [m["text"].split("\n")[0] for m in c.notifier.sent]
    assert any(h.startswith("Hot Dip: buying Cat") for h in heads) and any(h.startswith("Hot Dip: bought Cat") for h in heads)
    assert not any(h.startswith(("GMGN · ", "Wide Dip")) for h in heads)
    assert gt.open_count(c.db, "LIVE", "HD") == 1 and gt.open_count(c.db, "LIVE", "F") == 0 and gt.open_count(c.db, "LIVE", "A") == 0
    assert gt.mint_held_live(c.db, M) == "Hot Dip"
    assert gt.open_cost_lamports(c.db, "HD") > 0 and gt.open_cost_lamports(c.db, "F") == 0


def test_hd_refusals_off_paper_and_wide_dip_switch_independent(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, ch = _setup()
    assert _hdbuy(t)["status"] == "refused"
    c.s.set("hd.enabled", True, source="t", force=True)
    assert _hdbuy(t)["reason"] == "Hot Dip not LIVE"
    _f_live(c)                                                            # Wide Dip LIVE does not make Hot Dip LIVE
    assert _hdbuy(t)["reason"] == "Hot Dip not LIVE"
    assert not [1 for k, b in fc.calls if k == "swap"]


def test_one_coin_one_strategy_both_ways(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, ch = _setup()
    _hd_live(c); _f_live(c)
    assert _fbuy(t)["status"] == "open"
    r = _hdbuy(t)
    assert r["status"] == "refused" and "another strategy" in r["reason"]
    c2, clock2, t2, fc2, ch2 = _setup()
    _hd_live(c2); _f_live(c2)
    assert _hdbuy(t2)["status"] == "open"
    assert _fbuy(t2)["status"] == "refused"


def test_wallet_shared_tiers_use_real_balance(monkeypatch):
    """Both at 100% share: each one's budget is capped by the real free SOL, which already excludes the other's buys."""
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, ch = _setup()
    _hd_live(c); _f_live(c)
    assert _fbuy(t)["status"] == "open"
    lam = 10 ** 9
    b = gt.budget_lamports(c.s, c.db, "HD", lam)
    assert b["otherOpen"] > 0 and b["avail"] <= b["free"]
    assert b["avail"] == min(b["budget"], b["free"])


def test_hd_exits_kill_and_notifications_not_muted(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, ch = _setup()
    _hd_live(c)
    t0 = clock.t
    assert _hdbuy(t)["status"] == "open"
    e = _o(c)["entry_price"]
    clock.t = t0 + 10
    run(t.trail_once(pairs=[pair(M, price=e * 0.55)]))
    assert not _sells(fc)
    clock.t = t0 + 75
    run(t.trail_once(pairs=[pair(M, price=e * 0.55)]))
    assert len(_sells(fc)) == 1 and _o(c)["exit_reason"] == "hd stop"
    assert any(m["text"].startswith("Hot Dip: selling Cat") for m in c.notifier.sent)
    ch.add("SELLtx", int(t0 + 76), SELL_SOL / 20, -TOK)
    ch.balance = 0
    clock.t = t0 + 90
    run(t.watch_once(pairs=[], strategies={}))
    o = _o(c)
    assert o["status"] == "closed" and o["pnl_usd"] < -40
    sold = [m for m in c.notifier.sent if m["text"].startswith("Hot Dip: sold Cat")]
    assert sold and "Exit: Hot Dip stop" in sold[-1]["text"] and sold[-1]["kind"] == "strat_hd"
    c.s.set("gmgn.mode", "PAPER", source="t", force=True)
    c.s.set("gmgn.notify_when_paper", False, source="t", force=True)
    for m in c.notifier.sent:
        if m["text"].startswith("Hot Dip"):
            assert notif_label.who(m["kind"], m["text"]) == "Hot Dip"
            assert not notif_label.mute_paper_a(c.s, m["kind"], m["text"]), m["text"]
    c.db.x("UPDATE gmgn_orders SET pnl_usd=-105 WHERE id=1")
    assert SF.buy_block(c) is None and SF.counted(c)["closed"] == 0          # Wide Dip's kill doesn't see Hot Dip's loss
    txt = run(SF.kill_check(c, inst=SF.HD))
    assert txt.startswith("Desk: Hot Dip kill hit\nHot Dip lost $105.00") and "limit $100" in txt
    assert not notif_label.mute_paper_a(c.s, "alert", txt) and notif_label.who("alert", txt) == "Desk"
    assert SF.buy_block(c, SF.HD) and run(SF.kill_check(c, inst=SF.HD)) is None
    assert "hdkill=TRIPPED" in SF.kill_note(c, SF.HD) and SF.kill_note(c).startswith("fkill=armed")
    assert c.db.meta("hd_kill_tripped") and not c.db.meta("f_kill_tripped")
    assert "off for the day" in _hdbuy(t, mint="OTHERMINT")["reason"]
    w = webpush.labelled("strat_hd", "Hot Dip: bought Cat · $50.00 · LIVE\nexits", "MINT")
    assert w["cat"] == "trades" and w["url"] == "#/strhd" and w["title"].startswith("Hot Dip: bought")


def _hd_feed(mode="LIVE", bars=None, dex_liq=160000):
    c, clock, t, fc, ch = _setup()
    c.s.set("hd.enabled", True, source="t", force=True)
    if mode == "LIVE":
        c.s.set("hd.mode", "LIVE", source="t", force=True)
    b = bars or _wild(t0=clock.t - 60 * 41)
    c.db.x("INSERT INTO surges(ts,mint,pct,mc_from,mc_to,secs,window_s,status,night) VALUES(?,?,?,?,?,?,?,?,?)",
           (clock.t - 3600, M, 60, 60000, 96000, 30, 60, "room", c.night))
    c.db.x("INSERT INTO coins(mint,name,symbol,pool,migrated_at,first_seen,liq_at_scan,top10,night) VALUES(?,?,?,?,?,?,?,?,?)",
           (M, "Cat", "CAT", "POOL1", clock.t - 86400, clock.t - 86400, 30000, 20.0, c.night))
    px = b[-1][4]
    p = pair(M, price=px, liq=dex_liq)
    p["marketCap"] = px * 1_500_000
    c.net = _Net({M: p})
    f = SF.StratF(c, log_files=False)
    hd = SF.StratF(c, log_files=False, inst=SF.HD, share=f)
    c.strat_f, c.strat_hd = f, hd

    async def gb(pool):
        return [x[:] for x in b]
    hd.gecko_bars = gb
    return c, clock, t, fc, hd


def test_hd_feed_live_buys_with_own_tables_and_heartbeat(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, hd = _hd_feed("LIVE")
    run(hd.tick())
    r = c.db.one("SELECT * FROM strat_hd_signals")
    assert r and r["action"] == "bought", r and r["reason"]
    assert c.db.one("SELECT COUNT(*) n FROM strat_f_signals")["n"] == 0
    assert c.db.one("SELECT COUNT(*) n FROM strat_hd_evals")["n"] >= 1
    assert _o(c)["a_kind"] == "hd"
    heads = [m["text"].split("\n")[0] for m in c.notifier.sent]
    assert any(h.startswith("Hot Dip · Cat passed the scanner") for h in heads)
    assert any("30m ATR" in m["text"] for m in c.notifier.sent if m["text"].startswith("Hot Dip · Cat passed"))
    note = hd.hb_note()
    assert note.startswith("Hot Dip on LIVE open=1/3") and "atr>=7%" in note and "mc>=$300k" in note and "hdkill=armed" in note
    card = SF.scorecard(c, inst=SF.HD)
    assert card["name"] == "Hot Dip" and card["live"] is True and card["open"] and card["feed"][0]["state"] == "bought"
    assert "1m range averaging 7%+" in card["entry"] and SF.scorecard(c)["open"] == []
    assert hd.name == "hot_dip"


def test_hd_buy_checklist_uses_hot_dip_rules_atr_and_desk(monkeypatch):
    """DECISION 129: the Hot Dip tab reuses the buy chart, with Hot Dip's own floors, ATR row and slots."""
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, hd = _hd_feed("PAPER")
    run(hd.tick())
    card = SF.scorecard(c, inst=SF.HD)
    ru = card["rules"]
    assert ru["minMcUsd"] == 300_000 and ru["minLiqUsd"] == 100_000 and ru["atrMin"] == 7 and ru["maxOpen"] == 3
    assert card["desk"]["maxOpen"] == 3 and card["desk"]["killLimitUsd"] == 100
    assert card["tiers"] == "0.1% of liq, max $200, min $10"
    row = [x for x in card["feed"] if x["mint"] == M][0]
    by = {r["id"]: r for r in row["checks"]}
    assert by["atr"]["needText"] == "at least 7%" and by["atr"]["pass"] is True
    assert "300" in by["mc"]["needText"] and "100" in by["liq"]["needText"]
    assert "atrMin" not in SF.scorecard(c)["rules"]                          # Wide Dip: no ATR gate, no row
    c.s.set("f.enabled", True, source="t", force=True)
    for x in c.strat_f.feed():
        assert "atr" not in {r["id"] for r in x.get("checks") or []}


def test_hd_feed_calm_coin_skipped_as_too_calm(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, hd = _hd_feed("LIVE", bars=_bars(t0=1_800_000_000 - 60 * 41))
    clock.t = 1_800_000_000
    run(hd.tick())
    assert not [1 for k, b in fc.calls if k == "swap"]
    row = [x for x in hd.feed() if x["mint"] == M][0]
    assert row["state"] in ("too calm", "waiting for breakout", "waiting for rise", "watching"), row


def test_shared_gecko_fetch_once_per_pool(monkeypatch):
    c, clock, t, fc, ch = _setup()
    f = SF.StratF(c, log_files=False)
    hd = SF.StratF(c, log_files=False, inst=SF.HD, share=f)
    assert hd.gecko_stamps is f.gecko_stamps and hd.shared is f.shared
    calls = []
    wall = [1_800_000_010.0]
    f._wall = hd._wall = lambda: wall[0]

    async def fetch(pool, bust=True):
        calls.append(pool)
        await asyncio.sleep(0)
        return [[1, 1, 2, 0.5, 1.5, 10]]
    f._gecko_fetch = fetch
    hd._gecko_fetch = fetch

    async def both():
        return await asyncio.gather(f.gecko_bars("P1"), hd.gecko_bars("P1"))
    a, b = run(both())
    assert a == b and len(calls) == 1                                        # in flight: awaited, not refetched
    wall[0] += 3
    assert run(hd.gecko_bars("P1")) == a and len(calls) == 1                 # same minute, < 8 s: reused
    wall[0] += 60
    run(hd.gecko_bars("P1"))
    assert len(calls) == 2                                                   # next minute: fresh candles
    a[0][4] = 99
    assert run(f.gecko_bars("P1"))[0][4] == 1.5                              # callers get copies


def test_strat_a_retired_nothing_buys(monkeypatch):
    c, *_ = _setup()
    s = c.s
    s.set("gmgn.mode", "PAPER", source="t", force=True)
    s.set("a.s1_enabled", True, source="t", force=True)
    assert strat_a_s1.active(s)
    s.set("a.retired", True, source="owner-chat t678u", force=True)
    assert not strat_a_s1.active(s)
    t = c.gmgn
    assert run(t.on_pass(M, "Cat", "CAT", 1e-5, 50000, 80)) is None
    assert not c.db.one("SELECT id FROM gmgn_orders")


def test_publisher_label_and_app_tab():
    import publisher
    assert publisher._a_label(None, {"a_kind": "hd", "mode": "LIVE"}) == "Hot Dip · LIVE"
    js = open("web/app.js").read(); html = open("web/index.html").read()
    assert "strat_hd.json" not in js and "#/strhd" not in html and "Hot Dip" not in html   # DECISION 223: strategy tabs removed from the app
