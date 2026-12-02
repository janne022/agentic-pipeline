# Ticket 517-role-guidance: Role files: ordered workflow, shared tool guidance once, size budgets

issue: #517
branch: claude/517-role-guidance

## Goal
Issue #517, second part: each role file holds its own workflow in order with the tool for each step, the shared tool guidance is loaded once per agent instead of twice, and role files have size budgets.

## Requirements
1. The home of "Efficient tool use" is the role files in `src/agentic_pipeline/agent_roles_data/`. Roles are installed into repos whose root file does not have the section, so they must carry it themselves. Remove the section from root `AGENTS.md`, leave a one-line pointer, and lower the root budget to at most 500 bytes above the new size.
2. In `backend-worker.md`, `frontend-worker.md` and `qa-judge.md`, replace the section with a shorter one that keeps every instruction (Grep/Read over shell search, Edit over heredocs, never poll, each apipe-dev tool and what it returns) and drops the measurements. Keep the section identical in those three files, pinned by a test. Give `planner.md` the parts that apply to its tools.
3. Give `backend-worker.md`, `frontend-worker.md`, `qa-judge.md` and `planner.md` a numbered workflow, in order, that names the tool for each step (locate with the graph tools or Grep, read, edit, test with `wsl_pytest`, gates with `run_gates`, push, report). Build it from rules already in the file. A step may name only tools the role has in `manifest.json`, and must say what to do where the apipe-dev tools are absent (they are dev-only).
4. No rule, fail-closed instruction or output format is dropped or weakened. The qa-judge verdict and `json findings` formats stay byte-identical.
5. `manifest.json` (tools, model, access, delegates) is unchanged.
6. A test enforces a byte budget per role body (LF-normalised), each at most 500 bytes above its final size. No role body grows by more than 300 bytes over main.
7. Do NOT write `.claude/agents/**`: it is guard-protected and the owner regenerates it. Tests that compare it with the sources fail until then; list them in the report, and make sure they fail only for that reason.

## Acceptance
- [ ] A test fails when the "Efficient tool use" section appears in root `AGENTS.md` and a role body at once, or differs between the three role files.
- [ ] A test fails when a role body exceeds its budget.
- [ ] A test checks that every apipe-dev and graph tool named in a role's body is in that role's manifest tools.
- [ ] `git diff origin/main...HEAD -- src/agentic_pipeline/agent_roles_data/manifest.json` is empty.
- [ ] `.apipe/scratch/517-role-moves.md` (not committed) maps every removed or moved instruction to its new place, per role; the PR body carries it.
- [ ] With the roles rendered into a temporary directory, `agent_roles.drift` is empty (test or existing test).
- [ ] After the owner regenerates `.claude/agents`, tests/test_agent_roles.py, tests/test_role_overlay.py, tests/test_structured_qa_findings.py and tests/test_claude_code_setup.py pass.

## Files
- src/agentic_pipeline/agent_roles_data/{backend-worker,frontend-worker,qa-judge,planner}.md
- AGENTS.md, tests/test_agents_md_budget.py
- tests/test_role_guidance.py (new)

## Out of scope
- `.claude/**`, `manifest.json`, `RULES_BODY`, guard code, the other roles.

## Decisions
- `user-extensions`: role bodies are builtin defaults; reviewer independence and read-only roles are unchanged.
- `deterministic-ci-waits`: untouched; cited for scope.
