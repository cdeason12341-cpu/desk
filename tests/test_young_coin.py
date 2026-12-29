"""DECISION 135: Young Coin (paper). PAPER only: pure maths, pass bar, and a fake-chain end to end."""
import asyncio, base64, json, pathlib, re, struct, time
import poolprice as pp
import young_coin as yc
from tests.helpers import make_ctx, SOL

SRC = pathlib.Path(yc.__file__).read_text()


def test_no_real_order_path_in_source():
    assert yc.PAPER_ONLY is True
    code = "\n".join(l for l in SRC.splitlines() if not l.strip().startswith("#"))
    body = code.split('"""', 2)[2]                                  # drop the docstring
    for bad in ("import gmgn", "from gmgn", "gmgn_trader", "GmgnTrader", "import secrets_store", "from secrets_store", "import crypto",
                "from crypto", "import jupiter", "from jupiter", "links", "sendTransaction", "ctx.gmgn", "c.gmgn", ".gmgn", "f_buy", "swap(", "settings[", "self.s["):
        assert bad not in body, bad
    imports = re.findall(r"^\s*(?:import|from)\s+([\w.]+)", body, re.M)
    assert set(imports) <= {"asyncio", "json", "math", "sqlite3", "struct", "sys", "time", "poolprice", "ctx", "agents.scanner", "fields", "pathlib", "datetime", "zoneinfo", "__future__"}, imports


def test_paper_guard_blocks_when_flag_flipped(monkeypatch):
    monkeypatch.setattr(yc, "PAPER_ONLY", False)
    try:
        yc.paper_guard(); assert False
    except yc.NotPaper:
        pass
    c, _ = make_ctx()
    try:
        yc.YoungCoin(c, log_files=False); assert False
    except yc.NotPaper:
        pass


def test_buy_sell_roundtrip_costs_and_impact():
    f = yc.buy_fill(1e-7, 200.0, 100.0, 100.0, 40000.0)          # pool: 200 SOL quote reserve = $20k a side
    assert f["impact_pct"] > 0.4 and f["fill"] > f["mid"]
    assert f["basis"] > f["fill"] * 0.99
    back = yc.sell_value(f["tokens"], 1e-7, 200.0 + 1.0, 100.0, 40000.0, "tp")
    assert 90 < back < 100                                         # fees + slippage + impact eat a few $ on a flat roundtrip
    assert yc.sell_value(f["tokens"], 1e-7, 200.0, 100.0, 40000.0, "stop") < back


def test_exit_rules():
    o = {"basis_px": 1.0, "under_since": None, "fill_ts": 1000.0}
    assert yc.exit_check(o, 1.13, 1100, 12)[0] == "tp" and yc.exit_check(o, 1.13, 1100, 20)[0] is None
    assert yc.exit_check(o, 1.20, 1100, 20)[0] == "tp"
    assert yc.exit_check(o, 0.39, 1100, 12)[0] == "floor"
    r, under = yc.exit_check(o, 0.55, 1100, 12)
    assert r is None and under == 1100
    r, under = yc.exit_check({**o, "under_since": 1100}, 0.55, 1161, 12)
    assert r == "stop"
    r, under = yc.exit_check({**o, "under_since": 1100}, 0.95, 1130, 12)
    assert r is None and under is None                              # recovered: confirmation window resets
    assert yc.exit_check(o, 1.0, 1000 + 7200, 12)[0] == "time"


def test_buy_share_and_flags():
    bars = [[0, 1, 1, 1, 1.1, 90], [60, 1.1, 1.1, 1, 1.0, 10], [120, 1, 1, 1, 1.2, 5]]
    assert yc.buy_share(bars, 0, 120) == 0.9                         # only bars closed by the signal count
    assert yc.buy_share([], 0, 1) is None
    js = json.dumps({"bundle_pct": 3.0, "layers": [{"n": 3, "value": "1.5% · sold 0"}, {"n": 4, "value": "27.6%"}]})
    assert yc.parse_audit(js) == (27.6, 3.0, 1.5)
    ok = bytes(82)
    assert yc.authorities_revoked(ok) == (True, True)
    bad = struct.pack("<I", 1) + bytes(78)
    assert yc.authorities_revoked(bad)[0] is False
    assert yc.flags_verdict(20, 5, 1, True, True, False) is None
    assert "top10" in yc.flags_verdict(35, 5, 1, True, True, False)
    assert yc.flags_verdict(None, None, None, True, True, False) is None            # unknown Scanner/Auditor numbers pass (logged)
    assert yc.flags_verdict(20, 5, 1, False, True, False)
    assert yc.flags_verdict(20, 5, 1, True, True, True) == "audit failed"


