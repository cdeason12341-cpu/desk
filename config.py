"""Settings registry (STEP 10): defaults, min/max, aliases, display, and change_log.
Every agent reads settings through Settings.get(); nothing else changes them."""
from __future__ import annotations
import json, re, time
from dataclasses import dataclass, field


@dataclass
class Spec:
    key: str
    default: object
    lo: float | None = None
    hi: float | None = None
    kind: str = "float"            # float | int | bool | str | choice | time
    choices: tuple = ()
    aliases: tuple = ()
    fmt: str = "{v}"               # display format
    neg: bool = False              # user may type "-8%" for a positive pct (stop)


def _s(key, default, lo=None, hi=None, kind=None, choices=(), aliases=(), fmt="{v}", neg=False):
    if kind is None:
        kind = "bool" if isinstance(default, bool) else "int" if isinstance(default, int) else \
               "float" if isinstance(default, float) else "str"
    return Spec(key, default, lo, hi, kind, tuple(choices), tuple(aliases), fmt, neg)


SPECS: list[Spec] = [
    # scanner
    _s("scanner.min_liquidity_usd", 40000, 1000, 10_000_000, aliases=("min liquidity", "liquidity", "min liq"), fmt="${v:,.0f}"),
    _s("scanner.max_top10_pct", 25, 1, 100, aliases=("scanner top10", "top10", "top 10"), fmt="{v:g}%"),
    _s("scanner.max_h1_change_pct", 80, 1, 10000, aliases=("max h1", "h1 change", "max pump"), fmt="+{v:g}%"),
    _s("scanner.poll_s", 60, 15, 600, aliases=("scanner poll",), fmt="{v}s"),
    _s("scanner.min_pool_age_min", 10, 0, 240, aliases=("scanner pool age",), fmt="{v}m"),
    _s("scanner.max_wait_min", 60, 5, 720, aliases=("max wait", "waiting room"), fmt="{v}m"),
    _s("scanner.max_age_h", 5, 0, 24, aliases=("max age", "age limit"), fmt="{v:g}h"),   # 0 = off (no age limit)
    _s("scanner.min_market_cap_usd", 30000, 0, 1_000_000_000, aliases=("min mc", "market cap", "min market cap", "mc"), fmt="${v:,.0f}"),   # 0 = off
    _s("scanner.runner_h24_pct", 300, 10, 100000, aliases=("runner",), fmt="+{v:g}%"),
    _s("scanner.max_dex_rpm", 250, 10, 290, aliases=("dex rpm",), fmt="{v}/min"),
    _s("scanner.ws_silent_s", 120, 30, 900, aliases=("ws silent",), fmt="{v}s"),
    _s("scanner.recheck_minutes", "5,10,20,30,45,60", kind="str", aliases=("recheck", "recheck minutes")),
    # near-miss gates (0 = off): a first-scan fixable kill is re-checked only if every failing value is within these
    _s("scanner.recheck_min_liq_usd", 5000, 0, 10_000_000, aliases=("recheck min liq", "near miss liq"), fmt="${v:,.0f}"),
    _s("scanner.recheck_min_mc_usd", 20000, 0, 1_000_000_000, aliases=("recheck min mc", "near miss mc"), fmt="${v:,.0f}"),
    _s("scanner.recheck_max_top10_pct", 40, 0, 100, aliases=("recheck top10", "recheck top 10", "near miss top10", "near miss top 10"), fmt="{v:g}%"),
    _s("scanner.recheck_max_h1_pct", 150, 0, 100000, aliases=("recheck h1", "recheck pump", "near miss h1", "near miss pump"), fmt="+{v:g}%"),
    _s("scanner.recheck_max_queue", 300, 0, 5000, aliases=("recheck queue",), fmt="{v}"),
    _s("scanner.recheck_per_poll", 60, 1, 300, aliases=("recheck per poll",), fmt="{v}"),
    _s("scanner.young_priority_min", 60, 0, 1440, aliases=("young priority", "young first", "young", "young min"), fmt="{v}m"),   # 0 = off (plain order)
    _s("scanner.surge_pct", 25, 1, 1000, aliases=("surge pct", "surge", "surge percent"), fmt="+{v:g}%"),
    _s("scanner.surge_window_s", 60, 10, 900, aliases=("surge window", "surge secs"), fmt="{v}s"),
    _s("scanner.surge_watch_max", 150, 0, 300, aliases=("surge watch", "surge max", "surge cap"), fmt="{v}"),   # 0 = off
    _s("scanner.surge_poll_s", 10, 5, 60, aliases=("surge poll",), fmt="{v}s"),
    _s("scanner.backoff_429_s", 30, 5, 300, aliases=("scanner 429",), fmt="{v}s"),
    # owner 2026-11-16 5:22 PM CT "look at not only pump fun coins" (DECISION 51): all = pump.fun + other launchpads/DEXes, pump = pump mints only (old)
    _s("scanner.sources", "all", kind="choice", choices=("all", "pump"), aliases=("sources", "scan sources", "scanner sources", "launchpads")),
    _s("scanner.other_max_mc_usd", 10_000_000, 0, 1_000_000_000, aliases=("other max mc", "max mc other", "non pump max mc"), fmt="${v:,.0f}"),   # 0 = off; non-pump coins only
    # auditor
    _s("auditor.enabled", True, aliases=("auditor",)),
    _s("auditor.max_dev_pct", 5, 0, 100, aliases=("dev", "max dev"), fmt="{v:g}%"),
    _s("auditor.max_top10_pct", 25, 1, 100, aliases=("auditor top10",), fmt="{v:g}%"),
    _s("auditor.min_lp_locked_pct", 99, 0, 100, aliases=("lp locked", "lp"), fmt="{v:g}%"),
    _s("auditor.max_liq_drop_pct", 50, 1, 100, aliases=("liq pulled",), fmt="{v:g}%"),
    _s("auditor.min_pool_age_min", 10, 0, 240, aliases=("pool age",), fmt="{v}m"),
    _s("auditor.dev_exit_wait_s", 60, 0, 3600, aliases=("dev exit wait", "dev out wait"), fmt="{v}s"),
    _s("auditor.dev_exit_max_drop_pct", 20, 1, 100, aliases=("dev exit drop", "dev out drop"), fmt="-{v:g}%", neg=True),
    _s("auditor.max_bundled", 1000, 1, 1000, aliases=("bundled", "bundles"), fmt="{v}"),
    _s("auditor.max_bundle_pct", 20, 1, 100, aliases=("bundle pct", "bundle percent"), fmt="{v:g}%"),
    _s("auditor.max_delegated_accounts", 10, 1, 10000, aliases=("delegations", "delegated"), fmt="{v}"),
    _s("auditor.retries", 3, 0, 10, aliases=("retries",), fmt="{v}"),
    _s("auditor.retry_gap_s", 2, 0, 30, aliases=("retry gap",), fmt="{v}s"),
    # DECISION 74 (owner 2026-11-17 7:15 PM CT): skip layer 8 when getProgramAccounts is down (RPC 429/timeout).
    _s("auditor.l8_bypass_on_down", True, aliases=("l8 bypass", "layer 8 bypass", "bypass layer 8")),
    # analyst
    _s("analyst.mode", "jev", kind="choice", choices=("jev", "rules"), aliases=("analyst mode", "analyst")),
    _s("analyst.min_alive_6h", 0.70, 0, 1, aliases=("alive", "min alive"), fmt="{v:.2f}"),
    _s("analyst.min_organic", 0.65, 0, 1, aliases=("organic", "min organic"), fmt="{v:.2f}"),
    _s("analyst.max_chase", 0.30, 0, 1, aliases=("chase", "max chase"), fmt="{v:.2f}"),
    _s("analyst.min_score", 70, 0, 100, aliases=("score", "min score"), fmt="{v}"),
    _s("analyst.paper_bypass", False, aliases=("paper bypass", "analyst bypass")),   # PAPER only: failed coins still paper-fill; never GMGN
    _s("analyst.timeout_s", 10, 2, 60, aliases=("jev timeout",), fmt="{v}s"),
    _s("analyst.state_max_chars", 3000, 500, 3000, aliases=("state chars",), fmt="{v}"),
    _s("analyst.queue_429_s", 60, 5, 600, aliases=("jev 429",), fmt="{v}s"),
    _s("analyst.rules_alive_volume_h1", 25000, 100, 10_000_000, aliases=("alive volume",), fmt="${v:,.0f}"),
    _s("analyst.rules_organic_buys_h1", 150, 1, 100000, aliases=("organic buys",), fmt="{v}"),
    _s("analyst.rules_bundled_penalty", 0.5, 0, 1, aliases=("bundled penalty",), fmt="x{v:g}"),
    _s("analyst.rules_bundled_from", 5, 1, 1000, aliases=("bundled from",), fmt="{v}"),
    _s("analyst.rules_flush_drop_m5_pct", 5, 0.1, 100, aliases=("flush drop",), fmt="-{v:g}%", neg=True),
    _s("analyst.rules_chase_h1_pct", 80, 1, 10000, aliases=("chase h1",), fmt="+{v:g}%"),
    # executor
    _s("executor.stack_pct", 8, 0.5, 100, aliases=("stack pct", "ticket", "size"), fmt="{v:g}%"),
    _s("executor.max_pool_pct", 2, 0.1, 20, aliases=("pool pct", "max pool"), fmt="{v:g}%"),
    _s("executor.min_ticket_usd", 47.50, 5, 10000, aliases=("min ticket",), fmt="${v:,.2f}"),
    _s("executor.below_min", "bump", kind="choice", choices=("bump", "skip"), aliases=("below min",)),
    _s("executor.recheck_liq_drop_pct", 20, 1, 100, aliases=("recheck liq",), fmt="{v:g}%"),
    _s("executor.recheck_price_up_pct", 15, 1, 1000, aliases=("recheck price",), fmt="{v:g}%"),
    _s("executor.confirm_window_min", 5, 1, 60, aliases=("buy window",), fmt="{v}m"),
    # risk
    _s("risk.poll_s", 15, 5, 120, aliases=("risk poll",), fmt="{v}s"),
    _s("risk.stop_pct", 6, 1, 50, aliases=("stop", "stop loss", "sl"), fmt="-{v:g}%", neg=True),
    _s("risk.trail_start_pct", 20, 1, 1000, aliases=("trail start",), fmt="+{v:g}%"),
    _s("risk.trail_pct", 12, 1, 90, aliases=("trail", "trailing"), fmt="{v:g}%"),
    # trailing take-profit floor (owner 2026-11-18 3:49 AM CT, DECISION 80): once armed, never sell below entry + this %.
    _s("risk.trail_floor_pct", 5, 0, 100, aliases=("trail floor", "trail profit floor"), fmt="+{v:g}%"),
    _s("risk.timeout_h", 3, 0.25, 48, aliases=("timeout",), fmt="{v:g}h"),
    _s("risk.timeout_min_gain_pct", 5, 0, 1000, aliases=("timeout gain",), fmt="+{v:g}%"),
    _s("risk.confirm_window_min", 2, 1, 60, aliases=("sell window",), fmt="{v}m"),
    _s("risk.no_price_polls", 4, 1, 100, aliases=("no price polls",), fmt="{v}"),
    _s("risk.backoff_429_s", 30, 5, 300, aliases=("risk 429",), fmt="{v}s"),
    # DECISION 145: sell-retry cap (5 attempts or 3 min, then one wider-slip sell, then freeze)
    _s("risk.sell_retry_max", 5, 1, 50, aliases=("sell retry max",), fmt="{v:g}"),
    _s("risk.sell_retry_max_s", 180, 15, 3600, aliases=("sell retry window",), fmt="{v:g}s"),
    _s("risk.sell_final_slippage_pct", 40, 5, 90, aliases=("sell final slip",), fmt="{v:g}%"),
    # 5-min stop-loss grace on new GMGN LIVE buys (owner 2026-11-16 2:44 PM CT, DECISION 48). 0 min = off.
    _s("risk.grace_min", 5, 0, 60, aliases=("grace", "grace min", "stop grace"), fmt="{v}m"),
    _s("risk.grace_stop_pct", 30, 1, 90, aliases=("grace stop", "steep drop", "grace stop loss"), fmt="-{v:g}%", neg=True),
    # keep the grace stop after the window if price is still below the normal stop (owner 2026-11-16 9:27 PM CT, DECISION 65)
    _s("risk.grace_extend_below_stop", True, aliases=("grace extend", "extend grace", "grace extend below stop")),
    # surge-top sell on open GMGN positions (owner 2026-11-16 4:26 PM CT, DECISION 49)
    _s("risk.surge_sell_enabled", True, aliases=("surge sell", "sell surge", "surge top sell")),
    _s("risk.surge_min_pct", 25.0, 1, 1000, aliases=("surge sell min", "surge sell pct"), fmt="+{v:g}%"),
    _s("risk.surge_window_s", 180, 10, 3600, aliases=("surge sell window",), fmt="{v}s"),
    _s("risk.surge_top_drop_pct", 8.0, 1, 90, aliases=("surge top drop", "top drop"), fmt="{v:g}%"),
    # surge profit floor (owner 2026-11-16 6:45 PM CT, DECISION 56): once armed, also sell at entry x (1 + this %). 0 = off.
    _s("risk.surge_floor_pct", 5.0, 0, 100, aliases=("surge floor", "profit floor", "surge lock"), fmt="+{v:g}%"),
    # a surge counts only once price is this far above entry, on top of the fast-rise rule (owner 2026-11-16 7:38 PM CT, DECISION 61). 0 = off.
    _s("risk.surge_min_entry_pct", 25.0, 0, 1000, aliases=("surge min entry", "surge entry min", "surge above entry"), fmt="+{v:g}%"),
    # real-time exit price for open LIVE GMGN positions (owner 2026-11-16 6:52 PM CT, DECISION 57): pool = pool reserves over
    # RPC -> GMGN sell quote -> DexScreener; dex = DexScreener only (the old feed). Poll used while a LIVE position is open.
    _s("risk.price_source", "pool", kind="choice", choices=("pool", "dex"), aliases=("price source", "exit price source")),
    _s("risk.fast_poll_s", 1.5, 0.5, 10, aliases=("fast poll", "exit poll", "price poll"), fmt="{v:g}s"),
    # DECISION 108: push pool-account updates over the RPC websocket (accountSubscribe) for open LIVE positions; the
    # exit watcher then ticks every risk.ws_tick_s off pushed state, HTTP polling at risk.fast_poll_s stays the fallback.
    _s("risk.pool_ws", False, aliases=("pool ws", "price websocket")),
    _s("risk.ws_tick_s", 0.5, 0.25, 5, aliases=("ws tick",), fmt="{v:g}s"),
    # desk
    _s("desk.mode", "PAPER", kind="choice", choices=("PAPER", "LIVE"), aliases=("mode",)),
    _s("desk.paper_start_stack", 200.0, 10, 1_000_000, aliases=("paper stack", "paper start"), fmt="${v:,.2f}"),
    _s("desk.live_stack", 0.0, 0, 10_000_000, aliases=("stack", "live stack"), fmt="${v:,.2f}"),
    _s("desk.report_time", "08:00", kind="time", aliases=("report time", "report")),
    _s("desk.notifier", "telegram", kind="choice", choices=("telegram",), aliases=("notifier",)),
    _s("desk.rpc_url", "https://api.mainnet-beta.solana.com", kind="str", aliases=("rpc", "rpc url")),
    _s("desk.push_rejects", False, aliases=("push rejects",)),
    _s("alerts.stage_pings", True, aliases=("stage pings", "pings")),   # owner ping on each stage pass (DECISION 38)
    _s("desk.fees_ref_discount", 0.10, 0, 0.5, aliases=("ref discount",), fmt="{v:.0%}"),
    _s("desk.fomo_handle", "cd12345", kind="str", aliases=("fomo handle", "handle")),
    _s("desk.publish_heartbeat_s", 180, 60, 3600, aliases=("publish heartbeat",), fmt="{v}s"),
    # gmgn hands-off mode (GMGN Agent API, main wallet only). mode/caps/gate are PROTECTED: see PROTECTED below.
    _s("gmgn.enabled", True, aliases=("gmgn", "hands off")),
    _s("gmgn.mode", "PAPER", kind="choice", choices=("PAPER", "LIVE"), aliases=("gmgn mode",)),
    # DECISION 114 (owner t618u): Strat A trade/pipeline alerts off while PAPER; on automatically when LIVE.
    _s("gmgn.notify_when_paper", False, aliases=("a paper notify", "a notify when paper", "notify when paper")),
    _s("gmgn.cap_trade_usd", 50.0, 5, 10000, aliases=("gmgn cap", "cap trade"), fmt="${v:,.2f}"),
    _s("gmgn.max_tickets_night", 4, 1, 50, aliases=("gmgn tickets", "cap tickets"), fmt="{v}"),
    # DECISION 84 (owner 2026-11-18 5:21 PM CT): step between the top size and the fallback ($75 -> $50 -> $20 -> shrink). 0 = off.
    _s("gmgn.step_trade_usd", 0.0, 0, 10000, aliases=("gmgn step trade", "step trade"), fmt="${v:,.2f}"),
    _s("gmgn.fallback_trade_usd", 20.0, 1, 10000, aliases=("gmgn fallback", "fallback trade"), fmt="${v:,.2f}"),   # 2nd size when the top size doesn't fit
    _s("gmgn.min_trade_usd", 1.0, 0.5, 10000, aliases=("gmgn min trade", "min trade"), fmt="${v:,.2f}"),          # floor: below the fallback, buy what free SOL covers down to this
    # DECISION 68 (owner 2026-11-17 10:20 AM CT): Strategy A PAPER bankroll. Not protected; not used for LIVE or Strategy B.
    _s("gmgn.paper_bankroll_usd", 2500.0, 1, 1_000_000, aliases=("a paper bankroll", "paper bankroll"), fmt="${v:,.2f}"),
    _s("gmgn.paper_trade_usd", 500.0, 1, 10000, aliases=("a paper trade", "paper trade size"), fmt="${v:,.2f}"),
    _s("gmgn.max_open", 4, 1, 20, aliases=("gmgn max open", "max open"), fmt="{v}"),                     # LIVE positions at once (pending+open+exiting)
    # DECISION 71: share of the one GMGN wallet each strategy may use while LIVE (100 = whole wallet, old behaviour)
    _s("gmgn.live_wallet_share_pct", 100.0, 0, 100, aliases=("a wallet share", "a share"), fmt="{v:g}%"),
    # DECISION 72 (owner 2026-11-17 6:20 PM CT "reset the profits for a and b"): display-only P&L baseline, UTC ISO ("" = none).
    # App + Telegram profit, W/L and closed counts use only trades closed at/after it. Risk / daily-loss logic never reads it.
    _s("gmgn.pnl_since", "", kind="str", aliases=("a pnl since", "a profit since")),
    _s("gmgn.live_gate_h", 2.0, 0.5, 48, aliases=("gmgn gate",), fmt="{v:g}h"),
    _s("gmgn.slippage_pct", 15, 1, 50, aliases=("gmgn slippage", "slippage"), fmt="{v:g}%"),
    _s("gmgn.priority_fee_sol", 0.0002, 0, 0.01, aliases=("gmgn priority fee", "priority fee"), fmt="{v:g} SOL"),
    _s("gmgn.tip_fee_sol", 0.001, 0, 0.01, aliases=("gmgn tip", "tip fee"), fmt="{v:g} SOL"),
    _s("gmgn.sol_reserve", 0.02, 0.005, 1, aliases=("gmgn reserve", "sol reserve"), fmt="{v:g} SOL"),
    _s("gmgn.fee_pct", 1.0, 0, 5, aliases=("gmgn fee",), fmt="{v:g}%"),
    # DECISION 86: skip a new A or B LIVE buy when DexScreener and the on-chain pool differ by more than this.
    # 0 = off. Not protected: hot-loads. Does not apply to open positions or to the exit price feed.
    _s("gmgn.max_dex_pool_diff_pct", 30.0, 0, 1000, aliases=("dex pool diff", "max dex pool diff"), fmt="{v:g}%"),
    _s("gmgn.watch_s", 60, 15, 600, aliases=("gmgn watch",), fmt="{v}s"),
    # LIVE buys above this market cap wait for the owner's Approve on Telegram (DECISION 53). 0 = off.
    _s("gmgn.approve_above_mc_usd", 0, 0, 1e12, aliases=("approve above mc", "approval mc", "mc approval"), fmt="${v:,.0f}"),
    # DECISION 64 (owner 2026-11-16 8:40–8:42 PM CT): wait for a small dip after approval, then buy instantly.
    # Timeout buys at market (does not skip). No bounce. 0 dip_pct = buy on the first tick.
    _s("gmgn.dip_enabled", True, aliases=("dip", "dip buy", "wait for dip")),
    _s("gmgn.dip_pct", 5.0, 0, 50, aliases=("dip pct", "dip percent"), fmt="{v:g}%"),
    _s("gmgn.dip_timeout_s", 30, 1, 600, aliases=("dip timeout", "dip wait"), fmt="{v:g}s"),
    # re-entry after a LIVE GMGN exit (owner 2026-11-15 8:52 PM CT, DECISION 46)
    _s("gmgn.reentry_enabled", True, aliases=("reentry", "re-entry", "re entry")),
    _s("gmgn.reentry_watch_min", 60, 5, 720, aliases=("reentry watch", "re-entry watch"), fmt="{v}m"),
    _s("gmgn.reentry_bounce_pct", 7.0, 1, 500, aliases=("reentry bounce", "re-entry bounce", "bounce"), fmt="+{v:g}%"),
    _s("gmgn.reentry_max_per_coin", 1, 0, 5, aliases=("reentry max", "re-entry max"), fmt="{v}"),
    _s("gmgn.reentry_poll_s", 15, 5, 120, aliases=("reentry poll", "re-entry poll"), fmt="{v}s"),
    _s("gmgn.reentry_max_liq_drop_pct", 50, 1, 100, aliases=("reentry liq drop", "re-entry liq drop"), fmt="{v:g}%"),
    # STRATEGY B (owner 2026-11-16 6:50 PM CT, DECISION 54; LIVE allowed 2026-11-17 8:13 AM CT, DECISION 66). A separate
    # strategy built from the research Page "What top memecoin traders do vs the desk". strat_b.mode PAPER|LIVE, force-only.
    _s("strat_b.enabled", True, aliases=("strategy b", "strat b")),
    _s("strat_b.mode", "PAPER", kind="choice", choices=("PAPER", "LIVE"), aliases=("strategy b mode", "strat b mode")),
    _s("strat_b.bankroll_usd", 1000.0, 100, 1_000_000, aliases=("b bankroll",), fmt="${v:,.2f}"),
    _s("strat_b.trade_usd", 50.0, 1, 10000, aliases=("b trade", "b size"), fmt="${v:,.2f}"),
    _s("strat_b.max_open", 5, 1, 50, aliases=("b max open",), fmt="{v}"),
    _s("strat_b.daily_loss_stop_pct", 10.0, 1, 100, aliases=("b daily loss", "b loss stop"), fmt="-{v:g}%", neg=True),
    # DECISION 69 (owner 2026-11-17 5:23 PM CT): LIVE daily loss stop is real money, not the paper bankroll.
    # DECISION 71: B LIVE's own wallet share and its own LIVE slots / tickets (no longer shared with Strategy A)
    _s("strat_b.live_wallet_share_pct", 100.0, 0, 100, aliases=("b wallet share", "b share"), fmt="{v:g}%"),
    _s("strat_b.live_max_open", 4, 1, 20, aliases=("b live max open",), fmt="{v}"),
    _s("strat_b.live_max_tickets_night", 4, 1, 50, aliases=("b live tickets",), fmt="{v}"),
    _s("strat_b.live_daily_loss_usd", 20.0, 1, 1_000_000, aliases=("b live daily loss", "b live loss"), fmt="${v:,.2f}"),
    _s("strat_b.pnl_since", "", kind="str", aliases=("b pnl since", "b profit since")),    # DECISION 72, display only
    _s("strat_b.min_age_min", 60, 0, 1440, aliases=("b min age", "b wait"), fmt="{v}m"),
    _s("strat_b.watch_max_min", 180, 10, 10080, aliases=("b watch",), fmt="{v}m"),
    # DECISION 63 (owner 2026-11-16 8:23 PM CT): coins up to 7 days old, and B's own feed of older coins (GeckoTerminal trending)
    _s("strat_b.max_age_min", 10080, 60, 43200, aliases=("b max age",), fmt="{v}m"),
    _s("strat_b.max_watch", 90, 5, 300, aliases=("b max watch",), fmt="{v}"),
    _s("strat_b.watch_poll_s", 30, 10, 600, aliases=("b watch poll",), fmt="{v}s"),
    _s("strat_b.feed_enabled", True, aliases=("b feed",)),
    _s("strat_b.feed_poll_s", 300, 60, 3600, aliases=("b feed poll",), fmt="{v}s"),
    _s("strat_b.feed_min_age_min", 60, 0, 43200, aliases=("b feed min age",), fmt="{v}m"),
    _s("strat_b.feed_checks_per_poll", 3, 1, 20, aliases=("b feed checks",), fmt="{v}"),
    _s("strat_b.min_mc_usd", 30000, 0, 1e12, aliases=("b min mc",), fmt="${v:,.0f}"),
    _s("strat_b.max_mc_usd", 1_000_000, 1000, 1e12, aliases=("b max mc",), fmt="${v:,.0f}"),
    _s("strat_b.min_liq_usd", 10000, 0, 1e9, aliases=("b min liq",), fmt="${v:,.0f}"),
    _s("strat_b.max_pool_pct", 2.0, 0.1, 50, aliases=("b pool pct",), fmt="{v:g}%"),
    _s("strat_b.max_top10_pct", 20.0, 1, 100, aliases=("b top10", "b top 10"), fmt="{v:g}%"),
    _s("strat_b.min_holders", 75, 0, 100000, aliases=("b holders",), fmt="{v}"),
    _s("strat_b.max_bundle_pct", 5.0, 0, 100, aliases=("b bundle",), fmt="{v:g}%"),
    _s("strat_b.min_vol_mc", 0.5, 0, 100, aliases=("b volume", "b vol mc"), fmt="{v:g}x"),
    _s("strat_b.pullback_min_pct", 15.0, 1, 90, aliases=("b pullback min",), fmt="-{v:g}%", neg=True),
    _s("strat_b.pullback_max_pct", 40.0, 1, 95, aliases=("b pullback max",), fmt="-{v:g}%", neg=True),
    _s("strat_b.bounce_pct", 5.0, 0, 100, aliases=("b bounce",), fmt="+{v:g}%"),
    _s("strat_b.stop_pct", 35.0, 1, 90, aliases=("b stop",), fmt="-{v:g}%", neg=True),
    _s("strat_b.take_profit_pct", 100.0, 5, 10000, aliases=("b take profit", "b tp"), fmt="+{v:g}%"),
    _s("strat_b.trail_start_pct", 20.0, 1, 10000, aliases=("b trail start",), fmt="+{v:g}%"),
    _s("strat_b.trail_pct", 20.0, 1, 90, aliases=("b trail",), fmt="{v:g}%"),
    _s("strat_b.trail_floor_pct", 5, 0, 100, aliases=("b trail floor", "b profit floor"), fmt="+{v:g}%"),
    # first-window wider stop (DECISION 85): -early_stop_pct for early_stop_min, then -stop_pct. 0 min = off.
    _s("strat_b.early_stop_pct", 50.0, 1, 90, aliases=("b early stop",), fmt="-{v:g}%", neg=True),
    _s("strat_b.early_stop_min", 5, 0, 180, aliases=("b early stop min", "b early window"), fmt="{v}m"),
    # spike keys kept for old rows / settings; the spike sell was replaced by the trail (DECISION 85)
    _s("strat_b.spike_pct", 30.0, 1, 1000, aliases=("b spike",), fmt="+{v:g}%"),
    _s("strat_b.spike_window_s", 60, 10, 3600, aliases=("b spike window",), fmt="{v}s"),
    _s("strat_b.time_stop_h", 24.0, 0.25, 168, aliases=("b time stop",), fmt="{v:g}h"),
    _s("strat_b.slippage_pct", 1.0, 0, 50, aliases=("b slippage",), fmt="{v:g}%"),
    _s("strat_b.fee_pct", 1.0, 0, 10, aliases=("b fee",), fmt="{v:g}%"),
    _s("strat_b.net_fee_usd", 0.25, 0, 10, aliases=("b network fee",), fmt="${v:,.2f}"),
    _s("strat_b.poll_s", 10, 3, 120, aliases=("b poll",), fmt="{v}s"),
    # DECISION 87: GTA profile (not protected except kill-switch restore of standard B, which uses force=True)
    _s("strat_b.profile", "default", kind="choice", choices=("default", "gta", "research", "breakout"), aliases=("b profile", "strategy b profile")),
    # DECISION 101 (owner 2026-11-29 t566u / t574u): Strat B 15m breakout (strat_b_bo.py, bo_rules.py), profile 'breakout'.
    _s("strat_b.bo_pairs", "SOL,BTC,ETH", kind="str", aliases=("bo pairs",)),
    _s("strat_b.bo_session_start_utc", 13.0, 0, 24, aliases=("bo session start",), fmt="{v:g}:00 UTC"),
    _s("strat_b.bo_session_end_utc", 17.0, 0, 24, aliases=("bo session end",), fmt="{v:g}:00 UTC"),
    _s("strat_b.bo_range_bars", 16, 4, 96, aliases=("bo range bars",), fmt="{v}"),
    _s("strat_b.bo_vol_mult", 1.5, 0.5, 10, aliases=("bo volume",), fmt="{v:g}x"),
    _s("strat_b.bo_rsi_lo", 55.0, 0, 100, aliases=("bo rsi low",), fmt="{v:g}"),
    _s("strat_b.bo_rsi_hi", 72.0, 0, 100, aliases=("bo rsi high",), fmt="{v:g}"),
    _s("strat_b.bo_atr_mult", 1.75, 1.5, 2.0, aliases=("bo atr",), fmt="{v:g}x"),
    _s("strat_b.bo_retest_bars", 4, 1, 16, aliases=("bo retest bars",), fmt="{v}"),
    _s("strat_b.bo_retest_tol_pct", 0.15, 0, 2, aliases=("bo retest tolerance",), fmt="{v:g}%"),
    _s("strat_b.bo_fail_pct", 0.25, 0, 5, aliases=("bo fail",), fmt="{v:g}%"),
    _s("strat_b.bo_level", "range", kind="choice", choices=("range", "vwap", "either"), aliases=("bo level",)),
    _s("strat_b.bo_tp1_r", 1.5, 0.5, 10, aliases=("bo tp1",), fmt="{v:g}R"),
    _s("strat_b.bo_tp1_frac_pct", 50.0, 10, 100, aliases=("bo tp1 size",), fmt="{v:g}%"),
    _s("strat_b.bo_tp2_r", 3.0, 1, 20, aliases=("bo tp2",), fmt="{v:g}R"),
    _s("strat_b.bo_time_stop_h", 6.0, 0.5, 48, aliases=("bo time stop",), fmt="{v:g}h"),
    _s("strat_b.bo_risk_pct", 1.0, 0.1, 3, aliases=("bo risk",), fmt="{v:g}%"),
    _s("strat_b.bo_max_trades_day", 3, 1, 20, aliases=("bo max trades",), fmt="{v}"),
    _s("strat_b.bo_max_loss_streak", 2, 1, 10, aliases=("bo loss streak",), fmt="{v}"),
    _s("strat_b.bo_daily_loss_pct", 3.0, 0.5, 20, aliases=("bo daily loss",), fmt="-{v:g}%", neg=True),
    _s("strat_b.bo_halt_h", 24.0, 1, 168, aliases=("bo halt",), fmt="{v:g}h"),
    _s("strat_b.bo_cost_mult", 3.5, 1, 10, aliases=("bo cost multiple",), fmt="{v:g}x"),
    _s("strat_b.bo_cost_floor_pct", 0.05, 0, 5, aliases=("bo cost floor",), fmt="{v:g}%"),
    _s("strat_b.bo_net_fee_usd", 0.04, 0, 5, aliases=("bo network fee",), fmt="${v:,.2f}"),
    _s("strat_b.bo_funding_max_pct", 0.06, 0, 1, aliases=("bo funding",), fmt="{v:g}%/8h"),
    _s("strat_b.bo_event_window_min", 30.0, 0, 240, aliases=("bo event window",), fmt="±{v:g} min"),
    _s("strat_b.bo_news_veto", True, aliases=("bo news veto",), fmt="{v}"),
    _s("strat_b.bo_poll_s", 15, 5, 120, aliases=("bo poll",), fmt="{v}s"),
    _s("strat_b.bo_eval_delay_s", 20, 0, 600, aliases=("bo eval delay",), fmt="{v}s"),
    # DECISION 102 (owner 2026-11-29 5:34 PM CT t576u): bar / trend timeframe and exit style for the breakout rules.
    _s("strat_b.bo_tf", "15m", kind="choice", choices=("15m", "1h"), aliases=("bo timeframe",)),
    _s("strat_b.bo_trend_tf", "1h", kind="choice", choices=("1h", "4h"), aliases=("bo trend timeframe",)),
    _s("strat_b.bo_exit", "targets", kind="choice", choices=("targets", "trail"), aliases=("bo exit",)),
    _s("strat_b.bo_trail_atr", 3.0, 1, 10, aliases=("bo trail",), fmt="{v:g}x ATR"),
    _s("strat_b.gta_stop_pct", 30.0, 1, 90, aliases=("gta stop", "b gta stop"), fmt="-{v:g}%", neg=True),
    _s("strat_b.gta_tp_pct", 20.0, 1, 1000, aliases=("gta tp", "b gta take profit"), fmt="+{v:g}%"),
    _s("strat_b.gta_profit_hold_s", 60, 1, 3600, aliases=("gta profit hold", "b gta hold"), fmt="{v}s"),
    _s("strat_b.gta_spike_min_pct", 20.0, 1, 1000, aliases=("gta spike", "gta spike min"), fmt="+{v:g}%"),
    _s("strat_b.gta_spike_window_s", 60, 5, 3600, aliases=("gta spike window",), fmt="{v}s"),
    _s("strat_b.gta_spike_drop_pct", 8.0, 1, 90, aliases=("gta spike drop", "gta top drop"), fmt="{v:g}%"),
    _s("strat_b.gta_spike_stall_s", 15, 1, 600, aliases=("gta spike stall",), fmt="{v}s"),
    _s("strat_b.gta_kill_pct", 50.0, 1, 100, aliases=("gta kill", "gta kill switch"), fmt="{v:g}%"),
    _s("strat_b.gta_poll_s", 3, 1, 30, aliases=("gta poll",), fmt="{v}s"),
    _s("strat_b.gta_hunt_s", 30, 5, 600, aliases=("gta hunt",), fmt="{v}s"),
    # DECISION 91: research profile (paper test of the "How profitable crypto bot users set up their bots" Page). Not protected.
    _s("strat_b.rs_trade_usd", 20.0, 20, 1000, aliases=("research size", "b research size"), fmt="${v:,.2f}"),
    _s("strat_b.rs_max_open", 1, 1, 10, aliases=("research max open",), fmt="{v}"),
    _s("strat_b.rs_entry_window_s", 120, 30, 3600, aliases=("research entry window",), fmt="{v}s"),
    _s("strat_b.rs_stop_pct", 50.0, 1, 90, aliases=("research stop",), fmt="-{v:g}%", neg=True),
    _s("strat_b.rs_fee_check_min", 5.0, 1, 60, aliases=("research fee check", "research time stop"), fmt="{v:g}m"),
    _s("strat_b.rs_hard_close_min", 10.0, 1, 120, aliases=("research hard close",), fmt="{v:g}m"),
    _s("strat_b.rs_trail_start_pct", 15.0, 1, 1000, aliases=("research trail start",), fmt="+{v:g}%"),
    _s("strat_b.rs_trail_pct", 8.0, 1, 90, aliases=("research trail",), fmt="{v:g}%"),
    _s("strat_b.rs_trail_floor_pct", 8.0, 0, 100, aliases=("research trail floor", "research profit floor"), fmt="+{v:g}%"),
    _s("strat_b.rs_protocol_fee_pct", 1.25, 0, 10, aliases=("research protocol fee",), fmt="{v:g}%"),
    _s("strat_b.rs_sell_check", True, aliases=("research sell check", "can it sell check")),
    _s("strat_b.rs_min_lp_locked_pct", 99.0, 0, 100, aliases=("research lp locked",), fmt="{v:g}%"),   # DECISION 97: B's own LP guard
    _s("strat_b.rs_book_small_usd", 34.0, 1, 1_000_000, aliases=("research small book",), fmt="${v:,.2f}"),
    _s("strat_b.rs_book_large_usd", 500.0, 1, 1_000_000, aliases=("research large book",), fmt="${v:,.2f}"),
    # DECISION 98: PAPER-only break-even exit + new-floor buy-back loop (strat_b_loop.py). No LIVE path exists.
    _s("strat_b.loop_enabled", False, aliases=("buy back loop", "buyback loop", "break even loop")),
    _s("strat_b.loop_lock_pct", 3.0, 0, 100, aliases=("loop lock", "break even lock"), fmt="+{v:g}%"),
    _s("strat_b.loop_stop_pct", 15.0, 0.5, 50, aliases=("loop stop", "break even stop"), fmt="-{v:g}%", neg=True),
    _s("strat_b.loop_stop_grace_s", 120, 0, 3600, aliases=("loop grace", "loop stop grace"), fmt="{v}s"),   # owner 2026-11-29 4:02 PM CT
    _s("strat_b.loop_dip_pct", 12.0, 1, 90, aliases=("loop dip", "buy back dip"), fmt="-{v:g}%", neg=True),
    _s("strat_b.loop_floor_hold_s", 120, 5, 3600, aliases=("loop floor hold", "floor hold"), fmt="{v}s"),
    _s("strat_b.loop_floor_bounce_pct", 5.0, 0, 100, aliases=("loop bounce", "floor bounce"), fmt="+{v:g}%"),
    _s("strat_b.loop_floor_chase_pct", 8.0, 0.5, 100, aliases=("loop chase", "floor chase"), fmt="+{v:g}%"),
    _s("strat_b.loop_better_pct", 5.0, 0, 90, aliases=("loop better",), fmt="{v:g}%"),
    _s("strat_b.loop_max_reentries", 3, 0, 10, aliases=("loop max", "max buy backs", "max buybacks"), fmt="{v}"),
    _s("strat_b.loop_hard_floor_pct", 40.0, 5, 95, aliases=("loop hard floor", "loop floor"), fmt="-{v:g}%", neg=True),
    _s("strat_b.loop_watch_min", 60, 5, 1440, aliases=("loop watch",), fmt="{v}m"),
    _s("strat_b.loop_active_window_s", 300, 30, 3600, aliases=("loop window",), fmt="{v}s"),
    _s("strat_b.loop_min_range_pct", 10.0, 0, 1000, aliases=("loop range", "loop volatility"), fmt="{v:g}%"),
    _s("strat_b.loop_min_tx_m5", 30, 0, 100000, aliases=("loop txns",), fmt="{v}"),
    _s("strat_b.loop_min_vol_m5_usd", 1000.0, 0, 100_000_000, aliases=("loop volume",), fmt="${v:,.0f}"),
    _s("strat_b.loop_min_buy_ratio", 0.40, 0, 1, aliases=("loop buy ratio",), fmt="{v:g}"),
    _s("strat_b.loop_dead_s", 180, 30, 3600, aliases=("loop dead",), fmt="{v}s"),
    _s("strat_b.loop_max_liq_drop_pct", 50.0, 1, 100, aliases=("loop liq drop",), fmt="{v:g}%"),
    # Strat B2.0 (owner 2026-11-29 4:09 / 4:14 PM CT, t560u, DECISION 100): separate 4H swing strategy on BTC/ETH/SOL,
    # PAPER only. Keys are prefixed "b2 ..." in chat; strat_b2.mode / max_trade_usd / share_pct are protected (force only).
    _s("strat_b2.enabled", True, aliases=("b2", "strat b2", "strategy b2"), fmt="{v}"),
    _s("strat_b2.mode", "PAPER", kind="choice", choices=("PAPER", "LIVE"), aliases=("b2 mode",)),
    _s("strat_b2.app_visible", True, aliases=("b2 app", "show b2")),   # t604u: false = B2.0 tab, card and phone pushes hidden (still runs)
    _s("strat_b2.assets", "BTC,ETH,SOL", kind="str", aliases=("b2 assets",)),
    _s("strat_b2.share_pct", 50.0, 0, 100, aliases=("b2 share",), fmt="{v:g}%"),
    _s("strat_b2.max_trade_usd", 50.0, 1, 50, aliases=("b2 max trade",), fmt="${v:,.2f}"),
    _s("strat_b2.min_trade_usd", 5.0, 1, 50, aliases=("b2 min trade",), fmt="${v:,.2f}"),
    _s("strat_b2.max_open", 3, 1, 3, aliases=("b2 max open",), fmt="{v}"),
    _s("strat_b2.risk_pct", 1.5, 0.1, 5, aliases=("b2 risk",), fmt="{v:g}%"),
    _s("strat_b2.atr_mult", 1.5, 0.5, 5, aliases=("b2 atr",), fmt="{v:g}x"),
    _s("strat_b2.tp1_r", 2.0, 0.5, 10, aliases=("b2 tp1",), fmt="{v:g}R"),
    _s("strat_b2.tp1_frac_pct", 50.0, 10, 100, aliases=("b2 tp1 size",), fmt="{v:g}%"),
    _s("strat_b2.rsi_cross", 42.0, 10, 90, aliases=("b2 rsi",), fmt="{v:g}"),
    _s("strat_b2.vol_mult", 1.2, 0.5, 5, aliases=("b2 volume",), fmt="{v:g}x"),
    _s("strat_b2.pullback_bars", 3, 1, 10, aliases=("b2 pullback bars",), fmt="{v}"),
    _s("strat_b2.funding_max_pct", 0.05, 0.001, 1, aliases=("b2 funding",), fmt="{v:g}%/8h"),
    _s("strat_b2.event_window_h", 2.0, 0, 24, aliases=("b2 event window",), fmt="±{v:g}h"),
    _s("strat_b2.cb_dd_pct", 4.5, 0.5, 50, aliases=("b2 breaker",), fmt="{v:g}%"),
    _s("strat_b2.cb_halt_h", 24.0, 1, 168, aliases=("b2 breaker halt",), fmt="{v:g}h"),
    _s("strat_b2.fg_bear", 25.0, 0, 100, aliases=("b2 bearish at",), fmt="{v:g}"),
    _s("strat_b2.fg_bull", 60.0, 0, 100, aliases=("b2 bullish at",), fmt="{v:g}"),
    _s("strat_b2.fee_pct", 0.1, 0, 5, aliases=("b2 fee",), fmt="{v:g}%"),
    _s("strat_b2.poll_s", 60, 15, 600, aliases=("b2 poll",), fmt="{v}s"),
    _s("strat_b2.eval_delay_s", 60, 0, 1800, aliases=("b2 eval delay",), fmt="{v}s"),
    _s("strat_b2.status_check", True, aliases=("b2 status check",), fmt="{v}"),
    # DECISION 92: Strategy A profile. scanner = the old A (default, restorable); copy = only copy a wallet's trades;
    # hybrid = scanner buys at a tiny fixed PAPER size until the copied wallet buys, then copy it too. Owner command only.
    _s("gmgn.profile", "scanner", kind="choice", choices=("scanner", "copy", "hybrid"), aliases=("a profile", "strategy a profile")),
    _s("gmgn.small_trade_usd", 5.0, 1, 1000, aliases=("a small size", "small trade size"), fmt="${v:,.2f}"),
    _s("gmgn.small_max_open", 2, 1, 20, aliases=("a small max open", "small max open"), fmt="{v}"),
    _s("copy.wallet", "", kind="str", aliases=("copy wallet",)),
    _s("copy.name", "", kind="str", aliases=("copy name",)),
    _s("copy.book_usd", 500.0, 10, 1_000_000, aliases=("copy book",), fmt="${v:,.2f}"),
    _s("copy.min_usd", 10.0, 1, 10000, aliases=("copy min",), fmt="${v:,.2f}"),
    _s("copy.max_usd", 100.0, 1, 10000, aliases=("copy max",), fmt="${v:,.2f}"),
    _s("copy.max_position_usd", 200.0, 1, 100000, aliases=("copy max position",), fmt="${v:,.2f}"),
    _s("copy.max_open", 10, 1, 50, aliases=("copy max open",), fmt="{v}"),
    _s("copy.backstop_pct", 50.0, 1, 99, aliases=("copy backstop", "copy stop"), fmt="-{v:g}%", neg=True),
    _s("copy.poll_s", 3.0, 1, 60, aliases=("copy poll",), fmt="{v:g}s"),
    _s("copy.min_sol", 0.01, 0, 100, aliases=("copy min sol",), fmt="{v:g} SOL"),
    _s("copy.sell_check", True, aliases=("copy sell check",)),
    # owner 5:17 PM CT: flat $20 per copied coin, copy only his first buy of each coin (DECISION 92)
    _s("copy.sizing", "flat", kind="choice", choices=("flat", "fraction"), aliases=("copy sizing",)),
    _s("copy.flat_usd", 20.0, 1, 10000, aliases=("copy size", "copy flat"), fmt="${v:,.2f}"),
    _s("copy.first_buy_only", True, aliases=("copy first buy only",)),
    _s("copy.every_n", 1, 1, 10, aliases=("copy every",), fmt="every {v}"),   # DECISION 94: per coin, copy his 1st, (1+n)th, ... buy of that coin
    # owner 2026-11-20 2:59 PM CT (t496u): a LIVE copy held this long that never reached +gain_pct is sold the first
    # time it is in profit after fees (0 = off). His sells and the -backstop stay as they are.
    _s("copy.profit_timeout_min", 60.0, 0, 10080, aliases=("copy profit timeout", "copy timeout"), fmt="{v:g} min"),
    _s("copy.profit_timeout_gain_pct", 20.0, 1, 1000, aliases=("copy profit timeout gain",), fmt="+{v:g}%"),
    # t511u group buys (A): buy when group.min_buyers watched wallets first-buy a mint within group.window_min
    _s("group.enabled", False, aliases=("group buys",), fmt="{v}"),
    _s("group.wallets", "[]", aliases=("group wallets",), fmt="{v}"),
    _s("group.min_buyers", 2, 2, 10, aliases=("group min buyers",), fmt="{v:g} wallets"),
    _s("group.window_min", 10.0, 1, 120, aliases=("group window",), fmt="{v:g} min"),
    _s("group.flat_usd", 20.0, 1, 50, aliases=("group size",), fmt="${v:g}"),
    _s("group.max_open", 4, 1, 20, aliases=("group max open",), fmt="{v:g}"),
    _s("group.max_tickets_night", 20, 1, 200, aliases=("group tickets",), fmt="{v:g}"),
    _s("group.stop_pct", 35.0, 5, 90, aliases=("group stop",), fmt="-{v:g}%"),
    _s("group.profit_timeout_min", 60.0, 0, 10080, aliases=("group profit timeout",), fmt="{v:g} min"),
    _s("group.profit_timeout_gain_pct", 20.0, 1, 1000, aliases=("group profit timeout gain",), fmt="+{v:g}%"),
    _s("group.dead_min", 180.0, 10, 10080, aliases=("group dead money",), fmt="{v:g} min"),
    _s("group.min_sol", 0.05, 0.001, 100, aliases=("group min sol",), fmt="{v:g} SOL"),
    _s("group.poll_gap_s", 2.0, 0.5, 60, aliases=("group poll gap",), fmt="{v:g}s"),
    # DECISION 99 (owner 2026-11-29 4:03 PM CT, t558u): Strategy A LIVE break-even exit + new-floor buy-back loop (a_loop.py).
    _s("gmgn.loop_enabled", False, aliases=("a loop", "a buy back loop", "strat a loop")),
    _s("gmgn.a_trade_usd", 0.0, 0, 10000, aliases=("a trade size", "strat a size"), fmt="${v:,.2f}"),   # 0 = cap ladder; owner 2026-11-25: A buys B's amounts
    _s("gmgn.a_max_loss_usd", 0.0, 0, 10000, aliases=("a max loss", "a loss limit", "strat a loss limit"), fmt="${v:,.2f}"),   # DECISION 103, 0 = off
    # DECISION 107 (owner t593u): A LIVE skips coins down more than this over 5 min (DexScreener m5; 0 = off), and caps the
    # first A LIVE ticket after each loss-counter start (8 AM CT reset or relaunch) at gmgn.a_first_trade_usd (0 = off).
    _s("gmgn.a_max_m5_drop_pct", 0.0, 0, 100, aliases=("a max m5 drop", "a falling filter"), fmt="{v:g}%"),
    _s("gmgn.a_first_trade_usd", 0.0, 0, 10000, aliases=("a first trade", "a first ticket"), fmt="${v:,.2f}"),
    # DECISION 105: Strat A2.0 (tuned A, B's old slot). a2.mode is protected; LIVE buys go through GmgnTrader.a2_buy (DECISION 106).
    _s("a2.enabled", True, aliases=("a2", "strat a2", "a2.0")),
    _s("a2.mode", "PAPER", kind="choice", choices=("PAPER", "LIVE"), aliases=("a2 mode",)),
    _s("a2.trade_usd", 50.0, 1, 10000, aliases=("a2 size",), fmt="${v:,.2f}"),
    # DECISION 106 (owner t591u): A2.0's share of the real wallet while LIVE (A keeps gmgn.live_wallet_share_pct).
    # While A's daily loss stop is tripped, A2.0 gets 100% (gmgn_trader.share_pct) until the 8 AM CT reset.
    _s("a2.live_wallet_share_pct", 50.0, 0, 100, aliases=("a2 share",), fmt="{v:g}%"),
    # DECISION 111 (owner t609u): A2.0 LIVE ticket = the first tier its free SOL covers (fees, rent, reserve, in-flight buys),
    # else whatever it covers down to a2.min_trade_usd, else skip. The top tier is A2.0's per-trade cap.
    _s("a2.ticket_tiers", "50", kind="str", aliases=("a2 tiers", "a2 ticket tiers")),
    _s("a2.min_trade_usd", 10.0, 1, 1000, aliases=("a2 min ticket",), fmt="${v:,.2f}"),
    # DECISION 113 (owner t614u/t615u): A2.0 stops new LIVE buys for the day at this realized loss (0 = off). a2_kill.py
    _s("a2.max_loss_usd", 0.0, 0, 10000, aliases=("a2 loss limit", "a2 max loss"), fmt="${v:,.2f}"),
    # DECISION 122 (owner t653u): tonight-only resume kill. 0 = off. When a2_kill_resume_night matches the current
    # night, new buys are allowed even if the $150 daily kill already tripped; realized net of rows closed at or after
    # a2_kill_resume_since is compared to this limit. Expires at the 8 AM CT night change; the $150 daily kill returns.
    _s("a2.resume_loss_usd", 0.0, 0, 10000, aliases=("a2 resume loss", "a2 resume kill"), fmt="${v:,.2f}"),
    # DECISION 116 (owner t632u): at this realized A2.0 LIVE net loss the ticket drops to a2.stepdown_ticket_usd until 8 AM CT
    _s("a2.stepdown_loss_usd", 0.0, 0, 10000, aliases=("a2 stepdown loss",), fmt="${v:,.2f}"),
    _s("a2.stepdown_ticket_usd", 50.0, 1, 10000, aliases=("a2 stepdown ticket",), fmt="${v:,.2f}"),
    # DECISION 117 (owner t637u): separate GMGN server-side limit stop at -X% from the market fill, placed N s after an A2.0 LIVE buy. 0 = off
    _s("a2.gmgn_stop_pct", 0.0, 0, 90, aliases=("a2 gmgn stop",), fmt="-{v:g}%", neg=True),
    _s("a2.gmgn_stop_delay_s", 180, 0, 3600, aliases=("a2 gmgn stop delay",), fmt="{v}s"),  # DECISION 119: 120s -> 180s
    # DECISION 120 (owner t644s2129): sell this fraction of an A2.0 LIVE bag once, the first time price is +X% vs desk entry. 0% = off
    _s("a2.partial_tp_pct", 0.0, 0, 1000, aliases=("a2 partial tp", "a2 take profit"), fmt="+{v:g}%"),
    _s("a2.partial_tp_frac", 0.5, 0.05, 0.95, aliases=("a2 partial frac", "a2 take profit frac"), fmt="{v:.0%}"),
    # DECISION 121 (owner t649u): A2.0 LIVE adaptive bounce-aware stop. Off until armed; a -$100 realized budget
    # auto-disables it. Never changes the $150 daily kill. p_min / widen / budget are protected.
    _s("a2.adaptive_stop_enabled", False, aliases=("a2 adaptive", "a2 smart stop")),
    _s("a2.adaptive_p_min", 0.70, 0.5, 0.99, aliases=("a2 adaptive p", "a2 bounce p"), fmt="{v:g}"),
    _s("a2.adaptive_widen_pct", 30.0, 16, 39, aliases=("a2 adaptive widen",), fmt="-{v:g}%", neg=True),
    _s("a2.adaptive_budget_usd", 100.0, 0, 10000, aliases=("a2 adaptive budget",), fmt="${v:,.2f}"),
    _s("a2.max_open", 4, 1, 20, aliases=("a2 max open",), fmt="{v}"),
    _s("a2.min_m5_pct", -5.0, -100, 1000, aliases=("a2 min m5",), fmt="{v:+g}%"),
    _s("a2.min_liq_usd", 12000.0, 0, 100_000_000, aliases=("a2 min liq",), fmt="${v:,.0f}"),
    # DECISION 115 (owner-chat t618u): A2.0 rug filters on the Auditor's own numbers at signal time. 0 = off. Missing data = fail open + log.
    _s("a2.max_bundle_pct", 5.0, 0, 100, aliases=("a2 max bundle", "a2 bundle limit"), fmt="{v:g}%"),
    _s("a2.max_dev_pct", 0.0, 0, 100, aliases=("a2 max dev",), fmt="{v:g}%"),
    _s("a2.max_m5_pct", 0.0, 0, 100000, aliases=("a2 max m5", "a2 max pump"), fmt="+{v:g}%"),
    _s("a2.stop_pct", 15.0, 1, 90, aliases=("a2 stop",), fmt="-{v:g}%", neg=True),
    _s("a2.grace_s", 180, 0, 3600, aliases=("a2 grace",), fmt="{v}s"),  # DECISION 119: A2.0 desk stop arms at 180s (A and S1 keep their own 120s keys)
    _s("a2.floor_pct", 40.0, 5, 95, aliases=("a2 floor",), fmt="-{v:g}%", neg=True),
    _s("a2.trail_start_pct", 20.0, 0, 1000, aliases=("a2 trail start",), fmt="+{v:g}%"),
    _s("a2.trail_pct", 15.0, 1, 90, aliases=("a2 trail",), fmt="{v:g}%"),
    _s("a2.trail_floor_pct", 5.0, -50, 1000, aliases=("a2 trail floor",), fmt="+{v:g}%"),
    _s("a2.max_hold_min", 15.0, 0, 1440, aliases=("a2 max hold",), fmt="{v:g}m"),
    _s("a2.slip_pct", 2.0, 0, 50, aliases=("a2 slippage",), fmt="{v:g}%"),
    _s("a2.poll_s", 5.0, 2, 120, aliases=("a2 poll",), fmt="{v:g}s"),
    # DECISION 118 (owner-chat t641u): Strat A PAPER track 'S1 no-chase 60s' (strat_a_s1.py, own table, PAPER only)
    _s("a.s1_enabled", False, aliases=("a s1", "a no chase")),
    _s("a.retired", False, aliases=("a retired", "retire a")),   # DECISION 129: Strat A paper retired; its slot is Hot Dip
    _s("a.s1_delay_s", 60, 10, 600, aliases=("a s1 delay",), fmt="{v}s"),
    _s("a.s1_max_up_pct", 0.0, -50, 100, aliases=("a s1 max up",), fmt="{v:+g}%"),
    _s("a.s1_min_liq_usd", 12000.0, 0, 100_000_000, aliases=("a s1 min liq",), fmt="${v:,.0f}"),
    _s("a.s1_max_mc_usd", 300000.0, 0, 1_000_000_000, aliases=("a s1 max mc",), fmt="${v:,.0f}"),
    _s("a.s1_max_bundle_pct", 5.0, 0, 100, aliases=("a s1 max bundle",), fmt="{v:g}%"),
    _s("a.s1_trade_usd", 75.0, 1, 10000, aliases=("a s1 trade",), fmt="${v:,.2f}"),
    _s("a.s1_stepdown_loss_usd", 100.0, 0, 10000, aliases=("a s1 stepdown loss",), fmt="${v:,.2f}"),
    _s("a.s1_stepdown_ticket_usd", 50.0, 1, 10000, aliases=("a s1 stepdown ticket",), fmt="${v:,.2f}"),
    _s("a.s1_max_loss_usd", 150.0, 0, 100000, aliases=("a s1 max loss",), fmt="${v:,.2f}"),
    _s("a.s1_backstop_pct", 40.0, 0, 95, aliases=("a s1 backstop",), fmt="-{v:g}%", neg=True),
    _s("a.s1_gstop_pct", 15.0, 0, 90, aliases=("a s1 gmgn stop",), fmt="-{v:g}%", neg=True),
    _s("a.s1_gstop_delay_s", 120, 0, 3600, aliases=("a s1 gmgn stop delay",), fmt="{v}s"),
    _s("a.s1_stop_pct", 15.0, 1, 90, aliases=("a s1 stop",), fmt="-{v:g}%", neg=True),
    _s("a.s1_grace_s", 120, 0, 3600, aliases=("a s1 grace",), fmt="{v}s"),
    _s("a.s1_floor_pct", 40.0, 5, 95, aliases=("a s1 floor",), fmt="-{v:g}%", neg=True),
    _s("a.s1_trail_start_pct", 20.0, 0, 1000, aliases=("a s1 trail start",), fmt="+{v:g}%"),
    _s("a.s1_trail_pct", 15.0, 1, 90, aliases=("a s1 trail",), fmt="{v:g}%"),
    _s("a.s1_trail_floor_pct", 5.0, -50, 1000, aliases=("a s1 trail floor",), fmt="+{v:g}%"),
    _s("a.s1_max_hold_min", 15.0, 0, 1440, aliases=("a s1 max hold",), fmt="{v:g}m"),
    _s("a.s1_slip_pct", 2.0, 0, 50, aliases=("a s1 slippage",), fmt="{v:g}%"),
    _s("a.s1_poll_s", 5.0, 2, 120, aliases=("a s1 poll",), fmt="{v:g}s"),
    # DECISION 125 (owner t663u "Send it live on real money"): Wide Dip, surge-coin consolidation breakout (strat_f.py).
    # Entries/exits match /workspace/stopbt wr_steady "mc>=1M | no steady filter | stop30@60s hold120 TP15".
    # f.enabled is the off switch: protected (owner command, force) but hot-loaded (config.HOTLOAD_PROTECTED).
    _s("f.enabled", False, aliases=("strat f",)),
    _s("f.mode", "PAPER", kind="choice", choices=("PAPER", "LIVE"), aliases=("f mode",)),
    _s("f.trade_usd", 100.0, 1, 10000, aliases=("f size", "f ticket"), fmt="${v:,.2f}"),  # DECISION 132
    _s("f.ticket_tiers", "100,60,40", kind="str", aliases=("f tiers", "f ticket tiers")),         # DECISION 132: wallet steps under the liq ticket
    _s("f.min_trade_usd", 10.0, 1, 1000, aliases=("f min ticket",), fmt="${v:,.2f}"),
    # DECISION 133 (owner t717s2471): ticket = min(max_trade_usd, liq_pct_size% of liq_est); 0 pct falls back to f.liq_tiers
    _s("f.liq_pct_size", 0.1, 0, 10, aliases=("f liq pct", "f liq size pct"), fmt="{v:g}%"),
    _s("f.max_trade_usd", 200.0, 0, 10000, aliases=("f max trade", "f max ticket"), fmt="${v:,.2f}"),
    # DECISION 132 (owner t710u): leftover band tickets, used only when f.liq_pct_size is 0
    _s("f.liq_tiers", "100000:100,75000:60,0:40", kind="str", aliases=("f liq tiers", "f liquidity tiers")),
    _s("f.max_loss_usd", 100.0, 0, 10000, aliases=("f loss limit", "f max loss"), fmt="${v:,.2f}"),  # DECISION 132: $100 daily kill; 0 = off; 8 AM-8 AM CT
    _s("f.max_open", 3, 1, 20, aliases=("f max open",), fmt="{v}"),
    _s("f.max_tickets_night", 40, 1, 500, aliases=("f tickets",), fmt="{v}"),
    _s("f.live_wallet_share_pct", 100.0, 0, 100, aliases=("f share",), fmt="{v:g}%"),
    _s("f.watch_h", 6.0, 0.5, 48, aliases=("f watch",), fmt="{v:g}h"),
    _s("f.min_mc_usd", 1_000_000.0, 0, 1e12, aliases=("f min mc",), fmt="${v:,.0f}"),   # DECISION 131 (t708u): $1M
    _s("f.max_mc_usd", 100_000_000.0, 0, 1e12, aliases=("f max mc",), fmt="${v:,.0f}"),
    _s("f.min_liq_usd", 50_000.0, 0, 1e12, aliases=("f min liq",), fmt="${v:,.0f}"),
    _s("f.max_top10_pct", 50.0, 0, 100, aliases=("f max top10",), fmt="{v:g}%"),
    _s("f.max_bundle_pct", 15.0, 0, 100, aliases=("f max bundle",), fmt="{v:g}%"),
    _s("f.min_age_min", 15.0, 0, 100000, aliases=("f min age",), fmt="{v:g}m"),
    _s("f.rise_pct", 15.0, 0, 10000, aliases=("f rise",), fmt="+{v:g}%"),
    _s("f.rise_win_min", 60, 5, 1440, aliases=("f rise window",), fmt="{v}m"),
    _s("f.pull_pct", 5.0, 0, 90, aliases=("f pullback",), fmt="{v:g}%"),
    _s("f.brk_win_min", 15, 4, 240, aliases=("f breakout window",), fmt="{v}m"),
    _s("f.vol_x", 1.5, 0, 100, aliases=("f volume x",), fmt="{v:g}x"),
    _s("f.buy_share", 0.5, 0, 1, aliases=("f up share",), fmt="{v:g}"),
    _s("f.cooldown_s", 3600, 0, 86400, aliases=("f cooldown",), fmt="{v}s"),
    _s("f.cooldown_after_loss_only", False, aliases=("f cooldown after loss", "f cooldown after loss only")),  # DECISION 136 (t741u): after a TP, re-enter immediately; 1h cooldown only after a losing exit
    _s("f.tp_pct", 12.0, 1, 1000, aliases=("f tp", "f take profit"), fmt="+{v:g}%"),  # DECISION 131 (t708u / t706s2417): +12%
    _s("f.tp_backup_s", 4.0, 0, 120, aliases=("f tp backup",), fmt="{v:g}s"),
    _s("f.stop_pct", 40.0, 1, 90, aliases=("f stop",), fmt="-{v:g}%", neg=True),
    _s("f.stop_confirm_s", 60, 0, 3600, aliases=("f stop confirm",), fmt="{v}s"),
    _s("f.backstop_pct", 60.0, 5, 95, aliases=("f backstop",), fmt="-{v:g}%", neg=True),
    _s("f.max_hold_min", 120.0, 1, 1440, aliases=("f max hold",), fmt="{v:g}m"),
    _s("f.gecko_rpm", 20, 1, 30, aliases=("f gecko rpm",), fmt="{v}/min"),
    _s("f.max_signal_age_s", 90, 30, 600, aliases=("f signal age",), fmt="{v}s"),
    # DECISION 145: refuse a Wide Dip / Hot Dip buy when detect lag is already over this (0 = off).
    # Not the same as f.max_signal_age_s (90s stale-bar check).
    _s("f.max_detect_lag_s", 15, 0, 600, aliases=("f max detect lag", "wide dip max detect lag"), fmt="{v:g}s"),
    _s("f.max_entry_slip_pct", 4.0, 0, 50, aliases=("f entry slippage", "f max slippage"), fmt="{v:g}%"),   # DECISION 127: 0 = off
    _s("f.swap_slippage_pct", 3, 1, 50, aliases=("f swap slippage",), fmt="{v:g}%"),                        # DECISION 127: on-chain abort; DECISION 134: 6 -> 3
    _s("f.prearm", True, aliases=("f prearm",)),                                                             # DECISION 127: decide at the close
    # DECISION 134 (owner t726u): signal from 1m bars built off the pool websocket (wsbars.py). off | shadow (log only) | live.
    _s("f.ws_detect", "off", kind="choice", choices=("off", "shadow", "live"), aliases=("f ws detect", "f ws")),
    _s("f.ws_confirm_s", 10.0, 0, 10, aliases=("f ws confirm",), fmt="{v:g}s"),          # uncalibrated volume: wait this long for Gecko's
    _s("f.ws_vol_margin_pct", 25.0, 0, 90, aliases=("f ws vol margin",), fmt="{v:g}%"),  # calibrated ws volume is cut by this before the gates
    _s("f.min_atr_pct", 0.0, 0, 100, aliases=("f min atr", "f atr"), fmt="{v:g}%"),          # DECISION 129: 0 = off (Wide Dip); Hot Dip 5
    _s("f.liq_source", "est", kind="choice", choices=("est", "dex"), aliases=("f liq source",)),   # DECISION 129: est = backtest estimate
    _s("gmgn.loop_tp_pct", 0.0, 0, 1000, aliases=("a take profit", "a loop tp"), fmt="+{v:g}%"),          # DECISION 104, 0 = off
    _s("gmgn.loop_stale_min", 0.0, 0, 1440, aliases=("a stale", "a loop stale"), fmt="{v:g}m"),            # DECISION 104, 0 = off
    _s("gmgn.loop_stale_gain_pct", 0.0, -100, 1000, aliases=("a stale gain",), fmt="{v:+g}%"),
    _s("gmgn.loop_max_hold_min", 0.0, 0, 1440, aliases=("a max hold", "a loop max hold"), fmt="{v:g}m"),   # DECISION 104, 0 = off
    _s("gmgn.paper_slip_pct", 0.0, 0, 50, aliases=("a paper slippage", "paper slippage"), fmt="{v:g}%"),  # DECISION 104: >0 also charges priority+tip
    _s("gmgn.loop_lock_pct", 3.0, 0, 100, aliases=("a loop lock",), fmt="+{v:g}%"),
    _s("gmgn.loop_stop_pct", 15.0, 0.5, 50, aliases=("a loop stop",), fmt="-{v:g}%", neg=True),
    _s("gmgn.loop_stop_grace_s", 120, 0, 3600, aliases=("a loop grace",), fmt="{v}s"),
    _s("gmgn.loop_dip_pct", 12.0, 1, 90, aliases=("a loop dip",), fmt="-{v:g}%", neg=True),
    _s("gmgn.loop_floor_hold_s", 120, 5, 3600, aliases=("a loop floor hold",), fmt="{v}s"),
    _s("gmgn.loop_floor_bounce_pct", 5.0, 0, 100, aliases=("a loop bounce",), fmt="+{v:g}%"),
    _s("gmgn.loop_floor_chase_pct", 8.0, 0.5, 100, aliases=("a loop chase",), fmt="+{v:g}%"),
    _s("gmgn.loop_better_pct", 5.0, 0, 90, aliases=("a loop better",), fmt="{v:g}%"),
    _s("gmgn.loop_max_reentries", 3, 0, 10, aliases=("a loop max", "a max buy backs"), fmt="{v}"),
    _s("gmgn.loop_hard_floor_pct", 40.0, 5, 95, aliases=("a loop hard floor",), fmt="-{v:g}%", neg=True),
    _s("gmgn.loop_watch_min", 60, 5, 1440, aliases=("a loop watch",), fmt="{v}m"),
    _s("gmgn.loop_active_window_s", 300, 30, 3600, aliases=("a loop window",), fmt="{v}s"),
    _s("gmgn.loop_min_range_pct", 10.0, 0, 1000, aliases=("a loop range",), fmt="{v:g}%"),
    _s("gmgn.loop_min_tx_m5", 30, 0, 100000, aliases=("a loop txns",), fmt="{v}"),
    _s("gmgn.loop_min_vol_m5_usd", 1000.0, 0, 100_000_000, aliases=("a loop volume",), fmt="${v:,.0f}"),
    _s("gmgn.loop_min_buy_ratio", 0.40, 0, 1, aliases=("a loop buy ratio",), fmt="{v:g}"),
    _s("gmgn.loop_dead_s", 180, 30, 3600, aliases=("a loop dead",), fmt="{v}s"),
    _s("gmgn.loop_max_liq_drop_pct", 50.0, 1, 100, aliases=("a loop liq drop",), fmt="{v:g}%"),
    _s("gmgn.loop_poll_s", 10.0, 3, 120, aliases=("a loop poll",), fmt="{v:g}s"),
]
# DECISION 129 (owner t678u + t681u, Dec 2 2026): Hot Dip, a second Wide Dip engine in Strat A's old slot. Every f.* key
# gets an hd.* twin with Hot Dip's own default (never Wide Dip's live values): mc $300k-$100M, DexScreener liquidity
# $100k+, 30-bar ATR >= 7%, TP +12% (DECISION 131), the V1 stops, ticket 0.1% of liq_est capped at $200 min $10 (DECISION 133), max 3 open, its own $100 daily kill (DECISION 132).
HD_DEFAULTS = {"enabled": False, "mode": "PAPER", "trade_usd": 100.0, "ticket_tiers": "100,40", "min_trade_usd": 10.0,
               "liq_tiers": "0:100", "liq_pct_size": 0.1, "max_trade_usd": 200.0, "max_loss_usd": 100.0, "max_open": 3, "max_tickets_night": 40, "live_wallet_share_pct": 100.0,
               "watch_h": 6.0, "min_mc_usd": 300_000.0, "max_mc_usd": 100_000_000.0, "min_liq_usd": 100_000.0,
               "max_top10_pct": 50.0, "max_bundle_pct": 15.0, "min_age_min": 15.0, "rise_pct": 15.0, "rise_win_min": 60,
               "pull_pct": 5.0, "brk_win_min": 15, "vol_x": 1.5, "buy_share": 0.5, "cooldown_s": 3600, "cooldown_after_loss_only": False, "tp_pct": 12.0,
               "tp_backup_s": 4.0, "stop_pct": 40.0, "stop_confirm_s": 60, "backstop_pct": 60.0, "max_hold_min": 120.0,
               "gecko_rpm": 20, "max_signal_age_s": 90, "max_entry_slip_pct": 4.0, "swap_slippage_pct": 3, "prearm": True,
               "min_atr_pct": 7.0, "liq_source": "dex"}


