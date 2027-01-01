"""Run the local checks and print a summary to paste into a PR.

CI also runs Hassfest, the Marketplace checks and the newest Home Assistant.

Usage: python scripts/check.py
"""

import json
from pathlib import Path
import re
import subprocess
import sys
import sysconfig
import tomllib

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = "custom_components/kevo_plus"
MIN_COVERAGE = 95
# 2.3.0, or 2.3.0b1 for a beta, like Home Assistant's own. It is also the tag
NUMBER = "(0|[1-9][0-9]*)"
VERSION = re.compile(rf"{NUMBER}\.{NUMBER}\.{NUMBER}(b[1-9][0-9]*)?")
CHECKS = {
    "Ruff lint": ["ruff", "check", "."],
    "Ruff format": ["ruff", "format", "--check", "."],
    "Mypy strict": ["mypy", "--strict", "--ignore-missing-imports", PACKAGE],
    "Pytest": [
        "pytest",
        "--cov=custom_components.kevo_plus",
        "--cov-report=term-missing",
        f"--cov-fail-under={MIN_COVERAGE}",
    ],
    # Offline, so that a token in the environment doesn't change the result
    "Workflow security": [
        "zizmor",
        "--offline",
        "--strict-collection",
        "--no-progress",
        "--color=never",
        ".github",
    ],
}


def read_version() -> str:
    """Return the version in the manifest, which Home Assistant goes by."""
    manifest = json.loads((ROOT / PACKAGE / "manifest.json").read_text("utf-8"))
    return str(manifest["version"])


def check_versions() -> tuple[bool, str]:
    """Check the manifest, pyproject and newest changelog release agree."""
    version = read_version()
    if not VERSION.fullmatch(version):
        return False, f"{version} should look like 2.3.0, or 2.3.0b1 for a beta"
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))
    released = re.search(
        r"^## (\d.*?)\s*$", (ROOT / "CHANGELOG.md").read_text("utf-8"), re.MULTILINE
    )
    versions = {
        "manifest.json": version,
        "pyproject.toml": pyproject["project"]["version"],
        "CHANGELOG.md": released.group(1) if released else "none",
    }
    if len(set(versions.values())) == 1:
        return True, f"{version} everywhere"
    return False, ", ".join(f"{name} {version}" for name, version in versions.items())


def run(command: list[str]) -> tuple[bool, str]:
    """Run a check, echo its output and return its result and last line."""
    print(f"\n$ {' '.join(command)}", flush=True)
    if command[0] == "zizmor":
        # A program, not a module that Python can run
        path = Path(sysconfig.get_path("scripts"), "zizmor")
        if not path.exists():
            return False, "not installed: pip install -r requirements_test.txt"
        program = [str(path)]
    else:
        program = [sys.executable, "-m", command[0]]
    result = subprocess.run(
        [*program, *command[1:]],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    print(result.stdout, flush=True)
    lines = [line.strip("= ") for line in result.stdout.splitlines() if line.strip()]
    detail = lines[-1] if lines else "no output"
    if total := re.search(r"^TOTAL.*?([\d.]+)%$", result.stdout, re.MULTILINE):
        detail += f", {total.group(1)}% coverage (minimum {MIN_COVERAGE}%)"
    return result.returncode == 0, detail


def main() -> int:
    """Run all checks, even after a failure, and print the summary."""
    from homeassistant.const import __version__  # noqa: PLC0415

    results = {name: run(command) for name, command in CHECKS.items()}
    results["Versions"] = check_versions()

    print("\n--- Paste into the PR's Testing section ---")
    print("$ python scripts/check.py")
    print(f"Home Assistant {__version__}, Python {sys.version.split()[0]}")
    for name, (passed, detail) in results.items():
        print(f"{'PASS' if passed else 'FAIL'}  {name}: {detail}")
    return 0 if all(passed for passed, _ in results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