def _closed(book, pnl, day_ts, rug=0):
    return {"book": book, "pnl_usd": pnl, "closed_at": day_ts, "rug": rug}


def test_pass_bar():
    t = 1_800_000_000.0
    rows = [_closed("tp12", 12.0, t + i * 3600 * 30) for i in range(90)] + [_closed("tp12", -60.0, t + i * 3600 * 31) for i in range(10)]
    st = yc.book_stats(rows)
    assert st["trades"] == 100 and st["win_rate"] == 90.0 and st["checks"]["trades"] and st["checks"]["win_rate"] and st["net"] == 480.0
    assert st["pass"] is True
    rows2 = rows + [_closed("tp12", -99.0, t + 5)] * 4                # four rugs of 104 = 3.85%
    st2 = yc.book_stats([dict(r, rug=1) if r["pnl_usd"] == -99.0 else r for r in rows2])
    assert st2["checks"]["rugs"] is False and st2["pass"] is False
    assert yc.book_stats([_closed("tp12", -150.0, t)] * 1)["checks"]["worst_day"] is False
    assert yc.book_stats([])["pass"] is False


# ---------------------------------------------------------------- fake chain end to end
def _key(n):
    return pp.b58encode(bytes([n]) * 32)


def _pool_acc(mint_key, quote_key, va, vb, adj=0):
    d = bytearray(260)
    d[43:75] = __import__("solana").b58decode(mint_key)
    d[75:107] = __import__("solana").b58decode(quote_key)
    d[139:171] = __import__("solana").b58decode(va)
    d[171:203] = __import__("solana").b58decode(vb)
    struct.pack_into("<q", d, 245, adj)
    return bytes(d)


def _tok(amount):
    d = bytearray(165)
    struct.pack_into("<Q", d, 64, amount)
    return bytes(d)


def _b64(b, owner="x"):
    return {"data": [base64.b64encode(b).decode(), "base64"], "owner": owner}


class FakeHttp:
    def __init__(self, bars):
        self.bars = bars

    async def get(self, url, params=None, headers=None, timeout=None):
        class R:
            status_code = 200

            def __init__(s, js):
                s.js = js

            def json(s):
                return s.js
        if "jup.ag" in url:
            return R({pp.WSOL: {"usdPrice": 100.0}})
        return R({"data": {"attributes": {"ohlcv_list": self.bars}}})


