"""DECISION 155 (owner t871u): blocked pool types / creators and the Jupiter sell-quote round trip, all three dip/QF strategies."""
import asyncio, time
import config
import buy_guard as bg
import jupiter
import qf_checks as QC
import dip_checks as DC
import quick_flip as QF
from tests.helpers import make_ctx, run, pair
from tests.test_a_loop import _setup, M
from tests.test_quick_flip import _qf_live, _qbuy
from tests.test_strat_f import _f_live, _fbuy

SOL = bg.SOL
CREATOR = "9xktsfVwZqWfCFYusFpWvYZYU9MZJXfPaYqYco3ckZyg"


def _coin(c, mint=M, pool_label="pumpswap", creator="SomeOtherCreator1111111111111111111111111111"):
    c.db.x("INSERT OR REPLACE INTO coins(mint,name,symbol,pool,pool_label,creator,migrated_at,first_seen,status) VALUES(?,?,?,?,?,?,?,?,?)",
           (mint, "Cat", "CAT", "pool1", pool_label, creator, time.time() - 400, time.time() - 300, "killed"))


import pytest


@pytest.fixture(autouse=True)
def _clean_cache():
    bg._CACHE.clear()
    yield
    bg._CACHE.clear()


def _q(buy_out=1_000_000, sell_out=None, buy=None, sell=None):
    """Fake jupiter.quote: buy leg returns buy_out tokens, sell leg returns sell_out lamports (default 98% of the buy-in)."""
    calls = []

    async def q(i, o, amount, slippage_bps=2500):
        calls.append((i, o, int(amount)))
        if i == SOL:
            return buy if buy is not None else {"ok": True, "out": buy_out, "impact_pct": 0.1, "route": "T"}
        if sell is not None:
            return sell
        buy_in = [x for x in calls if x[0] == SOL][-1][2]
        return {"ok": True, "out": sell_out if sell_out is not None else int(0.98 * buy_in), "impact_pct": 0.2, "route": "T"}
    q.calls = calls
    return q


def test_defaults_protected_hotload_and_parse():
    c, *_ = _setup()
    s = c.s
    assert s["desk.blocked_pools"] == "fluxbeam" and s["desk.blocked_creators"] == CREATOR
    assert s["desk.min_roundtrip_pct"] == 80.0 and s["desk.roundtrip_timeout_s"] == 3.0
    for k in ("desk.blocked_pools", "desk.blocked_creators", "desk.min_roundtrip_pct", "desk.roundtrip_timeout_s"):
        assert k in config.PROTECTED and k in config.HOTLOAD_PROTECTED
    try:
        s.set("desk.min_roundtrip_pct", 50)
        assert False, "protected"
    except config.SettingError:
        pass
    s.set("desk.min_roundtrip_pct", "off", source="t", force=True)
    assert s["desk.min_roundtrip_pct"] == 0.0
    s.set("desk.blocked_pools", "Fluxbeam, Other-Dex", source="t", force=True)
    assert s["desk.blocked_pools"] == "fluxbeam,other-dex"
    s.set("desk.blocked_pools", "none", source="t", force=True)
    assert bg.blocked_pools(s) == []
    s.set("desk.blocked_creators", "none", source="t", force=True)
    assert bg.blocked_creators(s) == []
    try:
        s.set("desk.blocked_creators", "not-a-wallet", source="t", force=True)
        assert False
    except config.SettingError:
        pass
    # unrelated settings stayed put
    assert s["qf.enabled"] is False and s["f.enabled"] is False


def test_pool_matching():
    assert bg.pool_matches("fluxbeam", ["fluxbeam"]) == "fluxbeam"
    assert bg.pool_matches("dex:fluxbeam", ["fluxbeam"]) == "fluxbeam"
    assert bg.pool_matches("FluxBeam", ["fluxbeam"]) == "fluxbeam"
    assert bg.pool_matches("pumpswap", ["fluxbeam"]) is None
    assert bg.pool_matches(None, ["fluxbeam"]) is None
    assert bg.pool_matches("raydium-cpmm", ["raydium"]) == "raydium"


