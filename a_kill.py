"""Strategy A real-money loss kill switch (DECISION 103; owner 2026-11-30 11:46 AM CT, t585u: "send a live real money
stop it at a 20 dollar loss and make sure stop loss is working right").

gmgn.a_max_loss_usd (protected, 0 = off). The counter starts when A is seen LIVE with the switch armed
(meta a_kill_since = that time) and is cleared whenever A is not LIVE, so every switch-on starts a fresh $0 counter
(last night's -$20.79 never counts). A restart while LIVE keeps the counter.

net = realized desk pnl_usd (on-chain SOL in vs out, fees included) on A's LIVE rows opened since the counter start and
closed, + mark-to-market of A's still-open LIVE rows opened since then ((last price / on-chain entry - 1) * size_usd).
A = gmgn_orders LIVE rows that are not copy / group (scanner, loop buy-backs, small). Strategy B is never counted.

1. Headroom (before every A LIVE buy): a buy is refused when net - (each open A ticket's loss at its loop stop)
   - (the new ticket's loss at the loop stop) would be at or past -limit, so a normal stop-out can't carry A past $20
   (slippage past the stop still can, by a few dollars).
2. Trip: once net <= -limit, A stops buying at once (meta a_kill_tripped) and a "Strat A stopped for the day" alert
   goes out. Open LIVE positions are NOT dumped: they keep their GMGN server-side stop, the desk loop stop / floor /
   trail. The loop's buy-backs end (every A buy is refused while tripped).

DECISION 106 (owner 2026-11-30 12:29 PM CT, t591u: "if a goes down more that 20 dollars it shuts off for the day and the
whole wallet goes to a2.0"): the stop is DAILY. gmgn.mode stays LIVE (no mode flip). While tripped, A's wallet share
is 0% and Strat A2.0's is 100% (gmgn_trader.share_pct) and a "Desk" handoff alert goes out. At the 8 AM CT night reset
(ctx.night changes) the trip is archived (meta a_kill_last_trip), the counter restarts at $0 (a_kill_since = now),
the split goes back to the share keys (50/50) and A buys LIVE again. The counter is per trading night even when it
never trips. A2.0 rows (a_kind='a2') are never counted and A2.0 has no loss limit of its own.
"""
from __future__ import annotations
import time

ACTIVE = ("submitting", "pending", "open", "exiting")
A_SQL = "mode='LIVE' AND COALESCE(a_kind,'') NOT IN ('copy','group','a2','f','hd','qf','yc','yca','cpy','mom')"   # DECISION 125/128: Wide Dip / Hot Dip rows are theirs
SINCE, TRIPPED, NIGHT = "a_kill_since", "a_kill_tripped", "a_kill_night"
RELAUNCH = "a_kill_relaunch"   # DECISION 107: set to the owner source; the next check() runs relaunch() inside the desk


def limit(s) -> float:
    try:
        return max(0.0, float(s["gmgn.a_max_loss_usd"] or 0))
    except Exception:
        return 0.0


def stop_frac(s) -> float:
    try:
        return float(s["gmgn.loop_stop_pct"]) / 100.0
    except Exception:
        return 0.15


def snapshot(db, since: float) -> dict:
    closed = db.rows(f"SELECT id, pnl_usd FROM gmgn_orders WHERE {A_SQL} AND status='closed' AND ts>=?", (since,))
    realized = round(sum(float(r["pnl_usd"] or 0) for r in closed), 2)
    ph = ",".join("?" * len(ACTIVE))
    opens = db.rows(f"SELECT id, status, size_usd, entry_price, last_price FROM gmgn_orders WHERE {A_SQL} "
                    f"AND status IN ({ph}) AND ts>=?", (*ACTIVE, since))
    unreal, open_usd = 0.0, 0.0
    for r in opens:
        size = float(r["size_usd"] or 0)
        open_usd += size
        e, p = r["entry_price"], r["last_price"]
        if e and p and size:
            unreal += (float(p) / float(e) - 1.0) * size
    unreal = round(unreal, 2)
    return {"since": since, "realized": realized, "unrealized": unreal, "net": round(realized + unreal, 2),
            "closed": len(closed), "open": len(opens), "open_usd": round(open_usd, 2)}


def money(v) -> str:
    return f"{'-' if v < 0 else '+'}${abs(v):,.2f}"


