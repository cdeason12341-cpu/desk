"""DECISION 134 (owner t726u 2026-12-02 "Make the changes and put the new feed live"): 1-minute candles built from the
on-chain pool accounts pushed over the RPC websocket, so Wide Dip / Hot Dip see the bar that just closed ~1.5 s after the
minute instead of waiting 8-80 s for GeckoTerminal.

One shared builder for both engines. Each engine's tick hands it its near-window coins (want()); the builder resolves the
pool spec once (cached, also used by the buy path's price reads), subscribes (accountSubscribe, confirmed) to the pool
account(s) plus the quote vault, seeds them with one getMultipleAccounts, and on every push records the pool price into the
current minute's bar: open = first price, high/low, close = last price, n = pushes, vol = sum of |change| of the quote vault
in USD. At minute+CLOSE_AFTER_S it finalizes the minute for every pool and calls the engines' listeners.

Volume (vol) is NOT Gecko volume: several swaps in one slot net out in the vault balance, so it undercounts by a per-pool
factor (0.25-0.94 measured in T725). calibrate() pairs finished ws bars with Gecko's bars for the same minute; rho() is the
median ws/Gecko ratio, only when >= CAL_MIN pairs agree within CAL_SPREAD (80th/20th percentile). The engines never buy on
raw ws volume (strat_f.StratF.on_ws_close).

Liveness: slotSubscribe on the same socket (~2.5 pushes/s), so a quiet pool never looks like a dead connection.
Health: usable(mint, bar_ts) refuses (-> the Gecko path decides as before) when the socket is down, nothing arrived for
STALE_S, the pool has no spec, or the pool was not subscribed for the whole minute. Read-only: no signing, no GMGN calls.
Public RPC limits: one connection, at most MAX_POOLS pools (<= 3 accounts each), resolves spaced, reconnect backoff."""
from __future__ import annotations
import asyncio, json, math, time
import poolprice as pp
from ctx import iso, make_logger

MAX_POOLS = 24                # x <= 3 accounts: well inside the public RPC's subscription limits
STALE_S = 10.0                # no push on the connection for this long = stale -> Gecko path only
CLOSE_AFTER_S = 1.2           # a minute is finalized this long after it ends (push arrival lag ~0.3-1 s)
SHIFT_S = 0.3                 # a push arriving at t belongs to the minute of t - SHIFT_S
KEEP_BARS_S = 40 * 60
CAL_MIN = 4                   # calibrated after this many ws/Gecko bar pairs...
CAL_SPREAD = 2.0              # ...whose 80th/20th percentile ratio is within this
CAL_KEEP = 20
CAL_MIN_AGE_S = 90.0          # a Gecko bar is used for calibration only once it is this old (Gecko indexes late)
DROP_AFTER_S = 180.0          # a pool nobody wanted for this long is unsubscribed
RESOLVE_PER_PASS = 4
RESOLVE_RETRY_S = 300.0
BACKOFF_MAX_S = 30.0
PRICE_MAX_AGE_S = 2.0


def quote_vault(spec) -> str | None:
    if not spec or spec.get("kind") == "pump_curve":
        return None
    return spec.get("vault_b") if spec.get("a_is_mint") else spec.get("vault_a")


def quote_decimals(spec) -> int:
    d = spec.get("dec_b") if spec.get("a_is_mint") else spec.get("dec_a")
    return int(d) if d is not None else 9


def to_usd(spec, p, sol_usd):
    if spec["quote"] == pp.WSOL:
        return p * sol_usd if sol_usd else None
    return p if spec["quote"] in pp.USD_MINTS else None


