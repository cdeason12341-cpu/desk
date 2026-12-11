"""DECISION 211 (owner t1122u): early-coin scanner. ALERTS ONLY + paper log. Never buys, sells, signs, or changes a setting.

Own process / unit (desk-scanner), own DB (data/scanner.db). Free data only:
  * PumpPortal free data websocket: pump.fun creates (subscribeNewToken) and graduations (subscribeMigration). Keyless.
  * Public Solana RPC (api.mainnet-beta / publicnode): logsSubscribe on a few smart wallets + getTransaction to see what they bought.
    Never the desk's paid RPC / HELIUS_API_KEY. No GMGN (its rate gate is shared with live trading).
  * DexScreener tokens API (batched <= 30 mints): price, market cap, liquidity, buys/sells, volume, socials.
  * RugCheck full report: mint/freeze authority, danger risks (incl. "Creator history of rugged tokens"), holders, creator share.
Triggers (all must also pass the safety checks):
  new   a pump.fun coin 4-30 min old with real traction and a social link
  smart smart-wallet buys on a coin <= 6 h old (2+ wallets, or 1 wallet plus traction)
  grad  a coin that just graduated to a pool, with depth and buyers
Alerts: push (phone) with Telegram backup through the desk's own Telegram/WebPush classes, headline "Desk scanner: ...",
one alert per coin ever, at most SCN_MAX_PER_HOUR (6) per rolling hour. Every passed coin (sent or capped) is paper-tracked
at +5m/+15m/+1h/+4h. X chatter is NOT measured (no free source); the alert shows the coin's X link when it has one.
"""
from __future__ import annotations
import asyncio, collections, json, logging, logging.handlers, os, sqlite3, sys, time
from pathlib import Path

E = lambda k, d: type(d)(os.environ.get(k, d))
ROOT = Path(__file__).resolve().parent
DB_PATH = E("SCN_DB", str(ROOT / "data" / "scanner.db"))
LOG_PATH = E("SCN_LOG", str(ROOT / "logs" / "scanner.log"))
FEED = "wss://pumpportal.fun/api/data"
RPC_HTTP = ("https://api.mainnet-beta.solana.com", "https://solana-rpc.publicnode.com")
RPC_WS = ("wss://api.mainnet-beta.solana.com", "wss://solana-rpc.publicnode.com")
DEX = "https://api.dexscreener.com/tokens/v1/solana/"
RUG = "https://api.rugcheck.xyz/v1/tokens/{}/report"
MAX_PER_HOUR = E("SCN_MAX_PER_HOUR", 6)
PUSH = E("SCN_PUSH", 1)                     # 0 = log/paper only
KEEP_DAYS = E("SCN_KEEP_DAYS", 30)
WSOL = "So11111111111111111111111111111111111111112"
STABLES = {WSOL, "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v", "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"}

# smart wallets: the desk's copy wallets are added from cpy.wallets at start
SMART = {
    "7mZzd7cC4YEz4dsTMAmAsx5LuJ3giN4ywxytxN1b1t8o": "7mZz (copy)",
    "H9VFxp21oNs3DGPrDiGUn9DMz9aZ2Ym6UzdZvcTdswGS": "H9VF (copy)",
    "udH4u5k3vWX7izz119MHDckeLE6pxdypupWtd41JfJL": "udH4 (watch list)",
    "A7NPQHU5fUhBmXjgr2worNKhnbnjekwhFFxzUVb9vANf": "A7NPQ (v12)",
    "DDW7yTE9cLrDr5KM6rWdB1unwYCSmEAPZX9ZhrAhQ9MF": "DDW7 (v12)",
}

