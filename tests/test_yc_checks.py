"""DECISION 162 (owner t907u): Young Coin buy checklist. Display only: nothing here may touch a buy, a setting or a mode."""
import json, time
import strat_f as _f
import young_coin as Y
import yc_checks as YC
from tests.helpers import make_ctx

M = "MintYC1111111111111111111111111111111111pump"


def _ctx():
    c, _ = make_ctx(**{"yc.enabled": True, "yc.mode": "LIVE"})
    c.db.c.executescript(Y.SCHEMA)
    c.db.c.executescript(_f.YC.schema())
    c.clock = time.time                      # the helper ctx has a fixed clock; these rows are stamped with the real one
    return c


def _coin(c, mint=M, label="pump-amm", mig=None, surge=True):
    now = time.time()
    mig = (now - 600) if mig is None else mig
    c.db.x("INSERT OR REPLACE INTO coins(mint,name,symbol,pool,pool_label,migrated_at,first_seen) VALUES(?,?,?,?,?,?,?)",
           (mint, "Cat", "CAT", "pool1", label, mig, mig + 5))
    if surge:
        c.db.x("INSERT INTO surges(ts,mint,pct,mc_from,mc_to,secs,window_s,status,night) VALUES(?,?,?,?,?,?,?,?,?)",
               (mig + 60, mint, 30, 1, 2, 30, 60, "new", c.night))
    return mig


def _eval(c, mint, result, reason, **kw):
    mig = time.time() - 600
    c.db.x("INSERT INTO ypc_evals(ts,mint,name,decision_ts,sig_ts,result,reason,liq,sig_px,buy_share,top10,bundle_pct,dev_pct,flags_known,detail)"
           " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
           (time.time(), mint, "Cat", mig + 300, mig + 330, result, reason, kw.get("liq"), kw.get("sig_px"), kw.get("buy_share"),
            kw.get("top10"), kw.get("bundle"), kw.get("dev"), 0, json.dumps(kw.get("detail") or {})))


def _sig(c, mint, action, reason, info=None):
    c.db.x("INSERT INTO strat_yc_signals(ts,night,mint,name,bar_ts,px,mc,liq_est,lag_s,mode,action,reason,order_id,info) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
           (time.time(), c.night, mint, "Cat", time.time() - 100, 1e-5, 300000, 45000, 5, "LIVE", action, reason, 9 if action == "bought" else None,
            json.dumps(info) if info else None))


def by_id(rows):
    return {r["id"]: r for r in rows}


def test_order_is_signal_then_live_and_numbered():
    ids = [g[0] for g in YC.GATES]
    assert ids[:15] == ["mig", "surge", "found", "sol", "pool", "liq", "audit", "mint", "freeze", "top10", "bundle", "dev", "share", "ontime", "liq2"]
    assert ids[15:18] == ["live_on", "blocklist", "pair"] and ids[-1] == "final" and len(set(ids)) == len(ids) == 33
    # f_buy runs the roundtrip before the caps (slots / night / reserve)
    assert ids.index("roundtrip") < ids.index("slots") < ids.index("night") < ids.index("reserve")


def test_thresholds_are_the_code_constants_and_live_settings():
    c = _ctx()
    ru = YC.rules_of(c.s)
    assert (ru["minLiqUsd"], ru["minBuyShare"], ru["top10Max"], ru["bundleMax"], ru["devMax"], ru["lateS"], ru["delayS"]) == \
        (Y.MIN_LIQ_USD, Y.MIN_BUY_SHARE, Y.TOP10_MAX, Y.BUNDLE_MAX, Y.DEV_MAX, Y.LATE_S, Y.DELAY_S)
    assert (ru["tradeUsd"], ru["maxOpen"], ru["maxEntrySlipPct"], ru["maxLossUsd"], ru["dipReserveUsd"], ru["tpPct"]) == (10, 3, 4, 50, 200, 12)
    c.s.set("yc.max_open", 2, source="t", force=True)
    assert YC.rules_of(c.s)["maxOpen"] == 2


