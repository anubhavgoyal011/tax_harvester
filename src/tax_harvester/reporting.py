"""Reports: Markdown summary, household execution checklist, CSV exports, PDF ledger."""

from __future__ import annotations

import csv
from pathlib import Path

from .household import HouseholdResult, MemberResult
from .ledger import (
    broker_view_cashflows,
    holding_cost_views,
    ledger_rows,
    true_cashflows,
    write_ledger_csv,
    xirr,
)
from .optimizer import GAIN_HARVEST, LOSS_HARVEST
from .pdf import write_text_pdf
from .rules import fy_label
from .sip_aging import HARVEST_BEFORE, SAFE, TRAP, WAIT

DISCLAIMER = (
    "Estimates only, not tax advice. Assumes listed equity shares / equity-oriented funds under "
    "Sections 111A/112A, no surcharge unless configured, and complete transaction history. "
    "Verify with your CA before acting."
)


def format_inr(amount: float, decimals: int = 0) -> str:
    """Indian digit grouping: 12345678.9 -> '1,23,45,679'."""
    neg = amount < 0
    s = f"{abs(amount):.{decimals}f}"
    whole, _, frac = s.partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups + [tail])
    out = whole + (f".{frac}" if frac else "")
    return f"-₹{out}" if neg else f"₹{out}"


def _units(u: float, mf: bool) -> str:
    return f"{u:,.3f}" if mf else f"{u:,.0f}"


def checklist_rows(result: HouseholdResult) -> list[dict[str, object]]:
    """Ordered, numbered steps across the household; every row names its PAN."""
    rows = []
    step = 1
    for m in result.members:
        for a in m.plan.actions:
            mf = a.instrument.is_mutual_fund
            rows.append(
                {
                    "step": step,
                    "member": m.profile.name,
                    "pan": m.profile.masked_pan,
                    "action": "REDEEM" if mf else "SELL",
                    "purpose": "Book loss" if a.kind == LOSS_HARVEST else "Use Rs 1.25L LTCG exemption",
                    "instrument_id": a.instrument.id,
                    "instrument": a.instrument.name,
                    "units": round(a.units, 3),
                    "approx_value": round(a.value, 2),
                    "stcg": round(a.st_gain, 2),
                    "ltcg": round(a.lt_gain, 2),
                    "exit_load": round(a.exit_load, 2),
                    "when": f"by {result.config.cutoff.isoformat()}",
                }
            )
            step += 1
            rows.append(
                {
                    "step": step,
                    "member": m.profile.name,
                    "pan": m.profile.masked_pan,
                    "action": "BUY BACK",
                    "purpose": "Stay invested at the reset cost",
                    "instrument_id": a.instrument.id,
                    "instrument": a.instrument.name,
                    "units": round(a.units, 3),
                    "approx_value": round(a.value, 2),
                    "stcg": 0,
                    "ltcg": 0,
                    "exit_load": 0,
                    "when": (
                        "after redemption is processed (new units restart the exit-load clock)"
                        if mf
                        else "next trading day (same-day buy+sell nets off as intraday)"
                    ),
                }
            )
            step += 1
    return rows


