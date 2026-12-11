"""DECISION 208: per-wallet copy ticket override (cpy.wallet_ticket_usd)."""
import json
import pytest
import config
import copy_a7nq as C

H9 = "H9VFxp21oNs3DGPrDiGUn9DMz9aZ2Ym6UzdZvcTdswGS"
ZZ = "7mZzd7cC4YEz4dsTMAmAsx5LuJ3giN4ywxytxN1b1t8o"
BASE = {"cpy.pct": 1.0, "cpy.min_usd": 25.0, "cpy.max_usd": 25.0, "cpy.trade_usd": 25.0}


def test_override_applies_to_that_wallet_only():
    s = dict(BASE, **{"cpy.wallet_ticket_usd": json.dumps({H9: 50})})
    assert C.clamp_usd(s, 500.0, H9) == 50.0
    assert C.clamp_usd(s, 5.0, H9) == 50.0            # flat, not 1% of his spend
    assert C.clamp_usd(s, 500.0, ZZ) == 25.0          # other wallet unchanged
    assert C.clamp_usd(s, 500.0) == 25.0              # no wallet given: old behaviour


def test_absent_or_empty_map_is_old_behaviour():
    for s in (dict(BASE), dict(BASE, **{"cpy.wallet_ticket_usd": "{}"}), dict(BASE, **{"cpy.wallet_ticket_usd": "garbage"}),
              dict(BASE, **{"cpy.wallet_ticket_usd": None})):
        assert C.clamp_usd(s, 500.0, H9) == 25.0
        assert C.clamp_usd(s, 500.0, ZZ) == 25.0
        assert C.wallet_ticket_map(s) == {}
    old = {"cpy.pct": 1.0, "cpy.min_usd": 3.0, "cpy.max_usd": 8.0, "cpy.trade_usd": 8.0}
    assert C.clamp_usd(old, 100.0, H9) == 3.0 and C.clamp_usd(old, 100000.0) == 8.0


def test_setting_parses_json_map_and_rejects_bad_input():
    spec = config.resolve("cpy.wallet_ticket_usd")
    assert spec.default == "{}"
    assert json.loads(config.parse_value(spec, json.dumps({H9: 50}))) == {H9: 50.0}
    assert json.loads(config.parse_value(spec, {H9: 50})) == {H9: 50.0}
    assert config.parse_value(spec, "none") == "{}"
    for bad in ("[1,2]", json.dumps({"short": 50}), json.dumps({H9: 0}), json.dumps({H9: "x"}), "not json"):
        with pytest.raises(config.SettingError):
            config.parse_value(spec, bad)


def test_hard_cap_allows_override_size_for_copy_only():
    from agents import gmgn_trader as G
    s = dict(BASE, **{"cpy.wallet_ticket_usd": json.dumps({H9: 50})})
    cap = G.f_trade_cap(s, "CPY")
    assert cap == 25.0
    assert max([cap] + list(C.wallet_ticket_map(s).values())) == 50.0
    assert C.wallet_ticket_map(dict(BASE)) == {}