# filters (strict: quality over quantity)
F = dict(
    new_age_min=(4, 30), new_mcap=(15_000, 400_000), new_m5_buys=40, new_buy_ratio=1.5, new_h1_vol=25_000, new_need_social=True,
    smart_age_h=6, smart_mcap=(10_000, 3_000_000), smart_liq=5_000, smart_one_m5_buys=20, smart_one_h1_vol=10_000, smart_one_buy_ratio=1.2,
    grad_mcap=(40_000, 2_000_000), grad_liq=15_000, grad_h1_vol=50_000, grad_buy_ratio=1.3, grad_need_social=True,
    top10_max=35.0, top1_max=15.0, creator_max=5.0, creator_launches_24h=3, creator_tokens_max=5, insiders_max=5,
)
NEW_CHECKS_MIN = (5, 12, 25)                # when a create is looked at on DexScreener
GRAD_CHECKS_MIN = (3, 10, 20)
FOLLOW = (("p5m", 300), ("p15m", 900), ("p1h", 3600), ("p4h", 14400))
BLOCK_RISKS = ("creator history of rugged", "freeze authority", "mint authority", "copycat", "rugged")

log = logging.getLogger("scanner")


def setup_log(path=LOG_PATH):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    h = logging.handlers.RotatingFileHandler(path, maxBytes=5_000_000, backupCount=2)   # bounded: <= 15 MB
    h.setFormatter(logging.Formatter("%(asctime)s\t%(message)s"))
    log.handlers[:] = [h]
    log.setLevel(logging.INFO)
    log.propagate = False


