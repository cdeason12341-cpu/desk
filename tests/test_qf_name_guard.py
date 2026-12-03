"""DECISION 154 (owner t861u / t865u): Quick Flip name guard — skip a buy when the same
normalized name or symbol has an open, sell-frozen, or losing Quick Flip trade in the window."""
import time
import config
import qf_guard as qg
import qf_checks as QC
import quick_flip as QF
from tests.helpers import make_ctx, run, pair


NOW = 1_800_000_000.0
A = "MintAxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
B = "MintBxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
C = "MintCxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"


class _FakeGmgn:
    """Minimal buy stub so process() can complete without the live trader stack."""
    def __init__(self, c):
        self.c = c
        self._sol = (time.time(), 150.0)
        self._bal = (time.time(), 3 * 10**9)

    def halted(self):
        return False

    async def sol_usd(self):
        return 150.0

    async def f_buy(self, mint, name, symbol, px, liq, mc, info, inst="qf", pair=None):
        c = self.c
        c.db.x("INSERT INTO gmgn_orders(ts,night,mode,mint,name,symbol,status,size_usd,entry_price,a_kind,lamports) "
               "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
               (c.clock(), c.night, "LIVE", mint, name, symbol, "open", 10, px, "qf", 0))
        oid = c.db.c.execute("SELECT last_insert_rowid()").fetchone()[0]
        return {"status": "open", "order_id": oid}


def _qf_live(c, reserve=0.0):
    for k, v in (("qf.enabled", True), ("qf.mode", "LIVE"), ("qf.dip_reserve_usd", reserve),
                 ("qf.min_mc_usd", 200000), ("qf.max_mc_usd", 400000), ("qf.tp_pct", 30),
                 ("qf.max_hold_min", 20), ("qf.watch_max_min", 95), ("qf.name_guard_hours", 24)):
        c.s.set(k, v, source="owner-chat t861u", force=True)


def _setup():
    c, clock = make_ctx()
    c.s.set("gmgn.mode", "LIVE", source="test", force=True)
    c.gmgn = _FakeGmgn(c)
    _qf_live(c)
    return c, clock


def _row(**kw):
    base = dict(id=1, mint=A, name="Warren Edward Buffett", symbol="WEB", status="open",
                repair=None, pnl_usd=None, pct=None, ts=NOW - 600, filled_at=NOW - 600, closed_at=None)
    base.update(kw)
    return base


def test_norm_and_match():
    assert qg.norm_text("Warren Edward Buffett") == qg.norm_text("  warren   edward\tbuffett ")
    assert qg.norm_text("WEB") == "web"
    assert qg.name_or_symbol_match("Warren Edward Buffett", "WEB", "warren edward buffett", "OTHER") == "name"
    assert qg.name_or_symbol_match("Other", "WEB", "No", "web") == "symbol"
    assert qg.name_or_symbol_match("A", "X", "B", "Y") is None
    assert qg.name_or_symbol_match("", "", "Warren", "WEB") is None
    assert qg.name_or_symbol_match(None, None, "Warren", "WEB") is None


def test_hit_open_and_frozen_any_age():
    rows = [_row(filled_at=NOW - 100 * 3600, ts=NOW - 100 * 3600)]
    why = qg.name_guard_hit(rows, "warren edward buffett", "ZZ", B, NOW, 24)
    assert why and "same name" in why and "open" in why and "#1" in why
    frozen = [_row(repair="sell_frozen no_route", filled_at=NOW - 100 * 3600)]
    why = qg.name_guard_hit(frozen, "Nope", "WEB", B, NOW, 24)
    assert why and "symbol" in why and "sell-frozen" in why


def test_hit_losing_within_window_only():
    rows = [_row(status="closed", pnl_usd=-10.46, pct=-100.73, closed_at=NOW - 2 * 3600)]
    why = qg.name_guard_hit(rows, "Warren Edward Buffett", "WEB", B, NOW, 24)
    assert why and "lost $10.46" in why and "2.0h ago" in why
    assert qg.name_guard_hit(rows, "Warren Edward Buffett", "WEB", B, NOW, 1) is None
    win = [_row(status="closed", pnl_usd=2.21, pct=21.5, closed_at=NOW - 100)]
    assert qg.name_guard_hit(win, "Warren Edward Buffett", "WEB", B, NOW, 24) is None
    assert qg.name_guard_hit(rows, "Warren Edward Buffett", "WEB", B, NOW, 0) is None
    assert qg.name_guard_hit(rows, "Warren Edward Buffett", "WEB", A, NOW, 24) is None
    flat = [_row(status="closed", pnl_usd=0, closed_at=NOW - 10)]
    assert qg.name_guard_hit(flat, "Warren Edward Buffett", "WEB", B, NOW, 24) is None


