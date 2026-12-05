/* TaxHarvest web app (main thread).
 *
 * Privacy model: the user's files are read in a Web Worker (worker.js) inside this
 * browser. Only the anonymous payload (opaque ids, dates, units, costs, prices) is
 * sent to the TaxHarvest API. Names, PANs, folios and files never leave the device.
 * No innerHTML anywhere: every node is built with the DOM API (Trusted Types on).
 */
"use strict";

// ---------- config ----------
const WORKER_URL = "worker.js";
const RULES = { version: "fy2026-27.r1", sellBy: "2027-03-26", fyEnd: "2027-03-31", stockStop: "2027-03-30" };
const API = (
  new URLSearchParams(location.search).get("api") ||
  (document.querySelector('meta[name="th-api"]') || {}).content ||
  ""
).replace(/\/$/, "");
const API_BASE = API || location.origin;
const API_ORIGIN = new URL(API_BASE).origin;
const SESSION_KEY = "th_session";
const MAX_PEOPLE = 3;
const LABELS = ["Self", "Spouse", "HUF", "Parent", "Other"];
const STEPS = [
  ["guide", "Get files"],
  ["upload", "Upload"],
  ["questions", "Questions"],
  ["check", "Check"],
  ["result", "Result"],
];
const VENUES = {
  ZERODHA_KITE: ["Zerodha Kite", "Sell on Kite (Holdings → Exit)."],
  ZERODHA_COIN: ["Zerodha Coin", "Redeem on Coin."],
  MF_FOLIO: ["Mutual funds", "Redeem on your MF app, MFCentral or the AMC website."],
  OTHER_BROKER: ["Other broker", "Sell on your broker's app."],
};
const REASONS = {
  HISTORY_INCOMPLETE: "History starts mid-way. Download your statement from your first purchase.",
  BONUS_OR_SPLIT_CHECK: "Bonus or split found. Check the buy price before selling.",
  PRICE_MISSING: "No current price. Enter today's price below.",
  NOT_EQUITY: "Not an equity fund or share (outside this tool).",
};
const SAMPLE_FILES = [
  ["self_cas_sample.json", 0],
  ["self_stocks.csv", 0],
  ["spouse_stocks.csv", 1],
];
const SAMPLE_PRICES = { INE155A01022: "900", INE040A01034: "1600", INE758T01015: "250" };

// ---------- state ----------
let nextId = 1;
const state = {
  step: "landing",
  files: [], // {id, name, size, file|bytes, status, kind, pans, path, counts, owner, error, password}
  people: [], // {id, label, pan, inputs}
  prices: {},
  build: null,
  teaser: null,
  plan: null,
  done: new Set(),
  filter: "all",
  sample: false,
  sentBytes: 0,
  busy: "",
  error: "",
  engine: "loading", // loading | ready | failed
  session: loadSession(), // {token, email, expires_at} from Google sign-in
  me: null, // {email, season, subscription}
};

function loadSession() {
  try {
    const s = JSON.parse(localStorage.getItem(SESSION_KEY) || "null");
    if (s && s.token && new Date(s.expires_at) > new Date()) return s;
  } catch (e) {
    /* ignore */
  }
  localStorage.removeItem(SESSION_KEY);
  return null;
}

function saveSession(s) {
  state.session = s;
  if (s) localStorage.setItem(SESSION_KEY, JSON.stringify(s));
  else localStorage.removeItem(SESSION_KEY);
}

// ---------- tiny DOM helpers ----------
const $ = (sel, root = document) => root.querySelector(sel);

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") node.className = v;
    else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2), v);
    else if (k === "value") node.value = v;
    else if (k === "checked") node.checked = !!v;
    else node.setAttribute(k, v === true ? "" : String(v));
  }
  for (const c of children.flat(Infinity)) {
    if (c === null || c === undefined || c === false) continue;
    node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return node;
}

const inrFmt = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });
const rupees = (paise) => `₹${inrFmt.format(Math.round((paise || 0) / 100))}`;
const absRupees = (paise) => rupees(Math.abs(paise || 0));
const dateFmt = new Intl.DateTimeFormat("en-IN", { weekday: "short", day: "numeric", month: "short", timeZone: "UTC" });
const niceDate = (iso) => (iso ? dateFmt.format(new Date(`${iso}T00:00:00Z`)) : "");
const maskPan = (pan) => (pan && pan.length === 10 ? `${pan.slice(0, 3)}xx${pan.slice(5, 9)}${pan[9]}` : "No PAN in files");

function todayIso() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function daysBetween(a, b) {
  return Math.round((new Date(`${b}T00:00:00Z`) - new Date(`${a}T00:00:00Z`)) / 86400000);
}

// ---------- worker ----------
const tt = window.trustedTypes
  ? window.trustedTypes.createPolicy("th", {
      createScriptURL: (u) => {
        if (/^worker\.js(\?v=[0-9a-f]+)?$/.test(u)) return u;
        throw new Error("blocked script URL");
      },
    })
  : null;
const worker = new Worker(tt ? tt.createScriptURL(WORKER_URL) : WORKER_URL);
const pending = new Map();
let msgId = 0;

worker.onmessage = (ev) => {
  const msg = ev.data || {};
  if (msg.type === "progress") {
    setBusy(msg.message);
    return;
  }
  const p = pending.get(msg.id);
  if (!p) return;
  pending.delete(msg.id);
  if (msg.ok) p.resolve(msg.result);
  else p.reject(new Error(msg.error));
};

function ask(type, data, transfer = []) {
  return new Promise((resolve, reject) => {
    const id = ++msgId;
    pending.set(id, { resolve, reject });
    worker.postMessage({ id, type, data }, transfer);
  });
}

// ---------- API ----------
async function api(path, body, { method = "POST" } = {}) {
  const json = body === undefined ? undefined : JSON.stringify(body);
  const headers = { "X-Requested-With": "th-app" };
  if (json !== undefined) headers["Content-Type"] = "application/json";
  if (state.session) headers.Authorization = `Bearer ${state.session.token}`;
  let resp;
  try {
    resp = await fetch(`${API}${path}`, { method, credentials: "omit", headers, body: json });
  } catch (e) {
    throw new Error("Can't reach the TaxHarvest server. Check your connection and try again.");
  }
  if (json) state.sentBytes += json.length;
  const data = await resp.json().catch(() => ({}));
  if (resp.ok) return { ...data, _status: resp.status };
  const code = data.code || `HTTP_${resp.status}`;
  if (code === "SIGN_IN_REQUIRED") {
    saveSession(null);
    state.me = null;
  }
  const messages = {
    RULES_VERSION_MISMATCH: "We've updated the tax rules. Reload the page; your files stay on your device.",
    SEASON_ENDED: "FY 2026–27 has ended. Plans for the next year open in January.",
    RATE_LIMITED: "Too many tries in a short time. Wait a few minutes and try again.",
    ENGINE_TIMEOUT: "Your portfolio took too long to plan. Try again, or remove some files.",
    INVALID_PAYLOAD: "Some data in your files couldn't be used. Check the 'Needs attention' list.",
    SIGN_IN_REQUIRED: "Your sign-in has expired. Please sign in again.",
    BAD_CODE: "That access code isn't valid.",
    AUTH_NOT_CONFIGURED: "Google sign-in isn't set up on the server yet.",
  };
  const err = new Error(messages[code] || data.title || `Server error (${resp.status}).`);
  err.code = code;
  throw err;
}

