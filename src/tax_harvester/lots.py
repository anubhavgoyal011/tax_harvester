"""FIFO lot book: turns a transaction history into open lots and realised gains.

Indian law (and every RTA / depository) applies FIFO when units are sold, so a
seller cannot pick specific lots. Everything downstream respects that.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from .models import UNIT_EPS, Instrument, Lot, RealizedGain, Side, Transaction
from .rules import DEFAULT_RULES, GRANDFATHER_CUTOFF, TaxRules, is_long_term


def basis_per_unit(lot: Lot, inst: Instrument | None, sale_price: float) -> float:
    """Cost of acquisition per unit, applying Section 112A grandfathering for pre-Feb-2018 lots."""
    if inst is not None and inst.fmv_2018 is not None and lot.buy_date <= GRANDFATHER_CUTOFF:
        return max(lot.cost_per_unit, min(inst.fmv_2018, sale_price))
    return lot.cost_per_unit


@dataclass
class LotBook:
    # instrument_id -> open lots, oldest first.
    open_lots: dict[str, list[Lot]] = field(default_factory=dict)
    realized: list[RealizedGain] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def units_held(self, instrument_id: str) -> float:
        return sum(l.units for l in self.open_lots.get(instrument_id, []))


def build_lot_book(
    transactions: list[Transaction],
    instruments: dict[str, Instrument],
    rules: TaxRules = DEFAULT_RULES,
) -> LotBook:
    book = LotBook()
    lots: dict[str, list[Lot]] = defaultdict(list)
    # Stable sort: by date, buys before sells on the same day.
    ordered = sorted(
        enumerate(transactions),
        key=lambda it: (it[1].date, 0 if it[1].side == Side.BUY else 1, it[0]),
    )
    for _, txn in ordered:
        if txn.units <= UNIT_EPS:
            continue
        if txn.side == Side.BUY:
            lots[txn.instrument_id].append(
                Lot(txn.pan, txn.instrument_id, txn.date, txn.units, txn.price)
            )
            continue
        remaining = txn.units
        queue = lots[txn.instrument_id]
        inst = instruments.get(txn.instrument_id)
        while remaining > UNIT_EPS and queue:
            lot = queue[0]
            take = min(lot.units, remaining)
            basis = basis_per_unit(lot, inst, txn.price)
            book.realized.append(
                RealizedGain(
                    pan=txn.pan,
                    instrument_id=txn.instrument_id,
                    buy_date=lot.buy_date,
                    sell_date=txn.date,
                    units=take,
                    cost=take * basis,
                    proceeds=take * txn.price,
                    long_term=is_long_term(lot.buy_date, txn.date, rules),
                )
            )
            lot.units -= take
            remaining -= take
            if lot.units <= UNIT_EPS:
                queue.pop(0)
        if remaining > UNIT_EPS:
            book.warnings.append(
                f"{txn.instrument_id}: sold {remaining:.4f} more units on {txn.date} than the "
                "uploaded history holds. Upload the full transaction history; the excess was ignored."
            )
    book.open_lots = {k: v for k, v in lots.items() if v}
    return book
