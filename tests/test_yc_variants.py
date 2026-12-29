"""DECISION 165: Young Coin paper variants (Moderate / Aggressive / Extended Window + in-engine Control). PAPER only."""
import asyncio, base64, json, pathlib, re, struct, time
import poolprice as pp
import young_coin as Y
import yc_variants as yv
from tests.helpers import make_ctx
from tests.test_young_coin import _key, _pool_acc, _tok, _b64, FakeHttp

SRC = pathlib.Path(yv.__file__).read_text()


def test_no_real_order_path_in_source():
    assert yv.PAPER_ONLY is True
    code = "\n".join(l for l in SRC.splitlines() if not l.strip().startswith("#"))
    body = code.split('"""', 2)[2]
    for bad in ("import gmgn", "from gmgn", "gmgn_trader", "GmgnTrader", "secrets_store", "import crypto", "from crypto",
                "sendTransaction", "ctx.gmgn", "c.gmgn", ".gmgn", "f_buy", "live_buy", "swap(", "yc_live", "strat_f", "a_kind",
                "gmgn_orders", "positions", "notifier", "push("):
        assert bad not in body, bad
    imports = re.findall(r"^\s*(?:import|from)\s+([\w.]+)", body, re.M)
    assert set(imports) <= {"asyncio", "json", "time", "poolprice", "young_coin", "ctx", "agents.scanner", "fields", "buy_guard", "__future__"}, imports


def test_hard_guard_blocks_when_flag_flipped(monkeypatch):
    c, _ = make_ctx()
    monkeypatch.setattr(yv, "PAPER_ONLY", False)
    for fn in (yv.paper_guard, lambda: yv.YCVariants(c, log_files=False)):
        try:
            fn(); assert False
        except yv.NotPaper:
            pass
    monkeypatch.setattr(yv, "PAPER_ONLY", True)
    monkeypatch.setattr(Y, "PAPER_ONLY", False)                    # the shared fill model must be paper too
    try:
        yv.paper_guard(); assert False
    except yv.NotPaper:
        pass


def test_windows_and_gates():
    mig = 1000.0
    assert yv.window("ctl", mig, mig) == (1300.0, 1480.0)
    assert yv.window("ctl", mig, mig + 60) == (1360.0, 1540.0)       # original: max(migration, first seen) + 5 min
    assert yv.window("mod", mig, mig) == (1180.0, 1480.0)
    assert yv.window("agg", mig, mig) == (1120.0, 1600.0)
    assert yv.window("ext", mig, mig) == (1300.0, 1900.0)
    assert yv.window("agg", mig, mig + 200) == (1200.0, 1600.0)      # cannot check before the desk first saw it
    assert yv.gate("mod", 0, 0, 0, False, 50000, None, 0.9)[0] == "surge"
    assert yv.gate("agg", 0, 0, 0, False, 50000, None, 0.9) == (None, None)       # Aggressive: no surge needed
    assert yv.gate("agg", 0, 0, 0, False, 19999, None, 0.9)[0] == "liq"
    assert yv.gate("mod", 0, 0, 0, True, 26000, None, 0.56) == (None, None)
    assert yv.gate("ctl", 0, 0, 0, True, 26000, None, 0.9)[0] == "liq"
    assert yv.gate("ext", 0, 0, 0, True, 40000, None, 0.59)[0] == "share"
    assert yv.gate("agg", 0, 0, 0, True, 40000, "mint authority not revoked", 0.9)[0] == "flags"
    assert yv.gate("agg", 0, 0, 0, True, 40000, None, None)[0] == "data"
    assert yv.needs_share("agg", False, 21000, None) and not yv.needs_share("mod", False, 30000, None)


