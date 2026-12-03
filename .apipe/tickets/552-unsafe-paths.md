# Ticket 552-unsafe-paths: No .NET gate for unsafe project paths

issue: #552
branch: claude/552-unsafe-paths

## Goal
`apipe init` never proposes a .NET gate command that a shell would expand or that is not valid YAML, and `TestVendor` has a known state on native Windows (#552).

## Requirements
1. In `src/agentic_pipeline/init.py`, a project or solution path that double quotes do not make safe in both bash and cmd gives no `dotnet` gate: `$`, a backtick, `"`, `%`, `!`, a backslash inside a name, control characters, and text that cannot be encoded as UTF-8 (surrogates). A leading `-` must not become an option (prefix `./` or refuse). Decide from an explicit rule in one place, beside `_dotnet_arg`.
2. If only the chosen path is unsafe but another candidate of equal standing is safe, do not silently choose another one: propose nothing for that gate and say why. `build` and `unit` are decided separately only where they use different paths.
3. `apipe init` prints the reason, with the path shown in an escaped form that cannot put control characters on the terminal. The proposed manifest gets a comment with the same reason; the comment cannot break the YAML. `apipe init --json` stays valid JSON, has no such gate in `gates`, and prints without an encoding error. If it needs a new field for the reason, document it and keep `SCHEMA_VERSION` rules.
4. Paths with spaces, parentheses, `&`, `'` or non-ASCII letters, and all plain paths, give the same commands as today, byte for byte.
5. Find the cause of the native Windows failures of `TestVendor` in `tests/test_init.py`. If the cause is in the code, fix it. If it is only in the test or the host, fix the test, or skip it on Windows with the cause stated. Do not weaken what the test checks on Linux.

## Acceptance
- [ ] Tests, failing first: one per unsafe character class gives no gate and a printed reason, in `apipe init`, the proposed manifest (parsed with `yaml.safe_load`) and `init --json`. Path forms that the file system refuses are tested through the helper.
- [ ] A Linux test with a directory name that is not valid UTF-8: exit code, valid YAML, valid JSON.
- [ ] A test that runs a safe quoted command's argument through bash and gets the exact path back.
- [ ] `tests/test_init.py` passes or skips with a stated cause natively on Windows; the report gives the numbers and the cause.
- [ ] `pytest tests/test_init.py tests/test_init_facts.py tests/test_cli.py tests/test_conventions.py tests/test_doc_stale.py` passes in WSL.

## Files
- src/agentic_pipeline/init.py, init_facts.py if needed, tests/test_init.py, tests/test_init_facts.py, docs/install-claude.md if the output changes

## Out of scope
Other stacks' commands, the choice between several test projects, and skip rules. The PR says "Closes #552".

## Decisions
- Run the decision-citation gate and cite whatever it names.