async function sha256b64url(text) {
  const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  let s = "";
  for (const b of new Uint8Array(buf)) s += String.fromCharCode(b);
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

// ---------- state helpers ----------
function setBusy(msg) {
  state.busy = msg || "";
  const b = $("#busy");
  if (b) {
    b.textContent = state.busy;
    b.hidden = !state.busy;
  }
}

function fail(e) {
  state.error = String((e && e.message) || e || "");
  setBusy("");
  render();
}

function go(step) {
  state.step = step;
  state.error = "";
  render();
  window.scrollTo({ top: 0 });
}

function newPerson(pan = "") {
  const used = new Set(state.people.map((p) => p.label));
  const label = LABELS.find((l) => !used.has(l)) || "Other";
  const person = {
    id: nextId++,
    label,
    pan,
    inputs: { resident: true, income: "0", bfStcl: "", bfLtcl: "", otherSt: "", otherLt: "", lowIncome: false },
  };
  state.people.push(person);
  return person;
}

function ensureSelf() {
  if (!state.people.length) newPerson("");
  return state.people[0];
}

function filesOf(person) {
  return state.files.filter((f) => f.status === "ok" && f.owner === person.id);
}

// ---------- file handling ----------
async function addFiles(fileList) {
  state.error = "";
  for (const file of fileList) {
    if (file.size > 20 * 1024 * 1024) {
      state.files.push({ id: `f${nextId++}`, name: file.name, size: file.size, status: "error", error: "Larger than 20 MB." });
      continue;
    }
    if (state.files.some((f) => f.name === file.name && f.size === file.size && f.status !== "error")) {
      toast(`${file.name} is already added.`);
      continue;
    }
    const entry = { id: `f${nextId++}`, name: file.name, size: file.size, file, status: "reading" };
    state.files.push(entry);
    if (/\.pdf$/i.test(file.name)) entry.status = "password";
  }
  render();
  await detectPending();
}

async function detectPending() {
  const todo = state.files.filter((f) => f.status === "reading");
  if (!todo.length) return;
  setBusy("Reading your files on this device…");
  try {
    const payload = [];
    const transfer = [];
    for (const f of todo) {
      const bytes = f.bytes ? f.bytes.slice(0) : await f.file.arrayBuffer();
      payload.push({ id: f.id, name: f.name, bytes, password: f.password || null });
      transfer.push(bytes);
    }
    const res = await ask("detect", { files: payload }, transfer);
    for (const r of res.files) applyDetect(r);
  } catch (e) {
    for (const f of todo) {
      f.status = "error";
      f.error = String(e.message || e);
    }
  }
  for (const f of todo) delete f.password; // the CAS is cached as JSON; the password is no longer needed
  setBusy("");
  render();
}

function applyDetect(r) {
  const f = state.files.find((x) => x.id === r.id);
  if (!f) return;
  if (!r.ok) {
    f.status = r.code === "PASSWORD" ? "password" : "error";
    f.error = r.code === "PASSWORD" ? "That password didn't open the file. It's the one you set when requesting the CAS." : r.error;
    return;
  }
  if (r.kind === "CAS" && r.cas_type && r.cas_type !== "DETAILED") {
    f.status = "error";
    f.error = "This is a Summary statement. We need the Detailed one (see 'Get files').";
    return;
  }
  f.status = "ok";
  f.kind = r.kind;
  f.path = r.path;
  f.pans = r.pans || [];
  f.counts = r.kind === "CAS" ? `${r.schemes} funds, ${r.transactions} transactions` : `${r.transactions} trades`;
  if (f.pans.length) {
    const pan = f.pans[0];
    let person = state.people.find((p) => p.pan === pan);
    if (!person) {
      const blank = state.people.find((p) => !p.pan && !filesOf(p).length);
      if (blank) {
        blank.pan = pan;
        person = blank;
      } else if (state.people.length < MAX_PEOPLE) {
        person = newPerson(pan);
      } else {
        f.status = "error";
        f.error = "Up to 3 people per household in this version.";
        return;
      }
    }
    f.owner = person.id;
    if (f.pans.length > 1) toast(`${f.name} has more than one PAN; we used the first one.`);
  } else {
    f.owner = f.ownerHint !== undefined && state.people[f.ownerHint] ? state.people[f.ownerHint].id : ensureSelf().id;
  }
}

function removeFile(id) {
  state.files = state.files.filter((f) => f.id !== id);
  state.people = state.people.filter((p, i) => i === 0 || p.pan || state.files.some((f) => f.owner === p.id));
  render();
}

async function loadSample() {
  state.sample = true;
  state.files = [];
  state.people = [];
  state.prices = { ...SAMPLE_PRICES };
  const self = newPerson("");
  const spouse = newPerson("");
  void self;
  void spouse;
  go("upload");
  setBusy("Loading the sample family…");
  try {
    for (const [name, owner] of SAMPLE_FILES) {
      const resp = await fetch(`examples/${name}`);
      if (!resp.ok) throw new Error(`Couldn't load sample file ${name}.`);
      const bytes = await resp.arrayBuffer();
      state.files.push({ id: `f${nextId++}`, name, size: bytes.byteLength, bytes, status: "reading", ownerHint: owner });
    }
    await detectPending();
  } catch (e) {
    fail(e);
  }
}

// ---------- building and planning ----------
async function buildPayload() {
  const members = state.people
    .filter((p) => filesOf(p).length)
    .map((p) => ({
      label: p.label,
      pan: p.pan,
      files: filesOf(p).map((f) => f.path),
      surcharge: p.inputs.income,
      bf_stcl: p.inputs.bfStcl,
      bf_ltcl: p.inputs.bfLtcl,
      other_st: p.inputs.otherSt,
      other_lt: p.inputs.otherLt,
    }));
  if (!members.length) throw new Error("Add at least one file.");
  const today = todayIso();
  const res = await ask("build", { request: { members, as_of: today, execution_date: today, prices: state.prices } });
  if (!res.ok) throw new Error(res.error);
  // Keep the slot -> person mapping for labels later.
  res.slots = members.map((m) => m.label);
  res.pans = members.map((m, i) => m.pan || `PERSON${i + 1}`);
  state.build = res;
  state.teaser = null;
  state.plan = null;
}

async function runCheck() {
  setBusy("Preparing your data…");
  try {
    await buildPayload();
    setBusy("");
    go("check");
  } catch (e) {
    fail(e);
  }
}

async function runTeaser() {
  setBusy(apiAwake ? "Finding your tax benefit…" : "Waking up the server and finding your tax benefit (can take up to a minute the first time)…");
  try {
    state.teaser = await api("/v1/plans/teaser", state.build.payload);
    setBusy("");
    go("result");
  } catch (e) {
    fail(e);
  }
}

function randomId() {
  const b = crypto.getRandomValues(new Uint8Array(32));
  let str = "";
  for (const x of b) str += String.fromCharCode(x);
  return btoa(str).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

// Sign in with Google. The popup runs the OAuth flow on the API origin; we poll
// /v1/auth/claim with a one-time id (Google's pages can cut the popup off from
// window.opener, so we don't rely on postMessage).
async function signIn() {
  if (apiAuth === false) throw new Error("Google sign-in isn't set up on the server yet.");
  const handoff = randomId();
  const url = `${API_BASE}/v1/auth/google/start?origin=${encodeURIComponent(location.origin)}&handoff=${handoff}`;
  const popup = window.open(url, "th-signin", "width=480,height=640");
  if (!popup) throw new Error("Your browser blocked the sign-in window. Allow pop-ups for this site and try again.");
  const wait = $("#signin-wait");
  let cancelled = false;
  $("#signin-cancel").onclick = () => { cancelled = true; };
  let nudge = null;
  const onMessage = (ev) => {
    if (ev.origin === API_ORIGIN && ev.data && (ev.data.type === "th-auth-ready" || ev.data.type === "th-auth-error")) nudge = ev.data;
  };
  window.addEventListener("message", onMessage);
  wait.showModal();
  try {
    const deadline = Date.now() + 5 * 60 * 1000;
    while (!cancelled && Date.now() < deadline) {
      if (nudge && nudge.type === "th-auth-error") throw new Error(nudge.message || "Sign-in failed.");
      const res = await api("/v1/auth/claim", { handoff });
      if (res.status === "ok") {
        saveSession({ token: res.token, email: res.email, expires_at: res.expires_at });
        state.me = { email: res.email, season: res.season, subscription: res.subscription };
        toast(`Signed in as ${res.email}`);
        return true;
      }
      await new Promise((r) => setTimeout(r, nudge ? 200 : 1500));
    }
    throw new Error(cancelled ? "Sign-in cancelled." : "Sign-in timed out. Please try again.");
  } finally {
    window.removeEventListener("message", onMessage);
    wait.close();
    try { popup.close(); } catch (e) { /* cut off by COOP */ }
  }
}

async function signInClicked() {
  try {
    await signIn();
    render();
  } catch (e) {
    fail(e);
  }
}

async function signOut() {
  try { await api("/v1/auth/logout", {}); } catch (e) { /* ignore */ }
  saveSession(null);
  state.me = null;
  if (state.step === "plan") { state.plan = null; state.step = "result"; }
  render();
}

async function refreshMe() {
  if (!state.session) return null;
  try {
    state.me = await api("/v1/me", undefined, { method: "GET" });
  } catch (e) {
    state.me = null;
  }
  render();
  return state.me;
}

const passActive = () => !!(state.me && state.me.subscription && state.me.subscription.status === "active");

function askAccessCode() {
  // Payments arrive next; until then a shared access code activates the season pass.
  return new Promise((resolve) => {
    const d = $("#code-dialog");
    const input = $("#code-input");
    const err = $("#code-error");
    input.value = "";
    err.textContent = "";
    $("#code-ok").onclick = async (e) => {
      e.preventDefault();
      try {
        state.me = await api("/v1/subscriptions/redeem", { code: input.value.trim() });
        d.close();
        resolve(true);
      } catch (ex) {
        err.textContent = ex.message;
      }
    };
    $("#code-cancel").onclick = () => { d.close(); resolve(false); };
    d.showModal();
    input.focus();
  });
}

const paise2 = (p) => `₹${(p / 100).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

// Choose how to activate the season pass: pay with Razorpay, or an access code.
function askHowToUnlock() {
  return new Promise((resolve) => {
    const d = $("#pay-dialog");
    const price = (state.me && state.me.price) || { base_paise: 99900, gst_paise: 17982, total_paise: 117882, payments: false };
    $("#pay-breakup").textContent = `${paise2(price.base_paise)} + ${paise2(price.gst_paise)} GST = ${paise2(price.total_paise)}`;
    const payBtn = $("#pay-go");
    payBtn.textContent = `Pay ${paise2(price.total_paise)}`;
    payBtn.disabled = !price.payments;
    $("#pay-unavailable").hidden = !!price.payments;
    payBtn.onclick = () => { d.close(); resolve("pay"); };
    $("#pay-code").onclick = () => { d.close(); resolve("code"); };
    $("#pay-cancel").onclick = () => { d.close(); resolve(null); };
    d.showModal();
  });
}

// Razorpay runs in a popup on the API origin (never on this page). We poll /v1/me
// until the server has recorded the payment (verify call or webhook).
async function pay() {
  const order = await api("/v1/checkout/orders", {});
  const popup = window.open(`${order.checkout_url}?origin=${encodeURIComponent(location.origin)}`, "th-pay", "width=520,height=720");
  if (!popup) throw new Error("Your browser blocked the payment window. Allow pop-ups for this site and try again.");
  const wait = $("#pay-wait");
  let cancelled = false;
  let nudged = false;
  $("#pay-wait-cancel").onclick = () => { cancelled = true; };
  const onMessage = (ev) => { if (ev.origin === API_ORIGIN && ev.data && ev.data.type === "th-paid") nudged = true; };
  window.addEventListener("message", onMessage);
  wait.showModal();
  try {
    const deadline = Date.now() + 15 * 60 * 1000;
    while (!cancelled && Date.now() < deadline) {
      await new Promise((r) => setTimeout(r, nudged ? 500 : 2500));
      state.me = await api("/v1/me", undefined, { method: "GET" });
      if (passActive()) {
        toast("Payment received. Your season pass is active.");
        return true;
      }
    }
    return false;
  } finally {
    window.removeEventListener("message", onMessage);
    wait.close();
  }
}

async function unlock() {
  try {
    if (!state.session) await signIn();
    if (!state.me) await refreshMe();
    if (!passActive()) {
      const how = await askHowToUnlock();
      if (!how) return;
      const ok = how === "pay" ? await pay() : await askAccessCode();
      if (!ok) {
        render();
        return;
      }
    }
    setBusy("Building your exact plan…");
    const body = JSON.parse(JSON.stringify(state.build.payload));
    for (const p of body.pans) p.pan_hash = await sha256b64url(`taxharvest:${state.build.pans[p.slot - 1]}`);
    state.plan = await api("/v1/plans/full", body);
    state.done = new Set();
    setBusy("");
    go("plan");
  } catch (e) {
    fail(e);
  }
}

// ---------- shared UI ----------
function toast(msg) {
  const t = el("div", { class: "toast", role: "status" }, msg);
  document.body.append(t);
  setTimeout(() => t.remove(), 3500);
}

function button(label, onclick, cls = "primary", extra = {}) {
  return el("button", { type: "button", class: cls, onclick, ...extra }, label);
}

function stepper() {
  const idx = STEPS.findIndex(([k]) => k === state.step);
  if (idx < 0) return null;
  return el(
    "ol",
    { class: "stepper", "aria-label": `Step ${idx + 1} of ${STEPS.length}` },
    STEPS.map(([k, label], i) =>
      el("li", { class: i < idx ? "done" : i === idx ? "current" : "", "aria-current": i === idx ? "step" : null }, label)
    )
  );
}

function errorBox() {
  return state.error ? el("div", { class: "alert error", role: "alert" }, state.error) : null;
}

function navRow(back, next, nextLabel, nextDisabled = false) {
  return el(
    "div",
    { class: "nav-row" },
    back ? button("← Back", back, "ghost") : el("span"),
    next ? button(nextLabel, next, "primary", { disabled: nextDisabled || !!state.busy }) : null
  );
}

// ---------- screens ----------
function landing() {
  return el(
    "section",
    { class: "landing" },
    el("h1", {}, "Cut your tax on stocks and mutual funds before 31 March."),
    el(
      "p",
      { class: "lead" },
      "Upload your statements. We find exactly what to sell and when, across Zerodha and all your mutual funds."
    ),
    el(
      "div",
      { class: "cta-row" },
      button("Check my portfolio – free", () => go("guide")),
      button("▶ See a sample result", loadSample, "ghost", { disabled: state.engine !== "ready" })
    ),
    el(
      "ul",
      { class: "trust" },
      el("li", {}, "🔒 Your files never leave your device"),
      el("li", {}, "⏱ About 5 minutes"),
      el("li", {}, "₹0 to check")
    ),
    el(
      "div",
      { class: "cards3" },
      el("div", { class: "card" }, el("h3", {}, "① Download 2 files"), el("p", {}, "Your mutual fund statement (CAS) and your Zerodha tradebook.")),
      el("div", { class: "card" }, el("h3", {}, "② Drop them here"), el("p", {}, "They're read on this device. Only anonymous numbers are sent to plan.")),
      el("div", { class: "card" }, el("h3", {}, "③ See your benefit"), el("p", {}, "Free. Pay ₹999 + GST only if you want the exact plan."))
    ),
    el(
      "div",
      { class: "card" },
      el("h3", {}, "What we catch that others miss"),
      el(
        "ul",
        {},
        el("li", {}, "Gains on Zerodha and losses in mutual funds, matched together"),
        el("li", {}, "SIP lots where the exit fee is bigger than the tax saved"),
        el("li", {}, "Your ₹1.25L tax-free limit, for you and your family")
      )
    )
  );
}

function guide() {
  const tab = state.guideTab || "mf";
  const tabs = [
    ["mf", "Mutual funds"],
    ["zerodha", "Zerodha"],
    ["other", "Other broker"],
  ];
  const bodies = {
    mf: [
      el("p", { class: "lead" }, "One file covers ALL your mutual funds, bought on any app."),
      el(
        "ol",
        { class: "steps" },
        el("li", {}, "Open camsonline.com → Statements → CAS (or MFCentral)."),
        el("li", {}, "Choose ", el("strong", {}, "Detailed"), " and period ", el("strong", {}, "Since inception"), ". This matters."),
        el("li", {}, "Set a password you'll remember."),
        el("li", {}, "The PDF arrives by email in about 5 minutes.")
      ),
      el("p", { class: "note" }, "ⓘ Funds bought on Zerodha Coin aren't in this file. Add them from the Zerodha tab."),
      el("a", { class: "button ghost", href: "https://www.camsonline.com/Investors/Statements/Consolidated-Account-Statement", target: "_blank", rel: "noopener noreferrer" }, "Open CAMS ↗"),
    ],
    zerodha: [
      el(
        "ol",
        { class: "steps" },
        el("li", {}, "Open console.zerodha.com → Reports → Tradebook."),
        el("li", {}, "Segment Equity; download every year from your first trade (one CSV per year is fine)."),
        el("li", {}, "For Coin mutual funds, download the MF tradebook the same way.")
      ),
      el("p", { class: "note" }, "ⓘ Tradebooks don't include today's prices. You'll enter current prices for your stocks in the Check step."),
    ],
    other: [
      el("p", {}, "Use our CSV layout: date, instrument_id, name, asset_type, side, units, price."),
      el("p", { class: "mono" }, "2026-03-02,INE155A01022,Tata Motors,stock,BUY,300,1000"),
      el("p", { class: "note" }, "asset_type is stock or equity_mf. Include every buy and sell since your first purchase."),
    ],
  };
  return el(
    "section",
    {},
    el("div", { class: "head-row" }, el("h2", {}, "Get your files"), button("Have them? Skip →", () => go("upload"), "link")),
    el(
      "div",
      { class: "tabs", role: "tablist" },
      tabs.map(([k, label]) =>
        el("button", { type: "button", role: "tab", "aria-selected": String(k === tab), class: k === tab ? "tab active" : "tab", onclick: () => { state.guideTab = k; render(); } }, label)
      )
    ),
    el("div", { class: "card" }, bodies[tab]),
    navRow(() => go("landing"), () => go("upload"), "I have my files →")
  );
}

function upload() {
  const input = el("input", { type: "file", multiple: true, accept: ".pdf,.csv,.json", class: "visually-hidden", id: "file-input" });
  input.addEventListener("change", () => {
    addFiles([...input.files]);
    input.value = "";
  });
  const drop = el(
    "div",
    { class: "dropzone", tabindex: "0" },
    el("p", { class: "big" }, "⇩ Drag files here or"),
    el("label", { for: "file-input", class: "button ghost" }, "Browse"),
    input,
    el("p", { class: "muted" }, "PDF, CSV or JSON · up to 20 MB each · many files at once")
  );
  drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("over"); });
  drop.addEventListener("dragleave", () => drop.classList.remove("over"));
  drop.addEventListener("drop", (e) => {
    e.preventDefault();
    drop.classList.remove("over");
    addFiles([...e.dataTransfer.files]);
  });

  const rows = state.files.map((f) => fileRow(f));
  const ready = state.files.some((f) => f.status === "ok") && !state.files.some((f) => f.status === "reading");
  return el(
    "section",
    {},
    el("h2", {}, "Drop your files"),
    state.engine === "failed" ? el("div", { class: "alert error" }, "The file reader failed to load. Check your connection and reload.") : null,
    drop,
    rows.length ? el("h3", {}, "Files") : null,
    el("ul", { class: "file-list" }, rows),
    state.people.length ? el("h3", {}, "People (found from your files)") : null,
    el("div", { class: "people" }, state.people.map((p) => personCard(p))),
    navRow(() => go("guide"), () => go("questions"), "Continue →", !ready)
  );
}

function fileRow(f) {
  const icon = { ok: "✅", reading: "⏳", password: "🔑", error: "⚠" }[f.status] || "";
  let detail;
  if (f.status === "ok") {
    const owner = el(
      "select",
      { "aria-label": `Whose file is ${f.name}?`, disabled: f.pans && f.pans.length ? true : null, onchange: (e) => { f.owner = Number(e.target.value); render(); } },
      state.people.map((p) => el("option", { value: p.id, selected: p.id === f.owner ? true : null }, `${p.label} · ${maskPan(p.pan)}`))
    );
    detail = [el("span", { class: "muted" }, f.counts), owner];
  } else if (f.status === "password") {
    const pw = el("input", { type: "password", placeholder: "CAS password", autocomplete: "off", "aria-label": `Password for ${f.name}` });
    const open = () => {
      if (!pw.value) return;
      f.password = pw.value;
      f.status = "reading";
      f.error = "";
      render();
      detectPending();
    };
    pw.addEventListener("keydown", (e) => { if (e.key === "Enter") open(); });
    detail = [
      pw,
      button("Open", open, "small"),
      el("span", { class: "muted small" }, f.error || "Used only to open the file on this device. Never sent or saved."),
    ];
  } else if (f.status === "error") {
    detail = [el("span", { class: "err" }, f.error)];
  } else {
    detail = [el("span", { class: "muted" }, "Reading…")];
  }
  return el(
    "li",
    { class: `file ${f.status}` },
    el("span", { class: "icon", "aria-hidden": "true" }, icon),
    el("span", { class: "name" }, f.name),
    el("span", { class: "detail" }, detail),
    button("×", () => removeFile(f.id), "icon-btn", { "aria-label": `Remove ${f.name}` })
  );
}

function personCard(p) {
  const n = filesOf(p).length;
  return el(
    "div",
    { class: "person card" },
    el("div", { class: "pan" }, maskPan(p.pan)),
    el(
      "select",
      { "aria-label": "Who is this?", onchange: (e) => { p.label = e.target.value; render(); } },
      LABELS.map((l) => el("option", { value: l, selected: l === p.label ? true : null }, l))
    ),
    el("div", { class: "muted small" }, `${n} file${n === 1 ? "" : "s"}`)
  );
}

function questions() {
  const people = state.people.filter((p) => filesOf(p).length);
  const nri = people.some((p) => !p.inputs.resident);
  return el(
    "section",
    {},
    el("h2", {}, "A few quick questions"),
    el("p", { class: "muted" }, "All optional. Skip if you're not sure."),
    people.map((p, i) => questionCard(p, i)),
    nri ? el("div", { class: "alert warn" }, "We support residents only for now. NRIs have different tax rules (TDS).") : null,
    navRow(() => go("upload"), runCheck, "Continue →", nri)
  );
}

function questionCard(p, idx) {
  const inp = p.inputs;
  const radio = (name, value, label, key) =>
    el(
      "label",
      { class: "radio" },
      el("input", { type: "radio", name: `${name}-${p.id}`, value, checked: String(inp[key]) === value ? true : null, onchange: () => { inp[key] = key === "resident" ? value === "true" : value; render(); } }),
      label
    );
  const money = (key, label) =>
    el(
      "label",
      { class: "money" },
      label,
      el("span", { class: "rupee" }, "₹", el("input", { type: "number", min: "0", step: "1", inputmode: "numeric", value: inp[key], oninput: (e) => { inp[key] = e.target.value; } }))
    );
  return el(
    "div",
    { class: "card q" },
    el("h3", {}, `${p.label} (${maskPan(p.pan)})`),
    el("div", { class: "q-row" }, el("span", {}, "Do you live in India for tax purposes?"), radio("res", "true", "Yes", "resident"), radio("res", "false", "No (NRI)", "resident")),
    el(
      "div",
      { class: "q-row" },
      el("span", {}, "Total income this year is about…"),
      radio("inc", "0", "Up to ₹50 lakh", "income"),
      radio("inc", "0.10", "₹50L – ₹1 Cr", "income"),
      radio("inc", "0.15", "Above ₹1 Cr", "income")
    ),
    el(
      "details",
      {},
      el("summary", {}, "Losses from earlier years (from your last tax return)"),
      el("div", { class: "grid2" }, money("bfStcl", "Short-term"), money("bfLtcl", "Long-term")),
      el("p", { class: "muted small" }, "Shown in your ITR under 'Losses carried forward'. These must be used this year.")
    ),
    el(
      "details",
      {},
      el("summary", {}, "Other gains this year not in these files"),
      el("p", { class: "muted small" }, "Property, debt funds, US stocks/RSUs, another broker. Enter a loss as a negative number."),
      el("div", { class: "grid2" }, money("otherSt", "Short-term"), money("otherLt", "Long-term"))
    ),
    el(
      "label",
      { class: "check" },
      el("input", { type: "checkbox", checked: inp.lowIncome ? true : null, onchange: (e) => { inp.lowIncome = e.target.checked; render(); } }),
      "My total income is below ₹4 lakh"
    ),
    inp.lowIncome ? el("p", { class: "note" }, "Your tax may already be low or zero. Treat our numbers as the upper limit.") : null,
    idx > 0 ? el("p", { class: "note" }, "ⓘ If you gifted them the money they invested, their gains may be taxed in your name.") : null
  );
}

function check() {
  const b = state.build;
  const s = b.summary;
  const missing = b.needs_attention.filter((n) => n.reason === "PRICE_MISSING");
  const others = b.needs_attention.filter((n) => n.reason !== "PRICE_MISSING");
  const excluded = b.needs_attention.length;
  const share = excluded / Math.max(1, excluded + s.positions);
  const priceInputs = missing.map((n) =>
    el(
      "label",
      { class: "price-row" },
      el("span", {}, `${n.name} (${n.member})`),
      el("span", { class: "rupee" }, "₹", el("input", { type: "number", min: "0", step: "0.05", value: state.prices[n.instrument_id] || "", oninput: (e) => { state.prices[n.instrument_id] = e.target.value; } }))
    )
  );
  return el(
    "section",
    {},
    el("h2", {}, "We read your files"),
    el(
      "div",
      { class: "chips" },
      el("span", { class: "chip ok" }, `✅ ${s.stock_trades} stock trades`),
      el("span", { class: "chip ok" }, `✅ ${s.mf_transactions} mutual fund transactions`),
      el("span", { class: "chip ok" }, `✅ ${s.positions} holdings ready`),
      el("span", { class: "chip ok" }, `✅ ${s.people} ${s.people === 1 ? "person" : "people"}`)
    ),
    el("p", { class: "muted" }, "Mutual fund prices come from your statement. Re-run with a fresh statement before you sell."),
    share > 0.3 ? el("div", { class: "alert warn" }, "Your result will be incomplete. Fix the items below first for a better plan.") : null,
    missing.length
      ? el(
          "div",
          { class: "card" },
          el("h3", {}, `Enter today's price (${missing.length})`),
          el("p", { class: "muted small" }, "Tradebooks don't include current prices. Use the last traded price from Kite."),
          priceInputs,
          button("Recalculate", runCheck, "ghost")
        )
      : null,
    others.length
      ? el(
          "div",
          { class: "card" },
          el("h3", {}, `⚠ Needs your attention (${others.length}) — left out of the plan`),
          el("ul", { class: "attention" }, others.map((n) => el("li", {}, el("strong", {}, n.name), ` (${n.member}): `, REASONS[n.reason] || n.reason)))
        )
      : null,
    (b.notices || []).length
      ? el(
          "div",
          { class: "card" },
          el("h3", {}, `ⓘ Regular plans (${b.notices.length})`),
          el("p", { class: "muted small" }, "These pay a distributor commission every year. Consider switching to the Direct plan; a switch is a sale, so plan it within your ₹1.25L tax-free limit."),
          el("ul", {}, b.notices.map((n) => el("li", {}, `${n.name}${n.folio ? ` (folio ${n.folio})` : ""} — ${n.member}`)))
        )
      : null,
    b.not_analysed.length
      ? el(
          "details",
          {},
          el("summary", {}, `Not analysed (${b.not_analysed.length}): outside this tool`),
          el("ul", {}, b.not_analysed.map((n) => el("li", {}, `${n.name}${n.folio ? ` (folio ${n.folio})` : ""} — ${n.member}`)))
        )
      : null,
    navRow(() => go("upload"), runTeaser, "See my result →", s.positions === 0)
  );
}

