# Ticket 509-planner-tournament: Planner: prototype tournament step at planning forks

issue: #509
branch: claude/509-planner-tournament

## Goal
Second piece of #509. The planner role prompt gains a "Prototype tournament at a fork" step, and an explicit "prototype them first" option whenever it presents options to the owner. Defaults were approved by the owner on 2026-12-01.

## Requirements
- Edit the role source `src/agentic_pipeline/agent_roles_data/planner.md` only. Do NOT edit `.claude/agents/planner.md`: it is guard-protected and is re-rendered by `apipe install claude` after merge.
- Add a section `## Prototype tournament at a fork` after the existing planning bullets and before `## Code graph`. Keep it under about 35 lines, in the file's terse style. It must say:
  1. **When:**
     - the plan has two or more materially different options and you are not confident which fits this repository and context. Say in one line why;
     - or the owner answers a fork with "not sure" or asks to prototype.
     - Whenever you present options to the owner, list "prototype them first" as an explicit choice next to A/B/C.
  2. **Rubric first:** before dispatch, write the `## Prototypes` section of the ticket: the options (at most 3) and a frozen rubric drawn from this repository, not general taste. The rubric covers the acceptance items, real fixtures or inputs, invariants that must not weaken, known past failures, and cost (lines, new dependencies, runtime). Do not change the rubric after results arrive.
  3. **Prototypes:**
     - one `backend-worker` (or `frontend-worker`) per option, `model: haiku` for analysis or read-only prototypes and `sonnet` for code that must run;
     - each in its own worktree on `spike/<ticket>-<option>`, never merged;
     - each told only its own option;
     - budget per prototype: 15 minutes, 40 tool calls, 300 changed lines;
     - reports via `apipe ticket check-report --role prototype`.
  4. **Judge:** a `qa-judge` that is not you, ideally on a different model from the workers, scores every prototype against the rubric. Its report is checked with `--role prototype-judge`. You never score your own options.
  5. **Owner:**
     - show the judge's table, its pick, and where it differs from your prior pick;
     - the owner chooses or delegates ("take the judge's pick");
     - record the table and the choice under `## Decisions` in the PR body;
     - delete the spike branches;
     - log the run with `apipe tournament log` (prior, judge and owner picks).
  6. **Why:** a recommendation from priors reflects what is common in training data, not what fits here. A cheap prototype per option moves the odds of a correct pick before any implementation. If tournaments never change a decision, the step should be removed.
- Check how agent role files are rendered and tested (src/agentic_pipeline/agent_render.py, agent_roles.py, tests/test_agent_render.py, tests/test_agent_roles.py). Keep the file valid for that pipeline, including any size or line limits a test enforces.

## Acceptance
- A new test in tests/test_agent_render.py (or test_agent_roles.py, whichever renders role prompts) asserts the rendered planner prompt contains "Prototype tournament at a fork", "prototype them first", "spike/", "--role prototype" and "--role prototype-judge".
- Existing render and role tests pass. Run wsl_pytest tests/test_agent_render.py tests/test_agent_roles.py tests/test_claude_code_setup.py, plus any test that compares `.claude/agents/*` with the rendered sources (Grep tests/ for `agent_roles_data`). If such a drift test fails because `.claude/agents/planner.md` is now stale, do NOT edit the protected file: report it under UNVERIFIED, with the test name, so the owner can re-render.
- run_gates (secrets, g0-laziness, db-guard) passes.

## Files
- src/agentic_pipeline/agent_roles_data/planner.md
- tests/test_agent_render.py or tests/test_agent_roles.py

## Out of scope
- tickets.py report shapes (separate PR), `apipe tournament log` (separate PR), `.claude/agents/**` (guard-protected).

## Decisions
- deterministic-ci-waits (path scope only)
- user-extensions (path scope only; planner is a builtin role)
