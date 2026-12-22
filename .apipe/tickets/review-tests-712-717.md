# Ticket review-tests-712-717: Pin zero-findings report and root-only BDD runner manifest

issue: #477
branch: claude/review-tests-712-717

## Goal
Pin two behaviours that the reviews of #712 and #717 found correct but untested.

## Requirements
1. src/agentic_pipeline/review_findings.py `build_report` with zero findings: share is 0.0 (no division), level counts are empty or zero, and the report renders. Add a test in tests/test_structured_qa_findings.py.
2. The controller reads the BDD runner from `Controller.root`'s manifest, never from the feature worktree (#717): a test where the root manifest declares no runner (or `auto`) and the feature's worktree contains `.apipe/pipeline.yaml` declaring `bdd_runner: cucumber-js` still gets the default bdd-acceptance argv. Add it next to the #717 tests in tests/v2/test_layer_cases.py, following their fixtures.
3. Test-only: if either test fails, stop and report the failure instead of changing source.

## Acceptance
- [ ] Both tests pass: `wsl_pytest tests/test_structured_qa_findings.py tests/v2/test_layer_cases.py`.

## Files
- tests/test_structured_qa_findings.py
- tests/v2/test_layer_cases.py

## Out of scope
Source changes.

## Decisions
- Run the decision-citation gate and cite what it names.
