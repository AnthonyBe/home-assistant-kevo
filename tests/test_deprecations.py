"""Fail when Home Assistant reports that this integration uses deprecated API."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).parents[1]
MODULES = sorted(
    ".".join(path.relative_to(ROOT).with_suffix("").parts).removesuffix(".__init__")
    for path in (ROOT / "custom_components" / "kevo_plus").glob("*.py")
)


def test_imports_log_no_warnings() -> None:
    """Importing every module logs nothing.

    Home Assistant reports deprecated constants once, at import, which is
    before pytest's fixtures can see it. So import in a fresh interpreter.
    """
    imports = "; ".join(f"import {module}" for module in MODULES)
    result = subprocess.run(
        [sys.executable, "-c", f"import logging; logging.basicConfig(); {imports}"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    reports = [line for line in result.stderr.splitlines() if "kevo_plus" in line]
    assert reports == []
