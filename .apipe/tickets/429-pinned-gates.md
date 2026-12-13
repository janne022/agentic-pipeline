# Ticket 429-pinned-gates: Pinned gates: no vendored fallback, verified wheel runs, release smoke

issue: #429
branch: claude/429-pinned-gates

## Goal
A repository that pins its gates to a release never runs gate code from the PR's own tree in the push hook, the verified wheel is the one that runs, and release mode is smoke-tested with a real release (#429).

## Requirements
1. Fallback downgrade: if the manifest cannot be loaded, `guard_adapter.push_gate_failures` must not fall back to the vendored runner (`.apipe/pipeline/run_gate.py`) when the manifest's raw text pins a release (`gate_source:` with `mode: release`, read by a small tolerant text check, not the full loader); the hook blocks with a message naming the manifest error. Without such a pin the fallback stays as on `main`.
2. TOCTOU on the wheel cache: the wheel whose sha256 was verified is the bytes that run: copy the verified bytes into a private temp directory (0700 on POSIX; a fresh `tempfile.mkdtemp` on Windows) and run them from there, or verify again immediately before use and run from a private copy. A cache directory that is a symlink or shared is handled.
3. Smoke: a step in `.github/workflows/release.yml` (hand-maintained, not generated) that, after the wheel is built and before publishing, runs the built wheel's gate entry (`uvx --from <the built wheel> apipe gate secrets`, or the current command name) on a scratch repository with a clean diff and with a planted finding, expecting pass and fail. Plus a CI-independent test of the same with a locally built wheel if it runs in under 60 s; otherwise state why not.
4. Names: the issue predates the rename; use `.apipe/` and `apipe` throughout.

## Acceptance
- [ ] A test: release-pinned repo with a leftover vendored copy and an invalid manifest; the hook blocks and does not run the vendored gates (fails on `main`).
- [ ] A test: the cached wheel is swapped after verification; the swapped file never runs (fails on `main`).
- [ ] The release workflow smoke step, shown green in a `workflow_dispatch` run is not possible before a release: instead the step's script is run locally against a built wheel and its output is in the PR body.

## Files
- src/agentic_pipeline/guard_adapter.py (`push_gate_failures` and the release-mode runner it calls; find it), the module that fetches and verifies the wheel, .github/workflows/release.yml, tests

## Out of scope
`guard_plugin.py` (PR #590), other guard rules, the gate code itself.

## Decisions
- Run the decision-citation gate and cite whatever it names.
