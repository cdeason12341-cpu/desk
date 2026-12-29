#!/usr/bin/env python3
"""desk-cbprem-paper (D224): Round 3 Coinbase premium on BTC, PAPER ONLY.
No orders, no wallet, no keys, no GMGN, no Helius, no notifications. Free public market data only."""
import datetime as dt
import json
import logging
import os
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cbprem_paper_core as C

DB = os.environ.get("CBPREM_PAPER_DB", "/opt/desk/data/cbprem_paper.db")
CB = "https://api.exchange.coinbase.com/products/BTC-USD/candles"
BN = "https://data-api.binance.vision/api/v3/klines"
PERP = "https://api.coinbase.com/api/v3/brokerage/market/products/BIP-20DEC30-CDE"
WARMUP_DAYS = 100
POLL = 300
MAX_ABS_FUNDING = 0.005   # sanity bound per hour

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("cbprem")


def get(url, tries=3):
    for a in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "desk-cbprem-paper/1.0", "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read())
        except Exception as e:
            log.warning("fetch error %s %s", e, url.split("?")[0])
            if a + 1 < tries:
                time.sleep(2.0 * (a + 1))
    return None


def iso(ts):
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s):
    return int(dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp())


def fetch_cb(since, now):
    out, t = {}, since
    while t < now:
        e = min(t + 299 * C.H, now)
        d = get(f"{CB}?granularity=3600&start={iso(t)}&end={iso(e)}")
        if not isinstance(d, list):
            return None
        for r in d:
            ts = int(r[0])
            if ts + C.H <= now:
                out[ts] = float(r[4])
        t = e
        if e < now:
            time.sleep(0.3)
    return out


def fetch_bn(since, now):
    out, t = {}, since
    while t < now:
        d = get(f"{BN}?symbol=BTCUSDT&interval=1h&startTime={t * 1000}&limit=1000")
        if not isinstance(d, list):
            return None
        for r in d:
            ts = int(r[0]) // 1000
            if ts + C.H <= now and float(r[5]) > 0:
                out[ts] = float(r[4])
        if len(d) < 1000:
            break
        t = int(d[-1][0]) // 1000 + C.H
    return out


def fetch_perp(since, now):
    out, t = {}, since
    while t < now:
        e = min(t + 300 * C.H, now)
        d = get(f"{PERP}/candles?start={t}&end={e}&granularity=ONE_HOUR&limit=350")
        if not isinstance(d, dict) or "candles" not in d:
            return None
        for r in d["candles"]:
            out[int(r["start"])] = (float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"]))
        t = e
    return out


def parse_product(d):
    """-> (price, funding_ts or None, hourly rate or None)."""
    f = d.get("future_product_details") or {}
    px = float(d.get("mid_market_price") or d.get("price") or 0)
    fts = rate = None
    try:
        if f.get("funding_rate") not in (None, "") and f.get("funding_time") and f.get("funding_interval", "3600s") == "3600s":
            r = float(f["funding_rate"])
            if abs(r) <= MAX_ABS_FUNDING:
                ts = parse_iso(f["funding_time"])
                fts, rate = (ts + C.H // 2) // C.H * C.H, r
    except (TypeError, ValueError):
        pass
    return px, fts, rate


def sync_spot(con, now):
    floor = now // C.D * C.D - WARMUP_DAYS * C.D
    hour = now // C.H * C.H
    for src, fn in (("cb", fetch_cb), ("bn", fetch_bn)):
        last = con.execute("SELECT MAX(ts) FROM spot WHERE src=?", (src,)).fetchone()[0]
        fetched = C.meta_get(con, "fetched:" + src, 0)
        if last is not None:
            if now < hour + C.BAR_SETTLE:
                continue
            if fetched >= hour + C.BAR_SETTLE and last >= hour - C.H:
                continue
        since = floor if last is None else last - 3 * C.H
        rows = fn(since, now)
        if rows is None:
            continue
        con.executemany("INSERT OR REPLACE INTO spot VALUES(?,?,?)", [(src, t, c) for t, c in rows.items()])
        C.meta_set(con, "fetched:" + src, now)
        con.commit()
        if last is None:
            log.info("warmup %s: %d hourly closes", src, len(rows))


def step(con, now=None):
    now = int(now or time.time())
    sync_spot(con, now)
    day = now // C.D * C.D - C.D
    if not con.execute("SELECT 1 FROM signals WHERE day=?", (day,)).fetchone():
        s = C.ensure_signal(con, day, now)
        con.commit()
        if s:
            log.info("signal %s: prem %.5f%% m7 %.5f%% base %.5f%% z %+.2f -> %s", iso(day)[:10],
                     s["prem"] * 100, s["m7"] * 100, s["base"] * 100, s["z"], "LONG" if s["side"] > 0 else "SHORT")
    prod = get(PERP)
    px = 0.0
    if isinstance(prod, dict):
        px, fts, rate = parse_product(prod)
        if fts is not None:
            con.execute("INSERT OR REPLACE INTO funding VALUES(?,?)", (fts, rate))
        if px > 0:
            C.meta_set(con, "quote", [now, px])
        con.commit()
    st = C.meta_get(con, "state")
    since = (st["cursor"] if st else now // C.H * C.H) - 3 * C.H
    if st and st["liquidated"]:
        since = now // C.H * C.H - 3 * C.H
    bars = fetch_perp(since, now)
    if bars is not None:
        con.executemany("INSERT OR REPLACE INTO perp VALUES(?,?,?,?,?)", [(t, *b) for t, b in bars.items()])
        C.meta_set(con, "fetched:perp", now)
        con.commit()
    if st is None:
        if px > 0 and bars:
            st = C.start(con, now, px)
            if st:
                log.info("started PAPER book: side %+d %.6f BTC at %.2f", st["side"], st["units"], px)
            else:
                log.warning("waiting for enough history to start")
        else:
            log.warning("waiting for perp data to start")
    else:
        st = C.advance(con, now, log.info)
        con.commit()
        if not st["liquidated"] and now - st["cursor"] > 3 * C.H:
            log.warning("book is behind, cursor %s", iso(st["cursor"]))
    C.meta_set(con, "heartbeat", now)
    con.commit()


def main():
    con = C.connect(DB)
    log.info("desk-cbprem-paper up (PAPER ONLY)")
    while True:
        try:
            step(con)
        except Exception:
            con.rollback()
            log.exception("step failed")
        if "--once" in sys.argv:
            return
        time.sleep(POLL - (time.time() - 90) % POLL)


if __name__ == "__main__":
    main()
