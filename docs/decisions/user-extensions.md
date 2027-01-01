---
key: user-extensions
status: accepted
decided_by: janne
decided_at: 2026-11-21
scope: src/agentic_pipeline/**
supersedes: none
evidence:
  - "Owner request in the agentic-pipeline project, 2026-11-21: users can modify, add, remove or change how their own repo's pipeline works, beyond configuration (own steps, other agents)"
  - "Owner chose 'Go, as designed' on the extensibility design (open line on a closed spine), 2026-11-21"
  - "Owner decision 2026-12-23 (#829): 'I would ideally want to have a setting that is okay with auto merging. And I would want that on for me.' Amends 'the belt never merges'."
  - "Owner decision 2026-12-23 (#829) on what such a merge leaves to the owner: 'Config, but default yes. Maybe files/paths in config decide?'"
enforced_by:
  - test:tests/v2/test_belt_auto_merge.py::test_setting_off_runs_no_merge_command
  - test:tests/test_extensions.py::test_unknown_flow_key_is_refused
  - test:tests/test_extension_enforcement.py::test_unreadable_manifest_fails_closed
---

# User extensions: an open line on a closed spine

## Decision

A repository can reshape its own pipeline without forking agentic-pipeline. It
declares extensions in `.apipe/pipeline.yaml` (with bodies under
`.apipe/roles/`, `.apipe/steps/` and `.apipe/extensions/`): custom gates,
added, overridden or removed agent roles, routing rules, steps at named hook
points of `apipe run`, replacement station adapters (ports), and Python
extensions through a small stable API. See `docs/extending.md`.

Every part of the line is one of:

- **spine**: may be added to, never removed or weakened. The guard hook, the
  six generic gates (`g0-laziness`, `secrets`, `db-guard`, `pr-checklist`,
  `supply-chain`, `decision-citation`), independent review (at least one
  read-only reviewer-slot role, never also an implementer), at least one
  read-only verifier-slot role, the frozen harness, and approvals, verdicts and
  merge authority (GitHub; the belt merges only through the controller's release
  step, and only when the owner's setting allows it).
- **builtin**: a default the pipeline ships (worker roles, routing, declared
  gates, ports, labels). A repo may change, replace or remove it.
- **user**: anything the repo adds.

The loader fails closed: an unknown key, hook, slot, role, module or API
version is a configuration error (exit 2), never a silent skip. A section that
is declared but not yet wired into the line is reported as `not wired`, and a
declared custom gate makes `apipe check` refuse until gates can run, so a
required check is never skipped quietly.

Changes to a repo's extensions are changes to the line itself: they are
frozen with the acceptance harness and need the owner's approval (phase 2 of
the plan), because constraints an agent can write are only suggestions.

## Amendment, 23 December 2026 (#829)

Until this date the last clause of the spine read "the belt never merges". The
owner's words: "I would ideally want to have a setting that is okay with auto
merging. And I would want that on for me."

GitHub stays the merge authority. The belt has no merge command of its own: it
merges only through the controller's release step (`submit_release`, then
`verify_landing`), only when `release.auto_merge` is set in the manifest of the
controller's own root, and every check of that step holds. The setting is off by
default, and a repository extension cannot turn it on: a change to
`.apipe/pipeline.yaml` or to the other enforcement paths is merged by the owner.

On the same day the owner decided what else such a merge leaves to him: "Config,
but default yes. Maybe files/paths in config decide?" `release.owner_paths` lists
files and folders that only the owner merges. Without the key it is the agent
instructions (`CLAUDE.md`, `AGENTS.md`, `CLAUDE.local.md`, skills, commands); an
empty list turns it off; the fixed enforcement list stays fixed. It is read from
the controller's own root, never from the pull request.

On 1 January 2027 the owner decided on #849 that such a merge waits for the whole
test suite: "wait on the suite". With `release.full_suite`, `apipe run` merges
only after that workflow succeeded on the exact head; it starts the workflow and
has to be run again (README, "`apipe run` merging on its own").

## Consequences

- Extensions run with the pipeline's privileges, the same trust as gate
  commands today. That is acceptable only because they are owner-approved and
  frozen for the run they judge.
- Labels are information, never authority: no gate or approval reads a label
  as proof.
- `manifest.py` stays free of the extension loader, because it is vendored
  into CI with only pyyaml; it warns about extension sections and points at
  `apipe ext validate`.
