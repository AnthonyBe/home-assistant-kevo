"""Keep the GitHub workflows read-only."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

WORKFLOWS = sorted((Path(__file__).parents[1] / ".github" / "workflows").glob("*.y*ml"))


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda path: path.name)
def test_workflow_only_reads(path: Path) -> None:
    """Zizmor allows some write access, so check it here.

    If a job ever needs more, allow that one job by name.
    """
    workflow = yaml.safe_load(path.read_text("utf-8"))

    assert workflow["permissions"] in ({}, {"contents": "read"})
    # A job's own permissions replace the workflow's
    for name, job in workflow["jobs"].items():
        assert job.get("permissions", {}) in ({}, {"contents": "read"}), name
