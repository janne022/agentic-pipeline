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
config from the manifest instead of stating the structure twice. Those two are the
supported tools. Nothing is generated unless you run the command:

```
apipe architecture export [--output PATH]        # the tool follows the contracts' language
apipe architecture export --output PATH --force  # overwrite a generated file that was edited
apipe architecture export --tool import-linter [--output PATH]
apipe architecture export --tool dependency-cruiser [--output .dependency-cruiser.cjs]
```

Without `--tool`, the tracked files the contracts match choose it: Python gives
import-linter, TypeScript gives dependency-cruiser. When they match both, or neither,
the command asks for `--tool`.

Without `--output` the config goes to stdout. The manifest stays the source of truth:
the output starts with a header saying it is generated from `.apipe/pipeline.yaml`, is
the same bytes on every run, and is meant to be regenerated, not edited. `--output`
replaces only a file that starts with that header and is still the text apipe wrote,
which the `apipe-sha256` line of the header says (CRLF line ends are not an edit). A
generated file that was edited, or one without that line (written before the line
existed), is kept and the command exits 2; `--force` overwrites it. Any other existing
file is a config you wrote: it is kept, with `--force` too. So do not point `--output`
at your `pyproject.toml`; append the printed section to it, or keep a separate file and
run `lint-imports that-file.toml`.

The command also exits 2 when the manifest has no `architecture:` section or a contract
cannot be expressed at all.

- **import-linter** gets the `[tool.importlinter]` TOML form. Every contract is a
  `forbidden` one with `allow_indirect_imports = true`, because its `layers` and
  `independence` types also follow chains of imports, which the gate does not: one per
  layer below the top (named after the layer), one per `forbidden` entry and one per
  group of an `independent` entry. The reason is a comment above it. Globs must name a
  package or module: a leading `src/` is dropped, then `pkg/sub/**` and `pkg/sub` give
  `pkg.sub`, and `pkg/mod.py` gives `pkg.mod`. A glob with `*`/`?` inside, or a segment
  that is not a Python identifier, is an error naming the contract and glob.

  **Overlapping modules.** The two sides of a contract overlap when a module of one is,
  or is inside, a module of the other: "no file of `pkg` imports `pkg/db.py`", a layer
  nested in another, `independent` groups one inside the other. import-linter 2.12 to
  2.17 skips such a pair and reports the contract as **kept**, and 2.18 does not read it
  as the gate does. So:

  | contract | what is written | checked by | a module added later |
  |---|---|---|---|
  | no overlap | packages (`pkg.sub` covers all below it) | every version | checked |
  | overlap | each module of the tracked files, `as_packages = false` | 2.3 or later | **not checked until you regenerate** |
  | overlap, and the modules cannot be listed | nothing: the export exits 2 | | |

  The modules cannot be listed when the tracked files are unknown (not a git
  repository), or when the tool reads none of the files of a side (a directory without
  `__init__.py`, a file name that is not an identifier). Before 2.3, import-linter
  ignores `as_packages` and can report breaches the gate allows. A contract with a side
  that has no file of its own (a layer whose files all belong to an earlier layer) is
  left out and noted. With listed modules, regenerate after adding a module, for example
  in CI: run the export to stdout and compare it with the committed file.
- **dependency-cruiser** gets `.dependency-cruiser.cjs` with `forbidden` rules. Each
  glob becomes an anchored, escaped regex over the repo-relative path with the gate's
  glob semantics (`*` inside a directory, `**` across, a directory glob covers what is
  below it); several globs are joined by alternation. A layer gives one rule from each
  lower layer to every higher one (`pathNot` keeps a file of two layers in the first),
  an independent entry one rule per ordered pair of groups, and each rule's `comment`
  carries the contract reason. The options make it count what the gate counts:
  `import type` (`tsPreCompilationDeps`), the aliases of the root `tsconfig.json` or
  `jsconfig.json`, and nothing under `node_modules`. It needs `typescript` installed to
  read TypeScript. A rule with more than 25 wildcards is an error, because
  dependency-cruiser refuses such a regex.

### What the generated config does not cover

The command lists these on stderr (`warning: not covered: ...`) and in a comment at the
top of the file:

- Both tools fail on every breach. The gate fails only the breaches a change adds.
- import-linter reads only Python, and not a directory without `__init__.py`.
- A contract, side or glob that matches only files of the other language. import-linter
  leaves it out; dependency-cruiser keeps the rule but does not read Python.
- import-linter: a contract whose sides overlap lists its modules one by one, so a
  module added later is not checked until the file is regenerated (see above).
- import-linter: in a contract without overlap, a glob naming `__init__.py` covers the
  whole package.
- dependency-cruiser: it also checks imports written in `.js` files, which the gate does
  not read.

No test dependency provides either tool, so this repository's tests compare the
generated rules with the gate's verdict using the tools' matching semantics
(import-linter's for overlapping modules in both its forms, before 2.18 and 2.18).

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
