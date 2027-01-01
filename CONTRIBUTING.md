# Contributing

This integration is kept at a Platinum-equivalent standard (see
[Quality](README.md#quality)). This page is how each change stays there.

## The steps

1. **Branch** from `master`: `fix/...`, `feat/...`, `docs/...`, `ci/...`.
2. **Change one thing.** Unrelated fixes get their own pull request.
3. **Test it.** A fix needs a test that fails without it.
4. **Update `CHANGELOG.md`**, written for users: under `## Unreleased`, or
   under the current beta's heading while a beta is out, never both. Use only
   `###` headings, lists and plain text, as it becomes the release notes.
5. **Run the checks** (below) until everything says `PASS`.
6. **Open a pull request** and complete every section of the template.
7. **Get two reviews.** First, a new sub-agent that did not write the change
   (or another person). Then comment `@coderabbitai review`, and again after
   each round of fixes. Fix or answer every finding, then tick the review
   items. The "PR description" check stays red until they are ticked, but it
   can't tell whether the reviews happened: confirm that before merging.
8. **Squash and merge** once all checks pass.

## Run the checks

Set up once, on Linux or macOS. On Windows use WSL, because Home Assistant's
test tools don't run on Windows itself:

```bash
python3.14 -m venv .venv && . .venv/bin/activate
pip install -r requirements_test.txt
# Apply Home Assistant's own package constraints, as CI does
pip install -r requirements_test.txt -c "$(python -c 'import homeassistant, pathlib; print(pathlib.Path(homeassistant.__file__).with_name("package_constraints.txt"))')"
```

Then, before every push:

```bash
python scripts/check.py
```

It ends with a summary to paste into the pull request's Testing section.

## What is checked, and by what

| Standard | Enforced by |
| --- | --- |
| Lint and formatting | `scripts/check.py`: Ruff |
| Strict typing | `scripts/check.py`: `mypy --strict` |
| Tests pass, coverage at least 95% | `scripts/check.py`: pytest |
| No warnings from our code, and no deprecated or blocking use reported by Home Assistant | pytest: `filterwarnings`, `tests/conftest.py`, `tests/test_deprecations.py` |
| Home Assistant web session, `runtime_data`, native sensor properties, network access only in the Kevo client | pytest: `tests/test_standards.py` |
| Same version in the manifest, `pyproject.toml` and changelog, in the format below | `scripts/check.py` |
| Works on the oldest supported and newest Home Assistant, betas included | CI: both test jobs, on every push and weekly |
| Valid manifest, translations and Marketplace metadata | CI: Hassfest and Marketplace jobs |
| Workflows only read (except to publish a release), pin their actions and keep untrusted text out of scripts | pytest: `tests/test_workflows.py`; `scripts/check.py`: zizmor |
| GitHub Actions up to date | Dependabot: a weekly pull request when there are updates |
| Complete pull request title and description | CI: `scripts/check_pr.py`, except on Dependabot's |
| Everything CI can't prove | The template's checklists, and both reviews |

The "PR description" check uses the workflow, script and template from the pull
request itself, so review any change to those three files with extra care.

If a machine can check something, add it to a script or test as well as the
checklist. Never lower a threshold or skip a test to make a check pass.

## Pull requests are the commit history

Pull requests are squash merged, so the title and description become the commit
message. Write them for someone reading `git log` in two years.

- **Title:** `type: summary`, where type is `feat`, `fix`, `refactor`, `perf`,
  `test`, `docs`, `ci`, `chore`, `release` or `revert`. Add `!` for a breaking change
  (`feat!: ...`).
- **Description:** the problem first, then what changed for the user.
- **Changes made:** one bullet per change, naming the file or function and why.
- **Testing:** real output only, plus what was not tested.
- **Quality scale and standards:** confirms the change follows Home Assistant's
  rules. If no integration code changed, replace the list with `N/A: reason`.
- **Checklist:** tick an item only if you did it. If it doesn't apply, leave it
  unticked and add `N/A: reason` to the end. Don't reword or delete items.

### Repository settings this relies on

- **Settings, General, Pull Requests:** allow squash merging only, with the
  default message set to "Pull request title and description".
- **The `master` ruleset:** require "Hassfest", "Lint, type-check and test" and
  "PR description".
- **A ruleset for all tags:** block updates and deletions, so a published version
  can't change.

## Breaking changes

Don't change unique IDs, entity IDs, stored config entry data or the minimum
Home Assistant version without agreeing it first. When it is agreed, describe
who is affected and what they must do, in both the pull request and changelog.

## Releases

1. Open a `release: x.y.z` pull request that sets the version in
   `manifest.json` and `pyproject.toml`, and renames `## Unreleased`
   (or the beta's heading) in `CHANGELOG.md` to `## x.y.z`. Merge it.
2. Run the **Release** workflow on `master` from the Actions tab. To see the
   version and notes first, run it with **Only show the version and notes**.
3. Update through the Marketplace on a real system. Confirm the integration
   loads and the log is clean.

The workflow tags the newest commit on `master` with the version in
`manifest.json`, and publishes that changelog section as the notes. It stops if
the version is already tagged, doesn't match the changelog, or there are changes
under `## Unreleased`. If a run fails, start a new one instead of running it
again. Don't create tags or releases by hand: the Marketplace goes by the tag
and its pre-release setting, and doesn't warn you if they are wrong.

### Betas

Publish a beta first when a change needs real locks to prove it: signing in,
the connection, lock state or commands. Other changes can go straight to a
normal release.

- Number them `x.y.zb1`, `x.y.zb2` and so on. Every beta needs its own number.
- Follow the steps above. The workflow marks the version as a pre-release by
  itself, so the Marketplace only offers it to people who ask for betas.
- Use one changelog section for the whole version. While a beta is out, add new
  entries to that section and rename its heading for the next beta, and to
  `x.y.z` for the normal release.
- Lock and unlock a door from Home Assistant, turn it once by hand, and check
  the outages in the diagnostics after a few days. Then publish `x.y.z`.