def test_stats_unique_and_pf():
    rows = [{"pnl_usd": 12, "pnl10": 0.7}, {"pnl_usd": 2, "pnl10": -0.1}, {"pnl_usd": -40, "pnl10": -4.2}]
    st = yv.stats(rows)
    assert st["closed"] == 3 and st["wins"] == 1 and st["winRate"] == 33.3 and st["net10"] == -3.6 and st["pf"] == round(0.7 / 4.3, 2)
    assert yv.stats([{"pnl_usd": 5, "pnl10": 0.2}])["pf"] == "inf" and yv.stats([])["winRate"] is None


class Chain:
    """Fake pool + mint accounts; quote reserve and liquidity can change between ticks."""
    def __init__(self, mint, pool, va, vb, quote_sol=300.0):
        self.mint, self.pool, self.va, self.vb = mint, pool, va, vb
        self.quote_raw = int(quote_sol * 1e9)

    def gma(self, params):
        out = []
        for k in params[0]:
            if k == self.mint:
                out.append(_b64(bytes(44) + bytes([6]) + bytes(37)))
            elif k == pp.WSOL:
                out.append(_b64(bytes(44) + bytes([9]) + bytes(37)))
            elif k == self.pool:
                out.append(_b64(_pool_acc(self.mint, pp.WSOL, self.va, self.vb)))
            elif k == self.va:
                out.append(_b64(_tok(int(3e9 * 1e6))))
            elif k == self.vb:
                out.append(_b64(_tok(self.quote_raw)))
            else:
                out.append(None)
        return {"value": out}

    def gai(self, params):
        return {"value": {"owner": pp.PUMP_AMM, "data": [base64.b64encode(_pool_acc(self.mint, pp.WSOL, self.va, self.vb)).decode(), "base64"]}}


class NoGmgn:
    """A ctx attribute that fails the test if anything in the variants reaches for an order client or the live hook."""
    def __getattr__(self, k):
        raise AssertionError("variants touched a live object: " + k)


def _setup(monkeypatch, quote_sol, surge_age=None, mig_age=130.0):
    from tests.helpers import pair
    c, clock = make_ctx()
    c.gmgn = NoGmgn(); c.yc_live = NoGmgn()
    mint, pool, va, vb = _key(1), _key(2), _key(3), _key(4)
    ch = Chain(mint, pool, va, vb, quote_sol)
    c.net.rpc_map = {"getMultipleAccounts": ch.gma, "getAccountInfo": ch.gai}
    now = time.time()
    c.net.http = FakeHttp([[int(now) - 360 + 60 * i, 1, 1, 1, 1.05, 100] for i in range(6)])
    c.db.x("INSERT INTO coins(mint,name,pool,pool_label,migrated_at,first_seen,top10) VALUES(?,?,?,?,?,?,?)",
           (mint, "Vc", pool, "pump-amm", now - mig_age, now - mig_age, 20.0))
    if surge_age is not None:
        c.db.x("INSERT INTO surges(ts,mint,pct,mc_from,mc_to,secs,window_s,status,night,scanned) VALUES(?,?,?,?,?,?,?,?,?,?)",
               (now - surge_age, mint, 50, 1, 2, 5, 60, "room", c.night, 1))
    px_usd = (quote_sol * 1e9 / 1e9) / 3e9 * 100.0
    c.net.pairs[mint] = pair(mint, price=px_usd, liq=2 * quote_sol * 100)
    monkeypatch.setattr(Y, "LAG_S", 0.0)
    monkeypatch.setattr(yv, "GECKO_SPACING_S", 0.0)

    async def rt(mint_, lamports, min_pct, timeout_s=3.0, quote=None):
        return {"status": "pass", "pct": 99.0, "min": min_pct}
    import buy_guard
    monkeypatch.setattr(buy_guard, "roundtrip", rt)
    reader = Y.YoungCoin(c, log_files=False)
    reader.sol = (time.time(), 100.0)
    v = yv.YCVariants(c, log_files=False, reader=reader)
    return c, v, ch, mint


def _drain(v):
    async def go():
        await v.tick()
        while v.tasks:
            await asyncio.gather(*list(v.tasks))
    asyncio.run(go())


