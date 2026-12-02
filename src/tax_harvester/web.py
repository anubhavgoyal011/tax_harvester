"""Browser entry point (runs inside Pyodide). JSON in, JSON out.

The web app writes the user's files into Pyodide's in-memory filesystem and calls
`build_payload_json`. It returns the anonymous payload for the server plus the local
id -> name map. The map, PANs and files never leave the browser.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Any

from . import __version__
from .payload import MemberFiles, build_payload


def _f(value: Any) -> float:
    try:
        return float(value) if value not in (None, "") else 0.0
    except (TypeError, ValueError):
        return 0.0


def build(request: dict[str, Any]) -> dict[str, Any]:
    members = []
    for m in request.get("members", []):
        pan = str(m.get("pan", "")).strip().upper()
        if not pan:
            raise ValueError(f"No PAN found for {m.get('label') or 'a person'}.")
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
    """Never raises: errors come back as {"ok": false, "error": ...} for the UI."""
    try:
        return json.dumps({"ok": True, **build(json.loads(request_json))})
    except Exception as e:  # noqa: BLE001 - surfaced to the user verbatim
        return json.dumps({"ok": False, "error": str(e)})
