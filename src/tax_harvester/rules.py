"""Indian capital-gains rules for listed equity shares and equity-oriented mutual funds.

Rates are the ones in force for transfers on or after 23-Jul-2024 (Finance (No. 2) Act, 2024):

* Section 111A (STCG): 20% + surcharge + 4% cess  -> 20.8% with no surcharge.
* Section 112A (LTCG): 12.5% + surcharge + 4% cess -> 13.0% with no surcharge,
  on gains above Rs 1.25 lakh per financial year.
* Long-term means held for *more than* 12 months.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, timedelta

# Lots bought on or before this date get the 31-Jan-2018 FMV "grandfathering" benefit.
GRANDFATHER_CUTOFF = date(2018, 1, 31)


@dataclass(frozen=True)
class TaxRules:
    stcg_rate: float = 0.20
    ltcg_rate: float = 0.125
    cess: float = 0.04
    # Surcharge on 111A/112A gains is capped at 15%; set 0.10 or 0.15 for high incomes.
    surcharge: float = 0.0
    ltcg_exemption: float = 125_000.0
    long_term_months: int = 12

    @property
    def effective_stcg_rate(self) -> float:
        return self.stcg_rate * (1 + self.surcharge) * (1 + self.cess)

    @property
    def effective_ltcg_rate(self) -> float:
        return self.ltcg_rate * (1 + self.surcharge) * (1 + self.cess)


DEFAULT_RULES = TaxRules()


def add_months(d: date, months: int) -> date:
    """Adds calendar months, clamping the day (e.g. 29-Feb + 12 months -> 28-Feb)."""
    m = d.month - 1 + months
    year = d.year + m // 12
    month = m % 12 + 1
    day = min(d.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def long_term_from(buy_date: date, rules: TaxRules = DEFAULT_RULES) -> date:
    """First sale date on which a lot bought on `buy_date` is long-term (held > 12 months)."""
    return add_months(buy_date, rules.long_term_months) + timedelta(days=1)


def is_long_term(buy_date: date, sell_date: date, rules: TaxRules = DEFAULT_RULES) -> bool:
    return sell_date >= long_term_from(buy_date, rules)


def financial_year(d: date) -> int:
    """Returns the starting calendar year of the Indian financial year containing `d`."""
    return d.year if d.month >= 4 else d.year - 1


def fy_bounds(fy_start_year: int) -> tuple[date, date]:
    return date(fy_start_year, 4, 1), date(fy_start_year + 1, 3, 31)


def fy_label(fy_start_year: int) -> str:
    return f"FY{fy_start_year}-{str(fy_start_year + 1)[-2:]}"


def default_harvest_cutoff(as_of: date) -> date:
    """Last comfortable execution date in the FY (28-Mar), leaving room for settlement."""
    return date(financial_year(as_of) + 1, 3, 28)