def test_aggressive_buys_without_surge_and_others_wait(monkeypatch):
    c, v, ch, mint = _setup(monkeypatch, quote_sol=110.0, surge_age=None, mig_age=190.0)   # $22k liquidity, 3m10s old, no surge
    _drain(v)
    o = c.db.rows("SELECT variant, book, status, tokens10, basis10 FROM yv_orders ORDER BY id")
    assert {(x["variant"], x["book"]) for x in o} == {("agg", "tp12"), ("agg", "tp20")} and all(x["tokens10"] > 0 for x in o)
    ev = {r["variant"]: r for r in c.db.rows("SELECT * FROM yv_evals")}
    assert ev["agg"]["state"] == "bought" and ev["mod"]["state"] == "watching" and ev["mod"]["cat"] == "surge"
    assert "ctl" not in ev and "ext" not in ev                     # their windows (5 min) have not opened yet
    # nothing outside the variant tables was written: no real order rows, no young_coin paper rows
    assert c.db.one("SELECT COUNT(*) n FROM gmgn_orders")["n"] == 0 and c.db.one("SELECT COUNT(*) n FROM positions")["n"] == 0
    assert c.db.one("SELECT COUNT(*) n FROM ypc_orders")["n"] == 0
    # a pump closes tp12 with a positive $100 and a smaller $10 result; the coin is never bought twice
    ch.quote_raw = int(ch.quote_raw * 1.17)
    asyncio.run(v.watch_once())
    r = {x["book"]: x for x in c.db.rows("SELECT * FROM yv_orders")}
    assert r["tp12"]["status"] == "closed" and r["tp12"]["pnl_usd"] > 0 and r["tp12"]["pct10"] < r["tp12"]["pct"]
    _drain(v)
    assert c.db.one("SELECT COUNT(DISTINCT mint) n FROM yv_orders WHERE variant='agg'")["n"] == 1
    assert c.db.one("SELECT COUNT(*) n FROM yv_orders WHERE variant='agg'")["n"] == 2
    sc = yv.scorecard(c)
    row = {x["key"]: x for x in sc["rows"]}
    assert sc["paperOnly"] is True and row["agg"]["today"]["buys"] == 1 and row["agg"]["today"]["closed"] == 1
    assert row["mod"]["watching"] == 1 and [x["label"] for x in sc["rows"]] == ["YC Control", "YC Moderate", "YC Aggressive", "YC Extended Window"]


def test_extended_window_lets_a_late_qualifier_in(monkeypatch):
    c, v, ch, mint = _setup(monkeypatch, quote_sol=120.0, surge_age=30.0, mig_age=330.0)  # $24k at 5.5 min: too thin for 30k
    _drain(v)
    ev = {r["variant"]: r for r in c.db.rows("SELECT * FROM yv_evals")}
    assert ev["ctl"]["state"] == "rejected" and ev["ctl"]["cat"] == "liq"              # one shot, like the original
    assert ev["ext"]["state"] == "watching" and ev["ext"]["cat"] == "liq"
    assert ev["agg"]["state"] == "bought"                                              # $24k >= $20k
    ch.quote_raw = int(160 * 1e9)                                                      # liquidity grows to $32k
    c.net.pairs[mint]["priceUsd"] = str(160.0 / 3e9 * 100.0)
    v.guards.clear()
    _drain(v)
    ev = {r["variant"]: r for r in c.db.rows("SELECT * FROM yv_evals")}
    assert ev["ext"]["state"] == "bought" and ev["mod"]["state"] == "bought" and ev["ctl"]["state"] == "rejected"
    cats = json.loads(ev["ext"]["cats"])
    assert cats.get("liq") == 1


