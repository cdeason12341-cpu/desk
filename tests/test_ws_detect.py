"""DECISION 134 (owner t726u): buy-path diet + 1m bars from the pool websocket (wsbars.py) for Wide Dip and Hot Dip."""
import asyncio, json, struct
import config
import poolprice as pp
import strat_f as SF
import wsbars as WB
from agents import gmgn_trader as gt
from tests.helpers import run
from tests.test_a_loop import _setup, _o, _yield, M
from tests.test_strat_f import _feed_setup, _bars, _f_live, _fbuy

SPEC = {"kind": "pumpswap", "pool": "P1", "mint": M, "quote": pp.WSOL, "a_is_mint": True, "vault_a": "VA", "vault_b": "VB",
        "accounts": ["P1", "VA", "VB"], "dec_a": 6, "dec_b": 9, "mint_a": M, "mint_b": pp.WSOL}


def _acc(px=None, amt=None):
    """Fake account bytes: pool = a packed float price, vault = SPL token amount at offset 64."""
    if px is not None:
        return struct.pack("<d", px) + bytes(300)
    return bytes(64) + struct.pack("<Q", amt) + bytes(8)


def _fake_price(monkeypatch):
    monkeypatch.setattr(WB.pp, "price_in_quote", lambda spec, datas: struct.unpack_from("<d", datas[0], 0)[0])


class _Sol:
    _sol = (0, 100.0)


def _wb(c, clock, since=0.0):
    wb = WB.WsBars(c, clock=lambda: clock.t, log_files=False)
    c.gmgn_sol = None
    wb.specs[M] = dict(SPEC)
    wb.state, wb.last_msg = "live", clock.t
    wb.since[M] = since
    wb.acc_mints = {"P1": {M}, "VA": {M}, "VB": {M}}
    return wb


def test_settings_ws_detect_and_swap_slippage_3():
    c, *_ = _setup()
    s = c.s
    assert s["f.ws_detect"] == "off" and s["hd.ws_detect"] == "off" and s["f.ws_confirm_s"] == 10 and s["hd.ws_vol_margin_pct"] == 25
    assert s["f.swap_slippage_pct"] == 3 and s["hd.swap_slippage_pct"] == 3 and s["f.max_entry_slip_pct"] == 4
    for k in ("f.ws_detect", "hd.ws_detect", "f.ws_confirm_s", "hd.ws_confirm_s", "f.ws_vol_margin_pct", "hd.ws_vol_margin_pct"):
        assert k in config.PROTECTED
    assert {"f.ws_detect", "hd.ws_detect"} <= config.HOTLOAD_PROTECTED       # the off switch works without a restart
    try:
        s.set("f.ws_detect", "live", source="x")
        assert False
    except config.SettingError:
        pass
    try:
        s.set("f.ws_confirm_s", 30, source="x", force=True)                  # never more than 10 s of Gecko wait
        assert False
    except config.SettingError:
        pass
    other = config.Settings(c.db)
    other.set("f.ws_detect", "live", source="owner-chat t726u", force=True)
    assert "f.ws_detect" in s.sync() and s["f.ws_detect"] == "live"


