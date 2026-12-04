"""CAMS / KFintech Consolidated Account Statement (CAS) via `casparser`.

The CAS PDF is password protected. Either:
  * convert it once:  `pip install casparser && casparser CAS.pdf -p <password> -o cas.json`
    and pass the .json, or
  * pass the .pdf directly with `pip install casparser` available.

Each SIP instalment in the CAS becomes its own lot, which is what the SIP
lot-aging engine needs.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..models import UNIT_EPS, AssetType, Instrument, Side, Transaction
from . import ParseResult, parse_date, parse_number

_IGNORED_TYPES = {"STAMP_DUTY_TAX", "TDS_TAX", "STT_TAX", "MISC", "DIVIDEND_PAYOUT"}


def parse_file(path: Path, pan: str) -> ParseResult:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    return parse_cas(data, pan, source=path.name)


def parse_pdf(path: Path, pan: str, password: str | None) -> ParseResult:
    return parse_cas(read_pdf(path, password), pan, source=path.name)


def read_pdf(path: Path, password: str | None) -> dict[str, Any]:
    """Decrypts and reads a CAS PDF into casparser's dict form."""
    from ..compat import ensure_rapidfuzz

    ensure_rapidfuzz()  # No-op on desktop; needed in the browser.
    try:
        import casparser  # type: ignore[import-not-found]
    except ImportError as e:
        raise RuntimeError(
            "Reading CAS PDFs needs `pip install 'casparser==0.9.1'`, or convert first: "
            "casparser CAS.pdf -p <password> -o cas.json"
        ) from e
    if not password:
        raise ValueError(f"{path}: CAS PDFs are password protected; pass the password.")
    try:
        try:
            data = casparser.read_cas_pdf(str(path), password, output="dict", force_pdfminer=True)
        except TypeError:  # Versions without force_pdfminer.
            data = casparser.read_cas_pdf(str(path), password, output="dict")
    except Exception as e:
        if "password" in type(e).__name__.lower() or "password" in str(e).lower():
            raise ValueError(f"{path.name}: incorrect CAS password.") from e
        raise ValueError(
            f"{path.name}: couldn't read this as a detailed CAMS/KFintech CAS "
            f"({type(e).__name__}). Check it's the detailed statement, not a summary or a broker PDF."
        ) from e
    if hasattr(data, "model_dump"):
        data = data.model_dump(mode="json")
    if "folios" not in data:
        raise ValueError(
            f"{path}: this looks like an NSDL/CDSL depository CAS, which has holdings but no "
            "transaction history. Download the detailed CAMS/KFintech CAS instead."
        )
    return data


def _scheme_id(scheme: dict[str, Any]) -> str:
    for key in ("isin", "amfi", "rta_code"):
        if scheme.get(key):
            return str(scheme[key]).upper()
    return str(scheme.get("scheme", "UNKNOWN")).strip().upper()


def _asset_type(scheme: dict[str, Any]) -> AssetType:
    if "UNCLAIMED" in str(scheme.get("scheme", "")).upper():
        return AssetType.OTHER  # unclaimed-redemption plans park money in debt/overnight funds
    return AssetType.EQUITY_MF if str(scheme.get("type", "")).upper() == "EQUITY" else AssetType.OTHER


def parse_cas(data: dict[str, Any], pan: str, source: str = "cas") -> ParseResult:
    result = ParseResult()
    for folio in data.get("folios", []):
        folio_pan = str(folio.get("PAN") or folio.get("pan") or "").upper()
        if folio_pan:
            result.pans_seen.add(folio_pan)
            if folio_pan != pan.upper():
                result.warnings.append(
                    f"{source}: folio {folio.get('folio')} belongs to PAN {folio_pan[:3]}..., "
                    "not this member. Check which member this file is attached to."
                )
        folio_no = str(folio.get("folio") or "").strip()
        for scheme in folio.get("schemes", []):
            # FIFO applies per folio (and redemptions are placed per folio), so each
            # scheme-in-folio is its own instrument.
            scheme_id = _scheme_id(scheme)
            inst_id = f"{scheme_id}@{folio_no}" if folio_no else scheme_id
            name = str(scheme.get("scheme", scheme_id)).strip()
            asset = _asset_type(scheme)
            if asset == AssetType.OTHER:
                result.warnings.append(
                    f"{source}: '{name}' is type {scheme.get('type')!r}; excluded. Override with "
                    "asset_type='equity_mf' in [[instruments]] if it is equity-oriented."
                )
            if inst_id not in result.instruments:
                inst = Instrument.with_defaults(inst_id, name, asset)
                inst.folio = folio_no
                result.instruments[inst_id] = inst
            valuation = scheme.get("valuation") or {}
            nav = parse_number(valuation.get("nav"))
            if nav:
                result.prices[inst_id] = nav
            emitted: list[Transaction] = []
            for t in scheme.get("transactions", []):
                ttype = str(t.get("type", "")).upper()
                units = parse_number(t.get("units"))
                if ttype in _IGNORED_TYPES or units is None or abs(units) <= UNIT_EPS:
                    continue
                try:
                    d = parse_date(str(t["date"]))
                except (KeyError, ValueError) as e:
                    result.warnings.append(f"{source}: {name}: bad date ({e}); row skipped.")
                    continue
                nav_t = parse_number(t.get("nav"))
                amount = parse_number(t.get("amount"))
                price = nav_t if nav_t else (abs(amount) / abs(units) if amount else None)
                if ttype == "REVERSAL" and units < 0:
                    # Cancels a bounced purchase: drop the matching BUY instead of booking a sale.
                    for i in range(len(emitted) - 1, -1, -1):
                        e = emitted[i]
                        if e.side == Side.BUY and abs(e.units - abs(units)) <= 1e-3:
                            emitted.pop(i)
                            break
                    else:
                        result.warnings.append(f"{source}: {name}: unmatched reversal on {d}; ignored.")
                    continue
                if price is None:
                    result.warnings.append(f"{source}: {name}: no NAV on {d}; row skipped.")
                    continue
                side = Side.BUY if units > 0 else Side.SELL
                emitted.append(Transaction(pan, inst_id, d, side, abs(units), price, source))
            result.transactions.extend(emitted)
    return result
