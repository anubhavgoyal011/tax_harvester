/* Tax Harvester web app: runs the Python engine in the browser via Pyodide.
 * User files are written to Pyodide's in-memory filesystem only; nothing is uploaded. */
"use strict";

const PYODIDE_INDEX = "https://cdn.jsdelivr.net/pyodide/v0.27.2/full/";
const SAMPLE = {
  asOf: "2026-11-30",
  members: [
    { name: "Self", pan: "ABCDE1234F", relation: "self", files: ["self_cas_sample.json", "self_stocks.csv"] },
    { name: "Spouse", pan: "PQRSX6789K", relation: "spouse", files: ["spouse_stocks.csv"] },
  ],
  prices: ["prices.csv"],
};
const STATUS_LABELS = {
  SAFE: "Safe",
  WAIT: "Wait",
  HARVEST_BEFORE: "Harvest before LT",
  ST_HARVESTABLE: "Harvestable",
  TRAP: "Trap",
  LT_EXIT_LOAD: "LT, exit load",
  HOLD: "Hold",
};

let pyodide = null;
let casparserReady = false;
let nextId = 1;
const state = {
  mode: "single",
  members: [newMember("Self", "self")],
  priceFiles: [],
  manualPrices: {},
  lotFilter: "FLAGGED",
  result: null,
  urls: [],
};

// ---------- helpers ----------
const $ = (sel, root = document) => root.querySelector(sel);

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return node;
}

const inr = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", maximumFractionDigits: 0 });
const fmt = (v) => inr.format(Math.round(v || 0));
const pct = (v) => (v === null || v === undefined ? "–" : `${(v * 100).toFixed(1)}%`);
const units = (u, mf) => (mf ? u.toLocaleString("en-IN", { minimumFractionDigits: 3, maximumFractionDigits: 3 }) : Math.round(u).toLocaleString("en-IN"));

function newMember(name = "", relation = "self") {
  return { id: nextId++, name, pan: "", relation, files: [], pdfPassword: "", cfStcl: "", cfLtcl: "", adjStcg: "", adjLtcg: "" };
}

function showError(msg) {
  const box = $("#error");
  box.textContent = msg;
  box.classList.toggle("hidden", !msg);
}

function setBusy(busy, label) {
  const btn = $("#run");
  btn.disabled = busy || !pyodide;
  btn.textContent = busy ? label || "Working…" : "Find my tax savings";
  $("#sample").disabled = busy || !pyodide;
}

function defaultDates() {
  const today = new Date();
  const iso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  const fyEnd = today.getMonth() >= 3 ? today.getFullYear() + 1 : today.getFullYear();
  $("#as-of").value = iso(today);
  $("#cutoff").value = `${fyEnd}-03-28`;
}

function cutoffFor(asOf) {
  const [y, m] = asOf.split("-").map(Number);
  return `${m >= 4 ? y + 1 : y}-03-28`;
}

// ---------- members UI ----------
function renderMembers() {
  const host = $("#members");
  host.replaceChildren();
  const visible = state.mode === "single" ? state.members.slice(0, 1) : state.members;
  visible.forEach((m, idx) => host.append(memberCard(m, idx)));
  $("#add-member").classList.toggle("hidden", state.mode === "single");
}

