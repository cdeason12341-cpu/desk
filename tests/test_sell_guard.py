"""DECISION 145: detect-lag cap and sell-retry / 429 robustness (paper / dry-run, no network)."""
import sell_guard as sg


# ---- (1) detect lag cap ----------------------------------------------------

def test_detect_lag_at_limit_is_allowed():
    assert sg.detect_lag_blocked(15.0, 15) is None
    assert sg.detect_lag_blocked(0, 15) is None
    assert sg.detect_lag_blocked(14.999, 15) is None


def test_detect_lag_over_limit_is_refused():
    why = sg.detect_lag_blocked(15.001, 15)
    assert why and "15s" in why and "15" in why
    why = sg.detect_lag_blocked(72, 15)
    assert why and "72s" in why


def test_detect_lag_limit_zero_or_missing_is_off():
    assert sg.detect_lag_blocked(72, 0) is None
    assert sg.detect_lag_blocked(72, None) is None
    assert sg.detect_lag_blocked(None, 15) is None


def test_detect_lag_s_grows_between_detect_and_now():
    # lagS=10 at detect; 6s later we are about to submit: 16s over a 15s cap
    now = 1_800_000_000.0
    info = {"lagS": 10.0, "t": {"detect": now - 6}}
    lag = sg.detect_lag_s(info, now)
    assert abs(lag - 16.0) < 1e-9
    assert sg.detect_lag_blocked(lag, 15)


def test_detect_lag_from_bar_ts():
    now = 1_800_000_100.0
    # bar opened at now-100, closed at now-40, lag = 40s
    info = {"barTs": now - 100}
    assert abs(sg.detect_lag_s(info, now) - 40.0) < 1e-9


def test_detect_lag_unknown_info_is_none():
    assert sg.detect_lag_s({}) is None
    assert sg.detect_lag_s(None) is None


def test_buffettcoin_72s_would_be_refused_santa_claudia_would_not():
    # T810 live fills: BuffettCoin detect lag 72s; modern-path Santa Claudia / Marscoin ~1.5–1.8s
    assert sg.detect_lag_blocked(72.0, 15)
    assert sg.detect_lag_blocked(1.7, 15) is None
    assert sg.detect_lag_blocked(1.5, 15) is None
    assert sg.detect_lag_blocked(8.5, 15) is None   # first BuffettCoin print, under the cap


def test_lag_skip_alert_uses_engine_prefix():
    why = sg.detect_lag_blocked(72, 15)
    assert sg.lag_skip_alert("Wide Dip", "BuffettCoin", why).startswith("Wide Dip: skipped BuffettCoin:")
    assert sg.lag_skip_alert("Hot Dip", "Santa Claudia", why).startswith("Hot Dip: skipped Santa Claudia:")


# ---- (2) sell retry / 429 / balance / cap ---------------------------------

def test_phase_retries_until_max_attempts_then_final_then_frozen():
    now = 1000.0
    assert sg.sell_retry_phase(repair="", attempts=0, first_fail_ts=now, now=now) == "ok"
    assert sg.sell_retry_phase(repair="market_sell failed: x", attempts=4, first_fail_ts=now, now=now + 10) == "ok"
    assert sg.sell_retry_phase(repair="market_sell failed: x", attempts=5, first_fail_ts=now, now=now + 10) == "final"
    marked = sg.mark_final("market_sell failed: x", now=now)
    assert FINAL_MARK if False else sg.FINAL_MARK in marked
    assert sg.sell_retry_phase(repair=marked, attempts=5, first_fail_ts=now, now=now + 10) == "frozen"


def test_phase_final_after_three_minute_window():
    now = 1000.0
    assert sg.sell_retry_phase(repair="market_sell failed: x", attempts=2, first_fail_ts=now, now=now + 179) == "ok"
    assert sg.sell_retry_phase(repair="market_sell failed: x", attempts=2, first_fail_ts=now, now=now + 180) == "final"


def test_runaway_pre_d145_repair_is_frozen_without_a_final_sell():
    huge = " market_sell failed: no route" * 200
    assert len(huge) >= sg.EXHAUSTED_REPAIR_LEN
    assert sg.sell_retry_phase(repair=huge, attempts=0, first_fail_ts=None, now=2000) == "frozen"
    many = " ".join(f"market_sell failed: e{i}" for i in range(8))
    assert sg.failed_sell_count(many) >= 5
    # short log already at max_n: one final sell, not an immediate freeze
    assert sg.sell_retry_phase(repair=many, attempts=0, first_fail_ts=None, now=2000) == "final"


def test_repair_append_stays_short_and_stamps_first_fail():
    long = "market_sell failed: aaa " * 80
    out = sg.repair_append(long, "market_sell failed: bbb", now=1234.9)
    assert len(out) <= sg.REPAIR_LOG_MAX
    assert "sell_fail_since=1234" in out
    # same note is not duplicated
    out2 = sg.repair_append(out, "market_sell failed: bbb", now=1300)
    assert out2.count("market_sell failed: bbb") == 1
    assert sg.first_fail_ts(out2) == 1234


def test_balance_never_treats_unknown_as_flat():
    assert sg.balance_before_retry(None, 1_000_000) == "unknown"
    assert sg.balance_before_retry(0, 1_000_000) == "none_held"
    assert sg.balance_before_retry(1, 1_000_000) == "dust"          # 0.1% of 1e6 is 1000; 1 is dust
    assert sg.balance_before_retry(2000, 1_000_000) == "held"
    assert sg.is_dust(None, 1_000_000) is False


