"""DECISION 204: copy engine getTransaction goes to Helius first, falls back to the public RPC; the key never reaches a log."""
import asyncio
import copy_a7nq as C

KEY = "TESTKEY-0123456789abcdef-secret"
SIG = "5" * 64


class Net:
    def __init__(self, helius):
        self.helius, self.urls, self.public = helius, [], 0

    async def rpc(self, *a, **k):
        raise AssertionError("plain rpc not expected")

    async def _rpc_post(self, url, method, params, timeout):
        self.urls.append(url)
        r = self.helius
        if isinstance(r, Exception):
            raise r
        return r

    async def rpc_fast(self, method, params, timeout=8, skip_none=False):
        self.public += 1
        return {"public": True}


class Fake:
    _helius_call = C.CopyQ._helius_call        # DECISION 205: _get_tx goes through the paced Helius call

    def __init__(self, net):
        self.c = type("Ctx", (), {"net": net})()
        self.logged = []

    def _log(self, *a):
        self.logged.append("\t".join(str(x) for x in a))


def run(net, key=KEY, monkeypatch=None):
    monkeypatch.setattr("secrets_store.get", lambda n, d=None: key if n == "HELIUS_API_KEY" else d)
    f = Fake(net)
    return asyncio.run(C.CopyQ._get_tx(f, SIG)), f


def test_helius_first_no_public_call(monkeypatch):
    net = Net({"slot": 1})
    t, f = run(net, monkeypatch=monkeypatch)
    assert t == {"slot": 1} and net.public == 0
    assert net.urls == [f"https://mainnet.helius-rpc.com/?api-key={KEY}"]


def test_helius_error_falls_back_to_public_and_log_has_no_key(monkeypatch):
    net = Net(RuntimeError(f"boom https://mainnet.helius-rpc.com/?api-key={KEY}"))
    t, f = run(net, monkeypatch=monkeypatch)
    assert t == {"public": True} and net.public == 1
    assert f.logged and all(KEY not in x and "api-key" not in x for x in f.logged)


def test_helius_null_is_not_visible_yet_no_fallback(monkeypatch):
    net = Net(None)
    t, f = run(net, monkeypatch=monkeypatch)
    assert t is None and net.public == 0


def test_no_key_uses_public_only(monkeypatch):
    net = Net({"slot": 1})
    t, f = run(net, key=None, monkeypatch=monkeypatch)
    assert t == {"public": True} and net.urls == []


def test_httpx_logger_not_chatty():
    import logging
    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING
