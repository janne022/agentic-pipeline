# Rollout and rollback

Staged rollout of the portable lifecycle across harnesses. Check what each
harness actually supports first:

```bash
hpipe capabilities           # or --json; reads the table in portable-lifecycle-contract.md
```

Only a harness/capability reported `supported` may be relied on. `unverified`
means no evidence yet and `unsupported` means the boundary is not provided;
both fail closed.

Status marks: **verified** has deterministic test evidence in the repo;
**untested** has not been exercised end to end.

## Stages

1. **Disposable repo, deterministic only (verified).** Run the shared tests
   (`uv run pytest -q`; Linux CI is authoritative) and
   `hpipe check --all` on the target repository.
2. **Install gates and CI (verified for generation, untested per repo).**
   `hpipe init --repo .`, edit `.hermes/pipeline.yaml`, then
   `hpipe ci-template --repo .`. Review the generated workflow before commit.
3. **Controller and board on a scratch database (verified by unit tests,
   untested with a real team).** `hpipe board --init-db <scratch.db>`; see
   `docs/board.md`.
4. **One harness, disposable end-to-end lifecycle (untested).** Intake through
   delegated implementation, exact-head CI, independent review and
   board-visible completion, per "Required conformance evidence" in the
   contract. No harness has a recorded run of this yet.
5. **Second and third harness (untested).** Repeat stage 4 only for harnesses
   whose relevant capabilities are `supported`.
6. **Production repositories (untested).** One repository at a time, with the
   gates in report mode before enforcing.

Do not advance a stage while a required check is red on the exact head SHA.

## Rollback

- **Gates / CI:** revert the commit that changed `.hermes/pipeline.yaml` and
  the generated `.github/workflows/pipeline.yml` together (regenerate with
  `hpipe ci-template --repo .`; never hand-edit). Untested on a live repo.
- **Board:** stop the process; the database is unchanged by stopping. To roll
  back data, restore a copy of the controller database taken before the stage.
  The pipeline takes no automatic backup.
- **Harness delegation:** stop using the harness for delegated runs; work held
  by the controller stays held and is recovered through the controller
  (contract: "Durable waits and recovery"). Untested end to end.
- **Skills/plugins in profiles:** revert the repo change and re-run the sync
  described in the README; installed copies are output, never edited by hand.

## Worktree hygiene

```bash
hpipe worktrees [--repo PATH] [--base main] [--no-fetch] [--prune] [--json]
```

Lists every non-main worktree of the repo (also when run from inside one) with
branch, head and a status: `merged` (head is a proper ancestor of `origin/<base>`, or
`gh pr view` says the PR is merged; a missing `gh` counts as unknown),
`dirty` (uncommitted or untracked changes; wins over merged), `prunable` (git
reports the directory gone) or `active`. `--prune` removes only `merged` and
`prunable` ones with `git worktree remove` (never `--force`), then
`git branch -d`; a refused branch delete is reported and the branch kept. The
main checkout, dirty or active worktrees and the current working directory are
never touched. Worktrees nested inside another worktree are reported as warnings.

Without `--prune`, the one side effect is `git fetch origin <base>`; `--no-fetch`
skips it. A branch whose head equals the `origin/<base>` tip (for example a
fresh branch) counts as merged only when `gh` reports its PR MERGED; with no
`gh` it stays `active`. For a prunable entry whose directory is gone, if
`git worktree remove` fails, `--prune` falls back to `git worktree prune`,
which drops every worktree entry whose directory is missing, not only the
listed ones.
