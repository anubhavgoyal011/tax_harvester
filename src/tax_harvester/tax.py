"""Capital-gains tax computation with Indian set-off rules (Sections 70, 74, 111A, 112A)."""

from __future__ import annotations

from dataclasses import dataclass

from .rules import DEFAULT_RULES, TaxRules


@dataclass(frozen=True)
class GainPools:
    """Net gains within each head for one PAN and one FY (negative = net loss)."""

    st: float = 0.0
    lt: float = 0.0

    def __add__(self, other: "GainPools") -> "GainPools":
        return GainPools(self.st + other.st, self.lt + other.lt)


@dataclass(frozen=True)
class TaxResult:
    st_taxable: float
    lt_after_setoff: float
    lt_exemption_used: float
    lt_taxable: float
    stcg_tax: float
    ltcg_tax: float
    stcl_carry_forward: float
    ltcl_carry_forward: float
    exemption_room: float

    @property
    def tax(self) -> float:
        return self.stcg_tax + self.ltcg_tax


def compute_tax(
    pools: GainPools,
    carry_forward_stcl: float = 0.0,
    carry_forward_ltcl: float = 0.0,
    rules: TaxRules = DEFAULT_RULES,
) -> TaxResult:
    """Computes 111A + 112A tax.

    Set-off order:
      1. Current-year STCL against LTCG (STCL has already netted against STCG in `pools.st`).
         Current-year LTCL can only offset LTCG.
      2. Brought-forward STCL against STCG, brought-forward LTCL against LTCG, then any
         remaining brought-forward STCL against LTCG.
      3. The Rs 1.25L Section 112A exemption applies to LTCG left after all set-offs.
    """
    st, lt = pools.st, pools.lt
    if st < 0 and lt > 0:
        used = min(-st, lt)
        st += used
        lt -= used
    new_stcl = -st if st < 0 else 0.0
    new_ltcl = -lt if lt < 0 else 0.0
    st, lt = max(st, 0.0), max(lt, 0.0)

    bf_st, bf_lt = max(carry_forward_stcl, 0.0), max(carry_forward_ltcl, 0.0)
    used = min(bf_st, st)
    st -= used
    bf_st -= used
    used = min(bf_lt, lt)
    lt -= used
    bf_lt -= used
    used = min(bf_st, lt)
    lt -= used
    bf_st -= used

    exemption_used = min(lt, rules.ltcg_exemption)
    lt_taxable = lt - exemption_used
    return TaxResult(
        st_taxable=st,
        lt_after_setoff=lt,
        lt_exemption_used=exemption_used,
        lt_taxable=lt_taxable,
        stcg_tax=st * rules.effective_stcg_rate,
        ltcg_tax=lt_taxable * rules.effective_ltcg_rate,
        stcl_carry_forward=new_stcl + bf_st,
        ltcl_carry_forward=new_ltcl + bf_lt,
        exemption_room=rules.ltcg_exemption - exemption_used,
    )