def test_end_to_end_paper_buy_and_exit(monkeypatch):
    c, clock = make_ctx()
    mint, pool, va, vb = _key(1), _key(2), _key(3), _key(4)
    state = {"quote_raw": int(300 * 1e9)}          # 300 SOL quote = $30k a side = $60k liquidity at SOL $100
    mint_acc = bytes(44) + bytes([6]) + bytes(37)
    wsol_acc = bytes(44) + bytes([9]) + bytes(37)

    def gma(params):
        keys = params[0]
        out = []
        for k in keys:
            if k == mint:
                out.append(_b64(mint_acc))
            elif k == pp.WSOL:
                out.append(_b64(wsol_acc))
            elif k == pool:
                out.append(_b64(_pool_acc(mint, pp.WSOL, va, vb)))
            elif k == va:
                out.append(_b64(_tok(int(3e9 * 1e6))))               # 3e9 tokens, 6 decimals
            elif k == vb:
                out.append(_b64(_tok(state["quote_raw"])))
            else:
                out.append(None)
        return {"value": out}

    def gai(params):
        return {"value": {"owner": pp.PUMP_AMM, "data": [base64.b64encode(_pool_acc(mint, pp.WSOL, va, vb)).decode(), "base64"]}}

    c.net.rpc_map = {"getMultipleAccounts": gma, "getAccountInfo": gai}
    now = time.time()
    bars = [[int(now) - 360 + 60 * i, 1, 1, 1, 1.05, 100] for i in range(5)]
    c.net.http = FakeHttp(bars)
    monkeypatch.setattr(yc, "LAG_S", 0.0); monkeypatch.setattr(yc, "GECKO_GAP_S", 0.0); monkeypatch.setattr(yc, "LAG_PROBES", ())
    c.db.x("INSERT INTO coins(mint,name,pool,pool_label,migrated_at,first_seen,top10) VALUES(?,?,?,?,?,?,?)", (mint, "Yc", pool, "pump-amm", now - 310, now - 310, 20.0))
    c.db.x("INSERT INTO surges(ts,mint,pct,mc_from,mc_to,secs,window_s,status,night,scanned) VALUES(?,?,?,?,?,?,?,?,?,?)", (now - 200, mint, 50, 1, 2, 5, 60, "room", c.night, 1))
    y = yc.YoungCoin(c, log_files=False)
    cands = y.candidates(now)
    assert len(cands) == 1

    async def go():
        await y.process(*cands[0])
        o = c.db.rows("SELECT * FROM ypc_orders ORDER BY id")
        print(c.db.rows("SELECT result,reason,detail FROM ypc_evals"))
        assert [x["book"] for x in o] == ["tp12", "tp20"] and all(x["status"] == "open" for x in o)
        assert c.db.one("SELECT result FROM ypc_evals WHERE mint=?", (mint,))["result"] == "paper_buy"
        assert o[0]["liq"] > 55000 and o[0]["impact_pct"] > 0
        # pool pumps +15%: tp12 sells, tp20 stays
        state["quote_raw"] = int(300 * 1e9 * 1.17)
        await y.watch_once()
        r = {x["book"]: x for x in c.db.rows("SELECT * FROM ypc_orders")}
        assert r["tp12"]["status"] == "closed" and r["tp12"]["exit_reason"] == "tp" and r["tp12"]["pnl_usd"] > 0
        assert r["tp20"]["status"] == "open"
        s = yc.summary(c.db.c)
        assert s["books"]["tp12"]["trades"] == 1 and s["open"]["tp20"] == 1
        assert "tp12" in yc.format_summary(s)
        # a second call for the same coin never re-enters
        assert y.candidates(now) == []
    asyncio.run(go())
    # nothing outside the Young Coin tables was written (no gmgn_orders, no positions)
    assert c.db.one("SELECT COUNT(*) n FROM gmgn_orders")["n"] == 0 and c.db.one("SELECT COUNT(*) n FROM positions")["n"] == 0


def test_skip_reasons_low_liq_and_buy_share(monkeypatch):
    c, _ = make_ctx()
    y = yc.YoungCoin(c, log_files=False)
    r = {"mint": "M", "name": "n"}
    y.eval_row(r, 1.0, 2.0, "skip", "liquidity $1", liq=1.0)
    assert c.db.one("SELECT reason FROM ypc_evals WHERE mint='M'")["reason"] == "liquidity $1"


def test_gecko_down_falls_back_to_dex_buy_share(monkeypatch):
    from tests.helpers import pair
    c, _ = make_ctx()

    class Dead:
        async def get(self, *a, **k):
            class R:
                status_code = 429
                def json(s): return {}
            return R()
    c.net.http = Dead()
    y = yc.YoungCoin(c, log_files=False)
    monkeypatch.setattr(yc, "GECKO_GAP_S", 0.0)

    async def nosleep(d): return None
    monkeypatch.setattr(yc.asyncio, "sleep", nosleep)
    c.net.pairs["MINT1"] = pair("MINT1", buys_m5=40, sells_m5=10)
    assert asyncio.run(y.dex_buy_share("MINT1")) == 0.8
    c.net.pairs["MINT2"] = pair("MINT2", buys_m5=1, sells_m5=1)
    assert asyncio.run(y.dex_buy_share("MINT2")) is None                  # too few trades to judge