function result() {
  const t = state.teaser;
  const hh = t.household;
  if (!t.paywall) {
    return el(
      "section",
      {},
      el(
        "div",
        { class: "card hero ok" },
        el("h2", {}, "✅ You're already tax-efficient"),
        el("p", {}, `We found only ${rupees(hh.combined_benefit_paise)} of possible benefit, less than our fee.`),
        hh.traps_avoided_lots ? el("p", {}, `${hh.traps_avoided_lots} SIP lots would cost more in exit fees than they save.`) : null,
        el("p", { class: "muted" }, "Come back if you sell something big before 31 March.")
      ),
      navRow(() => go("check"), null)
    );
  }
  const sample = t.sample_action;
  const sampleName = sample ? (state.build.names[sample.position_id] || {}).name : "";
  const placeholders = [];
  for (const p of t.pans) {
    for (const [venue, n] of Object.entries(p.actions_by_venue)) {
      for (let i = 0; i < n; i++) placeholders.push(venue);
    }
  }
  if (sample) placeholders.splice(placeholders.indexOf(sample.venue), 1);
  const labelOf = (slot) => state.build.slots[slot - 1] || `Person ${slot}`;
  return el(
    "section",
    {},
    el(
      "div",
      { class: "card hero" },
      el("p", { class: "eyebrow" }, "Estimated tax benefit"),
      el("p", { class: "big-number" }, rupees(hh.combined_benefit_paise), el("span", { class: "muted small" }, " for your household")),
      el(
        "dl",
        { class: "breakup" },
        el("dt", {}, "Tax avoided this year"),
        el("dd", {}, rupees(hh.tax_avoided_this_year_paise), el("span", { class: "muted small" }, " · losses offset against your gains")),
        el("dt", {}, "Future tax avoided"),
        el("dd", {}, rupees(hh.future_tax_avoided_paise), el("span", { class: "muted small" }, " · ₹1.25L tax-free gains booked and reinvested"))
      ),
      hh.traps_avoided_lots
        ? el("p", { class: "shield" }, `🛡 Also: ${hh.traps_avoided_lots} SIP lots skipped to avoid ${rupees(hh.exit_load_avoided_paise)} in exit fees`)
        : null,
      el("p", { class: "note" }, "ⓘ Booking a loss lowers your buy price, so part of this comes back as tax when you sell later.")
    ),
    t.pans.length > 1 ? el("p", { class: "per-pan" }, t.pans.map((p) => `${labelOf(p.slot)} ${rupees(p.combined_benefit_paise)}`).join("  ·  ")) : null,
    el(
      "div",
      { class: "card" },
      el("h3", {}, `Your plan (${t.action_count} step${t.action_count === 1 ? "" : "s"})`),
      el(
        "ul",
        { class: "teaser-list" },
        sample
          ? el(
              "li",
              { class: "sample" },
              el("span", { class: "tag" }, "✓ SAMPLE"),
              ` ${VENUES[sample.venue][0]} · ${actionLabel(sample) === "REDEEM" ? "Redeem" : "Sell"} ${sample.units} ${sampleName} · saves ${rupees(sample.net_benefit_paise)}`
            )
          : null,
        placeholders.slice(0, 4).map((v) => el("li", { class: "blurred", "aria-hidden": "true" }, `${VENUES[v][0]} · ${v === "MF_FOLIO" || v === "ZERODHA_COIN" ? "Redeem" : "Sell"} ▒▒▒ units of ▒▒▒▒▒▒▒ · ₹▒,▒▒▒`)),
        placeholders.length > 4 ? el("li", { class: "muted" }, `+ ${placeholders.length - 4} more steps`) : null
      ),
      el("p", { class: "visually-hidden" }, `${placeholders.length} more steps are available after unlocking.`)
    ),
    button(passActive() ? "See my exact plan" : state.session ? "Unlock exact plan – ₹999 + GST" : "Sign in with Google to unlock – ₹999 + GST", unlock, "primary wide"),
    el("p", { class: "muted center" }, "Exact units · sell-by and rebuy dates · calendar reminders · re-run free until 31 Mar"),
    navRow(() => go("check"), null)
  );
}

