---
doc_id: labels
kind: feature
title: Issue and PR labels (apipe labels)
status: current
covers:
  - src/agentic_pipeline/labels.py
  - .apipe/labels.yaml
  - tests/test_labels.py
  - tests/test_labels_propose.py
file_hashes:
  - e01475418f1f .apipe/labels.yaml
  - 122ff1e5ab56 src/agentic_pipeline/labels.py
  - cdef376c76fc tests/test_labels.py
  - 0c4267d4501b tests/test_labels_propose.py
fingerprint: sha256:2e093c03df5b0ed9daeec5e4956880ef07ec1c51a21f104f65887532226a18be
---

`apipe labels` keeps a small, prefixed label taxonomy in code, creates it on GitHub, and adds the labels an issue or PR clearly deserves.

# Issue and PR labels

## What it does

Labels come in families, one colour band each: `type/` (bug, feature, refactor, docs, test, ci, chore, epic, follow-up; at most one inferred per item), `status/` (blocked, needs-owner, ready-for-review, changes-requested; set by hand), `risk/` (security, breaking) and `area/` (declared per repo). The type and area are inferred from the title and, for PRs, the changed files. `risk/security` is inferred from paths only.

```bash
uv run apipe labels check --repo .                 # validate .apipe/labels.yaml
uv run apipe labels sync                           # dry run: create|update|unchanged <name>
uv run apipe labels sync --apply                   # write the taxonomy to GitHub
uv run apipe labels suggest --pr 12 --json         # {"number","title","current","add"}
uv run apipe labels apply --all-open               # dry run over open issues and PRs
uv run apipe labels apply --pr 12 --apply          # add the missing labels
```

## Why it exists

Hand-labelling drifts, and GitHub's defaults do not say which part of the pipeline a change touches. A taxonomy in the repo is reviewable, and inference makes the label a by-product of the title and diff.

## Using it

Optional config in `.apipe/labels.yaml`:

```yaml
version: 1
extends: default          # or none
exclusive: [type]
labels:
  - name: area/guard
    color: 5319e7         # 6 hex digits; quote values like "000000"
    description: The guard hook and its rules
    match:
      paths: ["plugins/pipeline-guard/**"]   # ** spans segments, * and ? stay in one
      title: ['^guard\b']                    # regex, case-insensitive search
remove: [type/chore]      # drop built-in labels
max_path_labels: 3        # a broader diff infers nothing from paths
```

A repo label with a built-in name replaces it in place; new labels follow the built-ins. After opening a PR, run `uv run apipe labels apply --pr <n> --apply`.

## At init

`apipe init` writes `.apipe/labels.yaml.proposed` unless `.apipe/labels.yaml` exists, and prints `proposed labels: <path>`. It is generated from the repo layout with no network: one `area/<name>` label per monorepo package (children of `packages/`, `apps/`, `services/`, `libs/`), per `src/<pkg>/` subpackage and per other top-level directory (docs, tests, `node_modules`, build output and hidden directories are skipped), capped at 20 with a comment naming what was dropped. Each area matches `<dir>/**` and a title prefix. The init agent assesses it: rename or merge areas, add the team's title prefixes, then commit it as `.apipe/labels.yaml` and run `apipe labels sync --apply`. `init` never writes `labels.yaml` itself.

```bash
uv run apipe labels propose --repo .              # print the proposal
uv run apipe labels propose --github --write      # also carry over the repo's own GitHub labels
```

`--github` reads the repo's labels (REST, read-only) and carries over those that are not GitHub's defaults or built-in names, verbatim and without match rules, so a later `sync --prune` does not delete them. An existing label wins over a detected area of the same name. `--write` writes only `.apipe/labels.yaml.proposed`.

## Hold labels

`hold: [triage]` in `.apipe/labels.yaml` marks labels that belong to the owner. `triage` is the owner's rough issue drafts: agents may expand, review and comment on them when asked, but must not plan or implement them. A hold label must exist in the taxonomy and have no `match` rules, so `apply` never adds it; `apply` never removes it either, and `sync` keeps its colour and description as configured.

`uv run apipe labels work [--json]` reads open issues (REST, read-only), drops pull requests and splits the rest into `work` (no hold label) and `held` (with the `hold` names). Promotion is manual: the owner removes the label, and the issue then shows up under `work`.

## Design decisions

- REST only (`gh api`): GraphQL is unavailable in some sessions.
- `apply` never removes a label, so a hand-set label is never undone.

## Behaviour worth knowing

- An item that already has a `type/*` label gets no inferred type.
- `apply --apply` refuses (exit 2) a label the repo does not have yet; run `sync --apply` first. Otherwise GitHub would create it uncoloured.
- `sync --prune` deletes every label in a managed family that the taxonomy does not list, never GitHub's built-ins. **A repo that already uses `area/*` labels missing from its yaml loses them under `--apply --prune`**, so read the dry run first.
- Per family, a title match wins over path matches. When more than `max_path_labels` labels of one family match by path, the diff is too broad (usually a stale or stacked branch) and no path match counts in any family.
- Every error exits 2 with a message on stderr. Dry runs are the default for `sync` and `apply`.
- `docs` is a type, not an area. A PR whose files are all `*.md` or under `docs/` gets `type/docs`.

## Known limitations

- `status/*` labels are never set automatically.
- Title inference is regex-based and can be wrong; it is a starting point, edit the labels by hand.
- Nothing runs `apply` in CI yet.

## Changing it

Keep inference deterministic and additive. `tests/test_labels.py` pins the taxonomy, validation errors, glob semantics and the dry-run default. Update this doc when a family or command changes.

## Verification

```bash
uv run pytest -q tests/test_labels.py
uv run apipe labels check --repo .
scripts/doc-stale.py --stamp docs/labels.md
```

## Change log

| Date | Change |
|------|--------|
| 2026-11-21 | Initial version. |
