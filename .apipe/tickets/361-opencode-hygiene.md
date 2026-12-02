# Ticket 361-opencode-hygiene: agent init/doctor hygiene for OpenCode

issue: #361
branch: claude/361-opencode-hygiene

## Goal
`apipe agent init/doctor --harness opencode` reorders the user's config, writes it non-atomically, reports the user's own agents as faults, and gives read-only roles unrestricted bash.

## Requirements
1. `init` for opencode keeps the user's key order: no `sort_keys`, existing keys stay in place, new ones are appended. An up-to-date file stays byte-identical.
2. `init` writes `opencode.json` atomically: temp file in the same directory, then `os.replace`. On failure the old file is intact and the temp file is removed. A target that is a symlink keeps being a symlink (write to its resolved path).
3. `doctor` takes `--allow-agent NAME` (repeatable, all harnesses that report `unknown`) and does not report those names as unknown. `validate()` gets a keyword `allow: Collection[str] = ()`; existing callers are unaffected. Allowing a built-in role name hides nothing: missing or misconfigured is still reported.
4. Read-only roles (manifest `access == "read-only"`) with Bash get an OpenCode bash pattern table instead of `"allow"`: `{"*": "deny", <read-only command patterns>: "allow"}`. OpenCode's documented rule is that the last matching pattern wins, so `"*"` comes first; confirm how this repo already writes such tables in `opencode_adapter.py` and follow it. Read the read-only role bodies in `agent_roles_data/` first and allow what they tell the role to run (git read commands, `gh pr view/diff/checks`, pytest, the gate runner); these roles must keep doing their job. No pattern may allow `git push`, `git commit`, `gh pr merge`, `rm` or writers such as `tee`. Roles with write access keep `"allow"`.
5. A comment states the limit: patterns are a guard rail, not a sandbox.
6. Doctor reports an old `bash: allow` on a read-only role as misconfigured (this follows from comparing with the new rendering). Document both changes where `agent doctor` is documented.

## Acceptance
- [ ] `pytest tests/test_agent_render.py tests/test_agent_roles.py tests/test_role_overlay.py` passes, with new tests: key order preserved; an `os.replace` that raises leaves the old bytes and no temp file; an allowlisted agent is not reported while another unknown one is; every read-only role with Bash has `"*": "deny"` first and none of the forbidden commands match an allow pattern (checked with a last-match-wins matcher in the test); write roles keep `allow`.

## Files
- src/agentic_pipeline/agent_render.py, tests/test_agent_render.py, docs/install-claude.md (or where `agent doctor` is documented)

## Out of scope
`agent_roles_data/**`, `.claude/agents/**` (another PR owns them); the Claude and Codex renderings.

## Decisions
- `user-extensions`: role defaults are built in; overlays still apply. `deterministic-ci-waits`: path scope only.