def test_eval_stop_maps_every_reason_young_coin_writes():
    f = YC.eval_stop
    assert f("paper_buy", "tp12+tp20") == ([], True) and f("skip", "guard: fill +4.0% vs signal") == ([], True)
    assert f("skip", "books blocked (kill / max open)") == ([], True)
    assert f("skip", "late 416s") == (["found"], False) and f("skip", "late 150s", 0.8) == (["ontime"], False)
    assert f("skip", "pool: empty reserves")[0] == ["pool"] and f("skip", "error Unsupported")[0] == ["pool"]
    assert f("skip", "liquidity $11,657")[0] == ["liq"] and f("skip", "liquidity $20,000 at signal")[0] == ["liq2"]
    assert f("skip", "mint authority not revoked")[0] == ["mint"] and f("skip", "freeze authority not revoked")[0] == ["freeze"]
    assert f("skip", "authorities unknown")[0] == ["mint", "freeze"] and f("skip", "audit failed")[0] == ["audit"]
    assert f("skip", "top10 41%")[0] == ["top10"] and f("skip", "bundles 22%")[0] == ["bundle"] and f("skip", "dev holds 9%")[0] == ["dev"]
    assert f("skip", "buy share 39% (gecko)")[0] == ["share"] and f("skip", "no buy-share data")[0] == ["share"]


def test_live_stop_maps_every_refusal_text():
    f = YC.live_stop
    assert f("bought", "open") is None and f("off", "Young Coin LIVE is off or not LIVE") == "live_on"
    assert f("passed", "blocked by desk list: fluxbeam pool") == "blocklist"
    assert f("passed", "no DexScreener pair yet (cannot check liquidity): skipped") == "pair"
    assert f("passed", "DexScreener liquidity $0 (pool drained)") == "dexliq"
    assert f("passed", "already held in the wallet by another strategy") == "held" and f("passed", "A2.0 traded it tonight (A2.0 has priority)") == "held"
    assert f("passed", "already traded by Quick Flip in the last 24h") == "rebuy"
    assert f("passed", "halted") == "halt"
    assert f("passed", "Young Coin is off for the day: lost $50.00 of its $50 daily limit (resets 8 AM CT)") == "kill"
    assert f("passed", "GMGN rate-limit ban, no requests until 9:00 PM") == "gate"
    assert f("passed", "DexScreener is 41% off the on-chain pool price (dex=1, pool=1.4)") == "dexpool"
    assert f("passed", "price ran 6.0% above the signal price (limit 4%): skipped") == "slip"
    assert f("passed", "price ran 5.0% above the signal price right before the swap (limit 4%): skipped") == "final"
    assert f("passed", "sell-quote check failed: no sell route on Jupiter") == "roundtrip"
    assert f("passed", "0/3 YC LIVE positions already open (max 3 at once)".replace("0/3", "3/3")) == "slots"
    assert f("passed", "night ticket cap reached (300/300)") == "night"
    assert f("passed", "keeping $200 of the wallet free for Hot Dip / Wide Dip (would leave $150.00)") == "reserve"
    assert f("passed", "something new") == "other"


def test_signal_stop_marks_later_checks_not_reached():
    c = _ctx()
    _coin(c)
    _eval(c, M, "skip", "liquidity $11,657", liq=11657.0)
    row = YC.feed(c)[0]
    r = by_id(row["checks"])
    assert row["state"] == "skipped" and "Pool liquidity" in row["why"] and "$11,657" in row["why"]
    assert r["liq"]["pass"] is False and r["liq"]["value"] == "$11,657" and "30,000" in r["liq"]["needText"]
    assert [r[i]["pass"] for i in ("mig", "surge", "found", "sol", "pool")] == [True] * 5
    assert all(r[i]["pass"] is None and r[i]["value"] == "not reached" for i in ("audit", "share", "live_on", "final"))
    assert row["summary"]["failed"] == 1 and not row["ready"]
    assert row["checks"][0].get("stage") == YC.SIGNAL and by_id(row["checks"])["live_on"].get("stage") == YC.LIVE


def test_buy_share_and_flags_show_the_coins_number():
    c = _ctx()
    _coin(c)
    _eval(c, M, "skip", "buy share 39% (gecko)", liq=45000.0, buy_share=0.39, detail={"share_src": "gecko"})
    r = by_id(YC.feed(c)[0]["checks"])
    assert r["share"]["pass"] is False and r["share"]["value"] == "39% (gecko)" and "60%" in r["share"]["needText"]
    assert r["liq"]["pass"] is True and r["mint"]["pass"] is True and r["freeze"]["pass"] is True
    assert r["top10"]["pass"] is True and "unknown" in r["top10"]["value"]            # unknown holder data passes by design
    assert r["live_on"]["pass"] is None


