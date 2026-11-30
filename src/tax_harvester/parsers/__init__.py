"""Input parsers. Each returns a `ParseResult` of normalised transactions."""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from ..models import Instrument, Transaction

DATE_FORMATS = ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d-%b-%Y", "%d %b %Y", "%Y/%m/%d", "%d-%b-%y")


@dataclass
class ParseResult:
    transactions: list[Transaction] = field(default_factory=list)
    instruments: dict[str, Instrument] = field(default_factory=dict)
    prices: dict[str, float] = field(default_factory=dict)
    pans_seen: set[str] = field(default_factory=set)
    warnings: list[str] = field(default_factory=list)

    def merge(self, other: "ParseResult") -> None:
        self.transactions.extend(other.transactions)
        for k, v in other.instruments.items():
            self.instruments.setdefault(k, v)
        self.prices.update(other.prices)
        self.pans_seen |= other.pans_seen
        self.warnings.extend(other.warnings)


def parse_date(value: str) -> date:
    value = value.strip()
    if "T" in value:
        value = value.split("T", 1)[0]
    elif " " in value and value[:4].isdigit():
        value = value.split(" ", 1)[0]
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Unrecognised date: {value!r}")


def parse_number(value: str | float | int | None) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = value.strip().replace(",", "").replace("₹", "")
    if not s or s in {"-", "--"}:
        return None
    if s.startswith("(") and s.endswith(")"):
        s = "-" + s[1:-1]
    return float(s)


def read_csv_rows(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        headers = [h.strip().lower() for h in (reader.fieldnames or [])]
        rows = [{(k or "").strip().lower(): (v or "").strip() for k, v in row.items()} for row in reader]
    return headers, rows


def load_file(path: str | Path, pan: str, password: str | None = None) -> ParseResult:
    """Detects the file type and parses it, assigning every transaction to `pan`."""
    from . import casparser_json, generic_csv, zerodha

    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".json":
        return casparser_json.parse_file(path, pan)
    if suffix == ".pdf":
        return casparser_json.parse_pdf(path, pan, password)
    if suffix == ".csv":
        headers, rows = read_csv_rows(path)
        if zerodha.looks_like(headers):
            return zerodha.parse_rows(rows, pan, source=path.name)
        return generic_csv.parse_rows(rows, pan, source=path.name)
    raise ValueError(f"{path}: unsupported file type (use .csv, .json or .pdf)")
