# Working in agentic-pipeline with Claude Code

This repository is agentic-pipeline. Claude Code sessions here work under
the same pipeline: the guard hook, the gates and the role split below are
enforced or expected, not optional.

Read [`NORTH-STAR.md`](NORTH-STAR.md) first. It says what the pipeline is for
and which changes are worth making: close the loop, make station defects
traceable, move checks to where defects start, remove rules that never fire.

## What is wired in (`.claude/`, `.mcp.json`)

- **Guard hook** (`PreToolUse` on shell and write tools in
  `.claude/settings.json`) is the installed guard,
  `python -m agentic_pipeline.guard_hook`, in checkout mode: `APIPE_HOME` is
  the main checkout and the guard code is whatever that checkout's `.venv`
  runs, so a guard change made in a worktree is enforced only after merge,
  pull and `uv sync` in the main checkout. An unset `APIPE_HOME` blocks every
  call; restart sessions after pulling a settings change. It runs the rules
  from `plugins/pipeline-guard`, plus the main-thread fence: the main session
  may not Write/Edit inside the work tree (subagents may), so it delegates. The rules:
  - no push to `main`/`master`, and no push without an explicit refspec. Any
    `git ... push` anywhere in the command text counts, including inside a
    script passed to an interpreter or a commit/PR message. To mention such a
    push in a message, write the message to a file and pass `-F <file>`. Put
    message files under `.apipe/scratch/` of your worktree (git-ignored) or in
    the session scratchpad, never in the work tree root or `.worktrees/`;
  - no git command aimed outside the session's workspace;
  - no destructive database command against a name that is not test/CI-only;
  - no hand writes to an installed profile's skill copies;
  - no writes to the files that configure the guard (`.claude/settings.json`,
    `.claude/settings.local.json`, `.mcp.json`, `.claude/hooks/**`,
    `.claude/agents/**`) that it can recognise in tool calls and command text.
    It is a pattern guard, not a sandbox: see "The guard protects its own
    configuration" in `docs/install-claude.md` for what it misses. The owner
    changes these files, or `apipe install claude` run outside the session;
    agents here cannot;
  - no shell command over 256 KiB (it is refused rather than checked; write
    large content with the Write tool or to a file first).

  On `git push` it also runs the `secrets`, `g0-laziness` and `db-guard` diff
  gates against `origin/<base>...HEAD`, where the base is the PR base, else
  the manifest's `repo.default_branch`, else `origin/HEAD`, else `main`
  (override it with `APIPE_PUSH_BASE`). `PIPELINE_GUARD_DISABLE=1` is the deliberate bypass. The
  hook needs `uv` on `PATH`; without it, or if the guard cannot start or
  crashes, the hook command exits 2 and blocks (any status other than 0 or 2
  is mapped to 2, because Claude Code only blocks on 2).
- **Subagents** (`.claude/agents/`): `planner`, `researcher`, `spec-verifier`,
  `backend-worker`, `frontend-worker`, `qa-judge`. The canonical roles are
  defined in #146.
- **Skills** (`.claude/skills/`) are generated from `skills/` by
  `python scripts/sync_claude_skills.py`. Edit `skills/`, never the copies.
  Kanban-driven skills (`gatekeeper`, `pipeline-intake`, `pipeline-worker`)
  are not rendered.
- **MCP**: `apipe` (`uv run --project ${APIPE_HOME} apipe-mcp`, approved on first use) provides read-only graph and decision
  queries. `apipe-dev` (`uv run --project ${APIPE_HOME} apipe-dev-mcp`, dev-only) runs the routine
  shell jobs (WSL pytest, PR state, CI failure, gates, diff summary) and
  returns bounded summaries; see "Efficient tool use" below. It runs `git`,
  `gh`, `uv` and `wsl`, but writes neither tracked files nor GitHub.

## Design workflow

UI work follows `docs/design-workflow.md`: design is decided and stored under
`design/` (plus `PRODUCT.md`, `DESIGN.md`) before React is implemented, and
presentational components stay separate from logic. The `designer` subagent
runs phases 1-3; `frontend-worker` implements from the approved design. The
`penpot` MCP server (`.mcp.json`, needs `PENPOT_MCP_KEY` and an open Penpot tab)
connects to the local Penpot (`tools/penpot/up.sh`). impeccable (`skills/impeccable`,
with `impeccable-*` subagents and edit hooks) and Emil Kowalski's skills are
vendored; do not edit them.

