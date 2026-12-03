"""Read-only audit helpers for scripts and external verification tooling.

These functions never solve a model or mutate a result. They expose the same
bounded evidence used by the internal F7 scripts; a passing row is not an
external benchmark and ``unsupported`` is never promoted to a pass.
"""

from __future__ import annotations

from ..post.audit_status import AuditStatus, coerce_status, summarize_audits
from ..post.balance import (
    classify_balance,
    coupled_dry_budget_by_stage,
    coupled_hydrostatic_budget_by_stage,
    coupled_seepage_budget_by_stage,
    dry_stage_load_balance_by_stage,
    excavation_balance_by_stage,
    gravity_equilibrium_by_stage,
    summarize_balances,
)
from ..post.contact import (
    contact_equilibrium_by_stage,
    contact_partial_equilibrium_by_stage,
    contact_resultants,
    contact_stage_equilibrium,
)
from ..post.mesh_sensitivity_diagnostics import mesh_sensitivity_diagnostics
from ..post.support import (
    sample_support_profile,
    stage_support_result_coverage,
    support_coverage_acceptance,
    support_field_sensitivity,
)

__all__ = [
    "AuditStatus",
    "classify_balance",
    "coerce_status",
    "contact_equilibrium_by_stage",
    "contact_partial_equilibrium_by_stage",
    "contact_resultants",
    "contact_stage_equilibrium",
    "coupled_dry_budget_by_stage",
    "coupled_hydrostatic_budget_by_stage",
    "coupled_seepage_budget_by_stage",
    "dry_stage_load_balance_by_stage",
    "excavation_balance_by_stage",
    "gravity_equilibrium_by_stage",
    "mesh_sensitivity_diagnostics",
    "sample_support_profile",
    "stage_support_result_coverage",
    "summarize_audits",
    "summarize_balances",
    "support_coverage_acceptance",
    "support_field_sensitivity",
]
