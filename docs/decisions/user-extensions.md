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
enforced_by:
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
  merge authority (GitHub; the belt never merges).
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

## Consequences

- Extensions run with the pipeline's privileges, the same trust as gate
  commands today. That is acceptable only because they are owner-approved and
  frozen for the run they judge.
- Labels are information, never authority: no gate or approval reads a label
  as proof.
- `manifest.py` stays free of the extension loader, because it is vendored
  into CI with only pyyaml; it warns about extension sections and points at
  `apipe ext validate`.
