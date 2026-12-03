"""DECISION 157 (owner t890s3262): Wide Dip / Hot Dip skip a buy within desk.near_ath_skip_pct of the all-time high (T873 near-ATH rule)."""
import asyncio, json
import config, near_ath, dip_checks
import strat_f as SF
from tests.helpers import run
from tests.test_a_loop import _o, _yield, M
from tests.test_strat_f import _feed_setup


def test_setting_default_protected_hotloaded_and_off_at_zero():
    c, *_ = _feed_setup("PAPER")[:1]
    assert c.s["desk.near_ath_skip_pct"] == 10.0
    assert "desk.near_ath_skip_pct" in config.PROTECTED and "desk.near_ath_skip_pct" in config.HOTLOAD_PROTECTED
    try:
        c.s.set("desk.near_ath_skip_pct", 5, source="x")
        assert False, "protected: needs force"
    except config.SettingError:
        pass
    c.s.set("desk.near_ath_skip_pct", 0, source="owner-chat t890s3262", force=True)
    assert near_ath.skip_pct(c.s) == 0.0
    c.s.set("desk.near_ath_skip_pct", 10, source="owner-chat t890s3262", force=True)
    assert near_ath.skip_pct(c.s) == 10.0
    assert config.resolve("near ath skip").key == "desk.near_ath_skip_pct"
    other = config.Settings(c.db)                        # a second process changes it: the running one hot-loads it
    other.set("desk.near_ath_skip_pct", 15, source="owner-chat t890s3262", force=True)
    assert "desk.near_ath_skip_pct" in c.s.sync() and c.s["desk.near_ath_skip_pct"] == 15.0


def test_verdict_matches_the_t873_rule_price_at_or_above_ath_x_090_skips():
    # T873 df.py near_high(kind="ath"): px >= H * (1 - X)
    assert near_ath.verdict(90.0, 100.0, [], 10)["status"] == "skip"           # exactly 10% below: skip (>=)
    assert near_ath.verdict(89.99, 100.0, [], 10)["status"] == "pass"
    assert near_ath.verdict(100.0, 100.0, [], 10)["status"] == "skip"
    r = near_ath.verdict(95.0, 100.0, [], 10)
    assert r["status"] == "skip" and r["belowPct"] == 5.0 and r["reason"].startswith("near all-time high")
    assert near_ath.verdict(95.0, 100.0, [], 0)["status"] == "off"
    assert near_ath.verdict(94.0, 100.0, [], 5)["status"] == "pass"           # threshold is the setting, not hardcoded
    # the signal price itself can be a new high (early buy above everything seen): that is the ATH
    r = near_ath.verdict(120.0, 100.0, [], 10)
    assert r["status"] == "skip" and r["athHi"] == 120.0 and r["belowPct"] == 0.0
    # recent candle highs newer than the daily fetch raise the ATH
    r = near_ath.verdict(100.0, 100.0, [(1, 99.0, 150.0)], 10)
    assert r["status"] == "pass" and r["athHi"] == 150.0


def test_unknown_ath_fails_open_and_a_partial_ath_is_never_used_alone():
    r = near_ath.verdict(100.0, None, [(1, 99.0, 100.0)], 10)                 # candle highs only: breakout bar is always near them
    assert r["status"] == "unknown" and near_ath.skip_reason(r) is None
    assert near_ath.verdict(None, 100.0, [], 10)["status"] == "unknown"
    assert near_ath.day_high([]) is None and near_ath.day_high(None) is None
    assert near_ath.day_high([[1, 1, 5, 1, 2, 9], [2, 2, 7, 1, 3, 9], [3, 1, 0, 0, 0, 0], [4, 1, float("nan"), 1, 1, 1]]) == 7.0


