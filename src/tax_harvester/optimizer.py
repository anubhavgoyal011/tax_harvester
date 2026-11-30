"""Dual-engine optimiser: loss harvesting plus Rs 1.25L LTCG gain harvesting.

Model
-----
Every recommendation is "sell N units of instrument X today and buy them back".
Because sales are FIFO, selling N units always consumes the oldest lots first, so
reaching a loss lot may require realising gains on older lots first. `SaleCurve`
captures that: for any N it returns the ST gain, LT gain and frictional cost
(exit load + transaction costs) of selling the first N units.

Loss engine
    Greedy search over instruments. Within a single lot, value is concave in the
    units sold (tax is convex in each pool, friction is linear), so a ternary
    search finds the best stopping point in each lot segment. Each round the
    move with the largest net rupee improvement (tax saved - friction) is taken.

Gain engine
    After losses are planned, sells long-term, exit-load-free gain lots (in FIFO
    order) up to the point where the FY tax would start to rise, i.e. it fills
    the Section 112A exemption without consuming carried-forward losses. The
    rebuy resets the cost basis, reducing future tax by gain x LTCG rate.
"""

from __future__ import annotations

import math
from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import date
from typing import Callable

from .lots import LotBook, basis_per_unit
from .models import UNIT_EPS, AssetType, CostModel, Instrument, Lot, MemberProfile
from .rules import DEFAULT_RULES, TaxRules, financial_year, fy_bounds, is_long_term
from .tax import GainPools, TaxResult, compute_tax

LOSS_HARVEST = "LOSS_HARVEST"
GAIN_HARVEST = "GAIN_HARVEST"
MIN_IMPROVEMENT_RUPEES = 1.0


@dataclass(frozen=True)
class SaleSlice:
    """Part of one lot consumed by a recommended sale."""

    lot: Lot
    units: float
    basis_per_unit: float
    long_term: bool
    exit_load_per_unit: float

    def gain(self, price: float) -> float:
        return self.units * (price - self.basis_per_unit)


@dataclass(frozen=True)
class _Segment:
    lot: Lot
    basis: float
    long_term: bool
    load_per_unit: float
    st_per_unit: float
    lt_per_unit: float
    friction_per_unit: float


class SaleCurve:
    """FIFO effect of selling the first `u` units of one instrument today."""

    def __init__(
        self,
        inst: Instrument,
        lots: list[Lot],
        price: float,
        as_of: date,
        rules: TaxRules,
        costs: CostModel,
    ) -> None:
        self.inst = inst
        self.price = price
        self.as_of = as_of
        txn_per_unit = price * (costs.sell_rate(inst) + costs.buy_rate(inst))
        self.segments: list[_Segment] = []
        self.bounds = [0.0]
        self._st = [0.0]
        self._lt = [0.0]
        self._fr = [0.0]
        for lot in lots:
            if lot.units <= UNIT_EPS:
                continue
            basis = basis_per_unit(lot, inst, price)
            lt = is_long_term(lot.buy_date, as_of, rules)
            load = price * inst.exit_load_rate if inst.exit_load_applies(lot.buy_date, as_of) else 0.0
            g = price - basis
            seg = _Segment(
                lot=lot,
                basis=basis,
                long_term=lt,
                load_per_unit=load,
                st_per_unit=0.0 if lt else g,
                lt_per_unit=g if lt else 0.0,
                friction_per_unit=load + txn_per_unit,
            )
            self.segments.append(seg)
            self.bounds.append(self.bounds[-1] + lot.units)
            self._st.append(self._st[-1] + lot.units * seg.st_per_unit)
            self._lt.append(self._lt[-1] + lot.units * seg.lt_per_unit)
            self._fr.append(self._fr[-1] + lot.units * seg.friction_per_unit)

    @property
    def total_units(self) -> float:
        return self.bounds[-1]

    def effect(self, u: float) -> tuple[float, float, float]:
        """Returns (st_gain, lt_gain, friction) of selling the first `u` units."""
        if u <= 0 or not self.segments:
            return 0.0, 0.0, 0.0
        if u >= self.total_units:
            return self._st[-1], self._lt[-1], self._fr[-1]
        i = bisect_right(self.bounds, u) - 1
        part = u - self.bounds[i]
        s = self.segments[i]
        return (
            self._st[i] + part * s.st_per_unit,
            self._lt[i] + part * s.lt_per_unit,
            self._fr[i] + part * s.friction_per_unit,
        )

    def segments_from(self, start: float) -> list[tuple[float, float]]:
        """Lot-aligned [a, b] intervals covering (start, total]."""
        out = []
        for i in range(len(self.segments)):
            a, b = self.bounds[i], self.bounds[i + 1]
            if b <= start + UNIT_EPS:
                continue
            out.append((max(a, start), b))
        return out

    def segment_at(self, u: float) -> _Segment | None:
        """Segment containing the unit just after position `u`."""
        if u >= self.total_units - UNIT_EPS:
            return None
        return self.segments[bisect_right(self.bounds, u + UNIT_EPS) - 1]

    def clean_lt_gain_limit(self, start: float) -> float:
        """Furthest position reachable from `start` through LT, load-free, gain-only lots."""
        pos = start
        for i, seg in enumerate(self.segments):
            if self.bounds[i + 1] <= start + UNIT_EPS:
                continue
            if not seg.long_term or seg.load_per_unit > 0 or seg.lt_per_unit <= 0:
                break
            pos = self.bounds[i + 1]
        return pos

    def quantize(self, u: float) -> float:
        """Rounds down to tradable units (whole shares, 3-decimal MF units); keeps exact bounds."""
        for b in self.bounds:
            if abs(u - b) <= UNIT_EPS:
                return b
        if self.inst.is_mutual_fund:
            return math.floor(u * 1000 + 1e-6) / 1000
        return float(math.floor(u + 1e-6))

    def slices(self, u0: float, u1: float) -> list[SaleSlice]:
        out = []
        for i, seg in enumerate(self.segments):
            a, b = self.bounds[i], self.bounds[i + 1]
            lo, hi = max(a, u0), min(b, u1)
            if hi - lo > UNIT_EPS:
                out.append(SaleSlice(seg.lot, hi - lo, seg.basis, seg.long_term, seg.load_per_unit))
        return out


