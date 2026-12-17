# Ticket v040-notes-update: v0.4.0 notes: add the PRs merged after the bump

issue: #595
branch: claude/v040-notes-update

## Goal
Bring `docs/releases/v0.4.0.md` up to date before tagging v0.4.0: PRs merged after the notes were written (#713) are in the release but not in the notes.

## Requirements
1. List the PRs merged to main after #713: `git log --merges --first-parent <merge commit of #713>..origin/main --oneline` (find #713's merge with `git log --merges --grep "#713" origin/main`). Expected at least #712, #714, #715, #717, #718, #719, #720, #721, and the #720 follow-up PR if merged by then.
2. Add each to the right section of docs/releases/v0.4.0.md in the existing style (one or two sentences on what changed for a user, with the PR number). Update "Upgrading" if any of them changes behaviour a user relies on (e.g. #715: a belt worker editing an existing `.feature` file is now refused until a test correction is approved; #714: `APIPE_DEV_WSL_DISTRO` / `APIPE_DEV_WSL_USER`; #719: the doctor now checks role MCP tools; #720: init proposes doc_claims / contract_orphans and warns on `frontend.axe`). Update "Known gaps" (e.g. #543 open, #709 held, #716 closed).
3. Do not change the version (already 0.4.0) and do not tag.

## Acceptance
- [ ] Every PR merged to main after #713 appears in the notes (list them in the PR body with their section).
- [ ] No claim in the notes is missing from main.
- [ ] `wsl_pytest tests -k "release or doc"` passes (state counts) if any test reads release notes.

## Files
- docs/releases/v0.4.0.md

## Out of scope
Tagging, version changes.

## Decisions
- Run the decision-citation gate and cite what it names.
