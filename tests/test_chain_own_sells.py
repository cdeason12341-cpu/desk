"""DECISION 165: the owner's own sells of the same coin never count toward a desk position (Emmy #488, Dec 3)."""
import chain


def _d(sol, tok, ts, sig):
    return {"sol": sol, "tok": tok, "ts": ts, "sig": sig, "dec": 6, "err": None}


def test_emmy_owner_sale_is_not_counted():
    buy = _d(-150_229_000, 15_876_068_380, 1, "B")
    sells = [_d(167_129_000, -15_876_068_380, 3, "DESK"), _d(506_851_000, -50_202_119_225, 4, "OWNER")]
    r = chain.result(buy, sells, 68.47)
    assert r["sell_tx"] == "DESK" and r["pnl_usd"] == 1.16 and abs(r["sol_out"] - 0.167129) < 1e-9


def test_pro_rata_when_one_sell_moved_both():
    buy = _d(-100_000_000, 1_000, 1, "B")
    r = chain.result(buy, [_d(400_000_000, -4_000, 3, "ALL")], 100.0)
    assert abs(r["sol_out"] - 0.1) < 1e-9 and r["tok_out"] == 1_000 / 1e6


def test_normal_and_partial_sells_unchanged():
    buy = _d(-100_000_000, 1_000, 1, "B")
    sells = [_d(60_000_000, -500, 2, "A"), _d(70_000_000, -500, 3, "C")]
    assert chain.own_sells(buy, sells) == sells
    assert chain.result(buy, sells, 100.0)["pnl_usd"] == 3.0
    assert chain.result(buy, [], 100.0)["entry_price"] is not None
