# Desk decisions (approved by owner 2026-11-14, ~3:59 PM CST)

1. Layer 7 (Bundled wallets): RugCheck insiders/graph returning an empty list `[]` = "None" (0 bundled), pass.
   Edges live under `[].links[]` ({source, target}), not `edges`. Nodes under `[].nodes[]` ({id, participant, holdings}).
2. Top-10 holders (Scanner step 3 and Auditor layer 4): getTokenLargestAccounts is disabled on the default RPC
   (429, x-ratelimit-method-limit: 0). Top 10 is computed from the layer-8 getProgramAccounts data
   (Token TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA + Token-2022 TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb,
   memcmp mint @0, jsonParsed), excluding accounts owned by the pool or the bonding curve.
3. Layer 5 (Liquidity): RugCheck has no LP-burned field. Pass = markets[pool].lp.lpLockedPct >= 99 only
   (plus liquidity not down > 50% since Scanner).
4. Scanner only passes pump mints (mint address ends in "pump") with a PumpSwap pair (dexId "pumpswap")
   quoted in SOL (quoteToken.address So11111111111111111111111111111111111111112).

## Build adaptations (approved 2026-11-14 ~4:22 PM CST)
5. Python 3.13.5 (no 3.12 on the box) in .venv. Libs: websockets, httpx, pydantic, cryptography (+pytest).
   No fastapi/uvicorn/pywebpush: Plan B has no endpoint and no web push. Notifier = Telegram only.
6. Hosting = Plan B (GitHub Pages via Actions). DATA_PATH is a repo secret, never in a git ref.
   Data: desk -> encrypted files -> one bundle.json in a secret gist -> workflow_dispatch(rev) -> Pages.
   Publish on events (signal, fill, exit, audit, analysis) debounced 20 s + heartbeat 180 s; never overlapping runs.
7. Encryption: PBKDF2-SHA256(APP_TOKEN, salt "grok-bot-desk/v1/salt", 200k) -> AES-256-GCM. Envelope {"v":1,"iv","ct"}.
   App URL: {PAGES}#t={APP_TOKEN}&d={DATA_PATH}. STEP 13.7's "/api/state 200 with token / 401 without" becomes:
   files decrypt only with APP_TOKEN; without it the app shows ciphertext only.
8. Settings, pause/resume, mode, stack, Bought/Sold/Skip only via Telegram (owner chat only). App is read-only.
9. No SSE: audit layers reach the app per publish; the app replays the disc animation.
10. getTokenLargestAccounts is never called (disabled on the public RPC). Top 10 = getProgramAccounts (Token +
    Token-2022), grouped by owner, excluding pool, bonding-curve PDA (derived, verified vs RugCheck) and RugCheck AMM accounts.
11. Name/symbol from DexScreener; creator from RugCheck `creator` (not creatorBalance); creator balance via RPC
    getTokenAccountsByOwner at migration and again at audit ("sold 0" = never dropped).
12. FOMO URLs exactly per spec (links.py; @ stripped from handle): coin_url = https://fomo.family/coin?address={address}&chainId={CHAIN_ID[chain]}&r=savipww&source=share_link
    with CHAIN_ID solana 1399811149, robinhood 4663, base 8453, bnb 56; unknown chain -> logged, SIGNUP_URL.
    profile_url = https://fomo.family/profile/{handle}?source=share_link&r=savipww. Buy push / Risk pushes verbatim from spec.
13. Inferred (PART 1-2 not seen by the builder): a "night" starts when the desk starts and rolls over at report_time;
    a full PAPER night = one rolled over in PAPER. Trail push shows "-$" only if fees turned a trail exit negative.
14. Copycat containment match needs >= 3 letters on both sides (avoids 1-2 letter names matching everything).
15. Missing DexScreener priceChange keys are treated as "no value" (never kill on them; rules mode uses 0).
16. scanner.min_liquidity_usd 40000 -> 10000 (owner via Grok Bot app, 2026-11-14 ~4:56 PM CST). Auditor liquidity rules unchanged.

## GMGN hands-off mode (2026-11-14 ~5:45 PM CT)
17. New mode "gmgn" alongside FOMO tap-to-trade (FOMO flow, links.py and r=savipww unchanged). Own table gmgn_orders,
    own settings gmgn.*, own heartbeat "gmgn", own PAPER/LIVE (gmgn.mode; desk.mode stays FOMO's). Starts PAPER.
    Client gmgn.py mirrors gmgn-cli 1.7.2 (signer.ts): Ed25519 over "{path}:{sorted_query}:{body}:{timestamp}", fresh
    client_id per attempt, IPv4 + UA gmgn-cli/1.7.2, POSTs never retried. Only from_address = owner's main wallet
    JAP5hC5dxCz8Q9kKXMshRKEwoN7fXX3JFpkKQ7Mo5zC2; anything else is refused before any request.
18. Exits attached to every buy (server-side, sell_ratio_type hold_amount): loss_stop price_scale = risk.stop_pct (6),
    loss_stop_trace drawdown_rate = risk.trail_pct (12), profit_stop_trace price_scale = risk.trail_start_pct (20) with
    drawdown 12 (the config has no fixed take-profit; this mirrors "trail arms at +20%"). Missing strategy_order_id after a
    fill -> limit_order stop_loss strategy (100%) -> if that fails, market-sell 100% + Telegram alert. While awake the
    watcher also follows holdings + open STMix strategies, market-sells on liquidity pulled and the 3h timeout.
19. Hard caps in code before every signed buy: per trade = desk ticket (tracks bumps) but never above gmgn.cap_trade_usd
    ($47.50); max gmgn.max_tickets_night (4) per night; night spend <= cap x tickets ($190); ticket + fees + 0.02 SOL reserve
    <= wallet SOL. Caps change only via owner Telegram "cap trade N" / "cap tickets N" + "CONFIRM CAP" (change_log).
    /halt stops all GMGN buys immediately (exits stay on); /unhalt resumes.
20. LIVE gate: 1 full PAPER night -> 2h PAPER, user request 2026-11-14 5:42 PM CT (GMGN mode only; recorded in change_log
    key gmgn.live_gate). GMGN LIVE = 2h of GMGN PAPER + plan check (quote must not be PLAN_UPGRADE_REQUIRED) + wallet covers
    one ticket + owner sends "gmgn live" then types "GMGN LIVE". FOMO's own LIVE gate (1 full PAPER night + LIVE) is unchanged.
21. Quote/swap need a paid GMGN plan (free: 403 PLAN_UPGRADE_REQUIRED, weight 11 > capacity 5). Owner upgraded to Plus
    2026-11-14 ~5:50 PM CT; quote verified code 0. PAPER uses the real quote; if a quote is ever plan-blocked it notes that,
    simulates at the DexScreener price and re-tries the quote after 10 min. Wallet SOL is re-read via /v1/user/info before sizing.

## Scanner max age (user request 2026-11-14 7:21 PM CT)
22. Scanner watch window extended from ~1h (the old scanner.max_wait_min = 60 "never qualified" drop) to
    scanner.max_age_h = 5 (alias "max age", validated 1–24 hours, changeable via Telegram `set max age to N`,
    logged in change_log). PumpPortal subscribeMigration is unchanged: every new graduation is still tracked.
    Instead of dropping a coin as "never qualified" after ~60 min, the Scanner keeps re-checking it (DexScreener
    tokens/v1, batched 30, existing scanner.max_dex_rpm / 429 backoff) until it is max_age_h hours old. On startup
    (and at the start of each poll) it backfills: coins already in the table with age < max_age_h that were dropped
    as "never qualified" are returned to the waiting room. Killed / passed coins are not reopened. All other
    Scanner filters are unchanged (min liq $10K, top10 ≤25%, SOL-quoted, pump mint, +h1 pump kill, copycat,
    min pool age 10m). Older coins take the same Auditor 8/8 → Analyst → Executor → Risk path. Auditor layer 6
    ("pool too young") is a minimum age only (default 10m) and already displays hours when age ≥ 120m, so a 5h
    coin passes it. Analyst scoring is not age-based; state text now says "Xh ago" when age ≥ 120m (wording only).
    scanner.max_wait_min stays in the registry for compatibility but is no longer the drop threshold.

## Real wallet in the phone app (2026-11-14 ~9:40 PM CT)
23. Home and Account now show the owner's real GMGN wallet alongside the FOMO PAPER stack, so the
    $200 practice balance is no longer mistaken for real money. publisher.Builder.gmgn() is included
    in state.json and account.json: mode, halted, wallet (full + short), cached SOL + USD (SOL price
    from GMGN gas_price native_token_usd_price, same source the trader uses; refreshed at most every
    60s, never blocks a publish on a failed read), caps (trade $, tickets used/limit, night spend),
    open positions with mark-to-market P&L and attached exits (stop -6%, trail 12%, TP trail from +20%),
    and the last 20 gmgn_orders. Quote, swap body, conditions, tx, and broker order ids are never
    published. Secrets stay out of the feed. The app is still read-only; FOMO links still come only
    from links.py with r=savipww. FOMO card label is "FOMO practice balance (PAPER, not real money)".
    GMGN trades appear on the Activity tab marked LIVE. Modes, caps and settings were not changed.

## Bundle supply rule (user request 2026-11-14 9:46 PM CT)
24. Auditor layer 7 now rejects a coin only when bundled wallets hold more than 20% of
    supply (`auditor.max_bundle_pct`, default 20, range 1–100, aliases "bundle pct" /
    "bundle percent", Telegram `set bundle pct to N`, logged in change_log). The old
    count reject (5+ linked wallets, `auditor.max_bundled`) is disabled: the setting stays
    in the registry with default 1000 (was 5; logged as a user request) and the Auditor
    no longer rejects on count. The layer row still shows the linked count for info, e.g.
    "4 linked, 4.1% of supply" (or "None"). Source is the RugCheck report already fetched
    for earlier layers: `insiderNetworks[].currentHolding` summed across every network,
    divided by `token.supply` (raw units). Field names were verified on live reports for
    Nyajira (`4qyk…pump`, 4.1% / 4 linked, pass) and Fartcoin (`9BB6…pump`, 92.9% / 2123
    linked, would reject). `currentHolding` is the amount still held (`tokenAmount` can
    be slightly higher). The insiders/graph endpoint is not used for the % rule: on
    Fartcoin it omitted the 2123-wallet network that the report listed. `topHolders[].insider`
    was false on both tokens, so it is not used. `insiderNetworks` null or `[]` (typical
    on fresh coins with `graphInsidersDetected` 0) is 0% / 0 linked, a pass — the same
    convention as an empty graph (DECISIONS #1). Treating null as "no data" would red
    nearly every young coin, so that is fail-safe, not a fail-closed missing-data case.
    A failed report fetch, a non-list `insiderNetworks`, a network missing `currentHolding`,
    or networks present with no usable supply, is still red "no data: bundles". Equal to
    20% passes ("more than 20%"). `audit.bundled` is now the largest network `size` from
    the same report field (so the Analyst penalty sees the full network, not the incomplete
    graph). `analyst.rules_bundled_from` 3 → 5 (user request, change_log, default updated);
    the penalty itself is unchanged (organic × `analyst.rules_bundled_penalty` 0.5). The
    app coin view already renders each layer `value`, so the new wording shows there
    without a client change. Modes, caps, and other settings were not changed.


## Analyst min score for tonight (user request 2026-11-14 11:00 PM CT)
25. `analyst.min_score` 70 → 60 for tonight's testing only (change_log source
    "user request 2026-11-14 11:00 PM CT · tonight only, revert 8 AM CT"). The
    other Analyst bars were left alone: `min_alive_6h` 0.70, `min_organic` 0.65,
    `max_chase` 0.30. Modes and caps were not changed (FOMO PAPER, GMGN LIVE,
    $65 / 4 tickets). Revert to 70 at 8 AM CT.

## PumpPortal websocket (2026-11-14 ~11:05 PM CT)
26. Root cause of the ~2-minute reconnects: `ws_loop` wrapped `ws.recv()` in
    `asyncio.wait_for(..., timeout=scanner.ws_silent_s)` (default 120s) and
    treated a quiet socket as dead (`ConnectionError("silent 120s")`).
    Migrations are naturally sparse, so a healthy connection was torn down
    about every two minutes (and on each tear-down the desk re-subscribed).
    Protocol ping/pong was already on (`ping_interval=20`, `ping_timeout=20`)
    and is the right liveness check; a real dead socket still surfaces as a
    keepalive ping timeout, which still reconnects. The 120s silence timeout
    is no longer used as a kill switch. `scanner.ws_silent_s` stays in the
    registry (aliases unchanged) but does not close the socket. `subscribeNewToken`
    was not added: new-token events are frequent and would flood the connection;
    they are not needed once liveness is ping/pong. `wsReconnects1h` in
    state.json / desk-health is unchanged in SQL (count of `ws_events` kind
    `reconnect` in the last hour) but now means real drops only — it is no
    longer inflated by silence timeouts. A backstop covers any short gap:
    each Scanner poll asks GeckoTerminal `GET /api/v2/networks/solana/new_pools`
    (up to 8 pages or 5 minutes of creates; one page is only ~30s of Solana
    pool creates) and admits PumpSwap, pump-mint, SOL-quoted pools that are
    not already in `coins` and are still inside `scanner.max_age_h`. Existing
    coins are not touched. DexScreener still has no public new-pairs list, so
    it cannot be the discovery backstop; it still enriches coins already in
    the waiting room.

## Analyst scores in the phone app (user request 2026-11-14 ~11:05 PM CT)
27. The read-only app has an Analyst scores list (Scores tab, also reachable
    from a Home card and the Analyst agent card). Publisher writes `scores.json`:
    the last 50 analyses tonight, newest first, with time, name/symbol, short
    mint, score, the four answers (alive_6h, organic, flush, chase), pass/reject,
    failed reasons, whether it was bought (FOMO position, bought execution, or
    a non-refused GMGN order tonight), the current `minScore` bar, and a FOMO
    `link` from links.py (`r=savipww`). Secrets and broker fields are never in
    the feed. Tapping a row reveals the four answers and reasons; pass/reject
    are coloured and the min-score bar is visible. Service worker bumped to
    `desk-shell-v4`. Modes, caps, and other settings were not changed.

## Hour-long stalls (user request 2026-11-15, approved t93u)
28. Overnight the desk froze for ~45–60 min at a time (scanner entries clustering
    near hh:22 after a gap; a publisher gap of 56 min; a 2:30–3:17 AM CT stall that
    recovered on a PumpPortal reconnect at 3:17:05 AM CT). Telegram logged a single
    getUpdates ReadTimeout at the *end* of each gap (not every 70s), which means the
    asyncio loop itself was stuck, not just one coroutine. Root cause: after the
    silence-timeout was removed (DECISIONS #26), liveness relied on websockets 17.4
    `ping_interval=20, ping_timeout=20`. In that library `await ws.ping()` enters
    `send_context()`, which `await drain()`s the ping frame *before* the pong clock
    starts. On a half-open TCP socket (proxy/peer drop with no RST) `drain()` waits
    for the kernel retry window (`tcp_retries2=15`, observed 42–60 min). Only then
    does the library surface `keepalive ping timeout; no close frame received`.
    Publisher `sh()` already had a 120s `wait_for`, but that cannot fire while the
    loop is blocked in `drain()`; `publish_once` heartbeated only after a successful
    publish, so the publisher looked mid-publish for the whole gap. Fix: an
    application ping loop (`ws_ping_loop`) with `asyncio.wait_for` around send+pong
    that `transport.abort()`s on timeout (never `close()`/`drain()`, which can hang);
    abort also runs before the connection context exits. Hard `asyncio.wait_for` caps
    on every `Net` HTTP await (DexScreener, Gecko, RugCheck, RPC, Jev) on top of the
    httpx timeout. Publisher: `sh()` timeout 45s and kills the child on timeout or
    cancel; `refresh_wallet` capped at 25s; `wait_idle` 45s (was 300s) with mid-wait
    heartbeats; whole `publish_once` capped at 90s. In-process watchdog (daemon
    thread, so it still runs if the loop is wedged) reads `heartbeats.json`, dumps
    stacks with `faulthandler` (and an asyncio task dump if the loop is alive) to
    `logs/watchdog.log` if any heartbeat or `wsPongAgeS` is stale > 3 min, and
    cancels that agent’s inner task so `supervised()` restarts it. If the event loop
    itself is frozen, it dumps, starts `./run_desk.sh` after this pid exits, sends
    SIGTERM, and SIGKILLs after 8s if the loop cannot handle SIGTERM. Scanner poll
    now heartbeats at the start of `poll_once` and before each top-10 RPC. Settings,
    modes, and caps were not changed (FOMO PAPER, GMGN LIVE, $65 / 4, min_score 60
    tonight with the 8 AM CT revert still in place). No orders were placed.

## Box pauses, not a wedged loop (user request 2026-11-15, after 4:14 AM CT restart)
29. The 3-minute in-process watchdog did fire — but only when the box woke up,
    and it then killed a healthy desk. After pid 203831 (4:14 AM CT) the desk
    "went down" 26 min (5:00:52–5:24:49, pid 226886), 43 min (5:32–6:15, pid
    230845), 54 min (6:22:31–7:16, pid 234576), and again ~39 min (until 8:03,
    pid 238476). Each time `watchdog.log` said `event loop frozen file_age=1437s
    (then 2605s, 3257s, 2364s) loop_tick=15s`. That pair is the tell: wall-clock
    file_age jumped tens of minutes, but `time.monotonic()` (loop_tick) had only
    advanced the 15s watchdog sleep. `faulthandler.dump_traceback` failed with
    `UnsupportedOperation` because it was given a `StringIO` (no fileno), so
    there was no stack — not because a C call held the GIL. The watchdog thread
    was started and ran; it was paused with everything else.

    This is the whole machine/VM pausing. The guest uses `clocksource=kvm-clock`
    (boot 12:24 AM CT; `/proc/uptime` is continuous, no reboot). Wall clock
    (`time.time`) jumps on resume; monotonic does not include the pause.
    Unrelated processes show the same resume instants: `cursor-agent-store-fuse`
    logged `starting` at 5:24:45, 6:15:17, 7:16:42, and 8:03:25 AM CT, within
    a few seconds of each desk watchdog line. Overnight "keepalive ping timeout"
    recoveries also line up ~30–45s after those fuse starts (e.g. 3:16:31 →
    3:17:05 AM CT). Nothing on the box, including a 3-minute watchdog, can run
    during the pause. The downtime *is* the pause. On resume the in-process
    watchdog treated `file_age > 180s` as a wedged loop and SIGTERM/respawned
    a desk that would have recovered (WS ping-abort in ~40s). A second bug:
    publisher only heartbeated around a publish, and `desk.publish_heartbeat_s`
    is 180s, so the watchdog also cancelled an idle publisher every 3 minutes
    while the box was awake.

    Fix: detect a wall-vs-monotonic clock jump (`skew > 60s`) and treat it as
    box pause/resume — log it, wait 90s for heartbeats to refresh, do not kill.
    In-process watchdog only restarts agent *tasks* when the loop is actually
    alive and a heartbeat is stale; it no longer respawns the process on
    wall-clock file_age. `faulthandler` now dumps to a real file. Publisher
    heartbeats every 15s while idle. New `supervise_desk.py` is a separate
    process (`logs/supervise.pid`), started by `run_desk.sh`, that reads
    `heartbeats.json` every 30s and, if the desk is genuinely dead or wedged
    (pid gone, or file_age > 180s with no clock jump), SIGKILLs it and runs
    `./run_desk.sh`. The supervisor uses the same clock-jump + 90s grace test
    so a pause/resume does not look like a stale desk. A blocked-loop hook
    (`DESK_BLOCK_LOOP_S`, never set by run_desk.sh) and tests prove a
    sync-blocked child is killed and restarted. Settings, modes, and caps were
    not changed (FOMO PAPER, GMGN LIVE, $65 / 4, min_score left at 70 after the
    scheduled 8:00 AM CT revert). No orders were placed.

    Confirmation (21-minute watch starting 8:11:58 AM CT, 42 samples,
    1260s monotonic): desk pid 243182 and supervise pid 243183 stayed up
    with 0 alerts and no in-process watchdog lines. Wall time ran 1650s
    (max_skew=390s) from two pauses (~170s between 8:20:58 and 8:24:19 AM
    CT; ~220s between 8:30:19 and 8:34:28 AM CT). A third pause (~68s)
    after the watch ended was also classified correctly at 8:41:49 AM CT.
    `supervise.log` recorded `clock_jump` each time, including one with
    `file_age=235s` (the case that used to SIGTERM a healthy desk), and
    did not kill. After each resume, publisher and ws-pong ages dropped
    back under 15s within one 30s sample (scanner within two). `dmesg`
    logs `random: crng reseeded due to virtual machine fork` at each
    resume (kernel vmgenid). `dmesg -T` timestamps shift after later wall
    jumps, so the watch/supervise ISO times are the authoritative resume
    clock.


## Scanner re-check of fixable kills (owner request 2026-11-15 10:59 AM CT, t99u)
30. Most coins are ~1 minute old when the scanner first looks, so it killed them
    for things that can change with age (thin pool, concentrated top 10, early
    pump) and never looked again. Now a kill whose reason is `liq ...`,
    `top 10 hold ...` or `+N% in 1h` parks the coin as `status='recheck'` with a
    row in the new `rechecks` table, and the scanner re-scans it at the ages in
    `scanner.recheck_minutes` (default `5,10,20,30,45,60`, `off` disables;
    clipped to `scanner.max_age_h`). Permanent kills (not a pump mint, not
    SOL-quoted, copycat, never qualified) are never re-checked. Due coins join
    the normal room poll (same DexScreener batch / rate bucket / timeouts),
    bounded by `scanner.recheck_per_poll` (60) and `scanner.recheck_max_queue`
    (300; when full, new kills stay final). A re-check that passes goes to the
    auditor as usual (scan reason `recheck N: passed`); one that clears the
    filters but is still under min pool age / missing top 10 goes back to the
    waiting room (`recheck N: clears filters, back in waiting room`); one that
    still fails is recorded with verdict `recheck` (`recheck N: liq $3.0K ·
    next at 20m` or `· final`) so the night's kill count only counts the first
    kill. Past the 5h max age a parked coin is just killed. At start the
    scanner schedules recent fixable kills from before the restart.
    Same request: `scanner.max_top10_pct` 25 -> 30, and `auditor.max_top10_pct`
    25 -> 30 too (the auditor rejects at >= its bar, so leaving 25 would have
    rejected every 25-30% coin the scanner now lets through), and
    `analyst.min_score` 70 -> 60 for testing. `scanner.min_liquidity_usd` stays
    $10K. Modes, GMGN caps ($65 / 4) and the 0.02 SOL reserve were not touched.
    Desk restarted 11:03 AM CT (SIGTERM, then `run_desk.sh`).


## No scanner age limit + market-cap floor (owner request 2026-11-15 11:35 AM CT, t110u, "for testing")
31. `scanner.max_age_h` now accepts `0` / `off` (range 0-24, display "off") and is set to off.
    Off means no age cutoff in the scanner's decisions: a coin still in the waiting room past 5h is
    no longer dropped as "never qualified", and `recheck_minutes` are no longer clipped to 5h.
    The bookkeeping keeps a finite 24h horizon (`NO_AGE_LIMIT_HORIZON_MIN`) so dead coins that
    DexScreener never lists are not polled forever, parked re-checks are cleaned up after a long
    VM pause, and `backfill_room` only reopens drops from the last 24h. Re-checks keep their
    5,10,20,30,45,60-minute schedule. What it does NOT change: discovery is still only new
    PumpSwap migrations (PumpPortal websocket + GeckoTerminal new_pools catch-up), so older coins
    are never discovered; in practice the effect is limited to coins already in the waiting room.
    Age checks that remain: scanner `min_pool_age_min` 10m (waiting room) and auditor layer 6
    "Pool age" `auditor.min_pool_age_min` 10m (both minimums), and risk `timeout_h` 3h on held
    positions (not an entry check).
    New `scanner.min_market_cap_usd` = 30000 (aliases `min mc`, `market cap`, `min market cap`,
    `mc`; `30k` accepted; 0/off disables). Scanner kill `mc $X.XK` when DexScreener `marketCap`
    (fallback `fdv`) is below it; checked right after liquidity. Missing MC = `mc unknown` kill.
    Both are recheckable like `liq`. Scan JSON records `marketCapUsd`; Live feed rows show
    `MC … · liq …` (feed items carry `mc` / `liq`; SW `desk-shell-v8`). Modes, GMGN caps
    ($65 / 4), 0.02 SOL reserve, min score 60, liquidity $10K and top 10 30% untouched.
    0 gmgn_orders / 0 positions at restart; desk restarted 11:39 AM CT (SIGTERM, run_desk.sh,
    supervisor kept).


## Re-check only near misses (owner request 2026-11-15 12:26 PM CT, "use the margins")
32. New near-miss gates (Telegram-settable, `off`/0 disables each): `scanner.recheck_min_liq_usd`
    5000 (`recheck min liq` / `near miss liq`; `recheck liq` stays the executor setting),
    `scanner.recheck_min_mc_usd` 20000 (`recheck min mc` / `near miss mc`),
    `scanner.recheck_max_top10_pct` 40 (`recheck top10` / `near miss top10`),
    `scanner.recheck_max_h1_pct` 150 (`recheck h1` / `recheck pump` / `near miss pump`).
    At a coin's FIRST fixable kill the scanner looks at every fixable check that fails (liq, mc,
    top 10 if known, 1h change) and re-checks only if each failing value is within its gate
    (bounds inclusive: liq >= 5K, mc >= 20K, top10 <= 40%, h1 <= +150%). Unknown values never
    block, so `mc unknown` keeps re-checking. Otherwise the kill is final with reason
    `<reason> · too far for recheck` and scan JSON `tooFar` lists why; such reasons are never
    fixable, so the start-up backfill skips them, and the backfill applies the same gate to
    older kills (liq/top10/h1 from the coins row, mc parsed from the reason). Later re-checks are
    not gated and keep their schedule (`scanner.recheck_minutes` = 5,10,45 in DB, unchanged).
    Coins already parked before the restart keep their schedule. No other setting changed.
    0 gmgn_orders / 0 positions; restarted 12:28 PM CT (SIGTERM pid 313684, run_desk.sh ->
    pid 320499, supervisor 243183 kept).


## Wider exits: -15% stop, 20% trail (owner request 2026-11-15 12:36 PM CT)
33. `risk.stop_pct` 6 -> 15 and `risk.trail_pct` 12 -> 20 via Settings.set (source
    `chat: owner asked 2026-11-15 12:36 CT`; neither key is protected, so no force). These are
    shared: the GMGN hands-off condition orders (`gmgn_trader.conditions`: loss_stop
    price_scale, loss_stop_trace drawdown_rate, profit_stop_trace drawdown_rate; plus the
    repair stop_loss check_price and the local exit watch) and the FOMO/PAPER Risk agent all
    read them from settings on every buy, no constants. `risk.trail_start_pct` (+20%) and
    `risk.timeout_h` (3h) unchanged. Telegram buy/exit text and the app pills/GMGN card render
    from settings; the app.js fallback text changed 6/12 -> 15/20 (SW `desk-shell-v9`). Test
    `tests/test_exits_15_20.py`. Defaults in config.py stay 6/12 (DB value wins). 0 gmgn_orders /
    0 positions; restarted 12:37 PM CT (SIGTERM 320499 -> pid 326182, supervisor 243183 kept).


## Dev already out and steady is OK (owner request 2026-11-15 12:48 PM CT)
34. Auditor layer 3 (Dev wallet) used to reject on: no creator / no RPC balance (`no data: dev`),
    dev holding >= `auditor.max_dev_pct` 5% (`dev holds N%`), and ANY drop in the dev's balance
    since the scanner captured it at migration (`dev sold`; 3 of the 5 audit rejects so far).
    New: when the balance dropped but the dev now holds < 0.1% of supply (`devexit.DEV_OUT_PCT`,
    dust counts as out), the auditor finds the dev's last sell and passes if it was more than
    `auditor.dev_exit_wait_s` (60s) ago and the price is not more than
    `auditor.dev_exit_max_drop_pct` (20%) below the price at that sell. Exactly -20% passes.
    Layer text e.g. `0.0% · dev out 4m ago, price +3% since`. Fails: `dev selling (last sell 45s
    ago)`, `dev out 16m ago, price -95% since`, `dev sold (sell time unknown)`. Dev still holding
    >= 0.1% after selling stays `dev sold`; the other rules are unchanged.
    Sell timing (`devexit.last_dev_sell`): derive the dev's associated token account for the mint
    (token program from the mint's owner, Token-2022 for current pump mints), getSignaturesForAddress
    (newest 10), then getTransaction on up to 5 successful ones; the newest where the dev's
    pre/postTokenBalances for this mint went down gives the blockTime. Works when the account was
    closed. Unknown if the dev used a non-ATA account, the sell is older than the last 10 ATA txs,
    or the RPC fails -> fail as before. Sell price: the desk's own `prices` sample closest to the
    sell within 180s (scanner polls room / re-check coins about once a minute). Current price,
    m5, h1: DexScreener. If no sell-time price: fallback passes only if m5 > -20% and h1 > -50%
    (`CRASH_H1_PCT`). Live check: 9Aixk…pump (rejected 12:43 `dev sold`; dev out 12:34:50) and
    39fQb…pump both resolved their sell time and sell price; both are now -95% or more since.
    0 gmgn_orders / 0 positions; restarted 12:51 PM CT (SIGTERM 326182 -> pid 333722, supervisor kept).


## Analyst paper bypass + Real | Paper app tabs (owner requests 2026-11-15 4:03 / 4:05 PM CT)
35. New setting `analyst.paper_bypass` (bool, default False; Telegram alias `paper bypass`), turned ON for testing
    (change_log source `chat: owner asked 2026-11-15 16:03 CT (testing)`). When a coin FAILS the analyst gate, the
    setting is on, AND `desk.mode` is PAPER, `Analyst.forward` still sends it to the executor with `bypass=True`.
    The real score and failed reasons are recorded exactly as before (analyses row, reject activity, skip row).
    Executor, for bypass items: refuses (no signal, no push, no position) unless desk mode is PAPER; NEVER calls
    `gmgn.on_pass` (GMGN paper or live); runs the normal FOMO PAPER fill with the push prefixed
    `PAPER · BYPASS · score N ·`, the position named `BYPASS · <name>`, `signals.reason='analyst bypass'` and
    `executions.reason='analyst bypass'` (json `bypass: true`) so stats can split them. FOMO links unchanged
    (links.py, r=savipww). Normal risk exits apply (-15% stop / 20% trail). Coins that pass the analyst are
    unchanged: GMGN LIVE still only sees coins with score >= `analyst.min_score` (50). Test
    `tests/test_analyst_bypass.py`. Turn off with `set paper bypass off` (or the settings API).
    App: Home now has a `Real money | Paper` toggle (#/home, #/paper). Real = GMGN LIVE orders + LIVE positions,
    the wallet card and real P&L (tonight / all time). Paper = FOMO practice balance + chart, every PAPER trade
    (FOMO paper and GMGN paper), bypass rows badged `BYPASS · score N`. New encrypted feed file `trades.json`
    (publisher `Builder.trades`, no broker ids/bodies; test `tests/test_publisher_trades.py`). Live | Scores,
    candle background and coin detail unchanged. SW `desk-shell-v11`.


## Owner override from the app (owner request 2026-11-15 4:22-4:23 PM CT; "pick paper or real money each time")
36. The app stays read-only. On Analyst rejects only (never Scanner/Auditor kills; safety checks stay), the Live feed row
    and the Scores detail show `Override · Paper` and `Override · Real $`. They are Telegram deep links:
    `https://t.me/Denarpobot?start=ovp_<mint>` / `ovr_<mint>` (bot username from getMe, cached in meta `tg_username`,
    published as `tgBot` in feed.json/scores.json). Shown only while the reject is the coin's newest Analyst decision,
    <= 30 min old, not bought, and no override was used for that mint (publisher flag `overridable` + app age check).
    Telegram (`telegram.cmd_override`, `overrides.py`): owner chat 9127354951 only (non-owner messages/callbacks are
    ignored; the non-Telegram command path is refused).
    - ovp: one FOMO PAPER fill at a fresh price via the executor (`override=True`): push `PAPER · OVERRIDE · score N ·`,
      position `OVERRIDE · <name>`, signals/executions reason `owner override`, normal -15/20 risk exits. Desk must be
      PAPER. Never GMGN.
    - ovr: confirm message (coin, score, fresh price, % since reject, liquidity, MC, size, caps, exits) with Confirm /
      Cancel. Nothing happens without Confirm. Confirm expires after 5 min. The override is marked spent BEFORE the buy, so
      it works once per mint. On Confirm: GMGN must be LIVE, enabled, not halted; liquidity >= `scanner.min_liquidity_usd`;
      price not down > 20% since the reject (price at decision now stored as `priceUsd` in analyses.json); reject
      <= 30 min old. Then `GmgnTrader.on_pass` as a normal buy: $65/trade, 4 tickets/night, 0.02 SOL reserve, fresh
      wallet check and the -15% stop / 20% trail condition orders all apply unchanged. gmgn_orders.reason gets
      `owner override` (refusals `owner override: <reason>`). The result (fill or refusal) is pushed as the reply.
    Every attempt is logged in the new `overrides` table (asked / confirmed / done / refused / blocked / cancelled /
    expired / superseded) and logs/override.log. App: OVERRIDE badge on Real/Paper trade rows. SW `desk-shell-v13`,
    `?v=13`. Tests `tests/test_overrides.py` (8).


## Override buttons vs the analyst paper bypass (review fix 2026-11-15 4:30 PM CT)
37. With `analyst.paper_bypass` on, every Analyst reject got a PAPER position, which made `overridable` false, so the
    override buttons never showed. Now the feed/scores items carry per-button flags `overridablePaper` /
    `overridableReal` (`overridable` = either). Analyst-bypass buys (signals/executions reason `analyst bypass`,
    position `BYPASS · …`) hide ONLY the Paper button (app shows "On paper (bypass)"); Real $ still shows under the
    same 30-min / newest-decision / used-once rules. Any GMGN order tonight not refused/skipped, any non-bypass FOMO
    buy, or a used owner override hides both. Telegram: ovr on a bypass-paper coin works with every existing check;
    ovp on it replies "already on paper". Tests in `tests/test_overrides.py` (+4). SW `desk-shell-v14`, `?v=14`.


## Stage pings (owner request 2026-11-15 4:48 PM CT)
38. New setting `alerts.stage_pings` (bool, default True; `set stage pings off`). Owner-only Telegram pushes (existing
    notifier path, chat 9127354951) when a coin passes each stage, one per (night, stage, mint), deduped in the new
    `stage_pings` table (survives restarts and re-checks):
    - Scanner pass (incl. a re-check pass, suffix `· recheck N`): `✅ Scanner pass · <name> · liq $X · MC $Y` +
      "Open on FOMO" button (links.py, r=savipww). Sent only when the coin is first handed to the Auditor.
    - Audit pass: `🛡️ Audit pass · <name> · top10 N%` (Auditor layer 4 value).
    - Analyst pass: `🎯 Analyst pass · score N · <name>` / "Buy flow next."; the analyst waits at most 3s for it so it
      lands before the buy push.
    - Analyst reject: `Analyst · score N (min M) · <name>` + failed reasons + note that override buttons are in the
      app; inline URL buttons to the same deep links (`t.me/Denarpobot?start=ovp_/ovr_<mint>`). With the paper bypass
      on (desk PAPER) only `Override · Real $` is offered since the bypass already paper-buys it.
    Pings are background tasks (`stage_pings.py`); no trading decision, queue or setting changes. Tests
    `tests/test_stage_pings.py` (7).


## First LIVE GMGN buy: stop-attach race (incident 2026-11-15 6:11 PM CT, nema, gmgn_orders id 1)
39. What happened: owner override (real $) bought 1,334,328.338343 nema for 0.6553532 SOL (wallet -0.664625572 SOL incl.
    fees/rent). GMGN DID attach the swap's condition_orders as its own smart_trade strategy (order 6e4a1520, created 1s
    after the buy), but neither the swap nor query_order response carries `strategy_order_id`, so the desk thought
    exits were missing and "repaired" 3s after the swap (tokens not landed: `amount_in must be greater than zero`),
    market-sold (od..1c09 confirmed: 1,334,328.338343 nema -> 0.665785698 SOL; GMGN canceled its strategy,
    `token_clear`), then a racing second settle (watcher on the 'pending' row) repaired again and sent a second sell
    (InsufficientBalanceErr) and pushed "sell FAILED, sell it yourself" although the wallet held 0 nema.
    Real result: wallet 1.019270006 -> 1.012359329 SOL = -0.006910677 SOL (about -$0.50, -1.04%), which includes
    network/priority/tip fees and ~0.00204 SOL rent still in the now-empty nema token account. Row 1 corrected
    (closed, exit `no server-side exit (stop attach race)`, exit $0.000036135, pnl -$0.50, -1.04%).
    Fix (agents/gmgn_trader.py): settle runs once per order (`_settling`; the watcher skips those orders). On a confirmed
    fill without a strategy id, `ensure_exits` polls up to ~45s (15 x 3s): GMGN's open strategies for the mint
    (`find_strategy`, the source of truth) and the on-chain token balance (`token_balance`, GMGN holdings fallback).
    Only after a ~12s grace and with tokens held does it create a stop, with `amount_in` = the real held/filled raw
    amount, retrying while GMGN says amount_in is 0. Market sell only if that still fails, through `safe_sell`: never a
    second sell while a previous sell is pending/confirmed, never a sell with 0 tokens held. Alerts reflect the real
    on-chain balance ("sell it yourself" only when tokens are actually still held). The watcher closes with the real
    sell report (SOL out vs SOL in). Override confirm reply states the true exit state. Tests
    `tests/test_gmgn_attach_race.py` (5). No settings or modes changed.

## 40. Scanner tab (v15)
Third segment Live | Scores | Scanner. publisher.scanner_feed() writes encrypted scanner.json: newest 100 scans tonight, each with liq/MC/top10/h1/pump/SOL value vs bar (bars read from settings at build time), a pass/waiting/recheck/kill pill, recheck number and next recheck time, kill reason and a links.py FOMO link (r=savipww). Header counts are for the last hour: distinct scans seen, passed/killed by verdict, and coins currently in status 'recheck'. Read-only view; no trading paths touched.

## 41. Young pools first + MC surge re-scans (owner 2026-11-15 6:52 PM CT)
- **Young first** (`scanner.young_priority_min`, default 60, 0 = off; aliases "young first", "young priority", "young"): each poll the waiting room, due rechecks and surge coins are sorted surges first, then pools younger than N min (youngest first), then everything else in its old order. The recheck per-poll limit picks young pools first too. Older coins are still scanned every poll; nothing is excluded.
- **Surge watch**: a separate `surge` loop (own heartbeat, watchdog-restarted like the others) polls DexScreener `tokens/v1` (30 mints per call) every `scanner.surge_poll_s` (default 10s) for up to `scanner.surge_watch_max` coins (default 150, 0 = off; youngest first). Watched coins are coins seen tonight in the waiting room, in rechecks, or killed for liq / MC / 1h pump (including "too far" near-misses). Safety kills are never watched: not a pump mint, not SOL-quoted, copycat, any scanner top-10 kill, dropped "never qualified".
- A surge means MC is at least `scanner.surge_pct` (default 25%) above the lowest MC seen in the last `scanner.surge_window_s` (default 60s). It is logged in the `surges` table and the coin goes to the front of the queue. The scanner is woken for a fresh full scan right away, not at the next 60s poll. All scanner checks run unchanged, then the auditor and analyst. A surge passes nothing by itself, and a failing coin stays killed. If it can't pass yet (pool age or top 10 unknown), it goes back to the waiting room. Each mint then has a cooldown of max(5 × window, 5 min). A surge also needs the new MC to be at least $5K (SURGE_MIN_MC_USD): in the first live minute a dust pool at $14 MC "surged" +56%.
- Tags: the scans row and json carry `surge`. The stage pings show "⚡ Surge +N% in 1m": the scanner reads it from the item, and the auditor and analyst read it from `surges` (last 30 min). The Scanner tab shows a ⚡ pill, a surge count for the last hour and the surge and young settings. App v16.
- Rate budget: at 150 coins that is 5 calls every 10s, about 30 per minute, from the shared 250/min DexScreener bucket. A sweep is skipped when the bucket is already at 60% or more in the last minute, so the scanner, risk and auditor keep priority. PumpPortal trade subscriptions were not used: the desk keeps ONE PumpPortal socket for migrations, and DexScreener MC is what the scanner already decides on.

## 42. LIVE GMGN closes come only from the chain (The Same Coin, gmgn_orders id 2, 2026-11-15)
- **Incident:** the owner's Real $ override bought SAME at 7:00:32 PM CT (CEd1TApS: -0.669872226 SOL, +1,486,846.490944 SAME). At 7:01:44 PM CT the desk marked it closed: 'server', +$2.29 / +4.82%, and it pushed "sold (server-side exit) · about +4.8%". GMGN's loss_stop (strategy 5b0a9c45) really sold at 7:02:57 PM CT (3WZqAqbj: +0.576123734 SOL), a loss.
- **Root cause:** `_live_tick` read GMGN `wallet_holdings` with `holdings.get(mint, 0.0)`. A mint missing from the response counted as "0 held", and after 60s that meant closed. The endpoint returns 50 rows per page with a `next` cursor (ignored) and lags the chain, so the 7:01:44 PM CT read (the first live tick past 60s) had no SAME while the wallet still held every token. The exit price was DexScreener's last price, so the "+4.8%" was invented. Neither the 7:01:30 PM CT h8zb4mgv tx (pump.fun DistributeFeeToHolders, +0.000901172 SOL, no token change) nor the strategy caused it: the strategy stayed open until the stop fired.
- **Fix (chain.py, GmgnTrader.check_closed):**
  - A LIVE order closes only when (1) the buy tx is visible on chain, (2) the on-chain token balance (getTokenAccountsByOwner; an RPC failure is "unknown", never 0) is ≤ 0.1% of the tokens bought, and (3) sell tx(s) moving those tokens out are found in the wallet's recent signatures.
  - Exit and P&L use the wallet's real SOL deltas from the buy and sell txs (fees and rent included) at the order's stored sol_usd. exit_reason comes from GMGN's strategy history (the condition with status success: loss_stop → 'server-side stop', loss_stop_trace → 'server-side trailing stop', profit_stop_trace → 'server-side trail (take profit)'), or the desk's own sell reason.
  - If the balance is 0 but the sell tx isn't visible yet: status 'exiting' and ONE push "sold, confirming result", then one "final result" push with the chain numbers.
  - GMGN wallet_holdings is no longer fetched by the watcher.
- **Entry:** the real fill, (SOL paid ÷ tokens received) × sol_usd, from the buy tx (`entry_src='chain'`). GMGN's fee-less report price is used only until the buy tx is visible, and the watcher then replaces it.
- **Corrections (audit column + change_log; DB backup in data/):**
  - id 2: entry 3.2398e-05, exit 2.7864e-05, -$6.74 / -13.99%, 'server-side stop', closed 7:02:57 PM CT.
  - id 1: entry 3.6102e-05, exit 3.5727e-05; P&L unchanged at -$0.50 / -1.04%.
- New gmgn_orders columns (auto-migrated): sell_tx, entry_src, confirm_push_at, audit.

## 43. Settings written outside the desk hot-load (2026-11-15 7:12 PM CT)
- Settings.sync(), called every 5s from the heartbeat loop: when change_log has a new row, non-protected keys are reloaded from the settings table and listeners fire. Modes, GMGN caps and the live gate (PROTECTED) still need their Telegram flow or a restart.
- Why: the owner's analyst.min_alive_6h=0, min_organic=0 and max_chase=1 were written at 7:12:08 PM CT, 51s after pid 494828 started, so the running desk kept the old bars.
- Loads with the next restart.
- Same session: gmgn_orders id 3 (Cyber Dacity Coin) was falsely closed by the pre-#42 code at 7:10:14 PM CT. I reopened it at 7:13 PM CT (DB backed up, audit note). The new watcher picked it up and replaced the entry from the buy tx (1.7696e-04, chain).

## 44. Adaptive LIVE GMGN size + max 4 open (owner 2026-11-15 8:33 PM CT)
- **Sizing:** each GMGN buy is `gmgn.cap_trade_usd` ($50) when free SOL covers it, else `gmgn.min_trade_usd` ($20), else it is skipped with a plain reason.
  - Free SOL = wallet SOL (fresh /v1/user/info) - `gmgn.sol_reserve` - lamports committed to in-flight LIVE buys (submitting/pending).
  - A tier fits when input + GMGN's 1% fee (charged on top) + priority/tip + ~0.0021 SOL token-account rent fit inside free SOL. That cost is from The Same Coin's real buy.
  - The executor's liquidity cap (`executor.max_pool_pct`) still limits the size.
- GMGN size no longer comes from the FOMO executor (stack % with the $47.50 min-ticket bump), so the $50 tier really is $50. FOMO paper sizing is unchanged.
- **Max open:** `gmgn.max_open` (4) caps GMGN positions per mode at once, counting pending + open + exiting. A 5th buy is refused before any spend ("4/4 GMGN positions already open (max 4 at once)"); check_caps enforces the same rule.
- min_trade_usd and max_open are cap keys: PROTECTED, settable only with force (CAP_KEYS).
- `cap_trade_usd` default is now 50. Set in desk.db with force and source 'chat: owner asked 8:33 PM CT': cap 50 (was 20), min 20, max_open 4.
- Pushes: "Buying X · $50.00 (0.69 SOL) · n/4 open" and "Bought X · $50.00 · n/4 open".
- The status line shows the size, the fallback, free SOL → next size, and n/4 open. The override ask shows "Size $50.00 ($20.00 if free SOL is short)" and the open count.
- `gmgn live` now checks that the $20 fallback fits.

## 45. Below $20, buy whatever free SOL covers, down to $1 (owner 2026-11-15 8:40 PM CT)
- pick_size order: $50 (`gmgn.cap_trade_usd`) if it fits → $20 (`gmgn.fallback_trade_usd`, new; keeps the 8:33 PM tier) → the largest whole-cent amount whose full cost fits free SOL, down to the floor `gmgn.min_trade_usd` ($1) → skip ("free X SOL can't cover even $1.00 …").
- Full cost = input + 1% GMGN fee on top + priority/tip + ~0.0021 SOL rent. Free SOL = wallet - 0.02 SOL reserve - in-flight buys. The size never exceeds $50 or the pool cap.
- The $1 floor keeps a buy from being dust that fees eat. All three sizes are cap keys (PROTECTED, force only), set with source 'chat: owner asked 8:40 PM CT'. max_open (4) is unchanged.

## 46. Re-entry after a LIVE GMGN exit (owner 2026-11-15 8:52 PM CT; bounce 7% at 8:53 PM CT)
"Make it to where coins like the cat one that just sold get a recheck and buy if they start coming back after sell."
- Every LIVE GMGN close (any exit reason, any coin) arms a `reentry_watch` row from the chain close (`check_closed`), for
  `gmgn.reentry_watch_min` (60) minutes from the sell. Post-sell low seeded from the last DexScreener price before the sell.
- `reentry.py` polls every `gmgn.reentry_poll_s` (15s), one batched DexScreener tokens call for all watches; tracks the low,
  price, liquidity, m5 buys/sells. Heartbeat "reentry".
- Trigger: price ≥ low × (1 + `gmgn.reentry_bounce_pct`/100) (7%) AND m5 buys > m5 sells.
- Drop: liquidity down > `gmgn.reentry_max_liq_drop_pct` (50%) since the sell, or under `scanner.min_liquidity_usd`;
  also when the desk already holds the mint. Expire at the window end.
- On a trigger: full Auditor (`reentry=True`, still refuses a coin that went red tonight), then the Analyst with current
  gates (`reentry=True` skips only the once-per-night analyses guard), then `gmgn.on_pass(..., reentry=info)`: normal
  adaptive size, max open, caps, same server-side exits. GMGN only; the FOMO executor is not involved.
- One trigger per watch (a reject ends it); `gmgn.reentry_max_per_coin` (1) re-entry orders per coin per night,
  counted from gmgn_orders reason 're-entry'. A closed re-entry doesn't arm another watch once the limit is used.
- Labels: stage pings "🔁 RE-ENTRY · …" (own dedupe stages reentry_trigger/reentry_auditor/reentry_analyst, no override
  buttons); GMGN pushes "GMGN · RE-ENTRY · Buying X · $50.00 (… SOL) · bounced +N% off post-sell low · n/4 open", and
  the Bought / sold / final result pushes for that order carry "RE-ENTRY · ".
- `gmgn.reentry_enabled` true (source 'chat: owner asked 8:52 PM CT'); `gmgn.reentry_bounce_pct` 7 (source 'chat: owner
  asked 8:53 PM CT'). None of these are protected.
- scanner.json gets `reentry` (watch list) and `limits.reentry`; data only, web/ unchanged.
- Seeded: ni hao cat (order 5, sold 8:36:51 PM CT, trailing stop), watched until 9:36:51 PM CT.

## 47. Phone app stuck on old data (2026-11-16 ~4:32 AM CT)
The Pages site kept serving state.json from 9:22 PM CT (2026-11-16T03:22:40Z) for 7+ hours while
the desk published a fresh gist every minute and the publish workflow reported success.
Root cause: `actions/deploy-pages` uses `GITHUB_SHA` as `pages_build_version`. Data changes live
in the gist, so the repo SHA did not change; every deploy reused the same version id
(`bbcb48e…`). After a mid-flight cancel or a failed deploy, GitHub Pages treated later
same-version deploys as already done and left the live files at 03:22. A later deploy briefly
updated the site at 10:33 UTC, then it stuck again. Unauthenticated gist fetches also returned
intermittent 403s.
Fix: the Pages API requires `pages_build_version` to be a git SHA that exists in the
repo (a gist revision 404s) and `actions/deploy-pages` always sends `github.sha`, so
data-only deploys reused one version. The workflow force-pushes a unique empty-tree
commit to the `pages-deploys` branch (no files, no secrets; that branch is allowed in
the github-pages environment) and deploys that SHA via the Pages API.
`cancel-in-progress` is false (Actions starter default) so a new run cannot cancel a Pages
deploy mid-flight; gist fetch retries plus a raw-URL fallback; the publisher skips dispatch
while a run is in progress (gist is still updated) and reads back the live state.json ts,
logging and Telegram-alerting when it is more than 15 minutes old (30 min alert cooldown).

## 48. 5-minute stop-loss grace on new GMGN LIVE buys (owner 2026-11-16 2:44 PM CT)
"Can we have the stop loss turned off for the first 5 minutes unless we see a steep drop in mc", then "sell early if it drops 30% from entry".
- New settings, not protected, hot-reloaded by Settings.sync: `risk.grace_min` (default 5, 0 = off, 0–60) and `risk.grace_stop_pct` (default 30, 1–90).
- On a new LIVE buy (including re-entry and owner override) with grace on, the swap's condition_orders are a server-side `loss_stop` at -grace_stop_pct and `profit_stop_trace` from +trail_start_pct. The drawdown trail (`loss_stop_trace`) is skipped during grace so a 10% peak-to-trough dip can't sell it early. PAPER simulates the same rules.
- `grace_until` and `exits_phase` ('grace' | 'normal') are stored on `gmgn_orders` at fill time (auto-migrated columns). After `grace_min` from the fill — or immediately on resume if the box was paused past the window — the desk replaces those exits with the normal set (`loss_stop` at -stop_pct, `loss_stop_trace`, `profit_stop_trace`) through GMGN's strategy API.
- Swap order: try to create the new strategy first, then cancel the old one, so a stop is always on. If GMGN rejects a second strategy, cancel then create with retries. If the old cancel fails but the new stop is on, both stay (the tighter one will fire first) and Telegram is alerted. If cancel succeeds and create cannot be attached (including a fallback limit_order stop at -stop_pct), the desk market-sells and alerts, same last resort as a missing-strategy repair. Alerts for a stuck cancel are not repeated every tick.
- If, at swap time, the price is already below -stop_pct, attaching the tighter stop may sell immediately. That's intended.
- Existing open positions with no `exits_phase` (The Great Blackout, id 16, and any other pre-change row) are left alone; their exits stay as they were at purchase.
- Telegram buy / bought pushes and the app (`exits.label`) say "stop -30% for first 5 min, then -15%". After the swap they show the normal stop and trail. App shell v17.
- A mid-grace repair (GMGN didn't attach the swap's conditions) uses a server-side limit stop at -grace_stop_pct, then the same promote path later.

## 49. Surge-top sell on open GMGN positions (owner 2026-11-16 4:26 PM CT)
"If it had bought a stock and the stock surges really fast then tops out it will sell."
- New settings, not protected, hot-reloaded: `risk.surge_sell_enabled` (true), `risk.surge_min_pct` (25), `risk.surge_window_s` (180), `risk.surge_top_drop_pct` (8).
- New desk job `gmgn_surge` (heartbeat `gmgn_surge`) in agents/gmgn_trader.py checks every open GMGN position about every 3s with ONE DexScreener `tokens/v1` call for all open mints (~20 calls/min, through the shared 250/min bucket; a 429 backs off `risk.backoff_429_s`). No call when nothing is open.
- Surge (arms): price is above entry AND it is up >= surge_min_pct from the lowest price seen in the last surge_window_s (the buy price counts as the starting low for the first window), OR up >= 20% from the lowest price in the last 60s (code constant). A bounce that stays under entry never arms.
- Top (sells): once armed, the desk tracks the post-surge peak; when price falls surge_top_drop_pct (8%) from that peak it market-sells 100% through the existing `safe_sell` path, exit_reason `surge top`, then cancels the position's server-side exits (known strategy id, then any other open strategy on that mint). The close is confirmed from the chain by the normal watcher (DECISION 42) on its next pass, which sends the usual "GMGN · <name> sold (surge top) · ±$ (±%)" ping. A "surged +X% then topped, market-selling" push goes out at sell time.
- Buy/sell counts were considered for the top signal; DexScreener only gives 5-minute txn buckets, so the top is price-only.
- Works during the 5-minute grace window (it is independent of exits_phase). It skips any order that a settle/grace-swap is touching (`_settling`), and any order not 'open' or with a sell already sent.
- No double sell: if the wallet already holds 0 tokens (a server-side exit fired), it does not sell and does not set exit_reason; it marks the row due so the watcher records the real server-side reason. If the market sell fails, server stops stay on, Telegram is alerted once, and it retries after 15s while still below the top line.
- PAPER positions use the same rule and close at the observed price.
- Surge state is in memory; after a restart it rebuilds from the next samples (the buy price is reused as the low only inside the first window).
- Limitation: DexScreener prices are cached upstream and can lag the chain by several seconds, so the actual sell can land below the -8% line on a fast dump.

## 50. Pinned requirements + venv self-heal (owner 2026-11-16 4:26 PM CT)
After a box restore dropped the gitignored .venv (desk down 3:23–4:16 PM CT), `requirements.txt` is pinned from the working venv's freeze (incl. pytest). `run_desk.sh` (also used by supervise_desk.py, main.py's respawn and desk-health) checks `.venv/bin/python` can import httpx/websockets/cryptography; if not, it rebuilds .venv with python3.13 and `pip install -r requirements.txt` under a flock (about 13s), then starts. Healthy path adds ~0.1s.

## 51. Scan coins beyond pump.fun (owner 2026-11-16 5:22 PM CT)
"Can we set it to look at not only pump fun coins."
- New setting `scanner.sources` (choice `all` | `pump`, default `all`, hot-reloaded, aliases "sources", "scan sources"). `pump` restores the old behaviour exactly (any non-`…pump` mint is killed "not a pump mint" at intake, in decide, and is never surge-watched).
- New setting `scanner.other_max_mc_usd` (default $10,000,000, 0 = off). Non-pump coins only: a coin above it is killed "too big: mc $X" (permanent, never re-checked). Pump mints are unaffected.
- Sources added (no new rate-limit families):
  1. PumpPortal `subscribeMigration` (same single socket): it already carried non-vanity pump.fun graduates (pool `pump-amm`, mint not ending in `pump`) and LetsBonk graduations (pool `raydium-cpmm`). These were killed before; now they go through the normal filters.
  2. GeckoTerminal `new_pools` (same pages the WS-gap backstop already fetches each poll, so zero extra calls): SOL-quoted non-pump pools on graduated DEXes (`sources.GRADUATED_DEX_GECKO`: PumpSwap, Raydium AMM/CPMM/CLMM, Meteora DAMM v1/v2/DLMM, Orca, …) with reserve >= $1,000 at intake. Bonding curves (pump-fun, meteora-dbc, raydium-launchlab, moonshot, boop) are skipped, same as pump.fun coins before graduation. Feed name `new_pools`, pool_label = Gecko dex id.
  3. DexScreener `token-profiles/latest/v1` + `token-boosts/latest/v1` (Solana, non-pump), once a minute, plus one `tokens/v1` lookup for unseen addresses: about 3 calls/min through the shared 250/min dex bucket. Admitted only with a graduated pool and an oldest pool younger than the watch window; migrated_at = oldest pool's pairCreatedAt. Feed name `dex_latest`, pool_label `dex:<dexId>`. Each address is looked up once per run.
- Pair choice (`pick_pair`): pump mints unchanged (PumpSwap only). Other mints: the most-liquid non-bonding pool, SOL-quoted first (a non-SOL best pool still gets the existing "not SOL-quoted" kill).
- Exclusions for non-pump coins: stablecoins, SOL and liquid-staked SOL, wrapped BTC/ETH, and big established tokens (JUP, BONK, WIF, RAY, PUMP) by mint list or stable symbol → "excluded: X" (permanent). Also "old token: first pool Nh ago" when the token's OLDEST DexScreener pool is older than the watch window (scanner.max_age_h, 24h horizon when off), so a brand-new pool on an old token never counts as a new coin.
- All existing filters, near-miss re-checks, age priority, surge watch, auditor and analyst are unchanged and apply to every source.
- Holder math (scanner top 10 + auditor layers 4/8): program-wide pool authorities (Raydium AMM v4, Raydium CPMM, Meteora DAMM v2) are excluded like the pool address, since non-pump pool vaults are owned by those, not by the pool. Both Token and Token-2022 accounts were already read.
- Dev check (auditor layer 3) for non-pump coins: creator comes from RugCheck `creator` (captured at intake, as for pump.fun migrations; DexScreener has no creator field). `creator_balance_raw` is the creator's balance when the desk first saw the coin (pool creation for new_pools, first sighting for dex_latest), instead of at pump.fun migration. No creator or no balance → "no data: dev" red, the same rule as today. The dev-exit timing check reads the mint's real token program (Token or Token-2022).
- Liquidity layer: RugCheck markets[].pubkey matches the DexScreener pairAddress for Raydium/Meteora/PumpSwap pools (verified live), so lp lock is read the same way; no matching market → "no data: liquidity" red as today.
- Telegram stage pings end with "· via <launchpad>" (pump.fun, letsbonk, meteora, raydium, pumpswap, …). Scanner log lines end with `src=<launchpad>`; the app's scanner check "Pump mint" becomes "Source (<launchpad>)" in `all` mode.
- GMGN buy/sell path has no pump-mint assumption (any SPL mint; token_balance reads Token and Token-2022 accounts via getTokenAccountsByOwner with a mint filter).

## 52. Desk-side trailing take-profit + USD limit stops (owner 2026-11-16 ~6:00 PM CT)
"Can we keep it the same but make the take profit work". The 5-minute grace setup is unchanged.
- Problem: after grace, GMGN rejects the smart_trade swap ("condition_orders must contain exactly one buy_low entry") for positions it didn't open through a swap with conditions, so promote fell back to a limit_order stop_loss only and no take-profit ran. Adopted app buys (#26/#27 Debu, #30 Mooncoin) were the same. The row's `conditions` still claimed the trails.
- Found while checking: `stop_strategy_body` sent limit-order `check_price` in SOL. GMGN compares limit-order check_price in USD (its own condition check_prices and an app-made take_profit are USD-scale), so every desk limit stop sat ~99% under entry and never fired. Debu #27 (-63%) and Mooncoin #30 (-69%) were sold from the GMGN app with the stops still unfired (both strategies show `canceled` at the sell second, not triggered). Fixed: check_price = entry_usd * (1 - stop_pct/100). Jensen Huang #28's stop d67d68e7 (5.50e-7) was replaced by 0a154b84 at 3.909e-5 USD (-20%), create-then-cancel, 6:10 PM CT.
- New job `gmgn_trail` (heartbeat `gmgn_trail`), every ~3s, one DexScreener call for the eligible mints: open LIVE orders whose live exit is a limit stop only (`limit_stop_only`: repair has "stop_loss strategy created" or `limit_stop`, or conditions without profit_stop_trace). Promote fallback now records `limit_stop` and stop-only conditions, and its push says the take-profit trail runs from the desk.
- Rule (`desk_trail_check`, settings read live every tick, nothing hardcoded): arm once peak >= entry * (1 + risk.trail_start_pct); armed and price <= peak * (1 - risk.trail_pct) -> market-sell 100% via `safe_sell`, exit_reason `desk trail`. Backup desk stop at -stop_pct (-grace_stop_pct inside an order's grace) -> `desk stop`. The GMGN limit stop stays on until our sell is sent, then the mint's open strategies (STMix and LimitOrder) are cancelled. Same guards as the surge sell: skips `_settling`, never a second sell, 0 held -> no sell and the watcher records the real reason; failed sell -> one alert, retry after 15s.
- First sight (new position, restart): the peak is seeded from the row's peak, but if price is already under that trail line the trail restarts from the current price, so a restart never sells on a stale peak.
- Applies regardless of `no_surge` (that flag is the surge rule only). Smart_trade positions with server-side trails are not touched. Never buys, never adds a buy_low. Trails run only while the desk is awake; the GMGN -stop_pct stop is server-side.
- `Gmgn.strategy_orders` takes `group_tag` ('STMix' default, 'LimitOrder'). Tests `tests/test_gmgn_desk_trail.py`; two older tests updated to the USD check_price.

## 53. Market-cap approval for GMGN LIVE buys (owner 2026-11-16 6:08 PM CT)
"Add a market-cap approval cap": above $300K, ask instead of auto-buying.
- New setting `gmgn.approve_above_mc_usd` (code default 0 = off, not protected, hot-reloaded); set to 300000 by the owner's request (change_log source 'chat: owner asked ...').
- In `GmgnTrader._on_pass`, LIVE only, after the open/once-per-night/halt/max-open checks and before sizing: if the coin's market cap (from the executor's DexScreener pair, else a fresh DexScreener read) is above the limit, or unknown, nothing is bought. A row goes into the new `gmgn_approvals` table and the owner chat (the notifier only sends to OWNER_CHAT_ID; callbacks and text from any other id are ignored) gets "GMGN · APPROVE? <coin>" with market cap, price, liquidity, score, the FOMO link from links.coin_url (r=savipww), and buttons Approve buy (`gmap:<id>`) / Skip (`gmsk:<id>`) / Open on FOMO. Text fallback: "approve <id>" / "skip <id>". At or under the limit, unchanged. PAPER never asks.
- Approve: the request is spent first (a second tap can't buy twice), then a fresh DexScreener check: GMGN must still be LIVE, liquidity >= scanner.min_liquidity_usd, price not down > 20% since the ask. Then the normal `on_pass` buy with approved=True: every cap, size, reserve, grace and exits apply unchanged.
- Expiry: 10 minutes. The GMGN watcher marks it expired and pushes "approval expired ... Nothing was bought." A late Approve is refused. A pending ask isn't repeated; after Skip / expiry the same coin isn't asked again that night (re-entries can ask again).
- Tests `tests/test_gmgn_mc_approval.py`.
- (52, follow-up 6:15 PM CT) The desk trail never sells when the wallet balance can't be read (retries in 15s) and skips rows that already have an exit_reason. When a LIVE close isn't explained by a fired STMix condition, the LimitOrder history decides: limit stop filled -> "server-side stop", limit stop cancelled -> "manual" (sold by the owner in the GMGN app). Jensen Huang #28, sold by the owner at ~6:11 PM CT, was marked exit_reason 'manual' before its close was recorded.

## 54. Strategy B · PAPER ONLY, built from the research Page (owner 2026-11-16 ~6:50 PM CT)
"Can you make a separate trading strategy that is completely different from the one we're using now based off of that research" (Page "What top memecoin traders do vs the desk"). Follow-up: "add a separate Strategy B tab" to the phone app.
- New module `strat_b.py` (`StratB`, job + heartbeat `strat_b`, in HB_JOBS). PAPER ONLY: it imports nothing from gmgn/gmgn_trader/solana/secrets_store, has no client, never signs or sends anything but Telegram pings to the owner chat through the normal notifier. `strat_b.mode` is a choice with ONE value (PAPER) and is PROTECTED; `tick()` refuses to run unless it is PAPER. A test checks the module's imports with `ast`.
- Strategy A (live GMGN) is unchanged: no A setting, mode, cap, table or code path changed. The only shared-code edits: the auditor also calls `ctx.strat_b.offer(scan, audit)` for coins it passes (after the analyst put; `offer` never raises), the Desk builds/runs StratB, `ctx.strat_b`, publisher adds `strat_b.json` + `state.stratB`, db adds two tables, config adds `strat_b.*` (no bare-name aliases, so "stop", "trail", "max open" still mean A's settings).
- Feed: same scanner + auditor feed as A (auditor-passed coins), its own decision logic. It does not use the analyst's gate or score.
- Entry (rules, value, source):
  - static, at audit pass: top 10 ≤ 20% (Fried Dev video, Parasol), ≥ 75 holders (Fried Dev "70–80+"), bundled wallets ≤ 5% of supply (pumpdata.fun: bundles graduate then fall; 5% is a judgment value, no source gives a number). Fail → `skipped`, never watched.
  - wait: no buy until 60 min after graduation (Hidden Hand: 87% of graduates are below half their graduation price an hour later). Watched up to 180 min after the audit, then `expired`.
  - zone: market cap $30K–$1M (swing holder Gake buys $30K–$1M; flippers' sub-$30K curve entries aren't copyable after slippage per KOL Brain), liquidity ≥ $10K and the $50 ≤ 2% of the pool, 24h volume ≥ 0.5x market cap (Parasol: under half is a walk-away).
  - trigger: a pullback of 15–40% from the highest price seen while watching, then a ≥ +5% bounce off the low since that high, with 5-min buys ≥ sells (Parasol: buy pullbacks, not vertical candles). A new high restarts the pullback. 15/40/5 are judgment values.
  - one buy per coin ever (Memecoin Guru: never average down; no re-entry).
- Size: $50 flat from a $1,000 simulated bankroll (5%, top of Trojan's 1–5%), max 5 open, no new buys after -10% of bankroll in a desk night (MoonHydra daily stop). No market-cap approval (paper).
- Exits, checked every 10s from one DexScreener `tokens/v1` call for open + watched mints (≤ 40, so ≤ 2 calls, ~6–12/min of the shared 250/min bucket; 429 → backoff risk.backoff_429_s):
  1. stop -35% from the entry fill, from the first second, no grace (guides -30% to -40%, three.ws -35%).
  2. take profit: sell 100% at +100% (2x) (guides take money at 2x; on-chain pros sell 90%+ in one sell on 71–87% of positions, almost never initials-only, so B sells all instead of half).
  3. spike: price ≥ +30% over the lowest price in the last 60s and above entry → sell 100% at once, no waiting for a top (pros sell into strength; 30%/60s is a judgment value).
  4. trail: arms at +50%, sells on a 20% drop from the high, so it can't sell under ~+20% (clusterz; SOLTidy arms at 1.5x).
  5. time stop: 24h (three.ws).
  6. liquidity under 20% of entry liquidity → sell ("liquidity pulled"). With no price it keeps holding until the time stop.
- Fills: DexScreener priceUsd ± (1% + 2 × trade / liquidity) slippage, 1% fee + $0.25 network fee per side (close to GMGN's 1% fee plus priority/tip). A gap through a stop fills at the observed price. A flat round trip costs ~4.5%.
- Tables `strat_b_watch` (one row per coin: watching|skipped|expired|bought) and `strat_b_orders`; log `logs/strat_b.log` (start/watch/skip/wait/expired/BUY/SELL/trail armed). Restart-safe: state is in the tables (spike history rebuilds from new samples).
- Telegram: buys and sells only, "STRATEGY B · PAPER · Bought …" / "STRATEGY B · PAPER · Sold … (reason) · ±$ (±%)", with an Open on FOMO button from links.coin_url (r=savipww).
- Results: app tab "Strat B" (strat_b.json: bankroll, P&L tonight/all, W/L, win rate, profit factor, open positions, recent trades, the rules); `state.json.stratB` summary; `.venv/bin/python strat_b_report.py` (or `--json`) prints the scorecard.
- Settings (hot-reloaded, not protected except mode): strat_b.enabled, bankroll_usd, trade_usd, max_open, daily_loss_stop_pct, min_age_min, watch_max_min, min_mc_usd, max_mc_usd, min_liq_usd, max_pool_pct, max_top10_pct, min_holders, max_bundle_pct, min_vol_mc, pullback_min_pct, pullback_max_pct, bounce_pct, stop_pct, take_profit_pct, trail_start_pct, trail_pct, spike_pct, spike_window_s, time_stop_h, slippage_pct, fee_pct, net_fee_usd, poll_s. enabled=false stops new watches/buys; open paper positions keep their exits.
- Not done: the "no single wallet over ~3.5%" check (the feed has no per-wallet holder list) and tracing where top wallets' SOL came from.
- Web: new bottom tab "Strat B" (#/stratb), read-only, PAPER badges; shell cache desk-shell-v19, assets ?v=19. Tests `tests/test_strat_b.py`.

## 56. Surge profit floor on GMGN positions (owner 2026-11-16 6:45 PM CT: "Lock in at least +5% after a surge")
- Why: Petryk The Hare (#32, LIVE) armed the surge rule at +20.2% (00:38:06Z), the desk saw an -10.4% drop from the 5.106e-05 peak at 00:41:37Z and market-sold, but it filled at 3.381e-05 = -20.7% vs entry (-$4.21).
- Rule (`surge_check`, `risk.surge_floor_pct`, default 5, 0 = off, not protected, change_log source 'chat: owner asked 2026-11-16 6:45 PM CT'): once a surge is armed, the desk market-sells 100% when price <= entry x (1 + floor%) OR price <= post-surge peak x (1 - surge_top_drop_pct) — whichever comes first. exit_reason `surge floor` (label "surge profit floor") for the floor, `surge top` for the 8% drop; same `safe_sell` + cancel-server-exits path as DECISION 49, PAPER closes at the tick price.
- If price is already under entry when either line would fire (missed both, e.g. a one-tick crash), the surge rule stands down ('missed', logged once as "surge missed") and the server-side stop / desk trail handle the coin, the same as a non-surged one. Before this change a surge top under entry would still market-sell.
- Per-order `no_surge` opt-out still skips the whole watcher, floor included. No other settings changed.
- Petryk slippage finding: on-chain trades (GeckoTerminal, pumpswap pool D27X3Bq2…) show the 8% line (4.698e-05) was crossed at 00:40:14Z (4.64e-05, still +8.9% vs entry) — 83 s before the desk fired. The desk's DexScreener price at 00:41:37Z (4.577e-05) was the on-chain price of ~00:40:49–00:41:15; a ~$900 dump at 00:41:15–16Z had already taken the pool to 3.66e-05, and our sell landed at 00:41:37Z at 3.438e-05 pool price. So the loss was feed lag (DexScreener ~20–80 s behind the pool on this coin), not the 3 s poll or GMGN execution (sent and filled in the same second). The floor alone would not have saved Petryk: the dump went from +7.5% to -14% in one second, so by the time any lagged feed saw it the coin was under entry. A fresher price (GMGN quote or pool reserves over RPC, only for armed positions) is the real fix for that; not built here — needs a check of GMGN quote rate limits first.
- Tests: `tests/test_gmgn_surge.py` (floor before top, top before floor, missed under entry, floor off, LIVE + PAPER floor sells, no_surge skips floor).

## 57. Real-time pool price for the GMGN exit watchers (owner 2026-11-16 6:52 PM CT: "Yes build that also")
- Why: on Petryk The Hare (DECISION 56) DexScreener ran 20–80 s behind the pool, so the surge sell fired 83 s late at -20.7% instead of ~+9%.
- New `poolprice.py` (parsers) + `fastprice.py` (feed). `gmgn_surge` and `gmgn_trail` now price open **LIVE** positions in this order: (1) `pool` — the pool's on-chain state over RPC (`desk.rpc_url`), ONE `getMultipleAccounts` (commitment confirmed, ≤100 accounts per call) for all open mints; (2) `gmgn_quote` — GMGN sell quote for ~$1 of the token (GET /v1/trade/quote, read-only), at most one call per 2 s, 30 s backoff on any error, honours the plan-block flag; (3) `dex` — DexScreener tokens/v1 as before, at most one call per 3 s. PAPER rows and tests that pass `pairs=` still use DexScreener.
- Supported pools: pump.fun bonding curve (virtual reserves; non-SOL-quoted curves refused), PumpSwap (vaults + signed i64 quote-reserve adjustment @245 — not in the old IDL; without it new pools read 40–94% low), Raydium AMM v4 (vaults − need_take_pnl), Raydium CPMM (vaults − protocol/fund/creator fees), Raydium CLMM + PancakeSwap CLMM fork, Orca Whirlpool, Meteora DAMM v2 (sqrt price), Meteora DLMM (active bin). Unsupported (→ fallback): Meteora DAMM v1, DBC, Fluxbeam, other programs, non-SOL/USDC/USDT quotes. USD = SOL price × GMGN's native_token_usd_price (cached 60 s).
- Trust check per mint at resolution: pool vs DexScreener within 35%, else pool vs Jupiter price API within 15% (DexScreener can trail a crash by more than 35%); otherwise that mint uses the fallbacks and is re-checked after 120 s. Logged to gmgn.log as "pool price check ok/FAILED". Each source change per mint is logged ("price source pool:pumpswap" / "gmgn_quote" / "dex" with the reason); surge armed/trigger/missed and desk-trail lines carry `src=`; heartbeats show `src=pool=N`.
- Rate limits: polls only when a LIVE position is open, every `risk.fast_poll_s` (new, default 1.5 s, 0.5–10, not protected); both watchers share one cached read, so ~1 RPC call per poll. 429 → exponential backoff 2→4→…→60 s, other RPC errors 5 s; fallbacks cover the gap. With nothing open: no calls; with the feed off the loops keep the old 3 s.
- New setting `risk.price_source` (`pool` | `dex`, default `pool`, alias "price source"; `set price source dex` restores the old feed exactly). No existing setting changed. Never buys, never signs, never adds a buy_low.
- Validation (2026-11-16 ~7:00 PM CT, live pools): on ~60 pools across all 8 pool types the pool price matched GeckoTerminal/DexScreener within ~0–4% where those were fresh (e.g. DAMM v2 +0.01%, Raydium v4 0.00% vs Gecko, CPMM −0.25%, CLMM −0.26/+0.15%, DLMM +0.20%, Whirlpool −0.05%, pump curve −0.23%); on six active PumpSwap pools it matched the latest on-chain swaps within −1.5…+3.9% (swap prices include fees/impact); Jupiter agreed within 1–4%.
- Latency (4-minute run, 5 active coins, real FastPrice + desk Net, 0 × 429, 126 RPC calls ≈ 1 per 1.9 s, p90 call 89 ms): the pool price changed every poll; DexScreener's price changed only 3–7 times in 4 min (~every 30 s) and best-fit lag was 31–53 s behind the pool. Two live crashes in that window: LUCIA (pumpswap) rugged −99% starting at t+154 s and DexScreener still showed the pre-rug high until t+212 s; JENSEN (pumpswap) fell −31% at t+92 s, DexScreener saw it at t+121 s, and a second −35% at t+168 s showed up at t+212 s.
- Tests: `tests/test_fastprice.py` (parsers for every pool type incl. the PumpSwap adjustment, one batched RPC call per tick, cache, 429 backoff → GMGN quote → DexScreener, quote backoff, sanity check with/without Jupiter, price_source=dex, surge and trail sell on the pool price while DexScreener lags, never a buy).

## 58. Original paper test restarted (owner 2026-11-16 6:52 PM CT: "go ahead and restart the original paper test")
- What it is: the FOMO PAPER test — desk.mode PAPER with the simulated $200 stack (`desk.paper_start_stack`) and FOMO's LIVE gate "1 full PAPER night + owner types LIVE" (DECISION 13/20). Not Strategy B (DECISION 54, separate tables) and not GMGN (gmgn.mode is LIVE; its 2h PAPER gate is unrelated).
- State before: 15 closed FOMO PAPER trades, −$170.93 (stack $29.07); 0 completed PAPER nights (only night 2026-11-14-1640, still open).
- Reset (new `paper_test.py restart`, history kept): meta `paper_base` = 200, `paper_base_ts` = `paper_test_since` = 2026-11-16 7:10:58 PM CT; change_log #75 key `desk.paper_test`, source 'chat: owner asked 2026-11-16 6:52 PM CT restart paper test after many changes'. Effects: PAPER balance back to $200 (ctx.balance counts PAPER closes from paper_base_ts); app Paper P&L / wins / losses and the PAPER chart count from the restart (publisher `_pnl_baseline` PAPER branch, chart filter); the LIVE gate counts only full PAPER nights that started at/after the restart (`telegram.paper_nights_done`). No trades, nights or reports deleted. desk.mode, gmgn.mode, caps and every setting unchanged.
- Found, not changed: the 8:00 AM night rollover (`main.night_loop`) only fires if the loop runs during the exact 08:00 minute; on Nov 15 and 16 the box was paused then (watchdog "event loop frozen" at 14:03Z), so the night has never rolled over since 2026-11-14 4:40 PM CT and no PAPER night can complete until that is fixed. A catch-up fix would also start a new night for GMGN's per-night ticket count, so it needs the owner's OK.
- Tests: `tests/test_paper_test_restart.py`.

## 59. Catch-up night rollover (owner approved 2026-11-16 7:21 PM CT, t269u)
- Problem (found in DECISION 58): `night_loop` only rolled when the 30 s tick landed inside the exact 08:00 minute. The box was paused at 8 AM on Nov 15 and 16, so night 2026-11-14-1640 never closed.
- Rule (`Desk.rollover_due` / `rollover_if_due`, main.py): roll when local time >= today's `desk.report_time` AND meta `last_rollover` != today. Checked on startup (before `night_start`) and on every 30 s tick. `last_rollover` is written first, so at most one roll per local day even if `close_night` throws (then `ended_at` is set directly and the error logged). Fresh start guard: if the current night already started today at/after report_time, it is marked as today's rollover and not rolled again.
- First catch-up ran on the 7:23:55 PM CT restart, as approved: closed 2026-11-14-1640 (Nov 14 4:40 PM → Nov 16 7:23 PM CT; `logs/reports/2026-11-14-1640.json`, 15 closed PAPER trades −$170.93, 1,285 coins, no errors) and started night **2026-11-16-1923** (7:23:55 PM CT). The new night also resets GMGN tickets-per-night and Strategy B's daily loss stop, and sent the usual once-per-night ticket push. No settings or modes changed.
- Morning report: the night-report routine runs `report.py` with no night id. It used to take the newest closed night, so if it ran before the desk rolled (8:00 race, or box paused at 8 AM) it would re-report an older night. `report.default_night` now reports the still-open current night when a rollover is due but hasn't happened (that night is "last night"), otherwise the newest closed night. After the roll it resolves to the same night, so the routine reports each night once. Sending once per day is still up to the routine (it writes `last_report_url`). The desk sends no report itself.
- Tests: `tests/test_night_rollover.py` (missed 8 AM rolls once, nothing before 08:00, late wake catches up, fresh start after 08:00 doesn't roll, close_night failure still rolls once, report default night across the 8 AM race).

## 60. Strategy B live view (owner 2026-11-16 7:32 PM CT, t270u: "a tab on the b strategy that also has all the live stuff for the scanners and filters")
- Strat B tab now has Overview | Live (`#/stratb`, `#/stratblive`; Live polls every 15s like A's Live). Read-only, PAPER-labelled. Shell desk-shell-v20, assets ?v=20.
- New publisher file `strat_b_live.json` (`strat_b.live_feed`): `items` = newest 100 Strategy B evaluations of the current night, newest first; `watchlist` = coins with status watching (time left, minutes since graduation, price/high/low, pass count, `away` = how far from the buy zone in words); `counts` (watching, bought/skipped/expired tonight, evaluations tonight).
- Every item and watch row carries all 10 B checks with pass/fail, the actual value and the bar: top 10 ≤ 20%, holders ≥ 75, bundled ≤ 5%, ≥ 60m since graduation, mc $30K–$1M, 24h vol/mc ≥ 0.5x, liquidity ≥ $10K (and $50 ≤ 2% of pool), dip 15–40% from the high, bounce ≥ +5%, 5m buys ≥ sells. Bars come from live strat_b.* settings. Before the first price the 6 market checks show "no price yet" (—).
- `strat_b.checks()` is display only; buying still goes through `entry_check` (unchanged). A test checks they agree.
- New table `strat_b_evals` (one row per offer, per change of B's verdict, per buy, per expiry; not per 10s tick) and `strat_b_watch.checks/eval_at/evals` (latest checks every tick). The `wait` lines in logs/strat_b.log now end with the compact checks (`top10=15%✓ … buys=10/5✓`).
- Strategy A, the shared scanner/auditor feed and all settings unchanged. Tests `tests/test_strat_b_live.py`.

## 61. Surge counts only at +25% above entry (owner 2026-11-16 7:38 PM CT: "Yes, only count a surge once it's up 25% from my buy price")
- Why: Share Bags #33 armed the surge rule on a +26.9% rise inside the window while only ~+8.9% above entry; the +5% floor (DECISION 56) then sold it at +1.3% (+$0.67) while the paper trade rode it to +49%.
- Rule (`surge_check`, new setting `risk.surge_min_entry_pct` = 25, 0 = off, not protected, change_log source 'chat: owner asked 2026-11-16 7:38 PM CT'): a surge arms only when BOTH (a) price >= entry x 1.25 and (b) the existing speed rule holds (+surge_min_pct 25% off the low in surge_window_s 180s, or +20% off the low in 60s). Once armed, nothing changed: sell at the +5% floor or an 8% drop from the post-surge peak, whichever first; under entry -> stand down to the normal stop/trail. `no_surge` opt-out unchanged. No other settings changed.
- Tests: `tests/test_gmgn_surge.py` (Share Bags shape doesn't arm, +24.9% doesn't arm / +25% does, slow grind past +25% never arms, gate 0 restores old arming); older floor/top unit tests now set the gate to 0 or use +30%+ peaks.

## 62. Live phone notifications in the app (owner 2026-11-16 8:17 PM CT: "Can you make my app give me live notifications because telegram kinda sucks to read"; pipeline added 8:17 PM CT)
- Supersedes the "no web push" part of DECISION 5. Telegram is unchanged and stays the backup: every Telegram push is mirrored (`Telegram.push` -> `webpush.mirror`) before it is sent, as a background task, so trading never waits on it.
- Desk -> phone: standard Web Push, no new library. `webpush.py` does VAPID (ES256 JWT, `.secrets/VAPID_PRIVATE_KEY`, generated today per SETUP.md, write-only) and RFC 8291 aes128gcm with `cryptography`; checked against `http_ece` both ways. 404/410 from the push service deletes the subscription. `Topic` header = tag so an offline phone only gets the newest per coin.
- Phone -> desk (Plan B has no endpoint): the app POSTs an AES-GCM envelope (same APP_TOKEN key as the data) to a private ntfy.sh topic named by a hash of APP_TOKEN; the desk streams it (`webpush` job, resumes from meta `webpush_ntfy_since`). Accepted only if it decrypts with APP_TOKEN, is < 15 min old, and the endpoint is https on a known push service (FCM/Mozilla/Windows/Apple). Messages: sub (with category prefs), test, unsub. The relay never carries trades.
- What buzzes (short title / body, e.g. "Sold The Nietzschean Gorilla +$22.97 (+45%)" / "trail · held 8s"): trades = GMGN buys, "Selling X" on desk-fired exits (surge/floor/trail), final sells with P&L and exit (trail, floor, surge top, stop, GMGN exit); approvals = $300K market-cap asks with Approve / Skip buttons (they open t.me/<bot>?start=gmap_<id>/gmsk_<id>, so the owner-chat lock still confirms it; tap = FOMO coin_url from links.py, r=savipww); alerts = gmgn_alert, auditor/risk alerts, refusals (e.g. out of SOL), stale app data; stratb = Strategy B paper buys/sells labelled "B PAPER"; paper = FOMO paper test (off by default). Not sent: "Buying…", grace-over, "confirming result", ticket bumps.
- Pipeline (owner add-on): one notification per coin (tag pipe-<mint>) updated in place: "Scanner passed X" -> "Auditor passed X" -> "X · Analyst score N: buy/skip". Only the buy verdict re-alerts; the other steps update silently. Works even when Telegram stage pings are off. Tonight's rate: ~4-6 coins/h (6 in the first hour of tonight's night, 24 in the last 6 h, 39 in 24 h; busiest clock hour 7).
- App (shell v21): big "Turn on notifications" card on Home until on; Account -> Notifications with per-category toggles (trades, approvals, alerts, pipeline [on, one tap off], Strategy B, FOMO paper test), Send a test, Turn off. `state.json.push` (public VAPID key + subscription ids) lets the app show "The desk has this phone ✓". The service worker shows pushes and handles taps/actions.
- No trading settings or modes changed. Tests `tests/test_webpush.py`.

## 63. Strategy B: coins up to 7 days old, its own older-coin feed, 15-minute wait tonight only (owner 2026-11-16 8:23 PM CT, t278u/t279u: "Yeah thats fine let's lower the wait to 15 mins for the night")
PAPER only. Strategy A, the shared scanner/auditor and every A setting are unchanged.
- No 3-hour cutoff: `strat_b.watch_max_min` 180 → 10080 (spec max raised to 10080) and new `strat_b.max_age_min` = 10080. A watched coin expires when it has been watched 7 days or when it turns 7 days old ("older than 7d"), whichever comes first. New `strat_b.max_watch` (90) caps the watchlist. Watched coins are re-priced every `strat_b.watch_poll_s` (30s) instead of every 10s, so 90 coins cost about 6 DexScreener calls/min (open paper positions still every 10s).
- B's own feed `strat_b_feed.py` (`BFeed`, job + heartbeat `strat_b_feed`): every `strat_b.feed_poll_s` (300s) it pulls GeckoTerminal Solana trending pools (1h p1–2, 6h p1–2, 24h p1–3; 7 calls 2.5s apart, about 1.4/min), keeps SOL-quoted graduated pools (sources.GRADUATED_DEX_GECKO) aged `strat_b.feed_min_age_min` (60m) to 7d, market cap $30K–$1M, reserve ≥ $10K, not excluded/known, and checks at most `strat_b.feed_checks_per_poll` (3) new coins per poll, read-only: getAccountInfo (mint and freeze authority must be revoked, supply), RugCheck report (bundled % via auditor.bundle_stats, AMM accounts), holders.fetch_accounts → top10_pct / holder_count. Then StratB.offer runs B's normal static checks. A coin whose RPC/RugCheck data can't be read is retried after 6h (in memory). The pool's creation time is used as "since graduation".
- Source: `strat_b_watch.source` / `strat_b_evals.source` ("desk scanner · pump.fun", "gecko trending 6h · 5.2d old", …). The Live view shows it without a web change: each reason starts "via <source> · …" and each row's check list starts with a "Via" chip. `strat_b_live.json` adds `source` per item/watch row, `counts.olderFeedWatching`, and `tonightOnly`.
- Tonight-only wait: `StratB.set_tonight()` set `strat_b.min_age_min` 60 → 15 (change_log source 'chat: owner asked 2026-11-16 8:23 PM CT') and stored meta `strat_b_tonight` = [{key, revert_to 60, night, until = Nov 17 8:00 AM CT}]. `StratB.apply_reverts()` runs at the start of every B tick (10s): once the desk night changes (8 AM rollover, or the catch-up rollover on a late start, DECISION 59) or the deadline passes, it sets the value back with change_log source 'auto revert at night rollover (chat: owner asked 2026-11-16 8:23 PM CT: tonight only)' and clears the meta.
- Tests `tests/test_strat_b_feed.py`.

## 64. Strategy A waits for a small dip before buying (owner 2026-11-16 8:40–8:42 PM CT, t284u/t285u/t286u/t287u: "wait for the coin to fall just a little bit before it buys"; then "buy instantly, no bounce"; then "if no dip in a few seconds, buy anyway")
Strategy B is unchanged. Modes, caps, exits, sizes and the $300K approval gate are unchanged. FOMO still has no order API: no FOMO order is ever placed; every FOMO link still goes through links.py with r=savipww.

- After the Analyst approves a coin, and after the existing >$300K LIVE approval gate if it applied, Strategy A no longer buys immediately. The coin goes into a pending dip-watch (`gmgn_dips`, job + heartbeat `gmgn_dip`). The high since approval is tracked off the same fast pool price source as the exit watchers (`risk.price_source` pool / `risk.fast_poll_s` 1.5s; DexScreener fallback).
- Buy instantly on the first tick that is >= `gmgn.dip_pct` (5) below that high. No bounce. If the coin has already gapped more than 10% below the high, it is still bought (logged as `dip_gap`, "still buying") — the 5–10% band is the target, not a skip.
- If no dip comes within `gmgn.dip_timeout_s` (30 seconds), buy at market anyway. The goal is only to try for a slightly lower entry. A dip on the timeout tick wins over the timeout. The only skip is a fresh safety problem (pool pulled, liquidity under the scanner floor or down more than `executor.recheck_liq_drop_pct`, or the coin is already open).
- Settings (not protected, hot-loaded; change_log source 'chat: owner asked 2026-11-16 8:42 PM CT'): `gmgn.dip_enabled` true, `gmgn.dip_pct` 5, `gmgn.dip_timeout_s` 30. There is no bounce setting.
- FOMO PAPER auto-fills wait for the same watch and fill at the same trigger price, so tonight's paper test stays comparable. Bypass/override paper fills and FOMO LIVE tap-to-trade buttons are unchanged (not automatic buys).
- Live view (shell desk-shell-v22, assets ?v=22): `feed.json` adds `dips` (coins currently watching) and `stage: dip` items (`watching` / `dip_buy` / `timeout_buy` / `skipped`). Pipeline push + Telegram (`stage_dip`, same `pipe-<mint>` tag) on enter-watch, dip-buy, timeout-buy, or skip. Outcomes are also in gmgn.log.
- Tests: `tests/test_gmgn_dip.py`.

## 65. Extend the GMGN grace stop while price is still below the normal stop (owner 2026-11-16 9:27 PM CT, t292u: "If the loss is below 20 percent but hasn't hit 50 yet during the grace period make the grace period last until after it comes back above 20")
The 5-minute grace window and the -50% steep stop are unchanged. Modes, caps, buy size, the $300K approval gate, Strategy B, the dip-buy, and FOMO are unchanged. FOMO still has no order API: no FOMO order is ever placed; every FOMO link still goes through links.py with r=savipww. The owner's declined manual-buy protection is left alone.

- When `risk.grace_min` ends, if the fast pool price (same feed as the exit watchers) is below entry × (1 − `risk.stop_pct`/100) but still above the grace stop, the desk does **not** swap to the normal -`risk.stop_pct` GMGN stop. The -`risk.grace_stop_pct` stop stays on (on GMGN and in the backup desk stop) until price recovers.
- Recovery, with hysteresis so a swap does not fire on the same dip: price must reach at least 1% above the normal stop (with stop 20%, that is ≥ entry × 0.81, i.e. -19%) for 2 consecutive ticks at least 1 second apart. A dip in between resets the count. If at the first check after the window the price is already at or above that level, the swap happens immediately (no extra wait). If there is no fresh price, grace stays on.
- If it never recovers, the -50% grace stop is still the protection. The desk will not attach a -20% stop that would sell immediately.
- Setting (not protected, hot-loaded; change_log source 'chat: owner asked 2026-11-16 9:27 PM CT'): `risk.grace_extend_below_stop` true. Applies to currently open desk positions still in the grace phase, and to PAPER so the paper test stays comparable.
- The 1.5s `gmgn_trail` loop runs the check (fast pool price); `watch_once` is the fallback / test path.
- App: open-position `exits.label` becomes `grace extended · stop -50% until back above -20%`, and `exits.graceExtended` is true. Logged once per order as `grace extended` in gmgn.log.
- Tests: `tests/test_gmgn_grace.py`.

## 66. Strategy B LIVE; Strategy A back to PAPER (owner 2026-11-17 8:13 AM CT, t304u: "Switch strat a to paper and strat b to live"; sizing 8:15 AM CT, t305u: "Make the trading amount rules the same as strat a until the wallet can cover the correct amount")
Replaces the PAPER-ONLY lock of DECISION 54 deliberately, by the owner's command.
- Modes: `gmgn.mode` LIVE → PAPER (force, by the main agent). `strat_b.mode` is now a PROTECTED choice PAPER|LIVE (force-only, like `gmgn.mode`), set to LIVE with change_log source 'chat: owner asked strat b live 2026-11-17 8:13 AM CT'. `desk.mode` (FOMO) stays PAPER; FOMO still has no order API and no FOMO order is ever placed; every FOMO link still goes through links.py with r=savipww. No cap, Strategy A or other setting changed.
- Telegram (owner chat only): `b status`, `b live` then `B LIVE` (capitals, within 5 minutes), `b paper`. `/halt` also stops B LIVE buys. `status` adds a Strategy B line.
- Entry unchanged: B's filters, triggers, watch logic and its older-coin feed are exactly as before (strat_b.py). Only the fill/exit path changes in LIVE, in the new module `strat_b_live.py` (the only B code that can place an order; strat_b.py still imports no GMGN / wallet / secrets code; `tests/test_strat_b.py` checks both).
- LIVE buy: signed GMGN swap from the main wallet through Strategy A's client (ctx.gmgn), body = A's `buy_body` with B's own `condition_orders` = one server-side `loss_stop` at -`strat_b.stop_pct` (35%), so the stop survives box sleep. After the fill, as in DECISION 39, the desk waits for GMGN's strategy; if none shows it creates a limit stop_loss at entry × 0.65 for the held amount, else market-sells and alerts.
- Sizing (t305u): `strat_b.trade_usd` ($50) when free SOL covers it with the 1% GMGN fee, priority/tip and token-account rent; otherwise Strategy A's own rule through the same function (`pick_size(..., top_usd=strat_b.trade_usd)`): A's fallback `gmgn.fallback_trade_usd` ($20), else the largest amount free SOL covers in whole cents, down to `gmgn.min_trade_usd` ($1); below that the buy is refused with the reason. Free SOL = wallet − `gmgn.sol_reserve` (0.02 SOL) − SOL in flight (A LIVE + B LIVE). Never above A's per-trade cap `gmgn.cap_trade_usd`; B's pool limit (`strat_b.max_pool_pct` of liquidity) also caps it.
- Caps are global across A LIVE and B LIVE (same wallet): `check_caps` (per-trade cap, `gmgn.max_open`, night tickets / spend) counts B LIVE rows, and A's open/committed/night counts include them. B's own `strat_b.max_open` also applies. A LIVE never buys a mint B LIVE holds and vice versa.
- Refusals: recorded as `strat_b_orders` rows (mode LIVE, status refused, reason in `note`), logged in strat_b.log, the coin keeps being watched and is retried at most every 10 min while it stays in the buy zone. Push "B LIVE · Skipped <coin>: <reason>" on each coin's first refusal tonight; wallet/cap refusals push at most once per 30 min.
- Exits: the desk runs B's other exits itself with real guarded market sells (never a 2nd sell, never with 0 held; GMGN strategies cancelled after our sell): take profit +100%, spike, trail (arms +50%, 20% drop), 24h time stop, liquidity pulled, and a backup -35% stop. Prices: A's real-time pool price feed (fastprice) in a new `strat_b_live` loop (heartbeat `strat_b_live`, ~1.5 s), plus B's DexScreener tick. Closes and P&L only from the chain (DECISION 42): SOL in (fees + rent) vs SOL out.
- Daily loss stop in LIVE uses real B LIVE P&L tonight only (limit unchanged: `strat_b.bankroll_usd` × `strat_b.daily_loss_stop_pct` = $100); paper losses don't count.
- Records: `strat_b_orders` gains `mode` (existing rows → PAPER), lamports, sol_usd, order ids, tx, sell tx, entry_src, note, confirm_push_at. Paper bankroll / P&L use mode='PAPER' only; the open paper position (#2 GTA) keeps running and closes as paper. `strat_b.json` v2: top-level paper fields unchanged (paper rows only), `mode`/`label` follow the current mode ("B LIVE"), real results under `live` (no order ids or tx). strat_b_report.py prints B LIVE first, then B PAPER. Pushes say "B LIVE · …" (webpush titles "B LIVE · …"); paper ones stay "B PAPER".
- App: Strat B tab shows a B LIVE card (real P&L, free SOL, last skip), B LIVE positions/trades, then the paper section; badges per row. Shell desk-shell-v23, assets ?v=23.
- Tests `tests/test_strat_b_live_mode.py` (13) + updated `tests/test_strat_b.py`.

## 67. App: Strategy B takes Home and Live; Strategy A moves to the old Strat B tab (owner 2026-11-17 9:21 AM CT, t308u: "can you make strat b appear where a is and swap a to b's spot")
- UI-only. No desk settings, modes, caps, or trading code changed. Data shapes unchanged. Secrets never in web/.
- Home (`#/home`) is now Strategy B · LIVE: the B LIVE card (real P&L, free SOL, last skip), B LIVE positions and trades, plus the shared GMGN wallet card. A Paper sub-tab (`#/bpaper`) holds B's simulated bankroll, paper positions/trades and rules.
- The bottom Live tab (`#/live`) is now B's live feed: watchlist and evaluations (what was `#/stratblive`).
- The old Strat B tab is now "Strat A" with a PAPER badge (`#/strata`). It holds Strategy A's previous Home views (Real money | Paper: GMGN / FOMO paper P&L, positions, tonight, agents) and A's Live | Scores | Scanner (`#/alive`, `#/scores`, `#/scanner`).
- Redirects so old hashes still open something sensible: `#/stratb` → `#/home`, `#/stratblive` → `#/live`, `#/paper` → `#/apaper` (A's paper, same content as before). Header badge shows "B LIVE" while Strategy B is live.
- Approval buttons and FOMO links are unchanged (still from published data / links.py with r=savipww). Shell desk-shell-v24, assets ?v=24.

## 68. Strategy A PAPER bankroll $2,500 with $500 buys (owner 2026-11-17 10:20 AM CT, t310u: "Give strat a a paper currency of 2500 with 500 dollar buys")
- Why: A is PAPER, but it was still sizing against the real wallet. After the wallet ran down, every A paper buy was refused ("free 0.0000 SOL can't cover even $1.00", orders 46–51). Paper trading should not depend on real SOL.
- New non-protected settings: `gmgn.paper_bankroll_usd` = 2500, `gmgn.paper_trade_usd` = 500 (source `chat: owner asked A paper $2500 bankroll $500 buys 2026-11-17 10:20 AM CT`). Not in PROTECTED / CAP_KEYS. `gmgn.cap_trade_usd` stays $50 for real money and Strategy B.
- Sizing (PAPER only): buy $500 when paper free covers it, else whatever is left down to `gmgn.min_trade_usd` ($1), else refuse with a paper-balance reason. Paper free = bankroll + realized A paper P&L since the reset − open A paper tickets. A thin pool can still cap the ticket (2% of liquidity), same idea as live, but never the $50 live cap.
- The paper bankroll starts fresh now (`meta gmgn_paper_bankroll_since`). Old PAPER rows from before the reset do not count against it.
- Caps: A paper uses `gmgn.max_open` (4) and `gmgn.max_tickets_night` (4) counted only on `gmgn_orders` mode=PAPER, so they do not take Strategy B LIVE slots or tickets, and B LIVE rows do not take A's paper slots. No per-trade $50 cap, no $200 night-spend cap, no wallet or reserve check on paper buys. Live / B sizing, modes, and cap values are unchanged.
- App: Strat A tab shows the paper bankroll, free cash, P&L, open amount and $500 buy size (shell desk-shell-v25, assets ?v=25). Same numbers in `state.json` / `account.json` under `gmgn.paper`, and in the Telegram GMGN status line when A is PAPER.
- Tests: `tests/test_gmgn_paper_bankroll.py`.

## 69. B LIVE daily loss $20, pickier A filters, B watch hygiene, A trail 10% (owner 2026-11-17 5:23 PM CT, t316u: "Let's do everything you said")
- Why: B LIVE was down about $28 of the ~$97 funded wallet. The daily loss stop was still $100 (10% of the $1,000 paper bankroll), more than the whole wallet. A's four paper buys were ~10-minute-old thin-pool coins (two rugged in 3 minutes). B's watchlist was holding dead coins and the feed hit GeckoTerminal 429s 192 times, which is part of why B only bought twice. A's trail is 20%, and the box-sleep problem is unchanged (Hetzner move still waiting).
- B LIVE daily loss: new non-protected setting `strat_b.live_daily_loss_usd` = 20 (source `chat: owner asked 2026-11-17 5:23 PM CT`). In LIVE mode the stop is that dollar amount, capped at the cached wallet USD when we have one, and it still counts only real (mode=LIVE) night P&L. PAPER is unchanged: `strat_b.bankroll_usd` × `strat_b.daily_loss_stop_pct` / 100 ($100 on the $1,000 paper bankroll). Modes and other caps were not changed.
- A scanner filters (the feed that supplies Strategy A): `scanner.min_liquidity_usd` 2500 → 25000, `scanner.min_pool_age_min` 10 → 60 (same source). `auditor.min_pool_age_min` and B's own filters are unchanged.
- B watchlist hygiene: a watch whose market cap stays under `strat_b.min_mc_usd` ($30K) for 10 straight evals or 15 minutes is expired; a watch with a price and $0 liquidity is expired immediately. Missing price / missing liquidity is not treated as $0. A recovered market cap resets the streak. Columns `strat_b_watch.under_floor_evals` / `under_floor_since`.
- B feed 429 backoff: exponential with ±25% jitter (60s, 120s, …, 15 min cap), honors `Retry-After` (delta-seconds or HTTP-date, up to 30 min), and does not poll GeckoTerminal during the backoff. A clean round resets the streak.
- A trailing sell: `risk.trail_pct` 20 → 10 (same source). Trail still starts at +20% (`risk.trail_start_pct` unchanged). Strategy B's own `strat_b.trail_pct` stays 20%.
- Tests: `tests/test_strat_b.py`, `tests/test_strat_b_live_mode.py`, `tests/test_strat_b_feed.py` (401 passing).

## 70. Desk moved to an always-on DigitalOcean droplet (owner 2026-11-17 5:41 PM CT, t324u: droplet 165.227.20.72 after asking to "move the desk to the server")
- Why: the box sleeps when idle, so only GMGN's server-side stop could fire overnight (DECISION 69 review). The droplet (Ubuntu 24.04, 1 GB RAM + 2 GB swap, SFO2, TZ America/Chicago) never sleeps.
- Layout: `/opt/desk`, Python 3.13 (deadsnakes) venv rebuilt from requirements.txt, `.secrets` copied as 700/600, gh auth copied to `/root/.config/gh` (600) for the publisher's gist + workflow dispatch. No inbound port: ufw allows OpenSSH only (the app is GitHub Pages; the publisher pushes out).
- Service: systemd `desk.service` (copy in `deploy/desk.service`) runs `desk_keepalive.sh`, which calls the idempotent `run_desk.sh` every 30s (starts main.py and supervise_desk.py if missing). Enabled at boot, Restart=always, `systemctl stop desk` SIGTERMs the whole cgroup. HOME/GH_CONFIG_DIR are set in the unit so gh finds its auth.
- Never two desks: `run_desk.sh` now takes `logs/start.lock` (flock, closed in children) so supervisor / respawn helper / keepalive can't race; and on the old box a `.moved_to_droplet` marker (gitignored, not copied) makes `run_desk.sh` refuse to start, so the box desk-health routine and leftover helpers can't start a second desk on the same wallet / Telegram poller. Rolling back = `systemctl disable --now desk` on the droplet, then `rm .moved_to_droplet && ./run_desk.sh` on the box.
- Cutover 5:48 PM CT: box supervisor and main.py stopped cleanly, desk.db snapshotted with sqlite backup (integrity ok, JALU open LIVE carried over), data/ and logs/ history copied, service started 5:48:57 PM CT. Modes, caps and settings unchanged.
- Box access: `./do_ssh.sh '<cmd>'` uses a dedicated key `~/.ssh/desk_do` (root password login left as the owner set it).

## 71. Strategy A and Strategy B both LIVE, wallet split 50/50; app shows LIVE only (owner 2026-11-17 5:59 PM CT, t328: "Split the wallet 50/50 and run both live"; app: "remove the paper trades entirely for now")
- Modes: `gmgn.mode` PAPER → LIVE (force, source `chat: owner asked 2026-11-17 5:59 PM CT`). `strat_b.mode` stays LIVE. `desk.mode` (FOMO) stays PAPER. The GMGN live gate (2h of GMGN PAPER, `gmgn.live_gate_h`) was checked: A had been PAPER since 8:13 AM CT. A's paper bankroll settings are kept for whenever A goes back to PAPER.
- New PROTECTED settings (force only, not hot-loaded; applied with a restart): `gmgn.live_wallet_share_pct` and `strat_b.live_wallet_share_pct` (default 100 = whole wallet, the old behaviour; set to 50 / 50), `strat_b.live_max_open` and `strat_b.live_max_tickets_night` (default 4 / 4).
- Budget formula (code: `budget_lamports` in agents/gmgn_trader.py), all in lamports:
  - free = wallet SOL − `gmgn.sol_reserve` − SOL promised to in-flight buys (A + B, submitting/pending)
  - open(X) = swap input of strategy X's LIVE positions still held or being bought/sold
  - total = free + open(A) + open(B)
  - budget(X) = share(X)% × total − open(X)
  - avail(X) = max(0, min(budget(X), free))
  - `pick_size` sizes against avail(X): $50 (A: `gmgn.cap_trade_usd`; B: `strat_b.trade_usd`, never over the cap), else $20, else whatever avail covers down to $1, else skip. `check_caps(..., strategy=X)` refuses a buy whose full cost (input + 1% GMGN fee + priority/tip + rent) is over avail(X). The old global wallet + reserve check still runs.
  - Cost basis, not market value: a losing position holds its slot of the share until it is sold. Sale proceeds go back to free SOL and are split again.
- Separate caps: A LIVE uses `gmgn.max_open` / `gmgn.max_tickets_night`, counting only `gmgn_orders`. B LIVE uses `strat_b.live_max_open` / `strat_b.live_max_tickets_night`, counting only `strat_b_orders` mode=LIVE. Both use the per-trade cap `gmgn.cap_trade_usd`. B's `can_buy` uses `strat_b.live_max_open` in LIVE mode (`strat_b.max_open` stays for B PAPER). Calls that don't pass `strategy` keep the old global behaviour.
- One coin, one strategy: both strategies sell 100% of the wallet's balance of a mint, so the same coin is blocked, not shared. A skips a coin that B LIVE holds (pending/open/exiting) and B refuses a coin A LIVE holds. Both re-check `mint_held_live` right before the order row is inserted, with no await in between, so a coin can't slip through while the other strategy's buy is in flight. Exit watchers stay separate: A's (watch/surge/trail/grace) read only `gmgn_orders`, and B's (`strat_b_live.once`) read only `strat_b_orders`. Tests cover both directions.
- App (shell desk-shell-v26, assets ?v=26): Home shows "LIVE · Strategy A + B": the shared wallet card (share split, reserve), an A LIVE card (P&L, share, budget, open count, positions, trades) and the B LIVE card (now with share and budget). The Strat A tab is A LIVE plus the evaluation feed, with a LIVE tab badge. The header badge reads "A+B LIVE". Paper views are hidden, and no data was deleted: the B Paper and A Paper toggles, paper bankroll cards, paper positions and trades, the FOMO practice balance, paper override buttons, the paper position on the coin page, and paper trades in Activity. Old routes `#/apaper`, `#/paper` → `#/strata`, and `#/bpaper`, `#/stratb` → `#/home`, `#/stratblive` → `#/live`. Publisher adds `gmgn.budgets` {A, B}, `gmgn.liveOrders`, `gmgn.bMode` and `strat_b live.budget`.
- Telegram: `gmgn` status shows A's share and free budget ("A's 50% share: … SOL ($…) free of … SOL → next $…"). `b status` shows B's share, budget and open count.
- Tests: `tests/test_wallet_split.py` (budget split, sizing, own caps, same-coin block both ways plus the last-line check, and sell isolation both ways). Updated `tests/test_strat_b_live_mode.py` so A's open slots no longer block B.

## 72. Profit reset for A and B; Wallet / Strat A / Strat B tabs with a feed per strategy (owner 2026-11-17 6:20 PM CT, t338u: "reset the profits for a and b and put the balances in separate tabs with the main wallet in its own tab and on the live feed stuff make it for each strategy")
- Profit reset is a display baseline only. New settings `gmgn.pnl_since` (A) and `strat_b.pnl_since` (B) hold a UTC ISO time ("" = none), validated as ISO and not protected. Both set to `2026-11-18T00:20:00Z` (= Nov 17 6:20 PM CT), source `chat: owner asked 2026-11-17 6:20 PM CT`. `pnl_since.py` holds the helpers.
- What counts: realized P&L, W/L, closed counts and "profit since" use only trades whose close time is ≥ the baseline. A position opened before the reset counts when it closes after it. Open positions don't count until they close. GrokChan (#59) sold at 6:19:59 PM CT (+$7.30), one second before the reset, so it isn't counted. It stays in history under "Before the reset".
- A: `gmgn.pnl_since`, when set, replaces the old meta baseline and manual seed (`gmgn_pnl_baseline_ts`, `gmgn_pnl_manual_usd` $64.54, `gmgn_pnl_manual_wins` 2). The meta rows are kept, not deleted. trades.json `real` (pnlAllUsd / pnlTonightUsd / wins / losses / closedTonight, plus a new `since`) and state.json `realPnl` follow it. B: `strat_b.live_card` stats (pnlAllUsd, pnlTonightUsd, closedAll, wins, losses, winRate, profitFactor) use only closes after the baseline. `closed` lists those trades, and the new `earlier` / `earlierClosed` / `earlierPnlUsd` fields cover trades before it.
- Untouched: daily-loss stops (`StratB.night_pnl`, A's night usage), caps, sizing, modes and every trading setting. No rows deleted.
- Telegram: `gmgn status` (LIVE) starts with "A LIVE profit since Nov 17 6:20 PM CT: $… · n closed · nW nL". `b status` says "B LIVE n closed since Nov 17 6:20 PM CT, P&L …".
- Publisher: new `strat_feed.json`: `pnl.A` / `pnl.B` (pnlUsd, pnlTonightUsd, closed, wins, losses, winRatePct, since, sinceLabel), plus `A` and `B` event lists covering the last 24 h, newest first, max 80. A's list has GMGN LIVE buys, sells/stops, refusals, failures and market-cap approvals. B's list has B LIVE buys, sells/stops, refusals and failures. There are no order ids, tx or bodies.
- App (shell desk-shell-v27, assets ?v=27): bottom tabs Wallet · Strat A · Strat B · Agents · Activity · Account. Home is folded into **Wallet**: main wallet SOL/USD, SOL price, reserve, the A/B split bar with each half's value, free budget and in-positions, and one card per strategy (profit since reset, free, open, W/L) linking to its tab. **Strat A**: Overview (profit since reset, share/free/open, positions, trades since reset, "Before the reset" collapsed) · Feed (A's buys/exits/skips/approvals, then the desk pipeline live feed, dips and tonight's counts) · Scores · Scanner. **Strat B**: Overview (same layout as A) · Feed (B's buys/exits/skips, watchlist, evaluations). Paper stays hidden. Old routes: `#/home` → `#/wallet`, `#/live` and `#/stratblive` → `#/bfeed`, `#/bpaper` → `#/stratb`, `#/paper` and `#/apaper` → `#/strata`. Pipeline push notifications open `#/alive` (A's feed). The default push route is `#/wallet`.
- Tests: `tests/test_pnl_since.py`.
- Follow-up (owner approved 2026-11-17 6:40 PM CT, t340u "Yeah thats cool"; shell v28, UI only): both strategy cards are labelled "Strategy A/B · real money · GMGN". Strat B gets three sub-tabs like A: Overview · Feed (B's buys, exits, skips) · Watchlist (`#/bwatch`: watchlist + evaluations, moved out of Feed). Old `#/live` and `#/stratblive` now open `#/bwatch` (the old Live tab was B's watchlist view).

## 73. Notifications say which strategy did what; wallet budgets follow the wallet (owner 2026-11-17 7:03 PM CT, t351u: "make the notifications from desk and telegram specify what strat is doing what"; 7:04 PM: the action goes in the headline; 7:06 PM: "make sure the strategies' usable amounts update as the wallet amount changes")
- `notif_label.py` (text only). Every Telegram push's first line, and every phone push title, is a headline naming who acted: "Strat A bought Sloth $50.00", "Strat B sold JALU −$9.85 (−19%) (stop)", "Strat A selling Sloth (trail)", "Strat A set a -50% stop on Foo", "Strat A · your manual buy Sloth is now protected", "Strat A skipped Rock", "Strat A · approve Sloth?", "Strat A ⚠️ alert · nema", "Strat A · Sloth passed the scanner". Pipeline stages (scanner / auditor / analyst / dip / re-entry) are A's. Everything else gets "Desk · …".
- The original message, minus its old "GMGN · " / "B LIVE · " / "PAPER · " tags, follows the headline on Telegram, so no details are lost. Applied once, in `Telegram.push`, and idempotent. The `pushes` table stores the labelled text.
- Phone: `webpush.labelled()` wraps `render()` and swaps in the headline title. Approvals keep their Approve/Skip buttons and the MC line moves to the body. Strategy messages `render()` used to drop now push too: adopted manual buys, "Buying…" and "sold, confirming result" (both quiet, same tag, so they're replaced in place), stops created, B's buy problems. Desk info that wasn't pushed before still isn't.
- Wallet freshness: any LIVE fill or exit (A or B, via `Ctx.event('fill'|'exit')`) marks the cached wallet stale. A publisher side task (`Publisher.wallet_loop`, checks every 5 s, runs during publishes too) re-reads the wallet and SOL price whenever the cache is stale or ≥ 30 s old (`Publisher.WALLET_REFRESH_S`), and publishes when either changed. Every publish also refreshes if ≥ 30 s old. Every LIVE buy was already sized from a fresh `/v1/user/info` read (unchanged). Budgets (DECISION 71) recompute from that read. App v29: Wallet / Strat A / Strat B poll every 15 s.
- Tests: `tests/test_notif_label.py`, `tests/test_wallet_refresh.py`.

## 74. Bypass layer 8 when getProgramAccounts is down (owner 2026-11-17 7:15 PM CT, t359u: "set it to where it bypasses layer 8 if it goes down")
- Why: the public Solana RPC rate-limits `getProgramAccounts` (429 / timeout). The auditor used that to mark every coin red at layer 8 ("no data: delegations") and sent "layer 8 down, every coin is red until rpc_url changes". Owner asked to keep buying when only that lookup is down.
- New non-protected setting `auditor.l8_bypass_on_down` = true (aliases "l8 bypass", "layer 8 bypass", "bypass layer 8"; source `chat: owner asked 2026-11-17 7:15 PM CT`). When layer 8 fails only because accounts are unavailable (RPC error / 429 / timeout, the "no data: delegations" path), it is a pass-with-warning: layer value `L8=skipped (rpc down)`, `l8_skipped=true` on the audit row, not counted in `layer8_kills`. A real delegation finding (max delegate ≥ `auditor.max_delegated_accounts`) still rejects. Layers 1–7, including layer 4's top-10 check, stay strict: a down RPC still fails layer 4 with "no data: top 10" (the same GPA fetch is cached and used by both layers, so a total outage still stops the coin at layer 4).
- Notifications: stage ping and buy pushes (Telegram + phone) append `⚠️ L8 skipped (rpc down)` on coins that passed with L8 skipped. `notif_label` puts it on the headline too ("Strat A · SkipCoin passed the audit · ⚠️ L8 skipped (rpc down)"). The app live feed shows the same note as the auditor-pass reason / layerName; Strat A's buy sub-line does too. The audit JSON records `l8_skipped` and the layer-8 value, so the audit page lists it.
- `gpa_down` alert: when the bypass is on, the text is "layer 8 is down and being skipped", not "every coin is red until rpc_url changes". The stale "PAPER · " prefix (from `ctx.prefix()` / FOMO `desk.mode`) is gone; `notif_label` headlines it "Desk · …".
- Retries: `Net.token_accounts_for_mint` retries getProgramAccounts 429s twice with 1s then 3s backoff (layer 4, layer 8, scanner top-10, B feed) before the caller declares no data. Other RPC errors are not retried here.
- Tests: `tests/test_auditor_l8_bypass.py`.

## 75. Live app data straight from the droplet, Pages kept as backup (owner 2026-11-17 7:23 PM CT, t363u: "Go ahead and set that up as long as it has no negative affects")
- Why: Pages data is 15–60 s+ behind (gist → Actions deploy → CDN). The owner asked for the fastest possible app updates.
- `live_api.py`: the desk keeps an in-memory snapshot of the app's core files (same `Builder` as the publisher: state, chart, activity, account, scores, feed, trades, scanner, strat_b, strat_b_live, strat_feed, agents/*; plus coin/ + audit/ for the coin page being viewed, max 2). Each file is encrypted exactly like the published files (crypto.py, APP_TOKEN-derived AES-GCM key), so the server only ever sends ciphertext.
- Cost guard: builds only while the app is polling (a request in the last 20 s; idle = zero work), every 2 s at most, and never more than 10 % of the loop's time (interval = max(2 s, 10 × build time)). One file per step with a yield to the event loop between files; hashing/encryption runs in a worker thread. Builder only reads the db and in-memory state: no new GMGN / RPC / Gecko / DexScreener calls. The 30 s wallet refresh (DECISION 73) is unchanged. Feed builder now reads tonight's coin names in one query and only the newest 300 rows per source table (`FEED_SRC_LIMIT`) instead of every row tonight; output verified identical on the live db, ~134 ms → ~57 ms, which also shortens every Pages publish.
- Server: stdlib `ThreadingHTTPServer` on 127.0.0.1:8787 in a daemon thread, supervised job `live_api` (no heartbeat, never restarts trading jobs; a bind failure retries every 60 s). One route: `GET /live/v1/bundle?b=<boot>&w=<file>.<version>,…[&coin=<mint>]` → `{v, boot, full, builtAt, builtAtMs, buildMs, files:{rel: envelope}, seqs:{rel: version}}`: of the files the phone lists, only those newer than its version (all of them after a desk restart). Clock-only changes (`ts`, `t`, `heartbeatAgeS`, `ageMin`, `ageS`) are re-sent at most every 15 s (`VOLATILE_RESEND_S`). Heavy, constantly changing files (feed, scanner, strat_b_live, agents/*) are built and sent only for the view on screen, and otherwise every 30 s (`HEAVY_EVERY_S`); small files (state, chart, activity, account, scores, trades, strat_b, strat_feed) every poll. A quiet poll is ~0.1 KB; the old Pages polling re-downloaded all ~700 KB every 15 s. Auth: `Authorization: Bearer sha256("grok-bot-desk/v1/live:" + APP_TOKEN)` hex, `hmac.compare_digest`; the raw token never leaves the phone. CORS only for `https://cdeason12341-cpu.github.io` (GET, Authorization header, preflight cached 2 h); other Origins 403. POST/PUT/DELETE/PATCH/HEAD 405; other paths 404; 120 requests/min per IP (429). No access log, `Cache-Control: no-store`. No order, settings or write endpoint exists.
- TLS: Caddy 2.6 (Ubuntu package) on the droplet, `deploy/Caddyfile`, hostname `165-227-20-72.sslip.io`, Let's Encrypt cert auto-renewed. Only `/live/v1/*` is proxied, everything else 404; Caddy overwrites `X-Forwarded-For` with the real client IP so the per-IP limit can't be dodged with a forged header (verified: 120 then 429). systemd drop-in `deploy/caddy-limits.conf` (MemoryMax 150M, CPUWeight 20, Nice 5). ufw: OpenSSH + 80/tcp + 443/tcp only (80 is for ACME / redirect); 8787 is localhost-only.
- App (shell desk-shell-v30, then v31 for the 503 wake-up retry; assets ?v=31): polls the droplet every 2 s while visible (paused when hidden, resumes on return), asks for the small files plus the heavy ones its view needs (all of them every 2 min), decrypts only the changed files and re-renders only when something changed (open rows / details kept, bars don't re-animate). Any failure or 4 s timeout falls back to the existing Pages files (unchanged cadence 15/30 s) and retries the droplet after 30 s. Header pill: "● live 2s" (green, droplet) or "Pages 40s" (backup). Pages publishing is unchanged.
- Tests: `tests/test_live_api.py` (auth, raw-token-rejected, constant-time compare, CORS, read-only, rate limit, cursor diffs, envelopes only / no secrets, localhost bind, no access log).

## 76. Undo Strategy B watchlist expiry and Gecko 429 backoff from 5:23 PM (owner 2026-11-17 8:14 PM CT, t370u: "Undo the 523pm")
- Why: at 5:23 PM CT the owner accepted a batch that (1) set a $20 B LIVE daily loss stop, (2) tightened Strategy A scanner filters and A's trail, (3) expired B watches whose market cap stayed under $30K for 10 evals or 15 minutes or that showed $0 liquidity, and (4) changed B's GeckoTerminal 429 handling from a flat 60s pause to exponential backoff with jitter and Retry-After. The A filter/trail changes were already undone at 6:18 PM CT. The $20 daily loss stop was already removed at 5:32 PM CT (`strat_b.live_daily_loss_usd` left at 1,000,000, still capped at the wallet). The owner asked to undo the remaining 5:23 PM Strategy B pieces only.
- B watchlist: `_stale_watch` is gone. A watch whose market cap is under `strat_b.min_mc_usd`, or whose liquidity is $0, stays on the watchlist and is only expired by the existing age / `strat_b.watch_max_min` rules. Those columns (`under_floor_evals`, `under_floor_since`) are left in place unused. Already-expired rows are not revived.
- B feed 429s: GeckoTerminal rate limits again pause the feed for a flat 60 seconds and do not poll during that pause (the pre-5:23 behavior). Exponential backoff, jitter, and Retry-After parsing (`backoff_wait`, `retry_after_s`, `RateLimited.retry_after`) are removed.
- Not changed: `strat_b.live_daily_loss_usd` (stays 1,000,000), Strategy A settings and code, the 50/50 wallet split, notifications, layer 8 bypass, the live app feed, or any other later work.
- Tests: `tests/test_strat_b.py` (under-floor / $0-liq watches stay), `tests/test_strat_b_feed.py` (flat 60s backoff).

## 77. Strategy B can adopt a manual wallet buy (owner 2026-11-17 9:04 PM CT, t382u: "Strat b on the newest buy called nolaw")
- Why: the owner asked Strategy B to take over their latest manual buy of NOLAW. A already had a path for this (gmgn_orders #59 GrokChan, #60 Sloth, #62 Dior: reason 'adopted manual buy', audit.adopted=true, a GMGN limit_order stop, desk trail/surge). B LIVE had no equivalent, so a one-off insert into strat_b_orders would have left close/P&L and same-coin accounting incomplete.
- Path: `BLive.adopt(mint, name, symbol, sigs)` records the real entry, size, lamports and tokens from the buy tx(s), inserts a LIVE `strat_b_orders` row with `reason='adopted manual buy'` and `audit.adopted=true`, and creates a GMGN limit_order `stop_loss` at `-strat_b.stop_pct` (default -35%) for 100% of the tokens held (or reuses an open GMGN strategy if one is already there). B's existing desk exits then apply: take profit +100%, spike rule, trail that arms at +50% and sells on a 20% drop from the peak, and the 24h time stop. Closes still come from the chain only; `check_closed` now passes the row's `audit` into `buy_delta` so multi-leg adopted fills sum correctly.
- Caps: the row is a normal B LIVE open position, so it counts toward `strat_b.live_max_open`, tonight's B tickets, and B's 50% wallet budget (`open_cost_lamports`). It does not spend new SOL and is not refused just because B is already at max open — the owner asked to protect an existing buy. After it's in, further B buys see the filled slot. A cannot also manage the same mint (`mint_held_live` returns "B"; A's same-coin block already reads `strat_b_orders`).
- Schema: `strat_b_orders.reason` and `strat_b_orders.audit` (auto-migrated), same meaning as on `gmgn_orders`.
- Notification: `B LIVE · {symbol}: your manual buy is now managed by Strategy B (#id) · …` which labels as "Strat B · your manual buy {symbol} is now protected".
- Not changed: modes, caps, `strat_b.min_age_min` (stays 15), Strategy A, B's exit percentages, or any other settings.
- Tests: `tests/test_strat_b_live_mode.py` (adopt records entry/stop/caps/same-coin block; refuses if A holds it or the tokens are gone; close sums multi-leg audit buys), `tests/test_notif_label.py` (headline).

## 78. Watch a manual buy and adopt it into Strategy A at break-even (owner 2026-11-17 9:47 PM CT, t384u: "Watch the gtavi purchase i made if it goes back to me breaking even put strat a protection on it")
- Why: the owner bought Official Grand Theft Auto VI (GTAVI, mint `GTByzYabeJKXycQcKD39RCqbAbUtsuC3RCzQN9Swpump`) by hand at 9:20:15–9:20:58 PM CT in six legs, and asked Strategy A to protect it only once the price was back to what they paid. Until then the desk must not set a stop, trail, or surge sell, or otherwise touch the bag.
- Buy (chain): six wallet buys, all still held, no sells. Cost 0.866968616 SOL (866,968,616 lamports, fees and rent included) for 815,678.493104 tokens (815,678,493,104 raw, 6 decimals). Signatures: `Y6icKhjm…`, `128zb64Z…`, `414pbRcF…`, `3CnfRPrZ…`, `2L4mZMBh…`, `4qbDTH9H…`. Entry USD and market cap are frozen from the desk's SOL price the first time the watch runs, same formula as Dior (#62).
- Path: a persisted `meta.gmgn_pending_adopts` list (survives desk restarts). The gmgn loop checks it every tick, and while a watch is armed the loop waits at most 10s (`PENDING_ADOPT_POLL_S`) so a check happens at least that often; `risk.poll_s` itself is unchanged. Prices come from the existing exit quote path (`FastPrice` when it is on, otherwise the same DexScreener `pick_pair` used for open A positions). No new API family, no extra DexScreener polling cadence.
- At / above entry: `GmgnTrader.adopt` inserts a LIVE `gmgn_orders` row exactly like #62 Dior (`reason='adopted manual buy'`, `audit.adopted=true`, real entry from the buy txs or the frozen snapshot, `exits_phase='normal'`, no grace, `no_surge=0`). It places a GMGN `limit_order` `stop_loss` at `-risk.stop_pct` (currently -50%) for 100% of the tokens held at that moment (or reuses an open GMGN strategy). Normal A desk exits then apply: trail arms at +20% and sells on a 20% drop from the peak; surge stays on. The watch then removes itself.
- If the owner sells it themselves (on-chain balance gone, or under 1% of the bought amount), the watch cancels itself and does not adopt.
- Notifications (already labelled, so Telegram/phone keep the text): `Desk · watching GTAVI, Strat A protection at break even ($X)` at setup, once the USD cost is frozen; `Strat A · GTAVI back to break even, now protected` on adopt; `Desk · GTAVI watch cancelled (sold)` if they sold it.
- Not changed: modes, caps, shares, trail/stop/surge percentages, Strategy B, or any other setting. The watch does not spend new SOL. Adopt is not refused just because A is already at max open — this is protection for an existing bag, same as B's adopt (DECISION 77).
- Tests: `tests/test_gmgn_pending_adopt.py` (setup notify and no-touch below entry; adopt at/above entry with Dior-shaped row and -50% stop; already-above first tick; owner-sold cancel; restart via meta; 10s loop wait only while armed; unknown balance does not cancel).

## 79. getTransaction must accept version-1 txs so LIVE closes can finish (owner 2026-11-18 2:31 AM CT, t386u: "Why is there coins showing up in strategic a that I dont own")
- **Incident:** Strat A kept showing Jensen Huang (#66) and Blimbo (#67) as open positions after the wallet no longer held either token. Both rows were stuck `status='exiting'` (`exit_reason` 'desk trail' and 'surge top') with no `exit_price` / `pnl_usd` / `sell_tx`.
- **Root cause:** `getTransaction` already sent `maxSupportedTransactionVersion: 0`, which covers legacy and v0 only. Blimbo's buy tx is version 1; the public RPC returns `-32015` ("Transaction version (1) is not supported…"). `buy_delta` then returned None, so #67 could never confirm the close. For #66 the buy was legacy and already on chain, but `wallet_sells` walks recent wallet signatures and threw on the first v1 tx, so the (legacy) sell was never applied.
- **Fix:** every `getTransaction` call now sends `maxSupportedTransactionVersion: 1` (`chain.TX_OPTS`, used by `tx_delta` / `wallet_sells`; and `devexit.last_dev_sell`). `wallet_sells` also skips a single unreadable signature instead of aborting the whole close.
- Not changed: modes, caps, trail/stop/surge percentages, Strategy B settings, or any other setting. No orders were placed.
- Tests: `tests/test_chain_tx_version.py` (TX_OPTS and both call sites send version ≥ 1; `wallet_sells` still finds the sell when a later signature raises -32015).

## 80. Strategy A trailing take-profit never sells below a profit floor (owner 2026-11-18 3:49 AM CT, t393u: "unless i will profit from the trailing take do not apply it yet")
- New setting `risk.trail_floor_pct` (default 5, 0–100, alias "trail floor" / "trail profit floor", not protected). Set on the droplet with source `chat: owner asked 2026-11-18 3:49 AM CT trail only sells at profit`. 0 is a break-even floor, not "off".
- The trail still arms at +`risk.trail_start_pct` (+20%). Once armed, the sell trigger is `max(peak * (1 - trail_pct/100), entry * (1 + trail_floor_pct/100))`. The desk trail will not place a sell below entry + the floor. The −`risk.stop_pct` hard stop (−50% live) is unchanged, including during grace. The surge rule is unchanged. Strategy B is unchanged.
- Why the server-side `profit_stop_trace` was dropped: it only supports "arm at X%, sell on Y% drawdown", with no floor. That sold Rockstar #70 at −28.6% and JENSEN #71 at −19% (both trails armed, then a dump filled well below the line and below entry). Tightening `drawdown_rate` so the +20% arm cannot go below +5% would also tighten the trail at higher peaks, which the owner did not ask for. A GMGN take-profit / `profit_stop` at entry×1.05 would fill immediately once price is already above +5%. A second `limit_order` `stop_loss` at +5% might replace the −50% stop, which must stay. So new and promoted A buys attach only `loss_stop` (and `loss_stop_trace` after grace). The take-profit trail runs from the desk on every open LIVE A position, with the floor.
- Open LIVE A positions that still have `profit_stop_trace` on their GMGN strategy are rewritten on the trail loop (create the same-phase conditions without the trace, then cancel the old strategy, so the stop is never dropped). Limit-stop-only rows (adoptions, repair stops) are left alone. At deploy time no A position was open.
- Caveat: a gap dump can still fill below the floor. The desk sells as soon as a poll sees price at or under the trigger, but a single-tick collapse (the way #70 and #71 fell ~41% from the peak) can print below +5%. The −50% server-side stop remains the backstop for coins that never reach +20%.
- Tests: `tests/test_gmgn_desk_trail.py` (floor math, unarmed hold, stop unchanged, conditions omit `profit_stop_trace`, smart_trade positions are desk-trailed, leftover traces are stripped without changing phase or the stop). Existing condition-order tests updated.

## 81. Strategy A trail only sells when the net after fees is at least +5% (owner 2026-11-18 4:08 AM CT, t394u: "if it is gonna sell at a loss on the take i dont want it to sell yet my hope is that it bounces")
- The +5% floor (`risk.trail_floor_pct`) is a **net** floor: SOL received vs SOL spent, fees and slippage included. A +5% mark is not enough if the sell would net less than +5%.
- How fees are accounted for:
  - **SOL spent:** adopted rows use the wallet debit on the buy txs; other rows use `buy_cost_lamports` (swap input + `gmgn.fee_pct` + priority/tip + rent). After a chain confirm, `entry_src=chain` means `entry_price` is already that cost basis.
  - **SOL received (preferred):** a GMGN sell quote for the full position (`output_amount`). This includes impact. A failed or tiny quote is ignored (the estimate is used; a missing quote does not block a sell forever).
  - **SOL received (estimate):** mark proceeds minus `gmgn.fee_pct` on the sell and the sell priority+tip. For a market-price entry (PAPER / a GMGN fill before the chain confirm), the estimate also counts the buy-side `gmgn.fee_pct` and uses swap input as the token basis. The 25% max sell slippage is **not** haircut into the estimate — that number is only the transaction limit, not the expected impact. When a quote is available it supplies the impact instead.
- If a poll sees the price (or a quote) under the net floor, the desk does **not** sell the take. The trail stays armed and keeps its peak, hoping for a bounce. It sells later when expected net is at least +5% and either (a) price is in [net floor, trail trigger], or (b) price has recovered to the net floor after a gap and the trigger *is* the floor (just-armed case). A strong bounce back above a higher trail line does not sell; the existing peak keeps trailing.
- The −50% hard stop is unchanged and can still sell at a loss. The surge rule is unchanged. Strategy B is unchanged.
- Surge note (not changed): once armed, surge will not sell when the mark is below entry (`missed`; the stop / trail take over). It can still sell anywhere from entry up to the +5% surge floor, so a thin-profit or scratch fill can be a realized loss after fees. It can also gap through its own +5% floor and sell at +1% instead of holding for a bounce.
- Tests: `tests/test_gmgn_desk_trail.py` (net floor is above a +5% mark after fees; a gap under the floor holds peak+armed; bounce to the net floor sells; a bounce above a higher trail line keeps trailing; a sell quote under the net floor blocks the sell, a quote at +6% net allows it; −50% stop unchanged).

## 82. Strategy A surge uses the same net floor as the trail (owner 2026-11-18 4:37 AM CT, t398u: "Do that")
- Surge sells only when expected net SOL (received vs spent, fees and slippage included) is at least +`risk.trail_floor_pct` (5%), the same net floor as the take-profit trail (DECISION 81). No settings were changed.
- Fee accounting is the same as the trail: SOL spent is the wallet debit on adopted buys, or `buy_cost_lamports` otherwise; SOL received prefers a full-position GMGN sell quote (`output_amount`), otherwise the mark estimate minus `gmgn.fee_pct` and sell priority+tip (and the buy-side fee when entry is not a chain cost basis). The 25% max sell slippage is not haircut into the estimate.
- If the net is under that floor, surge does not sell. It stays armed, keeps its post-surge peak, and waits for a bounce. It sells later when the expected net is again at least +5% and either the 8% top line still applies or the price has recovered to the net floor (the lock-in line). A strong bounce back above the top line does not sell; the existing peak keeps trailing. The stop / desk trail can still act in parallel.
- `risk.surge_floor_pct == 0` still turns the floor *line* off (top-only), but a top sell is still blocked when net is under the trail floor. The −50% hard stop and Strategy B are unchanged.
- Tests: `tests/test_gmgn_surge.py` (a +5% mark is not enough after fees; a gap under the net floor holds peak+armed; a bounce to the net floor sells; a bounce above the top line keeps trailing; a sell quote under the net floor blocks the sell; crash under entry no longer "misses" as a stand-down, it holds for a bounce).

## 83. Nightly profit figure in the app, with a small-print total (owner 2026-11-18 11:25 AM CT, t399u: "Profit needs to reset every day at 8 am and have a small print total profit off to the side")
- Why: the Strat A / Strat B / Wallet cards showed LIVE profit since the 6:20 PM CT reset (DECISION 72) as the big number, with tonight in the subtitle. The owner wants the main figure to reset each morning and keep a running total beside it.
- The main figure is the current night's LIVE realized P&L (`pnlTonightUsd`). A night runs from 8 AM CT to the next 8 AM CT, using the existing desk night id (e.g. `2026-11-18-0800`). It resets automatically when the desk rolls the night; no settings are changed and `gmgn.pnl_since` / `strat_b.pnl_since` stay at 2026-11-18T00:20:00Z as the start of the all-time total.
- Small muted print off to the side of the main figure reads `Total $X`, counting LIVE closes since that pnl_since baseline (`pnlUsd`). The same layout is on the Strat A and Strat B overview cards and on the Wallet strategy summary cards.
- Publisher / `pnl_since.summarize` already computed both numbers; it now also emits `winsTonight`, `lossesTonight`, and `winRateTonightPct` for the tonight subtitle (closed / W / L / win rate). The live droplet bundle and the Pages bundle both carry the fields. Risk, modes, caps, and Telegram status (still the total since the reset) are unchanged.
- App shell desk-shell-v32, assets `?v=32`. Tests: `tests/test_pnl_since.py`.

## 84. A's buy size is $75, then $50, then $20; the app shows B off and A at 100% (owner 2026-11-18 5:19–5:23 PM CT, t401u–t403u)
- The owner shut B off, moved the whole wallet to A, set A's top size to $75 (5:19 PM CT), then asked that A fall $75 → $50 → $20 → the normal shrink-to-$1 rule (5:21 PM CT). At 5:23 PM CT the app still looked unchanged.
- Why the app was stale: those settings (`strat_b.mode`, `strat_b.live_wallet_share_pct`, `gmgn.live_wallet_share_pct`, `gmgn.cap_trade_usd`) are PROTECTED, so `Settings.sync` does not hot-load them from an out-of-process CLI write. The running desk kept publishing the previous snapshot (B LIVE, 50/50 split, `$50 max / trade`). `strat_b.enabled` is not protected and did flip to false. The phone app is not at fault for the numbers: the live bundle itself was stale. The service worker caches only the shell, not data. Pages was also behind because it is a fallback copy of that same bundle. A desk restart (this deploy) loads the new values; `Settings.sync` is unchanged and still skips PROTECTED keys.
- New setting `gmgn.step_trade_usd` (default 0 = off, 0–10000, alias "gmgn step trade" / "step trade"). It is in CAP_KEYS and PROTECTED, so it changes only with `force=True` (owner command). Set on the droplet to 50 with source `chat: owner asked 2026-11-18 5:21 PM CT A size 75 then 50 then 20`. `pick_size` tries the top cap, then the step when it sits strictly between the fallback and the top, then the fallback, then shrinks to `gmgn.min_trade_usd`.
- Publisher `gmgn()` now emits `stepTradeUsd`, `fallbackTradeUsd`, `minTradeUsd`, and `sizeLabel` (e.g. `$75, then $50, then $20`). Telegram's A status line uses the same text.
- App shell desk-shell-v33, assets `?v=33`. The header pill is "A LIVE" when only A is live (no "A+B LIVE"); the Strat B tab badge and tab bar say B off/paused instead of a hardcoded "B LIVE"; A's card shows 100% of wallet and the size ladder. Wallet copy no longer says the wallet is shared by A and B when B is off.
- Tests: `tests/test_step_size.py`, plus updates in `tests/test_gmgn_adaptive_size.py`, `tests/test_publisher_gmgn.py`, and `tests/test_pnl_since.py`. Modes, stops, trail/surge floors, and B's other settings are unchanged beyond the 5:19 PM CT shutoff already applied.

## 85. B uses A's trailing take-profit, a first-window -50% stop, and both strategies buy $50 then $20 (owner 2026-11-18 10:56–10:59 PM CT, t408u)
- Why: after B was shut off, the owner asked to bring it back with A's style of trailing take-profit (so B stops cutting winners on the old spike sell), keep B's -35% stop (a tighter stop had been hitting volatile coins), then add a wider -50% stop for the first 5 minutes after each B buy, put B live the way it was before the 5:19 PM CT shutoff (50/50 wallet split), and set both strategies to buy $50, falling back to $20 then shrinking to $1.
- Strategy B trail: `strat_b.trail_start_pct` default is now 20 (was 50). New `strat_b.trail_floor_pct` (default 5, not protected). The spike sell is retired (the `strat_b.spike_*` keys stay in the db unused). `exit_check` reuses A's `trail_should_sell` / `trail_net_ok` / `trail_net_floor_price` through a settings view that reads B's trail keys and the same GMGN fee math as A: a full-position GMGN sell quote first (LIVE), else mark price minus the 1% fee and the priority and tip fees. A poll under the net floor does not sell; the trail stays armed with its peak and sells later on a bounce back to +5% net. The 2x take-profit, 24h time stop, and liquidity-pulled exits are unchanged. The -35% hard stop is unchanged once the early window is over, and is still the only B exit that can sell at a loss besides time/liquidity.
- Strategy B early stop: new `strat_b.early_stop_pct` (default 50) and `strat_b.early_stop_min` (default 5, 0 = off), not protected. New buys (paper and LIVE, including adopts still inside the window) store `exits_phase=early` and `early_until`. For the first 5 minutes the desk stop is -50%. After that it is -35%, even if the GMGN swap is still pending. Pre-existing rows with no phase keep -35% immediately.
- LIVE GMGN stop: a new B buy attaches a server-side `loss_stop` at -50% (survives box sleep during the volatile open). After 5 minutes (or on resume if the desk was paused past the window) the desk creates a new -35% limit stop, then cancels the old -50% stop, so there is never a gap with no server-side stop (same create-new-then-cancel-old pattern as A's grace swap). If create-first fails, it cancels then creates with retries; if that also fails it alerts and does not leave the position unprotected on purpose. The desk also enforces -35% once the clock has elapsed while it is awake.
- Size: both strategies buy $50 when that strategy's share of the wallet can afford it, else $20, else shrink to the $1 floor. `gmgn.cap_trade_usd` 50, `gmgn.step_trade_usd` 0 (step off), `gmgn.fallback_trade_usd` 20 (unchanged). B's buy cap is `strat_b.trade_usd` 50 and already uses A's `pick_size` fallback / shrink (`top_usd=strat_b.trade_usd`). Those cap/step keys are PROTECTED and were set with `force=True` before a single `desk.service` restart, together with `strat_b.mode` LIVE, `strat_b.enabled` true, and a 50/50 wallet split (`strat_b.live_wallet_share_pct` 50, `gmgn.live_wallet_share_pct` 50) — the values B had just before the 5:19 PM CT shutoff. A's $75/$50/$20 step is off. `scanner.min_market_cap_usd` stays 15000. B's other filters (`min_age_min` 15, `max_top10_pct` 25, etc.) are unchanged.
- App shell desk-shell-v34, assets `?v=34`. The Wallet, Strat A, and Strat B size pills show `$50, then $20`. With B live the header is "A+B LIVE" and the wallet shows the 50/50 split. `strat_b.json` now includes `tradeUsd`, `fallbackTradeUsd`, `minTradeUsd`, and `sizeLabel`.
- Tests: updates in `tests/test_strat_b.py` and `tests/test_strat_b_live_mode.py` covering the retired spike, the +5% net floor, the first-window -50% stop, the GMGN tighten to -35%, and B's size label.

## 86. Skip a new buy when DexScreener and the on-chain pool differ by more than 30% (owner 2026-11-18 11:56 PM CT, t417u)
- Why: Strategy A #84 AMAZON (mint `6WN19vxyrqn4L3T44FqznHHSHXVec2SrHPwokpppump`) bought $50 at 05:41:39Z and was stopped out 11s later at -71.7% (-$36.36). The exit-price log showed `pool_usd=1.03e-05` vs `dex=5.99e-05` (about 6x) but still passed because Jupiter agreed with the pool ("pool price check ok (jupiter)"). DexScreener was stale or wrong at buy time; the on-chain pool was the real price. That Jupiter override is correct for *exits* (a lagging DexScreener should not block a sell), but it must not green-light a *new buy* when the two prices already disagree that much.
- Pre-buy gate: before a new Strategy A buy (`gmgn_trader._on_pass`, after the dip gate so it runs at the actual buy time, paper and LIVE) and before a new Strategy B LIVE swap (`BLive.buy`), skip the coin when DexScreener and the real on-chain pool price differ by more than `gmgn.max_dex_pool_diff_pct` in either direction. Diff is `100 * (pool_usd / dex_usd - 1)`. Exactly 30% is allowed; more than 30% is blocked. The check does not use Jupiter to override, does not write `FastPrice.specs`, and is not applied to already-open positions or to the exit price feed (surge / trail / FastPrice `_resolve` are unchanged). Paper B is unchanged (no on-chain buy). Adopts are not run through this gate.
- Setting: `gmgn.max_dex_pool_diff_pct` default 30, range 0–1000, aliases "dex pool diff" / "max dex pool diff". 0 = off. It is **not** in PROTECTED, so it hot-loads. A desk restart is still required once to load this new buy-path code.
- If the pool price cannot be read (no pair, RPC error, unsupported pool, no SOL/USD), the current buy path continues and the miss is logged (`dex vs pool: no pool price, not blocking`). Missing DexScreener price also does not block.
- Logs: Strategy A writes the skip (and the unreadable-pool continue) to `gmgn.log`; Strategy B LIVE writes the same to `strat_b.log`. Clear lines: `dex vs pool skip`, `dex vs pool ok`, `dex vs pool: no pool price, not blocking`.
- Notifications: the existing `Skipped {name}: {reason}` push now carries the reason in the phone headline (`Strat A skipped AMAZON (DexScreener is 83% off the on-chain pool price …)` and the Strat B equivalent). Other skip reasons (wallet short, caps, etc.) get the same headline treatment.
- AMAZON #84 market cap: the scanner PASS (scan id 13300, recheck 2 at 05:41:20Z, just before the 05:41:39Z buy) saw `marketCapUsd` $59,913. A $30K minimum market cap would not have blocked this coin.
- Tests: `tests/test_dex_pool_gate.py` (math including AMAZON's numbers, exactly 30% holds, unreadable pool does not block, 0 turns the gate off, A and B LIVE skip and do not swap, FastPrice Jupiter override for open positions is unchanged) and headline updates in `tests/test_notif_label.py`.

## 87. Strategy B GTA profile, saved standard-B preset, and an automatic 50% kill switch (owner 2026-11-19 12:33–12:41 AM CT, t419u)
- Why: the owner paused B, asked to save the current setup, and wanted B to buy only GTA-related coins that are in an active price spike, with simple take-profit / spike-over / flat-stop exits, plus an automatic kill switch so a bad GTA night cannot keep losing once losses reach half the wallet baseline — even if the phone is off. After the work is built, the full suite passes, it is deployed, and the kill switch is verified, B goes LIVE on the GTA profile (50/50 with A).
- Pause: `strat_b.enabled` was set false on the droplet at 12:35:01 AM CT (change_log id 131) before this code landed. Mode stayed LIVE and the 50/50 wallet split was left alone.
- Saved preset: `data/presets/strat_b_2026-11-19.json` is the full standard-B snapshot at that pause (A-style trail, −50% for 5 min then −35%, $50 then $20, normal filters, 50/50, mode LIVE). The file's `strat_b.enabled` is false because B was already paused when it was saved. Restore is `PYTHONPATH=. .venv/bin/python scripts/restore_preset.py data/presets/strat_b_2026-11-19.json` (CLI writes the db; protected keys need an in-process apply or a restart). `presets.restore_standard_b(s, source=…, enabled=True, mode="LIVE")` applies the preset in-process with `force=True`, sets `strat_b.profile` to `default`, and leaves B enabled LIVE so standard B resumes. It does not blindly re-apply `enabled=false`.
- Profile: `strat_b.profile` is `default` or `gta` (default `default`, not protected, hot-loads). Existing default-profile tests and behavior are unchanged.
- Buy criteria (only two): (1) the name or symbol is GTA-related, case-insensitive and word-boundary aware so `gtable` / `dogtag` do not match: `gta`, `gtavi` / `gta v`, `gta6` / `gta 6`, `grand theft`, `rockstar`, `vice city` (and compact forms like `GTA6INU`); (2) it is in an active spike right now — up at least `strat_b.gta_spike_min_pct` (20, same as A's fast surge) inside `strat_b.gta_spike_window_s` (60s), or a DexScreener 5-minute change already at that threshold when history is still thin. Candidates come from raw sources (PumpPortal / scanner admit, Gecko new_pools, B's feed without rugcheck, DexScreener search, the coins table). Those are sources, not filters.
- No scanner, auditor, market-cap, liquidity, age, top-10, holder, bundle, or dex/pool 30% mismatch gates, and none of standard B's pullback / bounce / min-age filters. Daily-loss stop does not apply to GTA buys (the kill switch is the loss protection). Remaining execution requirements: a tradable price/route so a swap can be sent, the wallet can afford it, sizing $50 then $20 then shrink, max open positions, `/halt`, the night ticket cap, and already-held / swap-body checks.
- Exits, whichever fires first: (a) `+strat_b.gta_tp_pct` (20) net after fees, same estimate as A's trail floor (full-position GMGN sell quote first, else mark minus the 1% fee and priority/tip); (b) net after fees > 0 continuously for more than `strat_b.gta_profit_hold_s` (60) — the clock resets if net dips to ≤ 0; (c) spike-over: price drops `gta_spike_drop_pct` (8, same as A's surge-top drop) from the spike peak, or no new high for `gta_spike_stall_s` (15s), but only when expected net after fees is still > 0 — if the spike ends underwater, hold for the stop or a later take-profit; (d) flat `−strat_b.gta_stop_pct` (30) from entry, desk-enforced and as a GMGN server-side `loss_stop` on LIVE buys, with no first-window −50%. No trailing stop, no time stop (including the no-price time-stop path). Liquidity-pulled (pool gone to $0) is kept as a dead-pool safety. New GTA orders are stamped `profile='gta'` so those exits stay in force even after a kill-switch restore. Poll is `gta_poll_s` (3s) while GTA is active (LIVE already has the ~1.5s fast feed).
- Kill switch (runs on the desk, not the owner's phone): the first time the GTA profile is enabled each night (`profile=gta` and `enabled=true`; if they set the profile while paused, the baseline is taken when they enable), the desk records wallet total USD (SOL + token positions at mark) as the night baseline, and re-baselines at the 8 AM CT rollover if GTA is still running. If GTA B's losses that night (realized PnL of GTA B closes + unrealized mark PnL on open GTA B positions) reach `strat_b.gta_kill_pct` (50) of that baseline — `pnl ≤ −0.5 * baseline` — the running desk: (1) stops new GTA buys immediately; (2) restores the saved standard Strat B preset in-process with `force=True` so PROTECTED keys (mode, wallet shares, caps) take effect without a manual restart; (3) leaves B enabled in LIVE on the preset's 50/50 split so standard B resumes; (4) sends a Desk alert to app push and Telegram; (5) logs `strat_b.gta_kill` in `change_log`. Open GTA positions are kept, not force-sold; they keep their stamped GTA exits (−30% stop, TPs, spike-over-in-profit).
- Settings (none of the new GTA keys are protected): `strat_b.profile` default, `gta_stop_pct` 30, `gta_tp_pct` 20, `gta_profit_hold_s` 60, `gta_spike_min_pct` 20, `gta_spike_window_s` 60, `gta_spike_drop_pct` 8, `gta_spike_stall_s` 15, `gta_kill_pct` 50, `gta_poll_s` 3, `gta_hunt_s` 30. `BLive.buy` now also refuses when B is paused.
- App: shell v35. The Strat B tab and the header badge show `LIVE (GTA)` / `A+B LIVE (GTA)` when B is live on this profile, with a short card for the exits and the kill switch.
- Tests: `tests/test_strat_b_gta.py` (name match and false positives, spike entry only, no-filter GTA path, default profile unchanged, all four exits including spike-over underwater holds and in-profit sells, no trail or time stop, stamped GTA exits survive a profile switch, LIVE −30% stop with no early window, can_buy skips the daily-loss stop, kill trigger updates the same Settings instance including protected keys and keeps open GTA positions) plus the existing suite (542 passing).

## 88. One process-wide GMGN rate-limit gate: no request during a 429 ban, paced calls, sells first (incident 2026-11-19 1:02–6:03 AM CT; owner allowed restarts 12:41 AM CT)
- Incident: B GTA #21 (GTA / SOL, FluxBeam) bought at 1:01 AM CT. From about 1:02 AM CT every GMGN `POST /v1/trade/swap` returned `429 RATE_LIMIT_BANNED` then `RATE_LIMIT_BANNED_MAX` ("stop all requests until reset_at; every request before then resets the ban to 5 minutes"). The #21 sell and A's #85 sell each retried every ~15 s, so the ban never ended. Every later GTA buy (#22–#55) and A's #86 buy failed. desk.service was stopped at 6:03 AM CT so the ban could expire.
- GMGN limits by API key and source IP with a weighted leaky bucket (Plus plan 20/20; swap and quote weigh 10, query_order and strategy create 5). All GMGN traffic already goes through `gmgn.Gmgn.request`, so the gate lives there (`gmgn.GATE`) and covers Strategy A, gmgn_surge, gmgn_trail, B LIVE / GTA, balance (`user_info`, `wallet_holdings`), quotes and order-status polls.
- Any 429 closes the gate until `reset_at` from the body, else `X-RateLimit-Reset`, else `Retry-After`, plus 2 s. When none is usable (or it is in the past) the gate closes for 6 minutes. While closed, every call raises `GateClosed` locally and nothing is sent. The GET retry on 429 is gone. The ban end is saved to `data/gmgn_gate.json`, so a restart during a ban doesn't send.
- Local pacing: a bucket at 10 units/s with a capacity of 20 (half the Plus rate), at least 2 s between swaps and 0.25 s between any two calls. It syncs to `X-RateLimit-Remaining` when GMGN sends it. Reads keep a swap's worth (10) free. Optional price quotes (fastprice fallback, the pre-sell net quote) never wait; if there's no room they fail at once and the fee estimate is used.
- Sells first: a queued sell swap or protective strategy create/cancel takes the bucket before reads and buys. Buys are skipped while the gate is closed, for 15 s after a ban ends, and while a sell is queued. A and B skip a gated buy before writing an order row, with no push; the signal is retried on the next tick. GTA buy rules are unchanged.
- Per-order sell retries (A surge, A desk trail and stop, B exits including GTA): while the gate is closed, the sell path returns `failed` without any call. The next try backs off at 15 s × 2^(n−1), up to 120 s, and never before the ban ends. A success clears the counter.
- No mode, cap, size or strategy setting changed. Tests: `tests/test_gmgn_rate_gate.py` (ban parse and default, nothing sent while closed, no GET retry, swap spacing and bucket pacing, price fail-fast, read headroom, header sync, sells before reads, retry backoff, ban persisted across restart, A and B sells held then sent once after the ban, A and B buys skipped with no row). The suite now has 556 tests passing.

## 89. Sells GMGN can't route back off hard and B writes them off; #21 written off; B back to the saved standard preset (owner 2026-11-19 6:21–6:23 AM CT)
- #21 (GTA / SOL, FluxBeam, Token-2022) is a honeypot. Every GMGN sell returned `400 40000404 GetSwapRouteErr:little pool hit`. A Jupiter quote for all 339,937.14335 tokens is 274,729 lamports (~$0.02, 99.99% price impact). On owner approval it was closed in the DB at 6:22 AM CT: status `closed`, exit_reason `honeypot - unsellable (no route)`, pnl −$49.98 (−99.96%), night 2026-11-18-0800. It counts in realized PnL and in the GTA kill-switch sum. The tokens stay in the wallet and no sell was tried. There is a DB backup in `data/`.
- Repeating the same swap error can trigger GMGN's `ERROR_RATE_LIMIT_BLOCKED`, so a no-route sell error (`GetSwapRouteErr`, `40000404`, `little pool hit`) now backs off hard:
  - B: retries at 5 min, then 10 min. On the 3rd no-route sell, `BLive.write_off` closes the order at its Jupiter sell value (0 if Jupiter has no route either), sends one push, and never tries again. The tokens are left in the wallet.
  - A: retries at 5, 10, 20, then every 30 min (no automatic write-off).
  - Other sell errors keep the DECISION 88 backoff (15 s doubling to 120 s).
- New `jupiter.py`: read-only lite-api quotes (no key, no signing), at most 50 per minute. Right now it is used only to value a write-off.
- The owner dropped the GTA can-it-sell buy check (6:23 AM CT, "change back to the saved strat b and go live"). It was not shipped.
- The saved standard B preset `data/presets/strat_b_2026-11-19.json` was restored (profile default, A-style trail, −50% for 5 min then −35%, $50 then $20, normal filters, LIVE, 50/50). The preset file has `enabled=false` from the 12:33 AM pause, so `strat_b.enabled` was set to true per the owner's "go live". desk.service was restarted so the protected keys load.
- Tests: `tests/test_no_route_writeoff.py` covers the B backoff then write-off at the Jupiter value, a write-off at 0 with no route, other errors keeping the short backoff, and the A 5-min-and-up backoff. The suite now has 560 tests passing.

## 90. Strategy A's PAPER profit and trades are visible in the app (owner 2026-11-19 4:25 PM CT, t445u: "Why can I not see the paper a profit in the app")
- Why: at 1:19 PM CT today the owner switched A to PAPER. The phone app still followed DECISION 71 ("remove the paper trades entirely for now"): the Strat A tab only read `trades.json` `real` and `pnl.A` (LIVE orders), the Strat A badge said "A off" / "OFF", the profit card appended "· not active" whenever the mode was not LIVE, and Activity dropped every paper trade (`filter !isPaperTrade`, and it preferred `liveOrders`). Paper P&L was already in `trades.json` `paper` and `state.json` `gmgn.paper`, but the UI never showed it on the A card.
- Publisher: `strat_feed.json` now also has `pnl.A_paper` and `A_paper` events, from `gmgn_orders` with `mode='PAPER'` only (not FOMO paper positions, not B, not mixed into `pnl.A` / `A`, which stay LIVE-only). Tonight is the current 8 AM CT night. Total is since the paper-bankroll reset (`gmgn_paper_bankroll_since`), or all paper closes if that meta is unset. Display only.
- App shell desk-shell-v36, assets `?v=36`. When `gmgn.mode` is PAPER: the Strat A tab, the Wallet Strat A card, A's feed, and Activity show paper open/closed trades and tonight/total P&L, each labeled PAPER so they cannot be mistaken for real money. The tab badge says PAPER, not OFF. FOMO paper executor/risk fills stay hidden. No mode, cap, size, share or enabled setting was changed.
- Account `changeLog`: a row whose `old`/`new` is not valid JSON is skipped instead of failing the whole publish (that class of error broke publishing earlier today).
- Paper buy size (unchanged, reported only): A PAPER still sizes from `gmgn.paper_trade_usd` (default $500) and may shrink to the remaining paper bankroll or to `executor.max_pool_pct` (2%) of pool liquidity, down to `gmgn.min_trade_usd`. It does not use the LIVE $50 / $20 ladder (`gmgn.cap_trade_usd` / `gmgn.fallback_trade_usd`). That is why paper tickets can land in the $157–$312 range.
- Tests: `tests/test_pnl_since.py` (`test_a_paper_pnl_and_feed_separate_from_live`, `test_app_v36_shows_paper_a_profit`, `test_account_changelog_skips_bad_json`) plus the existing suite, kept green.

## 91. Strategy B research profile: the research Page's rules as a PAPER book next to A (owner 2026-11-19 4:25 PM CT, t446u)
- Why: the owner asked "Change strategy b to what the research shows that u just showed me". The Page is "How profitable crypto bot users set up their bots" (Nov 19). Its fit for this desk is paper tests A1–A4 (time stop, fee-clearing trail, pre-buy filters, $20 on two books) and, separately, A5 copy trading. A is on PAPER and the wallet holds about $1, so B runs this as a PAPER book only.
- New `strat_b.profile` value `research` (`strat_b_research.py`). Standard B's own settings are untouched, so `profile default` brings standard B back exactly as it was. The previous B settings were saved first to `data/presets/strat_b_before_research_2026-11-19.json` on the droplet (restore with `scripts/restore_preset.py`).
- Entry: only coins the scanner + auditor pass (A's feed; B's GeckoTerminal older-coin feed idles on this profile because the Page's data says later entries do worse). Buy within `strat_b.rs_entry_window_s` (120 s) of the auditor pass, else the coin expires. Reason for 120 s: A buys at the pass after a dip wait of up to 30 s, B looks at watched coins every 30 s, and DexScreener lags the pool 30–50 s (DECISION 57); 120 s keeps B on A's timing instead of buying hours later. No pullback, bounce, age, top-10 or holder filters (those are standard B's).
- Pre-buy filters (Page A3): market cap ≥ `scanner.min_market_cap_usd` ($15K) and the 30% DexScreener-vs-pool gate (SOL/USD from the DexScreener pair, no GMGN call); bundled wallets ≤ `strat_b.max_bundle_pct` (5%, the desk's existing B cap — the Page gives no number) on top of the auditor's dev < 5% and revoked mint/freeze; Token-2022 transfer hook / transfer fee / permanent delegate skipped (the auditor now records `token_program` and `token_ext` from the mint account it already reads). Then a read-only Jupiter round trip: $20 of USDC → token, then all of those tokens → SOL. No route on either leg = coin skipped for good ("unsellable"). Jupiter error = no buy this poll, try again inside the window.
- Size (Page A4): fixed `strat_b.rs_trade_usd` $20 (minimum 20, never shrinks, never $50), `strat_b.rs_max_open` 1 position at a time.
- Exits, whichever first: −`rs_stop_pct` 50% stop (Page A1 keeps A's −50% for fast dumps); at `rs_fee_check_min` 5 min sell unless the paper net after fees is above 0 (Page A1: "not up enough to cover estimated round-trip fees within 5 minutes"); at `rs_hard_close_min` 10 min sell if the trail has not armed (Page A1); trail arms at +`rs_trail_start_pct` 15%, sells on an `rs_trail_pct` 8% drop from the high, only when expected net after fees is ≥ +`rs_trail_floor_pct` 8% (Page A2 ranges: arm +12–15%, trail 8–10%, floor ≥ +8%). Picked +15%/8%: with ~6–8% round-trip cost on $20, a +12% arm can never clear an 8% net floor before an 8% trail fires, and the tighter 8% trail gives back less. Under the floor an armed trail holds (A's DECISION 81 behavior), so an armed trade is left to the trail, the −50% stop, or B's 24 h time stop; the Page gives no rule for that case. Liquidity pulled (< 20% of entry) stays. No 2x take-profit, no half-sell (optional in the Page, not built).
- Fees counted (Page): B's paper model (DexScreener price, 1% slippage + 2×size/liquidity impact, 1% GMGN + $0.25 network per side) plus `rs_protocol_fee_pct` 1.25% per side for pump.fun protocol + creator fees (the Page's ~2.5% round trip).
- Books (Page A4): the same research trade list replayed on a `rs_book_small_usd` $34 and a `rs_book_large_usd` $500 book; a book skips a trade it cannot afford. Buys are gated by the $500 book. The standard paper daily-loss stop does not apply (not in the Page; the books show the drawdown).
- LIVE (owner 4:42 PM CT: "Go ahead and send b live"): the profile also runs LIVE through `strat_b_live.BLive` (A's signed GMGN client; `strat_b_research.py` itself never imports GMGN, strat_b_live, or wallet code). Same entry, filters and exits; LIVE research rows are excluded from the paper books. Fixed $20: `pick_size` gets `rs_trade_usd` as the top and anything smaller is refused (no $20 fallback / shrink). The server-side GMGN stop is a flat −`rs_stop_pct` 50% (no early window). The trail's pre-sell GMGN quote check uses the research +8% net floor. One LIVE position at a time (`rs_max_open`).
- Insufficient balance, no spam: before any Jupiter, pool or GMGN call, B reads the wallet with one public-RPC `getBalance`, takes B's share (DECISION 71), and if it can't cover $20 + the 1% fee + priority/tip + rent it writes one `refused` row ("insufficient balance: …"), logs `LIVE refused … insufficient balance … no GMGN call`, and pauses LIVE buy attempts for 10 min (`strat_b_rs_broke_until`, same as `REFUSE_RETRY_S`) with no reads at all. One push per night. The same latch is set if BLive's own GMGN wallet read finds less than $20.
- Not built: A5 copy trading. It needs a two-window wallet screen (profitable in both of the last two 30-day windows, PnL concentration ≤ 0.5, realization ratio ≥ 0.5, ≥ 5 tokens) and a feed of those wallets' buys and sells, which the desk does not have; the Page also says to keep it in its own book.
- App: shell desk-shell-v37 (`?v=37`). The Strat B tab shows "Strategy B · research · PAPER" above the LIVE card — both books, open paper positions (stop, fee-check time, 10-min close or trail line) and closed paper trades, every row badged B PAPER. `strat_b.json` gains `research` (see web/DATA_SHAPES.md).
- New settings (none protected): `strat_b.rs_trade_usd` 20, `rs_max_open` 1, `rs_entry_window_s` 120, `rs_stop_pct` 50, `rs_fee_check_min` 5, `rs_hard_close_min` 10, `rs_trail_start_pct` 15, `rs_trail_pct` 8, `rs_trail_floor_pct` 8, `rs_protocol_fee_pct` 1.25, `rs_sell_check` true, `rs_book_small_usd` 34, `rs_book_large_usd` 500.
- Owner settings applied on the droplet: first (4:37 PM CT) `strat_b.mode` PAPER, `strat_b.enabled` true, `strat_b.profile` research; then (owner 4:42 PM CT "Go ahead and send b live") `strat_b.mode` LIVE and `strat_b.live_wallet_share_pct` 100. `gmgn.*` untouched (`gmgn.live_wallet_share_pct` stays 100, A PAPER); FOMO PAPER unchanged.
- B profit reset (owner 4:51 PM CT: "Can you reset strat b profit count"): `desk.db` backed up first; `strat_b.pnl_since` (LIVE, DECISION 72 display baseline) and new meta `strat_b_paper_since` (PAPER: `bankroll()`, the scorecard's paper totals, the research books, published as `paperSince`) both set to the reset time. Only closes at or after it count; every old B row stays in `strat_b_orders`. The paper bankroll restarts at `strat_b.bankroll_usd` with $0 P&L. Risk code (night P&L for the daily stop) is unchanged.
- Tests: `tests/test_strat_b_research.py` (settings, no GMGN path, intake filters, $20 paper buy after the Jupiter check, no-route skip, Jupiter error retry, entry window, min mc, one at a time, LIVE refuses, 5-min fee check, 10-min close, trail only above the net floor, armed-under-floor hold then stop, −50% stop, standard rows unchanged, $34/$500 books, scorecard card, feed idle, A settings untouched, app block, LIVE: insufficient balance refused locally once with no Jupiter/GMGN call and a 10-min pause, enough balance goes to BLive, flat −50% server stop, research exits on LIVE rows).

## 92. Strategy A hybrid profile: small $5 PAPER scanner trades, full copy of himOthy's wallet when he trades (owner 2026-11-19 4:55 PM CT, t456u)
- Owner: "HMSwHxC3Qnq1PN5pFxBK4taemi8NQPvN3ZPxuCRTgFsE let's copy this guy instead and make it to where a uses the normal rules and makes very small safe trades until this guy buys then it goes into full copy". Target: GMGN "himOthy" (@_imhimothy), Solana wallet `HMSwHxC3Qnq1PN5pFxBK4taemi8NQPvN3ZPxuCRTgFsE`. mim and fozzy were dropped before anything was built.
- New PROTECTED setting `gmgn.profile` = `scanner` (default: the old A, unchanged, restorable) | `copy` (no scanner buys, copies only) | `hybrid` (both). Set to `hybrid` on the droplet; the previous A settings were saved first to `data/presets/gmgn_before_copy_2026-11-19.json` (restore with `scripts/restore_preset.py`, then restart). `gmgn.mode` stays PAPER. Copy is PAPER-only: with `gmgn.mode` LIVE the watcher idles and `hybrid` scanner buys use the normal LIVE sizing (nothing about LIVE A changed).
- Normal mode (hybrid, PAPER): A's scanner/auditor/dip/dex-pool rules and exits unchanged, but each buy is a fixed `gmgn.small_trade_usd` $5 (not `gmgn.paper_trade_usd` $500), at most `gmgn.small_max_open` 2 small positions open, the normal night ticket cap counted over small rows only, and a Jupiter can-it-sell round trip (USDC→coin for the size, coin→SOL) before every buy; no route = skip. Rows are `a_kind='small'`, labeled "PAPER · small".
- Copy detection (`copytrade.py`, read-only): every `copy.poll_s` 3 s, `getSignaturesForAddress` on his wallet over `desk.rpc_url`, then `getTransaction` for each new signature. Not GMGN: no GMGN budget used and the rate gate is untouched. A trade is read from his own balance change in the tx (native SOL + WSOL vs one token): buy = token up and SOL down ≥ `copy.min_sol` 0.01; sell = token down and SOL up. His pump.fun holder-reward claims and transfers are ignored. The first poll baselines the newest signature, so his existing bags (DCTY, etc.) are never copied. Delay = detection time − block time, logged per trade and published.
- Copy buy: his fraction = SOL spent ÷ his SOL before the tx; size = fraction × book, clamped to `copy.min_usd` $10 – `copy.max_usd` $100; book = `copy.book_usd` $500 + realized copy P&L. A repeat buy of a coin we already copy adds to it (weighted entry) up to `copy.max_position_usd` $200. Jupiter can-it-sell check (one retry on a Jupiter error); market-cap, score and the scanner filters are NOT applied. At most `copy.max_open` 10 copy positions. Entry is the DexScreener price at detection (his own fill price if DexScreener has none). Rows are `a_kind='copy'`, `no_surge=1`, with his tx, SOL, fraction, book, sizes and delay in `copy_src`.
- Can-it-sell fallback (added after the first live copy, 5:11 PM CT): his FIONA buy (pump AMM Token-2022 coin with a 0.9% transfer tax, $100K liquidity) got `TOKEN_NOT_TRADABLE` from Jupiter, which means Jupiter doesn't list it, not that it can't be sold. Only for that error, the check falls back to DexScreener: sellable if ≥ 20 sells in the last hour on a pool with ≥ $20K liquidity, else skip. A Jupiter no-route on a listed token still skips. Same rule for the $5 small trades.
- Copy sell: sell the same fraction he sold (tokens sold ÷ his tokens before the tx). A partial is a closed child row for that share; ≥ 98% (or under $1 left) closes the row. His sells of coins we don't hold are logged and ignored.
- Copy exits: only his sells plus the `copy.backstop_pct` −50% backstop stop (kept, as asked). No trail, surge, timeout or grace on copy rows.
- Small trades keep running next to copies (separate slots: 2 small + 10 copy). "full copy" while any copy is open, "normal" otherwise: logged on each change, in the `gmgn_copy` heartbeat, and in the app.
- App shell desk-shell-v38 (`?v=38`): A PAPER rows and feed events carry `label` ("PAPER · copying himOthy" / "PAPER · small"); Strategy A PAPER shows "A mode: normal … / full copy …" with last delay and poll time. `state.json gmgn.copy` = profile, state, name, wallet, openCopies, bookUsd, lastPoll, lastDelayS (no tx bodies).
- Strategy B code and `strat_b.*` settings untouched. Tests: `tests/test_copy_trade.py` (settings/protected/no bare-name aliases, tx classification incl. WSOL and reward claims, size clamp, baseline then buy → partial sell → full sell, adds + position cap, no-route skip, copy cap with no market-cap filter, unindexed tx retried in order, old-bag sells ignored, LIVE idle, backstop only, $5 small trades max 2 next to copies, copy/scanner profiles, publisher labels/status, app).
- Target switched (owner 5:17 PM CT): from himOthy to `9s4ji7MRh6xx9PVx7D4by8YjpHMfPVtHfYuMUy8VaTTp` (no public handle; `copy.name` "9s4ji", app label "PAPER · copying 9s4ji"). He has ~1,251 SOL, ~$99 average buys, a 23-min average hold, and scales in many times (3,768 buys / 755 sells in 30 days). New settings: `copy.sizing` `flat` (default) | `fraction` (the himOthy rule above), `copy.flat_usd` $20 per copied coin, `copy.first_buy_only` true: only his first buy of a coin is copied. Ignored: add-on buys into a coin we hold, a coin we already copied since the baseline, and a coin he already held before the buy. Sells are unchanged (same fraction of his token balance before the sell; 100% when he fully exits). Swapping `copy.wallet` re-baselines, so the new wallet's existing bags are never copied. The himOthy run (5:09–5:18 PM CT) saw 1 trade (his FIONA buy, detected 1.1 s after the block) and copied nothing: Jupiter returned TOKEN_NOT_TRADABLE, which led to the fallback above.

## 93. Strategy A copies 9s4ji LIVE: every other buy at $20, $60 per coin, 5 coins, can borrow B's unused share

Owner 2026-11-19 5:19 PM CT ("If we're only buying 20 have it copy every other of his buys", "And send it live when
done") and 5:23 PM CT ("If it has to it can draw from b").

- `copy.every_n 2`: every buy of his (add-ons included) is counted since the baseline; A copies his 1st, 3rd, 5th ...
  buy at `copy.flat_usd` $20, so A adds to a coin as he scales in. `copy.first_buy_only` is off.
- Limits: `copy.max_position_usd` $60 per coin, `copy.max_open` 5 coins, `gmgn.cap_trade_usd` per buy.
- Sells: his sell fraction of his position is applied to A's whole position in that coin (GMGN swap with
  `input_amount_bps`); >= 98% (or < $1 left) is a full exit.
- LIVE copy rows (`a_kind='copy'`, `mode='LIVE'`) have their own lifecycle in copytrade.py (`CopyWatcher.live_tick`,
  called from GmgnTrader.watch_once): no desk trail, no surge, no grace, no timeout, no `_live_tick` repair. The first
  buy carries a server-side `loss_stop` at `copy.backstop_pct` (-50%, sell 100% of holdings, so adds are covered); the
  desk also sells all at -50% from the average entry. Adds and his sells are confirmed with query_order; the row closes
  when the wallet's on-chain balance of the coin is 0, with P&L from the chain (all buy legs in `audit.buys` + all
  sells), and any leftover GMGN strategy is cancelled.
- Balance guard before any GMGN request: wallet SOL from the public RPC (getBalance) and the SOL price from the cache
  or DexScreener. A uses its `gmgn.live_wallet_share_pct` (50%) first; if that can't cover $20 + fees it borrows B's
  unused share = wallet free SOL (after the reserve and every in-flight buy; B's open position is tokens, never free
  SOL) minus one B $20 buy + fees when B has nothing open. Each borrow is logged (`COPY BORROW from B`) and stored in
  the row's copy_src. Otherwise the buy is refused cleanly as "insufficient balance".
- Wallet split 50/50: `gmgn.live_wallet_share_pct 50`, `strat_b.live_wallet_share_pct 50`.
- The hybrid profile's $5 scanner trades stay PAPER even when `gmgn.mode` is LIVE: a $5 GMGN round trip costs ~1% x2
  GMGN fee + 2 x 0.0012 SOL priority/tip + ~0.002 SOL token-account rent, about $0.40 or ~8-9% of $5 before slippage,
  so they are not economic. App: copies show "LIVE · copying 9s4ji", the A page shows the copy status line and the
  PAPER small trades.

## 94. Copy "every other buy" counts per coin, not globally

Owner 2026-11-19 5:40 PM CT: "When I said for it to only copy his every other trade I meant in the same coin".
`copy.every_n 2` now uses a per-mint counter in the `copy_watch` state (`mint_buys`, bounded to 500 coins): for each
coin A copies his 1st, 3rd, 5th ... buy of that coin, so every new coin's first buy is always copied. Counters start
at 0 for coins he buys from now on (no 9s4ji buys had been seen since the 5:19 PM CT baseline). Everything else in
DECISION 93 is unchanged.

## 95. Copy trades get their own notifications ("🔁 Copied buy · A")

Owner 2026-11-19 5:46 PM CT: "make sure the app gives a different notification like copied buy".

- New push kinds from copytrade.py (and GmgnTrader._paper_close for paper copy rows): `gmgn_copy_buy`,
  `gmgn_copy_sell`, `gmgn_copy_pending`, `gmgn_copy_skip`. Text is two lines, title then body, used for both the phone
  and Telegram (notif_label keeps the first line as the headline):
  - `🔁 Copied buy · A` / `Copied 9s4ji: bought $20 of SYMBOL (his buy #N in this coin) · delay Xs` (+ `now $40 in it`
    on adds, `borrowed from B's unused share`, `paper` on paper rows). LIVE sends a quiet `🔁 Copying buy · A` when the
    swap goes out; the confirmed fill replaces it (same tag).
  - `🔁 Copied sell · A` / `Copied 9s4ji: sold X% of SYMBOL · P&L $Y` (partial LIVE sells show `est. P&L` from the
    mark; the final close shows the on-chain P&L). A full LIVE sell first shows a quiet `🔁 Copying sell · A`.
  - `🔁 Copy stop · A` when the −50% backstop closes a copy.
  - `🔁 Copy skipped · A` / `9s4ji bought SYMBOL · not copied: <reason>` for refusals (sell check, insufficient balance,
    caps, per-coin cap on adds). At most one per coin (meta `copy_skip_pushed`), silent on the phone, Telegram
    `disable_notification`. Every refusal is still logged as a refused row.
- Phone: new push category `copy` ("Copied trades", on by default, also for phones subscribed before it existed) and
  tag `copy-<mint>` (`copyskip-<mint>` for skips), so copies never collapse into normal `trade-<mint>` A buy alerts or
  B's `b-<mint>`. Copy buys / sells are sent urgent; skips are not. sw.js honours `silent`.
- App feed / activity: copy rows read `🔁 Copied buy · X`, `🔁 Copied sell · X`, `🔁 Copy stop · X`,
  `🔁 Copy skipped · X`, with the `LIVE · copying 9s4ji` / `PAPER · copying 9s4ji` badge. App shell desk-shell-v41.
- Telegram `copy test` (owner chat only) sends a sample `🔁 Copied buy · TEST` push; nothing is bought.

## 96. Hybrid small scanner trades run LIVE when A is LIVE

Owner 2026-11-19 6:33 PM CT: "Also on a i didn't want the small trades to be paper". Replaces the DECISION 93 rule
that forced hybrid scanner trades to PAPER.

- `gmgn.profile hybrid` scanner buys now follow `gmgn.mode`: LIVE when A is LIVE. They are still a fixed
  `gmgn.small_trade_usd` ($5), at most `gmgn.small_max_open` (2) LIVE small positions (`a_kind='small'`), under A's
  normal scanner / auditor / analyst / approval / dip rules plus the Jupiter can-it-sell check, A's per-trade cap,
  night tickets and `gmgn.max_open`. They go through `live_buy` with A's normal exits: GMGN server-side stop
  (−50%, grace −50% for 5 min), desk take-profit trail armed at +20%, 20% trail, never below +5% net after fees, surge
  and timeout as for any A LIVE row.
- Full copy priority ("until this guy buys then it goes into full copy"): while any copy position is open, NEW small
  buys are paused (logged `small buy paused`, no row, no push); open small trades keep their own exits.
- Money: small buys use only A's own free share (`gmgn.live_wallet_share_pct` 50%), never B's. Before approval, dip
  watch or any GMGN request the desk reads the wallet from the public RPC and the SOL price from the cache or
  DexScreener; if A's own share can't cover $5 + 1% fee + priority/tip + token-account rent the buy is refused cleanly
  with no GMGN call. Only copy buys may borrow B's unused share (DECISION 93).
- Minimums: `gmgn.min_trade_usd` is $1; GMGN has already filled A LIVE buys of $3.44, $3.50 and $5.07 (#10, #14, #92),
  so $5 (~0.068 SOL) clears it. Fees: the chain entry price includes the buy's 1% fee, priority/tip and rent, and
  the trail / surge net floor subtracts the 1% sell fee and the sell priority/tip, so a $5 trail exit needs about
  +7.6% over the fee-inclusive entry and lands at >= +5% net (tested). The −50% stop can still sell at a loss.
- App / pushes: LIVE small rows show `LIVE · small`, count in A's real P&L (since the 5:44 PM CT reset), and their
  Telegram / phone pushes read "Strat A bought X $5.00 · small" (tag `trade-<mint>`), separate from the
  `🔁 Copied buy · A` copy pushes. The copy status line says whether small trades are LIVE and paused. App shell
  desk-shell-v42. B, FOMO and the 50/50 split are unchanged.

## DECISION 97 — LP-lock check off 30 min for A's $5 trades; B research keeps its own LP guard (6:42 PM CT, 2026-11-19)
Owner: "Its 5 dollar trades so turn that liquidity check off for 30 mins and let's see."
- The auditor now records the numeric `lpLockedPct` on every audit result (still fails "no data: liquidity" if
  RugCheck has no lock figure, so a missing value never passes).
- B research enforces its own `strat_b.rs_min_lp_locked_pct` (default 99) in `static_check`: a missing or <99% lock is
  skipped with `lp unlocked (<99%): …`. So `auditor.min_lp_locked_pct` 0 only loosens A; B is unaffected (tested).
- A's LIVE $5 small trades still run every other auditor layer and the Jupiter can-it-sell check. Each logs
  `small LP …` and its quote carries `LP X% locked (UNLOCKED)` when the lock is below 99%.
- `auditor.min_lp_locked_pct` set 99 → 0 on the droplet (hot-loaded, no restart); revert to 99 after 30 minutes.

## 98. Strategy B PAPER break-even exit + new-floor buy-back loop (owner 2026-11-27 5:16, 5:18, 5:19 PM CT)

Owner: "if the coin drops to where I bought it or 5 percent below it sells but if the coin is still very volatile and
moving it buys back in after it falls lower than my origional buy in to get a better position and that repeats";
5:19 PM CT: "But it let's it hit the new floor before buying in." Built PAPER only while all buying is off.

- New module `strat_b_loop.py`, wired into StratB (exit_check, tick, _buy, _sell). Applies to `mode='PAPER'` rows only;
  LIVE rows are never touched and there is no live switch. No GMGN call (rate gate untouched), no keys; prices come from
  the DexScreener call B already makes each tick (watched mints are added to the same batched call).
- Exit: once up +`strat_b.loop_lock_pct` (3%) over the paper fill, sell back at the fill ("break-even"); always sell at
  -`strat_b.loop_stop_pct` (5%) ("break-even stop -5%"). The profile's own exits still apply; first one wins.
  On B's research paper fills a break-even sale nets about -8% of the ticket and the -5% stop about -13%.
- Buy-back after an exit at or under the fill: post-sell low >= `loop_dip_pct` (12%) under the last entry, no lower low
  for `loop_floor_hold_s` (120s) (a lower low restarts the clock), bounce `loop_floor_bounce_pct` (+5%) but no more than
  `loop_floor_chase_pct` (+8%) off the low, price `loop_better_pct` (5%) under the last entry, and still active:
  `loop_active_window_s` (300s) range >= `loop_min_range_pct` (10%), m5 txns >= `loop_min_tx_m5` (30), m5 volume
  >= `loop_min_vol_m5_usd` ($1,000), buys >= `loop_min_buy_ratio` (0.40) of m5 txns. A buy-back is a new PAPER row
  (`reason='re-entry'`), never bigger than the first leg, through B's paper can_buy; the same exits apply to it.
- Guardrails: `loop_max_reentries` (3) per coin; abandon at -`loop_hard_floor_pct` (40%) from the FIRST entry,
  liquidity down `loop_max_liq_drop_pct` (50%), activity dead for `loop_dead_s` (180s), `loop_watch_min` (60) min without
  a floor, or B not enabled on PAPER. Chains are kept in table `strat_b_loop`.
- Pushes (Telegram + phone, already labelled): "Strat B sold at break-even · PAPER", "Strat B sold at -5% (break-even
  stop) · PAPER", "Strat B bought back in · PAPER", "Strat B stopped buying back X · PAPER".
- `strat_b.loop_enabled` defaults False in code; set True on the droplet (paper only). B itself stays off / LIVE mode, so
  nothing runs until B runs on PAPER. Replay: `scripts/loop_replay.py` over GeckoTerminal 1-minute candles.
- 2026-11-29 4:02 PM CT (owner "Yes"): `strat_b.loop_stop_pct` 5 -> 15 and new `strat_b.loop_stop_grace_s` (120s): the
  loop's break-even exits do not fire in the first 120s after a paper buy. The profile's own exits checked first still
  fire in the grace window (research -50% stop, liquidity pulled < 20% of entry, time stops). Code defaults now 15 / 120.
  Replay fix: a leg closed on a non-loop exit was also marked again at end of data (double count); earlier replay
  totals were wrong.

## 99. Strategy A LIVE break-even exit + new-floor buy-back loop, $20 A tickets (owner 2026-11-29 4:03 PM CT t558u, re-confirmed 4:14 PM CT t564u)

Owner: "Put that on a thats what I meant" -> "Run A live with real money with the loop"; re-confirmed after the corrected
replay (loop -$28.34 vs B's normal rules -$20.55 over 17 coins): "Yes a live with real money".
- New module `a_loop.py` (table `a_loop`), owned by GmgnTrader as `aloop` (never `loop`: that is the watcher coroutine).
  Applies to A's own LIVE scanner rows only (no copy / group / small rows, never an adopted manual buy, so DEXDATA
  is never touched). Reuses strat_b_loop's pure `activity`/`evaluate` rules through a key adapter (gmgn.loop_*).
- Exit, checked in `trail_once` on the fast pool price and sold through `desk_sell` -> `safe_sell` (no 2nd sell, never with
  0 held, nothing while the GMGN gate is closed): -`gmgn.loop_hard_floor_pct` (40%) always; after
  `gmgn.loop_stop_grace_s` (120s) from the fill, -`gmgn.loop_stop_pct` (15%) or back to the on-chain entry after
  +`gmgn.loop_lock_pct` (3%). A's own exits (server stop -50%, desk trail, liquidity pulled) are unchanged.
- Buy-back after any A exit at or under the entry: B's new-floor rules with gmgn.loop_* values, through A's real buy path
  (`on_pass(loop=...)` -> `_on_pass` -> `live_buy`): A's 50% share, 0.005 SOL reserve, every cap check, the GMGN gate,
  the B-holds-it guard. Skips the one-buy-per-night / approval / dip steps (the loop refuses itself over
  `gmgn.approve_above_mc_usd`). Never above the first leg. Max `gmgn.loop_max_reentries` (3); abandon on hard floor,
  liquidity -50%, activity dead, 60 min watch, failed/unknown buy, 3 refusals, or A not LIVE on its scanner profile.
  Watching uses one batched DexScreener call per `gmgn.loop_poll_s` (10s), heartbeat `gmgn_loop`.
- `gmgn.a_trade_usd` (0 = old cap ladder): A's scanner ticket top, set 20 (owner 2026-11-25: A buys B's amounts).
  Caps unchanged (gmgn.cap_trade_usd 50). Both new keys are PROTECTED.
- Pushes: "Strat A sold at break-even" / "Strat A sold at -15% (loop stop)" / "Strat A sold at the -40% loop floor",
  "Strat A bought back in", "Strat A stopped buying back X", all marked live.
- The old DECISION 46 re-entry (off) never arms on a coin the loop is watching. Tests: tests/test_a_loop.py.

## 100. Strat B2.0: separate 4H swing strategy on BTC / ETH / SOL, PAPER only; Strategy B snapshot + restore (owner 2026-11-29 4:09 PM CT t560u, changed 4:14 PM CT)

Owner 4:09 PM CT: "Save b origional and create this in strat bs place" (attached 4H swing spec). 4:14 PM CT change of
plan: do NOT replace Strategy B; build it as a separate strategy "Strat B2.0", own module, own settings, own wallet-share
accounting, PAPER, own phone tab "B2.0", alerts headed "Strat B2.0". Strategy B is left exactly as it was (PAPER,
enabled, research profile, loop -15% stop / 120s grace); nothing in strat_b*.py or strat_b.* settings was changed.

- **B snapshot**: `data/strat_b_original_20261129_1611/` = every strat_b.* setting (`strat_b_settings.json`), copies of
  strat_b*.py, config.py, main.py, publisher.py, live_api.py, tests/test_strat_b*.py, web/app.js + index.html
  (`code/`, `SHA256SUMS`), and a full `desk_backup.db`. Restore: `scripts/restore_strat_b_original.py` (dry run),
  `--apply` (settings, force=True, desk.db backup first), `--restart`, `--files` (copy the saved strat_b*.py back).
- **Code**: `b2_rules.py` (pure rules + FOMC/CPI/jobs calendar 2024-12..2027-12, shared with the backtest),
  `strat_b2.py` (StratB2 loop, job + heartbeat `strat_b2`, tables `strat_b2_orders` / `strat_b2_evals`, scorecard ->
  `strat_b2.json`), `scripts/b2_backtest.py`, `tests/test_strat_b2.py`. Hooks: main.py (job), publisher.py + live_api.py
  (`strat_b2.json`), notif_label.py ("Strat B2.0" label), webpush.py (B2.0 pushes use the Strategy B category, open
  `#/stratb2`), web/ (B2.0 tab, sw cache v43), config.py (`strat_b2.*`, chat prefix "b2 ...", no bare-name aliases).
- **Rules** (on each closed 4H candle, ~60s after close, UTC 00/04/08/12/16/20): long when close > EMA200 and EMA50 >
  EMA200, a low touched the 21 EMA in the last 3 candles and the close is back above it, RSI(14) crosses up through 42,
  volume >= 1.2x the prior-20 average, OKX perp funding <= +0.05%/8h (unknown = no trade), sentiment not BEARISH.
  REGIME PAUSE (no entries) within ±2h of FOMC 2:00 PM ET / CPI 8:30 AM ET / jobs report 8:30 AM ET, on a major/critical
  Solana or Coinbase status incident, or while the breaker is tripped. Short mirror = ALLOW_SHORT, information only.
  Stop entry - 1.5x ATR(14); TP1 at 2R sells 50% and moves the stop to break-even; TP2 = rest on a 4H close < EMA21.
  Stops / TP1 checked every 60s against the Binance ticker. Breaker: paper equity down >= 4.5% from its 24h peak ->
  no new entries for 24h (open positions keep their stops).
- **Sizing / wallet share**: size = equity x 1.5% / stop%, capped at min(strat_b2.max_trade_usd 50, gmgn.cap_trade_usd,
  strat_b.trade_usd) and at B2.0's reference share (strat_b2.share_pct 50% of wallet USD after gmgn.sol_reserve, read
  from A's cached wallet snapshot; reserves nothing, A/B split unchanged). Paper equity = that reference at the first
  evaluation (meta strat_b2.base_usd) + paper P&L. Fees+slippage 0.1%/side (Jupiter-route assumption).
- **Data**: data-api.binance.vision (spot klines + ticker; api.binance.com, Binance futures and Bybit return 451/403 from
  the droplet), OKX public funding, alternative.me Fear & Greed (<=25 BEARISH, >=60 BULLISH), statuspage JSON.
  No X sentiment, no news feed. Solana tokens if ever live: SOL, cbBTC `cbbtcf3aa214zXHbiAZQwf4122FBYbraNdFqgw4iMij`,
  Wormhole WETH `7vfCXTUXx5WJV5JADk17DUJ4ksgau7utNKj4b963voxs` (Jupiter 0.7 SOL round trip -0.02% / -0.04%).
- **Safety**: no order code (never signs, never calls GMGN, no FOMO). strat_b2.mode LIVE is refused (signals logged,
  nothing opens). strat_b2.mode / max_trade_usd (hi 50) / share_pct are PROTECTED.
- **Backtest** (2024-11-29..2026-11-29, $100 reference, $50 cap, 0.1%/side): 15 trades, 2 wins (13.3%), -7.62%, max DD
  12.57%, 0 breaker trips, 11 of 16 signals cap-bound. Uncapped -4.08% / DD 14.05%; at 1%/side fees -19.48%.

## 101. Strat B = 15m breakout on BTC / ETH (SOL logged), LIVE with B's half of the wallet (owner 2026-11-29 4:20 PM CT t566u, LIVE 4:34 PM CT t574u)

Owner: "Build that in place of strategy b" (the 15-minute breakout plan with the changes accepted in t565u), then
"Fuck it run b live right of the start with half the wallet." t574u supersedes t570u (paper full access) and t571u
(A full wallet): the wallet split stays 50/50 (gmgn.live_wallet_share_pct 50, strat_b.live_wallet_share_pct 50,
0.005 SOL reserve); it was never changed. If B goes back to PAPER, A's share stays 50% until the owner says otherwise.
- Saved first: data/strat_b_original_20261129_1611/ (B2.0 worker's snapshot) and data/strat_b_pre_breakout_20261129_1624/
  (settings JSON with every strat_b.* key incl. loop_*, strat_b*.py + shared files, full desk.db backup). Restore:
  `data/strat_b_original_20261129_1611/restore.sh` (= scripts/restore_strat_b.py) writes every saved strat_b.* setting
  back (profile research, loop on, mode PAPER) and then `systemctl restart desk`. No code files are touched by default.
  DB backup before going LIVE: data/desk_backup_pre_bo_live_20261129_1649.db.
- New modules: bo_rules.py (pure rules), strat_b_bo.py (runtime, heartbeat strat_b_bo, log logs/strat_b_bo.log, tables
  strat_b_bo_pos / strat_b_bo_evals), scripts/bo_backtest.py, tests/test_strat_b_bo.py. Gated on
  strat_b.profile == 'breakout': strat_b.py then takes no meme coins (offer / watch off) and never manages breakout rows;
  BLive.once never runs meme exits, early-stop promotion or meme settle on them (BLive.sell / check_closed are reused).
  strat_b_loop.py is untouched; strat_b.loop_enabled set False (A's loop uses gmgn.loop_* only).
- Rules: 1H close > 1H EMA50; 15m close above the prior 4h high on >= 1.5x 20-bar volume with RSI 55-72; entry only
  after a retest of the level holds (4 bars); 13:00-17:00 UTC; stop 1.75x ATR(14) (1.5-2 allowed); TP1 1.5R sells 50%
  and moves the stop to break-even; rest TP2 3R or a 15m close under the 21 EMA; 6h time stop; TP1 move must be >= 3.5x
  the round-trip cost; max 3 trades a UTC day; stop for the day after 2 losses in a row; -3% day halts 24h; FOMC / CPI /
  NFP +-30 min (b2_rules calendar); funding > 0.06%/8h; news / exploit veto (Solana + Coinbase status pages, DeFiLlama
  hacks 48h, Cointelegraph + Decrypt headlines 6h). Every feed fails closed. Shorts are logged as information only.
- Data: Binance public klines/ticker (data-api.binance.vision), Coinbase fallback. Funding: Binance / Bybit refuse the
  droplet (451 / 403), so OKX public funding is what answers. Costs: Jupiter lite-api round-trip quote + GMGN fee x2 +
  priority/tip x2 + token-account rent.
- Base asset: B's share stays in SOL. LIVE buys cbBTC (cbbtcf3aa214zXHbiAZQwf4122FBYbraNdFqgw4iMij) and Wormhole WETH
  (7vfCXTUXx5WJV5JADk17DUJ4ksgau7utNKj4b963voxs) with SOL via GMGN; long SOL needs no trade. Chain P&L is in SOL terms.
- LIVE path: A's signed GMGN client; check_caps(strategy='B') (50% share, reserve, gmgn.cap_trade_usd 50, B's slots);
  size = 1% of B's real share / stop distance, capped at strat_b.trade_usd 50 and gmgn.cap_trade_usd 50 and what the
  share pays after fee + rent; GMGN server-side loss_stop at the ATR stop on every buy (repair stop or market sell if
  missing); TP1 = GMGN sell input_amount_bps 5000; break-even / TP2 / EMA / time stop = BLive.sell; GMGN rate gate on
  every call. Caps not raised. strat_b.mode PAPER -> LIVE (force, owner-chat t574u).
- Backtest (12 months 15m, long only): low-cost (Jupiter) paper sizing 159 trades, 36.5% wins, -25.7%, max DD 26.6%.
  With GMGN's 1% fee each way the 3.5x cost rule blocks every setup (0 trades in 12 months), so LIVE B is expected to
  sit out almost always.

## 102. Strat B back to PAPER; breakout retuned from backtests to 1H bars, 4H trend, trailing exit (owner 2026-11-29 5:34 PM CT t576u)
- Owner: "Switch b to paper and run backtests and make changes till you see a diffrence." strat_b.mode LIVE -> PAPER
  (force, owner-chat t576u, change_log 221, backup data/desk_backup_pre_b_paper_20261129_1735.db). Paper sizes against the
  full paper bankroll with no wallet-share / $50 caps (t570u); LIVE keeps its caps. LIVE refuses entries while
  bo_exit=trail (the trailing exit has no GMGN path yet).
- Research (Binance 15m klines 2024-09..2026-11, long only, $1,000 paper, no leverage across pairs): train = first ~8
  months of the last year, out-of-sample test = last ~4 months, plus the prior year (never used to pick) and a 60-day
  walk-forward. Single changes on the 15m rules (4H EMA200 / 1D regime, 2-3x volume, ATR percentile, 1.5-3 ATR stops,
  TP structures, retest on / off, 8-24h ranges, sessions, BTC filter for alts, time stops, trailing after TP1, fewer
  pairs) only cut trade count; none was positive in train, test and prior year. What changed the result: 1H execution
  bars + the trend from 4H candles + no fixed targets / time stop, a 3x ATR trailing stop from entry.
- Result (Jupiter-level costs 0.05%/side + $0.04): baseline train -9.8% / test -12.9% / prior year -14.4%; variant
  +3.1% / +22.5% / +11.9% (pf 1.10 / 2.58 / 1.20, max DD 10.0 / 5.7 / 12.8%). 864-setting neighbourhood: 100% positive
  in test, 73% in the prior year, 12% in train. Walk-forward re-picking from that grid every 60 days: +2.4% over 18
  months vs baseline -23.7%. Profits come from a few long trend trades (without the top 3 trades each window is
  negative). GMGN-level costs (1%/side + $0.32): the cost rule blocks every trade; with the rule off the variant loses
  52-70% a year. Funding and news vetoes were not replayed.
- Settings (force, owner-chat t576u): bo_tf 15m->1h, bo_trend_tf 1h->4h, bo_exit targets->trail, bo_trail_atr 3,
  bo_range_bars 16->12 (12h), bo_retest_bars 4->3, bo_atr_mult 1.75->2.0, bo_session 13-17 -> 0-24 UTC. Unchanged:
  vol 1.5x, RSI 55-72, 1% risk, 3 trades/day, 2-loss stop, -3% day halt, cost rule 3.5x, event / funding / news vetoes.
- Code: bo_rules.py (group(), bar_s / trend_s, trailing exit), strat_b_bo.py (1H klines, trail at each bar close, paper
  cash limit, labels), config.py (4 keys), strat_b.py label, web/app.js labels, sw v45, scripts/bo_backtest.py
  (--compare, VARIANT, cash limit), tests (6 new). Restore the 15m rules: set the 9 settings back (snapshot
  data/strat_b_pre_d102_*/strat_b_settings.json) and restart; code stays compatible (defaults = the 15m plan).

## 103. Strat B breakout LIVE with the trailing exit on B's 50% share (owner 2026-11-29 6:04 PM CT t577u "Put it live on b")
- strat_b.mode PAPER -> LIVE (force, owner-chat t577u). Same DECISION 102 rules (1H bars, 4H EMA50 trend, 2x ATR first
  stop, 3x ATR trail from entry, no targets / time stop). Caps unchanged (strat_b.trade_usd 50, gmgn.cap_trade_usd 50),
  B's 50% share after the 0.005 SOL reserve, cost rule 3.5x unchanged. Base stays SOL: cbBTC / WETH bought with SOL,
  SOL setups logged only.
- LIVE trail: the GMGN buy carries a loss_stop at the initial ATR stop (if no server-side stop can be found or created,
  market sell + alert, as before). It is never moved (GMGN 400s on editing a buy's condition_orders); it is the disaster
  backstop. The desk raises the trail at each closed 1H bar (highest close - 3x ATR, never lower) and sells through
  BLive.sell (rate gate, one sell per row, GMGN strategies cancelled after the sell) when the 15s Binance price check is
  at or under it - the backtest's rule (trail set at the close, hit intrabar). Close and P&L from the chain.
- Removed the DECISION 102 guard that refused LIVE entries with bo_exit=trail. Tests: 4 new LIVE mock tests.

## DECISION 103 — Strat A real-money loss kill switch (owner 2026-11-30 11:46 AM CT, t585u; armed under t587u)
- gmgn.a_max_loss_usd (protected, 0 = off; set to 20). a_kill.py, checked every A watcher tick and before every A LIVE buy.
- Counter starts when A is first seen LIVE with the switch armed (meta a_kill_since) and is cleared whenever A is not
  LIVE, so each switch-on starts at $0 (last night's -$20.79 does not count). A restart while LIVE keeps the counter.
- net = realized pnl_usd (chain SOL in/out, fees included) of A's LIVE rows (not copy / group) opened since the start
  + mark-to-market of A's open LIVE rows. At net <= -$20: meta a_kill_tripped, gmgn.mode -> PAPER (force, source
  "a-loss-kill (owner-chat t585u)"), "Strat A stopped: hit the -$20 real-money loss limit" alert. Open LIVE positions
  are not dumped: they keep the GMGN server-side stop + desk loop stop / floor / trail (those run on LIVE rows whatever
  gmgn.mode says). Headroom: an A LIVE ticket is shrunk so open tickets at the -15% loop stop fit under the limit, and
  refused when under gmgn.min_trade_usd. Slippage past the stop can still carry the total a few dollars past -$20.
- Supersedes scripts/a_loss_kill.py (Nov 25 one-shot timer, disabled; it would have failed: "copy.wallet can't be empty").
- Startup line (desk start ... losskill=...), gmgn heartbeat, Telegram status and the Strat A tab show the state.

## DECISION 104 — Stop-loss audit of A's 4 LIVE loop trades (Nov 29-30) + quick-exit options + realistic paper costs
- Audit: every desk sell fired on the first price tick after the trigger (fast pool feed, 1.5s); the GMGN server-side
  stop existed on all 4 but sat at -50% (grace stop; trades closed before the 5-min grace ended). Losses ran past -15%
  because the 120s loop grace only allows the -40% floor (Bian -26% and SHILLR -22% at grace end) and the sells filled
  3-9% under the trigger price (fee + slippage). No buy-backs happened (each chain hit the -40% from-first-entry floor).
- Fix: cancel-exits log line after a loop / desk sell was mislabelled "surge top" (now "exit sell"). No order-logic bug.
- New optional A loop exits (0 = off, A unchanged): gmgn.loop_tp_pct, gmgn.loop_stale_min + gmgn.loop_stale_gain_pct,
  gmgn.loop_max_hold_min. A's PAPER scanner rows now run the same loop exits as LIVE. gmgn.paper_slip_pct (0 = old
  paper math; >0 adds slippage each way + priority fee and tip).

## DECISION 105 — Strategy B retired; Strat A2.0 in its slot (owner 2026-11-30 12:02 PM CT, t587u; app t589u / t590u)
- B (breakout, was LIVE, no open positions) -> strat_b.enabled=false, strat_b.mode=PAPER. Code kept; settings
  snapshot in data/strat_b_retired_20261130/. strat_b.json / strat_b_live.json are no longer published.
- Strat A2.0 (strat_a2.py, a2.* settings, table strat_a2_orders, kind strat_a2, label "Strat A2.0"), PAPER only:
  same scanner passes as A (executor), entries need DexScreener m5 >= -5% and liquidity >= $12k, $50 paper tickets,
  max 4 open; exits -40% floor any time, -15% stop after 120s, trail armed at +20% selling 15% under the peak (never
  under +5%), 15-min max hold, no buy-backs. Paper costs: 2% slippage each way + 1% fee each way + priority fee + tip.
- Backtest (scripts/a2_backtest/, GeckoTerminal 1-min candles for 298 of A's real signals Nov 15-30, 60/40 time split,
  calibrated costs): A as-is held-out 143 trades, 18% wins, -$892; A2.0 held-out 30 trades, 47% wins, +$137,
  avg hold 5.8 min, max drawdown $56. Selection on the in-sample part only. Small sample; paper only.
- App: Strat A2.0 tab replaces Strat B (old B routes open it), Wallet shows Strat A (LIVE) + Strat A2.0 (PAPER) + B2.0
  (PAPER) cards, B split / B cards removed, shell v46, app.js v39. Original Strategy A unchanged, gmgn.mode LIVE (t587u).

## DECISION 106 — Strat A2.0 LIVE, A/A2.0 50/50 split, A's $20 loss limit becomes a daily stop (owner 2026-11-30 12:29 PM CT, t591u)
Owner: "Yeah let's do a2.0 on real money and a on real money if a goes down more that 20 dollars it shuts off for the day and the whole wallet goes to a2.0".
- a2.mode LIVE (force, source owner-chat t591u). A2.0 LIVE buys go through `GmgnTrader.a2_buy` → A's `live_buy` (same lock, check_caps,
  GMGN rate gate, signed swap, settle, chain close / P&L, `safe_sell` one-sell guard). Rows are gmgn_orders `a_kind='a2'`, `no_surge=1`,
  `exits_phase=NULL` (never promoted to A's server trail). Server-side backstop: GMGN loss_stop at -a2.floor_pct (40%). The desk sells
  on `strat_a2.exit_check` (-15% stop after 120 s, -40% floor, trail +20%/15% with +5% floor, 15 min max hold) in `trail_once` via `desk_sell`
  (reasons "a2 stop/floor/trail/max hold"). Size = min(a2.trade_usd $50, gmgn.cap_trade_usd $50, A2.0 budget, pool cap) via pick_size.
  Skips coins over gmgn.approve_above_mc_usd (no approval flow for A2.0). Pushes on A2.0 rows read "Strat A2.0 … · LIVE" (kind strat_a2).
- One coin, one strategy: the executor runs A2.0's handler first when A2.0 is LIVE, then A's on_pass; any ACTIVE gmgn_orders row on a
  mint blocks the other, and A2.0 skips a coin A (or A2.0) already traded that night. A's existing one-buy-per-coin-per-night rule
  skips coins A2.0 traded. So when both want the same coin, A2.0 gets it.
- Budget: new protected `a2.live_wallet_share_pct`=50 (A keeps gmgn.live_wallet_share_pct=50). `budget_lamports` counts every other
  strategy's open cost; avail never exceeds on-chain free SOL (minus 0.005 reserve and in-flight buys), and buys are serialized by the
  trader lock, so the same SOL can't be spent twice. `share_pct`: while meta a_kill_tripped is set, A=0% and A2=100%.
- A's loss limit (gmgn.a_max_loss_usd $20) is daily: on trip A stays gmgn.mode LIVE, every A buy is refused, "Strat A stopped for the day"
  + "Desk wallet handoff" alerts. Open A positions keep their stops (no force-sell). At the 8 AM CT night change (`ctx.night`) the trip is
  archived, the counter restarts at $0, "Strat A resumed LIVE" + "Desk wallet split back to 50/50" alerts. The counter also restarts each
  night without a trip. A2.0 rows never count toward A's limit. A2.0 has NO loss limit (risk accepted by owner instruction).
- App: A2.0 tab shows LIVE real-money P&L (strat_a2.json `live`, from gmgn_orders a2 rows, chain P&L) above the paper history; Wallet tab
  shows the A / A2.0 split, max tickets, A's daily-stop state. A's trades.json real side, strat_feed A and pnl_since.a_live exclude a2 rows.

## DECISION 107 — Strat A relaunch with a falling filter and a $20 first ticket; A2.0 scanner steps (owner 2026-11-30 3:34 PM CT, t593u / t594u)
Owner t593u: "Yeah make that change to a and send it back live until it loses 20" (after ALLIN: bought at m5 -48%, rugged, -$49.50; A's
daily stop tripped at 1:51 PM CT at -$51.35).
- `gmgn.a_max_m5_drop_pct`=5 (protected, 0 = off): A LIVE fresh entries (not loop buy-backs / re-entries) fetch DexScreener m5 with
  A2.0's `strat_a2.m5_of` and skip when `strat_a2.falling` says m5 < -5%. No m5 data = skip (real money, fail closed).
- `gmgn.a_first_trade_usd`=20 (protected, 0 = off): while A has no LIVE buy since the loss counter started (8 AM CT reset or a relaunch),
  A's ticket is capped at $20 (sizing in _on_pass, enforced again in live_buy). After that, headroom sizing as before, up to the $50 cap.
- Relaunch: meta `a_kill_relaunch` = source; the desk's next AKill.check() archives the trip, restarts the counter at $0 from now,
  split back to 50/50, alerts "Strat A resumed LIVE…" + "Desk wallet split back to 50/50…". Daily $20 stop, A2.0 100% handoff and
  8 AM reset unchanged. Heartbeat/startup note shows `m5filter=-5% firstcap=$20 pending|used`.
- t594u ("Update app so I can see scanner steps on 2.0"): strat_a2.json `pipeline` = per coin tonight: Scanner / Auditor / Analyst
  (time, score), A2.0 filters (m5, liquidity, market cap for LIVE, not traded or held), result + reason. A2.0 tab section
  "A2.0 scanner steps tonight". One push per coin per night "Strat A2.0 · <coin> passed the scanner, audit and analyst (score N) ·
  bought|skipped: reason" via stage_pings (kind stage_a2: Telegram follows alerts.stage_pings, phone follows the Pipeline toggle, own tag).
  Fix: labelled "Strat A2.0 …" trade pushes now use the Strat A2.0 category (were landing in Alerts); A2.0 alerts stay in Alerts.

## DECISION 108 — Exit-price speed after YEET (owner 2026-11-30 4:00 PM CT "Yeah try it" t596u; 4:06 PM CT t597u "What is the fastest price checks we can have")
- YEET (A2.0 LIVE, $50): peak +91.5%, trail line ~+63%, sold +20.9% (+$9.69). Trail math correct; the desk had no usable exit
  price for ~60 s+ while the coin fell through the line (21:40-21:41 UTC). Cause: exit getMultipleAccounts shared the 4-slot RPC
  semaphore (unbounded wait) with the scanner's slow getProgramAccounts during 429s, RPC backoff could climb to 60 s, and a
  no-price gap was silent.
- Fixes: net.rpc_exit = own 2-slot RPC lane (fastprice pool reads + token_balance); RPC 429 backoff max 60 s -> 15 s;
  "NO exit price #id for Ns" / "exit price back" log; A2.0 LIVE "a2 px" sample log every 5 s; strat_a2 pipeline query by night.
- Push feed: fastprice.ws_loop subscribes (accountSubscribe, confirmed) to the pool accounts of open LIVE positions on the RPC
  websocket; pushed state is priced locally (no RPC call) while < 3 s old; the exit watcher then ticks every risk.ws_tick_s (0.5 s);
  HTTP polling every risk.fast_poll_s stays the fallback. Pool spec resolution still checks DexScreener / Jupiter.
  Settings (owner-chat t597u): risk.pool_ws false -> true; risk.fast_poll_s 1.5 -> 1.0.
- Exit-rule variants backtested (faster fills above +30%, tiered floors, 50%/33% partial at +50/+75%, combos, trail 20%): none clearly
  beat current out-of-sample without cutting the biggest winner or in-sample; no exit-rule change.
- Undo: risk.pool_ws false; risk.fast_poll_s 1.5; code tar data/code_backup_pre_exit_speed_20261130_1611 (DB: data/desk_backup_pre_exit_speed_20261130_1611.db)/code.tar.

## DECISION 109 — A2.0 tab empty in the app (owner 2026-11-30 4:22 PM CT, t601u "Nothing shows up for 2.0 in the app")
- Cause (two parts): live_api's file-name filter REL_RE was [a-z_] only, so the phone's requests for strat_a2 / strat_b2 were
  silently dropped; and live_api.parts() never built strat_a2.json. Background: the app reads its light files from the droplet live API (DECISION 75) and only falls back to Pages when that fails.
  live_api.parts() never built strat_a2.json (DECISION 105 put A2.0 in strat_a2.json but only the Pages publisher wrote it), so
  the phone never had the file and the tab said "Strat A2.0 hasn't published yet". The Pages copy was complete.
- Fix: live_api serves strat_a2.json; indexes scans/audits/analyses(mint, ts) cut strat_a2 build 1.23 s -> 0.014 s (it now runs
  every 2 s on the live path); app reads a light file once from Pages if the droplet doesn't send it. App v42, shell v49.
- Found while checking: the desk process sat at ~92% CPU with the event loop blocked for 30-50 s stretches (all heartbeats
  frozen; A2.0 #414 price samples stopped). py-spy: 80% of main-thread time in Scanner.runners(), an unindexed scan of the
  60k-row coins table (0.09 s) called once PER COIN in the room (~980 coins) = ~90 s of blocking per scanner poll. This also
  explains exit ticks going missing (YEET, DECISION 108). Fix: runners() once per poll (plus coins that turn runner in that
  poll), index coins(runner, first_seen), and a yield every 20 coins.

## DECISION 110 — Strat A profit display reset; B2.0 off the app (owner 2026-11-30 4:39 PM CT t603u "reset a profit cause it looks terrible lol"; 4:40 PM CT t604u "take b 2.0 off the app for now")
- A: gmgn.pnl_since (DECISION 72 display baseline) moved from 2026-11-20T23:34:13Z to 2026-11-30T22:43:33Z. A's tonight P&L,
  "Since reset" total, wins/losses and the Wallet A card count only closes after it. Nothing deleted; earlier trades stay under
  "Before the reset". strat_feed pnl.A now also carries allTimeUsd / allTimeClosed / allTimeWins / allTimeLosses (the real
  all-time A LIVE figure) and the app prints "real all-time $X" beside the since-reset total. Display only: the 8 AM night, A's
  $20 loss kill (a_kill SINCE), caps and sizing don't read it. A2.0 / B2.0 unchanged.
- B2.0: new strat_b2.app_visible (default true) set false: the B2.0 tab and Wallet card are hidden, #/stratb2 opens the Wallet,
  B2.0 phone pushes are dropped (Telegram and the night report keep it). B2.0 keeps running on PAPER. App v43, shell v50.
- Undo: settings gmgn.pnl_since 2026-11-20T23:34:13Z (or ""), strat_b2.app_visible true.

## DECISION 111 — Strat A to PAPER; Strat A2.0 LIVE with the whole wallet and a tiered ticket (owner 2026-11-30 5:17 PM CT, t609u "Run a on paper and increase 2.0 buy amount to 100 if wallet can support then 75 then 50 then whatever the wallet can support")
- gmgn.mode LIVE -> PAPER (A trades its paper bankroll, never the wallet; its $20 loss kill goes to standby on PAPER and
  clears its counter; copy / group / loop LIVE buys all require gmgn.mode LIVE). A2.0's LIVE path checks a2.mode only.
- Wallet: gmgn.live_wallet_share_pct 50 -> 0, a2.live_wallet_share_pct 50 -> 100, gmgn.sol_reserve 0.005 kept. The 8 AM
  reset and the A-trip handoff read these keys, so they stay 0/100.
- New protected a2.ticket_tiers (default "50", set "100,75,50") and a2.min_trade_usd (default/set $10): pick_a2_size takes
  the first tier A2.0's free SOL covers (share - reserve - in-flight buys, with fees and rent), else the most it covers down
  to $10, else skip; never above executor.max_pool_pct (2%) of pool liquidity. check_caps uses A2.0's top tier as its
  per-trade cap (A keeps gmgn.cap_trade_usd $50, unchanged). a2.trade_usd 50 -> 100 (display / marker rows). a2.max_open 4.
- A2.0 dex-vs-pool skips now log as LIVE rows. App v44 / shell v51: Wallet shows "Strat A2.0 (LIVE) · Strat A is PAPER",
  A2.0 100% card with the tier text; A2.0 tab shows the tiers. Heartbeat strat_a2: tiers=$100/75/50>min$10.
- Risk noted, not changed: A2.0 has no daily loss limit (a $30 daily stop was suggested; owner didn't ask for it).
- Undo: gmgn.mode LIVE, gmgn.live_wallet_share_pct 50, a2.live_wallet_share_pct 50, a2.ticket_tiers 50, a2.trade_usd 50
  (force, owner command) and restart.

## DECISION 112 — Strat A2.0 LIVE ticket back to a flat $50 (owner 2026-11-30 5:39 PM CT, t611u "Go back to 50")
- a2.ticket_tiers "100,75,50" -> "50", a2.trade_usd 100 -> 50 (force, owner-chat t611u). a2.min_trade_usd stays $10: if A2.0's
  free SOL can't cover $50 it buys what it covers down to $10, else skips (before DECISION 111 the $50 fell back to $20 and then
  down to $1 via A's ladder; the $10 floor is the tighter of the two). Nothing else changed: A PAPER, A2.0 LIVE 100% share,
  no A2.0 loss limit, B2.0 paper and hidden.
- Undo: a2.ticket_tiers "100,75,50", a2.trade_usd 100 (force, owner command) and restart.

## DECISION 113 — Strat A2.0 daily real-money loss kill at -$150 (owner 2026-11-30 6:15 PM CT, t614u "2.0 shuts off if we loose 150", t615u "Starting now")
- New protected a2.max_loss_usd (default 0 = off) set to 150 (force, owner-chat t614u/t615u). a2_kill.py: counted = realized
  pnl_usd of A2.0 LIVE rows (a_kind='a2') of the current night closed at/after the window start. Tonight the start is the
  explicit meta a2_kill_start (set at deploy, "starting now"; tonight's earlier -$67.71 not counted); from the next night on
  it is the night's own 8 AM CT start. At counted <= -$150: meta a2_kill_tripped, every new A2.0 LIVE buy refused (checked in
  _a2_buy and again in live_buy before the swap) until the 8 AM CT night change, one "Strat A2.0 ALERT shut off for the day"
  push + Telegram (Alerts category). Open positions keep all exits. No wallet handoff, no mode flip.
- Heartbeat strat_a2 shows "a2kill=armed -$150 net=$… closed=N"; strat_a2.json live.lossKill drives the A2.0 tab card and the
  Wallet A2.0 line (app v45, shell v52).
- Undo: a2.max_loss_usd 0 (force, owner command) and restart; meta a2_kill_tripped null clears a trip.

## DECISION 114 — Mute Strat A trade alerts while A is PAPER (owner 2026-11-30 6:20 PM CT, t618u "turn off notifications for a if its on paper")
- New gmgn.notify_when_paper (default false, not protected, source owner-chat t618u). While gmgn.mode is PAPER and this
  flag is false, Strat A sends no Telegram trade/pipeline alerts and no app pushes: buys, sells, skips, copy trades,
  scanner/audit/analyst passes, and other per-trade events. They come back automatically when A goes LIVE, or if the
  flag is set true.
- Unchanged: Strat A2.0, Strat B / B2.0 Telegram alerts, Desk system alerts, and A's daily-kill / resume / relaunch
  alerts (those still go out even if they fire while A is PAPER).
- Gate is in Telegram.push and webpush.mirror (covers stage pings that go straight to the phone when Telegram stage
  pings are off). Trading is unchanged.
- Undo: set gmgn.notify_when_paper true (no force). The flag hot-loads, so a restart is not required.

## DECISION 115 — Strat A2.0 rug filters (owner 2026-11-30 6:22 PM CT, t617u "Any ideas to filter rugs" / t618u "Yeah add it to 2.0 and backtest it and see how it does keep 2.0 live whike doing that")
- Backtest (data/a2_rugfilter_backtest.json; box /workspace/rugbt): 483 desk scanner+audit+analyst passes Nov 15-30, 173 A2.0-eligible
  (m5 >= -5%, liq >= $12k, mc <= $300k; the desk's own A2.0 decision where one exists), GeckoTerminal 1-min candles, A2.0 exits,
  calibrated costs, $50 ticket, 60/40 time split (split Nov 23 11:42 AM CT). Baseline IS +$310.65 (103) / OOS +$213.02 (70).
  Signals come from the Auditor's own record at signal time (RugCheck + RPC); no GMGN calls (no GMGN token-security endpoint wired;
  GMGN's current data would be look-ahead).
- Already enforced on every coin by the Auditor (0 of 173 would change): LP locked >= 99% (L5), mint and freeze authority revoked
  (L1/L2), top 10 < 30% (L4), dev wallet under auditor.max_dev_pct (L3), bundles <= 20% (L7), analyst score >= 40.
- Results (net change from blocking, IS | OOS): top10 <= 25% -152 | -110 (blocks Halo); dev <= 2.5% -68 | +67 (blocks NVIDIA);
  dev = 0 -157 | +76; bundles <= 5% -5 | +80 (blocks PQC; 17 of 173 trades); bundles = 0 +63 | -91 (blocks geeg); score >= 45
  -191 | -75; score >= 55 -306 | -138 (blocks 171 of 173 incl. geeg/Halo/YEET); liq/mc >= 0.30 -186 | -90 (blocks geeg/YEET);
  creator with an earlier coin -2 | -6 (only 3 cases); extra: m5 pump cap +100% -150 | +75 (blocks NVIDIA, m5 +112%).
  Only bundles <= 5% is ~flat in-sample and positive out-of-sample (5-fold by time: +4.8, -6.2, -3.7, +16.0, +52.1).
- Added (source owner-chat t618u, not protected, hot-load): a2.max_bundle_pct = 5 (ON): skip when RugCheck "held by bundles" > 5%.
  a2.max_dev_pct = 0 (OFF) and a2.max_m5_pct = 0 (OFF): built and tested, off because in-sample says no. 0 = off for all three.
  Data comes from the latest audits row for the mint. Missing data never skips (fail open) and logs "rug-nodata" in strat_a2.log.
  Skip reason "rug filter: bundles hold N% > 5%"; A2.0 scanner steps show a "Rug filter: bundles <= 5%" row with the value
  (rows since meta a2_rugfilter_since). A2.0 entry text and step ping list the rug filters. No app version change (steps are generic).
- Unchanged: a2.mode LIVE, $50 ticket, a2.max_loss_usd $150, A PAPER, exits, all other settings.
- Undo: a2.max_bundle_pct 0 (hot); code: data/code_backup_pre_a2_rugfilter_20261130_1833/code.tar (DB data/desk_backup_pre_a2_rugfilter_20261130_1833.db).

## DECISION 116 — A2.0 $75 ticket with automatic step-down to $50 after −$100 (owner t632u, Dec 1 2026 4:21 AM CT)
Owner: "Do 75 and if we loose 100 switch back to 50". `a2.ticket_tiers` 50→75 and `a2.trade_usd` 50→75 (force, owner-chat t632u);
`a2.min_trade_usd` stays $10 (fallback = what free SOL covers). New protected settings `a2.stepdown_loss_usd`=100 and
`a2.stepdown_ticket_usd`=50 (defaults 0 = off / 50). `a2_kill.py` counts A2.0 realized LIVE net (wins offset losses) from its own
start meta `a2_step_start` (deploy time) for the current night, then the normal 8 AM–8 AM CT night. At net ≤ −$100 the ticket is
$50 (`a2_kill.ticket_tiers`) for the rest of the night; resets to $75 at the 8 AM CT night change. One push+Telegram alert
"Strat A2.0 dropped to $50 trades: down $X today". Cap stays at top tier ($75). The $150 kill (D113) is unchanged with its own window.
Shown on the A2.0 tab and heartbeat (`a2step=...`). A stays PAPER, B2.0 paper/hidden, bundle filter on, stop −15%.
Undo: set `a2.stepdown_loss_usd` 0 (off) and/or `a2.ticket_tiers` 50 + `a2.trade_usd` 50 with force, restart.

## DECISION 117 — A2.0 separate GMGN -15% server-side stop placed 120 s after each LIVE buy (owner t637u, Dec 1 2026 4:36 AM CT)
Owner: "Yeah add it". New protected settings `a2.gmgn_stop_pct` (0 = off, set 15) and `a2.gmgn_stop_delay_s` (120), set with
force, source owner-chat t637u. For every open A2.0 LIVE row (`a_kind='a2'`) at `filled_at` (new column, set at settle; older rows
use `ts`) + delay, `GmgnTrader.a2_gstop_once` (kicked in the background from `trail_once`, never blocking an exit check) creates a
separate GMGN `limit_order`/`stop_loss` for 100% of the held raw amount via `stop_strategy_body(..., stop_pct=15)` +
`_create_strategy` (the path A's grace swap uses; GMGN refuses edits to a buy's condition orders, D103, and a second
smart_trade on a held coin, D52). The -40% loss_stop from the buy stays on.
- Trigger basis: GMGN measures from its own market fill, so the USD check_price = market fill x 0.85, where market fill =
  chain entry (SOL paid incl. GMGN fee, priority/tip, rent / tokens) x input lamports / buy_cost_lamports (snowfall: 6.25e-5
  desk basis vs 6.16e-5 pool, -1.4%); a GMGN-reported entry is used as is. `gmgn_orders.gstop_price` stores it.
- Skipped while the price is already at/below the trigger (state `below`, re-checked each tick; the desk stop handles it), when
  0 tokens are held, while the GMGN gate is closed (rate gate: create weight 5, cancels 2, lists 1, all through gmgn.GATE).
- Stored: `gstop_id`, `gstop_state` (set | below | failed | fired | cancelled), `gstop_at`.
- Create fails 3x (15 s apart): log, state `failed`, ONE alert "Desk ALERT: A2.0 GMGN -15% stop failed on <coin>"; the desk
  stop and the -40% backstop still cover it.
- Exits: after a desk sell `_cancel_mint_strategies` cancels the gstop (limit_order) first, then the backstop and any open
  STMix/LimitOrder for the mint. On the chain close of an A2.0 row with a gstop, remaining groups are cancelled too.
  If GMGN's stop sold first: a desk sell that hits InsufficientBalance on such a row returns 'none_held' (no "sell failed"
  alert); the chain close finds the gstop filled in the LimitOrder history -> exit 'server-side stop', P&L from the real
  on-chain fill, `gstop_state='fired'`.
- Restart: each process verifies a stored gstop is still open on GMGN once; gone/cancelled (not filled) -> re-attached.
  Open A2.0 rows older than the delay with no gstop get one.
- App: A2.0 LIVE position rows show "GMGN stop -15% set" / "failed (desk stop covers it)" / "not placed: price already below" /
  "goes on at 120s". App v47, shell v54.
- Unchanged: desk exits (-15% stop armed at 120 s, -40% floor, trail, 15-min max hold), A PAPER, B2.0 paper/hidden, $75 ticket
  with the D116 step-down, $150 kill. Tests: tests/test_a2_gmgnstop.py (10).
Undo: set `a2.gmgn_stop_pct` 0 with force, restart (any live gstop is still cancelled on exit because the id is stored).

## DECISION 118 — Strat A PAPER track = S1 "no-chase 60s"; A PAPER may shadow A2.0 coins (owner t641u, Dec 1 2026 5:30 AM CT)
Owner: "Yeah thats fine" (to: put S1 from the Strat A research, strat_a_next.json, on A's PAPER track, shadowing coins A2.0
holds). New module `strat_a_s1.py`, own table `strat_a_s1_orders`, job/heartbeat `strat_a_s1`. PAPER ONLY: the module has
no order code (no GMGN trade/strategy calls, no signing, no FOMO), every buy passes `_paper_guard` (refuses unless
`gmgn.mode`=PAPER), and `active()` = `a.s1_enabled` and `gmgn.mode`=PAPER.
- Entry: desk Scanner/Auditor/Analyst passes (any m5), liquidity ≥ $12k, market cap ≤ $300k, RugCheck bundles ≤ 5% (Auditor
  json; missing = fail open + log). Row `waiting`; 60 s later (`a.s1_delay_s`) the DexScreener price must be ≤ the pass price
  (`a.s1_max_up_pct` 0) or the row is skipped "no-chase: price up X% at +60s". One row per coin per night, no buy-backs.
  After a restart, waiting rows are checked on time / late ≤ 120 s, else skipped "restart: missed the +60s check".
- Exits (A2.0's, simulated, DexScreener every 5 s): GMGN −40% backstop from the market fill from 0 s, −40% floor, after 120 s the
  desk −15% stop and the GMGN −15% stop (from the fill, at 120 s), trail from +20% at 15% under the peak (floor +5%), 15 min max
  hold. Paper costs = A2.0's: 2% slippage each way, gmgn.fee_pct each way, priority fee + tip each way.
- Size: $75 paper; $50 once tonight's realized S1 paper net ≤ −$100; no new buys at ≤ −$150; the desk's 8 AM CT night resets it.
- Routing: `Executor._a_then` still calls A2.0 first (unchanged), then S1 instead of `GmgnTrader.on_pass` while active;
  `GmgnTrader.on_pass` returns None while active, so A's old scanner/loop/re-entry/dip paper buys stop (code kept).
  A LIVE (`gmgn.mode` LIVE) makes active() false: S1 stops buying and A's LIVE path is exactly as before.
- Shadow rule: S1 never reads gmgn_orders / strat_a2_orders (it may buy a coin A2.0 holds or traded), and nothing in A2.0's or
  A's LIVE path reads strat_a_s1_orders, so S1 can never block A2.0. A2.0 code, settings and LIVE behaviour unchanged ($75,
  D116 step-down, $150 kill, GMGN −15% stop, bundle filter). Side effect: A's old paper rows no longer land in gmgn_orders, so
  they no longer block A2.0 ("already traded tonight").
- Alerts: S1 pushes only when `gmgn.notify_when_paper` is true (false now), and the D114 mute applies too.
- App v48 / shell v55: A's tab says "Strat A · no-chase 60s (paper)", shows the S1 rules/size/today card and "A scanner steps
  tonight" (Scanner, Auditor, Analyst, liquidity, market cap, bundles, no-chase +60s, result + skip reason). trades.json
  paper side carries S1 rows + `paper.s1`; strat_feed A_paper carries S1 buys/sells/skips. `pnl_since.a_paper` (while active)
  counts S1 + gmgn PAPER closes since `gmgn.pnl_since`, set to the deploy time (force, owner-chat t641u); `allTime*` keeps every
  A paper close for the small print ("paper all-time" now, was "real all-time").
- Settings (all new; `a.s1_enabled` protected, set true with force, source owner-chat t641u): a.s1_delay_s 60, max_up_pct 0,
  min_liq_usd 12000, max_mc_usd 300000, max_bundle_pct 5, trade_usd 75, stepdown_loss_usd 100, stepdown_ticket_usd 50,
  max_loss_usd 150, backstop_pct 40, gstop_pct 15, gstop_delay_s 120, stop_pct 15, grace_s 120, floor_pct 40, trail_start_pct 20,
  trail_pct 15, trail_floor_pct 5, max_hold_min 15, slip_pct 2, poll_s 5.
- Tests: tests/test_strat_a_s1.py (10): no-chase timing, filters, PAPER-only guard, old path off / undo, shadow rule vs A2.0 LIVE,
  sizing + daily stop + night reset, exits, muted alerts + app views, executor routing.
Backups: data/desk_backup_pre_a_s1_20261201_052339.db, data/code_backup_pre_a_s1_20261201_052339/code.tar.
Undo: set `a.s1_enabled` false with force and restart (A's old paper path returns; S1 rows stay in their own table);
optionally set `gmgn.pnl_since` back to "2026-11-30T22:43:33Z".

## DECISION 119 — A2.0 desk -15% stop and GMGN gstop both arm at 180s (owner t642s2112, Dec 1 2026 1:48 PM CT)
Owner approved (answer to card t642s2112): move A2.0's stop arming from 120s to 180s on BOTH the desk -15% stop
(`a2.grace_s` 120→180) and the GMGN -15% gstop (`a2.gmgn_stop_delay_s` 120→180). Defaults in config.py match.
Force, source owner-chat t642s2112. `a2.grace_s` is A2.0-only (A uses `gmgn.loop_stop_grace_s`, S1 uses `a.s1_grace_s`
/ `a.s1_gstop_delay_s`, both left at 120). Unchanged: -15%, -40% floor/backstop, trail, 15-min max hold, $75 ticket
with the D116 step-down, $150 kill, A PAPER, B2.0 paper/hidden.
If both come due at 180s and the price is already under the desk -15%, `trail_once` sells first and the gstop is not
left live (skipped / cancelled). If the price is still above -15%, the gstop is placed and can fire later between ticks.
Heartbeat: `gstop=-15%@180s`. Tests: test_a2_gmgnstop (default 180; no fire at 121s; desk-sells-first at 180s),
test_a2_live and test_strat_a2 grace timing.
Undo: set `a2.grace_s` 120 and `a2.gmgn_stop_delay_s` 120 with force, restart.

## DECISION 120 — A2.0 LIVE sells 50% once at +25% vs the desk entry (owner t644s2129, Dec 1 2026 2:34 PM CT)
Owner approved (card t644s2129): when an A2.0 LIVE price first reaches +25% vs the desk (fee-included) entry, the desk
market-sells 50% of the held tokens once (`sell_frac_body` / input_amount_bps 5000, the same GMGN swap path as a full
sell, through the rate gate). The remaining 50% keeps the current exits: +20/-15% trail with the +5% floor, the -15%
desk stop at 180s, the -40% floor/backstop, 15-min max hold. The half-sell is not gated by the 180s stop grace.
New protected settings `a2.partial_tp_pct` (0 = off, set 25) and `a2.partial_tp_frac` (default 0.5), force, source
owner-chat t644s2129.
- One-shot: state sold|failed on the same gmgn_orders row (`partial_tp_state`, `partial_tp_at`, `partial_tp_oid`,
  `partial_tp_price`). Never sets sell_order_id / exiting, so a later desk sell of the rest still works.
- After a successful half-sell, a live gstop is cancelled and re-placed for the remaining raw amount (same USD
  trigger). If the gstop is not live yet, the later place uses the current balance. The buy's -40% condition order
  cannot be edited (D103); GMGN sells min(order, balance), and a later desk sell that hits InsufficientBalance after
  a half-sell or a gstop is treated as already sold (chain close + real fills).
- P&L: the chain close already sums every sell since the buy (`wallet_sells` + `chain.result`), so the one row's
  pnl_usd / fees include both legs. The $150 kill and $100 step-down count that one closed net (the still-open row
  after a half-sell is not counted).
- Push: headline "Strat A2.0 sold half", details underneath. On failure: mark failed, log, do not retry; desk exits
  still cover the full bag. A closed gate is skipped (tried again when it opens), not marked failed.
- Heartbeat `tp=50%@+25%`. App (v49 / shell v56): "Sells" lists the half-take, and open LIVE rows show "sold 50% at +X%".
- Unchanged: A PAPER / S1, B2.0, $75 ticket with the D116 step-down, $150 kill, gstop -15% at 180s.
Tests: tests/test_a2_partial_tp.py (9).
Undo: set `a2.partial_tp_pct` 0 with force, restart.

## DECISION 121 — A2.0 LIVE adaptive bounce-aware stop (owner t649u, Dec 1 2026 5:15 PM CT)
Owner approved (card t649u): "At this point we're already losing money, go ahead and run it live on 2.0 until it loses 100."
A logistic P(bounce) model (static coefficients in `a2_adaptive_model.json`, fitted off-box on all 366 first-touch -15% events from the 506 analyst-pass coins with candles; no training in the droplet loop) is scored on every A2.0 LIVE stop check once the trade is at least 180s old. Features are live-only, no lookahead (path: age, ret, peak, last-minute range/volume, last-60s/120s drop, time since peak, etc.; entry: analyst alive_6h / organic / chase / flush / score, auditor top10 / dev / bundle, scan m5 / h1 / liq / mc / mc-liq / token age).
Policy: if P >= 0.70, widen BOTH the desk stop and the GMGN gstop to -30% for that trade (cancel and re-place a live gstop at -30%, or place it at -30% if it is not on yet). If P < 0.70, keep -15%. Never auto-tighten (a widened row stays at -30% even if later P drops). Never "floor only". If the model errors or the score is unusually slow, fall back to -15%.
Unchanged: the -40% floor/backstop, the +20/-15 trail with the +5% floor, half at +25%, the 15-min max hold, the $75 ticket with the D116 step-down, and the $150 daily kill (do not change the kill).
New protected settings (force, source owner-chat t649u): `a2.adaptive_stop_enabled` (default false, armed true), `a2.adaptive_p_min` (0.70), `a2.adaptive_widen_pct` (30), `a2.adaptive_budget_usd` (100). Meta `a2_adaptive_since` is the deploy timestamp. The budget is the realized net of A2.0 LIVE rows closed at or after that time (wins offset losses). When the cumulative net reaches <= -$100, the desk sets `a2.adaptive_stop_enabled=false` and sends a push/Telegram alert, headline "Desk: smart stop turned off", with the details underneath. Already-widened open trades keep -30%; new trades go back to -15%. The budget does not reset at 8 AM CT (it is "closed after deploy time") and is independent of the $150 daily kill and the $100 step-down.
Per-trade state lives on the `gmgn_orders` row (`adapt_stop_pct`, `adapt_widened_at`, `adapt_entry`, last P). Review snapshots go to `a2_adapt_log` at 30/60/120/180s (once each), at each first -15% touch, and on a widen, including P, the decision, and cheap live extras when available (refreshed pool liquidity, DexScreener m5 buy/sell counts; unique buyers over 1-2 min are not available cheaply and are logged as null; holders/top10 refresh at most about once a minute and back off on RPC 429).
Heartbeat: `adapt=on p>=0.70->-30% used=$0/-$100` (or `adapt=off` after auto-off). App (v50 / shell v57): A2.0 tab shows "smart stop on, $X of $100 used"; a trade that widened is marked "smart stop widened to -30%".
Backup: `/opt/desk/data/code_backup_pre_a2_adaptive_20261201_172755` and `desk_backup_pre_a2_adaptive_20261201_172755.db`.
Tests: tests/test_a2_adaptive.py (threshold, both stops widened, gstop re-place or place-at-30, never tighten, model-error fallback, budget auto-off + one alert, $150 kill unaffected, age/touch logging).
Undo: set `a2.adaptive_stop_enabled` false with force, restart. Already-widened open trades keep their -30% until they close. To roll the code back, restore from `code_backup_pre_a2_adaptive_20261201_172755` and restart.

## DECISION 122 — A2.0 resume tonight at $50 with a further -$50 kill until 8 AM CT (owner t653u, Dec 1 2026 7:49 PM CT)
Owner approved (card t653u): "Gut it to 50 for the night and start it back up if we lose another 50 it shuts down until reset."
A2.0's $150 daily kill had already tripped (about -$158.92 over 8 trades). This resume does not rewrite today's P&L, does not clear a2_kill_tripped, and does not change a2.max_loss_usd.
Tonight's ticket stays $50 because the D116 step-down is already ON until the 8 AM CT reset. a2.trade_usd and a2.ticket_tiers stay $75; after 8 AM CT the existing step-down logic returns the ticket to $75 and will drop it to $50 again only if the new day's net reaches -$100.
New protected setting a2.resume_loss_usd (0 = off, set 50) plus meta a2_kill_resume_since / a2_kill_resume_night (force, source owner-chat t653u). While the resume night is still the current night, new A2.0 buys are allowed even if the $150 daily kill is tripped. The resume counter is the realized net of A2.0 LIVE rows closed at or after the resume timestamp (wins offset losses), not the day's total. At <= -$50, meta a2_kill_resume_tripped; no new buys until 8 AM CT; one push/Telegram, headline "Desk: A2.0 kill hit", with the details underneath. Open positions keep their exits.
At the 8 AM CT night change the resume window expires, the day's $150 trip is already cleared by the existing reset, and the normal $150 daily kill starts fresh from the new night's start. The 8 AM profit reset and the app's tonight figures are unchanged (they still include every close of the night).
Heartbeat: `a2kill=armed -$50 resume net=$+0.00 closed=0 (until 8 AM CT, then -$150)` plus the existing `a2step=ON $50 (... until 8 AM CT)`. App (v51 / shell v58): the A2.0 tab says A2.0 was resumed tonight with a further -$50 stop.
Unchanged: 180s desk and GMGN stops, half-sell at +25%, the adaptive bounce stop and its $100 budget, the -40% floor, trail, max hold, filters, and Strat A PAPER.
Backup: `/opt/desk/data/code_backup_pre_a2_resume_20261201_195313` and `desk_backup_pre_a2_resume_20261201_195313.db`.
Tests: tests/test_a2_resume.py (unblocks without rewriting today's P&L or the $150 trip; wins offset; trips at -$50 with one "Desk: A2.0 kill hit" alert; 8 AM returns the $150 kill and the $75 ticket).
Undo: set `a2.resume_loss_usd` 0 with force (and optionally clear a2_kill_resume_since / a2_kill_resume_night), restart. The $150 daily trip for tonight comes back into force, so A2.0 stays off until 8 AM CT. To roll the code back, restore from `code_backup_pre_a2_resume_20261201_195313` and restart.

## DECISION 123 — A2.0 stays LIVE at $50 tickets with a $50 daily kill (owner t656s2187, Dec 2 2026 5:12 AM CT)
Owner approved (card t656s2187): "Stay live at $50 tickets with a $50 daily kill."
Protected settings (force, source owner-chat t656s2187): `a2.trade_usd` 75 → 50, `a2.ticket_tiers` "75" → "50", `a2.max_loss_usd` 150 → 50. The $50 daily kill is the standing 8 AM-to-8 AM CT limit (same window as before, new amount). The D116 step-down logic is unchanged but now moot (the ticket is already $50; a step-down would also be $50).
The DECISION 122 tonight-only resume window (`a2.resume_loss_usd`) had already tripped ($-72.56 over 4 trades after the 7:55 PM CT resume) and would expire at 8 AM anyway. It is set to 0 so the expired resume setting cannot interfere after the reset. Until 8 AM CT Dec 2, A2.0 stays off (today's kill already hit). After 8 AM it trades fresh at $50 with a fresh $50 daily kill.
Also fixed a notification bug: last night's "Desk: A2.0 kill hit" (kind gmgn_alert) was logged `muted` in telegram.log at 3:34 AM CT Dec 2, and the phone push was skipped with it. Cause: `notif_label.who()` treated any `gmgn_*` kind as Strat A before looking at a "Desk:" headline, so DECISION 114's Strat A PAPER mute dropped a Desk/A2.0 alert (Strat A is PAPER and notify_when_paper is false). Intended policy is that Strat A2.0, B, B2.0, Desk, and kill alerts are never muted. Fix: classify "Desk:" / "Desk ·" headlines as Desk regardless of transport kind, and treat "Desk:" as already labelled so the headline is not rewritten. Owner preference is live push with Telegram backup; this was a bug, not a user setting.
Unchanged: exits, 180s stops, half-sell, adaptive stop and its $100 budget, filters, a2.mode LIVE, 100% share, Strat A PAPER.
Heartbeat after 8 AM CT: `tiers=$50>min$10 a2kill=armed -$50 net=$+0.00 closed=0`. App v52 / shell v59: the A2.0 tab uses the live daily limit (no hardcoded $150).
Backup: `/opt/desk/data/code_backup_pre_a2_50kill_20261202_051513` and `desk_backup_pre_a2_50kill_20261202_051513.db`.
Tests: tests/test_a2_limits50.py (fresh 8 AM $50 ticket + $50 kill, resume off); tests/test_a_paper_mute.py (Desk kill-hit with kind gmgn_alert is not muted).
Undo: set `a2.trade_usd` 75, `a2.ticket_tiers` "75", `a2.max_loss_usd` 150, and (if you want the resume window back) `a2.resume_loss_usd` 50, with force, then restart. To roll the mute fix and app, restore from `code_backup_pre_a2_50kill_20261202_051513` and restart.

## DECISION 124 — A2.0 turned off, no new LIVE buys (owner t659u, Dec 2 2026 9:04 AM CT)
Owner approved (card t659u): "Turn off 2.0."
Used the existing off switch `a2.enabled=false` (force, source owner-chat t659u). `a2.mode` stays LIVE so it can be turned back on later without a mode flip. Not switched to PAPER. New entries are blocked in StratA2.on_signal and in GmgnTrader._a2_buy / live_buy. The exit loop, GMGN gstops, and the -40% backstop keep running for any open A2.0 LIVE rows (none were open at deploy).
Unchanged: Strat A PAPER, B2.0 PAPER, the $50 ticket, $50 daily kill, exits, 180s stops, half-sell, and the adaptive-stop settings (currently auto-off after its $100 budget).
Heartbeat: `off (no new buys) open=0 …`. App (v53 / shell v60): A2.0 tab, home card, and tab badge show OFF. One-shot push/Telegram, headline "Desk: A2.0 turned off", with the details underneath (meta a2_off_announce).
Backup: `/opt/desk/data/code_backup_pre_a2_off_20261202_091045` and `desk_backup_pre_a2_off_20261202_091045.db`.
Tests: tests/test_a2_off.py (enabled=false blocks on_signal and a2_buy, mode stays LIVE, one-shot Desk alert).
Undo: set `a2.enabled` true with force, source as appropriate, and restart (or wait for the hot-load of this non-protected key). Mode is already LIVE.

## DECISION 125 — Strat F surge breakout, LIVE on real money via GMGN (owner t663u, Dec 2 2026 11:30 AM CT; t664u 11:43 AM CT)
Owner approved (card t663u): "Send it live on real money." Warned it is untested on paper. t664u: "Make sure it has notifications and live scanner feed."
Spec = the research backtest (/workspace/stopbt wr_steady.py `mc>=1M | no steady filter | stop30@60s hold120 TP15`, fss_bt.signals + est_bt exits). `strat_f.signal_at` / `clean_bars` were checked bar-for-bar against fss_bt.signals on the 754 cached coins: 61 signals, 0 mismatches.
- Feed: the `surges` table; each surge coin watched 6 h. DexScreener price/mc every minute; GeckoTerminal 1-minute candles (the backtest's own candles) only for coins in the filter window whose price could be breaking out (within 8% of the 15m high and +5% over the 60m low, from DexScreener + earlier candles). The droplet's IP gets frequent Gecko 429s, so calls are spaced 3 s, capped f.gecko_rpm, retried twice on 429, and stop 45 s into the minute. Missed minutes are evaluated on the next fetch (logged; old signals skipped as stale).
- Filters: mc $1M-$100M, est. liq (backtest formula) >= $100K, top10 < 50% if known, bundles <= 15%.
- Entry: up >= 15% from the 60m low, pullback >= 5% from the 15m high, green close above the 15m high on >= 1.5x avg volume, >= 50% of the last 5 bars' volume on up-candles; buy right after the candle closes. 1 h cooldown per coin (survives restarts via strat_f_signals). Stale signals (> f.max_signal_age_s) are skipped.
- Exits: resting GMGN `profit_stop` on the buy, 100% at +15% net (price_scale adjusted for fees, ~+16.5%), desk backup sell if price stays over it f.tp_backup_s; desk stop -30% after 60 s under; GMGN `loss_stop` backstop -40%; max hold 120 min.
- Limits: $50 ticket, 3 open, $50 net daily kill 8 AM-8 AM CT with one-shot "Desk: Strat F kill hit".
- Isolation: gmgn_orders a_kind='f'; own caps (`F`), never counted in A/A2.0 caps, kills, P&L. F refuses a mint any other strategy holds or A2.0 traded tonight (A2.0 priority); F rows never block A2.0. Existing wallet. A2.0 / Strat A / B2.0 settings untouched.
- Settings (protected, force): f.enabled (hot-loads: the off switch), f.mode LIVE, f.trade_usd 50, f.max_loss_usd 50, f.max_open 3, plus the rule knobs.
- Notifications: kind strat_f, headlines "Strat F · X passed the scanner", "Strat F buying/bought X", "Strat F selling/sold X ±%", "Desk: Strat F kill hit", "Strat F online"; live push (trades/alerts, #/strf) + Telegram backup; never muted.
- Logging: strat_f_signals (every signal: bought/paper/skipped + reason + features); strat_f_evals (every evaluated closed bar of near coins: px, mc, liq, rise, pullback, vol x, up share, ok/why; kept 21 days); gmgn_orders.f_info at buy (dex liq, buys/sells m5/h1, mint/freeze/LP when known, fill vs signal price).
- App (first Pages publish is v55 / shell v62; v54 / v61 was on the droplet only): Strat F tab (#/strf) + home card: LIVE status, today's P&L (8 AM CT reset), small all-time, open/closed, signals, and the live scanner feed (every watched coin: state watching / waiting for rise / pullback / breakout / signal / bought / cooldown / skipped + reason, mc, liq, watched time, refreshes with the app's live poll). Heartbeat `strat_f` line.
- Tests: tests/test_strat_f.py (12) + full suite.

## DECISION 126 — Strat F ticket tiers $50 > $20 > wallet down to $10 (owner t667u + t668u, Dec 2 2026 ~11:58 AM CT)
Owner: "Make the buy amounts follow the same rules as the old strategy... like 50 then 20 then whatever the wallet can support."
A2.0's tier code (pick_a2_size, now with a `low` argument) sizes Strat F: `f.ticket_tiers` "50,20" and `f.min_trade_usd` 10 (protected, force, source owner-chat t668u). $50 if F's free wallet SOL covers it with fees, rent and the gmgn.sol_reserve; else $20; else whatever it covers down to $10; below that the buy is skipped and logged. Pool cap (executor.max_pool_pct) still applies. `f.trade_usd` is only the fallback if the tier list is empty. $50 net daily kill unchanged.
Heartbeat `tiers=$50>$20>min$10`; app Strat F tab shows the same. Tests: test_strat_f.py tier tests. Undo: set f.ticket_tiers back to "50" with force.

## DECISION 127 — Strat F backtest V1 exits, entry speed, 4% slippage guard (owner card t670s2269, Dec 2 2026 2:17 PM CT)
Owner answered "Switch Strat F to the new settings and also work on the entry speed".
**1. V1 exits** (protected, force, source owner-chat t670s2269): `f.tp_pct` 15 → **10**, `f.stop_pct` 30 → **40**, `f.backstop_pct` 40 → **60**. Unchanged: `f.stop_confirm_s` 60, `f.rise_pct` 15, `f.max_hold_min` 120, tiers 50>20>min10, $50 daily kill, everything else. Config defaults moved to the same values so a DB restore can't silently go back. GMGN's server-side `loss_stop` accepts -60%: GMGN's swap docs use `price_scale` "60" (and "65") for stop-loss in their own examples, and this desk already ran 136 `loss_stop` orders at 50; so -60 is used as asked (no fallback to -50 needed). The resting `profit_stop` is recomputed for +10% net (~+11.3% on GMGN's price). No Strat F/A2.0 position was open at the restart; positions opened before a restart keep the exits already attached on GMGN.
**2. Entry-lag measurement** (BuffettCoin, 1:29 PM CT, order #458, fill +8.8% over the signal price): candle closed 13:29:00; tick started :08; the swap was sent at :28 and filled ~:31 (20 s from the tick to the swap, 3 s swap to fill). Price on the pool moved from +3% over the signal at :27 to +9% at :31. Causes found: (a) GeckoTerminal answers a cache MISS in 4-7 s, and the endpoint is Cloudflare-cached for 60 s (s-maxage=60; plain calls returned 52-55 s-old candles), plus frequent 429s with 4 s / 8 s backoffs; (b) tick began 8 s after the close; (c) coins fetched in arbitrary order with 3 s gaps; (d) the Telegram push was awaited before the buy; (e) pool read, SOL price and two fresh GMGN balance reads ran one after another.
**What changed:** candle fetch is cache-busted (`_=ms`); tick at minute+3 s (was +8); closest-to-breakout coin first, 1.5 s gaps, 429 retry 2 s / 4 s; push is fire-and-forget; pool read + SOL + wallet run together and the wallet is read once (was twice); **pre-arm**: at minute+47 s the in-progress candle of the (max 3) coins within 4% of their 15m high is fetched and the signal tested on it (volume scaled to a full minute); at minute+0.2 s `fire_early` reads the pool price (RPC) and buys if it is above the 15m high and the candle's open. The closed candle is checked later and `info.confirmed` (strat_f_signals) says whether the backtest rule agreed. Setting `f.prearm` (true) switches it off. Every buy now stores `lagPath` (seconds after the close: tick, detect, act, buy_enter, gate_done, swap_call, swap_ok, filled) in `gmgn_orders.f_info`; the heartbeat shows the last `lag=`. GMGN rate gate: unchanged (swap gap 2 s, any-call gap 0.25 s); the buy uses 3 gated calls (user_info, gas/SOL if stale, swap).
**3. Slippage guard:** `f.max_entry_slip_pct` 4. Right before the swap, the on-chain pool price read by the pre-buy gate is compared with the signal price; above +4% the buy is skipped, logged in strat_f_signals as action `slippage` with the reason "price ran X% above the signal price (limit 4%): skipped", shown in the scanner feed as skipped with that reason, and pushed as "Strat F skipped X". The swap itself also aborts on-chain beyond `f.swap_slippage_pct` 6 (was the global 15). Both protected.
Tests: tests/test_strat_f.py (24). App unchanged (the tab renders tp/stop/backstop, entry text and slippage from the API): no version bump.
Undo: set `f.tp_pct` 15, `f.stop_pct` 30, `f.backstop_pct` 40 (force) and restart; `f.max_entry_slip_pct` 0 turns the guard off; `f.prearm` false disables the at-the-close buy; `f.swap_slippage_pct` 15 restores the old swap tolerance. Code: restore code_backup_pre_f_v1_* and restart.
**4. Wider entry + liquidity-tiered tickets (owner t680u 2:45 PM CT, "increased profit is worth the risk"; protected, source owner-chat t680u):** `f.min_mc_usd` 1,000,000 → **500,000**, `f.min_liq_usd` 100,000 → **50,000** (the est. liquidity floor; the pre-filter uses 70% of it). New protected `f.liq_tiers` "100000:50,75000:30,0:20": ticket $50 when the pool's liquidity (dex_liq, else the signal's estimate) is >= $100k, $30 at $75-100k, $20 below (unknown liquidity = $20); then the wallet still caps it (steps down through f.ticket_tiers 50,20, then what the wallet covers) with the $10 minimum. The buy records `sizeLiq` / `liqTicket` in `gmgn_orders.f_info`. Heartbeat shows `liq>=100k:$50 liq>=75k:$30 else:$20 min$10`. Undo: `f.min_mc_usd` 1000000, `f.min_liq_usd` 100000, `f.liq_tiers` "0:50" (flat $50; or "0:20" for the old 50>20 behaviour use f.ticket_tiers).
**5. Rename (owner t681u): display name "Wide Dip"** for Strat F: app tab + badge + card/headers (app.js?v=56, shell desk-shell-v63), heartbeat text (`Wide Dip on LIVE ...`; the internal heartbeat key stays `strat_f`), and every push prefix: "Wide Dip: bought X", "Wide Dip: sold X", "Wide Dip: skipped X", "Wide Dip: selling X", "Wide Dip · X passed the scanner", "Desk: Wide Dip kill hit". Internal names unchanged: `f.*` settings, `strat_f*` tables, `a_kind='f'`, `#/strf`, `strat_f.json`, kind `strat_f`. notif_label / webpush recognise "Wide Dip" only; a later "Hot Dip" (Strat A's slot) is a different label and shares none of the f.* settings.


## DECISION 128 — Wide Dip / Hot Dip buy-checklist chart on the app (owner t671u, Dec 2 2026 ~2:18 PM CT)
Owner: "Make the app show a chart with the required peramiters to buy and what the current numbers are."
The Wide Dip tab (#/strf) now has a buy-checklist chart on the live scanner list. A desk card at the top shows open slots and the daily loss limit. Each watched coin shows a short pass/fail summary; coins near a buy (breakout, pullback, or a signal) open with the full chart, and any coin can be tapped to expand. Every buy rule is listed with the live threshold (read from f.* settings, never hardcoded), the coin's current number, a pass/fail mark, and a bar of current vs the required mark: market cap band, liquidity, top-10 holders, bundles, rise from the 60m low, pullback from the 15m high, green 1m close above that high, volume x, up-candle volume share, cooldown, open slots, and the daily loss limit. Unknown top-10 / bundles stay allowed (same as the live signal). The existing scanner fields (state, reason, mc, liq, time watched) are unchanged.
The chart is reusable: `dipChecklist(card)` in web/app.js and `buy_checks` / `rules_of` in dip_checks.py. A later Hot Dip tab (Strat A's slot, atr ≥ 5) can call the same component; an ATR row appears only when that threshold (or a current ATR) is present in the feed, so Wide Dip does not show it today.
Backend: each `strat_f.json` feed row gains `checks`, `ready`, and `canBuy`; the scorecard also exports `rules` and `desk`. App v57 / shell v64.
Tests: tests/test_strat_f.py (thresholds follow live settings, including after a change to the $500k / $50k floors; ATR row only when present; existing feed keys kept).
Undo: restore these files from the pre-checklist code backup and restart; or revert the commit.


## DECISION 129 — "Hot Dip" LIVE in Strat A's slot (R2 variant); Strat A paper retired (owner t678u + t681u, Dec 2 2026 2:43 PM CT; restart 3:14:32 PM CT)
Owner: "Put the best new idea live next to f in strat a place" (warned: backtest only, small sample); name "Hot Dip" (t681u).
**Engine:** one shared engine (strat_f.py) now runs two instances: Wide Dip (`f.*`, a_kind 'f', strat_f_* tables, heartbeat key strat_f) and **Hot Dip** (`hd.*`, a_kind **'hd'**, strat_hd_signals / strat_hd_evals, meta hd_feed, heartbeat key hot_dip, kind strat_hd, exits "hd tp / hd stop / hd max hold"). Hot Dip has its own copy of every setting (cloned `hd.*` specs + HD_DEFAULTS); it does not follow Wide Dip's D127 floors.
**Hot Dip live settings (protected; set with force, source owner-chat t678u):** hd.enabled true, hd.mode LIVE. Entry (same as Wide Dip V1): rise >= 15% from the 60m low, pullback >= 5% from the 15m high, green 1m close above the 15m high, volume >= 1.5x, up-volume >= 50%; top10 < 50%, bundles <= 15%, age >= 15m; **mc $300k–$100M, liquidity >= $100k from DexScreener (hd.liq_source dex), NEW ATR gate hd.min_atr_pct 5** (mean (high-low)/close % over the prior 30 1m bars; "too calm" otherwise). Exits: TP +10% net resting on GMGN, stop -40% after 60 s, GMGN backstop -60%, max hold 120m. Entry speed (pre-arm on, tick +3 s), slippage guard 4% (hd.max_entry_slip_pct), swap slippage 6%. Max 3 open, 1h cooldown per coin, own $50 net daily kill ("Desk: Hot Dip kill hit"), tickets $50 > $20 > whatever the wallet covers down to $10 (hd.liq_tiers "0:50", hd.ticket_tiers "50,20", hd.min_trade_usd 10), max 40 tickets/day, gecko 20 rpm.
New Wide Dip settings `f.min_atr_pct` 0 (off) and `f.liq_source` "est" keep Wide Dip unchanged.
**Wallet:** STRATEGIES adds HD (hd.live_wallet_share_pct 100). Budget = min(share budget, real free SOL read fresh under the GMGN trade lock), so Wide Dip + Hot Dip can't overdraw the shared wallet. **One coin, one strategy:** a buy is refused when the mint is already held/open by any strategy (checked under the lock and again before the order row). Both engines share one GeckoTerminal rate gate and dedupe the same pool's candle fetch within a minute (8 s).
**Strat A retired:** new protected `a.retired` true: strat_a_s1 inactive (heartbeat "retired"), GmgnTrader.on_pass returns nothing, executor PAPER dip path off. Code, settings and tables kept. The FOMO manual alert flow is untouched. Strat A paper mute applies only to "Strat A"; "Hot Dip:" pushes are never muted.
**App v58 / shell v65:** the tab in Strat A's slot is **Hot Dip** (#/strhd, badge from strat_hd.json), same page as Wide Dip incl. the D128 buy checklist (dipChecklist + buy_checks/rules_of, with the ATR row "at least 5%" and Hot Dip's floors/slots/kill). Wallet "Strategies" shows a Hot Dip card in Strat A's place. Old links #/strata, #/paper redirect to #/strhd. Publisher writes strat_hd.json; trade labels "Hot Dip · LIVE".
Tests: tests/test_hot_dip.py (14) + updated test_strat_f / test_pnl_since.
Undo: `hd.enabled` false (force) stops new Hot Dip buys at once (open ones keep their GMGN exits); `a.retired` false (force) brings Strat A paper back; restart. Full code undo: restore data/code_backup_pre_hotdip_20261202_151416.tgz (DB backup data/desk_pre_hotdip_20261202_151416.db) and restart, or revert the commit.


## DECISION 130 — Hide A2.0 and B2.0 from the app (owner t698u, Dec 2 2026 4:45 PM CT)
Owner: "You can take 2.0 off the app for now so the app looks cleaner."
App-only: the Strat A2.0 tab, the B2.0 tab (still showing, though it was meant to be hidden earlier; it is PAPER), and their wallet/home cards are hidden from the phone PWA. Trading and settings are unchanged (A2.0 stays off; alerts are unchanged). The tab bar is Wallet, Hot Dip, Wide Dip, Agents, Activity, Account. The tab markup, page renderers (stratA2 / stratB2) and cards (a2Card / b2Card) stay in the files. A `HIDE_V2` flag in web/app.js (true) does the hiding; set it to false and bump the app/shell version to bring the tabs and cards back. Old links #/stra2, #/stratb2, #/a2, and the retired-B aliases (#/live, #/stratb, …) open Wide Dip (#/strf) while the flag is on.
App v59 / shell v66. No desk restart (backend unchanged).
Tests: tests/test_pnl_since.py (version bump + test_hide_v2_tabs_off_the_app).
Undo: set `HIDE_V2` to false in web/app.js, bump the cache versions, commit and push; or revert the commit.

## DECISION 131 — Hot Dip TP +12% / ATR 7%, Wide Dip TP +12% / mc $1M (owner t706s2417 + t708u, Dec 2 2026 ~5:13 PM CT)
Owner approved (card t706s2417): "Only put the Hot Dip changes live" — then (t708u) "Yeah go ahead and make the changes to both."
**Hot Dip** (protected, force, source owner-chat t706s2417): `hd.tp_pct` 10 → **12**, `hd.min_atr_pct` 5 → **7**. Unchanged: Hot Dip mc $300k–$100M, DexScreener liq $100k, stop −40%@60s, backstop −60%, hold 120m, tickets, kill, and everything else. The shared engine reads `hd.*` through the View, so GMGN's resting `profit_stop` on new Hot Dip buys uses +12% net (~+13.5% on GMGN's fill price, fees included). The desk backup TP and the app checklist / "How it trades" text take the same live `hd.tp_pct` and `hd.min_atr_pct` (ATR row "at least 7%").
**Wide Dip** (protected, force, source owner-chat t708u): `f.tp_pct` 10 → **12**, `f.min_mc_usd` 500000 → **1000000**. Unchanged: `f.min_liq_usd` $50k, `f.min_atr_pct` 0 (no ATR gate), stop −40%@60s, backstop −60%, hold 120m, tickets, kill. New Wide Dip buys also attach a GMGN resting take-profit at +12% net (~+13.5% price_scale). The app checklist market-cap band and exits text read the live f.* values.
No positions were open at the restart, so nothing kept an old GMGN take-profit. Config defaults moved with the live values so a DB restore cannot silently go back. App: no web change (thresholds already come from strat_f.json / strat_hd.json).
Tests: tests/test_hot_dip.py and tests/test_strat_f.py pins for the new defaults and the +12% GMGN scale.
Undo: set `hd.tp_pct` 10, `hd.min_atr_pct` 5 (force, then restart); set `f.tp_pct` 10, `f.min_mc_usd` 500000 (force, then restart). Or restore `data/code_backup_pre_d131_20261202_1714.tgz` and `data/desk_backup_pre_d131_20261202_1714.db` and restart.

## DECISION 132 — $100 tickets and $100 daily kills for Hot Dip and Wide Dip (owner t710u, Dec 2 2026 ~5:27 PM CT)
Owner approved (t710u): "Let's do 100 and change the limit too" after the $100 ticket backtest.
**Hot Dip** (protected, force, source owner-chat t710u): `hd.liq_tiers` 0:50 → **0:100**, `hd.ticket_tiers` 50,20 → **100,40**, `hd.trade_usd` 50 → **100**, `hd.max_loss_usd` 50 → **100**. `hd.min_trade_usd` stays $10. Ladder chosen: **$100, then $40, then whatever the wallet covers down to $10** (same step logic as before; $40 is the 40% mid-step the owner suggested, matching the old $50→$20 ratio). The app ticket line for a flat ladder is now `$100>$40>min$10`. The "Desk: Hot Dip kill hit" alert uses the live `hd.max_loss_usd` ($100).
**Wide Dip** (protected, force, source owner-chat t710u): `f.liq_tiers` 100000:50,75000:30,0:20 → **100000:100,75000:60,0:40**, `f.max_loss_usd` 50 → **100**. `f.min_trade_usd` stays $10. `f.ticket_tiers` 50,20 → **100,60,40** and `f.trade_usd` 50 → **100** so a wallet that cannot cover the liquidity ticket steps through the lower bands ($100→$60→$40) instead of the leftover $50/$20 steps, then shrinks to what free SOL covers down to $10. The app shows `liq>=100k:$100 liq>=75k:$60 else:$40 min$10` and Daily loss limit −$100. The "Desk: Wide Dip kill hit" alert uses the live $100 limit.
No web/ change (ticket and kill text already come from strat_f.json / strat_hd.json). Config defaults moved with the live values.
Undo: set `hd.liq_tiers` 0:50, `hd.ticket_tiers` 50,20, `hd.trade_usd` 50, `hd.max_loss_usd` 50 (force, then restart); set `f.liq_tiers` 100000:50,75000:30,0:20, `f.ticket_tiers` 50,20, `f.trade_usd` 50, `f.max_loss_usd` 50 (force, then restart). Or restore `data/code_backup_pre_d132_20261202_1730.tgz` and `data/desk_backup_pre_d132_20261202_1730.db` and restart.

## DECISION 133 — Liquidity-proportional tickets 0.1% of liq_est, max $200 (owner t717s2471, Dec 2 2026 ~6:15 PM CT)
Owner approved (card t717s2471): "Put the liquidity-based sizing live (0.1% of liq, max $200)". Research (T701_NOTES / sf_t716b): size=min($200, 0.1% of s["liq"]) was A/B/C +516 / +412 / +113 vs the $100-tier desk.
**Measure:** the ticket uses **liq_est**, the same fss_bt estimate the t716 backtest put in s["liq"] — scan liquidity scaled by sqrt(mc / mc at the surge), not DexScreener dex_liq at the signal. (Hot Dip's *gate* still uses DexScreener for the $100k floor; only the ticket switches to the estimate. Wide Dip already gated and sizes on the estimate.) buy_info.liqEst is always that estimate; f_buy prefers it over the dex_liq argument.
**Both strategies** (protected, force, source owner-chat t717s2471): new keys `f.liq_pct_size` / `hd.liq_pct_size` **0.1**, `f.max_trade_usd` / `hd.max_trade_usd` **$200**. Ticket = min($200, 0.1% × liq_est), whole cents, then whatever free SOL covers down to `*.min_trade_usd` $10 (skip below $10). This replaces the D132 ladders ($100→$40→wallet for Hot Dip; $100/$60/$40 for Wide Dip). The leftover `*.liq_tiers` / `*.ticket_tiers` stay on the desk but are unused while pct > 0. Daily kills stay **$100** each; no other settings changed.
Examples: $80k liq → $80; $150k → $150; $250k → $200 (cap).
App / heartbeat ticket text: `0.1% of liq, max $200, min $10` (from live settings; no web/ change).
Undo: set `f.liq_pct_size` and `hd.liq_pct_size` to 0 (force, then restart) to restore the D132 band tickets; or restore `data/code_backup_pre_d133_20261202_1816.tgz` and `data/desk_backup_pre_d133_20261202_1816.db` and restart.

## DECISION 134 — Faster fills: buy-path diet + 1m candles from the pool websocket, LIVE (owner t726u, Dec 2 2026 ~7:20 PM CT)
Owner (t726u, after T723/T725 research): "Make the changes and put the new feed live" — no shadow period. Applies to **Wide Dip (f.\*) and Hot Dip (hd.\*)** only. Goal: fills within ~1–2% of the signal price (T725: real fills landed a median +5.5% / p90 +23.8% over the last 1m close, mostly from 8–80 s of Gecko lag before the bar was even seen).
**Fix 1 — buy-path diet** (agents/gmgn_trader.py):
- pool price for the dex-vs-pool gate and the slippage guard: the websocket price when the socket is live (no network), else one getMultipleAccounts on the **cached pool spec** (exit RPC lane), else the old describe-the-pool read. The DexScreener pair is passed in (`f_buy(..., pair=)`).
- wallet balance from the cache when < 30 s old and nothing filled/closed since (`bal_fresh`); the engines refresh it in the background at minute+47 s while LIVE coins are near the window (one GMGN user_info a minute at most).
- **final price guard** right before the signed swap (`_f_final_guard`): pool price vs the signal price, refuse over `*.max_entry_slip_pct` (still **4%**), logged as a slippage skip.
- `f.swap_slippage_pct` / `hd.swap_slippage_pct` **6 → 3** (on-chain abort).
- first fill poll at **1.5 s** (then 5 s), and the "buying" push no longer sits between the swap and the first poll.
- lag-path marks: ws_close, detect, act, buy_enter, pool_read, gate_done, final_guard, swap_call, swap_ok, filled (f_info.lagPath).
**Fix 2 — ws candle builder LIVE** (new wsbars.py, strat_f.StratF.on_ws_close): one shared RPC websocket (public RPC, one connection, ≤24 pools × ≤3 accounts, slotSubscribe for liveness). Each engine hands it its near-window coins every tick; it subscribes to the pool account(s) + quote vault, builds 1m OHLC from pushed pool prices (+ |Δ quote vault| in USD as ws volume), finalizes each minute at +1.2 s and calls both engines. Price gates (rise, pullback, green close above the 15m high, mc, liq, ATR) run on Gecko history + the ws bar.
**Volume (never raw ws volume):** per pool, finished ws bars are paired with Gecko's bars (≥ 90 s old). Calibrated = ≥ 4 pairs whose 80th/20th-percentile ws/Gecko ratio is within 2×; rho = the median. Calibrated pool: the ws bar's volume / rho, **cut by `*.ws_vol_margin_pct` 25%**, must pass vol_x and up-share → buy at ~+1.5 s. If it passes only at +25% (ambiguous) or the pool is uncalibrated: Gecko is asked (fresh, inside the shared rate gate, every 3 s) for that bar until **`*.ws_confirm_s` 10 s** after the close and Gecko's own volume decides; no Gecko bar in time = no ws decision. Chosen because the T725 probe showed ws volume undercounting by a per-pool 0.25–0.94×: a calibrated ratio is fast where it is stable, Gecko confirmation covers the rest, and the margin keeps the fast path conservative.
**Fallback:** the Gecko path runs exactly as before every minute. The ws path stands aside (logged `fallback`) when the socket is down/reconnecting, nothing arrived for > 10 s, the pool has no spec, the pool wasn't subscribed for the whole bar, Gecko's history is > 3 bars behind (or a gap ws didn't cover), or the ws open is > 8% off Gecko's last close. A ws buy sets the cooldown and is confirmed (or not) when Gecko's candle arrives, like the D127 early buys.
**Logging:** `strat_f_ws` / `strat_hd_ws` (ws bar, rho, path, verdict, detect lag, action, then Gecko's verdict for the same bar); heartbeat `ws_bars` (state, pools, subs, pushes, slots, bars, calibrated, fallbacks) and ` ws=… fired= no= fb= confirm=` in the Wide Dip / Hot Dip notes.
**Settings** (protected, force, source owner-chat t726u): `f.ws_detect` / `hd.ws_detect` **live** (off | shadow | live; hot-loaded, no restart needed), `*.ws_confirm_s` 10 (max 10), `*.ws_vol_margin_pct` 25, `*.swap_slippage_pct` 3. `*.max_entry_slip_pct` stays 4, prearm stays on.
Undo: `f.ws_detect off` and `hd.ws_detect off` (force; picked up live) stops the ws path; `*.swap_slippage_pct 6` (force + restart) restores the old swap abort; full undo = restore `data/code_backup_pre_d134_*.tgz` + `data/desk_backup_pre_d134_*.db` and restart.

## DECISION 135 — Young Coin (paper): the delayed graduation play, PAPER ONLY (owner t736u, Dec 2 2026 ~7:25 PM CT)
Owner approved (t736u): "Yeah put it on paper" after T735 (stopbt/T735_NOTES.md): buying a graduate right at scanner detection loses; entering ~5 min after migration (surge already seen, liq ≥ $30k, buy share ≥ 60%, safe flags) was the only variant positive in both halves and ahead of the placebo, at roughly $0–15/day after haircuts, sign unproven.
**New module young_coin.py, no settings, no real-order path.** `PAPER_ONLY = True` is a module constant (not a setting); it imports no trader / GMGN client / signing / secrets code and makes no GMGN call of any kind. Read-only network: Solana RPC reads, GeckoTerminal candles (own gate, ≤1 call / 3 s, DexScreener 5-min buy/sell counts as the fallback), Jupiter's public SOL price. A test fails if the source ever imports order code or reads a setting.
**Signal:** coins whose migration (or first_seen if later) was 5 min ago, pool label pump*, a desk surge already seen, PumpSwap SOL pool read on-chain: liquidity (2 × quote reserve) ≥ $30k, mint and freeze authority revoked on-chain, top10 < 30% / bundles ≤ 10% / dev ≤ 5% when the Scanner/Auditor know them (unknown = pass, `flags_known` logged), and the failed-audit rows are refused; buy-volume share since migration ≥ 60% (up-bar volume, Gecko 1m; flags and candles are prepared 75 s ahead). One try per coin.
**Paper fill:** pool reserves read when the signal fires (signal price) and again 10 s later (LAG_S, the D134 target is 2–15 s); fill = constant-product quote against the later reserves (real impact) + 1% fee + fixed 0.0012 SOL + the backtest slippage allowance; skipped if > 4% above the signal price. Pool mid is also logged at +5/15/30 s per trade (lag_json) to check the lag assumption.
**Two books from one entry:** `tp12` and `tp20` (TP +12% / +20%), $100 each, stop −40% confirmed 60 s, floor −60%, max hold 120 min, max 3 open per book, daily kill −$100 per book (8 AM CT night). Exits are priced against live reserves (2.5 s poll, one batched RPC read). Own tables `ypc_evals` (every candidate + skip reason) and `ypc_orders`; nothing real (gmgn_orders, positions, balance, Strat tables, max-open, kills, profit figures) reads or writes them.
**Notifications:** none per trade. One push + Telegram per book when it reaches 100 paper trades ("Young Coin (paper) tp12 reached 100 trades and PASSED / did NOT pass the pass bar"); notif_label/webpush know the label. Heartbeat/meta `ypc_summary` refreshed every minute.
**Pass bar (read-only):** ≥ 100 trades, win rate ≥ 75%, net > 0, worst 8 AM-CT day > −$100, rugs (floor / ≤ −60%) ≤ 3%. View: `ssh … 'cd /opt/desk && .venv/bin/python young_coin.py stats'` (also `trades`, `json`). No web/ change.
Stop switch (can only turn the paper feed OFF): set meta `ypc_off` to true. Undo: remove the three `young_coin` lines in main.py + the `"young_coin"` job entry (and the notif_label/webpush lines) and restart, or restore `data/code_backup_pre_d135_20261202_1922.tgz` / `data/desk_backup_pre_d135_20261202_1922.db`. The ypc_* tables are harmless to leave.

## DECISION 136 — Cooldown only after a losing exit, for Wide Dip and Hot Dip (owner t741u, Dec 2 2026 ~7:32 PM CT)
Owner approved (t741u): "Go live with the cool down only after a loss." Research (T732/T739): dropping the 1h per-coin cooldown after a take-profit (losses keep the 1h cooldown) was A/B/C +708 / +964 / +341 at D133 sizing, vs the 1h-after-every-signal baseline +516 / +412 / +113; it also stayed ahead at 5–15s fill lag. Not applied as "no cooldown": only the post-TP re-entry is enabled.
**Both strategies** (protected, hot-loaded, force, source owner-chat t741u): new keys `f.cooldown_after_loss_only` / `hd.cooldown_after_loss_only` **on** (default off). When on:
- After a take-profit, or any close with non-negative realized P&L, the coin can be re-bought on the next signal immediately.
- After a losing exit (stop, backstop, max-hold at a loss, or any close with negative realized P&L; if P&L is missing, stop/backstop/floor/rug count as a loss) the existing `*.cooldown_s` **1h** per-coin cooldown starts at that exit. A later profitable close on the same mint clears it.
- Unchanged: max 3 open, $100 daily kills, 0.1% / $200 sizing, TP 12 / stop 40@60s / backstop 60 / 120m hold, entry gates, D134 ws path. The 1h clock is no longer started by a signal itself (so a TP a few minutes after entry can re-fire). One engine does not use the other's exits. The last close is loaded from `gmgn_orders` so the cooldown survives a restart.
Undo: set `f.cooldown_after_loss_only` and `hd.cooldown_after_loss_only` to **off** (force; picked up live, no restart). Full undo = restore `data/code_backup_pre_d136_20261202_1932.tgz` + `data/desk_backup_pre_d136_20261202_1932.db` and restart.

## DECISION 137 — Paper tab in the phone app for Young Coin (paper) (owner t749u, Dec 2 2026 ~7:45 PM CT)
Owner asked (t749u): "can the paper trades have their own tab in the app". The PWA gains a **Paper** tab (`#/paper`) that shows Young Coin (paper) only: both books (tp12 and tp20). Nothing here is mixed into wallet / Wide Dip / Hot Dip profit, max-open, or daily kills.
**Data:** a new light file `ypc.json` from `young_coin.scorecard()` (ypc_orders + ypc_evals, 8 AM CT night for today's net). Served through the existing live bundle (same Bearer = sha256("grok-bot-desk/v1/live:" + APP_TOKEN) auth; token stays on the phone / server, never in web/). Also included in the Pages gist fallback on the next publish. Read-only.
**Tab shows, all labelled PAPER:** a header and the paper-only note; a summary card per book (today's net resetting 8 AM CT, all-time net / trades / win rate / worst day / rugs %, and the pass bar: ≥ 100 trades, WR ≥ 75%, net > 0, worst day > −$100, rugs ≤ 3%); open paper positions; recent paper trades; a skip-reason funnel (collapsed). Badge is PAPER (or OFF if meta `ypc_off` is set). Milestone pushes now open `#/paper`.
App v60, CSS v40, shell v67. No trading settings changed.
Undo: remove the Paper tab and `ypc.json` wiring (web/index.html, web/app.js LIGHT/ALIAS/youngPaper, live_api.parts, publisher.build/young_coin) and restart, or restore `data/code_backup_pre_d137_*`. The ypc_* tables stay.

## DECISION 138 — Quick Flip: LIVE real-money flip of fresh migrations (owner t762s2649 + t763u, Dec 2 2026 ~8:30 PM CT)
Owner command (t762s2649): "Go live with the 9k-50k version, $50 of the wallet, $10 buys"; t763u: name it **Quick Flip**, own bottom-nav tab next to Hot Dip / Wide Dip, a card on the Wallet screen, notifications start with "Quick Flip". Based on T757 ($9k-$50k band, 5-10 min hold). The Young Coin (paper) tab stays as Paper.
**Entry:** every migrated coin (`coins.migrated_at` set) at `max(first_seen, migrated_at + 5 min)` (qf.delay_min); market cap read from DexScreener at that moment must be $9,000-$50,000 (qf.min_mc_usd / qf.max_mc_usd). No other entry filter (no surge, liquidity, buy-share, flag or age filter). A decision more than 120 s late (restart) is recorded as `stale` and not chased. One decision per coin. Out-of-band coins are logged in `strat_qf_signals` (action `passed`), not pushed; in-band refusals (budget, loss stop, gates) push "Quick Flip: passed ...".
**Plumbing:** the Hot Dip / Wide Dip path: new Inst `QF` (a_kind `qf`, settings `qf.*` twins of `f.*`, tables `strat_qf_*`) and `GmgnTrader.f_buy(inst='qf')`, so the GMGN rate gate, held-by-another-strategy refusal, DexScreener-vs-pool gate, final slippage guard, wallet-capped sizing, on-chain fill and exits are the existing ones. `quick_flip.py` only decides when to call it.
**Size / budget:** $10 flat per buy (qf.trade_usd; skipped if the wallet cannot cover $10 plus fees). Max 5 open and $50 open cost at once (qf.max_open, qf.budget_usd, enforced in `check_caps`). **Loss stop:** realized net P&L of Quick Flip rows since the last re-enable at or below -$50 (qf.loss_stop_usd) stops all new buys. It is not a daily reset: it stays until `quick_flip.reenable()` (meta `qf_loss_since`). One push when it trips. Open positions keep their exits.
**Arbitration:** Quick Flip shares the GmgnTrader buy lock with Hot Dip / Wide Dip (one buy at a time), its own slice is capped at $50, and it refuses a buy that would leave less than $200 (qf.dip_reserve_usd) free in the wallet, so the dip engines keep room for a max ticket. The dip engines do not depend on Quick Flip's loss or budget.
**Exit:** resting GMGN take-profit at +15% over the fee-inclusive cost basis (qf.tp_pct; desk market-sell backup after 4 s above +15%), market sell after 10 minutes held (qf.max_hold_min). No desk stop (qf.stop_pct 100 = never). A GMGN loss_stop is attached to the buy at -95% (qf.backstop_pct, the widest the setting allows) as a disaster backstop only.
**Slippage:** buy swap slippage 5% (qf.swap_slippage_pct); the entry guard skips if the pool price is more than 5% above the quote (qf.max_entry_slip_pct); sells use the existing sell slippage.
**Records:** gmgn_orders rows a_kind `qf`; `f_info` keeps quote vs fill (`fillVsQuotePct`, includes fees) at the buy and, at close, exit price vs last quote and SOL in / SOL out. Excluded from Strat A, Hot Dip, Wide Dip and their daily kills (every `NOT IN ('a2','f','hd')` list now also lists 'qf'). `strat_qf.json` (today resets 8 AM CT, all time, open/closed, budget, loss stop, decision funnel) feeds the Quick Flip tab and Wallet cards. Notifications: "Quick Flip: bought / sold / passed ..." (push + Telegram).
App v61, CSS v41, shell v68. Tests: tests/test_quick_flip.py (band, budget, 5-open cap, loss stop + re-enable, 10-minute exit, labels).
Undo: set qf.enabled false (hot-loaded) or restore data/code_backup_pre_d138_*. Open Quick Flip positions keep their exits either way.

## DECISION 139 — Quick Flip rug protection (owner t768s2681, Dec 2 2026 ~9:00 PM CT)
Context: in its first 30 minutes Quick Flip bought 8 coins; 5 of them (Nexchain Ai, Termie, dePad, 巴菲特, TERMINUSCOIN) had their pool's SOL side pulled within minutes. GMGN then had no route to sell them ("little pool hit" / "jupiter has no route"). Nexchain: the desk's pool read hit "empty reserves", fell back to a stale DexScreener price (+125%), fired the backup take-profit, the sell could not route, and the GMGN -95% backstop closed it at -101%. Owner approved (t768s2681): "Pause Quick Flip buys and build the rug-protection fix."
**Paused:** `qf.enabled` false (force, source owner-chat t768s2681, hot-loaded, no restart) at 8:47:44 PM CT. Kept paused after this deploy.
**Fix (all Quick Flip rows only; Wide Dip / Hot Dip untouched):**
a. *Drain exit* (new `qf_guard.py`, hooked in `GmgnTrader.trail_once`): market-sell at once ("qf drain") when the live pool price is lost after it had worked ("pool price lost") and/or DexScreener's SOL-side reserve falls under max($25, 10% of the SOL side at entry). Confirmed on two sources at one tick, or on one source over two ticks at least 4 s apart.
b. *TP backup only on a live price:* the desk's +15% backup sell is ignored unless the price source is the on-chain pool or the pool websocket (`pool:` / `ws:`). A DexScreener / GMGN-quote price never triggers it; GMGN's resting take-profit still sits on the order.
c. *Entry SOL-side floor:* new protected setting `qf.min_sol_reserve_usd` = $2,000 (DexScreener `liquidity.quote` x SOL price; falls back to half the USD liquidity when the pair has no SOL quote). Buys under it are skipped with the reason "SOL-side pool reserve $X under $2,000". Backtest: drops ~12% of the $9k-$50k band (324 -> 284) for the same net and 4 fewer -50% losses (wick rule).
d. *No silent backoff:* when a Quick Flip sell fails with no-route / little-pool, one push + Telegram "Quick Flip: can't sell <coin>, pool empty" (once per order); the desk keeps retrying and the GMGN -95% backstop stays on.
Tests: tests/test_qf_guard.py, tests/test_qf_d139.py (+ quick_flip / strat_f / hot_dip / fastprice / gmgn suites pass).
Resume buys (owner decision): force `qf.enabled` true, source "owner-chat <id>" (hot-loaded, no restart).
Undo: set `qf.enabled` false stays; revert commit, or restore `data/code_backup_pre_d139_*.tgz` and `data/desk_pre_d139_*.db`, then restart (only when no position needs the live exits).

## DECISION 140 — Quick Flip MC roof $50k → $30k, then resume (owner t773u, Dec 2 2026 ~9:00 PM CT)
Owner command (t773u): "Start it up with the fixes and the 30k." After D139's rug-protection (buys were left paused), the owner approved lowering the market-cap roof and turning buys back on.
**Roof:** `qf.max_mc_usd` 50,000 → **30,000** (force, source owner-chat t773u). The $9,000 floor (`qf.min_mc_usd`) and the D139 SOL-side entry floor (`qf.min_sol_reserve_usd` = $2,000) are unchanged. Default in `QF_DEFAULTS` matches. This key is protected and not hot-loaded, so the running desk picks it up on restart.
**Resume:** `qf.enabled` true (force, source owner-chat t773u, hot-loaded). D139 drain exit, live-price-only TP backup, and can't-sell alert stay on.
**App:** the Quick Flip tab already prints the band from `strat_qf.json` (`qf.min_mc_usd`–`qf.max_mc_usd`); no web change.
Research (T757 / t769 band sweep, $10, close/next-open and wick): a $9k–$30k roof cut rug-type losses vs $9k–$50k (touch: 0 rugs / 2 loss≥50% vs 3 / 10) with a higher $ per trade, both walk-forward halves green. Live 8-trade sample was much worse than the candle file; the $30k roof is a first cut, not a promise those rates hold live.
Undo: set `qf.enabled` false (hot-loaded, no restart). To put the roof back: set `qf.max_mc_usd` 50000 (force) and restart, or revert this commit / restore `data/code_backup_pre_d140_*` + `data/desk_pre_d140_*`.

## DECISION 141 — No same-mint re-buy for Wide Dip and Hot Dip (owner t774u, Dec 2 2026 ~9:04 PM CT)
Owner (t774u): "For now let's get rid of rebuy." After DECISION 136, a take-profit could be followed by an immediate re-buy of the same mint. Tonight Wide Dip sold Santa Claudia at +$10.78 (8:27:38 PM CT) and bought it again 90 seconds later at a 23% higher price; that second fill hit the -40% desk stop for -$60.92. The Wide Dip / Hot Dip stop stays at -40% (not changed). Quick Flip is untouched.
**Change (live settings, no restart, force, source owner-chat t774u):**
- `f.cooldown_after_loss_only` and `hd.cooldown_after_loss_only` **on → off**, reversing D136's post-TP re-entry.
- `f.cooldown_s` and `hd.cooldown_s` **3600 → 86400** (24 hours, the max the setting allows). A 1-hour cooldown after any exit would not have been enough: BuffettCoin was bought again about 88 minutes after the first take-profit.
**Effect:** each engine refuses another signal in the same mint for **24 hours after that engine's last signal** on it (existing behavior when the flag is off; the clock starts at the signal, not only at the exit). This is not a permanent lifetime ban, and it is not tied to the 8 AM CT night rollover. Already-traded Santa Claudia and BuffettCoin stay blocked until about 8:29 PM CT and 2:58 PM CT tomorrow, respectively. One engine does not use the other's signals. No code change; the running desk picks the keys up from change_log within ~5s (`cooldown_after_loss_only` is protected+hot-loaded; `cooldown_s` is unprotected and hot-loaded).
Undo: set `f.cooldown_after_loss_only` and `hd.cooldown_after_loss_only` back to **true** (force) and `f.cooldown_s` / `hd.cooldown_s` back to **3600** (same source style; picked up live, no restart).


## DECISION 142 — Quick Flip stays paused; $75 budget raise canceled (owner t787u, Dec 2 2026 9:20 PM CT)
Owner t784u (9:17 PM CT): "Give quick flip 25 more dollars and send it live." `qf.budget_usd` 50→75 and `qf.max_open` 5→8 were written to settings (force, source owner-chat t784u) at 9:19:46 PM CT. Those keys are protected and not hot-loaded; the running desk was not restarted, so it never picked them up. No new Quick Flip buy used the extra budget or slots.
Owner t787u (9:19 PM CT), immediately after: "So dont start quick flip yet."
**Cancel (force, source owner-chat t787u, 9:20:23 PM CT):** `qf.budget_usd` back to **50**, `qf.max_open` back to **5**. Code defaults were also restored (uncommitted default edits were reverted; no restart).
**Pause:** `qf.enabled` **false** (force, source owner-chat t787u, hot-loaded at 9:20:24 PM CT, no restart). Stays off until the owner says otherwise. Open Quick Flip positions keep their exits.
Unchanged: `qf.loss_stop_usd` $50, `qf.dip_reserve_usd` $200, `qf.trade_usd` $10, band $9,000–$30,000, D139 rug guards.
Undo: set `qf.enabled` true (force, owner-chat, hot-loaded, no restart). Budget and max open are already back at $50 and 5.

## DECISION 143 — Shared 24h re-buy block across Wide Dip, Hot Dip and Quick Flip (owner t788s2759, Dec 2 2026 ~9:22 PM CT)
Owner approved (card t788s2759): "Yes make the rebuy block shared across all strategies." After DECISION 141, each of Wide Dip and Hot Dip had its own 24h per-mint cooldown, but one engine did not see the other's trades. Tonight Wide Dip sold Santa Claudia at 8:36:22 PM CT (after a losing re-buy), and Hot Dip bought the same mint at 9:08:03 PM CT.
**Change:** a shared 24h per-mint block across Wide Dip (f), Hot Dip (hd) and Quick Flip (qf). Once any of those engines has a LIVE fill or close on a mint, none of them can buy that mint for 24 hours, measured from the later of the last fill and the last close. Refused, failed, and paper rows do not count. The existing per-engine cooldowns (f/hd.cooldown_s, cooldown_after_loss_only) stay in place and still apply on top. An already-open position is not sold or changed; another engine is still refused with "already held" while it is open, and with the shared 24h block after it closes.
The hard gate is in `GmgnTrader._f_buy` (the path all three engines use). Wide Dip / Hot Dip also skip the coin in their signal path; Quick Flip records a "passed" before it spends a Dex/GMGN call. No new setting; the window is 24 hours in code (`SHARED_REBUY_S`). Quick Flip buys stay paused (`qf.enabled` false, D142).
Tests: tests/test_shared_rebuy.py.
Undo: revert this commit and restart (only when no sell or buy is in flight). Or restore `data/code_backup_pre_d143_*` + `data/desk_pre_d143_*` and restart the same way. Open positions keep their exits either way.

## DECISION 144 — Wide Dip and Hot Dip: breakout volume 1.5x → 2.3x, desk stop −40% → −45% (owner t799u, Dec 2 2026 10:31 PM CT)
Owner approved (t799u): "Ok make the change" — option #3 from the T792 backtest, at today's ticket size (not doubled).
**Change (live settings, force, source owner-chat t799u; change_log ids 347-350, 10:31:20 PM CT):**
- `f.vol_x` and `hd.vol_x` **1.5 → 2.3** (breakout candle volume vs the average of the bars in the 15-minute breakout window). Unprotected, hot-loaded.
- `f.stop_pct` and `hd.stop_pct` **40 → 45** (desk stop, still confirmed over `stop_confirm_s` = 60s). Protected and not hot-loaded, so the desk was restarted at 10:31:34 PM CT with no buy or sell in flight.
- Unchanged: TP +12%, GMGN backstop −60%, 120m max hold, 4% entry guard, ticket min($200, 0.1% of liq), max 3 open, $100 daily kill, D141/D143 re-buy blocks, Quick Flip.
**Why (T792, /workspace/stopbt/T792_NOTES.md on the box):** joint Wide Dip + Hot Dip book, 5%/5% fills: before Nov 24 12:30 PM CT +$1.6/day, after +$18.1/day (baseline −$32.4 / +$0.3), n=38 (22 after), no trade losing 30%+ of its ticket, worst day −$28. With 2.5%/2.5% fills +$15.5 / +$27.9. Risks: fewer trades (~2.4/day vs 3.0); the 2.3x line sits just above two big losers (2.22x, 2.26x), so 2.0–2.2x would have earned much less; with 30s-late fills it was negative (−$9/day after the cut).
**Live volume vs the backtest:** the backtest ratio = the signal bar's Gecko 1m volume / the mean volume of the bars in the 15-minute breakout window (same as `signal_at`). Live with `ws_detect=live`: on a calibrated pool the ws bar volume is divided by rho and cut by `ws_vol_margin_pct` (25%) before the 2.3x check, so it passes outright only at ~3.07x of the estimated volume; bars that pass only without the cut go to Gecko confirmation, and uncalibrated pools use Gecko's own volume — the backtest definition.
**Open position at the change:** Hot Dip Santa Claudia (#472, $163.35, about −27%) stayed open; its desk stop now reads `hd.stop_pct` live, so it uses −45% after 60s. Its GMGN −60% backstop is unchanged.
Backups: `data/desk_pre_d144_20261202_2231.db`, `data/code_backup_pre_d144_20261202_2231.tgz` (excludes .secrets/.local).
Undo: set `f.vol_x`/`hd.vol_x` back to **1.5** and `f.stop_pct`/`hd.stop_pct` back to **40** (force, owner-chat source), then restart for the stop (only with no buy or sell in flight, 3+ min after the last restart).

## DECISION 145 — Wide Dip / Hot Dip detect-lag buy cap (default 15s) and sell-retry / 429 robustness (owner t811s2854, Dec 3 2026)

Owner approved (card t811s2854 "Yes, build both") two live safeties. No strategy change: TP +12%, stop −45% after 60s, vol 2.3x, 4% entry guard, ticket min($200, 0.1% of liq), size, and Quick Flip pause are untouched.

**1. Detect-lag buy cap.** Refuse a Wide Dip or Hot Dip LIVE buy when seconds since the signal candle closed already exceed `f.max_detect_lag_s` / `hd.max_detect_lag_s` (default **15**, 0 = off). This is a new setting, not a change to `f.max_signal_age_s` (still 90s, the stale-bar check). Checked in `strat_f.act` before the buy lock and again in `GmgnTrader._f_buy` just before the signed swap, so a slow pool read cannot sneak an 85s submission through. Alerts: `Wide Dip: skipped NAME: detect lag Ns over the 15s limit` (Hot Dip twin). Quick Flip's cloned key defaults to 0 (off).

**2. Sell-retry / 429 robustness (T811 §6).** In `safe_sell` / the desk-trail, surge, repair and grace market-sell paths:
- Honor a 429 / `RATE_LIMIT_BANNED` / gate-closed window: no tight retry, no further `market_sell` until the GMGN gate (DECISION 88) opens; sells still take the reserved bucket slot so they cannot starve, and D144 buys still wait while a sell is queued or for 15s after a ban ends.
- Check the token balance before every retry. A missing read is never treated as flat and never sold blind. Zero or dust (`<= 0.1%` of a known buy size, else a zero balance) is marked `closed_dust` and stops retrying.
- Cap the loop at `risk.sell_retry_max` attempts or `risk.sell_retry_max_s` seconds (defaults **5** / **180s**). Then one final market sell at `risk.sell_final_slippage_pct` (default **40**, wider than the usual sell floor of max(gmgn slip, 25)). D144 **buy** slippage stays at 3%. If that final sell fails, or if the repair log is already a pre-existing runaway (2,000+ characters — the still-open Quick Flip loops), automatic sells on that mint are frozen and a human is paged once: `Desk: sell frozen on NAME` (Wide Dip / Hot Dip prefix when it is an f/hd row). Repair notes stay short (capped, stamped `sell_fail_since=`).

Code: new `sell_guard.py` (pure helpers) + tests in `tests/test_sell_guard.py` (paper / dry-run against recorded 72s BuffettCoin lag, 1.5–1.8s modern-path fills, 429 / InsufficientBalance / dust cases). Wired from `config.py`, `strat_f.py`, `agents/gmgn_trader.py`. No real-money test orders.

Backups: `data/desk_pre_d145_20261203_0746.db`, `data/code_backup_pre_d145_20261203_0746.tgz` (excludes .secrets/.local).
Undo: revert this commit, restore the pre_d145 DB only if you also need the pre-restart row state, then restart (only with no buy or sell in flight, 3+ min after the last restart). To leave the code and only loosen a cap: set `f.max_detect_lag_s` / `hd.max_detect_lag_s` to **0** (off) with force (hot-loaded); sell-retry keys are not protected.

## DECISION 146 — Wide Dip and Hot Dip max ticket cap $200 → $100 (owner t815s2887, Dec 3 2026 10:02 AM CT)

Owner approved (card t815s2887 "Yes, cap it at $100"). T815 research on the fuller 51-trade D144 sample: a $100 cap keeps the same or slightly more post-cut profit than $200 under harsh and good fills, and halves the worst day (one rug is −$100 instead of −$200).

**Both strategies** (protected, not hot-loaded, force, source owner-chat t815s2887): `f.max_trade_usd` and `hd.max_trade_usd` **$200 → $100**. The sizer is unchanged: ticket = min($100, 0.1% × liq_est), whole cents, then whatever free SOL covers down to `*.min_trade_usd` $10 (skip below $10). `f.liq_pct_size` / `hd.liq_pct_size` stay **0.1**. No other settings changed (TP +12%, stop −45% after 60s, vol 2.3x, 4% entry guard, $100 daily kills, D141/D143 re-buy blocks, detect-lag 15s, Quick Flip still paused).

App / heartbeat ticket text reads from the live settings (`0.1% of liq, max $100, min $10`); no web/ change. Examples: $80k liq → $80; $150k or $250k → $100 (cap).

**Open positions at the change:** no Wide Dip or Hot Dip trade was open. The 5 stuck Quick Flip bags (Termie, dePad, 巴菲特, TERMINUSCOIN, ELON COIN, $10 each, sell_frozen since D145) stayed open and were not mid-sell. Restart required (these keys are protected and not in HOTLOAD_PROTECTED), done at **10:02:31 AM CT** after backups, more than 3 minutes after the 7:48:37 AM CT restart. The D145 sell-frozen alerts re-fired once on restart (in-memory "already paged" flag); no new sell was sent. config.py defaults still say $200; the live value is in the settings table.

Backups: `data/desk_pre_d146_20261203_1001.db`, `data/code_backup_pre_d146_20261203_1001.tgz` (excludes .secrets/.local).
Undo: set `f.max_trade_usd` and `hd.max_trade_usd` back to **200** (force, owner-chat source), then restart (only with no buy or sell in flight, 3+ min after the last restart). Or restore the pre_d146 backups and restart.

## DECISION 147 — Quick Flip LIVE again with the T816 frozen rule: first cross of $200–400k, TP +30%, 20-minute hold, $10 tickets, $50 total (owner t828u / t829u, Dec 3 2026)

Owner authorized (t828u "send quick fill live with the changes you think", t829u "50 dollars total 10 dollar trades"). Research basis: T814/T816 (`/workspace/stopbt/T812_NOTES.md`, `T816_NOTES.md`, ledger `t816_ledger.csv`). The frozen rule is green on 50 fresh out-of-sample trades under harsh 4s/8s fills (EV +$13.55, rug 6%) but it **fails the 30-second slow-fill stress (S30 EV −$2.81, rug 16%)** and half the fresh profit is one day (Dec 2). The T816 verdict was "dead / not paper-trial worthy"; this is the owner's call, sized small: $10 tickets, $50 of open exposure, the existing $50 realized-loss stop.

**Settings (protected, force, source `owner-chat t829u`; written with the desk stopped, so the hot-loaded `qf.enabled` never ran old code):**
- `qf.enabled` false → **true** (`qf.mode` was already LIVE)
- `qf.min_mc_usd` 9,000 → **200,000**, `qf.max_mc_usd` 30,000 → **400,000**
- `qf.tp_pct` 15 → **30**; `qf.max_hold_min` 10 → **20**
- new `qf.watch_max_min` default 0 (off) → **95** (see code)
- unchanged: `qf.trade_usd` $10, `qf.max_open` 5, `qf.budget_usd` $50, `qf.delay_min` 5, `qf.loss_stop_usd` $50 (realized, until re-enabled), `qf.stop_pct` 100 (no desk stop) with the GMGN −95% backstop, `qf.dip_reserve_usd` $200, `qf.min_sol_reserve_usd` $2,000, D139 drain exit, D145 sell_guard, D143 24h shared re-buy block. No other strategy's settings changed.

**Code:**
1. `quick_flip.py`: new first-cross watch. The backtest bought the FIRST bar at or after migration + 5 min whose market cap was inside the band (up to ~migration + 98 min); the old live code made one check at decision time and dropped a coin that was outside the band. With `qf.watch_max_min > 0` a coin outside the band at decision time (below or above) is watched: batched DexScreener reads (30 mints per call) every 15s, and the first read inside the band spawns the normal buy path (`GmgnTrader.f_buy`, inst qf: GMGN rate gate, caps, slippage guard). A coin never inside by migration + N minutes gets one `passed` row. `qf.watch_max_min` = 0 restores the old one-shot behavior. Cap refusals ("N/5 open", budget, night tickets) are logged in `strat_qf_signals` but no longer pushed each time, so the watch cannot spam; other passes still push `Quick Flip: passed …`. Notification prefixes unchanged (`Quick Flip: …`, push + Telegram backup).
2. `config.py`: new setting `qf.watch_max_min` (protected like every qf.* key).
3. `agents/gmgn_trader.py`: `open_count(…, "QF")` and the QF $ budget ignore Quick Flip orders stamped `sell_frozen`, so the 5 stuck bags (#465 #466 #468 #469 #471, $10 each, status open) do not take the 5 slots or the $50 budget. They are not touched: not sold, not unfrozen, still shown open. New QF exposure is still capped at 5 × $10 = $50 (the global GMGN view and every other strategy still count them). Exit label "10-minute time exit" → "time exit".
4. `tests/test_qf_watch.py` (4 tests: first cross, expiry row, frozen bags off slots/budget with new exposure still $50, default off + protected). With the existing 10 Quick Flip tests: 14/14. Related suites (hot dip, strat f, sell guard, gmgn, a2 live, rate gate) show the same 11 failures before and after the change (test-runner stub limits: `pytest.approx`, `raises().value`, timing), 102 pass.

**Differences from the backtest rule:** entry price is the live DexScreener market cap read every ~15s plus the buy latency, not a 1-minute bar close + 4s (T816's 15s-lag variant matched H4). Backtest sizes against an AMM impact model; live also requires a SOL-side pool reserve ≥ $2,000 (D139) and ≥ $200 free wallet for the dip strategies. The 5 open max, 24h re-buy, TP +30 resting on GMGN with the desk backup, 20-min market-sell, and drain exit match. The backtest dropped a signal when 5 were open; live does the same (no queue). Marks/MC use DexScreener MC, the backtest used price × 1e9.

Backups: `data/desk_pre_d147_20261203_1246.db`, `data/code_backup_pre_d147_20261203_1246.tgz` (excludes .secrets/.local).
Undo: set `qf.enabled` **false** (hot-loaded, force, owner-chat source) to stop new buys at once; open positions keep their exits. To restore the old Quick Flip numbers: `qf.min_mc_usd` 9000, `qf.max_mc_usd` 30000, `qf.tp_pct` 15, `qf.max_hold_min` 10, `qf.watch_max_min` 0 (force), then restart (only with no buy or sell in flight, 3+ min after the last restart). Code undo: revert this commit (or restore the pre_d147 code tar) and restart.

**Restart:** desk stopped, settings written, started at **12:47:02 PM CT** Dec 3 2026 (idle: only the 5 sell-frozen bags open; last restart was 10:02:31 AM CT). First Quick Flip buy 12:47:07 PM CT (Starknet Wolf, $10, TP +30
**Restart:** desk stopped, settings written, started at **12:47:02 PM CT** Dec 3 2026 (idle: only the 5 sell-frozen bags open; last restart was 10:02:31 AM CT). First Quick Flip buy 12:47:07 PM CT (Starknet Wolf, $10, TP +30%). Startup also re-fired the D145 "sell frozen" alerts for the 5 stuck bags once; no sells were sent. Code commit f86f69c.

## DECISION 148 — sell-frozen alert once per position (owner t830u, 2026-12-03)

**Why.** Notifications were flooded with sell-frozen pages for the five stuck Quick Flip bags (#465 Termie, #466 dePad, #468 巴菲特, #469 TERMINUSCOIN, #471 ELON COIN). Root cause: `_note_sell_frozen` only remembered "already paged" in the in-memory set `_sell_frozen_alerted`. After every `desk.service` restart the set was empty, the trail / max-hold path called `safe_sell` / `desk_sell` on each still-open frozen bag, and the owner got five "Quick Flip: Desk: sell frozen on NAME" pushes (plus the Telegram backup and web push) again. This fired once per restart, not every loop tick: 15 pushes today, in three bursts (7:48 AM, 10:02 AM, and 12:47 PM CT) matching the D145 / D146 / D147 restarts. No other repeating frozen-bag alerts (no-route / "I'll retry") re-fired after those first failures on Dec 2; those paths are also gated now so they cannot start again.

**Fix.** Persist `gmgn_orders.frozen_alerted_at` (DB migration). `_note_sell_frozen` stamps the column before paging and will not page again for that order, including after restarts. Bags already marked `sell_frozen` with no stamp (the pre-D148 five) are treated as already paged, so a deploy does not re-flood. The five existing bags were also stamped explicitly before this restart. Exit / sell-error / "pool empty" pushes on an already-frozen bag are suppressed. Trading is unchanged: the bags stay frozen and unsold; no sells were sent; no other settings changed.

**Files.** `db.py` (column), `sell_guard.py` (`already_alerted` / `should_page_freeze`), `agents/gmgn_trader.py` (`_note_sell_frozen` and failed-sell alert guards), `tests/test_sell_guard.py`.

**Tests.** `test_should_page_freeze_only_once`, `test_freeze_alert_survives_restart_for_existing_bags`, plus the existing sell_guard suite.

Backups: `data/desk_pre_d148_20261203_1308.db`, `data/code_backup_pre_d148_20261203_1308.tgz` (excludes .secrets/.local).

Undo: revert this commit (or restore the pre_d148 code tar) and restart only when idle, 3+ min after the last restart. The column can stay; it is unused by the old code. Do not unfreeze or sell the bags.

**Restart:** desk stopped 13:08 CT (idle: only the 5 sell-frozen bags open; Starknet Wolf #476 had just closed on a server-side exit at 13:07:29 CT). Backups taken, the five bags stamped frozen_alerted_at at 13:09:26 CT, started at **13:09:26 PM CT** Dec 3 2026 (22+ min after the 12:47:02 PM CT restart). Code commit 1bbcacf. After restart: trail watching the 5 bags, Quick Flip scanner running (LIVE), qf.enabled still true with the D147 rule. Zero new sell-frozen pushes, web pushes, Telegram pages, or gmgn.log "sell frozen" lines (last frozen alerts remain the 12:47:06-12:47:08 PM CT D147 burst; pushes.id stopped at 5246). No settings changed. Bags stay open and unsold.

## DECISION 149 — Quick Flip 20-minute exit hold band + frozen bags out of Open (owner t831u / t832u / t833u, 2026-12-03)

**Owner asks.** t831u: the five old Quick Flip bags show as open in the app but are not; make the 20-minute sell go through only in profit. t832u: only hold if within 10% of profitable. t833u: also sell if it crosses 10% down after the 20 minutes.

**A) Frozen bags.** On-chain check (public RPC, wallet JAP5hC5d…5zC2) at 1:11 PM CT: all five bags are still in the wallet (Termie 606,693; dePad 386,776; 巴菲特 471,631; TERMINUSCOIN 982,093; ELON COIN 766,434 tokens), so they are real holdings with no working sell route (GMGN 400 GetSwapRoute), not closed. Nothing was sold or closed; DB rows untouched (#465 #466 #468 #469 #471 stay status open + sell_frozen). `strat_f.scorecard` now splits rows whose repair has `sell_frozen` out of `open` into a new `frozen` list (all strategies); Quick Flip's `openCostUsd` ignores them. The Quick Flip tab shows a small "Frozen" section (web/app.js, sw v69, index app.js?v=62). Open / "x/5 open" count only real open trades.

**B) Exit.** New setting `qf.time_exit_hold_band_pct` (protected, hot-loaded, default 0 = old behavior, set to **10**, force, source `owner-chat t833u`). At `qf.max_hold_min` (20m), net P&L after estimated fees (GMGN fee_pct each side + priority/tip lamports each swap, about -3.7% at a flat price on a $10 ticket) decides: net >= 0 sell now (as before); net <= -10% sell now (as before); between: keep holding, re-checked every tick, sell the first tick net >= 0 or net <= -10%. TP +30% (resting GMGN + desk backup), GMGN -95% backstop, pool-drain exit and the $50 loss stop are unchanged. Hot Dip / Wide Dip never read the key (0).
Caveat: a trade held past 20m can sit until recovery, -10% net, +30% or the backstop; it holds a slot and budget meanwhile.

**Restart:** desk stopped 1:13:20 PM CT (idle: only the 5 frozen bags open), setting written, started at **1:13:23 PM CT** Dec 3 2026 (last restart was DECISION 148 at 1:09:26 PM CT). Health: service active, no new errors beyond scanner 429s.

**Files.** `strat_f.py` (exit_check, hold_band_pct, net_ret_after_fees, scorecard frozen), `config.py`, `quick_flip.py` (card text, open cost), `web/*`, `tests/test_qf_hold_band.py` (7 tests). Related qf / strat_f / hot_dip suites pass except 4 failures that already failed before this change (detect-lag 15s tests).

Backups: `data/desk_pre_d149_20261203_1312.db`, `data/code_backup_pre_d149_20261203_1312.tgz` (excludes .secrets/.local).
Undo: set `qf.time_exit_hold_band_pct` to 0 (force, owner-chat source; hot-loaded) for the old 20m sell; revert the commit for the app/API change, push web, restart only when idle and 3+ min after the last restart.

## DECISION 150 — Quick Flip buy checklist on the phone app (owner t838u, 2026-12-03)

**Owner ask.** t838u: "Put a buy checklist on quick flip too like the dip strat." Display only: no trading logic or settings were changed.

**What it shows.** The Quick Flip tab reuses the Wide Dip / Hot Dip buy-chart (tap a coin: each rule, the current number, the live limit, PASS/FAIL). A top card answers "Can it buy right now?" with the desk-wide gates. The list is watched first-cross coins plus recent decisions (window-expiry skips are capped so the phone is not flooded).

Per coin, from the live `quick_flip.py` / `f_buy` path (thresholds from live `qf.*` settings):
- Quick Flip is on (LIVE)
- Loss stop not tripped (realized vs `qf.loss_stop_usd`, until re-enabled)
- Open slots (x/5; sell-frozen bags do not count)
- Budget ($ open / $50, room for a $10 buy)
- Wallet kept for dips (`qf.dip_reserve_usd`, shown when a cached wallet balance is available)
- Desk halt and GMGN rate gate
- Tonight's ticket count
- Market cap, first cross into the $200k–$400k band
- Watch window (within `qf.watch_max_min` = 95m of migration)
- Decision time reached (max(first seen, migration + 5 min))
- SOL-side pool reserve (at least `qf.min_sol_reserve_usd` = $2,000)
- DexScreener pair / price
- 24h shared re-buy block (Wide Dip / Hot Dip / Quick Flip)
- Already held by another strategy (or Strategy B / A2.0 tonight)
- Entry slippage (`qf.max_entry_slip_pct`, checked at buy; shown when known)
- Detect-lag cap (`qf.max_detect_lag_s`, off at 0)

Final state: bought / passed / waiting for first cross / watching. Check snapshots are written into `strat_qf_signals.info` at decision time.

**Files.** `qf_checks.py` (new), `quick_flip.py` (`feed()`, scorecard, quote cache on the watch scan, signal logging), `web/app.js` (checklist on the Quick Flip tab; `deskChecks` card; cache `app.js?v=63`, sw `desk-shell-v70`), `web/index.html`, `web/sw.js`, `tests/test_qf_checks.py` (7 tests). Related Quick Flip suites pass (28). No secrets in `web/`.

**Web.** Rebased onto `3d379cd` (Young Coin wallet card and tab rename, owner t840u). Cache bumped past that commit's `desk-shell-v71` / `app.js?v=64` to **`desk-shell-v72`** and **`app.js?v=65`**, so the Young Coin changes are kept.

**Tests.** `tests/test_qf_checks.py` (7) plus existing Quick Flip and Young Coin suites: 40 passed.

Backups: `data/desk_pre_d150_20261203_1329.db`, `data/code_backup_pre_d150_20261203_1329.tgz` (excludes .secrets/.local).
Undo: revert the commit, push web, restart only when idle and 3+ min after the last restart. No setting to restore.


**Restart:** desk stopped 1:29:17 PM CT (idle: only the 5 frozen bags; Quantum Pepe #477 had already closed), started at **1:29:20 PM CT** Dec 3 2026 (last restart was DECISION 149 at 1:13:23 PM CT). Health: service active, no new errors. Scorecard/API returns `feed` with 17-point per-coin checks, `deskChecks`, and live $200k–$400k / 95m / $50 rules. Watched coins appear once the running engine has a first-cross list; recent decisions already show.

## DECISION 151 — Dip checklist: drop stale 1m volume; Gecko 429 CDN fallback (owner t842u / t843u, 2026-12-03)

**Owner ask.** t842u: some Wide Dip / Hot Dip coins were not publishing volume. t843u: one coin looked ready to buy except volume showed 0.

**Finding.** The 0 was TRAINIUM TOASTER (TRATO, mint `3qmc2Xb152XDRh4YaEUv8K5Py15WbasizUKEjakgpump`). The 0.0x was real for the last Gecko 1m bar (8:36 AM CT, volume about $0.007 vs a ~$7k window average = 1e-6x). DexScreener and Gecko both show $0 volume in the last 5m–1h and about $49k over 6h/24h (the morning pump). The pool is drained (DexScreener liquidity $0, Gecko reserve ~$0.002). No new 1m candles after 8:36 AM CT. The rest of the checklist still looked like a pass because those candle features were frozen on that last bar. The 2.3x volume gate correctly blocked a buy; `signal_at` would also have returned "history" (only 8 one-minute bars, need 20). No buy was forced and the vol gate was not bypassed.

Most other watched coins showed "Volume = not known yet" because they are not in the near-breakout fetch window, or Gecko OHLCV 429d from the desk process (cache-bust query). A plain uncached call from the droplet often still returns 200 via the CDN.

**What changed (display + fetch only; no buy/skip rule change):**
- Checklist candle features (volume, up-candle share, green/breakout from Gecko) are omitted once the last bar has been closed more than 180s. The row then reads "no new 1m candles" instead of a stale 0.0x / +314% setup. Buy/skip still uses `signal_at` on freshly fetched bars.
- After the usual busted Gecko 429 retries, one uncached (no `_` cache-bust) request is tried so CDN-cached candles can still publish volume. The 2.3x gate is unchanged.

**Not applied (describe only).** `liq_of` and the feed treat DexScreener liquidity `0` as missing (`if coin.get("dex_liq")` / `c.get("dex_liq") or …`) and fall back to a ~$108k estimate. Fixing that would make this drained coin fail the liquidity gate. Left for the owner; not applied.

**Files.** `strat_f.py` (`live_feat`, `_cur_of`, `_gecko_fetch` CDN fallback), `dip_checks.py` (`volText`), `tests/test_strat_f.py`. No `web/` change (the app already renders the published value). Related strat_f / hot_dip checklist and gecko tests pass (8 targeted).

Backups: `data/desk_pre_d151_20261203_1332.db`, `data/code_backup_pre_d151_20261203_1332.tgz` (excludes .secrets/.local).
Undo: revert the commit; restart only when idle and 3+ min after the last restart. No setting to restore.

**Restart:** desk stopped 1:33:02 PM CT (idle: only the 5 frozen Quick Flip bags), started at **1:33:04 PM CT** Dec 3 2026 (last restart was DECISION 150 at 1:29:20 PM CT). Health: service active. Hot Dip feed at 1:34:28 PM CT shows TRAINIUM TOASTER as "no new 1m candles" / not enough 1-minute candles, not a stale 0.0x ready-to-buy. Wide Dip feed refreshed at 1:34:23 PM CT; TRAINIUM is watching with volume not known yet (no longer 0.0x with every other check passing).


## DECISION 152 — Quick Flip: 20-minute near-profit hold off; trailing take-profit on (owner t844u, 2026-12-03)

**Owner ask (t844u).** "Turn off the new 20 minute rule and add trailing take."

**Settings (force, source `owner-chat t844u`, all hot-loaded 1:37:19 PM CT, no other setting touched):** `qf.time_exit_hold_band_pct` 10 -> **0** (the near-profit hold at the 20 min mark is off, so the old 20m sell is back); `qf.trail_arm_pct` 0 -> **45** (new); `qf.trail_pct` 10 -> **10** (new key, default 10). 0 on either trail key = off = the old fixed take-profit at `qf.tp_pct` (still 30). Unchanged: the 20 min max-hold sell, the -95% GMGN backstop, the drain exit, the $50 loss stop, budget $50, mode LIVE.

**How it works (T834 best cell).** When the LIVE pool / websocket price first reaches +45% over the entry cost basis the desk does not sell; it arms a trail. It then sells 100% when the price falls 10% below the running peak, with a floor at +45% (if the price falls back to +45% it sells there). The tick that arms never sells; selling starts on the next live tick. The trail replaces the fixed +30% sale: new buys no longer get the resting GMGN profit_stop (only the -95% loss_stop backstop rests on GMGN) and the desk's +tp_pct backup is skipped while the trail is on. DexScreener / quote prices never arm it, lift the peak or sell it. The 5 `sell_frozen` bags are ignored. The peak is kept in memory and in the order's DB peak (live increases only; a DB peak over 20x the entry is ignored). Sell reason `qf trail` -> "trailing take-profit".

**Latency, honestly.** This is a desk-side market sell, not a resting order. Detection is the exit poll (1.0 s `risk.fast_poll_s`, or the pool websocket tick when live), then about 3.3-3.8 s for the GMGN market-sell fill. So a fast dump through the floor / trail fills below it (the backtest assumed a clean fill at the level with the T834 slippage haircut, so live can be worse in gaps). The 20 min max-hold sell still applies to armed trades (the T834 backtest let armed trades ride past the timer, so live is a bit stricter than the backtest). T834 verdict stays: trail beat fixed TP on the sample but is not robust (the official post-period was negative and the result leans on Dec 2).

**Notifications** (live push plus Telegram, start "Quick Flip"): "Quick Flip: trailing TP armed on NAME" (once per order, persisted so a restart never repeats it) and "Quick Flip: trailing TP sold NAME" with the details underneath.

**Files.** `qf_trail.py` (pure helpers), `strat_f.py` (exit_check, conditions, exits_text, reason maps), `config.py` (two specs, hot-load protected), `agents/gmgn_trader.py` (live-only peak, armed push, sell label), `tests/test_qf_trail.py` (15 tests: settings, off = old fixed TP, no sale at +30, arms at +45, floor, 10% under the peak, dex price never arms, max-hold unchanged, frozen bag ignored, conditions, trader integration, restart does not repeat the push). Related QF suites pass; 3 detect-lag tests in test_strat_f.py failed before this change too.

**Backups:** `data/desk.db.pre_d152_20261203_133608`, `data/code_pre_d152_20261203_133608.tgz` (excludes .secrets/.local).
**Restart:** desk restarted 1:36:38 PM CT Dec 3 2026 (idle: only the 5 frozen bags open; 3 min 34 s after DECISION 151's 1:33:04 PM CT restart). Health: service active, no new errors; settings read back as above.
**Undo:** set `qf.trail_arm_pct` 0 and `qf.time_exit_hold_band_pct` 10 with force and an owner-chat source (hot-loaded, no restart) for the previous behavior (already-open armed trades fall back to fixed TP). Or revert the commit and restart only when idle and 3+ min after the last restart.

## DECISION 153 — DexScreener liquidity $0 is real and fails the dip liq gate (owner t854u, 2026-12-03)

**Owner ask.** t854u: "Yeah fix the liquidity question." Follow-up to DECISION 151: a drained pool with DexScreener liquidity `$0` was treated as missing (`if coin.get("dex_liq")` / `dex_liq or …`) and fell back to the ~$108K estimate, so TRAINIUM TOASTER still passed the liquidity row on Wide Dip and Hot Dip. (DECISION 152 is Quick Flip trailing take-profit, owner t844u.)

**What changed (protected / logic; source owner-chat t854u):**
- `liq_of`: a DexScreener value of `$0` (or any `<= 0`) is used as-is on both strategies, including Wide Dip whose `f.liq_source` stays **est** for positive values. Hot Dip (`hd.liq_source=dex`) uses any known DexScreener number, including `$0`. Only `None` (a truly absent value) falls back to the estimate.
- Feed card `liq` no longer substitutes the estimate when `dex_liq` is `0`. The checklist liquidity row then shows `$0` and fails the min-liq gate ($50K Wide Dip, $100K Hot Dip). `signal_at` skips with a liq reason, so a drained pool cannot buy.
- Why-text labels a known `$0` as `liq` (not `est. liq $108K`).

No settings keys were changed (`f.liq_source` remains est; `hd.liq_source` remains dex). No `web/` change. QF trail hooks in `strat_f.py` / `qf_trail.py` were left untouched.

**Files.** `strat_f.py` (`liq_of`, `feed`, `_far_why`), `tests/test_strat_f.py` (`test_dex_liq_zero_is_real_and_fails_the_gate`), `tests/test_hot_dip.py` (zero case on the existing dex-liq signal test).

Backups: `data/desk_pre_d153_20261203_1357.db`, `data/code_backup_pre_d153_20261203_1357.tgz` (excludes .secrets/.local). Earlier staging backups from 1:44 PM CT were also kept (`*_1343.*`).
Undo: revert the commit; restart only when idle and 3+ min after the last restart. No setting to restore.

**Restart:** desk stopped 1:57:13 PM CT and started at **1:57:18 PM CT** Dec 3 2026 (last restart was DECISION 152 at 1:36:38 PM CT). Idle except frozen bags: waited for Quick Flip #478 (Warren Edward Buffett, filled 1:43:11 PM CT) which drained and was sell-frozen after a no-route little-pool sell; a second QF #479 (same name, different mint, filled 1:52:12 PM CT) also drained, then closed 1:54:31 PM CT at a server-side stop. No live trade or mid-sell at restart. Health: service active; no new tracebacks (only ordinary Gecko 429s). TRAINIUM TOASTER and other drained coins show Liquidity **$0** / fail on both Wide Dip and Hot Dip feeds (1:58:25 / 1:58:04 PM CT). Stale-volume row still works (Jensen Huang Coin: "no new 1m candles"). QF settings read back: `qf.trail_arm_pct=45`, `qf.trail_pct=10`, `qf.time_exit_hold_band_pct=0`.


## DECISION 154 — Quick Flip name guard + buy window 95 → 30 min (owner t861u / t865u, 2026-12-03)

**Owner ask.** t861u: "Tighten window and do the name guard." t862u clarified that t861u's window meant the sell window, so the earlier 15-minute buy-window plan was dropped. Then t865u: "Drop buy window to 30." Research: T860 (`/workspace/stopbt/T860_NOTES.md`). Live trigger: three "Warren Edward Buffett" mints in 17 minutes (#478 open and sell-frozen, #479 −$10.46 at −100.7%, #480 failed).

**What changed (protected; source owner-chat t861u / t865u):**
- `qf.watch_max_min` 95 → **30** (force, source `owner-chat t865u`). Protected and not hot-loaded, so it needs a restart. The first-cross watch now gives up 30 minutes after migration.
- New `qf.name_guard_hours` = **24** (0 = off; protected, hot-loaded). A Quick Flip buy is skipped when another mint with the same name or symbol (case- and whitespace-insensitive) has a LIVE Quick Flip trade that is still open (including sell-frozen bags, at any age) or that closed at a loss in the last 24h. Winners, refused or failed orders, and the same mint are ignored (the 24h re-buy block and the already-held check cover the same mint). The skip reason goes into `strat_qf_signals.reason` and the quick_flip log as `name_guard`, e.g. "same name as Warren Edward Buffett (#479, lost $10.46, 0.3h ago)".
- The Quick Flip buy checklist (`qf_checks.py`) gains a **Name guard** row: clear / the matching trade / off. It counts as a desk gate, not one of the coin's own entry rules, so `ready` is unchanged and `canBuy` turns false on a hit.

**Backtest (T860, $10, H4 harsh fills, 126 trades):** buy window 95m: net +$102, lost −$272, 72% wins, worst day −$18.6. 30m: net +$127, lost −$229, 74% wins, worst day −$11.5. 15m: net +$153, lost −$166, 81% wins. S30, G4 and H8 point the same way. On the non-fluxbeam pools live actually trades, the book still loses money: 95m −$74 → 30m −$50. Name rule: 2 backtest hits, both rug repeats, no winners removed, +$20. Small samples; not proven edge.

**Files.** `config.py` (`qf.name_guard_hours`, hot-load set), `qf_guard.py` (name-guard helpers + DB lookup), `quick_flip.py` (skip before the swap), `qf_checks.py` (row + `cur_of`), `tests/test_qf_name_guard.py`, `tests/test_qf_checks.py` (required ids).

Backups: `data/desk_pre_d154_20261203_1425.db`, `data/code_backup_pre_d154_20261203_1425.tgz` (excludes .secrets/.local).
Undo: set `qf.name_guard_hours` 0 (force; hot-loaded, no restart). Restore the window with `qf.watch_max_min` 95 (force, then restart when idle). Full undo: revert the commit and restore those backups, then restart when idle and 3+ min after the last restart.

**Restart:** desk stopped 2:25:37 PM CT and started at **2:25:38 PM CT** Dec 3 2026 (last restart was DECISION 153 at 1:57:18 PM CT). Idle except frozen bags: waited for Quick Flip #481 (In Coupe Quick Run, filled 2:03:52 PM CT), which closed 2:20:59 PM CT at −$10.26 / −99.83% (`no server-side exit`). No live trade or mid-sell at restart. Health: service active; agent heartbeats on; no new tracebacks. Settings read back: `qf.watch_max_min=30`, `qf.name_guard_hours=24`, `qf.trail_arm_pct=45`, `qf.trail_pct=10`, `qf.time_exit_hold_band_pct=0`. The Name guard checklist row fails a same-name Warren Edward Buffett as `#478, open, sell-frozen`; the watch-window need-text is "within 30 min of migration". `tests/test_qf_name_guard.py`: 8 passed.


## DECISION 155 — Quick Flip paused; Fluxbeam pools + creator 9xktsfVw… blocked; Jupiter sell-quote round-trip check (owner t871u, 2026-12-03)

**Owner ask.** t871u "Yes go ahead", after research T868 (`/workspace/stopbt/T868_NOTES.md`): Fluxbeam coins are honeypot bait ramped by one creator (511 of 549 coins), the sim over-states their liquidity (sim $140–460K vs ~$1.7K real SOL side), and a Jupiter round trip on a normal coin returns ~99.99% of the SOL. Prior live honeypot: DECISION 21 (GTA / FluxBeam).

**What changed (protected; source owner-chat t871u):**
- `qf.enabled` **true → false** (force, hot-loaded 3:28:20 PM CT). Pauses only NEW Quick Flip buys; no open position or frozen bag was touched or sold, and QF exits stay on.
- New global settings (protected, hot-loaded; no f./hd./qf. twins): `desk.blocked_pools` = `fluxbeam`, `desk.blocked_creators` = `9xktsfVwZqWfCFYusFpWvYZYU9MZJXfPaYqYco3ckZyg`, `desk.min_roundtrip_pct` = **80** (0 = off), `desk.roundtrip_timeout_s` = 3. "none" / empty clears a list.
- **Block list** (new `buy_guard.py`): a coin is skipped when its pool label is a blocked pool type or its creator is a blocked creator (looked up from the coins table / pair). Enforced centrally in `GmgnTrader._f_buy` (Wide Dip, Hot Dip and Quick Flip all buy through it) and early in `quick_flip.process` (no network, no push spam). Skip reason is logged as `blocked by desk list: fluxbeam pool` / `creator`.
- **Pre-buy sell-quote round trip**: right before a live buy, `buy_guard` asks Jupiter (lite-api, its own 50 rpm limit, NOT the GMGN rate gate) for a buy quote, then a sell quote for the intended token amount, and skips the buy when the SOL back is under `desk.min_roundtrip_pct` of the buy-in. A failed, no-route or timed-out quote counts as unknown and SKIPS the buy (fail closed), logged as such. Results are cached for a few seconds. It sits before the detect-lag check, so the lag guard still has the final say. GMGN quote is deliberately not called. No real-money test orders were placed; unit-tested with mocks.
- Checklists (QF + Wide Dip + Hot Dip) gain two desk-gate rows: **Blocked pool / creator** and **Sell-quote round trip**. Like the name guard they are desk gates, not the coin's own entry rules.

**Files.** New `buy_guard.py`, `tests/test_buy_guard.py` (13 tests). Edited `config.py`, `agents/gmgn_trader.py`, `quick_flip.py`, `qf_checks.py`, `dip_checks.py`, `strat_f.py`, `tests/conftest.py`, `tests/test_strat_f.py` (check id order). No `web/` change.

**Caveats.** Fail-closed means a brand-new pool Jupiter has not indexed yet is skipped (by design). Ten tests that depend on the real clock failed before this change and still do; nothing new fails. 551 Fluxbeam coins and 513 coins from the blocked creator match in the coins table.

Backups: `data/desk_pre_d155_20261203_1527.db`, `data/code_backup_pre_d155_20261203_1527.tgz` (excludes .secrets/.local).
Undo (no restart needed, all hot-loaded, force): `qf.enabled` true to resume Quick Flip; `desk.min_roundtrip_pct` 0 turns the round-trip check off; `desk.blocked_pools` / `desk.blocked_creators` = `none` to unblock. Full undo: revert the commit and restore those backups, then restart only when idle and 3+ min after the last restart.

**Restart:** desk stopped 3:29:42 PM CT and started at **3:29:43 PM CT** Dec 3 2026 (last restart was DECISION 154 at 2:25:38 PM CT). Idle except the six sell-frozen bags (#465, 466, 468, 469, 471, 478): no live order submitting, pending or exiting. Health: service active; all agent heartbeats on; no new traceback.


## DECISION 156 — Young Coin LIVE at TP12, $10 a ticket, in place of Quick Flip (owner t881u / t881s3216, 2026-12-03)

**Owner ask.** t881u "Put it live in place of quick fill it seems more reliable for sure"; answer t881s3216 "Go live with TP12". He was told first that on realistic 4 s fills most of the paper profit disappears (TP12 book +$41 → ~+$9 on today's trades) and that live results should be expected well below the paper book.

**What changed (protected; source owner-chat t881u):**
- New `yc.*` settings (twins of the `f.*` keys, every one protected; `yc.enabled` hot-loaded). Defaults are OFF / PAPER; set by owner command (force): `yc.enabled` **false → true**, `yc.mode` **PAPER → LIVE**. Recorded at their defaults (no change, for the audit trail): `yc.tp_pct` 12, `yc.trade_usd` / `yc.max_trade_usd` / `yc.min_trade_usd` 10, `yc.max_open` 3, `yc.stop_pct` 40 confirmed `yc.stop_confirm_s` 60, `yc.backstop_pct` 60 (the paper −60% floor, server-side on GMGN), `yc.max_hold_min` 120, `yc.max_entry_slip_pct` 4 (the paper fill guard), `yc.max_loss_usd` 50 (daily, 8 AM CT), `yc.dip_reserve_usd` 200, `yc.swap_slippage_pct` 5.
- Quick Flip stays paused: `qf.enabled` stays **false** (untouched). No other cap or protected setting changed. Wide Dip / Hot Dip untouched.
- Entry: unchanged Young Coin signal in `young_coin.py` (≈5 min after a pump.fun → PumpSwap migration, desk surge seen, on-chain liquidity ≥ $30k, buy share ≥ 60%, mint + freeze revoked, top10 < 30% / bundles ≤ 10% / dev ≤ 5% when known). `young_coin.py` itself stays paper-only (its tp12 / tp20 paper books keep running for comparison); at the signal moment it hands the coin to `ctx.yc_live` (new `young_coin_live.py`).
- Live buy: `young_coin_live.py` → `GmgnTrader.f_buy(inst='yc')` → `gmgn_orders` a_kind `yc` (new `strat_f.YC` instance, strategy key `YC` in the caps / wallet-share / open-count code). Same guards as Wide Dip / Hot Dip: already-held + shared 24h re-buy block (now f/hd/qf/yc), yc daily kill, `desk.blocked_pools` (fluxbeam) / `desk.blocked_creators` (9xktsfVw…), GMGN rate gate, DexScreener-vs-pool gate, entry slip vs the signal ≤ 4%, caps (3 open, 300 tickets, wallet share, $200 kept for the dips), Jupiter sell-quote round trip `desk.min_roundtrip_pct` 80 / 3 s (fail closed), final pre-swap slip guard. Extra in `young_coin_live.py`: DexScreener liquidity known at $0 = skip; no DexScreener pair after 3 tries = skip.
- Exits: the existing F_KINDS exit loop in `GmgnTrader.trail_once`: resting GMGN take-profit +12% (desk backup after 4 s), stop −40% held 60 s, GMGN backstop −60%, max hold 120 min. No Quick Flip trail / drain logic on yc rows.
- Notifications: headlines start "Young Coin" (`Young Coin: bought / sold / passed …`, kind `strat_yc`, live push → the Young Coin tab, Telegram backup); paper-book milestones now read "Young Coin: paper book …". One-shot "Desk: Young Coin is live (TP12, $10) — Quick Flip stays paused" via meta `yc_online_announce`.
- App: `ypc.json` gains `liveBook` (the Wide Dip scorecard shape for yc rows). Young Coin tab badge follows the live book (LIVE), the tab shows the real-money book first and the paper books below; the wallet shows a Young Coin (LIVE) card next to the paper-book card. sw cache desk-shell-v73, app.js?v=66.
- A / A2.0 / P&L exclusion lists (`pnl_since.py`, `a_kill.py`, `publisher.py`, `gmgn_trader.py`) now also exclude `yc` rows, so Young Coin P&L is never counted as Strat A's.

**Files.** New `young_coin_live.py`, `tests/test_young_coin_live.py`. Edited `young_coin.py`, `strat_f.py`, `config.py`, `agents/gmgn_trader.py`, `main.py`, `publisher.py`, `pnl_since.py`, `a_kill.py`, `sell_guard.py`, `qf_checks.py`, `notif_label.py`, `webpush.py`, `web/app.js`, `web/index.html`, `web/sw.js`.

**Caveats.** Unproven live: the strict next-bar backtest took zero trades and realistic 4 s fills cut the paper edge by ~75%. A brand-new pool Jupiter hasn't indexed yet is skipped (fail closed). The $200 dip reserve can block Young Coin when the wallet is low. No real-money test order was placed.

Backups: `data/desk_pre_d156_20261203_1659.db` (integrity ok), `data/code_backup_pre_d156_20261203_1659.tgz` (excludes .secrets/.local).
Undo: `yc.enabled` false (force; hot-loaded, no restart) stops new Young Coin buys; open yc positions keep their exits. Full undo: revert the commit and restore those backups, then restart only when idle and 3+ min after the last restart.

**Restart:** desk restarted at **4:59:59 PM CT** Dec 3 2026 (last restart was DECISION 155 at 3:29:43 PM CT). Idle except the six sell-frozen Quick Flip bags (#465, 466, 468, 469, 471, 478, untouched): waited for Wide Dip #486 (Quantum Pepe), which closed before the restart. Health: service active, all agent heartbeats fresh, no new errors; `young_coin` logged "live hook on"; settings read back yc.enabled=true, yc.mode=LIVE, yc.tp_pct=12, yc.trade_usd=10, yc.max_open=3, qf.enabled=false; the Desk notice went out 5:00 PM CT (live push 1/1 + Telegram ok). Tests: `tests/test_young_coin_live.py` 10 passed, `tests/test_young_coin.py` passes; full suite 1030 passed / 10 failed, the same 10 clock-dependent failures as before the change.

## DECISION 157 — Wide Dip and Hot Dip skip buys within 10% of the all-time high (owner t890s3262, 2026-12-03)

**Owner ask.** Widget answer t890s3262 (4:50 PM CT), "Turn on the skip within 10% of the high now", after T873 (`/workspace/stopbt/t873/T873_NOTES.md`, `df.py near_high(kind="ath")`): on the live Wide Dip + Hot Dip book, skipping a buy when the signal price is within 10% of the coin's all-time high took realistic H4 fills from −$303.9 to **+$142.3** (kept 25 of 53 trades; H8 +153.7, G4 +241.8, both halves positive, 4 worst losers all near the high). Caveats stay: FSS universe is optimistic, S30 stress still −$6.7, 1 of 6 thresholds tried, n = 25.

**What changed (protected; source owner-chat t890s3262; hot-loaded, no restart for the number):**
- New setting **`desk.near_ath_skip_pct` = 10** (0 = off, range 0-50, alias "near ath skip"). Protected, in HOTLOAD_PROTECTED. One setting for both engines; no `f.` / `hd.` twins.
- New `near_ath.py` + `StratF.near_ath_gate()`. In `StratF.act()` (the only buy path for Wide Dip and Hot Dip, including the early at-the-close buy), before the lag guard and `f_buy`: **skip when signal price >= ATH × (1 − 10/100)**. Same as T873's `px >= H*(1-X)` with `kind="ath"`, NOT the 60-bar "recent" variant.
  - signal price = the signal bar's close (`sig["px"]`; for an early buy, the pool price at the close), exactly T873's `b[i][4]`.
  - ATH = highest high up to and including the signal bar. T873 used the coin's whole 1m history. Live: the **highest daily-candle high of the pool** (GeckoTerminal `ohlcv/day`, limit 1000 = the pool's whole life, one call), max'd with the desk's recent candle highs (`c["hist"]`, 75 min) and the signal price itself.
  - The ATH is prefetched in the background (tick, once a coin passes the Gecko prefilter; and at prearm) and cached 10 min per pool, shared by both engines, using the same Gecko rate gate (`f.gecko_rpm`, 1.5 s spacing, 429 backoff). If it is not cached at signal time the buy path waits at most 3 s for it.
- **Missing data = FAIL OPEN.** If no daily-candle ATH can be had (Gecko 429/timeout/no pool candles, no cache under 2 h old) the verdict is `unknown`, the buy proceeds exactly as before, and the buy's `f_info.nearAth.status` says `unknown` (log line `near_ath unknown ... (buy not blocked)`). Reason: the backtest never traded a coin without bars and used whatever history existed, so there is nothing for unknown to be "closed" against; and a partial 100-minute ATH must never be used alone because a breakout bar is nearly always within 10% of its own 100-minute high and would skip almost every signal. This is the opposite choice from the sell-quote check (D155, fail closed), because that one is a safety gate and this one is an edge filter.
- **Skips are logged**: the signal row is written with `action='refused'` and `reason='near all-time high: price is X% below the high, needs more than 10%'` in `strat_f_signals` / `strat_hd_signals`, with `info.nearAth` = {status, pct, px, athHi, belowPct, src}; the strategy log gets `near_ath skip <mint> <name> px= ath= below=%`. Bought rows keep `info.nearAth` (pass / unknown) in `gmgn_orders.f_info`, so passes can be compared with the skips later. No push per skip (no spam). Count skips: `SELECT COUNT(*) FROM strat_f_signals WHERE reason LIKE 'near all-time high%'` (and `strat_hd_signals`).
- **Checklist row** (Wide Dip + Hot Dip only, a desk gate like the blocklist / sell-quote rows, so an unknown value never makes a coin "not ready"): id `nearath`, label **Near all-time high**, needText **more than 10% below the all-time high** (live number from the setting), value "7.1% below the all-time high" / "checked at buy" / "unknown, not blocking" / "off", with a fill bar. It reads the cache only, never the network. No `web/` change (the app renders checks generically), so no PWA push.
- Not applied to Quick Flip (paused) or Young Coin (D156).

**Files.** New `near_ath.py`, `tests/test_near_ath.py` (11 tests). Edited `config.py`, `dip_checks.py`, `strat_f.py`, `tests/test_strat_f.py` (check id list). Full suite: 1042 passed / 10 failed, the same 10 clock-dependent failures as before the change (hand-checked: the 3 in test_strat_f and test_hot_dip pass with the detect-lag guard stubbed, with and without this change).

**Verification.** Replaying the T873 rule on 1m candles as of the signal bar, **Quantum Pepe #486 (4:32 PM CT)**: signal price 0.0024279, ATH 0.0024873 → 2.4% below → **would have been skipped** (the 5% above the entry that the coin peaked at later is after the signal). Quantumcat 3:46 PM CT (0.06% below) skips; Marscoin #475 (27% below) and Santa Claudia #461/#463/#472 (pool candles gone, unknown, fails open) pass. Caveat: GeckoTerminal's daily high can include a bad single tick (the backtest clamped 1m wicks); a bad tick raises the ATH and only lets a buy through, same as before this rule.

**Tracking.** Compare `info.nearAth.belowPct` buckets (and the skip rows) after 1-2 weeks; T873 asked for exactly this before trusting the rule. First two live minutes after the restart: one Gecko 429 on the day-candle fetch (retried next tick), no errors.

Backups: `data/desk_pre_d157_20261203_1707.db` (integrity ok), `data/code_backup_pre_d157_20261203_1707.tgz` (excludes .secrets/.local).
Undo: `desk.near_ath_skip_pct` = 0 (force, source owner-chat; hot-loaded, no restart). Full undo: revert the commit and restore those backups, then restart only when idle and 3+ min after the last restart.

**Restart:** desk restarted at **5:07:59 PM CT** Dec 3 2026 (last restart was DECISION 156 at 4:59:59 PM CT; waited for MB-100's commit and restart first). Idle except the six sell-frozen Quick Flip bags (#465, 466, 468, 469, 471, 478, untouched); no live order submitting, pending or exiting. Health: service active, all agent heartbeats fresh, no new errors (only routine Gecko 429s). Setting read back `desk.near_ath_skip_pct`=10 (written with force, source owner-chat t890s3262, change_log #385). The Desk notice "Desk: Wide Dip and Hot Dip now skip buys within 10% of the all-time high" went out once (live push 1/1 + Telegram ok).

## DECISION 158 — Shadow-buy logger and candidate dataset, research only (owner t894u, 2026-12-03)

**Owner:** t894u ("Yeah start it"), approving the free parts of the outside review plan: a timing audit, shadow buys, and a dataset of skipped and rejected candidates. No paid data and no real-money actions.

**What:** a new, separate systemd unit, `desk-shadow.service`, runs `shadow_logger.py`.
- **Sources.** It tails these desk.db tables read-only (opened with `mode=ro` and `query_only`), from the rows present at its start onward: `strat_f_evals`, `strat_hd_evals`, `strat_f_signals`, `strat_hd_signals`, `strat_f_ws`, `strat_hd_ws` (rows other than "no signal"), `ypc_evals` and `skips`.
- **Virtual positions.** Every Wide Dip, Hot Dip or Young Coin decision becomes a virtual position: bought, signal, refused, rejected (with the failing gate) or missed. Each is sampled at +0, 5, 15, 30, 60, 120, 180, 300, 600 and 1200 s.
- **What each sample records:**
  - pool price from the pool account over the public RPC, via `poolprice.py`, falling back to DexScreener for unsupported pools such as Fluxbeam
  - return vs the signal price and vs our first read
  - SOL-side and token-side reserves and liquidity in USD
  - AMM impact of a $10 and a $100 buy
  - a Jupiter lite-api buy+sell round trip at +5 s and +120 s, for priority candidates only (signals, refusals, missed, and Young Coin rows with liquidity)
- **Storage.** It writes only `data/shadow.db` (tables `shadow_cands`, `shadow_samples` and `shadow_state`), so there is no lock contention with desk.db.

**Safety:**
- It places **no orders**. It has no GMGN calls, no wallet or keys, and doesn't import any trading module, only the pure-function `poolprice.py`.
- **Rate budgets:**
  - RPC: at most 40 calls/min, at least 1 s apart, batched `getMultipleAccounts`, with a 20 s backoff on 429
  - Jupiter: at most 6 calls/min, so the desk's own 50/min budget on the same IP is untouched, with a 5 min backoff on 429
  - DexScreener: at most 20 calls/min
- **Resource caps:** Nice=10, CPUQuota=15%, MemoryMax=150M, and at most 400 open virtual positions (rejected rows are capped first).
- desk.service was **not** restarted or edited for this.

**Dataset:** `scripts/shadow_export.py` (read-only) writes `data/shadow_export/candidates.csv` and `samples.csv`.
- `candidates.csv` has one row per decision since each table began. Each row carries the observation time `obs_ts`, the data-availability time `data_ts` (bar close for candle strategies, signal time for Young Coin), the logger's `seen_ts`, the failing gate, features, the linked live-order P&L, and the shadow outcomes.
- On the box, `/workspace/stopbt/t894/export_dataset.sh` pulls both CSVs to `/workspace/stopbt/t894/dataset/`.

**Undo:** `systemctl disable --now desk-shadow`. This doesn't affect trading.

**Follow-up (5:14 PM CT, same owner request t894u):** the shadow logger now also stores each Wide Dip and Hot Dip signal's DECISION 157 near-ATH verdict. It goes in the new column `shadow_cands.near_ath` (pass / skip / unknown / off, or "absent" if the signal row has no `info.nearAth`), with the full verdict in `info.nearAth`. The export adds `f_near_ath_status`, `belowPct`, `athHi`, `src` and `reason`. Only `desk-shadow` was restarted; desk.service wasn't touched.

## DECISION 159 — Expanded-universe admission / dip-monitor PAPER logger, research only (owner t900u, 2026-12-03)
**Owner request (t900u):** widen the Wide Dip / Hot Dip candidate universe; separate scanner ADMISSION (what is monitored) from PURCHASE requirements (what may be bought); test $250k mc / $30k liquidity admission in research mode; monitor qualifying coins for dips instead of requiring breakout momentum; re-check liquidity, safety, sellability and entry quality right before a hypothetical buy; stay inside RPC/API limits; keep every experimental change in paper mode.

**What changed:** a new, separate systemd unit `desk-universe.service` runs `universe_logger.py`. It places **no orders**, has no wallet access and no keys, opens `desk.db` read-only (`mode=ro`, `query_only`), and writes only `data/universe.db`. **No desk setting, mode, cap or buy path changed; desk.service and desk-shadow.service were not restarted.**
- Candidates: every graduate the scanner saw in the last 24 h whatever its verdict (passed, room, recheck, killed for liq/mc/top-10/+1h/copycat), except hard non-candidates (not SOL-quoted, excluded, not a pump mint, old non-pump token, too big).
- Discovery: DexScreener `/tokens` (30 mints per call) every 5 min for a coin's first 2 h, then every 15 min.
- Admission (research thresholds): mc ≥ $250k and DexScreener liquidity ≥ $30k (sanity: mc ≤ $100M, liquidity ≤ 50% of mc). Admitted coins get a 1-minute snapshot for 12 h (`u_snaps`: price, mc, liquidity, m5 volume / buys / sells).
- Dip-monitor paper signals (`u_signals`, variants dip20/30/40): price ≥ D% below the highest price since admission, a flat 5-minute range ≤ 10%, no new low in the last 3 minutes, reclaim above the prior 4 minutes with m5 buys ≥ sells.
- Pre-buy re-check (paper only): scanner safety kills (copycat), Fluxbeam pool, blocked creator 9xktsfVw, top-10 ≥ 50%, liquidity ≥ $30k, mc ≥ $250k, near-ATH ≥ 10% (vs the highest mc this logger saw), ≥ 10 txns in 5 min, and a Jupiter $100 buy+sell round-trip quote ≥ 80% (desk.min_roundtrip_pct).
- Budgets on the droplet IP: DexScreener ≤ 20 calls/min with a 1.5 s gap (120 s backoff on 429), Jupiter ≤ 2 quotes/min (5 min backoff on 429). No RPC, no GeckoTerminal (already saturated by Wide/Hot Dip), no GMGN. Unit limits: Nice 12, CPUQuota 10%, MemoryMax 120M.
**Research (box, /workspace/stopbt/t900):** rejection funnel, expanded-universe backtest (strict T896 fills) and capacity notes in `T900_NOTES.md`. Nothing goes live without the owner's explicit OK.
**Rollback:** `systemctl disable --now desk-universe` (the desk does not read universe.db).
**Started:** desk-universe.service active since 5:59:38 PM CT Dec 3 2026; first cycle polled 90 mints in 3 DexScreener calls; desk.service and desk-shadow.service stayed active.

## DECISION 160 — Transaction-collector 24-hour pilot, research only (owner t896u, 2026-12-03)
**Owner request (t896u, widget "Yes, start the free trial"):** run a FREE 24-hour swap-level collector to test whether unique buyers, net inflow and large-holder sells can add edge. (Number 159 had already been taken by desk-universe, so this is 160.)

**What changed:** a new, separate systemd unit `desk-txpilot.service` runs `tx_pilot.py`. It places **no orders**, has no wallet or keys, imports no desk module and never opens `desk.db`. It writes only `data/tx_pilot.db`.
- Pools (pump-amm, SOL-quoted): QEPE `HcnmUwDt3bFLAQSyBbkaw7rN72KGH1pd6UnjxYjGiqjN`, GCM `CQmTy2EaKSPWnpQYhFNmQz15Y2uBiRMzNRe77VCkJe4B`, QCOMP (qOMPUTE) `GoMts5pLoCVBg9JhgEvEEDUufpAxSyB7UJnShvrhzBmq`.
- Free sources only, no signup: swap signatures come from `logsSubscribe` (one websocket per pool, confirmed commitment) on `wss://api.mainnet-beta.solana.com` (connections only, the desk's HTTP request budget is not used; publicnode's websocket dropped one pool's stream entirely). Amounts come from `getTransaction` (jsonParsed, tx version up to 1) on `https://solana-rpc.publicnode.com`, a separate endpoint, capped at 15 req/s with adaptive back-off on 429/5xx. The desk's mainnet-beta HTTP budget and the GMGN gate are untouched.
- Each swap row: `sig`, `block_time`, `recv_ts`, `side` (buy/sell/lp_add/lp_remove from the pool's WSOL and token vault deltas), `sol` (pool WSOL vault delta, excludes protocol fees), `tok`, `wallet` (first signer), the wallet's token balance before/after and SOL delta. Overflow is stored as `status='dropped'` (never silently lost); `stats10s` keeps seen/fetched/dropped/notfound per pool every 10 s; `events` logs back-offs and websocket reconnects (with a gap backfill via `getSignaturesForAddress`).
- Self-stop: the end time is persisted in `meta` (a restart does not extend it) and the unit also has `RuntimeMaxSec=86700`. Nice=10, CPUQuota=20%, MemoryMax=150M.
**Started:** 6:02:37 PM CT Dec 3 2026; ends 6:02:37 PM CT Dec 4 2026. desk.service, desk-shadow.service and desk-universe.service were not touched.
**Rollback:** `systemctl disable --now desk-txpilot` (nothing reads tx_pilot.db).
**Outcome (6:13 PM CT, same day): STOPPED EARLY and disabled, the free source could not keep up.** In the first ~8 min capture was ~100% (about 11 swaps/s across QEPE + QCOMP). Then QCOMP spiked to ~19 signatures/s, publicnode returned 429s, the fetch rate fell to 2 req/s and the queue filled (800), so about 30% of signatures from then on were stored as `dropped`. Totals at stop: 6,323 swaps captured, 3,090 dropped. GCM was almost silent (3 signatures). The data already collected is intact and has no duplicates or null wallets. Per the owner's rule (free sources only, stop if it can't keep up), nothing paid was used. `systemctl disable --now desk-txpilot` was run; the DB `data/tx_pilot.db` is kept.

## DECISION 161 — QEPE-only 24-hour transaction-collector rerun, research only (owner t896u, 2026-12-03)
**Owner request (t896u):** after the 3-pool free pilot (DECISION 160) was stopped early because publicnode could not keep up, run a free 24-hour collector on Quantum Pepe (QEPE) only. Keep the earlier data and tag the new run so the two are easy to tell apart.

**What changed:** `desk-txpilot.service` and `tx_pilot.py` were updated (not a live trading change). The unit still places **no orders**, has no wallet or keys, imports no desk module and never opens `desk.db`. It still writes only `data/tx_pilot.db`.
- Pool: QEPE `HcnmUwDt3bFLAQSyBbkaw7rN72KGH1pd6UnjxYjGiqjN` only.
- The first run's rows stay in the same DB, tagged `run=1` / label `pilot3`. This run is `run=2` / label `qepe24` (`TXPILOT_RUN=qepe24`). Each run has its own 24 h deadline in the `runs` table; a crash-restart of the same label does not extend it.
- Free sources only, unchanged: websocket `wss://api.mainnet-beta.solana.com` (connections only; the desk's HTTP budget is not used) and `getTransaction` on `https://solana-rpc.publicnode.com` at a cap of 10 req/s, with debounced back-off on 429/5xx (floor 6 req/s). The GMGN gate is untouched. No paid source, no signup.
- Self-stop: persisted `end_ts` plus `RuntimeMaxSec=86700`. Nice=10, CPUQuota=20%, MemoryMax=150M.
**Started:** 6:20:35 PM CT Dec 3 2026; ends 6:20:35 PM CT Dec 4 2026. desk.service, desk-shadow.service and desk-universe.service were not touched.
**Rollback:** `systemctl disable --now desk-txpilot` (nothing reads tx_pilot.db).

**DECISION 159 follow-up (6:34 PM CT Dec 3 2026, same owner request t900u):** the universe logger's first hour admitted fake-fdv launches (e.g. coins that start at $20M–$100M mc with "+300,000% in 1h"). Admission now measures liquidity as 2 x the pool's SOL side (DexScreener liquidity.quote x SOL price, unknown = 0) and requires that the logger first saw the coin at <= $400k mc (a real climb). The 18 earlier admissions were cleared in data/universe.db. Only desk-universe was restarted; desk.service, desk-shadow.service and desk-txpilot.service were not touched. Still no orders, no RPC, no GeckoTerminal.
**15-minute check (6:36 PM CT):** still running. After 15.7 min: 5,021 swaps captured, 0 dropped, 1 parse error, no 429s (fetch rate stayed at the 10 req/s cap). Queue never exceeded 3. Longest gap between captured swaps was 3 s; median block-to-receive lag 1.0 s (99th percentile 2.1 s). Run 1 data is intact. No rate change and no stop.

## DECISION 162 — Young Coin buy checklist on the phone app (owner t907u, 2026-12-03)

**Owner ask.** t906u "Can we also add checklist to buy on young coin", t907u "Yeah in the app". Display only: no Young Coin buy / exit logic, threshold, size, mode or setting was changed.

**What it shows.** The Young Coin tab (real-money book) gets a **Young Coin buy checklist** between "Open (real money)" and "Closed (real money)", built like the Wide Dip / Hot Dip / Quick Flip checklist:
- A top card "Can it buy right now?" (live desk gates: Young Coin on / LIVE, daily loss limit, open slots x of 3, desk halt, GMGN rate gate, tonight's tickets, wallet kept for dips when a balance is cached).
- A list of recent coins (every live decision, the latest signal-stage skips, and graduates still waiting for the 5-minute mark). Tap a coin for **33 numbered checks in the order the code runs them**, each with the threshold ("need"), the coin's own number and PASS / FAIL (or "-" = not reached / unknown). A check before the one that stopped a coin passed; the stopping check is a FAIL with the coin's number; later checks read "not reached".
- A "Last 24 hours" fold: graduates seen, with a desk surge, reached the 5-minute check, passed every signal check, bought live, and a count of which check stopped the rest.

**The 33 checks (code order).**
Signal checks (`young_coin.py`): 1 pump.fun graduate, 2 desk surge seen, 3 found in time (within `LATE_S` 180 s of the 5-minute mark), 4 SOL price known, 5 pool readable on-chain, 6 pool liquidity >= $30,000, 7 audit not failed, 8 mint authority revoked, 9 freeze authority revoked, 10 top-10 < 30%, 11 bundles <= 10%, 12 dev <= 5% (10-12: unknown passes by design, shown as "unknown (counts as a pass)"), 13 buy share >= 60%, 14 signal on time (<= 180 s), 15 liquidity >= $30,000 at the signal.
Live-buy checks (`young_coin_live.py`, then `GmgnTrader.f_buy` / `live_buy`, in the order they run): 16 Young Coin LIVE, 17 blocked pool / creator (DECISION 155), 18 DexScreener pair, 19 DexScreener liquidity above $0, 20 not already held, 21 24h re-buy block, 22 desk halt, 23 daily loss limit (`yc.max_loss_usd` $50), 24 GMGN rate gate, 25 DexScreener within `gmgn.max_dex_pool_diff_pct` of the on-chain pool, 26 price vs signal <= `yc.max_entry_slip_pct` 4%, 27 ticket size >= `yc.min_trade_usd` $10, 28 Jupiter sell-quote round trip >= `desk.min_roundtrip_pct` 80%, 29 detect-lag cap (`yc.max_detect_lag_s`, off at 0), 30 open slots (`yc.max_open` 3), 31 tonight's tickets (`yc.max_tickets_night`), 32 wallet kept for dips (`yc.dip_reserve_usd` $200), 33 price right before the swap <= 4% over the signal.
Signal-stage thresholds are `young_coin.py`'s own constants (imported, not copied); live thresholds come from the live `yc.*` / `desk.*` / `gmgn.*` settings. The paper-book-only guards in `young_coin.py` (fill vs signal guard, books blocked) run after the live hand-off and are not live checks, so they are not shown as such.

**Where the numbers come from (no new logging, no network).** `ypc_evals` (signal-stage decision, liquidity, buy share, holder numbers, lateness), `strat_yc_signals.info` (DexScreener price / liquidity, pre-buy and final slip, ticket, round-trip result), `coins` / `surges` (pool, migration time, surge time). Where the desk keeps no number for a check that passed (mint / freeze authority, the halt flag, slots), the row says "cleared": the coin got past it. Nothing writes to the DB; no RPC / GMGN / DexScreener call is made when building it.

**Endpoint.** `ypc.json` -> `liveBook` gains `feed` (rows with `checks`, `summary`, `state` bought / passed / skipped / signal / watching), `deskChecks`, `funnel`, `ycRules`, `checkOrder` (also served by the live API `ypc.json`). Built by `yc_checks.payload()` inside `young_coin_live.scorecard()` in a try / except, so a failure there can only blank the checklist, never the book.

**Files.** New `yc_checks.py`, `tests/test_yc_checks.py` (14 tests). Edited `young_coin_live.py` (scorecard only), `web/app.js` (checklist + funnel on the Young Coin tab, stage headings, `collapsed` rows), `web/app.css` (stage heading), `web/index.html` (`app.js?v=67`, `app.css?v=42`), `web/sw.js` (`desk-shell-v74`). No secrets in `web/`.
Undo: revert the commit and push web; restart only when idle and 3+ min after the last restart. No setting to restore.

**Restart (DECISION 162):** desk restarted at **10:20:29 PM CT** Dec 3 2026 (last restart was DECISION 156 at 5:07:59 PM CT per systemd start time). Idle except the six sell-frozen Quick Flip bags (#465, 466, 468, 469, 471, 478, untouched); no Young Coin position or in-flight candidate (waited for a gap between graduates). desk-shadow and desk-txpilot were not touched. Health: desk active, heartbeats fresh, no yc_checks errors; ypc.json liveBook now carries feed / deskChecks / funnel (18 coins, 7 desk checks). Tests: tests/test_yc_checks.py 14 passed; full suite 1057 passed / 9 failed, the same pre-existing clock / stale-cache failures (none touch this change).
Backups: data/desk_pre_d162_20261203_2219.db (integrity ok), data/code_backup_pre_d162_20261203_2219.tgz (excludes .secrets/.local).

## DECISION 163 — QEPE transaction collector keeps running past its 24 h window (owner t916s3447, 2026-12-04)

**Owner OK (widget t916s3447):** "Yes, keep the Quantum Pepe recorder running" (keep the free QEPE trade recorder running past 6:20 PM tonight). Research only: no order path, mode, cap or desk setting changed; desk.service was not touched or restarted.

**What changed.** `tx_pilot.py` and `deploy/desk-txpilot.service` (also installed in /etc/systemd/system).
- `TXPILOT_RUN_S=0` now means no deadline. Run 2 (`qepe24`) keeps its id: `runs.end_ts` for run 2 was set to NULL (was 6:20:35 PM CT Dec 4) with a note, so data stays one continuous run. Unit `RuntimeMaxSec` removed (systemd now shows `RuntimeMaxUSec=infinity`).
- The deadline is re-read from `runs` every 60 s, so a future stop can be set or cleared hot with `UPDATE runs SET end_ts=<epoch or NULL> WHERE run=2` (no restart).
- On start the last stored signature of the run is seeded per pool, so the first websocket connect backfills any restart gap (`getSignaturesForAddress until=last`).
- Disk guard: the run ends cleanly (event `disk_guard`, `end_ts` set) if the root filesystem drops below `TXPILOT_MIN_FREE_GB` (1.2 GB). tx_pilot.db grows about 165 MB/day at QEPE's current activity.
- Same free sources, rate cap (10 req/s publicnode getTransaction), Nice 10, CPUQuota 20%, MemoryMax 150M.

**Restart (desk-txpilot only).** 8:13:49 AM CT Dec 4. Process down about 4 s; on start `seeded=1`, websocket reconnected at 8:13:54, `backfill QEPE +20 sigs`. Continuity check against the chain (getSignaturesForAddress, 90 s window around the restart): every signature in the restart gap was captured; the only 5 misses in the window fell about 47 s before the restart (ordinary websocket misses, see below).
**Honest coverage note.** `dropped=0` only means the fetch queue never overflowed. Checked against the chain for 7:40–8:00 AM CT, the websocket delivered 3,019 of 3,050 successful QEPE transactions (99.0%); ~1% of swaps are silently never notified. desk-research (DECISION 164) watches QEPE as a reference pool with end-of-session reconciliation and recovery.
Backups: `data/tx_pilot_pre_d163_20261204_081334.db` (integrity ok, 159,245 swap rows), `data/code_backup_pre_d163_20261204_081334.tgz` (excludes .secrets/.local, data, logs, .venv).
**Rollback:** set `TXPILOT_RUN_S=86400` and `RuntimeMaxSec=86700` back in the unit and `UPDATE runs SET end_ts=<epoch> WHERE run=2`, or `systemctl disable --now desk-txpilot`. Nothing in the desk reads tx_pilot.db.

## DECISION 164 — Unrestricted research scanner, research only (owner t917ua1, 2026-12-04)
**Owner directive (t917ua1):** stop limiting research data with trading-strategy filters. Build a separate unrestricted research scanner:
- The only admission rule is liquidity >= $5,000.
- No mc, age, volume, buy-pressure, momentum/surge or dip rule.
- Safety and holder data are recorded, never used to reject a coin.
- Rugs, failures and winners are all kept.
- Price, liquidity, swaps, buy/sell activity and unique wallets are collected where available.
- Where API limits apply, use representative sampling.
- No live trading change and no paid API.

**What changed.** A new unit `desk-research.service` runs `research_scanner.py` (`deploy/desk-research.service`).
- It places **no orders** and has no wallet, keys or GMGN calls.
- It imports no desk module, opens `desk.db` read-only (`mode=ro`, `query_only`) and writes only `data/research.db`.
- desk.service was not touched or restarted. desk-universe (D159) stays stopped and disabled.

How it works:
- **Discovery (free feeds already in use):** every coin in desk.db `coins`, whatever its scanner verdict, plus DexScreener token-profiles/boosts latest (Solana).
- **Admission:** DexScreener `/tokens` (30 mints per call).
  - `liq_adm` = 2 x the quote side in USD when the quote is SOL/USDC/USDT. DexScreener's own USD liquidity is used when it's smaller, or for other quotes (flagged `liq_kind='reported'`).
  - A coin is admitted at `liq_adm >= $5k`.
  - Every admission is logged in `admissions` with its stratum (liquidity band x age band x mc band) and age basis.
- **Snapshots (`snaps`):** price, mc/fdv, liquidity (usd / quote / base), DexScreener m5/h1 volume and m5/h1 buy/sell **transaction counts**.
  - These are aggregate proxies, not unique wallets and not buy vs sell volume.
  - Cadence: 60 s for 2 h, 5 min to 24 h, 30 min to 3 d, 2 h to 7 d.
  - A coin turns 'dormant' (polled every 6 h) after 5 polls below $1k liquidity, or with no trades in 1 h after its first 2 h.
  - Most-overdue first, young coins weighted 3x / 2x. No strategy signal is used.
- **Safety / holders (`safety`):** copied from desk.db (audits, coins, ypc_evals): mint and freeze authority, top-10, dev %, bundles, holders, buy share, auditor verdict. No new GMGN or rugcheck load.
- **Swaps (`swaps`, `sessions`, `session_missing`):** a stratified rotating sample of pump-amm pools that have a WSOL side (the pool account is read to orient base/quote; `coin_side` is in coin terms).
  - Each session lasts 30 min on `logsSubscribe` (mainnet-beta websocket, up to 10 pools per connection).
  - pump-amm's Buy/Sell event in the logs gives amounts, pre-trade reserves, user wallet and fees, so no per-swap getTransaction call is needed.
  - The sampler fills the stratum with the fewest completed sessions first and never resamples a pool within 12 h. QEPE is a permanent reference slot.
  - After each session, getSignaturesForAddress (publicnode, <= 60 calls/min, 60 s pause on 429) lists the on-chain successful transactions for the slot window. `coverage_raw` = websocket captured / on-chain.
  - Up to 60 missed or truncated transactions are recovered by getTransaction (the event is decoded from the inner self-CPI). `complete=1` only if final coverage >= 99.5%, nothing is left undecoded and verification wasn't capped.
  - The slot count adapts (+2 / -2) on raw coverage.
- **Budgets:** DexScreener <= 40 calls/min with a 1 s gap (desk-universe's 20/min is freed). A 429 means a 120 s pause; a second 429 within 30 min halves the budget permanently. No GeckoTerminal, no GMGN.
- **Resources:**
  - Unit limits: Nice 15, IOSchedulingClass idle, CPUQuota 20%, MemoryMax 180M, OOMScoreAdjust 800 (the kernel kills it before the desk).
  - Disk guard: below 2.0 GB free, sampling pauses and snapshots slow 5x; below 1.4 GB, snapshot/swap writes stop.
  - Retention: snapshots are thinned to one per 15 min after 7 d; swaps are kept 3 d (`RS_SWAP_DAYS=3`) and slots are capped at 8. Both limits are for **disk**: swaps are about 600 bytes/row with indexes, about 40k rows/h at 4 slots.

**Started** 8:34:14 AM CT Dec 4. **Restarted** 9:11:41 AM CT (dropped the redundant `swaps_session` index, swap retention 30 d -> 3 d, slot cap 16 -> 8). The restart aborted the 5 sessions then open (ids 6-10, flagged `aborted`). Their partial swaps are kept.

**First measurements (8:34–9:11 AM CT):**
- Discovery: 3,229 coins (24 h backfill from desk.db plus 26 from DexScreener feeds). About 81 new coins in 30 min after the backfill; 41 of them were admitted at $5k.
- Admitted: 229 (193 from the backfill). Liquidity bands L1 115 / L2 52 / L3 31 / L4 31.
- First 5 swap sessions (30 min each):

| session | on-chain txs | raw capture | after recovery | status |
|---|---|---|---|---|
| QEPE | 7,516 | 99.55% | 100% | complete |
| NAEST | 35 | 100% | 100% | complete |
| MEEBO | 3,441 | 99.33% | 100% | complete |
| Quantum Intelligence | 3,991 | 99.32% | 100% | complete |
| So Did Jesus | 10,444 (59,882 notifications, mostly non-swap bot txs) | 99.29% | 99.87% | incomplete (verify capped, 14 undecoded) |

- 21,242 swap events, 4,537 unique wallets.
- Unit at 9:11 AM CT: 93 MB RSS, about 2% CPU, research.db 21 MB. Droplet: 414 MB RAM available, 4.4 GB disk free.

**Rollback:** `systemctl disable --now desk-research`. Nothing in the desk reads research.db.
Backup: `data/code_backup_pre_d164_20261204_083412.tgz` (excludes .secrets/.local, data, logs, .venv). There was no prior research.db.
Box companion (not committed): `/workspace/stopbt/research_baseline/` (no-filter baseline + single-filter framework, preliminary and selection-biased).

## DECISION 165 — Young Coin buy-path audit + three paper entry variants (owner t918u, t919ua0, 2026-12-04)
**Owner asks.** t918u: "Young coin actually looks really good go thru and make sure there is no issues with its buying process". t919ua0 (verbatim directive): keep the original Young Coin unchanged as the control and run YC Moderate (liq ≥ $25k, buy share 55%, entry 3–8 min after migration, prior surge required), YC Aggressive (liq ≥ $20k, 50%, 2–10 min, no surge required) and YC Extended Window (original liq / share, re-evaluated every 15 s until 15 min after migration) on paper in parallel, same safety checks, guards, sellability and exits, recording unique purchases per day, net, win rate, profit factor and rejection reasons. **No live setting, mode, cap or ticket changed; live Young Coin stays $10 with its $50/day kill.**

**Audit (read-only, since go-live 4:59:43 PM CT Dec 3).**
- Paper signals: 4 coins (Quantum Compute, Emmy, DacityCoin, MEEBO). Live bought 3 of them. DacityCoin was refused by the DexScreener-vs-pool gate (DexScreener 0.003133 vs on-chain 0.004653, 49% > the 30% limit); DexScreener lags fast young coins (QC 13%, Emmy 14% gaps passed). Gate worked as designed: not a code bug.
- Fills (swap input vs on-chain signal price): QC +1.0%, Emmy +1.5%, MEEBO +1.1%; all-in incl. fees, tip and rent +3.9 / +4.4 / +3.9%. Signal to landed buy ~1 s. Desk records match the chain to the cent (QC +$2.98, Emmy +$1.16 desk-only, MEEBO +$0.70).
- No YC errors or exceptions in logs / errors table. Duplicate protection (signal table + already-held + 24 h shared re-buy), daily kill (buy_block), rate gate, blocklist, round-trip sell-quote and 4% slip guard all on the path. Near-ATH skip is not applied to YC (Wide Dip / Hot Dip only, by design).
- Paper funnel since go-live: ~90 liquidity < $30k, ~40 surge arrived after the 5-min signal ("late"), 28 drained pools ("empty reserves", checked on DexScreener: liquidity $0), 6 liquidity $0, 2 buy share.
- Cost finding: every live buy pays ~0.00204 SOL token-account rent that is never refunded; the wallet holds 701 empty token accounts with 1.063 SOL of rent (proposal only; the desk never signs).

**Fix 1 (record bug, chain.py `own_sells`).** The owner's manual sale of a coin the desk also held was summed into the desk's result (Emmy #488, fixed by hand Dec 3). `chain.result` now counts only the desk's own tokens: a single sell of exactly the desk's amount is taken alone, otherwise oldest-first up to the desk's amount, the last one pro rata. Unchanged when sells ≤ the desk's buy. Tests: `tests/test_chain_own_sells.py` (Emmy replay gives +$1.16). Not covered (proposal): while the owner still holds extra tokens the desk's row stays open, and a desk market sell uses hold_amount.

**Build: `yc_variants.py` (PAPER ONLY).** Four books in one engine: YC Control (original rules re-run here), YC Moderate, YC Aggressive, YC Extended Window.
- PAPER_ONLY module constant + `paper_guard()` (also requires young_coin.PAPER_ONLY) in __init__, loop, open, close. Imports no trader / GMGN / secrets; never touches ctx.gmgn or ctx.yc_live. Tests: source scan, flag-flip raises, end-to-end runs with a ctx whose gmgn / yc_live raise on any access; zero gmgn_orders / positions / ypc_orders rows.
- Same as young_coin.py: flags, constant-product fill read 10 s after the signal + slippage allowance + 1% + fixed SOL fee, 4% fill guard, tp12 / tp20 books, -40% stop 60 s, -60% floor, 120 min hold, max 3 open per book, -$100 daily kill per book. Plus the live pre-buy guards that need no order: desk block list, DexScreener pair with liquidity > $0, DexScreener vs pool ≤ gmgn.max_dex_pool_diff_pct, Jupiter sell-back ≥ desk.min_roundtrip_pct.
- One entry per coin per variant; headline = tp12 book in unique coins at a realistic $10 (same fill model at $10 + 0.00203928 SOL rent); tp20 and $100 in small print. Tables `yv_evals` (per variant per coin: state watching / bought / rejected, last + first reason, reason counts) and `yv_orders`.
- API budget: one batched getMultipleAccounts per 15 s tick for every watched pool (+ mint accounts for flags, cached 120 s), one pool describe per new coin, GeckoTerminal ≤ 4/min of its own (never within 3 s of Young Coin's call, 60 s cache per pool), DexScreener m5 counts batched as fallback, DexScreener + Jupiter only at a buy moment (30 s cache per coin). No GMGN call of any kind.
- App: Young Coin tab, "Young Coin variants" card list under the paper books: unique buys today, $10 net, WR, PF, open / watching, top skips today, all-time in small print. Cache `desk-shell-v75`, `app.js?v=68` (app.css unchanged, v=42).
- Fix during rollout: the first build checked max-open before the 10 s fill lag, so concurrent tasks could overfill a book (one Aggressive tp12 row, So Did Jesus, over the cap). Re-checked at the fill now (test added); the one overfilled paper row was removed while the desk was stopped.

**Restarts.** 10:03:43 AM CT (build) and 10:07:42 AM CT (max-open fix), Dec 4. Before each: only the six frozen Quick Flip bags open (#465, 466, 468, 469, 471, 478, untouched), no Young Coin position or candidate in its window, ≥ 3 min since the previous start (previous 10:20:29 PM CT Dec 3). Live YC config diffed before / after: all 19 yc.* and guard settings identical; young_coin.py, young_coin_live.py, yc_checks.py, strat_f.py, config.py, gmgn_trader.py, buy_guard.py hashes identical. desk, desk-txpilot (D163), desk-research (D164), desk-shadow active. No gmgn_orders rows from the variants.
Tests: new 15 pass; full suite 1069 passed / 10 failed, the same 10 that fail on the unchanged code (clock / stale cache).
Backups: `data/desk_pre_d165_20261204_100258.db`, `data/code_backup_pre_d165_20261204_100258.tgz`, `data/desk_pre_d165b_20261204_100717.db`, `data/code_backup_pre_d165b_20261204_100717.tgz` (integrity ok; exclude .secrets/.local, data, logs, .venv).
**Rollback:** `meta yv_off = true` stops the variants (paper); or revert the commit and restart under the rules. Nothing in the live path reads yv_*.

## DECISION 166 — Raise YC Aggressive paper max-open from 3 to 8 (owner t918s3493, 2026-12-04)
**Owner OK (widget t918s3493):** "Raise YC Aggressive's open-trade limit". The other t918 proposals (Jupiter price check, sell-only-desk-share) were not approved and were not built.

**Value: 8 open per book, YC Aggressive only.** Control, Moderate and Extended stay at 3. Live Young Coin (`yc.max_open`, the original paper books in young_coin.py) is unchanged. The paper lock is unchanged.

Why 8, not 10:
- Under the old cap of 3, Aggressive filled every tp12 slot almost immediately (8 unique paper buys in the first 12 minutes, then waited on exits). The cap was the bottleneck.
- The 5–15 unique trades/day target is not slot-limited at 8: even with a 30-minute average hold, 8 slots can cycle far more than 15 unique coins a day if coins qualify. Qualifying coins, not the cap, will be the limit.
- Watch load: `watch_once` already batches every open pool into one getMultipleAccounts (100-account pages). 8 Aggressive mints + up to 3×3 from the other variants is still one RPC call. The 15-second tick already watches more in-window candidates (Extended was watching 16–21 coins) than 8 extra open positions add.
- API budget unchanged: GeckoTerminal still ≤ 4/min with a 60 s cache and 3 s spacing from Young Coin's own call; DexScreener and Jupiter only at a buy, 30 s cache; no GMGN. The only 429s since the variants started were in the 10:07 AM restart burst.
- Paper notional at 8 open × $100 × 2 books = $1,600, no real money. Daily kill stays −$100 per book.
- 8 is the conservative end of the 8–10 range the owner named; it can be raised later without a restart (below).

**What changed.** `yc_variants.py`: `VARIANTS["agg"]["max_open"] = 8`; `max_open(c, v)` is the cap used by `books_blocked` and the scorecard. Defaults: Aggressive 8, everyone else `young_coin.MAX_OPEN` (3). Hot-settable: db meta `yv_max_open = {"agg": 10}` overrides one variant without a restart (clamped 1–30). The app's Young Coin tab now shows `open/maxOpen` on each variant row. Cache `desk-shell-v76`, `app.js?v=69` (app.css unchanged, v=42). Tests: cap is 8 / others 3, meta override, clamp, max-open recheck uses the Aggressive cap. PAPER_ONLY and `paper_guard()` unchanged.

**Restart.** 10:18:06 AM CT Dec 4 (last restart was DECISION 165 at 10:07:42 AM CT, 10 min gap). Idle except the six sell-frozen Quick Flip bags (#465, 466, 468, 469, 471, 478, untouched); no live Young Coin position or candidate in its window; no original paper YC position open. Live YC config diffed before / after: all 19 yc.* and guard settings identical; young_coin.py, young_coin_live.py, yc_checks.py, strat_f.py, config.py, gmgn_trader.py, buy_guard.py hashes identical. desk, desk-txpilot (D163), desk-research (D164), desk-shadow active. No gmgn_orders rows from the variants. After restart: Aggressive maxOpen 8 in effect, Control / Moderate / Extended still 3, PAPER_ONLY true.
Tests: tests/test_yc_variants.py 13 passed (2 new).

Backups: `data/desk_pre_d166_20261204_101740.db` (integrity ok), `data/code_backup_pre_d166_20261204_101740.tgz` (excludes .secrets/.local, data, logs, .venv).
**Rollback:** `UPDATE meta` / set `yv_max_open = {"agg": 3}` (hot, no restart) or revert the commit and restart under the rules. Nothing in the live path reads this.

## DECISION 167 — YC Aggressive LIVE next to live Young Coin + Young Coin watch-list fix (owner t920u, t923u/t924u/t925u, 2026-12-04)
**Owner command (t920u):** "Put aggressive live next to yc and make sure to add it to the app". Owner was told first: the backtest says Young-Coin-style entries lose at $10 once a rug hits and Aggressive had ~18 min of paper history; owner's call.
**Owner bug (t923u / t924u / t925u):** "After it buys a coin it stays in the scanner... it stays at the top where the ones it's watching close should be" / "it still shows coins it bought and sold yesterday".

**YC Aggressive LIVE (`yc_aggressive_live.py`, a_kind `yca`, Inst `strat_f.YCA`, settings `yca.*`).**
- Entry = the paper YC Aggressive gate (yc_variants.py, DECISION 165/166): 2–10 min after a pump.fun → PumpSwap migration, no desk surge needed, on-chain liquidity ≥ $20k, buy share ≥ 50%, mint + freeze revoked, top10 / bundles / dev limits when known. When the gate passes, `yc_variants.handoff()` makes one sync call to `ctx.yca_signal` (set in main.py); the paper module still places nothing (PAPER_ONLY, source-scan test unchanged and passing).
- Buy path = live Young Coin's exactly: `GmgnTrader.f_buy(inst='yca')` → already-held (one live position per coin, any strategy) / shared 24 h re-buy block (now includes 'yca'), its own daily loss kill, desk block list (Fluxbeam / blocked creators), GMGN rate gate, DexScreener-vs-pool gate, 4% entry-slip guard, caps, Jupiter sell-quote round trip ≥ desk.min_roundtrip_pct (fail closed), then the swap with resting GMGN TP +12% and −60% loss_stop. Exits in trail_once like every F_KINDS row: TP12 desk backup, −40% stop confirmed 60 s, −60% GMGN backstop, 120 min max hold. Owner-sell attribution fix (chain.own_sells, DECISION 165) applies (chain.result runs on every row's close).
- Extra per-coin dedupe in the module: never a coin YC Aggressive traded live (any day), never a coin live Young Coin traded or holds; DexScreener liquidity $0 or no pair = skip. A coin the gate re-passes inside its window may be retried (max 6, never while a try is in flight, never after a buy, a held coin or a failed/unknown swap). One skip push per coin.
- Settings (force=True, source "owner-chat t920u (DECISION 167)"): yca.enabled true, yca.mode LIVE, trade/max/min ticket $10, max_open 8, max_loss_usd $50 (8 AM CT), min_liq $20k, tp 12%, stop 40% / 60 s, backstop 60%, max hold 120 min, entry slip 4%, swap slippage 5%, dip_reserve $200 (same as live YC). Code defaults are OFF/PAPER. All yca.* protected; yca.enabled hot-loaded (off switch).
- Open cap 8 (the paper value): real wallet JAP5hC5…zC2 read on-chain 10:26 and 10:40 AM CT = 3.253812 SOL (~$209 at $64.34). 8 × ~$10.3 all-in (ticket + 1% fee + priority + 0.00204 SOL rent) ≈ 1.28 SOL, so the wallet covers 8. The binding limit is the $200 Hot Dip / Wide Dip reserve copied from live YC: at this balance a $10 buy would leave ~$198.5, so YC Aggressive (and live Young Coin) refuse until the free wallet is above ~$210. First live decision 10:38 AM CT (miao biao): refused for exactly that, no order (gmgn_orders #491 refused, no swap).
- GMGN rate gate: same client and the same global Gate (leaky bucket, buy_blocked before every buy); no new GMGN calls outside f_buy / exits. Signal-side reads are the paper engine's existing batched RPC + DexScreener + one Jupiter quote per attempt.
- Labels / notifications: kind `strat_yca`; push opens #/yca; headlines "YC Aggressive: bought … / sold … / skipped …" (f_label, fmt_push), daily kill "YC Aggressive: daily loss limit hit"; notif_label knows the label (never muted, Telegram passes it through). Live push first, Telegram backup (unchanged notifier).
- Accounting: 'yca' added to every A / A2 exclusion list (gmgn_trader SQL_KIND, open_cost, a_kill, pnl_since, publisher), STRATEGIES / share key / caps / F_KINDS / F_REASONS / EXIT_LABEL, sell_guard and qf_checks labels, publisher badge "YC Aggressive · LIVE".
- App: new bottom-nav tab "YC Agg" (#/yca) with the LIVE badge from ypc.json `ycaBook`; page = today P&L (8 AM CT) with all-time small print, open / max, loss-limit status, dip reserve, open, watching now (2–10 min window, never a traded coin), closed, recent skips; Wallet tab card next to Young Coin. Cache desk-shell-v77, app.js?v=70 (app.css unchanged v=42). The paper YC Aggressive variant keeps running.

**Watch-list bug (cause and fix).** Cause: `yc_checks.feed()` ranked every row with state "bought" first (rank 0) and read the last 30 live decisions / 120 paper evals with no age limit, so every coin Young Coin ever bought (QC, Emmy, MEEBO, open or sold, any day) stayed pinned at the top of the checklist; `near` also counted bought rows. Fix: feed keeps only decisions from the last 15 min whose coin migrated < 15 min ago, drops every coin bought by live YC or YC Aggressive (open or closed, any day; `traded_mints`), `watching()` skips traded coins, `near` = live stops only; the app also filters bought / held coins out of the list. YC Aggressive's list comes from yv_evals 'watching' inside its 10-min window, minus traded / held coins. The paper variants' "watching" count now ignores expired rows (migrated before the variant's window end).

**Restart.** 10:37:42 AM CT Dec 4 (previous 10:18:06 AM CT, 19.6 min). Before: only the six sell-frozen Quick Flip bags (#465, 466, 468, 469, 471, 478, untouched); nothing submitting / pending / exiting; no surged graduate in YC's 8-min window; files re-read (hash-identical to the copies edited). Live YC config diffed before / after: all 45 yc.* effective values + 8 guard settings (desk.blocked_pools, blocked_creators, min_roundtrip_pct, roundtrip_timeout_s, near_ath_skip_pct, gmgn.max_dex_pool_diff_pct, sol_reserve, gmgn.enabled) identical, 15 yc overrides unchanged; young_coin.py, young_coin_live.py, buy_guard.py, chain.py hashes identical. desk, desk-shadow, desk-txpilot (D163), desk-research (D164) active. After: YC Aggressive LIVE and evaluating, no gmgn_orders row except the one refusal, no errors from the new code.
Tests: tests/test_yc_aggressive_live.py 17 new (own max-open 8, YC slots separate, dip reserve, own $50 kill separate from YC both ways, kill headline, f_buy inst yca once per coin, never a YC-traded / held coin, never its own closed coin, capped retries, drained pool, off = no order, window expiry, paper hand-off sync + failure-safe, labels / push format, scorecard + watch list); test_yc_checks +1 (bought, sold-yesterday and stale coins leave the list). YC suites 78 passed. Full suite 1090 passed / 10 failed: the same 9 that fail on the unchanged code (clock / stale cache) + test_strat_b_gta kill-switch, which fails only in the staging copy (needs data/presets, excluded from the copy) and passes in /opt/desk.
Backups: `data/desk_pre_d167_20261204_103700.db` (integrity ok), `data/code_backup_pre_d167_20261204_103700.tgz` (excludes .secrets/.local, data, logs, .venv).
**Rollback:** `yca enabled off` (force, hot-loaded) stops new YC Aggressive buys at once; open positions keep their exits. Full: revert the commit and restart under the rules.

## DECISION 168 — Lower the Hot Dip / Wide Dip wallet reserve for live Young Coin and YC Aggressive from $200 to $100 (owner t925s3525 / t925s3528, 2026-12-04)
Why: at 3.253812 SOL on-chain (~$209) the $200 reserve refused every live Young Coin and YC Aggressive buy (gmgn_orders #491–#502, all "keeping $200 … would leave ~$198"). Owner chose "Lower the reserve to $100".
Change (only this): `yc.dip_reserve_usd` 200 → 100 and `yca.dip_reserve_usd` 200 → 100, set with force, source "owner-chat t925s3528 (DECISION 168)". config.py defaults moved to 100 to match. `qf.dip_reserve_usd` (Quick Flip, $200) and every other setting untouched.
Restart: both keys are protected and not hot-loaded, so the desk was restarted at 10:56:21 AM CT (previous 10:37:42; >3 min). Before: only the frozen bags #465/466/468/469/471/478 open, nothing submitting/pending/exiting.
Check: real wallet 3.253812 SOL at $64.20 → $208.57 free after the fee reserve; one $10 buy (0.160621 SOL with fees) leaves $198.26 ≥ $100, so it passes; about 10 $10 tickets fit before the reserve (shared by both strategies; caps stay YC 3 open, YCA 8 open). No test order placed.
App: no web change; the YC Agg page reads dipReserveUsd from the feed and now shows $100.
Tests: test_yc_aggressive_live default check → 100 (yc + yca), reserve test pinned to an explicit $200, new test that a $10 buy passes the $100 reserve for YC and YCA; test_yc_checks live-settings tuple → 100. YC + Quick Flip suites 85 passed.
Backups: `data/desk_pre_d168_20261204_105452.db` (integrity ok), `data/code_backup_pre_d168_20261204_105452.tgz`.
**Rollback:** set both keys back to 200 (force) and restart under the rules.

## DECISION 169 — Pause YC Aggressive LIVE new buys (owner t925s3537, 2026-12-04)
`yca.enabled` true → false (force, source "owner-chat t925s3537"), hot-loaded at 11:04:48 AM CT, no restart (heartbeat "off" at 11:05:30). Entries are gated on yca.enabled in YCALive.signal(), GmgnTrader.f_buy and the live_buy last check; exits are not: trail_once takes every open LIVE gmgn_orders row and runs strat_f.exit_check (stop / TP / max hold) with no enabled check, and the GMGN resting exits stay. Paper YC Aggressive, live Young Coin and every other setting unchanged. The app reads ycaBook.enabled, so the YC Agg tab, page and card show OFF.
Why: all four live YC Aggressive buys after D168 lost their pool within minutes (#503 SANTA RAMPAGE, #504 American Crypto Reserve, #505 G0TF, #506 Jensen Huang Coin, bought 10:58–11:04 AM CT; GMGN "little pool hit" / "no route", DexScreener liquidity ~$0). Desk keeps retrying / freezes per its sell-fail rules; nothing sold by hand.
**Undo:** `yca enabled on` (force, hot-loaded).

## DECISION 170 — Copy A7NPQ: live copy trade of wallet A7NPQ…vANf (owner t938u, t939u, t940u, t945u, t946u/t947u, 2026-12-04)

Owner: "Just make a copy trade of that wallet and send it live but scale the buys down a bit"; "How fast are we"; protections list (t945u "Make the changes under number 4"); "Make sure to add it to desk app".
Wallet A7NPQHU5fUhBmXjgr2worNKhnbnjekwhFFxzUVb9vANf (public). Research: /workspace/stopbt/wallet_A7NPQ/NOTES.md (profile: ~13 buys/h, median hold 20 s, 25% of round trips <=4 s, pump.fun bonding-curve heavy, routed through a pro bot router; profitable but fast).
- New module `copy_a7nq.py` (CopyQ, a_kind 'cpy', inst CPY in strat_f.py, label "Copy A7NPQ", push kind strat_cpy). Own detection: public-RPC websocket logsSubscribe (mentions wallet) + getSignaturesForAddress poll every 3 s as fallback (first to see a signature wins). No paid API (Helius not used). Tx classified with copytrade.classify.
- Buy = only HIS first buy of a coin (pre-balance 0; adds ignored). Size = cpy.pct 1% of his SOL spend in USD, clamped $3..$8 (cpy.min_usd/max_usd, also never above cpy.trade_usd 8); depends on nothing else: no compounding, no scale-up after wins (t945u #5). Goes through GmgnTrader.f_buy(inst='cpy') = the live Young Coin buy path: one position per coin across strategies, 24 h shared re-buy block, blocked pools/creators, GMGN rate gate, DexScreener-vs-pool gap, 4% price guard vs the price read at detection, Jupiter sell-back check, caps, $100 dip reserve (cpy.dip_reserve_usd), max 5 open, detect-lag cap 30 s from his block time (cpy.max_detect_lag_s).
- t945u protections, all checked at the last moment before the swap (GmgnTrader._f_buy -> copy_a7nq.pre_submit): (1) target exited: his sell already seen, or his token balance fell >= 5% since his buy (cpy.exit_check) -> skip 'target exited'; (2) our expected fill (the fresh pool read) > cpy.max_above_his_pct (5%) over HIS purchase price (his SOL/tokens from his tx) -> skip; (3) every skip, for any reason, goes to table cpy_missed and is followed 60 min via DexScreener (max/min vs entry reference, what mirroring his exit would have netted after costs); count + averages in the app; (4) cpy.max_total_loss_usd $25 ALL-TIME realized loss cap (strat_f.cpy_total_block in buy_block, and the module's 30 s loop flips cpy.enabled false with source "owner-chat t945u (total loss cap)" and pushes "Copy A7NPQ: total loss limit hit"); the $25 DAILY cap (cpy.max_loss_usd, 8 AM CT) stays; (5) see sizing above.
- Sells: his sell of >= cpy.mirror_min_frac (5%) of a coin we hold = FULL exit through desk_sell reason 'cpy mirror' (proportional pieces are not economic at $3-$8: fixed fees per swap > the saving). A sell that arrives while our buy is in flight exits when the buy fills. Backstops (strat_f.exit_check): -40% confirmed 60 s, GMGN -60% loss_stop, 120 min max hold; NO take-profit (cpy.no_tp, no resting profit_stop).
- Latency (t940u): table cpy_timing logs for every copied or skipped buy and every sell: his tx block time + slot -> our detection -> tx read -> GMGN order submit -> our tx landing time + slot, and the detection route (ws / poll). Median and p90 are in the app (cpyBook.timing) and the heartbeat. Block time has 1 s resolution.
- Settings (protected, force=True, source "owner-chat t945u (DECISION 170)"; cpy.enabled hot-loaded, alias 'copy enabled'): cpy.enabled true, cpy.mode LIVE, cpy.wallet, cpy.pct 1, cpy.min_usd 3, cpy.max_usd 8, cpy.trade_usd 8, cpy.max_open 5, cpy.max_loss_usd 25, cpy.max_total_loss_usd 25, cpy.max_above_his_pct 5, cpy.exit_check on, cpy.no_tp on, cpy.dip_reserve_usd 100, cpy.stop_pct 40 / 60 s, cpy.backstop_pct 60, cpy.max_hold_min 120. Code defaults are OFF / PAPER. No other strategy's setting changed; the old copy.* engine (copy.wallet empty) is untouched.
- App: bottom tab "Copy" (LIVE badge) + card on the Wallet tab: today's P&L (8 AM CT) with all-time in small print, open / closed, skips, missed copies, daily + total cap status, on/off, median / p90 latency, latest timings. Cache desk-shell-v78, app.js?v=71.
- Notifications start "Copy A7NPQ" (bought / sold / skipped / total loss limit hit), live push + Telegram.
- Tests: tests/test_copy_a7nq.py (15). Full suite: same 10 pre-existing failures as before, +15 passes.
- Files: copy_a7nq.py (new), strat_f.py, config.py, agents/gmgn_trader.py, main.py, publisher.py, notif_label.py, webpush.py, pnl_since.py, a_kill.py, qf_checks.py, sell_guard.py, web/app.js, web/index.html, web/sw.js, tests/test_copy_a7nq.py. The Nov 30 uncommitted edits (executor.py, scanner.py, telegram.py, etc.) are left out of the commit.

## DECISION 171 — Copy A7NPQ at a fixed $50 ticket, $75 daily / $100 total loss caps (owner t958u "Yeah go for it", 2026-12-04)
After the $50 rerun (wallet_A7NPQ/NOTES.md, sim50.py). Settings only, no code change (force=True, source "owner-chat t958u (DECISION 171)"): cpy.min_usd 3 -> 50, cpy.max_usd 8 -> 50, cpy.trade_usd 8 -> 50 (fixed $50: clamp min = max, still never scales up), cpy.max_loss_usd 25 -> 75 (daily, 8 AM CT), cpy.max_total_loss_usd 25 -> 100 (all-time, auto-disables). Unchanged: max_open 5, $100 dip reserve, target-exited / 5% guards, -40%/60 s stop, -60% GMGN floor, 120 min max hold. Not hot-loaded: desk restarted 4:59:23 PM CT (idle; frozen bags and #503-#506 untouched; backups desk_pre_d171_20261204_165907.db + data/code_backup_pre_d171_20261204_165907.tar.gz).

## DECISION 172 — Copy A7NPQ reserve lowered to $50 (owner t958s3693, 2026-12-04)
cpy.dip_reserve_usd 100 -> 50 only (force=True, source owner-chat t958s3693 DECISION 172), so a fixed $50 copy buy fits the ~2.37 SOL wallet. Reserves of other strategies unchanged. Settings only; desk restarted when idle (backups desk_pre_d172_20261204_170314.db + data/code_backup_pre_d172_20261204_170314.tar.gz). Also corrects D171 restart time to 4:59:23 PM CT.

## DECISION 173 — Free latency cuts for Copy A7NPQ (and light RPC 429 failover) (owner t971u "Do anything thats free to make it faster", 2026-12-04)
Measured first from live logs/DB (no copy trades yet, cpy_timing empty). Young Coin / YC Aggressive / Wide Dip recent buys already have a tight path once they decide to buy: signal to buy_enter 0.12-0.35 s, pool/SOL/wallet (already parallel, wallet usually cached) 0.09-0.16 s, then Jupiter sell-back + GMGN submit in the same second; order ts to filled_at is 1.73-1.90 s (median ~1.80 s) and is the GMGN send-to-land wait. We cannot cut that last ~1.8 s without a new swap path or paid tips, which were not allowed. Copy was the slow part of detection: one official RPC websocket + a 3 s poll on the same URL, already 429'd at 9:26 PM CT, and serial 0.5 s getTransaction / 1.0 s DexScreener retries. Copy also shared the scanner's 4-slot RPC semaphore.

Code only (no trading-setting changes): several free public RPCs, first-seen wins, rotate/cool 30 s on 429. Copy now opens logsSubscribe on api.mainnet-beta.solana.com and solana-rpc.publicnode.com in parallel (commitment processed, so it can wake ~1 slot earlier; the tx is still read at confirmed before we act). Poll rotates those endpoints; a 429 tries the next immediately. getTransaction races warm endpoints on its own lane (does not wait behind scanner getProgramAccounts). Tx/Dex retries tightened to 0.20 s / 0.35 s. DexScreener and the SOL price run together; Copy's target-exited / 5% guard runs with the Jupiter sell-back quote. Light rpc()/rpc_exit() reads fail over to publicnode on 429 (heavy getProgramAccounts stays on desk.rpc_url).

Ping from the Santa Clara droplet (report only, no migrate): official Solana RPC ~19 ms; publicnode/drpc ~1.3-1.7 ms (HTTP getSlot was still ~70-120 ms official vs ~100-240 ms publicnode, but publicnode was 1 slot ahead in one check). Closest Jito block engines: default/SLC ~23 ms, NY 67 ms, Tokyo 114, Amsterdam/Frankfurt ~135-141 ms. gmgn.ai already ~1.3 ms (anycast). Expected: Copy detection no longer stuck on one 429'ing RPC, typically a fraction of a second to ~1-2 s faster on tx/Dex waits; YC/HD submit-to-land unchanged (~1.8 s). Confirmed after restart: both websockets connected (ws=2/2 live).

Bigger free wins that need the owner's OK (not done): many of this wallet's coins are still on a pump.fun bonding curve with no DexScreener pair, so Copy waits then skips — using the pool accounts in his tx for the price check would be faster and would copy more coins, but that leaves the shared YC DexScreener safety path. A paid RPC (Helius etc.), higher tips, a direct-signing path around GMGN, or moving the droplet were all out of scope.

Deploy: settings unchanged. Tests: 18 copy tests passed; full suite 10 failed, 1127 passed (same 10 pre-existing failures). Restarted 10:03:44 PM CT when idle (open bags #465/466/468/469/471/478, #503-#506, and live Hot Dip #510 untouched; nothing submitting/pending/exiting). Backups desk_pre_d173_20261204_220340.db + data/code_backup_pre_d173_20261204_220340.tar.gz.

## DECISION 174 — Live Young Coin skips the DexScreener-vs-pool gap check, like original paper (owner t973u, 2026-12-04)
Owner t973u: "See what blocked the live ones buys and make it exactly the same as the paper one"; t974u: change without buying data is fine. Original paper and live already share the same entry filters; the only live gate that blocked an original-paper buy today was DexScreener vs the on-chain pool (`gmgn.max_dex_pool_diff_pct=30`): DacityCoin 49% at 1:07 AM CT and So Did Jesus 39% at 6:56 PM CT. Both paper-TPd, with on-chain fills only ~1% over the signal. Other paper-tab fills (Moderate / Aggressive / Extended / later Control re-reads) were not in scope; patch 002 (Dex pair / sell-quote) and turning YCA live on were left for the owner to decide.

Code + one new protected setting (force=True, source "owner-chat t973u (DECISION 174)"): `yc.max_dex_pool_diff_pct` default 0 (off). `_dex_pool_gate` / `_gate_res` use that limit only when `a_kind='yc'`. `gmgn.max_dex_pool_diff_pct=30` is unchanged for Hot Dip, Wide Dip, YCA, Copy, and Strat A/B. Size, daily caps, reserve, GMGN rate gate, frozen bags, sell guard, and yca.enabled (off) were not changed. No paid data.

Deploy: desk restarted 10:12:53 PM CT when idle (open bags #465/466/468/469/471/478, #503-#506, and live Hot Dip #510 untouched; nothing submitting/pending/exiting; 9+ min after D173 at 10:03:44 PM CT). All four services active (desk, desk-txpilot, desk-research, desk-shadow). Setting read back: yc.max_dex_pool_diff_pct=0, gmgn.max_dex_pool_diff_pct=30, yca.enabled=false, yc.enabled=true / LIVE. Tests: tests/test_dex_pool_gate.py 11 passed (3 new); full suite 9 failed, 1113 passed (the same pre-existing clock / stale-cache failures, historically 9 or 10; none from this change). Backups desk_pre_d174_20261204_220756.db + data/code_backup_pre_d174_20261204_220756.tar.gz.

## DECISION 175 — Copy A7NPQ prices coins from the chain, not DexScreener (owner t982u, 2026-12-05)
Owner t982u: "Yeah do that it keeps skipping cause dex can't get price". All 6 Copy signals so far were skipped with "no DexScreener pair (cannot check price / liquidity)" (pump.fun curve coins DexScreener had not listed yet); 0 bought.

Code only, no setting changes. New cpy_price.py: the pool is found from the pool-program accounts in his own buy tx (pump.fun curve / PumpSwap / Raydium / Orca / Meteora via poolprice.py), read with free-RPC getMultipleAccounts (chunks of 10: publicnode rejects more). Gives current USD price, liquidity (~2x quote side, like Dex) and market cap; HIS price = the pool's own balance change in that tx (no fee/rent/tip noise). copy_a7nq.on_buy uses that for the price guard, signal row and f_buy price/liq/mc; DexScreener is only the fallback when no supported pool is found, and if neither gives a price the skip says so (new reason). pre_submit re-reads the same pool on chain right before the swap for the "more than 5% above his price" check (runs beside the Jupiter sell-back quote, no added latency). _dex_pool_gate returns early for a_kind cpy (no Dex-vs-pool gate for Copy). Exit-side prices already use the pool feed first. Size, caps, reserve, 5% limit, mirror-sell, YC, Hot Dip, old copy.* engine unchanged. No paid data, no new settings.

Deploy: tests 5 new + 61 copy tests pass; full suite 9 failed / 1118 passed (the same 9 fail without this change). Backups desk_pre_d175_20261205_021112.db and /root/code_pre_d175_20261205_021112.tgz. Replay of the 3 latest skipped txs found the pump curve and priced each (his price, current price, liquidity, market cap). Restarted 2:12 AM CT when idle (only frozen bags #465/466/468/469/471/478 and #503-#506 open; nothing pending/exiting; no Copy trade in the last 90 s).

## DECISION 176 — Turn off live Young Coin buying and hide idle strategies in the app (owner t983u, 2026-12-05)
Owner t983u (2:50 AM CT): "Let's shut off yc and hide everything we're not running from the app".

yc.enabled set False with force=True, source "owner-chat t983u". The off switch is hot-loaded (DECISION 156), so the desk was not restarted. Copy A7NPQ, Wide Dip, Hot Dip, and every other setting were left alone. Young Coin paper engines (young_coin / yc_variants) were left running in the background; they only feed the now-hidden Young Coin tab. New live YC buys stop. Open YC bags keep their normal exits (gmgn_trader watch uses strat_f.exit_check and does not look at yc.enabled). No bag was sold or touched.

App (desk-shell-v79 / app.js?v=72): tabs, wallet strategy cards, and notification categories for a strategy that is not live are hidden, not deleted. Turning the strategy back on brings the tab back. Wallet card, daily profit (8 AM CT) on the running strategy cards, and the small all-time total stay. Open and frozen bags from hidden strategies (Quick Flip, YC Aggressive, the open Young Coin bag) still list on the Wallet tab so they remain visible. Old #/ links to a hidden tab still open it.

Running after this: Copy A7NPQ LIVE, Hot Dip LIVE, Wide Dip LIVE. Hidden: Young Coin (just turned off), YC Aggressive (already off), Quick Flip (already off), Strat A2.0 and B2.0 (already hidden). No desk restart.

Backup: desk_pre_d176_20261205_025424.db. Setting hot-loaded 2:54 AM CT.

## DECISION 177 — Copy A7NPQ reserve $0 so it can use the wallet (owner t985u, 2026-12-05)
Owner t985u + widget: "Keep $50 trades and drop the copy reserve to $0" (Young Coin is off, so Copy gets the wallet).

cpy.dip_reserve_usd set 50 -> 0 with force=True, source "owner-chat t985u". Copy tickets stay $50 (cpy.min_usd / cpy.max_usd). Daily loss cap $75 and all-time cap $100, cpy.max_open 5, and Young Coin / YC Aggressive / Hot Dip / Wide Dip reserves were not changed. The $0 copy reserve is not hot-loaded (only cpy.enabled is), so the desk was restarted after Copy #513 had already closed (cpy mirror) and nothing was submitting, pending, or exiting. Frozen bags #465/466/468/469/471/478 and #503-#506, and open Young Coin #514, were left untouched.

A separate fee buffer remains: gmgn.sol_reserve = 0.005 SOL, subtracted from the wallet before any buy (plus buy fees, 1% GMGN, tip, and rent). No new buffer was added.

Backups: desk_pre_d177_20261205_030746.db and /root/code_pre_d177_20261205_030746.tgz. Restarted 3:09:10 AM CT.

## DECISION 178 — Copy engine can follow two wallets; 6WoM added, shipped OFF (owner t993u, 2026-12-05)

Owner t988u/t989u/t990u-t992u/t993u: add a second wallet to the live copy, "send it live with the other one"; the first address given (Fpf2DJPM…) was wrong and was dropped. The wallet is **6WoMtMsBNppeSo9xBz6k7XiETEmyyLoPMF5sZDr36ruJ** ("Copy 6WoM"). Standing order from the owner's message chain: if the backtest shows it clearly losing, build it but do NOT flip it live and report first.

**Backtest (research, free RPC, strict method: $50 tickets, next-bar entry, H4/M4/S30 fills, curve price impact, GMGN 1% + 1.25% curve fee per side, real sells as exits, −40%/60 s, −60% floor, 120 min, rugs ~95%).** The wallet is a **pump.fun token deployer**, not a trader: in 23 h it had 2 round trips (EDhkfx, CBMp3x), each a ~7 SOL dev-buy inside the coin's own create tx, then dumped in 12–16 chunks through a router within 2–60 s (~0.1 trades/h, ~$400 a buy, hold 2–3 s to first sell). His first ≥5% sell lands 1.6–2.4 s after the create, before any copy can fill (our detect ~1.2 s + H4 4 s). Live rules (5% guard + target-exited check): **n=0 trades of 2** (guard skips 1, exited skips 1); no guard: n=0 (both exited). With every check removed, both enter after his dump: −37% and −19% (total −$28, median −28%, win 0%, max drawdown −$28, S30 −$10.5); even with zero fees both lose. n=2 is far too small for statistics, but the structure (he exits before we can enter) makes it uncopyable at our latency, so it is shipped **OFF**.

**Engine:** one `CopyQ` per wallet (`copy_a7nq.CopyQ(slot=1|2)`, slot 2 = `cpy.wallet2`, task `copy_w2`). Both write the one a_kind 'cpy' book, so cpy.max_open 5, the daily $75 and all-time $100 loss caps, the pool-wide checks and the one-position-per-coin rule are **shared across both wallets** (nothing raised). Each order records walletSlot/walletLabel in f_info; a wallet's sells only exit coins that wallet bought (open_row filter + firsts ownership); pre_submit (target-exited and the 5% guard, on-chain pricing) is dispatched to the wallet that made the buy. Slot 2 opens its own websocket on every free RPC plus a poll on cpy.wallet2 only while `cpy.wallet2_on` is true (new protected setting, default false, hot-loaded: flipping it needs no restart; it also needs cpy.enabled + LIVE). Notifications and the app name the wallet: "Copy A7NPQ:" / "Copy 6WoM:" headlines and sell/stop texts (strat_f.label_of / row_label, gmgn_trader f_row_label, notif_label), per-row wallet badge and "Wallets … ON/OFF" line in the Copy page, title "Copy A7NPQ" or "Copy A7NPQ + 6WoM", cpy_timing.wallet column. Stop text "Copy A7NPQ stop" -> "copy stop".

Not changed: A7NPQ behaviour, any cap, mode, ticket, guard, backstop. Tests: 8 new (tests/test_copy_a7nq.py). The 10 failing tests in the suite fail identically without this change. To turn wallet 2 on later: owner command `cpy.wallet2_on true` (force, source owner-chat tNNNu).

## DECISION 179 — Copy pricing: curve his_px from the trade log; Jupiter when the pool isn't SOL (owner t1000u, 2026-12-05)

Owner t997u audited the 5% guard premiums; t1000u / t1002u approved two measurement fixes. The 5% limit is unchanged. No settings changed.

1. **Curve his_px.** `cpy_price.exec_price` now prefers the pump.fun TradeEvent `sol_amount` / `token_amount` from the buy tx log (the official curve trade size). The curve account's lamport change is a constant 0.775% high because 77.5 bps of fees stay on the account; if the log is missing, that delta is divided by 1.00775. This removes a 0.775% lenient bias in the 5% guard.

2. **No DexScreener fallback for the guard.** When cpy_price cannot price the pool (non-SOL quote such as wBTC 3NZ9JM, or no supported pool), his price is SOL spent / tokens received from his tx, and our price is a free Jupiter SOL→mint quote at the ticket size, started in `pre_submit` alongside the target-exited balance read (`pre_submit` already overlaps the Jupiter sell-back, so no added latency). If either price is missing, the copy is skipped with a clear reason. `pxSrc` is `chain` / `chain-fresh` or `jupiter`. DexScreener is not used for the guard (it was stale on #513 / #515 and sat before his impact).

Size, caps, reserve, 5% limit, mirror-sell, YC, Hot Dip, Wide Dip, and wallet 2 (still shipped OFF) were not changed. No paid data, no test orders, no new settings.

Tests: 8 new in `tests/test_copy_a7nq.py`; 38 passed in that file.

Deploy: backups `desk_pre_d179_20261205_142843.db` and `/root/code_pre_d179_20261205_142843.tgz` (git archive of HEAD). Restarted 2:29:02 PM CT when idle (frozen bags #465/466/468/469/471/478 and #503–#506, and open Young Coin #514, left untouched; no open / pending / exiting copy; 3+ min after D178 at 1:39:20 PM CT).

## DECISION 180 — Copy slot 2 live on ENGkTt… (owner t1003u, 2026-12-05)

Owner t1003u: "Ik I dont have much usage so this wallet live ENGkTtUanFtqD5avHk5jJARwZNz5DX1AZ8TGQqASw8CT". No research or backtest was run; this is on the owner's call.

cpy.wallet2 set 6WoMtMsBNppeSo9xBz6k7XiETEmyyLoPMF5sZDr36ruJ -> ENGkTtUanFtqD5avHk5jJARwZNz5DX1AZ8TGQqASw8CT and cpy.wallet2_on set False -> True, both with force=True, source "owner-chat t1003u". Slot 1 (A7NPQ) is unchanged. Shared caps stay: $50 tickets (cpy.min_usd / cpy.max_usd / cpy.trade_usd), 5% guard, daily $75 and all-time $100 loss caps, cpy.max_open 5, cpy.dip_reserve_usd $0. YC and YCA stay off.

cpy.wallet2_on is hot-loaded, but cpy.wallet2 is protected and not hot-loaded (the websocket subscribes to the address held in memory). The desk was stopped first so turning wallet2_on on could not start detection on the old 6WoM address, then both settings were written, then the desk was started.

Deploy: backups `/root/desk_pre_d180_20261205_165057.db` and `/root/code_pre_d180_20261205_165057.tgz` (git archive of HEAD). Restarted 4:50:58 PM CT when idle (frozen bags #465/466/468/469/471/478 and #503–#506, open Young Coin #514, and open Wide Dip #522 Memestonk, left untouched; nothing pending/exiting/buying/selling; 3+ min after D179 at 2:29:02 PM CT).

Verified: copy_w2 "wallet 2 detection started ENGkTtUa" at 4:51:00 PM CT and websockets connected to that wallet on api.mainnet-beta.solana.com and solana-rpc.publicnode.com; copy_a7nq "ws connected A7NPQHU5" on the same RPCs at 4:51:00–4:51:01 PM CT.

## DECISION 181 — Copy all-time loss cap off, copy re-enabled (owner t1007s3877, 2026-12-07)

The all-time copy cap ($100) tripped at 8:36 AM CT and turned copy off; the owner meant to keep only the daily cap. cpy.max_total_loss_usd 100 -> 0 (off) and cpy.enabled -> True, force=True, source "owner-chat t1007s3877". The $75 daily cap (cpy.max_loss_usd, resets 8 AM CT) is unchanged. Restarted 8:39 AM CT. Backup `/root/desk_pre_d181_20261207_083902.db`.

## DECISION 182 — GMGN SOL fee reserve 0.005 -> 0.02 SOL (owner t1012u, 2026-12-07)

#558 3hwCMy got stuck in exiting because the wallet had no SOL left for fees. gmgn.sol_reserve 0.005 -> 0.02 SOL, force=True, source "owner-chat t1012u", about 9:14 AM CT. Hot-loaded, so no restart.

## DECISION 183 — Copy follows a list of 7 wallets via cpy.wallets (owner t1020u, 2026-12-07)

The owner replaced A7NPQ (slot 1) and ENGkTt… (slot 2) with 7 wallets: AqD21n96vWj6AY3yJHzXnaohoi1FyyKkcWVYwBTSwndM, 4fZFcK8ms3bFMpo1ACzEUz8bH741fQW4zhAMGd5yZMHu, 7mZzd7cC4YEz4dsTMAmAsx5LuJ3giN4ywxytxN1b1t8o, BUNCsjq3mTPho1cnBqsz8F3tZNRewhJft5oD38m1rsEP, BNnN2MqfWLvgThYBsv6v8JQaYZXYKYahC5YCy27Ct1cX, Gmjvdkz2C5oMnYVEQFefnnFavEy9Ae7TrLyR5nq3LXyK, 6WoMtMsBNppeSo9xBz6k7XiETEmyyLoPMF5sZDr36ruJ.

New protected setting cpy.wallets (comma-separated, read once at startup, so changing it needs a restart). When it is non-empty it replaces cpy.wallet / cpy.wallet2 / cpy.wallet2_on, which are left as they were and are ignored. main.py builds one CopyQ per listed wallet: slots 1–7, jobs copy_a7nq (slot 1) and copy_w2…copy_w7, labels "Copy AqD2", "Copy 4fZF", "Copy 7mZz", "Copy BUNC", "Copy BNnN", "Copy Gmjv", "Copy 6WoM". Each buy records f_info walletSrc (the full address), and a wallet's mirror sell only exits rows with its own walletSrc. gmgn_trader routes pre_submit by walletSlot through ctx.copy_by_slot. All caps are unchanged and shared: $50 tickets, max_open 5, $75 daily cap, all-time cap off, 5% guard, min_usd / min_sol, stop / max hold / mirror.

Pacing: there is ONE websocket per RPC (desk.rpc_url + publicnode), and slot 1 runs it as a hub carrying 7 logsSubscribe calls. That is the same number of connections as the old single wallet and fewer than the old two. Each wallet polls getSignaturesForAddress every cpy.poll_s × 7/2 = 10.5 s, with starts staggered 1.5 s apart, so the total stays at the old 2 polls per 3 s (about 0.67 RPC/s). GMGN is only called on a buy, through the existing rate gate, so its request pattern is unchanged.

When this went in, no copy positions were open and no orders were in flight. Backups `/root/desk_pre_d183_20261207_163650.db` and `/root/code_pre_d183_20261207_163650.tgz` (excluding .secrets/.local). Restarted 4:37:26 PM CT. Verified: "ws hub connected 7 wallets" on both RPCs, "ws connected" per wallet, poll baselines for all 7, no tracebacks.

## DECISION 184 — Copy list: BUNC and 4fZF removed, 5Cvq and 5Evb added (owners t1030u, t1032u, 2026-12-07)

Owner t1030u: "Ok let's get rid of bunc then and also 4fzf". Before that change was made, the owner updated it (t1032u) to replace the two removed wallets with two new ones. So only ONE restart was done, with the final 7-wallet list. The 5-wallet list was never applied.

cpy.wallets, set with force=True, source "owner-chat t1032u":
- Removed: BUNCsjq3mTPho1cnBqsz8F3tZNRewhJft5oD38m1rsEP and 4fZFcK8ms3bFMpo1ACzEUz8bH741fQW4zhAMGd5yZMHu
- Final list, in order: AqD21n96vWj6AY3yJHzXnaohoi1FyyKkcWVYwBTSwndM, 7mZzd7cC4YEz4dsTMAmAsx5LuJ3giN4ywxytxN1b1t8o, BNnN2MqfWLvgThYBsv6v8JQaYZXYKYahC5YCy27Ct1cX, Gmjvdkz2C5oMnYVEQFefnnFavEy9Ae7TrLyR5nq3LXyK, 6WoMtMsBNppeSo9xBz6k7XiETEmyyLoPMF5sZDr36ruJ, 5CvqNuxcMx1XRfqRzhCyavq1yxXCESy9xF6AaSuen5vw, 5Evb9RZjVL8gRHshFbAgLnXcpv8PWiZG7CoXzzKkcXcz

No code change. All other settings are unchanged: $50 tickets, max_open 5, $75 daily cap, all-time cap off, 5% guard, stop / max hold / mirror. cpy.wallet / cpy.wallet2 are still ignored in list mode.

Before the restart, no copy positions were open and no orders were in flight. The only open rows were the frozen bags #465/466/468/469/471/478, the YCA bags #503-#506 and YC #514, all left untouched. Mirror sells are keyed to each order's f_info walletSrc, so a removed wallet's sells no longer arrive. The stop and max-hold exits run in strat_f by a_kind "cpy", not per watched wallet, so any later position from a removed wallet would still be exited by its stop and max hold.

Backups: `/root/desk_pre_d184_20261207_192549.db` and `/root/code_pre_d184_20261207_192549.tgz` (excluding .secrets/.local). Restarted 7:25:54 PM CT. Verified: "list mode: watching 7 wallets" lists exactly the final 7, and "ws hub connected 7 wallets" on both RPCs. Heartbeats copy_a7nq (Copy AqD2), copy_w2 Copy 7mZz, copy_w3 Copy BNnN, copy_w4 Copy Gmjv, copy_w5 Copy 6WoM, copy_w6 Copy 5Cvq and copy_w7 Copy 5Evb are all LIVE. Two websocket reconnects (handshake timeout, keepalive timeout) recovered within seconds, the same pattern as before the change. No tracebacks.

## DECISION 185 — Copy sold rows stuck in exiting, so no "sold" alert; label fix; final 7 wallets (owners t1036u, t1039u, 2026-12-07)

Owner t1036u: "Looks like things are selling but not reporting it on telegram or the desk".

Finding: the "selling X (he sold ...)" push goes out when the sell is submitted, but the "sold X ... PnL" push only goes out from GmgnTrader.check_closed once the on-chain close is confirmed. Rows #560 3fWp9A (+$39.73), #561 6SjiDj (-$2.49) and #563 4kHkXB (-$1.75) had their sells land on-chain (token balance 0, sell txs found by a fresh read) but stayed in status exiting for 20-45 minutes, so no "sold" push, no PnL and no closed row. Cause: check_closed returns False without logging when chain.token_balance gets an RPC failure (None, public RPC 429 / timeout), and one failed read per tick left the row stuck. Before D183 the same silent path existed, but the load from 7 wallets plus the scanner makes the failures much more frequent.

Fix (notification and close bookkeeping only, no trading logic): (1) check_closed retries the balance read twice, 1.5 s apart, before giving up; (2) every silent False path now logs "close check #id status reason" (at most every 5 min per row); (3) f_label no longer doubles the label ("Copy 5Evb: Copy 5Evb: sold" -> "Copy 5Evb: sold"). No settings changed. 44 tests in test_copy_notifications.py and test_copy_a7nq.py pass.

Wallets: cpy.wallets set (force=True, source "owner-chat t1039u") to AqD21n96vWj6AY3yJHzXnaohoi1FyyKkcWVYwBTSwndM, BNnN2MqfWLvgThYBsv6v8JQaYZXYKYahC5YCy27Ct1cX, 7mZzd7cC4YEz4dsTMAmAsx5LuJ3giN4ywxytxN1b1t8o, D4HZgnoPHNfYyLEUz4UGkwkW7bfTo7C4qNf9TmKAwjUa, 5Evb9RZjVL8gRHshFbAgLnXcpv8PWiZG7CoXzzKkcXcz, 5CvqNuxcMx1XRfqRzhCyavq1yxXCESy9xF6AaSuen5vw, DDW7yTE9cLrDr5KM6rWdB1unwYCSmEAPZX9ZhrAhQ9MF. Gmjvdkz2 and 6WoMtMsB are removed, D4HZ and DDW7 are added (t1037u / t1038u / t1039u). The restart carried both changes.

Before the restart: no copy order was in flight (the three exiting rows were already sold on-chain with 0 tokens held); the frozen bags #465/466/468/469/471/478, #503-#506 and #514 were untouched. Backups `/root/desk_pre_d185_20261207_202732.db`, `/root/code_pre_d185_20261207_202732.tgz`, `/root/gmgn_trader.py.pre_d185`. Restarted 8:27:36 PM CT. Verified: 7 wallets watched (Copy AqD2, BNnN, 7mZz, D4HZ, 5Evb, 5Cvq, DDW7 all LIVE); #561 and #563 closed at 8:28 PM and #560 at 8:29 PM CT, each with its "sold" push (Copy 5Evb: sold ... PnL ...); no tracebacks.

Not done in this entry: the per-wallet daily loss pause (cpy.max_loss_per_wallet_usd, t1042u) and the guard premium vs the post-buy pool price (t1043u) are separate decisions.

## DECISION 186 — Per-wallet daily loss pause for copy (owner t1041u / t1042u, 2026-12-07)

New protected setting cpy.max_loss_per_wallet_usd = 50 (0 = off), set with force=True, source "owner-chat t1042u". When one source wallet's NET realized PnL (rows with f_info walletSrc = that wallet's full address, status closed, closed since the current 8 AM CT night began; wins offset losses) reaches -$50, that wallet's watcher stops opening NEW buys until the 8 AM CT reset. The buy is skipped quietly (signal row "Copy XXXX paused: daily loss limit hit ...", no per-buy push). Its open rows still exit through stop, max hold and mirror sell, which do not depend on the pause, and every other wallet keeps trading. The shared caps are unchanged: cpy.max_loss_usd $75 daily total, all-time cap off, max_open 5, $50 tickets.

When a wallet first reaches the limit in a night, ONE alert goes out (live push, Telegram as backup, kind strat_cpy): headline "Copy <label> paused: daily loss limit hit", then the loss today, the limit and "No new buys from this wallet until 8 AM CT". The once-per-night marker is meta key cpy_wpause_<night>_<wallet8>. Code: copy_a7nq.wallet_loss_today, CopyQ.wallet_pause_why / wallet_pause_check (called every 30 s from the slot-1 loop and the listed-wallet loop), and a gate in on_buy before the GMGN client check. Only the setting in config.py and copy_a7nq.py changed; no trading logic outside that gate.

## DECISION 187 — Copy entry guard measures against the pool price right after his buy (owner t1043u, 2026-12-07)

From the guard audit (/workspace/desk-audits/guard_skips/REPORT.md): his own buy moves the price a median 2.2% (max 8.4%) from his average fill, which was counted as premium against us. The 5% limit (cpy.max_above_his_pct) is unchanged. Now:
- cpy_price.read returns post_px, the quote-asset price of the pool right after his trade: on a pump.fun curve from the TradeEvent's virtual reserves (offsets 97 and 105, checked on a real tx where post / average = 1.084), on PumpSwap / Raydium vault pools from the current price scaled by the post-tx vault ratio over the current vault ratio. Other pool kinds give None.
- copy_a7nq stores it as info hisPostPx. pre_submit measures our price against it when it is sane (0.99x to 1.5x his average fill); otherwise it uses his average fill, exactly as before.
- Every guard decision logs both values in the copy log: "guard <mint8> his_fill=.. post_buy=.. ours=.. above_fill=..% above_post=..% ref=post-buy|fill limit=5% pass|SKIP", and f_info keeps aboveFillPct, abovePostPct, guardRef and aboveHisPct (the one decided on). A skip reason that used the post-buy price says so and shows the premium vs his fill.
- Why this is not a loosening of price protection: our fill price is unchanged, only his own impact is no longer charged to us. It matters only for borderline 5-10% cases.

Tests: tests/test_copy_d186.py (7 new: setting default and protection, per-wallet net loss counting, paused wallet skips quietly while another wallet buys, one alert per night with headline and details, curve post price from the TradeEvent, vault post price, guard with post-buy price / fallback / insane post price and both values logged). With test_copy_a7nq.py and test_copy_notifications.py: 51 passed; test_settings_sync and test_copy_trade 33 passed.

Deploy: backups `/root/desk_pre_d186_20261207_203331.db` and `/root/code_pre_d186_20261207_203331.tgz` (excluding .secrets/.local). No copy order in flight; frozen bags #465/466/468/469/471/478, #503-#506 and #514 untouched. Restarted 8:35:06 PM CT (7+ min after the 8:27 PM restart).

## DECISION 188 — D4HZ removed from the copy list; 6 wallets (owner t1046u, 2026-12-07)

- Owner: "Yeah remove it and find me another wallet to replace it" (t1046u), after the 7-day v2 backtest showed D4HZgnoPHNfYyLEUz4UGkwkW7bfTo7C4qNf9TmKAwjUa at 17 copied trades, 0% wins, about -$292 (other copiers sell in the same slot and crash the price).
- Change: protected setting cpy.wallets (force=True, source owner-chat t1046u) is now AqD2, BNnN, 7mZz, 5Evb, 5Cvq, DDW7 (6 wallets, full addresses in the setting). Nothing else changed: cpy.min_usd 50, cpy.max_open 5, cpy.max_loss_usd 75, cpy.max_loss_per_wallet_usd 50, 5% guard.
- No code change. A D4HZ position, if one were open, would keep its stop / max-hold exits in strat_f; its mirror sell would be lost since the watcher is gone. There was none open: the only open copy position was #567 (5Evb), whose source is still listed.
- Replacement: candidates are being screened read-only; nothing is added until the owner approves a pick.

Deploy: backups /root/desk_pre_d188_20261207_224603.db and /root/code_pre_d188_20261207_224603.tgz (excluding .secrets/.local). No copy order in flight; frozen bags #465/466/468/469/471/478, #503-#506 and #514 untouched. Restarted 10:46:37 PM CT (2h+ after the 8:35 PM restart). Verified: 6 watchers, no D4HZ, no tracebacks.


## DECISION 189 — Copy daily loss limit reset for tonight (owner t1049u, 2026-12-08)

- Owner: "Reset the daily limit on copy" (t1049u, 5:04 AM CT). Authorizes clearing today's tripped copy daily loss limit so copy buys resume; cap values unchanged.
- What tripped: the copy daily loss kill (cpy.max_loss_usd $75) tripped at 3:15:41 AM CT with realized net -$92.75 over 30 closed copy trades since 8 AM CT Dec 7. Copy buys were skipped with "Copy A7NPQ is off for the day ... (resets 8 AM CT)" (latest 5:01 AM CT). The per-wallet $50 pause (D186) did not trip (worst source wallet today: DDW7 -$30.81, 5Evb -$29.84). The all-time total cap is off (cpy.max_total_loss_usd 0).
- Why a baseline is needed: the trip is stored in meta cpy_kill_tripped, but buy_block and kill_check also recompute the net from closed copy rows since the 8 AM CT night start, so clearing the flag alone would re-trip at once.
- Change: strat_f.counted() for the copy instance only uses max(night start, meta cpy_kill_reset_since) when meta cpy_kill_reset_night equals the current night. The reset therefore expires by itself at the next 8 AM CT reset, and the normal $75 daily kill starts fresh. No trade rows edited; cpy.max_loss_usd stays $75; cpy.max_loss_per_wallet_usd stays $50.
- Test: tests/test_copy_d189.py (reset unblocks, a later -$80 re-arms the $75 limit, reset ignored next night).


## DECISION 190 - 5Evb moved from live to paper (owner t1054u, t1055u, 2026-12-08)

- Owner: "5evb is taking most of our losses pause it and put it on paper" (t1054u) and "All the others stay live" (t1055u). Authorizes stopping LIVE copy buys for 5Evb9RZ...kcXcz and simulating them instead.
- Mechanism: new protected, hot-loaded setting cpy.paper_wallets (comma list; set to the 5Evb address with source owner-chat t1054u). The wallet stays in cpy.wallets, so it keeps its watcher, and mirror sell, stop and max-hold exits for any live position remain available. Its buys now run the same gates (target-exited check, 5% price guard vs the post-buy pool price) and sizing through pre_submit, then are recorded, never ordered, in cpy_missed rows whose reason starts "paper" (new column cpy_missed.wallet). Paper exits follow the live ones: his sell, -40% after 60 s, or 120 min max hold, using the same cost model as the missed tracker.
- Isolation: no gmgn_orders row, no f_buy, no push (log + strat_cpy_signals action "paper" with label "Copy 5Evb (paper)"). Paper rows are not counted by the $75 daily kill, the $50 per-wallet pause (live rows only; a paper wallet is never paused or alerted), max_open, or live profit. missed_summary excludes paper rows; scorecard has a new "paper" block (paper_summary).
- Open positions at the switch: no copy position was open or in flight (only frozen bags #465, 466, 468, 469, 471, 478, #503-#506, #514 open, untouched).
- Unchanged: 5 live wallets AqD2, BNnN, 7mZz, 5Cvq, DDW7; min_usd 50, max_open 5, $75 total, $50 per wallet, 5% guard.
- Test: tests/test_copy_d190.py. Backups: /root/desk_pre_d190_20261208_084220.db, /root/code_pre_d190_20261208_084220.tgz. Restarted 8:47:32 AM CT (previous restart 5:15:56 AM).

## DECISION 191 - 57CL added to the copy list as a live wallet (owner t1056u, 2026-12-08)

- Owner: "Put that new wallet live" (t1056u, 10:20 AM CT), referring to the provisional pick of the v5 longer-hold wallet search, 57CLUhRaKwFDma8u3h7NRyZXwTzqyTbJSgUPrDzwev1d (partial backtest: 24 copied of 37, win 62.5%, net +$24.9, ex-best +$15.0, median hold 120 min = our max-hold cap; found and tested in the same ~24 h window, so in-sample).
- Change: protected setting cpy.wallets (force=True, source owner-chat t1056u) read first, then 57CLUhR appended. Now 7 watched: AqD2, BNnN, 7mZz, 5Evb, 5Cvq, DDW7, 57CL. cpy.paper_wallets untouched = 5Evb only, so 6 live + 5Evb on paper.
- No code change. Label derived by the code: "Copy 57CL" (Copy + first 4 chars). Mirror sell: the new watcher is a list-mode instance (fixed = full address), and open_row only matches rows whose f_info walletSrc is that address. The $50 per-wallet pause (D186) keys on the same full source wallet, so 57CL gets its own pause.
- Caps unchanged: cpy.min_usd 50, cpy.max_open 5 (shared), cpy.max_loss_usd 75, cpy.max_loss_per_wallet_usd 50, 5% guard.
- Before the restart: copy #593 (DDW7) was bought 10:23 AM CT and its mirror sell was exiting until about 10:30 AM CT; waited for it to close. Then only the frozen bags #465/466/468/469/471/478, #503-#506 and #514 open, untouched.
- Backups: /root/desk_pre_d191_20261208_102150.db, /root/code_pre_d191_20261208_102150.tgz (excluding .secrets/.local).
- Restarted 10:31:11 AM CT (previous restart 8:47:32 AM). Verified: log "list mode: watching 7 wallets" and "ws hub connected 7 wallets" on both RPCs; copy_w7 "listed wallet detection started 7 57CLUhRa", heartbeat "LIVE Copy 57CL". wallets_info: 6 live (AqD2, BNnN, 7mZz, 5Cvq, DDW7, 57CL) + Copy 5Evb (paper). No errors or tracebacks since the restart.


## DECISION 192 - Copy trailing take-profit (owner t1057u, t1058u, t1059u, 2026-12-08)

- Owner: "Let's set a take profit on the copy buy at 20 percent" (t1057u, 10:41 AM CT), then changed to a TRAILING take profit (t1058u / t1059u, 10:44 AM CT): arms once a copy position is +20% over our entry fill; after that sell 100% when the price falls 10% under the peak, and also if it falls back to the +20% arm level (never gives back the gain below +20%). First exit wins against the mirror sell, the -40% stop (60 s) and the 120 min max hold.
- Mechanism (reuses the Quick Flip trailing engine, D152, qf_trail.py): protected, hot-loaded settings cpy.tp_pct = 20 (arm level) and new cpy.tp_trail_pct = 10 (0 = off; default 0). qf_trail.trail_cfg falls back to f.tp_pct / f.tp_trail_pct (cpy.* through the View) so only Copy picks it up; Wide Dip, Hot Dip, Young Coin and YC Aggressive stay off. strat_f.exit_check computes it from the row's entry_price (our on-chain cost basis incl. fees), on the live pool / websocket price only (DexScreener or quote prices never arm it, lift the peak or sell). The arming tick never sells. cpy.no_tp stays True (no fixed +20% sale and no resting GMGN take-profit; conditions() is the -60% backstop only).
- Sell path: agents/gmgn_trader desk_sell -> safe_sell, same as the stop / max hold / mirror (GMGN rate gate and D185 on-chain close confirmation unchanged). Exit reason recorded as 'cpy tp_trail' (label 'trailing take profit'). A later mirror sell for a closed or exiting row is a no-op (open_row / desk_sell guards); a second sell is never sent.
- Peak persistence: gmgn_orders.peak is written from live ticks and re-read after a restart (st['peak'] seed), so an armed position re-arms on its first live tick and keeps its peak. Arming is logged ('cpy tp trail armed'), not pushed.
- Notification: headline 'Copy <label> sold: trailing take profit', details 'NAME · peak +X% · exit +Y% · +/-\ · LIVE' then the usual Exit / On-chain lines. Live push with Telegram backup like other copy sells (kind strat_cpy; gmgn_trader.f_label keeps '<label> sold:' headlines whole). The pre-sell 'selling ...' push also names the reason now.
- Paper (5Evb via cpy.paper_wallets): copy_a7nq.track_loop applies the same rule to simulated positions (tp_trail_hit; peak = cpy_missed.max_px). The paper tracker samples DexScreener every 30 s, so paper exits are coarser than live.
- Open positions: no copy position was open at the restart (only frozen bags #465, 466, 468, 469, 471, 478, #503-#506, #514, untouched). The rule is read per tick from settings, so any copy position bought from now on, and any open one, gets it.
- Caps unchanged: cpy.min_usd 50, cpy.max_open 5, cpy.max_loss_usd 75, cpy.max_loss_per_wallet_usd 50, cpy.max_above_his_pct 5, stop -40% / 60 s, max hold 120 min.
- Tests: tests/test_copy_d192.py (12: settings, arm, no trigger below arm, 10% trail, floor, restart peak, dex price ignored, stop / max hold still win, conditions, trader end to end, close headline, paper rule, mirror no-op). Full suite: 10 failures, all failing identically on the untouched HEAD code (pre-existing).
- Deploy: backups /root/desk_pre_d192_20261208_105742.db and /root/code_pre_d192_20261208_105742.tgz (excluding .secrets/.local). No copy order open or in flight. Restarted 10:58:04 AM CT (previous 10:31:11 AM). Settings written with source owner-chat t1057u / t1058u, force=True.

## DECISION 193 - Copy ticket $50 -> $25 (owner t1061s4083, 2026-12-08)

- Owner (answering "How do you want to handle the low SOL?"): "Drop the copy ticket from $50 to $25" (t1061s4083, 3:31 PM CT). Why: the wallet had almost no free SOL with two open copy trades, so copy signals were being refused for lack of SOL.
- The copy ticket is fixed by three protected settings, set together to $50 in D171: ticket = cpy.pct (1%) of his spend, clamped between cpy.min_usd and min(cpy.max_usd, cpy.trade_usd); cpy.trade_usd is also the CPY per-trade cap in check_caps. All three changed 50 -> 25 (force=True, source "owner-chat t1061s4083") so the ticket is a fixed $25 for any source buy size. Written 3:41:21 PM CT.
- Not changed: cpy.max_open 5, cpy.max_loss_usd 75, cpy.max_loss_per_wallet_usd 50, cpy.min_trade_usd 3 (shrink floor when free SOL is short), cpy.dip_reserve_usd 0, cpy.wallets, cpy.paper_wallets (5Evb paper), trailing take-profit cpy.tp_pct 20 / cpy.tp_trail_pct 10, modes.
- Hot-load: cpy.min_usd / cpy.max_usd / cpy.trade_usd are protected and not in HOTLOAD_PROTECTED, so a restart was needed.
- Deploy: backups /root/desk_pre_d193_20261208_153920.db and /root/code_pre_d193_20261208_153920.tgz (excluding .secrets/.local). Before the restart: no order submitting, pending or exiting. Open copy positions #619 and #625 (held, not mid-sell) and frozen bags #465, 466, 468, 469, 471, 478, #503-#506, #514 untouched. Restarted 3:41:29 PM CT (previous 10:58:04 AM CT). After: desk.service active, all 7 list-mode copy watchers started 3:41:31 PM CT (6 live + 5Evb paper).
- Wallet SOL after restart: 0.0209 SOL on-chain; after the 0.02 SOL reserve, free is about 0.0009 SOL. A $25 buy (about 0.42 SOL plus fees) does not fit yet; copy buys resume when one of #619 / #625 closes.

## DECISION 194 - 57CL removed from the copy list entirely; 5 live + 5Evb paper (owner t1066u, 2026-12-08)

- Owner: "Just shut it off completely" (t1066u, 4:41 PM CT; repeated "Shut", t1067u), answering the offer to move 57CL to paper after "57cl bought another dead coin" (t1065u). 57CL is taken off live copy and NOT put on paper.
- Change (same approach as D188, which removed D4HZ): protected setting cpy.wallets (force=True, source "owner-chat t1066u"), written 4:46:50 PM CT. Removed 57CLUhRaKwFDma8u3h7NRyZXwTzqyTbJSgUPrDzwev1d. cpy.wallets is now AqD2, BNnN, 7mZz, 5Evb, 5Cvq, DDW7 (6 entries: 5 live + 5Evb, which stays listed so its paper watcher keeps running). cpy.paper_wallets unchanged = 5Evb9RZ...kcXcz only.
- Nothing else changed: ticket $25 (cpy.min_usd / cpy.max_usd / cpy.trade_usd 25), cpy.max_open 5, cpy.max_loss_usd 75, cpy.max_loss_per_wallet_usd 50, trailing take-profit cpy.tp_pct 20 / cpy.tp_trail_pct 10, stop -40% / 60 s, max hold 120 min, modes. No code change.
- Open 57CL positions at the change: #625 CqpUBh ($46.62, filled 3:33 PM CT) and #628 HSjSts ($25, filled 4:38 PM CT), both held, neither mid-sell. Their mirror sell (57CL sells) is gone with the watcher. Their exits stay in the desk trail loop (agents/gmgn_trader.trail_once -> strat_f.exit_check on every open LIVE row with a_kind cpy, keyed by the row, not the watched list): trailing take-profit arm +20% / trail 10% with +20% floor, -40% stop after 60 s, 120 min max hold, plus the GMGN server-side -60% loss_stop attached to each buy. Both rows were logged "desk trail watching" at 4:47:09 PM CT after the restart. No manual sell.
- 57CL live today: 4 closed trades, 1 win, net -$7.94 (#608 -2.80, #609 -6.12, #619 -2.48, #621 +3.46); 2 still open.
- Deploy: backups /root/desk_pre_d194_20261208_164455.db and /root/code_pre_d194_20261208_164455.tgz (excluding .secrets/.local). Before the restart: no order submitting, pending or exiting; frozen bags #465, 466, 468, 469, 471, 478, #503-#506, #514 untouched. Restarted 4:46:57 PM CT (previous 3:41:29 PM CT). After: desk.service active; startup log 4:46:58 PM CT "list mode: watching 6 wallets" = AqD2, BNnN, 7mZz, 5Evb, 5Cvq, DDW7; no 57CL watcher (copy_w7 heartbeat stale).

## DECISION 195 - DDW7 removed from the copy list entirely; 4 live + 5Evb paper (owner t1072u, 2026-12-08)

- Owner: "Turn off ddw" (t1072u, 4:57 PM CT), after the replacement-wallet search found DDW7 made 4 trades in the last day and all 4 coins died (about -$77). DDW7 is taken off live copy and NOT put on paper.
- Change (same approach as D194, which removed 57CL): protected setting cpy.wallets (force=True, source "owner-chat t1072u"), written 5:02:37 PM CT. Removed DDW7yTE9cLrDr5KM6rWdB1unwYCSmEAPZX9ZhrAhQ9MF. cpy.wallets is now AqD2, BNnN, 7mZz, 5Evb, 5Cvq (5 entries: 4 live + 5Evb, which stays listed so its paper watcher keeps running). cpy.paper_wallets unchanged = 5Evb9RZ...kcXcz only.
- Nothing else changed: ticket $25 (cpy.min_usd / cpy.max_usd / cpy.trade_usd 25), cpy.max_open 5, cpy.max_loss_usd 75, cpy.max_loss_per_wallet_usd 50, trailing take-profit cpy.tp_pct 20 / cpy.tp_trail_pct 10, stop -40% / 60 s, max hold 120 min, modes. No code change.
- Open DDW7 positions at the change: none. The last DDW7 trades (#587, #593, #594, #595) were already closed, and the two 57CL positions left open at D194 (#625, #628) closed at 4:50 PM CT by server-side exit (+$1.21, -$0.12). No copy position is open, so no mirror sell was lost. No manual sell.
- DDW7 live today: 4 closed trades, 0 wins, net -$77.30 (#587 -30.81, #593 -13.81, #594 -21.89, #595 -10.79).
- Deploy: backups /root/desk_pre_d195_20261208_165945.db and /root/code_pre_d195_20261208_165945.tgz (excluding .secrets/.local). Before the restart: no order submitting, pending or exiting (executor queue=0 pending=0); frozen bags #465, 466, 468, 469, 471, 478, #503-#506, #514 untouched. Restarted 5:02:46 PM CT (previous 4:46:57 PM CT). After: desk.service active; startup log 5:02:48 PM CT "list mode: watching 5 wallets" = AqD2, BNnN, 7mZz, 5Evb, 5Cvq; copy websockets live; no DDW7 watcher (copy_w6 heartbeat stale at 5:02:31 PM CT). Pool price websocket idle, as it was before the restart, because there is no open copy position to subscribe to (only the frozen bags, which have no pool price).


## DECISION 196 - Paper-only pump.fun sniper, desk-sniper-paper (owner t1075u, 2026-12-08)
- Owner asked (4:59 PM CT, "Yeah put one on paper") for a PAPER-ONLY sniper to measure what our real speed would catch on new pump.fun launches. Started 5:09 PM CT Dec 8.
- Safety: never signs or sends a transaction, never loads a wallet or key, does not import config / db / secrets, no GMGN, no paid data or keys, no push / Telegram. Own unit desk-sniper-paper (Nice 10, CPUQuota 10%, MemoryMax 100M), own DB /opt/desk/sniper_paper.db, log logs/sniper_paper.log. desk.service and its settings untouched; no restart of the desk.
- Feed: PumpPortal free data websocket (wss://pumpportal.fun/api/data) subscribeNewToken only. Change from the brief: subscribeTokenTrade now needs a funded PumpPortal API key, so held coins are priced from the pump.fun bonding-curve account instead: one batched HTTP getMultipleAccounts (api.mainnet-beta.solana.com, up to 100 keys/call), at most 1 call per 0.75 s, positions every 2 s, 60 s pause on any 429. No websocket to any RPC, so the desk hubs are not shared. Measured ~0.45 calls/s, 0 x 429. Price decode = poolprice pump_curve (vSol/vTokens); curves quoted in a non-SOL token are recorded as no_entry.
- Simulation: every pump-pool coin seen gets two entries, 1.5 s and 3 s after PumpPortal delivered the create (that is a little later than the block itself). $25 of SOL (Coinbase spot, Kraken fallback) bought into the curve read at that moment: 1% fee each way (2% round trip) plus constant-product price impact on the virtual reserves, plus $0.28 per trade. Exit = tokens sold back into the curve at exit. Exits: trailing take-profit via qf_trail (arm +20%, sell at max(peak -10%, +20%), never on the arming tick), stop -40%, dead (curve unchanged 3 min), max hold 10 min, migrated. All are env-configurable (SNP_*).
- Filters (logged per coin, so the report compares all vs filtered): pump pool, not mayhem mode, dev buy <= 2 SOL, symbol 2-10 plain chars, ASCII name 2-32, no test/rug/scam words, has uri, creator not seen in the last hour, symbol not launched in the last hour (copycat PUPPY spam), and at entry the price not already > +100% over the create price.
- Change from the brief: the cap is 40 tracked coins (up to 80 positions), not 20, because every coin gets a 1.5 s and a 3 s entry and one batched read covers them all. Coins over the cap are logged skipped_cap. On restart, open/pending positions are marked abandoned and excluded.
- Report: cd /opt/desk && .venv/bin/python sniper_paper_report.py --hours N (coins seen, trades, win rate, net, net without best, median hold, died share, exit mix, best/worst; per entry delay, all vs filtered). Tests: tests/test_sniper_paper.py.
- Files: sniper_paper.py, sniper_paper_report.py, tests/test_sniper_paper.py, deploy/desk-sniper-paper.service.


## DECISION 197 - MOMENTUM_V1 paper research service, desk-momentum (owner t1082u, 2026-12-08)
- Owner asked (t1082u) for a standalone momentum-breakout strategy, MOMENTUM_V1. Built as its own PAPER service first, paper-only pending the owner's live decision (A/B went live as DECISION 198). Started 10:49 PM CT Dec 8.
- Safety: never signs or sends a transaction, never loads a wallet or key, does not import config / db / secrets / gmgn, no GMGN calls, no paid data, no notifications. Own unit desk-momentum (Nice 10, CPUQuota 15%, MemoryMax 200M), own DB /opt/desk/momentum_v1.db, log logs/momentum_v1.log. Reads desk.db read-only (scanner coins/surges as extra discovery seeds). desk.service, its settings and every other strategy untouched.
- Data (free, keyless): DexScreener (boosts, profiles, takeovers, rotating searches, /tokens/v1 batches of 30, /latest/dex/pairs batches of 30), GeckoTerminal (one list page a minute + per-signal /pools/{pool}/trades, OHLCV fallback; <= 8 calls/min, >= 4 s apart, 90 s pause on 429 because Wide Dip shares the IP), Jupiter lite-api quotes (<= 30/min), public RPC getAccountInfo (mint/freeze authority, Token-2022 extensions), Coinbase SOL/USD. HELIUS is not used and not on the droplet.
- Scan trade-off: a free budget cannot poll a few hundred pairs every 5 s, so the universe (age 30 min-30 days, liq >= $15k, mc >= $50k, SOL/USDC quoted) is re-ranked every 60 s and the top 60 pairs are polled every 5 s; held pairs are read about once a second. Coins outside the watchlist can only signal after the next re-rank.
- Candles: 1-minute OHLC per watched pair from the 5 s samples (bars table) for the pre-trigger; the signal minute and the 10 completed minutes before it are rebuilt from the pool's real swaps (GeckoTerminal last 300 trades: volume, buy/sell volume, unique buyers/sellers). Anything not observed is NULL and scores 0 (never estimated from DexScreener rolling windows).
- Spec as written: breakout >= 1% over the prior 10-min high (signal candle excluded), volume >= 1.5x the 10-min average, 5-min change > 0, <= 8% over the level, 10-min range <= 20%; score 0-100 (breakout 30, vol >1.5x 20, >2.5x +10, buy share >55% 10, rising unique buyers 10, positive 5-min trend 10, liquidity invariant stable 10), every component stored. Variants A (1% / 1.5x / 60), B (3% / 2x / 70), C (retest of an A-grade breakout within 5 min, cancel 5% under the level), D (0.5% / 1.25x / 50, liq >= $15k). Safety: mint + freeze revoked, no permanent delegate / hook / transfer fee, Jupiter buy + sell-back quote (no route = unsellable), impact > 3% or round trip > 8% = reject. Entry: Jupiter buy quote taken AT 1/3/5/10 s after the signal (model fill from the live DexScreener price + constant-product impact only when the Jupiter budget is used up, flagged fill_src=model); > 4% over the signal price = reject; no duplicates; 30-min cooldown per variant and coin; $50; max 5 open per book.
- Exits P1-P5 exactly as specified, plus a MIRROR headline book per variant ($25, 3 s delay, the live desk trail: arm +10%, sell 5% under the peak but never under +10%, -8% stop, 60 min max). Stops fill at the observed price; liquidity drains (-50%), failed exits (no Jupiter route) and unsellable write-offs are recorded. Costs: gross stored; fixed $0.17/side network+priority and 1%/side GMGN platform fee stored; friction 1% / 2.5% / 5% per side applied in the report (Jupiter fills already include AMM impact, so none is added on top).
- Shadow trackers: LIQUIDITY_GROWTH (liq invariant +10% over 15 min, rising unique buyers, buy share > 55%, positive momentum) logs signals. SMART_ACCUMULATION is built in as DISABLED: no free data source identifies historically profitable wallets ('no data' in meta and the log).
- Research: every evaluated candidate is logged (evals, with per-variant rejection reasons); every evaluated or held coin is price-tracked for 60 min (track); a RANDOM control entry (same moment, coin matched by age and liquidity bucket, same delays / profiles / costs) is opened for every variant signal. Report: cd /opt/desk && .venv/bin/python momentum_report.py --hours 24 [--json] [--cost all] (per variant x book x delay x profile x cost: trades, per day, win %, net, avg, median, PF, max DD, hold, best/worst, failed exits, net without the best trade, chronological in-sample / out-of-sample halves, hourly CT, rejections by reason, API usage). No automatic tuning.
- Files: momentum_v1.py, momentum_report.py, tests/test_momentum_v1.py, deploy/desk-momentum.service. Backup /root/desk_code_pre_d197_20261208_224909.tgz (excluding .secrets/.local).


## DECISION 198 - Momentum A / B LIVE ($25), Momentum C / D paper, Momentum tab in the app (owner t1084u, t1085u, t1086u, t1087u, 2026-12-08)
- Owner (t1084u): start Momentum A and B live with lower buy-ins and a trailing take. $25 a position, 5 open max COMBINED (one coin never held by both), 30 min rebuy cooldown per coin, trailing take arms at +10% and sells 5% under the peak, -8% initial stop at market (actual fill recorded), 60 min max hold, own $50 daily realized loss cap (resets 8 AM CT, pauses new entries only). t1085u: no trades open, desk.service restart OK. t1086u: put them on the app. t1087u: C and D on paper.
- Design (least invasive, reuses the desk order path): new a_kind 'mom' inside desk.service built on the strat_f.Inst framework (same pattern as YCA / CPY). The paper service desk-momentum (DECISION 197) writes A / B passes to momentum_v1.db live_signals; momentum_live.MomentumLive (a desk.service job) polls that table read-only every 1 s (starts after the newest row on boot, never replays), re-checks live switch, variant list, signal age <= 20 s, the 30 min cooldown across A / B, the Momentum daily loss stop, buy_guard round-trip (desk.min_roundtrip_pct, fail closed), DexScreener pair + liquidity, then buys through GmgnTrader.f_buy(inst='mom') -> the existing GMGN gate (pre-buy sell-back / safety checks, gmgn.sol_reserve 0.02 SOL kept, ticket shrinks to free SOL, skipped under $3). No direct-signing path, no new keys, no test orders.
- Exits ride the existing GmgnTrader.trail_once: trail armed at momentum.tp_pct 10, momentum.tp_trail_pct 5 (desk semantics: sell at max(peak - 5%, entry + 10%)), stop momentum.stop_pct 8 with stop_confirm_s 0, momentum.max_hold_min 60, GMGN -25% backstop. Stops sell at market and the actual fill is recorded.
- Separate books: own a_kind 'mom' rows, excluded from Strat A / B, copy and other strategy caps and P&L (pnl_since, a_kill, publisher NOT IN lists); own max_open 5 and wallet share key; own daily kill (strat_f.kill_check, headline 'Momentum: daily loss limit hit'). Momentum skips the shared 24h rebuy list (copy behaviour unchanged) and uses its own 30 min cooldown. Frozen bags untouched.
- Settings (config.Settings, source 'owner-chat t1084u', force=True): momentum.live=true (hot kill switch), momentum.usd=25, momentum.max_open=5, momentum.daily_loss=50; defaults momentum.mode LIVE, tp_pct 10, tp_trail_pct 5, stop_pct 8, max_hold_min 60, cooldown_s 1800, min_trade_usd 3, max_trade_usd 25, variants A,B. All momentum.* PROTECTED; live / usd / max_open / daily_loss / tp_pct / tp_trail_pct / variants hot-load.
- Notifications: push (Telegram backup) headlines 'Momentum A' / 'Momentum B' + bought / sold: trailing take profit / stop hit. C and D send no notifications (paper).
- Momentum C and D (t1087u): paper only, the MIRROR headline books in desk-momentum ($25, 3 s delay, same trail +10% / 5%, -8% stop, 60 min), standard 2.5% cost; never trade real money.
- App (t1086u): Momentum tab (#/mom) and home cards like the other strategies: open positions, trades, today's profit (8 AM CT reset) with all-time in small print, win rate and trade count, status armed / paused (loss cap) / off; C and D labelled '(paper)'. Data rides in the encrypted ypc.json as momBook. No secrets in web/. app.js v74, sw desk-shell-v82.
- Restart: in-flight check clean (no open orders), backups /root/desk_pre_d198_20261208_230143.db and /root/code_pre_d198_20261208_230143.tgz, tests run first (tests/test_momentum_live.py 7 pass; full suite no new failures vs baseline), desk.service restarted 11:02:22 PM CT Dec 8. After restart: copy engine LIVE watching its 5 cpy.wallets, momentum_live heartbeat 'armed momentumkill=armed -$50'.
- Files: momentum_live.py, strat_f.py, config.py, agents/gmgn_trader.py, pnl_since.py, a_kill.py, publisher.py, sell_guard.py, qf_checks.py, notif_label.py, webpush.py, main.py, tests/test_momentum_live.py, web/app.js, web/index.html, web/sw.js.

## DECISION 199 - 5Evb removed from the copy engine entirely (owner t1089u, 2026-12-09)

- Owner: "Yeah go ahead and get it off paper" (t1089u, Dec 9), after 5Evb paper showed -$91.98 over 54 trades, 17 wins.
- Removed 5Evb from copy engine (paper -$91.98 over 54 trades, 17 wins), owner t1089u.
- Change: protected setting cpy.wallets (force=True, source "owner-chat t1089u"), written 6:59:12 AM CT: removed 5Evb9RZjVL8gRHshFbAgLnXcpv8PWiZG7CoXzzKkcXcz. cpy.wallets is now AqD2, BNnN, 7mZz, 5Cvq (4 live). After the restart, cpy.paper_wallets (hot-loaded, force=True, source "owner-chat t1089u") 5Evb -> "none": the settings API rejects an empty value ("can't be empty"), and "none" is 4 chars so paper_list() ignores it (verified paper_list = []). Order: cpy.wallets first, paper_wallets after the restart, so 5Evb was never in cpy.wallets without being paper.
- 5Evb paper rows in cpy_missed: 3 still "tracking"; they just stop being tracked. No manual sell, no real orders, no other setting changed.
- Deploy: backups /root/desk_pre_d199_20261209_065848.db and /root/code_pre_d199_20261209_065848.tgz (excluding .secrets/.local). Before the restart: no order submitting, pending or exiting (executor queue=0 pending=0); open gmgn_orders = only frozen bags #465, 466, 468, 469, 471, 478, #503-#506, #514 (untouched); no Momentum positions. Restarted desk.service 6:59:26 AM CT (previous 6:52:17 AM CT, 7 min earlier). After: desk.service active; copy_a7nq.log 6:59:28 AM CT "list mode: watching 4 wallets" = AqD2, BNnN, 7mZz, 5Cvq; copy websockets live; 5Evb watcher gone (old copy_w5 slot stale at 6:58:57 AM CT); momentum_live heartbeat "armed momentumkill=armed -$50"; no new errors.


## DECISION 200 - DIP_V1 paper dip-buy strategy inside desk-momentum, "Dip (paper)" in the app (owner t1092u, 2026-12-09)

- Owner: "And do dip buy" (t1092u, Dec 9), after the strategy ideas list. PAPER ONLY: no orders, no wallet, no GMGN call, no paid data, no push, no HELIUS key on the droplet. desk.service not touched or restarted; no live or protected setting changed.
- Where: dip_v1.py (class Dip, stdlib only) is called by momentum_v1.py through 6 isolated hooks (try/except + 20 s timeout, so a dip bug cannot stop the momentum scanner or its live_signals feed). Own DB /opt/desk/dip_v1.db. Report: .venv/bin/python dip_report.py --hours 24 [--json] [--cost all] [--profile X1]. Tests: tests/test_dip_v1.py (14).
- Strategy (all settings are DIP_* env vars, see dip_v1.py): universe age >= 24 h, liq >= $100k, mc >= $250k plus momentum's rug / authority / honeypot / sellability check (Jupiter buy + sell-back, impact <= 3%, round-trip loss <= 8%). Dip = price 20-30% under its 60-min high reached within 30 min (>40% = rug reject, 30-40% rejected as outside the window, slower = slow_bleed). Heavy selling = sell volume >= 60% and peak 1-min volume >= 2x its 30-min average (real GeckoTerminal swaps + 1-min OHLCV; partial swap coverage flagged). No LP pull = pool invariant k=sqrt(base*quote) not down > 15% from the high (USD liquidity alone would fall ~13% on a 25% price drop with no LP pulled, so it is not used). Trigger = >= 2 completed 1-min bars under 50% of the dump peak minute, buy share >= 50%, price >= 1% off the low with no new low (a new low resets the clock), give up 20 min after the low. Entry <= 3% above the trigger price, impact < 3%, $25, one position per coin and book, 60 min cooldown, 5 open max per book (delay x profile). Exit profiles on the same entries: X1 +10/-8, X2 +15/-10, X3 trail armed +8 / 4% trail / -10 stop, X4 target 50% retrace of the dump, stop = dump low -3%; all 60 min max hold, stops fill at the observed price (Jupiter sell quote when the budget allows, else constant-product model). Delays 3 s and 10 s are separate books. Costs: gross executable fills - fixed fees $0.17/side - platform fee 1%/side - 1% / 2.5% / 5% friction per side applied in dip_report.py (same model as momentum_report.py, no impact added on top of a Jupiter quote). Random baseline: at each signal one random coin from the dip universe matched by age bucket (1-7 d, 7-30 d, >30 d) and liquidity bucket ($100-250k, $250k-1M, >$1M) enters at the same moment with delay 3 s (X4 uses the matched dump percent moves). Chronological in-sample / out-of-sample halves in the report. Every candidate and rejection reason is stored; every candidate (rejected or traded) keeps 60 min of price follow-up (track table).
- Data reuse and API cost: no new host. The dip universe is carved from the rows momentum already fetches every minute (DexScreener /tokens/v1) before its 30-day age cap; up to 200 dip mints are re-fetched with the same batches (about +7 DexScreener calls a minute); coins >= 12% under their 60-min high (cap 15) and live candidates are re-polled every 5 s (one extra call per scan, only while there are any); exits poll held pairs every 2 s. GeckoTerminal is the scarce one (8 calls/min shared, about 30% got 429 before this change): dip only calls it at 2 moments per candidate and leaves 3 of the 8 calls a minute to momentum; with no budget the candidate is rejected as gt_unavailable (never guessed). Discovery of new old/big coins comes only from momentum sources (boosts, searches, GT volume lists); once seen, a coin stays in the dip universe while it keeps qualifying.
- Limits: a fresh start needs 45 min of price history (persisted in dip_v1.db and seeded from momentum bars), so the first hour has few candidates; coins outside the 200-coin cap or never surfaced by momentum discovery are not seen; open dip paper positions at a desk-momentum restart are marked abandoned (same as momentum).
- App: momentum_live.scorecard adds books["DIP"] = "Dip (paper)" (headline = X1 at 3 s delay, 2.5% costs; today resets 8 AM CT, all-time small print; every exit style listed) and web/app.js lists it on the Momentum tab like C / D (sw cache v83). The publisher runs inside desk.service, so it appears in the app only after the next desk.service restart (not done here: owner rule). No notifications. No secrets in web/.
- Deploy: backups /root/code_pre_d200_20261209_072729.tgz (excluding .secrets/.local) and /root/momentum_v1_pre_d200_20261209_072729.db. Before the restart: desk-momentum had 0 open paper positions and live_signals was empty (no A/B signal ever written, none in flight). Restarted ONLY desk-momentum at 7:28:16 AM CT. Live A/B safety: momentum_live reads live_signals by id (id > last_id, in memory, starts at the newest id), so a restart cannot replay or duplicate a signal; a signal is written once, and a re-signal on the same coin after the restart is blocked by the live 30-min cooldown (gmgn_orders) and the already-held check. The momentum scanner needs about 10 min of 5 s samples after a restart, so A/B live signals pause for roughly 10 min (a gap, not a loss of a pending order); momentum_live treats a quiet table as no signal and signals older than momentum.signal_max_age_s are skipped.


## DECISION 201 - desk.service restart to publish the "Dip (paper)" book to the app (owner t1094u, 2026-12-09)

- Owner: "You can restart" (t1094u, Dec 9). No settings, mode or cap changed. Only desk.service was restarted by me; desk-momentum and other units were not.
- Pre-checks 9:06-9:08 AM CT: gmgn_orders had nothing submitting, pending or exiting; the 11 open LIVE rows are exactly the frozen bags #465, 466, 468, 469, 471, 478, #503-#506, #514 (untouched); no open copy (cpy) or Momentum (mom) positions; the single momentum live_signals row (id 1, A, SATOSHIT, 8:39 AM CT) had already been handled ("passed: price ran 5.3% above the signal price"). yv_orders had 4 open paper rows (paper YC variants).
- Backups: /root/desk_pre_d201_20261209_090718.db (sqlite backup, integrity_check ok) and /root/code_pre_d201_20261209_090718.tgz (excluding .secrets/.local; 0 secret paths inside).
- Last desk.service start before this was 6:59:26 AM CT (over 2 h earlier, so the 3-minute rule held). Restarted desk.service 9:08:09 AM CT.
- After: desk.service active, main.py + supervise_desk.py running, 0 Tracebacks in desk.log. Momentum live leg: momBook status armed, variantsLive A,B, $25 a buy, max 5 open, $50 daily loss (read from the local encrypted ypc.json, decrypted on the droplet, nothing printed). Copy engine: "list mode: watching 4 wallets" (AqD2, BNnN, 7mZz, 5Cvq). Local data/ypc.json (written 9:08:38 AM CT) contains momBook.books.DIP = "Dip (paper)" with profiles X1-X4, all $0 / 0 trades.
- Problem found: the app publisher was already stalling before the restart (last successful publish 8:53:46 AM CT, "deploy ok" 8:54:46 AM CT). After the restart main.py ran at 80-90% CPU on the 1-vCPU droplet, the event loop froze, and the watchdog logged "event loop frozen file_age=180s" at 9:11:55 AM CT; the keepalive restarted main.py on its own at 9:12:10 AM CT (systemd unit start time unchanged, 9:08:09 AM CT). The publisher logged "publish failed" (empty reason, 90 s publish timeout) at 9:11:47 AM CT, and data/ypc.json was not rewritten after 9:08:38 AM CT. So the Dip (paper) book is in the local payload but NOT confirmed in the published app data. Many watchdog "heartbeat stale" lines (publisher, scanner, strat_f, ws, ...) from 9:07 AM CT on. Cause not diagnosed; no fix attempted.
- Dip so far (dip_report.py --hours 24): universe 135 coins, 4 candidates, all rejected (AU79 x3: drop_gt40_rug, about 48-51% drop; Punch: slow_bleed_gt30m, 23% drop but slower than 30 min), 0 signals, 0 entries, 0 trades.

## D202 - 2026-12-09 - Stop live Momentum A/B; cap the copy engine's getTransaction reads (desk.service restart 12:50:29 PM CT)

Approvals: (A) owner message t1097u, "And stop a and b". (B) owner approval card t1096s4238 for the copy-engine fix found in the read-only freeze diagnosis. No other code or settings changed.
- A) Momentum live OFF. First checked: 0 momentum ('mom') orders ever placed, nothing submitting/pending/exiting, only the 11 frozen bags open (#465, 466, 468, 469, 471, 478, #503-#506, #514, untouched). Then momentum.live True -> False (Settings API, force, source owner-chat t1097u); read back False, strat_f f.enabled False, app momBook.status "off". momentum.variants stays "A,B" (that is which variants the live leg would trade if switched back on); $25 a buy, max 5 open and $50 daily loss untouched. The desk-momentum paper service was left running: the A/B/C/D/DIP paper books continue. To turn it back on: set momentum.live True.
- B) copy_a7nq.py: TX_TRIES 12 -> 4; new TX_CONC = 6 and _tx_sem(): one asyncio.Semaphore(6) per running event loop, shared by every wallet's CopyQ, wrapped around each getTransaction read in CopyQ.handle(). Deliberate design: the cap sits on the RPC read only, NOT on the whole handle(), because handle() also runs on_buy/on_sell (the live order path); holding the slot there would make a real copy buy wait behind retrying junk reads. Waiting handle tasks are plain sleeping tasks and cost no loop time. Test: tests/test_copy_handle_cap.py (3 tests: constants, peak concurrency exactly 6 over 60 handles with 4 tries each, fresh semaphore per event loop); with tests/test_copy_a7nq.py 41 pass.
- Why: py-spy showed the loop stuck in Net.rpc_fast -> httpcore connection-pool scan, with about 152 of 178 pending tasks being CopyQ.handle, each retrying getTransaction up to 12 times across up to 3 RPC endpoints. The loop froze, the watchdog fired (180 s) and the keepalive restarted main.py about every 4 minutes, and the app publisher kept timing out.
- Not done (still on the table if freezes come back): a separate httpx client/Limits for the copy RPC in net.py, the endpoint race (3 at once), watchdog changes.
- Pre-restart: 0 in-flight orders; backups /root/desk_pre_d202_20261209_124927.db (sqlite backup) and /root/code_pre_d202_20261209_124927.tgz (no .secrets/.local, .venv, logs, db files). Restarted desk.service 12:50:29 PM CT (last unit start was 10:22:41 AM CT).
- After (first ~10 min): no "event loop frozen" lines (33 before, still 33), no keepalive restart (the previous one was 12:46 PM CT, every ~4 min before), 0 Tracebacks, publishes every ~30-60 s, "deploy ok" 12:53:46 PM CT; main.py about 49% CPU averaged over 9.7 min (it ran 80-90% and froze before). Copy engine "list mode: watching 4 wallets". App data: momBook.status "off", books A, B, C, D, DIP present.

## D203 - J6Hgcq added to the copy engine (owner t1101u, 2026-12-09; desk.service restart 11:15:25 PM CT)

- Owner: "If its positive send it live im going to bed" (t1101u, Dec 9), after the owner questions t1099u (copy J6h full time), t1100u ($50) and t1102u (add the take profit). Backtest (read-only, free Helius history + GeckoTerminal candles, /workspace/desk-backtests/v11/J6HG_FULLHOLD.md): wallet J6HgcqGohdFd8vTvfKBmRqppd7UPHWCA4n63aNAryFo, 179 positions in 30 days, 3 s delay, 2% round trip + $0.28 per trade, open positions marked now, 5-position cap. The engine as it runs today (full exit on his first sell >= 5%, -40% stop, trailing TP arm +20% / trail 10%, 120 min max hold) at $25: +$209.4 (ex-best-trade +$128.0); the same without the max hold: +$273.7; without TP and with the 120 min hold: +$119.9 (ex-best +$38.5). All variants positive, also without the best trade and over the last 7 days. $50 was positive too (+$468.9 with the live engine rules).
- Scope (supported fallback, no code change): cpy.wallets (protected, force=True, source "owner-chat t1101u") written 11:15:15 PM CT, J6Hgcq appended to the existing 4 (AqD2, BNnN, 7mZz, 5Cvq unchanged, order kept). Not changed: cpy.trade_usd / min / max $25, cpy.max_open 5, cpy.max_loss_usd $75, cpy.max_loss_per_wallet_usd $50, cpy.stop_pct 40, cpy.max_hold_min 120, cpy.tp_pct 20, cpy.tp_trail_pct 10, any other setting or code.
- What differs from the backtest's best variant: the engine has no per-wallet ticket, max-hold or TP override. J6Hgcq therefore copies at the global $25 ticket, with the 120 min max hold and the shared trailing TP (the backtest with those exact rules is the +$209.4 line above, not the $50 / no-max-hold ones). The live engine also ignores his add-on buys and sells 100% when he sells >= 5%.
- Deploy: backups /root/desk_pre_d203_20261209_231346.db (sqlite backup, integrity_check ok) and /root/code_pre_d203_20261209_231346.tgz (no .secrets / .local / .venv / logs / db files). Before the restart (11:15 PM CT): gmgn_orders had nothing submitting, pending or exiting; the only open rows are the 11 frozen bags (qf #465, 466, 468, 469, 471, 478; yca #503-#506; yc #514), untouched; no open copy (cpy) or Momentum positions; no order created or closed in the last 10 min; strat_a2_orders 'live' rows are stale bookkeeping (newest 182 h old, never closed). Restarted desk.service 11:15:25 PM CT (previous main.py start 10:10 PM CT, over 1 h earlier).
- After: desk.service active, main.py + supervise_desk.py up (same pid after 5 min: no keepalive restart), copy_a7nq.log 11:15:31 PM CT "list mode: watching 5 wallets" incl. J6Hgcq, copy_w5 heartbeat live, ws hub connected to 5 wallets 11:16:32 PM CT; publisher publishing about every 40-60 s; "event loop frozen" count unchanged (37) and 0 Tracebacks over the first 5 min; the same 11 frozen bags still open (open gmgn_orders reloaded unchanged). Known and pre-existing: the public RPC returns 429s on getSignaturesForAddress for the copy pollers before and after this change (websocket detection is the main path); a fifth wallet adds a little polling load, watch for freezes.

## D204 - 2026-12-10 - Copy engine getTransaction through Helius (desk.service restart 10:16:48 AM CT)

Approval: owner t1103u, "Yes" to using the Helius key for the copy engine's trade lookups. Problem: since about 1:30 PM CT Dec 9 every copy signal was skipped by the 30 s lag limit (J6Hgcq's 8:35 AM CT buy of A48KeW: block->detect 0.5 s, then getTransaction read+55.37 s) because the public RPC answered getTransaction with 429s.
- Change (copy_a7nq.py only): CopyQ._get_tx now sends getTransaction to Helius first, using the key in .secrets/HELIUS_API_KEY (root-only 0600, gitignored, same place as the other secrets, so secrets_store.redact() already strips it from the errors table and it is excluded from the backups the same way). If Helius raises (429, timeout, any error) it falls through to the previous public-RPC race unchanged. A null answer from Helius means "not visible yet" and goes to the existing retry loop, no public fallback. No key file = public RPC only, as before. Signature polling, websockets, buy/sell paths, tickets, caps, wallets and settings are untouched.
- Key hygiene: the Helius failure log line carries only the exception type name; httpx and httpcore loggers are pinned to WARNING in copy_a7nq.py (their INFO lines print the full request URL). The key was sent over ssh stdin (never a command line). After the restart, the first 8 characters of the key were grep'd (fixed-string, without printing them) across logs/*.log, data/*.json, web/*, DECISIONS.md, the python/js/md source and the errors/settings tables: no hits.
- Test: tests/test_copy_helius.py (5 tests: Helius used first with no public call; Helius error falls back to public and the log has no key or api-key text; Helius null does not fall back; no key means public only; httpx logger not chatty). With the copy tests 53 pass (112 in all "copy" tests).
- Pre-restart: 0 in-flight orders (submitting/pending/exiting), only the 11 frozen bags open (#465, 466, 468, 469, 471, 478, #503-#506, #514, untouched; strat_a2_orders 'live' rows are the known stale ones). Backups /root/desk_pre_d204_20261210_101550.db (integrity ok), /root/code_pre_d204_20261210_101550.tgz (no .secrets/.local) and /root/copy_a7nq.py.pre_d204 (the committed pre-change file). Previous restart was 11:15 PM CT Dec 9 (3-minute rule held). Restarted desk.service 10:16:48 AM CT.
- Finding to watch: wallet BNnN produces a flood of signatures (10-20 Helius 429s a second, all from its copy_w2 log), which saturates the Helius plan's rate limit; roughly 35-65% of Helius calls get 429 at any moment, and those fall back to the public RPC. Measured through the real _get_tx path on 25 recent J6Hgcq signatures during that load: median 0.11 s, p90 0.18 s, max 3.6 s (2 of 25 came back null after about 3 s, where the public fallback also 429'd; the 4-try loop in handle() retries those). If J6Hgcq's reads degrade, the next fix is a client-side Helius pacing/priority (do not let BNnN's reads use the whole budget).

## D205 - 2026-12-10 - Copy engine: Helius pacing + priorities, BNnN noise filter and share cap, Helius signature polling, credit monitor; self-restart root cause (desk.service restarts 5:12:42 PM and 5:26:16 PM CT)

Approval: owner card t1103s4287, "Yes, apply the full fix" (4:54 PM CT Dec 10). No settings were written; ticket size, caps, stops, TP, max hold, wallets and modes untouched. All changes are in copy_a7nq.py.
- Self-restarts (12:06, 1:54, 3:18 and 4:59 PM CT Dec 10): supervise_desk.py logged "kill_restart heartbeats stale file_age=180s" each time (no OOM, no journal error). main.py's event loop was starved: the watchdog task dumps held about 7,600 pending CopyQ.handle tasks. Cause: wallet BNnN2Mq... is MENTIONED (not the signer) in about 28 transactions a second from another signer (program D3NnaYtp..., no token transfer), so the logsSubscribe flood queued one getTransaction per notification. Helius answered 10-20 x 429 a second (about 25,000-31,000 an hour), each failure fell back to the public RPC race, and the loop drowned.
- Fix 1, noise filter: a logsSubscribe notification whose logs are complete and show no SPL Token program (Tokenkeg / Token-2022) cannot change the wallet's token balance, so it cannot be a buy or a sell; it is marked seen and counted (noise_skipped in the usage log), never read. Truncated or empty logs are never treated as noise.
- Fix 2, priorities and pacing: one Helius token bucket for the whole copy engine (8 req/s, burst 8; the free tier allows 10/s). Waiters are served buy first (pump.fun / PumpSwap "Instruction: Buy" in the logs), then unknown and polls, then sells. A 429 pauses the bucket for 0.5 s. A call that cannot get a slot in time (3 s buy, 2 s other, 1.5 s sell) uses the public RPC instead.
- Fix 3, per-wallet share: lookups that do not look like a buy take a per-wallet token (3 a minute, burst 10). One still waiting after 60 s is dropped and counted (stale_dropped in the usage log). Buy-looking signals skip the per-wallet cap, so BNnN's real buys are not dropped.
- Fix 4, Helius signature polling: getSignaturesForAddress for the 5 copy wallets goes to Helius through the same bucket, every 25 s per wallet (5 x 144 = 720 calls/h). On any Helius failure that poll uses the previous public RPC rotation and cadence.
- Fix 5, credit monitor: Helius calls are counted per CT hour and day (meta helius_usage, survives restarts), logged every 10 min in logs/copy_a7nq.log as "helius usage" (counts only, never the key or URL). Projection = calls in the last 24 h (at least 15 min of data) scaled to 30 days x 1 credit per call. A "Desk · Helius credits" alert (kind info) goes out at most every 12 h once the projection reaches 80% of the 1M free credits. Note: the Helius billing page says getTransaction / getSignaturesForAddress cost 1 credit; their API reference page says 10. At 10 credits the plan would run out within days and calls would fall back to the public RPC. The owner can check the real figure on the Helius dashboard.
- Key hygiene: key stays in .secrets/HELIUS_API_KEY (0600, gitignored, not in backups); Helius failure log lines carry only the exception type; httpx / httpcore loggers stay at WARNING. After the change, a fixed-string grep for the key's first 8 characters across logs/*.log, data/*.json, web/*, the source and DECISIONS.md found nothing.
- Tests: tests/test_copy_d205.py (13 tests: log hints, noise not queued, wallet share cap and stale drop, buy bypass, gate priority / rate / timeout / penalize, Helius poll counted with fallback and no key in logs, no-key path, usage projection and meta round trip, monitor alert once, report line has no key, quiet loggers). tests/test_copy_helius.py and tests/test_copy_handle_cap.py were updated for the new _get_tx path. Full suite: 1214 passed, 10 failed. The same 10 fail without this change (test_a2_gmgnstop 1, test_gmgn 1, test_hot_dip 1, test_pnl_since 4, test_strat_f 3; they come from the unstaged Nov 30 edits).
- Restarts: backups /root/desk_pre_d205_20261210_171204.db (integrity ok) and /root/code_pre_d205_20261210_171204.tgz (pre-change copy_a7nq.py, no .secrets/.local). 0 in-flight orders each time. desk.service restarted 5:12:42 PM CT. The first 10 min ran at about 1,280 Helius calls/h, which projects to about 925k a month, too close to 1M. So the per-wallet share went from 6 to 3 a minute, the poll from 20 s to 25 s, and the first-hour projection now uses at least 15 min of data. desk.service restarted again at 5:26:16 PM CT, 0 in-flight; held copy position #634 was untouched.
- Before -> after: signature-poll 429s about 1,000-1,370 an hour -> 0; Helius 429s about 25,000-31,000 an hour -> 0; no supervisor kill since. Signals in the first window: BNnN 28gkUU 5:13:30 PM CT, detect 1.2 s, read 0.1 s, skipped by the 5% price guard (68% above); J6Hgcq 63SErN 5:16:04 PM CT, detect 0.5 s, read 0.07 s, BOUGHT LIVE (order #634, $25).

## D206 - 2026-12-10 - 7mZz is the only copy wallet (owner t1110u; desk.service restart 11:05:20 PM CT)

Approval: owner t1110u (Dec 10, 11:03 PM CT), "7mzz let's make it our only copy wallet for now".
- Change: protected setting cpy.wallets (Settings API, force=True, source "owner-chat t1110u") from the 5 wallets AqD21n96vWj6AY3yJHzXnaohoi1FyyKkcWVYwBTSwndM, BNnN2MqfWLvgThYBsv6v8JQaYZXYKYahC5YCy27Ct1cX, 7mZzd7cC4YEz4dsTMAmAsx5LuJ3giN4ywxytxN1b1t8o, 5CvqNuxcMx1XRfqRzhCyavq1yxXCESy9xF6AaSuen5vw, J6HgcqGohdFd8vTvfKBmRqppd7UPHWCA4n63aNAryFo to 7mZzd7cC4YEz4dsTMAmAsx5LuJ3giN4ywxytxN1b1t8o only, same comma-string format. Nothing else changed: ticket $25, cpy.max_open 5, stop 40%, max hold 120 min, trailing TP 20/10, guards; cpy.paper_wallets stays "none" (A7NPQ not put on paper).
- cpy.wallets is read once at startup (D183), so desk.service was restarted. Pre-restart: 0 in-flight orders (submitting/pending/exiting); no open copy or momentum positions, so no position from a removed wallet was left to manage. Open rows were the frozen bags #465, 466, 469, 471, 478, #503-#506 (#468 and #514 had already closed earlier); all untouched. Backups /root/desk_pre_d206_20261210_230433.db (integrity ok) and /root/code_pre_d206_20261210_230433.tgz (no .secrets/.local). Previous restart 5:26:16 PM CT. Restarted 11:05:20 PM CT.
- After: desk.service active, main.py + supervise_desk.py running; copy log "list mode: watching 1 wallets: 7mZzd7cC..." and websocket subscriptions only for 7mZzd7cC; the other wallet logs (copy_w2..w7) wrote nothing after the restart; one poll baseline via Helius; 0 poll errors; 0 Tracebacks. One publicnode websocket keepalive timeout at 11:06:22 PM CT reconnected 1 s later (routine).
- No code change.

## D207 - 2026-12-11 - H9VF added to the copy wallets next to 7mZz (owner t1115u; desk.service restart 5:26:48 AM CT)

Approval: owner t1115u (Dec 11, 5:23 AM CT), "Let's add h9v".
- Change: protected setting cpy.wallets (Settings API, force=True, source "owner-chat t1115u") from 7mZzd7cC4YEz4dsTMAmAsx5LuJ3giN4ywxytxN1b1t8o to 7mZzd7cC4YEz4dsTMAmAsx5LuJ3giN4ywxytxN1b1t8o,H9VFxp21oNs3DGPrDiGUn9DMz9aZ2Ym6UzdZvcTdswGS (same comma-string format). Nothing else changed: ticket $25 (min/max 25), cpy.max_open 5, loss caps $75 total / $50 per wallet, guards, cpy.paper_wallets "none". $50 tickets were not approved.
- Sanity check before applying (public RPC): H9VF is active (last tx about 3 min before the check, 227 signatures in the last 24 h, about 6 tx/h over 7 days, peak 32 tx/h and 24 tx/min). Not a flood source like BNnN (about 133k signatures/hour in D205); the D205 noise filter, per-wallet share (3/min non-buy lookups) and Helius pacing (8 req/s) cover this rate.
- cpy.wallets is read once at startup (D183), so desk.service was restarted. Pre-restart: 0 in-flight orders; no open copy or momentum positions. The frozen bags #465, 466, 469, 471, 478, #503-#506 stayed open and untouched. Backups /root/desk_pre_d207_20261211_052556.db (integrity ok) and /root/code_pre_d207_20261211_052556.tgz (no .secrets/.local). Previous start was 11:05:20 PM CT Dec 10, more than 3 minutes earlier.
- After: desk.service active, main.py + supervise_desk.py running; copy log "list mode: watching 2 wallets: 7mZzd7cC... H9VFxp21..."; H9VF runs as slot 2 (logs/copy_w2.log), label "Copy H9VF" (engine builds "Copy " + first 4 chars); websocket subscriptions for both wallets; poll baseline via Helius for both.
- No code change.

## D208 - 2026-12-11 - H9VF copy ticket $50, 7mZz stays $25 (owner t1116u; desk.service restart 10:22:39 AM CT)

Approval: owner t1116u (Dec 11, 9:52 AM CT), "The wallet making all these buys let's bump it to 50 dollars a trade" (H9VF: 4+ copy buys since the 5:26 AM restart, 0 for 7mZz).
- New protected setting cpy.wallet_ticket_usd (JSON map wallet -> flat USD ticket, default "{}"), set to {"H9VFxp21oNs3DGPrDiGUn9DMz9aZ2Ym6UzdZvcTdswGS": 50} via the Settings API (force=True, source "owner-chat t1116u"). No other setting changed.
- Code: copy_a7nq.clamp_usd(s, his_usd, wallet) returns the wallet's override when listed; the buy ticket, the paper path (same ticket) and the missed/timing log fallbacks pass the wallet. agents/gmgn_trader.check_caps: for CPY, when a buy is over the cpy.trade_usd cap ($25), the per-trade cap is raised to the largest override in the map (otherwise a $50 buy would be refused "over the per-trade cap $25"). config.py: the new spec plus a parser that keeps the JSON commas.
- Before: the ticket was clamp(1% of his spend, cpy.min_usd $25 .. min(cpy.max_usd $25, cpy.trade_usd $25)), so it was always $25. cpy.max_trade_usd ($8) and cpy.min_trade_usd ($3) do not size the ticket: $8 is unused by clamp_usd, $3 is the floor for shrinking to free SOL and the thin-pool skip threshold (pool cap = 2% of liquidity; skip if under $3).
- Not changed: loss caps ($75 daily, $50 per wallet), max_open 5, stops, TP.
- Tests: tests/test_copy_d208.py (4 tests). Full suite on tests/: 1218 passed, 10 failed (the baseline 10). (An earlier run over the whole repo showed 626 failures because it also collected the old copies under data/pre_timeout_20261120_1503; that is not a code problem.)
- Pre-restart: no in-flight orders; two held H9VF copy positions (#644, #645, $25 each) left open; frozen bags #465, 466, 469, 471, 478, #503-#506 untouched. Backups /root/desk_pre_d208_20261211_102205.db (integrity ok) and /root/code_pre_d208_20261211_102205.tgz (taken after the code edit; the pre-edit files are /root/d208_stage/*.live).


## D209 (Dec 11 2026, owner t1117u): copy loss caps raised, rug review, repeating alert fixed
Owner: "Raise it to 100 but go check everything ... that coin rugged and it confused the desk and I kept getting that notification ... only sends once".
- Caps: cpy.max_loss_per_wallet_usd 50 -> 100 and cpy.max_loss_usd 75 -> 150 (force, source owner-chat t1117u). Ticket NOT changed (H9VF stays $50, 7mZz $25). Restart 12:44:43 PM CT (caps are not hot-loaded).
- Review of H9VF #645+: #648 (3PYxbc) -$46.56 and #649 (HMfHa7) -$44.92, both rugs, both realized and counted toward the caps (H9VF net since 8 AM about -$74). Desk pnl matches on-chain wallet SOL deltas for every checked trade, so accounting is right. #649 had no price feed for ~57 min (stop could not evaluate); the -60% server-side stop never attached (GMGN 4003006 rejects a stop above the current price); closed by the cpy stop when a price came back. Nothing was manually sold.
- Repeating alert: repair() re-ran every ~60 s on #649 (no exit order, balance unreadable on the exit RPC lane, sell refused "not selling blind", no repair marker persisted) and pushed the same gmgn_alert 56 times (11:03-12:07 CT).
- Fix (agents/gmgn_trader.py): alert_once(oid, event, text, mint) persists a marker per position + event type in meta (survives restart); failure alerts are capped at 2 per position (first failure + one follow-up if the state changes, e.g. balance unknown -> wallet still holds it). Labels/headlines unchanged. Tests: tests/test_copy_d209.py (3). Suite: 10 failed / 1221 passed = the 10 baseline failures.
- Still open: why the exit-lane token balance read failed for a rugged mint; realized-only loss caps cannot see a stuck/unpriced losing position; no max-wait rule for positions with no price.


## D210 (Dec 11 2026, owner t1118u, wait changed to 5 min by t1119u): sell copy positions that have no price
Owner: add a rule for copy positions that have no price (max-wait sell). Ticket sizes unchanged.
- New setting cpy.no_price_exit_min = 5 (default 5, 0 = off; set explicitly, force, source owner-chat t1119u). An open Copy position (a_kind cpy, either wallet) with no usable exit price for that many consecutive minutes is market-sold through safe_sell (exit reason "cpy no price", close shows "Exit: no price"). Quick Flip / YC Aggressive bags (incl. #465, 466, 469, 471, 478, #503-506) and any sell-frozen row are excluded. The clock restarts after a desk restart.
- Never blind: safe_sell refuses when the token balance cannot be read; that counts as a failed attempt and is retried with backoff 1, 2, 5, 10, 20, 30 min (cap 30 min), also waiting out a GMGN 429 ban. Real sell errors still go through the existing sell_guard (cap, one wider-slip attempt, then freeze + one page).
- Alerts use the D209 alert_once: one "Copy H9VF: selling NAME (no price for 5 min)" when the sell is sent, one failure alert at most (shared cap of 2 failure alerts per position with the D209 repair alerts), nothing per minute.
- token_balance: when the exit-lane RPC errors (net._rpc_with_fallback only fails over on a 429, not on a timeout/5xx), the desk now logs why (once per 5 min) and asks the free public RPCs (rpc_fast) the same read-only question before the GMGN holdings fallback. Unknown stays unknown, never a guessed 0. The exact original error on HMfHa7 was not logged, so this cause is probable, not proven.
- Restart 12:56:38 PM CT. Tests: tests/test_copy_d210.py (6). Suite: 10 failed / 1227 passed = the same 10 baseline failures.
- Risk to know: a feed outage that hides prices for ALL copy positions would sell them after 5 min (that is what the rule says).


## D211 (Dec 11 2026, owner t1122u): early-coin scanner, ALERTS ONLY
Owner accepted a scanner that catches new Solana coins as early as free public data allows. No buys/sells, no live setting changes, no new strategy.
- early_scanner.py, own unit desk-scanner (deploy/desk-scanner.service: Nice 10, CPUQuota 15%, MemoryMax 120M, journal output), own DB data/scanner.db, rotating log logs/scanner.log (5 MB x 3). The trading desk was not restarted or touched. Stop: systemctl disable --now desk-scanner.
- Free sources only: PumpPortal data websocket (pump.fun creates + graduations), public Solana RPC websocket logsSubscribe on smart wallets + getTransaction (api.mainnet-beta / publicnode), DexScreener tokens API, RugCheck report, coin metadata JSON. No HELIUS_API_KEY, no desk paid RPC, no GMGN.
- Smart wallets: 7mZz and H9VF (+ anything in cpy.wallets), udH4u5k3 (watch list), A7NPQ and DDW7 (v12 research: the only ones with a positive candle-exit cross-check).
- Triggers: new (pump.fun coin 4-30 min old: mcap $15k-$400k, >= 40 buys in 5 min at >= 1.5x sells, >= $25k 1 h volume, a social link); smart (coin <= 6 h old, mcap $10k-$3M, liq >= $5k off the curve, 2+ smart wallets, or 1 wallet plus >= 20 buys/5 min at >= 1.2x sells and >= $10k 1 h volume); grad (just graduated: mcap $40k-$2M, liq >= $15k, >= $50k 1 h volume, buys >= 1.3x sells, a social link).
- Safety (all triggers): mint + freeze authority revoked; no RugCheck danger on creator rug history / authorities / copycat / rugged; top holder <= 15% and top 10 <= 35% (pool/curve accounts excluded); dev holds <= 5%; dev < 3 launches seen in 24 h and < 5 earlier tokens on RugCheck; < 5 insider wallets (RugCheck graph).
- Alerts: "Desk scanner: new coin NAME passed checks" / "smart wallets bought NAME" / "NAME graduated and passed checks", details underneath (age, mcap, liq, buys/sells, dev history, smart wallets, RugCheck, X link, FOMO r=savipww link, DexScreener link). Push first, Telegram backup, via the desk's own Telegram/WebPush classes (send only, never getUpdates). One alert per coin ever; at most 6 per rolling hour; coins over the cap are still paper-logged (sent=0).
- Paper log: every passed coin with price/mcap at alert and at +5m/+15m/+1h/+4h (alerts table; -1 = pair gone). Near-miss evals kept 30 days.
- Not possible free: X chatter (no free X search); dev history only from RugCheck plus our own feed since start; PumpPortal per-trade feed needs a paid key, so early buyers are only seen for the listed smart wallets.
- Tests: tests/test_early_scanner.py (8). Suite: 10 failed = baseline.


## D212 (Dec 11 2026, owner t1123u): "Sniper (paper)", no safety checks, PAPER ONLY
Owner: paper bot with no safety checks that buys brand-new coins as soon as possible, holds 20 s, sells if up, otherwise waits until up.
- sniper_wait.py, own unit desk-sniper-wait (deploy/desk-sniper-wait.service: Nice 10, CPUQuota 25%, MemoryMax 200M), own DB data/sniper_wait.db, rotating log logs/sniper_wait.log (5 MB x 3). No orders, no wallet, no GMGN, no Helius, no push, no desk settings; the trading desk was not restarted. Stop: systemctl disable --now desk-sniper-wait. Summary: .venv/bin/python sniper_wait.py --summary (also stored in meta 'summary' each minute for a PWA).
- Every create on the free PumpPortal feed gets a paper buy, no filters. Only mechanical skips are logged: not a pump.fun SOL curve (other pools, curves quoted in another token), curve unreadable, an entry read more than 8 s late (free RPC could not keep up), the 2500-position cap. Prices come from bonding-curve account reads (getMultipleAccounts, two public RPCs in turn, a 403/429 rests an endpoint 30 s). PumpPortal subscribeTokenTrade needs a funded API key, so it is not used.
- Fill assumptions (also in meta 'assumptions'): $25 ticket stored per trade; entry = first curve read at or after create + 1.5 s (actual lag recorded); 1% fee each side; constant-product slippage on the virtual reserves; $0.14 tx fee each side. "Up" = net positive after exit fee, impact and both tx fees. The sell is decided on one read and filled on the first read 1.5 s later (no hindsight).
- Stuck: reserves unchanged 10 min, curve account gone 60 s, or 24 h old and still not up -> stuck at its last mark-to-market net value; kept in every statistic. Net value if cut at +20s/1m/5m/15m/1h/4h recorded per trade (v20s added at the first restart, so older rows lack it).
- Tests: tests/test_sniper_wait.py (9). Suite: 10 failed / 1244 passed = baseline 10.


## D213 (Dec 14 2026, owner t1124u): "Dev trading", PAPER ONLY

- sniper_dev.py, own unit desk-sniper-dev (deploy/desk-sniper-dev.service: Nice 10, CPUQuota 25%, MemoryMax 150M), own DB data/sniper_dev.db, rotating log logs/sniper_dev.log. No orders, no wallet, no GMGN, no Helius, no push, no desk settings; the trading desk was not restarted for it. Stop: systemctl disable --now desk-sniper-dev. Summary: .venv/bin/python sniper_dev.py --summary (SD_D212_DB points at the archived D212 DB, see D214).
- Idea (TikTok @soloinsolana): trade only the launches of devs who have launched good coins before. Feed = free PumpPortal subscribeNewToken; dev = traderPublicKey of the create.
- Good dev: >= 2 earlier launches, at least one graduated (a pair on a non-pump.fun dex) or at >= $100k market cap now (DexScreener), and no RugCheck "rugged" risk on those coins. LIMIT: pump.fun's creator APIs answer 404/403/530 from the droplet and RugCheck has no creator endpoint, so a dev's "earlier launches" are the launches our own feed saw (D212 DB read-only + this DB) since Dec 11; most devs have none on record, which makes the filter very strict. Scoring runs in a background queue (2.5 s apart, plus a seed of 400 creators with >= 3 launches); the entry path only looks the score up, so the realistic >= 1.5 s entry delay is kept. A dev not scored yet is skipped ("dev not scored yet").
- Skips are logged with the reason: dev has < 2 earlier launches, none of N earlier coins graduated/reached $100k, RugCheck creator rug history, dev initial buy > 20% of supply (create event initialBuy; bundles are not visible on free data), dev not scored yet, non-SOL quote / not a pump curve.
- Dev sells in the first ~60 s: a real bot cannot wait 60 s to enter, so it enters and checks the dev's token balance (getTokenAccountsByOwner) at ~25 s and ~55 s; held < 80% of the initial buy -> exit 'dev_sold'.
- Same fills as D212 ($25, 1%/side, $0.14/tx, curve reads from two public RPCs, entry >= 1.5 s after create, exit decided on one read and filled on the next). Exits: trailing stop armed at +20% then 10% off the peak (never on the arming read), -35% stop, 60 min max hold, no price 5 min = dead = stuck at last mark-to-market.
- Test of the filter: a random 15% sample of skipped launches (cohort skip_sample, cap 60 open) is traded with the SAME exits, and --summary shows dev-filtered buys, the skipped sample and D212 buy-everything over the same window.
- First 24 min (3:29 to 3:53 PM CT): 503 launches seen, 2 passed the dev filter (+$66.30 net: one trail win +$82.05, one stop -$15.75), 492 skipped (276 none of 60 earlier coins good, 87 dev not scored yet, 82 one earlier launch, 7 RugCheck rug history), skipped sample 60 entered 14.6% wins -$293, D212 same window 352 entered -$1,133 (mostly open/stuck marks). Two buys is far too few to say the filter works.
- Tests: tests/test_sniper_dev_d213.py (9).

## D214 (Dec 14 2026, owner t1125u + card t1125s4442): paper clear-out + the other four TikTok strategies + "TikTok strats" tab

- Removed (PAPER only), after backing up DB + logs + unit files to /root/paper_archive_20261214/ (MANIFEST.txt lists integrity checks): desk-sniper-wait (D212, DB sniper_wait.db 37,299 trades), desk-sniper-paper (D196, sniper_paper.db), desk-shadow (shadow.db), and the DIP_V1 paper hook inside desk-momentum (dip_v1.db; drop-in /etc/systemd/system/desk-momentum.service.d/d213-dip-off.conf sets DIP_ENABLED=0; desk-momentum itself keeps running and feeding live_signals; its one restart was Dec 14 3:40 PM CT). Units disabled + deleted, live DBs/logs moved to the archive, code left in the repo for audit.
- Not touched: live strategies, Young Coin (yc.mode LIVE), copy, D211 scanner, desk-research, desk-txpilot, desk-universe, every cpy.* setting, frozen bags. In-desk paper books (strat_b2 BTC/ETH/SOL paper, Strat A's paper track a.s1_enabled/gmgn.mode PAPER, momentum C/D paper books in desk-momentum) are listed for the owner: the settings cache lives inside desk.service, so they have no hot-loaded off switch.
- tiktok_paper.py, own unit desk-tiktok-paper (Nice 10, CPUQuota 25%, MemoryMax 150M), DB data/tiktok_paper.db, log logs/tiktok_paper.log. One process, free data only (public RPC, DexScreener, CoinGecko trending, Google News RSS), no orders, no Helius, no GMGN, no push. $25 a buy, 1%/side, $0.14/tx, price impact = ticket / (liquidity/2) (pump.fun curve pairs have no liquidity field on DexScreener, so it is twice the curve's virtual SOL reserve in USD). Prices are DexScreener polls (10 s while young, 30 s later), coarser than D212's curve reads.
  - On-chain: paper copy of udH4u5k3, A7NPQ, DDW7 buys (free logsSubscribe + getTransaction, early_scanner.smart_buys_from_tx), entry >= 4 s after his buy, trail armed +20% / 10% off peak, -40% stop, 2 h. Cap 12 entries/h.
  - News / narrative: new PumpPortal create whose name or symbol word matches a trending keyword (CoinGecko trending + DexScreener boosts + Google News RSS titles, refreshed every 15 min), entry at the first DexScreener price (<= 10 min), trail +20% / 10%, -35%, 24 h. Cap 6/h. Weak point: 500+ keywords, so matching is loose.
  - Scalping: DIP_V1-style dip entries on established coins (age >= 24 h, liq >= $100k, mc >= $250k) from DexScreener boosts: 20-30% under the 60 min high, m5 sells >= 60%, >= 1% off the low with no new low for 2 min; three books on the same entry with +15% / +20% / +30% take-profit, -10% stop, 60 min. Needs >= 10 min of price history per coin (DIP_V1 used longer). Cap 8 signals/h.
  - Utility / community: DexScreener community-takeover coins newly listed (first start's list is history), trail armed +25% / 15% off peak, -30%, 24 h. Cap 10/h.
  - Dev trading stays in sniper_dev.py; the tab reads its dev cohort.
- Tab "TikTok strats" (web/app.js tiktokStrats(), index.html, sw.js v84, app.js?v=75): all five with Today (resets 8 AM CT), all-time, open count/MTM and the last trades; publisher.py tiktok() adds tiktok.json (tiktok_paper.scorecard, read-only sqlite). The file appears after desk.service restarts once.
- Tests: tests/test_tiktok_d214.py (10).

## D215 (Dec 15 2026, owner t1132u): On-chain paper gets realistic trading costs; Dev trading, News, Scalping, Utility removed

- Owner t1132u: "Yeah do that and get rid of the other 4 TikTok strats" (the offer: subtract realistic trading costs from the On-chain paper book, and remove the other four TikTok strategies).
- Archive: /root/paper_archive_20261215/ (MANIFEST.txt, final_summaries.txt): sqlite backups of data/sniper_dev.db and data/tiktok_paper.db (21:38 CT and again right after the stop, 21:48 CT, all integrity ok), logs, unit files, pre-D215 code copies. Nothing deleted.
  - Final (at stop): Dev trading dev cohort 282 closed/stuck, $-1055.08 as recorded, 54 wins (1 open). News 65 closed/stuck, $-428.85 recorded, 8 wins, 57 open + 1 pending. Utility 4 closed, $-21.24, 1 win, 1 open. Scalping 0 trades.
- Removed: desk-sniper-dev stopped + disabled (21:48 CT). desk-tiktok-paper restarted 21:48 CT running only the on-chain loop (news / scalp / utility loops not started; Book.signal refuses any strat other than onchain). Their 59 open/pending paper rows marked status 'removed' (why notes the old status). Code for the removed strategies stays in the repo/file for audit. All three On-chain wallets (udH4u5k3, A7NPQ, DDW7) stay watched.
- Cost finding: the D214 paper model already charged costs (1% swap fee per side, price impact = ticket / (liquidity/2) per side, $0.14 tx fee per side), about $1.06 per $25 trade. So the On-chain figures reported earlier (+$151) were already net of those costs, not gross.
- D215 realistic cost model = the D214 costs + 1.8% execution/delay haircut per side.
  - Calibration, desk.db read-only, Strat B LIVE closed orders (71; 58 of them ~$20 tickets; chain-derived fill prices that include tx fees and rent): buy fill vs signal price median +3.77% for ~$20 tickets; sell fill vs exit signal price median 2.69% worse. On-chain paper rows: median liquidity ~$12k, D214 entry impact median 0.42%, so the D214 model costs ~2.0% per side on the buy and ~1.9% on the sell. Adding 1.8% per side brings the model to ~3.8% buy / ~2.7% sell, matching the live medians.
  - Fixed fees: gmgn.fee_pct 1% (matches the 1% swap fee); priority 0.0002 + tip 0.001 SOL = 0.0012 SOL ~ $0.07 at SOL ~$57, so $0.14 per tx is conservative.
  - Copy guard logs (price seen vs pool price right after the copied wallet's buy): median +0.71%, mean +9.97% (skewed), i.e. delay drift is usually small but occasionally large; covered on average by the haircut.
  - Result: realistic cost ~ $1.97 per $25 round trip on the On-chain rows.
- Storage: new columns pnl_gross_usd (mid-to-mid, no costs), pnl_net_usd (D215 net), cost_usd, last_gross, last_net (open marks). Backfilled for all 223 entered On-chain rows. pnl_usd / last_pnl keep the D214 definition. Exit rules unchanged.
- Scorecard (tiktok_paper.scorecard, publisher tiktok.json): On-chain only, gross and net for Today (resets 8 AM CT) and all time, win counts gross vs net, open marked gross/net, per-wallet split, cost-model text. App tab web/app.js tiktokStrats() updated (app.js?v=76, sw v85).
- Results at ~21:58 CT: closed 208: gross +$364.38 (144 wins), D214 recorded +$144.94 (113 wins), D215 net -$45.82 (84 wins). Open 15: gross +$32.24, net +$1.50. Today since 8 AM CT: gross +$126.17, net -$26.14. All 208 closed trades are from udH4.
- desk.service restarted 21:51:23 CT so the publisher loads the new scorecard (tiktok.json is built inside main.py). Pre-restart: no orders in the last 3 h, no in-flight orders; the only open gmgn_orders are the frozen bags #465, 466, 469, 471, 478 (untouched). Copy still off (cpy.enabled=false). Backups /root/desk_pre_d215_20261215_215042.db (integrity ok) and /root/code_pre_d215_20261215_215042.tgz (secrets excluded).
- Not touched: live settings, modes, caps, every cpy.* key, Strat A, Momentum, Young Coin, D211 scanner, desk-research, desk-txpilot, desk-universe, desk-momentum. No Helius or GMGN calls.
- Tests: tests/test_tiktok_d214.py updated for D215 (11 tests). pytest tests: 10 failed (baseline 10), 1264 passed.

## D216 (Dec 18 2026, owner card t1136s4500): On-chain paper runner shut down

- Owner decision, card t1136s4500, Fri Dec 18 2026 8:40 AM CT: "Shut it down" (question: "Should On-chain keep running on paper?").
- desk-tiktok-paper stopped 08:40:54 CT and disabled. Afterwards: is-active=inactive, is-enabled=disabled.
- Archive: /root/paper_archive_20261218/ (MANIFEST.txt, final_summary.txt): tiktok_paper.db via the sqlite backup API after the stop (integrity ok), units/desk-tiktok-paper.service, logs/tiktok_paper.log, logs/journal_desk-tiktok-paper.txt, tiktok_paper.py copy. Nothing deleted: /opt/desk/data/tiktok_paper.db and the earlier archives /root/paper_archive_20261214 and /root/paper_archive_20261215 are kept.
- Final On-chain numbers (ticket 5; first signal Dec 14 15:49 CT, last close Dec 18 08:24 CT):
  - Closed 521: zero-cost gross +04.21 (369 wins); net after D215 realistic costs -11.12 (190 wins); estimated costs ,015.33 (~.95/trade). D214 recorded model for reference: +63.33 (269 wins).
  - Open at stop 2 (paper marks frozen, not sold): gross +.80, net -bash.03. No-entry signals 27.
  - Wallets: all 521 closed trades came from udH4 (gross +04.19, net -11.08); A7NPQ and DDW7 had 0 trades.
  - Result: profitable before costs, a loss after realistic trading costs.
- Not touched: desk.service (still running since Dec 15 21:51:23 CT, not restarted), the PWA TikTok tab (left in place, shows the frozen final figures), live settings, modes, caps, every cpy.* key, Strat A, Momentum, Young Coin, D211 scanner, desk-research, desk-txpilot, desk-universe, desk-momentum, frozen bags. No Helius or GMGN calls.

## D217 (Dec 20 2026, owner card t1136s4506): early-coin scanner shut down

- Owner decision, card t1136s4506, Sun Dec 20 2026 5:38 PM CT: "Shut the scanner down" (question: "What should I do with the scanner?").
- desk-scanner (D211, alerts only) stopped 17:39:49 CT and disabled. Afterwards: is-active=inactive, is-enabled=disabled.
- Archive: /root/scanner_archive_20261220/ (MANIFEST.txt, final_summary.txt): data/scanner.db via the sqlite backup API after the stop (WAL included, integrity ok), units/desk-scanner.service, logs/scanner.log, logs/scanner.log.1, logs/scanner.log.2, logs/journal_desk-scanner.txt, early_scanner.py copy. Nothing deleted: /opt/desk/data/scanner.db and the earlier archives /root/paper_archive_20261214, /root/paper_archive_20261215, /root/paper_archive_20261218 are kept.
- Final counts (Dec 11 15:24 CT to Dec 20 17:37 CT): 4926 evals (new 2667, smart 2109, grad 150). 256 alert rows, 253 sent: new 25 (24 sent), grad 88 (86 sent), smart 143 (143 sent, all H9VF). Outcome tracking unfinished on #256 (grad).
- Outcomes (DexScreener price vs alert price, before costs): new and grad losing at every horizon (4h: new 8% up, mean -77.5%; grad 15% up, mean -50.7%). smart positive early (5m mean +18.6%, 15m mean +21.9%) but weak later (1h median -45.3%; 4h 13% up, median -73.4%).
- Not touched: desk.service (still running since Dec 15 21:51:23 CT, not restarted), live settings, modes, caps, every cpy.* key, Strat A, Momentum, Young Coin, desk-research, desk-txpilot, desk-universe, desk-momentum, frozen bags. No Helius or GMGN calls.

## D218 (Dec 20 2026, owner spec t1138ua0): three Solana paper strategies (pullback / reclaim / breakout)

- Owner spec t1138ua0, Sun Dec 20 2026: build the three strategies pullback (Momentum Pullback, priority), reclaim (Liquidity Sweep Reversal) and breakout (Volume Breakout) as a paper test.
- Standalone desk-pullback-paper.service (started Dec 20 18:30 CT, PAPER ONLY): paper_3strats.py + paper_3strats_core.py (rules copied verbatim from the owner replay.py), report paper_3strats_report.py, tests/test_paper_3strats.py (21 tests).
- Writes only its own DB /opt/desk/data/paper_3strats.db. $10 per trade, separate simulated books per strategy; tracks forward_bar_1m and forward_bar_2m delay models (net at 2.5% and 5% per-side cost) plus a forward_quote track on live Jupiter lite-api executable quotes at measured latency.
- Free, keyless data only: PumpPortal migration websocket, read-only desk.db backfill, public Solana RPC (publicnode, mainnet-beta fallback) pool logs for 1m bars, Coinbase SOL-USD spot.
- No live orders, no wallet, no signing, no GMGN, no Helius, no push. desk.service and live settings/modes/caps/cpy.* keys untouched.

## D219 (Dec 20 2026, owner approval t1142u): Round 2 50/50 Blend two-way perp strategy on PAPER

- Owner approval, chat t1142u, Sun Dec 20 2026 7:30 PM CT: "Yeah thats fine" (offer: put the 50/50 Blend on paper with live perp prices and funding rates first).
- Standalone desk-perp-paper.service (started Dec 20 19:39 CT, enabled; PAPER ONLY): perp_paper.py (daemon) + perp_paper_core.py (rules), report perp_paper_report.py, tests/test_perp_paper.py (20 tests).
- Books: donchian_1x ($500, 1D Two-Way Donchian 30/15 L+S, 42 OKX perp tokens, 6 slots, 1x, -15% 1H backstop) + panic_pump_2x ($500, 4H Two-Way Panic+Pump dd12/pu22, tp8/sl6/h10, -12% 1H backstop, 12 core tokens, 4 slots, 2x isolated) = blend_50_50 ($1,000); shadow donchian_2x ($1,000, 2x isolated). Rules, universes, tie-break (entry time, -strength, symbol), slot sizing (equity/slots at cost), 0.20% RT fee, funding window (entry < fundingTime <= exit) and isolated liquidation (-(1/lev - 2.5%)) copied from the Round 2 backtest code.
- Fidelity note: the Round 2 data for the 30 non-core Donchian tokens began 2025-12-21 02:00 UTC and was resampled by index, so their daily bars run 02:00-02:00 UTC; reproduced. Candles come from the same OKX source as Round 2 (SPOT 1H, or SWAP 1H for FARTCOIN/POPCAT/SPX); fills use OKX SWAP bid/ask.
- Paper execution: close-based entries/exits at the first poll after the boundary at live bid/ask (long buy ask / sell bid; short sell bid / buy ask) + 0.10%/side; latency logged. Backstops filled at the stop price from finalized 1H highs/lows. Realized OKX 8H funding settled on open positions. No historical trades replayed; first eligible checks are the next bar closes.
- Data: free public OKX REST only (market/candles, market/history-candles, market/ticker, public/funding-rate-history). No Helius, no GMGN, no orders, no wallet, no push.
- Warmup: 42/42 tokens, Donchian daily bars ready 42/42, Panic+Pump 4H bars ready 12/12. RAM ~13 MB (peak ~26 MB). DB /opt/desk/data/perp_paper.db (WAL), log logs/perp_paper.log.
- Tests: tests/test_perp_paper.py 20 passed; pytest tests: 10 failed (baseline 10), 1305 passed.
- Not touched: desk.service (running since Dec 15 21:51:23 CT, not restarted), desk-pullback-paper, live settings, modes, caps, every cpy.* key, frozen bags.

## D222 (Dec 29 2026, owner approval t1160u): short-only perp books added to desk-perp-paper, PAPER ONLY

- Owner approval, chat t1160u, Tue Dec 29 2026: "Yeah do the test" (offer: set up a short-only test on paper). Numbering: D220 is used by trench_paper and d221 by the Dec 24 backups in /root.
- Backtest on the unchanged Round 2 engine and data (/workspace/desk-backtests/short-only on the box), $1,000 start, full year / out-of-sample: short-only Donchian 1x $1,649 / $1,214; short-only Panic+Pump 2x $1,193 / $1,025; short-only 50/50 blend $1,421 / $1,119; hold short 50% SOL + 50% BTC 1x $1,510 / $1,245. Two-way blend $2,441 / $1,638; long-only blend $1,479 / $1,353. 0 liquidations. The Round 2 funding data only covers Sep 15 - Dec 20 2026.
- New books inside desk-perp-paper: short_donchian_1x ($1,000, 6 slots, 1x), short_panic_pump_2x ($1,000, 4 slots, 2x isolated), short_blend_50_50 ($1,000 = short_blend_donchian_1x $500 + short_blend_panic_pump_2x $500). Same rules, fees, funding and liquidation checks as D219 with longs disabled. Separate sleeves (donchian_short, panic_pump_short) with their own busy and phantom state; existing books unchanged. No historical trades replayed.
- desk-perp-paper restarted Dec 29 2:22 PM CT; warmup 42/42. DB /opt/desk/data/perp_paper.db, report perp_paper_report.py. Backup /root/backup_d222_20261229_140959. No notifications, no app tab, no orders, no GMGN, no Helius.
- Tests: tests/test_perp_paper_short.py 13 passed; pytest tests: 10 failed (baseline 10), 1345 passed.
- Not touched: desk.service, live settings, modes, caps, every cpy.* key, wallets, frozen bags.

## D223 (Dec 29 2026, owner approval t1162s4636): clean slate. Live trading off, paper/research runners archived, strategy tabs removed

- Owner approval, chat t1162s4636, Tue Dec 29 2026 2:55 PM CT, after "We need new ideas clear everything from the app and let's start over": remove the strategy tabs and stop and archive all paper and research runners; keep Wallet, Account and Activity; turn off all live trading.
- Live trading: f.enabled true -> false (Wide Dip), hd.enabled true -> false (Hot Dip), and the global GMGN halt (meta gmgn_halted, same as /halt) unset -> true. All three block new buys only. Already off and left alone: gmgn.mode PAPER (a.retired true), desk.mode PAPER, strat_b.enabled, strat_b2.enabled, group.enabled, a2.enabled, qf.enabled, yc.enabled, yca.enabled, cpy.enabled, momentum.live (all false). Mode keys and every cpy.* key unchanged. To trade live again later: /unhalt plus the strategy's own switch.
- No non-frozen live positions were open. Nothing was sold, closed or ordered. Frozen bags #465, 466, 469, 471 (still open, sell_frozen) and #478, #503-#506 (already closed) untouched.
- Stopped and disabled: desk-bigwarz-paper, desk-momentum, desk-perp-paper, desk-pullback-paper, desk-research, desk-trench-paper, desk-v16-v17-paper; desk-txpilot (already dead) disabled. Unit files stay in /etc/systemd/system. Their DBs, state and logs moved to /root/archive_reset_20261229/ (MANIFEST.txt lists original paths). Runner code stays in the repo.
- App: removed tabs agents (the five Strat A pipeline agents), bigwarz, cpy, mom, paper, stra2, stratb2, strf, strhd, strqf, tiktok, v16v17, yca and their panels, plus the strategy cards on Wallet and the agent/strategy settings lists on Account. Kept: wallet, activity, account (coin and audit detail pages stay). Old routes open Wallet. Shell desk-shell-v87 -> v88, app.js?v=78 -> v=79.
- Wallet now shows one real-money profit card (trades.json "desk"): today resets 8 AM CT, all-time total in small print. It sums closed LIVE rows in gmgn_orders and strat_b_orders.
- publisher.py and live_api.py no longer build or publish strat_*.json, ypc.json, tiktok.json, v16_v17.json, bigwarz_paper.json. Generic core files are unchanged.
- Backup /root/backup_reset_20261229_1500/. desk.service restarted once. No new notification types.

## D224 (Dec 29 2026, owner approval t1167u): Round 3 Coinbase premium on BTC on PAPER

- Owner approval, chat t1167u, Tue Dec 29 2026 3:21 PM CT: "Yeah do that ..." (offer: put the Coinbase premium idea on paper).
- Standalone desk-cbprem-paper.service (started Dec 29 3:28 PM CT, enabled; PAPER ONLY): cbprem_paper.py (daemon, 5 min poll) + cbprem_paper_core.py (rules), report cbprem_paper_report.py, unit deploy/desk-cbprem-paper.service, tests/test_cbprem_paper.py. DB /opt/desk/data/cbprem_paper.db, log logs/cbprem_paper.log. RAM ~26 MB, MemoryMax 80M.
- Rules copied from /workspace/desk-backtests/round3 (macro.py, final.py, lib.psim): hourly premium = Coinbase BTC-USD close / Binance BTCUSDT spot close - 1; daily premium = mean over the UTC day; m7 = 7-day mean; long 1x if m7 > its 90-day mean, else short 1x. Signal at 00:00 UTC, fill at the 01:00 UTC bar open. Resize to 1x equity on flips and weekly (Friday 00:00 UTC signal). Liquidation at 2.5% maintenance on hourly highs/lows. Signals matched the backtest on all 1,430 days checked.
- Book: $1,000 start. 100 days of history loaded at startup (96 needed). First position opened at startup at the live price (LONG at 47,975); no backdated trades. If the service is down, missed hours are processed in order at their scheduled bar prices.
- Data: Coinbase Exchange BTC-USD 1H candles; Binance BTCUSDT spot 1H klines from data-api.binance.vision, Binance's public market-data-only endpoint (api.binance.com and fapi.binance.com return 451 from the droplet). Sources are never mixed; if one is down the book waits.
- Costs and funding: 0.10% per side as in the backtest. Fills and marks use the Coinbase US nano BTC perp (BIP-20DEC30-CDE) instead of the Binance perp. Funding is that contract's actual hourly rate from Coinbase's public product endpoint, charged on position value (positive = longs pay). That endpoint only shows the latest hour, so hours missed by more than 20 minutes reuse the last seen rate and are flagged estimated. Size is fractional; real contracts are 0.01 BTC.
- No orders, no wallet, no keys, no GMGN, no Helius, no notifications, no app tab. Backup /root/backup_d224_20261229_152753.
- Tests: tests/test_cbprem_paper.py 19 passed.
- Not touched: desk.service (not restarted), live settings, the halt, modes, caps, every cpy.* key, frozen bags.
