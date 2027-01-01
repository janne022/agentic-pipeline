# Working in agentic-pipeline with Claude Code

Claude Code sessions here work under the same pipeline: the
guard hook, the gates and the role split are enforced or expected, not
optional.

Guidance, not a rule: read [`NORTH-STAR.md`](NORTH-STAR.md) first. It says what the pipeline is for
and which changes are worth making: close the loop, make station defects
traceable, move checks to where defects start, remove rules that never fire.

## What is wired in (`.claude/`, `.mcp.json`)

- **Guard hook** (`PreToolUse` on shell, write and agent-spawn tools,
  `.claude/settings.json`) is the installed guard,
  `python -m agentic_pipeline.guard_hook`, in checkout mode (`APIPE_HOME` is the
  main checkout): a guard change in a worktree is enforced only after
  merge, pull and `uv sync` there. An unset `APIPE_HOME` blocks every call;
  restart sessions after pulling a settings change. Internals: "The guard" in
  `docs/install-claude.md`. Rules: `plugins/pipeline-guard`, plus the main-thread
  fence: the main session may not Write/Edit in the work tree
  (subagents may), so it delegates. The rules:
  - no push to `main`/`master`, and no push without an explicit refspec. Any
    `git ... push` in the command text counts, even in a script or a commit/PR
    message. Guidance, not a rule: to mention one, write the message to a file
    and pass `-F <file>`, under `.apipe/scratch/` (git-ignored) or in the
    session scratchpad, not in the work tree root or `.worktrees/`;
  - no git command aimed outside the session's workspace;
  - no destructive database command on a name that is not test/CI-only;
  - no hand writes to an installed profile's skill copies;
  - no writes to the files that configure the guard (`.claude/settings.json`,
    `.claude/settings.local.json`, `.mcp.json`, `.claude/hooks/**`,
    `.claude/agents/**`) that it can recognise (a pattern guard, not a
    sandbox: "The guard protects its own configuration" in
    `docs/install-claude.md`). Only the owner changes them, or `apipe install
    claude` outside the session; agents cannot;
  - no shell command over 256 KiB (refused; write large content with
    the Write tool or to a file);
  - no `sleep`/`Start-Sleep` polling (G-P): a background command notifies you.
    Shell `grep`, `rg`, `find`, `cat`, `head`, `sed -n` is allowed but gets a
    hint to use the Grep and Read tools.

  A push also runs the `secrets`, `g0-laziness` and `db-guard` diff gates
  through `uv run`; without `uv` on PATH the push is blocked.
  `PIPELINE_GUARD_DISABLE=1` is the deliberate bypass. A guard that cannot
  start or crashes blocks (exit 2).
