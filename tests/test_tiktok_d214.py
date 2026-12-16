"""DECISION 214: the other four TikTok strategies on paper (on-chain, news, scalping, utility) + the 8 AM CT scorecard for the PWA tab.
DECISION 215: only On-chain stays; News / Scalping / Utility signals are refused, and the scorecard shows On-chain gross + net."""
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo
import tiktok_paper as tt

CT = ZoneInfo("America/Chicago")
T0 = datetime(2026, 12, 14, 12, 0, tzinfo=CT).timestamp()
M = "Mint111111111111111111111111111111111111pump"


def q(px, liq=50_000.0, m5s=0, m5b=0):
    return {px and M: None} and {"px": px, "liq": liq, "mc": 1e6, "name": "Foo", "sym": "FOO", "m5s": m5s, "m5b": m5b, "created": None}


def make(tmp_path, t=T0):
    clock = {"t": t}
    return tt.Book(tt.open_db(str(tmp_path / "t.db")), None, now=lambda: clock["t"]), clock


def test_fill_model_flat_price_loses_fees_and_impact():
    eff, toks = tt.fill_entry(1.0, 25.0, 50_000.0)
    assert eff > 1.0 and toks * eff < 25.0                         # impact + 1% fee
    flat = tt.net_pnl(toks, 1.0, 50_000.0, 25.0)
    assert -1.5 < flat < -0.5                                      # ~ -2% fees, -0.1% impact, -$0.28 tx
    assert tt.net_pnl(toks, 1.3, 50_000.0, 25.0) > 5               # +30% is a real win
    assert tt.impact(25.0, 1_000.0) > tt.impact(25.0, 100_000.0)


def test_exit_profiles():
    sc = tt.PROFILES["scalp15"]
    assert tt.exit_reason(sc, 1.0, 1.0, False, 1.16, 100) == "tp"
    assert tt.exit_reason(sc, 1.0, 1.0, False, 0.89, 100) == "stop"
    assert tt.exit_reason(sc, 1.0, 1.0, False, 1.0, 3601) == "max_hold"
    assert tt.exit_reason(tt.PROFILES["scalp30"], 1.0, 1.0, False, 1.2, 10) is None
    nw = tt.PROFILES["news"]
    assert tt.exit_reason(nw, 1.0, 1.5, True, 1.34, 100) == "trail"        # 10% off the 1.5 peak
    assert tt.exit_reason(nw, 1.0, 1.5, True, 1.4, 100) is None
    assert tt.exit_reason(nw, 1.0, 1.0, False, 1.5, 100) is None           # arming read never sells
    assert tt.exit_reason(nw, 1.0, 1.0, False, 0.64, 100) == "stop"
    assert tt.PROFILES["onchain"]["stop"] == 40 and tt.PROFILES["utility"]["trail"] == 15


def test_news_keywords_and_match():
    kw = tt.keywords_from(["Zcash surges as Gigachad meme trends", "Bitcoin falls", "BONK rallies"])
    assert "gigachad" in kw and "bitcoin" not in kw and "bonk" in kw
    assert tt.news_match("Gigachad Coin", "GIGA", kw) == ["gigachad"]
    assert tt.news_match("Random Thing", "RND", kw) == []


def test_dip_signal_needs_the_whole_pattern():
    hist = [(T0 + i * 30, 1.0 if i < 10 else 1.0 - (i - 10) * 0.02) for i in range(0, 50)]   # high then slide
    hist = [(t, p) for t, p in hist]
    now = T0 + 50 * 30
    lo = min(p for _, p in hist)
    bounce = lo * 1.03
    flat_hist = hist + [(T0 + 50 * 30 - 60, lo * 1.02)]
    assert tt.dip_signal(hist[:5], now, 1.0, 80) is None                                    # too little history
    s = tt.dip_signal(flat_hist, now, bounce, 80)
    assert s is None or 20 <= s["drop"] <= 30                                              # shape depends on the slide; never outside 20-30
    steady = [(T0 + i * 30, 1.0) for i in range(60)]
    assert tt.dip_signal(steady, T0 + 1800, 1.0, 90) is None                                 # no drop
    drop = [(T0 + i * 30, 1.0) for i in range(20)] + [(T0 + 600 + i * 30, 0.75) for i in range(10)] + [(T0 + 900 + i * 30, 0.76) for i in range(6)]
    now2 = T0 + 900 + 6 * 30 + 10
    assert tt.dip_signal(drop, now2, 0.76, 70)["drop"] == 25.0
    assert tt.dip_signal(drop, now2, 0.76, 30) is None                                       # selling was not heavy
    assert tt.dip_signal(drop, now2, 0.76, 70, last_signal=now2 - 100) is None               # cooldown


