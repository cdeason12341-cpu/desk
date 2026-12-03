import json, qf_guard as q


def test_live_src():
    assert q.live_src("pool:damm_v2") and q.live_src("ws:pumpswap")
    assert not q.live_src("dex") and not q.live_src("gmgn_quote") and not q.live_src(None)
    assert q.tp_allowed("ws:pumpswap") and not q.tp_allowed("dex")


def test_entry_sol_usd():
    assert q.entry_sol_usd({"f_info": json.dumps({"solReserveUsd": 5000, "dexLiq": 1})}) == 5000
    assert q.entry_sol_usd({"f_info": json.dumps({"dexLiq": 26508.88})}) == 26508.88 / 2
    assert q.entry_sol_usd({"f_info": None}) is None


def test_healthy_never_drains():
    st = {}
    for i in range(20):
        assert q.drain_check(st, 100 + i * 5, "ws:pumpswap", 4000.0, 8000.0) is None


def test_two_sources_one_tick():
    st = {}
    q.drain_check(st, 0, "ws:pumpswap", 4000.0, 8000.0)
    assert "pool price lost" in q.drain_check(st, 5, "dex", 0.01, 8000.0)


def test_one_source_needs_two_ticks():
    st = {}
    q.drain_check(st, 0, "pool:x", None, 8000.0)
    assert q.drain_check(st, 5, "dex", None, 8000.0) is None          # first tick: not confirmed
    assert q.drain_check(st, 6, "dex", None, 8000.0) is None          # too close to the first
    assert "2 ticks" in q.drain_check(st, 10, "dex", None, 8000.0)


def test_blip_resets():
    st = {}
    q.drain_check(st, 0, "pool:x", None, 8000.0)
    assert q.drain_check(st, 5, "dex", None, 8000.0) is None
    assert q.drain_check(st, 10, "pool:x", None, 8000.0) is None       # pool back: state reset
    assert q.drain_check(st, 15, "dex", None, 8000.0) is None          # a new first tick, not confirmed


def test_liq_only_two_ticks():
    st = {}
    assert q.drain_check(st, 0, "pool:damm_v2", 1.0, 13000.0) is None
    assert "SOL side" in q.drain_check(st, 5, "pool:damm_v2", 1.0, 13000.0)


def test_no_pool_ever_is_not_a_drain():
    st = {}
    for i in range(5):
        assert q.drain_check(st, i * 5, "dex", None, 8000.0) is None   # unsupported pool type: dex all along


def test_floor_scales_with_entry():
    st = {}
    q.drain_check(st, 0, "pool:x", 900.0, 20000.0)
    assert q.drain_check(st, 5, "pool:x", 900.0, 20000.0)               # 900 < 10% of 20k
    st = {}
    q.drain_check(st, 0, "pool:x", 900.0, 5000.0)
    assert q.drain_check(st, 5, "pool:x", 900.0, 5000.0) is None        # 900 > 10% of 5k
