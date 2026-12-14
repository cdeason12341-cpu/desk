"""DECISION 213 (owner t1124u): "Dev trading" - PAPER ONLY. No orders, no wallet, no GMGN, no Helius, no push, no desk settings.
Own DB (data/sniper_dev.db), own unit (desk-sniper-dev). Reuses D212's curve reader / fill model (sniper_wait.py).

Idea (@soloinsolana slide): trade the launches of devs who launch good coins instead of buying everything.
  * Feed: PumpPortal free create feed. Creator = traderPublicKey of the create.
  * Dev history is built from what we have seen ourselves: D212's DB (read-only, days of creates) plus this service's own `launches`
    table. pump.fun's creator-history API is not reachable (404/403/530 from the droplet) and RugCheck has no creator endpoint, so a
    dev's "earlier launches" are the launches OUR feed saw. Outcomes of those earlier coins come from DexScreener (graduated = a pair
    on any non-pump.fun dex, or market cap >= $100k now). RugCheck's summary of the dev's latest earlier coin must not list
    "creator history of rugged tokens".
  * GOOD dev = >= 2 earlier known launches, >= 1 of them graduated / >= $100k, no RugCheck creator-rug flag. Scored in the background
    (never in the entry path); a dev not scored yet is skipped as "dev not scored yet" and queued.
  * Skips: dev holds > 20% of supply in its own create buy; dev sells inside the first 60 s (checked by the dev's token balance at
    ~25 s / ~55 s: an EXIT 'dev_sold' for a position already bought, since a real bot cannot wait 60 s to enter).
  * Paper fills = D212's model ($25, 1% per side, constant-product impact, $0.14 per tx, entry >= 1.5 s after create, exit filled on
    the first read >= 1.5 s after the decision).
  * Exits: trailing stop armed at +20% (sell at max(peak -10%, +20%), never on the arming read), -35% stop, 60 min max hold,
    dead (reserves unchanged 5 min) or curve gone 60 s -> stuck, counted at its last mark-to-market net value.
  * Skipped launches are logged with the reason; a random sample (SD_SAMPLE_P) is paper-traded with the SAME exits (cohort
    'skip_sample') so the summary shows whether the dev filter helps.
"""
from __future__ import annotations
import asyncio, json, logging, os, random, sqlite3, sys, time
from pathlib import Path
import httpx
import sniper_wait as W

E = lambda k, d: type(d)(os.environ.get(k, d))
ROOT = Path(__file__).resolve().parent
DB_PATH = E("SD_DB", str(ROOT / "data" / "sniper_dev.db"))
LOG_PATH = E("SD_LOG", str(ROOT / "logs" / "sniper_dev.log"))
D212_DB = E("SD_D212_DB", str(ROOT / "data" / "sniper_wait.db"))
SAMPLE_P = E("SD_SAMPLE_P", 0.15)
MAX_SAMPLE_OPEN = E("SD_MAX_SAMPLE_OPEN", 60)
MAX_OPEN = E("SD_MAX_OPEN", 120)
MIN_PREV = 2
GOOD_MCAP = 100_000.0
DEV_PCT_MAX = 20.0
ARM_PCT, TRAIL_PCT, STOP_PCT = 20.0, 10.0, 35.0
MAX_HOLD_S = 3600.0
DEAD_S = 300.0
DEX = "https://api.dexscreener.com/tokens/v1/solana/"
RUG = "https://api.rugcheck.xyz/v1/tokens/{}/report/summary"
GOOD_TTL_S, BAD_TTL_S, SHORT_TTL_S = 86400.0, 3600.0, 600.0
log = logging.getLogger("sniper_dev")

SCHEMA = """
CREATE TABLE IF NOT EXISTS devs(creator TEXT PRIMARY KEY, ts REAL, status TEXT, reason TEXT, n_prev INT, n_good INT, rug INT, exp REAL);
CREATE TABLE IF NOT EXISTS launches(mint TEXT PRIMARY KEY, creator TEXT, ts REAL, decision TEXT, reason TEXT, dev_pct REAL, init_buy REAL);
CREATE INDEX IF NOT EXISTS launches_creator ON launches(creator);
CREATE TABLE IF NOT EXISTS trades(id INTEGER PRIMARY KEY AUTOINCREMENT, mint TEXT UNIQUE, creator TEXT, cohort TEXT, skip_reason TEXT, curve TEXT,
  create_ts REAL, status TEXT, why TEXT, entry_ts REAL, entry_lag REAL, entry_px REAL, spot0 REAL, ticket_usd REAL, ticket_sol REAL, sol_usd REAL,
  tokens REAL, exit_ts REAL, exit_px REAL, exit_reason TEXT, pnl_usd REAL, pnl_pct REAL, hold_s REAL, peak_pct REAL, last_pnl REAL);
CREATE INDEX IF NOT EXISTS trades_status ON trades(status);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
"""