def _hd_alias(a: str) -> str:
    return "hot dip" if a == "strat f" else ("hd " + a[2:]) if a.startswith("f ") else "hd " + a


for _fs in [x for x in SPECS if x.key.startswith("f.")]:
    _k = _fs.key[2:]
    SPECS.append(Spec("hd." + _k, HD_DEFAULTS.get(_k, _fs.default), _fs.lo, _fs.hi, _fs.kind, _fs.choices,
                      tuple(_hd_alias(a) for a in _fs.aliases), _fs.fmt, _fs.neg))
# DECISION 138 (owner t762s2649 / t763u): Quick Flip, LIVE. qf.* twins of the f.* keys (same engine path as Hot Dip) with its own numbers.
QF_DEFAULTS = {"enabled": False, "mode": "PAPER", "trade_usd": 10.0, "ticket_tiers": "10", "min_trade_usd": 10.0,
               "liq_tiers": "0:10", "liq_pct_size": 0.0, "max_trade_usd": 10.0, "max_loss_usd": 0.0, "max_open": 5, "max_tickets_night": 300,
               "live_wallet_share_pct": 100.0, "min_mc_usd": 9_000.0, "max_mc_usd": 30_000.0, "min_liq_usd": 0.0,
               "tp_pct": 15.0, "tp_backup_s": 4.0, "stop_pct": 100.0, "stop_confirm_s": 60, "backstop_pct": 95.0,
               "max_hold_min": 10.0, "max_signal_age_s": 120, "max_entry_slip_pct": 5.0, "swap_slippage_pct": 5,
               "prearm": False, "ws_detect": "off", "cooldown_s": 0, "cooldown_after_loss_only": False,
               "max_detect_lag_s": 0}


