"""DECISION 213: Dev trading (paper). Dev scoring, skips with reasons, trailing/stop/dead exits, dev-sold exit, same-window D212 comparison."""
import math, sqlite3, struct, time
import sniper_dev as sd
import sniper_wait as W

T0 = 1_800_000_000.0
M, CURVE, DEV = "Coin1111111111111111111111111111111111pump", "Curve11111111111111111111111111111111111111", "Dev1111111111111111111111111111111111111"


def curve(mult=1.0, complete=False):
    vs, vt = 30.0 * math.sqrt(mult), 1_000_000_000.0 / math.sqrt(mult)
    d = bytearray(49)
    struct.pack_into("<Q", d, 8, int(vt * 1e6)); struct.pack_into("<Q", d, 16, int(vs * 1e9)); d[48] = 1 if complete else 0
    return bytes(d)


def make(tmp_path, d212=None):
    con = sd.open_db(str(tmp_path / "d.db"))
    s = sd.SniperDev(con, None, now=lambda: T0, d212=d212)
    s.sol_usd = 100.0
    return con, s


def good_dev(con, creator=DEV):
    con.execute("INSERT OR REPLACE INTO devs VALUES(?,?,?,?,?,?,?,?)", (creator, T0, "good", "ok", 3, 1, 0, T0 + 1e6))


def create(s, mint=M, creator=DEV, init_buy=1_000_000.0, at=T0):
    s.on_create({"txType": "create", "mint": mint, "bondingCurveKey": CURVE, "traderPublicKey": creator, "initialBuy": init_buy,
                 "pool": "pump"}, at)


def row(con, mint=M):
    return dict(con.execute("SELECT * FROM trades WHERE mint=?", (mint,)).fetchone())


def enter(con, s):
    good_dev(con); create(s); s.apply({CURVE: curve(1.0)}, T0 + 1.6)
    assert s.pos[M]["state"] == "open"


def test_pure_helpers():
    assert sd.outcome_good([{"baseToken": {"address": "A"}, "dexId": "pumpswap"}], "A") == (True, "graduated")
    assert sd.outcome_good([{"baseToken": {"address": "A"}, "dexId": "pumpfun", "marketCap": 150_000}], "A")[0]
    assert not sd.outcome_good([{"baseToken": {"address": "A"}, "dexId": "pumpfun", "marketCap": 9_000}], "A")[0]
    assert sd.rug_flag({"risks": [{"name": "Creator history of rugged tokens"}]}) and not sd.rug_flag({"risks": []})
    assert sd.dev_pct(250_000_000) == 25.0


def test_skips_are_logged_with_reasons_and_good_dev_is_bought(tmp_path):
    con, s = make(tmp_path)
    create(s, "N1", "NewDev")                                         # no history
    r = con.execute("SELECT decision, reason FROM launches WHERE mint='N1'").fetchone()
    assert r["decision"] == "skip" and "earlier known launches" in r["reason"]
    good_dev(con, "Rich")
    create(s, "H1", "Rich", init_buy=300_000_000.0)                   # 30% dev buy
    assert "dev holds 30%" in con.execute("SELECT reason FROM launches WHERE mint='H1'").fetchone()[0]
    create(s, M, DEV)
    assert con.execute("SELECT decision FROM launches WHERE mint=?", (M,)).fetchone()[0] == "skip"   # DEV unscored here
    good_dev(con); create(s, "B1", DEV)
    assert con.execute("SELECT decision FROM launches WHERE mint='B1'").fetchone()[0] == "buy" and row(con, "B1")["cohort"] == "dev"


def test_history_comes_from_d212_db_and_unscored_dev_is_queued(tmp_path):
    d = sqlite3.connect(str(tmp_path / "w.db")); d.row_factory = sqlite3.Row
    d.execute("CREATE TABLE trades(mint TEXT, creator TEXT, create_ts REAL)")
    d.executemany("INSERT INTO trades VALUES(?,?,?)", [("E1", DEV, T0 - 500), ("E2", DEV, T0 - 400)])
    con, s = make(tmp_path, d)
    create(s, "N2", DEV)
    assert con.execute("SELECT reason FROM launches WHERE mint='N2'").fetchone()[0] == "dev not scored yet"
    assert DEV in s.queued and s.scoreq.qsize() == 1