def open_db(path=DB_PATH):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    return con


# ---------------- pure helpers (tests)
def outcome_good(pairs, mint):
    """DexScreener pairs for one mint -> (graduated or >= $100k, why)."""
    for p in pairs or []:
        if (p.get("baseToken") or {}).get("address") != mint:
            continue
        if (p.get("dexId") or "") not in ("pumpfun", ""):
            return True, "graduated"
        mc = W_f(p.get("marketCap")) or W_f(p.get("fdv")) or 0.0
        if mc >= GOOD_MCAP:
            return True, f"mcap ${mc / 1e3:.0f}k"
    return False, ""


def W_f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def rug_flag(summary):
    return any("rugged" in (r.get("name") or "").lower() for r in (summary or {}).get("risks") or [])


def dev_pct(init_buy_tokens, supply_tokens=1_000_000_000.0):
    return 100.0 * float(init_buy_tokens or 0) / supply_tokens


def exit_decision(p, px, age, last_change_age, complete):
    """-> reason | None. p has entry_px, peak, armed (set on the arming read, trail never fires on it)."""
    e = p["entry_px"]
    if complete:
        return "migrated"
    if px <= e * (1 - STOP_PCT / 100.0):
        return "stop"
    if p.get("armed") and px <= max(p["peak"] * (1 - TRAIL_PCT / 100.0), e * (1 + ARM_PCT / 100.0)):
        return "trail"
    if age >= MAX_HOLD_S:
        return "max_hold"
    return None