// ---------- plan ----------
const nameOf = (pid) => (state.build.names[pid] || {}).name || pid;
const folioOf = (pid) => (state.build.names[pid] || {}).folio || "";
// Name plus folio: mutual fund redemptions are placed per folio.
const fullName = (pid) => (folioOf(pid) ? `${nameOf(pid)} (folio ${folioOf(pid)})` : nameOf(pid));

function actionLabel(a) {
  return a.venue === "MF_FOLIO" || a.venue === "ZERODHA_COIN" ? "REDEEM" : "SELL";
}

function allActions() {
  const out = [];
  for (const p of state.plan.pans) for (const a of p.actions) out.push({ ...a, slot: p.slot });
  return out;
}

function plan() {
  const pl = state.plan;
  const slots = state.build.slots;
  const actions = allActions().filter((a) => state.filter === "all" || String(a.slot) === state.filter);
  const sellBy = pl.deadlines.recommended_sell_by;
  const doNow = actions.filter((a) => a.sell_by >= sellBy);
  const before = actions.filter((a) => a.sell_by < sellBy);
  const waits = [];
  const traps = [];
  const locked = [];
  for (const p of pl.pans) {
    if (state.filter !== "all" && String(p.slot) !== state.filter) continue;
    const byPos = {};
    for (const s of p.lot_states) {
      if (s.state === "WAIT_TILL") (byPos[s.position_id] = byPos[s.position_id] || []).push(s);
      if (s.state === "LOCKED") locked.push({ ...s, slot: p.slot });
    }
    for (const [pid, list] of Object.entries(byPos)) waits.push({ pid, slot: p.slot, list });
    for (const tr of p.traps) traps.push({ ...tr, slot: p.slot });
  }
  const total = allActions().length;
  const doneCount = allActions().filter((a) => state.done.has(a.position_id)).length;
  const waitDates = [...new Set(waits.flatMap((w) => w.list.map((s) => s.date)))].sort();

  return el(
    "section",
    {},
    el(
      "div",
      { class: "plan-head" },
      el("div", {}, el("h2", {}, `Your plan · ${rupees(pl.household.combined_benefit_paise)} benefit`), el("p", { class: "muted small" }, `Prices as of ${niceDate(pl.as_of)}`)),
      button("Re-run with new files", () => { state.plan = null; go("upload"); }, "ghost")
    ),
    progressBar(doneCount, total),
    el("p", { class: "muted small" }, `${doneCount} of ${total} done`),
    slots.length > 1
      ? el(
          "div",
          { class: "chips" },
          [["all", "Everyone"], ...slots.map((l, i) => [String(i + 1), l])].map(([k, l]) =>
            el("button", { type: "button", class: state.filter === k ? "chip active" : "chip", onclick: () => { state.filter = k; render(); } }, l)
          )
        )
      : null,
    el(
      "div",
      { class: "timeline" },
      el("span", {}, "Today"),
      waitDates.slice(0, 2).map((d) => el("span", {}, `${niceDate(d)}: lots become long-term`)),
      el("span", { class: "deadline" }, `${niceDate(sellBy)}: sell by`),
      el("span", {}, "Next trading day: rebuy stocks")
    ),
    group("DO NOW", doNow),
    waits.length
      ? el(
          "div",
          { class: "group" },
          el("h3", {}, `WAIT, THEN DO (${waits.length})`),
          waits.map((w) => {
            const name = fullName(w.pid);
            const first = w.list[0];
            const benefit = w.list.reduce((s, x) => s + x.benefit_paise, 0);
            return el("div", { class: "card action wait" }, el("p", {}, `⏳ ${name} · ${w.list.length} lot${w.list.length > 1 ? "s" : ""}`), el("p", { class: "muted" }, `Wait till ${niceDate(first.date)}, then sell. Becomes long-term / exit-fee free; worth about ${rupees(benefit)}.`));
          })
        )
      : null,
    group("DO BEFORE A DATE", before),
    traps.length
      ? el(
          "details",
          { class: "card" },
          el("summary", {}, `🛡 Traps avoided (${traps.reduce((s, t) => s + t.lots, 0)} lots, ${rupees(traps.reduce((s, t) => s + t.exit_load_paise, 0))} exit fees)`),
          el("ul", {}, traps.map((tr) => el("li", {}, `${fullName(tr.position_id)}: ${tr.lots} lots where the exit fee is bigger than the tax saved`)))
        )
      : null,
    locked.length
      ? el(
          "details",
          { class: "card" },
          el("summary", {}, `🔒 Locked ELSS units (${locked.length} lots)`),
          el("ul", {}, locked.map((l) => el("li", {}, `${fullName(l.position_id)}: locked till ${niceDate(l.date)}`)))
        )
      : null,
    el(
      "div",
      { class: "downloads" },
      button("📅 Add all reminders (.ics)", downloadIcs, "ghost"),
      button("⬇ Checklist CSV", downloadChecklist, "ghost"),
      button("⬇ Harvest log CSV", downloadLog, "ghost")
    ),
    el("p", { class: "muted small" }, "Ticks aren't saved after you close this tab. Re-run next time with fresh files.")
  );
}

