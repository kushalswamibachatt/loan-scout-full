"""Health check orchestration tests."""

import pytest

from app.services.health_service import _dependency_check


def test_dependency_check_required_ok():
    check = _dependency_check({"status": "ok", "healthy": True, "host": "db"}, name="db", gates_readiness=True)
    assert check.healthy is True
    assert check.status.value == "ok"


def test_dependency_check_required_error():
    check = _dependency_check({"status": "error", "healthy": False}, name="db", gates_readiness=True)
    assert check.healthy is False


def test_dependency_check_optional_skipped():
    check = _dependency_check(
        {"status": "skipped", "healthy": True, "reason": "not configured"},
        name="bq",
        gates_readiness=False,
    )
    assert check.healthy is True
    assert check.status.value == "skipped"


def test_dependency_check_optional_error_when_required():
    check = _dependency_check(
        {"status": "error", "healthy": False, "error": "Forbidden"},
        name="bq",
        gates_readiness=True,
    )
    assert check.healthy is False
