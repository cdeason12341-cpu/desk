"""DECISION 205: Helius pacing (token bucket + priority), noise filter, per-wallet share, Helius polling, usage monitor."""
import asyncio
import time
import copy_a7nq as C

KEY = "TESTKEY-d205-0123456789abcdef"
TOK = "Program TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA invoke [2]"


def _key(monkeypatch, key=KEY):
    monkeypatch.setattr("secrets_store.get", lambda n, d=None: key if n == "HELIUS_API_KEY" else d)


# ---------------------------------------------------------------- log hints
def test_log_hint_noise_buy_sell_unknown():
    noise = ["Program D3NnaYtp9moQU72wTFFrvSBbrBCDuUHugLrbY45gqT8e invoke [1]", "Program D3Nna consumed 1 of 2", "Program D3Nna success"]
    assert C.log_hint(noise) == "noise"                                   # BNnN's flood: no token program, cannot be a trade
    assert C.log_hint(noise + ["Log truncated"]) == "unknown"             # incomplete logs never count as noise
    assert C.log_hint([]) == "unknown" and C.log_hint(None) == "unknown"
    assert C.log_hint(["Program log: Instruction: Buy", TOK]) == "buy"
    assert C.log_hint(["Program log: Instruction: Sell", TOK]) == "sell"
    assert C.log_hint(["Program log: Instruction: Route", TOK]) == "unknown"
    t22 = "Program TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb invoke [2]"
    assert C.log_hint(["Program log: Instruction: Buy", t22]) == "buy"


class Q:
    """Enough of CopyQ for enqueue / handle / _wallet_share."""
    _wallet_share = C.CopyQ._wallet_share
    _helius_call = C.CopyQ._helius_call

    def __init__(self, w="BNnN2MqfWLvgThYBsv6v8JQaYZXYKYahC5YCy27Ct1cX"):
        self.w, self.seen, self.counts, self.q = w, {}, {"seen": 0}, None
        self._wb = [float(C.WALLET_BURST), time.monotonic()]
        self.logged, self.reads = [], []
        self.c = type("Ctx", (), {"error": staticmethod(lambda *a: None)})()

    def wallet(self):
        return self.w

    def _log(self, *a):
        self.logged.append("\t".join(map(str, a)))


def test_noise_is_counted_not_queued_and_poll_does_not_requeue():
    q = Q()
    C.LOOKUP["noise"].clear()

    async def go():
        q.q = asyncio.Queue()
        assert await C.CopyQ.enqueue(q, "s1", 1, "ws", "noise") is False
        assert await C.CopyQ.enqueue(q, "s1", 1, "poll", "unknown") is False   # already seen (as noise)
        assert await C.CopyQ.enqueue(q, "s2", 1, "ws", "buy") is True
        return q.q.qsize(), q.q.get_nowait()
    n, item = asyncio.run(go())
    assert n == 1 and item[0] == "s2" and item[-1] == "buy"
    assert C.LOOKUP["noise"]["BNnN2M"] == 1


def test_wallet_share_caps_and_drops_stale(monkeypatch):
    monkeypatch.setattr(C, "WALLET_BURST", 3)
    monkeypatch.setattr(C, "WALLET_RATE", 0.01)
    monkeypatch.setattr(C, "STALE_S", 0.05)
    q = Q()
    q._wb = [3.0, time.monotonic()]
    C.LOOKUP["stale"].clear()

    async def go():
        now = time.time()
        return [await q._wallet_share(now) for _ in range(5)]
    got = asyncio.run(go())
    assert got[:3] == [True, True, True] and got[3:] == [False, False]
    assert C.LOOKUP["stale"]["BNnN2M"] == 2


def test_buy_hint_skips_wallet_share(monkeypatch):
    q = Q()
    q._wb = [0.0, time.monotonic() + 999]           # share exhausted
    seen = []

    async def get_tx(sig, prio=None):
        seen.append(prio)
        return None
    q._get_tx = get_tx
    monkeypatch.setattr(C, "TX_TRIES", 1)
    asyncio.run(C.CopyQ.handle(q, "sB", 1, time.time() - 999, "ws", "buy"))
    assert seen == [C.P_BUY]


# ---------------------------------------------------------------- the gate
def test_gate_rate_and_priority_order():
    async def go():
        g = C.HeliusGate(rate=20.0, burst=1)
        order = []

        async def one(p, tag):
            ok = await g.acquire(p, 5.0)
            order.append((tag, ok))
        assert await g.acquire(1, 1.0)                    # burst used
        ts = [asyncio.ensure_future(one(2, "sell")), asyncio.ensure_future(one(1, "other")), asyncio.ensure_future(one(0, "buy"))]
        t0 = time.monotonic()
        await asyncio.gather(*ts)
        return order, time.monotonic() - t0
    order, dt = asyncio.run(go())
    assert [o[0] for o in order] == ["buy", "other", "sell"] and all(o[1] for o in order)
    assert dt >= 0.12                                      # 3 tokens at 20/s


