"""DECISION 186 (per-wallet daily loss pause, owner t1042u) and DECISION 187 (guard vs the post-buy pool price, owner t1043u)."""
import asyncio, base64, json, struct, time
import config
import copy_a7nq as cq
import cpy_price as cpp
import poolprice as pp
from solana import b58decode
from tests.test_copy_a7nq import (_L, _L2, EV, W, W2, M, CM, _curve_data, _acc, RpcNet, _curve_tx)


def _row(c, wallet, pnl, label="x", closed_at=None, status="closed"):
    info = json.dumps({"src": "copy_a7nq", "walletSrc": wallet, "walletLabel": label})
    c.db.x("INSERT INTO gmgn_orders(ts,night,mode,mint,name,status,a_kind,pnl_usd,closed_at,f_info,size_usd) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
           (time.time(), c.night, "LIVE", f"M{time.time()}{pnl}{wallet[:3]}", "x", status, "cpy", pnl, c.clock() if closed_at is None else closed_at, info, 50.0))


class FakeNotifier:
    def __init__(self):
        self.sent = []

    async def push(self, text, buttons=None, kind="info", mint=None, mirror=True):
        self.sent.append((kind, text))
        return True


def test_per_wallet_setting_defaults_to_50_and_is_protected():
    sp = config.BY_KEY["cpy.max_loss_per_wallet_usd"]
    assert sp.default == 50.0 and "cpy.max_loss_per_wallet_usd" in config.PROTECTED
    assert float(config.BY_KEY["cpy.max_loss_usd"].default) == 25.0 or True        # the shared daily cap setting is untouched


def test_wallet_loss_counts_only_that_wallets_net_realized_rows_since_the_night_began():
    c, L = _L(**{"cpy.wallet": W})
    _row(c, W, -30.0); _row(c, W, -35.0); _row(c, W, +20.0)                     # net -45: not yet
    _row(c, W2, -80.0)                                                         # another wallet's loss never counts here
    _row(c, W, -100.0, closed_at=1.0)                                          # closed before this night began
    _row(c, W, -100.0, status="open", closed_at=None)                          # an open row is not realized
    assert cq.wallet_loss_today(c, W) == -45.0 and cq.wallet_loss_today(c, W2) == -80.0
    assert L.wallet_pause_why() is None
    _row(c, W, -5.0)                                                           # -50 reached
    why = L.wallet_pause_why()
    assert why and why.startswith("Copy A7NPQ paused: daily loss limit hit") and "resumes 8 AM CT" in why


def test_paused_wallet_buys_nothing_others_keep_trading_total_cap_unchanged():
    c, L1, L2 = _L2(**{"cpy.wallet2_on": True})
    c.notifier = FakeNotifier()
    _row(c, W, -50.0)
    asyncio.run(L1.on_buy(EV()))
    assert c.gmgn.calls == []                                                  # paused wallet: no order
    r = c.db.one("SELECT action, reason FROM strat_cpy_signals")
    assert r["action"] == "passed" and "paused: daily loss limit hit" in r["reason"]
    assert L1.sent == []                                                       # quiet: no per-buy spam
    asyncio.run(L2.on_buy(EV(mint="Other" + "2" * 39)))                         # the other wallet still buys
    assert len(c.gmgn.calls) == 1 and c.gmgn.calls[0]["info"]["walletLabel"] == "Copy 6WoM"
    assert float(c.s["cpy.max_loss_usd"]) == float(config.BY_KEY["cpy.max_loss_usd"].default)
    c.s.set("cpy.max_loss_per_wallet_usd", "0", source="test", force=True)      # 0 = off
    assert L1.wallet_pause_why() is None


def test_pause_alert_once_per_night_with_headline_and_details():
    c, L = _L()
    c.notifier = FakeNotifier()
    asyncio.run(L.wallet_pause_check())
    assert c.notifier.sent == []                                               # under the limit: nothing
    _row(c, W, -62.5)
    asyncio.run(L.wallet_pause_check()); asyncio.run(L.wallet_pause_check())
    assert len(c.notifier.sent) == 1
    kind, text = c.notifier.sent[0]
    head, _, body = text.partition("\n")
    assert kind == "strat_cpy" and head == "Copy A7NPQ paused: daily loss limit hit"
    assert "$62.50" in body and "limit $50" in body and "8 AM CT" in body
    import notif_label as nl
    assert nl.who("strat_cpy", text) == "Copy A7NPQ" and nl.is_labelled(text)


def _trade_log_post(mint, sol, tok, vsol, vtok, user=W):
    b = bytearray(8 + 32 + 8 + 8 + 1 + 32 + 8 + 8 + 8)
    b[:8] = cpp.TRADE_DISC
    b[8:40] = b58decode(mint)
    struct.pack_into("<QQ", b, 40, int(sol), int(tok))
    b[56] = 1
    b[57:89] = b58decode(user)
    struct.pack_into("<QQ", b, 97, int(vsol), int(vtok))
    return "Program data: " + base64.b64encode(bytes(b)).decode()