def test_checklist_row_text_and_states():
    c0 = _feed_setup("PAPER")[0]
    P = dict(SF.params(c0.s), near_ath_pct=10.0)
    row = {r["id"]: r for r in dip_checks.buy_checks({"nearAth": None}, P)}["nearath"]
    assert row["label"] == "Near all-time high" and row["needText"] == "more than 10% below the all-time high"
    assert row["pass"] is None and row["value"] == "checked at buy"
    skip = near_ath.verdict(95.0, 100.0, [], 10)
    r = {r["id"]: r for r in dip_checks.buy_checks({"nearAth": skip}, P)}["nearath"]
    assert r["pass"] is False and "5.0% below" in r["value"]
    ok = near_ath.verdict(70.0, 100.0, [], 10)
    r = {r["id"]: r for r in dip_checks.buy_checks({"nearAth": ok}, P)}["nearath"]
    assert r["pass"] is True and r["fill"] > 0
    unk = near_ath.verdict(70.0, None, [], 10)
    r = {r["id"]: r for r in dip_checks.buy_checks({"nearAth": unk}, P)}["nearath"]
    assert r["pass"] is None and "not blocking" in r["value"]
    off = {r["id"]: r for r in dip_checks.buy_checks({"nearAth": {"status": "off"}}, dict(P, near_ath_pct=0))}["nearath"]
    assert off["value"] == "off" and off["pass"] is True and off["needText"] == "off"
    assert "nearath" not in [r["id"] for r in dip_checks.buy_checks({}, SF.params(c0.s))]   # older callers see no new row
    assert "nearath" not in dip_checks.ENTRY_IDS                                # a desk gate: unknown never makes a coin 'not ready'


def _no_lag(monkeypatch):
    import sell_guard
    monkeypatch.setattr(sell_guard, "detect_lag_s", lambda info, now=None: 0.0)      # test clocks are synthetic; the lag guard is not under test


def _ath(sf, hi=None, fail=False):
    calls = []

    async def fetch(pool):
        calls.append(pool)
        if fail:
            raise RuntimeError("gecko ohlcv day 429")
        return hi
    sf._ath_fetch = fetch
    return calls



