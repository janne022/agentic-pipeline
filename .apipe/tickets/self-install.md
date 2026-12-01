# Ticket self-install: Dogfood: tests and docs for the installed guard (#484)

issue: #484
branch: claude/self-install

## Goal
Finish #484: this repo now runs the installed guard (`python -m agentic_pipeline.guard_hook` via `$APIPE_HOME`, checkout mode). The owner already committed the guard-protected part on branch `claude/self-install` (commits fa1ce8e9b0, 24977e1fa3): `.claude/settings.json` has exactly one PreToolUse guard entry equal to `install_claude.hook_command("checkout")`, `.mcp.json` uses `install_claude.mcp_entry(..., "checkout")`, `.claude/hooks/pipeline_guard.py` is deleted, CLAUDE.md got the managed rules block, `.apipe/station.json` was added. Make the tests and docs match.

## Requirements
- Do NOT write `.claude/settings.json`, `.claude/settings.local.json`, `.mcp.json`, `.claude/hooks/**`, `.claude/agents/**` (guard-protected; the owner's commits are final). Do not touch the managed block in CLAUDE.md between `<!-- apipe:claude-rules begin` and `<!-- apipe:claude-rules end -->`.
- Tests that load or run `.claude/hooks/pipeline_guard.py` must instead exercise the packaged guard: `agentic_pipeline.guard_adapter` for the adapter functions (`pushed_source`, `is_push`, `push_directory`, `push_gate_failures`, `_push_base`, `PUSH_GATES`, `GATE_TIMEOUT_S`, `designer_scope_violation`) and `python -m agentic_pipeline.guard_hook` (subprocess, stdin JSON payload) for end-to-end hook runs. Keep every existing behavioural assertion (blocked pushes, G-B3 workspace escape, designer scope, push gates, timeout budget); only change what is loaded. Files: `tests/test_claude_code_setup.py`, `tests/test_guard_adapter.py`, `tests/test_guard_config_protection.py` (keep `.claude/hooks/pipeline_guard.py` as a protected *path string* where it is a pattern example; retarget only file reads/imports of it). `tests/test_guard_ge_heredoc.py` uses the path only as text: leave it.
- End-to-end subprocess runs of `guard_hook` from tests must not be fenced by the main-thread fence by accident: either pass `agent_id` in payloads that test non-fence rules, or set `claude.main_thread_writes`-independent fixtures as the existing guard_hook tests do (look at `tests/test_guard_hook*.py` / `tests/test_main_thread_fence*.py` for the established pattern and reuse it).
- New drift test (in `tests/test_claude_code_setup.py`): this repo's `.claude/settings.json` has exactly one PreToolUse entry whose command equals `install_claude.hook_command("checkout")` with matcher `install_claude.HOOK_MATCHER`, `agent == "planner"`, `permissions.allow` contains `mcp__apipe`; `.mcp.json` `mcpServers.apipe`/`apipe-dev` equal `install_claude.mcp_entry("apipe-mcp","checkout")` / `mcp_entry("apipe-dev-mcp","checkout")`; `.claude/hooks/pipeline_guard.py` does not exist.
- Docs: replace descriptions of `.claude/hooks/pipeline_guard.py` as this repo's active hook with the installed guard (checkout mode, `APIPE_HOME` = the main checkout, guard code = whatever the main checkout's `.venv` runs, so a guard change in a worktree is enforced only after merge + pull + `uv sync`; `PIPELINE_GUARD_DISABLE=1` bypass; unset `APIPE_HOME` blocks every call; restart sessions after pulling a settings change). Files: CLAUDE.md section "What is wired in" (the Guard hook bullet; also mention the main-thread fence: the main session may not Write/Edit inside the work tree, subagents may; MCP bullet: `uv run --project ${APIPE_HOME} ...`), `README.md`, `docs/install-claude.md`, `docs/std.md`, `docs/activity-ledger.md`, and the docstrings at `src/agentic_pipeline/guard_hook.py` lines ~37-44 (telemetry note that this repo's dev hook does not record refusals: now it does) and any dev-hook mention in `src/agentic_pipeline/guard_adapter.py`. Use Grep for `pipeline_guard` to find all; `finish-rename-protected.ps1` is a historical owner script, leave it. If a doc carries a `fingerprint:`/`covers:` front matter, re-stamp with `scripts/doc-stale.py --stamp <doc>` if that is the repo convention (check `docs/` usage).
- Do not change guard behaviour (no edits to rule logic in `guard_hook.py`, `guard_adapter.py`, `guard_plugin.py`, `plugins/pipeline-guard`) beyond docstrings.

## Acceptance
- [ ] `uv run pytest -q tests/test_claude_code_setup.py tests/test_guard_adapter.py tests/test_guard_config_protection.py tests/test_guard_ge_heredoc.py` passes (also via the `wsl_pytest` MCP tool, which is authoritative).
- [ ] `uv run pytest -q -k "guard or install or claude or hook"` passes under `wsl_pytest`.
- [ ] Grep for `pipeline_guard.py` outside `finish-rename-protected.ps1`, `tests/test_guard_ge_heredoc.py` and protected-path lists returns no claim that it is the active hook.
- [ ] The drift test fails if `.claude/settings.json` regains a second guard entry (show it by reasoning in the report, no protected-file edit).
- [ ] Diff gates pass: `run_gates` MCP tool (base main).

## Files
tests/test_claude_code_setup.py, tests/test_guard_adapter.py, tests/test_guard_config_protection.py, CLAUDE.md, README.md, docs/install-claude.md, docs/std.md, docs/activity-ledger.md, src/agentic_pipeline/guard_hook.py (docstring only), src/agentic_pipeline/guard_adapter.py (docstring only)

## Out of scope
- Fixing `apipe install claude` appending a second guard entry instead of replacing a foreign one, and `install doctor` not flagging it (separate issue).
- Pushing or opening the PR (the orchestrator does it).
