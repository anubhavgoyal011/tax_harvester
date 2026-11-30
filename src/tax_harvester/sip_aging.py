"""SIP lot-aging and exit-load shield.

Classifies every open lot (each SIP instalment is its own lot) into:

* SAFE            - long-term and past the exit-load window. Free to sell.
* WAIT            - short-term gain that turns long-term on/before the FY cut-off.
                    Waiting drops the rate from 20% to 12.5% (20.8% -> 13% incl. cess)
                    and usually also clears the exit load.
* HARVEST_BEFORE  - short-term loss that turns long-term before the cut-off. Harvest
                    while it is still STCL: STCL offsets both STCG and LTCG, LTCL only LTCG.
* ST_HARVESTABLE  - short-term loss whose tax value exceeds the exit load.
* TRAP            - inside the exit-load window and the load exceeds the tax saved by
                    selling (or the lot is in gain, so selling only adds tax and load).
* LT_EXIT_LOAD    - long-term, but the scheme's exit-load window is longer than a year.
* HOLD            - short-term gain, no exit load, not turning long-term this FY.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from .lots import LotBook, basis_per_unit
from .models import AssetType, Instrument, Lot
from .rules import DEFAULT_RULES, TaxRules, is_long_term, long_term_from

SAFE = "SAFE"
WAIT = "WAIT"
HARVEST_BEFORE = "HARVEST_BEFORE"
ST_HARVESTABLE = "ST_HARVESTABLE"
TRAP = "TRAP"
LT_EXIT_LOAD = "LT_EXIT_LOAD"
HOLD = "HOLD"


@dataclass(frozen=True)
class LotStatus:
    pan: str
    instrument: Instrument
    lot: Lot
    price: float
    status: str
    days_held: int
    long_term_on: date
    exit_load_free_on: date | None
    unrealized_gain: float
    exit_load_now: float
    days_to_wait: int
    estimated_benefit: float
    note: str

    @property
    def value(self) -> float:
        return self.lot.units * self.price


def classify_lot(
    pan: str,
    inst: Instrument,
    lot: Lot,
    price: float,
    as_of: date,
    cutoff: date,
    rules: TaxRules = DEFAULT_RULES,
) -> LotStatus:
    days_held = (as_of - lot.buy_date).days
    lt_on = long_term_from(lot.buy_date, rules)
    long_term = is_long_term(lot.buy_date, as_of, rules)
    load_free_on = (
        date.fromordinal(lot.buy_date.toordinal() + inst.exit_load_days + 1)
        if inst.exit_load_rate > 0
        else None
    )
    value = lot.units * price
    gain = lot.units * (price - basis_per_unit(lot, inst, price))
    load_now = value * inst.exit_load_rate if inst.exit_load_applies(lot.buy_date, as_of) else 0.0
    st_rate, lt_rate = rules.effective_stcg_rate, rules.effective_ltcg_rate
    days_to_lt = (lt_on - as_of).days
    wait, benefit = 0, 0.0

    if long_term:
        if load_now > 0:
            status = LT_EXIT_LOAD
            note = f"Long-term, but exit load of {inst.exit_load_rate:.2%} applies until {load_free_on}."
        else:
            status = SAFE
            note = "Long-term and exit-load free."
    elif gain > 0:
        if lt_on <= cutoff:
            status, wait = WAIT, days_to_lt
            load_avoided = load_now if load_free_on is not None and load_free_on <= lt_on else 0.0
            benefit = gain * (st_rate - lt_rate) + load_avoided
            note = (
                f"Turns long-term on {lt_on}: wait {wait} days to cut the rate from "
                f"{st_rate:.1%} to {lt_rate:.1%}" + (" and avoid exit load." if load_avoided else ".")
            )
        elif load_now > 0:
            status = TRAP
            benefit = -(gain * st_rate + load_now)
            note = "Short-term gain inside exit-load window: selling adds STCG tax and exit load."
        else:
            status = HOLD
            note = f"Short-term gain; becomes long-term on {lt_on}."
    else:
        tax_value = -gain * st_rate
        benefit = tax_value - load_now
        if load_now >= tax_value:
            status = TRAP
            note = (
                f"Exit load {load_now:,.0f} >= tax saved {tax_value:,.0f}. Wait until "
                f"{load_free_on} for the load to lapse."
            )
        elif lt_on <= cutoff:
            status, wait = HARVEST_BEFORE, days_to_lt - 1
            note = (
                f"Short-term loss turns long-term on {lt_on}. Harvest by {lt_on.fromordinal(lt_on.toordinal() - 1)} "
                "while it can still offset STCG."
            )
        else:
            status = ST_HARVESTABLE
            note = "Short-term loss; tax value exceeds exit load."

    return LotStatus(
        pan=pan,
        instrument=inst,
        lot=lot,
        price=price,
        status=status,
        days_held=days_held,
        long_term_on=lt_on,
        exit_load_free_on=load_free_on,
        unrealized_gain=gain,
        exit_load_now=load_now,
        days_to_wait=wait,
        estimated_benefit=benefit,
        note=note,
    )


def age_lots(
    pan: str,
    book: LotBook,
    instruments: dict[str, Instrument],
    prices: dict[str, float],
    as_of: date,
    cutoff: date,
    rules: TaxRules = DEFAULT_RULES,
    mutual_funds_only: bool = True,
) -> list[LotStatus]:
    out = []
    for inst_id, lots in sorted(book.open_lots.items()):
        inst = instruments.get(inst_id)
        price = prices.get(inst_id)
        if inst is None or price is None or inst.asset_type == AssetType.OTHER:
            continue
        if mutual_funds_only and not inst.is_mutual_fund:
            continue
        for lot in lots:
            out.append(classify_lot(pan, inst, lot, price, as_of, cutoff, rules))
    return out