def test_after_sell_failure_recorded_cases():
    # T810: InsufficientBalance when the bag is gone -> stop retrying
    assert sg.after_sell_failure("InsufficientBalance", 0, 1_000_000) == "closed_dust"
    assert sg.after_sell_failure("market_sell failed: insufficient balance", 1, 1_000_000) == "closed_dust"
    # InsufficientBalance but we cannot read the wallet: do not assume flat
    assert sg.after_sell_failure("InsufficientBalance", None, 1_000_000) == "retry"
    # InsufficientBalance and a full bag is still there: keep going (until the cap)
    assert sg.after_sell_failure("InsufficientBalance", 900_000, 1_000_000) == "retry"
    # T810 Nikumaru-style 429 / RATE_LIMIT_BANNED_MAX: honor the window, no tight retry
    assert sg.after_sell_failure("RATE_LIMIT_BANNED_MAX reset_at=...", 900_000, 1_000_000) == "honor_429"
    assert sg.after_sell_failure("GateClosed: not sent: GMGN rate-limit ban until 10:00:00", 900_000) == "honor_429"
    assert sg.after_sell_failure("HTTP 429 Too Many Requests", 900_000) == "honor_429"
    # a mint / error that merely contains the digits 429 must not look like a rate limit
    assert sg.is_rate_limited("order 4298812 failed: no route") is False
    assert sg.after_sell_failure("swap failed: no route", 900_000, 1_000_000) == "retry"


def test_freeze_alert_prefixes():
    a = sg.freeze_alert("Desk", "Termie")
    assert a.startswith("Desk: sell frozen on Termie")
    assert "Sell it on GMGN" in a
    assert sg.freeze_alert("Wide Dip", "BuffettCoin").startswith("Wide Dip: sell frozen on BuffettCoin")
    assert sg.freeze_alert("Hot Dip", "Santa Claudia").startswith("Hot Dip: sell frozen on Santa Claudia")
    assert sg.alert_label("f") == "Wide Dip"
    assert sg.alert_label("hd") == "Hot Dip"
    assert sg.alert_label("qf") == "Desk"
    assert sg.alert_label("a2") == "Desk"


def test_final_slippage_is_wider_than_usual_sell_floor_and_does_not_touch_buy_slip():
    # usual market sell already uses max(gmgn.slippage_pct, 25); the final attempt is wider
    assert sg.final_sell_slippage({}) == 40
    assert sg.final_sell_slippage({"risk.sell_final_slippage_pct": 50}) == 50
    assert sg.final_sell_slippage({"f.swap_slippage_pct": 3, "gmgn.slippage_pct": 15}) == 40


def test_simulate_stuck_qf_loop_then_freeze():
    """Dry-run of the T811 §6 loop: 5 failed sells in under 3 min, then one final, then freeze."""
    now = 2000.0
    repair = ""
    phase = "ok"
    for i in range(1, 8):
        t = now + i * 10
        repair = sg.repair_append(repair, f"market_sell failed: e{i}", now=now)
        phase = sg.sell_retry_phase(repair=repair, attempts=i, first_fail_ts=now, now=t, max_n=5, max_s=180)
        if phase == "final":
            repair = sg.mark_final(repair, now=t)
            # final also fails:
            repair = sg.mark_frozen(repair, now=t)
            phase = sg.sell_retry_phase(repair=repair, attempts=i, first_fail_ts=now, now=t + 1)
            break
    assert phase == "frozen"
    assert sg.already_frozen(repair)
    assert len(repair) <= sg.REPAIR_LOG_MAX


def test_should_page_freeze_only_once():
    """DECISION 148: page only the first time a position freezes; persist across restarts."""
    fresh = {"repair": "", "frozen_alerted_at": None}
    assert sg.should_page_freeze(fresh) is True
    becoming = {"repair": "market_sell failed: no route", "frozen_alerted_at": None}
    assert sg.should_page_freeze(becoming) is True
    paged = {"repair": "sell_frozen", "frozen_alerted_at": 1700000000.0}
    assert sg.should_page_freeze(paged) is False
    assert sg.already_alerted(paged) is True
    # pre-D148 bag already frozen, no stamp — do not page again on deploy/restart
    pre = {"id": 465, "repair": "sell_frozen qf max hold", "frozen_alerted_at": None}
    assert sg.should_page_freeze(pre) is False
    assert sg.already_alerted(pre) is False
    assert sg.already_alerted({"frozen_alerted_at": None}) is False
    assert sg.already_alerted({"frozen_alerted_at": 0}) is False
    assert sg.already_alerted({"frozen_alerted_at": ""}) is False
    assert sg.already_alerted({}) is False
    assert sg.already_alerted({"frozen_alerted_at": "nope"}) is False


def test_freeze_alert_survives_restart_for_existing_bags():
    """The five already-frozen Quick Flip bags must stay silent after a stamp, even if memory is empty."""
    for oid in (465, 466, 468, 469, 471):
        row = {"id": oid, "repair": "sell_frozen", "frozen_alerted_at": 1796320000.0}
        assert sg.should_page_freeze(row) is False
    # a brand-new freeze on a later order still pages once
    assert sg.should_page_freeze({"id": 480, "repair": "", "frozen_alerted_at": None}) is True
    # after the stamp is written, a "restart" (no in-memory set) still stays silent
    after = {"id": 480, "repair": "sell_frozen", "frozen_alerted_at": 1796321000.0}
    assert sg.should_page_freeze(after) is False