def _qf_alias(a: str) -> str:
    return "quick flip" if a == "strat f" else ("qf " + a[2:]) if a.startswith("f ") else "qf " + a


for _fs in [x for x in SPECS if x.key.startswith("f.")]:
    _k = _fs.key[2:]
    _hi = 100 if _k == "stop_pct" else _fs.hi
    SPECS.append(Spec("qf." + _k, QF_DEFAULTS.get(_k, _fs.default), _fs.lo, _hi, _fs.kind, _fs.choices,
                      tuple(_qf_alias(a) for a in _fs.aliases), _fs.fmt, _fs.neg))
SPECS += [
    _s("qf.delay_min", 5.0, 0, 120, aliases=("qf delay",), fmt="{v:g}m"),                 # entry = max(first_seen, migration + this)
    _s("qf.budget_usd", 50.0, 0, 10000, aliases=("qf budget",), fmt="${v:,.2f}"),         # max open cost at once
    _s("qf.loss_stop_usd", 50.0, 0, 10000, aliases=("qf loss stop",), fmt="${v:,.2f}"),   # realized loss since last re-enable stops buys
    _s("qf.dip_reserve_usd", 200.0, 0, 100000, aliases=("qf dip reserve",), fmt="${v:,.2f}"),   # free wallet kept for Hot / Wide Dip
    _s("qf.min_sol_reserve_usd", 2000.0, 0, 1000000, aliases=("qf min sol reserve",), fmt="${v:,.2f}"),   # DECISION 139: SOL-side pool reserve needed to buy
    # DECISION 147 (owner t828u/t829u): first-cross watch. 0 = off (old one-shot check at decision time); N>0 = keep watching a coin
    # that is outside the band at decision time and buy the FIRST time its market cap is inside the band, until migration + N minutes.
    _s("qf.watch_max_min", 0.0, 0, 115, aliases=("qf watch",), fmt="{v:g}m"),
    # DECISION 149 (owner t831u-t833u): at the max hold, a trade between -N% and break-even (after fees) keeps holding until it is in profit
    # after fees or worse than -N%. 0 = old behavior (sell at the max hold whatever the P&L). Hot-loaded (read every tick).
    _s("qf.time_exit_hold_band_pct", 0.0, 0, 95, aliases=("qf hold band", "qf time exit hold band"), fmt="{v:g}%"),
    # DECISION 152 (owner t844u, T834 best cell): trailing take-profit. When the live pool price first reaches +arm% over the entry cost basis
    # the desk stops selling at qf.tp_pct and arms a trail: sell when the price falls trail% below the running peak, but never below the
    # arm level (floor). Either one 0 = off = the old fixed take-profit at qf.tp_pct (resting GMGN profit_stop + desk backup). Hot-loaded.
    _s("qf.trail_arm_pct", 0.0, 0, 1000, aliases=("qf trail arm", "qf trail start"), fmt="+{v:g}%"),
    _s("qf.trail_pct", 10.0, 0, 90, aliases=("qf trail", "qf trail pct"), fmt="{v:g}%"),
    # DECISION 154 (owner t861u / t865u): skip a Quick Flip buy when the same normalized name or symbol has an
    # open, sell-frozen, or losing Quick Flip trade in this many hours. 0 = off. Hot-loaded.
    _s("qf.name_guard_hours", 24.0, 0, 168, aliases=("qf name guard", "qf name guard hours"), fmt="{v:g}h"),
    # DECISION 155 (owner t871u): desk-wide pre-buy guards for Wide Dip, Hot Dip and Quick Flip (buy_guard.py). Protected, hot-loaded.
    # Blocked pool types / creator wallets: comma lists, "none" = empty. Round trip: buy-quote then sell-quote on Jupiter (not the GMGN gate); 0 = off.
    _s("desk.blocked_pools", "fluxbeam", kind="str", aliases=("blocked pools", "block pools")),
    _s("desk.blocked_creators", "9xktsfVwZqWfCFYusFpWvYZYU9MZJXfPaYqYco3ckZyg", kind="str", aliases=("blocked creators", "block creators")),
    _s("desk.min_roundtrip_pct", 80.0, 0, 100, aliases=("min roundtrip", "roundtrip pct", "min round trip"), fmt="{v:g}%"),   # 0 = off
    _s("desk.roundtrip_timeout_s", 3.0, 0.5, 10, aliases=("roundtrip timeout", "round trip timeout"), fmt="{v:g}s"),
    # DECISION 157 (owner t890s3262): Wide Dip / Hot Dip skip a buy when the signal price is within this % of the coin's all-time
    # high (T873 near-ATH rule: price >= ATH x (1 - pct/100)). 0 = off. Protected, hot-loaded. See near_ath.py.
    _s("desk.near_ath_skip_pct", 10.0, 0, 50, aliases=("near ath skip", "near ath", "ath skip pct", "near all time high"), fmt="{v:g}%"),   # 0 = off
]
# DECISION 156 (owner t881u / t881s3216): Young Coin LIVE in place of Quick Flip. yc.* twins of the f.* keys (same engine path as
# Hot Dip / Quick Flip, a_kind 'yc'); entries come from young_coin.py's signal (young_coin_live.py), exits are the paper rules:
# TP +12% (resting GMGN take-profit + desk backup), stop -40% confirmed 60 s, -60% floor = GMGN backstop, 120 min max hold.
# $10 flat, max 3 open (the paper book's max), daily loss kill $50 (8 AM CT), max 4% over the signal price (the paper guard).
# Defaults are OFF / PAPER: going live is an owner command (force=True).
YC_DEFAULTS = {"enabled": False, "mode": "PAPER", "trade_usd": 10.0, "ticket_tiers": "10", "min_trade_usd": 10.0,
               "liq_tiers": "0:10", "liq_pct_size": 0.0, "max_trade_usd": 10.0, "max_loss_usd": 50.0, "max_open": 3, "max_tickets_night": 300,
               "live_wallet_share_pct": 100.0, "min_mc_usd": 0.0, "max_mc_usd": 1e12, "min_liq_usd": 30_000.0,
               "tp_pct": 12.0, "tp_backup_s": 4.0, "stop_pct": 40.0, "stop_confirm_s": 60, "backstop_pct": 60.0,
               "max_hold_min": 120.0, "max_signal_age_s": 180, "max_entry_slip_pct": 4.0, "swap_slippage_pct": 5,
               "prearm": False, "ws_detect": "off", "cooldown_s": 0, "cooldown_after_loss_only": False,
               "max_detect_lag_s": 0}