# ---------------- pure helpers (tests/test_early_scanner.py)
def fnum(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def pick_pair(pairs, mint):
    best = None
    for p in pairs or []:
        if ((p.get("baseToken") or {}).get("address")) != mint or p.get("chainId", "solana") != "solana":
            continue
        k = (fnum((p.get("liquidity") or {}).get("usd")) or 0, fnum((p.get("volume") or {}).get("h1")) or 0)
        if best is None or k > best[0]:
            best = (k, p)
    return best[1] if best else None


def metrics(p, now=None):
    now = time.time() if now is None else now
    tx = p.get("txns") or {}
    info = p.get("info") or {}
    socials = {}
    for s in info.get("socials") or []:
        if s.get("url"):
            socials.setdefault((s.get("type") or "link").lower(), s["url"])
    for w in info.get("websites") or []:
        if w.get("url"):
            socials.setdefault("website", w["url"])
    created = fnum(p.get("pairCreatedAt"))
    return dict(
        name=(p.get("baseToken") or {}).get("name") or "?", symbol=(p.get("baseToken") or {}).get("symbol") or "?",
        price=fnum(p.get("priceUsd")), mcap=fnum(p.get("marketCap")) or fnum(p.get("fdv")),
        liq=fnum((p.get("liquidity") or {}).get("usd")), dex=p.get("dexId") or "?", url=p.get("url") or "",
        age_min=(now - created / 1000) / 60 if created else None,
        m5_buys=int((tx.get("m5") or {}).get("buys") or 0), m5_sells=int((tx.get("m5") or {}).get("sells") or 0),
        h1_buys=int((tx.get("h1") or {}).get("buys") or 0), h1_sells=int((tx.get("h1") or {}).get("sells") or 0),
        h1_vol=fnum((p.get("volume") or {}).get("h1")) or 0.0, socials=socials)


def _ratio(b, s):
    return b / max(s, 1)


def in_rng(v, r):
    return v is not None and r[0] <= v <= r[1]


def prefilter(trigger, m, n_smart=0):
    """Cheap DexScreener-only gate before RugCheck. Returns list of fail reasons ([] = go on)."""
    bad = []
    if m.get("price") is None or m.get("mcap") is None:
        return ["no price/mcap"]
    if trigger == "new":
        if not (m["age_min"] is not None and F["new_age_min"][0] <= m["age_min"] <= F["new_age_min"][1]):
            bad.append("age")
        if not in_rng(m["mcap"], F["new_mcap"]):
            bad.append("mcap")
        if m["m5_buys"] < F["new_m5_buys"]:
            bad.append("m5 buys")
        if _ratio(m["m5_buys"], m["m5_sells"]) < F["new_buy_ratio"]:
            bad.append("buy/sell")
        if m["h1_vol"] < F["new_h1_vol"]:
            bad.append("volume")
        if F["new_need_social"] and not m["socials"]:
            bad.append("no social link")
    elif trigger == "smart":
        if m["age_min"] is not None and m["age_min"] > F["smart_age_h"] * 60:
            bad.append("older than 6 h")
        if not in_rng(m["mcap"], F["smart_mcap"]):
            bad.append("mcap")
        if m["dex"] != "pumpfun" and (m["liq"] or 0) < F["smart_liq"]:
            bad.append("liquidity")
        if n_smart < 2 and (m["m5_buys"] < F["smart_one_m5_buys"] or m["h1_vol"] < F["smart_one_h1_vol"]
                            or _ratio(m["m5_buys"], m["m5_sells"]) < F["smart_one_buy_ratio"]):
            bad.append("one smart wallet, no traction")
        if n_smart < 1:
            bad.append("no smart buy")
    elif trigger == "grad":
        if not in_rng(m["mcap"], F["grad_mcap"]):
            bad.append("mcap")
        if (m["liq"] or 0) < F["grad_liq"]:
            bad.append("liquidity")
        if m["h1_vol"] < F["grad_h1_vol"]:
            bad.append("volume")
        if _ratio(m["h1_buys"], m["h1_sells"]) < F["grad_buy_ratio"]:
            bad.append("buy/sell")
        if F["grad_need_social"] and not m["socials"]:
            bad.append("no social link")
    return bad


def _market_addrs(rep):
    out = set()
    for mk in rep.get("markets") or []:
        for v in mk.values():
            if isinstance(v, str) and len(v) >= 32:
                out.add(v)
            elif isinstance(v, dict):
                out |= {x for x in v.values() if isinstance(x, str) and len(x) >= 32}
    return out


def rug_eval(rep, launches_24h=0):
    """RugCheck full report -> (fail reasons, info dict). Pool / bonding-curve accounts are not counted as holders."""
    bad, info = [], {}
    tok = rep.get("token") or {}
    if tok.get("mintAuthority"):
        bad.append("mint authority on")
    if tok.get("freezeAuthority"):
        bad.append("freeze authority on")
    risks = rep.get("risks") or []
    info["flags"] = [r.get("name") for r in risks if r.get("level") in ("danger", "warn") and r.get("name")]
    dev_rug = any("creator history of rugged" in (r.get("name") or "").lower() for r in risks)
    for r in risks:
        n = (r.get("name") or "").lower()
        if r.get("level") == "danger" and any(b in n for b in BLOCK_RISKS):
            bad.append(f"rugcheck: {r.get('name')}")
    if rep.get("rugged"):
        bad.append("rugcheck: rugged")
    mk = _market_addrs(rep)
    hold = [h for h in rep.get("topHolders") or [] if h.get("address") not in mk and h.get("owner") not in mk]
    pcts = [fnum(h.get("pct")) or 0.0 for h in hold]
    info["top1"] = max(pcts) if pcts else 0.0
    info["top10"] = sum(sorted(pcts, reverse=True)[:10])
    if info["top1"] > F["top1_max"]:
        bad.append(f"top holder {info['top1']:.0f}%")
    if info["top10"] > F["top10_max"]:
        bad.append(f"top10 {info['top10']:.0f}%")
    sup = fnum(tok.get("supply")) or 0
    cb = fnum(rep.get("creatorBalance")) or 0
    info["creator_pct"] = 100.0 * cb / sup if sup else None
    if info["creator_pct"] is not None and info["creator_pct"] > F["creator_max"]:
        bad.append(f"dev holds {info['creator_pct']:.0f}%")
    if launches_24h >= F["creator_launches_24h"]:
        bad.append(f"dev launched {launches_24h} coins in 24 h")
    ct = rep.get("creatorTokens")
    info["creator_tokens"] = len(ct) if isinstance(ct, list) else 0
    if info["creator_tokens"] >= F["creator_tokens_max"]:
        bad.append(f"dev made {info['creator_tokens']} earlier tokens")
    info["insiders"] = int(fnum(rep.get("graphInsidersDetected")) or 0)
    if info["insiders"] >= F["insiders_max"]:
        bad.append(f"{info['insiders']} insider wallets (RugCheck graph)")
    info["dev_rug"] = dev_rug
    info["launches_24h"] = launches_24h
    info["creator"] = rep.get("creator")
    return bad, info


def smart_buys_from_tx(tx, wallet):
    """Mints the wallet BOUGHT in this tx (token balance up while SOL/WSOL went down)."""
    if not tx or (tx.get("meta") or {}).get("err") is not None:
        return []
    meta = tx["meta"]
    keys = [(k.get("pubkey") if isinstance(k, dict) else k) for k in ((tx.get("transaction") or {}).get("message") or {}).get("accountKeys") or []]
    sol_delta = 0.0
    if wallet in keys:
        i = keys.index(wallet)
        try:
            sol_delta = (meta["postBalances"][i] - meta["preBalances"][i]) / 1e9
        except Exception:
            sol_delta = 0.0

    def bal(rows):
        out = collections.defaultdict(float)
        for b in rows or []:
            if b.get("owner") == wallet:
                out[b.get("mint")] += fnum((b.get("uiTokenAmount") or {}).get("uiAmount")) or 0.0
        return out
    pre, post = bal(meta.get("preTokenBalances")), bal(meta.get("postTokenBalances"))
    wsol_delta = post.get(WSOL, 0.0) - pre.get(WSOL, 0.0)
    if sol_delta + wsol_delta > -0.01:                  # did not spend SOL: not a buy
        return []
    return [m for m in set(pre) | set(post) if m not in STABLES and post.get(m, 0.0) - pre.get(m, 0.0) > 0]


def headline(trigger, name):
    return {"new": f"Desk scanner: new coin {name} passed checks",
            "smart": f"Desk scanner: smart wallets bought {name}",
            "grad": f"Desk scanner: {name} graduated and passed checks"}[trigger]


def money(v):
    if v is None:
        return "?"
    return f"${v / 1e6:.2f}M" if v >= 1e6 else f"${v / 1e3:.1f}k" if v >= 1e3 else f"${v:.0f}"


def alert_text(trigger, mint, m, ri, smart_names):
    import links
    age = m.get("age_min")
    age_s = "?" if age is None else (f"{age:.0f} min" if age < 120 else f"{age / 60:.1f} h")
    dev = [f"{ri.get('launches_24h', 0)} launch(es) seen in 24 h", f"{ri.get('creator_tokens', 0)} earlier token(s) on RugCheck"]
    dev.append("RugCheck: creator HAS rug history" if ri.get("dev_rug") else "no rug history on RugCheck")
    if ri.get("creator_pct") is not None:
        dev.append(f"holds {ri['creator_pct']:.1f}%")
    x = m["socials"].get("twitter") or m["socials"].get("x")
    lines = [headline(trigger, m["name"]),
             f"${m['symbol']} · age {age_s} · mcap {money(m['mcap'])} · liq {money(m['liq'])} · {m['dex']}",
             f"Buys/sells 5m {m['m5_buys']}/{m['m5_sells']} · 1h {m['h1_buys']}/{m['h1_sells']} · vol 1h {money(m['h1_vol'])}",
             "Dev: " + ", ".join(dev),
             "Smart wallets: " + (", ".join(smart_names) if smart_names else "none"),
             f"RugCheck: mint+freeze revoked · top holder {ri.get('top1', 0):.0f}% · top10 {ri.get('top10', 0):.0f}% · insiders {ri.get('insiders', 0)} · flags: "
             + (", ".join(ri.get("flags") or []) or "none"),
             f"X: {x} (link only; chatter not measured)" if x else "X: no link",
             f"FOMO: {links.coin_url(mint)}",
             f"DexScreener: {m['url'] or 'https://dexscreener.com/solana/' + mint}",
             "Alert only, no trade. Paper-tracked at +5m/+15m/+1h/+4h."]
    return "\n".join(lines)


class RateCap:
    def __init__(self, per_hour=MAX_PER_HOUR):
        self.per_hour, self.sent = per_hour, collections.deque()

    def allow(self, now):
        while self.sent and now - self.sent[0] >= 3600:
            self.sent.popleft()
        if len(self.sent) >= self.per_hour:
            return False
        self.sent.append(now)
        return True


SCHEMA = """
CREATE TABLE IF NOT EXISTS evals(id INTEGER PRIMARY KEY, ts REAL, mint TEXT, name TEXT, trigger TEXT, stage TEXT, ok INTEGER, reasons TEXT, data TEXT);
CREATE INDEX IF NOT EXISTS evals_ts ON evals(ts);
CREATE TABLE IF NOT EXISTS alerts(id INTEGER PRIMARY KEY, ts REAL, mint TEXT UNIQUE, name TEXT, symbol TEXT, trigger TEXT, sent INTEGER,
  price REAL, mcap REAL, liq REAL, smart TEXT, rug TEXT, text TEXT,
  p5m REAL, p15m REAL, p1h REAL, p4h REAL, mcap5m REAL, mcap15m REAL, mcap1h REAL, mcap4h REAL, done INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS smart_buys(id INTEGER PRIMARY KEY, ts REAL, wallet TEXT, mint TEXT, sig TEXT UNIQUE);
CREATE INDEX IF NOT EXISTS smart_mint ON smart_buys(mint, ts);
"""


class Store:
    def __init__(self, path=DB_PATH):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.con = sqlite3.connect(path, timeout=10)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.executescript(SCHEMA)

    def x(self, q, a=()):
        cur = self.con.execute(q, a)
        self.con.commit()
        return cur

    def rows(self, q, a=()):
        return [dict(r) for r in self.con.execute(q, a).fetchall()]

    def alerted(self, mint):
        return self.con.execute("SELECT 1 FROM alerts WHERE mint=?", (mint,)).fetchone() is not None

    def smart_for(self, mint, since):
        return [r["wallet"] for r in self.rows("SELECT DISTINCT wallet FROM smart_buys WHERE mint=? AND ts>=?", (mint, since))]

    def prune(self, now, days=KEEP_DAYS):
        cut = now - days * 86400
        for t in ("evals", "smart_buys"):
            self.x(f"DELETE FROM {t} WHERE ts<?", (cut,))
        self.x("DELETE FROM alerts WHERE ts<?", (now - 90 * 86400,))


def follow_due(row, now):
    """Which follow-up columns are due for an alert row."""
    return [(col, d) for col, d in FOLLOW if row.get(col) is None and now - row["ts"] >= d]


# ---------------- the process
class Scanner:
    def __init__(self, store, http, notifier=None, smart=None, now=time.time):
        self.st, self.http, self.notifier, self.now = store, http, notifier, now
        self.smart = dict(smart or SMART)
        self.cap = RateCap()
        self.creates: dict = {}                  # mint -> {t, name, creator}
        self.grads: dict = {}                    # mint -> t
        self.creator_ts = collections.defaultdict(collections.deque)
        self.due_smart: set = set()
        self.evalq: asyncio.Queue = asyncio.Queue(maxsize=200)
        self.queued: set = set()
        self.sigq: asyncio.Queue = asyncio.Queue(maxsize=500)
        self.cnt = collections.Counter()
        self._checked: dict = {}                 # mint -> set of check slots done

    # feed ------------------------------------------------------------
    def on_feed(self, m):
        now = self.now()
        tt = m.get("txType")
        mint = m.get("mint")
        if not mint:
            return
        if tt == "create":
            self.cnt["creates"] += 1
            cr = m.get("traderPublicKey") or ""
            dq = self.creator_ts[cr]
            dq.append(now)
            while dq and now - dq[0] > 86400:
                dq.popleft()
            self.creates[mint] = {"t": now, "name": m.get("name"), "creator": cr}
        elif tt == "migrate" or m.get("pool"):
            self.cnt["grads"] += 1
            self.grads[mint] = now

    def launches(self, creator):
        dq = self.creator_ts.get(creator) if creator else None
        return len(dq) if dq else 0

    def due(self, now):
        """(mint, trigger) whose DexScreener look is due now; drops expired ones."""
        out = []
        for mint, c in list(self.creates.items()):
            age = (now - c["t"]) / 60
            if age > NEW_CHECKS_MIN[-1] + 2:
                self.creates.pop(mint, None); self._checked.pop(mint, None); continue
            for i, mn in enumerate(NEW_CHECKS_MIN):
                if age >= mn and i not in self._checked.setdefault(mint, set()):
                    self._checked[mint].add(i); out.append((mint, "new")); break
        for mint, t in list(self.grads.items()):
            age = (now - t) / 60
            if age > GRAD_CHECKS_MIN[-1] + 2:
                self.grads.pop(mint, None); self._checked.pop("g" + mint, None); continue
            for i, mn in enumerate(GRAD_CHECKS_MIN):
                if age >= mn and i not in self._checked.setdefault("g" + mint, set()):
                    self._checked["g" + mint].add(i); out.append((mint, "grad")); break
        for mint in list(self.due_smart):
            out.append((mint, "smart"))
        self.due_smart.clear()
        # creator memory bound
        if len(self.creator_ts) > 50_000:
            for k in [k for k, dq in self.creator_ts.items() if not dq or now - dq[-1] > 86400]:
                self.creator_ts.pop(k, None)
        return out

    async def dex(self, mints):
        out = {}
        for i in range(0, len(mints), 30):
            chunk = mints[i:i + 30]
            try:
                r = await self.http.get(DEX + ",".join(chunk), timeout=15)
                pairs = r.json() if r.status_code == 200 else []
                if r.status_code == 429:
                    log.info("dexscreener 429"); await asyncio.sleep(30)
            except Exception as e:
                log.info(f"dexscreener error {type(e).__name__}"); pairs = []
            for mt in chunk:
                p = pick_pair(pairs if isinstance(pairs, list) else [], mt)
                if p:
                    out[mt] = p
            await asyncio.sleep(1.0)
        return out

    async def scan_once(self):
        now = self.now()
        due = [(m, t) for m, t in self.due(now) if not self.st.alerted(m)]
        if not due:
            return 0
        pairs = await self.dex(sorted({m for m, _ in due}))
        for mint, trig in due:
            p = pairs.get(mint)
            if not p:
                continue
            m = metrics(p, now)
            smart = self.st.smart_for(mint, now - 2 * 3600)
            if trig != "smart" and len(smart) >= 1:
                trig = "smart" if prefilter("smart", m, len(smart)) == [] else trig
            bad = prefilter(trig, m, len(smart))
            self.cnt[f"pre_{trig}"] += 1
            if bad:
                if trig == "smart" or (trig == "new" and len(bad) <= 2 and m["m5_buys"] >= 20):
                    self.log_eval(now, mint, m, trig, "pre", bad)
                continue
            if mint not in self.queued and not self.evalq.full():
                self.queued.add(mint)
                self.evalq.put_nowait((mint, trig, m, smart))
        return len(due)

    def log_eval(self, now, mint, m, trig, stage, bad, data=None):
        self.st.x("INSERT INTO evals(ts,mint,name,trigger,stage,ok,reasons,data) VALUES(?,?,?,?,?,?,?,?)",
                  (now, mint, m.get("name"), trig, stage, 0 if bad else 1, json.dumps(bad), json.dumps(data or {})[:2000]))

    async def rugcheck(self, mint):
        try:
            r = await self.http.get(RUG.format(mint), timeout=20)
            if r.status_code == 429:
                log.info("rugcheck 429"); await asyncio.sleep(30); return None
            return r.json() if r.status_code == 200 else None
        except Exception as e:
            log.info(f"rugcheck error {type(e).__name__}")
            return None

    async def evaluate(self, mint, trig, m, smart):
        now = self.now()
        rep = await self.rugcheck(mint)
        if rep is None:
            self.log_eval(now, mint, m, trig, "rug", ["rugcheck unavailable"]); return None
        c = self.creates.get(mint) or {}
        bad, ri = rug_eval(rep, self.launches(c.get("creator") or rep.get("creator")))
        self.log_eval(now, mint, m, trig, "rug", bad, {"m": {k: v for k, v in m.items() if k != "socials"}, "ri": ri, "smart": smart})
        if bad:
            return None
        if not m["socials"]:
            m["socials"] = await self.ipfs_socials(rep)
        names = [self.smart.get(w, w[:4]) for w in smart]
        text = alert_text(trig, mint, m, ri, names)
        return await self.alert(now, mint, trig, m, ri, names, text)

    async def ipfs_socials(self, rep):
        uri = ((rep.get("tokenMeta") or {}).get("uri")) or ""
        if not uri.startswith("http"):
            return {}
        try:
            r = await self.http.get(uri, timeout=8)
            d = r.json() if r.status_code == 200 else {}
            return {k: d[k] for k in ("twitter", "telegram", "website") if isinstance(d.get(k), str) and d[k].startswith("http")}
        except Exception:
            return {}

    async def alert(self, now, mint, trig, m, ri, names, text):
        if self.st.alerted(mint):
            return None
        sent = 1 if self.cap.allow(now) else 0
        self.st.x("INSERT OR IGNORE INTO alerts(ts,mint,name,symbol,trigger,sent,price,mcap,liq,smart,rug,text) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                  (now, mint, m["name"], m["symbol"], trig, sent, m["price"], m["mcap"], m["liq"], json.dumps(names),
                   json.dumps({k: v for k, v in ri.items() if k != "creator"}), text))
        self.cnt["passed"] += 1
        log.info(f"PASS\t{trig}\t{mint}\t{m['name']}\tsent={sent}")
        if sent and PUSH and self.notifier is not None:
            try:
                await self.notifier.push(text, kind="scanner", mint=mint)
                self.cnt["alerts"] += 1
            except Exception as e:
                log.info(f"push error {type(e).__name__}")
        return sent

    async def follow_once(self):
        now = self.now()
        rows = [r for r in self.st.rows("SELECT * FROM alerts WHERE done=0") if follow_due(r, now)]
        if not rows:
            return 0
        pairs = await self.dex([r["mint"] for r in rows])
        for r in rows:
            p = pairs.get(r["mint"])
            m = metrics(p, now) if p else {"price": None, "mcap": None}
            sets = []
            for col, _ in follow_due(r, now):
                sets.append((col, m["price"] if m["price"] is not None else -1.0))   # -1 = pair gone (treat as dead)
                sets.append(("mcap" + col[1:], m["mcap"]))
            done = 1 if all(r.get(c) is not None or c in dict(sets) for c, _ in FOLLOW) else 0
            q = ",".join(f"{c}=?" for c, _ in sets) + ",done=?"
            self.st.x(f"UPDATE alerts SET {q} WHERE id=?", [v for _, v in sets] + [done, r["id"]])
        return len(rows)

    # smart wallets -----------------------------------------------------
    async def on_sig(self, wallet, sig):
        tx = None
        for url in RPC_HTTP:
            try:
                r = await self.http.post(url, json={"jsonrpc": "2.0", "id": 1, "method": "getTransaction",
                                                    "params": [sig, {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 0,
                                                                     "commitment": "confirmed"}]}, timeout=15)
                tx = (r.json() or {}).get("result") if r.status_code == 200 else None
                if tx:
                    break
            except Exception:
                continue
        for mint in smart_buys_from_tx(tx, wallet):
            self.st.x("INSERT OR IGNORE INTO smart_buys(ts,wallet,mint,sig) VALUES(?,?,?,?)", (self.now(), wallet, mint, sig))
            self.cnt["smart_buys"] += 1
            self.due_smart.add(mint)
            log.info(f"smart buy\t{self.smart.get(wallet, wallet[:6])}\t{mint}")


