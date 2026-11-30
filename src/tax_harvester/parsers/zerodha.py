"""Zerodha Console tradebook CSV (equity and Coin mutual-fund tradebooks).

Header: symbol, isin, trade_date, exchange, segment, series, trade_type, auction,
quantity, price, trade_id, order_id, order_execution_time
"""

from __future__ import annotations

from ..models import AssetType, Instrument, Side, Transaction
from . import ParseResult, parse_date, parse_number

REQUIRED = {"symbol", "trade_date", "trade_type", "quantity", "price"}


def looks_like(headers: list[str]) -> bool:
    return REQUIRED.issubset(set(headers))


def parse_rows(rows: list[dict[str, str]], pan: str, source: str = "tradebook") -> ParseResult:
    result = ParseResult()
    warned_mf = False
    for n, row in enumerate(rows, start=2):
        segment = row.get("segment", "EQ").upper()
        if segment not in {"EQ", "MF", ""}:
            continue  # F&O, currency, commodity: not 111A/112A.
        try:
            d = parse_date(row["trade_date"])
            qty = parse_number(row["quantity"])
            price = parse_number(row["price"])
        except (ValueError, KeyError) as e:
            result.warnings.append(f"{source}:{n}: {e}; row skipped.")
            continue
        if not qty or price is None:
            continue
        side = Side.BUY if row["trade_type"].strip().lower() == "buy" else Side.SELL
        isin = row.get("isin", "").upper()
        inst_id = isin or row["symbol"].upper()
        if segment == "MF":
            asset = AssetType.EQUITY_MF
            if not warned_mf:
                result.warnings.append(
                    f"{source}: Coin MF rows assumed to be equity funds. Mark debt funds as "
                    "asset_type='other' in [[instruments]]."
                )
                warned_mf = True
        else:
            asset = AssetType.STOCK
        result.instruments.setdefault(inst_id, Instrument.with_defaults(inst_id, row["symbol"], asset))
        result.transactions.append(Transaction(pan, inst_id, d, side, abs(qty), price, source))
    return result
