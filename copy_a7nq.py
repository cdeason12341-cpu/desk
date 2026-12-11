"""DECISION 179 (owner t1000u): curve his_px comes from the pump.fun TradeEvent (or curve lamports / 1.00775). When
cpy_price cannot price the pool (non-SOL quote, e.g. wBTC, or no supported pool), the 5% guard does not use DexScreener:
his price is SOL spent / tokens received from his tx, our price is a free Jupiter SOL→mint quote at the ticket size,
started in pre_submit alongside the target-exited check and the Jupiter sell-back (no added latency). If either is
missing, skip with a clear reason. pxSrc is "chain" / "chain-fresh" or "jupiter". The 5% limit itself is unchanged.

DECISION 178 (owner t993u): two wallets can be followed, each by its own CopyQ (slot 1 = A7NPQ, slot 2 = cpy.wallet2, shipped OFF via
cpy.wallet2_on). Both feed the same a_kind 'cpy' book, so cpy.max_open, the daily and total loss caps are SHARED. Each order records walletSlot /
walletLabel in f_info; a wallet's sells only exit coins it bought. Labels / pushes say 'Copy A7NPQ' or 'Copy 6WoM'.

DECISION 170 (owner t939u, 2026-12-04): live copy trade of ONE public wallet, 'Copy A7NPQ' (a_kind 'cpy').

Detection: logsSubscribe (mentions = the wallet) on the public RPC websocket + a getSignaturesForAddress poll every cpy.poll_s as the
fallback; whichever sees a signature first wins. No paid API. The tx is read (getTransaction, jsonParsed) and classified with
copytrade.classify (buy = token up / SOL down; sell = token down / SOL up).
Buy: only his FIRST buy of a coin (he must hold none of it before the tx; adds are ignored), size = cpy.pct (1%) of his SOL spend in USD,
clamped to cpy.min_usd..cpy.max_usd ($3..$8). Goes through GmgnTrader.f_buy(inst='cpy') = the live Young Coin buy path (one position per
coin across strategies, 24h re-buy block, blocked pools/creators, GMGN rate gate, DexScreener-vs-pool gap, 4% price guard vs the price read
at detection, Jupiter sell-back check, caps incl. cpy.max_open 5 and the cpy.dip_reserve_usd $100 reserve, daily loss kill cpy.max_loss_usd).
Sell: his sell of >= cpy.mirror_min_frac (5%) of a coin we hold = full exit (a $3-$8 ticket can't be sold in proportional pieces
economically: fixed fees per swap > the saving), via GmgnTrader.desk_sell(reason 'cpy mirror'). A sell that arrives while our buy is still
in flight exits as soon as the buy fills. Backstops (strat_f.exit_check): -40% after 60 s, GMGN -60% floor, 120 min max hold; trailing take-profit (D192: arms at cpy.tp_pct, sells cpy.tp_trail_pct under the peak; off when either is 0).
Timing (owner t940u): every copied or skipped trade logs tx block time/slot -> detection -> tx read -> order submit -> our tx landing
(cpy_timing table); median / p90 are in the app section. Never signs anything itself; never FOMO.
"""
from __future__ import annotations
import logging
import asyncio, json, time, statistics
from ctx import iso, make_logger
import fields
import cpy_price
import strat_f as _f
from copytrade import classify, TX_OPTS

I = _f.CPY
LABEL = I.label                       # "Copy A7NPQ": every push headline starts with it
PUSH_KIND = "strat_cpy"
LAM = 1e9
PAIR_TRIES, PAIR_GAP_S = 3, 0.35   # DECISION 173: tighter Dex retries (was 1.0s)
TX_TRIES, TX_GAP_S = 4, 0.20  # DECISION 173: tighter getTransaction retries (was 0.5s); DECISION 202: 12 -> 4 tries
TX_CONC = 6                   # DECISION 202 (owner approval card t1096s4238): at most 6 getTransaction reads in flight, desk-wide
_TX_SEMS: dict = {}


logging.getLogger("httpx").setLevel(logging.WARNING)       # DECISION 204: httpx INFO lines print the full request URL (the Helius key)
logging.getLogger("httpcore").setLevel(logging.WARNING)


def _helius_url():
    """DECISION 204: Helius RPC URL for getTransaction only; None (public RPC only) when no key is installed."""
    import secrets_store
    k = secrets_store.get("HELIUS_API_KEY")
    return f"https://mainnet.helius-rpc.com/?api-key={k}" if k else None


# ------------------------------------------------------------- DECISION 205 (owner card t1103s4287): Helius pacing
# Helius free tier: 10 RPC requests/s and 1M credits a month (1 credit per getTransaction / getSignaturesForAddress per the
# Helius billing page; the API reference lists 10, so the usage log reports calls and the projection assumes 1/call).
HELIUS_RPS, HELIUS_BURST = 8.0, 8           # client-side token bucket, under the 10 req/s limit
HELIUS_MONTH_CREDITS = 1_000_000
HELIUS_CREDITS_PER_CALL = 1
HELIUS_ALERT_FRAC = 0.80                    # Desk alert when the projected month reaches 80% of the free credits
HELIUS_ALERT_EVERY_S = 12 * 3600
HELIUS_POLL_S = 25.0                        # each copied wallet's getSignaturesForAddress poll via Helius (5 wallets = 720 calls/h)
P_BUY, P_UNKNOWN, P_POLL, P_SELL = 0, 1, 1, 2   # lower = served first; buy-looking signals first, sells / other after
HELIUS_WAIT_S = {P_BUY: 3.0, P_UNKNOWN: 2.0, P_SELL: 1.5}   # longest wait for a Helius slot before using the public RPC
WALLET_RATE, WALLET_BURST = 0.05, 10        # per-wallet lookups that do not look like a buy: 3/min, burst 10 (BNnN cannot starve others or the credits)
STALE_S = 60.0                              # a non-buy lookup still waiting for its wallet's share after this long is dropped (counted)
TOKEN_PROGS = ("TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA", "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb")
HINT_PRIO = {"buy": P_BUY, "sell": P_SELL, "unknown": P_UNKNOWN}
_GATES: dict = {}
LOOKUP = {"noise": {}, "stale": {}}         # per-wallet (first 6 chars) counts since start
POLL_LAG: list = []                         # seconds from block time to poll detection, last 200 new poll finds


def log_hint(logs) -> str:
    """DECISION 205: what a logsSubscribe notification says about a tx before we pay to read it.
    noise = the logs are complete and no SPL Token program ran, so the wallet's token balance cannot have changed
    (cannot be a buy or a sell); buy / sell = pump.fun / PumpSwap instruction names; anything else is unknown."""
    if not logs:
        return "unknown"
    logs = [str(x) for x in logs]
    if any("Log truncated" in x for x in logs):
        return "unknown"
    if not any(p in x for x in logs for p in TOKEN_PROGS):
        return "noise"
    buy = any("Instruction: Buy" in x for x in logs)
    sell = any("Instruction: Sell" in x for x in logs)
    if buy and not sell:
        return "buy"
    if sell and not buy:
        return "sell"
    return "unknown"


class HeliusGate:
    """Token bucket shared by every Helius call of the copy engine; waiters are served lowest priority number first."""

    def __init__(self, rate=HELIUS_RPS, burst=HELIUS_BURST, clock=time.monotonic):
        self.rate, self.burst, self.clock = float(rate), float(burst), clock
        self.tokens, self.t = float(burst), clock()
        self.heap: list = []
        self.seq = 0
        self.task = None

    def _refill(self):
        now = self.clock()
        self.tokens = min(self.burst, self.tokens + (now - self.t) * self.rate)
        self.t = now

    def penalize(self, s=0.5):
        """After a Helius 429: pause the whole bucket for about s seconds."""
        self._refill()
        self.tokens = max(-self.rate, min(self.tokens, 0.0) - s * self.rate)

    async def acquire(self, prio, wait_s) -> bool:
        import heapq
        self._refill()
        if not self.heap and self.tokens >= 1:
            self.tokens -= 1
            return True
        fut = asyncio.get_running_loop().create_future()
        heapq.heappush(self.heap, (prio, self.seq, fut))
        self.seq += 1
        if self.task is None or self.task.done():
            self.task = asyncio.ensure_future(self._run())
        try:
            return await asyncio.wait_for(fut, wait_s)
        except asyncio.TimeoutError:
            return False

    async def _run(self):
        import heapq
        while self.heap:
            while self.heap and self.heap[0][2].done():
                heapq.heappop(self.heap)
            if not self.heap:
                break
            self._refill()
            if self.tokens >= 1:
                self.tokens -= 1
                heapq.heappop(self.heap)[2].set_result(True)
                continue
            await asyncio.sleep(max(0.005, (1 - self.tokens) / self.rate))


def _gate() -> HeliusGate:
    loop = asyncio.get_running_loop()
    g = _GATES.get(loop)
    if g is None:
        _GATES.clear()
        g = _GATES[loop] = HeliusGate()
    return g


