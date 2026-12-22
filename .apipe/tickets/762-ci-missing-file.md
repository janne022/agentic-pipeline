# Ticket 762-ci-missing-file: Generated CI names a missing vendored file or decision step

issue: none
branch: none

## Goal
Generated CI says clearly when the decision check's file or step is missing (#762).

## Requirements
1. `apipe ci-template` warns on stderr when a vendored file that the generated workflow calls does not exist in the target. The warning names the file and `apipe init`. The workflow is still written and the exit code stays as it is, unless the existing drift check already uses another one.
2. The check covers every vendored file that the workflow calls, not only the decision check, and derives the list from the generated workflow or the vendoring list, so that a new step cannot be forgotten.
3. Whether the decision step exists is decided when the workflow is generated (`citemplate.py:497`). When records were added later and the workflow has no step, or the index exists without records and without a step, the drift check and `apipe install doctor` report it and name the command that repairs it.
4. A repository without decision records and without an index gets no warning.
5. The committed workflow of this repository does not change.

## Acceptance
- [ ] Tests in temporary repositories for each case of 1 to 4, through the CLI.
- [ ] `apipe ci-template --repo .` leaves `.github/workflows/pipeline.yml` of this repository unchanged.
- [ ] `wsl_pytest tests -k "citemplate or ci_template or decision or doctor or init" -m "not slow"` passes.

## Files
- src/agentic_pipeline/citemplate.py, the drift check, the doctor
- tests, docs/install-claude.md if it describes the check

## Out of scope
- `install_claude.py` skill handling (PR #761 is open on it). If the doctor needs a change there, keep it to one call into a helper elsewhere.
- Changes to `.apipe/pipeline.yaml` and to existing gates.

## Decisions
Check `decisions_list` for the changed paths.
