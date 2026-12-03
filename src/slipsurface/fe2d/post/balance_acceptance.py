"""Shared acceptance classifier for the bounded F7 global equilibrium audits.

A completed numerical calculation is not automatically a passing force
balance. Keep unsupported, numerical failure and accepted separate.
"""

from __future__ import annotations

import math

from .audit_status import AuditStatus, summarize_audits


def classify_balance(row: dict, metric: str, *, tolerance: float = 1e-6) -> dict:
    """Return an annotated copy; never silently certify nonfinite residuals."""
    if not math.isfinite(tolerance) or tolerance <= 0:
        raise ValueError("Balance tolerance must be finite and positive")
    value = float(row[metric])
    result = dict(row)
    result["acceptance_tolerance"] = tolerance
    if not math.isfinite(value) or value < 0:
        result["status"] = AuditStatus.FAILED.value
        result["reason"] = f"Invalid relative force imbalance: {value}"
    elif value <= tolerance:
        result["status"] = AuditStatus.PASSED.value
    else:
        result["status"] = AuditStatus.FAILED.value
        result["reason"] = (
            f"Relative force imbalance {value:.6g} exceeds {tolerance:.6g}"
        )
    return result


def summarize_balances(rows: list[dict]) -> dict:
    """Compact balance summary without interpreting unsupported as passing.

    Balance rows only distinguish ``passed``/``failed``/``unsupported``; the full
    audit vocabulary is available through :func:`summarize_audits`.
    """
    report = summarize_audits(rows)
    keys = ("passed", "failed", "unsupported", "total", "all_supported_passed", "fully_verified")
    return {key: report[key] for key in keys}


__all__ = ["classify_balance", "summarize_balances"]
