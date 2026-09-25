# hermes-pipeline

Generic agent pipeline toolkit: a per-repo `pipeline.yaml` manifest, a gate
engine (generic + declared gates), and the `hpipe` CLI that validates,
checks, and generates CI.

Part of the janne022 agent pipeline (kanban P0 card t_57ad76a2). Design
source: t_6a10096c (schema), t_0b7d66f8 comments 6+7 (field reference + G0
algorithm), t_3b27eacf comment 10 (binding resolutions C1-C10, D1-D9).

## Install

```bash
uv sync            # create .venv, install pyyaml + pytest
uv run pytest      # run the test suite
```

## CLI

```bash
hpipe init                 # propose a pipeline.yaml from markers, vendor the runner
hpipe check [gates...]     # run the gate ladder locally (advisory; exit 0/1/2)
hpipe ci-template          # emit .github/workflows/pipeline.yml from plan_gates
hpipe graph build [--full] # build or incrementally refresh .hermes/graph/repo.duckdb
hpipe graph query KIND VALUE # query definitions, references, imports, or neighbors
```

## Manifest

Lives at `.hermes/pipeline.yaml` (repo root). A repo with NO manifest is
valid: generic gates only, stacks autodetected. Every field is
optional-with-defaults so a repo can adopt it incrementally.

```yaml
version: 1
repo: { owner: ORG, name: REPO, default_branch: main }
stacks: [python, node]
gates:
  lint:      { cmd: "ruff check ." }
  typecheck: { cmd: "mypy src" }
  unit:      { cmd: "pytest -q" }
  build:     { cmd: "pnpm -C web build" }
  contract_drift: { spec: "openapi/openapi.yaml", gen_cmd: "pnpm -C web gen:api", check_cmd: "git diff --exit-code web/src/api" }
  e2e:       { cmd: "pnpm -C web test:e2e", services: ["api", "db"] }
frontend:
  journeys_dir: ".hermes/journeys"
  axe: true
db_guard: { pattern: "test|ci" }
supply_chain: { pnpm_minimumReleaseAge: 4320 }
ci: { provider: github-actions, required_checks: ["g0-laziness", "unit"], contract: "OWNER/REPO" }
```

Exit codes everywhere: `0` pass, `1` violation, `2` config error.
Violation lines: `GATE:<rule>:<path>:<line>: <evidence>`.

## Gate ladder (C3)

`g0-laziness` -> `secrets` -> `db-guard` -> `pr-checklist` -> `supply-chain`
-> `lint` -> `typecheck` -> `unit` -> `build` -> `contract-drift` -> `e2e`.

Generic gates ship with the pipeline and run with zero manifest. Declared
gates exist only when the manifest lists them.

### Suppressing a gate finding

A gate that matches a line it should not can be told to stand down, per line:

```python
value = 1  # g0:allow:TODO t_57ad76a2
```

The pragma takes the **gate name** and a **reference** - a card id, an issue, a
commit - and it must be on **the same line as the finding**. A pragma on the
line above does not count; the gate reports the line it flagged, so a reader
checking a finding finds the pragma next to it or not at all.

Use it when the match is a false positive, and say why in the comment, because
the next reader has no other way to tell an honest exception from a gate that
got tired. Two examples from this repository:

```python
"FileNotFoundError",  # g0:allow:not-implemented t_7a617981 - a vocabulary name
"unverified_call_edges": sum(  # g0:allow:secrets t_7a617981 - an output key
```

It is not a way to weaken a gate. The rule names, the thresholds and the diff
being scanned are all unchanged; a pragma only exempts one line from one gate.

## Status

Local-only build: GitHub repo creation is PAT-blocked for janne022 (see
kanban card). Branch `kanban/t_57ad76a2-p0-core` holds the work; push once
github.com/janne022/hermes-pipeline exists.