def _yc_alias(a: str) -> str:
    return "young coin" if a == "strat f" else ("yc " + a[2:]) if a.startswith("f ") else "yc " + a


for _fs in [x for x in SPECS if x.key.startswith("f.")]:
    _k = _fs.key[2:]
    _hi = 100 if _k == "stop_pct" else (1e12 if _k == "max_mc_usd" else _fs.hi)
    _lo = 0 if _k in ("min_mc_usd", "min_liq_usd") else _fs.lo
    SPECS.append(Spec("yc." + _k, YC_DEFAULTS.get(_k, _fs.default), _lo, _hi, _fs.kind, _fs.choices,
                      tuple(_yc_alias(a) for a in _fs.aliases), _fs.fmt, _fs.neg))
SPECS += [
    _s("yc.dip_reserve_usd", 100.0, 0, 100000, aliases=("yc dip reserve",), fmt="${v:,.2f}"),   # free wallet kept for Hot / Wide Dip (DECISION 168: $200 -> $100, owner t925s3528)
    # DECISION 174 (owner t973u): 0 = off. Original Young Coin paper does not run the DexScreener-vs-pool gap check.
    # Leaves gmgn.max_dex_pool_diff_pct (30) unchanged for every other strategy.
    _s("yc.max_dex_pool_diff_pct", 0.0, 0, 100, aliases=("yc dex pool diff", "yc max dex pool diff"), fmt="{v:g}%"),
]
# DECISION 167 (owner t920u "Put aggressive live next to yc"): YC Aggressive LIVE. yca.* twins of the yc.* keys, same engine path
# (a_kind 'yca'), same exits / guards / $10 ticket / $200 dip reserve as live Young Coin; its own $50 daily loss kill and max open 8.
# Entries come from yc_variants.py's YC Aggressive gate (liquidity >= $20k, buy share >= 50%, 2-10 min after migration, no surge)
# handed to yc_aggressive_live.py. Defaults are OFF / PAPER: going live is the owner command (force=True, source owner-chat t920u).
YCA_DEFAULTS = {**YC_DEFAULTS, "min_liq_usd": 20_000.0, "max_open": 8}


