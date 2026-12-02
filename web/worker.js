/* TaxHarvest worker: runs Pyodide and the Python file readers off the main thread.
 *
 * Files arrive as ArrayBuffers, are written to Pyodide's in-memory filesystem and
 * read there. This worker never calls the TaxHarvest API: only the main thread does,
 * and only with the anonymous payload.
 */
"use strict";

const PYODIDE_INDEX = "https://cdn.jsdelivr.net/pyodide/v0.27.2/full/";
const ENGINE_ZIP = "tax_harvester.zip";
const PDF_ZIP = "pdf_reader.zip";

importScripts(PYODIDE_INDEX + "pyodide.js");

let py = null;
let pdfReady = false;

async function init() {
  if (py) return;
  py = await loadPyodide({ indexURL: PYODIDE_INDEX });
  const resp = await fetch(ENGINE_ZIP);
  if (!resp.ok) throw new Error(`Couldn't download the file reader (${resp.status}).`);
  py.unpackArchive(await resp.arrayBuffer(), "zip", { extractDir: "/lib" });
  py.runPython("import sys; sys.path.insert(0, '/lib'); from tax_harvester import web");
}

async function ensurePdfReader() {
  if (pdfReady) return;
  post({ type: "progress", message: "Loading the PDF reader (about 15 MB, first time only)…" });
  // Compiled deps come from Pyodide's package set; casparser and its pure-Python
  // deps are pre-bundled at build time. tax_harvester.compat stands in for rapidfuzz.
  await py.loadPackage([
    "sqlite3", "cryptography", "pydantic", "python-dateutil",
    "packaging", "click", "rich", "charset-normalizer",
  ]);
  const resp = await fetch(PDF_ZIP);
  if (!resp.ok) throw new Error(`Couldn't download the PDF reader (${resp.status}).`);
  py.unpackArchive(await resp.arrayBuffer(), "zip", { extractDir: "/lib" });
  py.runPython(
    "import importlib; importlib.invalidate_caches()\n" +
    "from tax_harvester.compat import ensure_rapidfuzz; ensure_rapidfuzz(); import casparser"
  );
  pdfReady = true;
}

function safeName(name) {
  return String(name).replace(/[^A-Za-z0-9._-]/g, "_").slice(0, 120) || "file";
}

function callPython(fn, payload) {
  py.globals.set("th_req", JSON.stringify(payload));
  try {
    return JSON.parse(py.runPython(`web.${fn}(th_req)`));
  } finally {
    py.globals.delete("th_req"); // drop passwords from Python globals right away
  }
}

function post(msg) {
  self.postMessage(msg);
}

async function detect({ files }) {
  await init();
  if (files.some((f) => /\.pdf$/i.test(f.name))) await ensurePdfReader();
  const req = [];
  for (const f of files) {
    const dir = `/work/${safeName(f.id)}`;
    py.FS.mkdirTree(dir);
    const path = `${dir}/${safeName(f.name)}`;
    py.FS.writeFile(path, new Uint8Array(f.bytes));
    req.push({ id: f.id, path, password: f.password || null });
  }
  return callPython("detect_json", { files: req });
}

async function build({ request }) {
  await init();
  return callPython("build_payload_json", request);
}

function reset() {
  if (py) py.runPython("import shutil; shutil.rmtree('/work', ignore_errors=True)");
  return { ok: true };
}

self.onmessage = async (ev) => {
  const { id, type, data } = ev.data || {};
  try {
    let result;
    if (type === "init") result = (await init(), { ok: true });
    else if (type === "detect") result = await detect(data);
    else if (type === "build") result = await build(data);
    else if (type === "reset") result = reset();
    else throw new Error(`unknown message ${type}`);
    post({ id, ok: true, result });
  } catch (e) {
    post({ id, ok: false, error: String((e && e.message) || e) });
  }
};
