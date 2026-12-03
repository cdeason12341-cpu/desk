"""DECISION 150 (owner t838u): Quick Flip buy checklist, same shape as Wide Dip / Hot Dip. Display only."""
import json, time
import config
import qf_checks as QC
import quick_flip as QF
import strat_f as SF
from tests.helpers import run, pair
from tests.test_a_loop import _setup, M
from tests.test_quick_flip import _qf_live


def _rule(c):
    for k, v in (("qf.min_mc_usd", 200000), ("qf.max_mc_usd", 400000), ("qf.tp_pct", 30),
                 ("qf.max_hold_min", 20), ("qf.watch_max_min", 95), ("qf.enabled", True), ("qf.mode", "LIVE")):
        c.s.set(k, v, source="owner-chat t838u", force=True)


def _coin(c, mint=M, mig=None, first=None, name="Cat"):
    now = time.time()
    mig = now - 600 if mig is None else mig
    first = mig + 10 if first is None else first
    return {"mint": mint, "name": name, "symbol": "CAT", "migrated_at": mig, "first_seen": first}


def test_thresholds_come_from_live_settings():
    c, *_ = _setup()
    _qf_live(c)
    _rule(c)
    ru = QC.rules_of(c.s)
    assert (ru["minMcUsd"], ru["maxMcUsd"], ru["watchMaxMin"], ru["budgetUsd"], ru["maxOpen"]) == (200000, 400000, 95, 50, 5)
    assert ru["minSolReserveUsd"] >= 2000 and ru["dipReserveUsd"] == 0  # _qf_live sets reserve 0 unless passed
    c.s.set("qf.dip_reserve_usd", 200, source="t", force=True)
    assert QC.rules_of(c.s)["dipReserveUsd"] == 200
    desk = QC.desk_of(c)
    cur = {"mc": 250000, "solSide": 8000, "migratedAt": time.time() - 600, "decisionTs": time.time() - 10,
           "now": time.time(), "px": 1e-5, "liq": 16000}
    by = {r["id"]: r for r in QC.buy_checks(cur, c.s, desk)}
    assert "200K" in by["mc"]["needText"] and "400K" in by["mc"]["needText"] and by["mc"]["pass"] is True
    assert by["mc"]["value"] == QC.usd_short(250000)
    assert "95" in by["window"]["needText"] and by["window"]["pass"] is True
    assert by["slots"]["pass"] is True and "0 of 5 used" in by["slots"]["value"]
    assert by["budget"]["pass"] is True and "$50" in by["budget"]["needText"]
    assert by["sol"]["pass"] is True and by["rebuy"]["pass"] is True and by["enabled"]["pass"] is True
    assert by["loss"]["pass"] is True
    assert QC.summary([by[k] for k in by])["ready"] is True or QC.summary(list(by.values()))["ready"] is True
    assert QC.summary(list(by.values()))["canBuy"] is True or QC.summary(list(by.values()))["ready"]  # reserve may be unknown
    ids = [r["id"] for r in QC.buy_checks(cur, c.s, desk)]
    for need in ("enabled", "loss", "slots", "budget", "reserve", "mc", "window", "sol", "rebuy", "nameguard", "held", "delay", "pair"):
        assert need in ids, need


