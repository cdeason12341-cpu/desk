"""DECISION 202: desk-wide cap on concurrent getTransaction reads + 4 tries."""
import asyncio
import copy_a7nq as C


class Fake:
    """Just enough of CopyQ for handle(): count concurrent _get_tx calls."""
    def __init__(self):
        self.cur = self.peak = self.calls = 0
        self.errs = []

    async def _get_tx(self, sig, prio=None):
        self.cur += 1
        self.peak = max(self.peak, self.cur)
        self.calls += 1
        await asyncio.sleep(0.02)
        self.cur -= 1
        return None

    def _log(self, *a):
        pass

    class c:
        @staticmethod
        def error(*a):
            pass


def test_constants():
    assert C.TX_TRIES == 4
    assert C.TX_CONC == 6


def test_concurrent_reads_capped(monkeypatch):
    monkeypatch.setattr(C, "TX_GAP_S", 0.0)
    f = Fake()

    async def go():
        await asyncio.gather(*[C.CopyQ.handle(f, f"sig{i}", 1, 0.0, "ws") for i in range(60)])
    asyncio.run(go())
    assert f.peak <= C.TX_CONC
    assert f.peak == C.TX_CONC            # it does use the whole cap
    assert f.calls == 60 * C.TX_TRIES     # every handle tried exactly TX_TRIES times, then gave up


def test_sem_is_per_loop():
    async def one():
        return C._tx_sem()
    a = asyncio.run(one())
    b = asyncio.run(one())
    assert a is not b                     # a fresh event loop never reuses a semaphore bound to a dead one