class SniperDev(W.SniperWait):
    def __init__(self, con, http=None, now=time.time, d212=None):
        super().__init__(con, http, now)
        self.d212 = d212
        self.scoreq: asyncio.Queue = asyncio.Queue(maxsize=500)
        self.queued: set = set()
        self.cnt = {}

    def bump(self, k):
        self.cnt[k] = self.cnt.get(k, 0) + 1

    # --- history
    def known_launches(self, creator, before):
        mints = {}
        for r in self.con.execute("SELECT mint, ts FROM launches WHERE creator=? AND ts<? ORDER BY ts DESC LIMIT 60", (creator, before)):
            mints[r["mint"]] = r["ts"]
        if self.d212 is not None:
            try:
                for r in self.d212.execute("SELECT mint, create_ts ts FROM trades WHERE creator=? AND create_ts<? ORDER BY create_ts DESC LIMIT 60", (creator, before)):
                    mints.setdefault(r["mint"], r["ts"])
            except Exception:
                pass
        return sorted(mints, key=lambda m: -mints[m])

    def dev_state(self, creator, now):
        r = self.con.execute("SELECT * FROM devs WHERE creator=?", (creator,)).fetchone()
        return dict(r) if r and r["exp"] > now else None

    # --- feed
    def on_create(self, ev, now=None):
        now = self.now() if now is None else now
        mint, creator = ev.get("mint"), ev.get("traderPublicKey")
        if not mint or ev.get("txType") != "create" or not creator:
            return
        self.stats["seen"] += 1
        curve = ev.get("bondingCurveKey")
        init_buy = float(ev.get("initialBuy") or 0)
        pct = dev_pct(init_buy)
        if not curve or ev.get("pool", "pump") != "pump":
            return self._log_launch(mint, creator, now, "ignored", "not a pump.fun curve", pct, init_buy)
        decision, reason = "skip", None
        st = self.dev_state(creator, now)
        if st is None:
            prev = self.known_launches(creator, now)
            if len(prev) < MIN_PREV:
                reason = f"dev has {len(prev)} earlier known launches (<{MIN_PREV})"
            else:
                reason = "dev not scored yet"
                if creator not in self.queued and not self.scoreq.full():
                    self.queued.add(creator); self.scoreq.put_nowait(creator)
        elif st["status"] != "good":
            reason = st["reason"] or "dev not good"
        elif pct > DEV_PCT_MAX:
            reason = f"dev holds {pct:.0f}% of supply at entry"
        else:
            decision = "buy"
        self._log_launch(mint, creator, now, decision, reason, pct, init_buy)
        self.bump(decision if decision == "buy" else "skip")
        cohort = None
        if decision == "buy":
            cohort = "dev"
        elif random.random() < SAMPLE_P and sum(1 for p in self.pos.values() if p["cohort"] == "skip_sample") < MAX_SAMPLE_OPEN:
            cohort = "skip_sample"
        if cohort is None:
            return
        if len(self.pos) >= MAX_OPEN:
            return self.bump("cap")
        cur = self.con.execute("INSERT OR IGNORE INTO trades(mint,creator,cohort,skip_reason,curve,create_ts,status) VALUES(?,?,?,?,?,?,?)",
                               (mint, creator, cohort, reason, curve, now, "pending"))
        if cur.rowcount:
            self.pos[mint] = {"id": cur.lastrowid, "mint": mint, "curve": curve, "creator": creator, "cohort": cohort, "state": "pending",
                              "create_ts": now, "target": now + W.ENTRY_LAT_S, "next": now + W.ENTRY_LAT_S, "init_buy": init_buy}

    def _log_launch(self, mint, creator, now, decision, reason, pct, init_buy):
        self.con.execute("INSERT OR IGNORE INTO launches VALUES(?,?,?,?,?,?,?)", (mint, creator, now, decision, reason, pct, init_buy))

    # --- scoring (background, polite)
    async def score(self, creator):
        now = self.now()
        prev = self.known_launches(creator, now)
        if len(prev) < MIN_PREV:
            return self._save_dev(creator, "bad", f"dev has {len(prev)} earlier known launches (<{MIN_PREV})", len(prev), 0, 0, SHORT_TTL_S)
        good, why = 0, ""
        pairs_all = []
        for i in range(0, min(len(prev), 30), 30):
            r = await self.http.get(DEX + ",".join(prev[i:i + 30]), timeout=15)
            if r.status_code == 429:
                self.bump("dex429"); await asyncio.sleep(20); return None
            pairs_all += r.json() if r.status_code == 200 and isinstance(r.json(), list) else []
        for m in prev[:30]:
            g, w = outcome_good(pairs_all, m)
            if g:
                good += 1; why = w
        if good == 0:
            return self._save_dev(creator, "bad", f"none of {len(prev)} earlier coins graduated or reached $100k", len(prev), 0, 0, BAD_TTL_S)
        await asyncio.sleep(2.0)
        rr = await self.http.get(RUG.format(prev[0]), timeout=15)
        if rr.status_code != 200:
            self.bump("rug_err"); return self._save_dev(creator, "bad", "rugcheck unavailable", len(prev), good, 0, SHORT_TTL_S)
        if rug_flag(rr.json()):
            return self._save_dev(creator, "bad", "RugCheck: creator rug history", len(prev), good, 1, GOOD_TTL_S)
        self.bump("good_devs")
        return self._save_dev(creator, "good", f"{good}/{len(prev)} earlier coins good ({why})", len(prev), good, 0, GOOD_TTL_S)

    def _save_dev(self, creator, status, reason, n, g, rug, ttl):
        self.con.execute("INSERT OR REPLACE INTO devs VALUES(?,?,?,?,?,?,?,?)", (creator, self.now(), status, reason, n, g, rug, self.now() + ttl))

    # --- positions
    def _enter(self, p, cv, now):
        lag = now - p["create_ts"]
        if now - p["target"] > W.ENTRY_MAX_LATE_S:
            self.con.execute("UPDATE trades SET status='no_entry', why='read too late', entry_lag=? WHERE id=?", (lag, p["id"])); return self._end(p)
        if cv is None or not cv["vt"]:
            p["next"] = now + 1.0; return
        if cv["complete"] or not cv["quote_ok"]:
            self.con.execute("UPDATE trades SET status='no_entry', why=? WHERE id=?", ("curve complete" if cv["complete"] else "non-SOL quote", p["id"])); return self._end(p)
        sol_usd = self.sol_usd
        tsol = W.TICKET_USD / sol_usd
        toks = W.buy_tokens(cv, tsol)
        px = W.spot(cv)
        p.update(state="open", entry_ts=now, ticket_usd=W.TICKET_USD, ticket_sol=tsol, sol_usd=sol_usd, tokens=toks, entry_px=tsol / toks,
                 peak=tsol / toks, spot0=px, last=(cv["vs"], cv["vt"]), last_change=now, miss_since=None, armed=False, dev_checked=0,
                 next=now + 1.0)
        self.con.execute("UPDATE trades SET status='open', entry_ts=?, entry_lag=?, entry_px=?, spot0=?, ticket_usd=?, ticket_sol=?, sol_usd=?, tokens=? WHERE id=?",
                         (now, lag, p["entry_px"], px, W.TICKET_USD, tsol, sol_usd, toks, p["id"]))
        self.stats["entered"] += 1

    def _manage(self, p, cv, now):
        age = now - p["entry_ts"]
        if cv is None or not cv["vt"]:
            p["miss_since"] = p.get("miss_since") or now
            p["next"] = now + 5.0
            if now - p["miss_since"] >= W.GONE_S:
                self._stuck(p, now, "gone")
            return
        p["miss_since"] = None
        if (cv["vs"], cv["vt"]) != p["last"]:
            p["last"], p["last_change"] = (cv["vs"], cv["vt"]), now
        px = W.spot(cv)
        pnl = W.net_pnl_usd(p["ticket_usd"], p["sol_usd"], p["tokens"], cv)
        p["pnl"], p["cv"] = pnl, cv
        if p["state"] == "exiting":
            p["next"] = now + 1.0
            if now >= p["exit_at"]:
                self._finish(p, "closed", p["reason"], px, pnl, now)
            return
        arming = (not p["armed"]) and px >= p["entry_px"] * (1 + ARM_PCT / 100.0)
        p["peak"] = max(p["peak"], px)
        if arming:
            p["armed"] = True
        r = None if arming else exit_decision(p, px, age, now - p["last_change"], cv["complete"])
        if r is None and p.get("dev_sold"):
            r = "dev_sold"
        if r:
            p.update(state="exiting", exit_at=now + W.EXIT_LAT_S, reason=r, next=now + W.EXIT_LAT_S)
            return
        if now - p["last_change"] >= DEAD_S:
            return self._stuck(p, now, "dead")
        p["next"] = now + W.next_poll_s(age)
        if now - p.get("saved_at", 0) >= 60:
            p["saved_at"] = now
            self.con.execute("UPDATE trades SET last_pnl=? WHERE id=?", (pnl, p["id"]))

    def _finish(self, p, status, reason, px, pnl, now):
        self.con.execute("UPDATE trades SET status=?, exit_ts=?, exit_px=?, exit_reason=?, pnl_usd=?, pnl_pct=?, hold_s=?, peak_pct=?, last_pnl=? WHERE id=?",
                         (status, now, px, reason, pnl, 100.0 * pnl / p["ticket_usd"], now - p["entry_ts"],
                          100.0 * (p["peak"] / p["entry_px"] - 1), pnl, p["id"]))
        self.stats["sold" if status == "closed" else "stuck"] += 1
        self._end(p)

    def _stuck(self, p, now, why):
        cv = p.get("cv")
        pnl = W.net_pnl_usd(p["ticket_usd"], p["sol_usd"], p["tokens"], cv) if cv else -p["ticket_usd"] - 2 * W.TX_FEE_USD
        self._finish(p, "stuck", why, W.spot(cv) if cv else 0.0, pnl, now)

    async def dev_watch_once(self):
        """Dev sold inside ~60 s? One free getTokenAccountsByOwner (dev, mint) at ~25 s and ~55 s of age, <= 1 call/s."""
        now = self.now()
        for p in list(self.pos.values()):
            if p["state"] != "open" or not p.get("init_buy") or p.get("dev_sold"):
                continue
            age = now - p["entry_ts"]
            want = 1 if age >= 25 and p["dev_checked"] < 1 else 2 if age >= 55 and p["dev_checked"] < 2 else 0
            if not want or age > 80:
                continue
            p["dev_checked"] = want
            url = W.RPCS[self.rr % len(W.RPCS)]; self.rr += 1
            try:
                r = await self.http.post(url, json={"jsonrpc": "2.0", "id": 1, "method": "getTokenAccountsByOwner",
                                                    "params": [p["creator"], {"mint": p["mint"]}, {"encoding": "jsonParsed"}]}, timeout=6)
                vals = (r.json().get("result") or {}).get("value") if r.status_code == 200 else None
                if vals is None:
                    continue
                held = sum(float(a["account"]["data"]["parsed"]["info"]["tokenAmount"]["uiAmount"] or 0) for a in vals)
                if held < 0.8 * p["init_buy"]:
                    p["dev_sold"] = True; self.bump("dev_sold")
            except Exception:
                self.bump("dev_rpc_err")
            await asyncio.sleep(1.0)

    def heartbeat(self):
        hb = dict(self.stats, tracked=len(self.pos), sol_usd=self.sol_usd, **self.cnt)
        self.con.execute("INSERT OR REPLACE INTO meta VALUES('heartbeat', ?)", (json.dumps(hb),))
        self.con.execute("INSERT OR REPLACE INTO meta VALUES('summary', ?)", (json.dumps(summary(self.con, d212_path=D212_DB)),))
        return hb


