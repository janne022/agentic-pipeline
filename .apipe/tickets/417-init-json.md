# Ticket 417-init-json: apipe init --json: detected facts and open settings

issue: #417
branch: claude/417-init-json

## Goal
First part of #417: `apipe init --json` prints what can be detected about the repo and which settings are still open, so a later skill can ask the owner only those. Detection stays in code. The skill itself is a later PR.

## Requirements
1. `apipe init --json` writes one JSON object to stdout and nothing else there, writes no file anywhere, and exits 0. Refuse it together with `init` options that only affect writing (usage error, exit 2). Plain `apipe init` is unchanged.
2. Put it in a new module `src/agentic_pipeline/init_facts.py`. Reuse existing detection: `init.detect_markers`, the `conventions` report's artifact detection, `probe` and the graph language mapping where they fit. Do not write a second detector for something already detected.
3. Shape (document it in the docs page that describes `apipe init`):
   - `schema_version`: 1
   - `facts`: `stacks`, `services` (directory plus stack, for each directory holding a package.json, pyproject.toml or .csproj), `package_managers`, `packages` (`ui`, `styling`, `test`, `bdd`, `e2e`; each entry has the package name and the repo-relative file that declares it), `graph_languages`
   - `gates`: the output of `detect_markers`
   - `settings`: for every key of `Conventions.to_dict()`, `{"value", "source"}` with source `declared`, `detected` or `default`. Take the keys from the schema, not from a copied list.
   - `undecided`: the keys whose source is `default`, each with `default` and `allowed` from the schema module (add a small public accessor there if needed).
4. A declared value always wins over a detected one. `detected` only with evidence in a file; when evidence conflicts (two UI libraries, for example), the key is undecided and the facts list both. Derive `repo_kind` only from clear evidence: UI framework and server framework -> `fullstack`, UI framework only -> `frontend`, server framework only -> `backend`; otherwise undecided. A declared `auto` counts as undeclared here.
5. Deterministic: sorted lists and keys, repo-relative POSIX paths, no timestamps, no absolute paths. The walk skips `.git`, `.worktrees`, `node_modules`, virtualenvs, build output and `vendored:` directories, and does not follow symlinked directories.
6. Broken input never crashes: an unreadable or invalid package.json, pyproject.toml or manifest is listed in `facts.unreadable` (path and reason) and the rest is still reported.
7. `conventions_schema.py` is vendored into target repos: keep it free of package imports, and run the tests that check the vendored copies.

## Acceptance
- [ ] A test per fixture repo kind: Python backend, TypeScript frontend, fullstack (two services), .NET. Each checks facts, settings and undecided.
- [ ] Tests: declared beats detected; conflicting evidence is undecided; broken package.json and broken manifest; no file is written (tree compared before and after); two runs give identical bytes; every schema key appears in `settings`.
- [ ] Running plain `apipe init` twice on the same fixture gives byte-identical files (test).
- [ ] The existing init, conventions and vendoring tests pass (name them in the PR).

## Files
- src/agentic_pipeline/init_facts.py (new), cli.py, conventions_schema.py (accessor only), docs, tests/test_init_facts.py

## Out of scope
The `pipeline-init` skill, asking questions, writing settings, package research, service AGENTS.md files. The PR says "Part of #417", not "Closes".

## Decisions
- Run the decision-citation gate and cite whatever it names.
