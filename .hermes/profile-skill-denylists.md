# Role-differentiated skill deny-lists for the board profiles

Recorded by kanban card `t_8cd7f94d` (2026-09-26). This is the reversible
record of an edit made **in place** to janne's live profile installs, which live
at `~/.hermes/profiles/<name>/config.yaml` and are not in this repository.

Snapshot reconciled by `t_b419036a` on 2026-10-12 after the attended operator
removed only `chashack-admin` from all four board profiles' `skills.disabled`,
with explicit user authorization. This repository change records that applied
edit; it makes no profile or default-config writes.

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

All 20 stale entries were pruned in the original edit (2026-09-26 audit: 0 stale).
The 2026-10-12 read-only audit finds two configured but no longer installed names
in each board profile: `pantry-meal-planner` and `swedish-grocery-apis`. They remain
in the recorded lists; no further config cleanup is authorized by this snapshot.

| profile | denied | enabled |
|---|---|---|
| planner | 34 | 62 |
| backend-worker | 31 | 64 |
| frontend-worker | 29 | 67 |
| qa-judge | 28 | 66 |
| default (untouched) | 13 | 75 |

The `denied` column counts configured entries and matches each profile's list
below, including stale names. Board-profile `enabled` counts were remeasured
on 2026-10-17 after enabling a pinned skill; the untouched default row
retains its 2026-09-26 snapshot.
**Live counts move as skills are installed**, so
re-derive them with `scripts/audit-profile-skills.sh` (it prints LIVE, DENIED,
ENABLED per profile) rather than trusting this table.

The original enabled counts were confirmed against the runtime itself
(`tools.skills_tool._find_all_skills`), not only against the audit script.

### Why the lists differ

All 34 denied names split into **28 common to all four** and **6 that only some
deny**, and every one of the 6 is a role judgment rather than a stale entry.
The sets below are the ones the four `### <profile>` lists in this file
actually hold; `tests/test_profile_skill_audit.py` derives them from those lists
and fails if this prose and they disagree.

- **Common to all four** (in addition to the 13 the profiles inherited): 15
  further configured names, denied by every board role when installed. Eight are
  the project-specific and personal-assistant skills — `pantry-meal-planner`,
  `product-price-monitor`, `swedish-grocery-apis`,
  `aspire-azure-deployment`, `aspire-polyglot`, `huggingface-hub`, `llama-cpp`,
  `petdex` — and seven more: `smart-migrator`, `weekly-review-planning`,
  `document-to-action-items`, `evaluating-llms-harness`, `jupyter-live-kernel`,
  `segment-anything-model`, `serving-llms-vllm`. These remain role-specific exclusions;
  the stale names remain configured, not installed denials.
- **planner** denies three more that no other profile denies:
  `dead-code-removal`, `dogfood` and `simplify-code`. It plans and reviews; it
  does not run cleanup passes or exploratory QA against a live app.
- **impeccable stays enabled for every profile**, planner included, because
  design thinking applies when planning a UI feature and not only when
  implementing one. `frontend-ux` and `shadcn` are enabled everywhere for the
  same reason: a board profile reviews UI diffs, not only authors them.
- **qa-judge vs backend-worker** differ on three names, all denied by the
  backend worker and not by the reviewer: `design-md`, `excalidraw`,
  `popular-web-designs`. The reviewer judges a UI diff against real design
  systems, so it keeps the reference and UI-capture skills; the backend worker
  implements a service.
- **frontend-worker** is the only role that authors UI, so it keeps the whole
  creative cluster. It denies `excalidraw` (as planner and backend-worker do)
  but keeps `design-md` and `popular-web-designs`, which the other two deny.

Two earlier revisions of this section were wrong, in ways the lists contradict:
it named `web-ui-screenshots` as denied by planner (no profile denies it — a
non-archived card pins it), and it called `design-md` planner-only while the
next bullet claimed qa-judge and backend-worker differed on it, which is only
true because backend-worker denies it too.

### planner — 34 entries

```yaml
skills:
  disabled:
    - aspire-azure-deployment
    - aspire-polyglot
    - audiocraft-audio-generation
    - competitor-news-monitor
    - dead-code-removal
    - design-md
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

### backend-worker — 31 entries

```yaml
skills:
  disabled:
    - aspire-azure-deployment
    - aspire-polyglot
    - audiocraft-audio-generation
    - competitor-news-monitor
    - design-md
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

### frontend-worker — 29 entries