def test_bars_built_from_pushes_ohlc_volume_and_flat_minute(monkeypatch):
    _fake_price(monkeypatch)
    c, clock, t, fc, ch = _setup()
    t._sol = (0, 100.0)
    m0 = int(clock.t // 60 * 60) + 60
    wb = _wb(c, clock, since=m0 - 30)
    wb.on_update("VA", _acc(amt=10 ** 12), m0 - 5); wb.on_update("VB", _acc(amt=50 * 10 ** 9), m0 - 5)
    wb.on_update("P1", _acc(px=1.0), m0 - 5)                     # seed-ish push before the minute
    for k, (px, sol) in enumerate(((1.0, 51), (1.2, 52), (0.9, 51.5), (1.1, 53))):
        tt = m0 + 5 + 10 * k
        wb.on_update("P1", _acc(px=px), tt)
        wb.on_update("VB", _acc(amt=int(sol * 10 ** 9)), tt)
    done = dict(wb.close_minute(m0))
    b = done[M]
    assert b[0] == m0 and b[1] == 100.0 and abs(b[2] - 120) < 1e-6 and abs(b[3] - 90) < 1e-6 and abs(b[4] - 110) < 1e-6   # x SOL $100
    # quote vault moves 50->51->52->51.5->53 SOL: |d| = 1+1+0.5+1.5 = 4 SOL = $400 at SOL $100
    assert abs(b[5] - 400.0) < 1e-6 and b[6] >= 4
    flat = dict(wb.close_minute(m0 + 60))[M]                       # nothing traded: flat bar at the close, volume 0
    assert flat[1:5] == [b[4]] * 4 and flat[5] == 0 and flat[6] == 0
    assert wb.bar(M, m0)[4] == b[4]
    assert "ws_bars live" in wb.note() and wb.health()["bars"] == 2


def test_usable_falls_back_when_stale_down_unsubscribed_or_no_spec():
    c, clock, *_ = _setup()
    wb = _wb(c, clock, since=clock.t - 300)
    bar_ts = int(clock.t // 60 * 60) - 60
    assert wb.usable(M, bar_ts) == (True, "")
    wb.last_msg = clock.t - 11
    ok, why = wb.usable(M, bar_ts)
    assert not ok and why.startswith("ws stale")
    wb.last_msg = clock.t
    wb.state = "reconnecting"
    assert wb.usable(M, bar_ts)[1] == "ws reconnecting"
    wb.state = "live"
    wb.since[M] = bar_ts + 5
    assert wb.usable(M, bar_ts)[1] == "subscribed mid-bar"
    assert wb.usable("OTHER", bar_ts)[1] == "no pool spec yet"
    wb.specs["OTHER"] = {"bad": "unsupported: dlmm", "ts": clock.t}
    assert wb.usable("OTHER", bar_ts)[1].startswith("pool spec:")
    wb.since.pop(M)
    assert wb.usable(M, bar_ts)[1] == "not subscribed" and wb.price(M) is None


def test_calibration_needs_four_agreeing_old_pairs():
    c, clock, *_ = _setup()
    wb = _wb(c, clock, since=0)
    now = int(clock.t // 60 * 60)
    ts = [now - 60 * k for k in range(10, 3, -1)]
    for k, x in enumerate(ts):
        wb.bars.setdefault(M, {})[x] = [1, 1, 1, 1, 50.0 + k, 3]
    g = [[x, 1, 1, 1, 1, 100.0] for x in ts[:3]]
    wb.calibrate(M, g, now)
    assert wb.rho(M) is None and "uncalibrated(3)" in wb.cal_note(M)
    wb.calibrate(M, [[ts[3], 1, 1, 1, 1, 100.0], [now - 60, 1, 1, 1, 1, 100.0]], now)   # the last one is too fresh for Gecko
    r = wb.rho(M)
    assert r and r[1] == 4 and 0.5 <= r[0] <= 0.54
    wb.cal[M] += [(1, 10.0, 100.0), (2, 90.0, 100.0)]              # pairs that disagree > 2x: not calibrated any more
    wb.cal[M] += [(3, 5.0, 100.0), (4, 95.0, 100.0)]
    assert wb.rho(M) is None


class _FakeWS:
    def __init__(self, wb, clock):
        self.wb, self.clock, self.out, self.inq = wb, clock, [], []
        self.closed = False

    async def send(self, raw):
        m = json.loads(raw)
        self.out.append(m)
        if m["method"] in ("accountSubscribe", "slotSubscribe"):
            self.inq.append(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": 100 + m["id"]}))

    async def recv(self):
        if self.inq:
            return self.inq.pop(0)
        if not getattr(self, "pushed", False) and len(self.wb.since) == 1:
            self.pushed = True
            sub = next(v for k, v in self.wb.subs.items() if k == "P1")
            return json.dumps({"jsonrpc": "2.0", "method": "accountNotification",
                               "params": {"subscription": sub, "result": {"value": {"data": [__import__("base64").b64encode(_acc(px=2.0)).decode(), "base64"]}}}})
        self.wb.c.s.set("f.ws_detect", "off", source="t", force=True)       # ends the session
        await asyncio.sleep(0)
        return json.dumps({"jsonrpc": "2.0", "method": "slotNotification"})

    async def close(self):
        self.closed = True


def test_session_subscribes_seeds_and_records_pushes(monkeypatch):
    import base64
    _fake_price(monkeypatch)
    c, clock, t, fc, ch = _setup()
    t._sol = (0, 100.0)
    c.s.set("f.ws_detect", "live", source="t", force=True)
    holder = {}

    async def connect():
        holder["ws"] = _FakeWS(wb, clock)
        return holder["ws"]
    wb = WB.WsBars(c, clock=lambda: clock.t, connect=connect, log_files=False)
    wb.specs[M] = dict(SPEC)

    async def rpc(method, params, timeout=30):
        assert method == "getMultipleAccounts"
        vals = {"P1": _acc(px=1.5), "VA": _acc(amt=10 ** 12), "VB": _acc(amt=40 * 10 ** 9)}
        return {"value": [{"data": [base64.b64encode(vals[k]).decode(), "base64"]} for k in params[0]]}
    c.net.rpc = rpc
    wb.want("f", [(M, None)])
    run(wb._session())
    ws = holder["ws"]
    subs = [m["params"][0] for m in ws.out if m["method"] == "accountSubscribe"]
    assert sorted(subs) == ["P1", "VA", "VB"] and ws.closed
    assert any(m["method"] == "slotSubscribe" for m in ws.out) and wb.stats["slots"] >= 1    # liveness on quiet pools
    assert wb.stats["notes"] == 1 and wb.last_px[M][0] == 2.0 * 100.0     # pushed price x SOL $100
    assert wb.state == "reconnecting" and not wb.since                      # session over: nothing usable until re-seeded


# ---------------- the engines
def _ws_engine(monkeypatch, rho=0.5, ws_mult=1.0, mode="live", gecko_has_bar=True):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, sf = _feed_setup("LIVE")
    c.s.set("f.ws_detect", mode, source="owner-chat t726u", force=True)
    cur = int(clock.t // 60 * 60) - 60                              # the minute that just closed
    bars = _bars(n=41, t0=cur - 60 * 40)
    assert bars[-1][0] == cur
    clock.t = cur + 61.5
    sf._wall = lambda: clock.t

    async def slp(d):
        clock.t += d
        await _yield()
    sf._sleep = slp
    sf.refresh_watch(clock.t)
    run(sf.dex_pass())
    coin = sf.watch[M]
    coin["gbars"] = (cur + 5, [b[:] for b in bars[:-1]])          # Gecko's last answer: complete through the prior minute
    calls = {"n": 0}

    async def gb(pool, bust=True, fresh=False):
        calls["n"] += 1
        return [b[:] for b in (bars if gecko_has_bar else bars[:-1])]
    sf.gecko_bars = gb
    wb = _wb(c, clock, since=cur - 600)
    c.wsbars = wb
    if rho:
        wb.cal[M] = [(cur - 60 * k, 50.0, 50.0 / rho) for k in range(3, 9)]
    sig = bars[-1]
    wbar = [cur, sig[1], sig[2], sig[3], sig[4], sig[5] * (rho or 0.5) * ws_mult, 12]
    wb.last_px[M] = (sig[4] * 1.01, clock.t)
    return c, clock, t, fc, sf, coin, bars, cur, wb, wbar, calls


def test_calibrated_ws_bar_buys_at_the_close_without_gecko(monkeypatch):
    c, clock, t, fc, sf, coin, bars, cur, wb, wbar, calls = _ws_engine(monkeypatch)
    run(sf.on_ws_close(M, cur, wbar))
    assert calls["n"] == 0                                          # no Gecko call on the buy path
    r = c.db.one("SELECT * FROM strat_f_signals")
    assert r["action"] == "bought", r["reason"]
    info = json.loads(_o(c)["f_info"])
    assert info["src"] == "ws" and info["early"] is True and info["poolSrc"] == "ws" and info["finalSrc"] == "ws"
    assert {"ws_close", "detect", "buy_enter", "pool_read", "gate_done", "final_guard", "swap_call", "swap_ok"} <= set(info["lagPath"])
    assert info["lagPath"]["detect"] < 3 and abs(info["finalSlipPct"] - 1.0) < 0.01
    assert json.loads(_o(c)["body"])["slippage"] == 3
    w = c.db.one("SELECT * FROM strat_f_ws")
    assert w["path"] == "ws" and w["ws_ok"] == 1 and w["action"] == "buy" and abs(w["rho"] - 0.5) < 1e-9 and w["est_volx"] > 1.5
    assert sf.last_sig[M] == cur + 60 and sf.early[M]["bar_ts"] == cur
    # Gecko's candle arrives later: no second buy, its verdict is logged next to the ws one
    clock.t = cur + 75
    assert run(sf.check_coin(coin, clock.t)) is None
    assert c.db.one("SELECT COUNT(*) n FROM strat_f_signals")["n"] == 1 and len([1 for k, b in fc.calls if k == "swap"]) == 1
    w = c.db.one("SELECT * FROM strat_f_ws")
    assert w["gecko_ok"] == 1 and w["gecko_vol"] == bars[-1][5]
    assert "ws=live" in sf.hb_note() and "fired=1" in sf.hb_note()


def test_calibrated_but_low_ws_volume_is_no_signal(monkeypatch):
    c, clock, t, fc, sf, coin, bars, cur, wb, wbar, calls = _ws_engine(monkeypatch, ws_mult=0.2)
    run(sf.on_ws_close(M, cur, wbar))
    assert not c.db.one("SELECT * FROM strat_f_signals") and calls["n"] == 0
    w = c.db.one("SELECT * FROM strat_f_ws")
    assert w["path"] == "calibrated" and w["ws_ok"] == 0 and w["ws_why"].startswith("volume")


def test_ambiguous_volume_waits_for_gecko(monkeypatch):
    # est x 0.75 under 1.5x, est x 1.25 over it -> Gecko's own volume decides (it has 4x: buy)
    c, clock, t, fc, sf, coin, bars, cur, wb, wbar, calls = _ws_engine(monkeypatch, ws_mult=0.45)
    run(sf.on_ws_close(M, cur, wbar))
    assert calls["n"] == 1
    assert json.loads(_o(c)["f_info"])["src"] == "ws+gecko"


def test_uncalibrated_never_buys_on_ws_volume_alone(monkeypatch):
    c, clock, t, fc, sf, coin, bars, cur, wb, wbar, calls = _ws_engine(monkeypatch, rho=None, ws_mult=50, gecko_has_bar=False)
    run(sf.on_ws_close(M, cur, wbar))                               # huge raw ws volume, Gecko has no bar within 10 s
    assert not c.db.one("SELECT * FROM strat_f_signals") and not [1 for k, b in fc.calls if k == "swap"]
    w = c.db.one("SELECT * FROM strat_f_ws")
    assert w["path"] == "confirm" and w["action"] == "gecko path" and "within 10s" in w["ws_why"]
    assert 2 <= calls["n"] <= 4 and clock.t <= cur + 60 + 10 + 0.01   # gave up inside the 10 s window
    assert sf.ws_n["confirm_timeout"] == 1 and M not in sf.last_sig or sf.last_sig.get(M, 0) < cur
    # the Gecko path still decides the bar as before
    clock.t = cur + 63
    sf.gecko_bars = lambda pool, bust=True, fresh=False: _ret(bars)
    assert run(sf.check_coin(coin, clock.t)) is not None


async def _ret(x):
    return [b[:] for b in x]


def test_uncalibrated_buys_with_gecko_volume_inside_the_wait(monkeypatch):
    c, clock, t, fc, sf, coin, bars, cur, wb, wbar, calls = _ws_engine(monkeypatch, rho=None)
    run(sf.on_ws_close(M, cur, wbar))
    assert calls["n"] == 1 and c.db.one("SELECT action FROM strat_f_signals")["action"] == "bought"
    assert json.loads(_o(c)["f_info"])["src"] == "ws+gecko"
    assert c.db.one("SELECT gecko_vol FROM strat_f_ws")["gecko_vol"] == bars[-1][5]


def test_confirm_zero_means_uncalibrated_ws_never_buys(monkeypatch):
    c, clock, t, fc, sf, coin, bars, cur, wb, wbar, calls = _ws_engine(monkeypatch, rho=None)
    c.s.set("f.ws_confirm_s", 0, source="t", force=True)
    run(sf.on_ws_close(M, cur, wbar))
    assert calls["n"] == 0 and not c.db.one("SELECT * FROM strat_f_signals")


def test_stale_ws_falls_back_to_gecko_path(monkeypatch):
    c, clock, t, fc, sf, coin, bars, cur, wb, wbar, calls = _ws_engine(monkeypatch)
    wb.last_msg = clock.t - 12
    run(sf.on_ws_close(M, cur, wbar))
    assert not c.db.one("SELECT * FROM strat_f_signals") and sf.ws_n["fallback"] == 1
    w = c.db.one("SELECT * FROM strat_f_ws")
    assert w["path"] == "fallback" and w["ws_why"].startswith("ws stale") and w["action"] == "gecko path"
    assert sum(wb.stats["unusable"].values()) == 1
    clock.t = cur + 63
    assert run(sf.check_coin(coin, clock.t)) is not None            # Gecko path decides as before


def test_history_gap_and_price_mismatch_fall_back(monkeypatch):
    c, clock, t, fc, sf, coin, bars, cur, wb, wbar, calls = _ws_engine(monkeypatch)
    coin["gbars"] = (cur - 300, [b[:] for b in bars[:-6]])          # Gecko 5 bars behind: too old
    run(sf.on_ws_close(M, cur, wbar))
    assert c.db.one("SELECT ws_why FROM strat_f_ws")["ws_why"] == "Gecko history too old"
    c2, clock2, t2, fc2, sf2, coin2, bars2, cur2, wb2, wbar2, calls2 = _ws_engine(monkeypatch)
    bad = list(wbar2); bad[1] = bad[1] * 1.2
    run(sf2.on_ws_close(M, cur2, bad))
    assert "off Gecko's last close" in c2.db.one("SELECT ws_why FROM strat_f_ws")["ws_why"]
    assert not c2.db.one("SELECT * FROM strat_f_signals")


def test_shadow_logs_but_never_buys_or_blocks_gecko(monkeypatch):
    c, clock, t, fc, sf, coin, bars, cur, wb, wbar, calls = _ws_engine(monkeypatch, mode="shadow")
    run(sf.on_ws_close(M, cur, wbar))
    assert not c.db.one("SELECT * FROM strat_f_signals") and not [1 for k, b in fc.calls if k == "swap"]
    assert c.db.one("SELECT action FROM strat_f_ws")["action"] == "shadow: not bought" and M not in sf.early
    clock.t = cur + 63
    assert run(sf.check_coin(coin, clock.t)) is not None


def test_off_does_nothing_and_hot_dip_has_its_own_table(monkeypatch):
    c, clock, t, fc, sf, coin, bars, cur, wb, wbar, calls = _ws_engine(monkeypatch, mode="off")
    run(sf.on_ws_close(M, cur, wbar))
    assert not c.db.one("SELECT * FROM strat_f_ws") and sf.ws_n["eval"] == 0
    hd = SF.StratF(c, log_files=False, inst=SF.HD)
    assert c.db.one("SELECT name FROM sqlite_master WHERE name='strat_hd_ws'") and hd.ws_mode() == "off"


def test_tick_hands_near_coins_to_the_builder(monkeypatch):
    c, clock, t, fc, sf, coin, bars, cur, wb, wbar, calls = _ws_engine(monkeypatch)
    sf._ws_want([coin])
    assert wb.wanted() == [M]
    c.s.set("f.ws_detect", "off", source="t", force=True)
    wb.wants.clear()
    sf._ws_want([coin])
    assert wb.wanted() == []


# ---------------- buy-path diet
class _Px:
    def __init__(self, seq):
        self.seq = list(seq)

    def price(self, mint, max_age=2.0):
        return self.seq.pop(0) if len(self.seq) > 1 else self.seq[0]

    def spec(self, mint):
        return None

    async def resolve(self, mint, pair=None):
        return None


def test_final_guard_right_before_the_swap(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, ch = _setup()
    _f_live(c)
    c.wsbars = _Px([3.0e-05 * 1.01, 3.0e-05 * 1.06])                # fine at the gate, ran +6% by the swap
    info = {"sigPx": 3.0e-05}
    r = run(t.f_buy(M, "Cat", "CAT", 3.0e-05, 150000, 2_000_000, info))
    assert r["status"] == "refused" and r["slip"] and "right before the swap" in r["reason"]
    assert not [1 for k, b in fc.calls if k == "swap"] and not c.db.one("SELECT id FROM gmgn_orders WHERE status!='refused'")
    assert info["finalSlipPct"] == 6.0 and info["preBuySlipPct"] == 1.0
    c.wsbars = _Px([3.0e-05 * 1.01, 3.0e-05 * 1.02])
    assert run(t.f_buy(M, "Cat", "CAT", 3.0e-05, 150000, 2_000_000, {"sigPx": 3.0e-05}))["status"] == "open"


def test_wallet_cache_30s_and_stale_after_a_fill(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, ch = _setup()
    _f_live(c)
    n = {"fresh": 0}
    orig = t.wallet_lamports

    async def wl(fresh=False):
        n["fresh"] += 1 if fresh else 0
        return await orig(fresh=fresh)
    t.wallet_lamports = wl
    run(orig(fresh=True))                                           # the engines' background refresh
    assert t.bal_fresh(30)
    assert _fbuy(t)["status"] == "open" and n["fresh"] == 0         # no GMGN balance call on the buy path
    assert not t.bal_fresh(30)                                      # the fill marked it stale -> next buy reads fresh
    t._bal = (t._bal[0] - 31, t._bal[1]); t._bal_stale = False
    assert not t.bal_fresh(30)


def test_wallet_warm_only_when_live_near_and_old(monkeypatch):
    c, clock, t, fc, sf, coin, bars, cur, wb, wbar, calls = _ws_engine(monkeypatch)
    sf.near = 1
    hits = {"n": 0}

    async def wl(fresh=False):
        hits["n"] += 1
    t.wallet_lamports = wl
    t._bal = (0.0, None)

    async def go():
        sf._wallet_warm()
        await _yield()
    run(go())
    assert hits["n"] == 1
    import time as _t
    t._bal = (_t.time(), 10 ** 9); t._bal_stale = False
    run(go())
    assert hits["n"] == 1
    c.s.set("f.mode", "PAPER", source="t", force=True)
    t._bal = (0.0, None)
    run(go())
    assert hits["n"] == 1


def test_first_fill_poll_at_1_5s(monkeypatch):
    slept = []

    async def rec(d, *a, **k):
        slept.append(d)
        await _yield()
    monkeypatch.setattr(asyncio, "sleep", rec)
    c, clock, t, fc, ch = _setup()
    _f_live(c)
    assert _fbuy(t)["status"] == "open"
    assert 1.5 in slept and 5 not in slept[:slept.index(1.5) + 1]
    heads = [m["text"].split("\n")[0] for m in c.notifier.sent]
    assert any(h.startswith("Wide Dip: buying Cat") for h in heads)      # the push still goes out (in the background)


def test_pool_usd_uses_cached_spec_on_the_exit_lane(monkeypatch):
    _fake_price(monkeypatch)
    c, clock, t, fc, ch = _setup()
    wb = _wb(c, clock, since=clock.t)
    wb.state = "down"
    c.wsbars = wb
    import base64
    seen = []

    async def lane(method, params, timeout=30):
        seen.append(method)
        return {"value": [{"data": [base64.b64encode(_acc(px=0.5)).decode(), "base64"]} for _ in params[0]]}
    c.net.rpc_exit = lane
    px, src = run(WB.pool_usd(c, M, sol_usd=100.0))
    assert px == 50.0 and src == "rpc:cached-spec" and seen == ["getMultipleAccounts"]   # one call, no describe
    wb.state = "live"; wb.last_px[M] = (42.0, clock.t)
    assert run(WB.pool_usd(c, M, sol_usd=100.0)) == (42.0, "ws")
