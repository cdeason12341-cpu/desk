"""DECISION 211: early-coin scanner (alerts only). Pure helpers, the per-coin dedupe, the hourly cap and the paper follow-ups."""
import asyncio
import early_scanner as es

NOW = 1_800_000_000.0
MINT = "Coin1111111111111111111111111111111111pump"


def pair(mint=MINT, **kw):
    p = {"chainId": "solana", "dexId": kw.get("dex", "pumpfun"), "url": "https://dexscreener.com/solana/x",
         "baseToken": {"address": mint, "name": "Foo", "symbol": "FOO"}, "priceUsd": kw.get("price", "0.00005"),
         "marketCap": kw.get("mcap", 50_000), "liquidity": {"usd": kw.get("liq", 20_000)},
         "pairCreatedAt": (NOW - kw.get("age_min", 10) * 60) * 1000,
         "txns": {"m5": {"buys": kw.get("m5b", 80), "sells": kw.get("m5s", 30)}, "h1": {"buys": kw.get("h1b", 300), "sells": kw.get("h1s", 150)}},
         "volume": {"h1": kw.get("vol", 60_000)}}
    if kw.get("social", True):
        p["info"] = {"socials": [{"type": "twitter", "url": "https://x.com/foo"}]}
    return p


def report(**kw):
    return {"creator": "Dev1", "creatorBalance": kw.get("cb", 0), "token": {"supply": 1_000_000, "mintAuthority": kw.get("ma"), "freezeAuthority": None},
            "markets": [{"pubkey": "Curve1111111111111111111111111111111", "liquidityA": "Vault111111111111111111111111111111"}],
            "topHolders": [{"address": "Vault111111111111111111111111111111", "owner": "Curve1111111111111111111111111111111", "pct": 80.0},
                           {"address": "H2", "owner": "O2", "pct": kw.get("top1", 4.0)}, {"address": "H3", "owner": "O3", "pct": 3.0}],
            "risks": kw.get("risks", [{"name": "Single holder ownership", "level": "warn"}])}


def test_metrics_and_prefilters():
    m = es.metrics(pair(), NOW)
    assert round(m["age_min"]) == 10 and m["socials"]["twitter"] == "https://x.com/foo"
    assert es.prefilter("new", m) == []
    assert "no social link" in es.prefilter("new", es.metrics(pair(social=False), NOW))
    assert "age" in es.prefilter("new", es.metrics(pair(age_min=60), NOW))
    assert "m5 buys" in es.prefilter("new", es.metrics(pair(m5b=10), NOW))
    assert "buy/sell" in es.prefilter("new", es.metrics(pair(m5b=80, m5s=70), NOW))
    quiet = es.metrics(pair(m5b=5, vol=2_000), NOW)
    assert "one smart wallet, no traction" in es.prefilter("smart", quiet, 1)
    assert es.prefilter("smart", quiet, 2) == []                       # two smart wallets are enough on their own
    wash = es.metrics(pair(m5b=1193, m5s=1110), NOW)                    # busy but balanced (bots): one wallet is not enough
    assert "one smart wallet, no traction" in es.prefilter("smart", wash, 1)
    assert "older than 6 h" in es.prefilter("smart", es.metrics(pair(age_min=500), NOW), 2)
    assert es.prefilter("grad", es.metrics(pair(dex="pumpswap", mcap=80_000, liq=30_000), NOW)) == []
    assert "liquidity" in es.prefilter("grad", es.metrics(pair(dex="pumpswap", mcap=80_000, liq=5_000), NOW))


def test_rug_eval_ignores_the_curve_and_blocks_bad_coins():
    bad, info = es.rug_eval(report())
    assert bad == [] and info["top1"] == 4.0                          # the bonding curve's 80% is not a holder
    assert any("top holder" in b for b in es.rug_eval(report(top1=30.0))[0])
    assert "mint authority on" in es.rug_eval(report(ma="X"))[0]
    assert any("dev holds" in b for b in es.rug_eval(report(cb=100_000))[0])
    rugger = report(risks=[{"name": "Creator history of rugged tokens", "level": "danger"}])
    bad, info = es.rug_eval(rugger)
    assert info["dev_rug"] and any("Creator history" in b for b in bad)
    assert any("launched 3" in b for b in es.rug_eval(report(), launches_24h=3)[0])
    assert any("insider" in b for b in es.rug_eval({**report(), "graphInsidersDetected": 10})[0])
    assert any("earlier tokens" in b for b in es.rug_eval({**report(), "creatorTokens": [{}] * 6})[0])


