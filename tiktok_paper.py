"""DECISION 214 (owner t1125u): the other four TikTok strategies, PAPER ONLY (Dev trading is D213, sniper_dev.py).
No orders, no wallet, no GMGN, no Helius, no push. Own DB data/tiktok_paper.db, own unit desk-tiktok-paper (MemoryMax 150M).
All four are priced from the free DexScreener tokens API (one batched call per <= 30 mints, >= 1.2 s apart) so one engine serves them:
  onchain  paper copy of udH4u5k3 / A7NPQ / DDW7 (free public-RPC logsSubscribe + getTransaction; no Helius). Entry >= 4 s after his buy.
           Exit: trail armed +20% / 10% off peak, -40% stop, 120 min.
  news     new PumpPortal create whose symbol/name word matches a trending keyword (CoinGecko trending, DexScreener boosts, Google News
           RSS titles). Entry at the first DexScreener price after the coin has a pair (<= 10 min wait). Exit: trail +20% / 10%, -35%, 24 h.
  scalp    DIP_V1-style dip entry on established coins (age >= 24 h, liq >= $100k, mc >= $250k): 20-30% under the 60 min high on heavy
           selling (m5 sells >= 60%), then >= 1% off the low with no new low for 2 min. Three books on the same entry: TP +15% / +20% / +30%,
           -10% stop, 60 min. Universe = DexScreener boosts (GeckoTerminal is rate limited from this droplet).
  utility  DexScreener community-takeover coins (stand-in for utility/community). Exit: trail +25% / 15% off peak, -30%, 24 h.
DECISION 215 (owner t1132u): News, Scalping and Utility are removed (their loops no longer run; open paper rows marked 'removed'),
and Dev trading (desk-sniper-dev) is stopped; all archived in /root/paper_archive_20261215/. Only On-chain keeps trading, on paper.
D215 realistic cost model for On-chain (calibrated on the desk's own Strat B LIVE fills, see DECISIONS.md): the D214 costs (1% swap fee
per side, price impact = ticket / (liq/2), $0.14 tx fee per side) plus an execution/delay haircut of 1.8% per side.
  gross = ticket * (exit mid / entry mid - 1), no costs.  net = realistic-cost P&L (stored in pnl_net_usd, cost in cost_usd).
  pnl_usd / last_pnl keep the D214 definition (history stays comparable).

Fill model (all): $25, price impact = ticket / (liq/2) each side, 1% fee each side, $0.14 per transaction. Coarser than D212's curve
reads: prices are DexScreener polls (10 s while young, 30 s later), so stops/targets fill at the polled price. Stuck (no price 10 min or
24 h/max-hold passes without exit) is counted at the last mark-to-market net value.
"""
from __future__ import annotations
import asyncio, collections, json, logging, os, re, sqlite3, sys, time, xml.etree.ElementTree as ET
from pathlib import Path
import httpx

E = lambda k, d: type(d)(os.environ.get(k, d))
ROOT = Path(__file__).resolve().parent
DB_PATH = E("TT_DB", str(ROOT / "data" / "tiktok_paper.db"))
LOG_PATH = E("TT_LOG", str(ROOT / "logs" / "tiktok_paper.log"))
TICKET_USD, FEE, TX_FEE = E("TT_TICKET_USD", 25.0), 0.01, E("TT_TX_FEE_USD", 0.14)
EXEC_HAIRCUT = E("TT_EXEC_HAIRCUT", 0.018)          # D215: extra execution/delay cost per side, on top of the D214 costs
ACTIVE = ("onchain",)                               # D215: News / Scalping / Utility removed (owner t1132u)
REMOVED = ("news", "scalp", "utility")
DEX = "https://api.dexscreener.com"
MIN_LIQ = 3000.0
log = logging.getLogger("tiktok")

ONCHAIN = {"udH4u5k3vWX7izz119MHDckeLE6pxdypupWtd41JfJL": "udH4", "A7NPQHU5fUhBmXjgr2worNKhnbnjekwhFFxzUVb9vANf": "A7NPQ",
           "DDW7yTE9cLrDr5KM6rWdB1unwYCSmEAPZX9ZhrAhQ9MF": "DDW7"}
