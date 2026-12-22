"""Tests for the pull request description check."""

from __future__ import annotations

import pytest

from scripts.check_pr import SKIPPABLE, TEMPLATE, find_problems, split_sections

SECTIONS = split_sections(TEMPLATE.read_text("utf-8"))
STANDARDS = SECTIONS[SKIPPABLE].replace("[ ]", "[x]")
CHECKLIST = SECTIONS["Checklist"].replace("[ ]", "[x]")
TITLE = "fix: keep push updates after a reconnect"
BODY = f"""## Description

Push updates stopped after a reconnect.

## Type of change

- [x] Bug fix
- [ ] New feature

## Changes made

- `api.py`: refresh on every connect.

## {SKIPPABLE}

{STANDARDS}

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

{CHECKLIST}
"""
FIRST_STANDARD = STANDARDS.split("\n", maxsplit=1)[0]
LAST_ITEM = CHECKLIST.rsplit("\n", maxsplit=1)[-1]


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
        (TITLE, FIRST_STANDARD, "- [ ] Verified", "not ticked"),
        (TITLE, LAST_ITEM, "- [ ] No tokens", "not ticked"),
        (TITLE, LAST_ITEM, "- [ ] N/A:", "not ticked"),
        (TITLE, FIRST_STANDARD, "", "fewer items"),
        (TITLE, LAST_ITEM, "", "fewer items"),
        (TITLE, CHECKLIST, "N/A: small change", "fewer items"),
    ],
)
def test_incomplete_description_fails(
    title: str, old: str, new: str, problem: str
) -> None:
    """Each gap is reported as exactly one problem."""
    problems = find_problems(title, BODY.replace(old, new) if old else BODY)
    assert len(problems) == 1
    assert problem in problems[0]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (LAST_ITEM, "- [ ] N/A: nothing sensitive involved"),
        (STANDARDS, "N/A: documentation only"),
    ],
)
def test_not_applicable_with_a_reason_passes(old: str, new: str) -> None:
    """One item, or the whole standards list, can be marked as not applicable."""
    assert find_problems(TITLE, BODY.replace(old, new)) == []


def test_blank_template_fails() -> None:
    """The untouched template is rejected, but has every section."""
    problems = find_problems(TITLE, TEMPLATE.read_text("utf-8"))
    assert "Section 'Description' is missing or empty" in problems
    assert "Tick at least one type of change" in problems
    assert not any("'Checklist' is missing" in problem for problem in problems)
