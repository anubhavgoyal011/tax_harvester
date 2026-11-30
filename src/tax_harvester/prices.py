"""Current prices: a CSV of instrument_id,price, CAS valuations, or AMFI's daily NAV file."""

from __future__ import annotations

import urllib.request
from pathlib import Path

from .parsers import parse_number, read_csv_rows

AMFI_NAV_URL = "https://www.amfiindia.com/spages/NAVAll.txt"


def load_prices_csv(path: str | Path) -> dict[str, float]:
    """Reads `instrument_id,price` (aliases: isin/symbol and nav/ltp/close)."""
    _, rows = read_csv_rows(Path(path))
    prices: dict[str, float] = {}
    for row in rows:
        key = row.get("instrument_id") or row.get("isin") or row.get("symbol") or ""
        val = parse_number(row.get("price") or row.get("nav") or row.get("ltp") or row.get("close"))
        if key and val:
            prices[key.strip().upper()] = val
    return prices


def parse_amfi_nav(text: str) -> dict[str, float]:
    """Parses AMFI NAVAll.txt: `Code;ISIN growth/payout;ISIN reinvest;Name;NAV;Date`."""
    prices: dict[str, float] = {}
    for line in text.splitlines():
        parts = [p.strip() for p in line.split(";")]
        if len(parts) < 6 or not parts[0].isdigit():
            continue
        try:
            nav = float(parts[4])
        except ValueError:
            continue
        prices[parts[0]] = nav
        for isin in parts[1:3]:
            if isin.startswith("INF"):
                prices[isin.upper()] = nav
    return prices


def fetch_amfi_navs(timeout: float = 30.0) -> dict[str, float]:  # pragma: no cover - network
    with urllib.request.urlopen(AMFI_NAV_URL, timeout=timeout) as resp:
        return parse_amfi_nav(resp.read().decode("utf-8", errors="replace"))