PROFILES = {                                           # arm/trail/stop/tp in %, hold in s
    "onchain": dict(arm=20, trail=10, stop=40, tp=None, hold=7200), "news": dict(arm=20, trail=10, stop=35, tp=None, hold=86400),
    "utility": dict(arm=25, trail=15, stop=30, tp=None, hold=86400),
    "scalp15": dict(arm=None, trail=None, stop=10, tp=15, hold=3600), "scalp20": dict(arm=None, trail=None, stop=10, tp=20, hold=3600),
    "scalp30": dict(arm=None, trail=None, stop=10, tp=30, hold=3600)}
NAMES = {"onchain": "On-chain (watch-list wallets)", "news": "News / narrative", "scalp": "Scalping (dip)", "utility": "Utility / community (CTO)",
         "dev": "Dev trading"}
GIVEUP_S = {"onchain": 180, "news": 600, "scalp": 60, "utility": 180}
STUCK_NOPRICE_S = 600.0
SCHEMA = """
CREATE TABLE IF NOT EXISTS positions(id INTEGER PRIMARY KEY AUTOINCREMENT, strat TEXT, variant TEXT, mint TEXT, name TEXT, note TEXT,
  signal_ts REAL, ready_ts REAL, status TEXT, why TEXT, entry_ts REAL, entry_lag REAL, px0 REAL, entry_px REAL, liq0 REAL, ticket_usd REAL, tokens REAL,
  peak REAL, last_px REAL, last_liq REAL, last_px_ts REAL, last_pnl REAL, exit_ts REAL, exit_px REAL, exit_reason TEXT, pnl_usd REAL, hold_s REAL,
  pnl_gross_usd REAL, pnl_net_usd REAL, cost_usd REAL, last_gross REAL, last_net REAL);
CREATE INDEX IF NOT EXISTS pos_status ON positions(status);
CREATE INDEX IF NOT EXISTS pos_sm ON positions(strat, mint);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
"""


def open_db(path=DB_PATH):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    have = {r[1] for r in con.execute("PRAGMA table_info(positions)")}
    for col in ("pnl_gross_usd", "pnl_net_usd", "cost_usd", "last_gross", "last_net"):     # D215 migration
        if col not in have:
            con.execute(f"ALTER TABLE positions ADD COLUMN {col} REAL")
    return con


def setup_log(path=LOG_PATH):
    import logging.handlers
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    h = logging.handlers.RotatingFileHandler(path, maxBytes=5_000_000, backupCount=2)
    h.setFormatter(logging.Formatter("%(asctime)s\t%(message)s"))
    log.handlers[:] = [h]; log.setLevel(logging.INFO); log.propagate = False


