"""DECISION 223: clean slate. Only Wallet, Activity and Account remain in the app."""
import re
from pathlib import Path
from publisher import Builder
from tests.test_publisher_gmgn import _desk, _order
from tests.test_pnl_since import _b, M2, M3, M4

WEB = Path(__file__).resolve().parents[1] / "web"


def test_only_three_tabs_remain():
    html = (WEB / "index.html").read_text()
    assert re.findall(r'data-tab="([^"]+)"', html) == ["wallet", "activity", "account"]


def test_app_fetches_only_published_files():
    d, c, clock, t = _desk(mode="LIVE")
    files = Builder(d).build()
    js = (WEB / "app.js").read_text()
    core = re.findall(r'"([^"]+)"', js.split("const CORE = ", 1)[1].split(";", 1)[0])
    assert {"state.json", "activity.json", "account.json", "trades.json"} <= set(core)
    assert all(f in files for f in core)
    assert not [f for f in files if f.startswith("strat_") or f in ("ypc.json", "tiktok.json", "v16_v17.json", "bigwarz_paper.json")]


def test_desk_pnl_resets_daily_and_keeps_all_time():
    d, c, clock, t = _desk(mode="LIVE")
    _order(c, mint=M2, status="closed", pnl_usd=10.0, pct=20.0, closed_at=clock.t - 100, night="2026-11-17-0800", name="Old")
    _order(c, mint=M3, status="closed", pnl_usd=-4.0, pct=-8.0, closed_at=clock.t + 10, name="New", a_kind="cpy")
    _order(c, mint=M4, status="closed", pnl_usd=99.0, pct=99.0, closed_at=clock.t + 20, mode="PAPER", name="Paper")
    _b(c, M2, 1.5, clock.t + 10, clock.t)
    p = Builder(d).trades()["desk"]
    assert p["today"] == {"trades": 2, "netUsd": -2.5, "wins": 1, "losses": 1}
    assert p["all"] == {"trades": 3, "netUsd": 7.5, "wins": 2, "losses": 1}
    c.night = "2026-11-19-0800"
    q = Builder(d).desk_pnl()
    assert q["today"]["netUsd"] == 0 and q["all"] == p["all"]