# ---------------- summary
def _cohort(con, cohort, since=None):
    rows = [dict(r) for r in con.execute("SELECT * FROM trades WHERE cohort=? AND entry_ts IS NOT NULL", (cohort,))]
    return stats_of(rows)


def stats_of(rows, win_key="pnl_usd"):
    closed = [r for r in rows if r["status"] in ("closed", "sold")]
    stuck = [r for r in rows if r["status"] == "stuck"]
    opn = [r for r in rows if r["status"] in ("open", "exiting")]
    s = lambda xs, k: sum((x[k] or 0.0) for x in xs)
    n = len(rows)
    tot = s(closed, "pnl_usd") + s(stuck, "pnl_usd") + s(opn, "last_pnl")
    return {"entered": n, "closed": len(closed), "wins": sum(1 for r in closed if r["pnl_usd"] > 0),
            "win_rate_closed_pct": round(100.0 * sum(1 for r in closed if r["pnl_usd"] > 0) / len(closed), 1) if closed else None,
            "net_closed_usd": round(s(closed, "pnl_usd"), 2), "stuck": len(stuck), "stuck_loss_usd": round(s(stuck, "pnl_usd"), 2),
            "open": len(opn), "open_mtm_usd": round(s(opn, "last_pnl"), 2), "net_total_usd": round(tot, 2),
            "avg_per_entry_usd": round(tot / n, 2) if n else None,
            "avg_hold_closed_s": round(s(closed, "hold_s") / len(closed), 0) if closed else None}