def test_bought_row_has_all_checks_passed_with_recorded_numbers():
    c = _ctx()
    _coin(c)
    _eval(c, M, "paper_buy", "tp12+tp20", liq=56300.0, buy_share=0.85, detail={"share_src": "gecko", "late_s": 146.3})
    info = {"dexPx": 0.0005435, "dexLiq": 51578.95, "preBuyPx": 0.000623, "preBuySlipPct": 0.38, "liqTicket": 10.0, "finalSlipPct": 0.38,
            "roundTrip": {"status": "pass", "pct": 97.95, "min": 80.0}, "mc": 543494.0}
    _sig(c, M, "bought", "open", info)
    assert all(x["mint"] != M for x in YC.feed(c))          # DECISION 167 (owner t923u): a bought coin leaves the watch list
    ev = c.db.one("SELECT * FROM ypc_evals WHERE mint=?", (M,))
    sg = c.db.one("SELECT * FROM strat_yc_signals WHERE mint=?", (M,))
    row = YC.build_one(c, YC.rules_of(c.s), M, "Cat", ev, sg, time.time())
    r = by_id(row["checks"])
    assert row["state"] == "bought" and row["ready"] and row["summary"]["failed"] == 0 and row["summary"]["known"] == len(YC.GATES)
    assert r["share"]["value"] == "85% (gecko)" and r["found"]["value"].startswith("146s")
    assert r["slip"]["value"] == "+0.38% vs signal" and r["roundtrip"]["value"] == "98.0% back" and r["ticket"]["value"] == "$10 ticket"
    assert r["dexpool"]["value"].startswith("+14.6%") and r["dexpool"]["pass"] is True
    assert r["liq2"]["value"] == "$56,300" and r["lag"]["value"].startswith("off")


def test_live_refusal_stops_at_that_check_and_signal_checks_pass():
    c = _ctx()
    _coin(c)
    _eval(c, M, "paper_buy", "tp12+tp20", liq=40000.0, buy_share=0.7, detail={"share_src": "gecko", "late_s": 20})
    _sig(c, M, "passed", "sell-quote check failed: no sell route on Jupiter", {"dexPx": 1e-5, "dexLiq": 40000, "preBuyPx": 1e-5, "preBuySlipPct": 0.1,
                                                                              "roundTrip": {"status": "fail", "pct": 0.0, "min": 80.0}})
    row = YC.feed(c)[0]
    r = by_id(row["checks"])
    assert row["state"] == "passed" and r["roundtrip"]["pass"] is False and "Sell-quote" in row["why"]
    assert r["slip"]["pass"] is True and r["dexpool"]["pass"] is True and r["slots"]["pass"] is None and r["final"]["value"] == "not reached"
    assert all(r[i]["pass"] is True for i in YC.SIGNAL_IDS)


def test_unclassified_refusal_adds_an_other_row_not_a_wrong_check():
    c = _ctx()
    _coin(c)
    _eval(c, M, "paper_buy", "tp12+tp20", liq=40000.0, buy_share=0.7, detail={"late_s": 5})
    _sig(c, M, "passed", "brand new refusal text", {"dexPx": 1e-5})
    row = YC.feed(c)[0]
    assert row["checks"][-1]["id"] == "other" and row["checks"][-1]["pass"] is False and "brand new" in row["checks"][-1]["value"]


def test_watching_row_waits_for_the_five_minute_mark_and_is_not_evaluated_yet():
    c = _ctx()
    _coin(c, mig=time.time() - 120)
    ru = YC.rules_of(c.s)
    w = YC.watching(c, ru)
    assert len(w) == 1 and w[0]["state"] == "watching" and "5-minute" in w[0]["why"]
    r = by_id(w[0]["checks"])
    assert r["mig"]["pass"] is True and r["surge"]["pass"] is True and r["found"]["pass"] is None and r["liq"]["value"] == "not reached"
    _coin(c, mint="NoSurge" + "1" * 30 + "pump", surge=False, mig=time.time() - 100)       # no desk surge: never evaluated, not listed
    assert len(YC.watching(c, ru)) == 1
    _eval(c, M, "skip", "liquidity $5,000", liq=5000.0)
    assert YC.watching(c, ru) == []                                                       # evaluated coins leave the watch list