def test_open_beats_an_older_loser():
    rows = [
        _row(id=2, status="closed", pnl_usd=-10, closed_at=NOW - 100, mint=A),
        _row(id=3, status="open", mint=C, name="Warren Edward Buffett", symbol="WEB"),
    ]
    why = qg.name_guard_hit(rows, "Warren Edward Buffett", "X", B, NOW, 24)
    assert "#3" in why and "open" in why


def _order(c, **kw):
    d = dict(ts=NOW - 600, night=c.night, mode="LIVE", mint=A, name="Warren Edward Buffett",
             symbol="WEB", status="open", size_usd=10, a_kind="qf", repair=None,
             pnl_usd=None, pct=None, filled_at=NOW - 600, closed_at=None, lamports=0)
    d.update(kw)
    cols = ",".join(d)
    qs = ",".join("?" * len(d))
    c.db.c.execute(f"INSERT INTO gmgn_orders ({cols}) VALUES ({qs})", tuple(d.values()))
    return c.db.c.execute("SELECT last_insert_rowid()").fetchone()[0]


def test_blocked_reads_db_and_checklist():
    c, clock = _setup()
    now = clock.t
    _order(c, ts=now - 120, filled_at=now - 120)
    why = qg.name_guard_blocked(c.db, "  WARREN EDWARD BUFFETT ", "xx", B, now, 24)
    assert why and "same name" in why and "open" in why
    cur = QC.cur_of(c, {"mint": B, "name": "Warren Edward Buffett", "symbol": "WEB",
                        "migrated_at": now - 600, "first_seen": now - 590}, now=now)
    assert cur["nameGuard"]
    by = {r["id"]: r for r in QC.buy_checks(cur, c.s, QC.desk_of(c))}
    assert by["nameguard"]["pass"] is False and "Warren Edward Buffett" in by["nameguard"]["value"]
    c.s.set("qf.name_guard_hours", 0, source="t", force=True)
    cur2 = QC.cur_of(c, {"mint": B, "name": "Warren Edward Buffett", "symbol": "WEB",
                         "migrated_at": now - 600, "first_seen": now - 590}, now=now)
    assert cur2["nameGuard"] is None
    by2 = {r["id"]: r for r in QC.buy_checks(cur2, c.s, QC.desk_of(c))}
    assert by2["nameguard"]["pass"] is True and by2["nameguard"]["value"] == "off"


def test_process_skips_copycat(monkeypatch):
    c, clock = _setup()
    now = clock.t
    _order(c, status="closed", pnl_usd=-10.46, pct=-100.73, closed_at=now - 60,
           ts=now - 120, filled_at=now - 120, mint=A)
    q = QF.QuickFlip(c, log_files=False)
    import agents.scanner as sc
    async def dex(mints):
        return [pair(B, price=3.0e-05)]
    c.net.dex_tokens = dex
    monkeypatch.setattr(sc, "market_cap", lambda p: 250000)
    r = {"mint": B, "name": "warren  edward buffett", "symbol": "WEB2",
         "migrated_at": now - 305, "first_seen": now - 200}
    run(q.process(r, now - 5))
    row = c.db.one("SELECT * FROM strat_qf_signals ORDER BY id DESC LIMIT 1")
    assert row["action"] == "passed" and "same name" in row["reason"] and "lost $10.46" in row["reason"]
    assert not c.db.one("SELECT id FROM gmgn_orders WHERE mint=?", (B,))


def test_process_allows_unrelated_name(monkeypatch):
    c, clock = _setup()
    now = clock.t
    _order(c, status="closed", pnl_usd=-10.46, closed_at=now - 60, mint=A)
    q = QF.QuickFlip(c, log_files=False)
    import agents.scanner as sc
    async def dex(mints):
        return [pair(B, price=3.0e-05)]
    c.net.dex_tokens = dex
    monkeypatch.setattr(sc, "market_cap", lambda p: 250000)
    r = {"mint": B, "name": "Starknet Wolf", "symbol": "WOLF",
         "migrated_at": now - 305, "first_seen": now - 200}
    run(q.process(r, now - 5))
    row = c.db.one("SELECT * FROM strat_qf_signals ORDER BY id DESC LIMIT 1")
    assert row["action"] == "bought"
    assert c.db.one("SELECT id FROM gmgn_orders WHERE mint=?", (B,))


def test_setting_default_protected_hotload():
    c, _ = make_ctx()
    assert c.s["qf.name_guard_hours"] == 24
    assert "qf.name_guard_hours" in config.PROTECTED
    assert "qf.name_guard_hours" in config.HOTLOAD_PROTECTED
    import pytest
    with pytest.raises(Exception):
        c.s.set("qf.name_guard_hours", 0)
    c.s.set("qf.name_guard_hours", 0, source="owner-chat t861u", force=True)
    assert c.s["qf.name_guard_hours"] == 0