def test_smart_buy_extraction():
    w = "Wal1111111111111111111111111111111111111"
    tx = {"meta": {"err": None, "preBalances": [5_000_000_000], "postBalances": [4_000_000_000],
                   "preTokenBalances": [], "postTokenBalances": [{"owner": w, "mint": MINT, "uiTokenAmount": {"uiAmount": 1000.0}}]},
          "transaction": {"message": {"accountKeys": [{"pubkey": w}]}}}
    assert es.smart_buys_from_tx(tx, w) == [MINT]
    sell = {"meta": {**tx["meta"], "preBalances": [4_000_000_000], "postBalances": [5_000_000_000],
                     "preTokenBalances": [{"owner": w, "mint": MINT, "uiTokenAmount": {"uiAmount": 1000.0}}], "postTokenBalances": []},
            "transaction": tx["transaction"]}
    assert es.smart_buys_from_tx(sell, w) == []
    assert es.smart_buys_from_tx({"meta": {**tx["meta"], "err": {"x": 1}}, "transaction": tx["transaction"]}, w) == []


def test_alert_text_has_headline_links_and_details():
    m = es.metrics(pair(), NOW)
    _, ri = es.rug_eval(report())
    t = es.alert_text("new", MINT, m, ri, ["7mZz (copy)"])
    first = t.split("\n")[0]
    assert first == "Desk scanner: new coin Foo passed checks"
    assert "r=savipww" in t and "dexscreener.com" in t and "7mZz (copy)" in t and "age 10 min" in t
    assert "Alert only, no trade" in t
    assert es.headline("smart", "Foo").startswith("Desk scanner: smart wallets bought")


def test_rate_cap_six_per_hour():
    cap = es.RateCap(6)
    assert [cap.allow(NOW + i) for i in range(8)] == [True] * 6 + [False] * 2
    assert cap.allow(NOW + 3601)


class Note:
    def __init__(self):
        self.sent = []

    async def push(self, text, kind="info", mint=None):
        self.sent.append((text, kind, mint))
        return True


def test_one_alert_per_coin_capped_ones_still_paper_logged(tmp_path):
    st = es.Store(str(tmp_path / "s.db"))
    n = Note()
    sc = es.Scanner(st, None, n, now=lambda: NOW)
    sc.cap = es.RateCap(1)
    m = es.metrics(pair(), NOW)
    _, ri = es.rug_eval(report())
    run = asyncio.run
    assert run(sc.alert(NOW, MINT, "new", m, ri, [], "Desk scanner: new coin Foo passed checks")) == 1
    assert run(sc.alert(NOW, MINT, "new", m, ri, [], "again")) is None          # same coin: never twice
    other = "Coin2222222222222222222222222222222222pump"
    assert run(sc.alert(NOW, other, "new", m, ri, [], "Desk scanner: new coin Bar passed checks")) == 0   # over the cap
    assert len(n.sent) == 1 and n.sent[0][1] == "scanner"
    rows = st.rows("SELECT mint, sent FROM alerts ORDER BY id")
    assert [r["sent"] for r in rows] == [1, 0]                               # the capped one is still paper-tracked


def test_follow_ups_fill_in_at_each_horizon(tmp_path):
    st = es.Store(str(tmp_path / "s.db"))
    clock = {"t": NOW}
    sc = es.Scanner(st, None, None, now=lambda: clock["t"])
    st.x("INSERT INTO alerts(ts,mint,name,symbol,trigger,sent,price) VALUES(?,?,?,?,?,?,?)", (NOW, MINT, "Foo", "FOO", "new", 1, 0.00005))

    async def dex(mints):
        return {MINT: pair(price="0.0001")}
    sc.dex = dex
    clock["t"] = NOW + 400
    asyncio.run(sc.follow_once())
    r = st.rows("SELECT * FROM alerts")[0]
    assert r["p5m"] == 0.0001 and r["p15m"] is None and r["done"] == 0
    clock["t"] = NOW + 15_000
    asyncio.run(sc.follow_once())
    r = st.rows("SELECT * FROM alerts")[0]
    assert r["p15m"] == r["p1h"] == r["p4h"] == 0.0001 and r["done"] == 1


def test_feed_schedule_and_dev_launch_count():
    clock = {"t": NOW}
    sc = es.Scanner(None, None, None, now=lambda: clock["t"])
    for i in range(3):
        sc.on_feed({"txType": "create", "mint": f"M{i}", "traderPublicKey": "Dev1", "name": "x"})
    assert sc.launches("Dev1") == 3
    assert sc.due(NOW + 60) == []
    assert sorted(sc.due(NOW + 5 * 60 + 1)) == [("M0", "new"), ("M1", "new"), ("M2", "new")]
    assert sc.due(NOW + 6 * 60) == []                                        # each slot once
    sc.on_feed({"txType": "migrate", "mint": "G1"})
    assert ("G1", "grad") in sc.due(NOW + 3 * 60 + 1)
    clock["t"] = NOW + 40 * 60
    sc.due(NOW + 40 * 60)
    assert "M0" not in sc.creates                                            # memory is bounded
