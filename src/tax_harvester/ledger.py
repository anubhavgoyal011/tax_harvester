"""Post-harvest "True Cost" ledger.

After a sell-and-rebuy the broker / RTA shows the rebuy price as your average cost,
so your portfolio XIRR and absolute return look wrong. This ledger keeps the original
buy price and date of every harvested unit next to its reset price, and exports
cashflows on the original dates so XIRR can be computed on the true baseline.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from .lots import LotBook
from .models import Side, Transaction
from .optimizer import MemberPlan

LEDGER_FIELDS = [
    "member",
    "pan",
    "instrument_id",
    "instrument",
    "action",
    "original_buy_date",
    "units",
    "original_price",
    "original_cost",
    "reset_date",
    "reset_price",
    "reset_value",
    "realized_gain",
    "term",
    "exit_load",
]


@dataclass(frozen=True)
class HoldingCostView:
    member: str
    instrument_id: str
    instrument: str
    units: float
    true_avg_cost: float
    broker_avg_cost: float

    @property
    def true_invested(self) -> float:
        return self.units * self.true_avg_cost

    @property
    def broker_invested(self) -> float:
        return self.units * self.broker_avg_cost


def ledger_rows(plan: MemberPlan) -> list[dict[str, object]]:
    rows = []
    for a in plan.actions:
        for s in a.slices:
            rows.append(
                {
                    "member": plan.member.name,
                    "pan": plan.member.masked_pan,
                    "instrument_id": a.instrument.id,
                    "instrument": a.instrument.name,
                    "action": a.kind,
                    "original_buy_date": s.lot.buy_date.isoformat(),
                    "units": round(s.units, 4),
                    "original_price": round(s.lot.cost_per_unit, 4),
                    "original_cost": round(s.units * s.lot.cost_per_unit, 2),
                    "reset_date": a.sell_date.isoformat(),
                    "reset_price": round(a.price, 4),
                    "reset_value": round(s.units * a.price, 2),
                    "realized_gain": round(s.gain(a.price), 2),
                    "term": "LTCG" if s.long_term else "STCG",
                    "exit_load": round(s.units * s.exit_load_per_unit, 2),
                }
            )
    return rows


def holding_cost_views(plan: MemberPlan, book: LotBook) -> list[HoldingCostView]:
    """True vs. broker-reported average cost for every instrument touched by the plan."""
    out = []
    for a_id in sorted({a.instrument.id for a in plan.actions}):
        actions = [a for a in plan.actions if a.instrument.id == a_id]
        lots = book.open_lots.get(a_id, [])
        units = sum(l.units for l in lots)
        if units <= 0:
            continue
        true_cost = sum(l.cost for l in lots)
        sold_units = sum(a.units for a in actions)
        sold_original = sum(a.original_cost for a in actions)
        broker_cost = true_cost - sold_original + sold_units * actions[0].price
        out.append(
            HoldingCostView(
                member=plan.member.name,
                instrument_id=a_id,
                instrument=actions[0].instrument.name,
                units=units,
                true_avg_cost=true_cost / units,
                broker_avg_cost=broker_cost / units,
            )
        )
    return out


def write_ledger_csv(path: str | Path, plans: list[MemberPlan]) -> int:
    rows = [r for p in plans for r in ledger_rows(p)]
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=LEDGER_FIELDS)
        w.writeheader()
        w.writerows(rows)
    return len(rows)


def true_cashflows(transactions: list[Transaction], terminal_value: float, as_of: date) -> list[tuple[date, float]]:
    """Investor cashflows on original dates (buys negative), plus today's value."""
    flows = [(t.date, -t.units * t.price if t.side == Side.BUY else t.units * t.price) for t in transactions]
    flows.append((as_of, terminal_value))
    return sorted(flows)


def broker_view_cashflows(
    plan: MemberPlan, transactions: list[Transaction], terminal_value: float
) -> list[tuple[date, float]]:
    """Cashflows as they look after the reset: harvested units appear bought on the reset date.

    Harvesting itself is cash-neutral (sell + rebuy), but the broker's holding statement
    drops the original buy and shows a fresh buy at the reset price. This reconstructs
    that distorted view, for comparison only.
    """
    flows = true_cashflows(transactions, terminal_value, plan.as_of)
    for a in plan.actions:
        for s in a.slices:
            flows.append((s.lot.buy_date, s.units * s.lot.cost_per_unit))  # remove original buy
            flows.append((a.sell_date, -s.units * a.price))  # broker shows a fresh buy
    return sorted(flows)


def xirr(cashflows: list[tuple[date, float]]) -> float | None:
    """Annualised IRR for dated cashflows, by bisection. None if undefined."""
    flows = [(d, v) for d, v in cashflows if abs(v) > 1e-9]
    if not flows or not any(v > 0 for _, v in flows) or not any(v < 0 for _, v in flows):
        return None
    t0 = min(d for d, _ in flows)
    years = [((d - t0).days / 365.0, v) for d, v in flows]

    def npv(r: float) -> float:
        return sum(v / (1 + r) ** t for t, v in years)

    lo, hi = -0.9999, 1.0
    while npv(hi) > 0 and hi < 1e6:
        hi *= 2
    f_lo, f_hi = npv(lo), npv(hi)
    if f_lo * f_hi > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2
        f_mid = npv(mid)
        if abs(f_mid) < 1e-7:
            break
        if (f_mid > 0) == (f_lo > 0):
            lo, f_lo = mid, f_mid
        else:
            hi = mid
    return (lo + hi) / 2