class HeliusUsage:
    """DECISION 205: Helius calls per CT hour / day (counts only: never the key or the URL)."""
    KEYS = ("getTransaction", "getSignaturesForAddress", "429", "err", "fallback", "busy")

    def __init__(self):
        self.hours: dict = {}
        self.days: dict = {}
        self.since = time.time()
        self.last_alert = 0.0

    @staticmethod
    def hkey(ts=None):
        return time.strftime("%Y-%m-%dT%H", time.localtime(ts or time.time()))

    def note(self, what, ts=None):
        h = self.hours.setdefault(self.hkey(ts), {})
        h[what] = h.get(what, 0) + 1
        if what in ("getTransaction", "getSignaturesForAddress"):
            d = self.hkey(ts)[:10]
            self.days[d] = self.days.get(d, 0) + 1

    def calls(self, hk) -> int:
        h = self.hours.get(hk) or {}
        return int(h.get("getTransaction", 0)) + int(h.get("getSignaturesForAddress", 0))

    def last24(self, now=None) -> int:
        now = now or time.time()
        return sum(self.calls(self.hkey(now - 3600 * i)) for i in range(24))

    def month(self, now=None) -> int:
        m = self.hkey(now)[:7]
        return sum(v for d, v in self.days.items() if d.startswith(m))

    def projected_month_credits(self, now=None) -> float:
        now = now or time.time()
        hours = min(24.0, max(0.25, (now - self.since) / 3600.0))      # at least 15 min of data, so the first hour is not under-read
        return self.last24(now) / hours * 24 * 30 * HELIUS_CREDITS_PER_CALL

    def to_meta(self):
        keep = sorted(self.hours)[-48:]
        return {"hours": {k: self.hours[k] for k in keep}, "days": dict(sorted(self.days.items())[-62:]),
                "since": self.since, "last_alert": self.last_alert}

    def load(self, m):
        if not isinstance(m, dict):
            return
        for k, v in (m.get("hours") or {}).items():
            h = self.hours.setdefault(k, {})
            for kk, vv in (v or {}).items():
                h[kk] = h.get(kk, 0) + int(vv)
        for k, v in (m.get("days") or {}).items():
            self.days[k] = self.days.get(k, 0) + int(v)
        self.since = min(self.since, float(m.get("since") or self.since))
        self.last_alert = float(m.get("last_alert") or 0.0)


USAGE = HeliusUsage()


def _tx_sem():
    """One asyncio.Semaphore(TX_CONC) per running event loop, shared by every wallet's CopyQ."""
    loop = asyncio.get_running_loop()
    sem = _TX_SEMS.get(loop)
    if sem is None:
        _TX_SEMS.clear()
        sem = _TX_SEMS[loop] = asyncio.Semaphore(TX_CONC)
    return sem
QUIET = ("paused: daily loss", "already open", "already held", "positions already open", "budget", "keeping $", "night ticket", "night spend",
         "blocked by desk list", "share has", "not LIVE", "daily loss limit", "off for the day", "already traded by")
SCHEMA = """CREATE TABLE IF NOT EXISTS cpy_timing(id INTEGER PRIMARY KEY, ts REAL, side TEXT, mint TEXT, name TEXT, sig TEXT, slot INTEGER,
  block_ts REAL, detect_ts REAL, read_ts REAL, submit_ts REAL, land_ts REAL, land_slot INTEGER, via TEXT, action TEXT, reason TEXT,
  order_id INTEGER, his_sol REAL, ticket_usd REAL, wallet TEXT);
CREATE INDEX IF NOT EXISTS cpy_timing_ts ON cpy_timing(ts);
CREATE TABLE IF NOT EXISTS cpy_missed(id INTEGER PRIMARY KEY, ts REAL, mint TEXT, name TEXT, reason TEXT, his_px REAL, entry_ref REAL,
  ticket_usd REAL, status TEXT, last_ts REAL, max_px REAL, min_px REAL, last_px REAL, exit_ts REAL, exit_px REAL, mirror_pct REAL,
  mirror_usd REAL, done_ts REAL, wallet TEXT);
CREATE INDEX IF NOT EXISTS cpy_missed_mint ON cpy_missed(mint, status);"""
PAPER_MAX_HOLD_S = 7200.0            # DECISION 190: a paper copy exits like a live one: his sell, -40% after 60 s, or 120 min
TRACK_S = 3600.0                     # t945u: each missed / skipped copy is followed for 60 min
SAMPLE_S = 30.0
FIXED_USD_SOL = 0.00203928 + 2 * 0.001205   # rent + two swaps' fixed fees (strict-backtest cost model)
VAR_COST = 2 * (0.01 + 0.003)                 # GMGN 1% + pool 0.30% per side


def num(v):
    try:
        v = float(v)
        return v if v == v else None
    except (TypeError, ValueError):
        return None


def wallet_loss_today(c, wallet) -> float:
    """DECISION 186: net realized PnL of this source wallet's copy rows (f_info walletSrc = the full address) closed in the current 8 AM CT night."""
    r = c.db.one("SELECT started_at FROM nights WHERE id=?", (c.night,))
    since = float((r or {}).get("started_at") or 0)
    row = c.db.one("SELECT COALESCE(SUM(pnl_usd),0) p FROM gmgn_orders WHERE a_kind='cpy' AND mode='LIVE' AND status='closed' AND closed_at>=? "
                   "AND COALESCE(f_info,'') LIKE ?", (since, '%"walletSrc": "' + str(wallet) + '"%'))
    return round(float((row or {}).get("p") or 0), 2)


def wallet_label(slot, wallet) -> str:
    """'Copy A7NPQ' for slot 1 (unchanged), 'Copy ' + first 4 chars of the wallet for slot 2 (e.g. 'Copy 6WoM')."""
    return LABEL if int(slot) == 1 else "Copy " + str(wallet or "")[:4]


def wallet_list(s) -> list:
    """DECISION 183: cpy.wallets, comma / space separated, de-duplicated, order kept. Empty = old slot 1 / slot 2 mode."""
    raw = str(s["cpy.wallets"] or "").replace("[", " ").replace("]", " ").replace('"', " ").replace(",", " ")
    out = []
    for w in raw.split():
        if 32 <= len(w) <= 44 and w not in out:
            out.append(w)
    return out


def tp_trail_hit(s, entry, prev_peak, price) -> bool:
    """DECISION 192 (owner t1058u): the copy trailing take-profit, for paper copies (live exits use strat_f.exit_check + qf_trail).
    Armed once an EARLIER sample reached +cpy.tp_pct over the entry (the arming sample never sells). Then sell when price falls
    cpy.tp_trail_pct under the running peak, never below the arm level. cpy.tp_pct or cpy.tp_trail_pct 0 = off."""
    try:
        arm, tr = float(s["cpy.tp_pct"] or 0), float(s["cpy.tp_trail_pct"] or 0)
    except (KeyError, TypeError, ValueError):
        return False
    if arm <= 0 or tr <= 0 or not entry or not price:
        return False
    arm_px = entry * (1 + arm / 100.0)
    pk = max(prev_peak or 0.0, price)
    if (prev_peak or 0.0) < arm_px * (1 - 1e-12):
        return False
    return price <= max(arm_px, pk * (1 - tr / 100.0))


def paper_list(s) -> list:
    """DECISION 190 (owner t1054u): cpy.paper_wallets, comma / space separated. A wallet on it is watched but its buys are only SIMULATED."""
    raw = str(s["cpy.paper_wallets"] or "").replace("[", " ").replace("]", " ").replace('"', " ").replace(",", " ")
    return [w for w in raw.split() if 32 <= len(w) <= 44]


def paper_summary(db, wallet=None) -> dict:
    """Paper copies (cpy_missed rows whose reason starts 'paper'): count, closed count, simulated net USD, wins. Never touches gmgn_orders."""
    try:
        q = "SELECT * FROM cpy_missed WHERE reason LIKE 'paper%'" + (" AND wallet=?" if wallet else "") + " ORDER BY id DESC LIMIT 500"
        rows = db.rows(q, (wallet,) if wallet else ())
    except Exception:
        return {"count": 0, "open": 0, "closed": 0, "netUsd": None, "wins": 0, "recent": []}
    done = [r for r in rows if r["status"] == "done" and r["mirror_usd"] is not None]
    return {"count": len(rows), "open": sum(1 for r in rows if r["status"] == "tracking"), "closed": len(done),
            "netUsd": round(sum(r["mirror_usd"] for r in done), 2) if done else None, "wins": sum(1 for r in done if r["mirror_usd"] > 0),
            "recent": [{"ts": iso(r["ts"]), "name": r["name"], "status": r["status"], "pct": None if r["mirror_pct"] is None else round(r["mirror_pct"], 1),
                        "usd": None if r["mirror_usd"] is None else round(r["mirror_usd"], 2)} for r in rows[:10]]}


def fmt_push(kind, name, detail, label=None):
    return f"{label or LABEL}: {kind} {name}\n{detail}"


def wallet_ticket_map(s) -> dict:
    """DECISION 208: cpy.wallet_ticket_usd, JSON map wallet -> flat USD ticket. Missing / bad = {} (old behaviour)."""
    try:
        raw = s["cpy.wallet_ticket_usd"]
    except Exception:
        return {}
    try:
        d = json.loads(raw) if isinstance(raw, str) else raw
        return {str(k): float(v) for k, v in (d or {}).items() if float(v) > 0} if isinstance(d, dict) else {}
    except Exception:
        return {}


def wallet_ticket(s, wallet):
    """DECISION 208: this wallet's flat ticket override, or None."""
    if not wallet:
        return None
    return wallet_ticket_map(s).get(str(wallet).strip())


def clamp_usd(s, his_usd, wallet=None):
    """t945u: 1% of HIS spend, clamped $3..$8. Depends on nothing else (no P&L, no balance): never compounds or scales up after wins.
    DECISION 208: a wallet listed in cpy.wallet_ticket_usd gets that flat ticket instead."""
    o = wallet_ticket(s, wallet)
    if o is not None:
        return round(float(o), 2)
    raw = float(s["cpy.pct"]) / 100.0 * float(his_usd or 0)
    top = min(float(s["cpy.max_usd"]), float(s["cpy.trade_usd"]))
    return round(min(max(raw, float(s["cpy.min_usd"])), top), 2)


def pct(vals, p):
    v = sorted(vals)
    return v[min(len(v) - 1, int(round(p * (len(v) - 1))))] if v else None


