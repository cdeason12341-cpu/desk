"""DECISION 170 (owner t939u / t940u / t945u): Copy A7NPQ LIVE. Settings, sizing clamp (never scales up), caps, daily + total loss caps,
no take-profit, buy/sell mirroring, target-exited check, 5%-over-his-price guard, missed-copy tracker, latency stats, labels."""
import asyncio, json, time
import pytest
import config
import strat_f as _f
import copy_a7nq as cq
import notif_label as nl
from agents import gmgn_trader as gt
from tests.helpers import make_ctx, pair

LIVE = {"cpy.enabled": True, "cpy.mode": "LIVE"}
M = "MintCpy1111111111111111111111111111111111pump"
W = "A7NPQHU5fUhBmXjgr2worNKhnbnjekwhFFxzUVb9vANf"


def test_settings_defaults_protected():
    by = config.BY_KEY
    assert by["cpy.enabled"].default is False and by["cpy.mode"].default == "PAPER"
    assert by["cpy.wallet"].default == W and by["cpy.pct"].default == 1.0 and by["cpy.min_usd"].default == 3.0 and by["cpy.max_usd"].default == 8.0
    assert by["cpy.max_open"].default == 5 and by["cpy.max_loss_usd"].default == 25.0 and by["cpy.max_total_loss_usd"].default == 25.0
    assert by["cpy.max_above_his_pct"].default == 5.0 and by["cpy.dip_reserve_usd"].default == 100.0 and by["cpy.no_tp"].default is True
    assert by["cpy.stop_pct"].default == 40.0 and by["cpy.stop_confirm_s"].default == 60 and by["cpy.backstop_pct"].default == 60.0
    assert by["cpy.max_hold_min"].default == 120.0
    assert all(k in config.PROTECTED for k in by if k.startswith("cpy.")) and "cpy.enabled" in config.HOTLOAD_PROTECTED
    assert config.resolve("copy enabled").key == "cpy.enabled" and config.resolve("copy wallet").key == "copy.wallet"   # old copy keys untouched
    assert by["yc.max_open"].default == 3 and by["yca.max_open"].default == 8
    c, _ = make_ctx()
    with pytest.raises(config.SettingError):
        c.s.set("cpy.mode", "LIVE")


def test_ticket_is_one_percent_clamped_and_never_scales_up():
    c, _ = make_ctx(**LIVE)
    assert cq.clamp_usd(c.s, 100) == 3.0 and cq.clamp_usd(c.s, 500) == 5.0 and cq.clamp_usd(c.s, 5000) == 8.0 and cq.clamp_usd(c.s, 0) == 3.0
    for i in range(5):                                                       # a winning streak changes nothing
        c.db.x("INSERT INTO gmgn_orders(ts,night,mode,mint,name,status,size_usd,a_kind,pnl_usd,closed_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
               (time.time(), c.night, "LIVE", f"W{i}", "w", "closed", 3.0, "cpy", 50.0, time.time()))
    assert cq.clamp_usd(c.s, 100) == 3.0 and cq.clamp_usd(c.s, 5000) == 8.0
    assert gt.f_trade_cap(c.s, "CPY") == 8.0


def test_kinds_caps_and_isolation():
    c, _ = make_ctx(**LIVE)
    assert _f.inst_of("cpy") is _f.CPY and "cpy" in _f.A_KINDS and "cpy" in gt.F_KINDS
    assert gt.strategy_caps(c.s, "CPY") == (5, 300) and "'cpy'" in gt.SQL_KIND["A"]
    for i in range(5):
        c.db.x("INSERT INTO gmgn_orders(ts,night,mode,mint,name,status,size_usd,sol_usd,lamports,a_kind) VALUES(?,?,?,?,?,?,?,?,?,?)",
               (time.time(), c.night, "LIVE", f"H{i}", "h", "open", 3.0, 64.0, 47_000_000, "cpy"))
    with pytest.raises(gt.CapError) as e:
        gt.check_caps(c.s, c.db, c.night, "LIVE", 3.0, 47_000_000, 64.0, 50 * 10**9, strategy="CPY")
    assert "5/5" in str(e.value)
    assert gt.open_count(c.db, "LIVE", "YCA") == 0 and gt.open_count(c.db, "LIVE", "A") == 0


def test_dip_reserve_100_applies():
    c, _ = make_ctx(**LIVE)
    with pytest.raises(gt.CapError) as e:       # 1.8 SOL ~ $115: a $3 buy leaves ~$112, fine; but 1.55 SOL ~ $99 would leave < $100
        gt.check_caps(c.s, c.db, c.night, "LIVE", 3.0, 47_000_000, 64.0, 1_600_000_000, strategy="CPY")
    assert "keeping $100" in str(e.value)


def _closed(c, pnl, kind="cpy", night=None, mint=None):
    c.db.x("INSERT INTO gmgn_orders(ts,night,mode,mint,name,status,size_usd,a_kind,pnl_usd,closed_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
           (time.time(), night or c.night, "LIVE", mint or f"C{time.time()}{pnl}", "x", "closed", 3.0, kind, pnl, c.clock()))