def test_signal_entry_tp_and_dedupe(tmp_path):
    b, clock = make(tmp_path)
    tt.ACTIVE = ("onchain", "scalp")                                                          # exercise the shared exit engine
    try:
        assert b.signal("scalp", M, "Foo", "dip", delay=3.0, variants=["scalp15", "scalp20", "scalp30"]) == 3
        assert b.signal("scalp", M, "Foo", "dip", variants=["scalp15"]) == 0                   # same coin inside the hour
    finally:
        tt.ACTIVE = ("onchain",)
    clock["t"] = T0 + 5
    b.apply({M: q(1.0)}, clock["t"])
    assert len(b.open) == 3 and not b.pending                                                 # one entry, three exit books
    clock["t"] = T0 + 40
    b.apply({M: q(1.18)}, clock["t"])
    closed = {r["variant"]: r for r in map(dict, b.con.execute("SELECT * FROM positions WHERE status='closed'"))}
    assert set(closed) == {"scalp15"} and closed["scalp15"]["exit_reason"] == "tp" and closed["scalp15"]["pnl_usd"] > 0
    clock["t"] = T0 + 80
    b.apply({M: q(0.85)}, clock["t"])
    assert {r["exit_reason"] for r in map(dict, b.con.execute("SELECT * FROM positions WHERE status='closed'"))} == {"tp", "stop"}
    assert not b.open


def test_pending_gives_up_and_dead_price_is_stuck(tmp_path):
    b, clock = make(tmp_path)
    b.con.execute("INSERT INTO positions(strat,variant,mint,name,signal_ts,ready_ts,status) VALUES('onchain','onchain',?, 'Foo', ?, ?, 'pending')",
                  (M, T0, T0 + 4.0))
    b.pending[1] = {"id": 1, "strat": "onchain", "variant": "onchain", "mint": M, "ready": T0 + 4.0, "signal": T0}
    clock["t"] = T0 + 700
    b.apply({}, clock["t"])
    assert b.con.execute("SELECT status FROM positions").fetchone()[0] == "no_entry"
    b2, c2 = make(tmp_path)
    b2.con.execute("DELETE FROM positions")
    b2.pending.clear(); b2.open.clear()
    b2.signal("onchain", M, "Foo", "udH4 bought", delay=3.0)
    c2["t"] = T0 + 5
    b2.apply({M: q(1.0)}, c2["t"])
    c2["t"] = T0 + 5 + tt.STUCK_NOPRICE_S + 1
    b2.apply({}, c2["t"])
    r = dict(b2.con.execute("SELECT * FROM positions").fetchone())
    assert r["status"] == "stuck" and r["pnl_usd"] < 0 and r["exit_reason"] == "no_price"


def test_hourly_cap(tmp_path):
    b, clock = make(tmp_path)
    assert [b.allow("onchain", 6) for _ in range(8)] == [True] * 6 + [False] * 2
    clock["t"] += 3601
    assert b.allow("news", 6)


