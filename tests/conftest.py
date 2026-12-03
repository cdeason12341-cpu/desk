import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import pytest


@pytest.fixture(autouse=True)
def _fresh_gmgn_gate():
    """DECISION 88: the GMGN gate is process-wide; every test starts with it open and empty."""
    import gmgn
    gmgn.GATE.reset()
    yield
    gmgn.GATE.reset()


@pytest.fixture(autouse=True)
def _jupiter_healthy_by_default(monkeypatch):
    """DECISION 155: the pre-buy round-trip check uses Jupiter's quote API. Tests never touch the network: a healthy 98% round trip
    by default; tests that exercise the check replace jupiter.quote themselves."""
    import jupiter
    SOL = "So11111111111111111111111111111111111111112"

    async def fake(input_mint, output_mint, amount, slippage_bps=2500):
        if input_mint == SOL:
            return {"ok": True, "out": int(amount) * 1000, "impact_pct": 0.1, "route": "Fake"}
        return {"ok": True, "out": int(int(amount) / 1000 * 0.98), "impact_pct": 0.1, "route": "Fake"}
    monkeypatch.setattr(jupiter, "quote", fake)
