"""Tests for the local check script."""

from __future__ import annotations

from pathlib import Path
import sysconfig

import pytest

from scripts.check import CHECKS, run


def test_missing_zizmor_fails_without_stopping(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An environment set up before zizmor was added still gets a summary."""
    monkeypatch.setattr(sysconfig, "get_path", lambda _: str(tmp_path))

    passed, detail = run(CHECKS["Workflow security"])

    assert not passed
    assert "requirements_test.txt" in detail
