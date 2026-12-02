# Ticket 417-marker-skips: init: gate detection ignores vendored and dependency directories

issue: #417
branch: claude/417-marker-skips

## Goal
`init.detect_markers` finds `*.csproj` with an unfiltered `rglob`. So `apipe init` can propose a `dotnet` gate because of a project under `node_modules` or a `vendored:` directory, and `init --json` can report `gates` that disagree with its `facts`. Give both the same skip rules.

## Requirements
1. The `.csproj` search behind `detect_markers` (`_dotnet_commands` and what it calls in `src/agentic_pipeline/init.py`) ignores the directories that `init_facts` ignores: dependency and build directories, `.git`, `.worktrees`, the manifest's `vendored:` directories, and symlinked directories.
2. One definition of the skip rules. `init_facts` imports from `init` today; put the shared helper where both can use it without an import cycle, and do not copy the list.
3. An unreadable or missing manifest gives no `vendored:` skips and no crash.
4. Repos whose `.csproj` files are all outside skipped directories get the same proposal as today, byte for byte.
5. If other recursive searches in `init.py` have the same problem, fix them the same way and name them in the PR; leave `conventions` output alone.
6. Update the sentence in `docs/install-claude.md` about ignored evidence so that it covers `gates`.

## Acceptance
- [ ] Tests, failing first: a csproj only under `node_modules`, only under a `vendored:` directory, only under `.worktrees`, and only behind a symlinked directory gives no dotnet gate, in `init --json` and in the proposed manifest.
- [ ] Test: with one real and one vendored project, the gate comes from the real one, test-project detection included.
- [ ] `pytest tests/test_init.py tests/test_init_facts.py tests/test_conventions.py tests/test_cli.py tests/test_vendored_trees.py tests/test_doc_stale.py` passes.

## Files
- src/agentic_pipeline/init.py, init_facts.py, docs/install-claude.md, tests/test_init.py, tests/test_init_facts.py

## Out of scope
The `pipeline-init` skill; new gate types. The PR says "Part of #417".

## Decisions
- Run the decision-citation gate and cite whatever it names.