function progressBar(done, total) {
  // Width set through CSSOM: the CSP blocks inline style attributes.
  const fill = el("span");
  fill.style.width = `${total ? (100 * done) / total : 0}%`;
  return el("div", { class: "progress", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": String(total), "aria-valuenow": String(done) }, fill);
}

function group(title, actions) {
  if (!actions.length) return null;
  const byVenue = {};
  for (const a of actions) (byVenue[a.venue] = byVenue[a.venue] || []).push(a);
  return el(
    "div",
    { class: "group" },
    el("h3", {}, `${title} (${actions.length})`),
    Object.entries(byVenue).map(([venue, list]) =>
      el(
        "div",
        { class: "venue" },
        el("h4", {}, `${VENUES[venue][0]} (${list.length})`, el("span", { class: "muted small" }, ` · ${VENUES[venue][1]}`)),
        list.sort((a, b) => b.net_benefit_paise - a.net_benefit_paise).map(actionCard)
      )
    )
  );
}

function actionCard(a) {
  const name = nameOf(a.position_id);
  const folio = folioOf(a.position_id);
  const who = state.build.slots.length > 1 ? ` · ${state.build.slots[a.slot - 1]}` : "";
  const isLoss = a.kind === "BOOK_LOSS";
  const realized = a.realized.st_paise + a.realized.lt_paise;
  const term = a.realized.st_paise !== 0 ? "short-term" : "long-term";
  const why = isLoss
    ? `Books ${absRupees(realized)} ${term} loss → saves ${rupees(a.tax_benefit_paise)} tax`
    : `Books ${absRupees(realized)} long-term gain tax-free → avoids ${rupees(a.tax_benefit_paise)} later`;
  const rebuy = a.notes.includes("ELSS_REBUY_LOCKS_3Y")
    ? "⚠ Buying back ELSS locks the money for 3 more years. Consider not buying back."
    : a.notes.includes("STOCK_REBUY_NEXT_DAY")
      ? `Rebuy ${a.units} shares on the next trading day (${niceDate(a.rebuy_on)} if you sell today), not the same day.`
      : "Buy back the same fund once the money arrives (2–3 days). New units restart the 12-month and exit-fee clocks.";
  const done = state.done.has(a.position_id);
  return el(
    "div",
    { class: `card action${done ? " done" : ""}` },
    el(
      "div",
      { class: "action-top" },
      el("input", { type: "checkbox", "aria-label": `Mark ${name} done`, checked: done ? true : null, onchange: (e) => { if (e.target.checked) state.done.add(a.position_id); else state.done.delete(a.position_id); render(); } }),
      el("span", { class: "verb" }, actionLabel(a)),
      el("strong", {}, name),
      el("span", { class: "units" }, ` · ${a.units} ${a.venue === "ZERODHA_KITE" || a.venue === "OTHER_BROKER" ? "shares" : "units"}`),
      button("📋", () => { navigator.clipboard && navigator.clipboard.writeText(a.units); toast("Units copied"); }, "icon-btn", { "aria-label": "Copy units" }),
      el("span", { class: a.sell_by < RULES.sellBy ? "by urgent" : "by" }, `by ${niceDate(a.sell_by)}`)
    ),
    folio ? el("p", { class: "folio" }, `Folio ${folio} — redeem from this folio only`) : null,
    el("p", {}, why, el("span", { class: "muted small" }, who)),
    el("p", { class: "muted small" }, rebuy),
    button("▸ Why this?", () => openDrawer(a, name), "link")
  );
}

function openDrawer(a, name) {
  const pan = state.build.payload.pans.find((p) => p.slot === a.slot);
  const pos = pan.positions.find((p) => p.id === a.position_id);
  const soldByLot = Object.fromEntries(a.lots.map((l) => [l.lot, l.units]));
  const price = Number(pos.price);
  const rows = pos.lots.map((l, i) => {
    const gain = Number(l.units) * (price - Number(l.unit_cost));
    const sold = soldByLot[i];
    return el(
      "li",
      { class: sold ? "lot sold" : "lot" },
      el("span", { class: "bar", "aria-hidden": "true" }),
      `${niceDate(l.buy_date)} ${l.buy_date.slice(0, 4)} · ${l.units} · ${gain < 0 ? "loss" : "gain"} ${rupees(Math.abs(gain) * 100)}`,
      sold ? el("strong", {}, sold === l.units ? "  ✓ sold" : `  ✓ ${sold} sold`) : el("span", { class: "muted" }, "  not needed")
    );
  });
  const d = $("#drawer");
  d.replaceChildren(
    el("button", { type: "button", class: "icon-btn close", "aria-label": "Close", onclick: () => d.close() }, "×"),
    el("h3", {}, `Why ${actionLabel(a).toLowerCase()} ${a.units} of ${name}?`),
    folioOf(a.position_id) ? el("p", { class: "folio" }, `Folio ${folioOf(a.position_id)}. FIFO runs within this folio only.`) : null,
    el(
      "p",
      {},
      a.kind === "BOOK_LOSS"
        ? `This books a loss that cuts this year's tax by ${rupees(a.tax_benefit_paise)}.`
        : `This uses your ₹1.25L tax-free limit. Buying back at today's price raises your cost, cutting future tax by about ${rupees(a.tax_benefit_paise)}.`
    ),
    el("h4", {}, "Your lots (oldest sell first)"),
    el("ul", { class: "lots" }, rows),
    el("p", {}, `Costs: ${rupees(a.friction_paise)}${a.exit_load_paise ? ` (incl. exit fee ${rupees(a.exit_load_paise)})` : ""} · Net benefit: ${rupees(a.net_benefit_paise)}`),
    el("p", { class: "note" }, "ⓘ By law your oldest units are sold first, so we pick from the top.")
  );
  d.showModal();
}

// ---------- exports (built on this device) ----------
function download(name, text, type) {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const a = el("a", { href: url, download: name });
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

const csvCell = (v) => {
  const s = String(v ?? "");
  const safe = /^[=+\-@]/.test(s) ? `'${s}` : s; // stop spreadsheet formula injection
  return /[",\n]/.test(safe) ? `"${safe.replace(/"/g, '""')}"` : safe;
};
const csv = (rows) => rows.map((r) => r.map(csvCell).join(",")).join("\r\n");

function downloadChecklist() {
  const rows = [["Person", "Where", "Action", "Name", "Folio", "Units", "Sell by", "Rebuy", "Net benefit after costs (₹)", "Done"]];
  for (const a of allActions()) {
    rows.push([
      state.build.slots[a.slot - 1],
      VENUES[a.venue][0],
      actionLabel(a),
      nameOf(a.position_id),
      folioOf(a.position_id),
      a.units,
      a.sell_by,
      a.rebuy_on,
      Math.round(a.net_benefit_paise / 100),
      state.done.has(a.position_id) ? "yes" : "",
    ]);
  }
  download("taxharvest-checklist.csv", csv(rows), "text/csv");
}

function downloadLog() {
  const rows = [["Person", "Name", "Folio", "Instrument", "Original buy date", "Units", "Original cost/unit", "New cost/unit (rebuy at about)", "Rebuy on"]];
  for (const a of allActions()) {
    const pan = state.build.payload.pans.find((p) => p.slot === a.slot);
    const pos = pan.positions.find((p) => p.id === a.position_id);
    const n = state.build.names[a.position_id] || {};
    for (const l of a.lots) {
      const lot = pos.lots[l.lot];
      rows.push([state.build.slots[a.slot - 1], n.name, n.folio || "", (n.instrument_id || "").split("@")[0], lot.buy_date, l.units, lot.unit_cost, pos.price, a.rebuy_on]);
    }
  }
  download("taxharvest-harvest-log.csv", csv(rows), "text/csv");
}

function icsEscape(s) {
  return String(s).replace(/\\/g, "\\\\").replace(/;/g, "\\;").replace(/,/g, "\\,").replace(/\n/g, "\\n");
}

function downloadIcs() {
  const stamp = new Date().toISOString().replace(/[-:]/g, "").replace(/\.\d+Z$/, "Z");
  const lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//TaxHarvest India//Plan//EN", "CALSCALE:GREGORIAN"];
  const event = (iso, summary, description) => {
    const d = iso.replace(/-/g, "");
    const next = new Date(`${iso}T00:00:00Z`);
    next.setUTCDate(next.getUTCDate() + 1);
    const end = next.toISOString().slice(0, 10).replace(/-/g, "");
    lines.push(
      "BEGIN:VEVENT",
      `UID:${crypto.randomUUID()}@taxharvest`,
      `DTSTAMP:${stamp}`,
      `DTSTART;VALUE=DATE:${d}`,
      `DTEND;VALUE=DATE:${end}`,
      `SUMMARY:${icsEscape(summary)}`,
      `DESCRIPTION:${icsEscape(description)}`,
      "END:VEVENT"
    );
  };
  for (const a of allActions()) {
    const name = fullName(a.position_id);
    event(a.sell_by, `Last day: ${actionLabel(a)} ${a.units} of ${name}`, `TaxHarvest plan. Net benefit about ${rupees(a.net_benefit_paise)}.`);
    event(a.rebuy_on, `Buy back ${a.units} of ${name}`, "Rebuy after the sale settles. Stocks: next trading day, never the same day.");
  }
  for (const p of state.plan.pans) {
    for (const s of p.lot_states.filter((x) => x.state === "WAIT_TILL")) {
      event(s.date, `Now sell: ${fullName(s.position_id)}`, "This lot is now long-term and exit-fee free. Re-run TaxHarvest first.");
    }
  }
  lines.push("END:VCALENDAR");
  download("taxharvest-reminders.ics", lines.join("\r\n"), "text/calendar");
}

// ---------- chrome ----------
function account() {
  if (!state.session) return button("Sign in with Google", signInClicked, "ghost small");
  const sub = state.me && state.me.subscription;
  const pass = passActive() ? `Season pass till ${niceDate(sub.expires_at.slice(0, 10))}` : "No season pass";
  return el(
    "details",
    { class: "account" },
    el("summary", {}, state.session.email),
    el("div", { class: "account-menu" }, el("p", { class: "muted small" }, pass), button("Sign out", signOut, "ghost small"))
  );
}

function header() {
  return el(
    "header",
    { class: "top" },
    el("button", { type: "button", class: "brand link", onclick: () => go("landing") }, "◆ TaxHarvest"),
    stepper(),
    el(
      "button",
      { type: "button", class: "privacy link", onclick: () => $("#privacy").showModal() },
      `🔒 Files stay on this device · ${state.sentBytes ? `${Math.ceil(state.sentBytes / 1024)} KB anonymous numbers sent` : "0 B sent"}`
    ),
    account()
  );
}

function footer() {
  const today = todayIso();
  const left = daysBetween(today, RULES.sellBy);
  const cls = today > RULES.sellBy ? "late" : left <= 14 ? "soon" : "";
  const text =
    today > RULES.fyEnd
      ? "FY 2026–27 has ended."
      : today > RULES.sellBy
        ? `Last days. Stocks: sell by ${niceDate(RULES.stockStop)}. Mutual funds: before 3 PM on ${niceDate(RULES.fyEnd)}.`
        : `Sell by ${niceDate(RULES.sellBy)} · ${left} days left`;
  return el(
    "footer",
    { class: `bottom ${cls}` },
    el("span", {}, text),
    el("span", { class: "muted small" }, "Estimates based on your statements and FY 2026–27 rules. Not investment advice. Check corporate actions and consult a CA before trading.")
  );
}

function render() {
  const screens = { landing, guide, upload, questions, check, result, plan };
  const body = (screens[state.step] || landing)();
  $("#app").replaceChildren(
    header(),
    el("main", { class: "wrap" }, el("p", { id: "busy", class: "busy", role: "status", hidden: !state.busy }, state.busy), errorBox(), body),
    footer()
  );
}

// ---------- boot ----------
let apiAwake = false;
let apiAuth = null; // does the server have Google sign-in configured?
function wakeApi() {
  // Free hosting sleeps when idle; ping early so it's warm by the time we need it.
  fetch(`${API}/v1/healthz`, { credentials: "omit" })
    .then((r) => r.json().then((j) => { apiAwake = r.ok; apiAuth = !!j.auth; }))
    .catch(() => {});
}

render();
wakeApi();
refreshMe();
ask("init")
  .then(() => { state.engine = "ready"; render(); })
  .catch((e) => { state.engine = "failed"; state.error = `File reader failed to load: ${e.message}`; render(); });
