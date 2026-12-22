# Instructions for AI agents

Follow [CONTRIBUTING.md](CONTRIBUTING.md) for every change. In addition:

- Never push to `master`, merge a pull request or publish a release. The
  maintainer does those.
- Run `python scripts/check.py` and paste its real output. Never write or edit
  results by hand, and say plainly what you did not test.
- Tick a checklist item only if you did it in this change.
- Before asking for a merge, have a new sub-agent review the full diff. Give it
  the diff and `CONTRIBUTING.md`, not your own reasoning.
- Comment `@coderabbitai review` when you open a pull request and after each
  round of fixes.
- Check the current Home Assistant developer docs and
  [blog](https://contributors.home-assistant.io/blog/) before using a Home
  Assistant API. Don't rely on memory.
- Call it the Marketplace, not HACS, except in the names of HACS tools and files.
- Use Australian English in documentation and code comments.

## Architecture

- `api.py` is the only module that talks to Kevo. It gets its web session from
  Home Assistant, and has no third-party dependencies. Keep it that way.
- State is pushed over a websocket. Every connect also refreshes over REST
  before entities become available. A push must never be overwritten by an
  older REST snapshot.
- Runtime state lives in `entry.runtime_data`, never in `hass.data`.
- User-facing text lives in `translations/en.json`; there is no `strings.json`.
- Keep the MIT notice in `api.py` and `THIRD_PARTY_NOTICES.md`.