def test_daily_and_total_loss_caps_are_separate_and_cumulative():
    c, _ = make_ctx(**LIVE)
    _closed(c, -12.0)
    assert _f.buy_block(c, _f.CPY) is None
    _closed(c, -13.0)                                                          # daily -25 reached
    why = _f.buy_block(c, _f.CPY)
    assert why and ("Copy A7NPQ" in why)
    c2, _ = make_ctx(**LIVE)                                                   # losses on earlier nights add up to the total cap
    _closed(c2, -10.0, night="2026-01-01")
    _closed(c2, -10.0, night="2026-01-02")
    assert _f.buy_block(c2, _f.CPY) is None and _f.cpy_total(c2) == -20.0
    _closed(c2, -5.0, night="2026-01-03")
    why = _f.buy_block(c2, _f.CPY)
    assert why and "total loss limit" in why
    c3, _ = make_ctx(**LIVE)
    _closed(c3, -60.0, kind="yc")                                              # other strategies' losses never count
    assert _f.buy_block(c3, _f.CPY) is None


def test_total_cap_auto_disables_and_pushes():
    c, _ = make_ctx(**LIVE)
    c.gmgn = FakeG()
    L = cq.CopyQ(c, log_files=False)
    sent = []

    async def push(text, mint=None):
        sent.append(text)
    L.push = push
    _closed(c, -10.0, night="2026-01-01"); _closed(c, -16.0, night="2026-01-02")
    asyncio.run(L.total_cap_check())
    assert c.s["cpy.enabled"] is False and sent and sent[0].startswith("Copy A7NPQ: total loss limit hit")


def test_no_take_profit_and_stop_still_work():
    c, _ = make_ctx(**LIVE)
    v = _f.sv(c.s, _f.CPY)
    conds = _f.conditions(v, 47_000_000)
    assert [x["order_type"] for x in conds] == ["loss_stop"] and conds[0]["price_scale"] == "60"
    o = {"entry_price": 1.0, "filled_at": time.time(), "ts": time.time()}
    now = time.time()
    assert _f.exit_check(v, o, 1.5, now, {}) is None                           # +50%: no take-profit sale
    st = {}
    assert _f.exit_check(v, o, 0.5, now, st) is None and _f.exit_check(v, o, 0.5, now + 61, st) == "stop"
    assert "sells when the copied wallet sells" in _f.exits_text(v)


class FakeG:
    def __init__(self, res=None):
        self.calls, self.sells = [], []
        self.res = res or {"status": "open", "order_id": 7}
        self._sol = (time.time(), 64.0)

    async def sol_usd(self):
        return 64.0

    async def f_buy(self, mint, name, symbol, price, liq, mc=None, info=None, inst="f", pair=None):
        self.calls.append(dict(mint=mint, inst=inst, price=price, info=dict(info)))
        return self.res

    async def desk_sell(self, o, reason, price, peak, now):
        self.sells.append((o["id"], reason))


def EV(mint=M, sol=0.8e9, tok=4_000_000_000, pre_tok=0, side="buy", frac=1.0, post=None):
    return {"side": side, "mint": mint, "sol": int(sol), "tok": tok, "dec": 6, "pre_tok": pre_tok, "post_tok": tok if post is None else post,
            "pre_sol": int(90e9), "frac": frac, "ts": time.time() - 2, "sig": "sig" + mint[:6], "slot": 1, "detect": time.time(), "read": time.time(), "via": "ws"}


def _L(g=None, pairs=None, **kw):
    c, _ = make_ctx(**{**LIVE, **kw})
    c.gmgn = g or FakeG()

    async def dex_tokens(mints):
        return pairs if pairs is not None else [pair(m, price=0.0000128, liq=40000, name="Cpy", symbol="CPY") for m in mints]
    c.net.dex_tokens = dex_tokens
    L = cq.CopyQ(c, log_files=False)
    L.sent = []

    async def push(text, mint=None):
        L.sent.append(text)
    L.push = push
    return c, L


def test_first_buy_only_and_ticket_in_info():
    c, L = _L()
    asyncio.run(L.on_buy(EV()))
    asyncio.run(L.on_buy(EV()))                                                # his second buy of the coin: ignored
    asyncio.run(L.on_buy(EV(mint="Other" + "1" * 39, pre_tok=5)))              # coin he already held: ignored
    assert len(c.gmgn.calls) == 1 and c.gmgn.calls[0]["inst"] == "cpy"
    i = c.gmgn.calls[0]["info"]
    assert i["ticketUsd"] == 3.0 and i["hisSol"] == 0.8 and abs(i["hisPx"] - 0.8 * 64 / 4000) < 1e-9
    assert c.db.one("SELECT action FROM strat_cpy_signals")["action"] == "bought"
    t = c.db.one("SELECT * FROM cpy_timing WHERE action='bought'")
    assert t["block_ts"] and t["detect_ts"] and t["via"] == "ws"


def test_held_by_other_strategy_is_skipped_and_tracked_as_missed():
    c, L = _L()
    c.db.x("INSERT INTO gmgn_orders(ts,night,mode,mint,name,status,a_kind) VALUES(?,?,?,?,?,?,?)", (time.time(), c.night, "LIVE", M, "x", "open", "yc"))
    asyncio.run(L.on_buy(EV()))
    assert c.gmgn.calls == []
    r = c.db.one("SELECT * FROM cpy_missed")
    assert r["mint"] == M and r["status"] == "tracking" and "already held" in r["reason"] and r["his_px"]
    assert cq.missed_summary(c.db)["count"] == 1


