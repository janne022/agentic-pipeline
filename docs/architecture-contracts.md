---
doc_id: architecture-contracts
kind: feature
title: "Architecture contracts"
status: current
covers:
  - src/agentic_pipeline/archgate.py
  - src/agentic_pipeline/archexport.py
file_hashes:
  - accaeea852aa src/agentic_pipeline/archexport.py
  - 503c94745549 src/agentic_pipeline/archgate.py
fingerprint: sha256:dfb0d4270658c2547680cb8f1e184cfae3622a462281002846d287f54002012e
---

# Architecture contracts

A repository states its structure in the `architecture:` section of
`.apipe/pipeline.yaml`. The `architecture` gate fails a change that **adds** a
dependency edge between two files that the contracts forbid (#601, part 1; the
generator of import-linter and dependency-cruiser config is part 2).

The section is project-only and tighten-only: it is read from the committed
manifest and from nothing else. A user-level file, an environment variable or an
extension cannot add a contract or relax one (an `extension.yaml` that carries
`architecture:` is refused as an unknown key, and `architecture` is a built-in
gate name that a custom gate cannot take).

This repository's own `gates:` does not use it; its layers are checked by
`tests/test_architecture.py` from `[tool.apipe.architecture]` of `pyproject.toml`.

## Schema

```yaml
architecture:
  layers:                       # top first
    - {name: app,        paths: ["app/**"]}
    - {name: components, paths: ["components/**"]}
    - {name: lib,        paths: ["lib/**"]}
  forbidden:
    - name: no-db-in-components
      from: ["components/**"]
      to:   ["lib/db.ts"]
      reason: components reach data through lib/queries
  independent:
    - name: features-apart
      groups: [["src/billing/**"], ["src/search/**"]]
      reason: a feature must not know another feature
```

At least one of `layers`, `forbidden`, `independent`. Every name is unique across
the three lists and may use letters, digits, `.`, `_` and `-`. A glob is a
repo-relative POSIX path: `*` stays inside a directory, `**` crosses directories,
`?` is one character, and a glob that names a directory covers every file below it.

- `layers`: an ordered list, top first. A file of a layer may depend on its own
  layer and on the layers below it, never on one above. A file that matches no
  layer is not constrained; a file that matches several belongs to the first.
  A glob may appear in one layer only.
- `forbidden`: no file matching `from` depends on a file matching `to`.
- `independent`: `groups` is a list of at least two glob lists; no group depends
  on another group of the same entry.
- `reason` is required for `forbidden` and `independent`.

Errors name their path into the section, for example
`architecture.layers[2].name: layer 'ui' is listed twice (also architecture.layers[0])`.
The kinds: unknown key, missing key, duplicate name, a layer listed twice, a glob in
two layers, an empty list, a glob with `..` or an absolute path.

A glob that matches no tracked file is a **warning** in `apipe install doctor`
and an **error** when the gate runs with `APIPE_ARCHITECTURE_STRICT=1`
(`--strict` of the module command below). A contract that matches nothing guards
nothing, usually because a directory was renamed.

## How breaches are computed

1. Every `.py` file, and every `.ts`/`.tsx` file when tree-sitter is installed
   (it is a dependency of the package), is read with the repository graph's own
   per-file extractor. Each `DEPENDS_ON` edge it records is an import statement
   with its line.
2. The extractor records the imported module text. The gate resolves it to a
   repository file: dotted and relative Python imports (a top-level package, or one
   under `src/`), and relative TypeScript imports plus `paths` and `baseUrl` of the
   root `tsconfig.json`/`jsconfig.json`, with the `.ts`, `.tsx`, `.js`, `.jsx` and
   `index` forms. An import that resolves to no repository file is external and is
   ignored.
3. A **breach** is a file-to-file edge that a contract forbids.
4. On a change the gate reads the tree at the merge base of the diff base and
   `HEAD` the same way (`git archive` into a temporary directory) and fails only
   for breaches present at head and absent at base, matched by importing file,
   imported file and contract. Breaches present at both are printed as
   `baseline: N existing breach(es)`, each with its place, and do not fail. Contracts
   are always the head's: a contract added in the change reports the breaches it
   finds as baseline, not as added.
5. `APIPE_ARCHITECTURE_ALL=1` (`--all`) fails on every breach.

Each finding reads
`GATE:architecture:<file>:<line>: imports <target file>; contract '<name>': <reason>`.
For a layer breach the contract is the lower layer's name and the reason names both
layers.

The graph is read in memory with the extractor, not through a stored snapshot, so
it is always the tree on disk at head and the archived tree at base; no
`apipe graph build` is needed.

### What the graph does not see

Python files are read with `ast` by the gate itself, so these are edges: `import a.b.c`,
`import a.b as c`, `from pkg import mod` (an edge to `pkg/mod.py` or
`pkg/mod/__init__.py` when it exists, else to `pkg`) and relative forms. An import that
no static reading resolves, `__import__(...)` or `importlib.import_module(...)`, is
printed as `not checked: <file>:<line> (dynamic import)`.

TypeScript edges come from the extractor: `import ... from '...'`, `export ... from
'...'`, `export * from '...'`, `require('...')` and `import('...')` with a string literal
resolve alike (relative, `tsconfig` `paths`/`baseUrl`). A `require(x)` or `import(x)`
with a non-literal argument is printed as `not checked: <file>:<line> (require |
dynamic import)` and is not an edge.

