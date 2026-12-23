"""Enforce the standards in CONTRIBUTING.md that can be read from the source."""

from __future__ import annotations

from pathlib import Path
import re

import pytest

MODULES = sorted(
    (Path(__file__).parents[1] / "custom_components" / "kevo_plus").glob("*.py")
)
FORBIDDEN = {
    r"ClientSession\(": "get the web session from Home Assistant's helpers",
    r"hass\.data\b": "keep runtime state in entry.runtime_data",
    r"(?<!native_)(?<!suggested_)unit_of_measurement\b": (
        "use native_unit_of_measurement"
    ),
}
# The client, and the two modules that hand it Home Assistant's web session.
MAY_USE_NETWORK = {"api.py", "__init__.py", "config_flow.py"}
NETWORK = re.compile(
    r"^\s*(?:from|import) .*"
    r"\b(?:aiohttp|aiohttp_client|httpx|httpx2|httpx_client|requests|socket"
    r"|urllib|websockets)\b",
    re.MULTILINE,
)


@pytest.mark.parametrize("path", MODULES, ids=lambda path: path.name)
def test_uses_current_patterns(path: Path) -> None:
    """The integration uses Home Assistant's current patterns."""
    source = path.read_text("utf-8")
    found = [why for pattern, why in FORBIDDEN.items() if re.search(pattern, source)]
    assert found == []


@pytest.mark.parametrize(
    "path",
    [path for path in MODULES if path.name not in MAY_USE_NETWORK],
    ids=lambda path: path.name,
)
def test_only_the_client_uses_the_network(path: Path) -> None:
    """Entities and other modules go through the Kevo client."""
    assert not NETWORK.search(path.read_text("utf-8"))
