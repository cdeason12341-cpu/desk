"""DECISION 72 (owner 2026-11-17 6:20 PM CT: "reset the profits for a and b"). Display-only per-strategy P&L baseline.

gmgn.pnl_since (Strategy A LIVE) and strat_b.pnl_since (Strategy B LIVE) hold a UTC ISO time ("" = no baseline).
Realized P&L, wins / losses, closed counts and "total profit" in the app and in Telegram status count only trades
whose close time is at or after the baseline. A position opened before the baseline counts when it closes after it.
Nothing is deleted. Risk code (daily loss stops, night P&L, caps, sizing) never calls this module.
"""
from __future__ import annotations
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

KEYS = {"A": "gmgn.pnl_since", "B": "strat_b.pnl_since"}
CT = ZoneInfo("America/Chicago")


def parse(raw) -> float | None:
    """UTC ISO string -> epoch seconds, else None."""
    if not raw or not isinstance(raw, str):
        return None
    try:
        dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def since(s, strategy: str) -> float | None:
    try:
        return parse(s[KEYS[strategy]])
    except KeyError:
        return None


def label(ts: float | None) -> str | None:
    """'Nov 17 6:20 PM CT' for app / Telegram text."""
    if ts is None:
        return None
    d = datetime.fromtimestamp(ts, CT)
    return d.strftime("%b %-d %-I:%M %p CT")


def iso(ts: float | None) -> str | None:
    return None if ts is None else datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def summarize(pnls: list[float], tonight: list[float]) -> dict:
    """pnlUsd / closed / wins are the all-time total since the display baseline.
    pnlTonightUsd and the *Tonight fields are the current 8 AM CT night only (DECISION 83)."""
    wins = [p for p in pnls if (p or 0) > 0]
    tw = [p for p in tonight if (p or 0) > 0]
    return {"pnlUsd": round(sum(p or 0 for p in pnls), 2), "pnlTonightUsd": round(sum(p or 0 for p in tonight), 2),
            "closed": len(pnls), "closedTonight": len(tonight), "wins": len(wins), "losses": len(pnls) - len(wins),
            "winRatePct": round(100 * len(wins) / len(pnls), 1) if pnls else None,
            "winsTonight": len(tw), "lossesTonight": len(tonight) - len(tw),
            "winRateTonightPct": round(100 * len(tw) / len(tonight), 1) if tonight else None}


def a_live(db, s, night: str) -> dict:
    """Strategy A LIVE realized results since its baseline: GMGN LIVE orders (+ FOMO LIVE positions, same as the
    app's real side). No baseline = all time."""
    ts = since(s, "A")
    t0 = ts if ts is not None else 0.0
    gm = db.rows("SELECT pnl_usd, night FROM gmgn_orders WHERE mode='LIVE' AND closed_at IS NOT NULL AND closed_at>=?"
                 " AND COALESCE(a_kind,'') NOT IN ('a2','f','hd','qf','yc','yca','cpy','mom')", (t0,))   # DECISION 106: Strat A2.0 LIVE rows are A2.0's, not A's
    pos = db.rows("SELECT pnl_usd, night FROM positions WHERE mode='LIVE' AND status='closed' AND closed_at>=?", (t0,))
    rows = list(gm) + list(pos)
    out = summarize([r["pnl_usd"] or 0 for r in rows], [r["pnl_usd"] or 0 for r in rows if r["night"] == night])
    out.update(strategy="A", mode="LIVE", since=iso(ts), sinceLabel=label(ts))
    # t603u: the real all-time figure always travels with the since-reset numbers (shown in small print, never hidden)
    if ts is not None:
        ga = db.rows("SELECT pnl_usd FROM gmgn_orders WHERE mode='LIVE' AND closed_at IS NOT NULL AND COALESCE(a_kind,'') NOT IN ('a2','f','hd','qf','yc','yca','cpy','mom')")
        pa = db.rows("SELECT pnl_usd FROM positions WHERE mode='LIVE' AND status='closed'")
        allp = [r["pnl_usd"] or 0 for r in list(ga) + list(pa)]
        out.update(allTimeUsd=round(sum(allp), 2), allTimeClosed=len(allp),
                   allTimeWins=len([p for p in allp if p > 0]), allTimeLosses=len([p for p in allp if p <= 0]))
    else:
        out.update(allTimeUsd=out["pnlUsd"], allTimeClosed=out["closed"], allTimeWins=out["wins"], allTimeLosses=out["losses"])
    return out