async def feed_loop(sc):
    import websockets
    back = 5
    while True:
        try:
            async with websockets.connect(FEED, max_size=2 ** 20, ping_interval=30) as ws:
                await ws.send(json.dumps({"method": "subscribeNewToken"}))
                await ws.send(json.dumps({"method": "subscribeMigration"}))
                log.info("pumpportal connected"); back = 5
                async for raw in ws:
                    try:
                        sc.on_feed(json.loads(raw))
                    except Exception:
                        pass
        except Exception as e:
            log.info(f"pumpportal down {type(e).__name__}; retry in {back}s")
        await asyncio.sleep(back); back = min(back * 2, 300)


async def smart_ws_loop(sc):
    import websockets
    back, i = 5, 0
    while True:
        url = RPC_WS[i % len(RPC_WS)]
        try:
            async with websockets.connect(url, max_size=2 ** 20, ping_interval=30) as ws:
                ids = {}
                for n, w in enumerate(sc.smart):
                    await ws.send(json.dumps({"jsonrpc": "2.0", "id": n + 1, "method": "logsSubscribe",
                                              "params": [{"mentions": [w]}, {"commitment": "confirmed"}]}))
                    ids[n + 1] = w
                subs = {}
                log.info(f"smart ws connected {url.split('//')[1]} wallets={len(ids)}"); back = 5
                async for raw in ws:
                    d = json.loads(raw)
                    if "id" in d and d.get("result") is not None and d["id"] in ids:
                        subs[d["result"]] = ids[d["id"]]; continue
                    p = (d.get("params") or {})
                    w = subs.get(p.get("subscription"))
                    v = ((p.get("result") or {}).get("value") or {})
                    if w and v.get("signature") and v.get("err") is None and not sc.sigq.full():
                        sc.sigq.put_nowait((w, v["signature"]))
        except Exception as e:
            log.info(f"smart ws down {type(e).__name__}; retry in {back}s")
        i += 1
        await asyncio.sleep(back); back = min(back * 2, 300)