def write_csv(path: str | Path, rows: list[dict[str, object]]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        if not rows:
            f.write("")
            return
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def lot_rows(result: HouseholdResult) -> list[dict[str, object]]:
    rows = []
    for m in result.members:
        for s in m.lots:
            rows.append(
                {
                    "member": m.profile.name,
                    "pan": m.profile.masked_pan,
                    "instrument_id": s.instrument.id,
                    "instrument": s.instrument.name,
                    "buy_date": s.lot.buy_date.isoformat(),
                    "units": round(s.lot.units, 3),
                    "buy_price": round(s.lot.cost_per_unit, 4),
                    "price": round(s.price, 4),
                    "unrealized_gain": round(s.unrealized_gain, 2),
                    "days_held": s.days_held,
                    "long_term_on": s.long_term_on.isoformat(),
                    "exit_load_free_on": s.exit_load_free_on.isoformat() if s.exit_load_free_on else "",
                    "exit_load_now": round(s.exit_load_now, 2),
                    "status": s.status,
                    "days_to_wait": s.days_to_wait,
                    "estimated_benefit": round(s.estimated_benefit, 2),
                    "note": s.note,
                }
            )
    return rows


def member_xirr(m: MemberResult, result: HouseholdResult) -> tuple[float, float] | None:
    """(XIRR on true cost, XIRR implied by the post-harvest broker view), if harvesting."""
    if not m.plan.actions:
        return None
    value = sum(
        sum(l.units for l in lots) * result.prices[i]
        for i, lots in m.book.open_lots.items()
        if i in result.prices
    )
    txns = [t for t in m.parsed.transactions if t.instrument_id in result.prices]
    true_r = xirr(true_cashflows(txns, value, m.plan.as_of))
    broker_r = xirr(broker_view_cashflows(m.plan, txns, value))
    if true_r is None or broker_r is None:
        return None
    return true_r, broker_r


def _xirr_line(m: MemberResult, result: HouseholdResult) -> str | None:
    rates = member_xirr(m, result)
    if rates is None:
        return None
    true_r, broker_r = rates
    return (
        f"- XIRR on true cost: **{true_r:.2%}**. What the post-harvest broker statement would imply: "
        f"{broker_r:.2%}. Use `true_cost_ledger.csv` to keep the real baseline."
    )


def markdown_report(result: HouseholdResult) -> str:
    cfg = result.config
    fy = fy_label(result.members[0].plan.fy) if result.members else ""
    out = [
        f"# Tax Harvest Plan — {fy}",
        "",
        f"As of **{cfg.as_of}** · execute by **{cfg.cutoff}** · "
        f"STCG {cfg.rules.effective_stcg_rate:.1%} · LTCG {cfg.rules.effective_ltcg_rate:.1%} "
        f"above {format_inr(cfg.rules.ltcg_exemption)}",
        "",
        "## Household summary",
        "",
        "| Member | PAN | Tax before | Tax after | Tax saved | Exit load + costs | LTCG reset tax-free |",
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    for m in result.members:
        p = m.plan
        out.append(
            f"| {m.profile.name} | {m.profile.masked_pan} | {format_inr(p.baseline.tax)} | "
            f"{format_inr(p.final.tax)} | **{format_inr(p.tax_saved)}** | {format_inr(p.friction)} | "
            f"{format_inr(p.ltcg_reset)} |"
        )
    if len(result.members) > 1:
        out.append(
            f"| **Household** | | | | **{format_inr(result.total_tax_saved)}** | "
            f"{format_inr(result.total_friction)} | {format_inr(result.total_ltcg_reset)} |"
        )
    out += ["", "Tax pools are computed separately for each PAN; nothing is offset across members.", ""]

    for m in result.members:
        p = m.plan
        out += [f"## {m.profile.name} ({m.profile.masked_pan})", ""]
        out += [
            f"- Realised this FY: STCG {format_inr(p.baseline_pools.st)}, LTCG {format_inr(p.baseline_pools.lt)}",
            f"- After plan: STCG {format_inr(p.final_pools.st)}, LTCG {format_inr(p.final_pools.lt)}; "
            f"LTCG exemption used {format_inr(p.final.lt_exemption_used)} of {format_inr(cfg.rules.ltcg_exemption)}",
        ]
        if p.final.stcl_carry_forward or p.final.ltcl_carry_forward:
            out.append(
                f"- Losses to carry forward (file ITR on time): STCL {format_inr(p.final.stcl_carry_forward)}, "
                f"LTCL {format_inr(p.final.ltcl_carry_forward)}"
            )
        if p.ltcg_reset:
            out.append(
                f"- Gain harvesting resets {format_inr(p.ltcg_reset)} of gains tax-free "
                f"(≈{format_inr(p.future_tax_avoided)} less LTCG tax later)."
            )
        line = _xirr_line(m, result)
        if line:
            out.append(line)
        out.append("")
        if p.actions:
            out += [
                "| Engine | Instrument | Units (FIFO) | Value | STCG | LTCG | Exit load |",
                "|---|---|---:|---:|---:|---:|---:|",
            ]
            for a in p.actions:
                engine = "Loss harvest" if a.kind == LOSS_HARVEST else "Gain harvest"
                out.append(
                    f"| {engine} | {a.instrument.name} | {_units(a.units, a.instrument.is_mutual_fund)} | "
                    f"{format_inr(a.value)} | {format_inr(a.st_gain)} | {format_inr(a.lt_gain)} | "
                    f"{format_inr(a.exit_load)} |"
                )
            out.append("")
        else:
            out += ["No trades improve this PAN's tax position.", ""]

        flagged = [s for s in m.lots if s.status in {WAIT, HARVEST_BEFORE, TRAP}]
        counts = {k: sum(1 for s in m.lots if s.status == k) for k in (SAFE, WAIT, HARVEST_BEFORE, TRAP)}
        if m.lots:
            out += [
                f"**SIP lot aging:** {counts[SAFE]} safe · {counts[WAIT]} wait · "
                f"{counts[HARVEST_BEFORE]} harvest-before-LT · {counts[TRAP]} trap",
                "",
            ]
        if flagged:
            out += ["| Status | Fund | Bought | Units | Gain | Exit load now | Note |", "|---|---|---|---:|---:|---:|---|"]
            for s in sorted(flagged, key=lambda s: (s.status, s.long_term_on)):
                out.append(
                    f"| {s.status} | {s.instrument.name} | {s.lot.buy_date} | {s.lot.units:,.3f} | "
                    f"{format_inr(s.unrealized_gain)} | {format_inr(s.exit_load_now)} | {s.note} |"
                )
            out.append("")
        for w in p.warnings:
            out.append(f"> ⚠️ {w}")
        if p.warnings:
            out.append("")

    steps = checklist_rows(result)
    out += ["## Household execution checklist", ""]
    if steps:
        for s in steps:
            mf = result.instruments[str(s["instrument_id"])].is_mutual_fund
            out.append(
                f"{s['step']}. [ ] **{s['member']}** ({s['pan']}): {s['action']} "
                f"{_units(float(s['units']), mf)} units of "
                f"{s['instrument']} — {s['purpose']}; {s['when']}"
            )
    else:
        out.append("Nothing to do this year.")
    out += ["", "---", f"_{DISCLAIMER}_", ""]
    return "\n".join(out)


def ledger_pdf_lines(result: HouseholdResult) -> list[str]:
    lines = [f"TRUE COST LEDGER  (as of {result.config.as_of})", ""]
    header = f"{'Member':<12} {'Instrument':<34} {'Bought':<10} {'Units':>12} {'Orig px':>10} {'Reset px':>10} {'Gain':>12} {'Term':<4}"
    for m in result.members:
        rows = ledger_rows(m.plan)
        if not rows:
            continue
        lines += [header, "-" * len(header)]
        for r in rows:
            lines.append(
                f"{str(r['member'])[:12]:<12} {str(r['instrument'])[:34]:<34} {r['original_buy_date']:<10} "
                f"{r['units']:>12,.3f} {r['original_price']:>10,.2f} {r['reset_price']:>10,.2f} "
                f"{r['realized_gain']:>12,.0f} {r['term']:<4}"
            )
        lines.append("")
        views = holding_cost_views(m.plan, m.book)
        if views:
            lines.append(f"{m.profile.name}: average cost after harvest (keep the TRUE figure for returns)")
            for v in views:
                lines.append(
                    f"  {v.instrument[:40]:<40} units {v.units:>12,.3f}  true avg {v.true_avg_cost:>10,.2f}  "
                    f"broker avg {v.broker_avg_cost:>10,.2f}"
                )
            lines.append("")
    if len(lines) == 2:
        lines.append("No harvesting trades recommended.")
    lines += ["", DISCLAIMER]
    return lines


def write_outputs(result: HouseholdResult, out_dir: str | Path) -> dict[str, Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    paths = {
        "report": out / "report.md",
        "checklist": out / "checklist.csv",
        "lots": out / "sip_lot_aging.csv",
        "ledger_csv": out / "true_cost_ledger.csv",
        "ledger_pdf": out / "true_cost_ledger.pdf",
    }
    paths["report"].write_text(markdown_report(result), encoding="utf-8")
    write_csv(paths["checklist"], checklist_rows(result))
    write_csv(paths["lots"], lot_rows(result))
    write_ledger_csv(paths["ledger_csv"], [m.plan for m in result.members])
    write_text_pdf(paths["ledger_pdf"], ledger_pdf_lines(result), title="True Cost Ledger")
    return paths