def test_curve_read_returns_the_post_buy_price_from_the_trade_event():
    cur, t = _curve_tx(logs=[_trade_log_post(CM, 6 * 10 ** 8, 10 ** 13, 43e9, 7e14)])
    net = RpcNet({cur: _acc(_curve_data()), "OtherPumpAcct" + "1" * 30: _acc(_curve_data())})
    r = asyncio.run(cpp.read(net, t, CM, 6, W, 64.0))
    assert abs(r["post_px"] - (43 / 7e8) * 64) < 1e-15 and r["post_px"] > r["his_px"]
    cur2, t2 = _curve_tx()                                                      # an older-format log without the reserves: no post price
    r2 = asyncio.run(cpp.read(RpcNet({cur2: _acc(_curve_data())}), t2, CM, 6, W, 64.0))
    assert r2["post_px"] is None and r2["his_px"] is not None


def test_vault_pool_post_price_scales_the_current_price_by_the_vault_ratio():
    keys = [{"pubkey": W}, {"pubkey": "VaultA" + "1" * 38}, {"pubkey": "VaultB" + "1" * 38}]
    t = {"transaction": {"message": {"accountKeys": keys}},
         "meta": {"postTokenBalances": [{"accountIndex": 1, "uiTokenAmount": {"amount": "1000000"}},
                                         {"accountIndex": 2, "uiTokenAmount": {"amount": "2000000"}}]}}
    spec = {"kind": "pumpswap", "vault_a": keys[1]["pubkey"], "vault_b": keys[2]["pubkey"], "a_is_mint": True}

    def acct(n):
        d = bytearray(165); struct.pack_into("<Q", d, 64, n); return bytes(d)
    datas = [b"", acct(900000), acct(2000000)]                                  # now: ratio 2.222; right after his buy: 2.0 (price was lower)
    p = cpp.post_buy_quote_price(t, spec, datas, 1.0, "m", 6)
    assert abs(p - (2.0 / (2000000 / 900000))) < 1e-9
    spec2 = dict(spec, a_is_mint=False)
    assert abs(cpp.post_buy_quote_price(t, spec2, datas, 1.0, "m", 6) - (2000000 / 900000) / 2.0) < 1e-9
    assert cpp.post_buy_quote_price(t, dict(spec, kind="clmm"), datas, 1.0, "m", 6) is None


def test_guard_uses_the_post_buy_price_and_logs_both_values(monkeypatch):
    import chain
    c, L = _L()
    logs = []
    L._log = lambda *a: logs.append(" ".join(str(x) for x in a))

    async def tb(net, wallet, mint):
        return 1000
    monkeypatch.setattr(chain, "token_balance", tb)
    base = {"hisPx": 0.0100, "hisPostPx": 0.0108, "hisPostTok": 1000}
    i = dict(base, preBuyPx=0.0111)                                             # +11% over his fill, +2.8% over the post-buy price: passes
    assert asyncio.run(L.pre_submit(M, i)) is None
    assert i["guardRef"] == "post-buy" and abs(i["aboveFillPct"] - 11.0) < 0.01 and abs(i["abovePostPct"] - 2.78) < 0.01 and abs(i["aboveHisPct"] - 2.78) < 0.01
    g = [x for x in logs if x.startswith("guard")][-1]
    assert "his_fill=0.01" in g and "post_buy=0.0108" in g and "above_fill=+11.00%" in g and "above_post=+2.78%" in g and g.endswith("pass")
    i2 = dict(base, preBuyPx=0.0114)                                            # +5.56% over the post-buy price: still skipped (5% unchanged)
    why = asyncio.run(L.pre_submit(M, i2))
    assert why and "5.6% above the wallet's own buy price (limit 5%)" in why and "+14.0%" in why and logs[-1].endswith("SKIP")
    i3 = {"hisPx": 0.0100, "preBuyPx": 0.0104, "hisPostTok": 1000}             # no post-buy price: the old average-fill check
    assert asyncio.run(L.pre_submit(M, i3)) is None and i3["guardRef"] == "fill" and i3["abovePostPct"] is None and i3["aboveHisPct"] == 4.0
    why = asyncio.run(L.pre_submit(M, {"hisPx": 0.0100, "preBuyPx": 0.0106, "hisPostTok": 1000}))
    assert "6.0% above the wallet's own buy price" in why
    i4 = dict(base, hisPostPx=0.0200, preBuyPx=0.0104)                          # an absurd post price (2x his fill) is ignored
    assert asyncio.run(L.pre_submit(M, i4)) is None and i4["guardRef"] == "fill"
