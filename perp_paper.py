#!/usr/bin/env python3
"""desk-perp-paper: Round 2 50/50 Blend two-way perp PAPER daemon (D219).

PAPER ONLY: public, keyless OKX market-data GETs only. No orders, no wallet, no keys,
no GMGN, no Helius, no notifications. Writes only /opt/desk/data/perp_paper.db.

Books: donchian_1x ($500, 6 slots, 1x) + panic_pump_2x ($500, 4 slots, 2x isolated) = blend_50_50 ($1,000);
shadow donchian_2x ($1,000, 6 slots, 2x isolated).
D222 short-only books: short_donchian_1x ($1,000), short_panic_pump_2x ($1,000), and
short_blend_50_50 ($1,000 = short_blend_donchian_1x $500 + short_blend_panic_pump_2x $500).

Timing (matches the backtest's "enter/exit at next 1H open"):
  * close-based entries/exits decided on a finalized bar are executed at the first poll at/after the
    boundary, at the live bid/ask (long buys at ask / sells at bid; short sells at bid / buys at ask)
    + 0.10%/side fee. Execution latency after the boundary is logged.
  * backstops (-15% Donchian, -12% Panic+Pump) are checked on finalized 1H highs/lows since entry
    (as the backtest did) and filled at the stop price; the live bid/ask at detection is logged.
  * isolated liquidation checked on the same 1H extremes and on live marks every poll (2x books).
  * funding: realized OKX 8H settlements with entry_ts < fundingTime <= exit_ts.
"""
import json
import logging
import os
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import perp_paper_core as C

BASE = os.environ.get("PERP_PAPER_BASE", "/opt/desk")
DB_PATH = os.environ.get("PERP_PAPER_DB", os.path.join(BASE, "data", "perp_paper.db"))
OKX = "https://www.okx.com"
POLL_S = 60
WARM_DAYS = 40
KEEP_DAYS = 45

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
log = logging.getLogger("perp_paper")

_last_req = [0.0]


def now_ms():
    return int(time.time() * 1000)


def get(path, tries=3):
    for a in range(tries):
        wait = 0.12 - (time.time() - _last_req[0])
        if wait > 0:
            time.sleep(wait)
        _last_req[0] = time.time()
        try:
            req = urllib.request.Request(OKX + path, headers={"User-Agent": "desk-perp-paper/1.0"})
            with urllib.request.urlopen(req, timeout=15) as r:
                d = json.loads(r.read().decode())
            if d.get("code") == "0":
                return d.get("data", [])
            log.warning("okx code %s %s %s", d.get("code"), d.get("msg"), path)
        except Exception as e:  # network hiccup
            log.warning("okx error %s %s", type(e).__name__, path)
        time.sleep(1.0 + a)
    return None


SWAP_ONLY = {"FARTCOIN", "POPCAT", "SPX"}   # no OKX spot market; Round 2 used their SWAP candles


def inst(sym):
    return f"{sym}-USDT-SWAP"


def sig_inst(sym):
    """Candle source used by the Round 2 backtest: OKX SPOT 1H when listed, else SWAP 1H."""
    return f"{sym}-USDT-SWAP" if sym in SWAP_ONLY else f"{sym}-USDT"


# ------------------------------------------------------------ market data
def fetch_1h(sym, since_ms):
    rows = {}
    after = ""
    for page in range(15):
        ep = "candles" if page == 0 else "history-candles"
        p = f"/api/v5/market/{ep}?instId={sig_inst(sym)}&bar=1H&limit=100" + (f"&after={after}" if after else "")
        data = get(p)
        if not data:
            break
        mn = None
        for b in data:
            ts = int(b[0])
            mn = ts if mn is None or ts < mn else mn
            if b[8] == "1":
                rows[ts] = (float(b[1]), float(b[2]), float(b[3]), float(b[4]))
        if mn is None or mn <= since_ms:
            break
        after = str(mn)
    return rows


def fetch_recent_1h(sym):
    data = get(f"/api/v5/market/candles?instId={sig_inst(sym)}&bar=1H&limit=6")
    out = {}
    for b in data or []:
        if b[8] == "1":
            out[int(b[0])] = (float(b[1]), float(b[2]), float(b[3]), float(b[4]))
    return out