def test_trailing_stop_arms_at_20_and_sells_10_off_peak_never_on_arming_read(tmp_path):
    con, s = make(tmp_path); enter(con, s)
    s.apply({CURVE: curve(1.45)}, T0 + 30)                            # +45% spot: arms, no sell on that read
    assert s.pos[M]["state"] == "open" and s.pos[M]["armed"]
    s.apply({CURVE: curve(1.6)}, T0 + 40)                             # new peak
    s.apply({CURVE: curve(1.4)}, T0 + 50)                             # > 10% off the peak: trail decision
    assert s.pos[M]["state"] == "exiting" and s.pos[M]["reason"] == "trail"
    s.apply({CURVE: curve(1.38)}, T0 + 52)                            # filled on the first read >= 1.5 s later
    r = row(con)
    assert r["status"] == "closed" and r["exit_reason"] == "trail" and r["pnl_usd"] > 0 and r["peak_pct"] > 30


def test_stop_at_minus_35_and_max_hold(tmp_path):
    con, s = make(tmp_path); enter(con, s)
    s.apply({CURVE: curve(0.6)}, T0 + 20)
    assert s.pos[M]["reason"] == "stop"
    s.apply({CURVE: curve(0.6)}, T0 + 22)
    assert row(con)["exit_reason"] == "stop" and row(con)["pnl_usd"] < -8


def test_dead_coin_is_stuck_and_counted(tmp_path):
    con, s = make(tmp_path); enter(con, s)
    s.apply({CURVE: curve(0.9)}, T0 + 10)
    s.apply({CURVE: curve(0.9)}, T0 + 10 + sd.DEAD_S + 1)
    r = row(con)
    assert r["status"] == "stuck" and r["exit_reason"] == "dead" and r["pnl_usd"] < 0
    assert sd.stats_of([r])["stuck"] == 1 and sd.stats_of([r])["net_total_usd"] == round(r["pnl_usd"], 2)


def test_dev_sold_exits(tmp_path):
    con, s = make(tmp_path); enter(con, s)
    s.pos[M]["dev_sold"] = True
    s.apply({CURVE: curve(1.05)}, T0 + 30)
    assert s.pos[M]["reason"] == "dev_sold"


def test_skipped_sample_is_traded_with_the_same_exits_and_summary_compares_d212(tmp_path, monkeypatch):
    w = W.open_db(str(tmp_path / "w.db"))
    w.execute("INSERT INTO trades(mint,creator,create_ts,status,entry_ts,pnl_usd,hold_s,last_pnl) VALUES('x','c',?,?,?,?,?,?)", (T0 + 5, "sold", T0 + 6, 3.0, 25.0, 3.0))
    w.execute("INSERT INTO trades(mint,creator,create_ts,status,entry_ts,pnl_usd,hold_s,last_pnl) VALUES('y','c',?,?,?,?,?,?)", (T0 + 5, "stuck", T0 + 6, -6.0, 700.0, -6.0))
    con, s = make(tmp_path)
    monkeypatch.setattr(sd.random, "random", lambda: 0.0)             # force the sample
    create(s, "S1", "Nobody")
    assert row(con, "S1")["cohort"] == "skip_sample" and "earlier known launches" in row(con, "S1")["skip_reason"]
    d = sd.summary(con, str(tmp_path / "w.db"), now=T0 + 100)
    assert d["d212_same_window"]["entered"] == 2 and d["d212_same_window"]["net_total_usd"] == -3.0
    assert d["decisions"]["skip"] == 1
    assert "DEV-FILTERED" in sd.format_summary(d) and "D212 BUY-EVERYTHING" in sd.format_summary(d)


def test_module_has_no_trading_or_paid_data():
    src = open(sd.__file__).read()
    for bad in ("secrets_store", "import gmgn", "Keypair", "sendTransaction", "HELIUS_API", "helius-rpc"):
        assert bad not in src
