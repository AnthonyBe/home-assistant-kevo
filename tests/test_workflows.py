"""Keep the GitHub workflows read-only, apart from the release job."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

WORKFLOWS = sorted((Path(__file__).parents[1] / ".github" / "workflows").glob("*.y*ml"))
# Jobs that need more than read access
JOB_ACCESS = {("release.yml", "release"): {"contents": "write"}}


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda path: path.name)
def test_workflow_only_reads(path: Path) -> None:
    """Zizmor allows some write access, so check it here."""
    workflow = yaml.safe_load(path.read_text("utf-8"))

    assert workflow["permissions"] in ({}, {"contents": "read"})
    # A job's own permissions replace the workflow's
    for name, job in workflow["jobs"].items():
        access = job.get("permissions", {})
        expected = JOB_ACCESS.get((path.name, name))
        if expected:
            assert access == expected, name
        else:
            assert access in ({}, {"contents": "read"}), name