async def sig_loop(sc):
    while True:
        w, sig = await sc.sigq.get()
        try:
            await sc.on_sig(w, sig)
        except Exception as e:
            log.info(f"sig error {type(e).__name__}")
        await asyncio.sleep(1.5)                 # public RPC budget


async def eval_loop(sc):
    while True:
        mint, trig, m, smart = await sc.evalq.get()
        try:
            await sc.evaluate(mint, trig, m, smart)
        except Exception as e:
            log.info(f"eval error {type(e).__name__}: {str(e)[:120]}")
        finally:
            sc.queued.discard(mint)
        await asyncio.sleep(3.0)                 # RugCheck budget


async def tick_loop(sc):
    last_hk = last_hb = 0.0
    while True:
        try:
            await sc.scan_once()
            await sc.follow_once()
            now = sc.now()
            if now - last_hb >= 600:
                last_hb = now
                log.info("hb\t" + " ".join(f"{k}={v}" for k, v in sorted(sc.cnt.items()))
                         + f"\tpending_new={len(sc.creates)} grads={len(sc.grads)} q={sc.evalq.qsize()}")
            if now - last_hk >= 3600:
                last_hk = now
                sc.st.prune(now)
        except Exception as e:
            log.info(f"tick error {type(e).__name__}: {str(e)[:160]}")
        await asyncio.sleep(20)