def test_off_means_no_order():
    c, _ = make_ctx()
    c.gmgn = FakeG()
    L = cq.CopyQ(c, log_files=False)
    asyncio.run(L.on_buy(EV()))
    assert c.gmgn.calls == []


def test_pre_submit_target_exited_and_five_percent_guard(monkeypatch):
    import chain
    c, L = _L()
    base = {"hisPx": 0.0100, "preBuyPx": 0.0104, "hisPostTok": 1000}
    bal = {"v": 1000}

    async def tb(net, wallet, mint):
        return bal["v"]
    monkeypatch.setattr(chain, "token_balance", tb)
    assert asyncio.run(L.pre_submit(M, dict(base))) is None                    # +4% over his price, balance intact
    i = dict(base, preBuyPx=0.0106)
    assert "6.0% above the wallet's own buy price" in asyncio.run(L.pre_submit(M, i))
    bal["v"] = 500                                                             # he sold half
    assert "target exited" in asyncio.run(L.pre_submit(M, dict(base)))
    bal["v"] = 0
    assert "target exited" in asyncio.run(L.pre_submit(M, dict(base)))
    bal["v"] = None                                                            # unknown balance: not a reason to skip
    assert asyncio.run(L.pre_submit(M, dict(base))) is None
    bal["v"] = 1000
    L.exit_req[M] = EV(side="sell")
    assert "target exited" in asyncio.run(L.pre_submit(M, dict(base)))


def test_sell_mirror_full_exit_and_dust_ignored():
    c, L = _L()
    c.db.x("INSERT INTO gmgn_orders(ts,night,mode,mint,name,status,a_kind,last_price,entry_price,size_usd) VALUES(?,?,?,?,?,?,?,?,?,?)",
           (time.time(), c.night, "LIVE", M, "x", "open", "cpy", 1.0, 1.0, 3.0))
    L.firsts.add(M)
    base_sell = c.gmgn.desk_sell

    async def sell(o, reason, price, peak, now):
        await base_sell(o, reason, price, peak, now)
        c.db.x("UPDATE gmgn_orders SET status='exiting', sell_order_id='s1' WHERE id=?", (o["id"],))
    c.gmgn.desk_sell = sell
    asyncio.run(L.on_sell(EV(side="sell", frac=0.01)))                         # dust: ignored
    assert c.gmgn.sells == []
    orig = asyncio.sleep

    async def run():
        await L.on_sell(EV(side="sell", frac=0.3))                             # any real sell: full exit (partials not economic at $3-$8)
    asyncio.run(asyncio.wait_for(run(), 10))
    assert c.gmgn.sells and c.gmgn.sells[0][1] == "cpy mirror"


def test_missed_summary_done_rows():
    c, L = _L()
    L.track_missed(EV(), "Cpy", "price 7% above", 0.01, 3.0)
    c.db.x("UPDATE cpy_missed SET status='done', max_px=0.0125, min_px=0.0095, mirror_pct=8.0, mirror_usd=0.05")
    s = cq.missed_summary(c.db)
    assert s["count"] == 1 and s["done"] == 1 and s["avgMax60Pct"] == 25.0 and s["avgMin60Pct"] == -5.0 and s["mirrorNetUsd"] == 0.05


def test_timing_stats_median_p90():
    c, L = _L()
    for d in (1, 2, 3, 4, 10):
        ev = EV(); ev["ts"] = 1000.0; ev["detect"] = 1000.0 + d; ev["read"] = ev["detect"]
        L.timing(ev, "buy", "x", "bought", submit=1000.0 + d + 1, land=1000.0 + d + 2)
    st = cq.timing_stats(c.db)
    assert st["detectMed"] == 3.0 and st["detectP90"] == 10.0 and st["submitMed"] == 4.0 and st["landMed"] == 5.0 and st["n"] == 5


def test_labels_push_format_and_scorecard():
    assert nl.who("strat_cpy", "Copy A7NPQ: bought Foo · $3.00 · LIVE") == "Copy A7NPQ"
    t, k = gt.f_label("GMGN · Bought Foo · $3.00 · 1 open", "gmgn", "cpy")
    assert t.startswith("Copy A7NPQ: bought Foo") and k == "strat_cpy"
    assert cq.fmt_push("skipped", "Foo", "x").startswith("Copy A7NPQ: skipped Foo\n")
    import webpush
    assert "strat_cpy" in open(webpush.__file__).read()
    c, _ = make_ctx(**LIVE)
    d = cq.scorecard(c)
    for k in ("name", "key", "live", "enabled", "open", "closed", "today", "all", "timing", "missed", "totalLoss", "skips", "maxOpen", "minUsd", "maxUsd"):
        assert k in d, k
    assert d["live"] is True and d["totalLoss"]["limitUsd"] == 25.0 and d["name"] == "Copy A7NPQ"


def _real_net(c):
    import net as _net
    return _net.Net(c.s)


