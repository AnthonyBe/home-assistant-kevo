<!--
Title: `type: summary`, e.g. `fix: keep push updates after a reconnect`.
Types: feat, fix, refactor, perf, test, docs, ci, chore, release.

PRs are squash merged, so this title and description become the commit
message on master. Keep every heading; delete the comments. The
"PR description" check fails while a section is empty.
See CONTRIBUTING.md for the full standard.
-->

## Description

<!-- What was wrong or missing, what this does about it, and what the user will notice. -->

## Type of change

<!-- Tick at least one. -->

- [ ] Bug fix
- [ ] New feature
- [ ] Refactor (no change in behaviour)
- [ ] Tests or CI
- [ ] Documentation
- [ ] Release

## Changes made

<!-- One bullet per change: name the file or function, what changed and why. -->

## Testing

<!-- Paste the real output of `python scripts/check.py`, plus any live test on Home Assistant. Say what was NOT tested. -->

```text
```

## Breaking changes

<!-- Who is affected and what they must do, or "None". -->

## Related issues

<!-- `Closes #123`, `Part of #123`, or "None". -->

## Checklist

<!-- Only things CI can't prove. Tick each one, or mark it: - [ ] N/A: reason -->

- [ ] Checked against the [quality scale rules](https://contributors.home-assistant.io/core/quality-scale/) and developer blog that apply to this change
- [ ] A new or changed test fails without this change
- [ ] Unique IDs, entity IDs and stored config entry data are unchanged, or the break is described above
- [ ] New sensitive data is redacted in diagnostics and never logged
- [ ] README, translations and `CHANGELOG.md` (under Unreleased) match the new behaviour
- [ ] No credentials, tokens or personal data in the code, tests or output above
