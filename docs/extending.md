---
doc_id: extending
kind: feature
title: Extending the pipeline for your repo
status: current
covers:
  - src/agentic_pipeline/extensions.py
  - src/agentic_pipeline/agent_roles.py
file_hashes:
  - d675ce0bafd6 src/agentic_pipeline/agent_roles.py
  - c238faa804f2 src/agentic_pipeline/extensions.py
fingerprint: sha256:75738dabdbd47418215b68f5a497962a88eeea598632c718d61953f664383f84
---

# Extending the pipeline for your repo

## What it does

A repository can reshape its own pipeline without forking agentic-pipeline: add
gates, add or change agent roles, route work to different agents, add its own
steps at fixed points of the flow, and replace station implementations. You
declare these in `.apipe/pipeline.yaml`. The loader checks them against the
spine (what must always hold) and prints the resulting **effective flow**.

**Wired today: validation, reporting and roles.** The `roles` section is rendered
(see "Behaviour worth knowing"). Nothing else you declare changes how
`apipe check`, `apipe ci-template` or the belt's routing, steps and ports behave
yet. What exists now:

- `apipe ext validate [--repo DIR] [--json]` prints `ok` plus one `not wired`
  note per declared section that is not wired, or every error and exit code 2.
- `apipe flow show [--repo DIR] [--json]` prints the effective flow, each
  station tagged `[spine]`, `[builtin]` or `[user]` with its source.
- `apipe check` **refuses** a manifest with `gates.custom` (exit 2): a declared
  gate is never silently skipped. Sections `flow`, `ports` and
  `extensions` load with a warning that they are not wired. `roles` is wired
  from phase 4 and no longer warns.

| Section | Validated now | Takes effect in |
|---|---|---|
| `gates.custom` | yes | phase 3 (refused by `apipe check` until then) |
| `roles` | yes | phase 4 |
| `flow.routing` | yes | phase 5a |
| `flow.steps` | yes | phase 5b |
| `ports`, `extensions` | yes | phase 6 |

## Why it exists

Gates, roles, routing and the belt were closed registries inside the package.
A repo with no UI, a database-heavy repo or one with a house review rule had to
fork. The design (decision `user-extensions`) keeps the parts that make the line
trustworthy and opens the rest.

## Using it

```yaml
# .apipe/pipeline.yaml
gates:
  custom:
    license-headers:
      cmd: "uv run python scripts/check_headers.py"
      after: lint
roles:
  db-worker:
    slot: implementer
    extends: backend-worker
    description: "Implements schema migrations."
    body: .apipe/roles/db-worker.md
  frontend-worker: {remove: true}
flow:
  routing:
    - {when: {surfaces: [db]}, role: db-worker}
    - {default: backend-worker}
  steps:
    - {id: perf-budget, at: after_verify, run: "uv run python .apipe/steps/perf.py",
       on_fail: return_to_worker}
```

```bash
uv run apipe ext validate --repo .
uv run apipe flow show --repo . --json
```

## Design decisions

- **Spine versus replaceable.** The six generic gates, independent review and
  at least one read-only verifier cannot be removed or weakened; everything
  else can. Decision: `docs/decisions/user-extensions.md`.
- **Fail closed.** Unknown keys at every level (including the top level of
  `pipeline.yaml`), unknown hooks, bad references and broken spine rules are
  errors. All errors are reported at once.
- **`manifest.py` stays standalone.** It is vendored into CI with only pyyaml,
  so it cannot import the loader; it only warns and points at `apipe ext validate`.

## Adding a gate or refusal: evidence rule

A new gate or refusal ships with a fixture from a real past escape that it
rejects. The fixture names the PR or commit it came from, and a test asserts
the rejection (see `tests/fixtures/past_escapes/` and
`tests/test_past_escapes.py`). If no past escape exists, the PR says so and
explains why the gate is still worth having (NORTH-STAR: no rule without
evidence).

## Behaviour worth knowing

Rules the validator enforces:

- **Gates.** Names are kebab-case and may not reuse a built-in gate name.
  Keys: `cmd` (single line), `after` (any ladder gate or other custom gate;
  default: last; cycles refused), `scope` (`diff` or `repo`), `paths`,
  `timeout_minutes` (>= 1), `runs_on`, `required` (default true).