def test_free_rpc_pool_and_429_fallback(monkeypatch):
    """DECISION 173: official + publicnode in the pool; a 429 cools that URL and the next light read uses the other."""
    import net as _net
    c, _ = make_ctx(**LIVE)
    n = _real_net(c)
    urls = n.rpc_pool()
    assert urls[0] == str(c.s["desk.rpc_url"]).rstrip("/")
    assert "https://solana-rpc.publicnode.com" in urls and len(urls) >= 2
    hits = []
    async def fake_post(url, method, params, timeout):
        hits.append(url)
        if url == urls[0]:
            raise _net.RateLimited("rpc 429 getBalance")
        return {"ok": 1}
    monkeypatch.setattr(n, "_rpc_post", fake_post)
    out = asyncio.run(n.rpc("getBalance", ["x"], timeout=2))
    assert out == {"ok": 1} and hits[0] == urls[0] and hits[1] == urls[1]
    assert n.rpc_warm() == [urls[1]]          # official is cooling; publicnode stays warm


def test_rpc_fast_first_success_wins_and_skip_none(monkeypatch):
    import asyncio as _a
    c, _ = make_ctx(**LIVE)
    n = _real_net(c)
    order = []
    async def fake_post(url, method, params, timeout):
        order.append(url)
        if "publicnode" in url:
            await _a.sleep(0.01)
            return {"tx": 1}
        return None
    monkeypatch.setattr(n, "_rpc_post", fake_post)
    assert asyncio.run(n.rpc_fast("getTransaction", ["sig"], timeout=2, skip_none=True)) == {"tx": 1}
    assert any("publicnode" in u for u in order)


def test_copy_detection_uses_pool_and_tighter_gaps():
    c, _ = make_ctx(**LIVE)
    q = cq.CopyQ(c, log_files=False)
    assert "https://solana-rpc.publicnode.com" in q.rpc_urls()
    assert cq.TX_GAP_S <= 0.2 and cq.PAIR_GAP_S <= 0.35
    q.q = __import__("asyncio").Queue()
    asyncio.run(q.enqueue("sigA", 1, "ws"))
    asyncio.run(q.enqueue("sigA", 1, "poll"))   # first-seen wins: not queued twice
    assert q.q.qsize() == 1 and q.counts["seen"] == 1


# ---------------------------------------------------------------- DECISION 175: price from the chain, not DexScreener
import base64, struct
import poolprice as pp
import cpy_price as cpp
CM = "iViPLHa1g7CLPUEZpVgKmWNwXpQFgwKfknzY5GYpump"


def _curve_data(vtr=700_000_000 * 10 ** 6, vsr=40 * 10 ** 9, rsr=10 * 10 ** 9, supply=10 ** 9 * 10 ** 6, complete=0):
    d = bytearray(150)
    struct.pack_into("<QQQQQ", d, 8, vtr, vsr, 0, rsr, supply)
    d[48] = complete
    return bytes(d)


def _acc(data, owner=pp.PUMP_PROGRAM):
    return {"owner": owner, "data": [base64.b64encode(data).decode(), "base64"], "lamports": 1}


def _trade_log(mint, sol, tok, user=W, is_buy=1):
    """A pump.fun TradeEvent Program data log line."""
    from solana import b58decode
    b = bytearray(8 + 32 + 8 + 8 + 1 + 32)
    b[:8] = cpp.TRADE_DISC
    b[8:40] = b58decode(mint)
    struct.pack_into("<QQ", b, 40, int(sol), int(tok))
    b[56] = int(is_buy)
    b[57:89] = b58decode(user)
    return "Program data: " + base64.b64encode(bytes(b)).decode()


def _curve_tx(mint=CM, logs="trade", curve_dsol=6 * 10 ** 8):
    cur = pp.curve_address(mint)
    if logs == "trade":
        logs = [_trade_log(mint, 6 * 10 ** 8, 10 ** 13)]
    elif not logs:
        logs = []
    return cur, {"transaction": {"message": {"accountKeys": [{"pubkey": W}, {"pubkey": cur}, {"pubkey": mint}],
                                              "instructions": [{"programId": "Jup6LkbZbjS1jKKwapdHNy74zcZ3tLUZoi5QNyVTaV4", "accounts": []}]}},
                 "meta": {"preBalances": [9 * 10 ** 9, 10 * 10 ** 9, 1], "postBalances": [8 * 10 ** 9, 10 * 10 ** 9 + curve_dsol, 1],
                          "preTokenBalances": [{"accountIndex": 5, "owner": cur, "mint": mint, "uiTokenAmount": {"amount": str(710_000_000 * 10 ** 6)}}],
                          "postTokenBalances": [{"accountIndex": 5, "owner": cur, "mint": mint, "uiTokenAmount": {"amount": str(700_000_000 * 10 ** 6)}}],
                          "logMessages": list(logs),
                          "innerInstructions": [{"instructions": [{"programId": pp.PUMP_PROGRAM, "accounts": [cur, "OtherPumpAcct" + "1" * 30, W]}]}]}}


class RpcNet:
    """c.net stand-in: getMultipleAccounts answers from a dict (<=10 keys per call, like publicnode)."""
    def __init__(self, accts):
        self.accts, self.calls = accts, []

    async def rpc(self, method, params, timeout=5):
        assert method == "getMultipleAccounts" and len(params[0]) <= 10
        self.calls.append(list(params[0]))
        return {"value": [self.accts.get(k) for k in params[0]]}