def summary(con, d212_path=D212_DB, now=None):
    now = time.time() if now is None else now
    q = lambda s, a=(): [dict(r) for r in con.execute(s, a).fetchall()]
    t0 = (q("SELECT MIN(ts) t FROM launches")[0]["t"]) or now
    out = {"ts": now, "label": "Dev trading (paper)", "since": t0,
           "launches_seen": q("SELECT COUNT(*) n FROM launches")[0]["n"],
           "decisions": {r["decision"]: r["n"] for r in q("SELECT decision, COUNT(*) n FROM launches GROUP BY 1")},
           "skip_reasons": {r["reason"]: r["n"] for r in q("SELECT substr(reason,1,45) reason, COUNT(*) n FROM launches WHERE decision='skip' GROUP BY 1 ORDER BY 2 DESC LIMIT 8")},
           "devs_good": q("SELECT COUNT(*) n FROM devs WHERE status='good'")[0]["n"], "devs_scored": q("SELECT COUNT(*) n FROM devs")[0]["n"],
           "dev": _cohort(con, "dev"), "skip_sample": _cohort(con, "skip_sample"),
           "exit_reasons": {r["exit_reason"]: r["n"] for r in q("SELECT exit_reason, COUNT(*) n FROM trades WHERE exit_reason IS NOT NULL GROUP BY 1")}}
    try:
        d = sqlite3.connect(f"file:{d212_path}?mode=ro", uri=True)
        d.row_factory = sqlite3.Row
        rows = [dict(r) for r in d.execute("SELECT * FROM trades WHERE entry_ts IS NOT NULL AND entry_ts>=?", (t0,))]
        for r in rows:
            r["status"] = "closed" if r["status"] == "sold" else r["status"]
        out["d212_same_window"] = stats_of(rows)
    except Exception as e:
        out["d212_same_window"] = {"error": type(e).__name__}
    return out


