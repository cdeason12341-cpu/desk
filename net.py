"""HTTP clients: DexScreener, RugCheck, Solana RPC, Jev. Errors are explicit; nothing is invented."""
from __future__ import annotations
import asyncio, json, time
import httpx


class RateLimited(Exception):
    pass


class SourceError(Exception):
    pass


class MinuteBucket:
    def __init__(self, per_min: int):
        self.per_min = per_min
        self.stamps: list[float] = []

    async def take(self):
        while True:
            now = time.time()
            self.stamps = [t for t in self.stamps if now - t < 60]
            if len(self.stamps) < self.per_min:
                self.stamps.append(now)
                return
            await asyncio.sleep(60 - (now - self.stamps[0]) + 0.05)


class Net:
    def __init__(self, settings, log=None):
        self.s = settings
        self.http = httpx.AsyncClient(timeout=20, headers={"User-Agent": "grokbot-desk/1"})
        self.dex_bucket = MinuteBucket(int(settings["scanner.max_dex_rpm"]))
        self.rpc_sem = asyncio.Semaphore(4)
        self.rpc_exit_sem = asyncio.Semaphore(2)   # DECISION 108: exit prices / sell balance never queue behind scanner RPC
        self.rug_sem = asyncio.Semaphore(2)
        self.log = log or (lambda *a, **k: None)
        self.dex_calls = 0
        self._rpc_cool = {}   # DECISION 173: url -> unix time when a 429 cooldown ends

    async def _send(self, coro, timeout, label):
        """Hard cap around every HTTP await. httpx timeouts can still stall on a wedged transport."""
        try:
            return await asyncio.wait_for(coro, timeout=timeout)
        except asyncio.TimeoutError:
            raise SourceError(f"{label} timeout {timeout}s") from None

    async def close(self):
        await self.http.aclose()

    # ---- DexScreener
    async def dex_tokens(self, mints: list[str]) -> list[dict]:
        out = []
        for i in range(0, len(mints), 30):
            chunk = mints[i:i + 30]
            await self.dex_bucket.take()
            self.dex_calls += 1
            r = await self._send(self.http.get("https://api.dexscreener.com/tokens/v1/solana/" + ",".join(chunk), timeout=20), 22, "dexscreener")
            if r.status_code == 429:
                raise RateLimited("dexscreener 429")
            if r.status_code != 200:
                raise SourceError(f"dexscreener {r.status_code}")
            d = r.json()
            if isinstance(d, list):
                out.extend(d)
        return out

    DEX_LATEST = {"profiles": "https://api.dexscreener.com/token-profiles/latest/v1",
                  "boosts": "https://api.dexscreener.com/token-boosts/latest/v1"}

    async def dex_latest(self, kind: str) -> list:
        """Newest DexScreener token profiles / boosts (all chains; the scanner keeps Solana). Shared dex bucket."""
        await self.dex_bucket.take()
        self.dex_calls += 1
        r = await self._send(self.http.get(self.DEX_LATEST[kind], timeout=20), 22, f"dexscreener {kind}")
        if r.status_code == 429:
            raise RateLimited("dexscreener 429")
        if r.status_code != 200:
            raise SourceError(f"dexscreener {kind} {r.status_code}")
        d = r.json()
        return d if isinstance(d, list) else []

    async def dex_search(self, q: str) -> list:
        """DexScreener name/symbol search (GTA hunt). Shared dex bucket. Returns pair objects, possibly mixed chains."""
        await self.dex_bucket.take()
        self.dex_calls += 1
        r = await self._send(self.http.get("https://api.dexscreener.com/latest/dex/search",
                                           params={"q": q}, timeout=20), 22, "dexscreener search")
        if r.status_code == 429:
            raise RateLimited("dexscreener 429")
        if r.status_code != 200:
            raise SourceError(f"dexscreener search {r.status_code}")
        d = r.json()
        if isinstance(d, list):
            return d
        if isinstance(d, dict):
            return d.get("pairs") or d.get("data") or []
        return []

    async def gecko_new_pools(self, page: int = 1) -> dict:
        """Recent Solana pools (GeckoTerminal public API). Used only as a WS-gap backstop."""
        r = await self._send(self.http.get(
            "https://api.geckoterminal.com/api/v2/networks/solana/new_pools",
            params={"page": page},
            headers={"Accept": "application/json"},
            timeout=20,
        ), 22, "gecko new_pools")
        if r.status_code == 429:
            raise RateLimited("gecko 429")
        if r.status_code != 200:
            raise SourceError(f"gecko new_pools {r.status_code}")
        d = r.json()
        return d if isinstance(d, dict) else {"data": []}

    # ---- RugCheck
    async def rug_report(self, mint):
        return await self._rug(f"https://api.rugcheck.xyz/v1/tokens/{mint}/report")

    async def rug_graph(self, mint):
        return await self._rug(f"https://api.rugcheck.xyz/v1/tokens/{mint}/insiders/graph")

    async def _rug(self, url):
        async with self.rug_sem:
            r = await self._send(self.http.get(url, timeout=20), 22, "rugcheck")
        if r.status_code == 429:
            raise RateLimited("rugcheck 429")
        if r.status_code != 200:
            raise SourceError(f"rugcheck {r.status_code}")
        return r.json()

    # ---- Solana RPC
    # DECISION 173: extra free public endpoints (no paid keys). Light reads fall back here on 429;
    # rpc_fast() races them for copy detection / getTransaction. Heavy getProgramAccounts stays on desk.rpc_url.
    FREE_RPC_URLS = ("https://solana-rpc.publicnode.com",)
    RPC_COOL_S = 30.0
    LIGHT_RPC = frozenset({
        "getTransaction", "getSignaturesForAddress", "getBalance", "getTokenAccountsByOwner",
        "getAccountInfo", "getMultipleAccounts", "getSlot", "getHealth", "getBlockTime",
        "getLatestBlockhash", "getTokenAccountBalance",
    })

    def rpc_pool(self) -> list:
        urls = []
        for u in (str(self.s["desk.rpc_url"] or ""),) + self.FREE_RPC_URLS:
            u = u.rstrip("/")
            if u.startswith("https://") and u not in urls:
                urls.append(u)
        return urls

    def rpc_cool(self, url):
        self._rpc_cool[url] = time.time() + self.RPC_COOL_S

    def rpc_warm(self) -> list:
        now = time.time()
        warm = [u for u in self.rpc_pool() if self._rpc_cool.get(u, 0) <= now]
        return warm or list(self.rpc_pool())

    async def _rpc_post(self, url, method, params, timeout):
        body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        r = await self._send(self.http.post(url, json=body, timeout=timeout), timeout + 2, f"rpc {method}")
        if r.status_code == 429:
            raise RateLimited(f"rpc 429 {method}")
        try:
            d = r.json()
        except Exception:
            raise SourceError(f"rpc {r.status_code} {method}")
        if "error" in d:
            e = d["error"]
            if isinstance(e, dict) and e.get("code") == 429:
                raise RateLimited(f"rpc 429 {method}")
            raise SourceError(f"rpc error {method}: {json.dumps(e)[:200]}")
        return d.get("result")

    async def _rpc_with_fallback(self, method, params, timeout, sem):
        primary = str(self.s["desk.rpc_url"] or "").rstrip("/")
        urls = [primary] if primary.startswith("https://") else []
        if method in self.LIGHT_RPC:
            urls += [u for u in self.rpc_warm() if u not in urls]
        if not urls:
            urls = self.rpc_pool()
        last = None
        async with sem:
            for url in urls:
                try:
                    return await self._rpc_post(url, method, params, timeout)
                except RateLimited as e:
                    self.rpc_cool(url)
                    last = e
                    continue
        if last:
            raise last
        raise SourceError(f"rpc {method} failed")

    async def rpc(self, method, params, timeout=30):
        return await self._rpc_with_fallback(method, params, timeout, self.rpc_sem)

    async def rpc_exit(self, method, params, timeout=30):
        """DECISION 108 (YEET 2026-11-30): same RPC, own 2-slot lane, so a position's exit price read or sell-time
        balance check never waits behind the scanner's 30-60 s getProgramAccounts calls on the shared 4-slot lane.
        DECISION 173: light exit reads also fail over to a free public endpoint on 429."""
        return await self._rpc_with_fallback(method, params, timeout, self.rpc_exit_sem)

    async def rpc_fast(self, method, params, timeout=8, skip_none=False):
        """DECISION 173: race warm free RPCs on their own lane (does not take the scanner semaphore).
        First successful result wins; if skip_none, a null result (tx not yet available) is ignored until
        one endpoint returns the tx or all have answered None."""
        urls = self.rpc_warm()[:3]
        if not urls:
            return await self.rpc(method, params, timeout)
        errors = []
        nones = 0

        async def one(url):
            try:
                return ("ok", await self._rpc_post(url, method, params, timeout), url)
            except RateLimited as e:
                self.rpc_cool(url)
                return ("err", e, url)
            except Exception as e:
                return ("err", e, url)

        tasks = [asyncio.ensure_future(one(u)) for u in urls]
        try:
            pending = set(tasks)
            while pending:
                done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                for d in done:
                    try:
                        kind, val, _url = d.result()
                    except Exception as e:
                        errors.append(e)
                        continue
                    if kind == "err":
                        errors.append(val)
                        continue
                    if val is not None or not skip_none:
                        for t in pending:
                            t.cancel()
                        return val
                    nones += 1
            if skip_none and (nones or errors):
                return None
            if errors:
                raise errors[-1]
            return None
        finally:
            for t in tasks:
                if not t.done():
                    t.cancel()

    # DECISION 74: two short retries on getProgramAccounts 429s before the caller declares no data.
    GPA_RETRY_DELAYS = (1.0, 3.0)

    async def token_accounts_for_mint(self, mint, program, timeout=60):
        filters = [{"memcmp": {"offset": 0, "bytes": mint}}]
        if program.startswith("Tokenkeg"):
            filters.insert(0, {"dataSize": 165})
        params = [program, {"encoding": "jsonParsed", "filters": filters}]
        last = None
        for i, delay in enumerate((0,) + self.GPA_RETRY_DELAYS):
            if delay:
                await asyncio.sleep(delay)
            try:
                return await self.rpc("getProgramAccounts", params, timeout=timeout)
            except RateLimited as e:
                last = e
                if i >= len(self.GPA_RETRY_DELAYS):
                    raise
        raise last

    # ---- Jev
    async def jev(self, key, state, questions, timeout):
        r = await self._send(self.http.post("https://api.typesafe.ai/v1/systemone",
                                 headers={"Authorization": f"Bearer {key}"},
                                 json={"model": "jev-latest", "state": state, "questions": questions}, timeout=timeout),
                             timeout + 2, "jev")
        if r.status_code == 429:
            raise RateLimited("jev 429")
        if r.status_code != 200:
            raise SourceError(f"jev http {r.status_code}")
        return r.json()
