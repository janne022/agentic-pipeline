# Ticket 335-dev-mcp-distro: apipe-dev: WSL distro and user from the environment

issue: #335
branch: claude/335-dev-mcp-distro

## Goal
`apipe-dev` MCP (src/agentic_pipeline/dev_mcp.py) no longer hard-codes the WSL distro `hermes-runner` and user `dev` (#335 item): other machines can point it at their own distro.

## Requirements
1. `WSL_DISTRO` and `WSL_USER` default to today's values but are read from `APIPE_DEV_WSL_DISTRO` and `APIPE_DEV_WSL_USER` when set (non-empty, validated as `[A-Za-z0-9._-]+`; an invalid value is a clear ToolError when a WSL tool runs, not a crash at import).
2. Read them consistently (at call time or server start); existing tests that monkeypatch the constants keep working or are updated.
3. Document both variables where apipe-dev is documented in docs/.
4. Tests: default values unchanged; env override used in the built `wsl` argv; invalid value refused with a clear error.

## Acceptance
- [ ] Tests for default, override and invalid value pass: `wsl_pytest tests -k dev_mcp`.
- [ ] Docs list both variables.

## Files
- src/agentic_pipeline/dev_mcp.py
- tests for dev_mcp
- the apipe-dev doc in docs/

## Out of scope
Other #335 items.

## Decisions
- Run the decision-citation gate and cite what it names.