class AKill:
    def __init__(self, ctx, trader):
        self.c, self.t = ctx, trader
        self._last = None

    @property
    def s(self):
        return self.c.s

    def since(self):
        return self.c.db.meta(SINCE)

    def tripped(self):
        return self.c.db.meta(TRIPPED)

    def snap(self):
        sn = self.since()
        return snapshot(self.c.db, float(sn)) if sn is not None else None

    def note(self) -> str:
        """Heartbeat / startup text."""
        lim = limit(self.s)
        if lim <= 0:
            return "losskill=off"
        if self.tripped():
            tr = self.tripped()
            return f"losskill=TRIPPED {money(float(tr.get('net', 0)))}/-${lim:g} daily (A stopped until 8 AM CT reset)"
        if self.s["gmgn.mode"] != "LIVE":
            return f"losskill=standby -${lim:g} (A not LIVE)"
        sn = self.snap()
        if sn is None:
            return f"losskill=armed -${lim:g} daily (counter starts on the next check)"
        return f"losskill=armed -${lim:g} daily net={money(sn['net'])} open={sn['open']} {self.extra_note()}".rstrip()

    async def check(self, now=None) -> str | None:
        """Called every A watcher tick. Starts / clears the counter and trips the switch. Returns a trip note or None."""
        db, s = self.c.db, self.s
        now = self.c.clock() if now is None else now
        lim = limit(s)
        live = s["gmgn.mode"] == "LIVE" and bool(s["gmgn.enabled"])
        if lim <= 0 or not live:
            if self.since() is not None:
                db.set_meta(SINCE, None)
            if not live and self.tripped():
                db.set_meta("a_kill_last_trip", self.tripped())
                db.set_meta(TRIPPED, None)
            return None
        req = db.meta(RELAUNCH)                               # DECISION 107: owner relaunch queued by an ops script
        if req:
            db.set_meta(RELAUNCH, None)
            return await self.relaunch(str(req), now)
        night = getattr(self.c, "night", None)
        if self.since() is not None and db.meta(NIGHT) is None:
            db.set_meta(NIGHT, night)                         # counter started before DECISION 106: it is tonight's
        if self.since() is not None and db.meta(NIGHT) != night:
            return await self.reset(now, night)               # 8 AM CT: new trading night, fresh $0 counter
        if self.tripped():
            return None
        if self.since() is None:
            db.set_meta(SINCE, now); db.set_meta(NIGHT, night)
            self.t._log("LIVE", "loss kill armed", f"limit=-${lim:g} daily", f"since={now:.0f}", f"night={night}")
            return None
        sn = self.snap()
        self._last = sn
        if sn["net"] > -lim:
            return None
        return await self.trip(sn, now)

    async def trip(self, sn, now):
        db, s = self.c.db, self.s
        lim = limit(s)
        rec = dict(sn, at=now, limit=lim, night=getattr(self.c, "night", None))
        db.set_meta(TRIPPED, rec)                             # buys stop here, before anything else (A share -> 0%)
        self.t._log("LIVE", "loss kill TRIPPED (daily)", f"net={money(sn['net'])}", f"realized={money(sn['realized'])}",
                    f"unrealized={money(sn['unrealized'])}", f"closed={sn['closed']}", f"open={sn['open']}",
                    f"night={rec['night']}")
        opens = (f"\n{sn['open']} open live position(s) (${sn['open_usd']:,.2f}) keep their stops and exits; no new A buys"
                 if sn["open"] else "\nNo A positions open")
        await self.t.push(
            f"Strat A stopped for the day: hit the -${lim:,.0f} real-money loss limit\n"
            f"Live P&L today: {money(sn['net'])} (realized {money(sn['realized'])}, open {money(sn['unrealized'])})"
            f" · {sn['closed']} closed trade(s){opens}\nA resumes LIVE at the 8 AM CT reset with a fresh $0 counter.",
            kind="gmgn_alert")
        a2_live = s["a2.mode"] == "LIVE"
        await self.t.push(
            "Desk wallet handoff: Strat A2.0 now has 100% of the wallet\n"
            + ("Strat A hit its daily loss limit, so A2.0 can use A's half until the 8 AM CT reset, then it goes back to 50/50."
               if a2_live else "Strat A hit its daily loss limit. A2.0 is not LIVE, so nothing buys with the wallet until "
                               "the 8 AM CT reset."),
            kind="alert")
        return "tripped"

    async def reset(self, now, night):
        """8 AM CT night reset: archive any trip, fresh $0 counter, split back to the share keys, A buys again."""
        db = self.c.db
        tr = self.tripped()
        if tr:
            db.set_meta("a_kill_last_trip", tr)
            db.set_meta(TRIPPED, None)
        db.set_meta(SINCE, now); db.set_meta(NIGHT, night)
        self.t._log("LIVE", "loss kill daily reset", f"night={night}", f"was_tripped={bool(tr)}")
        if tr:
            await self.t.push(
                f"Strat A resumed LIVE: new trading day, loss counter back to $0 (limit -${limit(self.s):,.0f})",
                kind="gmgn_alert")
            await self.t.push(
                f"Desk wallet split back to {self.s['gmgn.live_wallet_share_pct']:g}/{self.s['a2.live_wallet_share_pct']:g}"
                f": Strat A {self.s['gmgn.live_wallet_share_pct']:g}%, Strat A2.0 {self.s['a2.live_wallet_share_pct']:g}%",
                kind="alert")
        return "reset"

    def buy_block(self, size_usd: float) -> str | None:
        """None = this A LIVE buy fits under the limit. Else the refusal reason."""
        lim = limit(self.s)
        if lim <= 0:
            return None
        if self.tripped():
            return (f"A stopped for the day: real-money loss limit hit ({money(float(self.tripped().get('net', 0)))} "
                    f"of -${lim:g}); resumes at the 8 AM CT reset")
        sn = self.since()
        sn = snapshot(self.c.db, float(sn if sn is not None else self.c.clock()))
        if sn["net"] <= -lim:
            return f"A real-money loss limit hit ({money(sn['net'])} of -${lim:g})"
        f = stop_frac(self.s)
        at_risk = sn["net"] - f * sn["open_usd"] - f * float(size_usd)
        if at_risk <= -lim:
            room = lim + sn["net"] - f * sn["open_usd"]
            return (f"loss limit headroom: live P&L {money(sn['net'])}, open tickets at their -{100 * f:g}% stop "
                    f"would leave ${max(room, 0):,.2f} of the ${lim:g} limit, under this ${float(size_usd):,.2f} "
                    f"ticket's ${f * float(size_usd):,.2f} stop loss")
        return None

    def first_cap(self) -> float | None:
        """DECISION 107: gmgn.a_first_trade_usd while A has no LIVE buy since the counter started (8 AM CT reset or a
        relaunch), else None. Refused / failed / skipped rows don't count as the first trade."""
        try:
            cap = float(self.s["gmgn.a_first_trade_usd"] or 0)
        except Exception:
            cap = 0.0
        if cap <= 0:
            return None
        sn = self.since()
        since = float(sn) if sn is not None else self.c.clock()
        n = self.c.db.one(f"SELECT COUNT(*) n FROM gmgn_orders WHERE {A_SQL} AND ts>=? "
                          "AND status NOT IN ('refused','failed','skipped')", (since,))["n"]
        return cap if int(n or 0) == 0 else None

    async def relaunch(self, source: str, now=None):
        """DECISION 107 (owner t593u): clear today's stop, fresh $0 counter from now, split back to the share keys,
        same two alerts as the 8 AM reset. The daily limit and the 8 AM reset stay as they are."""
        db = self.c.db
        now = self.c.clock() if now is None else now
        tr = self.tripped()
        if tr:
            db.set_meta("a_kill_last_trip", tr)
            db.set_meta(TRIPPED, None)
        db.set_meta(SINCE, now); db.set_meta(NIGHT, getattr(self.c, "night", None))
        self.t._log("LIVE", "loss kill relaunch", f"source={source}", f"was_tripped={bool(tr)}", f"since={now:.0f}")
        lim = limit(self.s)
        fc = self.first_cap()
        await self.t.push(
            f"Strat A resumed LIVE: owner relaunch, loss counter back to $0 (daily limit -${lim:,.0f})"
            + (f"\nFirst trade capped at ${fc:,.0f}" if fc else "")
            + (f"; skips coins down more than {float(self.s['gmgn.a_max_m5_drop_pct']):g}% in 5 min"
               if float(self.s["gmgn.a_max_m5_drop_pct"] or 0) > 0 else ""),
            kind="gmgn_alert")
        await self.t.push(
            f"Desk wallet split back to {self.s['gmgn.live_wallet_share_pct']:g}/{self.s['a2.live_wallet_share_pct']:g}"
            f": Strat A {self.s['gmgn.live_wallet_share_pct']:g}%, Strat A2.0 {self.s['a2.live_wallet_share_pct']:g}%",
            kind="alert")
        return "relaunched"

    def extra_note(self) -> str:
        """DECISION 107 heartbeat tail: falling filter + first-ticket cap state."""
        out = []
        try:
            d = float(self.s["gmgn.a_max_m5_drop_pct"] or 0)
            out.append(f"m5filter=-{d:g}%" if d > 0 else "m5filter=off")
            fc = float(self.s["gmgn.a_first_trade_usd"] or 0)
            out.append("firstcap=off" if fc <= 0 else (f"firstcap=${fc:g}" + (" pending" if self.first_cap() else " used")))
        except Exception:
            pass
        return " ".join(out)

    def max_ticket(self) -> float | None:
        """Largest A LIVE ticket the headroom allows (None = no limit)."""
        lim = limit(self.s)
        if lim <= 0:
            return None
        sn = self.since()
        sn = snapshot(self.c.db, float(sn if sn is not None else self.c.clock()))
        f = stop_frac(self.s)
        return max(0.0, (lim + sn["net"] - f * sn["open_usd"]) / f - 0.01)