def test_live_signal_within_10pct_of_ath_is_skipped_and_logged(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    _no_lag(monkeypatch)
    c, clock, t, fc, sf = _feed_setup("LIVE")
    b = run(sf.gecko_bars("POOL1"))
    calls = _ath(sf, hi=b[-1][4] * 1.05)                                       # price is ~4.8% under the all-time high
    run(sf.tick())
    r = c.db.one("SELECT * FROM strat_f_signals")
    assert r["action"] == "refused" and r["reason"].startswith("near all-time high"), r["reason"]
    info = json.loads(r["info"])
    assert info["nearAth"]["status"] == "skip" and info["nearAth"]["belowPct"] < 10
    assert not c.db.one("SELECT COUNT(*) n FROM gmgn_orders")["n"]
    assert not [1 for k, bd in fc.calls if k == "swap"]
    assert len(calls) == 1
    assert not [m for m in c.notifier.sent if "skipped" in m["text"].split("\n")[0]]   # logged, no push spam
    f = sf.feed()[0]
    row = {x["id"]: x for x in f["checks"]}["nearath"]
    assert row["pass"] is False and row["needText"] == "more than 10% below the all-time high"
    n = c.db.one("SELECT COUNT(*) n FROM strat_f_signals WHERE reason LIKE 'near all-time high%'")["n"]
    assert n == 1


def test_live_signal_far_below_ath_is_bought_with_the_check_recorded(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    _no_lag(monkeypatch)
    c, clock, t, fc, sf = _feed_setup("LIVE")
    b = run(sf.gecko_bars("POOL1"))
    _ath(sf, hi=b[-1][4] * 2.0)
    run(sf.tick())
    r = c.db.one("SELECT * FROM strat_f_signals")
    assert r["action"] == "bought", r["reason"]
    fi = json.loads(_o(c)["f_info"])
    assert fi["nearAth"]["status"] == "pass" and fi["nearAth"]["belowPct"] > 40


def test_unknown_ath_fails_open_and_still_buys(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    _no_lag(monkeypatch)
    c, clock, t, fc, sf = _feed_setup("LIVE")
    _ath(sf, fail=True)
    run(sf.tick())
    r = c.db.one("SELECT * FROM strat_f_signals")
    assert r["action"] == "bought", r["reason"]
    assert json.loads(_o(c)["f_info"])["nearAth"]["status"] == "unknown"


def test_setting_zero_turns_the_gate_off_without_any_fetch(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    _no_lag(monkeypatch)
    c, clock, t, fc, sf = _feed_setup("LIVE")
    c.s.set("desk.near_ath_skip_pct", 0, source="owner-chat t890s3262", force=True)
    b = run(sf.gecko_bars("POOL1"))
    calls = _ath(sf, hi=b[-1][4] * 1.01)
    run(sf.tick())
    assert c.db.one("SELECT * FROM strat_f_signals")["action"] == "bought"
    assert calls == []
    assert "nearAth" not in json.loads(_o(c)["f_info"])
    assert {x["id"]: x for x in sf.feed()[0]["checks"]}["nearath"]["value"] == "off"


def test_prefetch_dedupes_and_hot_dip_shares_the_cache(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _yield)
    c, clock, t, fc, sf = _feed_setup("LIVE")
    hd = SF.StratF(c, log_files=False, inst="hd", share=sf)
    calls = _ath(sf, hi=5.0)
    hd._ath_fetch = sf._ath_fetch

    async def go():
        coin = {"pool": "POOLX", "mint": "m"}
        sf.ath_prefetch(coin); sf.ath_prefetch(coin); hd.ath_prefetch(coin)
        await asyncio.sleep(0)
        await asyncio.gather(*list(sf._bg))
        hd.ath_prefetch(coin)                                                  # fresh now: no second fetch
        return await hd.near_ath_gate({"pool": "POOLX", "mint": "m", "hist": []}, {"px": 4.9})
    r = run(go())
    assert calls == ["POOLX"] and r["status"] == "skip" and r["athHi"] == 5.0


def test_gecko_day_fetch_parses_the_highest_daily_high():
    c, clock, t, fc, sf = _feed_setup("PAPER")
    seen = []

    class R:
        status_code = 200
        def json(s): return {"data": {"attributes": {"ohlcv_list": [[1, 1, 3, 1, 2, 9], [2, 2, 8, 1, 3, 9], [3, 3, 5, 2, 4, 9]]}}}

    class H:
        def get(self, url, params=None, **k):
            seen.append((url, dict(params))); return None

    class N:
        http = H()
        async def _send(self, req, to, label): return R()
    c.net = N()
    w = {"t": 1_800_000_000.0}
    sf._wall = lambda: w["t"]

    async def adv(sec):
        w["t"] += sec
    sf._sleep = adv
    assert run(sf._ath_fetch("POOL")) == 8.0
    assert seen[0][0].endswith("/pools/POOL/ohlcv/day") and seen[0][1]["limit"] == 1000


def test_gate_and_row_belong_to_wide_dip_and_hot_dip_only(monkeypatch):
    c, clock, t, fc, sf = _feed_setup("PAPER")
    hd = SF.StratF(c, log_files=False, inst="hd", share=sf)
    qf = SF.StratF(c, log_files=False, inst="qf", share=sf)
    assert sf._ath_pct() == 10.0 and hd._ath_pct() == 10.0 and qf._ath_pct() == 0.0
    r = run(qf.near_ath_gate({"pool": "P", "mint": "m", "hist": []}, {"px": 1.0}))
    assert r["status"] == "off"
    sf.refresh_watch(c.clock())
    assert "nearath" in {x["id"] for x in sf.feed()[0]["checks"]}
    qf.watch = dict(sf.watch)
    assert "nearath" not in {x["id"] for x in qf.feed()[0]["checks"]}
