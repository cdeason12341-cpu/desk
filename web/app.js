/* Grok Bot desk app (Plan B, read-only). Decrypts the desk's published JSON with WebCrypto.
   Never builds FOMO URLs: every link comes from coin_url / link / profile_url / SIGNUP_URL in the data. */
(function () {
  "use strict";
  const POLL_S = 30, LIVE_POLL_S = 15, SALT = "grok-bot-desk/v1/salt", ITER = 200000;
  // DECISION 223: clean slate. Only Wallet, Activity and Account remain; strategy tabs and their data files are gone.
  const CORE = ["state.json", "chart.json", "activity.json", "account.json", "trades.json"];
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
    const pcatShow = { trades: true, alerts: true };   // DECISION 223: no strategy-specific toggles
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
  // DECISION 223: only the files the kept tabs use
  const LIGHT = CORE;
  async function liveBearer() {
    if (L.bearerFor !== TOKEN()) {
      const h = new Uint8Array(await crypto.subtle.digest("SHA-256", enc.encode("grok-bot-desk/v1/live:" + TOKEN())));
      L.bearer = Array.from(h, b => b.toString(16).padStart(2, "0")).join(""); L.bearerFor = TOKEN();
    }
    return L.bearer;
  }
  async function fetchLive(view, coin) {
    const want = LIGHT;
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
  // DECISION 223 (owner t1162s4636): strategy and Agents tabs removed. Any other route (old links, notifications) opens Wallet.
  const ROUTES = { wallet: 1, activity: 1, account: 1, coin: 1, audit: 1 };
  const LIVE_HASH = { wallet: 1 };   // 15s polls: wallet stays fresh
  function applyAlias() {
    const name = location.hash.replace(/^#\/?/, "").split("/")[0];
    if (!name || ROUTES[name] === 1) return;
    history.replaceState(null, "", location.pathname + location.search + "#/wallet");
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
  function chrome() {
    const st = F("state.json"), gm = gmgnState();
    const b = $("#modeBadge");
    if (gm && gm.halted) { b.classList.remove("hidden"); b.textContent = "TRADING OFF"; b.classList.remove("live"); }
    else if (st) { b.classList.remove("hidden"); b.textContent = st.mode; b.classList.toggle("live", st.mode === "LIVE"); }
    else b.classList.add("hidden");
    const act = F("activity.json"); const seen = +(localStorage.getItem("desk.seen") || 0);
    const top = act && act.items && act.items[0] ? act.items[0].id : 0;
    $("#bellDot").classList.toggle("hidden", !(top > seen));
    const r = route().name;
    const on = { wallet: r === "wallet" || r === "coin" || r === "audit" };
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
    const gm = gmgnState() || {};
    (gm.open || []).concat(gm.liveOrders || [], gm.orders || []).forEach(o => o && add(o.mint, o.name, o.symbol, o.link));
    (F("state.json")?.positions || []).forEach(p => add(p.mint, p.name, p.symbol, p.link));
    (F("activity.json")?.items || []).forEach(a => add(a.mint, null, null, a.link));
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

  function gmgnWalletCard(gm) {
    if (!gm) return "";
    const usd = gm.usd != null ? money(gm.usd) : "USD —";
    const when = gm.updatedAt ? ` · updated ${tm(gm.updatedAt)}` : "";
    return `<div class="card real"><div class="rowx"><div class="sub">Real wallet</div><div class="pills" style="margin:0">${gm.halted ? '<span class="badge">TRADING OFF</span>' : '<span class="badge live">LIVE</span>'}</div></div>
      <div class="big">${solAmt(gm.sol)}</div>
      <div class="sub">${usd} · ${esc(gm.walletShort || short(gm.wallet))}${when} · ${gm.reserveSol} SOL kept for fees</div></div>`;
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
  // DECISION 83 / 223: the big number is today's real profit (resets 8 AM CT); the all-time total sits in small print beside it.
  function profitCard(p) {
    if (!p) return "";
    const t = p.today || {}, all = p.all || {}, v = t.netUsd ?? 0;
    return `<div class="card real"><div class="sub">Real profit today</div>
      <div class="pnlrow"><div class="big ${v >= 0 ? "green" : "red"}">${money(v)}</div><div class="pnltotal">All time ${money(all.netUsd ?? 0)}</div></div>
      <div class="sub">${t.trades || 0} closed · ${t.wins || 0}W ${t.losses || 0}L · resets 8 AM CT</div>
      <div class="sub" style="font-size:11px">All time: ${all.trades || 0} closed real trades</div></div>`;
  }
  function wallet() {
    const g = gate(); if (g) return g;
    const gm = gmgnState();
    let h = pushBanner() + `<h1>Main wallet</h1>`;
    if (!gm) return h + emptyBox("Wallet hasn't published yet", "It shows up after the desk's next publish.");
    const usd = gm.usd != null ? money(gm.usd) : "USD —";
    h += `<div class="card real"><div class="rowx"><div class="sub">Main wallet</div><div class="pills" style="margin:0">${gm.halted ? '<span class="badge">TRADING OFF</span>' : '<span class="badge live">LIVE</span>'}</div></div>
      <div class="big">${solAmt(gm.sol)}</div>
      <div class="sub">${usd}${gm.solUsd ? " · 1 SOL = " + money(gm.solUsd) : ""} · ${esc(gm.walletShort || short(gm.wallet))}${gm.updatedAt ? " · updated " + tm(gm.updatedAt) : ""}</div>
      <div class="pills"><span class="pill">${gm.reserveSol} SOL kept for fees</span></div></div>`;
    h += profitCard(F("trades.json")?.desk);
    // Owner t984u: Open positions is live trades only. Frozen bags (sell_frozen) are not listed.
    const bags = (gm.open || []).filter(o => o && o.mode === "LIVE" && !String(o.exits?.repair || "").includes("sell_frozen"));
    if (bags.length) h += `<h1>Open positions</h1><div class="card list">${bags.map(gmgnPosRow).join("")}</div>`;
    return h + `<div class="hint">${gm.halted ? "Live trading is off. No new buys." : "No strategies are shown in this app."} This app is read-only.</div>`;
  }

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
    if (!items.length) return `<h1>Activity</h1>` + emptyBox("Nothing yet tonight", "Buys, sells, stops and rejects show up here.");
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
    let h = `<a class="back" href="#/coin/${encodeURIComponent(mint)}">‹ Back</a><h1>Auditor · ${esc(name)}</h1>`;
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

  const GROUPS = { desk: "Desk" };   // DECISION 223: strategy and agent settings are no longer shown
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
    const by = {};
    a.settings.filter(s => !/paper/.test(s.key)).forEach(s => { const gk = s.key.split(".")[0]; (by[gk] = by[gk] || []).push(s); });
    Object.keys(GROUPS).forEach(gk => {
      if (!by[gk]) return;
      h += `<h1>${GROUPS[gk]}</h1><div class="card">${by[gk].map(s => {
        const label = esc(s.key.split(".")[1].replace(/_/g, " "));
        const slider = (s.kind === "float" || s.kind === "int") && s.min != null && s.max != null
          ? `<input type="range" disabled min="${s.min}" max="${s.max}" step="any" value="${s.value}" aria-label="${label}">` : "";
        return `<div class="set"><span class="k">${label}</span><span class="v">${esc(s.display)}</span>${slider}${s.min != null ? `<span class="sub" style="grid-column:1/-1">range ${esc(s.min)} to ${esc(s.max)}</span>` : ""}</div>`;
      }).join("")}<div class="hint">Change in Telegram: e.g. set publish heartbeat 180</div></div>`;
    });
    if (a.changeLog?.length) h += `<h1>Changes</h1><div class="card list">${a.changeLog.slice(0, 10).map(c => `<div class="row"><div class="grow"><div class="t">${esc(c.key.split(".")[1].replace(/_/g, " "))}</div><div class="s">${esc(c.source)} · ${tm(c.t)}</div></div><div class="r">${esc(JSON.stringify(c.old))} → ${esc(JSON.stringify(c.new))}</div></div>`).join("")}</div>`;
    h += `<a class="btn ghost" href="${esc(a.SIGNUP_URL)}" target="_blank" rel="noopener">New to FOMO? Sign up</a>`;
    return h;
  }

  // ---------- render
  function render() {
    chrome();
    const r = route();
    const html = r.name === "activity" ? activity() : r.name === "account" ? account()
      : r.name === "audit" ? audit(r.arg) : r.name === "coin" ? coin(r.arg)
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
