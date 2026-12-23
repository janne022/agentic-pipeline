# Ticket 786-init-keeps-edits: apipe init keeps files that the target changed

issue: none
branch: none

## Goal
A second `apipe init` never destroys a file that the target changed (#786).

## Requirements
- **`apipe init` on an existing target overwrites `.github/pull_request_template.md`** (`init.py:625`), also when the target changed it. `apipe install claude` keeps an existing one. Keep a file that the target changed, and say so; `--force` or an equal old version may replace it.
- Check every other file that `apipe init` writes on a second run for the same problem, and list them in the PR.
- **Wrong advice for a target's own script:** when a custom gate runs its own file under `.apipe/pipeline/` and that file is missing, `ci-template` recommends `apipe init`, which never creates it. Name `apipe init` only for vendored files; for others say that the file is missing. (`cli.py:1239`)

Files that are vendored or generated and marked as such are still replaced. The behaviour matches how `apipe install claude` decides (content equal to a version that the station wrote, or unknown and therefore kept).

## Acceptance
- [ ] Tests through the CLI in temporary repositories: first run, second run unchanged, second run after an edit, second run with an older station version of the file, CRLF.
- [ ] Every file that `apipe init` writes has a test for "changed by the target" or is listed as vendored.
- [ ] `wsl_pytest tests -k "init or citemplate or ci_missing or vendor" -m "not slow"` passes.

## Files
- src/agentic_pipeline/init.py, cli.py
- tests, docs that describe `apipe init`

## Out of scope
- install_claude.py (PR #761 is open on it).

## Decisions
Check `decisions_list` for the changed paths.