def test_chain_read_pump_curve_prices_without_dex():
    cur, t = _curve_tx()
    net = RpcNet({cur: _acc(_curve_data()), "OtherPumpAcct" + "1" * 30: _acc(_curve_data())})
    r = asyncio.run(cpp.read(net, t, CM, 6, W, 64.0))
    assert r["kind"] == "pump_curve" and r["pool"] == cur
    assert abs(r["px"] - 40 / 7e8 * 64) < 1e-15                                  # current curve price, USD
    assert abs(r["his_px"] - 0.6 / 1e7 * 64) < 1e-15                             # his price = SOL into the curve / tokens out of it
    assert abs(r["liq"] - 10 * 64 * 2) < 1e-6 and abs(r["mc"] - r["px"] * 1e9) < 1e-3
    assert all(len(c) <= 10 for c in net.calls) and W not in sum(net.calls, [])   # chunked; his wallet is never a candidate
    done = _curve_data(complete=1)                                               # migrated curve + nothing else = no supported pool
    assert asyncio.run(cpp.read(RpcNet({cur: _acc(done)}), t, CM, 6, W, 64.0)) is None


def test_on_buy_copies_a_coin_dexscreener_has_no_pair_for():
    cur, t = _curve_tx()
    c, L = _L(pairs=[])                                                           # DexScreener knows nothing
    c.net.rpc = RpcNet({cur: _acc(_curve_data())}).rpc
    ev = EV(mint=CM, sol=0.6e9, tok=10 ** 13)
    ev["_tx"] = t
    asyncio.run(L.on_buy(ev))
    assert len(c.gmgn.calls) == 1, [r["reason"] for r in c.db.rows("SELECT reason FROM strat_cpy_signals")]
    i = c.gmgn.calls[0]["info"]
    assert i["pxSrc"] == "chain" and i["dexPx"] is None and i["poolKind"] == "pump_curve" and abs(c.gmgn.calls[0]["price"] - 40 / 7e8 * 64) < 1e-15
    assert abs(i["hisPx"] - 0.6 / 1e7 * 64) < 1e-15 and "_tx" not in ev
    assert c.db.one("SELECT action FROM strat_cpy_signals")["action"] == "bought" and CM not in L.specs


def test_on_buy_without_a_chain_pool_does_not_use_dex_for_the_guard():
    c, L = _L()                                                                   # Dex pair exists, but no tx / no chain pool
    ev = EV()
    asyncio.run(L.on_buy(ev))
    assert len(c.gmgn.calls) == 1
    i = c.gmgn.calls[0]["info"]
    assert i["pxSrc"] == "jupiter" and i["dexPx"] is None and i["sigPx"] is None
    assert abs(i["hisPx"] - ev["sol"] / 1e9 / (ev["tok"] / 10 ** ev["dec"]) * 64) < 1e-12
    c2, L2 = _L(pairs=[])                                                         # no Dex either: still goes through, guard is Jupiter in pre_submit
    asyncio.run(L2.on_buy(EV()))
    assert len(c2.gmgn.calls) == 1 and c2.gmgn.calls[0]["info"]["pxSrc"] == "jupiter" and c2.gmgn.calls[0]["info"]["dexPx"] is None


def test_on_buy_skips_when_there_is_no_wallet_buy_price():
    c, L = _L()
    ev = EV(tok=0)
    ev["tok"] = 0
    asyncio.run(L.on_buy(ev))
    assert not c.gmgn.calls
    assert "no wallet buy price (cannot check the price guard)" in c.db.one("SELECT reason FROM strat_cpy_signals")["reason"]


def test_pre_submit_rereads_the_pool_on_chain_for_the_five_percent_guard():
    cur, t = _curve_tx()
    c, L = _L()
    c.gmgn._sol = (time.time(), 64.0)
    spec = asyncio.run(cpp.read(RpcNet({cur: _acc(_curve_data())}), t, CM, 6, W, 64.0))["spec"]
    L.specs[CM] = spec
    his = 40 / 7e8 * 64
    c.net.rpc = RpcNet({cur: _acc(_curve_data(vsr=int(40e9 * 1.04)))}).rpc         # pool now +4% over his price: ok
    i = {"hisPx": his, "preBuyPx": 99.0}                                           # stale pre-read is replaced by the fresh chain one
    assert asyncio.run(L.pre_submit(CM, i)) is None and i["pxSrc"] == "chain-fresh" and abs(i["aboveHisPct"] - 4.0) < 0.01
    c.net.rpc = RpcNet({cur: _acc(_curve_data(vsr=int(40e9 * 1.07)))}).rpc         # +7%: skipped
    assert "above the wallet's own buy price" in asyncio.run(L.pre_submit(CM, {"hisPx": his}))


def test_copy_skips_the_dex_pool_gate():
    class T:
        _f_kind = "cpy"
    assert asyncio.run(gt.GmgnTrader._dex_pool_gate(T(), CM, "x", 0.001, mode="LIVE", pair=None, fast=True)) is None


# ---------------------------------------------------------------- DECISION 179: trade-log his_px; Jupiter when the pool isn't SOL
def test_curve_his_px_uses_the_trade_log_not_the_lamport_delta():
    cur, t = _curve_tx(logs=[_trade_log(CM, 6 * 10 ** 8, 10 ** 13)], curve_dsol=9 * 10 ** 8)  # lamports disagree on purpose
    net = RpcNet({cur: _acc(_curve_data())})
    r = asyncio.run(cpp.read(net, t, CM, 6, W, 64.0))
    assert abs(r["his_px"] - 0.6 / 1e7 * 64) < 1e-15                             # TradeEvent sol/tok, not 0.6*1.00775