def make_notifier():
    """The desk's own Telegram + WebPush (phone first, Telegram backup). Sending only: never polls getUpdates."""
    sys.path.insert(0, str(ROOT))
    from types import SimpleNamespace
    from db import DB
    import config
    from ctx import Ctx
    from telegram import Telegram
    from webpush import WebPush
    db = DB(str(ROOT / "desk.db"))
    ctx = Ctx(db, config.Settings(db))
    tg = Telegram(SimpleNamespace(ctx=ctx))
    ctx.notifier = tg
    ctx.webpush = WebPush(ctx)
    return tg, ctx


def copy_wallets(ctx):
    try:
        return [w.strip() for w in str(ctx.s["cpy.wallets"] or "").split(",") if len(w.strip()) >= 32]
    except Exception:
        return []


async def main():
    import httpx
    setup_log()
    notifier, ctx = make_notifier()
    smart = dict(SMART)
    for w in copy_wallets(ctx):
        smart.setdefault(w, f"{w[:4]} (copy)")
    async with httpx.AsyncClient(headers={"User-Agent": "desk-scanner/1"}, follow_redirects=True) as http:
        sc = Scanner(Store(), http, notifier, smart)
        log.info(f"start push={PUSH} cap={MAX_PER_HOUR}/h smart={len(smart)}")
        await asyncio.gather(feed_loop(sc), smart_ws_loop(sc), sig_loop(sc), eval_loop(sc), tick_loop(sc))


if __name__ == "__main__":
    asyncio.run(main())
