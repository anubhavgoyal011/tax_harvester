"""Generic transaction CSV.

Required columns (case-insensitive; aliases in brackets):
    date, instrument_id [isin, symbol, scheme_code], side [type, transaction_type],
    units [quantity, qty], price [nav, rate] or amount
Optional:
    name [scheme, scheme_name], asset_type (equity_mf | stock | other), pan
"""

from __future__ import annotations

from ..models import AssetType, Instrument, Side, Transaction
from . import ParseResult, parse_date, parse_number

_ALIASES = {
    "date": ("date", "trade_date", "transaction_date"),
    "instrument_id": ("instrument_id", "isin", "symbol", "scheme_code", "ticker"),
    "name": ("name", "scheme", "scheme_name", "security", "company"),
    "side": ("side", "type", "transaction_type", "trade_type", "action"),
    "units": ("units", "quantity", "qty", "shares"),
    "price": ("price", "nav", "rate", "trade_price"),
    "amount": ("amount", "value", "trade_value"),
    "asset_type": ("asset_type", "asset_class", "category"),
    "pan": ("pan",),
}

_BUY = {"buy", "b", "purchase", "sip", "purchase_sip", "switch_in", "bonus", "dividend_reinvestment"}
_SELL = {"sell", "s", "redemption", "redeem", "switch_out"}


def _get(row: dict[str, str], key: str) -> str:
    for alias in _ALIASES[key]:
        if row.get(alias):
            return row[alias]
    return ""


def _asset_type(value: str) -> AssetType:
    v = value.strip().lower().replace(" ", "_").replace("-", "_")
    if v in {"stock", "stocks", "equity", "share", "shares", "eq"}:
        return AssetType.STOCK
    if v in {"equity_mf", "mf", "mutual_fund", "equity_fund", "elss"}:
        return AssetType.EQUITY_MF
    if v in {"other", "debt", "debt_mf", "gold", "liquid"}:
        return AssetType.OTHER
    # Unknown classes are excluded rather than taxed at the wrong rate.
    return AssetType.OTHER


def parse_rows(rows: list[dict[str, str]], pan: str, source: str = "csv") -> ParseResult:
    result = ParseResult()
    for n, row in enumerate(rows, start=2):
        if not any(row.values()):
            continue
        try:
            inst_id = _get(row, "instrument_id").upper()
            side_raw = _get(row, "side").strip().lower().replace(" ", "_")
            units = parse_number(_get(row, "units"))
            price = parse_number(_get(row, "price"))
            amount = parse_number(_get(row, "amount"))
            d = parse_date(_get(row, "date"))
        except ValueError as e:
            result.warnings.append(f"{source}:{n}: {e}; row skipped.")
            continue
        if not inst_id or units is None:
            result.warnings.append(f"{source}:{n}: missing instrument or units; row skipped.")
            continue
        if side_raw in _BUY:
            side = Side.BUY
        elif side_raw in _SELL:
            side = Side.SELL
        elif side_raw == "" and units != 0:
            side = Side.BUY if units > 0 else Side.SELL
        else:
            result.warnings.append(f"{source}:{n}: unknown side {side_raw!r}; row skipped.")
            continue
        units = abs(units)
        if price is None and amount is not None and units:
            price = abs(amount) / units
        if price is None:
            result.warnings.append(f"{source}:{n}: missing price/amount; row skipped.")
            continue
        asset_raw = _get(row, "asset_type")
        if asset_raw:
            asset = _asset_type(asset_raw)
        else:
            asset = AssetType.EQUITY_MF if inst_id.startswith("INF") else AssetType.STOCK
        name = _get(row, "name") or inst_id
        if inst_id not in result.instruments and asset == AssetType.OTHER:
            result.warnings.append(f"{source}: '{name}' is not an equity share / equity fund; excluded.")
        result.instruments.setdefault(inst_id, Instrument.with_defaults(inst_id, name, asset))
        row_pan = _get(row, "pan").upper()
        if row_pan:
            result.pans_seen.add(row_pan)
        result.transactions.append(Transaction(pan, inst_id, d, side, units, price, source))
    return result