def timing_stats(db) -> dict:
    """median / p90 seconds: tx block time -> detected, block time -> our order submitted, block time -> our tx landed."""
    try:
        rows = db.rows("SELECT * FROM cpy_timing ORDER BY id DESC LIMIT 400")
    except Exception:
        return {"n": 0}
    det = [r["detect_ts"] - r["block_ts"] for r in rows if r["detect_ts"] and r["block_ts"]]
    sub = [r["submit_ts"] - r["block_ts"] for r in rows if r["submit_ts"] and r["block_ts"]]
    lnd = [r["land_ts"] - r["block_ts"] for r in rows if r["land_ts"] and r["block_ts"]]
    f = lambda v: None if v is None else round(v, 1)
    return {"n": len(rows), "detectMed": f(statistics.median(det)) if det else None, "detectP90": f(pct(det, .9)),
            "submitMed": f(statistics.median(sub)) if sub else None, "submitP90": f(pct(sub, .9)),
            "landMed": f(statistics.median(lnd)) if lnd else None, "landP90": f(pct(lnd, .9)),
            "nDetect": len(det), "nSubmit": len(sub), "nLand": len(lnd)}


def missed_summary(db) -> dict:
    try:
        rows = db.rows("SELECT * FROM cpy_missed WHERE reason NOT LIKE 'paper%' ORDER BY id DESC LIMIT 500")
    except Exception:
        return {"count": 0, "recent": []}
    done = [r for r in rows if r["status"] == "done"]
    mx = [100 * (r["max_px"] / r["entry_ref"] - 1) for r in done if r["max_px"] and r["entry_ref"]]
    mn = [100 * (r["min_px"] / r["entry_ref"] - 1) for r in done if r["min_px"] and r["entry_ref"]]
    mir = [r["mirror_usd"] for r in done if r["mirror_usd"] is not None]
    return {"count": len(rows), "tracking": sum(1 for r in rows if r["status"] == "tracking"), "done": len(done),
            "avgMax60Pct": round(statistics.mean(mx), 1) if mx else None, "avgMin60Pct": round(statistics.mean(mn), 1) if mn else None,
            "mirrorNetUsd": round(sum(mir), 2) if mir else None, "mirrorN": len(mir),
            "recent": [{"ts": iso(r["ts"]), "name": r["name"], "mint": r["mint"], "reason": r["reason"], "status": r["status"],
                        "maxPct": round(100 * (r["max_px"] / r["entry_ref"] - 1), 1) if r["max_px"] and r["entry_ref"] else None,
                        "minPct": round(100 * (r["min_px"] / r["entry_ref"] - 1), 1) if r["min_px"] and r["entry_ref"] else None,
                        "mirrorPct": None if r["mirror_pct"] is None else round(r["mirror_pct"], 1),
                        "mirrorUsd": None if r["mirror_usd"] is None else round(r["mirror_usd"], 2)} for r in rows[:10]]}


