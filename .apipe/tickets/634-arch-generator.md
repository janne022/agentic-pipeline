# Ticket 634-arch-generator: Architecture: export contracts to import-linter and dependency-cruiser

issue: #634
branch: claude/634-arch-generator

## Goal
A target repository that already uses a native architecture tool can generate its config from the manifest's `architecture:` section, and the gate stops falling back silently on unparsable Python files (#634 items 1-2).

## Requirements
1. `apipe architecture export --tool import-linter|dependency-cruiser [--output PATH]` (or a subcommand of `apipe init`; choose the CLI surface that fits the existing commands, state why): emits the contracts from `.apipe/pipeline.yaml` `architecture:` (schema in `manifest.py` ArchitectureSpec; gate in `archgate.py`; docs `docs/architecture-contracts.md`).
   - import-linter (Python): `layers` -> a `layers` contract, `forbidden` -> `forbidden` contracts, `independent` -> `independence` contracts, in the `[tool.importlinter]` TOML form (or `.importlinter` INI; choose one, state it). Globs must be translated to module names: support globs that map to a package/module (`src/pkg/sub/**` -> `pkg.sub`); a glob that cannot be expressed as a module is an error naming the contract and glob (no silent drop).
   - dependency-cruiser (TypeScript): `forbidden` rules in a `.dependency-cruiser.cjs`/JSON form with `from.path`/`to.path` regexes translated from the globs (anchored, escaped), layers as forbidden rules from each lower layer to every higher one, independent groups as pairwise forbidden rules; each rule's `comment` carries the contract reason.
   - Output is deterministic (sorted, stable) and says it is generated from `.apipe/pipeline.yaml` (a header comment).
2. Golden-file tests for a fixture manifest with all three contract kinds, for both tools; error tests for an untranslatable glob. If `lint-imports` (import-linter) is installable from the locked dev environment without network in CI, also run it against a tiny fixture package and assert it parses the generated config and fails on a planted breach; otherwise state why not and keep the golden file (do NOT add a new dependency without stating its supply-chain impact; a new dev dependency must be pinned in uv.lock and pass the supply-chain gate).
3. `archgate.py`: a Python file that does not parse at head is listed as `not checked: <file> (unparsable)` (and still uses extractor edges, if any); a test.
4. Docs: `docs/architecture-contracts.md` gets a section on export: supported tools, the glob translation rules, and that the manifest stays the source of truth.

## Acceptance
- [ ] Golden-file tests for import-linter and dependency-cruiser output; untranslatable glob error test; unparsable-file test.
- [ ] tests/test_archgate.py, tests/test_manifest_architecture.py, the new tests, tests/test_cli.py, tests/test_lint.py, tests/test_types.py, tests/test_init.py pass in WSL.
- [ ] README/features registry tests pass if the CLI surface is registered there (tests/test_features_doc.py, tests/test_docclaims.py).

## Files
- src/agentic_pipeline/archgate.py (or a new `archexport.py`), cli.py, docs/architecture-contracts.md, tests; `.apipe/pipeline/` only via vendor_pipeline if a vendored module changes

## Out of scope
Auto-required check decision (#634 item 3, owner), TypeScript extractor changes (#634 item 4), this repository's own manifest.

## Decisions
- Run the decision-citation gate and cite whatever it names (each with a one-line reason).