def format_summary(d):
    L = [f"{d['label']} - $25 per buy, paper only · window since {time.strftime('%b %d %H:%M', time.localtime(d['since']))} CT",
         f"launches seen {d['launches_seen']} · {d['decisions']} · devs scored {d['devs_scored']} (good {d['devs_good']})",
         f"skip reasons: {d['skip_reasons']}", f"exits: {d['exit_reasons']}"]
    for k, lab in (("dev", "DEV-FILTERED BUYS"), ("skip_sample", "SKIPPED SAMPLE (same exits)"), ("d212_same_window", "D212 BUY-EVERYTHING (same window, its own 20 s rule)")):
        v = d[k]
        if "error" in v:
            L.append(f"{lab}: n/a ({v['error']})"); continue
        L.append(f"{lab}: entered {v['entered']} · closed {v['closed']} (win {v['win_rate_closed_pct']}%) · stuck {v['stuck']} ${v['stuck_loss_usd']:+.2f}"
                 f" · open {v['open']} ${v['open_mtm_usd']:+.2f} · NET ${v['net_total_usd']:+.2f} · per entry ${v['avg_per_entry_usd']}")
    return "\n".join(L)


# ---------------- process
async def score_loop(sd):
    while True:
        c = await sd.scoreq.get()
        try:
            await sd.score(c)
        except Exception as e:
            sd.bump("score_err"); log.info(f"score {type(e).__name__} {str(e)[:80]}")
            sd._save_dev(c, "bad", "scoring error", 0, 0, 0, SHORT_TTL_S)
        finally:
            sd.queued.discard(c)
        await asyncio.sleep(2.5)                              # polite: DexScreener + RugCheck


async def seed_loop(sd):
    """Pre-score the devs our feed has seen 3+ times (>= 2 earlier launches), newest first, so the entry path is a cache hit."""
    while True:
        try:
            now = time.time()
            d = sqlite3.connect(f"file:{D212_DB}?mode=ro", uri=True)
            cands = [r[0] for r in d.execute("SELECT creator FROM trades GROUP BY creator HAVING COUNT(*)>=3 ORDER BY MAX(create_ts) DESC LIMIT 400")]
            d.close()
            n = 0
            for c in cands:
                if c and not sd.dev_state(c, now) and c not in sd.queued and not sd.scoreq.full():
                    sd.queued.add(c); sd.scoreq.put_nowait(c); n += 1
            log.info(f"seed queued {n} devs")
        except Exception as e:
            log.info(f"seed {type(e).__name__}")
        await asyncio.sleep(1800)


async def dev_watch_loop(sd):
    while True:
        try:
            await sd.dev_watch_once()
        except Exception:
            pass
        await asyncio.sleep(2)


async def hb_loop(sd):
    while True:
        await asyncio.sleep(60)
        hb = sd.heartbeat()
        log.info("hb " + " ".join(f"{k}={v}" for k, v in hb.items()))


async def main():
    W.setup_log(LOG_PATH)
    global log
    log = W.log
    con = open_db()
    con.execute("UPDATE trades SET status='no_entry', why='restart before entry' WHERE status='pending'")
    try:
        d212 = sqlite3.connect(f"file:{D212_DB}?mode=ro", uri=True); d212.row_factory = sqlite3.Row
    except Exception:
        d212 = None
    async with httpx.AsyncClient(headers={"User-Agent": "desk-sniper-dev/1"}) as http:
        sd = SniperDev(con, http, d212=d212)
        for r in con.execute("SELECT * FROM trades WHERE status IN ('open','exiting')").fetchall():     # reload: restart keeps open bags
            r = dict(r)
            sd.pos[r["mint"]] = {"id": r["id"], "mint": r["mint"], "curve": r["curve"], "creator": r["creator"], "cohort": r["cohort"], "state": "open",
                                 "create_ts": r["create_ts"], "entry_ts": r["entry_ts"], "ticket_usd": r["ticket_usd"], "ticket_sol": r["ticket_sol"],
                                 "sol_usd": r["sol_usd"], "tokens": r["tokens"], "entry_px": r["entry_px"], "peak": r["entry_px"], "spot0": r["spot0"],
                                 "last": None, "last_change": time.time(), "miss_since": None, "armed": False, "dev_checked": 9, "init_buy": 0, "next": time.time() + 2}
        log.info(f"start paper only; sample={SAMPLE_P} reloaded={len(sd.pos)}")
        await asyncio.gather(W.feed_loop(sd), W.price_loop(sd), hb_loop(sd), score_loop(sd), seed_loop(sd), dev_watch_loop(sd))


if __name__ == "__main__":
    if "--summary" in sys.argv:
        print(format_summary(summary(open_db())))
    else:
        asyncio.run(main())