def _yca_alias(a: str) -> str:
    return "yc aggressive" if a == "strat f" else ("yca " + a[2:]) if a.startswith("f ") else "yca " + a


for _fs in [x for x in SPECS if x.key.startswith("f.")]:
    _k = _fs.key[2:]
    _hi = 100 if _k == "stop_pct" else (1e12 if _k == "max_mc_usd" else _fs.hi)
    _lo = 0 if _k in ("min_mc_usd", "min_liq_usd") else _fs.lo
    SPECS.append(Spec("yca." + _k, YCA_DEFAULTS.get(_k, _fs.default), _lo, _hi, _fs.kind, _fs.choices,
                      tuple(_yca_alias(a) for a in _fs.aliases), _fs.fmt, _fs.neg))
SPECS += [
    _s("yca.dip_reserve_usd", 100.0, 0, 100000, aliases=("yca dip reserve",), fmt="${v:,.2f}"),   # same $100 (DECISION 168, was $200) kept for Hot / Wide Dip as live Young Coin
]
# Only changeable with force=True: desk.mode/gmgn.mode via paper|live commands, caps via the owner's
# Telegram 'cap ...' + 'CONFIRM CAP', gate only by a recorded owner rule change.
CAP_KEYS = ("gmgn.cap_trade_usd", "gmgn.step_trade_usd", "gmgn.max_tickets_night", "gmgn.fallback_trade_usd", "gmgn.min_trade_usd", "gmgn.max_open")
PROTECTED = {"desk.mode", "gmgn.mode", "gmgn.live_gate_h", "strat_b.mode", *CAP_KEYS,
             # DECISION 71: wallet split + B's own LIVE caps are money limits too (owner command, force=True)
             "gmgn.live_wallet_share_pct", "strat_b.live_wallet_share_pct", "strat_b.live_max_open", "strat_b.live_max_tickets_night",
             "gmgn.profile", "strat_b2.mode", "strat_b2.max_trade_usd", "strat_b2.share_pct"}   # strat_b.mode: PAPER|LIVE, owner command only (DECISION 66)
