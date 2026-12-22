"""Check that a pull request's title and description meet CONTRIBUTING.md.

Reads PR_TITLE and PR_BODY from the environment, so untrusted text never
reaches a shell. Usage: python scripts/check_pr.py
"""

import os
from pathlib import Path
import re
import sys

TYPES = "feat|fix|refactor|perf|test|docs|ci|chore|release"
SECTIONS = (
    "Description",
    "Type of change",
    "Changes made",
    "Home Assistant quality scale and standards",
    "Testing",
    "Breaking changes",
    "Related issues",
    "Checklist",
)
CHECKLISTS = ("Home Assistant quality scale and standards", "Checklist")
# Only this list can be skipped as a whole, when no integration code changed.
SKIPPABLE = "Home Assistant quality scale and standards"
TEMPLATE = Path(__file__).parents[1] / ".github" / "pull_request_template.md"
BOX = re.compile(r"^\s*[-*] \[[ xX]\] \S", re.MULTILINE)
FENCE = re.compile(r"^```[^\n]*\n(.*?)^```", re.MULTILINE | re.DOTALL)
UNTICKED = re.compile(r"^\s*[-*] \[ \] (?!N/A: *\S)(.+)$", re.MULTILINE)


def split_sections(body: str) -> dict[str, str]:
    """Return the text under each level-two heading, without comments."""
    body = re.sub(r"<!--.*?-->", "", body.replace("\r\n", "\n"), flags=re.DOTALL)
    sections: dict[str, str] = {}
    name = ""
    in_fence = False
    for line in body.split("\n"):
        if line.startswith("```"):
            in_fence = not in_fence
        if not in_fence and line.startswith("## "):
            name = line[3:].strip()
            sections[name] = ""
        elif name:
            sections[name] += f"{line}\n"
    return {name: text.strip() for name, text in sections.items()}


def find_problems(title: str, body: str) -> list[str]:
    """Return what must be fixed before the pull request can be merged."""
    problems = []
    if not re.match(rf"(?:{TYPES})(?:\([\w-]+\))?!?: \S", title):
        problems.append(f"Title must look like 'type: summary' ({TYPES})")

    sections = split_sections(body)
    problems += [
        f"Section '{name}' is missing or empty"
        for name in SECTIONS
        if not sections.get(name)
    ]
    if (kind := sections.get("Type of change")) and not re.search(
        r"^\s*[-*] \[[xX]\]", kind, re.MULTILINE
    ):
        problems.append("Tick at least one type of change")
    if (testing := sections.get("Testing")) and not any(
        block.strip() for block in FENCE.findall(testing)
    ):
        problems.append("Testing needs real output in a code block")
    template = split_sections(TEMPLATE.read_text("utf-8"))
    for name in CHECKLISTS:
        text = sections.get(name, "")
        if not text or (name == SKIPPABLE and re.match(r"N/A: *\S", text)):
            continue
        if len(BOX.findall(text)) < len(BOX.findall(template[name])):
            problems.append(f"'{name}' has fewer items than the template")
        problems += [
            f"'{name}' item not ticked or marked 'N/A: reason': {item}"
            for item in UNTICKED.findall(text)
        ]
    return problems


def main() -> int:
    """Print any problems and return the exit status."""
    problems = find_problems(
        os.environ.get("PR_TITLE", ""), os.environ.get("PR_BODY", "")
    )
    for problem in problems:
        print(f"- {problem}")
    if not problems:
        print("The PR title and description meet the standard")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