def test_funnel_counts_last_24h_and_where_coins_stopped():
    c = _ctx()
    for i, (res, why) in enumerate([("skip", "liquidity $1"), ("skip", "liquidity $2"), ("skip", "late 400s"), ("paper_buy", "tp12+tp20")]):
        m = f"M{i}" + "1" * 38 + "pump"
        _coin(c, mint=m)
        _eval(c, m, res, why)
    _sig(c, "M3" + "1" * 38 + "pump", "bought", "open")
    f = YC.funnel(c, YC.rules_of(c.s))
    assert (f["migrated"], f["surged"], f["evaluated"], f["cleared"], f["bought"]) == (4, 4, 4, 1, 1)
    assert f["stops"][0]["id"] == "liq" and f["stops"][0]["n"] == 2 and f["stops"][1]["id"] == "found"


def test_desk_checks_and_payload_never_raise_and_change_nothing():
    c = _ctx()
    before = (c.s["yc.enabled"], c.s["yc.mode"], c.s["yc.max_open"], c.s["yc.trade_usd"], c.s["yc.tp_pct"])
    p = YC.payload(c)
    assert {x["id"] for x in p["deskChecks"]} >= {"live_on", "kill", "slots", "halt", "gate"}
    assert by_id(p["deskChecks"])["live_on"]["pass"] is True and by_id(p["deskChecks"])["slots"]["pass"] is True
    assert [x["id"] for x in p["checkOrder"]] == [g[0] for g in YC.GATES]
    assert before == (c.s["yc.enabled"], c.s["yc.mode"], c.s["yc.max_open"], c.s["yc.trade_usd"], c.s["yc.tp_pct"])
    assert c.db.one("SELECT COUNT(*) n FROM gmgn_orders")["n"] == 0


def test_scorecard_merges_the_checklist_into_the_live_book():
    import young_coin_live as ycl
    c = _ctx()
    _coin(c)
    _eval(c, M, "skip", "liquidity $11,657", liq=11657.0)
    d = ycl.scorecard(c)
    assert d["key"] == "yc" and d["feed"] and d["feed"][0]["checks"] and d["deskChecks"] and d["funnel"]["evaluated"] == 1
    json.dumps(d)                                                                          # JSON-safe
    assert d["ycRules"]["minLiqUsd"] == 30000.0 and d["checkOrder"][0]["id"] == "mig"


def test_found_in_time_before_the_mark_is_not_a_negative_number():
    ru = YC.rules_of(_ctx().s)
    rows = by_id(YC.coin_checks({"stops": [], "upto": "found", "late_s": -50.0, "inferred": True}, ru))
    assert rows["found"]["value"] == "checked before the mark" and rows["found"]["pass"] is True
    rows = by_id(YC.coin_checks({"stops": ["found"], "upto": "found", "late_s": 416.0, "stop_value": {"found": "416s after the 5-min mark"}}, ru))
    assert rows["found"]["pass"] is False and rows["found"]["value"].startswith("416s")


def test_watch_list_drops_bought_closed_and_stale_coins():
    """DECISION 167 (owner t923u / t925u): bought coins (open or closed, any day) and entries past the window never stay listed."""
    c = _ctx()
    old = "MintOLD1111111111111111111111111111111pump"
    sold = "MintSOLD111111111111111111111111111111pump"
    fresh = "MintNEW1111111111111111111111111111111pump"
    _coin(c, old, mig=time.time() - 86400)
    _eval(c, old, "skip", "liquidity $12,000 < $30,000", liq=12000.0)
    c.db.x("UPDATE ypc_evals SET ts=? WHERE mint=?", (time.time() - 86000, old))
    _coin(c, sold, mig=time.time() - 400)
    _sig(c, sold, "bought", "open")
    c.db.x("INSERT INTO gmgn_orders(ts,night,mode,mint,status,a_kind,pnl_usd,closed_at) VALUES(?,?,?,?,?,?,?,?)",
           (time.time(), c.night, "LIVE", sold, "closed", "yc", 0.7, time.time()))
    _coin(c, fresh, mig=time.time() - 400)
    _eval(c, fresh, "skip", "liquidity $12,000 < $30,000", liq=12000.0)
    mints = [x["mint"] for x in YC.feed(c)]
    assert mints == [fresh]
    assert all(x["mint"] != sold for x in YC.watching(c, YC.rules_of(c.s)))
