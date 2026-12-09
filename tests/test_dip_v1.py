"""DECISION 200: DIP_V1 paper dip-buy logic (no network, no real orders)."""
import asyncio, os, sys, tempfile, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DIP_DB", ":memory:")
import dip_v1 as D

NOW = 1_800_000_000.0


def series(pts, k=1000.0):
    """pts: [(minutes_ago, px)] -> [(ts, px, k, liq)] ascending."""
    return [(NOW - m * 60, px, k, 200000.0) for m, px in sorted(pts, reverse=True)]


def dump_series():
    pts = [(m, 1.0) for m in range(60, 25, -1)]            # flat 1.0 for 35 min
    pts += [(24, 1.0), (22, 0.95), (20, 0.88), (16, 0.82), (10, 0.76), (6, 0.75), (2, 0.78)]
    return series(pts)


def test_find_dip_drop_and_timing():
    d = D.find_dip(dump_series(), NOW)
    assert abs(d["drop_pct"] - 25.0) < 0.01 and d["hi"] == 1.0 and d["low"] == 0.75
    assert d["dump_s"] == (24 - 6) * 60 or abs(d["dump_s"] - 18 * 60) <= 60
    assert abs(d["now_drop_pct"] - 22.0) < 0.01


def test_short_history_is_not_a_dip():
    s = series([(m, 1.0) for m in range(20, 0, -1)] + [(0, 0.7)])
    assert D.find_dip(s, NOW)["short_history"] is True
    assert D.find_dip(s[:3], NOW) is None


def test_k_change_ignores_price_drop_flags_lp_pull():
    s = dump_series()
    assert abs(D.k_change(s, NOW - 24 * 60, NOW)) < 1e-9                  # selling alone leaves k flat
    pulled = [(t, p, k * (0.7 if t > NOW - 400 else 1.0), l) for t, p, k, l in s]
    assert D.k_change(pulled, NOW - 24 * 60, NOW) < -15
    assert D.k_change([(t, p, None, l) for t, p, k, l in s], NOW - 24 * 60, NOW) is None   # unobserved, not guessed