def test_curve_his_px_divides_lamports_by_00775_when_the_trade_log_is_missing():
    cur, t = _curve_tx(logs=[], curve_dsol=6 * 10 ** 8)
    net = RpcNet({cur: _acc(_curve_data())})
    r = asyncio.run(cpp.read(net, t, CM, 6, W, 64.0))
    assert abs(r["his_px"] - (0.6 / cpp.CURVE_ACCT_FEE) / 1e7 * 64) < 1e-15
    # exec_price directly, no trade log: same fallback
    spec = {"kind": "pump_curve", "pool": cur}
    assert abs(cpp.exec_price(t, spec, CM, 6, W) - (0.6 / cpp.CURVE_ACCT_FEE) / 1e7) < 1e-18


def test_curve_his_px_ignores_a_trade_log_for_the_wrong_mint():
    other = "FQUhv6wmd4CMkuoXD4DZAJe56awu1bhcKX2KPd6Ypump"
    cur, t = _curve_tx(logs=[_trade_log(other, 1 * 10 ** 9, 10 ** 13)], curve_dsol=6 * 10 ** 8)
    spec = {"kind": "pump_curve", "pool": cur}
    assert abs(cpp.exec_price(t, spec, CM, 6, W) - (0.6 / cpp.CURVE_ACCT_FEE) / 1e7) < 1e-18


def _jup(monkeypatch, out=None, error=None, calls=None):
    import jupiter
    calls = calls if calls is not None else []

    async def q(input_mint, output_mint, amount, slippage_bps=2500):
        calls.append({"in": input_mint, "out": output_mint, "amount": int(amount)})
        if error:
            return {"ok": False, "no_route": True, "error": error}
        return {"ok": True, "out": int(out), "impact_pct": 1.0, "route": "Pump.fun"}
    monkeypatch.setattr(jupiter, "quote", q)
    return calls


def test_pre_submit_uses_a_jupiter_ticket_quote_when_there_is_no_chain_pool(monkeypatch):
    c, L = _L()
    # $3 ticket at $64/SOL, 6 decimals: 3/64 SOL = 46_875_000 lamports; 1e9 tokens → px = 3 / 1000 = 0.003 USD
    calls = _jup(monkeypatch, out=1_000 * 10 ** 6)
    i = {"hisPx": 0.0030, "ticketUsd": 3.0, "hisDec": 6}
    assert asyncio.run(L.pre_submit(M, i)) is None
    assert i["pxSrc"] == "jupiter" and abs(i["preBuyPx"] - 0.003) < 1e-15 and abs(i["aboveHisPct"] - 0.0) < 0.01
    assert i["jupRoute"] == "Pump.fun"
    assert calls and calls[0]["in"] == "So11111111111111111111111111111111111111112" and calls[0]["out"] == M
    assert calls[0]["amount"] == int(round(3.0 / 64.0 * 1e9))
    i2 = {"hisPx": 0.0030, "ticketUsd": 3.0, "hisDec": 6}
    _jup(monkeypatch, out=int(1_000 * 10 ** 6 / 1.10))                         # our fill 10% above his: skipped
    why = asyncio.run(L.pre_submit(M, i2))
    assert why and "10.0% above the wallet's own buy price" in why and i2["pxSrc"] == "jupiter"


def test_pre_submit_skips_when_jupiter_is_unavailable(monkeypatch):
    c, L = _L()
    _jup(monkeypatch, error="COULD_NOT_FIND_ANY_ROUTE")
    i = {"hisPx": 0.0030, "ticketUsd": 3.0, "hisDec": 6, "dexPx": 0.0025}       # Dex price must not be used
    why = asyncio.run(L.pre_submit(M, i))
    assert why == "no Jupiter quote (cannot check the price guard): skipped"
    assert i.get("pxSrc") != "dex" and "preBuyPx" not in i


def test_pre_submit_ignores_dexPx_and_does_not_hit_jupiter_when_preBuyPx_is_set(monkeypatch):
    c, L = _L()
    calls = _jup(monkeypatch, out=1)
    i = {"hisPx": 1.0, "preBuyPx": 1.04, "dexPx": 9.0}
    assert asyncio.run(L.pre_submit(M, i)) is None and i["aboveHisPct"] == 4.0
    assert calls == []                                                         # no network: caller already gave preBuyPx
    i2 = {"hisPx": 1.0, "dexPx": 1.20}                                         # dex only: no preBuyPx, Jupiter required
    _jup(monkeypatch, error="no route")
    why = asyncio.run(L.pre_submit(M, i2))
    assert "no Jupiter quote" in why


def test_jup_exec_and_target_exit_run_together(monkeypatch):
    """Jupiter and the target-exited balance read start together: if they were sequential the balance
    read would wait forever for Jupiter to have started."""
    import chain, jupiter
    started = []

    async def tb(net, wallet, mint):
        started.append("bal")
        while "jup" not in started:
            await asyncio.sleep(0)
        return 1000

    async def q(input_mint, output_mint, amount, slippage_bps=2500):
        started.append("jup")
        while "bal" not in started:
            await asyncio.sleep(0)
        return {"ok": True, "out": 1_000 * 10 ** 6, "impact_pct": 0.0, "route": "Pump.fun"}

    monkeypatch.setattr(chain, "token_balance", tb)
    monkeypatch.setattr(jupiter, "quote", q)
    c, L = _L()
    i = {"hisPx": 0.003, "ticketUsd": 3.0, "hisDec": 6, "hisPostTok": 1000}
    assert asyncio.run(asyncio.wait_for(L.pre_submit(M, i), 2)) is None and i["pxSrc"] == "jupiter"
    assert "bal" in started and "jup" in started