def test_block_reason_from_coin_row_pair_and_creator():
    c, *_ = _setup()
    s = c.s
    _coin(c)
    assert bg.block_reason(c.db, s, M) is None
    _coin(c, pool_label="fluxbeam", creator=None)
    assert bg.block_reason(c.db, s, M) == "blocked by desk list: fluxbeam pool"
    _coin(c, pool_label="pumpswap", creator=CREATOR)                 # other pool, blocked creator
    assert "creator 9xktsfVw" in bg.block_reason(c.db, s, M)
    _coin(c)
    assert bg.block_reason(c.db, s, M, pair={"dexId": "fluxbeam"}) == "blocked by desk list: fluxbeam pool"   # DexScreener dexId
    assert bg.block_reason(c.db, s, "UnknownMint", pair={"dexId": "pumpswap"}) is None
    s.set("desk.blocked_pools", "none", source="t", force=True)
    s.set("desk.blocked_creators", "none", source="t", force=True)
    _coin(c, pool_label="fluxbeam", creator=CREATOR)
    assert bg.block_reason(c.db, s, M) is None                       # lists emptied: nothing blocked


def test_roundtrip_pass_fail_unknown():
    q = _q()
    r = run(bg.roundtrip(M, 100_000_000, 80, 3.0, quote=q))
    assert r["status"] == "pass" and abs(r["pct"] - 98.0) < 1e-6
    assert q.calls[0] == (SOL, M, 100_000_000) and q.calls[1] == (M, SOL, 1_000_000)      # sells exactly what the buy returned
    r = run(bg.roundtrip(M, 100_000_000, 80, 3.0, quote=_q(sell_out=6359)))               # the Fluxbeam honeypot numbers
    assert r["status"] == "fail" and r["pct"] < 0.01 and bg.skip_reason(r).startswith("sell-quote check failed")
    r = run(bg.roundtrip(M, 100_000_000, 80, 3.0, quote=_q(sell_out=79_000_000)))          # just under 80%
    assert r["status"] == "fail"
    r = run(bg.roundtrip(M, 100_000_000, 80, 3.0, quote=_q(sell_out=80_000_000)))          # exactly 80% passes
    assert r["status"] == "pass"
    r = run(bg.roundtrip(M, 100_000_000, 80, 3.0, quote=_q(sell={"ok": False, "no_route": True, "error": "COULD_NOT_FIND_ANY_ROUTE"})))
    assert r["status"] == "fail" and "no sell route" in r["reason"]
    r = run(bg.roundtrip(M, 100_000_000, 80, 3.0, quote=_q(buy={"ok": False, "no_route": True, "error": "no route"})))
    assert r["status"] == "unknown" and bg.skip_reason(r).startswith("sell-quote check unknown, skipped for safety")
    r = run(bg.roundtrip(M, 100_000_000, 80, 3.0, quote=_q(sell={"ok": False, "no_route": False, "error": "jupiter 429"})))
    assert r["status"] == "unknown"
    r = run(bg.roundtrip(M, 100_000_000, 0, 3.0, quote=_q()))
    assert r["status"] == "off" and bg.skip_reason(r) is None


def test_roundtrip_timeout_and_exception_are_unknown():
    async def slow(i, o, amount, slippage_bps=2500):
        await asyncio.sleep(5)
    r = run(bg.roundtrip(M, 100_000_000, 80, 0.5, quote=slow))
    assert r["status"] == "unknown" and "timed out" in r["reason"]

    async def boom(i, o, amount, slippage_bps=2500):
        raise RuntimeError("net down")
    r = run(bg.roundtrip(M, 100_000_000, 80, 3.0, quote=boom))
    assert r["status"] == "unknown" and "RuntimeError" in r["reason"]
    assert bg.skip_reason(r) is not None


