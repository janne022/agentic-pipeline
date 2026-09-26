# Role-differentiated skill deny-lists for the board profiles

Recorded by kanban card `t_8cd7f94d` (2026-09-26). This is the reversible
record of an edit made **in place** to janne's live profile installs, which live
at `~/.hermes/profiles/<name>/config.yaml` and are not in this repository.

## What was measured, and the one finding that changed the design

**No skill needed copying from the default profile.** Every board profile
already had all 88 live default skills; a live-skill diff was empty in all four
directions. Profiles additionally carry 7-9 skills the default does not (the
repo's own skills, plus `blocked-page-recovery`, `box`, `github` and friends).
The apparent shortage came from counting `.archive/`: raw `find -name
SKILL.md` reports default=141 and profiles=148-530, and the 53-entry
`.archive/` tree in both sides is the whole discrepancy. `.archive/` is inert
for loading (`agent/skill_utils.EXCLUDED_SKILL_DIRS`).

**Skill identity is the frontmatter `name:`, not the directory name.** Hermes
indexes skills by frontmatter name, so `skills.disabled` is matched against
that. Two skills on this host prove it is load-bearing:

| directory | frontmatter `name:` |
|---|---|
| `mlops/models/audiocraft` | `audiocraft-audio-generation` |
| `mlops/models/segment-anything` | `segment-anything-model` |

An audit that reads directory names reports a live deny as stale, and lets a
real denial through the pinned-skill check. `scripts/audit-profile-skills.sh`
reads frontmatter, and `tests/test_profile_skill_audit.py` pins the behavior.

## The edit

`skills.disabled` is a **deny-list**, not an allow-list: a skill is loadable by
a role unless denied, and there is no per-profile allow-list or `toolsets:` key
in this Hermes version. Deleting a skill directory was rejected in favour of
config, because config is reviewable, trivially reversible, survives a re-sync
from the default profile, and does not fight `scripts/sync-skills.sh`.

All 20 stale entries were pruned in the same commit that added real ones, so
every configured entry now resolves to an installed skill (audit: 0 stale).

| profile | denied | enabled |
|---|---|---|
| planner | 37 | 63 |
| backend-worker | 33 | 63 |
| frontend-worker | 31 | 67 |
| qa-judge | 30 | 65 |
| default (untouched) | 13 | 75 |

The `denied` column matches each profile's list below; the `enabled` column is
a snapshot of 2026-09-26 — **live counts move as skills are installed**, so
re-derive them with `scripts/audit-profile-skills.sh` (it prints LIVE, DENIED,
ENABLED per profile) rather than trusting this table.

Enabled counts were confirmed against the runtime itself
(`tools.skills_tool._find_all_skills`), not only against the audit script.

### Why the lists differ

- **Common to all four** (in addition to the 13 already denied): the
  project-specific and personal-assistant skills — `chashack-admin`,
  `pantry-meal-planner`, `product-price-monitor`, `swedish-grocery-apis`,
  `discord-bot-ts`, `aspire-azure-deployment`, `aspire-polyglot`,
  `huggingface-hub`, `llama-cpp`, `petdex` — plus `smart-migrator`,
  `weekly-review-planning`, `document-to-action-items`.
- **planner only** also denies `shadcn`, `frontend-polish`, `web-ui-screenshots`,
  `dogfood`, `dead-code-removal`, `simplify-code` and the creative/mlops
  clusters. It plans and reviews; it does not author UI or run cleanup passes.
  `impeccable` is deliberately **kept** — design thinking applies when planning
  a UI feature, not only when implementing one.
- **qa-judge vs backend-worker** differ on `design-md`, `excalidraw`,
  `popular-web-designs`: the reviewer judges a UI diff against real design
  systems; the backend worker implements a service. Both keep `frontend-ux`,
  `shadcn` and `impeccable` for reviewing UI diffs.
- **frontend-worker** is the only role that authors UI, so it keeps the whole
  creative cluster and denies only `excalidraw`.

### planner — 37 entries

```yaml
skills:
  disabled:
    - aspire-azure-deployment
    - aspire-polyglot
    - audiocraft-audio-generation
    - chashack-admin
    - competitor-news-monitor
    - dead-code-removal
    - design-md
    - discord-bot-ts
    - document-to-action-items
    - dogfood
    - email-inbox-triage
    - evaluating-llms-harness
    - excalidraw
    - frontend-polish
    - heartmula
    - hermes-mcp-provisioning
    - huggingface-hub
    - jupyter-live-kernel
    - llama-cpp
    - meeting-action-items
    - milton-knowledge-base
    - openhue
    - pantry-meal-planner
    - petdex
    - polymarket
    - popular-web-designs
    - product-price-monitor
    - segment-anything-model
    - serving-llms-vllm
    - simplify-code
    - sketch
    - smart-migrator
    - swedish-grocery-apis
    - touchdesigner-mcp
    - weekly-review-planning
    - weights-and-biases
    - yuanbao
```

### backend-worker — 33 entries

```yaml
skills:
  disabled:
    - aspire-azure-deployment
    - aspire-polyglot
    - audiocraft-audio-generation
    - chashack-admin
    - competitor-news-monitor
    - design-md
    - discord-bot-ts
    - document-to-action-items
    - email-inbox-triage
    - evaluating-llms-harness
    - excalidraw
    - heartmula
    - hermes-mcp-provisioning
    - huggingface-hub
    - jupyter-live-kernel
    - llama-cpp
    - meeting-action-items
    - milton-knowledge-base
    - openhue
    - pantry-meal-planner
    - petdex
    - polymarket
    - popular-web-designs
    - product-price-monitor
    - segment-anything-model
    - serving-llms-vllm
    - sketch
    - smart-migrator
    - swedish-grocery-apis
    - touchdesigner-mcp
    - weekly-review-planning
    - weights-and-biases
    - yuanbao
```

### frontend-worker — 31 entries

```yaml
skills:
  disabled:
    - aspire-azure-deployment
    - aspire-polyglot
    - audiocraft-audio-generation
    - chashack-admin
    - competitor-news-monitor
    - discord-bot-ts
    - document-to-action-items
    - email-inbox-triage
    - evaluating-llms-harness
    - excalidraw
    - heartmula
    - hermes-mcp-provisioning
    - huggingface-hub
    - jupyter-live-kernel
    - llama-cpp
    - meeting-action-items
    - milton-knowledge-base
    - openhue
    - pantry-meal-planner
    - petdex
    - polymarket
    - product-price-monitor
    - segment-anything-model
    - serving-llms-vllm
    - sketch
    - smart-migrator
    - swedish-grocery-apis
    - touchdesigner-mcp
    - weekly-review-planning
    - weights-and-biases
    - yuanbao
```

### qa-judge — 30 entries

```yaml
skills:
  disabled:
    - aspire-azure-deployment
    - aspire-polyglot
    - audiocraft-audio-generation
    - chashack-admin
    - competitor-news-monitor
    - discord-bot-ts
    - document-to-action-items
    - email-inbox-triage
    - evaluating-llms-harness
    - heartmula
    - hermes-mcp-provisioning
    - huggingface-hub
    - jupyter-live-kernel
    - llama-cpp
    - meeting-action-items
    - milton-knowledge-base
    - openhue
    - pantry-meal-planner
    - petdex
    - polymarket
    - product-price-monitor
    - segment-anything-model
    - serving-llms-vllm
    - sketch
    - smart-migrator
    - swedish-grocery-apis
    - touchdesigner-mcp
    - weekly-review-planning
    - weights-and-biases
    - yuanbao
```

### Constraint honored

No skill named in a pinned `skills=[...]` on a non-archived card **on any board**
is denied in any profile. The pin set is the union over every board under
`~/.hermes/kanban/boards/*/kanban.db` — a card on the smart-migrator board pins a
skill for a worker on any profile, so a check that read one board proved
nothing. Measured across all five boards: 19 skills pinned
(`claim-integrity`, `code-graph-navigation-systems`, `dependency-adoption`, `frontend-ux`, `gatekeeper`, `gh-stack`, `github-pr-workflow`, `hermes-agent-skill-authoring`, `hermes-plugin-development`, `impeccable`, `incoming-pr-review`, `mcp-server-development`, `pipeline-intake`, `pipeline-worker`, `repo-graph`, `shadcn`, `systematic-debugging`, `test-driven-development`, `web-ui-screenshots`).

`scripts/audit-profile-skills.sh` unions every board it finds and fails if this
ever stops being true. It takes `HERMES_KANBAN_BOARDS_ROOT` (the honest input);
`HERMES_KANBAN_DB` still names a single board for a caller that has one, and
when both are set neither is discarded. A board it cannot read is **named on
stderr**, never dropped in silence.

This constraint changed the lists. The first pass denied `shadcn` and
`web-ui-screenshots` for planner; `t_90df224d` on the smart-migrator board pins
both, so they are now **enabled** for planner and its list is 37, not 39.

## Archive cleanup

The 4.3M `.archive/` duplicate inside each profile was removed
(`skills/.archive`, byte-identical to the default's). Profiles went 97-98M to
93M each. **The default profile's own `.archive/` was not touched** — it is
janne's retired-skill history and remains at 4.3M / 53 entries.

## Reverting

**The pre-edit state is a real, named file — but not the newest one.** Hermes's
config writer snapshots on *every* save, so the newest file in a profile's
`backups/config/` is byte-identical to the current post-edit config and copying
it back is a **no-op**. The anchors below are snapshots that still hold exactly
the shared 33-entry pre-edit list, verified by entry count and set membership
(not by position, which later saves shift). Each was confirmed with `cmp` to
DIFFER from the profile's current config, so a copy-back is a real revert:

| profile | pre-edit snapshot (in `~/.hermes/profiles/<p>/backups/config/`) | entries |
|---|---|---|
| `planner` | `config.yaml.good.20260925-225438` | 33 |
| `frontend-worker` | `config.yaml.good.20260925-214424` | 33 |
| `qa-judge` | `config.yaml.good.20260925-225053` | 33 |

**backend-worker is the honest exception: its pre-first-edit state survives in
no file on this host.** Its earliest surviving snapshot
(`config.yaml.good.20260926-052126`) already holds the post-first-edit list —
the shared 33 minus its 20 stale entries plus the 20 real replacements — and
every later snapshot matches it or the current config. Reverting
backend-worker means reconstructing from this doc's recorded lists (the
`### backend-worker` block above), not copying a snapshot back.

```bash
# verify before you rely on it: the snapshot must DIFFER from the current config
cmp -s ~/.hermes/profiles/planner/backups/config/config.yaml.good.20260925-225438 \
       ~/.hermes/profiles/planner/config.yaml \
  && echo "STOP: that is the current config, not the pre-edit state"
```

This card's own pre-second-edit copies are also saved at
`~/.hermes/profiles/backend-worker/backups/t_8cd7f94d/<profile>.config.yaml.pre-t_8cd7f94d`,
one file per profile, taken before the second edit (39/33/31/30 entries for
planner/backend-worker/frontend-worker/qa-judge). That directory is under
`backups/`, **not** `cache/scratch/` — an earlier copy placed in scratch was
pruned before the review found it, which is why the revert path is now pinned to
a path that survives.


## Re-checking

```bash
# The boards root is REQUIRED for the pinned check. Without it the audit
# reports `pinned_check: "skipped"` and exits 0 -- green that means nothing.
HERMES_KANBAN_BOARDS_ROOT=~/.hermes/kanban/boards \
  bash scripts/audit-profile-skills.sh
```

Exit `0` on this host. `1` on a finding (a pinned skill denied, or two profiles
sharing a byte-identical deny-list), `2` on a bad invocation. The verdict names
the boards it read in `pinned_boards`, so a one-board run is visibly not a
whole-host one. `bash scripts/sync-skills.sh --check` is a separate gate: it
compares this repo's own skills against the installed copies.
