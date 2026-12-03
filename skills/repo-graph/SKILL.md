---
name: repo-graph
description: "Use when building or querying a repository code map."
version: 0.1.0
author: Janne (janne022), Hermes Agent
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [code-graph, tree-sitter, duckdb, snapshots, navigation]
    related_skills: [code-graph-navigation-systems, pipeline-worker]
---

# Repo Graph

Use this skill for structural code navigation: finding a symbol definition,
references, file imports, or node neighbors. It also covers work that changes the
graph parser, store, snapshot policy, or query contract.

There are two deliberately separate roles:

1. Only a task designated for graph construction or maintenance may run
   `apipe graph build`. Ordinary workers query the existing snapshot and do not
   rebuild it.
2. A graph result is navigation evidence, not proof. Read the referenced source
   before changing, approving, or reporting its behavior.

The detailed IR, extraction, storage, and provenance design belongs to the
`code-graph-navigation-systems` skill. This skill supplies the operating
procedure for the lite `apipe graph` tool rather than repeating that design.

## Build or query

Use this sequence:

1. Is the task changing the graph implementation, parser, store schema, indexing
   scope, or snapshot policy? Make it a designated graph task and build.
2. Is the task refreshing already-covered source with build authority? Run one
   incremental build and retain its audit report.
3. Is the task understanding or changing existing code? Query the current
   snapshot. Do not rebuild merely because it may be stale.
4. Is no graph present? Report that fact. Do not silently create one from a
   query-only task.

This separation prevents competing snapshots and makes freshness an explicit
operational fact.

## Commands

Build or incrementally refresh a repository map:

```bash
apipe graph build --repo .
apipe graph build --repo . --full
```

The default build compares content digests and reparses only changed files.
`--full` reparses every file. The normal store is
`.apipe/graph/repo.duckdb`.

### Build cost

The first build of this repository's index takes about 9 minutes on Linux
(`AGENTS.md`, "Tests"); later builds reparse only changed files. No Windows
figure has been measured. Expect a native Windows host to be no faster and run
graph-heavy tests on the Linux/WSL runner, which is authoritative.

### Evidence in graph PRs

A PR that changes graph extraction, resolution or the projected view records
evidence for its exact head SHA in `## Acceptance`: the head SHA, the graph
test files run and their results (or the CI run id for that SHA). Evidence
from an earlier commit does not carry over to a later head.

Query the latest snapshot:

```bash
apipe graph query --repo . definition greet
apipe graph query --repo . references python:service/src/app.py#greet
apipe graph query --repo . imports python:service/src/app.py
apipe graph query --repo . neighbors python:service/src/app.py#greet
apipe graph query --repo . cochange python:service/src/app.py
apipe graph query --repo . orphans
```

All commands emit JSON. A query with no rows means the snapshot has no recorded
match; it does not prove the symbol is absent from source. Fall back to source
inspection or route a refresh to a designated graph task.

Tests and in-process integrations can use the equivalent Python API:

```python
from agentic_pipeline.repo_graph import build_graph, query_graph

report = build_graph(".")
nodes = query_graph(report.store_path, "definition", "greet")
```

## Reading coupling and orphans

`cochange` and `orphans` answer from measured history, never from a judgement
about how coupled a pair "looks":

- A co-change weight is the number of commits that touched both files. A squash
  preserves the union file set, so the measurement survives one. Bulk commits
  (an initial import, a scaffold) create weight-1 pairs across everything they
  touch — read the weight, and treat a single sighting as weak evidence.
- An orphan is a committed file with no inbound reference and no co-change
  partner, listed with its age and last commit. It means "explain yourself",
  never "delete": a structure-free module may be config for a rare but critical
  path. The graph measures structure, not value.
- Reference matching is conservative on purpose, so the queue under-reports
  rather than presenting a referenced file as isolated; a file in no commit is
  unmeasured, not isolated. Absent coupling is not proof of independence.
- Both queries refuse to answer from a snapshot built without git history.
  Repair that by running `apipe graph build` in a git repository, not by
  reading the empty result as a clean scan.
- The queue is evidence for a human or planner to turn into cards. No scheduled
  cleanup loop consumes it; an unfalsifiable "find something to clean" job is
  the failure mode this instrument exists to avoid.

## Snapshot discipline

A snapshot records repository revision, extraction mode, and indexed content.
An incremental report lists `files_changed` and `files_removed`; preserve it as
the re-index audit trail.