- **Roles.** Built-in roles accept only `append`, `remove` and `skills`. A new
  role needs `slot`, a single-line `description` and either `extends`, or
  `access`, `tools` and `body`. Slots: implementer, reviewer, verifier,
  planner, researcher, designer, helper. Reviewer and verifier roles must be
  read-only, no role may delegate, and after removals at least one
  implementer, reviewer and verifier must remain. Body and append files must be
  `.md` files under `.apipe/roles/` that exist and do not escape through a
  symlink.
  Roles are rendered from phase 4 by `apipe agent init/doctor`, `apipe install
  claude` and the belt preflight, all from the same merged set: removed
  built-ins are left out, `append` adds the file's text after the built-in body,
  a new role gets its `description`, tools (inherited from `extends`), model
  (the extended role's, else `inherit`) and body (the `body` file, else the
  extended role's), plus a "Skills" section naming declared `skills`. Files are
  read at render time. A rendered role never holds a write tool when read-only,
  nor a delegation tool. The planner's `Agent(...)` allow-list names the added
  roles, and the guard lets a main session spawn them
  ([install-claude.md](install-claude.md), "Main-thread fence"); a role named like
  one of Claude Code's own agents gets neither. The guard adds no role while any
  `roles` entry is one that `validate` rejects, or while that check cannot run. It also refuses a `roles` section
  with a key written twice, which `validate` does not report: YAML keeps the last
  one. `validate` also reports `removed`: removed built-ins
  still on disk, which are not misconfigured; `init` deletes a removed
  built-in's Claude file only if it is still the untouched built-in rendering,
  otherwise it is a conflict.
- **Routing.** Rules are `{when: {surfaces|risk: [..]}, role, tier?}` plus
  exactly one `{default: role}` as the last rule. Targets must be existing
  implementer roles. Without user routing the effective flow shows the rules
  the belt hard-codes today (`builtin-ui`, `builtin-default`).
- **Steps.** Hook points: `before_dispatch`, `after_worker`, `before_verify`,
  `after_verify`, `before_ci`, `after_ci`, `before_review`, `after_review`,
  `on_stop`, `on_merge_decision`. Exactly one of `run`, `role`, `python`
  (`module.path:func`) or `builtin` (none exist yet, so it is refused).
  `on_fail` is `return_to_worker`, `stop` or `warn` (default); `return_to_worker`
  is refused at `before_dispatch`, `on_stop` and `on_merge_decision`.
- **Ports and extensions.** Ports are `worker`, `verifier`, `ci`, `qa`,
  `merge`; a value is `<extension-name>:<Attr>` naming a declared extension
  (`package:` or `path: .apipe/extensions/<dir>` with an `extension.yaml` whose
  `api_version` is 1 and `name` equals the directory name). A `ci` port that
  answers `failed` also gives `required_failures`, a list of
  `{name, conclusion, url}` (this is the belt's own `ci` port; a declared one is not
  loaded yet); without a `conclusion` of `failure` in it, or of `cancelled`
  with a `failed_step` name (#792), the run
  stops and starts no worker (#756).

## Known limitations

- Only `roles` takes effect; see the table above for the phase that wires each
  other section. Labels for issues and PRs are a separate thread.
- Phase 2a is done: the harness freeze covers every file under
  `.apipe/roles/`, `.apipe/steps/` and `.apipe/extensions/` plus the
  manifest's `gates`, `roles`, `flow`, `ports` and `extensions` sections, and
  the guard and merge decision treat those paths as enforcement config needing
  the owner's approval. The signed-approval `extension-change` gate waits for
  #383.

## Changing it

Keep the spine rules true: removing or weakening a spine gate, reviewer or
verifier must stay an error. A new built-in role needs an entry in
`extensions.BUILTIN_SLOTS` (a test enforces it). Do not import this module from
`manifest.py`.

## Verification

```bash
uv run pytest -q tests/test_extensions.py tests/test_manifest.py tests/test_manifest_sections.py
uv run apipe ext validate --repo .
```

## Change log

- Phase 1: schema, loader, `apipe ext validate`, `apipe flow show`; no behaviour change.
- Phase 4: the `roles` section is rendered.
