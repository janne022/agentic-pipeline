# Ticket 479-design-gates-spec: Specify the planned design gates

issue: #479
branch: claude/479-design-gates-spec

## Goal
`docs/design-workflow.md` lists three planned design gates in one line each. Specify them, and the first browser checks, with the finish-gate pattern, so they can be built without new design decisions. Documentation only: nothing here is implemented, and the text must keep saying so.

## Requirements
Expand `## Planned pipeline gates (not implemented yet)`:
1. A table of checks: id (kebab-case), what it checks, level (`FAIL` or `WARN`), owning station (designer, frontend-worker, qa-judge or CI) and, for browser checks, the threshold and the testing skill that owns it. Existing ids `ui-boundary` (FAIL) and `design-lint` (WARN) stay; name the visual-diff check `visual-diff` (WARN).
2. First browser checks: `tap-size` (interactive targets at least 44x44 CSS px), `overflow-320` (no horizontal scroll at 320 px width), `collision` (no overlapping interactive elements or text), `reduced-motion` (with `prefers-reduced-motion: reduce`, nothing stays hidden), `focus-visible` (the first Tab shows a visible focus indicator), `heading-order` (one h1, no skipped level). Read `skills/testing-accessibility`, `testing-browser-e2e` and `testing-visual-regression` and assign each check to the skill that really covers it. Do not contradict a threshold a skill already states; if one differs, say which applies and why.
3. Waiver format: a YAML example with `path`, `check`, `target`, `reason`, `approver`. A waiver without a nonempty reason is refused, and so is an unknown check id. A waiver covers one check on one target, never a whole gate.
4. Fix rounds: at most 3. End states `PASS` (no open FAIL), `OPEN` (FAILs listed after the cap; goes to the owner) and `DONE` (the owner stopped, with the open list kept). WARNs never block but are listed in every end state.
5. No second Stop hook: the gate runs as a pipeline gate or a `frontend-worker` step. One sentence on why: the impeccable hooks already run there.

## Acceptance
- [ ] The section holds the check table, waiver example, refusal rules, round cap and the three end states, and its heading still says "not implemented yet".
- [ ] Every skill named in the table exists under `skills/`.
- [ ] `pytest tests/test_docclaims.py tests/test_claude_code_setup.py` passes.

## Files
- docs/design-workflow.md

## Out of scope
Implementing any check, the manifest, hooks and skills.

## Decisions
- none expected; run the decision-citation gate and cite whatever it names.
