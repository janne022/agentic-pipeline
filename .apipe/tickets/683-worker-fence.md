# Ticket 683-worker-fence: Belt write worker may edit under the main-thread fence

issue: #683
branch: claude/683-worker-fence

## Goal
The write worker that `apipe run` starts can edit files in its worktree under the current station guard, while an ordinary interactive main session (the planner) stays fenced (#683).

Live run 3: `ClaudeAdapter.command` (`src/agentic_pipeline/claude_adapter.py:306-328`) launches `claude -p ... --append-system-prompt <role instructions>` with no `--agent`. Its hook payloads have no `agent_id`, so `guard_hook.is_main_thread` is true and `main_thread_fence` (rule W, `guard_hook.py:158-183`) refused every Edit. 25 workers changed nothing.

## Requirements
1. `ClaudeAdapter.command`: for a write role (`definition["access"] != "read-only"`) add `--agent <role name>` (the role the run was started for: `backend-worker` or `frontend-worker`; find where the role name is available in `definition` or the record and thread it through). Read-only roles get no `--agent`. Keep every existing flag and the `--` prompt last. Check `--agent` is a real `claude` CLI flag in the version docs used elsewhere in the adapter's docstring (it is: `claude --agent <name>`); a missing `.claude/agents/<role>.md` in the target must not crash the build of argv.
2. `guard_hook.main_thread_fence`: rule W (write tools) does not refuse a main-session call whose `agent_type` is in a new frozenset `WORKER_ROLES = {"backend-worker", "frontend-worker"}` (take the names from `role_names` if they are there). Rule S (spawn tools) is unchanged for every main session. `is_main_thread` keeps its meaning.
3. Update the `guard_hook` module docstring and the "The guard" / main-thread fence text in `docs/install-claude.md`: a session started as a worker role (`--agent backend-worker`, as the belt does) is a worker and may edit; the planner (the `agent` setting) is still fenced. State the accepted gap: an owner who starts `claude --agent backend-worker` by hand can edit, by choice.
4. Do not edit `.claude/agents/**`, `.claude/settings*.json`, `.mcp.json`, `.claude/hooks/**` (owner-only).

## Acceptance
- [ ] Test: `ClaudeAdapter.command` for the backend-worker definition contains `--agent backend-worker` before `--`; frontend-worker gets `--agent frontend-worker`; the qa-judge/read-only definition has no `--agent`.
- [ ] Test through `guard_hook.main_thread_fence` with real hook payload dicts in a temporary git work tree: `Edit` inside the tree with `agent_type: "backend-worker"` and no `agent_id` returns None; the same with `agent_type: "planner"` and with no `agent_type` returns `WRITE_REFUSAL`; an `Agent` spawn of `general-purpose` with `agent_type: "backend-worker"` is still refused.
- [ ] `uv run pytest tests/test_guard_hook*.py tests/test_claude_adapter*.py -q` (use the real file names) passes; guard and adapter test files touched pass in WSL via wsl_pytest.

## Files
- src/agentic_pipeline/claude_adapter.py
- src/agentic_pipeline/guard_hook.py
- docs/install-claude.md
- tests for both (existing test files for guard_hook and claude_adapter)

## Out of scope
The belt's retry loop on no-change failures (#684, done in parallel: do not edit `belt.py`, `failure_policy.py`, `failure_handoff.py`). Worktree holds after a restart.

## Decisions
- Run the decision-citation gate and cite what it names, each with a one-line reason.
