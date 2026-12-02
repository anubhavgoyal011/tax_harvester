"""Browser entry points (run inside Pyodide, in a Web Worker). JSON in, JSON out.

The worker writes the user's files into Pyodide's in-memory filesystem and calls:
  * `detect_json`: what each file is, which PANs it holds, and quick counts.
    CAS PDFs are decrypted once here and cached as casparser JSON next to the PDF.
  * `build_payload_json`: the anonymous payload for the server plus the local
    id -> name map. The map, PANs and files never leave the browser.
Errors come back as {"ok": false, "error": ...}; nothing raises into JavaScript.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Any

from . import __version__
from .parsers import read_csv_rows
from .payload import MemberFiles, build_payload


def _f(value: Any) -> float:
    try:
        return float(value) if value not in (None, "") else 0.0
    except (TypeError, ValueError):
        return 0.0


def _cas_summary(data: dict[str, Any]) -> dict[str, Any]:
    pans, schemes, txns = set(), 0, 0
    for folio in data.get("folios", []):
        pan = str(folio.get("PAN") or folio.get("pan") or "").strip().upper()
        if pan:
            pans.add(pan)
        for s in folio.get("schemes", []):
            schemes += 1
            txns += len(s.get("transactions", []))
    period = data.get("statement_period") or {}
    return {
        "kind": "CAS",
        "pans": sorted(pans),
        "schemes": schemes,
        "transactions": txns,
        "cas_type": str(data.get("cas_type") or "").upper(),
        "period": {"from": str(period.get("from", "")), "to": str(period.get("to", ""))},
    }


def detect_file(path: Path, password: str | None) -> dict[str, Any]:
    from .parsers import zerodha

    suffix = path.suffix.lower()
    if suffix == ".pdf":
        from .parsers.casparser_json import read_pdf

        data = read_pdf(path, password)
        cached = path.with_suffix(".cas.json")
        cached.write_text(json.dumps(data, default=str), encoding="utf-8")
        return {**_cas_summary(data), "path": str(cached)}
    if suffix == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
        if "folios" not in data:
            raise ValueError(f"{path.name}: not a casparser CAS JSON file.")
        return {**_cas_summary(data), "path": str(path)}
    if suffix == ".csv":
        headers, rows = read_csv_rows(path)
        kind = "ZERODHA" if zerodha.looks_like(headers) else "GENERIC"
        if kind == "GENERIC" and not {"date", "side"}.issubset(headers):
            raise ValueError(f"{path.name}: unknown CSV layout. Use the TaxHarvest CSV template.")
        return {"kind": kind, "pans": [], "transactions": len(rows), "path": str(path)}
    raise ValueError(f"{path.name}: unsupported file type (use PDF, CSV or JSON).")


def detect_json(request_json: str) -> str:
    req = json.loads(request_json)
    out = []
    for f in req.get("files", []):
        try:
            out.append({"id": f["id"], "ok": True, **detect_file(Path(f["path"]), f.get("password") or None)})
        except Exception as e:  # noqa: BLE001 - shown to the user
            msg = str(e)
            code = "PASSWORD" if "password" in msg.lower() else "UNREADABLE"
            out.append({"id": f["id"], "ok": False, "code": code, "error": msg})
    return json.dumps({"ok": True, "files": out})


def build(request: dict[str, Any]) -> dict[str, Any]:
    members = []
    for i, m in enumerate(request.get("members", []), start=1):
        # People with only broker CSVs may have no PAN in their files; a local
        # placeholder keeps their tax pool separate. PANs never leave the browser.
        pan = str(m.get("pan") or "").strip().upper() or f"PERSON{i}"
        members.append(
            MemberFiles(
                label=str(m.get("label") or "Self"),
                pan=pan,
                files=[Path(p) for p in m.get("files", [])],
                password=m.get("password") or None,
                surcharge=str(m.get("surcharge") or "0"),
                other_st=_f(m.get("other_st")),
                other_lt=_f(m.get("other_lt")),
                bf_stcl=_f(m.get("bf_stcl")),
                bf_ltcl=_f(m.get("bf_ltcl")),
            )
        )
    pans = [m.pan for m in members]
    if len(set(pans)) != len(pans):
        raise ValueError("Each person needs a different PAN; tax pools are per PAN.")
    today = date.today()
    as_of = date.fromisoformat(request["as_of"]) if request.get("as_of") else today
    execution = date.fromisoformat(request["execution_date"]) if request.get("execution_date") else today
    prices = {k.upper(): _f(v) for k, v in (request.get("prices") or {}).items() if _f(v) > 0}
    res = build_payload(members, as_of, execution, prices)
    return {"version": __version__, **asdict(res)}


def build_payload_json(request_json: str) -> str:
    try:
        return json.dumps({"ok": True, **build(json.loads(request_json))})
    except Exception as e:  # noqa: BLE001 - surfaced to the user verbatim
        return json.dumps({"ok": False, "error": str(e)})