@dataclass
class HarvestAction:
    kind: str
    pan: str
    instrument: Instrument
    price: float
    sell_date: date
    slices: list[SaleSlice]
    txn_cost: float

    @property
    def units(self) -> float:
        return sum(s.units for s in self.slices)

    @property
    def value(self) -> float:
        return self.units * self.price

    @property
    def st_gain(self) -> float:
        return sum(s.gain(self.price) for s in self.slices if not s.long_term)

    @property
    def lt_gain(self) -> float:
        return sum(s.gain(self.price) for s in self.slices if s.long_term)

    @property
    def exit_load(self) -> float:
        return sum(s.units * s.exit_load_per_unit for s in self.slices)

    @property
    def original_cost(self) -> float:
        return sum(s.units * s.lot.cost_per_unit for s in self.slices)


@dataclass
class MemberPlan:
    member: MemberProfile
    fy: int
    as_of: date
    baseline_pools: GainPools
    baseline: TaxResult
    final_pools: GainPools
    final: TaxResult
    actions: list[HarvestAction] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    rules: TaxRules = DEFAULT_RULES

    @property
    def tax_saved(self) -> float:
        return self.baseline.tax - self.final.tax

    @property
    def friction(self) -> float:
        return sum(a.exit_load + a.txn_cost for a in self.actions)

    @property
    def ltcg_reset(self) -> float:
        """LT gains realised tax-free by the gain engine (future tax base removed)."""
        return sum(a.lt_gain for a in self.actions if a.kind == GAIN_HARVEST)

    @property
    def future_tax_avoided(self) -> float:
        """Future LTCG tax removed by resetting the cost basis (undiscounted)."""
        return self.ltcg_reset * self.rules.effective_ltcg_rate


def fy_realized_pools(book: LotBook, member: MemberProfile, fy: int) -> GainPools:
    start, end = fy_bounds(fy)
    st = lt = 0.0
    for r in book.realized:
        if start <= r.sell_date <= end:
            if r.long_term:
                lt += r.gain
            else:
                st += r.gain
    return GainPools(st + member.realized_stcg_adjustment, lt + member.realized_ltcg_adjustment)


def _ternary_max(f: Callable[[float], float], a: float, b: float, iters: int = 40) -> float:
    for _ in range(iters):
        if b - a < 1e-4:
            break
        m1 = a + (b - a) / 3
        m2 = b - (b - a) / 3
        if f(m1) < f(m2):
            a = m1
        else:
            b = m2
    return (a + b) / 2


class _State:
    def __init__(self, curves: dict[str, SaleCurve], base: GainPools, member: MemberProfile, rules: TaxRules):
        self.curves = curves
        self.base = base
        self.member = member
        self.rules = rules
        self.sold = {k: 0.0 for k in curves}
        self.base_tax = self.tax(base).tax

    def tax(self, pools: GainPools) -> TaxResult:
        return compute_tax(pools, self.member.carry_forward_stcl, self.member.carry_forward_ltcl, self.rules)

    def totals(self, exclude: str | None = None) -> tuple[float, float, float]:
        st = lt = fr = 0.0
        for k, c in self.curves.items():
            if k == exclude:
                continue
            s, l, f = c.effect(self.sold[k])
            st, lt, fr = st + s, lt + l, fr + f
        return st, lt, fr

    def pools(self) -> GainPools:
        st, lt, _ = self.totals()
        return self.base + GainPools(st, lt)

    def value_fn(self, key: str) -> Callable[[float], float]:
        ost, olt, ofr = self.totals(exclude=key)
        curve = self.curves[key]

        def value(u: float) -> float:
            st, lt, fr = curve.effect(u)
            pools = GainPools(self.base.st + ost + st, self.base.lt + olt + lt)
            return self.base_tax - self.tax(pools).tax - (ofr + fr)

        return value