## How work moves

1. **One change, one branch.** Work in a worktree under `.worktrees/`. Push
   with `git push origin HEAD:refs/heads/<branch>` and open a PR. Never commit
   to `main` directly. After opening a PR, run
   `uv run apipe labels apply --pr <n> --apply` (see `docs/labels.md`).
   For subagent handover, write a ticket and dispatch with `apipe ticket brief`;
   see `docs/tickets.md`.
2. **PR body.** It needs `## Requirements` and `## Acceptance` (the
   `pr-checklist` gate). It also needs `## Decisions`, citing each accepted
   decision in `.apipe/decisions.json` whose scope the diff touches, or `none`
   (the `decision-citation` gate).
3. **Gates.** To run any gate locally:

   ```bash
   APIPE_DIFF_SOURCE="refs/remotes/origin/<base>...HEAD" uv run --no-project --python 3.12 --with pyyaml==6.0.3 python -B .apipe/pipeline/run_gate.py <gate>
   ```

   An intentional finding gets a reviewed inline marker, for example
   `# g0:allow:secrets <ref>`. Do not weaken the gate.

   Third-party code that is vendored byte-for-byte is excluded from the
   `secrets`, `g0-laziness` and `db-guard` diff gates only by listing its
   directory under a top-level `vendored:` list in `.apipe/pipeline.yaml`
   (repo-relative POSIX directories; no globs, `..` or duplicates; matched by
   path component). Each listed directory must carry a `VENDORED.md` with
   `source: <https URL>` and `commit: <40-hex sha>` lines; a directory with
   changes and no valid `VENDORED.md` fails the gate. `VENDORED.md` itself is
   always scanned, and each gate prints a `note: <gate>: skipped <n> vendored
   file(s) under <dir>` line. Never edit vendored files to add allow markers.
4. **Generated CI.** Edit `.apipe/pipeline.yaml`, then run
   `PYTHONUTF8=1 uv run apipe ci-template --repo .` to regenerate
   `.github/workflows/pipeline.yml`. Never hand-edit the generated file.
5. **Independent review.** The agent that wrote a change does not approve it.
   Before merge, run the `qa-judge` subagent on the PR's exact head SHA.
   `qa-judge` never writes to GitHub; the session that requested the review
   posts the verdict on the PR. A PR whose acceptance asks for independent
   review is not finished without one. `qa-judge` is instructed to stay read-only, but
   it has Bash, so that is not enforced by a sandbox.
   - **Merge bar.** A finding blocks only if it is a regression against the
     PR's base branch, or it breaks a guarantee the PR itself states. Anything
     else, including pre-existing gaps, nice-to-haves and hardening ideas,
     becomes a follow-up issue, and the reviewer approves.
   - **Round limit.** At most 3 review rounds per PR. If round 3 still
     requests changes, stop and put the remaining findings to the owner.
   - **Parallel reviews.** Review independent PRs concurrently. Workers and
     `qa-judge` run on Sonnet. The orchestrating session writes plans concrete
     enough to execute: files, functions, required behaviour, tests and
     verification commands.
6. **Scope.** One concern per PR. Keep refactors, especially rewrites of
   security-sensitive parsing such as the guard, separate from features. Such
   a rewrite states its threat model and the gaps it accepts.
7. **Acceptance items must be checkable.** Each `## Acceptance` item is a
   command, a test or an observable result. Open-ended investigation
   ("compare with X", "assess Y") goes in a follow-up issue, not in the
   checklist that gates the merge.
8. **Shallow stacks.** Base a PR on `main` unless it truly needs another
   unmerged PR. Do not let independent work wait behind an epic-sized base.
9. **CI** runs on self-hosted runners (`hermes-d-wsl-*`, WSL on a
   self-hosted Windows machine). Only `unit` is a required check on `main`, but every pipeline job
   must pass. A green run counts only for the head SHA it ran on.
10. **Triage drafts.** Issues labelled `triage` are the owner's drafts: agents
    may expand, review and comment on them when asked, but never plan or
    implement them as work until the owner removes the label.
    `uv run apipe labels work` lists the pickable issues.

## Tests

- Full suite: `uv run pytest -q`. It takes about 25 minutes on Linux. The first
  graph index build alone takes about 9 minutes.
- Linux CI is authoritative. Some tests depend on bash/WSL and fail on a plain
  Windows host.