def test_live_guards_block_like_the_live_path(monkeypatch):
    c, v, ch, mint = _setup(monkeypatch, quote_sol=200.0, surge_age=None, mig_age=130.0)
    c.net.pairs[mint]["priceUsd"] = str(200.0 / 3e9 * 100.0 * 0.5)                 # DexScreener 100% off the pool
    _drain(v)
    ev = v.ev("agg", mint)
    assert ev["state"] == "watching" and ev["cat"] == "dexgap"                     # not final: re-checked next tick
    assert c.db.one("SELECT COUNT(*) n FROM yv_orders")["n"] == 0


def test_window_end_finalises_rejection(monkeypatch):
    c, v, ch, mint = _setup(monkeypatch, quote_sol=50.0, surge_age=None, mig_age=590.0)  # $10k, 9m50s old
    _drain(v)
    assert v.ev("agg", mint)["state"] == "watching"
    c.db.x("UPDATE coins SET migrated_at=migrated_at-30, first_seen=first_seen-30 WHERE mint=?", (mint,))
    _drain(v)
    e = v.ev("agg", mint)
    assert e["state"] == "rejected" and e["cat"] == "liq" and e["night"] == c.night
    rej = {x["key"]: x for x in yv.scorecard(c)["rows"]}["agg"]["today"]["rejects"]
    assert rej and rej[0]["cat"] == "liq"


def test_publisher_carries_variants_inside_ypc_json():
    import publisher
    from tests.test_publisher_gmgn import DeskStub
    c, _ = make_ctx()
    files = publisher.Builder(DeskStub(c)).build()
    assert "ypc.json" not in files   # DECISION 223: strategy tabs removed from the app
    y = publisher.Builder(DeskStub(c)).young_coin()
    assert y["variants"]["paperOnly"] is True and len(y["variants"]["rows"]) == 4
    assert "yv_orders" not in json.dumps(files.get("trades.json") or {})


def test_app_renders_variant_rows():
    """DECISION 223: this strategy view was removed from the app."""
    js = open(__import__("os").path.join(__import__("os").path.dirname(__file__), "..", "web", "app.js")).read()
    assert 'function ycVariants' not in js


def test_max_open_rechecked_at_fill(monkeypatch):
    c, v, ch, mint = _setup(monkeypatch, quote_sol=200.0, surge_age=None, mig_age=190.0)
    for i in range(yv.max_open(c, "agg")):                         # the book is already at Aggressive's cap
        for b in ("tp12", "tp20"):
            c.db.x("INSERT INTO yv_orders(ts,night,variant,book,mint,name,status,size_usd,tp_pct,sol_usd,fill_ts,basis_px,tokens,tokens10,liq)"
                   " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (time.time(), c.night, "agg", b, f"O{i}", "o", "open", 100, 12, 100, time.time(), 1, 1, 1, 50000))
    orig = v.books_blocked
    calls = {"n": 0}

    def late_block(var, book):                                     # free at the signal, full again by the fill (another task filled)
        calls["n"] += 1
        return None if calls["n"] <= 2 else orig(var, book)
    monkeypatch.setattr(v, "books_blocked", late_block)
    _drain(v)
    assert c.db.one("SELECT COUNT(*) n FROM yv_orders WHERE variant='agg' AND mint=?", (mint,))["n"] == 0
    assert v.ev("agg", mint)["cat"] == "books"



def test_aggressive_max_open_is_eight_others_stay_three():
    c, _ = make_ctx()
    assert yv.max_open(c, "agg") == 8
    assert yv.max_open(c, "ctl") == yv.max_open(c, "mod") == yv.max_open(c, "ext") == 3
    c.db.set_meta("yv_max_open", {"agg": 10})
    assert yv.max_open(c, "agg") == 10 and yv.max_open(c, "ctl") == 3   # hot override, others untouched
    c.db.set_meta("yv_max_open", {"agg": 99})
    assert yv.max_open(c, "agg") == 30                                  # clamp


def test_app_shows_variant_max_open():
    """DECISION 223: this strategy view was removed from the app."""
    js = open(__import__("os").path.join(__import__("os").path.dirname(__file__), "..", "web", "app.js")).read()
    assert 'r.maxOpen || 3' not in js