- **Subagents** (`.claude/agents/`): `planner`, `researcher`, `spec-verifier`,
  `backend-worker`, `frontend-worker`, `qa-judge` (roles defined in #146).
- **Skills** (`.claude/skills/`) are built from `skills/` by
  `python scripts/sync_claude_skills.py`. Edit `skills/`, never the copies.
- **MCP**: `apipe` (approved on first use) gives read-only graph and decision
  queries. `apipe-dev` (dev-only) runs routine shell jobs and returns bounded
  summaries; how to use them is in each role file under
  `src/agentic_pipeline/agent_roles_data/`. It runs `git`, `gh`, `uv` and
  `wsl`, but writes neither tracked files nor GitHub.

## Design workflow

Guidance, not a rule: UI work follows `docs/design-workflow.md`: design is stored under `design/`
(plus `PRODUCT.md`, `DESIGN.md`) before React is built, and presentational
components stay separate from logic. impeccable and Emil Kowalski's skills are
vendored; do not edit them.

## How work moves

Core rules are in the "Pipeline rules" block below. Additions:

1. **Labels and tickets.** CI labels PRs (`docs/labels.md`).
   Guidance, not a rule: to hand over to a subagent, write a ticket and run
   `apipe ticket brief` (`docs/tickets.md`).
2. **PR body.** Gates `pr-checklist`, `decision-citation`; decisions:
   `.apipe/decisions.json`.
3. **Gates.** Vendored code is excluded from the diff gates only through the
   `vendored:` list: "Vendored code and the diff gates" in
   `docs/install-claude.md`. Never edit vendored files to add allow markers.
4. **Generated CI.** Use `PYTHONUTF8=1 uv run apipe ci-template --repo .`.
5. **Independent review.** Guidance, not a rule: a PR whose acceptance asks
   for it is not finished without one. `qa-judge` is told to stay read-only, but it has Bash; no
   sandbox enforces it. Post verdicts with `apipe findings comment`.
   - **Parallel reviews** (guidance, not rules). Review independent PRs concurrently. Workers and
     `qa-judge` run on Sonnet. The orchestrating session writes executable
     plans: files, functions, required behaviour, tests, verification commands.
6. **Scope** (guidance, not a rule). A rewrite of security-sensitive parsing such as the guard states
   its threat model and accepted gaps.
7. **Shallow stacks** (guidance, not a rule). Independent work must not wait behind an epic-sized base.
8. **CI** uses self-hosted WSL runners (`hermes-d-wsl-*`). `unit`,
   `pr-checklist` and `decision-citation` are required on `main`, and every
   pipeline job must pass. A green run counts only for the head SHA it ran on.
9. **Triage drafts.** Issues labelled `triage` are the owner's drafts: agents
   may expand, review and comment on them when asked, but never plan or
   implement them until the owner removes the label. `apipe ticket new`
   refuses such an issue. `uv run apipe labels work` lists pickable issues.
10. **Merge queue.** Guidance, not a rule: merge approved PRs in batches with
    `tools/merge_queue.py` (`docs/merge-queue.md`).

## Tests

- Full suite: `uv run pytest -q`. It takes about 25 minutes on Linux; the first
  graph index build alone about 9.
- Linux CI is authoritative. Some tests need bash/WSL and fail on plain
  Windows.
- Layers and forbidden imports are contracts in `[tool.apipe.architecture]` of
  `pyproject.toml`, checked by `tests/test_architecture.py` in the `unit` job.

<!-- apipe:claude-rules begin (managed by `apipe install claude`) -->
## Pipeline rules (Claude Code mode)

The guard hook (where active) and the gates (in CI) enforce the rules.
Nothing checks the guidance; follow it yourself.

### Rules

1. **Push.** Never push `main`/`master`, and never push without an explicit
   refspec.
2. **PR body.** It needs `## Requirements` and `## Acceptance`, and
   `## Decisions` citing each accepted decision (backticked key) whose scope
   the diff touches.

### Guidance

- **One change, one branch.** Work in a worktree (for example under
  `.worktrees/`). Push with `git push origin HEAD:refs/heads/<branch>` and
  open a PR. Never commit to `main`/`master` either.
- **PR body.** Write `none` under `## Decisions` if no decision applies.
- **Gates.** Run a gate locally with
  `APIPE_DIFF_SOURCE="refs/remotes/origin/<base>...HEAD" uv run --no-project --python 3.12 --with pyyaml==6.0.3 python -B .apipe/pipeline/run_gate.py <gate>`.
  An intentional finding gets a reviewed inline marker such as
  `# g0:allow:secrets <ref>`; do not weaken a gate.
- **Generated CI.** Edit `.apipe/pipeline.yaml`, then regenerate
  `.github/workflows/pipeline.yml` with `apipe ci-template --repo .`. Never
  hand-edit the generated file.
- **Independent review.** The agent that wrote a change does not approve it.
  Before merge, run the `qa-judge` subagent on the PR's exact head SHA; it
  never writes to GitHub, the requesting session posts the verdict.
  - **Merge bar.** A finding blocks only if it is a regression against the
    base branch or breaks a guarantee the PR itself states. Anything else
    becomes a follow-up issue and the reviewer approves.
  - **Round limit.** At most 3 review rounds per PR. If round 3 still
    requests changes, stop and put the remaining findings to the owner.
- **Scope.** One concern per PR. Keep refactors of security-sensitive code
  separate from features.
- **Acceptance items must be checkable:** a command, a test or an observable
  result. Open-ended investigation goes in a follow-up issue.
- **Shallow stacks.** Base a PR on the default branch unless it truly needs
  another unmerged PR.
- **Use the code graph and decision tools.** The `apipe` MCP server is
  read-only. Before changing or reviewing a symbol, use `graph_definition` to
  locate it and `graph_references` / `graph_neighbors` to find its callers
  and dependents; use `graph_imports` for module dependencies. Before writing
  a PR's `## Decisions`, check `decisions_list` / `decisions_get` for accepted
  decisions whose scope the diff touches. If a tool reports no snapshot, say
  so and fall back to Grep (`apipe graph build --repo .` builds one).
<!-- apipe:claude-rules end -->
