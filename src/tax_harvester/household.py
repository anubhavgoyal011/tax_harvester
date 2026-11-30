"""Multi-PAN / family mode: separate tax pools per PAN, one household checklist."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from .lots import LotBook, build_lot_book
from .models import AssetType, CostModel, Instrument, MemberProfile
from .optimizer import MemberPlan, plan_member
from .parsers import ParseResult, load_file
from .prices import load_prices_csv
from .rules import DEFAULT_RULES, TaxRules, default_harvest_cutoff
from .sip_aging import LotStatus, age_lots


@dataclass
class MemberInput:
    profile: MemberProfile
    files: list[Path] = field(default_factory=list)
    pdf_password: str | None = None


@dataclass
class HouseholdConfig:
    members: list[MemberInput]
    as_of: date
    cutoff: date
    rules: TaxRules = DEFAULT_RULES
    costs: CostModel = field(default_factory=CostModel)
    price_files: list[Path] = field(default_factory=list)
    instrument_overrides: dict[str, dict] = field(default_factory=dict)
    harvest_losses: bool = True
    harvest_gains: bool = True
    # Fresh NAVs (e.g. from AMFI). Override CAS valuations; explicit price files win over both.
    live_prices: dict[str, float] = field(default_factory=dict)

@dataclass
class MemberResult:
    profile: MemberProfile
    parsed: ParseResult
    book: LotBook
    plan: MemberPlan
    lots: list[LotStatus]


@dataclass
class HouseholdResult:
    config: HouseholdConfig
    members: list[MemberResult]
    instruments: dict[str, Instrument]
    prices: dict[str, float]

    @property
    def total_tax_saved(self) -> float:
        return sum(m.plan.tax_saved for m in self.members)

    @property
    def total_friction(self) -> float:
        return sum(m.plan.friction for m in self.members)

    @property
    def total_ltcg_reset(self) -> float:
        return sum(m.plan.ltcg_reset for m in self.members)


def _apply_overrides(inst: Instrument, ov: dict) -> Instrument:
    if "name" in ov:
        inst.name = str(ov["name"])
    if "asset_type" in ov:
        new_type = AssetType(str(ov["asset_type"]))
        if new_type == AssetType.EQUITY_MF and inst.asset_type != AssetType.EQUITY_MF and "exit_load_rate" not in ov:
            inst.exit_load_rate, inst.exit_load_days = 0.01, 365
        inst.asset_type = new_type
    if "exit_load_rate" in ov:
        inst.exit_load_rate = float(ov["exit_load_rate"])
    if "exit_load_days" in ov:
        inst.exit_load_days = int(ov["exit_load_days"])
    if "fmv_2018" in ov:
        inst.fmv_2018 = float(ov["fmv_2018"])
    return inst


def run_household(config: HouseholdConfig, only_pan: str | None = None) -> HouseholdResult:
    """Runs every member (family mode) or just `only_pan` (single mode)."""
    members = config.members
    if only_pan:
        members = [m for m in members if m.profile.pan == only_pan.upper()]
        if not members:
            raise ValueError(f"No member with PAN {only_pan} in the config.")

    parsed_by_member: list[tuple[MemberInput, ParseResult]] = []
    instruments: dict[str, Instrument] = {}
    prices: dict[str, float] = {}
    for m in members:
        parsed = ParseResult()
        for f in m.files:
            parsed.merge(load_file(f, m.profile.pan, m.pdf_password))
        for k, inst in parsed.instruments.items():
            instruments.setdefault(k, inst)
        prices.update(parsed.prices)
        parsed_by_member.append((m, parsed))

    prices.update({k: v for k, v in config.live_prices.items() if k in instruments})
    for pf in config.price_files:
        prices.update(load_prices_csv(pf))
    for inst_id, ov in config.instrument_overrides.items():
        key = inst_id.upper()
        inst = instruments.get(key) or Instrument.with_defaults(
            key, str(ov.get("name", key)), AssetType(str(ov.get("asset_type", "stock")))
        )
        instruments[key] = _apply_overrides(inst, ov)
        if "price" in ov:
            prices[key] = float(ov["price"])

    results = []
    for m, parsed in parsed_by_member:
        book = build_lot_book(parsed.transactions, instruments, config.rules)
        plan = plan_member(
            m.profile,
            book,
            instruments,
            prices,
            config.as_of,
            config.rules,
            config.costs,
            harvest_losses=config.harvest_losses,
            harvest_gains=config.harvest_gains,
        )
        plan.warnings = parsed.warnings + plan.warnings
        if not m.profile.pan_is_valid:
            plan.warnings.insert(0, f"'{m.profile.pan}' does not look like a valid PAN.")
        lots = age_lots(m.profile.pan, book, instruments, prices, config.as_of, config.cutoff, config.rules)
        results.append(MemberResult(m.profile, parsed, book, plan, lots))
    return HouseholdResult(config, results, instruments, prices)


def load_config(path: str | Path) -> HouseholdConfig:
    """Loads a household TOML config. Relative file paths resolve against the config's folder."""
    path = Path(path)
    base = path.parent
    with open(path, "rb") as f:
        raw = tomllib.load(f)

    as_of = _date(raw.get("as_of")) or date.today()
    cutoff = _date(raw.get("harvest_cutoff")) or default_harvest_cutoff(as_of)
    rules = TaxRules(**raw.get("rules", {}))
    costs = CostModel(**raw.get("costs", {}))
    members = []
    for m in raw.get("members", []):
        adj = m.get("adjustments", {})
        profile = MemberProfile(
            pan=str(m["pan"]),
            name=str(m.get("name", m["pan"])),
            relation=str(m.get("relation", "self")),
            carry_forward_stcl=float(m.get("carry_forward_stcl", 0)),
            carry_forward_ltcl=float(m.get("carry_forward_ltcl", 0)),
            realized_stcg_adjustment=float(adj.get("realized_stcg", 0)),
            realized_ltcg_adjustment=float(adj.get("realized_ltcg", 0)),
        )
        files = [base / f for f in m.get("files", [])]
        members.append(MemberInput(profile, files, m.get("pdf_password")))
    if not members:
        raise ValueError(f"{path}: add at least one [[members]] entry.")
    prices = raw.get("prices", [])
    if isinstance(prices, str):
        prices = [prices]
    overrides = {str(i["id"]): {k: v for k, v in i.items() if k != "id"} for i in raw.get("instruments", [])}
    return HouseholdConfig(
        members=members,
        as_of=as_of,
        cutoff=cutoff,
        rules=rules,
        costs=costs,
        price_files=[base / p for p in prices],
        instrument_overrides=overrides,
        harvest_losses=bool(raw.get("harvest_losses", True)),
        harvest_gains=bool(raw.get("harvest_gains", True)),
    )


def _date(value: object) -> date | None:
    if value is None:
        return None
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value))