def _orders(c):
    return c.db.rows("SELECT id,status,a_kind FROM gmgn_orders WHERE mint=?", (M,))


def test_f_buy_blocks_fluxbeam_pool_and_creator_for_all_three(monkeypatch):
    for kind, label in (("f", "Wide Dip"), ("hd", "Hot Dip"), ("qf", "Quick Flip")):
        c, clock, t, fc, ch = _setup()
        _f_live(c); _qf_live(c)
        c.s.set("hd.enabled", True, source="t", force=True); c.s.set("hd.mode", "LIVE", source="t", force=True)
        _coin(c, pool_label="fluxbeam")
        r = run(t.f_buy(M, "Cat", "CAT", 3.0e-05, 150000, 2_000_000, {"sigPx": 3.0e-05}, inst=kind))
        assert r["status"] == "refused" and r["reason"] == "blocked by desk list: fluxbeam pool", (kind, r)
        assert _orders(c) == []
        _coin(c, pool_label="pumpswap", creator=CREATOR)
        r = run(t.f_buy(M, "Cat", "CAT", 3.0e-05, 150000, 2_000_000, {"sigPx": 3.0e-05}, inst=kind))
        assert r["status"] == "refused" and "creator 9xktsfVw" in r["reason"], (kind, r)
        assert _orders(c) == []


def test_f_buy_goes_through_with_a_healthy_round_trip_and_logs_it(monkeypatch):
    c, clock, t, fc, ch = _setup()
    _f_live(c); _qf_live(c)
    _coin(c)
    q = _q()
    monkeypatch.setattr(jupiter, "quote", q)
    info = {"sigPx": 3.0e-05}
    r = run(t.f_buy(M, "Cat", "CAT", 3.0e-05, 30000, 20000, info, inst="qf"))
    assert r["status"] in ("open", "pending"), r
    assert len(q.calls) == 2 and info["roundTrip"]["status"] == "pass"
    assert bg.recall(M)["status"] == "pass"


def test_f_buy_skips_a_dead_sell_side_and_an_unknown_quote(monkeypatch):
    for kind in ("f", "hd", "qf"):
        c, clock, t, fc, ch = _setup()
        _f_live(c); _qf_live(c)
        c.s.set("hd.enabled", True, source="t", force=True); c.s.set("hd.mode", "LIVE", source="t", force=True)
        _coin(c)
        monkeypatch.setattr(jupiter, "quote", _q(sell_out=6359))
        info = {"sigPx": 3.0e-05}
        r = run(t.f_buy(M, "Cat", "CAT", 3.0e-05, 150000, 2_000_000, info, inst=kind))
        assert r["status"] == "refused" and r["reason"].startswith("sell-quote check failed") and r["roundtrip"] == "fail", (kind, r)
        assert info["roundTrip"]["status"] == "fail" and _orders(c) == []
        monkeypatch.setattr(jupiter, "quote", _q(buy={"ok": False, "no_route": False, "error": "jupiter 503"}))
        r = run(t.f_buy(M, "Cat", "CAT", 3.0e-05, 150000, 2_000_000, {"sigPx": 3.0e-05}, inst=kind))
        assert r["status"] == "refused" and "unknown, skipped for safety" in r["reason"] and r["roundtrip"] == "unknown", (kind, r)
        assert _orders(c) == []


def test_f_buy_round_trip_off_never_calls_jupiter(monkeypatch):
    c, clock, t, fc, ch = _setup()
    _f_live(c); _qf_live(c)
    c.s.set("desk.min_roundtrip_pct", 0, source="t", force=True)
    _coin(c)
    q = _q(sell_out=1)
    monkeypatch.setattr(jupiter, "quote", q)
    r = run(t.f_buy(M, "Cat", "CAT", 3.0e-05, 30000, 20000, {"sigPx": 3.0e-05}, inst="qf"))
    assert r["status"] in ("open", "pending") and q.calls == []