def store_bars(con, sym, rows):
    con.executemany("INSERT OR REPLACE INTO bars1h(sym, ts, o, h, l, c) VALUES(?,?,?,?,?,?)",
                    [(sym, ts, *v) for ts, v in rows.items()])


def load_bars(con, sym):
    return {r[0]: (r[1], r[2], r[3], r[4]) for r in
            con.execute("SELECT ts, o, h, l, c FROM bars1h WHERE sym=? ORDER BY ts", (sym,))}


def ticker(sym):
    d = get(f"/api/v5/market/ticker?instId={inst(sym)}")
    if not d:
        return None
    try:
        bid, ask = float(d[0]["bidPx"]), float(d[0]["askPx"])
        if bid <= 0 or ask <= 0:
            return None
        return bid, ask, int(d[0]["ts"])
    except Exception:
        return None


def fetch_funding(sym, limit=20):
    d = get(f"/api/v5/public/funding-rate-history?instId={inst(sym)}&limit={limit}")
    out = {}
    for x in d or []:
        try:
            out[int(x["fundingTime"])] = float(x.get("realizedRate") or x["fundingRate"])
        except Exception:
            pass
    return out


# ------------------------------------------------------------ engine
class Engine:
    def __init__(self, con):
        self.con = con
        self.books = {n: C.Book(con, n) for n in C.BOOKS}
        if C.meta_get(con, "started_ms") is None:
            C.meta_set(con, "started_ms", now_ms())
            con.commit()
        if C.meta_get(con, "short_started_ms") is None:
            C.meta_set(con, "short_started_ms", now_ms())
        con.commit()

    # ---- helpers
    def sleeve_rows(self, sleeve, statuses=("open", "pending_exit")):
        q = ",".join("?" * len(statuses))
        return self.con.execute(f"SELECT * FROM positions WHERE sleeve=? AND status IN ({q})", (sleeve, *statuses)).fetchall()

    def busy_until(self, sleeve, sym):
        return C.meta_get(self.con, f"busy:{sleeve}:{sym}", 0)

    def set_busy(self, sleeve, sym, ts):
        C.meta_set(self.con, f"busy:{sleeve}:{sym}", int(ts))

    def bars_for(self, sym):
        h1 = load_bars(self.con, sym)
        return h1

    # ---- warmup
    def warmup(self):
        t0 = time.time()
        since = now_ms() - WARM_DAYS * C.D_MS
        ok = 0
        for sym in C.PERP_42:
            rows = fetch_1h(sym, since)
            if rows:
                store_bars(self.con, sym, rows)
                ok += 1
            fr = fetch_funding(sym, 100)
            self.con.executemany("INSERT OR REPLACE INTO funding(sym, ts, rate) VALUES(?,?,?)",
                                 [(sym, t, r) for t, r in fr.items()])
        self.con.execute("DELETE FROM bars1h WHERE ts < ?", (now_ms() - KEEP_DAYS * C.D_MS,))
        self.con.commit()
        ready_d = ready_4 = 0
        detail = []
        for sym in C.PERP_42:
            h1 = load_bars(self.con, sym)
            nd = len(C.resample(h1, 24, C.daily_offset_ms(sym)))
            if nd >= C.DON_ENTRY_LB + 1:
                ready_d += 1
            if sym in C.R1_12:
                n4 = len(C.resample(h1, 4, 0))
                if n4 >= C.PP_LB + 1:
                    ready_4 += 1
            detail.append((sym, len(h1), nd))
        msg = (f"warmup: {ok}/42 tokens loaded; Donchian daily bars ready {ready_d}/42; "
               f"Panic+Pump 4H bars ready {ready_4}/12; {time.time() - t0:.1f}s")
        log.info(msg)
        C.log_event(self.con, "info", msg)
        self.con.commit()
        return ok, ready_d, ready_4

    def refresh_recent(self):
        for sym in C.PERP_42:
            rows = fetch_recent_1h(sym)
            if rows:
                store_bars(self.con, sym, rows)
        self.con.commit()

    # ---- bar boundaries that have finalized for a token
    def new_boundaries(self, sleeve, sym, h1, cache=None):
        base = C.base_sleeve(sleeve)
        if base == "donchian":
            span, off, hours = C.D_MS, C.daily_offset_ms(sym), 24
        else:
            span, off, hours = 4 * C.H_MS, 0, 4
        if cache is None:
            bars = C.resample(h1, hours, off)
        else:
            if (base, sym) not in cache:
                cache[(base, sym)] = C.resample(h1, hours, off)
            bars = cache[(base, sym)]
        key = f"lastbar:{sleeve}:{sym}"
        last = C.meta_get(self.con, key)
        if not bars:
            return [], bars, key, span
        if last is None:
            # first run: only act on a bar that closed within the last poll window
            C.meta_set(self.con, key, bars[-1][0])
            close_ts = bars[-1][0] + span
            if now_ms() - close_ts <= 10 * 60_000:
                return [bars[-1]], bars, key, span
            return [], bars, key, span
        new = [b for b in bars if b[0] > last]
        return new, bars, key, span

    # ---- process finalized bars
    def process_bars(self):
        started0 = C.meta_get(self.con, "started_ms")
        started_short = C.meta_get(self.con, "short_started_ms", started0)
        cache, h1s = {}, {}
        for sleeve, syms in (("donchian", C.PERP_42), ("panic_pump", C.R1_12),
                             ("donchian_short", C.PERP_42), ("panic_pump_short", C.R1_12)):
            base = C.base_sleeve(sleeve)
            started = started_short if sleeve in C.SHORT_SLEEVES else started0
            entries = []   # (boundary, -strength, sym, side, strength, signal_bar_ts)
            exits = []
            updates = []
            for sym in syms:
                if sym not in h1s:
                    h1s[sym] = load_bars(self.con, sym)
                h1 = h1s[sym]
                new, bars, key, span = self.new_boundaries(sleeve, sym, h1, cache)
                if not new:
                    continue
                idx = {b[0]: k for k, b in enumerate(bars)}
                for bar in new:
                    k = idx[bar[0]]
                    boundary = bar[0] + span
                    # never act on bars that closed before the service started
                    if boundary < started - 10 * 60_000:
                        updates.append((key, bar[0]))
                        continue
                    sub = bars[:k + 1]
                    # 1) close-based exits for open positions/phantoms of this token
                    for row in self.sleeve_rows(sleeve):
                        if row["sym"] != sym or row["exit_due_ts"] is not None:
                            continue
                        if boundary <= row["boundary_ts"]:
                            continue
                        reason = None
                        if base == "donchian":
                            if C.donchian_exit(sub, row["side"]):
                                reason = "channel"
                        else:
                            held = (boundary - row["boundary_ts"]) // span
                            reason = C.panic_pump_close_exit(row["side"], bar[4], row["entry_px"], held)
                        if reason:
                            exits.append((row["id"], boundary, reason))
                    # 2) entries
                    if boundary >= self.busy_until(sleeve, sym) and not any(
                            r["sym"] == sym for r in self.sleeve_rows(sleeve)):
                        sig = C.sleeve_entry(sleeve, sub)
                        if sig:
                            side, strength = sig
                            entries.append((boundary, -strength, sym, side, strength, bar[0], sleeve))
                            if base == "donchian":
                                pass  # busy while the (real or phantom) position is open; set on exit
                            else:
                                self.set_busy(sleeve, sym, 10**15)  # busy until exit
                    updates.append((key, bar[0]))
            # apply exits first (frees slots, as simulate closes positions with exit_ts <= entry_ts)
            for pid, boundary, reason in exits:
                self.con.execute("UPDATE positions SET exit_due_ts=?, exit_reason=? WHERE id=? AND exit_due_ts IS NULL",
                                 (boundary, reason, pid))
            self.execute_due()
            entries.sort()
            for boundary, negs, sym, side, strength, sbt, sl in entries:
                self.open_signal(sl, sym, side, strength, sbt, boundary)
            for key, b0 in updates:
                prev = C.meta_get(self.con, key)
                if prev is None or b0 > prev:
                    C.meta_set(self.con, key, b0)
            self.con.commit()

    def open_signal(self, sleeve, sym, side, strength, signal_bar_ts, boundary):
        if sleeve in C.SHORT_SLEEVES and not C.side_allowed(sleeve, side):
            return
        t = ticker(sym)
        ts = now_ms()
        books = [b for b in self.books.values() if b.sleeve == sleeve]
        taken = []
        for bk in books:
            opens = bk.open_rows()
            reason = None
            alloc = 0.0
            if len(opens) >= bk.slots:
                reason = "slots_full"
            elif any(r["sym"] == sym for r in opens):
                reason = "token_open"
            else:
                eq = bk.equity_cost()
                if eq <= 10.0:
                    reason = "equity_low"
                else:
                    alloc = min(bk.cash, eq / bk.slots)
                    if alloc <= 1.0:
                        reason = "no_cash"
            if t is None and reason is None:
                reason = "no_quote"
            if reason:
                self.con.execute("""INSERT INTO positions(book, sleeve, sym, side, status, shadow, strength, signal_bar_ts,
                    boundary_ts, skip_reason) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                                 (bk.name, sleeve, sym, side, "skipped", bk.shadow, strength, signal_bar_ts, boundary, reason))
                continue
            bid, ask, _ = t
            px = C.entry_fill(side, bid, ask)
            notional = alloc * bk.lev
            fee = C.FEE_SIDE * notional
            bk.cash = bk.cash - alloc - fee
            self.con.execute("""INSERT INTO positions(book, sleeve, sym, side, status, shadow, strength, signal_bar_ts,
                boundary_ts, entry_ts, entry_px, entry_bid, entry_ask, entry_mid, entry_latency_s, margin, leverage,
                notional, entry_fee, last_checked_hour) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                             (bk.name, sleeve, sym, side, "open", bk.shadow, strength, signal_bar_ts, boundary,
                              ts, px, bid, ask, (bid + ask) / 2, (ts - boundary) / 1000.0, alloc, bk.lev, notional,
                              fee, boundary - C.H_MS))
            taken.append(bk.name)
        # phantom tracks the signal path (at the backtest entry price: the signal-source 1H open at the
        # boundary) so the token stays busy exactly as in the backtest trade list
        b1 = self.con.execute("SELECT o FROM bars1h WHERE sym=? AND ts=?", (sym, boundary)).fetchone()
        pxs = b1[0] if b1 else ((t[0] + t[1]) / 2 if t else None)
        self.con.execute("""INSERT INTO positions(book, sleeve, sym, side, status, shadow, strength, signal_bar_ts,
            boundary_ts, entry_ts, entry_px, margin, leverage, notional, last_checked_hour)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                         ("phantom", sleeve, sym, side, "open", 1, strength, signal_bar_ts, boundary, ts,
                          pxs, 0.0, 1.0, 0.0, boundary - C.H_MS))
        self.con.commit()
        msg = (f"{sleeve} signal {'LONG' if side == 1 else 'SHORT'} {sym} strength={strength:.4f} "
               f"taken_by={taken or 'none'}")
        log.info(msg)
        C.log_event(self.con, "signal", msg)

    # ---- execute pending close-based exits
    def execute_due(self):
        rows = self.con.execute("SELECT * FROM positions WHERE exit_due_ts IS NOT NULL AND status IN ('open','pending_exit') ORDER BY exit_due_ts, id").fetchall()
        quotes = {}
        for row in rows:
            if now_ms() < row["exit_due_ts"]:
                continue
            sym = row["sym"]
            if sym not in quotes:
                quotes[sym] = ticker(sym)
            t = quotes[sym]
            if t is None:
                continue
            bid, ask, _ = t
            ts = now_ms()
            lat = (ts - row["exit_due_ts"]) / 1000.0
            if row["book"] == "phantom":
                self.con.execute("UPDATE positions SET status='closed', exit_ts=?, exit_px=?, exit_latency_s=? WHERE id=?",
                                 (ts, (bid + ask) / 2, lat, row["id"]))
                row = self.con.execute("SELECT * FROM positions WHERE id=?", (row["id"],)).fetchone()
            else:
                px = C.exit_fill(row["side"], bid, ask)
                pnl = C.close_position(self.con, self.books[row["book"]], row, px, row["exit_reason"], ts, bid, ask, lat)
                log.info("exit %s %s %s reason=%s px=%.6g pnl=%.2f", row["book"], sym, "L" if row["side"] == 1 else "S",
                         row["exit_reason"], px, pnl)
            self.after_sleeve_exit(row, row["exit_due_ts"])
        self.con.commit()

    def after_sleeve_exit(self, row, exit_hour_ts):
        if row["book"] != "phantom":
            return
        sl = row["sleeve"]
        if C.base_sleeve(sl) == "panic_pump":
            self.set_busy(sl, row["sym"], exit_hour_ts + C.H_MS)
        else:
            # backtest i = exit_bar + 1: after a channel exit (at the next day's open) the daily bar
            # that opens at the exit is not evaluated; after a backstop the bar containing it is not.
            if row["exit_reason"] == "channel":
                self.set_busy(sl, row["sym"], exit_hour_ts + C.D_MS + 1)
            else:
                off = C.daily_offset_ms(row["sym"])
                day_end = exit_hour_ts - ((exit_hour_ts - off) % C.D_MS) + C.D_MS
                self.set_busy(sl, row["sym"], day_end)

    # ---- intrabar backstop / liquidation on finalized 1H bars + live marks
    def check_intrabar(self):
        rows = self.con.execute("SELECT * FROM positions WHERE status='open' AND exit_due_ts IS NULL ORDER BY id").fetchall()
        if not rows:
            return
        cache = {}
        live = {}
        for row in rows:
            sym = row["sym"]
            if row["entry_px"] is None:
                b1 = self.con.execute("SELECT o FROM bars1h WHERE sym=? AND ts=?", (sym, row["boundary_ts"])).fetchone()
                if not b1:
                    continue
                self.con.execute("UPDATE positions SET entry_px=? WHERE id=?", (b1[0], row["id"]))
                row = self.con.execute("SELECT * FROM positions WHERE id=?", (row["id"],)).fetchone()
            if sym not in cache:
                cache[sym] = load_bars(self.con, sym)
            h1 = cache[sym]
            sleeve = C.base_sleeve(row["sleeve"])
            bs = C.DON_BACKSTOP if sleeve == "donchian" else C.PP_BACKSTOP
            lev = row["leverage"]
            hit = None
            last_h = row["last_checked_hour"]
            hrs = sorted(t for t in h1 if t > last_h)
            worst = row["worst_adv"] or 0.0
            for t in hrs:
                o, h, l, c = h1[t]
                # max-hold guard for panic_pump phantoms/positions is close-based; intrabar only backstop
                adv = C.adverse(row["side"], row["entry_px"], h, l)
                worst = min(worst, adv)
                # backstop (tighter than liquidation) is checked first, as in the backtest
                if C.backstop_hit(row["side"], row["entry_px"], h, l, bs):
                    hit = ("backstop", t)
                    break
                if lev > 1.0 and adv <= C.liq_threshold(lev):
                    hit = ("liquidation", t)
                    break
                last_h = t
            if hit is None:
                # live mark check between finalized hours
                if sym not in live:
                    live[sym] = ticker(sym)
                tq = live[sym]
                if tq:
                    bid, ask, _ = tq
                    mark_hi = mark_lo = (bid + ask) / 2
                    adv = C.adverse(row["side"], row["entry_px"], mark_hi, mark_lo)
                    if C.backstop_hit(row["side"], row["entry_px"], mark_hi, mark_lo, bs):
                        hit = ("backstop_live", None)
                    elif lev > 1.0 and adv <= C.liq_threshold(lev):
                        hit = ("liquidation_live", None)
            self.con.execute("UPDATE positions SET last_checked_hour=?, worst_adv=? WHERE id=?",
                             (hrs[-1] if (hrs and hit is None) else (hit[1] if hit and hit[1] is not None else last_h),
                              worst, row["id"]))
            if hit is None:
                continue
            reason, hour = hit
            if sym not in live:
                live[sym] = ticker(sym)
            tq = live[sym]
            bid, ask = (tq[0], tq[1]) if tq else (None, None)
            ts = now_ms()
            if reason.startswith("liquidation"):
                px = (bid if row["side"] == 1 else ask) if tq else row["entry_px"] * (1 + C.liq_threshold(lev) * row["side"])
            elif reason == "backstop":
                px = C.backstop_price(row["side"], row["entry_px"], bs)
            else:
                px = C.exit_fill(row["side"], bid, ask)
            if row["book"] == "phantom":
                self.con.execute("UPDATE positions SET status='closed', exit_ts=?, exit_px=?, exit_reason=? WHERE id=?",
                                 (ts, px, reason, row["id"]))
                exit_hour = (hour + C.H_MS) if hour is not None else ts - (ts % C.H_MS)
                pr = dict(row)
                pr["exit_reason"] = reason
                self.after_sleeve_exit(pr, hour if hour is not None else ts - (ts % C.H_MS))
            else:
                pnl = C.close_position(self.con, self.books[row["book"]], row, px, reason, ts, bid, ask,
                                       None, liquidated=reason.startswith("liquidation"))
                log.info("exit %s %s %s reason=%s px=%.6g pnl=%.2f", row["book"], sym,
                         "L" if row["side"] == 1 else "S", reason, px, pnl)
                C.log_event(self.con, "exit", f"{row['book']} {sym} {reason} pnl={pnl:.2f}")
        self.con.commit()

    # ---- funding
    def apply_funding(self):
        rows = self.con.execute("SELECT * FROM positions WHERE book!='phantom' AND status IN ('open','closed','liquidated')").fetchall()
        syms = sorted({r["sym"] for r in rows if r["status"] == "open"})
        for sym in syms:
            fr = fetch_funding(sym, 10)
            self.con.executemany("INSERT OR REPLACE INTO funding(sym, ts, rate) VALUES(?,?,?)",
                                 [(sym, t, r) for t, r in fr.items()])
        self.con.commit()
        now = now_ms()
        closed_syms = sorted({r["sym"] for r in self.con.execute(
            "SELECT sym FROM positions WHERE book!='phantom' AND status IN ('closed','liquidated') AND exit_ts>?",
            (now - 2 * C.D_MS,))})
        for sym in closed_syms:
            if sym in syms:
                continue
            fr = fetch_funding(sym, 10)
            self.con.executemany("INSERT OR REPLACE INTO funding(sym, ts, rate) VALUES(?,?,?)",
                                 [(sym, t, r) for t, r in fr.items()])
        for row in self.con.execute("""SELECT * FROM positions WHERE book!='phantom' AND (status='open' OR
                (status IN ('closed','liquidated') AND exit_ts>?))""", (now - 2 * C.D_MS,)).fetchall():
            done = C.meta_get(self.con, f"fund:{row['id']}", row["entry_ts"])
            upto = now if row["status"] == "open" else row["exit_ts"]
            for f in self.con.execute("SELECT ts, rate FROM funding WHERE sym=? AND ts>? AND ts<=? ORDER BY ts",
                                      (row["sym"], done, upto)).fetchall():
                if row["status"] == "open":
                    C.settle_funding(self.con, self.books[row["book"]], row, f["ts"], f["rate"])
                else:
                    # settled while held but published after the close: adjust cash and realized pnl
                    pay = row["side"] * f["rate"] * row["notional"]
                    bk = self.books[row["book"]]
                    bk.cash = bk.cash - pay
                    self.con.execute("UPDATE positions SET funding=COALESCE(funding,0)+?, pnl=pnl-? WHERE id=?",
                                     (pay, pay, row["id"]))
                C.meta_set(self.con, f"fund:{row['id']}", f["ts"])
        self.con.commit()

    # ---- equity snapshots (hourly)
    def snapshot(self):
        ts = now_ms()
        hour = ts - ts % C.H_MS
        have = {r[0] for r in self.con.execute("SELECT book FROM equity WHERE ts=?", (hour,))}
        if all(n in have for n in self.books):
            return
        quotes = {}
        for name, bk in self.books.items():
            if name in have:
                continue
            unreal = 0.0
            locked = 0.0
            for r in bk.open_rows():
                locked += r["margin"]
                if r["sym"] not in quotes:
                    quotes[r["sym"]] = ticker(r["sym"])
                t = quotes[r["sym"]]
                if t:
                    unreal += C.unrealized(r, t[0], t[1])
            self.con.execute("INSERT OR REPLACE INTO equity(ts, book, equity, cash, unreal) VALUES(?,?,?,?,?)",
                             (hour, name, bk.cash + locked + unreal, bk.cash, unreal))
        self.con.commit()


def main():
    con = C.connect(DB_PATH)
    eng = Engine(con)
    log.info("desk-perp-paper starting (PAPER ONLY, OKX public data) db=%s books=%s", DB_PATH, ",".join(eng.books))
    eng.warmup()
    last_refresh = 0.0
    while True:
        try:
            eng.refresh_recent()
            eng.apply_funding()
            eng.check_intrabar()
            eng.execute_due()
            eng.process_bars()
            eng.snapshot()
        except Exception as e:
            log.exception("loop error: %s", type(e).__name__)
        t = time.time()
        # wake shortly after each hour boundary so bar-close executions have low latency
        nxt_hour = (int(t) // 3600 + 1) * 3600 + 20
        time.sleep(max(5, min(POLL_S, nxt_hour - t)))


if __name__ == "__main__":
    main()
