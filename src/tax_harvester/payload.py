"""Browser-side anonymous payload builder (runs in Pyodide, in a Web Worker).

Turns the user's files into:
  * `payload`: what the server needs to plan. Opaque position ids, coarse kind and
    venue, price, exit-load rule and FIFO lots. No PAN, names, ISINs or folios.
  * `names`: the local key that maps ids back to fund/stock names. It never leaves
    the browser; the UI uses it to label the plan the server returns.
  * `needs_attention` / `not_analysed`: positions left out, each with a reason code.

Position ids are shuffled on every run, so the server can't link two runs.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from .lots import build_lot_book
from .models import UNIT_EPS, AssetType, Instrument
from .parsers import ParseResult, load_file, read_csv_rows
from .rules import financial_year, fy_bounds

RULES_VERSION = "fy2026-27.r1"

# Venue enums shared with the server schema.
ZERODHA_KITE = "ZERODHA_KITE"
ZERODHA_COIN = "ZERODHA_COIN"
MF_FOLIO = "MF_FOLIO"
OTHER_BROKER = "OTHER_BROKER"

_SURCHARGE = {"0": "0", "0.10": "0.10", "0.15": "0.15"}


@dataclass
class MemberFiles:
    label: str  # "Self", "Spouse", ...
    pan: str  # stays in the browser
    files: list[Path]
    password: str | None = None
    surcharge: str = "0"
    other_st: float = 0.0  # rupees, gains booked elsewhere this FY (negative = loss)
    other_lt: float = 0.0
    bf_stcl: float = 0.0
    bf_ltcl: float = 0.0


@dataclass
class BuildResult:
    payload: dict[str, Any]
    names: dict[str, dict[str, str]]
    needs_attention: list[dict[str, str]] = field(default_factory=list)
    not_analysed: list[dict[str, str]] = field(default_factory=list)
    notices: list[dict[str, str]] = field(default_factory=list)  # informational, still planned
    summary: dict[str, Any] = field(default_factory=dict)


def _venue_for_file(path: Path) -> tuple[str, str]:
    """(venue for stocks, venue for MFs) based on which parser reads the file."""
    from .parsers import zerodha

    suffix = path.suffix.lower()
    if suffix in (".pdf", ".json"):
        return OTHER_BROKER, MF_FOLIO
    if suffix == ".csv":
        headers, _ = read_csv_rows(path)
        if zerodha.looks_like(headers):
            return ZERODHA_KITE, ZERODHA_COIN
    return OTHER_BROKER, OTHER_BROKER


def _kind(inst: Instrument) -> str:
    if inst.asset_type == AssetType.STOCK:
        return "STOCK"
    n = inst.name.lower()
    if "elss" in n or "tax saver" in n or "taxsaver" in n:
        return "ELSS"
    return "EQUITY_MF"


def _exit_load(inst: Instrument, kind: str) -> dict[str, int]:
    """Exit-load rule. Until the curated fund-rules table lands, index funds and
    ETFs are assumed load-free and other equity funds use the parser default."""
    if kind == "STOCK" or kind == "ELSS":
        return {"bps": 0, "days": 0}
    n = inst.name.lower()
    if "index" in n or "etf" in n or "nifty" in n or "sensex" in n:
        return {"bps": 0, "days": 0}
    return {"bps": int(round(inst.exit_load_rate * 10_000)), "days": int(inst.exit_load_days)}


def _num(x: float, dp: int) -> str:
    s = f"{x:.{dp}f}"
    return s.rstrip("0").rstrip(".") if "." in s else s


def _paise(rupees: float) -> int:
    return int(round(rupees * 100))


def build_payload(
    members: list[MemberFiles],
    as_of: date,
    execution_date: date,
    prices: dict[str, float] | None = None,
    rng: random.Random | None = None,
) -> BuildResult:
    if not 1 <= len(members) <= 3:
        raise ValueError("Add between 1 and 3 people.")
    rng = rng or random.SystemRandom()
    fy_start, fy_end = fy_bounds(financial_year(execution_date))

    raw_positions: list[tuple[int, dict[str, Any], dict[str, str]]] = []
    pans_out: list[dict[str, Any]] = []
    needs: list[dict[str, str]] = []
    not_analysed: list[dict[str, str]] = []
    notices: list[dict[str, str]] = []
    counts = {"stock_trades": 0, "mf_transactions": 0, "people": len(members)}

    for slot, m in enumerate(members, start=1):
        parsed = ParseResult()
        venue_of: dict[str, str] = {}
        for f in m.files:
            pr = load_file(f, m.pan, m.password)
            stock_venue, mf_venue = _venue_for_file(f)
            for inst_id, inst in pr.instruments.items():
                venue_of.setdefault(inst_id, stock_venue if inst.asset_type == AssetType.STOCK else mf_venue)
            parsed.merge(pr)
        all_prices = dict(parsed.prices)
        all_prices.update(prices or {})
        for t in parsed.transactions:
            inst = parsed.instruments.get(t.instrument_id)
            if inst is not None and inst.asset_type == AssetType.STOCK:
                counts["stock_trades"] += 1
            else:
                counts["mf_transactions"] += 1

        book = build_lot_book(parsed.transactions, parsed.instruments)
        broken = {w.split(":", 1)[0] for w in book.warnings}

        realized_st = realized_lt = 0.0
        for r in book.realized:
            if fy_start <= r.sell_date <= fy_end and r.instrument_id not in broken:
                if r.long_term:
                    realized_lt += r.gain
                else:
                    realized_st += r.gain

        for inst_id, lots in sorted(book.open_lots.items()):
            inst = parsed.instruments.get(inst_id)
            name = inst.name if inst else inst_id
            label = {"name": name, "instrument_id": inst_id, "member": m.label, "folio": inst.folio if inst else ""}
            if inst is None or inst.asset_type == AssetType.OTHER:
                not_analysed.append({**label, "reason": "NOT_EQUITY"})
                continue
            if inst_id in broken:
                needs.append({**label, "reason": "HISTORY_INCOMPLETE"})
                continue
            if any(l.cost_per_unit <= 0 for l in lots):
                needs.append({**label, "reason": "BONUS_OR_SPLIT_CHECK"})
                continue
            price = all_prices.get(inst_id)
            if not price or price <= 0:
                needs.append({**label, "reason": "PRICE_MISSING"})
                continue
            kind = _kind(inst)
            if kind != "STOCK" and "regular" in name.lower() and "direct" not in name.lower():
                notices.append({**label, "reason": "REGULAR_PLAN"})
            pos = {
                "kind": kind,
                "venue": venue_of.get(inst_id, OTHER_BROKER),
                "price": _num(price, 4),
                "exit_load": _exit_load(inst, kind),
                "lots": [
                    {"buy_date": l.buy_date.isoformat(), "units": _num(l.units, 3), "unit_cost": _num(l.cost_per_unit, 4)}
                    for l in lots
                    if l.units > UNIT_EPS
                ],
            }
            raw_positions.append((slot, pos, {**label, "venue": pos["venue"]}))

        pans_out.append(
            {
                "slot": slot,
                "surcharge": _SURCHARGE.get(m.surcharge, "0"),
                "realized": {"st_paise": _paise(realized_st), "lt_paise": _paise(realized_lt)},
                "other_gains": {"st_paise": _paise(m.other_st), "lt_paise": _paise(m.other_lt)},
                "brought_forward": {"stcl_paise": _paise(max(m.bf_stcl, 0)), "ltcl_paise": _paise(max(m.bf_ltcl, 0))},
                "positions": [],
            }
        )

    # Random, per-run ids: the server can't link this run to any other.
    order = list(range(len(raw_positions)))
    rng.shuffle(order)
    names: dict[str, dict[str, str]] = {}
    for n, idx in enumerate(order, start=1):
        slot, pos, label = raw_positions[idx]
        pid = f"p{n}"
        pans_out[slot - 1]["positions"].append({"id": pid, **pos})
        names[pid] = label
    for p in pans_out:
        p["positions"].sort(key=lambda x: int(x["id"][1:]))

    payload = {
        "rules_version": RULES_VERSION,
        "as_of": as_of.isoformat(),
        "execution_date": execution_date.isoformat(),
        "pans": pans_out,
    }
    counts["positions"] = len(raw_positions)
    counts["lots"] = sum(len(p["lots"]) for _, p, _ in raw_positions)
    return BuildResult(payload, names, needs, not_analysed, notices, counts)