class WsBars:
    def __init__(self, ctx, clock=time.time, connect=None, log_files=True):
        self.c = ctx
        self.clock = clock
        self._connect = connect                  # tests inject a fake websocket factory
        self.log = make_logger("ws_bars", log_files)
        self.wants: dict = {}                    # engine key -> {mint: (pair, ts)}
        self.specs: dict = {}                    # mint -> spec | {"bad": why, "ts": t}
        self.data: dict = {}                     # account -> raw bytes (latest)
        self.acc_mints: dict = {}                # account -> set(mints)
        self.subs: dict = {}                     # account -> subscription id
        self.since: dict = {}                    # mint -> time its accounts were all subscribed + seeded
        self.bars: dict = {}                     # mint -> {minute: [o, h, l, c, vol_usd, n]}
        self.last_px: dict = {}                  # mint -> (usd, t)
        self.qv_amt: dict = {}                   # mint -> last quote vault raw amount
        self.cal: dict = {}                      # mint -> [(bar_ts, ws_vol, gecko_vol)]
        self.listeners: list = []
        self.state = "idle"
        self.last_msg = 0.0
        self.connected_at = 0.0
        self.stats = {"notes": 0, "connects": 0, "errors": 0, "bars": 0, "bars_traded": 0, "resolved": 0,
                      "resolve_fail": 0, "unusable": {}, "closes": 0}
        self.last_close = {"minute": None, "pools": 0, "traded": 0}
        self._resub = asyncio.Event()

    # ---- settings
    def mode(self, key="f") -> str:
        try:
            return str(self.c.s[f"{key}.ws_detect"] or "off")
        except KeyError:
            return "off"

    def on(self) -> bool:
        return any(self.mode(k) in ("live", "shadow") for k in ("f", "hd"))

    def _log(self, *parts):
        self.log.info("\t".join([iso()] + [str(p) for p in parts]))

    # ---- engines
    def add_listener(self, fn):
        self.listeners.append(fn)

    def want(self, key, coins):
        """coins: [(mint, pair dict or None)] in priority order (the engine's near-window coins)."""
        now = self.clock()
        cur = self.wants.setdefault(key, {})
        for m, pair in coins:
            cur[m] = (pair, now)
        for m in [m for m, (_p, t) in cur.items() if now - t > DROP_AFTER_S]:
            cur.pop(m, None)
        self._resub.set()

    def wanted(self) -> list:
        """Union of the engines' wants, newest first, capped at MAX_POOLS."""
        best: dict = {}
        for d in self.wants.values():
            for m, (pair, t) in d.items():
                if m not in best or t > best[m][1]:
                    best[m] = (pair, t)
        return [m for m, _ in sorted(best.items(), key=lambda kv: -kv[1][1])][:MAX_POOLS]

    def _pair(self, m):
        for d in self.wants.values():
            if m in d and d[m][0]:
                return d[m][0]
        return None

    # ---- reads used by the engines and the buy path
    def spec(self, mint):
        sp = self.specs.get(mint)
        return sp if sp and "bad" not in sp else None

    def price(self, mint, max_age=PRICE_MAX_AGE_S):
        """Latest pushed pool price in USD, or None. A quiet pool's last price is still the price (nothing traded), so
        freshness is the connection's: something arrived on the socket in the last max_age s (or this pool pushed)."""
        lp = self.last_px.get(mint)
        now = self.clock()
        if not lp or self.state != "live" or mint not in self.since:
            return None
        if now - self.last_msg > max_age and now - lp[1] > max_age:
            return None
        return lp[0]

    def healthy(self, now=None) -> bool:
        now = self.clock() if now is None else now
        return self.state == "live" and now - self.last_msg <= STALE_S

    def usable(self, mint, bar_ts) -> tuple[bool, str]:
        """May the engines decide bar_ts (minute start) for mint from ws bars? (False, why) = use the Gecko path."""
        now = self.clock()
        if self.state != "live":
            return False, f"ws {self.state}"
        if now - self.last_msg > STALE_S:
            return False, f"ws stale {now - self.last_msg:.0f}s"
        sp = self.specs.get(mint)
        if not sp:
            return False, "no pool spec yet"
        if "bad" in sp:
            return False, f"pool spec: {sp['bad'][:40]}"
        t0 = self.since.get(mint)
        if t0 is None:
            return False, "not subscribed"
        if t0 > bar_ts:
            return False, "subscribed mid-bar"
        return True, ""

    def bar(self, mint, bar_ts):
        """Finished ws bar [ts, o, h, l, c, vol, n] for the minute starting bar_ts, or None (not covered)."""
        t0 = self.since.get(mint)
        if t0 is None or t0 > bar_ts:
            return None
        b = (self.bars.get(mint) or {}).get(bar_ts)
        return [bar_ts] + list(b) if b else None

    def calibrate(self, mint, gecko_bars, fetched_at):
        """Pair finished ws bars with Gecko's (old enough that Gecko has indexed every trade)."""
        got = self.cal.setdefault(mint, [])
        seen = {x[0] for x in got}
        for g in gecko_bars or []:
            ts = g[0]
            if ts in seen or ts + 60 > fetched_at - CAL_MIN_AGE_S:
                continue
            w = self.bar(mint, ts)
            if not w or w[6] <= 0 or w[5] <= 0 or g[5] <= 0:
                continue
            got.append((ts, w[5], g[5]))
            seen.add(ts)
        got.sort()
        del got[:-CAL_KEEP]

    def rho(self, mint):
        """(median ws/Gecko volume ratio, pairs) when calibrated, else None."""
        r = sorted(w / g for _t, w, g in self.cal.get(mint) or [] if g > 0 and w > 0)
        if len(r) < CAL_MIN:
            return None
        lo, hi = r[int(0.2 * (len(r) - 1))], r[int(math.ceil(0.8 * (len(r) - 1)))]
        if lo <= 0 or hi / lo > CAL_SPREAD:
            return None
        return r[len(r) // 2], len(r)

    def cal_note(self, mint) -> str:
        n = len(self.cal.get(mint) or [])
        r = self.rho(mint)
        return f"rho={r[0]:.2f}/{r[1]}" if r else f"uncalibrated({n})"

    # ---- pushes
    def _sol(self):
        g = getattr(self.c, "gmgn", None)
        s = getattr(g, "_sol", None) if g is not None else None
        return s[1] if s else None

    def _accounts(self, spec) -> list:
        accs = list(spec["accounts"])
        q = quote_vault(spec)
        if q and q not in accs:
            accs.append(q)
        return accs

    def on_update(self, acc, raw, t=None):
        """One pushed (or seeded) account value: recompute every pool that uses it."""
        t = self.clock() if t is None else t
        self.data[acc] = raw
        for m in list(self.acc_mints.get(acc) or ()):
            self._tick(m, acc, t)

    def _tick(self, m, acc, t, seed=False):
        sp = self.spec(m)
        if not sp:
            return
        got = [self.data.get(k) for k in sp["accounts"]]
        if any(g is None for g in got):
            return
        try:
            usd = to_usd(sp, pp.price_in_quote(sp, got), self._sol())
        except Exception:
            return
        if not usd or usd <= 0:
            return
        vol = 0.0
        q = quote_vault(sp)
        if q and acc == q:
            amt = pp.token_amount(self.data.get(q))
            prev = self.qv_amt.get(m)
            if amt is not None:
                if prev is not None and not seed:
                    d = abs(amt - prev) / 10 ** quote_decimals(sp)
                    vol = d * (self._sol() or 0) if sp["quote"] == pp.WSOL else d
                self.qv_amt[m] = amt
        elif q and m not in self.qv_amt:
            amt = pp.token_amount(self.data.get(q))
            if amt is not None:
                self.qv_amt[m] = amt
        prev_px = self.last_px.get(m)
        self.last_px[m] = (usd, t)
        if seed:
            return
        if prev_px and abs(usd / prev_px[0] - 1) < 1e-12 and vol == 0:
            return                                     # pool account rewritten, nothing traded
        minute = int((t - SHIFT_S) // 60 * 60)
        bars = self.bars.setdefault(m, {})
        b = bars.get(minute)
        if b is None:
            bars[minute] = [usd, usd, usd, usd, vol, 1]
        else:
            b[1] = max(b[1], usd); b[2] = min(b[2], usd); b[3] = usd; b[4] += vol; b[5] += 1

    # ---- minute close
    def close_minute(self, minute):
        """Finalize the minute starting at `minute` for every subscribed pool; a pool with no push gets a flat bar at the
        last price (volume 0). Returns [(mint, bar)]."""
        out = []
        traded = 0
        for m, t0 in list(self.since.items()):
            if t0 is None or t0 > minute:
                continue
            bars = self.bars.setdefault(m, {})
            b = bars.get(minute)
            if b is None:
                lp = self.last_px.get(m)
                prev = bars.get(minute - 60)
                px = prev[3] if prev else (lp[0] if lp else None)
                if px is None:
                    continue
                b = bars[minute] = [px, px, px, px, 0.0, 0]
            else:
                traded += 1
            out.append((m, [minute] + list(b)))
            for k in [k for k in bars if k < minute - KEEP_BARS_S]:
                bars.pop(k, None)
        self.stats["bars"] += len(out); self.stats["bars_traded"] += traded; self.stats["closes"] += 1
        self.last_close = {"minute": minute, "pools": len(out), "traded": traded}
        return out

    async def _close_loop(self):
        while True:
            now = self.clock()
            minute = int(now // 60 * 60) - 60
            due = minute + 60 + CLOSE_AFTER_S
            if now < due:
                await asyncio.sleep(due - now)
            if self.healthy():
                done = self.close_minute(minute)
                for m, b in done:
                    for fn in self.listeners:
                        try:
                            asyncio.ensure_future(fn(m, minute, b))
                        except Exception as e:
                            self.c.error("ws_bars", "listener", str(e)[:200])
            self.c.hb("ws_bars", self.note())
            nxt = minute + 120 + CLOSE_AFTER_S
            await asyncio.sleep(max(0.5, nxt - self.clock()))

    def note(self) -> str:
        now = self.clock()
        n_cal = sum(1 for m in self.since if self.rho(m))
        un = self.stats["unusable"]
        lc = self.last_close
        return (f"ws_bars {self.state} modes=f:{self.mode('f')}/hd:{self.mode('hd')} pools={len(self.since)}/{len(self.wanted())} "
                f"subs={len(self.subs)} last_msg={now - self.last_msg:.0f}s ago notes={self.stats['notes']} slots={self.stats.get('slots', 0)} "
                f"bars={self.stats['bars']} traded={self.stats['bars_traded']} last_min={lc['pools']}p/{lc['traded']}t "
                f"calibrated={n_cal} connects={self.stats['connects']} errors={self.stats['errors']} "
                f"resolve_fail={self.stats['resolve_fail']}"
                + (" fallback=" + ",".join(f"{k}:{v}" for k, v in sorted(un.items())[:4]) if un else ""))

    def health(self) -> dict:
        now = self.clock()
        return {"state": self.state, "pools": len(self.since), "wanted": len(self.wanted()), "subs": len(self.subs),
                "lastMsgAgoS": round(now - self.last_msg, 1) if self.last_msg else None, **{k: v for k, v in self.stats.items()},
                "calibrated": sum(1 for m in self.since if self.rho(m)), "lastClose": self.last_close}

    def unusable(self, why):
        k = why.split(" ")[0] + (" " + why.split(" ")[1] if why.startswith(("ws ", "no ", "pool ")) and len(why.split(" ")) > 1 else "")
        self.stats["unusable"][k] = self.stats["unusable"].get(k, 0) + 1

    # ---- pool specs (one RPC resolve per pool, cached)
    async def resolve(self, mint, pair=None):
        sp = self.specs.get(mint)
        if sp and ("bad" not in sp or self.clock() - sp["ts"] < RESOLVE_RETRY_S):
            return self.spec(mint)
        import fields
        net = self.c.net
        addr = fields.get(pair, "pairAddress") if pair else None
        if pair and (fields.get(pair, "dexId") or "") == "pumpfun":
            self.specs[mint] = {"bad": "pump curve", "ts": self.clock()}
            return None
        if not addr:
            co = self.c.db.one("SELECT pool FROM coins WHERE mint=?", (mint,)) or {}
            addr = co.get("pool")
        if not addr:
            self.specs[mint] = {"bad": "no pool", "ts": self.clock()}
            return None
        try:
            acc = (await net.rpc("getAccountInfo", [addr, {"encoding": "base64", "commitment": "confirmed"}], timeout=6) or {}).get("value")
            if not acc:
                raise pp.Unsupported("pool account missing")
            spec = pp.describe(addr, acc["owner"], pp.b64(acc), mint)
            if spec["kind"] == "pump_curve":
                raise pp.Unsupported("pump curve")
            need = pp.needs_decimals(spec)
            if need:
                ms = (await net.rpc("getMultipleAccounts", [need, {"encoding": "base64"}], timeout=6) or {}).get("value") or []
                for m_, a in zip(need, ms):
                    spec["dec_a" if m_ == spec.get("mint_a") else "dec_b"] = pp.mint_decimals(pp.b64(a) if a else None)
            if spec.get("dec_a") is None or spec.get("dec_b") is None:
                raise pp.Unsupported("decimals unknown")
            self.specs[mint] = spec
            self.stats["resolved"] += 1
            return spec
        except Exception as e:
            self.specs[mint] = {"bad": f"{type(e).__name__} {str(e)[:60]}", "ts": self.clock()}
            self.stats["resolve_fail"] += 1
            return None

    async def _seed(self, mint, accs):
        try:
            vals = (await self.c.net.rpc("getMultipleAccounts", [accs, {"encoding": "base64", "commitment": "confirmed"}], timeout=6) or {}).get("value") or []
        except Exception as e:
            self._log("seed", mint, f"{type(e).__name__} {str(e)[:60]}")
            return False
        if len(vals) != len(accs):
            return False
        t = self.clock()
        for k, v in zip(accs, vals):
            if v:
                self.data[k] = pp.b64(v)
        for k in accs:
            self._tick(mint, k, t, seed=True)
        self.since[mint] = t
        return True

    # ---- the connection
    async def loop(self):
        await asyncio.gather(self._conn_loop(), self._close_loop())

    async def _conn_loop(self):
        backoff = 0.0
        while True:
            if not self.on() or not self.wanted():
                self.state = "off" if not self.on() else "idle"
                self._reset()
                await asyncio.sleep(2)
                continue
            try:
                await self._session()
                backoff = 0.0
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.stats["errors"] += 1
                backoff = min(BACKOFF_MAX_S, max(1.0, backoff * 2))
                self.state = f"error ({type(e).__name__})"
                self._log("ws", "error", f"{type(e).__name__} {str(e)[:120]}", f"retry {backoff:.0f}s")
                self._reset()
                await asyncio.sleep(backoff)

    def _reset(self):
        self.subs.clear(); self.since.clear(); self.acc_mints.clear(); self.qv_amt.clear()

    async def _open(self):
        if self._connect is not None:
            return await self._connect()
        import websockets
        url = str(self.c.s["desk.rpc_url"]).replace("https://", "wss://").replace("http://", "ws://")
        return await websockets.connect(url, open_timeout=10, ping_interval=20, ping_timeout=20, max_size=2 ** 22)

    async def _session(self):
        ws = await self._open()
        try:
            self.stats["connects"] += 1
            self.connected_at = self.last_msg = self.clock()
            self.state = "live"
            self._log("ws", "connected")
            nid = [0]
            pend: dict = {}                    # request id -> ("sub", acc) | ("unsub", acc)
            by_sub: dict = {}                  # subscription id -> acc
            waiting: dict = {}                 # mint -> set(accounts not yet confirmed)

            async def sync():
                want = self.wanted()
                todo = [m for m in want if m not in self.specs or ("bad" in self.specs[m] and self.clock() - self.specs[m]["ts"] >= RESOLVE_RETRY_S)]
                for m in todo[:RESOLVE_PER_PASS]:
                    await self.resolve(m, self._pair(m))
                need: dict = {}
                for m in want:
                    sp = self.spec(m)
                    if sp:
                        for a in self._accounts(sp):
                            need.setdefault(a, set()).add(m)
                for a in [a for a in self.subs if a not in need]:
                    nid[0] += 1; pend[nid[0]] = ("unsub", a)
                    await ws.send(json.dumps({"jsonrpc": "2.0", "id": nid[0], "method": "accountUnsubscribe", "params": [self.subs.pop(a)]}))
                    self.data.pop(a, None)
                for m in [m for m in list(self.since) if m not in want]:
                    self.since.pop(m, None); self.qv_amt.pop(m, None)
                self.acc_mints = need
                for m in want:
                    sp = self.spec(m)
                    if not sp or m in self.since or m in waiting:
                        continue
                    accs = self._accounts(sp)
                    miss = {a for a in accs if a not in self.subs}
                    for a in miss:
                        if any(v == ("sub", a) for v in pend.values()):
                            continue
                        nid[0] += 1; pend[nid[0]] = ("sub", a)
                        await ws.send(json.dumps({"jsonrpc": "2.0", "id": nid[0], "method": "accountSubscribe",
                                                  "params": [a, {"encoding": "base64", "commitment": "confirmed"}]}))
                    waiting[m] = miss
                    if not miss:
                        await finish(m)

            async def finish(m):
                waiting.pop(m, None)
                sp = self.spec(m)
                if sp and await self._seed(m, self._accounts(sp)):
                    self._log("ws", "pool live", m, sp["kind"], f"accounts={len(self._accounts(sp))}")

            nid[0] += 1; pend[nid[0]] = ("slot", None)          # liveness: the slot ticks ~2.5/s even when every pool is quiet
            await ws.send(json.dumps({"jsonrpc": "2.0", "id": nid[0], "method": "slotSubscribe"}))
            await sync()
            self._resub.clear()
            nxt_sync = self.clock() + 5
            while True:
                if not self.on():
                    return
                try:
                    raw = await asyncio.wait_for(ws.recv(), 0.5)
                except asyncio.TimeoutError:
                    raw = None
                if raw is not None:
                    self.last_msg = self.clock()
                    msg = json.loads(raw)
                    if "id" in msg and msg["id"] in pend:
                        what, a = pend.pop(msg["id"])
                        if what == "slot":
                            if "result" not in msg:
                                raise RuntimeError(f"slotSubscribe refused {str(msg.get('error'))[:80]}")
                            self.stats["slot_sub"] = msg["result"]
                        elif what == "sub":
                            if "result" not in msg:
                                raise RuntimeError(f"subscribe refused {str(msg.get('error'))[:80]}")
                            self.subs[a] = msg["result"]; by_sub[msg["result"]] = a
                            for m in [m for m, miss in waiting.items() if a in miss]:
                                waiting[m].discard(a)
                                if not waiting[m]:
                                    await finish(m)
                    elif msg.get("method") == "slotNotification":
                        self.stats["slots"] = self.stats.get("slots", 0) + 1
                    elif msg.get("method") == "accountNotification":
                        prm = msg.get("params") or {}
                        a = by_sub.get(prm.get("subscription"))
                        val = (prm.get("result") or {}).get("value")
                        if a and val and a in self.subs:
                            self.stats["notes"] += 1
                            self.on_update(a, pp.b64(val), self.last_msg)
                if self._resub.is_set() or self.clock() >= nxt_sync:
                    self._resub.clear()
                    nxt_sync = self.clock() + 5
                    await sync()
        finally:
            self.state = "reconnecting"
            self._reset()
            try:
                await ws.close()
            except Exception:
                pass


async def pool_usd(ctx, mint, pair=None, sol_usd=None, lane="exit") -> tuple[float | None, str]:
    """DECISION 134 buy-path price read: the ws price when fresh (no network), else one getMultipleAccounts on the cached
    pool spec (the exit lane, so it never queues behind the scanner's slow calls), else (None, why) and the caller falls
    back to fastprice.read_pool_usd."""
    wb = getattr(ctx, "wsbars", None)
    if wb is not None:
        p = wb.price(mint)
        if p:
            return p, "ws"
        sp = wb.spec(mint)
        if sp is None and pair is not None:
            sp = await wb.resolve(mint, pair)
        if sp is not None and sol_usd:
            net = ctx.net
            call = getattr(net, "rpc_exit", None) if lane == "exit" else None
            call = call or net.rpc
            try:
                vals = (await call("getMultipleAccounts", [sp["accounts"], {"encoding": "base64", "commitment": "confirmed"}], timeout=4) or {}).get("value") or []
                if len(vals) == len(sp["accounts"]):
                    usd = to_usd(sp, pp.price_in_quote(sp, [pp.b64(v) for v in vals]), sol_usd)
                    if usd:
                        return float(usd), "rpc:cached-spec"
            except Exception as e:
                return None, f"rpc {type(e).__name__}"
    return None, "no cached spec"