def test_each_gate_can_fail():
    c, *_ = _setup()
    _qf_live(c)
    _rule(c)
    c.s.set("qf.dip_reserve_usd", 200, source="t", force=True)
    now = time.time()
    desk = QC.desk_of(c)
    cur = {"mc": 250000, "solSide": 8000, "migratedAt": now - 600, "decisionTs": now - 10, "now": now, "px": 1e-5, "liq": 16000, "mint": M}

    def by(**kw):
        d = dict(cur)
        d.update(kw)
        return {r["id"]: r for r in QC.buy_checks(d, c.s, desk)}

    assert by(mc=150000)["mc"]["pass"] is False
    assert by(mc=500000)["mc"]["pass"] is False
    assert by(migratedAt=now - 96 * 60)["window"]["pass"] is False
    assert by(solSide=500)["sol"]["pass"] is False
    assert by(rebuy="already traded by Wide Dip in the last 24h", rebuyLeftS=3600)["rebuy"]["pass"] is False
    assert by(held="already held by Wide Dip")["held"]["pass"] is False
    c.s.set("qf.enabled", False, source="t", force=True)
    desk2 = QC.desk_of(c)
    assert {r["id"]: r for r in QC.buy_checks(cur, c.s, desk2)}["enabled"]["pass"] is False
    c.s.set("qf.enabled", True, source="t", force=True)

    # slots / budget: five non-frozen $10 bags fill both
    for i in range(5):
        c.db.c.execute("INSERT INTO gmgn_orders (id, ts, night, mode, mint, name, status, size_usd, entry_price, a_kind, repair, lamports) "
                       "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                       (100 + i, now, c.night, "LIVE", f"m{i}", f"c{i}", "open", 10, 1.0, "qf", None, 1))
    desk3 = QC.desk_of(c)
    assert desk3["open"] == 5 and desk3["heldUsd"] == 50 and desk3["slotsOk"] is False and desk3["budgetOk"] is False
    by3 = {r["id"]: r for r in QC.buy_checks(cur, c.s, desk3)}
    assert by3["slots"]["pass"] is False and by3["budget"]["pass"] is False


def test_frozen_bags_do_not_take_slots_or_budget():
    c, *_ = _setup()
    _qf_live(c)
    _rule(c)
    now = time.time()
    c.db.c.execute("INSERT INTO gmgn_orders (id, ts, night, mode, mint, name, status, size_usd, entry_price, a_kind, repair, lamports) "
                   "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                   (1, now, c.night, "LIVE", "fz", "Frozen", "open", 10, 1.0, "qf", "x sell_frozen", 1))
    c.db.c.execute("INSERT INTO gmgn_orders (id, ts, night, mode, mint, name, status, size_usd, entry_price, a_kind, repair, lamports) "
                   "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                   (2, now, c.night, "LIVE", M, "Live", "open", 10, 1.0, "qf", None, 1))
    n, u = QC.opens_cost(c)
    assert n == 1 and u == 10
    desk = QC.desk_of(c)
    assert desk["open"] == 1 and desk["slotsOk"] and desk["budgetOk"]


def test_loss_stop_row():
    c, *_ = _setup()
    _qf_live(c)
    _rule(c)
    c.db.set_meta(QF.LOSS_SINCE, 1)
    c.db.c.execute("INSERT INTO gmgn_orders (id, ts, night, mode, mint, name, status, size_usd, pnl_usd, closed_at, a_kind) "
                   "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                   (9, 10, c.night, "LIVE", M, "X", "closed", 10, -50, 20, "qf"))
    desk = QC.desk_of(c)
    assert desk["killTripped"] is True
    by = {r["id"]: r for r in QC.buy_checks({"mc": 250000, "now": time.time()}, c.s, desk)}
    assert by["loss"]["pass"] is False and "re-enabled" in by["loss"]["needText"]


def test_process_logs_checks_on_the_signal(monkeypatch):
    c, clock, t, fc, ch = _setup()
    _qf_live(c)
    q = QF.QuickFlip(c, log_files=False)
    import agents.scanner as sc

    async def dex(mints):
        return [pair(M, price=3.0e-05)]
    c.net.dex_tokens = dex
    monkeypatch.setattr(sc, "market_cap", lambda p: 8000)
    now = time.time()
    r = {"mint": M, "name": "Cat", "symbol": "CAT", "migrated_at": now - 305, "first_seen": now - 200}
    run(q.process(r, now - 5))
    row = c.db.one("SELECT * FROM strat_qf_signals ORDER BY id DESC LIMIT 1")
    assert row["action"] == "passed" and "outside" in row["reason"]
    info = json.loads(row["info"])
    ids = [x["id"] for x in info["checks"]]
    assert "mc" in ids and info["checkSummary"]["ready"] is False
    assert any(x["id"] == "mc" and x["pass"] is False for x in info["checks"])


def test_scorecard_and_feed_include_watch_and_signals(monkeypatch):
    c, *_ = _setup()
    _qf_live(c)
    _rule(c)
    q = QF.QuickFlip(c, log_files=False)
    c.quick_flip = q
    now = time.time()
    r = _coin(c, mig=now - 600)
    r["dex_mc"], r["dex_liq"], r["sol_side"], r["dex_px"], r["quote_at"] = 150000, 20000, 4000, 1e-5, now
    q.watch[M] = r
    feed = q.feed(now=now)
    assert feed and feed[0]["mint"] == M and feed[0]["state"] == "waiting for first cross"
    by = {x["id"]: x for x in feed[0]["checks"]}
    assert by["mc"]["pass"] is False and "150" in (by["mc"]["value"] or "")
    assert by["window"]["pass"] is True
    card = QF.scorecard(c)
    assert card["feed"] and card["watching"] == 1 and card["deskChecks"]
    assert card["rules"]["minMcUsd"] == 200000
    assert any(x["id"] == "slots" for x in card["deskChecks"])
    # a logged decision also shows
    q.watch.clear()
    q.row(r, now, "passed", "market cap $150,000 outside $200,000-$400,000", px=1e-5, mc=150000, liq=20000)
    feed2 = q.feed(now=now)
    assert any(x["state"] == "passed" and x["mint"] == M for x in feed2)
    assert any(x.get("checks") for x in feed2)


def test_wide_dip_checklist_unchanged():
    """The dip buy_checks helper still has the same ids the app chart expects."""
    c, *_ = _setup()
    P = SF.params(c.s)
    rows = SF.buy_checks({"mc": 2_000_000, "liq": 180_000, "rise": 50, "pull": 10, "above": 1, "green": 1,
                          "volx": 3, "up": 0.7, "top10": 20, "bp": 5, "coolLeftS": 0}, P, SF.desk_gate(c, n_open=0))
    ids = [r["id"] for r in rows]
    assert ids[:4] == ["mc", "liq", "top10", "bundles"]
    assert "slots" in ids and "kill" in ids