# ---------------------------------------------------------------- DECISION 178 (owner t993u): second copied wallet
W2 = "6WoMtMsBNppeSo9xBz6k7XiETEmyyLoPMF5sZDr36ruJ"


def _L2(**kw):
    c, L1 = _L(**kw)
    L2 = cq.CopyQ(c, log_files=False, slot=2)
    L2.sent = []

    async def push(text, mint=None):
        L2.sent.append(text)
    L2.push = push
    return c, L1, L2


def test_wallet2_settings_default_off_protected_hotload():
    by = config.BY_KEY
    assert by["cpy.wallet2"].default == W2 and by["cpy.wallet2_on"].default is False
    assert "cpy.wallet2" in config.PROTECTED and "cpy.wallet2_on" in config.PROTECTED and "cpy.wallet2_on" in config.HOTLOAD_PROTECTED
    assert by["cpy.max_open"].default == 5 and by["cpy.max_loss_usd"].default == 25.0 and by["cpy.max_total_loss_usd"].default == 25.0   # caps unchanged
    c, _ = make_ctx(**LIVE)
    with pytest.raises(config.SettingError):
        c.s.set("cpy.wallet2_on", "true")                                     # money setting: owner command only
    L2 = cq.CopyQ(c, log_files=False, slot=2)
    assert L2.wallet() == W2 and L2.label() == "Copy 6WoM" and L2.name == "copy_w2" and not L2.active()
    L1 = cq.CopyQ(c, log_files=False)
    assert L1.wallet() == W and L1.label() == "Copy A7NPQ" and L1.active() and L1.state_key != L2.state_key


def test_wallet2_off_means_no_order_and_on_buys_with_its_own_label():
    c, L1, L2 = _L2()
    asyncio.run(L2.on_buy(EV()))                                              # shipped OFF: skipped, never ordered
    assert c.gmgn.calls == []
    r = c.db.one("SELECT action, reason FROM strat_cpy_signals")
    assert r["action"] == "passed" and r["reason"].startswith("[6WoM] ") and "off or not LIVE" in r["reason"]
    c, L1, L2 = _L2(**{"cpy.wallet2_on": True})
    asyncio.run(L2.on_buy(EV()))
    assert len(c.gmgn.calls) == 1 and c.gmgn.calls[0]["inst"] == "cpy"
    i = c.gmgn.calls[0]["info"]
    assert i["walletSlot"] == 2 and i["walletLabel"] == "Copy 6WoM" and i["ticketUsd"] == 3.0
    t = c.db.one("SELECT * FROM cpy_timing WHERE action='bought'")
    assert t["wallet"] == "Copy 6WoM"
    asyncio.run(L1.on_buy(EV(mint="Other" + "2" * 39)))                         # wallet 1 unchanged
    assert c.gmgn.calls[1]["info"]["walletSlot"] == 1 and c.gmgn.calls[1]["info"]["walletLabel"] == "Copy A7NPQ"


def test_wallet2_target_exit_check_reads_its_own_wallet(monkeypatch):
    import chain
    seen = {}

    async def bal(net, wallet, mint):
        seen["w"] = wallet
        return 0.0
    monkeypatch.setattr(chain, "token_balance", bal)
    c, L1, L2 = _L2(**{"cpy.wallet2_on": True})
    why = asyncio.run(L2.pre_submit(M, {"hisPostTok": 1000.0, "hisPx": 1.0, "preBuyPx": 1.0}))
    assert why and why.startswith("target exited") and seen["w"] == W2
    why = asyncio.run(L2.pre_submit(M + "x", {"hisPx": 1.0, "preBuyPx": 1.2}))     # the same shared 5% guard
    assert why and "20.0% above" in why and float(c.s["cpy.max_above_his_pct"]) == 5.0


def _open(c, mint, slot, label, **kw):
    info = json.dumps({"src": "copy_a7nq", "walletSlot": slot, "walletLabel": label})
    c.db.x("INSERT INTO gmgn_orders(ts,night,mode,mint,name,status,a_kind,last_price,entry_price,size_usd,f_info,sol_usd,lamports) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
           (time.time(), c.night, "LIVE", mint, "x", "open", "cpy", 1.0, 1.0, 3.0, info, 64.0, 47_000_000))


def _mint(c, oid):
    return c.db.one("SELECT mint FROM gmgn_orders WHERE id=?", (oid,))["mint"]


