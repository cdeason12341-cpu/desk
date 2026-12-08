"""DECISION 196: paper sniper pure logic + a fake-feed smoke run (no network)."""
import os, sys, struct, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("SNP_DB", ":memory:")
import sniper_paper as S


def curve_bytes(vs, vt, complete=0):
    b = bytearray(49)
    struct.pack_into("<Q", b, 8, int(vt * 1e6))
    struct.pack_into("<Q", b, 16, int(vs * 1e9))
    b[48] = complete
    return bytes(b)


def test_decode_and_spot():
    c = S.decode_curve(curve_bytes(30, 1_073_000_000))
    assert abs(S.spot(c) - 30 / 1_073_000_000) < 1e-15 and not c["complete"]


def test_round_trip_cost():
    c = {"vs": 30.0, "vt": 1_073_000_000.0}
    t = S.buy_tokens(c, 0.4)
    back = S.sell_sol(c, t)            # sell into the same (unmoved) curve: lose fees + ~double impact
    pct, usd = S.pnl(0.4, back, 60.0)
    assert -6 < pct < -2 and usd < -0.28


def test_filters():
    ev = {"pool": "pump", "solAmount": 1.0, "symbol": "TAP", "name": "The America Party", "uri": "https://x"}
    assert S.filter_coin(ev, 0) == (True, "ok")
    assert not S.filter_coin(dict(ev, solAmount=5), 0)[0]
    assert not S.filter_coin(dict(ev, symbol="😀"), 0)[0]
    assert not S.filter_coin(ev, 2)[0]
    assert not S.filter_coin(ev, 0, 1)[0]
    assert not S.entry_filter(1.0, 2.5)[0] and S.entry_filter(1.0, 1.5)[0]


def _sim(path):
    con = S.open_db(":memory:")
    sn = S.Sniper(con)
    sn.sol_usd = 60.0
    t0 = 1000.0
    vs, vt = 30.0, 1_073_000_000.0
    sn.on_create({"txType": "create", "mint": "M1", "traderPublicKey": "C", "solAmount": 1, "symbol": "AA", "name": "Aa coin",
                  "uri": "u", "bondingCurveKey": "K", "vSolInBondingCurve": vs, "vTokensInBondingCurve": vt, "pool": "pump"}, now=t0)
    for t, f in path:
        k = vs * vt
        nvs = vs * f
        sn.apply({"K": curve_bytes(nvs, k / nvs)}, t0 + t)
    return con


def test_trail_exit():
    con = _sim([(1.5, 1.0), (3.0, 1.0), (5, 1.15), (7, 1.20), (9, 1.12)])   # price ~ f^2: +44% peak, then down
    r = con.execute("SELECT delay, exit_reason, pnl_pct FROM positions ORDER BY delay").fetchall()
    assert [x[1] for x in r] == ["trail", "trail"] and all(x[2] > 10 for x in r), r


def test_stop_and_dead():
    con = _sim([(1.5, 1.0), (3.0, 1.0), (5, 0.7)])
    assert {x[0] for x in con.execute("SELECT exit_reason FROM positions")} == {"stop"}
    con = _sim([(1.5, 1.0), (3.0, 1.0), (100, 1.0), (190, 1.0)])
    assert {x[0] for x in con.execute("SELECT exit_reason FROM positions")} == {"dead"}


def test_cap():
    con = S.open_db(":memory:")
    sn = S.Sniper(con)
    for i in range(S.MAX_COINS + 3):
        sn.on_create({"txType": "create", "mint": f"M{i}", "traderPublicKey": f"C{i}", "solAmount": 0, "symbol": "AA", "name": "Aa",
                      "uri": "u", "bondingCurveKey": f"K{i}", "vSolInBondingCurve": 30, "vTokensInBondingCurve": 1e9}, now=1.0)
    assert len(sn.coins) == S.MAX_COINS
    assert con.execute("SELECT COUNT(*) FROM coins WHERE skip_why='skipped_cap'").fetchone()[0] == 3
