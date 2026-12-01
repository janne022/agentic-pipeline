# Ticket 509-ticket-shapes: Tickets: Prototypes section and prototype/judge report shapes

issue: #509
branch: claude/509-ticket-shapes

## Goal
First piece of #509 (prototype tournament at planning forks). Tickets gain an optional `## Prototypes` section that holds the frozen rubric and the options. `apipe ticket check-report` validates two new report shapes: a prototype worker's report and the prototype judge's report.

## Requirements
All in `src/agentic_pipeline/tickets.py` (plus docs and tests):
1. `OPTIONAL_SECTIONS` and `_CANONICAL` gain `"Prototypes"`, placed after `"Acceptance"` and before `"Files"` in canonical order. No other change to section rules.
2. `ROLES` gains `"prototype": "prototype"` and `"prototype-judge": "judge"`. Add both shapes to `_SHAPES`, `_KEYS` and `MAX_REPORT_BYTES` (prototype 2500, judge 4000).
   - **prototype** keys, in order:
     - `OPTION` (scalar, non-empty);
     - `BRANCH` (scalar, must start with `spike/`);
     - `STATUS` (done | blocked | failed);
     - `COMMANDS` (bullets `<command> -> <result>`);
     - `RESULTS` (bullets `<criterion>: <evidence>`, one per rubric criterion; `<criterion>: missing` is allowed);
     - `BUDGET` (bullets, which must include lines starting `time:`, `tool calls:` and `lines changed:`);
     - `UNVERIFIED` (bullets or `- none`).
     When STATUS is done, COMMANDS needs at least one real bullet (not `none`).
   - **judge** keys, in order:
     - `PICK` (scalar: an option name, or `NONE`);
     - `TABLE` (bullets `<option> | <criterion> | <evidence or missing>`, exactly 3 ` | `-separated non-empty fields each);
     - `REASONS` (bullets);
     - `UNVERIFIED` (bullets or `- none`).
     If PICK is not `NONE`, it must appear as the option field of at least one TABLE row.
   - Make the scalar checks for the new scalars live in `_check_scalar`, the way the existing ones do. Keep every existing shape's behaviour byte-identical; existing tests must pass unchanged.
3. `render_brief` works for the new roles: the brief shows the matching report shape.
4. docs/tickets.md documents the `## Prototypes` section (suggested content: the options, the frozen rubric, budgets) and both new report shapes, in the style of the existing shape docs. Mention that this is the #509 tournament and that the judge must not be the planner.

## Acceptance
- tests/test_tickets.py, new tests:
  - a ticket draft with `## Prototypes` is accepted and written in canonical order;
  - valid prototype and judge reports pass `check_report`;
  - each of these fails with a specific message: BRANCH not starting with `spike/`; BUDGET missing `tool calls:`; STATUS done with no COMMANDS; a TABLE row with 2 fields; a PICK that is not in the TABLE;
  - `render_brief(..., role="prototype")` contains `BRANCH: spike/`.
- All existing tests in tests/test_tickets.py pass unchanged. Run wsl_pytest tests/test_tickets.py, plus any CLI test for `apipe ticket` (Grep tests/ for `"ticket"`), and report counts.
- run_gates (secrets, g0-laziness, db-guard) passes.

## Files
- src/agentic_pipeline/tickets.py
- docs/tickets.md
- tests/test_tickets.py

## Out of scope
- The planner prompt (separate PR), the tournament log and report (separate PR), the #473 single-claim `spike` role.

## Decisions
- deterministic-ci-waits (path scope only)
- user-extensions (path scope only)
