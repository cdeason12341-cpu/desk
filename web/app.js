/* Grok Bot desk app (Plan B, read-only). Decrypts the desk's published JSON with WebCrypto.
   Never builds FOMO URLs: every link comes from coin_url / link / profile_url / SIGNUP_URL in the data. */
(function () {
  "use strict";
  const POLL_S = 30, LIVE_POLL_S = 15, SALT = "grok-bot-desk/v1/salt", ITER = 200000;
  const AGENTS = ["scanner", "auditor", "analyst", "executor", "risk"];
  const CORE = ["state.json", "chart.json", "activity.json", "account.json", "scores.json", "feed.json", "trades.json", "scanner.json", "strat_a2.json", "strat_feed.json", "strat_b2.json", "strat_f.json", "strat_hd.json", "strat_qf.json", "ypc.json", "tiktok.json", "v16_v17.json", "bigwarz_paper.json", ...AGENTS.map(a => `agents/${a}.json`)];
  const $ = s => document.querySelector(s);
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const enc = new TextEncoder();
  const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;

  // ---------- credentials from the fragment, once
  (function readFragment() {
    const h = location.hash.replace(/^#/, "");
    if (h.includes("t=") && h.includes("d=")) {
      const p = new URLSearchParams(h);
      if (p.get("t") && p.get("d")) { localStorage.setItem("desk.t", p.get("t")); localStorage.setItem("desk.d", p.get("d")); }
      history.replaceState(null, "", location.pathname + location.search + "#/wallet");
    }
  })();
  const TOKEN = () => localStorage.getItem("desk.t"), DPATH = () => localStorage.getItem("desk.d");

  // ---------- crypto
  let keyP = null;
  function key() {
    if (!keyP) keyP = crypto.subtle.importKey("raw", enc.encode(TOKEN()), "PBKDF2", false, ["deriveKey"])
      .then(k => crypto.subtle.deriveKey({ name: "PBKDF2", salt: enc.encode(SALT), iterations: ITER, hash: "SHA-256" }, k, { name: "AES-GCM", length: 256 }, false, ["decrypt"]));
    return keyP;
  }
  const b64 = s => Uint8Array.from(atob(s), c => c.charCodeAt(0));
  async function decrypt(env) {
    if (!env || env.v !== 1 || !env.iv || !env.ct) throw new Error("bad envelope");
    const pt = await crypto.subtle.decrypt({ name: "AES-GCM", iv: b64(env.iv) }, await key(), b64(env.ct));
    return JSON.parse(new TextDecoder().decode(pt));
  }

  // ---------- phone notifications (DECISION 62). The phone tells the desk where to push through an encrypted note on a
  // private ntfy.sh topic (a hash of the token, never the token). Nothing here can trade: Approve/Skip open Telegram.
  const PUSH_SALT = "grok-bot-desk/v1/push:", NTFY = "https://ntfy.sh/";
  const PCATS = [["trades", "Trades", "GMGN live buys and sells with P&L"], ["approvals", "Approvals", "Big market-cap buys waiting for you, with Approve / Skip"],
    ["alerts", "Alerts", "Stop or sell failures, out of SOL, desk problems"], ["pipeline", "Pipeline", "A coin passing Scanner → Auditor → Analyst (one notification per coin, updated in place), plus Strat A2.0's bought / skipped step per coin"],
    ["stratb", "Strat A2.0", "A2.0 buys and sells, labelled LIVE (real money) or PAPER"], ["paper", "FOMO paper test", "Paper test buys and sells"], ["copy", "Copied trades", "🔁 Copied buys and sells of the wallet A copies, plus one quiet note per coin it skips"]];
  const PDEF = { trades: true, approvals: true, alerts: true, pipeline: true, stratb: true, paper: false, copy: true };
  const P = { busy: false, msg: "", sub: null, hash: null, checked: false };
  function pushCats() { try { return Object.assign({}, PDEF, JSON.parse(localStorage.getItem("desk.pushCats") || "{}")); } catch (_) { return Object.assign({}, PDEF); } }
  let ekeyP = null;
  function ekey() {
    if (!ekeyP) ekeyP = crypto.subtle.importKey("raw", enc.encode(TOKEN()), "PBKDF2", false, ["deriveKey"])
      .then(k => crypto.subtle.deriveKey({ name: "PBKDF2", salt: enc.encode(SALT), iterations: ITER, hash: "SHA-256" }, k, { name: "AES-GCM", length: 256 }, false, ["encrypt"]));
    return ekeyP;
  }
  const toB64 = u8 => btoa(String.fromCharCode(...new Uint8Array(u8)));
  const hex = buf => [...new Uint8Array(buf)].map(b => b.toString(16).padStart(2, "0")).join("");
  function b64uBytes(s) { s = s.replace(/-/g, "+").replace(/_/g, "/"); return Uint8Array.from(atob(s + "=".repeat((4 - s.length % 4) % 4)), c => c.charCodeAt(0)); }
  async function topicName() { return "gbdesk-" + hex(await crypto.subtle.digest("SHA-256", enc.encode(PUSH_SALT + TOKEN()))).slice(0, 40); }
  async function relay(msg) {
    const iv = crypto.getRandomValues(new Uint8Array(12));
    const ct = await crypto.subtle.encrypt({ name: "AES-GCM", iv }, await ekey(), enc.encode(JSON.stringify(Object.assign({}, msg, { ts: Date.now() }))));
    const r = await fetch(NTFY + await topicName(), { method: "POST", body: JSON.stringify({ v: 1, iv: toB64(iv), ct: toB64(ct) }) });
    if (!r.ok) throw new Error("relay HTTP " + r.status);
  }
  const pushSupported = () => "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
  const deviceName = () => (/Android/.test(navigator.userAgent) ? "Android" : /iPhone|iPad/.test(navigator.userAgent) ? "iPhone" : "Desktop") + (/Chrome\//.test(navigator.userAgent) ? " Chrome" : "");
  async function refreshSub() {
    if (!pushSupported()) { P.checked = true; return; }
    try {
      const reg = await navigator.serviceWorker.ready;
      P.sub = await reg.pushManager.getSubscription();
      P.hash = P.sub ? hex(await crypto.subtle.digest("SHA-256", enc.encode(P.sub.endpoint))).slice(0, 16) : null;
    } catch (_) { P.sub = null; P.hash = null; }
    P.checked = true;
  }
  function pushOn() { return pushSupported() && Notification.permission === "granted" && !!P.sub; }
  function deskHasMe() { const subs = F("state.json")?.push?.subs; return subs && P.hash ? subs.some(s => s.id === P.hash) : null; }
  async function enablePush() {
    const vapid = F("state.json")?.push?.vapid;
    if (!vapid) { P.msg = "The desk hasn't published its notification key yet. Pull down to refresh in a minute and tap again."; render(); return; }
    P.busy = true; P.msg = ""; render();
    try {
      const perm = await Notification.requestPermission();
      if (perm !== "granted") throw new Error(perm === "denied" ? "blocked" : "dismissed");
      const reg = await navigator.serviceWorker.ready;
      const want = b64uBytes(vapid);
      let sub = await reg.pushManager.getSubscription();
      const have = sub?.options?.applicationServerKey;
      if (sub && have && toB64(have) !== toB64(want)) { await sub.unsubscribe(); sub = null; }
      if (!sub) sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: want });
      await relay({ type: "sub", sub: sub.toJSON(), cats: pushCats(), device: deviceName() });
      localStorage.setItem("desk.pushSent", String(Date.now()));
      P.msg = "Done ✓ A “Notifications on ✓” alert should pop up within a few seconds.";
    } catch (e) {
      P.msg = e.message === "blocked" ? "Notifications are blocked for this app. In Chrome tap ⋮ → Settings → Site settings → Notifications, allow this site (or long-press the app icon → App info → Notifications → on), then tap the button again."
        : e.message === "dismissed" ? "The prompt was closed. Tap the button again and choose Allow." : "Couldn't turn on notifications: " + e.message;
    }
    P.busy = false; await refreshSub(); render();
  }
  async function savePushCats(cats) {
    localStorage.setItem("desk.pushCats", JSON.stringify(cats));
    if (P.sub) { try { await relay({ type: "sub", sub: P.sub.toJSON(), cats, device: deviceName() }); P.msg = "Saved ✓"; } catch (e) { P.msg = "Couldn't save: " + e.message; } }
    render();
  }
  async function testPush() {
    if (!P.sub) return;
    try { await relay({ type: "test", endpoint: P.sub.endpoint }); P.msg = "Test sent. It should arrive within a few seconds."; } catch (e) { P.msg = "Couldn't send the test: " + e.message; }
    render();
  }
  async function disablePush() {
    try { if (P.sub) { await relay({ type: "unsub", endpoint: P.sub.endpoint }); await P.sub.unsubscribe(); } P.msg = "Notifications are off on this phone."; } catch (e) { P.msg = "Couldn't turn off: " + e.message; }
    await refreshSub(); render();
  }
  async function pushResync() {                 // the phone is subscribed but the desk doesn't list it: tell it again (max every 10 min)
    if (!pushOn() || deskHasMe() !== false) return;
    if (Date.now() - +(localStorage.getItem("desk.pushSent") || 0) < 10 * 60 * 1000) return;
    try { await relay({ type: "sub", sub: P.sub.toJSON(), cats: pushCats(), device: deviceName() }); localStorage.setItem("desk.pushSent", String(Date.now())); } catch (_) {}
  }
  function pushBanner() {
    if (!P.checked || !pushSupported() || pushOn()) return "";
    if (+(localStorage.getItem("desk.pushLater") || 0) > Date.now()) return "";
    const denied = Notification.permission === "denied";
    return `<div class="card pushcta"><div class="t1">🔔 Get live notifications</div>
      <div class="sub wrap">Buys, sells with P&amp;L, approvals and alerts pop up on your phone right away. Telegram keeps working as a backup.</div>
      <button class="btn pushbtn" id="pushOn"${P.busy ? " disabled" : ""}>${P.busy ? "Turning on…" : denied ? "Notifications blocked · how to fix" : "Turn on notifications"}</button>
      ${P.msg ? `<div class="hint">${esc(P.msg)}</div>` : ""}<button class="later" id="pushLater">Not now</button></div>`;
  }
  function pushSection() {
    if (!pushSupported()) return `<h1>Notifications</h1><div class="card"><div class="sub wrap">This browser can't show notifications. Open the app in Chrome on your phone.</div></div>`;
    const on = pushOn(), cats = pushCats(), me = deskHasMe(), last = F("state.json")?.push?.last;
    const ypc = F("ypc.json") || {};
    const pcatShow = { trades: true, alerts: true, copy: bookLive(ypc.cpyBook),
      approvals: false, pipeline: false, stratb: !HIDE_V2 && bookLive(F("strat_a2.json")), paper: false };   // DECISION 176
    let h = `<h1>Notifications</h1><div class="card">`;
    if (!on) {
      h += `<div class="sub wrap">Off on this phone. Telegram (@Denarpobot) still gets everything.</div>
        <button class="btn pushbtn" id="pushOn"${P.busy ? " disabled" : ""}>${P.busy ? "Turning on…" : "🔔 Turn on notifications"}</button>`;
    } else {
      h += `<div class="row"><div class="grow"><div class="t">On for this phone</div><div class="s wrap">${me === true ? "The desk has this phone ✓" : me === false ? "Waiting for the desk to confirm (next update)" : "Checking…"}${last ? " · last sent " + esc(tm(last.t)) : ""}</div></div><span class="toggle on"></span></div>`;
      h += PCATS.filter(([k]) => pcatShow[k]).map(([k, label, sub]) => `<label class="row pcat"><div class="grow"><div class="t">${label}</div><div class="s wrap">${sub}</div></div>
        <input type="checkbox" class="pchk" data-cat="${k}"${cats[k] ? " checked" : ""}><span class="toggle${cats[k] ? " on" : ""}"></span></label>`).join("");
      h += `<div class="ovr"><button class="btn ghost" id="pushTest">Send a test</button><button class="btn ghost" id="pushOff">Turn off</button></div>`;
    }
    if (P.msg) h += `<div class="hint">${esc(P.msg)}</div>`;
    return h + `</div>`;
  }
  function bindPush() {
    const on = $("#pushOn");
    if (on) on.onclick = () => { if (Notification.permission === "denied") { P.msg = "Notifications are blocked for this app. In Chrome tap ⋮ → Settings → Site settings → Notifications, allow this site (or long-press the app icon → App info → Notifications → on), then tap the button again."; render(); return; } enablePush(); };
    const later = $("#pushLater"); if (later) later.onclick = () => { localStorage.setItem("desk.pushLater", String(Date.now() + 24 * 3600 * 1000)); render(); };
    const t = $("#pushTest"); if (t) t.onclick = testPush;
    const off = $("#pushOff"); if (off) off.onclick = disablePush;
    document.querySelectorAll(".pchk").forEach(cb => cb.onchange = () => { const c = pushCats(); c[cb.dataset.cat] = cb.checked; savePushCats(c); });
  }

  // ---------- data store
  const S = { files: {}, lastGood: null, offline: null, badKey: false, missing: new Set(), loadedOnce: false };
  window.__desk = S;
  const base = () => `d/${encodeURIComponent(DPATH())}/`;
  async function fetchFile(f) {
    let r;
    try { r = await fetch(base() + f + "?t=" + Date.now(), { cache: "no-store" }); }
    catch (e) { throw Object.assign(new Error("network"), { net: true }); }
    if (r.status === 404) { S.missing.add(f); return null; }
    if (!r.ok) throw Object.assign(new Error("http " + r.status), { net: true });
    const env = await r.json();
    try { const obj = await decrypt(env); S.missing.delete(f); S.files[f] = obj; return obj; }
    catch (e) { S.badKey = true; throw e; }
  }
  // ---------- live source (DECISION 75): the droplet serves the same encrypted files ~2s fresh; Pages is the fallback.
  // The bearer is a hash of the token (the token itself never leaves the phone); the data stays encrypted end to end.
  const LIVE_URL = "https://165-227-20-72.sslip.io/live/v1/bundle", LIVE_S = 2, LIVE_TIMEOUT_MS = 4000, LIVE_RETRY_MS = 30000;
  const L = { boot: null, seq: {}, heavyAt: 0, builtAtMs: 0, okAt: 0, failAt: 0, src: null, bearer: null, bearerFor: null };
  window.__deskLive = L;
  // small files every poll; the big, constantly changing ones only for the view on screen (+ all of them every 2 min)
  const LIGHT = ["state.json", "chart.json", "activity.json", "account.json", "scores.json", "trades.json", "strat_a2.json", "strat_feed.json", "strat_b2.json", "strat_f.json", "strat_hd.json", "strat_qf.json", "ypc.json", "tiktok.json", "v16_v17.json", "bigwarz_paper.json"];
  const HEAVY_ALL = ["feed.json", "scanner.json", ...AGENTS.map(a => `agents/${a}.json`)];
  const VIEW_HEAVY = { alive: ["feed.json"], scores: ["feed.json"], scanner: ["scanner.json"], 
    agents: AGENTS.map(a => `agents/${a}.json`), coin: ["feed.json", "agents/analyst.json"], audit: ["feed.json", "agents/analyst.json"] };
  async function liveBearer() {
    if (L.bearerFor !== TOKEN()) {
      const h = new Uint8Array(await crypto.subtle.digest("SHA-256", enc.encode("grok-bot-desk/v1/live:" + TOKEN())));
      L.bearer = Array.from(h, b => b.toString(16).padStart(2, "0")).join(""); L.bearerFor = TOKEN();
    }
    return L.bearer;
  }
  async function fetchLive(view, coin) {
    const all = !S.files["feed.json"] || Date.now() - L.heavyAt > 120000;
    const want = LIGHT.concat(all ? HEAVY_ALL : (VIEW_HEAVY[view] || []));
    const q = new URLSearchParams();
    if (L.boot) q.set("b", L.boot);
    q.set("w", want.map(f => f.replace(/\.json$/, "") + "." + (L.seq[f] || 0)).join(","));
    if (coin) q.set("coin", coin);
    const ac = new AbortController(); const to = setTimeout(() => ac.abort(), LIVE_TIMEOUT_MS);
    let r;
    try { r = await fetch(LIVE_URL + "?" + q, { cache: "no-store", headers: { Authorization: "Bearer " + await liveBearer() }, signal: ac.signal, referrerPolicy: "no-referrer" }); }
    finally { clearTimeout(to); }
    if (!r.ok) throw Object.assign(new Error("live " + r.status), { warm: r.status === 503 });   // 503 = server waking up
    const out = await r.json();
    const dec = await Promise.all(Object.entries(out.files || {}).map(async ([f, env]) => [f, await decrypt(env)]));
    if (out.boot !== L.boot) { L.boot = out.boot; L.seq = {}; }
    for (const [f, obj] of dec) { S.files[f] = obj; S.missing.delete(f); L.seq[f] = (out.seqs || {})[f] || 0; }
    // a file left out is unchanged, or only its clock fields ticked (ages grow from its own ts), so it is kept as is
    if (all) L.heavyAt = Date.now();
    L.builtAtMs = out.builtAtMs || Date.now(); L.okAt = Date.now(); L.src = "droplet";
    return dec.length;
  }
  let pollTimer = null, countdown = null, nextAt = 0;
  async function poll() {
    clearTimeout(pollTimer);
    if (!TOKEN() || !DPATH()) { render(); return; }
    if (document.hidden) return;                      // paused while hidden; visibilitychange resumes
    const r = route();
    const coin = (r.name === "coin" || r.name === "audit") ? r.arg : null;
    let live = false, changed = 1, warm = false;
    if (!L.failAt || Date.now() - L.failAt > LIVE_RETRY_MS) {
      try { changed = await fetchLive(r.name, coin); live = true; L.failAt = 0; L.warmN = 0; }
      catch (e) {
        if (e && e.warm && (L.warmN = (L.warmN || 0) + 1) <= 5) { warm = true; L.failAt = 0; }
        else { L.failAt = Date.now(); L.src = "pages"; L.warmN = 0; }
      }
    }
    let failed = false;
    const want = live || (warm && S.files["state.json"]) ? [] : CORE.slice();
    // t601u: a light file the droplet did not send (older server) is read once from Pages instead of staying empty
    if (live) for (const f of LIGHT) if (!S.files[f] && !S.missing.has(f) && !(poll._pg || (poll._pg = new Set())).has(f)) { poll._pg.add(f); want.push(f); }
    if (coin) for (const f of [`coin/${coin}.json`, `audit/${coin}.json`]) if (!live || !S.files[f]) want.push(f);
    await Promise.all(want.map(f => fetchFile(f).catch(e => { if (e.net && !live) failed = true; })));
    if (!live && !failed) L.src = "pages";
    S.loadedOnce = true;
    if (failed) { S.offline = S.offline || Date.now(); }
    else { S.offline = null; if (S.files["state.json"]) S.lastGood = S.files["state.json"].ts; }
    const delay = live ? LIVE_S : warm ? 1 : LIVE_HASH[r.name] ? LIVE_POLL_S : POLL_S;
    nextAt = Date.now() + delay * 1000;
    const view = r.name + "/" + (r.arg || "");
    if (!live || changed || want.length || poll._view !== view || !S.rendered) { render(); S.rendered = true; } else chrome();
    poll._view = view;
    if (!live || Date.now() - (poll._sync || 0) > 30000) { poll._sync = Date.now(); pushResync(); }
    pollTimer = setTimeout(poll, delay * 1000);
  }
  function srcPill() {
    const el = $("#srcPill"); if (!el) return;
    const st = F("state.json");
    if (L.src === "droplet" && Date.now() - L.okAt < 15000) {
      const age = Math.max(0, (Date.now() - L.builtAtMs) / 1000);
      el.className = "srcpill on"; el.textContent = `● live ${ago(age)}`;
      el.title = "Straight from the desk server";
    } else if (st) {
      const age = Math.max(0, (Date.now() - new Date(st.ts)) / 1000);
      el.className = "srcpill"; el.textContent = `Pages ${ago(age)}`;
      el.title = "Backup copy via GitHub Pages";
    } else el.className = "srcpill hidden";
  }
  setInterval(srcPill, 1000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });
  setInterval(() => { if (S.offline) statusRow(); }, 1000);

  // ---------- formatting
  const money = v => v == null ? "—" : (v < 0 ? "-$" : "$") + Math.abs(v).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const pct = v => v == null ? "—" : (v >= 0 ? "+" : "") + Number(v).toFixed(1) + "%";
  const tm = t => t ? new Date(t).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }) : "—";
  const tmCT = t => t ? new Date(t).toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit", timeZone: "America/Chicago" }) + " CT" : "—";
  const price = v => v == null ? "—" : "$" + Charts.fmtP(Number(v));
  const ago = s => s == null ? "—" : s < 90 ? Math.round(s) + "s" : Math.round(s / 60) + "m";
  const short = m => m ? m.slice(0, 4) + "…" + m.slice(-4) : "";
  const solAmt = v => v == null ? "—" : Number(v).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 4 }) + " SOL";
  const F = f => S.files[f];
  function gmgnState() { return F("state.json")?.gmgn || F("account.json")?.gmgn || null; }

  // ---------- routing
  // Owner 2026-11-17 5:59 PM CT: paper views hidden (data kept); old paper routes land on the LIVE views.
  // Owner 2026-11-17 6:20 PM CT (DECISION 72): Wallet / Strat A / Strat B tabs, each strategy with its own feed. Home folds into Wallet.
  // DECISION 105 (owner t587u): Strategy B is retired; its old routes open the Strat A2.0 tab
  // DECISION 130 (owner t698u): hide A2.0 and B2.0 tabs and wallet/home cards so the app looks cleaner.
  // They keep running in the background (A2.0 stays off; B2.0 stays PAPER). Alerts are unchanged.
  // Set HIDE_V2 to false to bring the tabs and cards back; old #/stra2 and #/stratb2 links then open those tabs again.
  const HIDE_V2 = true;
  const V2 = HIDE_V2 ? "strf" : "stra2";
  // DECISION 176 (owner t983u): hide tabs/cards/notification sections for strategies that are not running.
  // Running = the published book is live. Code stays; turning the strategy back on brings the tab back. Old #/ links to a hidden tab still open it (so an open bag is reachable).
  function bookLive(book) { return !!(book && book.live); }
  function hideIdleTabs() {
    const y = F("ypc.json") || {};
    const hide = (tab, book) => {
      if (!book) return;                         // not published yet: leave the index.html default
      document.querySelectorAll(".tabs a[data-tab=" + tab + "]").forEach(el => el.classList.toggle("hidden", !bookLive(book)));
    };
    hide("strhd", F("strat_hd.json"));
    hide("strf", F("strat_f.json"));
    hide("strqf", F("strat_qf.json"));
    hide("paper", y.liveBook);
    hide("yca", y.ycaBook);
    hide("cpy", y.cpyBook);
    hide("mom", y.momBook);                      // DECISION 198
  }
  const ALIAS = { quickflip: "strqf", qf: "strqf", home: "wallet", live: V2, stratblive: V2, apaper: "strhd", hotdip: "strhd", hd: "strhd", bpaper: V2, stratb: V2, bfeed: V2, bwatch: V2, a2: V2, stratf: "strf", f: "strf", ypc: "paper", young: "paper", youngcoin: "paper", aggressive: "yca", ycaggressive: "yca", ycagg: "yca", momentum: "mom", v16: "v16v17", v17: "v16v17", trenches: "v16v17", bw: "bigwarz", bigwarzeth: "bigwarz" };
  if (HIDE_V2) { ALIAS.stra2 = "strf"; ALIAS.stratb2 = "strf"; }   // old links to the hidden tabs open Wide Dip
  const LIVE_HASH = { scores: 1, scanner: 1, alive: 1, bfeed: 1, bwatch: 1, wallet: 1, strata: 1, stra2: 1, stratb2: 1, strf: 1, strhd: 1, strqf: 1, paper: 1, yca: 1, cpy: 1, mom: 1, tiktok: 1, v16v17: 1, bigwarz: 1 };   // 15s polls: wallet + budgets stay fresh
  function applyAlias() {
    const raw = location.hash.replace(/^#\/?/, "");
    const name = raw.split("/")[0] || "wallet";
    if (!ALIAS[name]) return;
    const rest = raw.split("/").slice(1).filter(Boolean).join("/");
    history.replaceState(null, "", location.pathname + location.search + "#/" + ALIAS[name] + (rest ? "/" + rest : ""));
  }
  function route() {
    applyAlias();
    const p = location.hash.replace(/^#\/?/, "").split("/");
    return { name: p[0] || "wallet", arg: p[1] ? decodeURIComponent(p[1]) : null };
  }
  window.addEventListener("hashchange", () => { window.scrollTo(0, 0); const r = route(); if (r.name === "coin" || r.name === "audit" || LIVE_HASH[r.name]) poll(); else render(); });

  // ---------- chrome
  function statusRow() {
    const el = $("#statusRow");
    if (S.badKey) { el.className = "status"; el.textContent = "Can't read the desk with this link. Open the latest desk link from Telegram."; return; }
    if (S.offline) {
      const n = Math.max(0, Math.round((nextAt - Date.now()) / 1000));
      el.className = "status"; el.textContent = `Desk offline · retrying in ${n}s · last update ${S.lastGood ? tm(S.lastGood) : "never"}`; return;
    }
    const st = F("state.json");
    if (st) { const age = (Date.now() - new Date(st.ts)) / 1000; if (age > 600) { el.className = "status info"; el.textContent = `Desk data is ${ago(age)} old · last update ${tm(st.ts)}`; return; } }
    el.className = "status hidden";
  }
  function aIsLive() { return gmgnState()?.mode === "LIVE"; }
  function aIsPaper() { return gmgnState()?.mode === "PAPER" && gmgnState()?.enabled !== false; }
  function bIsLive(b) { return false; }     // DECISION 105: Strategy B is retired (never LIVE in the app)
  function bProfile(b) {
    return (b || F("strat_b.json"))?.profile || "default";
  }
  function bLiveLabel(b) {
    if (!bIsLive(b)) return "PAPER";
    return bProfile(b) === "gta" ? "LIVE (GTA)" : bProfile(b) === "research" ? "LIVE (research)" : "LIVE";
  }
  function usdShort(v) {
    if (v == null || !Number.isFinite(Number(v))) return null;
    const n = Number(v);
    if (Math.abs(n - Math.round(n)) < 1e-9) return "$" + Math.round(n).toLocaleString();
    return money(n);
  }
  // DECISION 111: A2.0's tiered LIVE ticket, e.g. "$100, else $75, else $50, else what free SOL covers down to $10"
  function a2TierText(L) {
    const t = (L && L.tiers) || [];
    if (!t.length) return L && L.capUsd != null ? "up to " + money(L.capUsd) + " per trade" : "";
    const sd = L.stepDown;                                   // DECISION 116: automatic step-down
    if (sd && sd.lossUsd > 0 && sd.active) return `ticket ${money(sd.ticketUsd)} now (dropped from ${money(t[0])} after −${money(sd.lossUsd)}; ${money(t[0])} again at 8 AM CT), else what free SOL covers down to ${money(L.minTradeUsd ?? 10)}`;
    return "ticket " + t.map(x => usdShort(x) || money(x)).join(", else ") + (L.minTradeUsd != null ? ", else what free SOL covers down to " + (usdShort(L.minTradeUsd) || money(L.minTradeUsd)) : "")
      + (sd && sd.lossUsd > 0 ? ` · drops to ${money(sd.ticketUsd)} if down ${money(sd.lossUsd)} (counted ${money(sd.netUsd || 0)})` : "");
  }
  // DECISION 121: A2.0 adaptive bounce-aware stop budget
  function a2SmartStopText(L) {
    const sm = L && L.smartStop;
    if (!sm) return "";
    if (sm.text) return sm.text;
    if (!sm.enabled) return "smart stop off";
    const used = Math.round(sm.usedUsd || 0);
    const bud = sm.budgetUsd || 100;
    return `smart stop on, $${used} of $${bud} used`;
  }
  // DECISION 124: A2.0 is live only when mode is LIVE and a2.enabled is not false.
  function a2IsLive(a, gm) {
    a = a || F("strat_a2.json");
    gm = gm || F("state.json")?.gmgn;
    const mode = (a && a.mode) || (gm && gm.a2Mode);
    const en = a && "enabled" in a ? a.enabled : (gm && "a2Enabled" in gm ? gm.a2Enabled : true);
    return mode === "LIVE" && en !== false;
  }
  // DECISION 113 / 122: A2.0's daily real-money loss kill, or a tonight-only resume window
  function a2KillText(L) {
    const k = L && L.lossKill;
    if (!k || !(k.limitUsd > 0)) return "No loss limit on A2.0";
    if (k.resume) {
      const r = k.resume;
      if (r.tripped) return `A2.0 shut off until 8 AM CT: lost ${money(-(r.tripped.net || r.netUsd || 0))} of its ${money(r.limitUsd)} tonight limit · open trades keep their exits · the ${money(k.dailyLimitUsd ?? k.limitUsd)} daily kill returns at 8 AM CT`;
      return `Resumed tonight: A2.0 stops new buys at −${money(r.limitUsd)} more · counted ${money(r.netUsd || 0)} since ${r.since ? tmCT(r.since) : "resume"} · the day's −${money(k.dailyLimitUsd ?? k.limitUsd)} limit was already hit · resets 8 AM CT`;
    }
    if (k.tripped) return `A2.0 shut off for the day: lost ${money(-(k.tripped.net || 0))} of its ${money(k.limitUsd)} daily limit · open trades keep their exits · resets 8 AM CT`;
    return `Daily loss limit: A2.0 stops new buys at −${money(k.limitUsd)} · counted ${money(k.netUsd || 0)} since ${k.since ? tmCT(k.since) : "8 AM CT"} · resets 8 AM CT`;
  }
  function sizeLadder(g) {
    if (!g) return "";
    if (g.sizeLabel) return g.sizeLabel;
    const parts = [usdShort(g.capTradeUsd)];
    if (g.stepTradeUsd > 0 && g.stepTradeUsd < g.capTradeUsd) parts.push(usdShort(g.stepTradeUsd));
    if (g.fallbackTradeUsd != null) parts.push(usdShort(g.fallbackTradeUsd));
    const label = parts.filter(Boolean).join(", then ");
    return label || (g.capTradeUsd != null ? money(g.capTradeUsd) + " max / trade" : "");
  }
  function chrome() {
    const st = F("state.json");
    const b = $("#modeBadge");
    const aOn = aIsLive(), aPaper = aIsPaper(), bOn = bIsLive();
    const bLab = bLiveLabel();
    const a2On = a2IsLive();
    if (aOn) { b.classList.remove("hidden"); b.textContent = a2On ? "A + A2.0 LIVE" : "A LIVE"; b.classList.add("live"); }
    else if (aPaper) { b.classList.remove("hidden"); b.textContent = "A PAPER"; b.classList.remove("live"); }
    else if (st) { b.classList.remove("hidden"); b.textContent = st.mode; b.classList.toggle("live", st.mode === "LIVE"); }
    else b.classList.add("hidden");
    document.querySelectorAll(".tabs a[data-tab=strata] .tabbadge").forEach(el => { el.textContent = aOn ? "LIVE" : aPaper ? "PAPER" : "OFF"; el.classList.toggle("off", !aOn && !aPaper); });
    document.querySelectorAll(".tabs a[data-tab=stra2]").forEach(el => el.classList.toggle("hidden", HIDE_V2));   // DECISION 130
    document.querySelectorAll(".tabs a[data-tab=stratb2]").forEach(el => el.classList.toggle("hidden", HIDE_V2 || !b2Shown()));   // t604u / DECISION 130
    { const b2 = F("strat_b2.json"); document.querySelectorAll(".tabs a[data-tab=stratb2] .tabbadge").forEach(el => { const on2 = b2 && b2.enabled !== false; el.textContent = on2 ? (b2.mode || "PAPER") : "OFF"; el.classList.toggle("off", !on2); }); }
    { const f = F("strat_f.json") || {}, st = (F("state.json") || {}).gmgn || F("state.json") || {};
      const enabled = f.enabled != null ? !!f.enabled : !!st.fEnabled;
      const mode = f.mode || st.fMode || "PAPER";
      const live = f.live != null ? !!f.live : (enabled && mode === "LIVE");
      document.querySelectorAll(".tabs a[data-tab=strf] .tabbadge").forEach(el => {
        el.textContent = live ? "LIVE" : enabled ? mode : "OFF"; el.classList.toggle("off", !enabled);
      }); }   // DECISION 125 / 126: badge follows the API (LIVE when F is live), not the HTML default
    { const f = F("strat_qf.json") || {}, st = (F("state.json") || {}).gmgn || F("state.json") || {};
      const enabled = f.enabled != null ? !!f.enabled : !!st.qfEnabled;
      const mode = f.mode || st.qfMode || "PAPER";
      const live = f.live != null ? !!f.live : (enabled && mode === "LIVE");
      document.querySelectorAll(".tabs a[data-tab=strqf] .tabbadge").forEach(el => {
        el.textContent = live ? "LIVE" : enabled ? mode : "OFF"; el.classList.toggle("off", !enabled);
      }); }   // DECISION 138: Quick Flip
    { const f = F("strat_hd.json") || {}, st = (F("state.json") || {}).gmgn || F("state.json") || {};
      const enabled = f.enabled != null ? !!f.enabled : !!st.hdEnabled;
      const mode = f.mode || st.hdMode || "PAPER";
      const live = f.live != null ? !!f.live : (enabled && mode === "LIVE");
      document.querySelectorAll(".tabs a[data-tab=strhd] .tabbadge").forEach(el => {
        el.textContent = live ? "LIVE" : enabled ? mode : "OFF"; el.classList.toggle("off", !enabled);
      }); }   // DECISION 129: Hot Dip in Strat A's tab slot
    { const y = F("ypc.json") || {}, L = y.liveBook || {}; document.querySelectorAll(".tabs a[data-tab=paper] .tabbadge").forEach(el => { const t = L.live ? "LIVE" : L.enabled ? (L.mode || "PAPER") : (y.off ? "OFF" : "PAPER"); el.textContent = t; el.classList.toggle("off", !L.live && !!y.off); }); }   // DECISION 137 / 156: LIVE when the Young Coin live book is on
    { const B = (F("ypc.json") || {}).ycaBook || {}; document.querySelectorAll(".tabs a[data-tab=yca] .tabbadge").forEach(el => { el.textContent = B.live ? "LIVE" : B.enabled ? (B.mode || "PAPER") : "OFF"; el.classList.toggle("off", !B.live); }); const C = (F("ypc.json") || {}).cpyBook || {}; document.querySelectorAll(".tabs a[data-tab=cpy] .tabbadge").forEach(el => { el.textContent = C.live ? "LIVE" : C.enabled ? (C.mode || "PAPER") : "OFF"; el.classList.toggle("off", !C.live); }); }   // DECISION 167: YC Aggressive LIVE badge
    { const M = (F("ypc.json") || {}).momBook || {}; document.querySelectorAll(".tabs a[data-tab=mom] .tabbadge").forEach(el => { el.textContent = M.status === "armed" ? "LIVE" : M.status === "paused (loss cap)" ? "PAUSED" : "OFF"; el.classList.toggle("off", M.status !== "armed"); }); }   // DECISION 198
    hideIdleTabs();   // DECISION 176
    { const a2 = F("strat_a2.json"); document.querySelectorAll(".tabs a[data-tab=stra2] .tabbadge").forEach(el => { const on2 = a2 && a2.enabled !== false; el.textContent = on2 ? (a2.mode || "PAPER") : "OFF"; el.classList.toggle("off", !on2); }); }
    const act = F("activity.json"); const seen = +(localStorage.getItem("desk.seen") || 0);
    const top = act && act.items && act.items[0] ? act.items[0].id : 0;
    $("#bellDot").classList.toggle("hidden", !(top > seen));
    const r = route().name;
    const on = { wallet: r === "wallet" || r === "coin" || r === "audit", stra2: r === "stra2",
      strata: r === "strata" || r === "alive" || r === "scores" || r === "scanner" };
    document.querySelectorAll(".tabs a").forEach(a => a.classList.toggle("on", a.dataset.tab === r || !!on[a.dataset.tab]));
    statusRow();
  }
  $("#bellBtn").onclick = () => { location.hash = "#/activity"; };
  $("#searchBtn").onclick = () => { const s = $("#searchBar"); s.classList.toggle("hidden"); if (!s.classList.contains("hidden")) $("#searchIn").focus(); };
  $("#searchIn").oninput = e => search(e.target.value);

  // ---------- coin index for search / names (only from published data)
  function coins() {
    const m = new Map();
    const add = (mint, name, symbol, link, extra) => { if (!mint) return; const c = m.get(mint) || { mint }; c.name = c.name || name; c.symbol = c.symbol || symbol; c.link = c.link || link; Object.assign(c, extra || {}); m.set(mint, c); };
    const sc = F("agents/scanner.json");
    (sc?.room || []).forEach(r => add(r.mint, r.name, r.symbol, r.link, { room: true }));
    (sc?.feed || []).forEach(r => add(r.mint, r.name, r.symbol, r.link, { scan: r }));
    (F("agents/auditor.json")?.recent || []).forEach(r => add(r.mint, null, null, r.link || r.coin_url));
    (F("state.json")?.positions || []).forEach(p => add(p.mint, p.name, p.symbol, p.link));
    (F("activity.json")?.items || []).forEach(a => add(a.mint, null, null, a.link));
    (F("scores.json")?.items || []).forEach(a => add(a.mint, a.name, a.symbol, a.link));
    (F("feed.json")?.items || []).forEach(a => add(a.mint, a.name, a.symbol, a.link));
    return m;
  }
  function search(q) {
    q = q.trim().toLowerCase(); const out = $("#searchRes");
    if (!q) { out.innerHTML = ""; return; }
    const res = [...coins().values()].filter(c => [c.name, c.symbol, c.mint].some(v => v && v.toLowerCase().includes(q))).slice(0, 8);
    out.innerHTML = res.length ? res.map(c => `<a class="row" href="#/coin/${encodeURIComponent(c.mint)}"><div class="ico cyan">${esc((c.symbol || c.name || "?").slice(0, 2))}</div><div class="grow"><div class="t">${esc(c.name || c.symbol || short(c.mint))}</div><div class="s">${esc(c.symbol || "")} · ${esc(short(c.mint))}</div></div></a>`).join("")
      : `<div class="empty">No coin matches “${esc(q)}” in tonight's data</div>`;
    out.querySelectorAll("a").forEach(a => a.onclick = () => { $("#searchBar").classList.add("hidden"); $("#searchIn").value = ""; out.innerHTML = ""; });
  }

  // ---------- screens
  const V = $("#view");
  function skeleton() { return `<div class="card"><div class="skel" style="width:40%"></div><div class="skel" style="height:40px;width:70%"></div><div class="skel"></div></div><div class="card"><div class="skel"></div><div class="skel" style="width:60%"></div></div>`; }
  function emptyBox(t, s) { return `<div class="card empty"><div class="e1">${esc(t)}</div><div>${esc(s || "")}</div></div>`; }
  function gate() {
    if (!TOKEN() || !DPATH()) return emptyBox("Open your desk link", "Open the desk link the bot sent you in Telegram (@Denarpobot). It unlocks this app on this phone.");
    if (!S.loadedOnce) return skeleton();
    if (S.badKey && !F("state.json")) return emptyBox("Can't read the desk", "This link doesn't match the desk. Open the latest link from Telegram.");
    if (!F("state.json")) return S.offline ? emptyBox("Desk offline", "No data yet. Retrying every 30s.") : emptyBox("Waiting for the desk", "The desk hasn't published yet. It publishes every few minutes.");
    return null;
  }

  // heartbeat age as of now: published age + time since that publish (so an offline desk ages out to "down")
  function hbAge(a) { const st = F("state.json"); if (!a || a.heartbeatAgeS == null || !st) return null; return a.heartbeatAgeS + Math.max(0, (Date.now() - new Date(st.ts)) / 1000); }
  function hbClass(a) { if (!a) return "down"; if (a.paused) return "paused"; const g = hbAge(a); return g == null || g > 120 ? "down" : ""; }

  function agentCard(name, full) {
    const st = F("state.json"), ag = F(`agents/${name}.json`), hb = st?.agents?.[name];
    const title = name[0].toUpperCase() + name.slice(1);
    const head = `<div class="hd"><div class="nm"><span class="hb ${hbClass(hb)}"></span>${title}</div><div class="sub">${hb?.paused ? "paused" : "♥ " + ago(hbAge(hb))}</div></div>`;
    if (!ag) return `<div class="card agent">${head}<div class="sub">No data published yet</div></div>`;
    let body = "";
    if (name === "scanner") {
      body = `<div class="num">${ag.pools} pools</div><div class="sub">${ag.room.length} in the waiting room</div>`;
      const feed = (ag.feed || []).slice(0, full ? 25 : 4);
      body += `<div class="feed">${feed.length ? feed.map(f => f.verdict === "pass"
        ? `<a class="f" href="#/coin/${encodeURIComponent(f.mint)}"><span class="n">${esc(f.name || short(f.mint))} · liq $${Math.round(f.liquidityUsd || 0).toLocaleString()} · → auditor</span></a>`
        : `<a class="f kill" href="#/coin/${encodeURIComponent(f.mint)}"><span class="n">${esc(f.name || short(f.mint))}</span><span class="why">${esc(f.reason || "")}</span></a>`).join("") : `<div class="f"><span class="n muted">No decisions yet tonight</span></div>`}</div>`;
    } else if (name === "auditor") {
      const run = ag.running?.[0], last = run || ag.recent?.[0];
      const strips = last ? last.layers.map(l => `<i class="strip ${l.pass === true ? "ok" : l.pass === false ? "bad" : (run ? "run" : "")}"></i>`).join("") : Array(8).fill('<i class="strip"></i>').join("");
      const line = run ? `<span class="cyan">taking apart...</span>` : last ? (last.passed ? `<span class="green">8/8 → Executor</span>` : `<span class="red">${esc(last.reason)}</span>`) : `<span class="muted">Nothing audited yet</span>`;
      body = `<div class="num">${ag.takenApart} taken apart</div><div class="strips">${strips}</div><div class="rowx" style="margin-top:8px"><div>${line}</div><div class="sub">${ag.rejected} rejected</div></div>`;
      if (last) body = `<a href="#/audit/${encodeURIComponent(last.mint)}">${body}</a>`;
      if (full) body += `<div class="feed">${(ag.recent || []).slice(0, 12).map(a => `<a class="f" href="#/audit/${encodeURIComponent(a.mint)}"><span class="n">${esc(coins().get(a.mint)?.name || short(a.mint))}</span><span class="${a.passed ? "green" : "why"}">${a.passed ? "8/8" : esc(a.reason)}</span></a>`).join("")}</div>`;
    } else if (name === "analyst") {
      const last = ag.recent?.[0];
      body = `<div class="rowx"><div><div class="num">${ag.scoring?.length ? "Scoring" : ag.scored + " scored"}</div><div class="sub">${ag.mode === "rules" ? "Analyst (rules)" : "Jev"} · min ${ag.minScore}${ag.inputTokens ? " · " + ag.inputTokens.toLocaleString() + " tokens" : ""}</div>
        ${last ? `<div class="sub">${esc(coins().get(last.mint)?.name || short(last.mint))} · ${last.passed ? '<span class="green">pass</span>' : '<span class="red">' + esc(last.failed[0]) + "</span>"}</div>` : `<div class="sub">No coin scored yet</div>`}</div>
        <canvas class="ring" data-score="${last ? last.score : ""}" data-min="${ag.minScore}" width="64" height="64"></canvas></div>`;
      body += `<a class="hint" href="#/scores" style="display:block;margin-top:10px">Scores · min ${ag.minScore} to buy · tap a row for why</a>`;
    } else if (name === "executor") {
      const last = ag.recent?.[0], st2 = F("state.json");
      const filled = last && last.status === "bought";
      body = `<div class="num">${ag.trades} trades</div><div class="sub">${last ? money(last.sizeUsd) + " · " + (last.stackPct ?? 0).toFixed(2) + "% of stack" : ag.stackPct + "% of stack per ticket · min $47.50"}</div>
        ${last ? `<div class="bar"><i data-fill="${filled || last.status === "sent" ? (filled ? 100 : 60) : 0}"></i></div><div class="sub" style="margin-top:6px">${filled ? '<span class="green">✓ Filled</span>' : last.status === "sent" ? '<span class="cyan">Executing... waiting for your tap</span>' : esc(last.status + (last.reason ? " · " + last.reason : ""))}</div>` : ""}`;
    } else if (name === "risk") {
      body = `<div class="num">${ag.guarding ? "Guarding" : "Idle"}</div><div class="sub">${ag.positions.length} open${ag.lastExitLabel ? " · last exit " + esc(ag.lastExitLabel) : ""}</div>
        <div class="pills"><span class="pill red">${esc(ag.stopPill)}</span><span class="pill green">${esc(ag.trailPill)}</span></div>`;
    }
    const pause = full ? `<div class="rowx" style="margin-top:12px"><div class="sub">${hb?.paused ? "Paused" : "Running"}</div><span class="toggle ${hb?.paused ? "" : "on"}" aria-disabled="true"></span></div><div class="hint">Change in Telegram: ${hb?.paused ? "resume" : "pause"} ${title}</div>` : "";
    return `<div class="card agent">${head}${body}${pause}</div>`;
  }

  function gmgnWalletCard(g) {
    if (!g) return "";
    const bOn = bIsLive();
    const title = g.mode === "LIVE" ? "Real wallet · Strat A (LIVE)" : "Real wallet";
    const badges = [`<span class="badge live">LIVE</span>`]
      .concat(g.halted ? [`<span class="badge">HALTED</span>`] : []).join("");
    const usd = g.usd != null ? money(g.usd) : "USD —";
    const when = g.updatedAt ? ` · updated ${tm(g.updatedAt)}` : "";
    const bg = g.budgets || {};
    const split = (bg.A && bOn && bg.B) ? `<span class="pill">A ${bg.A.sharePct}% · B ${bg.B.sharePct}%</span>`
      : (bg.A ? `<span class="pill">A ${bg.A.sharePct}% of wallet</span>` : "");
    const size = sizeLadder(g);
    return `<div class="card real"><div class="rowx"><div class="sub">${title}</div><div class="pills" style="margin:0">${badges}</div></div>
      <div class="big">${solAmt(g.sol)}</div>
      <div class="sub">${usd} · ${esc(g.walletShort || short(g.wallet))}${when} · ${g.reserveSol} SOL kept for fees</div>
      <div class="pills">${size ? `<span class="pill">${esc(size)}</span>` : ""}${split}</div></div>`;
  }
  function exitsLine(ex) {
    const on = ex && ex.attached ? " · exits on" : " · exits?";
    if (ex && ex.label) return ex.label + on;
    if (ex && (ex.phase === "grace" || (ex.graceMin && ex.graceStopPct != null && ex.normalStopPct != null)))
      return `stop -${ex.graceStopPct}% for first ${ex.graceMin ?? 5} min, then -${ex.normalStopPct}%` + on;
    return `stop -${(ex && ex.stopPct) ?? 15}% · trail ${(ex && ex.trailPct) ?? 20}%` + on;
  }
  function gmgnPosRow(p) {
    const name = p.name || p.symbol || short(p.mint);
    const ex = p.exits || {};
    const exits = exitsLine(ex);
    const inner = `<div class="ico ${(p.pct ?? 0) >= 0 ? "green" : "red"}">${esc((p.symbol || p.name || "?").slice(0, 2))}</div>
      <div class="grow"><div class="t">${esc(name)} <span class="badge ${p.mode === "LIVE" ? "live" : ""}" style="margin-left:6px">${esc(p.label || p.mode)}</span></div>
      <div class="s">${money(p.sizeUsd)} · ${exits}</div></div>
      <div class="r"><div class="${(p.pct ?? 0) >= 0 ? "green" : "red"}">${p.pnlUsd != null ? money(p.pnlUsd) : pct(p.pct)}</div><div class="s">${pct(p.pct)}</div></div>`;
    return p.mint ? `<a class="row" href="#/coin/${encodeURIComponent(p.mint)}">${inner}</a>` : `<div class="row">${inner}</div>`;
  }
  function segBar(items, label) {
    const r = route().name;
    return `<div class="seg seg${items.length}" role="tablist" aria-label="${esc(label)}">` + items.map(([h, n, t]) => {
      const on = Array.isArray(n) ? n.includes(r) : r === n;
      return `<a href="#/${h}" class="${on ? "on" : ""}" role="tab" aria-selected="${on}">${t}</a>`; }).join("") + `</div>`;
  }
  function stratATabs() { return segBar([["strata", "strata", "Overview"], ["alive", "alive", "Feed"], ["scores", "scores", "Scores"], ["scanner", "scanner", "Scanner"]], "Strategy A views"); }
  function stratBTabs() { return segBar([["stratb", "stratb", "Overview"], ["bfeed", "bfeed", "Feed"], ["bwatch", "bwatch", "Watchlist"]], "Strategy B views"); }
  function bypassBadge(r) { return r.bypass ? `<span class="badge bypass${r.tag === "OVERRIDE" ? " override" : ""}">${esc(r.tag || "BYPASS")} · score ${r.score ?? "?"}</span>` : ""; }
  function tradeRow(r) {
    const name = r.name || r.symbol || short(r.mint);
    const p = r.pct ?? 0, up = p >= 0;
    const src = r.source === "GMGN" ? "GMGN" : "FOMO";
    let sub;
    if (r.open) {
      const ex = r.exits || {};
      sub = r.source === "GMGN" ? `${money(r.sizeUsd)} · ${exitsLine(ex)}`
        : `${money(r.sizeUsd)} · stop -${r.stopPct}%${r.trailActive ? " · trailing" : ""}`;
    } else {
      const why = r.exitReason ? (r.exitReason === "trail" ? "trailed out" : r.exitReason === "stop" ? "stopped" : r.exitReason) : r.status;
      sub = `${money(r.sizeUsd)} · ${esc(why || "closed")} ${tm(r.closedAt)}`;
    }
    const right = r.pnlUsd != null ? money(r.pnlUsd) : pct(r.pct);
    const inner = `<div class="ico ${up ? "green" : "red"}">${esc((r.symbol || r.name || "?").slice(0, 2))}</div>
      <div class="grow"><div class="t">${esc(name)} <span class="src">${src}</span>${r.mode === "PAPER" || r.label ? ` <span class="badge${r.mode === "LIVE" ? " live" : ""}">${esc(r.label || "PAPER")}</span>` : ""}</div>${r.bypass ? `<div class="bpline">${bypassBadge(r)}</div>` : ""}<div class="s">${sub}</div></div>
      <div class="r"><div class="${up ? "green" : "red"}">${right}</div><div class="s">${pct(r.pct)}</div></div>`;
    return r.mint ? `<a class="row${r.bypass ? " byp" : ""}" href="#/coin/${encodeURIComponent(r.mint)}">${inner}</a>` : `<div class="row">${inner}</div>`;
  }
  function pnlCard(side, label, cls) {
    const t = side.pnlTonightUsd ?? 0, a = side.pnlAllUsd ?? 0;
    return `<div class="card ${cls}"><div class="sub">${label}</div>
      <div class="grid2" style="margin-top:8px"><div><div class="${t >= 0 ? "green" : "red"}" style="font:700 22px var(--mono)">${money(t)}</div><div class="sub">tonight · ${side.closedTonight || 0} closed</div></div>
      <div><div class="${a >= 0 ? "green" : "red"}" style="font:700 22px var(--mono)">${money(a)}</div><div class="sub">all time · ${side.wins || 0}W ${side.losses || 0}L</div></div></div></div>`;
  }
  function tonightCounts(st) {
    if (!st || !st.counts) return "";
    const c = st.counts;
    return `<h1>Desk pipeline tonight</h1><div class="grid2">
      <div class="card stat"><div class="v">${c.pools}</div><div class="k">pools seen</div></div>
      <div class="card stat"><div class="v">${c.scannerPassed}</div><div class="k">passed Scanner</div></div>
      <div class="card stat"><div class="v">${c.audited - c.auditRejected}/${c.audited}</div><div class="k">cleared Auditor</div></div>
      <div class="card stat"><div class="v">${aIsPaper() ? (F("strat_feed.json")?.pnl?.A_paper?.closedTonight ?? 0) : (F("trades.json")?.real?.closedTonight ?? 0)}</div><div class="k">${aIsPaper() ? "A PAPER trades closed" : "A LIVE trades closed"}</div></div></div>`;
  }
  function shareLine(bu, who, size) {
    if (!bu) return "";
    const b = bu.budgetUsd != null ? money(bu.budgetUsd) : (bu.budgetSol != null ? solAmt(bu.budgetSol) : "—");
    const sh = bu.shareUsd != null ? money(bu.shareUsd) : (bu.shareSol != null ? solAmt(bu.shareSol) : "—");
    return `<div class="pills"><span class="pill">${bu.sharePct}% of wallet · ${sh}</span><span class="pill green">${b} free to buy</span>`
      + `<span class="pill">${money(bu.inPositionsUsd ?? 0)} in ${who} positions</span><span class="pill">${bu.openCount ?? 0}/${bu.maxOpen ?? "?"} open</span>`
      + (size ? `<span class="pill">${esc(size)}</span>` : "") + `</div>`;
  }
  function aBadge(mode) {
    if (mode === "LIVE") return `<span class="badge" style="background:#c62828;color:#fff">A LIVE</span>`;
    if (mode === "PAPER") return `<span class="badge">A PAPER</span>`;
    return `<span class="badge">A off</span>`;
  }
  // DECISION 72: profit since the owner's reset (strat_feed.json pnl.A / pnl.B), history kept below it
  function sinceText(p) { return p && p.sinceLabel ? `since ${p.sinceLabel}` : "all time"; }
  // t603u: after a display reset the small total is "since reset", and the real all-time figure stays beside it
  const totLabel = p => p && p.since ? "Since reset" : "Total";
  function allTimeLine(p) {
    if (!p || !p.since || p.allTimeUsd == null) return "";
    return `<div class="sub" style="white-space:normal">Reset ${esc(p.sinceLabel || "")} (display only) · ${p.mode === "PAPER" ? "paper" : "real"} all-time ${money(p.allTimeUsd)} · ${p.allTimeClosed ?? 0} trades · ${p.allTimeWins ?? 0}W ${p.allTimeLosses ?? 0}L</div>`;
  }
  // DECISION 83: the big number is tonight's LIVE profit (8 AM CT night). Total since the
  // owner's pnl_since reset sits in small print beside it.
  function profitCard(label, p, mode, badge, budget, who, size, opts) {
    const t = p?.pnlTonightUsd ?? 0, tot = p?.pnlUsd ?? 0;
    const closed = p?.closedTonight ?? 0, wins = p?.winsTonight ?? 0, losses = p?.lossesTonight ?? 0;
    const wr = p?.winRateTonightPct;
    const paper = !!(opts && opts.paper) || mode === "PAPER";
    const active = String(mode || "").startsWith("LIVE") || paper;
    return `<div class="card ${paper ? "paper" : "real"}"><div class="rowx"><div class="sub">${label}${active ? "" : " · not active"}</div>${badge}</div>
      <div class="k2">Tonight</div>
      <div class="pnlrow"><div class="big ${t >= 0 ? "green" : "red"}">${money(t)}</div><div class="pnltotal">${totLabel(p)} ${money(tot)}</div></div>
      <div class="sub">${closed} closed · ${wins}W ${losses}L${wr == null ? "" : " · " + wr + "% win rate"}</div>${allTimeLine(p)}
      ${paper ? (opts && opts.pills || "") : shareLine(budget, who, size)}</div>`;
  }
  const afterSince = (since, t) => !since || (t && new Date(t) >= new Date(since));
  function earlierBlock(rows, rowFn, n) {
    if (!rows.length) return "";
    return `<details class="card list earlier"><summary>Before the reset · ${rows.length} trade${rows.length === 1 ? "" : "s"} (kept, not counted)</summary>${rows.slice(0, n || 15).map(rowFn).join("")}</details>`;
  }
  function aPaperPills(gm) {
    const p = gm && gm.paper;
    if (!p) return `<div class="sub" style="white-space:normal;margin-top:8px">These numbers are PAPER — not real money, and not the wallet.</div>`;
    return `<div class="pills"><span class="pill">Paper bankroll ${money(p.bankrollUsd)}</span>`
      + `<span class="pill green">${money(p.freeUsd)} free</span>`
      + `<span class="pill">${money(p.inPositionsUsd ?? 0)} in paper positions</span>`
      + (p.tradeUsd != null ? `<span class="pill">${esc(usdShort(p.tradeUsd) || money(p.tradeUsd))} paper size</span>` : "")
      + `</div><div class="sub" style="white-space:normal;margin-top:8px">These numbers are PAPER — not real money, and not the wallet.</div>`;
  }
  function aGmgnPaperRows(rows) {
    return (rows || []).filter(r => r.source === "GMGN" || (!r.source && r.mode === "PAPER"));
  }
  function aLiveBody(gm, tr, full) {
    if (aIsPaper()) return aPaperBody(gm, tr, full);
    const real = tr?.real, on = gm?.mode === "LIVE";
    const p = F("strat_feed.json")?.pnl?.A || (real ? { pnlUsd: real.pnlAllUsd, pnlTonightUsd: real.pnlTonightUsd, wins: real.wins, losses: real.losses, closed: (real.wins || 0) + (real.losses || 0) } : null);
    let h = profitCard("Strat A (LIVE) · real money · GMGN", p, gm?.mode, aBadge(gm?.mode), gm?.budgets?.A, "A", sizeLadder(gm));
    h += aKillLine(gm) ? `<div class="card" style="margin:0 0 12px">${aKillLine(gm)}</div>` : "";
    h += aCopyStatus(gm);                            // DECISION 93: LIVE copies + PAPER small trades
    const open = real ? real.open : (gm?.open || []).filter(q => q.mode === "LIVE");
    const small = (gm?.open || []).filter(q => q.mode === "PAPER");
    if (small.length) h += `<h1>A PAPER small trades</h1><div class="card list">${small.map(gmgnPosRow).join("")}</div>`;
    h += `<h1>A positions</h1>` + (open.length ? `<div class="card list">${open.map(real ? tradeRow : gmgnPosRow).join("")}</div>`
      : emptyBox("No A LIVE positions open", on ? "A buys on its own when a coin passes the desk. Its stop sits on GMGN." : "Strategy A isn't LIVE right now."));
    const since = p?.since || real?.since;
    const closed = real ? real.closed.filter(r => r.pnlUsd != null || r.closedAt) : [];
    const now = closed.filter(r => afterSince(since, r.closedAt)), before = closed.filter(r => !afterSince(since, r.closedAt));
    h += `<h1>A trades ${esc(sinceText(p))}</h1>` + (now.length ? `<div class="card list">${(full ? now : now.slice(0, 10)).map(tradeRow).join("")}</div>` : emptyBox("No A trades closed since the reset", "New closes count toward the profit above."));
    if (full) h += earlierBlock(before, tradeRow);
    return h;
  }
  // DECISION 92: hybrid / copy profile status line: normal (small trades) vs full copy, always PAPER.
  function aCopyStatus(gm) {
    const cp = (gm || gmgnState())?.copy;
    if (!cp || !cp.on) return "";
    const who = cp.name || short(cp.wallet || "");
    const state = cp.state === "full copy"
      ? `A mode: <b>full copy</b> · ${cp.openCopies}/${cp.maxOpen} copied positions open · copying ${esc(who)}`
      : `A mode: <b>normal</b> · ${cp.profile === "hybrid" ? `small ${money(cp.smallUsd)} ${cp.smallLive ? "LIVE" : "PAPER"} trades (max ${cp.smallMaxOpen} open) · ` : ""}watching ${esc(who)} for his next buy`;
    const extra = [cp.lastDelayS != null ? `last copy delay ${Number(cp.lastDelayS).toFixed(0)}s` : null,
      cp.lastPoll ? `checked ${tmCT(cp.lastPoll)}` : null, `copy book ${money(cp.bookUsd)}`].filter(Boolean).join(" · ");
    return `<div class="card"><div class="t">${state}</div><div class="sub" style="white-space:normal;margin-top:6px">${cp.mode === "LIVE" ? `copies LIVE · ${money(cp.flatUsd)} per buy, every ${cp.everyN === 2 ? "other" : cp.everyN + "th"} buy of his in each coin, max ${money(cp.maxPositionUsd)} per coin · small ${money(cp.smallUsd)} scanner trades ${cp.smallLive ? "LIVE, paused while a copy is open" : "PAPER"}` : "PAPER · not real money"} · ${esc(extra)}</div></div>`;
  }
  function aPaperBody(gm, tr, full) {
    const paper = tr?.paper;
    const p = F("strat_feed.json")?.pnl?.A_paper;
    const s1 = paper?.s1;                            // DECISION 118: A's PAPER track is S1 no-chase 60s
    let h = profitCard(s1 ? `Strat A · ${esc(s1.strategy)} · not real money` : "Strategy A · PAPER · not real money", p, "PAPER", aBadge("PAPER"), null, "A", null, { paper: true, pills: s1 ? "" : aPaperPills(gm) });
    if (s1) h += `<div class="card"><div class="t">Strategy: <b>${esc(s1.strategy)}</b>${s1.on ? "" : " · off"}</div><div class="sub" style="white-space:normal;margin-top:6px">Entry: ${esc(s1.entry)}<br>Exits: ${esc(s1.exits)}<br>Size: ${esc(s1.sizing)} · today ${money(s1.dayNetUsd)} · next ${s1.sizeUsd != null ? money(s1.sizeUsd) : "—"}${s1.stopped ? " · " + esc(s1.stopped) : ""}<br>May buy coins Strat A2.0 holds (paper shadow); never blocks A2.0. PAPER · not real money, not the wallet.</div></div>`;
    else h += aCopyStatus(gm);
    const open = paper ? aGmgnPaperRows(paper.open) : (gm?.open || []).filter(q => q.mode === "PAPER");
    h += `<h1>A PAPER positions</h1>` + (open.length ? `<div class="card list">${open.map(paper ? tradeRow : gmgnPosRow).join("")}</div>`
      : emptyBox("No A PAPER positions open", "A is paper trading. Buys are simulated and do not touch the wallet."));
    const since = p?.since;
    const closed = paper ? aGmgnPaperRows(paper.closed).filter(r => r.pnlUsd != null || r.closedAt) : [];
    const now = closed.filter(r => afterSince(since, r.closedAt)), before = closed.filter(r => !afterSince(since, r.closedAt));
    h += `<h1>A PAPER trades ${esc(sinceText(p))}</h1>` + (now.length ? `<div class="card list">${(full ? now : now.slice(0, 10)).map(tradeRow).join("")}</div>` : emptyBox("No A PAPER trades closed yet", "Paper closes show up here and count toward the PAPER profit above. Not real money."));
    if (full) h += earlierBlock(before, tradeRow);
    if (s1) h += a2Pipeline(s1, "A scanner steps tonight", "Every coin that passed the desk's Scanner, Auditor and Analyst, then S1's checks (liquidity, market cap, bundles, then the price 60 s later must not be above the pass price). Tap a coin for each step. Times in CT.", "No coins reached Strat A tonight");
    return h;
  }
  function stratCard(href, title, badge, p, bu, openN, paperNote) {
    const t = p?.pnlTonightUsd ?? 0, tot = p?.pnlUsd ?? 0;
    const foot = paperNote
      ? `<div class="sub" style="margin-top:6px">PAPER · not real money</div>`
      : `<div class="sub" style="margin-top:6px">${bu?.sharePct ?? "?"}% share · <b class="green">${bu?.budgetUsd != null ? money(bu.budgetUsd) : "—"}</b> free</div>`;
    return `<a class="card tap scard" href="${href}"><div class="rowx"><div class="t1">${title}</div>${badge}</div>
      <div class="pnlrow"><div class="${t >= 0 ? "green" : "red"} sv">${money(t)}</div><div class="pnltotal">${totLabel(p)} ${money(tot)}</div></div>
      <div class="sub">tonight · ${p?.closedTonight ?? 0} closed</div>${p && p.since && p.allTimeUsd != null ? `<div class="sub">${p.mode === "PAPER" ? "paper" : "real"} all-time ${money(p.allTimeUsd)}</div>` : ""}
      ${foot}
      <div class="sub">${openN ?? 0} open · ${p?.wins ?? 0}W ${p?.losses ?? 0}L ›</div></a>`;
  }
  // DECISION 105: paper strategy cards on the Wallet tab. Big number = tonight (since 8 AM CT), small = all-time paper total.
  function a2Card(a, bu) {
    if (!a) return `<a class="card tap scard paper" href="#/stra2"><div class="rowx"><div class="t1">Strat A2.0</div><span class="badge">—</span></div><div class="sub">Not published yet</div></a>`;
    const L = a.live;
    if (a.mode === "LIVE" && L) {   // DECISION 106: real money, paper history kept on the tab
      const t = L.tonight || {}, all = L.all || {}, on = a2IsLive(a);
      return `<a class="card tap scard${on ? "" : " paper"}" href="#/stra2"><div class="rowx"><div class="t1">Strat A2.0 (${on ? "LIVE" : "OFF"})</div><span class="badge${on ? " live" : ""}">${on ? "LIVE" : "OFF"}</span></div>
      <div class="pnlrow"><div class="${(t.pnlUsd || 0) >= 0 ? "green" : "red"} sv">${money(t.pnlUsd || 0)}</div><div class="pnltotal">Total ${money(all.pnlUsd || 0)}</div></div>
      <div class="sub">tonight · ${t.trades || 0} closed · real money</div>
      <div class="sub" style="margin-top:6px">${bu?.sharePct ?? L.sharePct ?? "?"}% share · <b class="green">${bu?.budgetUsd != null ? money(bu.budgetUsd) : "—"}</b> free</div>
      <div class="sub">${(L.open || []).length} open · ${all.wins || 0}W ${all.losses || 0}L ›</div></a>`;
    }
    const t = a.tonight || {}, all = a.all || {};
    return `<a class="card tap scard paper" href="#/stra2"><div class="rowx"><div class="t1">Strat A2.0 (PAPER)</div><span class="badge">${esc(a.mode || "PAPER")}</span></div>
      <div class="pnlrow"><div class="${(t.pnlUsd || 0) >= 0 ? "green" : "red"} sv">${money(t.pnlUsd || 0)}</div><div class="pnltotal">Total ${money(all.pnlUsd || 0)}</div></div>
      <div class="sub">tonight · ${t.trades || 0} closed</div>
      <div class="sub" style="margin-top:6px">PAPER · not real money</div>
      <div class="sub">${(a.open || []).length} open · ${all.wins || 0}W ${all.losses || 0}L ›</div></a>`;
  }
  function b2Card(b) {
    return `<a class="card tap scard paper" href="#/stratb2"><div class="rowx"><div class="t1">B2.0 (PAPER)</div><span class="badge">${esc(b.mode || "PAPER")}</span></div>
      <div class="pnlrow"><div class="${(b.pnlAllUsd || 0) >= 0 ? "green" : "red"} sv">${money(b.pnlAllUsd || 0)}</div><div class="pnltotal">all time</div></div>
      <div class="sub">${b.closedAll || 0} closed · ${(b.open || []).length} open · 4H swing</div>
      <div class="sub" style="margin-top:6px">PAPER · not real money ›</div></a>`;
  }
  function aKillLine(gm) {
    const k = gm && gm.lossKill;
    if (!k || !k.limitUsd) return "";
    if (k.tripped) return `<div class="sub red" style="margin-top:6px">Stopped for the day: hit ${money(k.tripped.net)} of the −$${k.limitUsd} daily loss limit · open trades keep their stops · A resumes LIVE at 8 AM CT${gm.a2Mode === "LIVE" ? " · A2.0 has the whole wallet until then" : ""}</div>`;
    if (gm.mode !== "LIVE") return `<div class="sub" style="margin-top:6px">Real-money loss limit −$${k.limitUsd} (arms when A goes LIVE)</div>`;
    return `<div class="sub" style="margin-top:6px">Daily loss limit: A stops for the day at −$${k.limitUsd} · today ${k.netUsd != null ? money(k.netUsd) : "$0.00"} · resets 8 AM CT</div>`;
  }
  function wallet() {
    const g = gate(); if (g) return g;
    const gm = F("state.json")?.gmgn || gmgnState(), sf = F("strat_feed.json"), b = F("strat_b.json");
    let h = pushBanner() + `<h1>Main wallet</h1>`;
    if (!gm) return h + emptyBox("Wallet hasn't published yet", "It shows up after the desk's next publish.");
    const bg = gm.budgets || {};
    const usd = gm.usd != null ? money(gm.usd) : "USD —";
    const bOn = bIsLive(b);
    const size = sizeLadder(gm);
    const a2L0 = F("strat_a2.json")?.live;
    const aPaperA2 = gm.mode !== "LIVE" && a2IsLive(F("strat_a2.json"), gm);       // DECISION 111: A on PAPER, A2.0 has the wallet
    const walletTitle = gm.mode === "LIVE" ? "Strat A (LIVE)" : (!HIDE_V2 && aPaperA2) ? "Strat A2.0 (LIVE) · Strat A is PAPER" : "Main wallet";
    h += `<div class="card real"><div class="rowx"><div class="sub">${walletTitle}</div><div class="pills" style="margin:0"><span class="badge live">LIVE</span>${gm.halted ? `<span class="badge">HALTED</span>` : ""}</div></div>
      <div class="big">${solAmt(gm.sol)}</div>
      <div class="sub">${usd}${gm.solUsd ? " · 1 SOL = " + money(gm.solUsd) : ""} · ${esc(gm.walletShort || short(gm.wallet))}${gm.updatedAt ? " · updated " + tm(gm.updatedAt) : ""}</div>
      <div class="pills"><span class="pill">${gm.reserveSol} SOL kept for fees</span>${(!HIDE_V2 && aPaperA2) ? (a2L0 ? `<span class="pill">A2.0 ${esc(a2TierText(a2L0))}</span>` : "") : size ? `<span class="pill">${esc(size)}</span>` : ""}</div></div>`;
    if (!HIDE_V2 && aPaperA2 && bg.A2) {                       // DECISION 111: one LIVE strategy, the whole wallet
      const x = bg.A2;
      h += `<h1>Strat A2.0 · ${x.sharePct}% of wallet</h1><div class="card">
        <div class="sv">${x.shareUsd != null ? money(x.shareUsd) : solAmt(x.shareSol)}</div>
        <div class="sub green">${x.budgetUsd != null ? money(x.budgetUsd) : "—"} free to buy</div>
        <div class="sub">${money(x.inPositionsUsd ?? 0)} in positions · ${x.openCount ?? 0}/${x.maxOpen ?? 4} open</div>
        <div class="sub" style="white-space:normal">${esc(a2TierText(a2L0))} (each buy must fit the free SOL after fees and the ${gm.reserveSol} SOL reserve)</div>
        <div class="sub" style="margin-top:6px;white-space:normal">${esc(a2KillText(a2L0))}. Strat A is on PAPER: it trades a paper bankroll and never spends this wallet.</div></div>`;
    } else if (!HIDE_V2 && bg.A && bg.A2 && a2IsLive(F("strat_a2.json"), gm)) {   // DECISION 106: A / A2.0 live split
      const sp = gm.split || {};
      const bar = `<div class="splitbar"><i style="width:${Math.max(0, Math.min(100, bg.A.sharePct))}%"></i></div>`;
      const col = (lab, x, tk, extra) => `<div><div class="sub">${lab}</div><div class="sv">${x.shareUsd != null ? money(x.shareUsd) : solAmt(x.shareSol)}</div><div class="sub green">${x.budgetUsd != null ? money(x.budgetUsd) : "—"} free</div><div class="sub">${money(x.inPositionsUsd ?? 0)} in positions · ${x.openCount ?? 0} open</div><div class="sub">max ticket ${tk != null ? money(tk) : "—"}</div>${extra || ""}</div>`;
      h += `<h1>Split · Strat A ${bg.A.sharePct}% · Strat A2.0 ${bg.A2.sharePct}%</h1><div class="card">${bar}
        <div class="grid2 split2">${col("Strat A" + (sp.aStopped ? " · stopped for the day" : ""), bg.A, sp.aMaxTicketUsd, aKillLine(gm))}${col("Strat A2.0", bg.A2, sp.a2MaxTicketUsd, `<div class="sub" style="margin-top:6px">${esc(a2KillText(F("strat_a2.json")?.live))}</div>`)}</div>
        <div class="sub" style="margin-top:6px;white-space:normal">${esc(sp.note || "")}. When A hits its daily loss limit, A2.0 gets the whole wallet until the 8 AM CT reset, then it goes back to 50/50. One coin is only ever held by one of them.</div></div>`;
    } else if (bg.A && bOn && bg.B && (bg.B.sharePct || 0) > 0) {
      const bar = `<div class="splitbar"><i style="width:${Math.max(0, Math.min(100, bg.A.sharePct))}%"></i></div>`;
      h += `<h1>Split · A ${bg.A.sharePct}% · B ${bg.B.sharePct}%</h1><div class="card">${bar}
        <div class="grid2 split2"><div><div class="sub">A's share</div><div class="sv">${bg.A.shareUsd != null ? money(bg.A.shareUsd) : solAmt(bg.A.shareSol)}</div><div class="sub green">${bg.A.budgetUsd != null ? money(bg.A.budgetUsd) : "—"} free</div><div class="sub">${money(bg.A.inPositionsUsd ?? 0)} in positions</div></div>
        <div><div class="sub">B's share</div><div class="sv">${bg.B.shareUsd != null ? money(bg.B.shareUsd) : solAmt(bg.B.shareSol)}</div><div class="sub green">${bg.B.budgetUsd != null ? money(bg.B.budgetUsd) : "—"} free</div><div class="sub">${money(bg.B.inPositionsUsd ?? 0)} in positions</div></div></div></div>`;
    } else if (bg.A) {
      h += `<h1>A ${bg.A.sharePct}% of wallet</h1><div class="card">
        <div class="sv">${bg.A.shareUsd != null ? money(bg.A.shareUsd) : solAmt(bg.A.shareSol)}</div>
        <div class="sub green">${bg.A.budgetUsd != null ? money(bg.A.budgetUsd) : "—"} free to buy</div>
        <div class="sub">${money(bg.A.inPositionsUsd ?? 0)} in positions${aIsPaper() ? " · A is on PAPER, so it is not buying with this wallet" : ""}</div>${aKillLine(gm)}</div>`;
    }
    const aPnl = aIsPaper() ? (sf?.pnl?.A_paper || sf?.pnl?.A) : sf?.pnl?.A;
    const aOpen = aIsPaper() ? aGmgnPaperRows(F("trades.json")?.paper?.open).length : bg.A?.openCount;
    const a2 = F("strat_a2.json"), b2 = F("strat_b2.json");
    // DECISION 176: only show strategy cards that are actually running; live open bags from hidden ones still list below (frozen bags are not listed as open).
    const ypc = F("ypc.json") || {};
    const scards = [];
    if (bookLive(F("strat_hd.json"))) scards.push(fCard(F("strat_hd.json"), "Hot Dip", "#/strhd"));
    if (bookLive(F("strat_f.json"))) scards.push(fCard(F("strat_f.json")));
    if (bookLive(F("strat_qf.json"))) { scards.push(fCard(F("strat_qf.json"), "Quick Flip", "#/strqf")); scards.push(qfBudgetCard(F("strat_qf.json"))); }
    if (bookLive(ypc.liveBook)) { scards.push(fCard(ypc.liveBook, "Young Coin", "#/paper")); scards.push(ypcCard(ypc)); }
    if (bookLive(ypc.ycaBook)) scards.push(fCard(ypc.ycaBook, "YC Aggressive", "#/yca"));
    if (bookLive(ypc.cpyBook)) scards.push(fCard(ypc.cpyBook, cpyTitle(ypc.cpyBook), "#/cpy"));
    if (ypc.momBook) ["A", "B"].forEach(v => { const b = (ypc.momBook.books || {})[v]; if (b) scards.push(momCard(ypc.momBook, b)); });   // DECISION 198
    if (!HIDE_V2 && a2) scards.push(a2Card(a2, bg.A2));
    if (!HIDE_V2 && b2 && b2Shown()) scards.push(b2Card(b2));
    if (scards.length) {
      h += `<h1>Strategies</h1>`;
      for (let i = 0; i < scards.length; i += 2) h += `<div class="grid2"${i ? ' style="margin-top:8px"' : ""}>${scards[i]}${scards[i + 1] || ""}</div>`;
    }
    const bags = [];
    // Owner t984u: Open positions is live trades only. Frozen bags (sell_frozen, in book.frozen) are not listed or counted as open.
    const take = (book, label, href) => {
      ((book && book.open) || []).forEach(o => bags.push({ o, label, href }));
    };
    take(F("strat_hd.json"), "Hot Dip", "#/strhd");
    take(F("strat_f.json"), "Wide Dip", "#/strf");
    take(F("strat_qf.json"), "Quick Flip", "#/strqf");
    take(ypc.liveBook, "Young Coin", "#/paper");
    take(ypc.ycaBook, "YC Aggressive", "#/yca");
    take(ypc.cpyBook, cpyTitle(ypc.cpyBook), "#/cpy");
    ["A", "B"].forEach(v => take(((ypc.momBook || {}).books || {})[v], "Momentum " + v, "#/mom"));   // DECISION 198: live only (C / D paper are on the Momentum tab)
    if (bags.length) {
      const row = b => {
        const o = b.o, pnl = o.pnlUsd ?? o.openPct;
        return `<a class="row" href="#/coin/${encodeURIComponent(o.mint || "")}"><div class="grow"><div class="t">${esc(o.name || o.symbol || short(o.mint))} · ${money(o.sizeUsd)} <span class="badge live">${esc(b.label)}</span></div>
          <div class="s">opened ${tmCT(o.openedAt)} · held ${o.holdMin ?? "—"}m</div></div>
          <div class="r"><div class="${(pnl || 0) >= 0 ? "green" : "red"}">${o.pnlUsd != null ? money(o.pnlUsd) : pct(o.openPct)}</div><div class="s">${o.pct != null ? pct(o.pct) : (o.status || "")}</div></div></a>`;
      };
      h += `<h1>Open positions</h1><div class="card list">${bags.map(row).join("")}</div>`;
    }
    const names = [];
    if (bookLive(F("strat_hd.json"))) names.push("Hot Dip");
    if (bookLive(F("strat_f.json"))) names.push("Wide Dip");
    if (bookLive(F("strat_qf.json"))) names.push("Quick Flip");
    if (bookLive(ypc.liveBook)) names.push("Young Coin");
    if (bookLive(ypc.ycaBook)) names.push("YC Aggressive");
    if (bookLive(ypc.cpyBook)) names.push(cpyTitle(ypc.cpyBook));
    if (bookLive(ypc.momBook)) names.push("Momentum A / B");   // DECISION 198
    const and = names.length > 1 ? names.slice(0, -1).join(", ") + " and " + names[names.length - 1] : (names[0] || "No live strategy");
    const shownHint = names.length
      ? and + " trade real money from this shared wallet, never holding the same coin twice."
      : "No live strategy is buying right now. Open trades stay listed here and keep their exits.";
    const ypcHint = bookLive(ypc.liveBook) ? " Young Coin trades real money at $10 a ticket; its tp12 / tp20 paper books are a comparison only and do not change this wallet." : "";
    return h + `<div class="hint">${shownHint}${ypcHint} This app is read-only.</div>`;
  }
  function stratA() {
    const g = gate(); if (g) return g;
    const st = F("state.json"), gm = st.gmgn || gmgnState(), tr = F("trades.json");
    return pushBanner() + stratATabs() + aLiveBody(gm, tr, true);
  }
  // per-strategy event feed (strat_feed.json A / B)
  function evRow(e) {
    const ic = { buy: "↗", sell: "↘", stop: "■", skip: "✕", fail: "!", approval: "?" }[e.kind] || "•";
    const right = e.pnlUsd != null ? `<div class="${e.pnlUsd >= 0 ? "green" : "red"}">${money(e.pnlUsd)}</div><div class="s">${pct(e.pct)}</div>`
      : e.sizeUsd != null ? `<div>${money(e.sizeUsd)}</div>` : "";
    const inner = `<div class="ico ${e.tone === "amber" ? "" : e.tone}">${ic}</div><div class="grow"><div class="t">${esc(e.title)}${e.mode === "PAPER" || e.label ? ` <span class="badge${e.mode === "LIVE" ? " live" : ""}">${esc(e.label || "PAPER")}</span>` : ""}</div><div class="s wrap">${esc(e.sub || "")} · ${tmCT(e.t)}</div></div><div class="r">${right}</div>`;
    return e.mint ? `<a class="row" href="#/coin/${encodeURIComponent(e.mint)}">${inner}</a>` : `<div class="row">${inner}</div>`;
  }
  function evFeed(who, items, empty) {
    return `<h1>${who} buys, exits and skips</h1>` + ((items || []).length ? `<div class="card list">${items.slice(0, 40).map(evRow).join("")}</div>`
      : emptyBox(`No ${who} activity in the last 24 hours`, empty));
  }
  function aFeed() {
    const paper = aIsPaper();
    return evFeed(paper ? "A's PAPER" : "A's", F("strat_feed.json")?.[paper ? "A_paper" : "A"],
      paper ? "A's paper buys, sells, stops and skips show up here. Not real money." : "A's real buys, sells, stops, skips and approvals show up here.");
  }
  // ---------- Strategy B (read-only; DECISION 54, B LIVE real money since DECISION 66)
  function bBadge(mode) {
    const on = String(mode || "").startsWith("LIVE");
    const lab = (mode && mode !== "LIVE" && on) ? mode : "B LIVE";
    return on ? `<span class="badge" style="background:#c62828;color:#fff">${lab}</span>` : `<span class="badge">B off</span>`;
  }
  function stratBRow(r) {
    const name = r.name || r.symbol || short(r.mint);
    const p = r.pct ?? 0, up = p >= 0;
    const sub = r.status === "open"
      ? `${money(r.sizeUsd)} in ${tm(r.openedAt)} · stop ${price(r.stopLine)}${r.mode === "LIVE" ? (r.stopOnGmgn ? " (on GMGN)" : " (desk)") : ""} · ${r.trailArmed ? "trail armed " + price(r.trailLine) : r.feeCheckAt ? "fee check " + tm(r.feeCheckAt) + " · close " + tm(r.timeStopAt) : "2x " + price(r.tpLine)}`
      : r.status === "closed" ? `${money(r.sizeUsd)} · ${esc(r.exitReason || "closed")} ${tm(r.closedAt)}`
      : `${money(r.sizeUsd)} · ${esc(r.status)} ${tm(r.openedAt)}${r.note ? " · " + esc(r.note) : ""}`;
    return `<a class="row" href="${esc(r.link)}" target="_blank" rel="noopener"><div class="ico ${up ? "green" : "red"}">${esc((r.symbol || r.name || "?").slice(0, 2))}</div>
      <div class="grow"><div class="t">${esc(name)} <span style="margin-left:6px">${r.mode === "PAPER" ? `<span class="badge">B PAPER</span>` : bBadge(r.mode)}</span></div><div class="s">${sub}</div>${r.why ? `<div class="s" style="white-space:normal">${esc(r.why)}</div>` : ""}</div>
      <div class="r"><div class="${up ? "green" : "red"}">${money(r.pnlUsd)}</div><div class="s">${pct(r.pct)}</div></div></a>`;
  }

  function bCheck(c) {
    const st = c.pass === true ? `<span class="pf ok">PASS</span>` : c.pass === false ? `<span class="pf bad">FAIL</span>` : `<span class="pf">—</span>`;
    return `<div class="scheck"><span class="k">${esc(c.label)}</span><span class="v">${esc(c.value)}</span><span class="b">${esc(c.bar)}</span>${st}</div>`;
  }
  function bMini(cks) {
    return `<div class="schecks mini">${(cks || []).map(c => `<span class="${c.pass === true ? "ok" : c.pass === false ? "bad" : ""}">${esc(c.label)} ${esc(c.value)}</span>`).join("")}</div>`;
  }
  function bPill(st) {
    const cls = st === "bought" ? "green" : st === "skipped" ? "red" : st === "watching" ? "amber" : "";
    return `<span class="pill ${cls}">${esc(st)}</span>`;
  }
  function bEvalRow(it) {
    const label = it.name || it.symbol || short(it.mint);
    const fails = (it.checks || []).filter(c => c.pass === false).map(c => c.label).join(", ");
    return `<div class="score-row scan-row">
      <div class="rowx"><div class="grow"><div class="t">${esc(label)}</div>
        <div class="s">${tmCT(it.t)}${it.symbol && it.name && it.symbol !== it.name ? " · " + esc(it.symbol) : ""}${it.price ? " · " + price(it.price) : ""}</div>
        <div class="s ${it.status === "skipped" ? "red" : ""}" style="white-space:normal">${esc(it.reason || "")}</div></div>
        <div class="pillcol">${bPill(it.status)}</div></div>
      ${bMini(it.checks)}
      <div class="detail"><div class="schecks">${(it.checks || []).map(bCheck).join("")}</div>
        ${fails ? `<div class="sub" style="margin-top:6px">Failed: ${esc(fails)}</div>` : ""}
        <div class="sub" style="margin-top:6px">${esc(it.mint)}</div>
        <a class="btn fomo" href="${esc(it.link)}" target="_blank" rel="noopener">Open on FOMO</a></div></div>`;
  }
  function bWatchRow(w) {
    const label = w.name || w.symbol || short(w.mint);
    return `<div class="score-row scan-row">
      <div class="rowx"><div class="grow"><div class="t">${esc(label)}</div>
        <div class="s">${w.minLeft}m left · ${w.ageMin ?? "?"}m since graduation${w.price ? " · " + price(w.price) : ""}</div>
        <div class="s" style="white-space:normal">${(w.away || []).length ? "Needs: " + esc(w.away.join(" · ")) : "In the buy zone"}</div></div>
        <div class="pillcol"><span class="pill amber">${w.passCount}/${w.checkCount}</span></div></div>
      ${bMini(w.checks)}
      <div class="detail"><div class="schecks">${(w.checks || []).map(bCheck).join("")}</div>
        <div class="sub" style="margin-top:6px">High ${price(w.high)} · low since high ${price(w.low)} · watching until ${tmCT(w.expiresAt)}</div>
        <a class="btn fomo" href="${esc(w.link)}" target="_blank" rel="noopener">Open on FOMO</a></div></div>`;
  }
  function stratBLive() {
    const g = gate(); if (g) return g;
    const L = F("strat_b_live.json");
    if (route().name === "bfeed") return stratBTabs() + evFeed("B's", F("strat_feed.json")?.B, "B's real buys, sells, stops and skips show up here.");
    let h = stratBTabs();
    if (!L) return h + emptyBox("Strategy B live view hasn't published yet", "It shows up after the desk's next publish.");
    const n = L.counts || {};
    h += `<h1>B watchlist</h1><div class="pills" style="margin:0 0 12px"><span class="pill amber">${n.watching ?? 0} watching</span><span class="pill green">${n.boughtTonight ?? 0} bought</span><span class="pill red">${n.skippedTonight ?? 0} skipped</span><span class="pill">${n.expiredTonight ?? 0} expired</span><span class="pill">${n.evaluationsTonight ?? 0} evaluations</span></div>`;
    h += ((L.watchlist || []).length ? `<div class="card list">${L.watchlist.map(bWatchRow).join("")}</div>`
      : emptyBox("Nothing on the watchlist", "Coins the auditor passes and B's holder checks clear show up here for up to 3 hours."));
    h += `<h1>B evaluations tonight</h1>` + ((L.items || []).length ? `<div class="card list">${L.items.map(bEvalRow).join("")}</div>`
      : emptyBox("No Strategy B evaluations tonight yet", "B looks at every coin the auditor passes."));
    return h + `<div class="sub" style="margin-top:6px">Newest first. A row is added when a coin's verdict changes. Tap a row for every check. ${L.mode === "LIVE" ? "Strategy B is LIVE: its buys are real GMGN orders from your wallet." : "Strategy B isn't LIVE right now and places no real orders."} This app is read-only.</div>`;
  }
  function stratB() {
    const g = gate(); if (g) return g;
    const b = F("strat_b.json");
    let h = pushBanner() + stratBTabs();
    if (!b) return h + emptyBox("Strategy B hasn't published yet", "It shows up after the desk's next publish.");
    return h + bBreakoutBody(b) + bResearchBody(b) + bLiveBody(b);
  }
  // DECISION 105: Strat A2.0, the tuned version of Strategy A in B's old slot. PAPER only, never real money.
  // DECISION 107: A2.0's scanner steps per coin tonight (desk Scanner → Auditor → Analyst, then A2.0's own filters, then the result)
  function a2Pipeline(a, title, blurb, none) {
    const rows = a.pipeline || [];
    const mark = ok => ok === true ? `<span class="pf ok">PASS</span>` : ok === false ? `<span class="pf bad">FAIL</span>` : `<span class="pf">—</span>`;
    const one = p => `<details class="row" style="display:block"><summary style="display:flex;justify-content:space-between;align-items:center;cursor:pointer;gap:8px">
        <span class="grow"><span class="t">${esc(p.name || p.symbol || short(p.mint))}</span><span class="s" style="display:block">${tmCT(p.at)} · ${p.result === "bought" ? `bought · ${esc(p.mode)}` : "skipped: " + esc(p.reason || "")}</span></span>
        <span class="pill ${p.result === "bought" ? "green" : p.result === "waiting" ? "" : "red"}">${p.result === "bought" ? "BOUGHT" : p.result === "waiting" ? "WAITING" : "SKIPPED"}</span></summary>
        <div style="margin-top:6px">${(p.steps || []).map(x => `<div class="rowx" style="padding:3px 0"><div class="grow sub">${esc(x.k)}${x.v ? " · " + esc(x.v) : ""}${x.at ? " · " + tmCT(x.at) : ""}</div>${mark(x.ok)}</div>`).join("")}
        <a class="sub" href="#/coin/${encodeURIComponent(p.mint)}">Open coin ›</a></div></details>`;
    return `<h1>${title || "A2.0 scanner steps tonight"}</h1>` + (rows.length
      ? `<div class="card"><div class="sub" style="white-space:normal">${blurb || "Every coin that passed the desk's Scanner, Auditor and Analyst, then A2.0's own checks (m5 drop, liquidity, market cap, already traded or held). Tap a coin for each step. Times in CT."}</div></div><div class="card list">${rows.map(one).join("")}</div>`
      : emptyBox(none || "No coins reached A2.0 tonight", "Coins show here once they pass the desk's Scanner, Auditor and Analyst."));
  }
  function stratA2() {
    const g = gate(); if (g) return g;
    const a = F("strat_a2.json");
    let h = pushBanner();
    if (!a) return h + emptyBox("Strat A2.0 hasn't published yet", "It shows up after the desk's next publish.");
    const t = a.tonight || {}, all = a.all || {};
    const L = a.live, isLive = a2IsLive(a);
    if (L && (a.mode === "LIVE" || (L.open || []).length || (L.all || {}).trades)) {   // DECISION 106: real money, kept apart from paper history
      const lt = L.tonight || {}, la = L.all || {};
      const lrow = o => `<a class="row" href="#/coin/${encodeURIComponent(o.mint)}"><div class="grow"><div class="t">${esc(o.name || o.symbol || "")} · ${esc(money(o.sizeUsd))} <span class="badge live">LIVE</span></div><div class="s">${o.closedAt ? esc(o.exit || "") + " · held " + o.holdMin + " min · " + tmCT(o.closedAt) : esc(o.status) + " " + o.holdMin + " min · " + tmCT(o.openedAt)}</div>${o.gmgnStop ? `<div class="s${/failed/.test(o.gmgnStop) ? " red" : ""}">${esc(o.gmgnStop)}</div>` : ""}${o.partialTp ? `<div class="s${/failed/.test(o.partialTp) ? " red" : ""}">${esc(o.partialTp)}</div>` : ""}${o.smartStop ? `<div class="s">${esc(o.smartStop)}</div>` : ""}</div><div class="r">${o.closedAt ? `<div class="${(o.pnlUsd || 0) >= 0 ? "green" : "red"}">${money(o.pnlUsd)}</div><div class="s">${pct(o.pct)}</div>` : `<div class="${(o.openPnlUsd || 0) >= 0 ? "green" : "red"}">${o.openPnlUsd != null ? money(o.openPnlUsd) : "—"}</div><div class="s">open (est.)</div>`}</div></a>`;
      h += `<div class="card real"><div class="rowx"><div class="sub">Strat A2.0 (${isLive ? "LIVE" : "OFF"}) · real money</div><span class="badge ${isLive ? "live" : ""}">${isLive ? "LIVE" : "OFF"}</span></div>
        <div class="k2">Tonight (since 8 AM CT)</div>
        <div class="pnlrow"><div class="big ${(lt.pnlUsd || 0) >= 0 ? "green" : "red"}">${money(lt.pnlUsd || 0)}</div><div class="pnltotal">Total ${money(la.pnlUsd || 0)}</div></div>
        <div class="sub">${lt.trades || 0} closed · ${lt.wins || 0}W ${lt.losses || 0}L${lt.winRatePct == null ? "" : " · " + lt.winRatePct + "% win rate"}</div>
        <div class="sub">All time real: ${la.trades || 0} trades · ${la.winRatePct == null ? "—" : la.winRatePct + "% wins"}${(L.open || []).length ? " · open " + money(L.openPnlUsd || 0) + " (est.)" : ""}</div>
        <div class="sub" style="white-space:normal;margin-top:8px">${L.sharePct != null ? L.sharePct + "% of the wallet" : ""} · ${esc(a2TierText(L))} · GMGN server stop −${esc(String((a.exits || "").match(/-(\d+)% floor/)?.[1] || "40"))}% as a backstop · ${esc(L.note || "")}</div></div>`;
      if (L.lossKill && L.lossKill.limitUsd > 0) h += `<div class="card${L.lossKill.tripped ? "" : " real"}" style="margin:0 0 12px"><div class="sub ${L.lossKill.tripped ? "red" : ""}" style="white-space:normal">${esc(a2KillText(L))}</div><div class="sub ${L.stepDown?.active ? "red" : ""}" style="white-space:normal">${esc(a2TierText(L))}</div>${L.smartStop ? `<div class="sub" style="white-space:normal">${esc(a2SmartStopText(L))}</div>` : ""}</div>`;   // DECISION 113 / 116 / 121
      else if (L.smartStop) h += `<div class="card real" style="margin:0 0 12px"><div class="sub" style="white-space:normal">${esc(a2SmartStopText(L))}</div></div>`;
      h += `<h1>A2.0 LIVE positions</h1>` + ((L.open || []).length ? `<div class="card list">${L.open.map(lrow).join("")}</div>` : emptyBox("No LIVE position open", "A2.0 buys real coins A's scanner passes that also clear its m5 and liquidity checks."));
      h += `<h1>A2.0 LIVE trades</h1>` + ((L.closed || []).length ? `<div class="card list">${L.closed.map(lrow).join("")}</div>` : emptyBox("No LIVE trades closed yet", "Closed P&L comes from the chain, fees included."));
    }
    h += a2Pipeline(a);
    if (L && (isLive || (L.open || []).length || (L.all || {}).trades)) h += `<h1>A2.0 paper history</h1>`;
    h += `<div class="card paper"><div class="rowx"><div class="sub">Strat A2.0 (PAPER) · tuned quick trades</div><span class="badge">PAPER</span></div>
      <div class="k2">Tonight (since 8 AM CT)</div>
      <div class="pnlrow"><div class="big ${(t.pnlUsd || 0) >= 0 ? "green" : "red"}">${money(t.pnlUsd || 0)}</div><div class="pnltotal">Total ${money(all.pnlUsd || 0)}</div></div>
      <div class="sub">${t.trades || 0} closed · ${t.wins || 0}W ${t.losses || 0}L${t.winRatePct == null ? "" : " · " + t.winRatePct + "% win rate"}${t.avgHoldMin == null ? "" : " · avg hold " + t.avgHoldMin + " min"}</div>
      <div class="sub">All time: ${all.trades || 0} trades · ${all.winRatePct == null ? "—" : all.winRatePct + "% wins"} · max drawdown ${money(all.maxDrawdownUsd || 0)}${(a.open || []).length ? " · open " + money(a.openPnlUsd || 0) : ""}</div>
      <div class="sub" style="white-space:normal;margin-top:8px">PAPER — not real money, and not the wallet. ${money(a.tradeUsd)} per paper trade, up to ${a.maxOpen} open.</div></div>`;
    h += `<div class="card" style="white-space:normal;margin:0 0 12px"><div class="t1">How A2.0 trades</div>
      <div class="sub">Buys: ${esc(a.entry)}.</div><div class="sub">Sells: ${esc(a.exits)}.</div><div class="sub">Paper costs: ${esc(a.costs)}.</div>${isLive ? `<div class="sub">LIVE: real GMGN orders from A2.0's share of the wallet; the desk sells on these rules, with a GMGN server-side stop as backstop. ${esc(a2KillText(a.live))}.</div>` : ""}</div>`;
    const pos = o => `<a class="row" href="#/coin/${encodeURIComponent(o.mint)}"><div class="grow"><div class="t">${esc(o.name || o.symbol || "")} · ${esc(money(o.sizeUsd))} <span class="badge">PAPER</span></div><div class="s">${o.closedAt ? esc(o.exit || "") + " · held " + o.holdMin + " min · " + tmCT(o.closedAt) : "open " + o.holdMin + " min · m5 " + (o.m5 != null ? (o.m5 >= 0 ? "+" : "") + Number(o.m5).toFixed(1) + "%" : "—") + " · " + tmCT(o.openedAt)}</div></div><div class="r">${o.closedAt ? `<div class="${(o.pnlUsd || 0) >= 0 ? "green" : "red"}">${money(o.pnlUsd)}</div><div class="s">${pct(o.pct)}</div>` : `<div class="${(o.openPnlUsd || 0) >= 0 ? "green" : "red"}">${o.openPnlUsd != null ? money(o.openPnlUsd) : "—"}</div><div class="s">open</div>`}</div></a>`;
    h += `<h1>A2.0 paper positions</h1>` + ((a.open || []).length ? `<div class="card list">${a.open.map(pos).join("")}</div>` : emptyBox("No paper position open", "A2.0 buys coins A's scanner passes that also clear its m5 and liquidity checks."));
    h += `<h1>A2.0 paper trades</h1>` + ((a.closed || []).length ? `<div class="card list">${a.closed.map(pos).join("")}</div>` : emptyBox("No paper trades closed yet", "Judge after many trades, with fees."));
    if ((a.skipped || []).length) h += `<details class="card list earlier"><summary>Recently skipped · ${a.skipped.length}</summary>${a.skipped.map(x => `<div class="row" style="cursor:default"><div class="grow"><div class="t">${esc(x.name || "")}</div><div class="s">${esc(x.why || "")} · ${tmCT(x.at)}</div></div></div>`).join("")}</details>`;
    if (a.backtest) { const x = a.backtest; h += `<div class="sub" style="margin:8px 4px;white-space:normal">Backtest on A's real signals (${esc(x.from || "")} to ${esc(x.to || "")}, ${esc(money(x.tradeUsd || 50))} trades, realistic GMGN costs). Held-out data: before ${x.before?.oos?.trades} trades, ${money(x.before?.oos?.net)} → A2.0 ${x.after?.oos?.trades} trades, ${x.after?.oos?.win}% wins, ${money(x.after?.oos?.net)}, max drawdown ${money(x.after?.oos?.maxdd)}. Past results, paper only.</div>`; }
    return h + `<div class="sub" style="margin:8px 4px">This app is read-only.</div>`;
  }
  // DECISION 100: Strat B2.0, the 4H swing strategy on BTC / ETH / SOL. PAPER only, never real money.
  // DECISION 125 (owner t663u): Wide Dip, surge breakout, LIVE real money via GMGN
  function stClsF(s) {
    return s === "bought" || (s && s.startsWith("signal")) ? "green"
      : s && (s.startsWith("waiting for b") || s === "waiting for first cross" || s === "watching") ? "amber" : "";
  }
  // Buy-checklist chart (owner t671u): reusable for Wide Dip and Hot Dip. Thresholds come from the live settings in the feed.
  function dipBar(c) {
    if (c.fill == null || c.fill === "") return "";
    const marks = c.marks || (c.mark != null ? [c.mark] : []);
    return `<div class="bar thresh fbar"><i data-fill="${Math.max(0, Math.min(100, Number(c.fill) || 0))}"></i>${marks.map(m => `<span class="mark" style="left:${Math.max(0, Math.min(100, Number(m) || 0))}%"></span>`).join("")}</div>`;
  }
  function dipCheck(c) {
    const ok = c.pass, pf = ok === true ? "ok" : ok === false ? "bad" : "";
    const word = ok === true ? "PASS" : ok === false ? "FAIL" : "—";
    const note = c.note ? `<div class="s" style="white-space:normal">${esc(c.note)}</div>` : "";
    return `<div class="fcheck${ok === false ? " fail" : ok === true ? " ok" : ""}">
      <div class="scheck"><span class="k">${esc(c.label)}</span><span class="v">${esc(c.value || "—")}</span><span class="b">need ${esc(c.needText || "")}</span><span class="pf ${pf}">${word}</span></div>
      ${dipBar(c)}${note}</div>`;
  }
  function dipDeskChecks(f) {
    const desk = (f && f.desk) || {};
    const rules = (f && f.rules) || {};
    const fromFeed = ((f.feed || []).find(x => (x.checks || []).some(c => c.id === "slots" || c.id === "kill")) || {}).checks || [];
    if ((f.deskChecks || []).length) {
      const rows = f.deskChecks;
      const bad = rows.some(c => c.pass === false);
      return `<div class="card" style="white-space:normal;margin:0 0 12px"><div class="t1">Can it buy right now?</div>
      <div class="sub">These desk limits apply to every coin. The other numbers are on each coin below — tap one to see its chart.</div>
      <div class="fchecks">${rows.map(dipCheck).join("")}</div>
      <div class="sub" style="margin-top:8px">${bad ? '<b class="red">A desk limit is blocking new buys.</b>' : "Desk limits are clear."}</div></div>`;
    }
    const slots = fromFeed.find(c => c.id === "slots") || (desk.maxOpen != null ? {
      id: "slots", label: "Open slots", value: `${desk.open || 0} of ${desk.maxOpen} used · ${desk.slotsLeft ?? Math.max(0, desk.maxOpen - (desk.open || 0))} free`,
      needText: "at least one free slot", pass: desk.slotsOk !== false, fill: desk.maxOpen ? 100 * (desk.slotsLeft ?? 0) / desk.maxOpen : 0
    } : null);
    const kill = fromFeed.find(c => c.id === "kill");
    const rows = [slots, kill].filter(Boolean);
    if (!rows.length) return "";
    const bad = rows.some(c => c.pass === false);
    return `<div class="card" style="white-space:normal;margin:0 0 12px"><div class="t1">Can it buy right now?</div>
      <div class="sub">Open slots and the daily loss limit apply to every coin. The other numbers are on each coin below — tap one to see its chart.</div>
      <div class="fchecks">${rows.map(dipCheck).join("")}</div>
      <div class="sub" style="margin-top:8px">${bad ? '<b class="red">A desk limit is blocking new buys.</b>' : "Desk limits are clear."}</div></div>`;
  }
  function dipFeedRow(x) {
    const checks = x.checks || [];
    const fails = checks.filter(c => c.pass === false);
    const known = checks.filter(c => c.pass != null);
    const nPass = known.filter(c => c.pass === true).length;
    const ready = x.ready === true;
    const sum = checks.length ? (ready ? `${nPass}/${checks.length} ready` : (fails.length ? `${fails.length} short · ${nPass}/${known.length || checks.length}` : `${nPass}/${known.length} so far`)) : "";
    const near = !x.collapsed && x.state && (x.state === "bought" || String(x.state).startsWith("signal") || String(x.state).startsWith("waiting for b") || x.state === "waiting for pullback");
    const pills = (fails.length ? fails : checks.filter(c => c.pass === true)).slice(0, 6)
      .map(c => `<span class="${c.pass === true ? "ok" : c.pass === false ? "bad" : ""}">${esc(c.label)} ${esc(c.value || "")}</span>`).join("");
    return `<div class="score-row scan-row frow${near ? " open" : ""}" data-mint="${esc(x.mint || "")}">
      <div class="rowx"><div class="grow"><div class="t">${esc(x.name || short(x.mint))} · <span class="${stClsF(x.state)}">${esc(x.state)}</span></div>
        <div class="s" style="white-space:normal">${esc(x.why || "")}</div>
        ${sum ? `<div class="s ${ready ? "green" : fails.length ? "red" : ""}">${esc(sum)} · tap for the buy chart</div>` : ""}</div>
        <div class="r"><div class="s">MC ${x.mc != null ? usdK(x.mc) : "—"} · liq ${x.liq != null ? usdK(x.liq) : "—"}</div><div class="s">${x.watchedMin != null ? `watched ${Math.round(x.watchedMin)}m · ${Math.max(0, Math.round(x.leftMin))}m left` : tmCT(x.at)}</div></div></div>
      ${pills ? `<div class="schecks mini">${pills}</div>` : ""}
      <div class="detail">
        <div class="sub" style="white-space:normal;margin:0 0 6px">Each line is a buy rule. Left is this coin's current number; right is what it needs (from the live settings). The bar shows current vs the mark.</div>
        <div class="fchecks">${checks.map(c => (c.stage ? `<div class="sub stagehd">${esc(c.stage)}</div>` : "") + dipCheck(c)).join("")}</div>
        ${x.mint ? `<a class="btn ghost" href="#/coin/${encodeURIComponent(x.mint)}" style="margin-top:10px">View coin</a>` : ""}
      </div></div>`;
  }

  function dipChecklist(card, opts) {
    const o = opts || {};
    const f = card || {};
    const title = o.title || "Buy checklist";
    const onEmpty = o.emptyOn || "No surge coins in the last 6 hours";
    const offEmpty = o.emptyOff || "This strategy is off";
    const hint = o.hint || "Coins from the surge feed show here while the desk watches them. Tap a coin for its buy chart: each rule, the number it needs, and where this coin is now.";
    const unit = o.unit || "surge coins";
    let h = dipDeskChecks(f);
    h += `<h1>${esc(title)} · ${f.watching || 0} ${esc(unit)} · ${f.near || 0} ${esc(o.nearText || "near a buy")}</h1>` + ((f.feed || []).length
      ? `<div class="card list">${f.feed.map(dipFeedRow).join("")}</div>`
      : emptyBox(f.enabled ? onEmpty : offEmpty, hint));
    return h;
  }

  function ypcCard(y) {   // Young Coin (paper) wallet tile: paper P&L only, never mixed into live figures
    const href = "#/paper";
    if (!y) return `<a class="card tap scard paper" href="${href}"><div class="rowx"><div class="t1">Young Coin (paper)</div><span class="badge">PAPER</span></div><div class="sub">Not published yet · not real money</div></a>`;
    const b12 = (y.books || {}).tp12 || {}, b20 = (y.books || {}).tp20 || {};
    const today = (b12.todayNet || 0) + (b20.todayNet || 0);
    const all = (b12.net || 0) + (b20.net || 0);
    const todayTrades = (b12.todayTrades || 0) + (b20.todayTrades || 0);
    const allTrades = (b12.trades || 0) + (b20.trades || 0);
    const lab = y.off ? "PAUSED" : "PAPER";
    return `<a class="card tap scard paper" href="${href}"><div class="rowx"><div class="t1">Young Coin (paper)</div><span class="badge">${esc(lab)}</span></div>
      <div class="sv ${today >= 0 ? "green" : "red"}">${money(today)}</div>
      <div class="sub">today · ${todayTrades} closed · ${(y.open || []).length} open · not real money</div>
      <div class="sub" style="font-size:11px">all time ${money(all)} · ${allTrades} trades · paper only</div></a>`;
  }
  function fCard(f, name, href) {   // DECISION 129: shared by Wide Dip and Hot Dip
    name = name || "Wide Dip"; href = href || "#/strf";
    if (!f) return `<a class="card tap scard paper" href="${href}"><div class="rowx"><div class="t1">${esc(name)}</div><span class="badge">—</span></div><div class="sub">Not published yet</div></a>`;
    const on = !!f.live, lab = f.enabled ? (f.mode || "PAPER") : "OFF", t = f.today || {}, all = f.all || {};
    return `<a class="card tap scard${on ? "" : " paper"}" href="${href}"><div class="rowx"><div class="t1">${esc(name)} (${esc(lab)})</div><span class="badge${on ? " live" : ""}">${esc(lab)}</span></div>
      <div class="sv ${(t.netUsd || 0) >= 0 ? "green" : "red"}">${money(t.netUsd || 0)}</div>
      <div class="sub">today · ${t.trades || 0} closed · ${(f.open || []).length} open</div>
      <div class="sub" style="font-size:11px">all time ${money(all.netUsd || 0)} · ${all.trades || 0} trades</div></a>`;
  }

  function youngPaper() {   // DECISION 137: Young Coin (paper) — both books, not mixed into real profit
    const g = gate(); if (g) return g;
    const y = F("ypc.json");
    let h = pushBanner();
    if (!y) return h + emptyBox("Young Coin (paper) hasn't published yet", "It shows up after the desk's next update.");
    const bar = y.passBar || { trades: 100, winRate: 75, worstDay: -100, rugPct: 3 };
    const lab = y.off ? "PAUSED" : "PAPER";
    const b12 = (y.books || {}).tp12 || {}, b20 = (y.books || {}).tp20 || {};
    const todayNet = (b12.todayNet || 0) + (b20.todayNet || 0);
    const todayTrades = (b12.todayTrades || 0) + (b20.todayTrades || 0);
    const allNet = (b12.net || 0) + (b20.net || 0);
    const allTrades = (b12.trades || 0) + (b20.trades || 0);
    h += youngLive(y.liveBook);   // DECISION 156: the real-money book first
    h += `<h1>Young Coin paper books <span class="badge" style="margin-left:6px">${esc(lab)}</span></h1>
      <div class="card paper"><div class="rowx"><div class="sub">Today (resets 8 AM CT) · paper only, not real money</div><span class="badge">${esc(lab)}</span></div>
      <div class="big ${todayNet >= 0 ? "green" : "red"}">${money(todayNet)}</div>
      <div class="sub">${todayTrades} closed · ${(y.open || []).length} open · tp12 and tp20 books</div>
      <div class="sub" style="font-size:11px">All time ${money(allNet)} · ${allTrades} trades · never counts toward wallet profit</div></div>
      <div class="card" style="white-space:normal;margin:8px 0 12px"><div class="t1">Paper test, no real money</div>
      <div class="sub">Buys: ${esc(y.entry || "")}.</div>
      <div class="sub">Sells: ${esc(y.exits || "")}.</div>
      <div class="sub">${esc(y.note || "Paper money only. Not real value.")}</div></div>`;
    const chk = (ok, t) => `<span class="${ok ? "ok" : "no"}">${esc(t)}</span>`;
    const bookCard = (b, st) => {
      st = st || {};
      const c = st.checks || {};
      const wr = st.winRate, net = st.net || 0, today = st.todayNet || 0, wd = st.worstDay, rugs = st.rugPct;
      return `<div class="card"><div class="rowx"><div class="sub">${esc(st.label || b)} · paper</div><span class="badge">${st.pass ? "PASS" : "PAPER"}</span></div>
        <div class="big ${today >= 0 ? "green" : "red"}">${money(today)}</div>
        <div class="sub">Today (resets 8 AM CT) · ${st.todayTrades || 0} closed</div>
        <div class="sub">All time ${money(net)} · ${st.trades || 0} trades${wr != null ? " · " + wr + "% wins" : ""}${wd != null ? " · worst day " + money(wd) : ""}${rugs != null ? " · rugs " + rugs + "%" : ""}</div>
        <div class="sub" style="margin-top:8px">Pass bar · ${st.trades || 0}/${bar.trades} trades</div>
        <div class="bar"><i data-fill="${Math.max(0, Math.min(100, st.progress || 0))}"></i></div>
        <div class="ypcchk">${chk(c.trades, (st.trades || 0) + "/" + bar.trades + " trades")}${chk(c.win_rate, "WR " + (wr != null ? wr + "%" : "—") + " ≥ " + bar.winRate + "%")}${chk(c.net, "net " + money(net))}${chk(c.worst_day, "worst day " + (wd != null ? money(wd) : "—"))}${chk(c.rugs, "rugs " + (rugs != null ? rugs + "%" : "—") + " ≤ " + bar.rugPct + "%")}</div></div>`;
    };
    h += `<div class="grid2 ypcbooks">${bookCard("tp12", (y.books || {}).tp12)}${bookCard("tp20", (y.books || {}).tp20)}</div>`;
    h += ycVariants(y.variants);   // DECISION 165: YC Moderate / Aggressive / Extended Window (+ Control), paper only
    const row = o => {
      const href = o.mint ? `#/coin/${encodeURIComponent(o.mint)}` : "#/paper";
      const val = o.pnlUsd != null ? o.pnlUsd : o.openPct;
      return `<a class="row" href="${href}"><div class="grow"><div class="t">${esc(o.name || short(o.mint))} · ${esc(o.label || o.book || "")} · ${money(o.sizeUsd)} · paper</div>
        <div class="s">${o.status === "closed" ? esc(o.exit || "closed") + (o.rug ? " · rug" : "") + " · " + tmCT(o.closedAt) : "opened " + tmCT(o.openedAt)} · held ${o.holdMin ?? "—"}m</div></div>
        <div class="r"><div class="${(val || 0) >= 0 ? "green" : "red"}">${o.pnlUsd != null ? money(o.pnlUsd) : pct(o.openPct)}</div><div class="s">${o.pct != null ? pct(o.pct) : "paper"}</div></div></a>`;
    };
    h += `<h1>Open paper positions</h1>` + ((y.open || []).length ? `<div class="card list">${y.open.map(row).join("")}</div>` : emptyBox("No paper position open", "Young Coin buys on paper when a graduate clears the 5-minute gates."));
    h += `<h1>Recent paper trades</h1>` + ((y.closed || []).length ? `<div class="card list">${y.closed.map(row).join("")}</div>` : emptyBox("No paper trades yet", "Closed paper results show here. They never count toward wallet profit."));
    if ((y.funnel || []).length) {
      const total = y.funnel.reduce((a, x) => a + (x.n || 0), 0) || 1;
      h += `<details class="card earlier"><summary>Skip reasons (${total})</summary><div class="card list" style="border:0">${y.funnel.map(x => `<div class="row" style="cursor:default"><div class="grow"><div class="t" style="white-space:normal">${esc(x.reason)}</div></div><div class="r"><div class="s">${x.n}</div></div></div>`).join("")}</div></details>`;
    }
    return h;
  }
  function ycVariants(v) {   // DECISION 165 (owner t919ua0): paper entry variants, unique coins, TP 12% book at a realistic $10
    if (!v || !(v.rows || []).length) return "";
    const pf = x => x == null ? "—" : (x === "inf" ? "∞" : Number(x).toFixed(2));
    const wr = x => x == null ? "—" : x + "%";
    const o = v.original;
    const row = r => {
      const t = r.today || {}, a = r.all || {};
      const rej = (t.rejects || []).slice(0, 3).map(x => `${esc(x.label)} ${x.n}`).join(" · ");
      return `<div class="row" style="cursor:default;align-items:flex-start"><div class="grow"><div class="t">${esc(r.label)} <span class="badge">PAPER</span></div>
        <div class="s" style="white-space:normal">${t.buys || 0} unique buy${t.buys === 1 ? "" : "s"} today · ${t.closed || 0} closed · WR ${wr(t.winRate)} · PF ${pf(t.pf)} · ${r.open || 0}/${r.maxOpen || 3} open${r.watching ? " · watching " + r.watching : ""}</div>
        ${rej ? `<div class="s" style="white-space:normal">Top skips today: ${rej}</div>` : ""}
        <div class="s" style="white-space:normal;font-size:11px">All time ${money(a.net10 || 0)} at $10 · ${a.buys || 0} unique buys${a.perDay != null ? " (" + a.perDay + "/day)" : ""} · WR ${wr(a.winRate)} · PF ${pf(a.pf)} · ${money(a.net100 || 0)} at $100 · TP 20% book ${money(a.tp20net10 || 0)} at $10</div>
        <div class="s" style="white-space:normal;font-size:11px">${esc(r.rule)}</div></div>
        <div class="r"><div class="${(t.net10 || 0) >= 0 ? "green" : "red"}">${money(t.net10 || 0)}</div><div class="s">today at $10</div></div></div>`;
    };
    return `<h1>Young Coin variants <span class="badge" style="margin-left:6px">PAPER</span></h1>
      <div class="card list">${v.rows.map(row).join("")}</div>
      <div class="hint">${esc(v.note || "")}${o ? ` Original Young Coin paper: ${o.buysToday} unique buy${o.buysToday === 1 ? "" : "s"} today, ${o.buysAll} all time.` : ""}</div>`;
  }
  function ycFunnel(fu) {   // DECISION 162: last 24 h, how many graduates reached each step and which check stopped the rest
    if (!fu) return "";
    const steps = [["Pump.fun graduates seen", fu.migrated], ["…with a desk surge", fu.surged], ["…reached the 5-minute check", fu.evaluated],
      ["…passed every signal check", fu.cleared], ["…bought live", fu.bought]];
    const stops = (fu.stops || []).map(x => `<div class="row" style="cursor:default"><div class="grow"><div class="t" style="white-space:normal">${x.no ? x.no + " · " : ""}${esc(x.label)}</div></div><div class="r"><div class="s">${x.n}</div></div></div>`).join("");
    return `<details class="card earlier"><summary>Last 24 hours · ${fu.migrated || 0} graduates → ${fu.bought || 0} bought</summary>
      <div class="card list" style="border:0">${steps.map(([k, n]) => `<div class="row" style="cursor:default"><div class="grow"><div class="t">${esc(k)}</div></div><div class="r"><div class="s">${n ?? 0}</div></div></div>`).join("")}</div>
      ${stops ? `<div class="sub" style="margin:6px 12px">Where the rest stopped (by check)</div><div class="card list" style="border:0">${stops}</div>` : ""}</details>`;
  }
  function youngLive(f) {   // DECISION 156: Young Coin LIVE (a_kind yc), real money, TP12 $10
    if (!f) return "";
    const lab = f.live ? "LIVE" : f.enabled ? (f.mode || "PAPER") : "OFF", t = f.today || {}, all = f.all || {}, k = f.kill || {};
    let h = `<h1>Young Coin · real money <span class="badge${f.live ? " live" : ""}" style="margin-left:6px">${esc(lab)}</span></h1>
      <div class="card real"><div class="rowx"><div class="sub">Today (resets 8 AM CT)${f.live ? " · real money" : ""}</div><span class="badge${f.live ? " live" : ""}">${esc(lab)}</span></div>
      <div class="big ${(t.netUsd || 0) >= 0 ? "green" : "red"}">${money(t.netUsd || 0)}</div>
      <div class="sub">${t.trades || 0} closed${t.winRatePct != null ? " · " + t.winRatePct + "% wins" : ""} · ${(f.open || []).length}/${f.maxOpen} open · ${money(f.tradeUsd || 0)} a buy</div>
      <div class="sub">Daily loss limit ${k.limitUsd ? money(-k.limitUsd) : "off"}${k.tripped ? ' · <b class="red">hit, off until 8 AM CT</b>' : ` · used ${money(k.netUsd || 0)}`}</div>
      <div class="sub" style="font-size:11px">All time ${money(all.netUsd || 0)} · ${all.trades || 0} trades${all.winRatePct != null ? " · " + all.winRatePct + "% wins" : ""}</div></div>
      <div class="card" style="white-space:normal;margin:8px 0 12px"><div class="sub">Buys: ${esc(f.entry || "")}.</div><div class="sub">Sells: ${esc(f.exits || "")}.</div><div class="sub">${esc(f.note || "")}</div></div>`;
    const row = o => `<a class="row" href="#/coin/${encodeURIComponent(o.mint)}"><div class="grow"><div class="t">${esc(o.name || o.symbol || short(o.mint))} · ${money(o.sizeUsd)}</div>
      <div class="s">${o.status === "closed" ? esc(o.exit || "closed") + " · " + tmCT(o.closedAt) : "opened " + tmCT(o.openedAt)} · held ${o.holdMin ?? "—"}m</div></div>
      <div class="r"><div class="${((o.pnlUsd ?? o.openPct) || 0) >= 0 ? "green" : "red"}">${o.pnlUsd != null ? money(o.pnlUsd) : pct(o.openPct)}</div><div class="s">${o.pct != null ? pct(o.pct) : o.status}</div></div></a>`;
    h += `<h1>Open (real money)</h1>` + ((f.open || []).length ? `<div class="card list">${f.open.map(row).join("")}</div>` : emptyBox("No Young Coin position open", "It buys a graduate about 5 minutes after migration when it clears every gate."));
    if (f.feed || f.deskChecks) {   // DECISION 162 (owner t907u): the Young Coin buy checklist, display only
      h += ycFunnel(f.funnel);
      const held = new Set([...(f.open || []), ...(f.closed || [])].map(o => o.mint));   // DECISION 167 (owner t923u / t925u): bought coins live under Open / Closed only
      const feed = (f.feed || []).filter(x => x.state !== "bought" && !held.has(x.mint));
      h += dipChecklist({ ...f, feed, watching: feed.length }, { title: "Young Coin buy checklist", unit: "recent coins", nearText: "reached the live checks",
        emptyOn: "No Young Coin candidates yet", emptyOff: "Young Coin is off",
        hint: "Coins show here when the desk sees a pump.fun graduate with a surge, then again after the 5-minute check. Tap a coin for its checklist: every check in the order the desk runs it, what it needs, and this coin's number." });
      h += `<div class="sub" style="margin:2px 4px 10px;white-space:normal">Read only. The list is the desk's real buy rules in the order they run. "cleared" means the desk keeps no number for that check but the coin got past it. "not reached" means an earlier check stopped it.</div>`;
    }
    h += `<h1>Closed (real money)</h1>` + ((f.closed || []).length ? `<div class="card list">${f.closed.map(row).join("")}</div>` : emptyBox("No live Young Coin trades yet", "Results show here with on-chain P&L."));
    if ((f.signals || []).length) h += `<h1>Latest live decisions</h1><div class="card list">${f.signals.map(x => `<div class="row" style="cursor:default"><div class="grow"><div class="t">${esc(x.name || short(x.mint))} · ${esc(x.action)}</div><div class="s" style="white-space:normal">${esc(x.reason || "")}</div></div><div class="r"><div class="s">${tmCT(x.ts)}</div></div></div>`).join("")}</div>`;
    return h;
  }
  function ycAggressive() {   // DECISION 167 (owner t920u): YC Aggressive LIVE, real money, $10, its own cap and $50 daily loss limit
    const g = gate(); if (g) return g;
    const f = (F("ypc.json") || {}).ycaBook;
    if (!f) return `<h1>YC Aggressive</h1>` + emptyBox("Not published yet", "YC Aggressive shows here once the desk publishes it.");
    const lab = f.live ? "LIVE" : f.enabled ? (f.mode || "PAPER") : "OFF", t = f.today || {}, all = f.all || {}, k = f.kill || {};
    let h = `<h1>YC Aggressive · real money <span class="badge${f.live ? " live" : ""}" style="margin-left:6px">${esc(lab)}</span></h1>
      <div class="card real"><div class="rowx"><div class="sub">Today (resets 8 AM CT)${f.live ? " · real money" : ""}</div><span class="badge${f.live ? " live" : ""}">${esc(lab)}</span></div>
      <div class="big ${(t.netUsd || 0) >= 0 ? "green" : "red"}">${money(t.netUsd || 0)}</div>
      <div class="sub">${t.trades || 0} closed${t.winRatePct != null ? " · " + t.winRatePct + "% wins" : ""} · ${(f.open || []).length}/${f.maxOpen} open · ${money(f.tradeUsd || 0)} a buy</div>
      <div class="sub">Daily loss limit ${k.limitUsd ? money(-k.limitUsd) : "off"}${k.tripped ? ' · <b class="red">hit, off until 8 AM CT</b>' : ` · used ${money(k.netUsd || 0)}`}</div>
      ${f.dipReserveUsd ? `<div class="sub">Keeps ${money(f.dipReserveUsd)} of the wallet free for Hot Dip / Wide Dip (same as Young Coin)</div>` : ""}
      <div class="sub" style="font-size:11px">All time ${money(all.netUsd || 0)} · ${all.trades || 0} trades${all.winRatePct != null ? " · " + all.winRatePct + "% wins" : ""}</div></div>
      <div class="card" style="white-space:normal;margin:8px 0 12px"><div class="sub">Buys: ${esc(f.entry || "")}.</div><div class="sub">Sells: ${esc(f.exits || "")}.</div><div class="sub">${esc(f.note || "")}</div></div>`;
    const row = o => `<a class="row" href="#/coin/${encodeURIComponent(o.mint)}"><div class="grow"><div class="t">${esc(o.name || o.symbol || short(o.mint))} · ${money(o.sizeUsd)} <span class="badge live">LIVE</span></div>
      <div class="s">${o.status === "closed" ? esc(o.exit || "closed") + " · " + tmCT(o.closedAt) : "opened " + tmCT(o.openedAt)} · held ${o.holdMin ?? "—"}m</div></div>
      <div class="r"><div class="${((o.pnlUsd ?? o.openPct) || 0) >= 0 ? "green" : "red"}">${o.pnlUsd != null ? money(o.pnlUsd) : pct(o.openPct)}</div><div class="s">${o.pct != null ? pct(o.pct) : o.status}</div></div></a>`;
    h += `<h1>Open (real money)</h1>` + ((f.open || []).length ? `<div class="card list">${f.open.map(row).join("")}</div>` : emptyBox("No YC Aggressive position open", "It buys a graduate 2–10 minutes after migration when it clears every gate."));
    const held = new Set([...(f.open || []), ...(f.closed || [])].map(o => o.mint));
    const wl = (f.watchList || []).filter(x => !held.has(x.mint) && !/^pool/.test(x.why || "") && (x.liq == null || x.liq >= 10000));   // owner t923u / t925u: never a bought coin, never past its window; only coins near the $20k gate
    h += `<h1>Watching now · ${wl.length}</h1>` + (wl.length ? `<div class="card list">${wl.map(x => `<a class="row" href="#/coin/${encodeURIComponent(x.mint)}"><div class="grow"><div class="t">${esc(x.name || short(x.mint))}</div><div class="s" style="white-space:normal">${esc(x.why || "")}</div></div><div class="r"><div class="s">${Math.round((x.ageS || 0) / 60)}m old</div><div class="s">${Math.round((x.leftS || 0) / 60)}m left</div></div></a>`).join("")}</div>`
      : emptyBox("Nothing in its window right now", "Graduates show here from 2 to 10 minutes after migration while the gate checks them every 15 seconds."));
    h += `<h1>Closed (real money)</h1>` + ((f.closed || []).length ? `<div class="card list">${f.closed.map(row).join("")}</div>` : emptyBox("No YC Aggressive trades yet", "Results show here with on-chain P&L."));
    if ((f.skips || []).length) h += `<h1>Recent skips</h1><div class="card list">${f.skips.map(x => `<div class="row" style="cursor:default"><div class="grow"><div class="t">${esc(x.name || short(x.mint))} · ${esc(x.action === "passed" ? "skipped" : x.action)}</div><div class="s" style="white-space:normal">${esc(x.reason || "")}</div></div><div class="r"><div class="s">${tmCT(x.ts)}</div></div></div>`).join("")}</div>`;
    return h + `<div class="hint">The YC Aggressive paper book (Young Coin tab, variants) keeps running for comparison and is not real money. This app is read-only.</div>`;
  }
  // DECISION 198 (owner t1084u / t1086u / t1087u): Momentum A / B LIVE (real money) + Momentum C / D (paper)
  function momStatus(m) { return (m && m.status) || "off"; }
  function momCard(m, b) {
    const st = b.live ? momStatus(m) : "paper", on = st === "armed", t = b.today || {}, all = b.all || {};
    const lab = st === "armed" ? "LIVE" : st === "paused (loss cap)" ? "PAUSED" : st === "paper" ? "PAPER" : "OFF";
    return `<a class="card tap scard${on ? "" : " paper"}" href="#/mom"><div class="rowx"><div class="t1">${esc(b.name)}</div><span class="badge${on ? " live" : ""}">${esc(lab)}</span></div>
      <div class="sv ${(t.netUsd || 0) >= 0 ? "green" : "red"}">${money(t.netUsd || 0)}</div>
      <div class="sub">today · ${t.trades || 0} closed${t.winRatePct != null ? " · " + t.winRatePct + "% wins" : ""} · ${(b.open || []).length} open</div>
      <div class="sub" style="font-size:11px">all time ${money(all.netUsd || 0)} · ${all.trades || 0} trades${all.winRatePct != null ? " · " + all.winRatePct + "% wins" : ""}</div></a>`;
  }
  function momentum() {
    const g = gate(); if (g) return g;
    const m = (F("ypc.json") || {}).momBook;
    if (!m) return `<h1>Momentum</h1>` + emptyBox("Not published yet", "Momentum shows here once the desk publishes it.");
    const st = momStatus(m), k = m.kill || {}, books = m.books || {};
    const stTxt = st === "armed" ? "armed" : st === "paused (loss cap)" ? "paused (loss cap hit, back at 8 AM CT)" : "off";
    let h = `<h1>Momentum <span class="badge${st === "armed" ? " live" : ""}" style="margin-left:6px">${esc(st === "armed" ? "LIVE" : st === "paused (loss cap)" ? "PAUSED" : "OFF")}</span></h1>
      <div class="card real" style="white-space:normal"><div class="sub"><b>Momentum A and B: ${esc(stTxt)}</b> · real money · ${money(m.tradeUsd || 0)} a buy · ${(((books.A || {}).open || []).length + ((books.B || {}).open || []).length)}/${m.maxOpen} open (A + B combined)</div>
      <div class="sub">Daily loss limit ${k.limitUsd ? money(-k.limitUsd) : "off"}${k.tripped ? ' · <b class="red">hit, paused until 8 AM CT</b>' : ` · used ${money(k.netUsd || 0)}`}</div>
      <div class="sub">${esc(m.exits || "")}</div></div>`;
    const row = (o, live) => `<a class="row" href="#/coin/${encodeURIComponent(o.mint || "")}"><div class="grow"><div class="t">${esc(o.name || short(o.mint))} · ${money(o.sizeUsd)} <span class="badge${live ? " live" : ""}">${live ? "LIVE" : "PAPER"}</span></div>
      <div class="s">${o.closedAt ? esc(o.exit || "closed") + " · " + tmCT(o.closedAt) : "opened " + tmCT(o.openedAt)}${o.holdMin != null ? " · held " + o.holdMin + "m" : ""}</div></div>
      <div class="r"><div class="${((o.pnlUsd ?? o.openPct) || 0) >= 0 ? "green" : "red"}">${o.pnlUsd != null ? money(o.pnlUsd) : o.openPct != null ? pct(o.openPct) : "—"}</div><div class="s">${o.pct != null ? pct(o.pct) : (o.status || "")}</div></div></a>`;
    ["A", "B", "C", "D", "DIP"].forEach(v => {   // DECISION 200: DIP = Dip (paper)
      const b = books[v]; if (!b) return;
      const t = b.today || {}, all = b.all || {}, live = !!b.live;
      const lab = live ? (st === "armed" ? "LIVE" : st === "paused (loss cap)" ? "PAUSED" : "OFF") : "PAPER";
      h += `<h1>${esc(b.name)}${live ? " · real money" : ""}</h1>
        <div class="card${live ? " real" : " paper"}"><div class="rowx"><div class="sub">Today (resets 8 AM CT)</div><span class="badge${live && st === "armed" ? " live" : ""}">${esc(lab)}</span></div>
        <div class="big ${(t.netUsd || 0) >= 0 ? "green" : "red"}">${money(t.netUsd || 0)}</div>
        <div class="sub">${t.trades || 0} closed${t.winRatePct != null ? " · " + t.winRatePct + "% wins" : ""} · ${(b.open || []).length} open</div>
        <div class="sub" style="font-size:11px">All time ${money(all.netUsd || 0)} · ${all.trades || 0} trades${all.winRatePct != null ? " · " + all.winRatePct + "% wins" : ""}</div>${b.profiles ? `<div class="sub" style="font-size:11px">Exit styles, all time (3 s entry, 2.5% costs): ${Object.keys(b.profiles).map(k => esc(k) + " " + money(((b.profiles[k] || {}).all || {}).netUsd || 0) + " (" + ((b.profiles[k] || {}).all || {}).trades + ")").join(" · ")} · headline ${esc(b.headline || "")}</div>` : ""}${b.heartbeat ? `<div class="sub" style="font-size:11px">Watching ${b.heartbeat.universe || 0} established coins · ${(b.candidates || {}).today || 0} dips seen today · ${(b.candidates || {}).signals || 0} entries</div>` : ""}</div>`;
      const rows = (b.open || []).concat(b.closed || []);
      h += rows.length ? `<div class="card list">${rows.slice(0, 25).map(o => row(o, live)).join("")}</div>` : emptyBox(`No ${b.name} trades yet`, live ? "Buys and sells show here with on-chain P&L." : "Simulated trades show here (not real money).");
    });
    if ((m.signals || []).length) h += `<h1>Recent live signals</h1><div class="card list">${m.signals.slice(0, 12).map(x => `<div class="row" style="cursor:default"><div class="grow"><div class="t">${esc(x.name || short(x.mint))} · ${esc(x.action === "passed" ? "skipped" : x.action)}</div><div class="s" style="white-space:normal">${esc(x.reason || "")}</div></div><div class="r"><div class="s">${tmCT(x.ts)}</div></div></div>`).join("")}</div>`;
    return h + `<div class="hint">${esc(m.note || "")} This app is read-only.</div>`;
  }
  function tiktokStrats() {   // DECISION 214: TikTok strategies, PAPER only. D215: On-chain only, gross and net (after realistic costs)
    const g = gate(); if (g) return g;
    const d = F("tiktok.json");
    if (!d) return `<h1>TikTok strats</h1>` + emptyBox("Not published yet", "The On-chain paper strategy shows here once the desk publishes it.");
    const cls = v => (v || 0) >= 0 ? "green" : "red";
    const strats = d.strats || [];
    if (!d.d215) {   // desk.service still publishing the D214 payload: show On-chain only, with the D214 cost figures
      const s = strats.find(x => x.key === "onchain");
      if (!s) return `<h1>TikTok strats</h1>` + emptyBox("No On-chain data", "");
      const t = s.today || {}, a = s.all || {};
      return `<h1>TikTok strats <span class="badge" style="margin-left:6px">PAPER</span></h1><h1>${esc(s.name)}</h1>
        <div class="card paper"><div class="sub">Today (resets 8 AM CT)</div><div class="big ${cls(t.netUsd)}">${money(t.netUsd || 0)}</div>
        <div class="sub">${t.trades || 0} closed · ${s.open || 0} open (${money(s.openMtmUsd || 0)} marked)</div>
        <div class="sub" style="font-size:11px">All time ${money(a.netUsd || 0)} · ${a.trades || 0} trades</div></div>
        <div class="hint">Paper only. Gross vs net (realistic costs) appears once the desk publishes the new figures. This app is read-only.</div>`;
    }
    let h = `<h1>TikTok strats <span class="badge" style="margin-left:6px">PAPER</span></h1>`;
    strats.forEach(s => {
      const t = s.today || {}, a = s.all || {};
      const wr = (w, n) => n ? Math.round(100 * (w || 0) / n) + "%" : "—";
      h += `<h1>${esc(s.name)}</h1><div class="card paper"><div class="rowx"><div class="sub">Today net, after costs (resets 8 AM CT)</div><span class="badge">PAPER</span></div>
        <div class="big ${cls(t.netUsd)}">${money(t.netUsd || 0)}</div>
        <div class="sub">Today gross (no costs) <span class="${cls(t.grossUsd)}">${money(t.grossUsd || 0)}</span> · ${t.trades || 0} closed · wins net ${t.winsNet || 0} / gross ${t.winsGross || 0}${t.trades ? " (" + wr(t.winsNet, t.trades) + " net)" : ""}</div>
        <div class="sub">${s.open || 0} open, marked: net <span class="${cls(s.openNetUsd)}">${money(s.openNetUsd || 0)}</span> · gross <span class="${cls(s.openGrossUsd)}">${money(s.openGrossUsd || 0)}</span></div>
        <div class="sub" style="font-size:11px">All time net ${money(a.netUsd || 0)} · gross ${money(a.grossUsd || 0)} · ${a.trades || 0} trades · wins net ${a.winsNet || 0} / gross ${a.winsGross || 0}${a.trades ? " · costs " + money(-(a.costUsd || 0)) : ""}</div></div>`;
      const wl = Object.entries(s.wallets || {});
      if (wl.length) h += `<div class="card" style="white-space:normal;margin:8px 0 12px"><div class="sub"><b>By wallet</b> (closed)</div>${wl.map(([w, v]) => `<div class="sub">${esc(w)}: ${v.trades} trades · net <span class="${cls(v.netUsd)}">${money(v.netUsd || 0)}</span> · gross <span class="${cls(v.grossUsd)}">${money(v.grossUsd || 0)}</span></div>`).join("")}</div>`;
      const rec = s.recent || [];
      if (rec.length) h += `<div class="card list">${rec.map(o => `<div class="row" style="cursor:default"><div class="grow"><div class="t">${esc(o.name || "?")} <span class="badge">PAPER</span></div>
        <div class="s">${o.status === "open" ? "open, marked" : esc(o.exit || o.status || "")} · ${o.ts ? tmCT(o.ts * 1000) : ""} · gross ${money(o.grossUsd || 0)}</div></div><div class="r"><div class="${cls(o.netUsd)}">${money(o.netUsd || 0)}</div><div class="s">net</div></div></div>`).join("")}</div>`;
      else h += emptyBox("No " + s.name + " trades yet", "Simulated trades show here (not real money).");
    });
    return h + `<div class="hint">${esc((d.costModel || {}).text || "")} Today resets at 8 AM CT. This app is read-only.</div>`;
  }
  function v16v17() {   // Trenches V16 (min 5s) & V17 (min 7s) isolated $25 PAPER strategies side by side
    const g = gate(); if (g) return g;
    const d = F("v16_v17.json");
    if (!d) return '<h1>Trenches V16 / V17 <span class="badge" style="margin-left:6px">PAPER</span></h1>' + emptyBox("Not published yet", "V16 and V17 live paper stats show here once the desk publishes them.");
    const cls = v => (v || 0) >= 0 ? "green" : "red";
    const strats = d.strats || [];
    let h = '<h1>Trenches V16 / V17 <span class="badge" style="margin-left:6px">PAPER</span></h1>';
    h += '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:10px;margin-bottom:10px">';
    strats.forEach(s => {
      const t = s.today || {}, a = s.all || {};
      const wr = a.trades ? (a.winRatePct != null ? a.winRatePct : Math.round(100 * (a.wins || 0) / a.trades)) + "%" : "—";
      h += '<div class="card paper" style="margin:0"><div class="rowx"><div style="font-weight:700">' + esc(s.name || s.key) + '</div><span class="badge">PAPER</span></div>';
      h += '<div class="rowx" style="align-items:baseline;margin-top:4px"><div><div class="sub">Today (8 AM CT)</div><div class="big ' + cls(t.netUsd) + '">' + money(t.netUsd || 0) + '</div></div>';
      h += '<div style="text-align:right"><div class="sub" style="font-size:10px">All time</div><div class="' + cls(a.netUsd) + '" style="font-size:13px;font-weight:600">' + money(a.netUsd || 0) + '</div></div></div>';
      h += '<div class="sub">' + (a.trades || 0) + ' closed · ' + wr + ' WR · ' + (s.openPositions || 0) + ' open' + (s.pendingExitPositions ? ' · ' + s.pendingExitPositions + ' exit' : '') + (s.unsellablePositions ? ' · ' + s.unsellablePositions + ' unsellable' : '') + '</div>';
      h += '<div class="sub" style="font-size:11px">Signals ' + (s.signals || 0) + ' · Fills ' + (s.fills || 0) + ' · Review ' + (s.completedTrades || 0) + '/' + (s.reviewTarget || 100) + '</div>';
      h += '<div class="sub" style="font-size:11px">Fees ' + money(-(a.feesUsd || 0)) + ' · Max DD ' + money(-(a.maxDdUsd || 0)) + ' · Ex-best ' + money(a.pnlExBestUsd || 0) + '</div>';
      if (s.unsellablePositions) h += '<div class="sub" style="font-size:11px">Unsellable @ $0: <span class="' + cls(a.unsellableAtZeroUsd) + '">' + money(a.unsellableAtZeroUsd || 0) + '</span></div>';
      h += '</div>';
    });
    h += '</div>';
    h += '<div class="card" style="margin-bottom:10px"><div class="sub">Scanned launches: <b>' + (d.scannedLaunches || 0) + '</b> · Shared mints: <b>' + (d.sharedMints || 0) + '</b> · V16-only: <b>' + (d.v16OnlyMints || 0) + '</b> · V17-only: <b>' + (d.v17OnlyMints || 0) + '</b></div>';
    h += '<div class="sub" style="font-size:11px">$' + (d.ticketUsd || 25) + '/entry · Latency: ' + (d.latencyS || 1) + 's/side (' + esc(d.latencySource || "assumed_1s") + ') · No auto-promotion</div></div>';
    strats.forEach(s => {
      const rec = s.recent || [];
      if (rec.length) {
        h += '<h1>' + esc(s.name || s.key) + ' recent</h1><div class="card list">' + rec.map(o => '<div class="row" style="cursor:default"><div class="grow"><div class="t">' + esc(o.symbol || "?") + ' <span class="badge">' + esc(o.status || "") + '</span></div><div class="s">' + esc(o.exitReason || o.status || "") + ' · ' + (o.ts ? tmCT(o.ts * 1000) : "") + '</div></div><div class="r"><div class="' + cls(o.netUsd) + '">' + (o.netUsd != null ? money(o.netUsd) : "open") + '</div><div class="s">' + (o.netPct != null ? (o.netPct >= 0 ? "+" : "") + o.netPct.toFixed(1) + "%" : "") + '</div></div></div>').join("") + '</div>';
      }
    });
    return h + '<div class="hint">Isolated paper test ($25/entry, no real orders). Today resets at 8 AM CT. All-time total shown off to the side. This app is read-only.</div>';
  }
  function bigwarz() {   // BIGWARZ isolated $25 PAPER copy-trader
    const g = gate(); if (g) return g;
    const d = F("bigwarz_paper.json");
    if (!d) return '<h1>BIGWARZ Copy <span class="badge" style="margin-left:6px">PAPER</span></h1>' + emptyBox("Not published yet", "BIGWARZ paper copy-trading stats appear here once the desk publishes them.");
    const cls = v => (v || 0) >= 0 ? "green" : "red";
    const t = d.today || {}, a = d.all || {};
    const wr = a.winRatePct != null ? a.winRatePct.toFixed(1) + "%" : "—";
    const stBadge = d.status === "running" ? '<span class="badge green">LIVE</span>' : '<span class="badge">' + esc((d.status || "starting").toUpperCase()) + '</span>';
    const hbTxt = d.heartbeatAt ? tmCT(d.heartbeatAt * 1000) : "—";
    const slipTxt = a.avgSlippagePct != null ? (a.avgSlippagePct >= 0 ? "+" : "") + a.avgSlippagePct.toFixed(2) + "%" : "—";
    const lagTxt = a.avgExecLagS != null ? a.avgExecLagS.toFixed(1) + "s" : "—";
    let h = '<h1>BIGWARZ Copy <span class="badge" style="margin-left:6px">PAPER</span> ' + stBadge + '</h1>';
    h += '<div class="card paper" style="margin-bottom:10px">';
    h += '<div class="rowx"><div style="font-weight:700">Wallet ' + esc(d.walletShort || "FRT8...gzwK") + '</div><div class="sub">HB ' + esc(hbTxt) + '</div></div>';
    h += '<div class="rowx" style="align-items:baseline;margin-top:6px"><div><div class="sub">Today (8 AM CT)</div><div class="big ' + cls(t.netUsd) + '">' + money(t.netUsd || 0) + '</div><div class="sub" style="font-size:11px">Realized ' + money(t.realizedUsd || 0) + ' · Unreal ' + money(t.unrealizedUsd || 0) + '</div></div>';
    h += '<div style="text-align:right"><div class="sub" style="font-size:10px">All time</div><div class="' + cls(a.netUsd) + '" style="font-size:14px;font-weight:600">' + money(a.netUsd || 0) + '</div><div class="sub" style="font-size:10px">Real ' + money(a.realizedUsd || 0) + ' · Unrl ' + money(a.unrealizedUsd || 0) + '</div></div></div>';
    h += '<div class="sub" style="margin-top:6px">' + (a.closedPositions || 0) + ' closed · ' + wr + ' WR · ' + (a.openPositions || 0) + ' open · ' + (a.totalTrades || 0) + ' fills (' + (a.buyTrades || 0) + 'B/' + (a.sellTrades || 0) + 'S)</div>';
    h += '<div class="sub" style="font-size:11px">Avg lag: <b>' + esc(lagTxt) + '</b> · Avg slip vs BIGWARZ: <b>' + esc(slipTxt) + '</b> · Fees: ' + money(-(a.feesUsd || 0)) + '</div>';
    h += '<div class="sub" style="font-size:11px">$' + (d.ticketUsd || 25) + '/buy · +' + (d.copyLagS || 3) + 's lag · Quotes: ' + (a.jupiterFills || 0) + ' Jup / ' + (a.dexscreenerFallbacks || 0) + ' DS · Polls: ' + (d.polls || 0) + ' · Swaps seen: ' + (d.swapsSeen || 0) + '</div>';
    h += '</div>';
    const openList = d.openList || [];
    h += '<h1>Open Positions (' + openList.length + ')</h1>';
    if (openList.length) {
      h += '<div class="card list">' + openList.map(p => '<div class="row" style="cursor:default"><div class="grow"><div class="t">' + esc(p.symbol || p.mint.slice(0, 6)) + ' <span class="badge">' + (p.buysCount || 1) + 'B/' + (p.sellsCount || 0) + 'S</span></div><div class="s">Cost ' + money(p.costBasisUsd || 0) + ' · Mark ' + money(p.markValueUsd || 0) + ' · ' + (p.openedAt ? tmCT(p.openedAt * 1000) : "") + '</div></div><div class="r"><div class="' + cls(p.unrealizedUsd) + '">' + money(p.unrealizedUsd || 0) + '</div><div class="s">' + (p.unrealizedPct != null ? (p.unrealizedPct >= 0 ? "+" : "") + p.unrealizedPct.toFixed(1) + "%" : "") + '</div></div></div>').join("") + '</div>';
    } else {
      h += emptyBox("No open positions", "Watching FRT8...gzwK live. New buys will appear here after +3s lag.");
    }
    const rec = d.recent || [];
    if (rec.length) {
      h += '<h1>Recent Copied Trades</h1><div class="card list">' + rec.map(o => {
        const isSell = o.side === "SELL";
        const rightTop = o.status !== "filled" ? esc(o.status) : (isSell && o.realizedPnlUsd != null ? money(o.realizedPnlUsd) : money(o.grossUsd || 0));
        const rightCls = o.status !== "filled" ? "sub" : (isSell && o.realizedPnlUsd != null ? cls(o.realizedPnlUsd) : "");
        const slip = o.slippagePct != null ? "slip " + (o.slippagePct >= 0 ? "+" : "") + o.slippagePct.toFixed(1) + "%" : "";
        const lag = o.execLagS != null ? "lag " + o.execLagS.toFixed(1) + "s" : "";
        const frac = isSell && o.sellFrac != null ? o.sellFrac.toFixed(0) + "% " : "";
        const meta = [frac + (o.quoteSource || ""), slip, lag, o.ts ? tmCT(o.ts * 1000) : ""].filter(Boolean).join(" · ");
        return '<div class="row" style="cursor:default"><div class="grow"><div class="t"><span class="badge">' + esc(o.side) + '</span> ' + esc(o.symbol || "?") + '</div><div class="s">' + esc(meta) + '</div></div><div class="r"><div class="' + rightCls + '">' + rightTop + '</div><div class="s">' + (isSell && o.pnlPct != null ? (o.pnlPct >= 0 ? "+" : "") + o.pnlPct.toFixed(1) + "%" : esc(o.note || "")) + '</div></div></div>';
      }).join("") + '</div>';
    }
    return h + '<div class="hint">Isolated paper copy-trader ($25/buy, +3s lag, proportional sells, no real orders). Today resets at 8 AM CT; All-time shown off to the side. This app is read-only.</div>';
  }
  function cpyTitle(b) { return (b && b.title) || "Copy A7NPQ"; }   // DECISION 178: "Copy A7NPQ" or "Copy A7NPQ + 6WoM" when the second wallet is on
  function copyA7() {   // DECISION 170 (owner t939u / t940u): Copy A7NPQ LIVE, real money, 1% of its buys clamped $3-$8, with end-to-end latency
    const g = gate(); if (g) return g;
    const f = (F("ypc.json") || {}).cpyBook;
    if (!f) return `<h1>Copy A7NPQ</h1>` + emptyBox("Not published yet", "Copy A7NPQ shows here once the desk publishes it.");
    const lab = f.live ? "LIVE" : f.enabled ? (f.mode || "PAPER") : "OFF", t = f.today || {}, all = f.all || {}, k = f.kill || {}, tm = f.timing || {};
    const sec = v => v == null ? "—" : v + "s";
    let h = `<h1>${esc(cpyTitle(f))} · real money <span class="badge${f.live ? " live" : ""}" style="margin-left:6px">${esc(lab)}</span></h1>
      <div class="card real"><div class="rowx"><div class="sub">Today (resets 8 AM CT)${f.live ? " · real money" : ""}</div><span class="badge${f.live ? " live" : ""}">${esc(lab)}</span></div>
      <div class="big ${(t.netUsd || 0) >= 0 ? "green" : "red"}">${money(t.netUsd || 0)}</div>
      <div class="sub">${t.trades || 0} closed${t.winRatePct != null ? " · " + t.winRatePct + "% wins" : ""} · ${(f.open || []).length}/${f.maxOpen} open · ${money(f.minUsd || 0)}–${money(f.maxUsd || 0)} a buy</div>
      <div class="sub">Daily loss limit ${k.limitUsd ? money(-k.limitUsd) : "off"}${k.tripped ? ' · <b class="red">hit, off until 8 AM CT</b>' : ` · used ${money(k.netUsd || 0)}`}</div>
      ${f.dipReserveUsd ? `<div class="sub">Keeps ${money(f.dipReserveUsd)} of the wallet free for Hot Dip / Wide Dip</div>` : ""}
      <div class="sub" style="font-size:11px">All time ${money(all.netUsd || 0)} · ${all.trades || 0} trades${all.winRatePct != null ? " · " + all.winRatePct + "% wins" : ""}</div></div>
      <div class="card" style="white-space:normal;margin:8px 0 12px"><div class="sub">${esc(f.entry || "")}</div>${(f.wallets || []).length ? `<div class="sub"><b>Wallets</b> · ${(f.wallets || []).map(w => esc(w.label) + " " + (w.on ? "ON" : "OFF")).join(" · ")} · shared caps</div>` : ""}<div class="sub">${esc(f.note || "")}</div></div>
      <div class="card" style="white-space:normal;margin:8px 0 12px"><div class="sub"><b>How fast are we</b> · from his tx's block time · ${tm.n || 0} trades logged</div>
      <div class="sub">Detected: median ${sec(tm.detectMed)} · p90 ${sec(tm.detectP90)}</div>
      <div class="sub">Our order sent: median ${sec(tm.submitMed)} · p90 ${sec(tm.submitP90)}</div>
      <div class="sub">Our tx landed: median ${sec(tm.landMed)} · p90 ${sec(tm.landP90)}</div></div>`;
    const row = o => `<a class="row" href="#/coin/${encodeURIComponent(o.mint)}"><div class="grow"><div class="t">${esc(o.name || o.symbol || short(o.mint))} · ${money(o.sizeUsd)} <span class="badge live">LIVE</span>${o.walletLabel ? ` <span class="badge">${esc(o.walletLabel)}</span>` : ""}</div>
      <div class="s">${o.status === "closed" ? esc(o.exit || "closed") + " · " + tmCT(o.closedAt) : "opened " + tmCT(o.openedAt)} · held ${o.holdMin ?? "—"}m</div></div>
      <div class="r"><div class="${((o.pnlUsd ?? o.openPct) || 0) >= 0 ? "green" : "red"}">${o.pnlUsd != null ? money(o.pnlUsd) : pct(o.openPct)}</div><div class="s">${o.pct != null ? pct(o.pct) : o.status}</div></div></a>`;
    h += `<h1>Open (real money)</h1>` + ((f.open || []).length ? `<div class="card list">${f.open.map(row).join("")}</div>` : emptyBox("No Copy A7NPQ position open", "It buys the first time that wallet buys a coin and sells when it sells."));
    h += `<h1>Closed (real money)</h1>` + ((f.closed || []).length ? `<div class="card list">${f.closed.map(row).join("")}</div>` : emptyBox("No Copy A7NPQ trades yet", "Results show here with on-chain P&L."));
    if ((f.skips || []).length) h += `<h1>Recent skips</h1><div class="card list">${f.skips.map(x => `<div class="row" style="cursor:default"><div class="grow"><div class="t">${esc(x.name || short(x.mint))} · ${esc(x.action === "passed" ? "skipped" : x.action)}</div><div class="s" style="white-space:normal">${esc(x.reason || "")}</div></div></div>`).join("")}</div>`;
    if ((f.recentTiming || []).length) h += `<h1>Latest timing</h1><div class="card list">${f.recentTiming.map(x => `<div class="row" style="cursor:default"><div class="grow"><div class="t">${esc(x.side)} ${esc(x.name || "")} · ${esc(x.action)}${x.wallet ? " · " + esc(x.wallet) : ""}</div><div class="s">detected ${sec(x.detectS)} · sent ${sec(x.submitS)} · landed ${sec(x.landS)} · ${esc(x.via || "")}</div></div></div>`).join("")}</div>`;
    return h + `<div class="hint">Real money. This app is read-only.</div>`;
  }
  function qfBudgetCard(f) {   // DECISION 138: Quick Flip's $50 slice of the wallet
    if (!f) return `<div class="card scard paper"><div class="t1">Quick Flip budget</div><div class="sub">Not published yet</div></div>`;
    const k = f.kill || {};
    return `<div class="card scard"><div class="t1">Quick Flip budget</div><div class="sv">${money(f.budgetUsd || 0)}</div>
      <div class="sub">${money(f.openCostUsd || 0)} in ${(f.open || []).length} open · ${money(f.tradeUsd || 0)} per buy</div>
      <div class="sub ${k.tripped ? "red" : ""}" style="font-size:11px">${k.tripped ? "loss stop hit, buying off" : "loss stop " + money(-(k.limitUsd || 0)) + " · used " + money(k.netUsd || 0)}</div></div>`;
  }

  function quickFlip() {   // DECISION 138: Quick Flip LIVE tab
    const g = gate(); if (g) return g;
    const f = F("strat_qf.json");
    let h = pushBanner();
    if (!f) return h + emptyBox("Quick Flip hasn't published yet", "It shows up after the desk's next publish.");
    const lab = f.enabled ? (f.mode || "PAPER") : "OFF", t = f.today || {}, all = f.all || {}, k = f.kill || {}, fu = f.funnel || {};
    h += `<h1>Quick Flip · fresh migrations <span class="badge${f.live ? " live" : ""}" style="margin-left:6px">${esc(lab)}</span></h1>
      <div class="card real"><div class="rowx"><div class="sub">Today (resets 8 AM CT)${f.live ? " · real money" : ""}</div><span class="badge${f.live ? " live" : ""}">${esc(lab)}</span></div>
      <div class="big ${(t.netUsd || 0) >= 0 ? "green" : "red"}">${money(t.netUsd || 0)}</div>
      <div class="sub">${t.trades || 0} closed${t.winRatePct != null ? " · " + t.winRatePct + "% wins" : ""} · ${(f.open || []).length}/${f.maxOpen} open · ${money(f.openCostUsd || 0)} of ${money(f.budgetUsd || 0)} budget</div>
      <div class="sub">Loss stop ${k.limitUsd ? money(-k.limitUsd) : "off"}${k.tripped ? ' · <b class="red">hit, no buys until re-enabled</b>' : ` · realized ${money(k.netUsd || 0)}`}</div>
      <div class="sub" style="font-size:11px">All time ${money(all.netUsd || 0)} · ${all.trades || 0} trades${all.winRatePct != null ? " · " + all.winRatePct + "% wins" : ""}</div></div>
      <div class="card" style="white-space:normal;margin:8px 0 12px"><div class="sub">Buys: ${esc(f.entry)}.</div><div class="sub">Sells: ${esc(f.exits)}.</div><div class="sub">${esc(f.note || "")}</div></div>`;
    const row = o => `<a class="row" href="#/coin/${encodeURIComponent(o.mint)}"><div class="grow"><div class="t">${esc(o.name || o.symbol || short(o.mint))} · ${money(o.sizeUsd)}</div>
      <div class="s">${o.status === "closed" ? esc(o.exit || "closed") + " · " + tmCT(o.closedAt) : "opened " + tmCT(o.openedAt)} · held ${o.holdMin ?? "—"}m</div></div>
      <div class="r"><div class="${((o.pnlUsd ?? o.openPct) || 0) >= 0 ? "green" : "red"}">${o.pnlUsd != null ? money(o.pnlUsd) : pct(o.openPct)}</div><div class="s">${o.pct != null ? pct(o.pct) : o.status}</div></div></a>`;
    h += `<h1>Open</h1>` + ((f.open || []).length ? `<div class="card list">${f.open.map(row).join("")}</div>` : emptyBox("No Quick Flip position open", "It buys migrated coins 5 minutes after migration when the market cap is in the band."));
    h += dipChecklist(f, { title: "Buy checklist", unit: "watched",
      emptyOn: "No coins on the first-cross watch, and no recent decisions",
      emptyOff: "Quick Flip is off",
      hint: "Watched migrations and recent decisions show here. Tap a coin for its buy chart: each rule, the number it needs, and where this coin is now." });
    h += `<h1>Closed</h1>` + ((f.closed || []).length ? `<div class="card list">${f.closed.map(row).join("")}</div>` : emptyBox("No Quick Flip trades yet", "Results show here with on-chain P&L."));
    if ((f.frozen || []).length) h += `<h1>Frozen</h1><div class="card" style="white-space:normal;margin-bottom:6px"><div class="sub">Still in the wallet. The sell is paused, so these are not open trades and use no slot or budget.</div></div><div class="card list">${f.frozen.map(row).join("")}</div>`;
    if (Object.keys(fu).length) h += `<h1>Tonight's decisions</h1><div class="card" style="white-space:normal"><div class="sub">${Object.entries(fu).map(([a, n]) => esc(a) + " " + n).join(" · ")}</div></div>`;
    if ((f.signals || []).length) h += `<h1>Latest decisions</h1><div class="card list">${f.signals.map(x => `<div class="row" style="cursor:default"><div class="grow"><div class="t">${esc(x.name || short(x.mint))} · ${esc(x.action)}</div><div class="s" style="white-space:normal">${esc(x.reason || "")}${x.mc ? " · MC " + money(x.mc) : ""}</div></div></div>`).join("")}</div>`;
    return h;
  }

  function stratF(file, name) {   // DECISION 129: same page for Wide Dip (strat_f.json) and Hot Dip (strat_hd.json)
    const g = gate(); if (g) return g;
    file = file || "strat_f.json"; name = name || "Wide Dip";
    const f = F(file);
    let h = pushBanner();
    if (!f) return h + emptyBox(`${name} hasn't published yet`, "It shows up after the desk's next publish.");
    const lab = f.enabled ? (f.mode || "PAPER") : "OFF", t = f.today || {}, all = f.all || {}, k = f.kill || {};
    h += `<h1>${esc(name)} · surge breakout <span class="badge${f.live ? " live" : ""}" style="margin-left:6px">${esc(lab)}</span></h1>
      <div class="card real"><div class="rowx"><div class="sub">Today (resets 8 AM CT)${f.live ? " · real money" : ""}</div><span class="badge${f.live ? " live" : ""}">${esc(lab)}</span></div>
      <div class="big ${(t.netUsd || 0) >= 0 ? "green" : "red"}">${money(t.netUsd || 0)}</div>
      <div class="sub">${t.trades || 0} closed${t.winRatePct != null ? " · " + t.winRatePct + "% wins" : ""} · ${(f.open || []).length}/${f.maxOpen} open · tickets ${esc(f.tiers || money(f.tradeUsd))}</div>
      <div class="sub">Daily loss limit ${k.limitUsd ? money(-k.limitUsd) : "off"}${k.tripped ? ' · <b class="red">hit, off until 8 AM CT</b>' : ` · used ${money(k.netUsd || 0)}`}</div>
      <div class="sub" style="font-size:11px">All time ${money(all.netUsd || 0)} · ${all.trades || 0} trades${all.winRatePct != null ? " · " + all.winRatePct + "% wins" : ""}</div></div>
      <div class="card" style="white-space:normal;margin:8px 0 12px"><div class="sub">Buys: ${esc(f.entry)}.</div><div class="sub">Sells: ${esc(f.exits)}.</div><div class="sub">${esc(f.note || "")}</div></div>`;
    const row = o => `<a class="row" href="#/coin/${encodeURIComponent(o.mint)}"><div class="grow"><div class="t">${esc(o.name || o.symbol || short(o.mint))} · ${money(o.sizeUsd)}</div>
      <div class="s">${o.status === "closed" ? esc(o.exit || "closed") + " · " + tmCT(o.closedAt) : "opened " + tmCT(o.openedAt)} · held ${o.holdMin ?? "—"}m</div></div>
      <div class="r"><div class="${((o.pnlUsd ?? o.openPct) || 0) >= 0 ? "green" : "red"}">${o.pnlUsd != null ? money(o.pnlUsd) : pct(o.openPct)}</div><div class="s">${o.pct != null ? pct(o.pct) : o.status}</div></div></a>`;
    h += `<h1>Open</h1>` + ((f.open || []).length ? `<div class="card list">${f.open.map(row).join("")}</div>` : emptyBox(`No ${name} position open`, "It buys only when a surge coin breaks out of a pullback."));
    h += dipChecklist(f, { title: "Buy checklist", emptyOn: "No surge coins in the last 6 hours", emptyOff: "This strategy is off" });
    h += `<h1>Closed</h1>` + ((f.closed || []).length ? `<div class="card list">${f.closed.map(row).join("")}</div>` : emptyBox(`No ${name} trades yet`, "Results show here with on-chain P&L."));
    if ((f.signals || []).length) h += `<h1>Latest signals</h1><div class="card list">${f.signals.map(x => `<div class="row" style="cursor:default"><div class="grow"><div class="t">${esc(x.name || short(x.mint))} · ${esc(x.action)}</div><div class="s" style="white-space:normal">${esc(x.reason || "")}</div></div><div class="r"><div class="s">${tmCT(x.ts)}</div></div></div>`).join("")}</div>`;
    return h;
  }
  function stratB2() {
    const g = gate(); if (g) return g;
    const b = F("strat_b2.json");
    let h = pushBanner();
    if (!b) return h + emptyBox("Strat B2.0 hasn't published yet", "It shows up after the desk's next publish.");
    const ts = v => v ? tm(v) : "—";
    h += `<h1>Strat B2.0 · 4H swing <span class="badge" style="margin-left:6px">${esc(b.mode || "PAPER")}</span></h1>
      <div class="card" style="white-space:normal;margin:0 0 12px"><div class="t1">${b.enabled ? "Paper test, no real money" : "Off"}</div>
      <div class="sub">Spot longs on ${esc((b.assets || []).join(", "))} (BTC as cbBTC, ETH as Wormhole WETH). Trend + pullback to the 21 EMA, RSI(14) back above 42, volume 1.2x, funding and sentiment checks, no entries ±2h around FOMC / CPI / jobs reports. Risk ${esc(String(b.riskPct))}% per trade, max ${esc(money(b.maxTradeUsd))}, stop 1.5x ATR, half off at 2R then trail on the 21 EMA. Halts 24h after a 4.5% drop in 24h.</div>
      <div class="sub" style="margin-top:6px">Last 4H check ${ts(b.lastBarClose)} · next ${ts(b.nextEval)}${b.nextEvent ? ` · next event ${esc(b.nextEvent.name)} ${ts(b.nextEvent.at)}` : ""}${b.haltedUntil ? ` · <b class="red">halted until ${ts(b.haltedUntil)}</b>` : ""}${b.paused ? " · regime PAUSE" : ""}</div></div>`;
    h += `<div class="card list"><div class="row" style="cursor:default"><div class="grow"><div class="t">Paper results</div><div class="s">${b.closedAll} closed · ${b.wins}W/${b.losses}L${b.winRatePct != null ? " · " + b.winRatePct + "% wins" : ""}</div></div><div class="r"><div class="${b.pnlAllUsd >= 0 ? "green" : "red"}">${money(b.pnlAllUsd)}</div><div class="s">paper</div></div></div></div>`;
    const last = b.last || {};
    h += `<h1>Latest 4H evaluation</h1>` + (Object.keys(last).length ? `<div class="card list">${Object.entries(last).map(([a, e]) => `<details class="row" style="display:block"><summary style="display:flex;justify-content:space-between;cursor:pointer"><span class="t">${esc(a)} · ${esc(e.decision)}</span><span class="s">${esc(e.regime || "")} · ${e.close != null ? esc(Number(e.close).toLocaleString()) : ""}</span></summary><pre style="white-space:pre-wrap;font-size:11px;margin:8px 0 0">${esc(e.text)}</pre></details>`).join("")}</div>` : emptyBox("No evaluation yet", "The first one runs right after the next 4H candle closes."));
    const pos = o => `<div class="row" style="cursor:default"><div class="grow"><div class="t">${esc(o.asset)} · ${esc(money(o.sizeUsd))}</div><div class="s">entry ${esc(Number(o.entry).toLocaleString())} · stop ${esc(Number(o.stop).toLocaleString())} · TP1 ${esc(Number(o.tp1).toLocaleString())}${o.tp1Done ? " · TP1 hit" : ""}${o.exits && o.exits.length ? " · " + esc(o.exits.join(", ")) : ""}</div></div><div class="r"><div class="${o.pnlUsd >= 0 ? "green" : "red"}">${money(o.pnlUsd)}</div><div class="s">${ts(o.closedAt || o.openedAt)}</div></div></div>`;
    h += `<h1>B2.0 paper positions</h1>` + ((b.open || []).length ? `<div class="card list">${b.open.map(pos).join("")}</div>` : emptyBox("No paper position open", "B2.0 buys only when every check passes on a 4H close."));
    h += `<h1>B2.0 paper trades</h1>` + ((b.closed || []).length ? `<div class="card list">${b.closed.map(pos).join("")}</div>` : emptyBox("No paper trades closed yet", "Swing trades last days; judge after many trades."));
    if (b.backtest) { const x = b.backtest; h += `<div class="sub" style="margin:8px 4px">Backtest ${esc(x.from)} to ${esc(x.to)}: ${x.trades} trades, ${x.winRatePct}% wins, ${x.pnlPct}% on a ${esc(money(x.equity0))} reference, max drawdown ${x.maxDrawdownPct}%. Past results, paper only.</div>`; }
    h += `<div class="sub" style="margin:8px 4px">Data: ${esc(Object.values(b.sources || {}).join(" · "))}. This app is read-only.</div>`;
    return h;
  }
  // DECISION 101 / 102: Strat B breakout (15m or 1H bars per strat_b.bo_tf) (BTC / ETH via cbBTC / WETH on Solana; SOL signals logged). LIVE uses real money.
  function bBreakoutBody(b) {
    const x = b.breakout;
    if (!x || (!x.active && !(x.open || []).length && !(x.closedRows || []).length)) return "";
    const live = x.mode === "LIVE";
    const badge = live ? bBadge(bLiveLabel(b)) : `<span class="badge">PAPER</span>`;
    const evRows = Object.entries(x.evals || {}).map(([p, e]) => `<div class="row" style="cursor:default"><div class="grow"><div class="t">${esc(p)} · ${price(e.close)}</div>
        <div class="s" style="white-space:normal">${esc(e.decision || "")}</div>
        <div class="s">${esc(x.trendLabel || "1H")} trend ${e.trendOk ? "up" : "not up"} · RSI ${e.rsi ?? "—"} · volume ${e.volX ?? "—"}x · ${e.sessionOk ? "in session" : "outside " + esc(x.sessionLabel || "13–17 UTC")} · bar ${tmCT(e.barClose)}</div>
        ${e.shortInfo ? `<div class="s">${esc(e.shortInfo)}</div>` : ""}</div></div>`).join("");
    const row = r => `<a class="row" href="${esc(r.link)}" target="_blank" rel="noopener"><div class="ico ${(r.pnlUsd || 0) >= 0 ? "green" : "red"}">${esc((r.symbol || "?").slice(0, 3))}</div>
      <div class="grow"><div class="t">${esc(r.symbol)} ${esc(r.token || "")} <span class="badge">${esc(r.label || "")}</span></div>
      <div class="s">${money(r.sizeUsd)} · ${r.status === "open" ? (r.trailing ? `entry ${price(r.entryPrice)} · ${r.trailArmed ? "trailing stop" : "stop"} ${price(r.stopLine)} · trails ${esc(String(r.trailAtr))}x ATR under the high close ${price(r.highClose)}` : `entry ${price(r.entryPrice)} · stop ${price(r.stopLine)} · TP1 ${price(r.tp1Line)}${r.tp1Done ? " ✓" : ""} · TP2 ${price(r.tpLine)} · time stop ${tm(r.timeStopAt)}`) : `${esc(r.exitReason || r.status)} ${tm(r.closedAt || r.openedAt)}`}</div>
      ${r.note ? `<div class="s" style="white-space:normal">${esc(r.note)}</div>` : ""}</div>
      <div class="r"><div class="${(r.pnlUsd || 0) >= 0 ? "green" : "red"}">${money(r.pnlUsd)}</div><div class="s">${pct(r.pct)}</div></div></a>`;
    let h = `<h1>Strategy B · ${esc(x.tfLabel || "15m")} breakout ${badge}</h1>
      <div class="card" style="white-space:normal;margin:0 0 12px"><div class="t1">${live ? "Real money · GMGN · B's half of the wallet" : "Paper test, no real money"}</div>
      <div class="sub">${(x.rules || []).map(r => `<b>${esc(r.k)}:</b> ${esc(r.v)}`).join("<br>")}</div>
      <div class="sub" style="margin-top:6px">${esc(x.equityLabel)}: ${x.equityUsd != null ? money(x.equityUsd) : "—"} · P&L ${money(x.pnlUsd)} · ${x.closed} closed (${x.wins}W/${x.losses}L)${x.haltedUntil ? " · paused until " + tmCT(x.haltedUntil) : ""}</div></div>`;
    h += `<h1>B breakout · last check per pair</h1>` + (evRows ? `<div class="card list">${evRows}</div>` : emptyBox("No evaluation yet", `B checks ${esc((x.pairs || []).join(", "))} after every ${x.tfLabel === "1H" ? "1-hour" : "15-minute"} candle closes.`));
    h += `<h1>B breakout positions</h1>` + ((x.open || []).length ? `<div class="card list">${x.open.map(row).join("")}</div>` : emptyBox("No breakout position open", `Entries ${x.sessionLabel && x.sessionLabel.startsWith("any") ? "at any hour" : "only " + esc(x.sessionLabel || "13–17 UTC")}, after a breakout and a retest that holds.`));
    h += `<h1>B breakout trades</h1>` + ((x.closedRows || []).length ? `<div class="card list">${x.closedRows.map(row).join("")}</div>` : emptyBox("No breakout trades closed yet", "Closed trades show here with fees counted."));
    return h;
  }
  // DECISION 91: research-profile paper trades, clearly marked PAPER, with the $34 and $500 book replays. Never real money.
  function bResearchBody(b) {
    const r = b.research;
    if (!r || (!r.active && !(r.open || []).length && !(r.closed || []).length)) return "";
    const bk = (r.books || []).map(x => `<div class="row" style="cursor:default"><div class="grow"><div class="t">${esc(money(x.startUsd))} book</div>
        <div class="s">${x.trades} trade${x.trades === 1 ? "" : "s"} · ${x.wins}W/${x.losses}L${x.winRatePct != null ? " · " + x.winRatePct + "% wins" : ""}${x.skippedNoCash ? ` · skipped ${x.skippedNoCash} (out of cash)` : ""}${x.canTrade ? "" : " · can't cover the next $" + esc(String(r.tradeUsd))}</div></div>
        <div class="r"><div class="${x.pnlUsd >= 0 ? "green" : "red"}">${money(x.balanceUsd)}</div><div class="s">${money(x.pnlUsd)} (${pct(x.pnlPct)})${x.unrealizedUsd ? " · open " + money(x.unrealizedUsd) : ""}</div></div></div>`).join("");
    let h = `<h1>Strategy B · research · PAPER <span class="badge" style="margin-left:6px">PAPER</span></h1>
      <div class="card" style="white-space:normal;margin:0 0 12px"><div class="t1">Paper test, no real money</div>
      <div class="sub">Strategy A's coins with the research Page's rules: a Jupiter can-it-sell check before every buy, no bundled launches, a fixed ${esc(money(r.tradeUsd))}, one position at a time.</div>
      <div class="sub" style="margin-top:6px">Exits: ${esc(r.exits || "")}. Fees counted.</div></div>`;
    h += `<div class="card list">${bk}</div>`;
    h += `<h1>B paper positions</h1>` + ((r.open || []).length ? `<div class="card list">${r.open.map(stratBRow).join("")}</div>` : emptyBox("No paper position open", r.active ? "Research B buys a coin right after the auditor passes it, if Jupiter can sell it." : "The research profile is off."));
    h += `<h1>B paper trades</h1>` + ((r.closed || []).length ? `<div class="card list">${r.closed.map(stratBRow).join("")}</div>` : emptyBox("No paper trades closed yet", "Judge after 100+ trades, with fees."));
    return h;
  }
  function bLiveBody(b) {
    const lv = b.live || {};
    const lr = lv.lastRefusal;
    const p = F("strat_feed.json")?.pnl?.B || { pnlUsd: lv.pnlAllUsd, pnlTonightUsd: lv.pnlTonightUsd, closed: lv.closedAll, wins: lv.wins, losses: lv.losses, winRatePct: lv.winRatePct, sinceLabel: lv.sinceLabel };
    const gb = (F("state.json")?.gmgn || gmgnState())?.budgets?.B;     // same numbers as the Wallet tab
    const bOn = bIsLive(b);
    const gta = bProfile(b) === "gta";
    const lab = bLiveLabel(b);
    const bSize = b.sizeLabel || sizeLadder({ capTradeUsd: b.tradeUsd, fallbackTradeUsd: b.fallbackTradeUsd, sizeLabel: b.sizeLabel });
    const title = gta && bOn ? "Strategy B · GTA profile · real money · GMGN" : "Strategy B · real money · GMGN";
    let h = profitCard(title, p, lab, bBadge(lab), (gb && gb.budgetSol != null) ? gb : lv.budget, "B", bSize);
    if (gta && bOn) h += `<div class="card" style="white-space:normal;margin:0 0 12px"><div class="t1">GTA profile is LIVE</div>
      <div class="sub">Buys only GTA / GTA VI / GTA 6 / Grand Theft Auto / Rockstar / Vice City coins that are in an active spike. No scanner or auditor filters.</div>
      <div class="sub" style="margin-top:6px">Exits: +${esc(String(b.gtaTpPct ?? 20))}% net after fees, or net profit for over a minute, or the spike ends while still in net profit, or a flat −${esc(String(b.gtaStopPct ?? 30))}% stop. No trail, no time stop.</div>
      <div class="sub" style="margin-top:6px">Kill switch: if GTA B’s night losses reach ${esc(String(b.gtaKillPct ?? 50))}% of the wallet baseline taken when GTA was first enabled tonight, standard Strat B is restored automatically and left LIVE. Open GTA positions keep their GTA exits.</div></div>`;
    if (lr) h += `<div class="sub" style="white-space:normal;margin:-4px 2px 10px">Last skipped: ${esc(lr.name)} ${tmCT(lr.t)}: ${esc(lr.reason)} (${lv.refusedTonight} tonight)</div>`;
    h += `<h1>B positions</h1>` + ((lv.open || []).length ? `<div class="card list">${lv.open.map(stratBRow).join("")}</div>` : emptyBox(bOn ? (gta ? "No GTA positions open" : "No B LIVE positions open") : "Strategy B is off", bOn ? (gta ? "B will buy a GTA-related coin when it spikes and its share of the wallet can cover it." : "B will buy when a coin qualifies and its share of the wallet can cover it.") : "B is paused and places no real orders."));
    h += `<h1>B trades ${esc(sinceText(p))}</h1>` + ((lv.closed || []).length ? `<div class="card list">${lv.closed.map(stratBRow).join("")}</div>` : emptyBox("No B trades closed since the reset", "New closes count toward the profit above."));
    h += earlierBlock(lv.earlier || [], stratBRow);
    return h;
  }
  function scoreBar(score, min) {
    const fill = Math.max(0, Math.min(100, Number(score) || 0));
    const mark = Math.max(0, Math.min(100, Number(min) || 0));
    return `<div class="bar thresh"><i data-fill="${fill}"></i><span class="mark" style="left:${mark}%"></span></div>`;
  }
  function barsOf() { return F("feed.json")?.bars || {}; }
  function scoreVerdict(it, min) {
    const score = it.score, minN = min == null ? null : Number(min);
    if (it.passed || it.outcome === "buy") return { label: "BUY", cls: "buy", buy: true };
    if (score != null && minN != null && Number(score) < minN) {
      const n = Math.round(minN - Number(score));
      return { label: `missed ${minN} by ${n}`, cls: "miss", buy: false };
    }
    return { label: "NO BUY", cls: "miss", buy: false };
  }
  function checkRow(label, val, bar, lower) {
    const fmt = x => Number.isInteger(Number(x)) ? String(Math.round(Number(x))) : Number(x).toFixed(2);
    const has = val != null && val !== "";
    const vs = has ? fmt(val) : "—";
    if (bar == null || bar === "") {
      return `<div class="check"><span class="k">${esc(label)}</span><span class="v">${vs}</span><span class="muted"> </span></div>`;
    }
    const barS = fmt(bar);
    if (!has) return `<div class="check"><span class="k">${esc(label)}</span><span class="v">— / ${barS}</span><span class="muted">—</span></div>`;
    const ok = lower ? Number(val) <= Number(bar) : Number(val) >= Number(bar);
    return `<div class="check"><span class="k">${esc(label)}</span><span class="v">${vs} / ${barS}</span><span class="${ok ? "ok" : "bad"}">${ok ? "PASS" : "FAIL"}</span></div>`;
  }
  // Owner override (DECISION 36): Telegram deep links only; the app stays read-only. Analyst rejects only, <=30 min, once.
  const MINT_RE = /^[1-9A-HJ-NP-Za-km-z]{32,44}$/;
  function overrideBtns(it) {
    const bot = F("feed.json")?.tgBot || F("scores.json")?.tgBot;
    const okP = false && it.overridablePaper === true, okR = it.overridableReal === true;   // paper overrides hidden (owner 2026-11-17)
    if (!(okP || okR) || !bot || !/^[A-Za-z0-9_]{5,32}$/.test(bot) || !MINT_RE.test(it.mint || "")) return "";
    if (Date.now() - new Date(it.t || it.ts).getTime() > 30 * 60 * 1000) return "";
    const u = k => `https://t.me/${bot}?start=${k}_${it.mint}`;
    const bp = okP ? `<a class="btn ovp" href="${esc(u("ovp"))}" target="_blank" rel="noopener">Override · Paper</a>`
      : `<span class="btn ovdone">On paper (bypass)</span>`;
    const br = okR ? `<a class="btn ovreal" href="${esc(u("ovr"))}" target="_blank" rel="noopener">Override · Real $</a>` : "";
    return `<div class="ovr">${bp}${br}</div>
      <div class="ovnote">Opens Telegram. Skips only the Analyst score; Real $ asks you to confirm.</div>`;
  }
  function scoreDetail(it, min, bars, noOv) {
    const a = it.answers || {}, b = bars || {};
    const v = scoreVerdict(it, min);
    const minN = min == null ? null : Number(min);
    const scoreOk = it.score != null && minN != null && Number(it.score) >= minN;
    const bought = it.bought ? `<span class="pill cyan">bought</span>` : "";
    const coin = it.mint ? `<a class="btn ghost" href="#/coin/${encodeURIComponent(it.mint)}" style="margin-top:10px">View coin</a>` : "";
    return `<div class="checks">
        ${checkRow("Staying power", a.alive_6h, b.alive_6h, false)}
        ${checkRow("Real buyers", a.organic, b.organic, false)}
        ${checkRow("Flush", a.flush, null, false)}
        ${checkRow("Chasing", a.chase, b.chase, true)}
        ${checkRow("Score", it.score, minN, false)}
      </div>
      <div class="verdict ${v.cls}">${esc(v.buy ? "BUY" : v.label)}</div>
      <div class="pills" style="margin-top:8px"><span class="pill ${v.buy ? "green" : "red"}">${esc(v.buy ? "BUY" : "NO BUY")}</span>${bought}</div>
      ${noOv ? "" : overrideBtns(it)}
      ${coin}`;
  }
  function scoreRow(it, min, open, bars) {
    const v = scoreVerdict(it, min);
    const label = it.name || it.symbol || it.mintShort || short(it.mint);
    const b = bars || barsOf();
    return `<div class="score-row${open ? " open" : ""}" data-mint="${esc(it.mint || "")}">
      <div class="rowx">
        <div class="grow"><div class="t">${esc(label)}</div>
          <div class="s">${esc(it.mintShort || short(it.mint))} · ${tmCT(it.t || it.ts)}</div>
          <div class="s ${v.buy ? "green" : "red"}">${esc(v.label)}</div></div>
        <div class="sc ${v.buy || (it.score != null && Number(it.score) >= Number(min)) ? "green" : "red"}">${it.score == null ? "—" : it.score}</div>
      </div>
      ${scoreBar(it.score, min)}
      <div class="detail">${scoreDetail(it, min, b)}</div>
    </div>`;
  }
  function scoresTeaser() {
    const sc = F("scores.json"), fd0 = F("feed.json");
    if (!sc && !fd0) return "";
    const min = (fd0 && fd0.minScore != null) ? fd0.minScore : sc?.minScore, items = sc?.items || [];
    const last = items[0];
    const fd = F("feed.json");
    const nFeed = (fd?.items || []).length;
    const latest = (fd?.items || [])[0];
    const latestLabel = latest ? esc(latest.name || latest.symbol || latest.mintShort || short(latest.mint)) : "";
    return `<h1>Live feed</h1><a class="card tap" href="#/alive">
      <div class="rowx"><div><div class="sub">Every coin the desk evaluates · min ${min} to buy</div>
        <div class="num">${nFeed || items.length} event${(nFeed || items.length) === 1 ? "" : "s"} tonight</div>
        ${latest ? `<div class="sub">${latestLabel} · ${esc(liveOutcome(latest))}</div>` : (last ? `<div class="sub">${esc(last.name || last.mintShort || short(last.mint))} · <span class="${last.passed ? "green" : "red"}">${last.score} ${last.passed ? "pass" : "reject"}</span></div>` : `<div class="sub">Waiting for the next coin</div>`)}
      </div></div>
      ${scoreBar(last ? last.score : 0, min)}
      <div class="sub" style="margin-top:8px">Tap for the live feed, or switch to Scores for every Analyst decision</div>
    </a>`;
  }
  function liveOutcome(it) {
    const st = it.stage, o = it.outcome;
    if (st === "analyst") return (it.score == null ? "" : it.score + " ") + (o === "buy" ? "BUY" : "NO BUY");
    if (st === "auditor") return o === "pass" ? "Auditor pass" : "Auditor fail" + (it.layerName ? " · " + it.layerName : "");
    if (st === "recheck") return o === "pass" ? "Recheck " + (it.recheckN || "") + " passed" : "Recheck " + (it.recheckN || "");
    if (st === "room") return "Waiting room";
    if (st === "dip") return o === "watching" ? "Waiting for a dip" : o === "dip_buy" ? "Bought the dip" : o === "timeout_buy" ? "Bought (no dip)" : o === "skipped" ? "Dip skipped" : "Dip";
    if (o === "kill") return "Scanner kill";
    if (o === "pass") return "Passed Scanner";
    return (st || "") + (o ? " · " + o : "");
  }
  function liveMetric(label, val, bar, lower) {
    if (val == null || bar == null) return `<span class="muted">${esc(label)} —</span>`;
    const ok = lower ? Number(val) <= Number(bar) : Number(val) >= Number(bar);
    return `<span class="${ok ? "ok" : "bad"}">${esc(label)} ${Number(val).toFixed(2)}/${Number(bar).toFixed(2)}</span>`;
  }
  function usdK(v) { v = Number(v) || 0; return v >= 1e6 ? "$" + (v / 1e6).toFixed(2) + "M" : "$" + (v / 1e3).toFixed(1) + "K"; }
  function liveRow(it, min, bars) {
    const label = it.name || it.symbol || it.mintShort || short(it.mint);
    const hot = it.stage === "analyst" && it.score != null && Number(it.score) >= Number(min);
    const stage = it.stage === "recheck" && it.recheckN ? `Recheck ${it.recheckN}` : (it.stage || "").replace(/^./, c => c.toUpperCase());
    if (it.stage === "analyst") {
      const v = scoreVerdict(it, min);
      return `<div class="live-row score-row${hot ? " hot" : ""}${it.outcome === "buy" ? " buy" : ""}" data-mint="${esc(it.mint || "")}">
        <div class="rowx">
          <div class="grow"><div class="t">${esc(label)}</div>
            <div class="s">${esc(stage)} · ${tmCT(it.t)}${it.symbol && it.name ? " · " + esc(it.symbol) : ""}</div>
            <div class="s ${v.buy ? "green" : "red"}">${esc(v.label)}</div></div>
          <div class="sc ${hot || v.buy ? "green" : "red"}">${it.score == null ? "—" : it.score}</div>
        </div>
        ${overrideBtns(it)}
        <div class="sub">Tap for the numbers vs each bar</div>
        <div class="detail">${scoreDetail(it, min, bars, true)}</div>
      </div>`;
    }
    let right = "";
    if (it.outcome === "buy") right = `<div class="sc green">BUY</div>`;
    else if (it.outcome === "no_buy") right = `<div class="pill red">NO BUY</div>`;
    else if (it.outcome === "kill") right = `<div class="pill red">kill</div>`;
    else if (it.outcome === "fail") right = `<div class="pill red">fail</div>`;
    else if (it.outcome === "pass") right = `<div class="pill green">pass</div>`;
    else if (it.outcome === "waiting") right = `<div class="pill">waiting</div>`;
    else if (it.outcome === "recheck") right = `<div class="pill">recheck</div>`;
    else if (it.outcome === "watching") right = `<div class="pill amber">dip</div>`;
    else if (it.outcome === "dip_buy") right = `<div class="sc green">DIP</div>`;
    else if (it.outcome === "timeout_buy") right = `<div class="sc green">BUY</div>`;
    else if (it.outcome === "skipped" && it.stage === "dip") right = `<div class="pill red">skip</div>`;
    let detail = "";
    if (it.reason || it.layerName || it.mc != null || it.liq != null) {
      const bits = [];
      if (it.stage === "auditor" && it.layer) bits.push("layer " + it.layer + (it.layerName ? " · " + it.layerName : ""));
      if (it.reason) bits.push(it.reason);
      if ((it.stage === "scanner" || it.stage === "recheck" || it.stage === "room") && (it.mc != null || it.liq != null))
        bits.push("MC " + (it.mc != null ? usdK(it.mc) : "?") + " · liq " + (it.liq != null ? usdK(it.liq) : "?"));
      detail = `<div class="sub">${esc(bits.join(" · "))}</div>`;
    }
    const inner = `<div class="rowx">
        <div class="grow"><div class="t">${esc(label)}</div>
          <div class="s">${esc(stage)} · ${tmCT(it.t)}${it.symbol && it.name ? " · " + esc(it.symbol) : ""}</div></div>
        ${right}
      </div>${detail}`;
    const cls = `live-row${hot ? " hot" : ""}${it.outcome === "buy" ? " buy" : ""}`;
    return it.mint ? `<a class="${cls}" href="#/coin/${encodeURIComponent(it.mint)}">${inner}</a>` : `<div class="${cls}">${inner}</div>`;
  }
  function liveFeed(min) {
    const fd = F("feed.json");
    const items = fd?.items || [];
    const bars = fd?.bars || {};
    const m = min ?? fd?.minScore;
    const dips = fd?.dips || [];
    let h = `<h1>Live feed</h1>
      <div class="card"><div class="sub">Newest first · every coin the desk evaluates · times in CT</div>
      <div class="sub" style="margin-top:6px">Updates about every minute while this tab is open (the desk publishes shortly after each batch, then this app checks every 15s). Tap an Analyst row for the numbers vs each bar.</div></div>`;
    if (dips.length) {
      h += `<div class="card list"><div class="sub" style="margin:0 0 8px">Waiting for a dip · buy at −${dips[0].needPct ?? 5}% from the high, or at market after ${dips[0].timeoutS ?? 30}s</div>` +
        dips.map(d => {
          const label = d.name || d.symbol || short(d.mint);
          const drop = d.dropPct == null ? "—" : (d.dropPct >= 0 ? "−" + d.dropPct.toFixed(1) + "%" : "+" + Math.abs(d.dropPct).toFixed(1) + "%");
          const href = d.mint ? `#/coin/${encodeURIComponent(d.mint)}` : (d.link || "#/alive");
          return `<a class="live-row" href="${href}"><div class="rowx">
            <div class="grow"><div class="t">${esc(label)}</div>
              <div class="s">Dip watch · high ${price(d.high)} · now ${price(d.lastPrice)} · ${esc(drop)}${d.expiresAt ? " · until " + tmCT(d.expiresAt) : ""}</div></div>
            <div class="pill amber">watching</div>
          </div></a>`;
        }).join("") + `</div>`;
    }
    if (!fd) return h + emptyBox("Waiting for the live feed", "The desk will publish it on the next update.");
    if (!items.length && !dips.length) return h + emptyBox("Nothing evaluated yet", "Scanner kills, rechecks, waiting-room moves, Auditor results and Analyst scores show up here.");
    if (items.length) h += `<div class="card list">${items.map(it => liveRow(it, m, bars)).join("")}</div>`;
    return h;
  }
  function tabToggle() {
    const r = route().name;
    const tab = (h, n, label) => `<a href="#/${h}" class="${r === n ? "on" : ""}" role="tab" aria-selected="${r === n}">${label}</a>`;
    return `<div class="seg seg3" role="tablist" aria-label="Live, Scores or Scanner">
      ${tab("alive", "alive", "Live")}${tab("scores", "scores", "Scores")}${tab("scanner", "scanner", "Scanner")}
    </div>`;
  }
  // ---------- Scanner view (owner request 2026-11-15 6:25 PM CT): every scanner decision, each check vs its bar
  function scanVal(c) {
    if (c.fmt === "bool") return c.value == null ? "n/a" : (c.value ? "yes" : "no");
    if (c.value == null) return "n/a";
    if (c.fmt === "usd") return usdK(c.value);
    return (c.key === "h1" && c.value > 0 ? "+" : "") + Number(c.value).toFixed(c.key === "h1" ? 0 : 1) + "%";
  }
  function scanBar(c) {
    if (c.op === "off") return "off";
    if (c.bar == null) return "";
    const b = c.fmt === "usd" ? usdK(c.bar) : (c.key === "h1" ? "+" : "") + Number(c.bar).toFixed(0) + "%";
    return (c.op === ">=" ? "≥ " : "≤ ") + b;
  }
  function scanCheck(c) {
    const st = c.pass === true ? `<span class="pf ok">PASS</span>` : c.pass === false ? `<span class="pf bad">FAIL</span>` : `<span class="pf">—</span>`;
    return `<div class="scheck"><span class="k">${esc(c.label)}</span><span class="v">${esc(scanVal(c))}</span><span class="b">${esc(scanBar(c))}</span>${st}</div>`;
  }
  function scanPill(it) {
    if (it.pill === "pass") return `<span class="pill green">pass</span>`;
    if (it.pill === "waiting") return `<span class="pill">waiting</span>`;
    if (it.pill === "recheck") return `<span class="pill amber">recheck</span>`;
    return `<span class="pill red">kill</span>`;
  }
  function surgePill(it) {
    const g = it.surge; if (!g) return "";
    const w = Number(g.windowS || 60), wl = w % 60 === 0 ? `${w / 60}m` : `${w}s`;
    return `<span class="pill surge" title="MC ${esc(usdK(g.mcFrom))} → ${esc(usdK(g.mcTo))} in ${esc(g.secs)}s">⚡ +${Math.round(Number(g.pct) || 0)}% in ${wl}</span>`;
  }
  function scanRow(it) {
    const label = it.name || it.symbol || it.mintShort || short(it.mint);
    let sub2 = "";
    if (it.pill === "recheck") sub2 = `${it.recheckN ? `recheck ${it.recheckN} failed · ` : "killed · "}recheck ${it.nextRecheckN} at ${tmCT(it.nextAt)}`;
    else if (it.pill === "kill" && it.final) sub2 = `recheck ${it.recheckN} · final`;
    else if (it.pill === "waiting") sub2 = it.recheckN ? `recheck ${it.recheckN} cleared · back in the waiting room` : "waiting room";
    const reason = it.pill !== "pass" && it.reason ? `<div class="s ${it.pill === "waiting" ? "" : "red"}">${esc(it.reason)}</div>` : "";
    const fails = (it.checks || []).filter(c => c.pass === false).map(c => c.label).join(", ");
    return `<div class="score-row scan-row" data-mint="${esc(it.mint || "")}">
      <div class="rowx"><div class="grow"><div class="t">${esc(label)}</div>
        <div class="s">${tmCT(it.t)}${it.symbol && it.name && it.symbol !== it.name ? " · " + esc(it.symbol) : ""}${it.ageMin != null ? " · " + it.ageMin + "m old" : ""}</div>
        ${sub2 ? `<div class="s">${esc(sub2)}</div>` : ""}${reason}</div>
        <div class="pillcol">${surgePill(it)}${scanPill(it)}</div></div>
      <div class="schecks mini">${(it.checks || []).slice(0, 4).map(c => `<span class="${c.pass === true ? "ok" : c.pass === false ? "bad" : ""}">${esc(c.label.split(" ")[0])} ${esc(scanVal(c))}</span>`).join("")}</div>
      <div class="detail">
        <div class="schecks">${(it.checks || []).map(scanCheck).join("")}</div>
        ${fails ? `<div class="sub" style="margin-top:6px">Failed: ${esc(fails)}</div>` : ""}
        <div class="sub" style="margin-top:6px">${esc(it.mint)}</div>
        <a class="btn fomo" href="${esc(it.link)}" target="_blank" rel="noopener">Open on FOMO</a>
        <a class="btn ghost" href="#/coin/${encodeURIComponent(it.mint)}">View coin</a>
      </div></div>`;
  }
  function scannerView() {
    const sf = F("scanner.json");
    let h = `<h1>Scanner</h1>`;
    if (!sf) return h + emptyBox("Waiting for the scanner feed", "The desk will publish it on the next update.");
    const c = sf.counts1h || {}, L = sf.limits || {}, nm = L.nearMiss || {};
    h += `<div class="grid4">
      <div class="card stat"><div class="v">${c.seen ?? 0}</div><div class="k">seen 1h</div></div>
      <div class="card stat"><div class="v green">${c.passed ?? 0}</div><div class="k">passed</div></div>
      <div class="card stat"><div class="v red">${c.killed ?? 0}</div><div class="k">killed</div></div>
      <div class="card stat"><div class="v amber">${c.rechecking ?? 0}</div><div class="k">rechecking</div></div></div>`;
    const sg = L.surge || {};
    const age = Number(L.maxAgeH) ? `max age ${L.maxAgeH}h` : "no age limit";
    h += `<div class="card"><div class="sub">Current limits (from settings)</div><div class="pills">
      <span class="pill">liq ≥ ${usdK(L.minLiquidityUsd)}</span>
      <span class="pill">MC ${Number(L.minMarketCapUsd) ? "≥ " + usdK(L.minMarketCapUsd) : "off"}</span>
      <span class="pill">top 10 ≤ ${L.maxTop10Pct}%</span><span class="pill">1h ≤ +${L.maxH1ChangePct}%</span>
      <span class="pill">pump mint</span><span class="pill">SOL-quoted</span>
      <span class="pill">pool age ≥ ${L.minPoolAgeMin}m</span><span class="pill">${esc(age)}</span>
      ${Number(L.youngPriorityMin) ? `<span class="pill">young first &lt; ${L.youngPriorityMin}m</span>` : ""}</div>
      <div class="sub" style="margin-top:8px">Rechecks at ${esc(L.recheckMinutes)} min, only if close: liq ≥ ${usdK(nm.minLiqUsd)}, MC ≥ ${usdK(nm.minMcUsd)}, top 10 ≤ ${nm.maxTop10Pct}%, 1h ≤ +${nm.maxH1Pct}%</div>
      <div class="sub" style="margin-top:6px">${Number(sg.watchMax) ? `⚡ Surge watch: MC +${sg.pct}% within ${sg.windowS}s re-scans a coin first (all checks still apply) · up to ${sg.watchMax} coins · every ${sg.pollS}s · ${c.surges ?? 0} surge${c.surges === 1 ? "" : "s"} in the last hour` : "⚡ Surge watch off"}</div></div>`;
    const items = sf.items || [];
    if (!items.length) return h + emptyBox("Nothing scanned yet tonight", "New PumpSwap coins show up here as the scanner checks them.");
    h += `<div class="sub" style="margin:0 2px 8px">Newest first · last ${items.length} tonight · times in CT · tap a row for every check</div>`;
    return h + `<div class="card list">${items.map(scanRow).join("")}</div>`;
  }

  function scoresList(min, items, bars) {
    let h = `<h1>Analyst scores</h1>
      <div class="card"><div class="sub">Min score to buy tonight</div><div class="big">${min ?? "—"}</div>
      ${scoreBar(min, min)}
      <div class="sub" style="margin-top:8px">${items.length} decision${items.length === 1 ? "" : "s"} · newest first · tap a row for each number vs its bar</div></div>`;
    if (!items.length) return h + emptyBox("No coin scored yet", "The desk is scanning. Scores appear after Auditor passes a coin.");
    h += `<div class="card list">${items.map(it => scoreRow(it, min, false, bars)).join("")}</div>`;
    return h;
  }
  function scores() {
    const g = gate(); if (g) return g;
    const sc = F("scores.json"), ag = F("agents/analyst.json"), fd = F("feed.json");
    const min = (fd && fd.minScore != null) ? fd.minScore : (sc?.minScore ?? ag?.minScore);
    const items = sc?.items || [];
    const bars = (fd && fd.bars) || barsOf();
    if (route().name === "scores") return stratATabs() + scoresList(min, items, bars);
    if (route().name === "scanner") return stratATabs() + scannerView();
    return stratATabs() + aFeed() + liveFeed(min) + tonightCounts(F("state.json"));
  }
  function agents() { const g = gate(); if (g) return g; return `<h1>Your 5 agents</h1>` + AGENTS.map(a => agentCard(a, true)).join("") + `<div class="hint">All agent changes go through Telegram (@Denarpobot). This app is read-only.</div>`; }

  function gmgnActivityItems(orders) {
    return (orders || []).filter(o => o.status !== "refused").map(o => {
      const closed = o.status === "closed";
      const stop = closed && (o.exitReason === "loss_stop");
      const kind = !closed ? "buy" : stop ? "stop" : "sell";
      const title = !closed ? `Bought ${o.name || o.symbol || short(o.mint)}`
        : stop ? `Stopped ${o.name || o.symbol || short(o.mint)}`
        : `Sold ${o.name || o.symbol || short(o.mint)}`;
      const tone = !closed ? "cyan" : (o.pnlUsd ?? 0) >= 0 && !stop ? "green" : "red";
      const right1 = !closed ? money(o.sizeUsd) : money(o.pnlUsd);
      const right2 = !closed ? o.mode : (o.pct != null ? pct(o.pct) : (o.exitReason || ""));
      return {id: "g" + o.id, t: o.closedAt || o.openedAt || o.t, kind, title,
              sub: `GMGN · ${o.mode}` + (o.exitReason && closed ? ` · ${o.exitReason.replace(/_/g, " ")}` : ""),
              right1, right2, mint: o.mint, tone, mode: o.mode};
    });
  }
  function activity() {
    const g = gate(); if (g) return g;
    const a = F("activity.json");
    if (a?.items?.length) localStorage.setItem("desk.seen", String(a.items[0].id));
    const names = coins();
    const fomoPaper = (F("state.json")?.mode || "PAPER") !== "LIVE";
    const isFomoPaperNoise = i => {
      if (i.mode === "LIVE" || (i.sub || "").includes("GMGN")) return false;
      return i.mode === "PAPER" || /\bPAPER\b/.test(i.sub || "") || /\bPAPER\b/.test(i.title || "")
        || (fomoPaper && (i.agent === "executor" || i.agent === "risk") && ["buy", "sell", "stop", "dip"].includes(i.kind));
    };
    const rawOrders = (gmgnState()?.orders || []).concat(gmgnState()?.liveOrders || []);
    const seenOrd = new Set();
    const gmOrders = rawOrders.filter(o => o && (o.id == null || !seenOrd.has(o.id)) && (o.id == null || seenOrd.add(o.id) || true));
    const items = (a?.items || []).concat(gmgnActivityItems(gmOrders)).filter(i => !isFomoPaperNoise(i)).sort((x, y) => new Date(y.t) - new Date(x.t));
    if (!items.length) return `<h1>Activity</h1>` + emptyBox("Nothing yet tonight", "Buys, sells, stops and rejects show up here. Strategy A paper trades are labeled PAPER.");
    return `<h1>Activity</h1><div class="card list">${items.map(i => {
      const ic = { buy: "↗", sell: "↘", stop: "■", reject: "✕" }[i.kind] || "•";
      const live = i.mode === "LIVE" || ((i.sub || "").includes("LIVE") && !(i.sub || "").includes("PAPER"));
      const paper = i.mode === "PAPER" || (i.sub || "").includes("PAPER");
      const inner = `<div class="ico ${i.tone === "cyan" ? "cyan" : i.tone}">${ic}</div><div class="grow"><div class="t">${esc(i.title)}${live ? ` <span class="badge live">LIVE</span>` : paper ? ` <span class="badge">PAPER</span>` : ""}</div><div class="s">${esc(i.sub)} · ${tm(i.t)}</div></div>
        <div class="r"><div class="${i.tone === "red" ? "red" : i.tone === "green" ? "green" : ""}">${esc(i.right1)}</div><div class="s">${esc(i.right2)}</div></div>`;
      return i.mint ? `<a class="row" href="#/coin/${encodeURIComponent(i.mint)}">${inner}</a>` : `<div class="row">${inner}</div>`;
    }).join("")}</div>`;
  }

  function audit(mint) {
    const g = gate(); if (g) return g;
    const a = F(`audit/${mint}.json`), c = F(`coin/${mint}.json`), info = coins().get(mint);
    const name = c?.name || info?.name || short(mint), link = a?.coin_url || a?.link || c?.coin_url || info?.link;
    let h = `<a class="back" href="#/agents">‹ Agents</a><h1>Auditor · ${esc(name)}</h1>`;
    if (!a) return h + (S.missing.has(`audit/${mint}.json`) ? emptyBox("No audit for this coin", "Scanner didn't pass it to the Auditor tonight.") : skeleton()) + (link ? `<a class="btn ghost" href="${esc(link)}" target="_blank" rel="noopener">Open on FOMO</a>` : "");
    h += `<div class="card"><canvas id="disc" width="220" height="220" style="width:220px;margin:4px auto 10px"></canvas>
      <div id="auditVerdict" class="rowx"><div class="t" style="font-weight:700">${a.running ? '<span class="cyan">taking apart...</span>' : a.passed ? '<span class="green">8/8 clean</span>' : '<span class="red">Rejected · ' + esc(a.reason) + "</span>"}</div><div class="sub">${a.holders != null ? a.holders + " holders" : ""}</div></div>
      <ul class="layers" id="layers">${a.layers.map(l => `<li data-n="${l.n}" class="${l.pass === true ? "ok" : l.pass === false ? "bad" : "nc"}"><span class="mk">${l.pass === true ? "✓" : l.pass === false ? "✕" : l.n}</span><span>${esc(l.name)}</span><span class="lv">${esc(l.value)}</span></li>`).join("")}</ul></div>`;
    if (link) h += `<a class="btn fomo" href="${esc(link)}" target="_blank" rel="noopener">Open ${esc(name)} on FOMO</a>`;
    return h;
  }
  function discAnim(a, still) {
    const cv = $("#disc"); if (!cv || !a) return;
    const dpr = devicePixelRatio || 1, S2 = 220; cv.width = S2 * dpr; cv.height = S2 * dpr; const x = cv.getContext("2d"); x.setTransform(dpr, 0, 0, dpr, 0, 0);
    const lis = [...document.querySelectorAll("#layers li")];
    const draw = (upto, beam) => {
      x.clearRect(0, 0, S2, S2); const c = S2 / 2, R = 92;
      a.layers.forEach((l, i) => {
        const a0 = -Math.PI / 2 + i * Math.PI / 4 + 0.04, a1 = a0 + Math.PI / 4 - 0.08;
        const shown = i < upto; x.lineWidth = 16; x.lineCap = "butt";
        x.strokeStyle = !shown ? "#1f242b" : l.pass === true ? "#22c55e" : l.pass === false ? "#ef4444" : "#2a3038";
        if (i === beam) x.strokeStyle = "#22d3ee";
        x.beginPath(); x.arc(c, c, R, a0, a1); x.stroke();
      });
      x.fillStyle = "#f5f7fa"; x.font = "700 30px system-ui"; x.textAlign = "center"; x.textBaseline = "middle";
      const n = Math.min(upto, a.layersChecked); x.fillText(n + "/8", c, c - 6);
      x.fillStyle = "#8a93a0"; x.font = "12px system-ui"; x.fillText("layers", c, c + 18);
    };
    const total = a.layersChecked || 0;
    if (reduced || still || a.running) { draw(a.running ? a.layers.filter(l => l.pass != null).length : total, -1); return; }
    lis.forEach(li => li.style.opacity = ".25");
    let i = 0;
    const step = () => {
      if (!document.body.contains(cv)) return;
      if (i < total) { draw(i, i); lis[i] && (lis[i].classList.add("run"), lis[i].style.opacity = "1");
        setTimeout(() => { lis[i] && lis[i].classList.remove("run"); i++; draw(i, -1); setTimeout(step, 0); }, 350); }
      else setTimeout(() => { draw(total, -1); lis.forEach(li => li.style.opacity = ""); }, 150);
    };
    step();
  }

  function coin(mint) {
    const g = gate(); if (g) return g;
    const c = F(`coin/${mint}.json`), info = coins().get(mint);
    const name = c?.name || info?.name || short(mint), link = c?.coin_url || info?.link;
    let h = `<a class="back" href="javascript:history.back()">‹ Back</a>`;
    if (!c) {
      const sc = info?.scan;
      h += `<div class="card"><div class="sub">${esc(info?.symbol || "")} · ${esc(short(mint))}</div><div class="big" style="font-size:28px">${esc(name)}</div>
        ${sc ? `<div class="sub" style="margin-top:6px">Scanner · ${sc.verdict === "pass" ? '<span class="green">passed</span>' : '<span class="red">' + esc(sc.reason) + "</span>"} · liq $${Math.round(sc.liquidityUsd || 0).toLocaleString()} · ${tm(sc.ts)}</div>` : ""}</div>`;
      h += S.missing.has(`coin/${mint}.json`) ? emptyBox("No chart for this coin", "The desk publishes charts for coins it audits or trades.") : skeleton();
      if (link) h += `<a class="btn fomo" href="${esc(link)}" target="_blank" rel="noopener">Open on FOMO</a>`;
      return h;
    }
    const p = c.position && c.position.mode !== "PAPER" ? c.position : null;
    h += `<div class="card"><div class="rowx"><div><div class="sub">${esc(c.symbol || "")} · ${esc(short(mint))}</div><div class="big" style="font-size:28px">${esc(name)}</div></div>
      <div class="r" style="text-align:right"><div style="font-weight:700;font-size:18px">${price(c.priceUsd)}</div><div class="sub">${c.holders != null ? c.holders + " holders" : ""}</div></div></div>
      <canvas id="coinChart" style="margin-top:10px"></canvas><div id="coinChartEmpty" class="sub hidden" style="padding:24px 0;text-align:center">No price data published yet</div>
      ${c.riskLine ? `<div class="pills"><span class="pill amber">Risk trailing stop ${price(c.riskLine.price)}</span></div>` : ""}</div>`;
    if (p) h += `<div class="card"><div class="rowx"><div><div class="t" style="font-weight:700">${p.status === "closed" ? "Closed" : "Open"} · ${money(p.sizeUsd)}</div><div class="sub">entry ${price(p.entryPrice)} · stop -${p.stopPct}%${p.trailActive ? " · trailing" : ""}</div></div>
      <div class="r ${((p.pnlUsd ?? 0) >= 0 && p.pct >= 0) ? "green" : "red"}" style="font-weight:700">${p.status === "closed" ? money(p.pnlUsd) : pct(p.pct)}</div></div></div>`;
    const au = c.audit, an = c.analyst;
    h += `<div class="grid2">
      <a class="card tap" href="#/audit/${encodeURIComponent(mint)}"><div class="sub">Auditor</div><div style="font-weight:700;margin-top:4px">${au ? (au.passed ? '<span class="green">8/8</span>' : '<span class="red">' + esc(au.reason) + "</span>") : "—"}</div></a>
      <div class="card"><div class="rowx"><div><div class="sub">Analyst</div><div style="font-weight:700;margin-top:4px">${an ? (an.passed ? '<span class="green">pass</span>' : '<span class="red">' + esc(an.failed[0]) + "</span>") : "—"}</div></div>
      <canvas class="ring" data-score="${an ? an.score : ""}" data-min="70"></canvas></div></div></div>`;
    if (link) h += `<a class="btn fomo" href="${esc(link)}" target="_blank" rel="noopener">${p && p.status !== "closed" ? "Sell" : "Open"} ${esc(name)} on FOMO</a>`;
    return h;
  }

  const GROUPS = { scanner: "Scanner", auditor: "Auditor", analyst: "Analyst", executor: "Executor", risk: "Risk", gmgn: "Strat A (GMGN)", a2: "Strat A2.0", desk: "Desk" };
  function account() {
    const g = gate(); if (g) return g;
    const a = F("account.json"), st = F("state.json");
    if (!a) return emptyBox("Account not published yet", "");
    const gm = a.gmgn || st?.gmgn;
    let h = `<h1>Account</h1>`;
    if (gm) h += gmgnWalletCard(gm);
    h += `<div class="card list">
      <div class="row"><div class="grow"><div class="t">FOMO mode</div><div class="s">Change in Telegram: paper | live</div></div><span class="badge ${a.mode === "LIVE" ? "live" : ""}">${esc(a.mode)}</span></div>
      ${a.mode === "PAPER" ? "" : `<div class="row"><div class="grow"><div class="t">FOMO LIVE stack</div><div class="s">Change in Telegram: stack 1240</div></div><div class="r">${money(a.stack)}</div></div>`}
      <a class="row" href="${esc(a.profile_url)}" target="_blank" rel="noopener"><div class="grow"><div class="t">FOMO profile</div><div class="s">@${esc(a.fomoHandle)}</div></div><div class="r cyan">Open ›</div></a>
      <button class="row" id="invite" style="width:100%;text-align:left"><div class="grow"><div class="t">Invite a friend</div><div class="s">10% off FOMO fees through your link</div></div><div class="r cyan">Share ›</div></button>
    </div>`;
    h += pushSection();
    h += `<h1>Agents</h1><div class="card list">${AGENTS.map(n => { const hb = st?.agents?.[n]; return `<div class="row"><div class="grow"><div class="t">${n[0].toUpperCase() + n.slice(1)}</div><div class="s">${hb?.paused ? "paused · resume " : "running · pause "}${n[0].toUpperCase() + n.slice(1)}</div></div><span class="toggle ${hb?.paused ? "" : "on"}" aria-disabled="true"></span></div>`; }).join("")}</div>`;
    const by = {};
    a.settings.filter(s => !/paper/.test(s.key)).forEach(s => { const gk = s.key.split(".")[0]; (by[gk] = by[gk] || []).push(s); });
    Object.keys(GROUPS).forEach(gk => {
      if (!by[gk]) return;
      h += `<h1>${GROUPS[gk]}</h1><div class="card">${by[gk].map(s => {
        const label = esc(s.key.split(".")[1].replace(/_/g, " "));
        const slider = (s.kind === "float" || s.kind === "int") && s.min != null && s.max != null
          ? `<input type="range" disabled min="${s.min}" max="${s.max}" step="any" value="${s.value}" aria-label="${label}">` : "";
        return `<div class="set"><span class="k">${label}</span><span class="v">${esc(s.display)}</span>${slider}${s.min != null ? `<span class="sub" style="grid-column:1/-1">range ${esc(s.min)} to ${esc(s.max)}</span>` : ""}</div>`;
      }).join("")}<div class="hint">Change in Telegram: e.g. set stop to -8%</div></div>`;
    });
    if (a.changeLog?.length) h += `<h1>Changes</h1><div class="card list">${a.changeLog.slice(0, 10).map(c => `<div class="row"><div class="grow"><div class="t">${esc(c.key.split(".")[1].replace(/_/g, " "))}</div><div class="s">${esc(c.source)} · ${tm(c.t)}</div></div><div class="r">${esc(JSON.stringify(c.old))} → ${esc(JSON.stringify(c.new))}</div></div>`).join("")}</div>`;
    h += `<a class="btn ghost" href="${esc(a.SIGNUP_URL)}" target="_blank" rel="noopener">New to FOMO? Sign up</a>`;
    return h;
  }

  // ---------- render
  // t604u: B2.0 off the app while strat_b2.app_visible is false (it keeps running on PAPER in the background)
  function b2Shown() { return gmgnState()?.b2Visible !== false; }
  function render() {
    chrome();
    const r = route();
    const html = r.name === "agents" ? agents() : r.name === "activity" ? activity() : r.name === "account" ? account()
      : r.name === "audit" ? audit(r.arg) : r.name === "coin" ? coin(r.arg)
      : r.name === "paper" ? youngPaper() : r.name === "yca" ? ycAggressive() : r.name === "cpy" ? copyA7() : r.name === "mom" ? momentum() : r.name === "tiktok" ? tiktokStrats() : r.name === "v16v17" ? v16v17() : r.name === "bigwarz" ? bigwarz() : r.name === "stra2" ? (HIDE_V2 ? stratF() : stratA2()) : r.name === "strf" ? stratF() : r.name === "strhd" ? stratF("strat_hd.json", "Hot Dip") : r.name === "strqf" ? quickFlip() : r.name === "stratb2" ? (HIDE_V2 || !b2Shown() ? stratF() : stratB2())
      : (r.name === "scores" || r.name === "scanner" || r.name === "alive") ? scores()
      : r.name === "strata" ? stratA()
      : wallet();
    // same view re-rendered by a poll (every ~2s on the live source): keep what the user opened, don't replay animations
    const same = render._route === r.name + "/" + (r.arg || ""); render._route = r.name + "/" + (r.arg || "");
    const rowKey = (el, i) => (el.dataset.mint || "") + "#" + i;
    const openRows = same ? new Set([...V.querySelectorAll(".score-row")].map((el, i) => el.classList.contains("open") ? rowKey(el, i) : null).filter(Boolean)) : null;
    const closedRows = same ? new Set([...V.querySelectorAll(".score-row")].map((el, i) => el.classList.contains("open") ? null : rowKey(el, i)).filter(Boolean)) : null;
    const openDet = same ? [...V.querySelectorAll("details")].map(d => d.open) : null;
    V.innerHTML = html;
    chrome();
    document.querySelectorAll(".score-row").forEach((el, i) => {
      if (same) { const k = rowKey(el, i); if (openRows.has(k)) el.classList.add("open"); else if (closedRows.has(k)) el.classList.remove("open"); }
      el.addEventListener("click", e => { if (e.target.closest("a")) return; el.classList.toggle("open"); });
    });
    if (same) V.querySelectorAll("details").forEach((d, i) => { if (openDet[i] != null) d.open = openDet[i]; });
    // post-render drawing
    const ch = F("chart.json"), st = F("state.json");
    const hc = $("#homeChart");
    if (hc && ch) {
      const marks = (ch.trades || []).flatMap(t => [{ t: t.openedAt, color: "#22d3ee" }].concat(t.closedAt ? [{ t: t.closedAt, color: (t.pnlUsd ?? 0) >= 0 ? "#22c55e" : "#ef4444" }] : []));
      const ok = Charts.line(hc, ch.points, { start: st?.startBalance, marks });
      if (!ok) { hc.classList.add("hidden"); $("#homeChartEmpty").classList.remove("hidden"); }
    }
    const cc = $("#coinChart"), cr = route();
    if (cc) { const c = F(`coin/${cr.arg}.json`); const ok = c && Charts.candles(cc, c.candles, { riskLine: c.riskLine?.price, marks: c.marks });
      if (!ok) { cc.classList.add("hidden"); $("#coinChartEmpty").classList.remove("hidden"); } }
    document.querySelectorAll("canvas.ring").forEach(cv => Charts.ring(cv, cv.dataset.score === "" ? null : +cv.dataset.score, +cv.dataset.min, 56));
    document.querySelectorAll(".bar>i").forEach(i => { const v = i.dataset.fill; if (same) { i.style.transition = "none"; i.style.width = v + "%"; } else requestAnimationFrame(() => i.style.width = v + "%"); });
    if (cr.name === "audit") { const a = F(`audit/${cr.arg}.json`); const key2 = a && (cr.arg + a.ts);
      if (a) { const fresh = render._audit !== key2; render._audit = key2; discAnim(a, !fresh); } }
    else render._audit = null;
    bindPush();
    const inv = $("#invite");
    if (inv) inv.onclick = async () => {
      const url = F("account.json")?.SIGNUP_URL; if (!url) return;
      try { if (navigator.share) { await navigator.share({ title: "FOMO", text: "New to FOMO? 10% off fees with my link", url }); return; } } catch (e) { if (e.name === "AbortError") return; }
      try { await navigator.clipboard.writeText(url); inv.querySelector(".r").textContent = "Copied ✓"; } catch (e) { prompt("Copy your invite link", url); }
    };
  }

  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("sw.js").catch(() => {});
    navigator.serviceWorker.addEventListener("message", e => { const n = e.data && e.data.nav; if (typeof n === "string" && n.startsWith("#/")) location.hash = n; });
  }
  refreshSub().then(() => { render(); pushResync(); });
  render(); poll();
})();
