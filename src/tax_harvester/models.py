"""Core data model."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from enum import Enum

UNIT_EPS = 1e-6
PAN_RE = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")


class AssetType(str, Enum):
    EQUITY_MF = "equity_mf"
    STOCK = "stock"
    # Anything not taxed under 111A/112A (debt funds, gold, etc.). Excluded from optimisation.
    OTHER = "other"


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


@dataclass
class Instrument:
    id: str  # ISIN preferred, else symbol / scheme code.
    name: str
    asset_type: AssetType
    exit_load_rate: float = 0.0
    # Exit load applies while days held <= exit_load_days.
    exit_load_days: int = 0
    # Fair market value on 31-Jan-2018, for grandfathered lots.
    fmv_2018: float | None = None
    # Mutual fund folio. FIFO runs per folio, and redemptions are placed per folio,
    # so the same scheme in two folios is two instruments. Stays in the browser.
    folio: str = ""

    @classmethod
    def with_defaults(cls, id: str, name: str, asset_type: AssetType) -> "Instrument":
        if asset_type == AssetType.EQUITY_MF:
            # Most equity funds: 1% if redeemed within 365 days. Override per scheme in config.
            return cls(id, name, asset_type, exit_load_rate=0.01, exit_load_days=365)
        return cls(id, name, asset_type)

    def exit_load_applies(self, buy_date: date, sell_date: date) -> bool:
        return self.exit_load_rate > 0 and (sell_date - buy_date).days <= self.exit_load_days

    @property
    def is_mutual_fund(self) -> bool:
        return self.asset_type == AssetType.EQUITY_MF


@dataclass(frozen=True)
class Transaction:
    pan: str
    instrument_id: str
    date: date
    side: Side
    units: float
    price: float
    source: str = ""


@dataclass
class Lot:
    pan: str
    instrument_id: str
    buy_date: date
    units: float
    cost_per_unit: float

    @property
    def cost(self) -> float:
        return self.units * self.cost_per_unit


@dataclass(frozen=True)
class RealizedGain:
    pan: str
    instrument_id: str
    buy_date: date
    sell_date: date
    units: float
    cost: float
    proceeds: float
    long_term: bool

    @property
    def gain(self) -> float:
        return self.proceeds - self.cost


@dataclass
class CostModel:
    """Frictional costs as a fraction of trade value (excluding exit load)."""

    # Equity MF: STT 0.001% on redemption, stamp duty 0.005% on purchase.
    mf_sell_rate: float = 0.00001
    mf_buy_rate: float = 0.00005
    # Delivery equity: STT 0.1% each side + exchange/SEBI/GST/stamp, brokerage extra.
    stock_sell_rate: float = 0.0012
    stock_buy_rate: float = 0.0013

    def sell_rate(self, inst: Instrument) -> float:
        return self.mf_sell_rate if inst.is_mutual_fund else self.stock_sell_rate

    def buy_rate(self, inst: Instrument) -> float:
        return self.mf_buy_rate if inst.is_mutual_fund else self.stock_buy_rate


@dataclass
class MemberProfile:
    """One taxpayer (PAN). Tax pools are never mixed across members."""

    pan: str
    name: str
    relation: str = "self"
    carry_forward_stcl: float = 0.0
    carry_forward_ltcl: float = 0.0
    # Gains realised this FY outside the uploaded files (negative = loss).
    realized_stcg_adjustment: float = 0.0
    realized_ltcg_adjustment: float = 0.0

    def __post_init__(self) -> None:
        self.pan = self.pan.strip().upper()

    @property
    def pan_is_valid(self) -> bool:
        return bool(PAN_RE.match(self.pan))

    @property
    def masked_pan(self) -> str:
        if len(self.pan) < 4:
            return self.pan
        return self.pan[:3] + "X" * (len(self.pan) - 5) + self.pan[-2:]


@dataclass
class Portfolio:
    member: MemberProfile
    transactions: list[Transaction] = field(default_factory=list)
