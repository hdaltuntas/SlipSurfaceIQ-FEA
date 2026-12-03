"""Shared audit vocabulary and aggregation contract."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from slipsurface.fe2d.post import AuditStatus, summarize_audits
from slipsurface.fe2d.post.balance_acceptance import summarize_balances

_POST = Path(__file__).resolve().parents[2] / "src" / "slipsurface" / "fe2d" / "post"


def test_only_passed_rows_are_fully_verified():
    report = summarize_audits([
        {"status": "passed"},
        {"status": "unsupported"},
        {"status": "diagnostic_only"},
    ])
    assert report["passed"] == 1
    assert report["unsupported"] == 1
    assert report["all_supported_passed"] is True
    assert report["fully_verified"] is False
    assert report["total"] == 3


def test_missing_and_unknown_statuses_are_not_silently_accepted():
    report = summarize_audits([{}])
    assert report["missing"] == 1
    assert report["fully_verified"] is False
    with pytest.raises(ValueError, match="Unknown audit status"):
        summarize_audits([{"status": "looks_fine"}])


def test_empty_report_is_not_verified():
    report = summarize_audits([])
    assert report["total"] == 0
    assert report["fully_verified"] is False
    assert summarize_balances([])["fully_verified"] is False


def test_post_modules_only_emit_registered_status_words():
    pattern = re.compile(r'["\']status["\']\s*:\s*["\']([a-z_]+)["\']')
    allowed = {status.value for status in AuditStatus}
    unknown = {}
    for path in _POST.glob("*.py"):
        for match in pattern.finditer(path.read_text(encoding="utf-8")):
            if match.group(1) not in allowed:
                unknown.setdefault(path.name, set()).add(match.group(1))
    assert not unknown, f"Unregistered audit status words: {unknown}"

def test_audit_family_facades_export_callables():
    from slipsurface.fe2d.post import balance, contact, support

    for module in (balance, contact, support):
        assert module.__all__
        for name in module.__all__:
            assert callable(getattr(module, name)), f"{module.__name__}.{name}"

def test_api_diagnostics_is_read_only_and_resolves():
    from slipsurface.fe2d import api

    for name in api.diagnostics.__all__:
        assert hasattr(api.diagnostics, name), name
    assert api.diagnostics.AuditStatus.PASSED is AuditStatus.PASSED