def oh(vols, start_min=70):
    return {int(NOW // 60 * 60) - (start_min - i) * 60: dict(v=v) for i, v in enumerate(vols)}


def test_dump_features_and_reasons():
    hi_ts = NOW - 24 * 60
    vols = [100.0] * 60 + [300.0, 900.0, 500.0, 200.0, 150.0, 100.0, 80.0, 60.0, 50.0, 40.0]   # peak 900 vs 30-min mean 100
    ohl = oh(vols, 70)
    pk = max(ohl, key=lambda m: ohl[m]["v"])
    trades = [dict(ts=pk + 5 + i, usd=10.0, side="sell" if i % 4 else "buy") for i in range(100)]   # 75% sells
    f = D.dump_features(ohl, trades, pk - 60, NOW)
    assert f["peak_vol"] == 900.0 and abs(f["vol_x"] - 900 / ((29 * 100 + 300) / 30)) < 0.01
    assert f["sell_share"] == 75.0 and f["trade_cov"] == "full"
    assert D.dump_reasons(f, 25.0, 600, -2.0) == []
    assert "sell_share_low" in D.dump_reasons(dict(f, sell_share=40.0), 25.0, 600, -2.0)
    assert "vol_x_low" in D.dump_reasons(dict(f, vol_x=1.4), 25.0, 600, -2.0)
    assert "lp_pull" in D.dump_reasons(f, 25.0, 600, -16.0)
    assert "liq_k_unobserved" in D.dump_reasons(f, 25.0, 600, None)
    assert "drop_gt40_rug" in D.dump_reasons(f, 41.0, 600, -2.0)
    assert "drop_gt30" in D.dump_reasons(f, 33.0, 600, -2.0) and "drop_gt40_rug" not in D.dump_reasons(f, 33.0, 600, -2.0)
    assert "slow_bleed_gt30m" in D.dump_reasons(f, 25.0, 31 * 60, -2.0)
    assert "sell_share_unobserved" in D.dump_reasons(D.dump_features(ohl, [], pk - 60, NOW), 25.0, 600, -2.0)


def test_volume_baseline_needs_30_min_of_history():
    f = D.dump_features(oh([50.0, 800.0, 100.0], 3), [], NOW - 600, NOW)
    assert f["peak_vol"] == 800.0 and f["avg30"] is None and f["vol_x"] is None      # list does not reach back: unobserved


def test_quiet_check():
    m = int(NOW // 60 * 60)
    def tr(vol_a, vol_b, buy_frac):
        out = []
        for base, v in ((m - 120, vol_a), (m - 60, vol_b)):
            for i in range(10):
                out.append(dict(ts=base + i * 5, usd=v / 10, side="buy" if i < buy_frac * 10 else "sell"))
        return out
    ok, why, info = D.quiet_check(tr(300, 200, 0.6), NOW + 0, 900.0)
    assert ok is True and info["bar_vols"] == [300.0, 200.0]
    assert D.quiet_check(tr(300, 500, 0.6), NOW, 900.0)[:2] == (False, "bars_not_quiet")      # 500 >= 50% of 900
    assert D.quiet_check(tr(300, 200, 0.3), NOW, 900.0)[:2] == (False, "buy_share_low")
    assert D.quiet_check(tr(300, 200, 0.6)[10:], NOW, 900.0)[:2] == (None, "trades_not_covering")
    assert D.quiet_check([], NOW, 900.0)[:2] == (None, "trades_unobserved")
    assert D.quiet_check(tr(300, 200, 0.6), NOW, None)[:2] == (None, "peak_unobserved")


def test_trigger_price_rules():
    c = dict(low=0.75, low_ts=NOW - 5 * 60)
    assert D.trigger_ready(c, 0.77, NOW) == (True, "ok")
    assert D.trigger_ready(c, 0.755, NOW) == (False, "not_off_low")                  # < 1% off the low
    assert D.trigger_ready(dict(low=0.75, low_ts=NOW - 100), 0.78, NOW) == (False, "wait_bars")   # < 2 completed bars
    assert D.trigger_ready(dict(low=0.75, low_ts=NOW - 21 * 60), 0.78, NOW) == (False, "giveup")  # 20 min after the low


def test_exit_profiles():
    t0 = NOW
    x = D.DipExit("X1", 1.0, t0)
    assert x.step(1.05, t0 + 1) is None and x.step(1.10, t0 + 2)[0] == "tp"
    assert D.DipExit("X1", 1.0, t0).step(0.92, t0 + 1)[0] == "stop"
    x = D.DipExit("X2", 1.0, t0)
    assert x.step(1.14, t0 + 1) is None and x.step(1.15, t0 + 2)[0] == "tp"
    assert D.DipExit("X2", 1.0, t0).step(0.90, t0 + 1)[0] == "stop"
    assert D.DipExit("X2", 1.0, t0).step(0.93, t0 + 1) is None                      # -7% is inside X2's -10%
    x = D.DipExit("X3", 1.0, t0)                                                     # trail armed at +8%, 4% trail, -10% stop
    assert x.step(1.08, t0 + 1) is None and x.armed                                  # arming tick never sells
    assert x.step(1.20, t0 + 2) is None
    assert x.step(1.17, t0 + 3) is None                                              # 2.5% under the peak
    r = x.step(1.145, t0 + 4)
    assert r[0] == "trail" and r[1] == 1.145                                         # fills at the OBSERVED price, not 1.152
    assert D.DipExit("X3", 1.0, t0).step(0.89, t0 + 1) == ("stop", 0.89)             # gap through the stop fills at 0.89
    hi, lo = 1.0, 0.75
    tp, sl = D.x4_levels("X4", hi, lo, 0.78)
    assert abs(tp - 0.875) < 1e-9 and abs(sl - 0.7275) < 1e-9                         # 50% retrace; dump low - 3%
    x = D.DipExit("X4", 0.78, t0, tp, sl)
    assert x.step(0.80, t0 + 1) is None and x.step(0.88, t0 + 2)[0] == "tp_retrace"
    assert D.DipExit("X4", 0.78, t0, tp, sl).step(0.72, t0 + 1)[0] == "stop_new_low"
    for p in D.PROFILES:
        assert D.DipExit(p, 0.8, t0, tp, sl).step(0.8, t0 + D.MAX_HOLD_S)[0] == "max_hold"   # 60 min max hold
        assert D.DipExit(p, 0.8, t0, tp, sl).step(0.8, t0 + D.MAX_HOLD_S - 1) is None


def test_random_baseline_matching_and_x4_translation():
    assert D.age_bucket(2000) == 0 and D.age_bucket(20000) == 1 and D.age_bucket(60000) == 2
    assert D.liq_bucket(150000) == 0 and D.liq_bucket(500000) == 1 and D.liq_bucket(5e6) == 2
    tp, sl = D.random_profile_levels(1.0, 0.75, 0.78, 2.0)       # same percent moves applied to a $2 coin
    assert abs(tp / 2.0 - 0.875 / 0.78) < 1e-9 and abs(sl / 2.0 - 0.7275 / 0.78) < 1e-9


class FakeNet:
    class G:
        def __init__(s): s.stamps, s.pause_until, s.per_min, s.gap, s.last = [], 0.0, 8, 4.0, 0.0
    def __init__(s): s.g = {"gt": s.G()}


class FakeM:
    def __init__(s):
        s.net, s.safety, s.quotes = FakeNet(), {}, 0
    async def ds_pairs(s, pairs, wait=True): return []
    async def safety_check(s, mint, liq): s.safety[mint] = {"dec": 6}; return {"ok": True, "why": "ok"}
    async def quote_buy(s, mint, usd, dec, wait=True): return {"px": 0.78 * 1.01, "tokens": usd / 0.7878, "impact_pct": 1.0, "raw": 1}
    async def quote_sell(s, mint, raw, dec, wait=True): return {"px": 0.8, "usd": 20, "impact_pct": 1.0}


def mk_dip():
    D.MIN_HIST_MIN = 45.0
    return D.Dip(FakeM(), D.open_db(":memory:"))


def uni_row(mint="MINT1", px=1.0, age=3 * 1440, liq=200000, mc=900000):
    return dict(mint=mint, symbol="DIPCOIN", pair="PAIR1", px=px, liq=liq, mc=mc, lb=1e4, lq=1.0, created=NOW - age * 60, v5=1, b5=1, s5=1)


def test_universe_filters():
    d = mk_dip()
    rows = {"OLD": uni_row("OLD"), "YOUNG": uni_row("YOUNG", age=600), "THIN": uni_row("THIN", liq=50000), "SMALLMC": uni_row("SMALLMC", mc=100000)}
    d.on_rows(rows, {}, NOW)
    assert set(d.uni) == {"OLD"} and d.keep_mints() == ["OLD"]


def test_full_flow_dump_then_entry_paper_only():
    async def go():
        D.DELAYS = (0.0,)
        d = mk_dip()
        d.now = lambda: NOW
        m = "MINT1"
        d.uni[m] = dict(uni_row(m), seen=NOW)
        d.uni["MINT2"] = dict(uni_row("MINT2", px=2.0), pair="PAIR2", seen=NOW)
        d.series[m] = [(NOW - 60 * 60 + i * 60, 1.0, 100.0, 200000.0) for i in range(0, 51)]      # flat 1.0, last point NOW-10m
        async def ohlcv(pa):
            return oh([100.0] * 60 + [200.0, 1000.0, 600.0, 300.0, 200.0, 150.0, 100.0, 80.0, 60.0, 50.0], 70)
        pk = int(NOW // 60 * 60) - 9 * 60
        async def trades(pa):
            return [dict(ts=pk - 900 + i * 4, usd=10.0, side="sell" if i % 5 else "buy") for i in range(300)]
        d.gt_ohlcv, d.gt_trades = ohlcv, trades
        row = uni_row(m, px=0.78)
        row["age_min"] = 3 * 1440
        d.on_tick(row, NOW - 5, "uni")
        assert m in d.cands and d.cands[m]["status"] == "need_data"
        await asyncio.sleep(0.05)
        c = d.cands.get(m)
        assert c is not None and c["status"] == "wait", d.con.execute("SELECT status, reasons FROM cands").fetchall()
        assert c["sell_share"] > 60 and c["vol_x"] > 2 and 20 <= c["drop_pct"] <= 30 and c["peak_vol"] == 1000.0
        # 5 min later: selling has dried up (bars far under 50% of the 1000 peak), buys >= 50%, price 2.5% off the low
        t1 = NOW + 5 * 60
        d.now = lambda: t1
        m1 = int(t1 // 60 * 60)
        async def quiet(pa):
            return [dict(ts=m1 - 130 + i * 5, usd=20.0, side="buy" if i % 3 else "sell") for i in range(28)]
        d.gt_trades = quiet
        d.series[m].append((t1 - 30, 0.80, 100.0, 200000.0))
        c["last_chk"] = 0
        d.advance(c, dict(uni_row(m, px=0.80), px=0.80), t1)
        await asyncio.sleep(0.2)
        st = d.con.execute("SELECT status, trig_px FROM cands WHERE id=?", (c["id"],)).fetchone()
        assert st[0] == "triggered" and st[1] == 0.80
        ent = d.con.execute("SELECT book, status, reject_why FROM entries").fetchall()
        assert sorted(e[0] for e in ent) == ["dip", "random"] and all(e[1] == "filled" for e in ent), ent
        pos = d.con.execute("SELECT book, profile, usd FROM positions").fetchall()
        assert len(pos) == 2 * len(D.PROFILES) and all(p[2] == 25.0 for p in pos)
        assert d.trk[m][0] == c["id"]                                                  # 60-min follow-up registered
        # cooldown: a second trigger for the same coin inside 60 min makes no new entry
        c2 = dict(c, status="wait"); d.cands[m] = c2
        await d.on_trigger(c2, 0.8, t1 + 60, {})
        assert d.con.execute("SELECT COUNT(*) FROM positions").fetchone()[0] == len(pos)
        assert d.con.execute("SELECT reject_why FROM entries ORDER BY id DESC LIMIT 1").fetchone()[0] == "cooldown_60m"
        D.DELAYS = (3.0, 10.0)
    asyncio.run(go())


def test_new_low_resets_and_rug_cancels():
    async def go():
        d = mk_dip()
        d.now = lambda: NOW
        m = "MINT1"
        c = dict(id=d.con.execute("INSERT INTO cands(ts, mint) VALUES(?, ?)", (NOW, m)).lastrowid, mint=m, status="wait", hi=1.0, hi_ts=NOW - 600,
                 low=0.75, low_ts=NOW - 300, busy=False, tries=3, last_chk=0.0, drop_pct=25.0)
        d.cands[m] = c
        d.series[m] = [(NOW - 5, 0.74, None, None)]
        d.advance(c, dict(px=0.74), NOW)
        assert c["low"] == 0.74 and c["low_ts"] == NOW and c["tries"] == 0                 # new low restarts the quiet-down clock
        d.advance(c, dict(px=0.58), NOW + 1)                                               # -42%: rug-size -> cancelled, tracked
        assert c["status"] == "cancelled" and m not in d.cands and m in d.trk
    asyncio.run(go())


def test_scorecard_shape_and_net():
    path = tempfile.mktemp(suffix=".db")
    con = D.open_db(path)
    now = time.time()
    for i, (gross, status) in enumerate(((3.0, "closed"), (-2.0, "closed"), (0.0, "open"))):
        D.ins(con, "positions", dict(book="dip", delay_s=D.DELAYS[0], profile="X1", mint=f"M{i}", symbol=f"S{i}", usd=25.0, tokens=1,
                                     entry_ts=now - 600, entry_px=1.0, exit_ts=now - 60 if status == "closed" else None, exit_reason="tp",
                                     proceeds_usd=25.0 + gross, gross_usd=gross, fixed_fee_usd=0.34, platform_fee_usd=0.5, status=status,
                                     hour_ct=1))
    D.ins(con, "positions", dict(book="random", delay_s=D.DELAYS[0], profile="X1", mint="R", symbol="R", usd=25.0, entry_ts=now, status="closed",
                                 gross_usd=100.0, proceeds_usd=125.0, exit_ts=now, fixed_fee_usd=0, platform_fee_usd=0))
    sc = D.scorecard_paper(now - 3600, db_path=path)
    assert sc["name"] == "Dip (paper)" and sc["live"] is False and sc["status"] == "paper"
    assert sc["today"]["trades"] == 2 and len(sc["open"]) == 1 and sc["profiles"]["X1"]["open"] == 1
    n1 = 3.0 - 0.34 - 0.5 - 0.025 * (25 + 28)
    n2 = -2.0 - 0.34 - 0.5 - 0.025 * (25 + 23)
    assert abs(sc["today"]["netUsd"] - round(n1 + n2, 2)) < 0.011                    # the random baseline row never counts
    assert D.scorecard_paper(0, db_path="/nonexistent/x.db")["today"]["trades"] == 0  # never raises
    os.unlink(path)


def test_settings_configurable_and_paper_only():
    import ast
    src = open(D.__file__).read()
    mods = set()
    for n in ast.walk(ast.parse(src)):
        if isinstance(n, ast.Import):
            mods |= {a.name.split(".")[0] for a in n.names}
        elif isinstance(n, ast.ImportFrom):
            mods.add((n.module or "").split(".")[0])
    assert mods <= {"__future__", "asyncio", "json", "math", "os", "random", "sqlite3", "statistics", "time", "logging", "datetime", "zoneinfo"}, mods
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    for bad in ("sendTransaction", "signTransaction", "keypair", "HELIUS", "api.gmgn", "notifier", "webpush"):
        assert bad not in code, bad
    for k in ("DIP_USD", "DIP_MIN_LIQ", "DIP_MIN_DROP", "DIP_MAX_DROP", "DIP_SELL_SHARE", "DIP_MAX_OPEN", "DIP_DELAYS", "DIP_PROFILES"):
        assert k in src
