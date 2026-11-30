"""Browser entry point (runs inside Pyodide). JSON in, JSON out.

The web app writes the user's files into Pyodide's in-memory filesystem and calls
`run_json`. Nothing leaves the browser.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

from . import __version__
from .household import HouseholdConfig, MemberInput, run_household
from .models import AssetType, MemberProfile
from .reporting import checklist_rows, lot_rows, member_xirr, write_outputs
from .rules import TaxRules, default_harvest_cutoff, fy_label
from .sip_aging import HARVEST_BEFORE, SAFE, ST_HARVESTABLE, TRAP, WAIT


def _f(value: Any, default: float = 0.0) -> float:
    try:
        return float(value) if value not in (None, "") else default
    except (TypeError, ValueError):
        return default


def build_config(payload: dict[str, Any]) -> HouseholdConfig:
    as_of = date.fromisoformat(payload["as_of"]) if payload.get("as_of") else date.today()
    cutoff = date.fromisoformat(payload["cutoff"]) if payload.get("cutoff") else default_harvest_cutoff(as_of)
    members = []
    for m in payload.get("members", []):
        pan = str(m.get("pan", "")).strip().upper()
        if not pan:
            raise ValueError(f"Enter a PAN for {m.get('name') or 'every member'}.")
        profile = MemberProfile(
            pan=pan,
            name=str(m.get("name") or pan),
            relation=str(m.get("relation") or "self"),
            carry_forward_stcl=_f(m.get("carry_forward_stcl")),
            carry_forward_ltcl=_f(m.get("carry_forward_ltcl")),
            realized_stcg_adjustment=_f(m.get("realized_stcg")),
            realized_ltcg_adjustment=_f(m.get("realized_ltcg")),
        )
        members.append(MemberInput(profile, [Path(p) for p in m.get("files", [])], m.get("pdf_password") or None))
    if not members:
        raise ValueError("Add at least one member.")
    pans = [m.profile.pan for m in members]
    if len(set(pans)) != len(pans):
        raise ValueError("Each member needs a different PAN; tax pools are per PAN.")
    overrides: dict[str, dict] = {k.upper(): dict(v) for k, v in (payload.get("instruments") or {}).items()}
    for inst_id, price in (payload.get("prices") or {}).items():
        if _f(price) > 0:
            overrides.setdefault(inst_id.upper(), {})["price"] = _f(price)
    return HouseholdConfig(
        members=members,
        as_of=as_of,
        cutoff=cutoff,
        rules=TaxRules(surcharge=_f(payload.get("surcharge"))),
        price_files=[Path(p) for p in payload.get("price_files", [])],
        instrument_overrides=overrides,
        harvest_losses=bool(payload.get("harvest_losses", True)),
        harvest_gains=bool(payload.get("harvest_gains", True)),
    )


def run(payload: dict[str, Any]) -> dict[str, Any]:
    cfg = build_config(payload)
    result = run_household(cfg)
    outputs = {k: str(v) for k, v in write_outputs(result, payload.get("out_dir", "/out")).items()}

    missing: dict[str, str] = {}
    members_out = []
    for m in result.members:
        p = m.plan
        for inst_id in m.book.open_lots:
            inst = result.instruments.get(inst_id)
            if inst and inst.asset_type != AssetType.OTHER and inst_id not in result.prices:
                missing[inst_id] = inst.name
        rates = member_xirr(m, result)
        counts = {s: 0 for s in (SAFE, WAIT, HARVEST_BEFORE, ST_HARVESTABLE, TRAP)}
        for s in m.lots:
            if s.status in counts:
                counts[s.status] += 1
        members_out.append(
            {
                "name": m.profile.name,
                "relation": m.profile.relation,
                "pan": m.profile.masked_pan,
                "baseline_tax": p.baseline.tax,
                "final_tax": p.final.tax,
                "tax_saved": p.tax_saved,
                "friction": p.friction,
                "ltcg_reset": p.ltcg_reset,
                "future_tax_avoided": p.future_tax_avoided,
                "baseline_st": p.baseline_pools.st,
                "baseline_lt": p.baseline_pools.lt,
                "final_st": p.final_pools.st,
                "final_lt": p.final_pools.lt,
                "exemption_used": p.final.lt_exemption_used,
                "stcl_carry_forward": p.final.stcl_carry_forward,
                "ltcl_carry_forward": p.final.ltcl_carry_forward,
                "xirr_true": rates[0] if rates else None,
                "xirr_broker": rates[1] if rates else None,
                "lot_counts": counts,
                "actions": [
                    {
                        "kind": a.kind,
                        "instrument_id": a.instrument.id,
                        "instrument": a.instrument.name,
                        "is_mf": a.instrument.is_mutual_fund,
                        "units": a.units,
                        "price": a.price,
                        "value": a.value,
                        "st_gain": a.st_gain,
                        "lt_gain": a.lt_gain,
                        "exit_load": a.exit_load,
                    }
                    for a in p.actions
                ],
                "warnings": p.warnings,
            }
        )
    rules = cfg.rules
    return {
        "version": __version__,
        "as_of": cfg.as_of.isoformat(),
        "cutoff": cfg.cutoff.isoformat(),
        "fy": fy_label(result.members[0].plan.fy),
        "stcg_rate": rules.effective_stcg_rate,
        "ltcg_rate": rules.effective_ltcg_rate,
        "exemption": rules.ltcg_exemption,
        "totals": {
            "tax_saved": result.total_tax_saved,
            "friction": result.total_friction,
            "ltcg_reset": result.total_ltcg_reset,
            "baseline_tax": sum(m.plan.baseline.tax for m in result.members),
            "final_tax": sum(m.plan.final.tax for m in result.members),
        },
        "members": members_out,
        "lots": lot_rows(result),
        "checklist": checklist_rows(result),
        "missing_prices": [{"id": k, "name": v} for k, v in sorted(missing.items())],
        "outputs": outputs,
    }


def run_json(payload_json: str) -> str:
    try:
        return json.dumps({"ok": True, "result": run(json.loads(payload_json))})
    except Exception as e:  # Surface a readable message in the UI.
        return json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"})
