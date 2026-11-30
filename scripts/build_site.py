"""Builds the static GitHub Pages site into _site/.

    python scripts/build_site.py            # then: python -m http.server -d _site 8000
"""

from __future__ import annotations

import shutil
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "_site"


def main() -> None:
    if OUT.exists():
        shutil.rmtree(OUT)
    shutil.copytree(ROOT / "web", OUT)
    # The Python engine, loaded by Pyodide in the browser.
    with zipfile.ZipFile(OUT / "tax_harvester.zip", "w", zipfile.ZIP_DEFLATED) as zf:
        pkg = ROOT / "src" / "tax_harvester"
        for path in sorted(pkg.rglob("*.py")):
            zf.write(path, path.relative_to(ROOT / "src"))
    shutil.copytree(ROOT / "examples", OUT / "examples")
    (OUT / ".nojekyll").write_text("")
    print(f"Built {OUT}")


if __name__ == "__main__":
    main()