def test_scorecard_daily_reset_at_8am_ct_and_all_time(tmp_path):
    assert tt.day_start(datetime(2026, 12, 14, 7, 59, tzinfo=CT).timestamp()) == datetime(2026, 12, 13, 8, 0, tzinfo=CT).timestamp()
    assert tt.day_start(datetime(2026, 12, 14, 8, 1, tzinfo=CT).timestamp()) == datetime(2026, 12, 14, 8, 0, tzinfo=CT).timestamp()
    path = str(tmp_path / "t.db")
    con = tt.open_db(path)
    old, new = datetime(2026, 12, 13, 20, 0, tzinfo=CT).timestamp(), datetime(2026, 12, 14, 9, 0, tzinfo=CT).timestamp()
    ins = "INSERT INTO positions(strat,variant,mint,name,note,status,entry_ts,exit_ts,px0,exit_px,last_px,liq0,last_liq,ticket_usd) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
    con.execute(ins, ("onchain", "onchain", "m1", "A", "udH4 bought", "closed", old - 60, old, 1.0, 0.8, 0.8, 20000, 20000, 25.0))      # yesterday
    con.execute(ins, ("onchain", "onchain", "m2", "B", "udH4 bought", "closed", new - 60, new, 1.0, 1.3, 1.3, 20000, 20000, 25.0))      # today, +30%
    con.execute(ins, ("onchain", "onchain", "m3", "C", "udH4 bought", "open", new - 60, None, 1.0, None, 1.02, 20000, 20000, 25.0))    # open, +2% gross
    con.execute(ins, ("news", "news", "m4", "D", "kw", "closed", new - 60, new, 1.0, 2.0, 2.0, 20000, 20000, 25.0))                  # removed strategy
    d = tt.scorecard(datetime(2026, 12, 14, 15, 0, tzinfo=CT).timestamp(), path)
    assert [s["key"] for s in d["strats"]] == ["onchain"] and d["d215"] is True
    s = d["strats"][0]
    assert s["today"]["trades"] == 1 and s["today"]["grossUsd"] == 7.5 and 0 < s["today"]["netUsd"] < 7.5
    assert s["all"]["trades"] == 2 and s["all"]["grossUsd"] == 2.5 and s["all"]["netUsd"] < s["all"]["grossUsd"]
    assert s["open"] == 1 and s["openGrossUsd"] == 0.5 and s["openNetUsd"] < 0                  # +2% gross is a loss after costs
    assert d["allTime"] == s["all"]["netUsd"] and "all-time net" in tt.format_summary(d)
    d2 = tt.scorecard(datetime(2026, 12, 15, 9, 0, tzinfo=CT).timestamp(), path)
    assert d2["today"] == 0.0 and d2["allTime"] == d["allTime"]                                # a new 8 AM day starts at $0, the total stays


def test_d215_removed_strategies_do_not_signal_and_costs_are_realistic(tmp_path):
    b, clock = make(tmp_path)
    for strat in ("news", "scalp", "utility"):
        assert b.signal(strat, M, "Foo", "x") == 0
    assert b.con.execute("SELECT count(*) FROM positions").fetchone()[0] == 0
    assert b.signal("onchain", M, "Foo", "udH4 bought") == 1
    g = tt.gross_pnl(25.0, 1.0, 1.1)
    n = tt.realistic_net(25.0, 1.0, 20000.0, 1.1, 20000.0)
    _, toks = tt.fill_entry(1.0, 25.0, 20000.0)
    d214 = tt.net_pnl(toks, 1.1, 20000.0, 25.0)
    assert abs(g - 2.5) < 1e-9 and n < d214 < g                                                # D215 net is stricter than the D214 model
    assert 0.7 < d214 - n < 1.2                                                                # ~1.8% per side on ~$25
    src = open(tt.__file__).read()
    assert "news_loop(bk), utility_loop(bk), scalp_loop(bk)" not in src


def test_module_is_paper_only_and_free():
    src = open(tt.__file__).read()
    for bad in ("secrets_store", "import gmgn", "Keypair", "sendTransaction", "HELIUS_API", "helius-rpc", "notifier"):
        assert bad not in src


def test_pumpfun_pairs_have_no_liquidity_field_so_it_comes_from_the_curve():
    pair = {"dexId": "pumpfun", "priceUsd": "0.000002", "priceNative": "0.00000001", "liquidity": None}   # 1e9 tokens -> 10 SOL mc... tiny curve
    liq = tt.curve_liq(pair)
    assert liq > 0 and tt.curve_liq({"dexId": "raydium", "liquidity": {"usd": 50000}, "priceUsd": "1"}) == 50000
    assert tt.curve_liq({"dexId": "raydium", "priceUsd": "1"}) == 0.0
    start = {"dexId": "pumpfun", "priceUsd": str(30 / 1.073e9 * 180), "priceNative": str(30 / 1.073e9)}   # fresh curve at SOL = $180
    assert 10_000 < tt.curve_liq(start) < 12_000                                                         # 2 x 30 SOL x $180