A changed Python file that does not parse at head is printed as
`not checked: <file> (unparsable)`, and no imports are guessed for it. When a contract
can be broken from that file (it is in a layer, in a `forbidden` rule's `from` or in an
`independent` group) the gate FAILS and says the file could not be checked: a note alone
would let a forbidden import through behind a syntax error. "Parse" means with the Python
that runs the gate. An unchanged file that does not parse is not listed, and the
extractor's edges for it, if any, are still used.

### The not-checked rule

A changed file that is code in a language the graph does not extract (Go, Rust,
Java, C#, Kotlin, JavaScript, Ruby, ... and TypeScript where tree-sitter is
missing) is printed as `not checked: <file> (<language>)`. It is never counted as
clean. The gate passes when nothing it could check breaks; the list tells the
reader what that pass did not cover. Docs and data files are not code and are not
listed.

### Where it runs

The vendored runner (`.apipe/pipeline/`, the default CI without `gate_source`) has no
graph extractor. When the manifest declares `architecture:` the gate there FAILS with
"cannot be checked by this runner", never a skip or pass: set `gate_source` to a
release, or run `apipe gate architecture`. Without the section the gate is not in
the plan and nothing changes.

The gate is in the plan only when the manifest has the section, so a repository
that states no architecture gets no job (and run by name it answers
`architecture: no architecture contracts` and passes). It needs the graph
extractor, which the flat `.apipe/pipeline/` copy does not ship, so there it
fails as described above. Run it where `apipe` is installed:
`apipe gate architecture` in a job, or a release `gate_source`, which runs the
pinned wheel. The module command is
`python -m agentic_pipeline.archgate [--all] [--strict] [--base REF]`.

## Exporting to a native tool

A repository that already runs import-linter or dependency-cruiser can generate that
config from the manifest instead of stating the structure twice:

```
apipe architecture export --tool import-linter [--output PATH]
apipe architecture export --tool dependency-cruiser [--output .dependency-cruiser.cjs]
```

Without `--output` the config goes to stdout. The manifest stays the source of truth:
the output starts with a header saying it is generated from `.apipe/pipeline.yaml`,
is deterministic (contracts sorted by name), and is meant to be regenerated, not edited.
The command exits 2 when the manifest has no `architecture:` section or a contract
cannot be expressed; nothing is dropped silently.

- **import-linter** emits the `[tool.importlinter]` TOML form to append to
  `pyproject.toml`: `layers` become one `layers` contract (top first), each `forbidden`
  a `forbidden` contract, each `independent` an `independence` contract; the reason is a
  comment above it. Globs must name a package or module: a leading `src/` is dropped,
  then `pkg/sub/**` and `pkg/sub` give `pkg.sub`, and `pkg/mod.py` gives `pkg.mod`. A
  glob with `*`/`?` inside, a segment that is not a Python identifier, or a layer or
  independent group with more than one glob is an error naming the contract and glob.
- **dependency-cruiser** emits `.dependency-cruiser.cjs` with `forbidden` rules. Each
  glob becomes an anchored, escaped regex over the repo-relative path with the gate's
  glob semantics (`*` inside a directory, `**` across, a directory glob covers what is
  below it); several globs are joined by alternation. A layer gives one rule from each
  lower layer to every higher one, an independent entry one rule per ordered pair of
  groups, and each rule's `comment` carries the contract reason.

## Examples

### Next.js (TypeScript)

```yaml
architecture:
  layers:
    - {name: app,        paths: ["app/**"]}
    - {name: components, paths: ["components/**"]}
    - {name: lib,        paths: ["lib/**"]}
  forbidden:
    - name: server-only-db
      from: ["components/**", "app/**/*.tsx"]
      to:   ["lib/db/**"]
      reason: the database client runs on the server; pages call lib/queries
```

`@/lib/db` resolves through `"paths": {"@/*": ["./*"]}` in `tsconfig.json`.

### Python package

```yaml
architecture:
  layers:
    - {name: api,    paths: ["shop/api/**"]}
    - {name: domain, paths: ["shop/domain/**"]}
    - {name: infra,  paths: ["shop/infra/**"]}
  forbidden:
    - name: domain-is-pure
      from: ["shop/domain/**"]
      to:   ["shop/api/**", "shop/infra/**"]
      reason: the domain model must not know HTTP or the database
  independent:
    - name: contexts-apart
      groups: [["shop/billing/**"], ["shop/catalog/**"]]
      reason: bounded contexts talk through shop/events
```

## From a decision to a contract

When a decision is structural ("the domain does not import the web layer"), the
planner states it as a contract, not only as prose:

1. Write the contract in `architecture:` with the decision's reason as `reason`.
2. In the decision record, name it in `enforced_by` as `contract:<name>`, for
   example `contract:domain-is-pure`. `apipe decisions index` and the
   `enforced_by` check accept the `name` of a layer, `forbidden` or `independent`
   entry of the manifest, as well as of a `[[tool.apipe.architecture.contracts]]`
   of `pyproject.toml`.
3. List the gate in the target's CI (`architecture` joins the required checks when
   the section exists).
4. A rule the gate cannot see (a dynamic import, a call, a runtime check) is not
   a contract: name the test or hook that enforces it instead, or `none:#<issue>`.

## See also

- [Repository architecture checks](repo-architecture-checks.md): the checker for this repository's own `[tool.apipe.architecture]` section.