```yaml
skills:
  disabled:
    - aspire-azure-deployment
    - aspire-polyglot
    - audiocraft-audio-generation
    - competitor-news-monitor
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

### qa-judge — 28 entries

```yaml
skills:
  disabled:
    - aspire-azure-deployment
    - aspire-polyglot
    - audiocraft-audio-generation
    - competitor-news-monitor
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
nothing. Measured across the live boards on 2026-10-17, **28** skills are pinned
on non-archived cards (`acceptance-criterion-design`, `chashack-admin`, `claim-integrity`,
`code-graph-navigation-systems`, `data-intensive-design`,
`deliberative-recommendation`, `dependency-adoption`, `discord-bot-ts`,
`frontend-polish`, `frontend-ux`, `gatekeeper`, `gh-stack`, `github-pr-workflow`,
`hermes-agent`, `hermes-kanban-operations`,
`hermes-agent-skill-authoring`, `hermes-plugin-development`, `impeccable`,
`incoming-pr-review`, `mcp-server-development`, `multi-tenant-hardening`, `pipeline-intake`,
`pipeline-worker`, `repo-graph`, `stale-toolchain-verification`,
`systematic-debugging`, `test-driven-development`, `two-tier-migration-design`).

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

This constraint changed the lists three times. The first pass denied `shadcn` and
`web-ui-screenshots` for planner; `t_90df224d` on the smart-migrator board pins
both, so they are now **enabled** for planner — 39 entries down to 37. The
`frontend-polish` fix took it to 36. The attended 2026-10-12 `chashack-admin`
removal took planner to **35**, and removed one entry from each other board
profile. The 2026-10-17 `discord-bot-ts` pin on todo card
`t_4da6d35d` required enabling that skill for every board profile; planner
now denies **34**. The lists and summary table above record the applied result.

## Archive cleanup

The 4.3M `.archive/` duplicate inside each profile was removed
(`skills/.archive`, byte-identical to the default's). Profiles went 97-98M to
93M each. **The default profile's own `.archive/` was not touched** — it is
janne's retired-skill history and remains at 4.3M / 53 entries.

## Reverting

The 2026-10-17 pin reconciliation has full profile-config backups at
`~/.hermes/backups/pipeline-pin-20261017T225530Z/`. Those four copies
precede only the one-skill enablement; compare and restore deliberately, not
as a substitute for the board pin constraint.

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

### What `sync-skills.sh --check` reports, and whose drift it is

**Current measurement:** at candidate head
`2e65627a502944727e437bbec2c6a28e71479cae`, attended
`bash scripts/sync-skills.sh --check --ref HEAD` exits 1: **12 DRIFT lines**,
`gatekeeper` x4, `pipeline-intake` x4 and `pipeline-worker` x4, across
backend-worker, frontend-worker, planner and qa-judge. The other 27 declared
copies match. AC1/A3 therefore retain an install gap, owned by the **default
attended operator** after merge; no installation is claimed or authorized by
this record correction. Repeat the check at the actual merge head.

**Historical measurement:** at `9e49fee1f7`, the same check exited 0 and every
declared copy matched. That clean snapshot is not the current measurement.

The historical measurements below are superseded snapshots, not current
blockers. What this card's own diff does **not** touch is `skills/`: its
three files are the audit script, its tests and this record.

At head `b940b54` the check reports **9** DRIFT lines — `frontend-ux` x3,
`pipeline-intake` x3, `pipeline-worker` x3 — while the same check against
`origin/main` itself reports **3**, all `gatekeeper`. Both directions were
measured, not inferred:

| at | DRIFT lines | direction | whose |
|---|---|---|---|
| branch `b940b54` | 9 (`frontend-ux`, `pipeline-intake`, `pipeline-worker`) | the branch is 22 commits behind `main`, and `main` moved all three `skills/` trees after the branch point, so the branch carries the **older** copy while the **live install matches `origin/main`** | branch staleness |
| `origin/main` (`34497e0`) | 3 (`gatekeeper`) | the live install predates `main`'s `34497e0` commit, which moved `skills/gatekeeper` | a `main`-side install gap |

**Neither set is this card's regression, and neither is fixed by running the
install from the pre-rebase head `b39007c`** — at `b39007c` that would overwrite
three *newer* live skills with that head's older copies and undo `t_be0c5375`
board-wide. The rebase (card `t_14b3c5ec`) inverted the sides: the 9
branch-staleness lines are cleared at `ea7d81b`, and the branch carries `main`'s
own `skills/` tree (`git diff 34497e0 ea7d81b -- skills/` is empty), so an
install run from the rebased head would **repair** the 3 `gatekeeper` lines
rather than overwrite anything. The remaining 3 are a `main`-side install gap
that needs its own owner and must not be re-attributed to this PR. **Re-run
`--check` at whatever head actually merges**: this table was re-measured at
`ea7d81b`, and a later rebase that does not clear the 3 is a new finding.

**The drift this card WAS opened for is genuinely fixed**: at the branch head
measured above (`b940b54`), all three `gatekeeper ->` destinations that the card
named as DRIFT now report `ok`. That claim is scoped to that ref on purpose. The
row above attributes the 3 `gatekeeper` DRIFT lines to `origin/main` instead,
and it is the ref they still show on — the live install matches this branch's
copy, which `main`'s `34497e0` has since moved. Running the install from `main`
would repair it, and that is a `main`-side install gap with its own owner, not
part of this PR.