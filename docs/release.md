# Releasing hermes-pipeline

Releases are GitHub releases built by `.github/workflows/release.yml`. That
workflow is hand-maintained (it is the station's own release, not a target
gate), so it is not produced by `hpipe ci-template`.

## Flow

1. `python scripts/release.py bump <patch|minor|major>` on a branch. It runs
   `uv version --bump` (updating `pyproject.toml` and `uv.lock`) and prints the
   next steps. It never commits to `main`.
2. Open a bump PR, get a `qa-judge` verdict on the head SHA, merge it.
3. On an up-to-date, clean `main`: `python scripts/release.py tag`. It refuses
   if the branch, tree or version is wrong or the tag exists, creates the
   annotated tag `v<version>`, and prints the command that pushes it.
4. Push the tag: `git push origin refs/tags/v<version>`.
5. The workflow publishes the release with `dist/*` and `SHA256SUMS`.

## What the workflow verifies

- The tag matches `^v[0-9]+\.[0-9]+\.[0-9]+$`.
- The tag equals `v` plus the `pyproject.toml` version at that commit.
- The tagged commit is an ancestor of `origin/main`.
- The `unit` check run on that commit concluded `success`.
- The wheel installs into a fresh venv, `hpipe --help` runs and
  `import hermes_pipeline` works.

Any failure stops the release before anything is published.

## Re-running

Run the `release` workflow from the Actions tab (`workflow_dispatch`) and give
the existing tag as `tag`. It is idempotent: if the release exists the assets
are re-uploaded with `--clobber`, otherwise the release is created.

## Versioning

Semantic versioning. Minor for new commands, rules or behaviour; patch for
fixes; major for breaking changes to the CLI or manifest formats.