- Query the latest snapshot by default. Never run a background build from a
  query-only task.
- Use `--full` for a deliberate full rebuild, parser/store migration, suspected
  corruption, or an explicit deterministic-rebuild acceptance check.
- A no-change incremental build preserves graph content and advances snapshot
  metadata only.
- Git SHA alone is insufficient: uncommitted edits are detected by content
  digests.
- Untracked files are indexed unless excluded. Check Git separately when VCS
  state matters.
- `.apipe/graph/` is derived local data, not a replacement for Git. Keep it
  ignored unless repository policy explicitly tracks it.
- Stable IDs use language, service, repository-relative path, and symbol path;
  unchanged source must rebuild to the same IDs.

If a build report says parser degradation, retain that limitation. Never invent
symbol edges to hide missing coverage.

## Reading nodes

Symbol IDs use:

```text
<language>:<service>/<relative-file>#<symbol-path>
```

For example, `python:payments/src/orders.py#create_order`. Never merge nodes
merely because their bare names match. File nodes carry `props.doc`, a walk-up
pointer to the nearest `index.md` or `README.md`; follow it before broad source
search.

Node types are `repo`, `file`, `function`, `class`, `feature` and `scenario`.
An English `.feature` file gives one `feature` node
(`gherkin:<service>/<file>#<feature name>`) and one `scenario` node per scenario
(`...#<feature name>/<scenario name>`, with `@` in a name doubled and `@2`,
`@3` appended to repeated names in file order). Edges run file -> feature ->
scenario (`CONTAINS`). A `.feature` file that is not UTF-8, has no `Feature:`
line, has an unclosed doc string or declares another `# language:` keeps its
file node with `props.degraded` and no feature node. `definition` finds
features and scenarios by name or id; impact and the graph view treat them as
non-code, and `orphans` never lists `.feature` files.

A `span` is a one-based inclusive `[start_line, end_line]` range. It is evidence
from an indexed snapshot and may be stale until a designated refresh.

## Reading edge provenance

Every edge includes:

- `resolved`: `semantic`, `syntactic`, or `declared`.
- `confidence`: evidence strength from 0.0 through 1.0.
- `pass_name`: the parse pass that produced the edge.
- optional `span` and `props`.

Interpret these values literally:

- `declared`: the source explicitly states the relationship. This does not mean
  the target was semantically resolved to a definition.
- `semantic`: a resolver used symbol or type information.
- `syntactic`: syntax or name matching produced a navigation hint; it is not
  proof of overload resolution or dynamic dispatch.
- Confidence is not a universal probability. Compare values only within
  compatible extraction modes.

For impact analysis, prefer semantic edges, then declared edges whose targets
resolve to stable nodes, and finally inspect low-confidence syntactic candidates
at their source spans. Never present a low-provenance edge as certain.

A missing edge is not proof of independence. Reflection, generated code,
plugins, dynamic dispatch, and unsupported languages can hide relationships.
State uncertainty instead of overclaiming.

## Graceful degradation

Python and TypeScript/TSX use tree-sitter when the reviewed optional wheels are
installed. Unsupported languages remain file-level nodes. If graph dependencies
are absent, the tool uses a stdlib file map and local SQLite. Read the build
report's `mode` and `backend`; never assume tier-A precision.

The file map can expose files and conservative Python import evidence, but it
must not claim symbol definitions. Restore reviewed dependencies through the
normal package workflow or ask Janne for a dependency decision. Do not bypass
supply-chain policy.

## Two map levels

The design has a system-level topology map and service-level maps. In lite v1,
most queries are service-local. Any future system-map query must enforce scope
in the tool layer, not by telling every worker where to search.

## Verification

Before accepting a graph change:

- `uv run pytest` is green, including fixture queries, ID stability, incremental
  scope, provenance, CLI, and no-dependency degradation.
- A build report names backend, mode, store, snapshot, and changed files.
- Rebuilding unchanged fixture source returns the same known symbol ID.
- A one-file edit reports only that file in `files_changed`.
- Every sampled edge has `resolved`, numeric `confidence`, and `pass_name`.
- Missing dependencies produce a truthful file map rather than an exception.
- The store remains local, in-process, and network-free.
- The `repo-graph` skill loads on the backend-worker profile.

Do not rebuild from query-only work, key symbols by bare names, omit provenance,
commit derived stores, or expand this lite tool into a service or semantic
compiler.
