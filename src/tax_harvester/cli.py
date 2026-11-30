"""Command-line interface.

    tax-harvester run --config household.toml --out out/            # family mode
    tax-harvester run --config household.toml --pan ABCDE1234F      # one PAN only
    tax-harvester run --file cas.json --pan ABCDE1234F --prices prices.csv
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

from . import __version__
from .household import HouseholdConfig, MemberInput, load_config, run_household
from .models import MemberProfile
from .prices import fetch_amfi_navs
from .reporting import format_inr, write_outputs
from .rules import TaxRules, default_harvest_cutoff


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="tax-harvester", description="Indian equity tax-harvesting planner.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="Build the harvest plan and reports.")
    run.add_argument("--config", type=Path, help="Household TOML config (family mode).")
    run.add_argument("--pan", help="Single mode: only this PAN (or the PAN for --file inputs).")
    run.add_argument("--name", default="Self", help="Member name for --file inputs.")
    run.add_argument("--file", type=Path, action="append", default=[], help="Input file (repeatable).")
    run.add_argument("--pdf-password", help="Password for CAS PDF inputs.")
    run.add_argument("--prices", type=Path, action="append", default=[], help="Prices CSV (repeatable).")
    run.add_argument("--fetch-amfi", action="store_true", help="Download today's AMFI NAVs (network).")
    run.add_argument("--as-of", type=date.fromisoformat, help="Valuation / trade date (YYYY-MM-DD).")
    run.add_argument("--cutoff", type=date.fromisoformat, help="Last execution date (default 28-Mar).")
    run.add_argument("--surcharge", type=float, help="Surcharge on 111A/112A (0, 0.10 or 0.15).")
    run.add_argument("--carry-forward-stcl", type=float, default=0.0)
    run.add_argument("--carry-forward-ltcl", type=float, default=0.0)
    run.add_argument("--no-loss-harvest", action="store_true")
    run.add_argument("--no-gain-harvest", action="store_true")
    run.add_argument("--out", type=Path, default=Path("tax_harvest_output"))
    return p


def _config_from_args(args: argparse.Namespace) -> HouseholdConfig:
    if args.config:
        cfg = load_config(args.config)
        if args.as_of:
            cfg.as_of = args.as_of
            cfg.cutoff = default_harvest_cutoff(args.as_of)
    else:
        if not args.file or not args.pan:
            raise SystemExit("error: pass --config, or --file with --pan.")
        as_of = args.as_of or date.today()
        member = MemberProfile(
            pan=args.pan,
            name=args.name,
            carry_forward_stcl=args.carry_forward_stcl,
            carry_forward_ltcl=args.carry_forward_ltcl,
        )
        cfg = HouseholdConfig(
            members=[MemberInput(member, list(args.file), args.pdf_password)],
            as_of=as_of,
            cutoff=default_harvest_cutoff(as_of),
        )
    cfg.price_files += list(args.prices)
    if args.cutoff:
        cfg.cutoff = args.cutoff
    if args.surcharge is not None:
        r = cfg.rules
        cfg.rules = TaxRules(r.stcg_rate, r.ltcg_rate, r.cess, args.surcharge, r.ltcg_exemption, r.long_term_months)
    if args.no_loss_harvest:
        cfg.harvest_losses = False
    if args.no_gain_harvest:
        cfg.harvest_gains = False
    return cfg


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    cfg = _config_from_args(args)
    only_pan = args.pan if args.config else None
    if args.fetch_amfi:
        cfg.live_prices = fetch_amfi_navs()
    result = run_household(cfg, only_pan=only_pan)
    paths = write_outputs(result, args.out)

    print(f"Tax harvest plan as of {cfg.as_of} (execute by {cfg.cutoff})")
    for m in result.members:
        p = m.plan
        print(
            f"  {m.profile.name:<12} {m.profile.masked_pan}  tax {format_inr(p.baseline.tax)} -> "
            f"{format_inr(p.final.tax)}  saved {format_inr(p.tax_saved)}  "
            f"LTCG reset {format_inr(p.ltcg_reset)}  trades {len(p.actions)}"
        )
        for w in p.warnings:
            print(f"    ! {w}", file=sys.stderr)
    if len(result.members) > 1:
        print(f"  Household tax saved: {format_inr(result.total_tax_saved)}")
    for label, path in paths.items():
        print(f"  {label:<11} {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
