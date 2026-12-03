"""One vocabulary and one aggregator for the read-only F7 audit reports.

Individual audits intentionally keep their own evidence dictionaries, but they
must not invent new status words. ``AuditStatus`` is the closed set used by the
package; ``summarize_audits`` rejects an unknown word instead of silently
counting it as a pass. Only ``passed`` is a verified result — ``compared``,
``diagnostic_only`` and ``complete`` remain descriptive.
"""

from __future__ import annotations

from enum import Enum


class AuditStatus(str, Enum):
    """Closed status vocabulary for post-processing evidence rows."""

    PASSED = "passed"
    FAILED = "failed"
    UNSUPPORTED = "unsupported"
    INVALID = "invalid"
    BLOCKED = "blocked"
    INCOMPLETE = "incomplete"
    NOT_APPLICABLE = "not_applicable"
    DIAGNOSTIC_ONLY = "diagnostic_only"
    COMPARED = "compared"
    MISSING = "missing"
    AVAILABLE = "available"
    UNAVAILABLE = "unavailable"
    COMPLETE = "complete"
    DIAGNOSTIC_COMPLETE = "diagnostic_complete"
    INACTIVE = "inactive"


def coerce_status(value) -> AuditStatus:
    """Return the enum member for ``value``; reject unknown or non-string words."""
    if isinstance(value, AuditStatus):
        return value
    if not isinstance(value, str):
        raise ValueError(f"Audit status must be a string, not {type(value).__name__}")
    try:
        return AuditStatus(value)
    except ValueError as exc:
        raise ValueError(f"Unknown audit status: {value!r}") from exc


def summarize_audits(rows, *, key: str = "status") -> dict:
    """Count every status, rejecting unknown words and never promoting diagnostics.

    Missing status keys are reported as ``missing`` rather than dropped, so a
    truncated report cannot look complete. ``fully_verified`` requires every row
    to be ``passed`` and at least one row to exist.
    """
    counts = {status.value: 0 for status in AuditStatus}
    for row in rows:
        status = coerce_status(row.get(key, AuditStatus.MISSING))
        counts[status.value] += 1
    total = len(rows)
    return {
        **counts,
        "total": total,
        "all_supported_passed": counts["failed"] == 0 and counts["passed"] > 0,
        "fully_verified": bool(rows) and counts["passed"] == total,
    }


__all__ = ["AuditStatus", "coerce_status", "summarize_audits"]