def test_scorecard_is_paper_only_and_uses_8am_night():
    c, clock = make_ctx()
    c.db.c.executescript(yc.SCHEMA)
    c.db.x("INSERT INTO ypc_orders(ts,night,book,mint,name,status,size_usd,tp_pct,sol_usd,sig_ts,sig_px,fill_ts,fill_px,mid_px,basis_px,tokens,liq,impact_pct,guard_pct,peak_px,min_ret_pct,last_px,last_ok,exit_reason,exit_px,pnl_usd,pct,closed_at,rug,hold_s) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
           (1, c.night, "tp12", "M1", "Alpha", "closed", 100, 12, 70, 1, 1, 10, 1.01, 1, 1.02, 98, 60000, 0.3, 1.0, 1.2, 0, 1.14, 20, "tp", 1.14, 12.0, 12.0, 20, 0, 10))
    c.db.x("INSERT INTO ypc_orders(ts,night,book,mint,name,status,size_usd,tp_pct,sol_usd,sig_ts,sig_px,fill_ts,fill_px,mid_px,basis_px,tokens,liq,impact_pct,guard_pct,peak_px,min_ret_pct,last_px,last_ok,exit_reason,exit_px,pnl_usd,pct,closed_at,rug,hold_s) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
           (1, "2026-11-01-0800", "tp12", "M2", "Beta", "closed", 100, 12, 70, 1, 1, 10, 1.01, 1, 1.02, 98, 60000, 0.3, 1.0, 1.0, -40, 0.7, 20, "stop", 0.7, -30.0, -30.0, 20, 0, 10))
    c.db.x("INSERT INTO ypc_orders(ts,night,book,mint,name,status,size_usd,tp_pct,sol_usd,sig_ts,sig_px,fill_ts,fill_px,mid_px,basis_px,tokens,liq,impact_pct,guard_pct,peak_px,min_ret_pct,last_px,last_ok) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
           (clock(), c.night, "tp20", "M3", "Gamma", "open", 100, 20, 70, clock(), 1, clock(), 1.01, 1, 1.02, 98, 60000, 0.3, 1.0, 1.1, 0, 1.05, clock()))
    c.db.x("INSERT INTO ypc_evals(ts,mint,name,decision_ts,result,reason) VALUES(?,?,?,?,?,?)", (1, "M9", "SkipMe", 1, "skip", "liquidity $10,000"))
    sc = yc.scorecard(c)
    assert sc["paperOnly"] is True and sc["mode"] == "PAPER" and sc["name"] == "Young Coin" and sc["off"] is False
    assert sc["books"]["tp12"]["trades"] == 2 and sc["books"]["tp12"]["todayNet"] == 12.0 and sc["books"]["tp12"]["todayTrades"] == 1
    assert sc["books"]["tp12"]["net"] == -18.0 and sc["books"]["tp12"]["pass"] is False
    assert sc["books"]["tp20"]["trades"] == 0 and sc["books"]["tp20"]["open"] == 1 and sc["books"]["tp20"]["todayNet"] == 0
    assert sc["open"][0]["name"] == "Gamma" and sc["open"][0]["label"] == "TP 20%" and sc["open"][0]["openPct"] is not None
    assert {x["name"] for x in sc["closed"]} == {"Alpha", "Beta"}
    assert sc["funnel"] and sc["funnel"][0]["n"] >= 1
    assert "Paper money only" in sc["note"]
    assert c.db.one("SELECT COUNT(*) n FROM gmgn_orders")["n"] == 0 and c.db.one("SELECT COUNT(*) n FROM positions")["n"] == 0


def test_publisher_ypc_json_is_separate_from_trades():
    import publisher
    from tests.test_publisher_gmgn import DeskStub
    c, clock = make_ctx()
    c.db.c.executescript(yc.SCHEMA)
    c.db.x("INSERT INTO ypc_orders(ts,night,book,mint,name,status,size_usd,tp_pct,fill_ts,basis_px,tokens,liq,pnl_usd,pct,closed_at,exit_reason) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
           (1, c.night, "tp12", "M1", "YcPaperOnly", "closed", 100, 12, 1, 1.0, 100, 60000, 12.0, 12.0, 2, "tp"))
    files = publisher.Builder(DeskStub(c)).build()
    assert "ypc.json" not in files   # DECISION 223: strategy tabs removed from the app
    files["ypc.json"] = publisher.Builder(DeskStub(c)).young_coin()
    assert files["ypc.json"]["paperOnly"] is True
    assert files["ypc.json"]["books"]["tp12"]["todayNet"] == 12.0
    blob = json.dumps(files.get("trades.json") or {})
    assert "YcPaperOnly" not in blob and "ypc_orders" not in blob
    assert "#/paper" not in open(__import__("os").path.join(__import__("os").path.dirname(__file__), "..", "web", "index.html")).read() and "ypc.json" not in open("web/app.js").read()


def test_app_shows_young_coin_paper():
    """DECISION 223: this strategy view was removed from the app."""
    js = open(__import__("os").path.join(__import__("os").path.dirname(__file__), "..", "web", "app.js")).read()
    assert 'ypc.json' not in js
    assert 'function ypcCard' not in js
    html = open(__import__("os").path.join(__import__("os").path.dirname(__file__), "..", "web", "index.html")).read()
    assert 'data-tab="paper"' not in html