PROTECTED |= {"gmgn.loop_enabled", "gmgn.a_trade_usd"}   # DECISION 99: A LIVE loop switch + A ticket are money settings
PROTECTED |= {"gmgn.a_max_loss_usd", "a2.mode", "a2.trade_usd"}   # DECISION 103: A real-money loss kill switch
PROTECTED |= {"a2.live_wallet_share_pct"}   # DECISION 106: A2.0 LIVE wallet share
PROTECTED |= {"gmgn.a_max_m5_drop_pct", "gmgn.a_first_trade_usd"}   # DECISION 107: A falling filter + first-ticket cap
PROTECTED |= {"f.ticket_tiers", "f.min_trade_usd", "f.liq_tiers", "f.min_mc_usd", "f.min_liq_usd"}   # DECISION 126: Wide Dip tiered ticket
PROTECTED |= {"a2.ticket_tiers", "a2.min_trade_usd"}   # DECISION 111: A2.0 LIVE tiered ticket
PROTECTED |= {"a2.max_loss_usd"}   # DECISION 113: A2.0 daily real-money loss kill
PROTECTED |= {"a2.resume_loss_usd"}   # DECISION 122: A2.0 tonight-only resume kill
PROTECTED |= {"a2.stepdown_loss_usd", "a2.stepdown_ticket_usd"}   # DECISION 116: A2.0 automatic ticket step-down
PROTECTED |= {"a2.gmgn_stop_pct", "a2.gmgn_stop_delay_s"}   # DECISION 117 / 119: A2.0 GMGN -15% stop at 180s
PROTECTED |= {"a2.partial_tp_pct", "a2.partial_tp_frac"}   # DECISION 120: A2.0 LIVE sell 50% at +25%
PROTECTED |= {"a2.adaptive_stop_enabled", "a2.adaptive_p_min", "a2.adaptive_widen_pct", "a2.adaptive_budget_usd"}  # DECISION 121
PROTECTED |= {"f.enabled", "f.mode", "f.trade_usd", "f.max_loss_usd", "f.max_open", "f.max_tickets_night",
              "f.live_wallet_share_pct", "f.stop_pct", "f.tp_pct", "f.backstop_pct", "f.max_hold_min",
              "f.max_entry_slip_pct", "f.swap_slippage_pct", "f.prearm",
              "f.ws_detect", "f.ws_confirm_s", "f.ws_vol_margin_pct"}   # DECISION 125: Wide Dip LIVE money settings