def test_each_wallets_sells_only_exit_its_own_coins():
    c, L1, L2 = _L2(**{"cpy.wallet2_on": True})
    M1, M2 = M, "MintCpy2222222222222222222222222222222222pump"
    _open(c, M1, 1, "Copy A7NPQ")
    _open(c, M2, 2, "Copy 6WoM")
    L1.firsts.add(M1)
    L2.firsts.add(M2)
    assert L1.open_row(M1)["mint"] == M1 and L1.open_row(M2) is None
    assert L2.open_row(M2)["mint"] == M2 and L2.open_row(M1) is None
    base = c.gmgn.desk_sell

    async def sell(o, reason, price, peak, now):
        await base(o, reason, price, peak, now)
        c.db.x("UPDATE gmgn_orders SET status='exiting', sell_order_id='s1' WHERE id=?", (o["id"],))
    c.gmgn.desk_sell = sell

    async def run(L, mint):
        await L.on_sell(EV(mint=mint, side="sell", frac=0.5))
    asyncio.run(asyncio.wait_for(run(L1, M2), 10))                             # wallet A7NPQ sells a coin only 6WoM bought: nothing
    asyncio.run(asyncio.wait_for(run(L2, M1), 10))
    assert c.gmgn.sells == []
    asyncio.run(asyncio.wait_for(run(L2, M2), 10))
    assert len(c.gmgn.sells) == 1 and _mint(c, c.gmgn.sells[0][0]) == M2 and c.gmgn.sells[0][1] == "cpy mirror"
    asyncio.run(asyncio.wait_for(run(L1, M1), 10))
    assert len(c.gmgn.sells) == 2 and _mint(c, c.gmgn.sells[1][0]) == M1


def test_caps_are_shared_across_both_wallets():
    c, _ = make_ctx(**LIVE)
    for i in range(3):
        _open(c, f"A{i}" + "1" * 38, 1, "Copy A7NPQ")
    for i in range(2):
        _open(c, f"B{i}" + "2" * 38, 2, "Copy 6WoM")
    with pytest.raises(gt.CapError) as e:
        gt.check_caps(c.s, c.db, c.night, "LIVE", 3.0, 47_000_000, 64.0, 50 * 10**9, strategy="CPY")
    assert "5/5" in str(e.value)                                              # one max_open 5 for both wallets
    c2, _ = make_ctx(**LIVE)
    _closed(c2, -40.0, kind="cpy")
    _closed(c2, -35.0, kind="cpy")                                             # losses from either wallet add to the same $75 / $100 caps
    assert _f.cpy_total(c2) == -75.0


def test_wallet_labels_in_pushes_rows_and_scorecard():
    assert nl.who("strat_cpy", "Copy 6WoM: bought Foo · $3.00 · LIVE") == "Copy 6WoM"
    assert nl.who("strat_cpy", "Copy A7NPQ: bought Foo") == "Copy A7NPQ" and nl.is_labelled("Copy 6WoM: sold Foo")
    t, k = gt.f_label("GMGN · Bought Foo · $3.00 · 1 open", "gmgn", "cpy", "Copy 6WoM")
    assert t.startswith("Copy 6WoM: bought Foo") and k == "strat_cpy"
    assert cq.fmt_push("skipped", "Foo", "x", "Copy 6WoM").startswith("Copy 6WoM: skipped Foo\n")
    row = {"a_kind": "cpy", "f_info": json.dumps({"walletLabel": "Copy 6WoM"})}
    assert _f.row_label(row) == "Copy 6WoM" and gt.f_row_label(row) == "Copy 6WoM" and gt.f_row_label({"a_kind": "cpy"}) == "Copy A7NPQ"
    assert gt.f_row_label({"a_kind": "yc"}) == "Young Coin"
    tok = _f.CPY_WALLET_LABEL.set("Copy 6WoM")
    try:
        assert _f.label_of(_f.CPY) == "Copy 6WoM" and _f.label_of(_f.YC) == "Young Coin"
    finally:
        _f.CPY_WALLET_LABEL.reset(tok)
    assert _f.label_of(_f.CPY) == "Copy A7NPQ" and _f.label_of(_f.CPY, {"walletLabel": "Copy 6WoM"}) == "Copy 6WoM"
    c, _ = make_ctx(**LIVE)
    _open(c, M, 2, "Copy 6WoM")
    d = cq.scorecard(c)
    assert d["title"] == "Copy A7NPQ" and [w["label"] for w in d["wallets"]] == ["Copy A7NPQ", "Copy 6WoM"] and d["wallets"][1]["on"] is False
    assert d["open"] and d["open"][0]["walletLabel"] == "Copy 6WoM"
    c, _ = make_ctx(**{**LIVE, "cpy.wallet2_on": True})
    assert cq.scorecard(c)["title"] == "Copy A7NPQ + 6WoM"


def test_wallet2_detection_runs_only_while_on():
    c, L1, L2 = _L2()

    async def forever(*a):
        await asyncio.sleep(3600)
    L2.ws_loop = L2.poll_loop = L2.worker = forever
    real = asyncio.sleep

    async def go():
        t = asyncio.ensure_future(L2.loop())
        await real(0.05)
        assert t is not None
        started = bool(getattr(L2, "q", None))
        t.cancel()
        try:
            await t
        except asyncio.CancelledError:
            pass
        return started
    asyncio.run(go())
    assert L2.ws_state in ("init", "off")                                       # OFF: no websocket / poll tasks were started
    c, L1, L2 = _L2(**{"cpy.wallet2_on": True})
    started = []

    async def mark(*a):
        started.append(1)
        await asyncio.sleep(3600)
    L2.ws_loop = L2.poll_loop = L2.worker = mark

    async def go2():
        t = asyncio.ensure_future(L2.loop())
        await asyncio.sleep(0.05)
        t.cancel()
        try:
            await t
        except asyncio.CancelledError:
            pass
    asyncio.run(go2())
    assert len(started) == 3                                                    # ON: websocket + poll + worker for wallet 2
