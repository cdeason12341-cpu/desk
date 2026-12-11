"""DECISION 212: Sniper (paper) - buy every new coin, 20 s, sell if net up else wait until up; stuck bags stay in the numbers."""
import struct
import sniper_wait as sw

T0 = 1_800_000_000.0
MINT = "Coin1111111111111111111111111111111111pump"
CURVE = "Curve111111111111111111111111111111111111111"


def curve(vs, vt, complete=False):
    d = bytearray(49)
    struct.pack_into("<Q", d, 8, int(vt * 1e6))
    struct.pack_into("<Q", d, 16, int(vs * 1e9))
    d[48] = 1 if complete else 0
    return bytes(d)


def make(tmp_path):
    con = sw.open_db(str(tmp_path / "w.db"))
    s = sw.SniperWait(con, None, now=lambda: T0)
    s.sol_usd = 100.0
    return con, s


def create(s, mint=MINT, curve_key=CURVE, at=T0):
    s.on_create({"txType": "create", "mint": mint, "bondingCurveKey": curve_key, "name": "Foo", "symbol": "FOO",
                 "traderPublicKey": "Dev", "vSolInBondingCurve": 30.0, "vTokensInBondingCurve": 1_000_000_000.0, "pool": "pump"}, at)


def row(con, mint=MINT):
    return dict(con.execute("SELECT * FROM trades WHERE mint=?", (mint,)).fetchone())


V0 = (30.0, 1_000_000_000.0)


def test_no_filters_every_create_is_bought_with_latency_fee_and_impact(tmp_path):
    con, s = make(tmp_path)
    create(s)
    assert s.pos[MINT]["target"] == T0 + 1.5                    # assumed entry latency
    s.apply({CURVE: curve(*V0)}, T0 + 1.7)
    r = row(con)
    assert r["status"] == "open" and abs(r["entry_lag"] - 1.7) < 1e-4 and r["ticket_usd"] == 25.0
    ticket_sol = 25.0 / 100.0
    # 1% fee off the SOL going in, then constant-product impact: fewer tokens than spot would give
    assert r["tokens"] < ticket_sol * 0.99 / (30.0 / 1e9) and r["entry_px"] > r["spot0"]


def test_flat_price_is_not_up_after_fees(tmp_path):
    con, s = make(tmp_path)
    create(s); s.apply({CURVE: curve(*V0)}, T0 + 1.6)
    s.apply({CURVE: curve(*V0)}, T0 + 25)                        # past 20 s, price unchanged: -2% fees, impact, tx fees
    assert row(con)["status"] == "open" and s.pos[MINT]["state"] == "open"
    s.apply({CURVE: curve(30.6, 1_000_000_000.0 * 30 / 30.6)}, T0 + 26)   # +2% price: still not net up
    assert s.pos[MINT]["state"] == "open"


def test_up_at_20s_sells_on_the_next_read_after_exit_latency(tmp_path):
    con, s = make(tmp_path)
    create(s); s.apply({CURVE: curve(*V0)}, T0 + 1.6)
    up = (39.0, 1_000_000_000.0 * 30 / 39 * 0.9)                # ~ +60% spot
    s.apply({CURVE: curve(*up)}, T0 + 21.7)                      # age 20.1 s: net up -> decide
    assert s.pos[MINT]["state"] == "exiting" and row(con)["trig_kind"] == "up20"
    s.apply({CURVE: curve(*up)}, T0 + 22.2)                      # 0.5 s later: not yet filled (exit latency 1.5 s)
    assert MINT in s.pos
    down = (33.0, 1_000_000_000.0 * 30 / 33)                     # price fell back before our sell landed
    s.apply({CURVE: curve(*down)}, T0 + 23.5)
    r = row(con)
    assert r["status"] == "sold" and r["exit_reason"] == "up20" and r["trig_pnl"] > 0
    assert r["pnl_usd"] < r["trig_pnl"]                          # filled at the worse price: no hindsight
    assert abs(r["hold_s"] - (23.5 - 1.6)) < 1e-6 and MINT not in s.pos