PAPER_BANKROLL_META = "gmgn_paper_bankroll_since"   # DECISION 68 / 90: paper display baseline, not the live pnl_since reset


def paper_since(db) -> float | None:
    """Epoch of the Strategy A paper-bankroll reset, or None if it has never been set."""
    try:
        ts = float(db.meta(PAPER_BANKROLL_META) or 0)
    except (TypeError, ValueError):
        return None
    return ts or None


def a_paper(db, s, night: str) -> dict:
    """Strategy A PAPER realized results: GMGN PAPER orders only. Not real money, not FOMO paper, not B.
    Tonight is the current 8 AM CT night. Total is since the paper-bankroll reset, or all paper closes if
    there is no reset. Display only (DECISION 90).
    DECISION 118: while S1 (strat_a_s1) runs A's PAPER track, S1 paper closes count too and the total starts at
    gmgn.pnl_since (the S1 deploy); allTime* keeps every A paper close (old A paper + S1) for the small print."""
    try:
        import strat_a_s1
        s1_on = strat_a_s1.active(s)
    except Exception:
        s1_on = False
    if s1_on:
        ts = since(s, "A")
        t0 = ts if ts is not None else 0.0
        q = ("SELECT pnl_usd, night FROM gmgn_orders WHERE mode='PAPER' AND closed_at IS NOT NULL AND closed_at>=? "
             "UNION ALL SELECT pnl_usd, night FROM strat_a_s1_orders WHERE status='closed' AND closed_at>=?")
        try:
            rows = db.rows(q, (t0, t0))
        except Exception:
            rows = db.rows("SELECT pnl_usd, night FROM gmgn_orders WHERE mode='PAPER' AND closed_at IS NOT NULL AND closed_at>=?", (t0,))
        out = summarize([r["pnl_usd"] or 0 for r in rows], [r["pnl_usd"] or 0 for r in rows if r["night"] == night])
        out.update(strategy="A", mode="PAPER", since=iso(ts), sinceLabel=label(ts), strategyLabel=strat_a_s1.STRATEGY)
        if ts is not None:
            try:
                allr = db.rows(q, (0.0, 0.0))
            except Exception:
                allr = []
            allp = [r["pnl_usd"] or 0 for r in allr]
            out.update(allTimeUsd=round(sum(allp), 2), allTimeClosed=len(allp),
                       allTimeWins=len([p for p in allp if p > 0]), allTimeLosses=len([p for p in allp if p <= 0]))
        return out
    ts = paper_since(db)
    t0 = ts if ts is not None else 0.0
    gm = db.rows("SELECT pnl_usd, night FROM gmgn_orders WHERE mode='PAPER' AND closed_at IS NOT NULL AND closed_at>=?", (t0,))
    out = summarize([r["pnl_usd"] or 0 for r in gm], [r["pnl_usd"] or 0 for r in gm if r["night"] == night])
    out.update(strategy="A", mode="PAPER", since=iso(ts), sinceLabel=label(ts))
    return out


def b_live(db, s, night: str) -> dict:
    ts = since(s, "B")
    t0 = ts if ts is not None else 0.0
    try:
        rows = db.rows("SELECT pnl_usd, night FROM strat_b_orders WHERE mode='LIVE' AND status='closed' AND closed_at>=?", (t0,))
    except Exception:
        rows = []
    out = summarize([r["pnl_usd"] or 0 for r in rows], [r["pnl_usd"] or 0 for r in rows if r["night"] == night])
    out.update(strategy="B", since=iso(ts), sinceLabel=label(ts))
    return out


def telegram_line(d: dict, who: str) -> str:
    when = f"since {d['sinceLabel']}" if d.get("sinceLabel") else "all time"
    return (f"{who} LIVE profit {when}: ${d['pnlUsd']:+,.2f} · {d['closed']} closed · {d['wins']}W {d['losses']}L")
