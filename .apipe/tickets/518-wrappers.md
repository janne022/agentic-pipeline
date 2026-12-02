# Ticket 518-wrappers: Guard and ledger: see through timeout, env, xargs

issue: #518
branch: claude/518-wrappers

## Goal
Issue #518: the guard's poll rule and search nudge, and the ledger's `misuse` categories, recognise the same commands when they run through a wrapper (`timeout`, `env`, `xargs`, `nohup`, `time`, `command`).

## Requirements
1. One pure, stdlib-only helper, used by both classifiers, takes a segment's tokens and returns the tokens from the real command word on. Put it where both `guard_plugin.py` and `activity_ledger.py` can import it. First check how the guard is packaged and loaded (tests/test_guard_packaging.py, `guard_hook.missing_parts`, the shim in plugins/pipeline-guard): a missing module must never make the guard fail to start in a supported install. If sharing a module is unsafe, say so and keep two copies pinned equal by a test.
2. Skip each wrapper's own options and operands, repeatedly for nested wrappers (bounded):
   - `timeout`: `-k/--kill-after` and `-s/--signal` take a value; other flags do not; then one DURATION operand.
   - `env`: `-u/--unset` and `-C/--chdir` take a value; skip `NAME=value`. `-S/--split-string` -> unresolved.
   - `xargs`: `-I -n -P -L -d -a -s -E` and their long forms take a value (attached or separate).
   - `nohup`, `time`: skip flags. `command`: `-v`/`-V` look a command up and run nothing -> unresolved.
   Also accept `--opt=value` and `--`. Unresolved or no command left means no category, no nudge, no block.
3. Use it only in `_segment_command` (guard) and `misuse_categories` (ledger). `_COMMAND_WRAPPERS`, `_command_index`, `_command_segments` and every other rule stay unchanged.
4. The guard's block must not gain false positives: `sleep` as an argument of the wrapped command stays allowed.
5. Update the guard rule text in docs/install-claude.md and docs/activity-ledger.md to name the wrappers and the accepted gaps (`bash -c`, `$(...)`, scripts).

## Acceptance
- [ ] Refused with `G-P`: `timeout 5 sleep 1`, `timeout -k 5 10 sleep 1`, `timeout --signal=KILL 5 sleep 1`, `env -u X A=1 sleep 1`, `nohup timeout 5 sleep 1` (tests).
- [ ] Allowed: `timeout 5 pytest -k sleep`, `command -v sleep`, `xargs -I sleep echo sleep`, `env A=sleep make`, `timeout 5`, `env` (tests).
- [ ] `xargs -n 1 grep foo`, `env A=1 grep foo`, `timeout 5 grep foo` are nudged by the guard and are `shell-search` in the ledger (tests).
- [ ] The ledger records `poll` for `while sleep 5; do date; done` and `until sleep 5; do date; done` (tests).
- [ ] One shared case table runs against both classifiers; intended differences (such as `tail`, which only the ledger counts) are listed explicitly in the test.
- [ ] `wsl_pytest` passes on every `tests/test_guard_*.py`, tests/test_pipeline_guard.py, tests/test_activity_ledger.py, tests/test_features_doc.py, tests/test_docclaims.py, tests/test_wheel_install.py.

## Files
- src/agentic_pipeline/guard_plugin.py (`_segment_command` only), src/agentic_pipeline/activity_ledger.py (`misuse_categories` only), one small helper module if safe
- tests/test_command_wrappers.py (new)
- docs/install-claude.md, docs/activity-ledger.md

## Out of scope
- Changing how other guard rules treat wrappers, or the guard's parser.
- `bash -c`, command substitution, scripts, aliases.

## Decisions
- `user-extensions`: the guard is spine; this extends one rule and weakens none.
- `deterministic-ci-waits`: untouched; cited for scope.
