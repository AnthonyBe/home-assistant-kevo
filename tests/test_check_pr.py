"""Tests for the pull request description check."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.check_pr import find_problems

TITLE = "fix: keep push updates after a reconnect"
BODY = """## Description

Push updates stopped after a reconnect.

## Type of change

- [x] Bug fix
- [ ] New feature

## Changes made

- `api.py`: refresh on every connect.

## Testing

```text
## not a heading
116 passed
```

## Breaking changes

None

## Related issues

None

## Checklist

- [x] A new test fails without this change
- [ ] N/A: no sensitive data involved
"""


@pytest.mark.parametrize(
    "title", [TITLE, "feat(lock): add x", "refactor!: drop y", "release: 2.2.0"]
)
def test_complete_description_passes(title: str) -> None:
    """A complete description passes, with either kind of line ending."""
    assert find_problems(title, BODY) == []
    assert find_problems(title, BODY.replace("\n", "\r\n")) == []


@pytest.mark.parametrize(
    ("title", "old", "new", "problem"),
    [
        ("Update README", "", "", "Title must look like"),
        ("fix:", "", "", "Title must look like"),
        (TITLE, "## Testing", "## Tests", "'Testing' is missing"),
        (TITLE, "\nNone\n\n## Related", "\n<!-- x -->\n\n## Related", "'Breaking"),
        (TITLE, "- [x] Bug fix", "- [ ] Bug fix", "at least one type"),
        (TITLE, "## not a heading\n116 passed\n", "", "real output"),
        (TITLE, "- [x] A new", "- [ ] A new", "not ticked"),
        (TITLE, "N/A: no sensitive data involved", "N/A:", "not ticked"),
    ],
)
def test_incomplete_description_fails(
    title: str, old: str, new: str, problem: str
) -> None:
    """Each gap is reported as exactly one problem."""
    problems = find_problems(title, BODY.replace(old, new) if old else BODY)
    assert len(problems) == 1
    assert problem in problems[0]


def test_blank_template_fails() -> None:
    """The untouched template is rejected, but has every section."""
    template = Path(__file__).parents[1] / ".github/pull_request_template.md"
    problems = find_problems(TITLE, template.read_text("utf-8"))
    assert "Section 'Description' is missing or empty" in problems
    assert "Tick at least one type of change" in problems
    assert not any("'Checklist' is missing" in problem for problem in problems)
