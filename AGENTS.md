# Working in agentic-pipeline with Claude Code

Guidance, not a rule: read [`NORTH-STAR.md`](NORTH-STAR.md) first. It says which changes are worth making.

## In this repository

- The main session does not edit files in the work tree; it delegates to subagents.
- Any `git ... push` in a command's text counts as a push, even inside a commit or PR message. To mention one, put the message in a file under `.apipe/scratch/` or the session scratchpad and pass `-F <file>`.
- Without `uv` on PATH, a push is blocked.
- Edit `skills/`, never the copies in `.claude/skills/`; then run `python scripts/sync_claude_skills.py`.
- Vendored code is excluded from the diff gates only through the `vendored:` list (`docs/install-claude.md`). Never edit vendored files, also not to add allow markers.
- Here, regenerate CI with `PYTHONUTF8=1 uv run apipe ci-template --repo .`.
- PR body rules are in "Pipeline rules" below. The decision records are in `.apipe/decisions.json`.
- CI uses self-hosted WSL runners (`hermes-d-wsl-*`). Every pipeline job must pass: all ten are required on `main`. A green run counts only for the head SHA it ran on.
- Issues labelled `triage` are the owner's drafts: agents may expand, review and comment on them when asked, but never plan or implement them until the owner removes the label. `uv run apipe labels work` lists pickable issues.

## Guidance

- The guard hook refuses some commands and says why; do not work around it (`docs/install-claude.md`).
- UI work follows `docs/design-workflow.md`: design under `design/` comes before React.
- To hand over to a subagent, write a ticket and run `apipe ticket brief` (`docs/tickets.md`).
- Prefer the `apipe-dev` MCP tools for routine `git`, `gh` and test jobs.
- Post review verdicts with `apipe findings comment`. Review independent PRs concurrently. Workers and `qa-judge` run on Sonnet. The orchestrating session writes executable plans: files, functions, behaviour, tests, verification commands.
- A rewrite of security-sensitive parsing, such as the guard, states its threat model and accepted gaps.

## Tests

- Full suite: `uv run pytest -q`, about 25 minutes on Linux.
- Linux CI is authoritative. Some tests need bash/WSL and fail on plain Windows.
- Import contracts are in `[tool.apipe.architecture]` of `pyproject.toml`, checked in the `unit` job (`docs/architecture-contracts.md`).

More: the hook, roles and MCP servers `docs/install-claude.md`, PR labels `docs/labels.md`, batched merges `docs/merge-queue.md`.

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
- **Issues.** Set relationships between issues with `gh`'s flags (`--parent`,
  `--blocked-by`), not as text; give each issue one `type/` and its `area/` label.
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