def test_gate_timeout_returns_false_and_penalize_pauses():
    async def go():
        g = C.HeliusGate(rate=10.0, burst=1)
        assert await g.acquire(0, 0.1)
        g.penalize(1.0)
        return await g.acquire(0, 0.2)
    assert asyncio.run(go()) is False


def test_gate_never_exceeds_rate():
    async def go():
        g = C.HeliusGate(rate=50.0, burst=5)
        t0 = time.monotonic()
        oks = await asyncio.gather(*[g.acquire(1, 5.0) for _ in range(30)])
        return sum(oks), time.monotonic() - t0
    n, dt = asyncio.run(go())
    assert n == 30 and dt >= (30 - 5) / 50.0 * 0.9


# ---------------------------------------------------------------- helius calls + usage
class Net:
    def __init__(self, res):
        self.res, self.urls = res, []

    async def _rpc_post(self, url, method, params, timeout):
        self.urls.append((url, method))
        if isinstance(self.res, Exception):
            raise self.res
        return self.res


def test_helius_poll_paced_counted_and_fallback(monkeypatch):
    _key(monkeypatch)
    monkeypatch.setattr(C, "USAGE", C.HeliusUsage())
    q = Q()
    q.c.net = Net([{"signature": "a"}])
    assert asyncio.run(C.CopyQ._helius_poll(q)) == [{"signature": "a"}]
    assert q.c.net.urls[0][1] == "getSignaturesForAddress"
    RL = type("RateLimited", (Exception,), {})
    q.c.net = Net(RL("rpc 429 https://mainnet.helius-rpc.com/?api-key=" + KEY))
    assert asyncio.run(C.CopyQ._helius_poll(q)) is None      # caller then polls the public RPC
    h = C.USAGE.hours[C.USAGE.hkey()]
    assert h["getSignaturesForAddress"] == 2 and h["429"] == 1 and h["fallback"] == 1
    assert all(KEY not in x and "api-key" not in x for x in q.logged)


def test_no_key_no_helius_poll(monkeypatch):
    _key(monkeypatch, None)
    q = Q()
    q.c.net = Net([{"signature": "a"}])
    assert asyncio.run(C.CopyQ._helius_poll(q)) is None and q.c.net.urls == []


def test_usage_projection_report_and_meta_roundtrip():
    u = C.HeliusUsage()
    now = time.time()
    u.since = now - 2 * 3600
    for i in range(100):
        u.note("getTransaction", now - 1800)
        u.note("getSignaturesForAddress", now - 1800)
    u.note("429", now)
    assert u.last24(now) == 200
    assert abs(u.projected_month_credits(now) - 200 / 2 * 720) < 1
    v = C.HeliusUsage()
    v.load(u.to_meta())
    assert v.last24(now) == 200 and v.since == u.since


def test_monitor_alerts_once_when_projection_high(monkeypatch):
    sent = []

    class N:
        async def push(self, text, buttons=None, kind="info", mint=None):
            sent.append((text, kind))

    class DB:
        m = {}

        def meta(self, k, d=None):
            return self.m.get(k, d)

        def set_meta(self, k, v):
            self.m[k] = v
    u = C.HeliusUsage()
    u.since = time.time() - 2 * 3600
    for _ in range(3000):                                   # 1500/h -> ~1.08M a month
        u.note("getTransaction")
    monkeypatch.setattr(C, "USAGE", u)
    q = Q()
    q.c = type("Ctx", (), {"notifier": N(), "db": DB(), "error": staticmethod(lambda *a: None)})()
    real_sleep = asyncio.sleep

    async def fast(s):
        await real_sleep(0)
    monkeypatch.setattr(C.asyncio, "sleep", fast)

    async def go():
        t = asyncio.ensure_future(C.CopyQ.helius_monitor(q))
        for _ in range(50):
            await real_sleep(0)
        t.cancel()
    asyncio.run(go())
    assert len(sent) == 1 and sent[0][0].startswith("Desk · Helius credits") and sent[0][1] == "info"
    assert KEY not in sent[0][0] and "api-key" not in sent[0][0]
    assert "helius_usage" in q.c.db.m


def test_report_line_has_no_key(monkeypatch):
    _key(monkeypatch)
    q = Q()
    line = C.CopyQ.helius_report(q)
    assert line.startswith("helius usage") and KEY not in line and "api-key" not in line


def test_loggers_quiet():
    import logging
    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING
    assert logging.getLogger("httpcore").getEffectiveLevel() >= logging.WARNING
