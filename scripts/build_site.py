"""Builds the static GitHub Pages site into _site/.

    python scripts/build_site.py            # then: python -m http.server -d _site 8000
    python scripts/build_site.py --offline  # skip the CAS PDF reader bundle (no network)

The CAS PDF reader (casparser + its pure-Python deps) is vendored into
`pdf_reader.zip` at build time instead of being installed with micropip in the
browser: casparser-isin depends on rapidfuzz, which has no WebAssembly build, and
micropip's `deps=False` mode is unreliable. Wheels are pinned and hash-checked.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import shutil
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "_site"

# Pure-Python packages bundled for in-browser CAS PDF parsing. Compiled deps
# (cryptography, pydantic, sqlite3, ...) come from Pyodide's own package set.
PDF_READER_WHEELS = [
    ("casparser", "0.9.1"),  # >= 1.0 needs pypdfium2 (no Pyodide build)
    ("casparser-isin", "2026.6.9"),
    ("pdfminer.six", "20260107"),
    ("colorama", "0.4.6"),
]


def _pure_wheel(name: str, version: str) -> tuple[str, bytes]:
    with urllib.request.urlopen(f"https://pypi.org/pypi/{name}/{version}/json", timeout=60) as r:
        meta = json.load(r)
    files = [f for f in meta["urls"] if f["filename"].endswith("-none-any.whl")]
    if not files:
        raise RuntimeError(f"{name}=={version}: no pure-Python wheel on PyPI")
    f = files[0]
    with urllib.request.urlopen(f["url"], timeout=120) as r:
        data = r.read()
    if hashlib.sha256(data).hexdigest() != f["digests"]["sha256"]:
        raise RuntimeError(f"{f['filename']}: sha256 mismatch")
    return f["filename"], data


def build_pdf_reader(dest: Path) -> None:
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as out:
        for name, version in PDF_READER_WHEELS:
            filename, data = _pure_wheel(name, version)
            with zipfile.ZipFile(io.BytesIO(data)) as whl:
                for item in whl.infolist():
                    if item.is_dir():
                        continue
                    out.writestr(item.filename, whl.read(item))
            print(f"  bundled {filename}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--offline", action="store_true", help="Skip the CAS PDF reader bundle.")
    args = parser.parse_args()

    if OUT.exists():
        shutil.rmtree(OUT)
    shutil.copytree(ROOT / "web", OUT)
    # The Python engine, loaded by Pyodide in the browser.
    with zipfile.ZipFile(OUT / "tax_harvester.zip", "w", zipfile.ZIP_DEFLATED) as zf:
        pkg = ROOT / "src" / "tax_harvester"
        for path in sorted(pkg.rglob("*.py")):
            zf.write(path, path.relative_to(ROOT / "src"))
    shutil.copytree(ROOT / "examples", OUT / "examples")
    if not args.offline:
        build_pdf_reader(OUT / "pdf_reader.zip")
    _cache_bust(OUT)
    (OUT / ".nojekyll").write_text("")
    print(f"Built {OUT}")


def _cache_bust(site: Path) -> None:
    """Appends ?v=<content hash> to asset URLs so browsers never run a stale build.

    GitHub Pages serves files with a 10-minute cache, which otherwise keeps old
    app.js / engine zips alive after a deploy.
    """
    def digest(name: str) -> str:
        p = site / name
        return hashlib.sha256(p.read_bytes()).hexdigest()[:10] if p.exists() else "0"

    app = site / "app.js"
    js = app.read_text(encoding="utf-8")
    for name in ("tax_harvester.zip", "pdf_reader.zip"):
        js = js.replace(f'"{name}"', f'"{name}?v={digest(name)}"')
    app.write_text(js, encoding="utf-8")
    html = site / "index.html"
    text = html.read_text(encoding="utf-8")
    for name in ("app.js", "styles.css"):
        text = text.replace(f'"{name}"', f'"{name}?v={digest(name)}"')
    html.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
