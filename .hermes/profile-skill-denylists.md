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
| planner | 36 | 64 |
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
- **planner only** also denies `design-md`, `web-ui-screenshots`,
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

### planner — 36 entries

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

No skill named in a pinned `skills=[...]` on a **non-archived** card **on any
board** is denied in any profile. "Non-archived" is the card's own wording and
`archived` is the only status it excuses — a `done` card is still non-archived,
so its pins are still binding. The pin set is the union over every board under
`~/.hermes/kanban/boards/*/kanban.db`: a card on the smart-migrator board pins a
skill for a worker on any profile, so a check that read one board proved
nothing. Measured across all five boards on 2026-09-27, **26** skills are pinned
on non-archived cards (`acceptance-criterion-design`, `claim-integrity`,
`code-graph-navigation-systems`, `data-intensive-design`,
`deliberative-recommendation`, `dependency-adoption`, `frontend-polish`,
`frontend-ux`, `gatekeeper`, `gh-stack`, `github-issues`, `github-pr-workflow`,
`hermes-agent-skill-authoring`, `hermes-plugin-development`, `impeccable`,
`incoming-pr-review`, `mcp-server-development`, `pipeline-intake`,
`pipeline-worker`, `repo-graph`, `shadcn`, `stale-toolchain-verification`,
`systematic-debugging`, `test-driven-development`, `two-tier-migration-design`,
`web-ui-screenshots`).

That enumeration is a **reading aid, not the check** — the script is the check.
It is also a snapshot: the board grows, so a new card that pins a skill makes
this paragraph stale and
`test_doc_pin_count_and_list_match_the_non_archived_union` red until the name
is added. That is the intended direction. A record that quietly keeps a stale
number is what rounds 2, 5 and 6 each caught here.

**The record is held against the installs, not only against itself.** Every
`### <profile>` list above is compared set-wise with what that profile's
`config.yaml` actually denies
(`test_recorded_denylists_match_the_installs_they_record`), and the summary
table and each `— N entries` header are held against the list they summarize.
Two earlier revisions checked the table against the header and the lists
against the pin set only, so a name could be dropped from a list, or two lists
transposed, and the whole suite stayed green — the record drifting from the
installs it exists to document, invisibly. Reads the deny-list through the
audit script's own `disabled_names`, so there is one reader of that format,
not a second private one that can disagree.

An earlier revision of this section filtered `done` cards out as well, which
checked less than the constraint while claiming to check it — and then
enumerated the wrong population. Both errors pointed the same way: `done` is
not an excuse, so the count and the list must both be the non-`done`-filtered
union. Widening the query immediately found the clash that the narrow filter
was hiding (`frontend-polish`, pinned by the `done` card `t_1cc09958`, denied
for planner). `frontend-polish` is now **enabled** for planner, and the count
above was re-derived from the boards rather than inherited.

`scripts/audit-profile-skills.sh` unions every board it finds and fails if this
ever stops being true. It takes `HERMES_KANBAN_BOARDS_ROOT` (the honest input);
`HERMES_KANBAN_DB` still names a single board for a caller that has one, and
when both are set neither is discarded. A board it cannot read is **named on
stderr**, never dropped in silence.

This constraint changed the lists twice. The first pass denied `shadcn` and
`web-ui-screenshots` for planner; `t_90df224d` on the smart-migrator board pins
both, so they are now **enabled** for planner — 39 entries down to 37. The
`frontend-polish` fix took it to the **36** its list and the summary table both
carry today.

## Archive cleanup

The 4.3M `.archive/` duplicate inside each profile was removed
(`skills/.archive`, byte-identical to the default's). Profiles went 97-98M to
93M each. **The default profile's own `.archive/` was not touched** — it is
janne's retired-skill history and remains at 4.3M / 53 entries.

## Reverting

**The durable revert path is this card's own copy, not a config backup.**
`~/.hermes/profiles/backend-worker/backups/t_8cd7f94d/<profile>.config.yaml.pre-t_8cd7f94d`
holds one full config per board profile, taken before the second edit
(39/33/31/30 entries for planner/backend-worker/frontend-worker/qa-judge). It is
a **sibling of** `backups/config/`, so Hermes's snapshot rotation never touches
it, and it is under `backups/` rather than `cache/scratch/`, which is pruned.

**Why this section names no file under `backups/config/`.** Hermes's config
writer snapshots on *every* save and keeps only `updates.backup_keep` (5) per
reason — `hermes_cli/config_backups.py` prunes with
`for stale in [dest, *existing][keep:]`. A snapshot filename therefore has a
shelf life measured in config saves, not in days. Two earlier revisions of this
file named such anchors: round 3 named four filenames that existed nowhere, and
round 4 replaced them with four that were correct on 2026-09-26 and had all
rotated out of existence by round 5 while this file still pointed at them. A
revert path built on that directory is not a revert path, so none is named here.

The snapshot directory is still *evidence*, not an anchor: the newest snapshot in
a profile's `backups/config/` is byte-identical to the current config, so copying
it back is a **no-op**.

**The pre-first-edit state survives in the untouched default profile.** The four
profiles began from an identical 33-entry deny-list, of which 20 entries named
skills that are no longer installed. `~/.hermes/config.yaml` was never edited by
this card (the default profile is out of scope) and still holds that same
33-entry list, so it is a durable copy of the pre-first-edit state that no backup
rotation can destroy. To recover it, read `skills.disabled` from
`~/.hermes/config.yaml` and write it to a profile.

```bash
# Verify an anchor BEFORE relying on it. Testing existence first is the whole
# point: `cmp -s <missing> <current> && echo STOP || echo passed` prints
# "guard passed" and exits 0, because cmp exits 2 on a missing file and the
# `||` branch swallows it.
anchor=~/.hermes/profiles/backend-worker/backups/t_8cd7f94d/planner.config.yaml.pre-t_8cd7f94d
current=~/.hermes/profiles/planner/config.yaml
[ -f "$anchor" ] || { echo "MISSING: $anchor"; exit 1; }
cmp -s "$anchor" "$current" \
  && echo "STOP: that is the current config, not the pre-edit state" \
  || echo "guard passed: $anchor is a real revert for planner"
```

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
