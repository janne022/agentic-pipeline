# Ticket 600-lint-types: Lint and type-check this repository

issue: #600
branch: claude/600-lint-types

## Goal
This repository is linted and type-checked inside the required `unit` job, with a small deliberate rule set and a baseline that may only shrink (#600, milestone v0.5.0).

## Requirements
1. `[tool.ruff]` with a small, deliberate rule set: at least `F` (pyflakes), `B` (bugbear), `PLW1514` (open without encoding) or an equivalent check for `encoding=` on `open`/`subprocess.run(text=True)` (#558 is the Windows cost of missing it), `S602`/`S604` (`shell=True`), `BLE` (blind except) where it fits. Each enabled rule family gets a one-line reason in a comment. Vendored directories (`vendored:` in `.apipe/pipeline.yaml`) are excluded.
2. `[tool.mypy]` (or pyright) on the modules where a type error is a security or data defect: the guard (`guard_plugin.py`, `guard_adapter.py`, `guard_hook.py`) and `_controller_git.py` at least, `strict` for those; the rest not checked yet. State the plan for widening it.
3. Both run in the required `unit` job as tests (`tests/test_lint.py`, `tests/test_types.py`) that call the tools from the locked dev dependencies, so no manifest `gates:` change is needed. Existing findings are fixed, or baselined in a committed file with a count that may only go down (a ratchet), never ignored wholesale.
4. Ruff and the type checker are added to the dev dependency group, pinned in `uv.lock`; the supply-chain gate passes.
5. `docs/rule-enforcers.md` names them where they enforce a rule of `AGENTS.md`.

## Acceptance
- [ ] `uv run pytest -q tests/test_lint.py tests/test_types.py` passes on the head; a deliberate finding in a temporary file fails it.
- [ ] The baseline (if any) is committed and the test fails when it grows.
- [ ] Full `unit` stays green and its time grows by less than 30 s (state the measurement).

## Files
- pyproject.toml, uv.lock, tests/test_lint.py, tests/test_types.py, a baseline file if needed, docs/rule-enforcers.md, the modules with findings

## Out of scope
Import and layer contracts (#599, merged as tests/test_architecture.py and `[tool.apipe.architecture]`), manifest `gates:` changes, vendored directories.

## Decisions
- Run the decision-citation gate and cite whatever it names.
