"""DECISION 189 (owner t1049u): tonight-only reset of the copy daily loss kill."""
import strat_f as SF
from tests.test_copy_a7nq import _L


def _closed(c, pnl, closed_at):
    c.db.x("INSERT INTO gmgn_orders(ts,night,mode,mint,name,status,a_kind,pnl_usd,closed_at,size_usd) VALUES(?,?,?,?,?,?,?,?,?,?)",
           (closed_at, c.night, "LIVE", f"M{closed_at}{pnl}", "x", "closed", "cpy", pnl, closed_at, 50.0))


def test_reset_counts_only_copy_losses_after_the_reset_and_expires_next_night():
    c, _ = _L()
    c.s.set("cpy.max_total_loss_usd", 0.0, source="test", force=True)
    c.s.set("cpy.max_loss_usd", 75.0, source="test", force=True)
    base = float(c.db.one("SELECT started_at FROM nights WHERE id=?", (c.night,))["started_at"])
    _closed(c, -92.75, base + 100)
    c.db.set_meta("cpy_kill_tripped", {"night": c.night, "net": -92.75, "at": "x", "closed": 1})
    assert SF.buy_block(c, SF.CPY)                                   # tripped before the reset
    c.db.set_meta(SF.CPY_RESET_SINCE, base + 200)                     # owner reset
    c.db.set_meta(SF.CPY_RESET_NIGHT, c.night)
    c.db.set_meta("cpy_kill_tripped", None)
    assert SF.buy_block(c, SF.CPY) is None
    assert SF.counted(c, SF.CPY)["net"] == 0
    _closed(c, -80.0, base + 300)                                    # later loss re-arms the same $75 limit
    assert SF.buy_block(c, SF.CPY)
    c.night = "2099-01-01-0800"                                      # next 8 AM night: reset ignored
    assert SF.cpy_reset_since(c) == 0.0
