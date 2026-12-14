"""DECISION 214: the other four TikTok strategies on paper (on-chain, news, scalping, utility) + the 8 AM CT scorecard for the PWA tab."""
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
    assert b.signal("scalp", M, "Foo", "dip", delay=3.0, variants=["scalp15", "scalp20", "scalp30"]) == 3
    assert b.signal("scalp", M, "Foo", "dip", variants=["scalp15"]) == 0                       # same coin inside the hour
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
    b.signal("news", M, "Foo", "kw", delay=20.0)
    clock["t"] = T0 + 700
    b.apply({}, clock["t"])
    assert b.con.execute("SELECT status FROM positions").fetchone()[0] == "no_entry"
    b2, c2 = make(tmp_path)
    b2.con.execute("DELETE FROM positions")
    b2.pending.clear(); b2.open.clear()
    b2.signal("utility", M, "Foo", "cto", delay=3.0)
    c2["t"] = T0 + 5
    b2.apply({M: q(1.0)}, c2["t"])
    c2["t"] = T0 + 5 + tt.STUCK_NOPRICE_S + 1
    b2.apply({}, c2["t"])
    r = dict(b2.con.execute("SELECT * FROM positions").fetchone())
    assert r["status"] == "stuck" and r["pnl_usd"] < 0 and r["exit_reason"] == "no_price"


def test_hourly_cap(tmp_path):
    b, clock = make(tmp_path)
    assert [b.allow("news", 6) for _ in range(8)] == [True] * 6 + [False] * 2
    clock["t"] += 3601
    assert b.allow("news", 6)


def test_scorecard_daily_reset_at_8am_ct_and_all_time(tmp_path):
    assert tt.day_start(datetime(2026, 12, 14, 7, 59, tzinfo=CT).timestamp()) == datetime(2026, 12, 13, 8, 0, tzinfo=CT).timestamp()
    assert tt.day_start(datetime(2026, 12, 14, 8, 1, tzinfo=CT).timestamp()) == datetime(2026, 12, 14, 8, 0, tzinfo=CT).timestamp()
    path = str(tmp_path / "t.db")
    con = tt.open_db(path)
    old, new = datetime(2026, 12, 13, 20, 0, tzinfo=CT).timestamp(), datetime(2026, 12, 14, 9, 0, tzinfo=CT).timestamp()
    for strat, ts, pnl, st in (("news", old, -5.0, "closed"), ("news", new, 3.0, "closed"), ("utility", new, -2.0, "stuck")):
        con.execute("INSERT INTO positions(strat,variant,mint,name,status,entry_ts,exit_ts,pnl_usd,last_pnl) VALUES(?,?,?,?,?,?,?,?,?)", (strat, strat, "m", "N", st, ts - 60, ts, pnl, pnl))
    con.execute("INSERT INTO positions(strat,variant,mint,name,status,entry_ts,last_pnl) VALUES('scalp','scalp15','m','N','open',?,?)", (new, -1.5))
    dev = sqlite3.connect(str(tmp_path / "d.db"))
    dev.execute("CREATE TABLE trades(mint TEXT, cohort TEXT, status TEXT, entry_ts REAL, exit_ts REAL, exit_reason TEXT, pnl_usd REAL, last_pnl REAL)")
    dev.execute("INSERT INTO trades VALUES('devmint111','dev','closed',?,?,'trail',4.0,4.0)", (new - 100, new))
    dev.execute("INSERT INTO trades VALUES('skipped11','skip_sample','closed',?,?,'stop',-9.0,-9.0)", (new - 100, new))
    dev.commit(); dev.close()
    d = tt.scorecard(datetime(2026, 12, 14, 15, 0, tzinfo=CT).timestamp(), path, str(tmp_path / "d.db"))
    by = {s["key"]: s for s in d["strats"]}
    assert [s["key"] for s in d["strats"]] == ["dev", "onchain", "news", "scalp", "utility"]
    assert by["news"]["today"]["netUsd"] == 3.0 and by["news"]["all"]["netUsd"] == -2.0 and by["news"]["all"]["trades"] == 2
    assert by["utility"]["today"]["stuck"] == 1 and by["scalp"]["open"] == 1 and by["scalp"]["openMtmUsd"] == -1.5
    assert by["dev"]["all"]["netUsd"] == 4.0                                                   # skip_sample trades are not counted
    assert d["allTime"] == 0.0 and "ALL-TIME" in tt.format_summary(d)
    d2 = tt.scorecard(datetime(2026, 12, 15, 9, 0, tzinfo=CT).timestamp(), path, str(tmp_path / "d.db"))
    assert d2["today"] == 0.0 and d2["allTime"] == d["allTime"]                                # a new 8 AM day starts at $0, the total stays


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