# ---------------- pure helpers (tests)
def fnum(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def curve_liq(pair):
    """Liquidity for a pump.fun bonding-curve pair, which DexScreener lists with no liquidity field: twice the curve's virtual SOL reserve
    in USD (virtual reserves start 30 SOL / 1.073e9 tokens, constant product), so impact = ticket / (liq/2) matches a curve buy."""
    liq = fnum((pair.get("liquidity") or {}).get("usd"))
    if liq:
        return liq
    px, nat = fnum(pair.get("priceUsd")), fnum(pair.get("priceNative"))
    if pair.get("dexId") == "pumpfun" and px and nat and nat > 0:
        return 2.0 * ((30.0 * 1.073e9 * nat) ** 0.5) * (px / nat)
    return 0.0


def impact(ticket, liq):
    return min(0.5, ticket / max((liq or 0.0) / 2.0, 1.0))


def fill_entry(px, ticket, liq):
    eff = px * (1 + impact(ticket, liq))
    return eff, ticket * (1 - FEE) / eff


def net_pnl(tokens, px, liq, ticket):
    return tokens * px * (1 - impact(ticket, liq)) * (1 - FEE) - ticket - 2 * TX_FEE


def gross_pnl(ticket, px0, px):
    """D215: mid-to-mid P&L with no costs at all."""
    if not px0 or px is None:
        return None
    return ticket * (px / px0 - 1.0)


def realistic_net(ticket, px0, liq0, px, liq):
    """D215 realistic-cost P&L: D214 fill model (impact both sides, 1% fee both sides, $0.14 per tx) + 1.8% execution haircut per side."""
    if not px0:
        return None
    eff = px0 * (1 + impact(ticket, liq0)) * (1 + EXEC_HAIRCUT)
    toks = ticket * (1 - FEE) / eff
    return toks * (px or 0.0) * (1 - impact(ticket, liq)) * (1 - EXEC_HAIRCUT) * (1 - FEE) - ticket - 2 * TX_FEE


def exit_reason(prof, entry, peak, armed, px, age):
    """-> reason | None. `armed` is the state BEFORE this read (a trail never fires on the arming read)."""
    if px <= entry * (1 - prof["stop"] / 100.0):
        return "stop"
    if prof.get("tp") and px >= entry * (1 + prof["tp"] / 100.0):
        return "tp"
    if prof.get("arm") and armed and px <= max(peak * (1 - prof["trail"] / 100.0), entry * (1 + prof["arm"] / 100.0)):
        return "trail"
    if age >= prof["hold"]:
        return "max_hold"
    return None


STOP = {"the", "and", "for", "with", "this", "that", "from", "coin", "token", "pump", "moon", "crypto", "news", "price", "market", "after", "over",
        "amid", "says", "will", "into", "more", "than", "what", "when", "your", "bitcoin", "solana", "sol", "btc", "eth", "usdt", "usdc", "meme", "memecoin",
        "memecoins", "just", "new", "now", "how", "why", "who", "top", "week", "today", "buy", "sell", "dog", "cat", "pepe", "inu", "ai"}


def keywords_from(texts):
    out = collections.Counter()
    for t in texts:
        for w in re.findall(r"[A-Za-z][A-Za-z0-9]{3,14}", t or ""):
            w = w.lower()
            if w not in STOP:
                out[w] += 1
    return out


def news_match(name, symbol, kw):
    words = {w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9]{2,14}", f"{name or ''} {symbol or ''}")}
    hit = sorted(w for w in words if w in kw and w not in STOP)
    return hit


def dip_signal(hist, now, px, sells_share, last_signal=0.0):
    """hist = [(ts, px)] over the last 60 min. 20-30% under the 60 min high within 30 min, heavy selling, >= 1% off the low, no new low for 2 min."""
    h = [(t, p) for t, p in hist if now - t <= 3600]
    if len(h) < 20 or now - h[0][0] < 600 or now - last_signal < 3600:
        return None
    hi_t, hi = max(h, key=lambda x: x[1])
    lo_t, lo = min(((t, p) for t, p in h if t >= hi_t), key=lambda x: x[1])
    if now - hi_t > 1800:
        return None
    drop = 100.0 * (hi - lo) / hi
    if not (20.0 <= drop <= 30.0) or (sells_share or 0) < 60.0:
        return None
    if px < lo * 1.01 or now - lo_t < 120 or px > lo * 1.10:
        return None
    return {"drop": round(drop, 1), "high": hi, "low": lo}


# ---------------- engine
class Book:
    def __init__(self, con, http=None, now=time.time):
        self.con, self.http, self.now = con, http, now
        self.pending, self.open = {}, {}        # id -> dict
        self.state = {}                          # id -> peak/armed
        self.cnt = collections.Counter()
        self.last_call = 0.0
        self.hourly = collections.defaultdict(collections.deque)

    def allow(self, strat, per_hour, now=None):
        now = self.now() if now is None else now
        dq = self.hourly[strat]
        while dq and now - dq[0] > 3600:
            dq.popleft()
        if len(dq) >= per_hour:
            return False
        dq.append(now); return True

    def seen_recently(self, strat, mint, within=21600):
        r = self.con.execute("SELECT 1 FROM positions WHERE strat=? AND mint=? AND signal_ts>? LIMIT 1", (strat, mint, self.now() - within)).fetchone()
        return r is not None

    def signal(self, strat, mint, name, note="", delay=4.0, variants=None):
        if strat not in ACTIVE:                          # D215: removed strategies never open positions
            return 0
        now = self.now()
        if self.seen_recently(strat, mint, 3600 if strat == "scalp" else 21600):
            return 0
        n = 0
        for v in variants or [strat]:
            cur = self.con.execute("INSERT INTO positions(strat,variant,mint,name,note,signal_ts,ready_ts,status) VALUES(?,?,?,?,?,?,?,?)",
                                   (strat, v, mint, name, note, now, now + delay, "pending"))
            self.pending[cur.lastrowid] = {"id": cur.lastrowid, "strat": strat, "variant": v, "mint": mint, "ready": now + delay, "signal": now}
            n += 1
        self.cnt["signals_" + strat] += 1
        return n

    async def dex(self, mints):
        out = {}
        for i in range(0, len(mints), 30):
            wait = 1.2 - (time.time() - self.last_call)
            if wait > 0:
                await asyncio.sleep(wait)
            self.last_call = time.time()
            try:
                r = await self.http.get(f"{DEX}/tokens/v1/solana/" + ",".join(mints[i:i + 30]), timeout=15)
                if r.status_code == 429:
                    self.cnt["dex429"] += 1; await asyncio.sleep(20); continue
                data = r.json() if r.status_code == 200 else []
            except Exception:
                self.cnt["dex_err"] += 1; continue
            for p in data if isinstance(data, list) else []:
                m = (p.get("baseToken") or {}).get("address")
                liq = curve_liq(p)
                if m and (m not in out or liq > out[m]["liq"]):
                    out[m] = {"px": fnum(p.get("priceUsd")), "liq": liq, "mc": fnum(p.get("marketCap")) or fnum(p.get("fdv")),
                              "name": (p.get("baseToken") or {}).get("name"), "sym": (p.get("baseToken") or {}).get("symbol"),
                              "m5s": (p.get("txns") or {}).get("m5", {}).get("sells", 0), "m5b": (p.get("txns") or {}).get("m5", {}).get("buys", 0),
                              "created": fnum(p.get("pairCreatedAt"))}
        return out

    def apply(self, quotes, now):
        self.con.execute("BEGIN")
        try:
            for pid, p in list(self.pending.items()):
                if now < p["ready"]:
                    continue
                q = quotes.get(p["mint"])
                if q and q["px"] and q["liq"] >= MIN_LIQ:
                    self._enter(pid, p, q, now)
                elif now - p["signal"] > GIVEUP_S[p["strat"]]:
                    self.con.execute("UPDATE positions SET status='no_entry', why=? WHERE id=?", ("no DexScreener price / liquidity < $3k in time", pid))
                    self.pending.pop(pid)
            for pid, o in list(self.open.items()):
                q = quotes.get(o["mint"])
                self._manage(pid, o, q, now)
        finally:
            self.con.execute("COMMIT")

    def _enter(self, pid, p, q, now):
        eff, toks = fill_entry(q["px"], TICKET_USD, q["liq"])
        self.con.execute("UPDATE positions SET status='open', entry_ts=?, entry_lag=?, px0=?, entry_px=?, liq0=?, ticket_usd=?, tokens=?, peak=?, last_px=?, last_liq=?, last_px_ts=?, name=COALESCE(name,?) WHERE id=?",
                         (now, now - p["signal"], q["px"], eff, q["liq"], TICKET_USD, toks, eff, q["px"], q["liq"], now, q.get("name"), pid))
        row = dict(self.con.execute("SELECT * FROM positions WHERE id=?", (pid,)).fetchone())
        row["armed"] = False
        self.open[pid] = row
        self.pending.pop(pid, None)
        self.cnt["entered"] += 1

    def _manage(self, pid, o, q, now):
        prof = PROFILES[o["variant"]]
        age = now - o["entry_ts"]
        if not q or not q["px"]:
            if now - (o["last_px_ts"] or o["entry_ts"]) >= STUCK_NOPRICE_S:
                return self._close(pid, o, "stuck", "no_price", o["last_px"], o["last_liq"], now)
            return
        px, liq = q["px"], q["liq"] or o["last_liq"]
        o.update(last_px=px, last_liq=liq, last_px_ts=now)
        arming = bool(prof.get("arm")) and not o["armed"] and px >= o["entry_px"] * (1 + prof["arm"] / 100.0)
        r = None if arming else exit_reason(prof, o["entry_px"], o["peak"], o["armed"], px, age)
        o["peak"] = max(o["peak"], px)
        if arming:
            o["armed"] = True
        if r:
            return self._close(pid, o, "closed", r, px, liq, now)
        pnl = net_pnl(o["tokens"], px, liq, o["ticket_usd"])
        g, n = gross_pnl(o["ticket_usd"], o["px0"], px), realistic_net(o["ticket_usd"], o["px0"], o["liq0"], px, liq)
        self.con.execute("UPDATE positions SET peak=?, last_px=?, last_liq=?, last_px_ts=?, last_pnl=?, last_gross=?, last_net=? WHERE id=?",
                         (o["peak"], px, liq, now, pnl, g, n, pid))

    def _close(self, pid, o, status, reason, px, liq, now):
        pnl = net_pnl(o["tokens"], px or 0.0, liq or 0.0, o["ticket_usd"])
        g = gross_pnl(o["ticket_usd"], o["px0"], px or 0.0)
        n = realistic_net(o["ticket_usd"], o["px0"], o["liq0"], px or 0.0, liq or 0.0)
        self.con.execute("UPDATE positions SET status=?, exit_ts=?, exit_px=?, exit_reason=?, pnl_usd=?, last_pnl=?, hold_s=?, pnl_gross_usd=?, pnl_net_usd=?, "
                         "cost_usd=?, last_gross=?, last_net=? WHERE id=?",
                         (status, now, px, reason, pnl, pnl, now - o["entry_ts"], g, n, (g - n) if g is not None and n is not None else None, g, n, pid))
        self.open.pop(pid, None)
        self.cnt["closed" if status == "closed" else "stuck"] += 1

    def due_mints(self, now):
        m = {p["mint"] for p in self.pending.values() if now >= p["ready"]}
        for o in self.open.values():
            age = now - o["entry_ts"]
            if now - (o["last_px_ts"] or 0) >= (10 if age < 300 else 30):
                m.add(o["mint"])
        return sorted(m)

    def reload(self):
        now = self.now()
        self.con.execute("UPDATE positions SET status='no_entry', why='restart before entry' WHERE status='pending'")
        for r in self.con.execute("SELECT * FROM positions WHERE status='open'").fetchall():
            r = dict(r); r["armed"] = False; r["last_px_ts"] = now
            self.open[r["id"]] = r

    async def tick(self):
        now = self.now()
        mints = self.due_mints(now)
        if not mints:
            return
        q = await self.dex(mints)
        self.apply(q, self.now())


# ---------------- scorecard (PWA + summary): daily P&L resets at 8 AM CT
def day_start(now):
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    ct = ZoneInfo("America/Chicago")
    d = datetime.fromtimestamp(now, ct)
    s = d.replace(hour=8, minute=0, second=0, microsecond=0)
    if d < s:
        s -= timedelta(days=1)
    return s.timestamp()


def _agg(rows, since):
    done = [r for r in rows if r["status"] in ("closed", "stuck", "sold") and r.get("exit_ts")]
    td = [r for r in done if r["exit_ts"] >= since]
    w = lambda xs: sum(1 for r in xs if (r["pnl_usd"] or 0) > 0)
    f = lambda xs: round(sum((r["pnl_usd"] or 0.0) for r in xs), 2)
    opn = [r for r in rows if r["status"] in ("open", "exiting")]
    return {"today": {"netUsd": f(td), "trades": len(td), "wins": w(td), "stuck": sum(1 for r in td if r["status"] == "stuck")},
            "all": {"netUsd": f(done), "trades": len(done), "wins": w(done), "stuck": sum(1 for r in done if r["status"] == "stuck")},
            "open": len(opn), "openMtmUsd": round(sum((r.get("last_pnl") or 0.0) for r in opn), 2)}


def _oc_gross(r, px):
    g = gross_pnl(r.get("ticket_usd") or TICKET_USD, r.get("px0"), px)
    return g if g is not None else 0.0


def _oc_net(r, px, liq):
    n = realistic_net(r.get("ticket_usd") or TICKET_USD, r.get("px0"), r.get("liq0"), px, liq)
    return n if n is not None else 0.0


def scorecard(now=None, tt_path=DB_PATH, dev_path=None):
    """DECISION 215: the PWA payload for the On-chain paper strategy only: gross (no costs) and net (realistic costs),
    Today since 8 AM CT + all-time, closed and open (marked to market). Computed from prices, so old rows are included."""
    now = time.time() if now is None else now
    since = day_start(now)
    try:
        con = sqlite3.connect(f"file:{tt_path}?mode=ro", uri=True); con.row_factory = sqlite3.Row
        rows = [dict(r) for r in con.execute("SELECT * FROM positions WHERE strat='onchain' AND status IN ('open','closed','stuck') AND entry_ts IS NOT NULL")]
        con.close()
    except Exception:
        rows = []
    done = [r for r in rows if r["status"] in ("closed", "stuck")]
    opn = [r for r in rows if r["status"] == "open"]
    for r in done:
        r["_g"], r["_n"] = _oc_gross(r, r["exit_px"] if r["exit_px"] is not None else (r["last_px"] or 0.0)), None
        r["_n"] = _oc_net(r, r["exit_px"] if r["exit_px"] is not None else (r["last_px"] or 0.0), r["last_liq"])
    for r in opn:
        r["_g"], r["_n"] = _oc_gross(r, r["last_px"] or 0.0), _oc_net(r, r["last_px"] or 0.0, r["last_liq"])

    def agg(xs):
        f = lambda k: round(sum(r[k] for r in xs), 2)
        return {"trades": len(xs), "grossUsd": f("_g"), "netUsd": f("_n"), "costUsd": round(sum(r["_g"] - r["_n"] for r in xs), 2),
                "winsGross": sum(1 for r in xs if r["_g"] > 0), "winsNet": sum(1 for r in xs if r["_n"] > 0),
                "wins": sum(1 for r in xs if r["_n"] > 0), "stuck": sum(1 for r in xs if r["status"] == "stuck")}
    td = [r for r in done if (r["exit_ts"] or 0) >= since]
    wallets = {}
    for r in done:
        w = (r.get("note") or "?").split(" ")[0]
        d = wallets.setdefault(w, {"trades": 0, "grossUsd": 0.0, "netUsd": 0.0})
        d["trades"] += 1; d["grossUsd"] = round(d["grossUsd"] + r["_g"], 2); d["netUsd"] = round(d["netUsd"] + r["_n"], 2)
    s = {"key": "onchain", "name": NAMES["onchain"], "today": agg(td), "all": agg(done),
         "open": len(opn), "openGrossUsd": round(sum(r["_g"] for r in opn), 2), "openNetUsd": round(sum(r["_n"] for r in opn), 2),
         "wallets": wallets,
         "recent": [{"name": r["name"], "variant": r["variant"], "grossUsd": round(r["_g"], 2), "netUsd": round(r["_n"], 2), "pnlUsd": round(r["_n"], 2),
                     "status": r["status"], "exit": r["exit_reason"], "ts": r["exit_ts"] or r["entry_ts"]}
                    for r in sorted(rows, key=lambda r: -(r["exit_ts"] or r["entry_ts"] or 0))[:8]]}
    s["openMtmUsd"] = s["openNetUsd"]
    return {"ts": now, "dayStart": since, "label": "TikTok strats (paper)", "ticketUsd": TICKET_USD, "strats": [s], "d215": True,
            "today": s["today"]["netUsd"], "todayGross": s["today"]["grossUsd"], "allTime": s["all"]["netUsd"], "allTimeGross": s["all"]["grossUsd"],
            "costModel": {"swapFeePctSide": FEE * 100, "impact": "ticket / (liquidity/2) per side", "txFeeUsdSide": TX_FEE,
                          "execHaircutPctSide": EXEC_HAIRCUT * 100,
                          "text": f"Net = after realistic costs: {FEE * 100:g}% swap fee + price impact (ticket / half the liquidity) + "
                                  f"${TX_FEE:.2f} tx fee + {EXEC_HAIRCUT * 100:g}% execution/delay haircut, each side. "
                                  "Calibrated on the desk's own Strat B live fills (~$20 tickets). Gross = price move only, no costs."}}


def format_summary(d):
    L = [f"{d['label']} · today since {time.strftime('%b %d %H:%M', time.localtime(d['dayStart']))}"]
    for s in d["strats"]:
        a, t = s["all"], s["today"]
        L.append(f"{s['name']}: today net ${t['netUsd']:+.2f} / gross ${t['grossUsd']:+.2f} ({t['trades']} closed) · "
                 f"all-time net ${a['netUsd']:+.2f} / gross ${a['grossUsd']:+.2f} ({a['trades']} closed, wins net {a['winsNet']} / gross {a['winsGross']}) · "
                 f"open {s['open']} (net ${s['openNetUsd']:+.2f} / gross ${s['openGrossUsd']:+.2f})")
    return "\n".join(L)


# ---------------- feeds
async def onchain_loop(bk):
    import websockets
    import early_scanner as es
    q: asyncio.Queue = asyncio.Queue(maxsize=300)

    async def worker():
        while True:
            w, sig = await q.get()
            tx = None
            for url in es.RPC_HTTP:
                try:
                    r = await bk.http.post(url, json={"jsonrpc": "2.0", "id": 1, "method": "getTransaction",
                                                      "params": [sig, {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 0, "commitment": "confirmed"}]}, timeout=15)
                    tx = (r.json() or {}).get("result") if r.status_code == 200 else None
                    if tx:
                        break
                except Exception:
                    continue
            for mint in es.smart_buys_from_tx(tx, w):
                if bk.allow("onchain", 12):
                    bk.signal("onchain", mint, None, f"{ONCHAIN[w]} bought", delay=4.0)
            await asyncio.sleep(1.5)
    asyncio.ensure_future(worker())
    back, i = 5, 0
    while True:
        url = es.RPC_WS[i % len(es.RPC_WS)]
        try:
            async with websockets.connect(url, max_size=2 ** 20, ping_interval=30) as ws:
                ids, subs = {}, {}
                for n, w in enumerate(ONCHAIN):
                    await ws.send(json.dumps({"jsonrpc": "2.0", "id": n + 1, "method": "logsSubscribe", "params": [{"mentions": [w]}, {"commitment": "confirmed"}]}))
                    ids[n + 1] = w
                log.info(f"onchain ws {url.split('//')[1]}"); back = 5
                async for raw in ws:
                    d = json.loads(raw)
                    if "id" in d and d.get("result") is not None and d["id"] in ids:
                        subs[d["result"]] = ids[d["id"]]; continue
                    pr = d.get("params") or {}
                    w = subs.get(pr.get("subscription")); v = ((pr.get("result") or {}).get("value") or {})
                    if w and v.get("signature") and v.get("err") is None and not q.full():
                        q.put_nowait((w, v["signature"]))
        except Exception as e:
            log.info(f"onchain ws down {type(e).__name__}")
        i += 1
        await asyncio.sleep(back); back = min(back * 2, 300)


async def news_loop(bk):
    import websockets
    kw: dict = {}

    async def refresh():
        while True:
            texts = []
            try:
                r = await bk.http.get("https://api.coingecko.com/api/v3/search/trending", timeout=15)
                if r.status_code == 200:
                    for c in r.json().get("coins") or []:
                        texts += [c["item"].get("name") or "", c["item"].get("symbol") or ""]
                r = await bk.http.get(DEX + "/token-boosts/top/v1", timeout=15)
                if r.status_code == 200:
                    texts += [(x.get("description") or "")[:80] for x in r.json()[:30]]
                r = await bk.http.get("https://news.google.com/rss/search?q=memecoin+OR+solana+OR+crypto&hl=en-US&gl=US&ceid=US:en", timeout=15)
                if r.status_code == 200:
                    texts += [(it.findtext("title") or "") for it in ET.fromstring(r.text).iter("item")][:60]
            except Exception as e:
                log.info(f"keywords {type(e).__name__}")
            kw.clear(); kw.update(keywords_from(texts))
            bk.cnt["keywords"] = len(kw)
            await asyncio.sleep(900)
    asyncio.ensure_future(refresh())
    back = 2
    while True:
        try:
            async with websockets.connect("wss://pumpportal.fun/api/data", max_size=2 ** 20, ping_interval=20, ping_timeout=20) as ws:
                await ws.send(json.dumps({"method": "subscribeNewToken"})); back = 2
                async for raw in ws:
                    try:
                        ev = json.loads(raw)
                    except ValueError:
                        continue
                    if ev.get("txType") != "create" or not kw:
                        continue
                    bk.cnt["creates"] += 1
                    hit = news_match(ev.get("name"), ev.get("symbol"), kw)
                    if hit and bk.allow("news", 6):
                        bk.signal("news", ev["mint"], ev.get("name"), "keyword " + ",".join(hit), delay=20.0)
        except Exception as e:
            log.info(f"news feed {type(e).__name__}")
        await asyncio.sleep(back); back = min(back * 2, 60)


async def utility_loop(bk):
    while True:
        try:
            r = await bk.http.get(DEX + "/community-takeovers/latest/v1", timeout=15)
            if r.status_code == 200:
                first = not bk.con.execute("SELECT 1 FROM positions WHERE strat='utility' LIMIT 1").fetchone() and not bk.cnt["utility_seeded"]
                for x in r.json():
                    if x.get("chainId") == "solana" and x.get("tokenAddress"):
                        if first:
                            bk.con.execute("INSERT OR IGNORE INTO meta VALUES(?,?)", ("cto_seen_" + x["tokenAddress"], "1"))
                        elif not bk.con.execute("SELECT 1 FROM meta WHERE k=?", ("cto_seen_" + x["tokenAddress"],)).fetchone():
                            bk.con.execute("INSERT OR IGNORE INTO meta VALUES(?,?)", ("cto_seen_" + x["tokenAddress"], "1"))
                            if bk.allow("utility", 10):
                                bk.signal("utility", x["tokenAddress"], None, "community takeover", delay=3.0)
                bk.cnt["utility_seeded"] = 1       # coins already listed at first start are history, not signals
        except Exception as e:
            log.info(f"cto {type(e).__name__}")
        await asyncio.sleep(300)


async def scalp_loop(bk):
    hist = collections.defaultdict(lambda: collections.deque(maxlen=130))
    last_sig: dict = {}
    while True:
        try:
            r = await bk.http.get(DEX + "/token-boosts/top/v1", timeout=15)
            r2 = await bk.http.get(DEX + "/token-boosts/latest/v1", timeout=15)
            mints = []
            for rr in (r, r2):
                if rr.status_code == 200:
                    mints += [x["tokenAddress"] for x in rr.json() if x.get("chainId") == "solana" and x.get("tokenAddress")]
            mints = list(dict.fromkeys(mints))[:120]
            for _ in range(10):                                  # re-poll the same universe every 30 s for 5 min, then refresh the list
                now = time.time()
                quotes = await bk.dex(mints)
                for m, q in quotes.items():
                    if not q["px"]:
                        continue
                    hist[m].append((now, q["px"]))
                    age_h = (now - q["created"] / 1000) / 3600 if q.get("created") else 0
                    if age_h < 24 or q["liq"] < 100_000 or (q["mc"] or 0) < 250_000:
                        continue
                    tot = (q["m5s"] or 0) + (q["m5b"] or 0)
                    sig = dip_signal(list(hist[m]), now, q["px"], 100.0 * q["m5s"] / tot if tot else 0, last_sig.get(m, 0))
                    if sig and bk.allow("scalp", 8):
                        last_sig[m] = now
                        bk.signal("scalp", m, q.get("name"), f"dip -{sig['drop']}% off the 60 min high", delay=3.0, variants=["scalp15", "scalp20", "scalp30"])
                if len(hist) > 400:
                    for m in [k for k, v in hist.items() if not v or now - v[-1][0] > 3600]:
                        hist.pop(m, None)
                await asyncio.sleep(30)
        except Exception as e:
            log.info(f"scalp {type(e).__name__}")
            await asyncio.sleep(60)


async def engine_loop(bk):
    last = 0
    while True:
        try:
            await bk.tick()
            if time.time() - last >= 60:
                last = time.time()
                bk.con.execute("INSERT OR REPLACE INTO meta VALUES('summary', ?)", (json.dumps(scorecard()),))
                log.info("hb " + " ".join(f"{k}={v}" for k, v in sorted(bk.cnt.items())) + f" pending={len(bk.pending)} open={len(bk.open)}")
        except Exception as e:
            log.info(f"engine {type(e).__name__}: {str(e)[:100]}")
        await asyncio.sleep(2)


async def main():
    setup_log()
    con = open_db()
    async with httpx.AsyncClient(headers={"User-Agent": "desk-tiktok-paper/1"}, follow_redirects=True) as http:
        bk = Book(con, http)
        bk.reload()
        log.info(f"start paper only; reloaded open={len(bk.open)}")
        log.info("D215: On-chain only; news / scalp / utility loops are off")
        await asyncio.gather(engine_loop(bk), onchain_loop(bk))


if __name__ == "__main__":
    if "--summary" in sys.argv:
        print(format_summary(scorecard()))
    else:
        asyncio.run(main())