def _optimize_losses(state: _State) -> None:
    current = 0.0
    for _ in range(20 * len(state.curves) + 20):
        best = (MIN_IMPROVEMENT_RUPEES, None, 0.0, 0.0)
        for key, curve in state.curves.items():
            start = state.sold[key]
            if start >= curve.total_units - UNIT_EPS:
                continue
            value = state.value_fn(key)
            for a, b in curve.segments_from(start):
                # Ascending, with a strict comparison: on ties sell fewer units (don't waste losses).
                for cand in sorted({curve.quantize(_ternary_max(value, a, b)), b}):
                    if cand <= start + UNIT_EPS:
                        continue
                    v = value(cand)
                    if v - current > best[0] + 1e-6:
                        best = (v - current, key, cand, v)
        _, key, units, v = best
        if key is None:
            return
        state.sold[key] = units
        current = v


def _optimize_gains(state: _State) -> None:
    candidates = []
    for key, curve in state.curves.items():
        start = state.sold[key]
        limit = curve.clean_lt_gain_limit(start)
        seg = curve.segment_at(start)
        if limit > start + UNIT_EPS and seg is not None:
            candidates.append((seg.lt_per_unit / curve.price, key, limit))
    # Highest gain per rupee sold first: most step-up per rupee of friction.
    candidates.sort(reverse=True)
    eff_lt = state.rules.effective_ltcg_rate
    for _, key, limit in candidates:
        curve = state.curves[key]
        start = state.sold[key]
        current = state.tax(state.pools())
        ost, olt, _ = state.totals(exclude=key)

        def ok(u: float) -> bool:
            st, lt, _ = curve.effect(u)
            r = state.tax(GainPools(state.base.st + ost + st, state.base.lt + olt + lt))
            return (
                r.tax <= current.tax + 0.01
                and r.stcl_carry_forward >= current.stcl_carry_forward - 0.01
                and r.ltcl_carry_forward >= current.ltcl_carry_forward - 0.01
            )

        if ok(limit):
            target = limit
        else:
            lo, hi = start, limit
            for _ in range(60):
                mid = (lo + hi) / 2
                if ok(mid):
                    lo = mid
                else:
                    hi = mid
            target = curve.quantize(lo)
        if target <= start + UNIT_EPS:
            continue
        _, lt0, fr0 = curve.effect(start)
        _, lt1, fr1 = curve.effect(target)
        if (lt1 - lt0) * eff_lt <= (fr1 - fr0):
            continue
        state.sold[key] = target


def plan_member(
    member: MemberProfile,
    book: LotBook,
    instruments: dict[str, Instrument],
    prices: dict[str, float],
    as_of: date,
    rules: TaxRules = DEFAULT_RULES,
    costs: CostModel | None = None,
    harvest_losses: bool = True,
    harvest_gains: bool = True,
) -> MemberPlan:
    costs = costs or CostModel()
    fy = financial_year(as_of)
    warnings = list(book.warnings)
    curves: dict[str, SaleCurve] = {}
    for inst_id, lots in sorted(book.open_lots.items()):
        inst = instruments.get(inst_id)
        if inst is None:
            warnings.append(f"{inst_id}: unknown instrument; excluded.")
            continue
        if inst.asset_type == AssetType.OTHER:
            continue  # Not taxed under 111A/112A; the parser already flagged it.
        price = prices.get(inst_id)
        if price is None or price <= 0:
            warnings.append(f"{inst_id} ({inst.name}): no current price; excluded from harvesting.")
            continue
        curves[inst_id] = SaleCurve(inst, lots, price, as_of, rules, costs)

    base = fy_realized_pools(book, member, fy)
    state = _State(curves, base, member, rules)
    baseline = state.tax(base)

    if harvest_losses:
        _optimize_losses(state)
    loss_sold = dict(state.sold)
    if harvest_gains:
        _optimize_gains(state)

    actions = []
    for key, curve in curves.items():
        rate = costs.sell_rate(curve.inst) + costs.buy_rate(curve.inst)
        for kind, u0, u1 in (
            (LOSS_HARVEST, 0.0, loss_sold[key]),
            (GAIN_HARVEST, loss_sold[key], state.sold[key]),
        ):
            if u1 - u0 > UNIT_EPS:
                slices = curve.slices(u0, u1)
                units = sum(s.units for s in slices)
                actions.append(
                    HarvestAction(kind, member.pan, curve.inst, curve.price, as_of, slices, units * curve.price * rate)
                )
    actions.sort(key=lambda a: (a.kind != LOSS_HARVEST, a.instrument.name))
    final_pools = state.pools()
    return MemberPlan(
        member=member,
        fy=fy,
        as_of=as_of,
        baseline_pools=base,
        baseline=baseline,
        final_pools=final_pools,
        final=state.tax(final_pools),
        actions=actions,
        warnings=warnings,
        rules=rules,
    )