HOTLOAD_PROTECTED = {"f.enabled", "f.ws_detect"}   # DECISION 125: protected, but the running desk picks it up without a restart (off switch)
PROTECTED |= {"f.min_atr_pct", "f.liq_source"}   # DECISION 129: entry gates are money settings too
PROTECTED |= {"hd." + k[2:] for k in PROTECTED if k.startswith("f.")}   # DECISION 129: Hot Dip's twins are protected like Wide Dip's
HOTLOAD_PROTECTED = HOTLOAD_PROTECTED | {"hd.enabled", "hd.ws_detect"}                 # DECISION 129: Hot Dip off switch, picked up live
PROTECTED |= {"f.liq_pct_size", "f.max_trade_usd", "hd.liq_pct_size", "hd.max_trade_usd"}  # DECISION 133: liq-proportional ticket
PROTECTED |= {"f.cooldown_after_loss_only", "hd.cooldown_after_loss_only"}  # DECISION 136: TP-only re-entry, owner t741u
HOTLOAD_PROTECTED = HOTLOAD_PROTECTED | {"f.cooldown_after_loss_only", "hd.cooldown_after_loss_only"}
PROTECTED |= {"f.max_detect_lag_s", "hd.max_detect_lag_s"}  # DECISION 145: detect-lag buy cap
HOTLOAD_PROTECTED = HOTLOAD_PROTECTED | {"f.max_detect_lag_s", "hd.max_detect_lag_s"}
PROTECTED |= {x.key for x in SPECS if x.key.startswith("qf.")}   # DECISION 138: every Quick Flip setting is a money setting
HOTLOAD_PROTECTED = HOTLOAD_PROTECTED | {"qf.enabled", "qf.time_exit_hold_band_pct", "qf.trail_arm_pct", "qf.trail_pct", "qf.name_guard_hours"}            # DECISION 138 / 154: off switch and name guard picked up live
PROTECTED |= {x.key for x in SPECS if x.key.startswith("yc.")}   # DECISION 156: every Young Coin LIVE setting is a money setting
HOTLOAD_PROTECTED = HOTLOAD_PROTECTED | {"yc.enabled"}                   # DECISION 156: off switch picked up live
# DECISION 170 (owner t939u): Copy A7NPQ, live copy of one public wallet. cpy.* twins of the yc.* keys (same f_buy path, a_kind 'cpy').
# Ticket = cpy.pct of his SOL spend clamped cpy.min_usd..cpy.max_usd; no take-profit (cpy.no_tp): it sells when he sells; stop -40% / 60 s,
# GMGN -60% floor, 120 min max hold. Own $25 daily loss kill (8 AM CT), max 5 open, $100 dip reserve. Defaults OFF / PAPER; live = owner command (force=True).
CPY_DEFAULTS = {**YC_DEFAULTS, "trade_usd": 8.0, "ticket_tiers": "3", "min_trade_usd": 3.0, "max_trade_usd": 8.0, "max_loss_usd": 25.0,
                "max_open": 5, "min_liq_usd": 0.0, "max_detect_lag_s": 30}


def _cpy_alias(a: str) -> str:
    return "copy a7nq" if a == "strat f" else ("cpy " + a[2:]) if a.startswith("f ") else "cpy " + a


for _fs in [x for x in SPECS if x.key.startswith("f.")]:
    _k = _fs.key[2:]
    _hi = 100 if _k == "stop_pct" else (1e12 if _k == "max_mc_usd" else _fs.hi)
    _lo = 0 if _k in ("min_mc_usd", "min_liq_usd") else _fs.lo
    _al = tuple(_cpy_alias(a) for a in _fs.aliases) + (("copy enabled", "copy a7nq enabled") if _k == "enabled" else ())
    SPECS.append(Spec("cpy." + _k, CPY_DEFAULTS.get(_k, _fs.default), _lo, _hi, _fs.kind, _fs.choices, _al, _fs.fmt, _fs.neg))
SPECS += [
    _s("cpy.dip_reserve_usd", 100.0, 0, 100000, aliases=("cpy dip reserve",), fmt="${v:,.2f}"),   # free wallet kept for Hot / Wide Dip, same $100 as Young Coin
    _s("cpy.no_tp", True, aliases=("cpy no tp",)),
    # DECISION 192 (owner t1057u / t1058u / t1059u): copy TRAILING take-profit. cpy.tp_pct = ARM level (+% over our entry cost basis),
    # cpy.tp_trail_pct = sell when the live price falls this % under the running peak, never under the arm level. Either 0 = off.
    _s("cpy.tp_trail_pct", 0.0, 0, 100, aliases=("cpy tp trail", "cpy trail", "copy trailing take profit"), fmt="{v:g}%"),
    _s("cpy.wallet", "A7NPQHU5fUhBmXjgr2worNKhnbnjekwhFFxzUVb9vANf", kind="str", aliases=("cpy wallet",)),
    # DECISION 178 (owner t993u): a second copied wallet, same f_buy path / a_kind 'cpy' (so max_open, daily and total loss caps are SHARED).
    # Shipped OFF: cpy.wallet2_on false until the owner turns it on (picked up live, no restart).
    _s("cpy.wallet2", "6WoMtMsBNppeSo9xBz6k7XiETEmyyLoPMF5sZDr36ruJ", kind="str", aliases=("cpy wallet2", "cpy wallet 2")),
    _s("cpy.wallet2_on", False, aliases=("cpy wallet2 on", "copy 6wom enabled", "cpy 6wom")),
    # DECISION 183 (owner t1020u): follow a LIST of wallets (comma separated). Non-empty = replaces cpy.wallet / cpy.wallet2 (read at start: restart).
    _s("cpy.wallets", "", kind="str", aliases=("cpy wallets", "copy wallets")),
    # DECISION 190 (owner t1054u): wallets on this list are still watched but their buys are SIMULATED (cpy_missed 'paper' rows), never ordered. Hot-loaded.
    _s("cpy.paper_wallets", "", kind="str", aliases=("cpy paper wallets", "copy paper wallets")),
    # DECISION 208 (owner t1116u): per-wallet flat copy ticket, JSON map wallet -> USD, e.g. {"H9VF...": 50}. "{}" = every wallet uses clamp_usd as before.
    _s("cpy.wallet_ticket_usd", "{}", kind="str", aliases=("cpy wallet ticket", "copy wallet ticket")),
    _s("cpy.pct", 1.0, 0.01, 100, aliases=("cpy pct",), fmt="{v:g}%"),
    _s("cpy.min_usd", 3.0, 1, 1000, aliases=("cpy min",), fmt="${v:,.2f}"),
    _s("cpy.max_usd", 8.0, 1, 1000, aliases=("cpy max",), fmt="${v:,.2f}"),
    _s("cpy.min_sol", 0.05, 0, 100, aliases=("cpy min sol",), fmt="{v:g} SOL"),
    _s("cpy.poll_s", 3.0, 1, 60, aliases=("cpy poll",), fmt="{v:g}s"),
    _s("cpy.mirror_min_frac", 0.05, 0, 1, aliases=("cpy mirror min",), fmt="{v:g}"),
    _s("cpy.max_above_his_pct", 5.0, 0, 100, aliases=("cpy max above his", "cpy price guard"), fmt="{v:g}%"),   # t945u: skip if our fill would be > 5% over HIS buy price; 0 = off
    _s("cpy.max_total_loss_usd", 25.0, 0, 100000, aliases=("cpy total loss", "cpy max total loss"), fmt="${v:,.2f}"),   # t945u: all-time realized loss cap, auto-disables; 0 = off
    _s("cpy.max_loss_per_wallet_usd", 50.0, 0, 100000, aliases=("cpy wallet loss", "cpy max loss per wallet"), fmt="${v:,.2f}"),   # DECISION 186 (owner t1042u): one source wallet's realized net loss since 8 AM CT pauses ITS new buys; 0 = off
    _s("cpy.no_price_exit_min", 5.0, 0, 240, aliases=("cpy no price exit", "cpy no price min"), fmt="{v:g} min"),   # DECISION 210 (owner t1118u/t1119u): an open copy position with no usable price this long is market-sold; 0 = off
    _s("cpy.exit_check", True, aliases=("cpy exit check", "cpy target exit check")),                         # t945u: skip a buy if the target already sold (fully or partly)
]
PROTECTED |= {x.key for x in SPECS if x.key.startswith("cpy.")}   # DECISION 170: every Copy A7NPQ setting is a money setting
HOTLOAD_PROTECTED = HOTLOAD_PROTECTED | {"cpy.enabled", "cpy.wallet2_on", "cpy.paper_wallets", "cpy.tp_pct", "cpy.tp_trail_pct"}   # DECISION 192: copy trailing TP picked up live              # DECISION 170: 'copy.enabled' off switch picked up live
PROTECTED |= {x.key for x in SPECS if x.key.startswith("yca.")}   # DECISION 167: every YC Aggressive LIVE setting is a money setting
HOTLOAD_PROTECTED = HOTLOAD_PROTECTED | {"yca.enabled"}                 # DECISION 167: off switch picked up live
# DECISION 198 (owner t1082u / t1084u "Start em both with lower buy ins and add a trailing take"): MOMENTUM_V1 LIVE books
# Momentum A and Momentum B, one shared live leg (a_kind 'mom', same f_buy path as Copy / YC Aggressive). Signals come from the
# desk-momentum paper service (momentum_v1.db live_signals, D197); momentum_live.py hands them to GmgnTrader.f_buy(inst='mom').
# Owner keys: momentum.live (hot-loaded kill switch, ships False; turned on by owner command), momentum.usd ($25 ticket, shrinks to
# free SOL down to $3), momentum.max_open (5 combined), momentum.daily_loss ($50 realized, 8 AM CT). Exit = desk trailing take:
# arm +momentum.tp_pct (10%), sell momentum.tp_trail_pct (5%) under the peak (never under the arm level), -8% stop at market
# (no confirm delay), 60 min max hold, GMGN -25% server-side backstop.
MOM_DEFAULTS = {**CPY_DEFAULTS, "mode": "LIVE", "ticket_tiers": "3", "min_trade_usd": 3.0, "max_trade_usd": 25.0, "liq_pct_size": 0.0,
                "max_open": 5, "max_tickets_night": 200, "live_wallet_share_pct": 100.0, "min_liq_usd": 15000.0, "min_mc_usd": 50000.0,
                "tp_pct": 10.0, "stop_pct": 8.0, "stop_confirm_s": 0, "backstop_pct": 25.0, "max_hold_min": 60.0,
                "max_detect_lag_s": 30, "max_entry_slip_pct": 4.0, "cooldown_s": 1800}
MOM_OWN_KEYS = {"enabled": "momentum.live", "trade_usd": "momentum.usd", "max_loss_usd": "momentum.daily_loss"}   # strat_f.View maps f.<k> here


def _mom_alias(a: str) -> str:
    return "momentum" if a == "strat f" else ("momentum " + a[2:]) if a.startswith("f ") else "momentum " + a


for _fs in [x for x in SPECS if x.key.startswith("f.")]:
    _k = _fs.key[2:]
    if _k in MOM_OWN_KEYS:
        continue
    _hi = 100 if _k == "stop_pct" else (1e12 if _k == "max_mc_usd" else _fs.hi)
    _lo = 0 if _k in ("min_mc_usd", "min_liq_usd", "stop_confirm_s") else _fs.lo
    SPECS.append(Spec("momentum." + _k, MOM_DEFAULTS.get(_k, _fs.default), _lo, _hi, _fs.kind, _fs.choices,
                      tuple(_mom_alias(a) for a in _fs.aliases), _fs.fmt, _fs.neg))
SPECS += [
    _s("momentum.live", False, aliases=("momentum on", "momentum enabled")),
    _s("momentum.usd", 25.0, 1, 1000, aliases=("momentum ticket", "momentum size"), fmt="${v:,.2f}"),
    _s("momentum.daily_loss", 50.0, 0, 10000, aliases=("momentum loss limit", "momentum daily loss limit"), fmt="${v:,.2f}"),
    _s("momentum.tp_trail_pct", 5.0, 0, 100, aliases=("momentum trail", "momentum trailing take profit"), fmt="{v:g}%"),
    _s("momentum.signal_max_age_s", 20.0, 1, 600, aliases=("momentum signal age",), fmt="{v:g}s"),
    _s("momentum.variants", "A,B", kind="str", aliases=("momentum variants",)),
]
PROTECTED |= {x.key for x in SPECS if x.key.startswith("momentum.")}   # DECISION 198: every Momentum LIVE setting is a money setting
HOTLOAD_PROTECTED = HOTLOAD_PROTECTED | {"momentum.live", "momentum.usd", "momentum.max_open", "momentum.daily_loss",
                                         "momentum.tp_pct", "momentum.tp_trail_pct", "momentum.variants"}   # DECISION 198: picked up live
