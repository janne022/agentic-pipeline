# Ticket 601-architecture-gate: Architecture contracts in the manifest and an architecture gate

issue: #601
branch: claude/601-architecture-gate

## Goal
A target repository can state its architecture in `.apipe/pipeline.yaml` and an `architecture` gate fails a PR that adds a dependency edge breaking it (#601, part 1: schema and gate; the native-tool config generator is part 2, a separate PR).

## Requirements
1. Manifest schema: an optional top-level `architecture:` section (find where the manifest schema and its validation live: `manifest.py`, and how `apipe doctor`/`init` report manifest errors):
   - `layers:` an ordered list of `{name, paths: [glob...]}`, top first; a module in a layer may depend only on its own layer and layers below it.
   - `forbidden:` a list of `{name, from: [glob...], to: [glob...], reason}`.
   - `independent:` a list of `{name, groups: [[glob...], ...], reason}`; no group may depend on another group of the same entry.
   Validation errors, each with the path into the section: unknown key, duplicate name, a layer listed twice, a glob that matches no tracked file (warning in `doctor`, error in the gate's `--strict`), empty lists. It is project-only and tighten-only per the configuration decision: a user-level or extension source cannot add or relax `architecture:` (check how other safety sections are restricted in `manifest.py`/extensions and follow the same rule; test it).
2. Gate `architecture` (a new gate in the gate registry next to `secrets`, `g0-laziness`, etc.; find how gates are registered and how they get the diff, `APIPE_DIFF_SOURCE`):
   - Reads the repository graph at the head (`apipe graph`, DEPENDS_ON edges between files; build it for the head if no fresh snapshot exists; find the API the graph exposes) and the base.
   - A breach is a DEPENDS_ON edge from a file to a file that the contracts forbid. On a PR it fails only for breaches present at head and absent at base (added edges); it prints existing breaches as a baseline count. `--all` prints and fails on every breach.
   - Each finding: `file:line` of the import, the target file, the contract name and its reason.
   - Languages: a changed file whose language the graph does not extract is listed as "not checked: <file> (<language>)" and never counts as clean; the gate passes when nothing checked breaks, and prints the not-checked list.
   - No `architecture:` section: the gate passes with "no architecture contracts".
3. This repository's own `.apipe/pipeline.yaml` `gates:` is NOT changed (owner decision); the generated CI is not changed.
4. Docs: `docs/architecture-contracts.md`: schema, how breaches are computed, the not-checked rule, an example for a Next.js app (TypeScript layers app/components/lib) and for a Python package, and how a planner turns a structural decision into a contract (and names it in a decision's `enforced_by` as `contract:<name>`; extend the `contract:` form in `src/agentic_pipeline/enforcers.py` to accept a manifest `architecture:` contract name as well as `[tool.apipe.architecture]`, with a test).
5. Vendored copy: if the gate runs from `.apipe/pipeline/` in CI, add it to the vendored set via `vendor_pipeline` (tests/test_init.py TestVendor must pass); otherwise state how it runs.

## Acceptance
- [ ] Fixture repository (tests) with Python and TypeScript files and contracts: the gate fails on an added forbidden edge (Python and TypeScript each), on an added upward layer edge and on an `independent` breach; passes on an unrelated change; reports the baseline count for a breach that exists at base; reports an unextracted language (e.g. a `.go` file) as not checked.
- [ ] Schema tests: unknown key, duplicate name, layer listed twice, glob matching nothing, and an extension trying to add/relax the section, each with its message.
- [ ] `enforced_by: contract:<name>` accepts a manifest contract (test).
- [ ] The tests run in WSL in under 60 s total (graph builds on small fixtures).

## Files
- src/agentic_pipeline/manifest.py (schema), a new gate module (find the gates package), the gate registry, enforcers.py, docs/architecture-contracts.md, tests, `.apipe/pipeline/` only via vendor_pipeline

## Out of scope
The native-tool generator (import-linter / dependency-cruiser), part 2 of #601. Adding the gate to this repo's manifest. Changing `[tool.apipe.architecture]` or tests/test_architecture.py.

## Decisions
- Run the decision-citation gate and cite whatever it names (each with a one-line reason).
