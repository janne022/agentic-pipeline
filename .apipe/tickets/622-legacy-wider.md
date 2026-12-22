# Ticket 622-legacy-wider: Legacy-name test covers tests, .apipe, plugins and .github

issue: #622
branch: claude/622-legacy-wider

## Goal
Widen the legacy-name test from PR #702 (`tests/test_legacy_names.py`) to the paths its review said it skips: `tests/`, `.apipe/` config (not `.apipe/artifacts/`, not tickets), `plugins/`, and `.github/`, and make it report files it cannot decode instead of skipping them silently.

## Requirements
1. Extend the scanned path set; keep `git ls-files` as the source of files.
2. Exclude the test file itself and any fixture that deliberately contains a legacy name (allow-list with reason; stale-entry check still applies).
3. Fix or allow-list (with a reason) any real hit found. Real current occurrences should be renamed, not allow-listed, unless they are history or compatibility (e.g. reading an old file name).
4. A non-UTF-8 tracked file under the scanned paths is reported as a failure unless it is a known binary type (by extension list: png, jpg, gif, ico, pdf, woff, woff2, ttf, zip, gz, db, sqlite, duckdb) or allow-listed.

## Acceptance
- [ ] `wsl_pytest tests/test_legacy_names.py` passes.
- [ ] A self-test shows an undecodable non-binary file is reported.
- [ ] The PR body lists every newly allow-listed path with its reason and every renamed occurrence.

## Files
- tests/test_legacy_names.py
- files with real legacy occurrences

## Out of scope
Renaming runner labels, the WSL distro or ~/.hermes runtime names.

## Decisions
- Cite `agentic-pipeline-rename`, plus any other the decision-citation gate names.
