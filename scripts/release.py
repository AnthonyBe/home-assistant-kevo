"""Check the version to release and write its notes, for the Release workflow.

The notes are the version's changelog section, which Home Assistant shows to
users when they update.

Usage: python -m scripts.release NOTES_FILE
"""

import os
from pathlib import Path
import re
import sys

from scripts.check import ROOT, check_versions, read_version

BETA_NOTE = (
    "This is a beta, to try the changes on real devices. "
    "Back up Home Assistant before you install it."
)
# Lines that start something new, so they never join the line before
STARTS_BLOCK = re.compile(
    r"\s*([-*+]\s|#{1,6}\s|\d+[.)]\s|[>|<]|```|~~~|\[[^]]+\]:|={3}|_{3})"
)
# Lines that the next one never joins: headings, tables and forced line breaks
ENDS_BLOCK = re.compile(r"\s*(#{1,6}\s|\|)|.*(\s\s|\\)$")
FENCE = re.compile(r"\s*(`{3,}|~{3,})")


def unwrap(text: str) -> str:
    """Put each paragraph and list item on one line.

    GitHub shows every line break in a release's notes, unlike in a file. This
    knows the Markdown that changelogs use, but not code blocks made by
    indenting, nor tables without a leading "|".
    """
    lines: list[str] = []
    fence = ""
    joinable = False
    for line in text.splitlines():
        if fence:
            lines.append(line)
            if line.strip() == fence:
                fence = ""
        elif opening := FENCE.match(line):
            lines.append(line)
            fence = opening.group(1)
            joinable = False
        else:
            if joinable and line.strip() and not STARTS_BLOCK.match(line):
                lines[-1] += f" {line.lstrip()}"
            else:
                lines.append(line)
            joinable = bool(line.strip()) and not ENDS_BLOCK.match(lines[-1])
    return "\n".join(lines)


def release_notes(changelog: str, version: str) -> str:
    """Return the notes for the version, which must be the changelog's newest."""
    if re.search(r"^## unreleased", changelog, re.IGNORECASE | re.MULTILINE):
        raise ValueError("CHANGELOG.md still has changes under Unreleased")
    parts = re.split(r"^## (.+)$", changelog, maxsplit=2, flags=re.MULTILINE)
    newest = parts[1].strip() if len(parts) > 1 else "missing"
    if newest != version:
        raise ValueError(
            f"The newest heading in CHANGELOG.md is {newest}, not {version}"
        )
    notes = unwrap(parts[2].strip())
    if not re.search(r"^(?!#)\S", notes, re.MULTILINE):
        raise ValueError(f"CHANGELOG.md says nothing about {version}")
    if is_beta(version):
        notes = f"{BETA_NOTE}\n\n{notes}"
    return f"{notes}\n"


def is_beta(version: str) -> bool:
    """Return whether the Marketplace should only offer this to testers."""
    return "b" in version


def main() -> int:
    """Write the notes file and the workflow's outputs."""
    version = read_version()
    agrees, detail = check_versions()
    if not agrees:
        print(f"Versions: {detail}")
        return 1
    try:
        notes = release_notes((ROOT / "CHANGELOG.md").read_text("utf-8"), version)
    except ValueError as error:
        print(error)
        return 1

    Path(sys.argv[1]).write_text(notes, "utf-8")
    outputs = f"version={version}\nprerelease={str(is_beta(version)).lower()}\n"
    print(f"{outputs}\n{notes}")
    if path := os.environ.get("GITHUB_OUTPUT"):
        with Path(path).open("a", encoding="utf-8") as file:
            file.write(outputs)
    return 0


if __name__ == "__main__":
    sys.exit(main())
