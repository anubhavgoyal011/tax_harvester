"""Command line: build the anonymous payload the TaxHarvest server plans from.

    tax-harvester payload --member Self=ABCDE1234F --file Self=cas.json --file Self=tradebook.csv \
        --member Spouse=PQRSX6789K --file Spouse=spouse.csv --out payload.json --names names.json

`payload.json` is safe to send to the server (no PAN, names, ISINs or folios).
`names.json` maps position ids back to instruments and stays on your machine.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

from . import __version__
from .payload import MemberFiles, build_payload


def _pairs(values: list[str], what: str) -> list[tuple[str, str]]:
    out = []
    for v in values:
        if "=" not in v:
            raise SystemExit(f"--{what} expects LABEL=VALUE, got {v!r}")
        k, _, val = v.partition("=")
        out.append((k.strip(), val.strip()))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="tax-harvester")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("payload", help="build the anonymous payload")
    p.add_argument("--member", action="append", required=True, help="LABEL=PAN (up to 3)")
    p.add_argument("--file", action="append", default=[], help="LABEL=path (repeat)")
    p.add_argument("--password", action="append", default=[], help="LABEL=CAS PDF password")
    p.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    p.add_argument("--execution-date", type=date.fromisoformat, default=date.today())
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--names", type=Path, required=True)
    a = ap.parse_args(argv)

    files: dict[str, list[Path]] = {}
    for label, path in _pairs(a.file, "file"):
        files.setdefault(label, []).append(Path(path))
    passwords = dict(_pairs(a.password, "password"))
    members = [
        MemberFiles(label, pan.upper(), files.get(label, []), passwords.get(label))
        for label, pan in _pairs(a.member, "member")
    ]
    res = build_payload(members, a.as_of, a.execution_date)
    a.out.write_text(json.dumps(res.payload, indent=2), encoding="utf-8")
    a.names.write_text(
        json.dumps({"names": res.names, "needs_attention": res.needs_attention, "not_analysed": res.not_analysed}, indent=2),
        encoding="utf-8",
    )
    s = res.summary
    print(f"{s['positions']} positions, {s['lots']} lots for {s['people']} people -> {a.out}", file=sys.stderr)
    for n in res.needs_attention:
        print(f"  needs attention: {n['name']} ({n['reason']})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