## Efficient tool use

Output you read is context you pay for. A mining pass over 28 subagent
transcripts (1,547 tool calls) found most of it spent on the habits below.

- **Search with the Grep tool, not shell `grep`/`find`.** It is ripgrep: use
  `output_mode: "content"` with `-C` and `head_limit`, or `files_with_matches`.
  Then Read the lines you need with `offset`/`limit`. No `grep -n -A40` dumps,
  no `sed -n`/`cat`/`head` to read a file. (Seen: 216 shell grep/find calls
  against 2 Grep-tool uses; 110 `grep -A40`-style dumps.)
- **Edit files with the Edit tool**, not a python heredoc doing a string
  replace. (Seen: 86 heredoc edits.)
- **Never poll.** No `sleep` loops, no `tail` of a task's `.output` file: a
  background command notifies you when it finishes. (Seen: 70 polls.)
- **Use the `apipe-dev` MCP tools before raw `gh`/`wsl` commands.** Each
  returns a bounded summary (about 4 KB; raise `max_bytes` if you must):
  - `wsl_pytest(worktree, args)`: pytest in the `hermes-runner` distro on a
    snapshot of the worktree; counts, failing ids, traceback tails. Not
    `wsl ... pytest | tail`.
  - `pr_state(worktree, pr)`: head/base, local HEAD match, mergeability,
    required and other checks, acceptance tick counts, last qa-judge verdict.
  - `ci_failure(worktree, pr_or_run)`: failed jobs with only the pytest
    summary, failure tails and gate findings. Not `gh run view --log-failed`.
  - `run_gates(worktree, base, pr=...)`: every diff gate; passes by name,
    findings only for the rest.
  - `diff_summary(worktree, base)`: `--stat` plus hunk headers per file; then
    Read just the hunks you need.

<!-- apipe:claude-rules begin (managed by `apipe install claude`) -->
## Pipeline rules (Claude Code mode)

The guard hook and the gates enforce parts of this; the rest is expected.

1. **One change, one branch.** Work in a worktree (for example under
   `.worktrees/`). Push with `git push origin HEAD:refs/heads/<branch>` and
   open a PR. Never commit to or push `main`/`master`, and never push without
   an explicit refspec.
2. **PR body.** It needs `## Requirements` and `## Acceptance`, and
   `## Decisions` citing each accepted decision (backticked key) whose scope
   the diff touches, or `none`.
3. **Gates.** Run a gate locally with
   `APIPE_DIFF_SOURCE="refs/remotes/origin/<base>...HEAD" uv run --no-project --python 3.12 --with pyyaml==6.0.3 python -B .apipe/pipeline/run_gate.py <gate>`.
   An intentional finding gets a reviewed inline marker such as
   `# g0:allow:secrets <ref>`; do not weaken a gate.
4. **Generated CI.** Edit `.apipe/pipeline.yaml`, then regenerate
   `.github/workflows/pipeline.yml` with `apipe ci-template --repo .`. Never
   hand-edit the generated file.
5. **Independent review.** The agent that wrote a change does not approve it.
   Before merge, run the `qa-judge` subagent on the PR's exact head SHA; it
   never writes to GitHub, the requesting session posts the verdict.
   - **Merge bar.** A finding blocks only if it is a regression against the
     base branch or breaks a guarantee the PR itself states. Anything else
     becomes a follow-up issue and the reviewer approves.
   - **Round limit.** At most 3 review rounds per PR. If round 3 still
     requests changes, stop and put the remaining findings to the owner.
6. **Scope.** One concern per PR. Keep refactors of security-sensitive code
   separate from features.
7. **Acceptance items must be checkable:** a command, a test or an observable
   result. Open-ended investigation goes in a follow-up issue.
8. **Shallow stacks.** Base a PR on the default branch unless it truly needs
   another unmerged PR.
9. **Use the code graph and decision tools.** The `apipe` MCP server is
   read-only. Before changing or reviewing a symbol, use `graph_definition` to
   locate it and `graph_references` / `graph_neighbors` to find its callers
   and dependents; use `graph_imports` for module dependencies. Before writing
   a PR's `## Decisions`, check `decisions_list` / `decisions_get` for accepted
   decisions whose scope the diff touches. If a tool reports no snapshot, say
   so and fall back to Grep (`apipe graph build --repo .` builds one).
<!-- apipe:claude-rules end -->
