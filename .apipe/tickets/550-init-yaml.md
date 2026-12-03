# Ticket 550-init-yaml: init: valid YAML and forward slashes in proposed .NET gates

issue: #550
branch: claude/550-init-yaml

## Goal
On Windows, `apipe init` proposes a manifest that is not valid YAML for a .NET repo: `_dotnet_commands` uses native paths and `propose_manifest_yaml` writes them unescaped in double quotes. Fix both.

## Requirements
1. `_dotnet_commands` (`src/agentic_pipeline/init.py`) builds commands with `/` on every platform. `apipe init --json` `gates` and the printed summary agree with the manifest.
2. A project path with characters that a shell splits on (spaces, quotes) is quoted in the command in a way that works in both bash and cmd, as far as one string can. A path that needs no quoting gives the same command as today.
3. `propose_manifest_yaml` writes each `cmd` so that parsing the proposal gives back exactly the detected command: escape for a double-quoted YAML scalar. `init.py` may import `yaml` only if it already can; check how the manifest module does it. Do the same for the `gate_source` values written there if they can hold such characters.
4. Linux proposals for existing fixtures stay byte-identical.
5. `dotnet test` target: with `src/App/App.csproj` and `tests/App.Tests/App.Tests.csproj` and no solution, the proposal is `dotnet test src/App/App.csproj`, which runs no tests. If there is no root solution and exactly one test project is detected, propose that one for `unit`. With several test projects keep today's choice, and state the reason in a comment. `build` is unchanged.

## Acceptance
- [ ] Round-trip test: for paths with a space, a double quote (where the file system allows it), a backslash in the command text, and non-ASCII letters, `yaml.safe_load(proposal)["gates"][name]["cmd"]` equals `detect_markers()[name]`.
- [ ] A test that runs on Linux and covers the Windows path form (for example by passing a `PureWindowsPath` to the helper that formats the command).
- [ ] Tests for requirement 5: one, several and no test projects, and a root solution.
- [ ] `pytest tests/test_init.py tests/test_init_facts.py tests/test_cli.py tests/test_conventions.py tests/test_doc_stale.py` passes in WSL, and tests/test_init.py and tests/test_init_facts.py pass natively on Windows.

## Files
- src/agentic_pipeline/init.py, tests/test_init.py, docs/install-claude.md only if it describes the test target

## Out of scope
Other gate types' commands, beyond the YAML escaping.

## Decisions
- Run the decision-citation gate and cite whatever it names.