class CopyQ:
    name = "copy_a7nq"
    watch = False

    def __init__(self, ctx, log_files=True, slot=1, wallet=None, n=1):
        self.c = ctx
        self.fixed = str(wallet or "").strip()          # DECISION 183: list mode, this instance follows one listed wallet
        self.n = max(1, int(n))
        self.hub = None                                 # list mode: slot 1 holds the list and runs the one shared websocket per RPC
        self.slot = int(slot) if self.fixed else (2 if int(slot) == 2 else 1)
        self.name = "copy_a7nq" if self.slot == 1 else f"copy_w{self.slot}"
        self.wkey = "cpy.wallet" if self.slot == 1 else "cpy.wallet2"
        self.state_key = ("cpy_state_" + self.fixed[:8]) if self.fixed else ("cpy_state" if self.slot == 1 else "cpy_state2")
        self.log = make_logger(self.name, log_files)
        ctx.db.c.executescript(I.schema())
        ctx.db.c.executescript(SCHEMA)
        ensure_cols(ctx.db)
        self.seen: dict = {}
        self.exit_req: dict = {}          # mint -> his sell event info (arrived while our buy was in flight / before it started)
        self.firsts: set = set()          # coins whose first buy we already handled
        self.inflight: set = set()
        self.q: asyncio.Queue | None = None
        self.ws_state = "init"
        self.ws_ok = set()            # DECISION 173: hosts with a live logsSubscribe
        self.last_ws = 0.0
        self.last_poll = 0.0
        self.specs: dict = {}              # DECISION 175: mint -> pool spec read from his buy tx (fresh re-read in pre_submit)
        self.counts = {"seen": 0, "buys": 0, "bought": 0, "skipped": 0, "sold": 0}
        self._wb = [float(WALLET_BURST), time.monotonic()]   # DECISION 205: this wallet's share of non-buy lookups
        try:
            st = ctx.db.meta(self.state_key) or {}
            self.firsts = set(st.get("firsts") or []) if isinstance(st, dict) else set()
        except Exception:
            pass

    def _log(self, *parts):
        self.log.info("\t".join([iso()] + [str(p) for p in parts]))

    @property
    def s(self):
        return _f.sv(self.c.s, I)

    def live(self):
        s = self.s
        return bool(s["f.enabled"]) and s["f.mode"] == "LIVE"

    def wallet(self):
        if self.fixed:
            return self.fixed
        return str(self.c.s[self.wkey] or "").strip()

    def label(self) -> str:
        if self.fixed:
            return "Copy " + self.fixed[:4]
        return wallet_label(self.slot, self.wallet())

    def is_paper(self) -> bool:
        """DECISION 190 (owner t1054u): this wallet is on cpy.paper_wallets: watched, buys simulated, never an order."""
        try:
            return bool(self.wallet()) and self.wallet() in paper_list(self.c.s)
        except Exception:
            return False

    def paper_label(self) -> str:
        return self.label() + " (paper)"

    def active(self) -> bool:
        """Slot 1 follows cpy.enabled / LIVE; slot 2 additionally needs cpy.wallet2_on (shipped OFF)."""
        return self.live() and (self.slot == 1 or bool(self.fixed) or bool(self.c.s["cpy.wallet2_on"]))

    def save_state(self):
        self.c.db.set_meta(self.state_key, {"firsts": list(self.firsts)[-1500:]})

    # ------------------------------------------------------------- bookkeeping
    def sig_row(self, ev, name, action, reason, px=None, mc=None, liq=None, oid=None, info=None):
        c = self.c
        if self.slot == 2:
            reason = f"[{self.label()[5:]}] {reason or ''}"
        c.db.x(f"INSERT INTO {I.tbl}_signals(ts,night,mint,name,bar_ts,px,mc,liq_est,lag_s,mode,action,reason,order_id,info)"
               " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (time.time(), c.night, ev["mint"], name, ev.get("ts"), px, mc, liq, round(time.time() - float(ev.get("ts") or time.time()), 1),
                "LIVE", action, (reason or "")[:300], oid, json.dumps(info, default=str) if info else None))
        self._log(action, ev["mint"], name, reason or "")

    def timing(self, ev, side, name, action, reason="", oid=None, submit=None, land=None, land_slot=None, ticket=None):
        try:
            self.c.db.x("INSERT INTO cpy_timing(ts,side,mint,name,sig,slot,block_ts,detect_ts,read_ts,submit_ts,land_ts,land_slot,via,action,reason,"
                        "order_id,his_sol,ticket_usd,wallet) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (time.time(), side, ev["mint"], name, ev.get("sig"), ev.get("slot"), ev.get("ts"), ev.get("detect"), ev.get("read"),
                         submit, land, land_slot, ev.get("via"), action, (reason or "")[:200], oid, round(ev["sol"] / LAM, 4), ticket, self.label()))
        except Exception as e:
            self.c.error("copy_a7nq", "timing", repr(e)[:160])
        self._log("timing", side, ev["mint"][:8], f"block->detect={None if not ev.get('ts') else round(ev['detect'] - ev['ts'], 1)}s",
                  f"read+{round(ev['read'] - ev['detect'], 2)}s", f"submit={submit}", f"land={land}", f"slot {ev.get('slot')}->{land_slot}")

    async def push(self, text, mint=None):
        try:
            await self.c.notifier.push(text, None, kind=PUSH_KIND, mint=mint)
        except Exception as e:
            self.c.error("copy_a7nq", "push", str(e)[:160])

    async def land_info(self, txsig):
        if not txsig:
            return None, None
        rpc = getattr(self.c.net, "rpc_fast", self.c.net.rpc)
        for _ in range(4):
            try:
                t = await rpc("getTransaction", [txsig, TX_OPTS], timeout=8, skip_none=True)
                if t:
                    return t.get("blockTime"), t.get("slot")
            except TypeError:
                try:
                    t = await self.c.net.rpc("getTransaction", [txsig, TX_OPTS])
                    if t:
                        return t.get("blockTime"), t.get("slot")
                except Exception:
                    pass
            except Exception:
                pass
            await asyncio.sleep(0.8)
        return None, None

    # ------------------------------------------------------------- detection
    async def enqueue(self, sig, slot, via, hint=None):
        if sig in self.seen:
            return False
        self.seen[sig] = time.time()
        if len(self.seen) > 6000:
            for k in sorted(self.seen, key=self.seen.get)[:2000]:
                self.seen.pop(k, None)
        if hint == "noise":                      # DECISION 205: no SPL Token program ran: cannot be his buy or sell; counted, not read
            w = self.wallet()[:6]
            LOOKUP["noise"][w] = LOOKUP["noise"].get(w, 0) + 1
            return False
        self.counts["seen"] += 1
        await self.q.put((sig, slot, time.time(), via) if hint is None else (sig, slot, time.time(), via, hint))
        return True

    def rpc_urls(self):
        fn = getattr(self.c.net, "rpc_pool", None)
        if fn:
            return list(fn())
        try:
            from net import Net
            extra = Net.FREE_RPC_URLS
        except Exception:
            extra = ("https://solana-rpc.publicnode.com",)
        urls = []
        for u in (str(self.c.s["desk.rpc_url"] or ""),) + tuple(extra):
            u = u.rstrip("/")
            if u.startswith("https://") and u not in urls:
                urls.append(u)
        return urls

    def _ws_note(self):
        n = len(self.rpc_urls()) or 1
        live = len(self.ws_ok)
        self.ws_state = f"{live}/{n} live" if live else (self.ws_state if str(self.ws_state).startswith("error") else "down")

    async def ws_loop(self):
        """DECISION 173: one logsSubscribe per free public RPC; first-seen wins via enqueue."""
        urls = self.rpc_urls() or [str(self.c.s["desk.rpc_url"])]
        tasks = [asyncio.ensure_future(self._ws_one(u)) for u in urls]
        try:
            await asyncio.gather(*tasks)
        finally:
            for t in tasks:
                if not t.done():
                    t.cancel()

    async def _ws_one(self, url):
        import websockets
        host = url.split("/")[2] if "://" in url else url
        backoff = 1.0
        ws_url = url.replace("https://", "wss://").replace("http://", "ws://")
        while True:
            try:
                async with websockets.connect(ws_url, open_timeout=10, ping_interval=20, ping_timeout=20, max_size=2 ** 22) as ws:
                    w = self.wallet()
                    # processed: wake up ~1 slot earlier; we still read the tx at confirmed before acting.
                    await ws.send(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "logsSubscribe",
                                              "params": [{"mentions": [w]}, {"commitment": "processed"}]}))
                    self.ws_ok.add(host)
                    self.last_ws = time.time()
                    backoff = 1.0
                    self._ws_note()
                    self._log("ws connected", w[:8], host)
                    async for raw in ws:
                        self.last_ws = time.time()
                        m = json.loads(raw)
                        v = ((m.get("params") or {}).get("result") or {})
                        val = v.get("value") or {}
                        if val.get("signature") and not val.get("err"):
                            await self.enqueue(val["signature"], (v.get("context") or {}).get("slot"), "ws", log_hint(val.get("logs")))
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._log("ws error", host, type(e).__name__, str(e)[:100])
                self.ws_state = f"error {type(e).__name__}"
            finally:
                self.ws_ok.discard(host)
                self._ws_note()
            await asyncio.sleep(backoff)
            backoff = min(30.0, backoff * 2)

    async def hub_ws_loop(self):
        """DECISION 183: ONE websocket per RPC carrying one logsSubscribe per listed wallet (same connection count as one wallet)."""
        insts = list(self.hub or [self])
        urls = self.rpc_urls() or [str(self.c.s["desk.rpc_url"])]
        tasks = [asyncio.ensure_future(self._hub_one(u, insts)) for u in urls]
        try:
            await asyncio.gather(*tasks)
        finally:
            for t in tasks:
                if not t.done():
                    t.cancel()

    async def _hub_one(self, url, insts):
        import websockets
        host = url.split("/")[2] if "://" in url else url
        backoff = 1.0
        ws_url = url.replace("https://", "wss://").replace("http://", "ws://")
        while True:
            subs = {}
            try:
                async with websockets.connect(ws_url, open_timeout=10, ping_interval=20, ping_timeout=20, max_size=2 ** 22) as ws:
                    for k, q in enumerate(insts, 1):
                        await ws.send(json.dumps({"jsonrpc": "2.0", "id": k, "method": "logsSubscribe",
                                                  "params": [{"mentions": [q.wallet()]}, {"commitment": "processed"}]}))
                    backoff = 1.0
                    self._log("ws hub connected", len(insts), "wallets", host)
                    async for raw in ws:
                        m = json.loads(raw)
                        if "id" in m and m.get("id") and "result" in m and isinstance(m.get("result"), int):
                            k = int(m["id"])
                            if 1 <= k <= len(insts):
                                q = insts[k - 1]
                                subs[m["result"]] = q
                                q.ws_ok.add(host)
                                q.last_ws = time.time()
                                q._ws_note()
                                q._log("ws connected", q.wallet()[:8], host)
                            continue
                        p = m.get("params") or {}
                        q = subs.get(p.get("subscription"))
                        if not q:
                            continue
                        q.last_ws = time.time()
                        v = p.get("result") or {}
                        val = v.get("value") or {}
                        if val.get("signature") and not val.get("err") and q.q is not None:
                            await q.enqueue(val["signature"], (v.get("context") or {}).get("slot"), "ws", log_hint(val.get("logs")))
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._log("ws hub error", host, type(e).__name__, str(e)[:100])
                for q in insts:
                    q.ws_state = f"error {type(e).__name__}"
            finally:
                for q in insts:
                    q.ws_ok.discard(host)
                    q._ws_note()
            await asyncio.sleep(backoff)
            backoff = min(30.0, backoff * 2)

    async def poll_loop(self):
        """DECISION 173: rotate warm free RPCs; on 429 cool that endpoint and try the next immediately."""
        base = None
        i = self.slot - 1
        if self.fixed and self.n > 2:                     # DECISION 183: stagger the listed wallets' polls evenly
            await asyncio.sleep((self.slot - 1) * max(1.0, float(self.c.s["cpy.poll_s"])) / 2.0)
        while True:
            wait = max(1.0, float(self.c.s["cpy.poll_s"])) * (max(1.0, self.n / 2.0) if self.fixed else 1.0)
            urls = list(self.c.net.rpc_warm()) if hasattr(self.c.net, "rpc_warm") else self.rpc_urls()
            url = urls[i % len(urls)] if urls else str(self.c.s["desk.rpc_url"])
            i += 1
            try:
                post = getattr(self.c.net, "_rpc_post", None)
                sigs = await self._helius_poll() if post else None       # DECISION 205: Helius first (paced); public below on any failure
                if sigs is not None:
                    url = "https://helius"
                    wait = max(wait, HELIUS_POLL_S)
                elif post:
                    sigs = await post(url, "getSignaturesForAddress", [self.wallet(), {"limit": 25, "commitment": "confirmed"}], 10)
                else:
                    sigs = await self.c.net.rpc("getSignaturesForAddress", [self.wallet(), {"limit": 25, "commitment": "confirmed"}])
                self.last_poll = time.time()
                sigs = [x for x in (sigs or []) if x.get("signature")]
                if base is None:                                  # first poll: whatever is there already is history, never copied
                    for x in sigs:
                        self.seen[x["signature"]] = time.time()
                    base = True
                    self._log("poll baseline", len(sigs), "signatures (history, not copied)", url.split("/")[2] if "://" in url else "")
                else:
                    now = time.time()
                    for x in reversed(sigs):
                        if not x.get("err"):
                            if await self.enqueue(x["signature"], x.get("slot"), "poll", "unknown") and x.get("blockTime"):
                                POLL_LAG.append(round(now - float(x["blockTime"]), 1))
                                del POLL_LAG[:-200]
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._log("poll error", type(e).__name__, str(e)[:100], url.split("/")[2] if "://" in url else "")
                if type(e).__name__ == "RateLimited" and hasattr(self.c.net, "rpc_cool"):
                    self.c.net.rpc_cool(url)
                    wait = 0.2 * (max(1.0, self.n / 2.0) if self.fixed else 1.0)
            await asyncio.sleep(wait)

    async def worker(self):
        while True:
            item = await self.q.get()
            asyncio.ensure_future(self.handle(*item))

    async def _helius_call(self, method, params, prio, timeout):
        """DECISION 205: one paced Helius call. Returns (True, result) or (False, None) when Helius is busy / failed."""
        url = _helius_url()
        if not url:
            return False, None
        if not await _gate().acquire(prio, HELIUS_WAIT_S.get(prio, 1.0)):
            USAGE.note("busy")
            return False, None
        USAGE.note(method)
        try:
            return True, await self.c.net._rpc_post(url, method, params, timeout)
        except Exception as e:
            if type(e).__name__ == "RateLimited":
                USAGE.note("429")
                _gate().penalize()
            else:
                USAGE.note("err")
            self._log("helius " + ("tx" if method == "getTransaction" else "poll"), type(e).__name__)   # type name only: never the URL
            return False, None

    async def _helius_poll(self):
        ok, sigs = await self._helius_call("getSignaturesForAddress", [self.wallet(), {"limit": 25, "commitment": "confirmed"}], P_POLL, 10)
        if not ok:
            if _helius_url():
                USAGE.note("fallback")
            return None
        return sigs or []

    async def _wallet_share(self, detect) -> bool:
        """DECISION 205: wait for this wallet's share (WALLET_RATE/s, burst WALLET_BURST); False = stale, drop it (counted)."""
        wb = getattr(self, "_wb", None)
        if wb is None:
            return True
        while True:
            now = time.monotonic()
            wb[0] = min(float(WALLET_BURST), wb[0] + (now - wb[1]) * WALLET_RATE)
            wb[1] = now
            if wb[0] >= 1:
                wb[0] -= 1
                return True
            if time.time() - detect > STALE_S:
                w = self.wallet()[:6]
                LOOKUP["stale"][w] = LOOKUP["stale"].get(w, 0) + 1
                return False
            await asyncio.sleep(max(0.01, min((1 - wb[0]) / WALLET_RATE, STALE_S - (time.time() - detect) + 0.01)))

    async def _get_tx(self, sig, prio=P_UNKNOWN):
        # DECISION 204 (owner t1103u): getTransaction goes to Helius first (key in .secrets/HELIUS_API_KEY, never logged);
        # any Helius error falls through to the public RPC race below. A null answer is "not visible yet": retry, no fallback.
        # DECISION 205: Helius calls are paced (token bucket, priority) and counted; busy / 429 / error -> public RPC.
        ok, t = await self._helius_call("getTransaction", [sig, TX_OPTS], prio, 8)
        if ok:
            return t
        if _helius_url():
            USAGE.note("fallback")
        fn = getattr(self.c.net, "rpc_fast", self.c.net.rpc)
        try:
            return await fn("getTransaction", [sig, TX_OPTS], timeout=8, skip_none=True)
        except TypeError:
            return await self.c.net.rpc("getTransaction", [sig, TX_OPTS])

    async def handle(self, sig, slot, detect, via, hint=None):
        try:
            t = None
            prio = HINT_PRIO.get(hint, P_UNKNOWN)
            if hint is not None and hint != "buy" and not await self._wallet_share(detect):
                return                                         # DECISION 205: over this wallet's share for STALE_S: dropped, counted
            for i in range(TX_TRIES):
                try:
                    async with _tx_sem():                      # DECISION 202: only the RPC read is capped; buy / sell logic below never waits on it
                        t = await self._get_tx(sig, prio)
                except Exception as e:
                    self._log("tx read", type(e).__name__)
                if t:
                    break
                await asyncio.sleep(TX_GAP_S)
            if not t:
                self._log("tx unreadable", sig[:12])
                return
            ev = classify(t, self.wallet(), float(self.c.s["cpy.min_sol"]))
            if not ev:
                return
            ev.update(detect=detect, read=time.time(), via=via, slot=t.get("slot") or slot)
            if ev["side"] == "buy":
                ev["_tx"] = t                                   # DECISION 175: the pool + his execution price come from this tx
                await self.on_buy(ev)
            else:
                await self.on_sell(ev)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self.c.error("copy_a7nq", "handle", f"{sig[:12]} {repr(e)[:200]}")

    # ------------------------------------------------------------- buy
    async def on_buy(self, ev):
        c, mint = self.c, ev["mint"]
        name = mint[:6]
        if mint in self.firsts or ev.get("pre_tok"):             # an add, or a coin he already held before this tx: first buys only
            return
        self.firsts.add(mint)
        self.save_state()
        self.counts["buys"] += 1
        g = getattr(c, "gmgn", None)
        s = self.s
        his_px = his_usd = None
        try:                                                      # his own buy price in USD per token (from his tx), for the t945u guard + tracker
            sol0 = (g._sol[1] if g is not None else None) or (await g.sol_usd() if g is not None else None)
            his_usd = ev["sol"] / LAM * sol0 if sol0 else None
            his_px = (his_usd / (ev["tok"] / 10 ** ev["dec"])) if his_usd and ev.get("tok") else None
        except Exception:
            pass
        ev["his_px"] = his_px

        paper = self.is_paper()

        async def skip(why, oid=None, px=None, mc=None, liq=None, info=None, nm=None, ticket=None):
            self.counts["skipped"] += 1
            if paper:                                              # DECISION 190: a paper wallet never pushes, never counts as a live skip
                why = f"{self.paper_label()}: {why}"
                self.sig_row(ev, nm or name, "passed", why, px, mc, liq, oid, info)
                self.track_missed(ev, nm or name, why, px or his_px, ticket or clamp_usd(c.s, his_usd, self.wallet()))
                return
            self.sig_row(ev, nm or name, "passed", why, px, mc, liq, oid, info)
            self.timing(ev, "buy", nm or name, "skipped", why, oid, ticket=ticket)
            self.track_missed(ev, nm or name, why, px or his_px, ticket or clamp_usd(c.s, his_usd, self.wallet()))
            if not any(k in why for k in QUIET):
                await self.push(fmt_push("skipped", nm or name, why + " · not copied", self.label()), mint)

        if not paper and not self.active():
            return await skip(f"{self.label()} is off or not LIVE")
        why = None if paper else self.wallet_pause_why()              # DECISION 186: this wallet hit its daily loss limit (paper: never)
        if why:
            return await skip(why)
        if g is None:
            return await skip("no GMGN client")
        why = None
        try:
            if paper:
                raise RuntimeError("paper: no live-hold check")
            from agents.gmgn_trader import mint_held_live
            why = mint_held_live(c.db, mint)
            why = f"already held by {why}" if why else None
        except Exception:
            pass
        if why:
            return await skip(why)
        if mint in self.exit_req:
            return await skip("he already sold it")
        sol_task = asyncio.ensure_future(g.sol_usd())
        sol = await sol_task
        if not sol:
            return await skip("no SOL price")
        his_usd = ev["sol"] / LAM * sol
        his_px = ev["his_px"] = (his_usd / (ev["tok"] / 10 ** ev["dec"])) if ev.get("tok") else None
        ticket = clamp_usd(c.s, his_usd, self.wallet())
        # DECISION 175 / 179: price from the chain. The pool is named in his own buy tx; current price, liquidity and
        # market cap come from its on-chain accounts (free RPC); HIS price from the TradeEvent (or curve lamports / 1.00775).
        # If the chain read cannot price the pool, DexScreener is not used for the guard: his_px stays SOL-spent /
        # tokens-received, and pre_submit quotes Jupiter at the ticket size.
        cp = await self.chain_price(ev, sol)
        ev.pop("_tx", None)
        pair, px_src = None, "chain"
        if cp:
            if cp.get("his_px"):
                his_px = ev["his_px"] = cp["his_px"]
            dex_px, dex_liq, mc = cp["px"], cp["liq"], cp["mc"]
            self.specs[mint] = cp["spec"]
        else:
            if not his_px:
                return await skip("no wallet buy price (cannot check the price guard): skipped", ticket=ticket)
            dex_px, dex_liq, mc, px_src = his_px, None, None, "jupiter"
        if dex_liq is not None and dex_liq <= 0:
            return await skip("pool liquidity $0 (pool drained)", px=dex_px, mc=mc, liq=dex_liq, nm=name, ticket=ticket)
        info = {"src": "copy_a7nq", "walletSlot": self.slot, "walletLabel": self.label(), "walletSrc": self.wallet(), "sigPx": dex_px if px_src == "chain" else None, "sigTs": ev.get("ts"), "dexPx": None, "pxSrc": px_src,
                "poolKind": (cp or {}).get("kind"), "pool": (cp or {}).get("pool"), "dexLiq": dex_liq, "mc": mc, "ticketUsd": ticket,
                "hisSol": round(ev["sol"] / LAM, 4), "hisUsd": round(his_usd, 2), "hisPx": his_px, "hisPostPx": (cp or {}).get("post_px"), "hisPostTok": ev.get("post_tok"), "hisDec": ev.get("dec"), "hisSig": ev["sig"], "hisSlot": ev.get("slot"),
                "hisBlockTs": ev.get("ts"), "via": ev.get("via"), "lagS": round(ev["detect"] - float(ev.get("ts") or ev["detect"]), 2),
                "t": {"detect": ev["detect"], "read": ev["read"], "act": time.time()}}
        if paper:                                                      # DECISION 190: same guard, ticket and price; recorded, never ordered
            return await self.paper_buy(ev, name, mint, info, dex_px, mc, dex_liq, ticket, skip)
        self.inflight.add(mint)
        _tok = _f.CPY_WALLET_LABEL.set(self.label())                  # DECISION 178: the buy's pushes / refusals name this wallet
        try:
            res = await g.f_buy(mint, name, name, dex_px, dex_liq, mc, info, inst="cpy", pair=pair)
        finally:
            _f.CPY_WALLET_LABEL.reset(_tok)
            self.inflight.discard(mint)
            self.specs.pop(mint, None)
        st, oid = (res or {}).get("status"), (res or {}).get("order_id")
        submit = (info.get("t") or {}).get("swap_call")
        if st in ("open", "pending"):
            self.counts["bought"] += 1
            self.sig_row(ev, name, "bought", st, dex_px, mc, dex_liq, oid, info)
            o = c.db.one("SELECT tx FROM gmgn_orders WHERE id=?", (oid,)) if oid else None
            lt, ls = await self.land_info((o or {}).get("tx"))
            self.timing(ev, "buy", name, "bought", st, oid, submit, lt, ls, ticket)
            if mint in self.exit_req:
                self._log("he sold while we were buying: exiting", mint)
                asyncio.ensure_future(self.mirror_exit(mint, self.exit_req[mint]))
            return
        why = str((res or {}).get("reason") or st or "no result")[:200]
        await skip(why, oid, dex_px, mc, dex_liq, info, name, ticket)

    async def chain_price(self, ev, sol):
        """DECISION 175: {px, his_px, liq, mc, kind, pool, spec} from the chain, or None (no tx kept / no supported pool / RPC trouble)."""
        t = ev.get("_tx")
        if not t:
            return None
        return await cpy_price.read(self.c.net, t, ev["mint"], ev.get("dec") or 0, self.wallet(), sol)

    async def _dex_pair(self, mint):
        from agents.scanner import pick_pair
        pair = None
        for i in range(PAIR_TRIES):
            try:
                pair = pick_pair(await self.c.net.dex_tokens([mint]), mint)
            except Exception as e:
                self._log("dex", mint, type(e).__name__)
            if pair:
                return pair
            if i + 1 < PAIR_TRIES:
                await asyncio.sleep(PAIR_GAP_S)
        return None

    async def _jup_exec(self, mint, info):
        """Ticket-sized SOL→mint Jupiter quote as USD per whole token. None if unusable. Free lite-api, no signing."""
        import jupiter
        info = info or {}
        sol = (getattr(getattr(self.c, "gmgn", None), "_sol", None) or (0, None))[1]
        ticket = num(info.get("ticketUsd"))
        try:
            dec = int(info.get("hisDec"))
        except (TypeError, ValueError):
            dec = None
        if not sol or not ticket or ticket <= 0 or dec is None or dec < 0:
            return None
        lam = int(round(ticket / sol * 1e9))
        if lam <= 0:
            return None
        try:
            q = await jupiter.quote(jupiter.SOL, mint, lam)
        except Exception as e:
            info["jupError"] = type(e).__name__
            return None
        if not q.get("ok"):
            info["jupError"] = str(q.get("error") or "quote failed")[:120]
            return None
        out = q["out"] / 10 ** dec
        if out <= 0:
            info["jupError"] = "zero out"
            return None
        return {"px": ticket / out, "route": q.get("route"), "impact_pct": q.get("impact_pct")}

    async def pre_submit(self, mint, info) -> str | None:
        """Last look before the signed swap (GmgnTrader._f_buy, owner t945u): (1) the target already sold, fully or partly -> 'target exited';
        (2) our expected fill price is more than cpy.max_above_his_pct over HIS purchase price. DECISION 179: our price is a
        fresh on-chain read when we have a supported pool, else a Jupiter ticket quote; never DexScreener. The Jupiter
        quote and the target-exited balance read start together (and pre_submit already overlaps the sell-back quote)."""
        c = self.c
        info = info or {}
        if mint in self.exit_req:
            return "target exited (his sell was already seen)"
        bal_task = fresh_task = jup_task = None
        if c.s["cpy.exit_check"] and info.get("hisPostTok"):
            import chain
            bal_task = asyncio.ensure_future(chain.token_balance(c.net, self.wallet(), mint))
        lim = float(c.s["cpy.max_above_his_pct"] or 0)
        spec = self.specs.get(mint)
        if spec:                                                  # DECISION 175: a fresh on-chain read of the same pool
            sol = (getattr(getattr(c, "gmgn", None), "_sol", None) or (0, None))[1]
            fresh_task = asyncio.ensure_future(cpy_price.fresh(c.net, spec, sol))
        elif lim > 0 and not num(info.get("preBuyPx")):
            # DECISION 179: no supported pool — Jupiter at the ticket size, not DexScreener.
            # Skip the quote when a test / caller already provided preBuyPx, so we don't hit the network.
            jup_task = asyncio.ensure_future(self._jup_exec(mint, info))
        if bal_task is not None:
            bal = await bal_task
            if bal is not None and bal < float(info["hisPostTok"]) * (1 - max(0.001, float(c.s["cpy.mirror_min_frac"]))):
                for t in (fresh_task, jup_task):
                    if t is not None:
                        t.cancel()
                return f"target exited (its balance fell {100 * (1 - bal / float(info['hisPostTok'])):.0f}% since its buy)"
        if fresh_task is not None:
            fresh = await fresh_task
            if fresh:
                info["preBuyPx"], info["pxSrc"] = fresh, "chain-fresh"
        if jup_task is not None:
            jp = await jup_task
            if jp:
                info["preBuyPx"], info["pxSrc"] = jp["px"], "jupiter"
                info["jupRoute"] = jp.get("route")
            else:
                return "no Jupiter quote (cannot check the price guard): skipped"
        his, mine = num(info.get("hisPx")), num(info.get("preBuyPx")) or (num(info.get("sigPx")) if spec else None)
        if lim > 0:
            if not his:
                return "no wallet buy price (cannot check the price guard): skipped"
            if not mine:
                return "no price from the on-chain pool or Jupiter (cannot check the price guard): skipped"
            # DECISION 187 (owner t1043u): measure against the pool price right AFTER his buy (no own price impact) when we have a sane one;
            # otherwise his average fill, as before. The limit is unchanged. Both numbers are logged and stored on every decision.
            post = num(info.get("hisPostPx"))
            use_post = bool(post and 0.99 * his <= post <= 1.5 * his)
            above_fill = 100 * (mine / his - 1)
            above_post = 100 * (mine / post - 1) if use_post else None
            above = above_post if use_post else above_fill
            info["aboveHisPct"] = round(above, 2)
            info["aboveFillPct"] = round(above_fill, 2)
            info["abovePostPct"] = None if above_post is None else round(above_post, 2)
            info["guardRef"] = "post-buy" if use_post else "fill"
            skip_it = above > lim + 1e-9
            self._log("guard", mint[:8], f"his_fill={his:.6g}", f"post_buy={'%.6g' % post if post else 'n/a'}", f"ours={mine:.6g}",
                      f"above_fill={above_fill:+.2f}%", f"above_post={'n/a' if above_post is None else '%+.2f%%' % above_post}",
                      f"ref={info['guardRef']}", f"limit={lim:g}%", "SKIP" if skip_it else "pass")
            if skip_it:
                tail = f" (vs the pool price right after his buy; vs his average fill {above_fill:+.1f}%)" if use_post else ""
                return f"price {above:.1f}% above the wallet's own buy price (limit {lim:g}%): skipped{tail}"
        return None

    # ------------------------------------------------------------- missed-copy tracker (t945u)
    async def paper_buy(self, ev, name, mint, info, dex_px, mc, dex_liq, ticket, skip):
        """DECISION 190: the live buy's gates (target-exited check, price guard) run unchanged through pre_submit; a pass becomes a PAPER entry
        in cpy_missed (reason 'paper: ...'), priced at our expected fill. No order, no push, no live cap or live profit figure is touched."""
        try:
            why = await self.pre_submit(mint, info)
        finally:
            self.specs.pop(mint, None)
        if why:
            return await skip(why, None, dex_px, mc, dex_liq, info, name, ticket)
        entry = num(info.get("preBuyPx")) or num(dex_px) or num(ev.get("his_px"))
        if not entry:
            return await skip("no entry price", None, dex_px, mc, dex_liq, info, name, ticket)
        self.counts["bought"] += 1
        self.sig_row(ev, name, "paper", f"{self.paper_label()}: simulated buy ${ticket:g} at {entry:.6g} (guard {info.get('aboveHisPct')}% above his price)",
                     entry, mc, dex_liq, None, info)
        self.track_missed(ev, name, f"paper: {self.paper_label()} simulated buy", entry, ticket)

    def track_missed(self, ev, name, why, entry_ref, ticket):
        try:
            self.c.db.x("INSERT INTO cpy_missed(ts,mint,name,reason,his_px,entry_ref,ticket_usd,status,last_ts,max_px,min_px,last_px,wallet) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (time.time(), ev["mint"], name, (why or "")[:200], ev.get("his_px"), entry_ref, ticket, "tracking", time.time(),
                         entry_ref, entry_ref, entry_ref, self.wallet()))
        except Exception as e:
            self.c.error("copy_a7nq", "missed", repr(e)[:160])

    async def track_loop(self):
        from agents.scanner import pick_pair
        while True:
            await asyncio.sleep(SAMPLE_S)
            try:
                now = time.time()
                rows = self.c.db.rows("SELECT * FROM cpy_missed WHERE status='tracking' ORDER BY id LIMIT 90")
                if not rows:
                    continue
                mints = sorted({r["mint"] for r in rows})
                pairs = await self.c.net.dex_tokens(mints)
                px = {}
                for m in mints:
                    p = pick_pair(pairs, m)
                    v = num(fields.get(p, "priceUsd")) if p else None
                    if v:
                        px[m] = v
                for r in rows:
                    v = px.get(r["mint"])
                    paper_row = str(r["reason"] or "").startswith("paper")
                    done = now - r["ts"] >= (PAPER_MAX_HOLD_S if paper_row else TRACK_S)
                    if paper_row and not done:                           # DECISION 190: the live exits: his sell (mirror), -40% after 60 s, 120 min max hold
                        r1 = self.c.db.one("SELECT entry_ref, exit_ts, max_px FROM cpy_missed WHERE id=?", (r["id"],))
                        if r1 and r1["exit_ts"]:
                            done = True
                        elif v and r1 and r1["entry_ref"] and now - r["ts"] >= 60 and v <= 0.6 * r1["entry_ref"]:
                            self.c.db.x("UPDATE cpy_missed SET exit_ts=?, exit_px=? WHERE id=?", (now, v, r["id"]))
                            done = True
                        elif v and r1 and r1["entry_ref"] and tp_trail_hit(self.c.s, r1["entry_ref"], r1.get("max_px"), v):   # DECISION 192
                            self.c.db.x("UPDATE cpy_missed SET exit_ts=?, exit_px=? WHERE id=?", (now, v, r["id"]))
                            done = True
                    if v:
                        self.c.db.x("UPDATE cpy_missed SET last_ts=?, last_px=?, max_px=MAX(COALESCE(max_px,?),?), min_px=MIN(COALESCE(min_px,?),?) WHERE id=?",
                                    (now, v, v, v, v, v, r["id"]))
                    if done:
                        r2 = self.c.db.one("SELECT * FROM cpy_missed WHERE id=?", (r["id"],))
                        ref, tk = r2["entry_ref"], r2["ticket_usd"] or 3.0
                        exit_px = r2["exit_px"] or r2["last_px"]            # no sell seen in 60 min: marked at the last price
                        if ref and exit_px:
                            pc = 100 * (exit_px / ref - 1)
                            sol_usd = (getattr(getattr(self.c, "gmgn", None), "_sol", (0, 0))[1]) or 64.0
                            usd = tk * ((1 + pc / 100) * (1 - VAR_COST / 2) / (1 + VAR_COST / 2) - 1) - FIXED_USD_SOL * sol_usd
                            self.c.db.x("UPDATE cpy_missed SET mirror_pct=?, mirror_usd=? WHERE id=?", (pc, usd, r["id"]))
                        self.c.db.x("UPDATE cpy_missed SET status='done', done_ts=? WHERE id=?", (now, r["id"]))
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.c.error("copy_a7nq", "track", repr(e)[:160])

    async def missed_exit(self, ev):
        """His sell of a coin we missed: note the price at that moment (what mirroring his exit would have sold at)."""
        rows = self.c.db.rows("SELECT id FROM cpy_missed WHERE mint=? AND status='tracking' AND exit_ts IS NULL AND (wallet IS NULL OR wallet=?)", (ev["mint"], self.wallet()))
        if not rows:
            return
        v = None
        try:
            from agents.scanner import pick_pair
            p = pick_pair(await self.c.net.dex_tokens([ev["mint"]]), ev["mint"])
            v = num(fields.get(p, "priceUsd")) if p else None
        except Exception:
            pass
        for r in rows:
            self.c.db.x("UPDATE cpy_missed SET exit_ts=?, exit_px=? WHERE id=?", (time.time(), v, r["id"]))

    # ------------------------------------------------------------- per-wallet daily loss pause (DECISION 186, owner t1042u)
    def wallet_loss_today(self, wallet=None) -> float:
        """Net realized copy PnL (USD) of rows bought from this source wallet and closed since the current 8 AM CT night began."""
        return wallet_loss_today(self.c, wallet or self.wallet())

    def wallet_pause_why(self) -> str | None:
        """None, or why this wallet's NEW buys are paused until 8 AM CT. Open rows are not affected (stop / max hold / mirror run elsewhere)."""
        try:
            lim = float(self.c.s["cpy.max_loss_per_wallet_usd"] or 0)
        except (KeyError, TypeError, ValueError):
            return None
        if lim <= 0 or not self.wallet():
            return None
        net = self.wallet_loss_today()
        if net <= -lim + 1e-9:
            return f"{self.label()} paused: daily loss limit hit (${net:+,.2f} today, limit -${lim:,.0f}, resumes 8 AM CT)"
        return None

    async def wallet_pause_check(self):
        """Once per wallet per night, when the limit is first reached: one alert (push, Telegram backup)."""
        why = None if self.is_paper() else self.wallet_pause_why()
        if not why:
            return
        key = f"cpy_wpause_{self.c.night}_{self.wallet()[:8]}"
        if self.c.db.meta(key):
            return
        self.c.db.set_meta(key, time.time())
        net, lim = self.wallet_loss_today(), float(self.c.s["cpy.max_loss_per_wallet_usd"] or 0)
        self._log("wallet daily loss pause", self.label(), f"net={net:+.2f}", f"limit=-{lim:g}")
        await self.c.notifier.push(f"{self.label()} paused: daily loss limit hit\nLost ${-net:,.2f} today from this wallet's copies (limit ${lim:,.0f}).\n"
                                   "No new buys from this wallet until 8 AM CT. Its open positions still exit through stop, max hold and mirror sell; "
                                   "other wallets keep trading.", None, kind=PUSH_KIND)

    # ------------------------------------------------------------- total loss cap (t945u)
    async def total_cap_check(self):
        lim = float(self.c.s["cpy.max_total_loss_usd"] or 0)
        if lim <= 0 or not bool(self.c.s["cpy.enabled"]):
            return
        net = _f.cpy_total(self.c)
        if net <= -lim + 1e-9:
            self.c.s.set("cpy.enabled", "false", source="owner-chat t945u (total loss cap)", force=True)
            self._log("TOTAL LOSS CAP", net, "-> cpy.enabled false")
            await self.push(f"{LABEL}: total loss limit hit\nRealized net ${net:+,.2f} all-time (cap -${lim:,.0f}) across all copied wallets. Copy trading is switched off; "
                            "open positions keep their sell-when-he-sells, stop and max-hold exits. Turn it back on only by command.", None)

    # ------------------------------------------------------------- sell
    def open_row(self, mint):
        """This wallet's own open copy of the coin (DECISION 178: a wallet's sells only exit coins that wallet bought)."""
        if self.fixed:                                    # DECISION 183: keyed to the wallet that bought it
            return self.c.db.one("SELECT * FROM gmgn_orders WHERE mint=? AND a_kind='cpy' AND status IN ('submitting','pending','open','exiting') "
                                 "AND COALESCE(f_info,'') LIKE ? ORDER BY id DESC LIMIT 1", (mint, '%"walletSrc": "' + self.fixed + '"%'))
        neg = "" if self.slot == 2 else "NOT "
        return self.c.db.one("SELECT * FROM gmgn_orders WHERE mint=? AND a_kind='cpy' AND status IN ('submitting','pending','open','exiting') "
                             f"AND {neg}COALESCE(f_info,'') LIKE '%\"walletSlot\": 2%' ORDER BY id DESC LIMIT 1", (mint,))

    async def on_sell(self, ev):
        mint = ev["mint"]
        if ev.get("frac", 1.0) < float(self.c.s["cpy.mirror_min_frac"]):
            return
        asyncio.ensure_future(self.missed_exit(ev))
        o = self.open_row(mint)
        if o and mint not in self.firsts and mint not in self.inflight:
            return                                                    # another wallet's copy of this coin
        if not o and mint not in self.inflight:
            if mint in self.firsts:
                self.exit_req.setdefault(mint, ev)                   # he sold before we even tried: don't buy it afterwards
            return
        self.exit_req[mint] = ev
        if len(self.exit_req) > 500:
            for k in list(self.exit_req)[:200]:
                self.exit_req.pop(k, None)
        if o and o["status"] in ("open", "exiting"):
            await self.mirror_exit(mint, ev)
        # submitting / pending: on_buy exits as soon as the fill is confirmed (and _f_buy's settle opens the row)

    async def mirror_exit(self, mint, ev):
        c = self.c
        g = getattr(c, "gmgn", None)
        for i in range(40):
            o = self.open_row(mint)
            if not o:
                return
            if o["status"] == "exiting" or o.get("sell_order_id"):
                break
            if o["status"] == "open":
                now = time.time()
                px = o.get("last_price") or o.get("entry_price") or 0
                self._log("mirror exit", mint, f"frac={ev.get('frac', 0):.2f}", f"try {i + 1}")
                t0 = time.time()
                await g.desk_sell(o, "cpy mirror", px, max(o.get("peak") or px, px), now)
                o2 = self.open_row(mint) or c.db.one("SELECT * FROM gmgn_orders WHERE id=?", (o["id"],))
                if o2 and (o2["status"] in ("exiting", "closed") or o2.get("sell_order_id")):
                    self.counts["sold"] += 1
                    lt, ls = await self.land_info(o2.get("sell_tx"))
                    self.timing(ev, "sell", o["name"], "sold", "mirror", o["id"], t0, lt, ls)
                    self.sig_row(ev, o["name"], "sold", "his sell: full exit", None, None, None, o["id"])
                    return
            await asyncio.sleep(3.0 if o["status"] == "open" else 1.0)

    # ------------------------------------------------------------- loops
    async def loop(self):
        """Starts the detection tasks; then the daily-loss alert and heartbeat."""
        self.q = asyncio.Queue()
        if self.fixed and self.slot != 1:
            return await self.loop_listed()
        if self.slot == 2:
            return await self.loop2()
        ws = self.hub_ws_loop if self.fixed else self.ws_loop
        if self.fixed:
            self._log("list mode: watching", len(self.hub or [self]), "wallets:", " ".join(q.wallet() for q in (self.hub or [self])))
        tasks = [asyncio.ensure_future(x()) for x in (ws, self.poll_loop, self.worker, self.track_loop, self.helius_monitor)]
        try:
            while True:
                try:
                    await _f.kill_check(self.c, push=lambda t: self.c.notifier.push(t, None, kind=PUSH_KIND), inst=I)
                    await self.total_cap_check()
                    await self.wallet_pause_check()
                    ts = timing_stats(self.c.db)
                    self.c.hb(self.name, f"{'LIVE' if self.live() else 'off'} ws={self.ws_state} poll={int(time.time() - self.last_poll)}s "
                                         f"seen={self.counts['seen']} buys={self.counts['buys']} bought={self.counts['bought']} "
                                         f"skipped={self.counts['skipped']} sold={self.counts['sold']} detect_med={ts.get('detectMed')}s "
                                         f"{_f.kill_note(self.c, I)}")
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    self.c.error("copy_a7nq", "loop", str(e)[:160])
                await asyncio.sleep(30)
        finally:
            for t in tasks:
                t.cancel()

    def helius_report(self, now=None) -> str:
        now = now or time.time()
        hk = USAGE.hkey(now)
        h = USAGE.hours.get(hk) or {}
        lag = sorted(POLL_LAG)
        return "\t".join(str(x) for x in (
            "helius usage", f"hour={hk} CT", f"calls_this_hour={USAGE.calls(hk)}", f"prev_hour={USAGE.calls(USAGE.hkey(now - 3600))}",
            f"tx={h.get('getTransaction', 0)}", f"poll={h.get('getSignaturesForAddress', 0)}", f"429={h.get('429', 0)}",
            f"err={h.get('err', 0)}", f"busy={h.get('busy', 0)}", f"fallback={h.get('fallback', 0)}",
            f"today={USAGE.days.get(hk[:10], 0)}", f"month={USAGE.month(now)}", f"last24h={USAGE.last24(now)}",
            f"proj_month_credits={int(USAGE.projected_month_credits(now))}/{HELIUS_MONTH_CREDITS}",
            f"noise_skipped={json.dumps(LOOKUP['noise'], sort_keys=True)}", f"stale_dropped={json.dumps(LOOKUP['stale'], sort_keys=True)}",
            f"poll_lag_med={statistics.median(lag) if lag else None}s(n={len(lag)})"))

    async def helius_monitor(self):
        """DECISION 205: every 60 s save Helius call counts to meta; log them every 10 min; Desk alert if the month nears the free credits."""
        try:
            USAGE.load(self.c.db.meta("helius_usage") or {})
        except Exception:
            pass
        n = 0
        while True:
            await asyncio.sleep(60)
            n += 1
            try:
                self.c.db.set_meta("helius_usage", USAGE.to_meta())
                if n % 10 == 0:
                    self._log(self.helius_report())
                proj = USAGE.projected_month_credits()
                if (time.time() - USAGE.since >= 3600 and proj >= HELIUS_ALERT_FRAC * HELIUS_MONTH_CREDITS
                        and time.time() - USAGE.last_alert >= HELIUS_ALERT_EVERY_S):
                    USAGE.last_alert = time.time()
                    self.c.db.set_meta("helius_usage", USAGE.to_meta())
                    rate = USAGE.last24() / min(24.0, max(0.25, (time.time() - USAGE.since) / 3600.0))
                    await self.c.notifier.push(
                        f"Desk · Helius credits: at {rate:.0f} calls/h the copy engine is on track for about {proj / 1000:.0f}k of the "
                        f"{HELIUS_MONTH_CREDITS // 1000}k free monthly credits ({USAGE.month()} calls so far this month). "
                        f"If Helius runs out, copy lookups fall back to the public RPC.", None, kind="info")
                    self._log("helius alert sent", f"proj_month_credits={int(proj)}")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.c.error("copy_a7nq", "helius_monitor", str(e)[:160])

    async def loop_listed(self):
        """DECISION 183: a listed wallet other than slot 1: poll + worker here, websocket via slot 1's hub; kill / caps / tracker run in slot 1."""
        tasks = [asyncio.ensure_future(x()) for x in (self.poll_loop, self.worker)]
        self._log("listed wallet detection started", self.slot, self.wallet()[:8])
        try:
            while True:
                try:
                    await self.wallet_pause_check()
                    self.c.hb(self.name, f"{'LIVE' if self.live() else 'off'} {self.label()} ws={self.ws_state} poll={int(time.time() - self.last_poll)}s "
                                         f"seen={self.counts['seen']} buys={self.counts['buys']} bought={self.counts['bought']} "
                                         f"skipped={self.counts['skipped']} sold={self.counts['sold']}")
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    self.c.error(self.name, "loop", str(e)[:160])
                await asyncio.sleep(30)
        finally:
            for t in tasks:
                t.cancel()

    async def loop2(self):
        """DECISION 178: wallet 2 listens (websocket on every free RPC + poll) only while cpy.wallet2_on is true; flipping it needs no restart.
        The kill / total-cap checks and the missed-copy tracker already run in slot 1's loop (shared book)."""
        tasks = []
        try:
            while True:
                try:
                    on = bool(self.c.s["cpy.wallet2_on"]) and bool(self.wallet())
                    if on and not tasks:
                        self.q = asyncio.Queue()
                        tasks = [asyncio.ensure_future(x()) for x in (self.ws_loop, self.poll_loop, self.worker)]
                        self._log("wallet 2 detection started", self.wallet()[:8])
                    elif not on and tasks:
                        for t in tasks:
                            t.cancel()
                        tasks = []
                        self.ws_ok.clear()
                        self.ws_state = "off"
                        self._log("wallet 2 detection stopped")
                    ts = timing_stats(self.c.db)
                    self.c.hb(self.name, f"{'ON' if on else 'off'} {self.label()} ws={self.ws_state} poll={int(time.time() - self.last_poll)}s "
                                         f"seen={self.counts['seen']} buys={self.counts['buys']} bought={self.counts['bought']} "
                                         f"skipped={self.counts['skipped']} sold={self.counts['sold']}")
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    self.c.error(self.name, "loop", str(e)[:160])
                await asyncio.sleep(10)
        finally:
            for t in tasks:
                t.cancel()