function memberCard(m, idx) {
  const node = $("#member-template").content.firstElementChild.cloneNode(true);
  $(".member-title", node).textContent = state.mode === "single" ? "Your details" : `Member ${idx + 1}`;
  const remove = $(".remove", node);
  remove.classList.toggle("hidden", state.mode === "single" || state.members.length === 1);
  remove.addEventListener("click", () => {
    state.members = state.members.filter((x) => x.id !== m.id);
    renderMembers();
  });

  const bind = (sel, key, transform = (v) => v) => {
    const input = $(sel, node);
    input.value = m[key];
    input.addEventListener("input", () => {
      m[key] = transform(input.value);
      if (input.value !== m[key]) input.value = m[key];
    });
  };
  bind(".m-name", "name");
  bind(".m-pan", "pan", (v) => v.toUpperCase().replace(/[^A-Z0-9]/g, ""));
  bind(".m-relation", "relation");
  bind(".m-pass", "pdfPassword");
  bind(".m-cfst", "cfStcl");
  bind(".m-cflt", "cfLtcl");
  bind(".m-adjst", "adjStcg");
  bind(".m-adjlt", "adjLtcg");

  const list = $(".file-list", node);
  const renderFiles = () => {
    list.replaceChildren(
      ...m.files.map((f, i) =>
        el("li", {}, f.name, el("button", { type: "button", title: "Remove", "aria-label": `Remove ${f.name}`, onclick: () => { m.files.splice(i, 1); renderFiles(); } }, "×"))
      )
    );
  };
  const input = $(".m-files", node);
  input.addEventListener("change", () => {
    m.files.push(...input.files);
    input.value = "";
    renderFiles();
  });
  const drop = $(".drop", node);
  ["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, () => drop.classList.add("over")));
  ["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, () => drop.classList.remove("over")));
  renderFiles();
  return node;
}

function setMode(mode) {
  state.mode = mode;
  $("#mode-single").classList.toggle("active", mode === "single");
  $("#mode-family").classList.toggle("active", mode === "family");
  if (mode === "family" && state.members.length === 1) state.members.push(newMember("Spouse", "spouse"));
  renderMembers();
}

// ---------- engine ----------
async function boot() {
  const status = $("#engine-status");
  try {
    pyodide = await loadPyodide({ indexURL: PYODIDE_INDEX });
    const resp = await fetch("tax_harvester.zip", { cache: "no-cache" });
    if (!resp.ok) throw new Error(`could not load engine (${resp.status})`);
    pyodide.unpackArchive(await resp.arrayBuffer(), "zip", { extractDir: "/lib" });
    pyodide.runPython("import sys; sys.path.insert(0, '/lib'); from tax_harvester import web");
    status.textContent = "🔒 Engine ready: runs offline in your browser";
    status.className = "pill ready";
    setBusy(false);
  } catch (e) {
    status.textContent = "Engine failed to load. Check your connection and reload.";
    status.className = "pill failed";
    showError(String(e));
  }
}

async function ensureCasparser() {
  if (casparserReady) return;
  setBusy(true, "Loading CAS PDF reader (~10 MB, first time only)…");
  // Compiled dependencies come from Pyodide's package set. casparser 0.9.1 (pure-Python
  // pdfminer path) and its pure deps are pre-bundled in pdf_reader.zip at build time;
  // tax_harvester.compat stands in for rapidfuzz, which has no WebAssembly build.
  await pyodide.loadPackage([
    "sqlite3", "cryptography", "pydantic", "python-dateutil",
    "packaging", "click", "rich", "charset-normalizer",
  ]);
  const resp = await fetch("pdf_reader.zip");
  if (!resp.ok) throw new Error(`could not download the PDF reader (${resp.status})`);
  pyodide.unpackArchive(await resp.arrayBuffer(), "zip", { extractDir: "/lib" });
  pyodide.runPython("import importlib; importlib.invalidate_caches()\nfrom tax_harvester.compat import ensure_rapidfuzz; ensure_rapidfuzz(); import casparser");
  casparserReady = true;
}

function safeName(name) {
  return name.replace(/[^A-Za-z0-9._-]/g, "_").slice(0, 120) || "file";
}

async function writeFile(path, file) {
  const dir = path.slice(0, path.lastIndexOf("/"));
  pyodide.FS.mkdirTree(dir);
  pyodide.FS.writeFile(path, new Uint8Array(await file.arrayBuffer()));
}

async function analyse() {
  showError("");
  const members = state.mode === "single" ? state.members.slice(0, 1) : state.members;
  for (const [i, m] of members.entries()) {
    if (!/^[A-Z]{5}[0-9]{4}[A-Z]$/.test(m.pan)) return showError(`Member ${i + 1}: enter a valid 10-character PAN.`);
    if (!m.files.length) return showError(`Member ${i + 1}: add at least one statement file.`);
  }
  setBusy(true, "Calculating…");
  try {
    pyodide.runPython("import shutil, os\nfor d in ('/work', '/out'):\n    shutil.rmtree(d, ignore_errors=True)\n    os.makedirs(d)");
    const payloadMembers = [];
    let needsPdf = false;
    for (const [i, m] of members.entries()) {
      const paths = [];
      for (const [j, f] of m.files.entries()) {
        const p = `/work/m${i}/${j}_${safeName(f.name)}`;
        await writeFile(p, f);
        paths.push(p);
        if (f.name.toLowerCase().endsWith(".pdf")) needsPdf = true;
      }
      payloadMembers.push({
        name: m.name || `Member ${i + 1}`,
        pan: m.pan,
        relation: m.relation,
        files: paths,
        pdf_password: m.pdfPassword,
        carry_forward_stcl: m.cfStcl,
        carry_forward_ltcl: m.cfLtcl,
        realized_stcg: m.adjStcg,
        realized_ltcg: m.adjLtcg,
      });
    }
    const pricePaths = [];
    for (const [j, f] of state.priceFiles.entries()) {
      const p = `/work/prices/${j}_${safeName(f.name)}`;
      await writeFile(p, f);
      pricePaths.push(p);
    }
    if (needsPdf) {
      try {
        await ensureCasparser();
      } catch (e) {
        throw new Error(
          "Couldn't load the CAS PDF reader in this browser. Convert the PDF to JSON with casparser " +
            "(see README) and upload the .json instead.\n" + e
        );
      }
      setBusy(true, "Calculating…");
    }
    const payload = {
      as_of: $("#as-of").value || null,
      cutoff: $("#cutoff").value || null,
      surcharge: Number($("#surcharge").value),
      members: payloadMembers,
      price_files: pricePaths,
      prices: state.manualPrices,
      harvest_losses: $("#harvest-losses").checked,
      harvest_gains: $("#harvest-gains").checked,
      out_dir: "/out",
    };
    pyodide.globals.set("payload_json", JSON.stringify(payload));
    const resp = JSON.parse(pyodide.runPython("web.run_json(payload_json)"));
    if (!resp.ok) throw new Error(resp.error);
    state.result = resp.result;
    renderMissingPrices(resp.result.missing_prices);
    renderResults(resp.result);
  } catch (e) {
    showError(String(e.message || e));
  } finally {
    setBusy(false);
  }
}

async function loadSample() {
  showError("");
  try {
    const fetchFile = async (name) => {
      const r = await fetch(`examples/${name}`);
      if (!r.ok) throw new Error(`sample ${name} missing`);
      return new File([await r.blob()], name);
    };
    state.members = [];
    for (const s of SAMPLE.members) {
      const m = newMember(s.name, s.relation);
      m.pan = s.pan;
      m.files = await Promise.all(s.files.map(fetchFile));
      state.members.push(m);
    }
    state.priceFiles = await Promise.all(SAMPLE.prices.map(fetchFile));
    state.manualPrices = {};
    $("#as-of").value = SAMPLE.asOf;
    $("#cutoff").value = cutoffFor(SAMPLE.asOf);
    setMode("family");
    await analyse();
  } catch (e) {
    showError(String(e.message || e));
  }
}

// ---------- results ----------
function renderMissingPrices(missing) {
  const host = $("#missing-prices");
  host.replaceChildren();
  host.classList.toggle("hidden", !missing.length);
  if (!missing.length) return;
  host.append(
    el("div", { class: "notice" }, `${missing.length} holding(s) have no current price and were skipped. Enter today's price and re-run:`),
    el(
      "div",
      { class: "grid4" },
      missing.map((m) => {
        const input = el("input", { type: "number", min: "0", step: "0.01", placeholder: "Price ₹" });
        input.value = state.manualPrices[m.id] || "";
        input.addEventListener("input", () => (state.manualPrices[m.id] = input.value));
        return el("label", {}, `${m.name} (${m.id})`, input);
      })
    )
  );
}

function stat(k, v, cls = "") {
  return el("div", { class: `stat ${cls}` }, el("div", { class: "k" }, k), el("div", { class: "v" }, v));
}

function downloadLinks(outputs) {
  state.urls.forEach((u) => URL.revokeObjectURL(u));
  state.urls = [];
  const items = [
    ["checklist", "Checklist (CSV)", "text/csv"],
    ["ledger_pdf", "True-cost ledger (PDF)", "application/pdf"],
    ["ledger_csv", "True-cost ledger (CSV)", "text/csv"],
    ["lots", "SIP lot aging (CSV)", "text/csv"],
    ["report", "Full report (Markdown)", "text/markdown"],
  ];
  return el(
    "div",
    { class: "downloads" },
    items
      .filter(([k]) => outputs[k])
      .map(([k, label, type]) => {
        const data = pyodide.FS.readFile(outputs[k]);
        const url = URL.createObjectURL(new Blob([data], { type }));
        state.urls.push(url);
        return el("a", { href: url, download: outputs[k].split("/").pop() }, `⬇ ${label}`);
      })
  );
}

function actionsTable(actions) {
  if (!actions.length) return el("p", { class: "muted" }, "No trades improve this PAN's tax this year.");
  return el(
    "div",
    { class: "table-wrap" },
    el(
      "table",
      {},
      el("thead", {}, el("tr", {}, el("th", {}, "Engine"), el("th", {}, "Holding"), el("th", { class: "num" }, "Units (FIFO)"), el("th", { class: "num" }, "Value"), el("th", { class: "num" }, "STCG"), el("th", { class: "num" }, "LTCG"), el("th", { class: "num" }, "Exit load"))),
      el(
        "tbody",
        {},
        actions.map((a) =>
          el(
            "tr",
            {},
            el("td", {}, el("span", { class: `chip ${a.kind}` }, a.kind === "LOSS_HARVEST" ? "Book loss" : "Use ₹1.25L")),
            el("td", {}, a.instrument),
            el("td", { class: "num" }, units(a.units, a.is_mf)),
            el("td", { class: "num" }, fmt(a.value)),
            el("td", { class: "num" }, fmt(a.st_gain)),
            el("td", { class: "num" }, fmt(a.lt_gain)),
            el("td", { class: "num" }, fmt(a.exit_load))
          )
        )
      )
    )
  );
}

function memberSection(m, r) {
  const counts = m.lot_counts;
  return el(
    "div",
    { class: "card" },
    el("h2", {}, `${m.name} `, el("span", { class: "muted small" }, `${m.pan} · ${m.relation}`)),
    el(
      "div",
      { class: "member-summary" },
      el("span", {}, "Tax ", el("b", {}, fmt(m.baseline_tax)), " → ", el("b", {}, fmt(m.final_tax))),
      el("span", {}, "Saved ", el("b", {}, fmt(m.tax_saved))),
      el("span", {}, "Costs ", el("b", {}, fmt(m.friction))),
      el("span", {}, "LTCG exemption used ", el("b", {}, `${fmt(m.exemption_used)} / ${fmt(r.exemption)}`)),
      m.ltcg_reset ? el("span", {}, "Gains reset tax-free ", el("b", {}, fmt(m.ltcg_reset))) : null,
      m.stcl_carry_forward || m.ltcl_carry_forward
        ? el("span", {}, "Carry forward ", el("b", {}, `STCL ${fmt(m.stcl_carry_forward)} · LTCL ${fmt(m.ltcl_carry_forward)}`))
        : null,
      m.xirr_true !== null ? el("span", {}, "XIRR true ", el("b", {}, pct(m.xirr_true)), ` (broker view ${pct(m.xirr_broker)})`) : null
    ),
    el(
      "div",
      { class: "member-summary" },
      el("span", {}, `Realised this FY: STCG ${fmt(m.baseline_st)}, LTCG ${fmt(m.baseline_lt)}`),
      el("span", {}, `After plan: STCG ${fmt(m.final_st)}, LTCG ${fmt(m.final_lt)}`),
      el("span", {}, `SIP lots: ${counts.SAFE} safe · ${counts.WAIT} wait · ${counts.HARVEST_BEFORE + counts.ST_HARVESTABLE} harvestable · ${counts.TRAP} trap`)
    ),
    actionsTable(m.actions),
    m.warnings.length ? el("ul", { class: "warn-list" }, m.warnings.map((w) => el("li", {}, w))) : null
  );
}

function lotsSection(lots) {
  const filters = [
    ["FLAGGED", "Needs attention"],
    ["ALL", "All"],
    ["SAFE", "Safe"],
    ["WAIT", "Wait"],
    ["HARVEST_BEFORE", "Harvest before LT"],
    ["TRAP", "Trap"],
  ];
  const flagged = new Set(["WAIT", "HARVEST_BEFORE", "TRAP"]);
  const body = el("tbody");
  const draw = () => {
    const rows = lots.filter((l) => state.lotFilter === "ALL" || (state.lotFilter === "FLAGGED" ? flagged.has(l.status) : l.status === state.lotFilter));
    body.replaceChildren(
      ...(rows.length
        ? rows.map((l) =>
            el(
              "tr",
              {},
              el("td", {}, el("span", { class: `chip ${l.status}` }, STATUS_LABELS[l.status] || l.status)),
              el("td", {}, l.instrument, el("div", { class: "muted small" }, l.member)),
              el("td", {}, l.buy_date),
              el("td", { class: "num" }, units(l.units, true)),
              el("td", { class: "num" }, fmt(l.unrealized_gain)),
              el("td", { class: "num" }, fmt(l.exit_load_now)),
              el("td", { class: "num" }, l.days_to_wait ? `${l.days_to_wait} d` : "–"),
              el("td", { class: "small" }, l.note)
            )
          )
        : [el("tr", {}, el("td", { colspan: "8", class: "muted" }, "No lots in this view."))])
    );
    bar.querySelectorAll("button").forEach((b) => b.classList.toggle("active", b.dataset.f === state.lotFilter));
  };
  const bar = el(
    "div",
    { class: "filters" },
    filters.map(([f, label]) => el("button", { type: "button", "data-f": f, onclick: () => { state.lotFilter = f; draw(); } }, label))
  );
  draw();
  return el(
    "div",
    { class: "card" },
    el("h2", {}, "SIP lot aging & exit-load shield"),
    el("p", { class: "hint" }, "Every SIP instalment is its own lot. Wait = turns long-term before the cut-off (20.8% → 13%). Trap = exit load costs more than the tax you'd save."),
    bar,
    el(
      "div",
      { class: "table-wrap" },
      el(
        "table",
        {},
        el("thead", {}, el("tr", {}, el("th", {}, "Status"), el("th", {}, "Fund"), el("th", {}, "Bought"), el("th", { class: "num" }, "Units"), el("th", { class: "num" }, "Gain"), el("th", { class: "num" }, "Exit load now"), el("th", { class: "num" }, "Wait"), el("th", {}, "Why"))),
        body
      )
    )
  );
}

function checklistSection(steps) {
  if (!steps.length) return el("div", { class: "card" }, el("h2", {}, "Household checklist"), el("p", { class: "muted" }, "Nothing to do this year."));
  return el(
    "div",
    { class: "card" },
    el("h2", {}, "Household execution checklist"),
    el("p", { class: "hint" }, "Each step names the PAN it belongs to. Tick them off as you go."),
    el(
      "ol",
      { class: "checklist" },
      steps.map((s) => {
        const li = el("li");
        const box = el("input", { type: "checkbox", "aria-label": `Step ${s.step} done`, onchange: () => li.classList.toggle("done", box.checked) });
        li.append(
          box,
          el(
            "div",
            { class: "txt" },
            el("div", {}, el("b", {}, `${s.step}. ${s.action} `), `${Number(s.units).toLocaleString("en-IN", { maximumFractionDigits: 3 })} units of ${s.instrument}`, el("span", { class: "muted" }, ` · ${s.member} (${s.pan})`)),
            el("div", { class: "when" }, `${s.purpose}; ${s.when}`)
          )
        );
        return li;
      })
    )
  );
}

function renderResults(r) {
  const host = $("#results");
  host.classList.remove("hidden");
  const t = r.totals;
  host.replaceChildren(
    el(
      "div",
      { class: "card" },
      el("h2", {}, el("span", { class: "step" }, "3"), ` Your plan for ${r.fy}`),
      el("p", { class: "hint" }, `Valued on ${r.as_of}. Execute by ${r.cutoff}. STCG ${pct(r.stcg_rate)}, LTCG ${pct(r.ltcg_rate)} above ${fmt(r.exemption)} per PAN.`),
      el(
        "div",
        { class: "stats" },
        stat("Tax saved this year", fmt(t.tax_saved), "hero-stat"),
        stat("Tax: before → after", `${fmt(t.baseline_tax)} → ${fmt(t.final_tax)}`),
        stat("Gains reset tax-free", fmt(t.ltcg_reset)),
        stat("Exit load + costs", fmt(t.friction))
      ),
      el("h3", {}, "Downloads"),
      downloadLinks(r.outputs)
    ),
    checklistSection(r.checklist),
    ...r.members.map((m) => memberSection(m, r)),
    lotsSection(r.lots),
    el("p", { class: "muted small" }, "Estimates only, not tax advice. Verify with your CA before trading.")
  );
  host.scrollIntoView({ behavior: "smooth", block: "start" });
}

// ---------- wire up ----------
document.addEventListener("DOMContentLoaded", () => {
  defaultDates();
  renderMembers();
  $("#mode-single").addEventListener("click", () => setMode("single"));
  $("#mode-family").addEventListener("click", () => setMode("family"));
  $("#add-member").addEventListener("click", () => {
    state.members.push(newMember("", "spouse"));
    renderMembers();
  });
  $("#as-of").addEventListener("change", (e) => ($("#cutoff").value = cutoffFor(e.target.value)));
  $("#price-files").addEventListener("change", (e) => (state.priceFiles = [...e.target.files]));
  $("#run").addEventListener("click", analyse);
  $("#sample").addEventListener("click", loadSample);
  boot();
});