def test_waits_until_up_then_sells(tmp_path):
    con, s = make(tmp_path)
    create(s); s.apply({CURVE: curve(*V0)}, T0 + 1.6)
    s.apply({CURVE: curve(28.0, 1_000_000_000.0 * 30 / 28)}, T0 + 22)       # down at the 20 s check
    assert s.pos[MINT]["state"] == "open"
    up = (45.0, 1_000_000_000.0 * 30 / 45)
    s.apply({CURVE: curve(*up)}, T0 + 400)
    assert row(con)["trig_kind"] == "up_later" and s.pos[MINT]["state"] == "exiting"
    s.apply({CURVE: curve(*up)}, T0 + 402)
    r = row(con)
    assert r["status"] == "sold" and r["pnl_usd"] > 0 and r["hold_s"] > 300


def test_dead_coin_becomes_stuck_and_stays_in_the_stats(tmp_path):
    con, s = make(tmp_path)
    create(s); s.apply({CURVE: curve(*V0)}, T0 + 1.6)
    down = curve(3.0, 1_000_000_000.0 * 30 / 3)                  # rugged: -90% spot, then no trades
    s.apply({CURVE: down}, T0 + 30)
    s.apply({CURVE: down}, T0 + 30 + sw.DEAD_S + 1)
    r = row(con)
    assert r["status"] == "stuck" and r["exit_reason"] == "dead" and r["pnl_usd"] < -20 and MINT not in s.pos
    d = sw.summary(con, T0 + 4000)
    assert d["stuck"] == 1 and d["stuck_loss_usd"] == round(r["pnl_usd"], 2) and d["net_total_usd"] == d["stuck_loss_usd"]
    assert d["cut_stuck_at"]["1m"]["cut_at_usd"] <= 0
    assert "STUCK 1" in sw.format_summary(d)


def test_max_age_and_gone_curve_are_stuck(tmp_path):
    con, s = make(tmp_path)
    create(s); s.apply({CURVE: curve(*V0)}, T0 + 1.6)
    s.apply({CURVE: curve(28.0, 1_000_000_000.0 * 30 / 28)}, T0 + 100)
    s.apply({CURVE: curve(27.9, 1_000_000_000.0 * 30 / 27.9)}, T0 + 1.6 + sw.MAX_AGE_S + 1)
    assert row(con)["status"] == "stuck" and row(con)["exit_reason"] == "max_age"
    m2 = "Coin2222222222222222222222222222222222pump"
    create(s, m2, "Curve2")
    s.apply({"Curve2": curve(*V0)}, T0 + 1.6)
    s.apply({"Curve2": None}, T0 + 10)
    s.apply({"Curve2": None}, T0 + 10 + sw.GONE_S + 1)
    assert row(con, m2)["status"] == "stuck" and row(con, m2)["exit_reason"] == "gone"


def test_late_entry_read_is_not_a_trade_and_cap_skips_are_counted(tmp_path):
    con, s = make(tmp_path)
    create(s)
    s.apply({CURVE: curve(*V0)}, T0 + 1.5 + sw.ENTRY_MAX_LATE_S + 1)
    r = row(con)
    assert r["status"] == "no_entry" and "could not keep up" in r["why"]
    d = sw.summary(con, T0 + 100)
    assert d["entered"] == 0 and d["skipped"]


def test_cut_variants_cut_a_bag_that_later_recovers(tmp_path):
    con, s = make(tmp_path)
    create(s); s.apply({CURVE: curve(*V0)}, T0 + 1.6)
    down = curve(24.0, 1_000_000_000.0 * 30 / 24)
    for t in (30, 70, 400):                                       # down: waiting
        s.apply({CURVE: down}, T0 + t)
    up = curve(45.0, 1_000_000_000.0 * 30 / 45)
    s.apply({CURVE: up}, T0 + 2000); s.apply({CURVE: up}, T0 + 2002)
    r = row(con)
    assert r["status"] == "sold" and r["pnl_usd"] > 0
    assert r["v20s"] < 0 and r["v1m"] < 0 and r["v5m"] < 0                          # cut at +1m / +5m would have locked a loss
    d = sw.summary(con, T0 + 5000)
    c5 = d["cut_stuck_at"]["5m"]
    assert c5["cut_at_usd"] < 0 < c5["wait_forever_usd"]          # waiting beat cutting for this coin


def test_paper_only_module_has_no_trading_imports():
    src = open(sw.__file__).read()
    for bad in ("secrets_store", "import gmgn", "import config", "Keypair", "sendTransaction", "HELIUS"):
        assert bad not in src.replace("no Helius", "")
