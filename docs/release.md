---
doc_id: release
kind: feature
title: "Releasing agentic-pipeline"
status: current
covers:
  - .github/workflows/release.yml
  - .github/workflows/cd.yml
  - scripts/release.py
file_hashes:
  - 13bcff4b246b .github/workflows/cd.yml
  - 132f2de0224a .github/workflows/release.yml
  - 4542b5599dda scripts/release.py
fingerprint: sha256:d0e27475d879dcff404291b6a4f1ba84a5d585eda358e4ba0c02c2361a76988b
---

# Releasing agentic-pipeline

Releases are GitHub releases built by `.github/workflows/release.yml`. That
workflow is hand-maintained (it is the station's own release, not a target
gate), so it is not produced by `apipe ci-template`.

## Flow

1. `python scripts/release.py bump <patch|minor|major>` on a branch. It runs
   `uv version --bump` (updating `pyproject.toml` and `uv.lock`) and prints the
   next steps. It also sets the two MCP `SERVER_VERSION` constants
   (`mcp_server.py`, `dev_mcp.py`) to the new version. It never commits to `main`.
   Patch notes for the release live in `docs/releases/v<version>.md`; write them in the bump PR.
2. Open a bump PR, get a `qa-judge` verdict on the head SHA, merge it.
3. On an up-to-date, clean `main`: `python scripts/release.py tag`. It refuses
   if the branch, tree or version is wrong or the tag exists, creates the
   annotated tag `v<version>`, and prints the command that pushes it.
4. Push the tag: `git push origin refs/tags/v<version>`.
5. The workflow publishes the release with `dist/*` and `SHA256SUMS`. It
   publishes generated notes, so afterwards set the patch notes with
   `gh release edit v<version> --notes-file docs/releases/v<version>.md`.

## What the workflow verifies

- The tag matches `^v[0-9]+\.[0-9]+\.[0-9]+$`.
- The tag equals `v` plus the `pyproject.toml` version at that commit.
- The tagged commit is an ancestor of `origin/main`.
- The `unit` check run on that commit concluded `success`.
- The wheel installs into a fresh venv, `apipe --help` runs and
  `import agentic_pipeline` works.
- The installed guard (`python -m agentic_pipeline.guard_hook` and
  `apipe-guard`) refuses a push to `main` and allows `ls`, with no checkout.
- `scripts/smoke_gate_wheel.sh` passes on the wheel (the gate entry used by a
  pinned `gate_source`).

Any failure stops the release before anything is published.

## Re-running

Run the `release` workflow from the Actions tab (`workflow_dispatch`) and give
the existing tag as `tag`. It is idempotent: if the release exists the assets
are re-uploaded with `--clobber`, otherwise the release is created.

## Versioning

Semantic versioning. Minor for new commands, rules or behaviour; patch for
fixes; major for breaking changes to the CLI or manifest formats.

## Dev builds on GHCR

`.github/workflows/cd.yml` (hand-maintained, like `release.yml`) publishes a
dev build of agentic-pipeline to GHCR after every green push to `main`.

What is published: the wheel, the sdist and `SHA256SUMS`, as one OCI artifact
(pushed with `oras`) at `ghcr.io/janne022/agentic-pipeline/agentic-pipeline`
(the lowercased `github.repository`).

Tags:

- `edge`: the newest build; moved only if the commit is still the tip of
  `origin/main`.
- `sha-<sha>`: the full 40-hex head SHA, always.
- `X.Y.Z.devN`: the `pyproject.toml` version plus `N` = `git rev-list --count HEAD`.

It runs only when the `pipeline` workflow completed with `success` on a push
to `main` of this repository, so it publishes only after the full suite is
green on that exact SHA. It never creates a `v*` tag or a GitHub release; those
stay with the release procedure above. After pushing, the job pulls the
artifact back and checks `SHA256SUMS`.

### Consuming a dev build

The package is private, so log in with a token that has `read:packages`:

```bash
oras login ghcr.io
oras pull ghcr.io/janne022/agentic-pipeline/agentic-pipeline:edge
uv tool install ./agentic_pipeline-*.whl
```