def ensure_cols(db):
    """DECISION 178: cpy_timing.wallet on databases created before the second wallet."""
    try:
        cols = [r[1] for r in db.c.execute("PRAGMA table_info(cpy_timing)").fetchall()]
        if "wallet" not in cols:
            db.c.execute("ALTER TABLE cpy_timing ADD COLUMN wallet TEXT")
    except Exception:
        pass
    try:                                                  # DECISION 190: cpy_missed.wallet (paper rows say which wallet)
        cols = [r[1] for r in db.c.execute("PRAGMA table_info(cpy_missed)").fetchall()]
        if "wallet" not in cols:
            db.c.execute("ALTER TABLE cpy_missed ADD COLUMN wallet TEXT")
    except Exception:
        pass


def wallets_info(c) -> list:
    wl = wallet_list(c.s)
    if wl:                                                # DECISION 183
        pw = paper_list(c.s)
        return [{"slot": i + 1, "label": "Copy " + w[:4] + (" (paper)" if w in pw else ""), "wallet": w, "on": True, "paper": w in pw} for i, w in enumerate(wl)]
    out = []
    for slot, key in ((1, "cpy.wallet"), (2, "cpy.wallet2")):
        w = str(c.s[key] or "").strip()
        if w:
            out.append({"slot": slot, "label": wallet_label(slot, w), "wallet": w, "on": True if slot == 1 else bool(c.s["cpy.wallet2_on"])})
    return out


