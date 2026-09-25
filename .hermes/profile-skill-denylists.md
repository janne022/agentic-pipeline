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

| profile | installed | denied | enabled (was) |
|---|---|---|---|
| planner | 96 | 39 | **57** (84) |
| backend-worker | 95 | 33 | **62** (83) |
| frontend-worker | 97 | 31 | **66** (85) |
| qa-judge | 95 | 30 | **65** (83) |
| default (untouched) | 88 | 13 | 75 |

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

### Constraint honored

No skill named in a pinned `skills=[...]` on a non-archived card is denied in
any profile. Pinned across the live board: `pipeline-worker`, `pipeline-intake`,
`gatekeeper`, `repo-graph`, `doc-index`, `frontend-ux`, `claim-integrity`,
`code-graph-navigation-systems`, `dependency-adoption`, `gh-stack`,
`github-pr-workflow`, `hermes-agent-skill-authoring`,
`hermes-plugin-development`, `mcp-server-development`, `systematic-debugging`,
`test-driven-development`. `scripts/audit-profile-skills.sh` fails if that
ever stops being true.

## Archive cleanup

The 4.3M `.archive/` duplicate inside each profile was removed
(`skills/.archive`, byte-identical to the default's). Profiles went 97-98M to
93M each. **The default profile's own `.archive/` was not touched** — it is
janne's retired-skill history and remains at 4.3M / 53 entries.

## Reverting

Per-profile pre-edit `config.yaml` copies were saved before the edit. To
restore one profile, copy its saved file back over
`~/.hermes/profiles/<name>/config.yaml`. The deny-lists in this file are the
complete post-edit state, so the change is reconstructible from the repository
alone even if the profile copies are gone.

## Re-checking

```bash
bash scripts/sync-skills.sh --check     # repo skills vs installed copies
bash scripts/audit-profile-skills.sh    # counts, stale entries, identical lists, pinned skills
```

Both exit `0` on this host. The audit exits `1` on a finding (a pinned skill
denied, or two profiles sharing a byte-identical deny-list) and `2` on a bad
invocation, so "green" can never mean "found nothing to check".