def test_guard_module_has_no_gmgn_dependency():
    import inspect
    src = inspect.getsource(bg)
    assert "import gmgn" not in src and "GATE" not in src and "jupiter.quote" in src       # Jupiter lite-api only, never the GMGN rate gate


def test_quick_flip_process_blocks_before_any_network_and_stays_silent():
    c, clock, = None, None
    import tests.test_qf_name_guard as ng
    c, clock = ng._setup()
    _coin(c, mint=ng.A, pool_label="fluxbeam")
    q = QF.QuickFlip(c, log_files=False)
    now = time.time()
    r = {"mint": ng.A, "name": "Cat", "symbol": "CAT", "migrated_at": now - 305, "first_seen": now - 200}
    run(q.process(r, now - 5))
    row = c.db.one("SELECT action, reason FROM strat_qf_signals WHERE mint=?", (ng.A,))
    assert row["action"] == "passed" and row["reason"] == "blocked by desk list: fluxbeam pool"
    assert not [m for m in c.notifier.sent if "passed" in m["text"]]          # no push for a blocklist hit


def test_qf_checklist_rows():
    c, *_ = _setup()
    _coin(c, pool_label="fluxbeam")
    r = {"mint": M, "name": "Cat", "symbol": "CAT", "migrated_at": time.time() - 600, "first_seen": time.time() - 500}
    cur = QC.cur_of(c, r, now=time.time())
    rows = {x["id"]: x for x in QC.buy_checks(cur, c.s, QC.desk_of(c))}
    assert rows["blocklist"]["pass"] is False and rows["blocklist"]["value"] == "fluxbeam pool"
    assert rows["roundtrip"]["pass"] is None and rows["roundtrip"]["value"] == "checked at buy"
    assert "80%" in rows["roundtrip"]["needText"]
    sm = QC.summary(list(rows.values()))
    assert sm["canBuy"] is False
    _coin(c)
    bg.remember(M, {"status": "pass", "pct": 97.5})
    cur = QC.cur_of(c, r, now=time.time())
    rows = {x["id"]: x for x in QC.buy_checks(cur, c.s, QC.desk_of(c))}
    assert rows["blocklist"]["pass"] is True and rows["blocklist"]["value"] == "clear"
    assert rows["roundtrip"]["pass"] is True and rows["roundtrip"]["value"] == "97.5% back"
    bg.remember(M, {"status": "fail", "pct": 0.006})
    rows = {x["id"]: x for x in QC.buy_checks(QC.cur_of(c, r, now=time.time()), c.s, QC.desk_of(c))}
    assert rows["roundtrip"]["pass"] is False
    c.s.set("desk.min_roundtrip_pct", 0, source="t", force=True)
    rows = {x["id"]: x for x in QC.buy_checks(QC.cur_of(c, r, now=time.time()), c.s, QC.desk_of(c))}
    assert rows["roundtrip"]["value"] == "off" and rows["roundtrip"]["pass"] is True


def test_dip_checklist_rows_and_feed():
    import strat_f as SF
    c, *_ = _setup()
    P = dict(SF.params(c.s))
    P["rt_min"], P["block_need"] = 80.0, "not on the blocked list: pool fluxbeam"
    cur = {"mc": 1_500_000, "liq": 100000, "blocked": "blocked by desk list: fluxbeam pool", "roundTrip": None}
    rows = {x["id"]: x for x in DC.buy_checks(cur, P)}
    assert rows["blocklist"]["pass"] is False and rows["blocklist"]["value"] == "fluxbeam pool"
    assert rows["roundtrip"]["pass"] is None
    cur = {"mc": 1_500_000, "liq": 100000, "blocked": None, "roundTrip": {"status": "fail", "pct": 0.006}}
    rows = {x["id"]: x for x in DC.buy_checks(cur, P)}
    assert rows["blocklist"]["value"] == "clear" and rows["roundtrip"]["pass"] is False
    assert "blocklist" not in {x["id"] for x in DC.buy_checks({"mc": 1}, SF.params(c.s))}     # callers without guard info are unchanged