def scorecard(c, limit_n=30) -> dict:
    """cpyBook inside ypc.json: the Wide Dip scorecard shape for a_kind='cpy' rows, plus skips and the latency numbers."""
    c.db.c.executescript(I.schema())
    c.db.c.executescript(SCHEMA)
    ensure_cols(c.db)
    s = _f.sv(c.s, I)
    try:
        d = _f.scorecard(c, limit_n=limit_n, inst=I)
    except Exception as e:
        c.error("copy_a7nq", "scorecard", repr(e)[:200])
        d = {"open": [], "closed": [], "today": {}, "all": {}, "signals": []}
    sk = c.db.rows(f"SELECT ts, mint, name, action, reason FROM {I.tbl}_signals WHERE action!='bought' ORDER BY id DESC LIMIT 15")
    tm = c.db.rows("SELECT ts, side, mint, name, block_ts, detect_ts, submit_ts, land_ts, via, action, wallet FROM cpy_timing ORDER BY id DESC LIMIT 12")
    wl = wallets_info(c)
    on = [w for w in wl if w["on"]]
    try:                                                    # DECISION 178: each row says which wallet it copied
        rows = list(d.get("open") or []) + list(d.get("closed") or [])
        ids = [r["id"] for r in rows if r.get("id")]
        if ids:
            fi = {r["id"]: r["f_info"] for r in c.db.rows(f"SELECT id, f_info FROM gmgn_orders WHERE id IN ({','.join('?' * len(ids))})", tuple(ids))}
            for r in rows:
                try:
                    r["walletLabel"] = json.loads(fi.get(r["id"]) or "{}").get("walletLabel") or LABEL
                except Exception:
                    r["walletLabel"] = LABEL
    except Exception as e:
        c.error("copy_a7nq", "scorecard-wallet", repr(e)[:160])
    d.update({"name": LABEL, "key": "cpy", "enabled": bool(s["f.enabled"]), "mode": s["f.mode"],
              "live": bool(s["f.enabled"]) and s["f.mode"] == "LIVE", "wallet": str(c.s["cpy.wallet"] or ""),
              "tradeUsd": float(s["f.trade_usd"]), "maxOpen": int(s["f.max_open"]), "dipReserveUsd": float(c.s["cpy.dip_reserve_usd"]),
              "minUsd": float(c.s["cpy.min_usd"]), "maxUsd": float(c.s["cpy.max_usd"]),
              "title": "Copy " + " + ".join(w["label"][5:] for w in on),
              "wallets": wl,
              "entry": (f"Copies the first buy of each coin by wallet{'s' if len(on) > 1 else ''} {', '.join(w['wallet'][:6] + '…' + w['wallet'][-4:] for w in on)}: {float(c.s['cpy.pct']):g}% of its SOL "
                        f"spend, ${float(c.s['cpy.min_usd']):g}–${float(c.s['cpy.max_usd']):g} a buy, max {int(s['f.max_open'])} open. Sells when it sells; "
                        f"backstops −{float(s['f.stop_pct']):g}% after {int(float(s['f.stop_confirm_s']))}s, GMGN −{float(s['f.backstop_pct']):g}% floor, "
                        f"{float(s['f.max_hold_min']):g} min max hold. Same safety checks as live Young Coin."),
              "skips": [{"ts": iso(r["ts"]), "mint": r["mint"], "name": r["name"], "action": r["action"], "reason": r["reason"]} for r in sk],
              "timing": timing_stats(c.db), "missed": missed_summary(c.db), "paper": paper_summary(c.db),
              "totalLoss": {"limitUsd": float(c.s["cpy.max_total_loss_usd"] or 0), "netUsd": _f.cpy_total(c),
                            "tripped": bool(_f.cpy_total_block(c))}, "maxAbovePct": float(c.s["cpy.max_above_his_pct"] or 0),
              "recentTiming": [{"ts": iso(r["ts"]), "side": r["side"], "name": r["name"], "action": r["action"], "via": r["via"],
                                "detectS": round(r["detect_ts"] - r["block_ts"], 1) if r["detect_ts"] and r["block_ts"] else None,
                                "submitS": round(r["submit_ts"] - r["block_ts"], 1) if r["submit_ts"] and r["block_ts"] else None,
                                "landS": round(r["land_ts"] - r["block_ts"], 1) if r["land_ts"] and r["block_ts"] else None,
                                "wallet": r.get("wallet")} for r in tm],
              "feed": [], "watchList": [], "watching": 0, "near": 0,
              "note": "Real money. Closed P&L from the chain; open % is a price estimate. Today resets at 8 AM CT. "
                      "Timing = seconds from his tx's block time (1 s resolution) to our detection / order / landing."})
    return d
