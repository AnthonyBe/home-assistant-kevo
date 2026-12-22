"""Enforce the standards in CONTRIBUTING.md that can be read from the source."""

from __future__ import annotations

from pathlib import Path
import re

import pytest

PACKAGE = Path(__file__).parents[1] / "custom_components" / "kevo_plus"
FORBIDDEN = {
    r"ClientSession\(": "get the web session from Home Assistant's helpers",
    r"hass\.data\b": "keep runtime state in entry.runtime_data",
    r"(?<!native_)unit_of_measurement\b": "use native_unit_of_measurement",
}


@pytest.mark.parametrize("path", sorted(PACKAGE.glob("*.py")), ids=lambda p: p.name)
def test_forbidden_patterns(path: Path) -> None:
    """The integration uses Home Assistant's current patterns."""
    source = path.read_text("utf-8")
    found = [why for pattern, why in FORBIDDEN.items() if re.search(pattern, source)]
    assert found == []


@pytest.mark.parametrize("name", ["entity.py", "lock.py", "sensor.py"])
def test_entities_do_no_network_io(name: str) -> None:
    """Entities use the Kevo client and never import a network library."""
    source = (PACKAGE / name).read_text("utf-8")
    assert not re.search(
        r"^\s*(import|from) (aiohttp|httpx|requests)", source, re.MULTILINE
    )