PROTECTED |= {"desk.blocked_pools", "desk.blocked_creators", "desk.min_roundtrip_pct", "desk.roundtrip_timeout_s"}   # DECISION 155: buy guards are money-safety settings
HOTLOAD_PROTECTED = HOTLOAD_PROTECTED | {"desk.blocked_pools", "desk.blocked_creators", "desk.min_roundtrip_pct", "desk.roundtrip_timeout_s"}
PROTECTED |= {"desk.near_ath_skip_pct"}   # DECISION 157: a buy gate on real-money strategies
HOTLOAD_PROTECTED = HOTLOAD_PROTECTED | {"desk.near_ath_skip_pct"}
PROTECTED |= {"a.s1_enabled", "a.retired"}   # DECISION 118: switches A's PAPER track between S1 no-chase 60s and the old loop path
BY_KEY = {s.key: s for s in SPECS}
ALIASES: dict[str, str] = {}
for _sp in SPECS:
    ALIASES[_sp.key] = _sp.key
    if _sp.key.startswith(("strat_b.", "strat_b2.", "copy.", "group.", "a2.", "f.", "hd.", "qf.", "yc.", "yca.", "cpy.", "momentum.")):   # Strategy B / copy (DECISION 92) / group (t511u) / A2.0 (DECISION 105) never take a bare name ("stop pct" stays risk.stop_pct)
        _pre = {"strat_b.": "strat b ", "strat_b2.": "b2 ", "copy.": "copy ", "group.": "group ", "a2.": "a2 ", "f.": "f ", "hd.": "hd ", "qf.": "qf ", "yc.": "yc ", "yca.": "yca ", "cpy.": "cpy ", "momentum.": "momentum "}[_sp.key.split(".", 1)[0] + "."]
        ALIASES.setdefault(_pre + _sp.key.split(".", 1)[1].replace("_", " "), _sp.key)
        for a in _sp.aliases:
            ALIASES.setdefault(a, _sp.key)
        continue
    _put = ALIASES.setdefault if _sp.key.startswith("gmgn.") else ALIASES.__setitem__   # gmgn never steals a bare name
    _put(_sp.key.split(".", 1)[1].replace("_", " "), _sp.key)
    _put(_sp.key.split(".", 1)[1], _sp.key)
    for a in _sp.aliases:
        ALIASES[a] = _sp.key


class SettingError(ValueError):
    pass


def normalize_recheck_minutes(raw) -> str:
    """'5, 10,20' -> '5,10,20'; 'off' disables. Ages in minutes, 1..1440, strictly increasing."""
    r = str(raw).strip().lower()
    if r in ("off", "none", "0"):
        return "off"
    try:
        vals = [float(x) for x in r.replace(" ", "").split(",") if x]
    except ValueError:
        raise SettingError("scanner.recheck_minutes must be minutes like 5,10,20,30,45,60 or off")
    if not vals or any(v < 1 or v > 1440 for v in vals) or any(b <= a for a, b in zip(vals, vals[1:])):
        raise SettingError("scanner.recheck_minutes must be increasing minutes between 1 and 1440, or off")
    return ",".join(f"{v:g}" for v in vals)


def resolve(name: str) -> Spec:
    n = re.sub(r"\s+", " ", name.strip().lower())
    key = ALIASES.get(n) or ALIASES.get(n.replace("-", " "))
    if not key:
        raise SettingError(f"unknown setting '{name}'")
    return BY_KEY[key]


OFF_ZERO = {"scanner.max_age_h", "scanner.min_market_cap_usd", "scanner.recheck_min_liq_usd",
            "scanner.recheck_min_mc_usd", "scanner.recheck_max_top10_pct", "scanner.recheck_max_h1_pct",
            "scanner.young_priority_min", "scanner.surge_watch_max", "scanner.other_max_mc_usd",
            "desk.min_roundtrip_pct", "desk.near_ath_skip_pct"}   # 0 means off for these


def display(spec: Spec, v) -> str:
    if spec.key in OFF_ZERO and v is not None and float(v) == 0:
        return "off"
    try:
        return spec.fmt.format(v=v)
    except Exception:
        return str(v)


def normalize_wallet_ticket(raw) -> str:
    """DECISION 208: '{"<wallet>": <usd>, ...}' (dict or JSON text) -> canonical JSON text. '{}' / 'none' = no override."""
    import json as _j
    if isinstance(raw, dict):
        d = raw
    else:
        t = str(raw or "").strip()
        if t.lower() in ("", "none", "off", "{}"):
            return "{}"
        try:
            d = _j.loads(t)
        except ValueError:
            raise SettingError("cpy.wallet_ticket_usd must be a JSON map like {\"<wallet>\": 50}")
    if not isinstance(d, dict):
        raise SettingError("cpy.wallet_ticket_usd must be a JSON map like {\"<wallet>\": 50}")
    out = {}
    for k, v in d.items():
        k = str(k).strip()
        if not (32 <= len(k) <= 44 and k.isalnum()):
            raise SettingError("cpy.wallet_ticket_usd keys must be Solana wallet addresses")
        try:
            v = float(v)
        except (TypeError, ValueError):
            raise SettingError("cpy.wallet_ticket_usd values must be dollar amounts")
        if not (1.0 <= v <= 1000.0):
            raise SettingError("cpy.wallet_ticket_usd values must be $1..$1000")
        out[k] = round(v, 2)
    return _j.dumps(out, sort_keys=True)


def parse_value(spec: Spec, raw) -> object:
    if spec.key in OFF_ZERO and isinstance(raw, str) and raw.strip().lower() in ("off", "none", "no limit"):
        raw = "0"
    if spec.key == "cpy.wallet_ticket_usd" and isinstance(raw, dict):                  # DECISION 208
        return normalize_wallet_ticket(raw)
    if not isinstance(raw, str):
        val = raw
    else:
        r = raw.strip().replace(",", "").replace("$", "").rstrip("%").strip()
        if spec.kind == "bool":
            if r.lower() in ("true", "on", "yes", "1"): return True
            if r.lower() in ("false", "off", "no", "0"): return False
            raise SettingError(f"{spec.key} must be on or off")
        if spec.kind == "choice":
            for c in spec.choices:
                if r.lower() == c.lower():
                    return c
            raise SettingError(f"{spec.key} must be one of {', '.join(spec.choices)}")
        if spec.kind == "time":
            if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", r):
                raise SettingError(f"{spec.key} must be HH:MM (00:00 to 23:59)")
            return r
        if spec.kind == "str" and spec.key == "cpy.wallet_ticket_usd":                  # DECISION 208: JSON map, keep its commas
            return normalize_wallet_ticket(raw)
        if spec.kind == "str":
            if not r:
                raise SettingError(f"{spec.key} can't be empty")
            if spec.key == "copy.wallet":
                import solana
                if not solana.is_pubkey(r):
                    raise SettingError("copy.wallet must be a Solana wallet address")
            if spec.key == "desk.rpc_url" and not r.startswith("https://"):
                raise SettingError("rpc_url must start with https://")
            if spec.key == "desk.blocked_pools":                                       # DECISION 155: "fluxbeam, other" or "none"
                items = [x.strip().lower() for x in re.split(r"[,;\s]+", str(raw)) if x.strip()]
                if any(not re.fullmatch(r"[a-z0-9:_-]{2,40}", x) for x in items):
                    raise SettingError("desk.blocked_pools must be pool names like fluxbeam, or none")
                return ",".join(x for x in items if x not in ("none", "off")) or "none"
            if spec.key == "desk.blocked_creators":
                import solana
                items = [x.strip() for x in re.split(r"[,;\s]+", str(raw)) if x.strip()]
                bad = [x for x in items if x.lower() not in ("none", "off") and not solana.is_pubkey(x)]
                if bad:
                    raise SettingError("desk.blocked_creators must be Solana wallet addresses, or none")
                return ",".join(x for x in items if x.lower() not in ("none", "off")) or "none"
            if spec.key == "scanner.recheck_minutes":
                return normalize_recheck_minutes(raw)
            if spec.key in ("a2.ticket_tiers", "f.ticket_tiers", "hd.ticket_tiers"):    # DECISION 111 / 126: "100,75,50"
                try:
                    v = [float(x.strip().lstrip("$")) for x in str(raw).split(",") if x.strip()]
                except ValueError:
                    raise SettingError(f"{spec.key} must be dollar amounts like 100,75,50")
                if not v or any(x <= 0 or x > 1000 for x in v):
                    raise SettingError(f"{spec.key}: each tier must be between $0 and $1,000")
                return ",".join(f"{x:g}" for x in sorted(set(v), reverse=True))
            if spec.key in ("f.liq_tiers", "hd.liq_tiers"):                              # DECISION 127: "100000:50,75000:30,0:20"
                try:
                    v = sorted({(float(a.strip().lstrip("$").replace("k", "e3")), float(b.strip().lstrip("$")))
                                for a, b in (x.split(":") for x in str(raw).split(",") if x.strip())}, reverse=True)
                except ValueError:
                    raise SettingError("f.liq_tiers must look like 100000:50,75000:30,0:20 (liquidity floor : ticket $)")
                if not v or v[-1][0] != 0 or any(b <= 0 or b > 1000 or a < 0 for a, b in v):
                    raise SettingError("f.liq_tiers: needs a 0 floor as the last tier and tickets between $0 and $1,000")
                return ",".join(f"{a:g}:{b:g}" for a, b in v)
            if spec.key in ("gmgn.pnl_since", "strat_b.pnl_since"):
                import pnl_since
                if pnl_since.parse(r) is None:
                    raise SettingError(f"{spec.key} must be a UTC ISO time like 2026-11-18T00:20:00Z")
                return r
            return raw.strip()
        mult = 1.0
        if spec.key.endswith("_usd") and r[-1:].lower() in ("k", "m"):   # "30k" / "1.5m"
            mult, r = (1e3 if r[-1].lower() == "k" else 1e6), r[:-1]
        try:
            val = float(r) * mult
        except ValueError:
            raise SettingError(f"{spec.key} needs a number")
    if spec.kind in ("float", "int"):
        val = float(val)
        if spec.neg and val < 0:
            val = -val
        if (spec.lo is not None and val < spec.lo) or (spec.hi is not None and val > spec.hi):
            lo, hi = display(spec, spec.lo), display(spec, spec.hi)
            raise SettingError(f"{spec.key.split('.',1)[1]} must be between {lo} and {hi}")
        if spec.kind == "int":
            if val != int(val):
                raise SettingError(f"{spec.key} must be a whole number")
            val = int(val)
    return val


class Settings:
    """Backed by db.settings; change_log keeps every change."""

    def __init__(self, db):
        self.db = db
        self._cache: dict[str, object] = {}
        self.listeners = []
        self.reload()
        self._seen_log_id = self._log_id()

    def reload(self):
        rows = dict(self.db.q("SELECT key, value FROM settings"))
        for s in SPECS:
            self._cache[s.key] = json.loads(rows[s.key]) if s.key in rows else s.default

    def _log_id(self) -> int:
        r = self.db.q("SELECT COALESCE(MAX(id), 0) FROM change_log")
        return int(r[0][0]) if r else 0

    def sync(self) -> list[str]:
        """Pick up settings written to the DB outside this process (logged in change_log) without a restart.
        PROTECTED keys (modes, GMGN caps, gate) are never hot-loaded: they change only via their Telegram flows or a restart."""
        last = self._log_id()
        if last == getattr(self, "_seen_log_id", None):
            return []
        self._seen_log_id = last
        rows = dict(self.db.q("SELECT key, value FROM settings"))
        changed = []
        for sp in SPECS:
            if sp.key in PROTECTED and sp.key not in HOTLOAD_PROTECTED:
                continue
            new = json.loads(rows[sp.key]) if sp.key in rows else sp.default
            old = self._cache.get(sp.key)
            if new != old:
                self._cache[sp.key] = new
                changed.append(sp.key)
                for fn in self.listeners:
                    try:
                        fn(sp.key, old, new)
                    except Exception:
                        pass
        return changed

    def get(self, key: str):
        return self._cache[key]

    def __getitem__(self, key):
        return self._cache[key]

    def set(self, name: str, raw, source: str = "telegram", force: bool = False) -> str:
        spec = resolve(name)
        new = parse_value(spec, raw)
        old = self._cache[spec.key]
        if spec.key == "desk.mode" and not force:
            raise SettingError("use 'paper' or 'live' to switch mode")
        if spec.key in CAP_KEYS and not force:
            raise SettingError("caps change only with 'cap trade N' / 'cap tickets N' + CONFIRM CAP in Telegram")
        if spec.key in PROTECTED and not force:
            raise SettingError(f"{spec.key} can't be changed with set")
        self.db.x("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                  (spec.key, json.dumps(new)))
        self.db.x("INSERT INTO change_log(ts,key,old,new,source) VALUES(?,?,?,?,?)",
                  (time.time(), spec.key, json.dumps(old), json.dumps(new), source))
        self._cache[spec.key] = new
        label = spec.aliases[0] if spec.aliases else spec.key.split(".", 1)[1]
        msg = f"{label} {display(spec, old)} -> {display(spec, new)}"
        for fn in self.listeners:
            try:
                fn(spec.key, old, new)
            except Exception:
                pass
        return msg

    def record_default_source(self, key: str, source: str):
        """Write the current (usually default) value to change_log once, so a new setting has a source."""
        if self.db.one("SELECT id FROM change_log WHERE key=?", (key,)):
            return
        self.set(key, self[key], source=source)

    def as_dict(self):
        return dict(self._cache)

    def specs_public(self):
        return [{"key": s.key, "value": self._cache[s.key], "default": s.default, "min": s.lo, "max": s.hi,
                 "kind": s.kind, "choices": list(s.choices), "display": display(s, self._cache[s.key]),
                 "aliases": list(s.aliases)} for s in SPECS]


def ticket_check(stack: float, stack_pct: float, min_ticket: float, below_min: str) -> dict:
    """STEP 10 ticket check. Returns {'ok':bool,'kind':'ok|bump|skip','msg':str,'min_stack':float}."""
    min_stack = min_ticket / (stack_pct / 100.0)
    if stack >= min_stack:
        return {"ok": True, "kind": "ok", "msg": "", "min_stack": round(min_stack, 2)}
    if below_min == "bump":
        p = min_ticket / stack * 100.0 if stack > 0 else 100.0
        return {"ok": True, "kind": "bump", "min_stack": round(min_stack, 2),
                "msg": f"tickets bumped to ${min_ticket:,.2f} = {p:.2f}% of stack"}
    return {"ok": False, "kind": "skip", "min_stack": round(min_stack, 2),
            "msg": f"every coin will be skipped, stack under ${min_stack:,.2f}. "
                   f"Switch to bump (set below min to bump) or raise the stack."}
