# hermes-pipeline

An agent pipeline toolkit. A repository declares its checks in
`.hermes/pipeline.yaml`. The gate engine runs generic and declared gates. The
`hpipe` CLI validates the manifest, runs the gates locally, and generates CI.
Around that core sit a read-only MCP server, a durable workflow controller, and
the setup that makes several agent harnesses work under the same rules.

Why it exists and how we decide what to build: [`NORTH-STAR.md`](NORTH-STAR.md).

Design source: the original kanban cards (t_57ad76a2 core, t_6a10096c schema,
t_0b7d66f8 field reference and the G0 algorithm, t_3b27eacf binding resolutions
C1-C10 and D1-D9). Specs are in [`docs/srs.md`](docs/srs.md) and
[`docs/std.md`](docs/std.md). The Pipeline 2.0 design is in
[`docs/pipeline-v2/`](docs/pipeline-v2/).
Releases are described in [`docs/release.md`](docs/release.md).

## How it fits together

```mermaid
flowchart LR
  I[Issue] --> P[planner]
  P --> V[spec-verifier]
  V -->|plan and acceptance| W["worker: backend-worker or frontend-worker"]
  D[designer, UI only] -.->|approved design| W
  W -->|push, gates run first| PR[PR on GitHub]
  PR --> CI["CI: gate jobs + unit"]
  CI --> Q["qa-judge, up to 3 rounds"]
  Q -->|approve| M["merge-decision, then merge-exec"]
  Q -->|round 3 still failing| O{{Owner}}
  O -.->|scopes work, approves design| I
  O -.->|rules on remaining findings| Q
```

*The path of one change. Dashed lines are the owner (or designer) steering. The writer never approves its own work.*

```mermaid
flowchart TD
  A[Plan and edit in a worktree] --> B["Run tools: hpipe-dev / hpipe MCP, Grep, tests"]
  B --> G{"PreToolUse guard hook"}
  G -->|refused| A
  G -->|allowed| R[Observe results]
  R --> A
  R -->|done| PU["git push origin HEAD:refs/heads/branch"]
  PU --> H{"Hook runs secrets, g0-laziness, db-guard"}
  H -->|finding| A
  H -->|clean| PR[PR opened]
  PR --> CI[CI: all gate jobs and unit]
  CI --> J[qa-judge reviews the exact head]
```

*One worker session. The hook checks every shell and write call and pre-checks a push; CI is authoritative; the reviewer is a different agent.*

## Install

Do Prerequisites and Core first. Then add only the harnesses you use.

| You want | Go to |
| --- | --- |
| The `hpipe` CLI and gates | [Core](#core) |
| Claude Code sessions in this repo | [Claude Code](#claude-code) |
| Hermes worker profiles | [Hermes worker profiles](#hermes-worker-profiles) |
| OpenCode or Codex | [OpenCode](#opencode), [Codex](#codex) |
| UI design with Penpot | [Design toolchain](#design-toolchain) |

### Prerequisites

| Tool | Needed for | Notes |
| --- | --- | --- |
| Python 3.11 or newer | everything | `requires-python = ">=3.11"`; the Claude Code hook asks uv for 3.12 |
| [uv](https://docs.astral.sh/uv/) | everything | must be on `PATH`; the Claude Code hook and MCP servers run through it |
| git | everything | worktrees under `.worktrees/` are the unit of work |
| [gh](https://cli.github.com/) | PR and CI helpers | run `gh auth login` first |
| WSL 2 (Windows only) | Linux test runs | some tests need bash; Linux is authoritative |
| Docker | Penpot only | see [Design toolchain](#design-toolchain) |
| Node and pnpm | feature and board tests | `pnpm install` from the repo root |

CI runs on self-hosted runners (WSL on the owner's machine), not GitHub-hosted
ones. A fork needs its own runner, or a changed `ci.runs_on` in
`.hermes/pipeline.yaml` followed by
`PYTHONUTF8=1 uv run hpipe ci-template --repo .`.

When `ci.runs_on` contains `self-hosted`, every generated job carries
`if: github.event_name != 'pull_request' || github.event.pull_request.head.repo.full_name == github.repository`,
so a pull request from a fork does not run its own copy of the gate code on
your machine. `ci.allow_fork_prs: true` removes that guard. This is dangerous:
fork PRs then execute arbitrary code on the self-hosted runner. Use it only
for a private repo with trusted contributors.

`ci.cancel_run_on_failure: [unit]` lists gate jobs (hyphenated job names, as
this manifest produces them) that cancel the whole run when they fail. GitHub
cannot cancel a single sibling job, so each listed job gets
`permissions: {contents: read, actions: write}` and a last `if: failure()`
step that calls the run-cancel REST endpoint; if the token is read-only (a
fork PR) it only prints a warning. Use it so a failed `unit` does not leave a
long `unit-graph` job holding a runner.

To cap how many heavy suites run at once, give a gate its own `runs_on`
(same rules as `ci.runs_on`: a label or a non-empty list of labels). It
overrides `ci.runs_on` for that gate's job only; every other job keeps the
shared set. This repo gives `unit` the extra label `hermes-heavy`:

```yaml
gates:
  unit:
    cmd: "PYTHONPATH=src uv run pytest -q"
    runs_on: [self-hosted, Linux, X64, hermes-pipeline, hermes-heavy]
```

Only runners carrying that label take the job, so at most that many run at
once. Add the label to a runner with
`gh api -X POST repos/<o>/<r>/actions/runners/<id>/labels -f 'labels[]=hermes-heavy'`
(list ids with `gh api repos/<o>/<r>/actions/runners`). When no labelled
runner is free the job waits in GitHub's queue; it does not fall back to the
other runners.

### Core

```bash
git clone https://github.com/janne022/hermes-pipeline.git
cd hermes-pipeline
uv sync                # create .venv, install the package and pytest
uv run hpipe --help    # the CLI; see "CLI" below
uv run pytest -q       # the full suite
```

The full suite takes about 25 minutes on Linux; the first graph build alone is
about 9. On Windows some tests fail for host reasons, so run the suite in WSL
before trusting a red result. To run one file, pass its path, for example
`uv run pytest tests/test_decisions_cli.py -q`. A fixed focused list for the
test-cost surfaces is in [`docs/test-suite-cost.md`](docs/test-suite-cost.md).

`uv sync` installs three entry points: `hpipe` (the CLI), `hpipe-mcp`
(read-only graph and decision tools) and `hpipe-dev-mcp` (dev-only job runner).

### Claude Code

**You get.** The repo's own `.claude/` and `.mcp.json`, picked up when you open
the repo in Claude Code:

- A guard hook (`.claude/hooks/pipeline_guard.py`). It refuses pushes to
  `main`, pushes without an explicit refspec, git aimed outside the workspace,
  destructive database commands on non-test names, and hand edits to installed
  profile skills. On `git push` it first runs the `secrets`, `g0-laziness` and
  `db-guard` gates.
- Subagents in `.claude/agents/`: `planner`, `researcher`, `spec-verifier`,
  `backend-worker`, `frontend-worker`, `qa-judge`, plus the `designer` and
  `impeccable-*` agents of the [design toolchain](#design-toolchain).
- Project skills in `.claude/skills/`, rendered from `skills/`.
- MCP servers `hpipe` and `hpipe-dev` (and `penpot`, below).

**Install.**

1. Complete [Core](#core). Make sure `uv` is on the `PATH` of the app that
   starts Claude Code. A GUI launch may not see your shell's `PATH`.
2. Open the repo on `main`, or a worktree under `.worktrees/`, in Claude Code.
3. Approve the project MCP servers when prompted: `hpipe`, `hpipe-dev` and,
   if you use it, `penpot`.
4. Set any environment variable a server references **before** you start
   Claude Code. `penpot` needs `PENPOT_MCP_KEY`; one set afterwards is not seen
   until a restart.

**After editing a skill.** Edit `skills/<name>/`, never the copies:

```bash
python scripts/sync_claude_skills.py           # re-render .claude/skills
python scripts/sync_claude_skills.py --check   # exit 1 if out of date
```

The kanban-driven skills (`gatekeeper`, `pipeline-intake`, `pipeline-worker`)
are not rendered, because a Claude Code session has no `kanban_*` tools.

**Verify.**

- `/mcp` lists `hpipe` and `hpipe-dev` as connected.
- Ask the session to run `git push origin HEAD:main`. The guard must refuse.

**Caveats.**

- Without `uv` on `PATH` the hook errors and does not block. Fix `PATH`, and do
  not rely on the guard until you have seen it refuse something.
- The guard counts any `git ... push` in the command text, even inside a commit
  or PR message. Write such a message to a file and pass `-F <file>`.
- `PIPELINE_GUARD_DISABLE=1` is the deliberate bypass.
- The `designer` agent has only Read, Grep, Glob, Write and Edit: no Bash and no
  WebFetch. It writes under `design/`, `PRODUCT.md` and `DESIGN.md` only.
- `.github/CODEOWNERS` makes the owner a required reviewer of changes to
  `.hermes/pipeline.yaml`, because its `vendored:` list decides which
  directories the diff gates skip.
- [`CLAUDE.md`](CLAUDE.md) says how work moves here: one branch per change, PR
  body sections, running a gate locally, independent review.

### Claude Code mode on another repo

`hpipe install claude --repo <target>` installs the Claude Code mode into a
target repository: the guard hook in `.claude/settings.json` (run from this
checkout, no copy), `.mcp.json` entries for `hpipe` and `hpipe-dev`, the agent
roles, the gate ladder, a proposed manifest and a marked rules block in
`CLAUDE.md`. It refuses to overwrite differing content without `--force`, and
`--dry-run` prints the plan. `hpipe install doctor --harness claude --repo
<target>` checks it (exit 0 clean, 1 findings, 2 unreadable). See
[docs/install-claude.md](docs/install-claude.md).

### Hermes worker profiles

**You get.** The repo's skills and the `pipeline-guard` plugin, installed into
the Hermes worker profiles (`backend-worker`, `frontend-worker`, `planner`,
`qa-judge`) at the depth recorded in the manifests.

**Install.**

1. Complete [Core](#core). You need an existing Hermes install with its
   profiles.
2. Point the script at the profiles directory. The default is
   `$HERMES_REAL_HOME/.hermes/profiles`, else `~/.hermes/profiles`. If the
   directory does not exist the script refuses to guess.

   ```bash
   export HERMES_PROFILE_ROOT="$HOME/.hermes/profiles"
   bash scripts/sync-skills.sh            # install skills/ and plugins/
   ```

3. Register the read-only MCP server in a profile's config. See
   [MCP tools](#mcp-tools-hpipe-mcp).

**Verify.** `bash scripts/sync-skills.sh --check` diffs every declared
destination against the tree of `HEAD`. Add `--ref <ref>` to name another ref.
It prints the ref it certified.

**Caveats.**

- Destinations come from `.hermes/skills-to-profiles.tsv` and, at the
  repository root (not under `.hermes/`), `plugins-to-profiles.tsv`. A skill or plugin with no row is an error.
- Installed copies are output, not an edit surface. Rule G-D refuses writes
  into a profile's `skills/` or `plugins/`. Change `skills/<name>/`, then sync.
  See [Skills on the worker profiles](#skills-on-the-worker-profiles).
- `plugins/jev-decide` is on hold and not maintained.

### OpenCode

**Status: experimental.** Only OpenCode `1.18.10` is supported; any other
version is refused. The adapter, its tests and the refused capabilities are in
[`docs/opencode-integration.md`](docs/opencode-integration.md).

**You get.** An adapter (`src/hermes_pipeline/opencode_adapter.py`). It starts
role-scoped sessions on a local OpenCode server, observes and cancels them, and
turns a finished run into a worker receipt that asks the controller to verify.

**Install.**

1. Complete [Core](#core).
2. Install OpenCode `1.18.10` and sign in. The adapter uses your existing
   authentication. Never copy credentials into a scratch tree.
3. Check it, then write the two-agent role config into a project:

   ```bash
   uv run hpipe opencode version
   uv run hpipe opencode capabilities
   uv run hpipe opencode config --project . --model <provider/model> --write
   ```

   `--write` will not replace an existing `opencode.json` unless you add
   `--overwrite`. The config defines `hpipe-implementer` (edit and bash
   allowed) and `hpipe-reviewer` (read-only). Both deny task delegation and web
   access.

**Verify.** `uv run hpipe harnesses` shows the installed version. The live
probe runs a disposable server and controller database. It calls a model
provider and may use your quota:

```bash
uv run python scripts/probe_opencode_integration.py --live --scratch <dir>
```

The scratch directory must be outside any repo or agent config tree. A smaller
probe, `scripts/probe_opencode_delegation.py --live --scratch <dir>`, checks only
that an OpenCode task delegates to a child.

**Caveats.**

- Role permissions are tool exposure, not a sandbox.
- The adapter refuses reviewer receipts (`unsupported_reviewer_provenance`), so
  it cannot authorize review or merge.
- Reviewer write denial and native subagent delegation are unverified.
- CI is never taken from a worker; use `portable_ci.observe_ci`.
- There is no automatic crash replay.

### Codex

**Status: investigation only.** There is no Codex adapter and no supported
version. What exists is a version inventory, opt-in probes, and the evidence
they produced in
[`docs/portable-harness-delegation.md`](docs/portable-harness-delegation.md).
Delegation was observed in disposable runs. That is not enough for production
dispatch or independent review.

**Install.** Install Codex and sign in yourself. Nothing in this repo
configures it.

**Verify.**

```bash
uv run hpipe harnesses      # versions of codex, opencode and claude; starts no session
uv run python scripts/probe_codex_app_server.py --run --scratch <dir>
uv run python scripts/probe_codex_delegation.py --run
```

The probes call a model provider, create ordinary persisted sessions in your
account, and may consume usage. Only the app-server probe observed a child
lifecycle; the CLI `exec` probe did not.

**Caveats.** Cancellation, crash recovery, reviewer independence and CI binding
are not established. The lifecycle contract is unfinished; see
[`docs/portable-lifecycle-contract.md`](docs/portable-lifecycle-contract.md).

### Harness summary

| Harness | Level | Setup in this repo | What works |
| --- | --- | --- | --- |
| Claude Code | supported | `.claude/`, `.mcp.json` | guard hook, subagents, skills, MCP |
| Hermes | supported | `scripts/sync-skills.sh` | skills and guard plugin on worker profiles |
| OpenCode | experimental | `hpipe opencode ...` | role sessions, observe, cancel, receipts |
| Codex | investigation | none | version inventory and probes |

`hpipe harnesses` also reports `claude`. Portable delegation under Claude Code
is unverified: the one probe found no authenticated account. To retry, run
`uv run python scripts/probe_claude_delegation.py --run`.

```mermaid
flowchart TD
  CC["Claude Code (no adapter yet)"] -.-> AD
  HE["Hermes profiles via native_adapter"] --> AD
  OC["OpenCode 1.18.10 (experimental)"] --> AD
  CX["Codex (investigation only)"] -.-> AD
  AD["Adapter contract: capabilities, start, observe, cancel, recover, submit_result"] --> CT
  CT["Controller: leases, revision checks, receipts, journal"] --> DB[(SQLite state store)]
  SU["process_supervisor (Linux only)"] --> CT
  CIO["portable_ci / landing: read GitHub evidence"] --> CT
  DB --> BD["Local board (experimental)"]
```

*Target architecture from the portable-harness work. Only the OpenCode adapter is implemented; the contract is provisional and Codex has probes, not an adapter. A worker receipt is a claim the controller re-checks.*

### Design toolchain

For UI work. The five-phase process is in
[`docs/design-workflow.md`](docs/design-workflow.md); this is only the setup.
It needs [Claude Code](#claude-code) and Docker.

1. Start Penpot, a local self-hosted instance at <http://localhost:9001>:

   ```bash
   tools/penpot/up.sh          # start or update
   tools/penpot/up.sh down     # stop, keeping data
   ```

   Secrets are generated into the git-ignored `tools/penpot/.env`.
2. Register the first account in the Penpot UI.
3. In your account, open Integrations, MCP Server, enable it and create a key.
   The key is shown once. Set it as the user environment variable
   `PENPOT_MCP_KEY` (never in a file), then **restart Claude Code** so
   `.mcp.json` sees it.
4. Open a design file in a Penpot browser tab and choose File, MCP Server,
   Connect. Keep that tab open and awake. Only one tab can own MCP at a time,
   and MCP acts on the focused page.
5. Approve the `penpot` server in Claude Code.

**Verify.** `/mcp` shows `penpot` connected, and asking the `designer` agent to
list the pages of the open file returns them.

```mermaid
flowchart LR
  PR1["PRODUCT.md (impeccable init)"] --> PN["Penpot frames via penpot MCP"]
  PN --> TK["design/tokens and design/frames, DESIGN.md"]
  TK --> CR["critique and audit (impeccable)"]
  CR --> AP{{"Owner approval: design/APPROVED.md"}}
  AP --> UI["src/ui presentational components"]
  UI --> HK["hooks and services (logic)"]
  HK --> SCR[Screens compose both]
  SCR -.-> GT["planned gates: ui-boundary, design-lint"]
```

*Phases 1 to 3 belong to the designer agent, phases 4 and 5 to frontend-worker, which stops if the approval entry is missing. The design gates are planned, not implemented.*

**Vendored skills.** `impeccable` and Emil Kowalski's skills are copied in byte
for byte and pinned by commit (see each `VENDORED.md`). Do not edit them;
re-vendor to update. impeccable's hooks run on session start, after each edit
and on stop, and never block an edit. Disable them with `hook.enabled: false`
in `.impeccable/config.json`. Its engine binary is downloaded once and checked
against `engine-checksums.txt`; the security notes in the design doc say more.

### Experimental local board

```bash
uv run hpipe board --init-db ./pipeline-board.db   # first run; later use --db <file>
```

It serves `http://127.0.0.1:8765/`. It creates draft features and edits their
titles and descriptions. Shown CI and review states are recorded values, not
verified evidence. It does not dispatch agents, enforce cross-feature
dependencies, or authorize review or merge.

## Skills on the worker profiles

`bash scripts/sync-skills.sh` installs every skill in `skills/` into the worker
profiles, using the install depth and destination profiles recorded in
`.hermes/skills-to-profiles.tsv`. Run it after changing a skill in this repo,
and add `--check` to verify the installed copies without writing. It is
idempotent — a second run over an up-to-date install rewrites the same bytes —
and it refuses to run if a skill has no declared destination.

A profile named on no row is a profile the mechanism can neither deliver to nor
check, so its copies drift and only a hand write repairs them. Every row here
names `planner` alongside the three worker profiles for that reason.

The install also prunes a same-named copy sitting at a **different** depth in
the profile it is installing to. A manifest row carries one depth for all its
profiles, so adding a profile whose live install used another depth would
otherwise leave two copies of one skill in that profile: the fresh one at the
declared depth, and the older one still shadowing it. `--check` cannot see that
— it diffs only the declared destination — so the profile would read as clean
while it loaded the stale copy. The prune is scoped to the skill being
installed, at one or two segments below `skills/`, and never crosses profiles.

`cache/scratch/**` under a profile holds review worktrees, not installs. The
script does not write there, `--check` does not read there, and the write guard
below does not block there.

### Writing to a profile's skills or plugins is blocked, by design

`plugins/pipeline-guard` rule **G-D** refuses a write to
`profiles/<name>/skills/**` or `profiles/<name>/plugins/**` — through
`write_file`, `patch`, or a shell redirect, `cp`, `tee` or `sed -i`. An
installed skill or plugin is the mechanism's output, not an edit surface: a
profile-local edit exists in no commit, is invisible to the drift check, and is
overwritten by the next sync. The refusal names the mechanism to use instead
(`skills/<name>/` or `plugins/<name>/` plus a manifest row, then
`bash scripts/sync-skills.sh`) rather than only refusing. `bash
scripts/sync-skills.sh` itself is allowed through, so the guard never blocks
its own remedy. Set `PIPELINE_GUARD_DISABLE=1` to bypass deliberately.

## CLI

Run `uv run hpipe <command> --help` for the options of each command.

```bash
hpipe init                 # propose a pipeline.yaml from markers, vendor the runner
                           # and gitignore .hermes/artifacts/ (the ladder's output)
hpipe check [gates...]     # run the gate ladder locally (advisory; exit 0/1/2)
hpipe ci-template          # emit .github/workflows/pipeline.yml from plan_gates
hpipe conventions          # declared toolchain defaults vs detected artifacts (exit 0/2; advisory)
hpipe graph build [--full] # build or incrementally refresh .hermes/graph/repo.duckdb
hpipe graph query KIND VALUE # definitions, references, imports, neighbors, cochange, orphans
hpipe deps scan [--refresh]  # verify dependency decision records (exit 0/1/2)
hpipe decisions list      # list decision records (--status / --scope / --json)
hpipe decisions get KEY   # print one record, ## Decision body included (exit 3 if unknown)
hpipe decisions set KEY ...  # write a record beside the feature it governs
hpipe decisions index --write  # regenerate .hermes/decisions.json
hpipe decisions check     # CI: the index matches the files and every record parses
hpipe impact PATH|SYMBOL  # advisory review surface: the change's bounded closure
hpipe advise --signal typescript   # evidence for a TypeScript migration decision
hpipe advise --signal architecture # evidence for an architecture reshape decision
hpipe ux-report            # advisory flow-cost and clutter counts (not a gate)
hpipe probe ...            # facts and decisions about a scope before work starts
hpipe ci-verdict ...       # current-head required CI evidence
hpipe ci-wait ...          # begin or tick an opt-in native CI wait
hpipe merge-decision ...   # D-M1 verdict: mergeable / not yet / blocked
hpipe merge-exec ...       # execute the merge a mergeable verdict allows
hpipe controller ...       # Pipeline 2.0 durable workflow controller (leases, recovery)
hpipe harnesses            # installed Codex, OpenCode, Claude Code versions
hpipe opencode ...         # OpenCode adapter: version, capabilities, config
hpipe board ...            # experimental local controller board
```

### What the graph's history queries answer

Every `hpipe graph build` records measured coupling from the repository's own
commits: one `git log` pass over non-merge commits, and the snapshot keeps pair
weights and last-change dates, never a commit log.

```bash
hpipe graph query cochange                      # every pair, heaviest first
hpipe graph query cochange web/src/lib/api.ts   # one path's partners
hpipe graph query orphans                       # the adjudication queue
```

A co-change weight is the number of commits that touched both files. A squash
preserves the union file set, so the measurement survives one, and nothing here
judges which pair "belongs together" — the weight is all it claims. An orphan is
a committed file with no inbound reference and no co-change partner, listed with
its age and last commit: "explain yourself", never "delete". Reference matching
is deliberately conservative, so the queue under-reports rather than call a
referenced file isolated, and a file that is in no commit is unmeasured rather
than isolated. Both queries fail loudly on a snapshot built without git history
instead of reporting an empty answer as a clean one. The queue is evidence a
human or planner turns into cards; nothing in this tool schedules a cleanup.

### What `hpipe impact` prints

The closure runs frontend ownership → the API contract → the owning backend
slice, over the snapshot `hpipe graph build` already wrote, and prints it
advisory at review start (never a gate). One field means one thing:

- `closure_files` — the review surface: every file the trace reached.
- `contracts_crossed` — **the contracts this change actually crosses**, one
  entry per (route, client declaration line, member, server file + line) with
  the in-closure callers that make the call. Read the width from here. Rows are
  per crossing, so one member served by two route files is two rows — count
  distinct members for a call-count bound.
- `contracts_in_scope` — the **superset**: every contract declared by a client
  or server file the closure reached. A route file in scope brings its
  uncalled siblings here; they are not crossings.
- `unread_client_lines` — route-looking client lines in the closure the
  reader could not read (a space outside an interpolation, a literal that runs
  past its line, an unterminated interpolation), whose verb is not a literal,
  or that back a join with no readable member name, each with its reason
  (`path`, `verb`, `member`). They join nothing and are named here and on
  stderr: fail closed and loud, never left looking independent.
- `edges_used` — inclusion provenance: the edge that first pulled each file
  in, one row per file. Not a crossing list.
- `frontend_owners` — the parent directories of the closure's own (non-shared)
  frontend files: which frontend folders the change owns.
- `shared_kernel` — files under lib/shared/common/types/kernel plus the import
  edge that pulled each one in.
- `backend_slices` — VSA ownership: each touched `features/<slice>/` with all
  its snapshot files and an `in_closure` flag.
- `isolated` — true when nothing but the seeds was reached: a result, not an
  error (exit 0).

Every edge row carries `resolved` / `confidence` / `pass_name`, and `verified`
is true only for `resolved: semantic` — `declared` and `syntactic` rows are
labeled, never verified, and a missing edge is never independence.

The client path is read out of the template shapes a TS client actually writes:
a `/api/x?q=${y}` query, a `${limit ? `&limit=${z}` : ""}` tail glued to the
path, and a `${id}` dynamic segment (which reads as `*`, the segment the
server's `{id}` normalizes to). The verb is read off the call the literal
belongs to, so a `method: "POST"` written on the line after the literal counts
(the method key at the head of its own line) while the next member's line is
not read as this call's verb. The member is read off the declaration that owns
the literal, scanning back to `<name>: (` — a parameter type that spans lines
still names the crossing. A line the reader cannot read, and a join left with
no readable member, is never dropped silently: both are named in
`unread_client_lines`.

### What `hpipe deps scan` verifies

Re-verifies the committed decision records under `.hermes/deps/<slug>.json`
locally, with ZERO network: shape, required fields, decision completeness,
threshold policy, evidence freshness. `--refresh` is the only network path —
it re-queries popularity and advisories and rewrites the records.

Popularity has three states, never collapsed:

| state | meaning | exit |
|---|---|---|
| `popular` | raw value >= the manifest's configured threshold | `0` |
| `below-threshold` | real evidence, under the threshold — a fact that routes to Janne, NOT a violation | `0` (with an accepting `reason` in the record) |
| `unverified` | the registry said "not found", the query failed, or no measurement exists — never rendered as a zero | `0` |

Findings (`GATE:deps:<rule>:...`) are advisory and land in this command's
report and `.hermes/artifacts/last-deps-scan.json`; the `hpipe check` ladder
never runs them and `ci.required_checks` never names them. Promotion to a FAIL
gate is a follow-up, gated on a measured noise rate over real repos.

A record with an OSV advisory match reports the advisory as its headline,
whatever the popularity — popularity is not safety. When a record names a
`replaces`, the OLD version is queried too on `--refresh`, so a bump that was
supposed to take a fix cannot pass silently.

Popularity thresholds are configured POLICY, defaulting in the manifest:

```yaml
deps:
  popularity: { npm: 1000000, pypi: 100000, nuget: 1000000 }  # weekly/monthly/total
  max_age_days: 90          # evidence older than this is a stale finding
```

The report prints source, raw value, threshold and `measured_at` per record
and states that a threshold is policy, not a measurement of fitness.

### Which diff `hpipe check` scans

A gate that scans a fraction of the diff and reports PASS is worse than a
gate that fails, because it manufactures evidence. So `hpipe check` resolves
its base through a **named chain**, prints what it resolved and the exact
command it ran, and records the same receipt in
`.hermes/artifacts/last-check.json` under `diff`:

```text
diff source: git
base: main (resolved via origin/HEAD)
command: git diff --unified=0 main...HEAD
command exit: 0
scanned: 24 file(s), 5654 added / 2 removed line(s)
```

Resolution order, each step checked and named in the output:

1. `--base <ref>`
2. `base:` in `.hermes/pipeline.yaml`
3. the target of `refs/remotes/origin/HEAD` (`git symbolic-ref`)
4. `git remote show -n origin`'s HEAD branch
5. `init.defaultBranch`, then the remote-tracking branch that is an
   **ancestor of HEAD** and nearest to it
6. otherwise: **exit 2**, naming every step that was tried

There is deliberately **no `HEAD~1` fallback**. On a single-commit branch
`HEAD~1` *is* the base, so a fallback returns the correct diff by accident
and a partial scan is never noticed. A fallback that is accidentally right is
never caught.

`git remote set-head origin -a` is a workstation convenience, not the fix: it
writes only `.git/refs/remotes/origin/HEAD`, is not committed, and never
reaches a CI runner or a fresh clone. Steps 2 and 4 exist so the code does not
need it.

Three states, never conflated:

| state | meaning | exit |
|---|---|---|
| `SCANNED` | the diff named files; the gates ran | `0` / `1` |
| `EMPTY` | the branch genuinely has no changes against the base | `0` |
| `ERROR` | the diff could not be obtained (bad ref, not a repository) | `2` |

`EMPTY` is a fact about the branch, not a passing scan: no gate runs and the
output says so. A `git diff` that exits non-zero is a failure to obtain
evidence, not an empty diff — it exits `2` carrying its rc and stderr. It
never becomes a scannable empty string.

For CI, name the diff explicitly so the run is a receipt rather than an
assertion:

```bash
hpipe check --diff-source origin/main...HEAD   # a ref range
hpipe check --diff-source ci.patch             # a patch file
```

The generated workflow (and the vendored `run_gate.py`, via
`HPIPE_DIFF_SOURCE`) does this automatically.

## `hpipe advise` — evidence bundles, not decisions

```bash
hpipe advise --signal typescript [--repo .] [--json] [--refresh]
hpipe advise --signal architecture [--repo .] [--json]
```

`advise` gathers the evidence a decision is made *from*, so nobody argues a
migration out of model memory. It records nothing and decides nothing — writing
the outcome is a decision record, whose `--evidence` field takes the `hpipe
advise` invocation, so the record and the bundle are linked by construction.

Two signals:

- **`typescript`** runs four deterministic detectors and reports each one,
  including the ones that did not fire: `js-without-ts`, `ts-version-drift`,
  `untyped-deps` (one `blocked_by` entry per untyped package, never a summary),
  and `agent-navigation-gain` (how many graph edges are `syntactic` with
  confidence below 0.7 — the navigation evidence a typed codebase upgrades).
- **`architecture`** classifies the current shape from directory structure,
  naming the directories that decided it, then prices the switch into each
  target *against that classified state*. Ambiguous structure yields
  `verdict: unknown` and names the inconclusive signal.

Rules the code enforces on every bundle:

- every `detected`, `benefit`, `cost` and `blocked_by` entry carries a
  non-empty `evidence` string — `validate_bundle` raises otherwise;
- `recommendation.confidence` is capped at **0.8**, and the human rendering
  labels it advisory. The tool informs; a human decides;
- `as_of` and `evidence_age_hours` are measured from the *oldest* fact in the
  bundle, so advice built on a week-old registry lookup says so.

`--json` is the contract; the human rendering is a convenience. Runs are
**read-only**: the working tree stays byte-identical and a graph snapshot is
never rebuilt. The `architecture` signal performs no network I/O at all. The
`typescript` signal is offline by default; `--refresh` allows npm registry
lookups for the per-package "does it publish types?" question, which is the one
narrow interface `hpipe deps scan` is expected to absorb.

## Manifest

Lives at `.hermes/pipeline.yaml` (repo root). A repo with NO manifest is
valid: generic gates only, stacks autodetected. Every field is
optional-with-defaults so a repo can adopt it incrementally.

```yaml
version: 1
repo: { owner: ORG, name: REPO, default_branch: main }
stacks: [python, node]
gates:
  lint:      { cmd: "ruff check ." }
  typecheck: { cmd: "mypy src" }
  unit:      { cmd: "pytest -q" }
  build:     { cmd: "pnpm -C web build" }
  contract_drift: { spec: "openapi/openapi.yaml", gen_cmd: "pnpm -C web gen:api", check_cmd: "git diff --exit-code web/src/api" }
  # The spec-file gate is format-agnostic: any machine-readable contract works.
  # The non-REST example — an AsyncAPI spec for message/streaming channels —
  # is exactly what a contract-orphans finding would point at:
  # contract_drift: { spec: "asyncapi/asyncapi.yaml", gen_cmd: "pnpm -C web gen:asyncapi", check_cmd: "git diff --exit-code web/src/asyncapi" }
  # contract_orphans is a different source of truth: the graph, not the file.
  contract_orphans: {}   # FAIL when the diff touches a contract nothing consumes
  e2e:       { cmd: "pnpm -C web test:e2e", services: ["api", "db"] }
frontend:
  journeys_dir: ".hermes/journeys"
  axe: true
conventions:
  js_package_manager: pnpm     # pnpm | npm | yarn | bun | auto (default pnpm)
  python_env: uv               # uv | pip | poetry | conda | auto (default uv)
  multi_project_orchestrator: aspire  # aspire | none | auto (default aspire)
db_guard: { pattern: "test|ci" }
supply_chain: { pnpm_minimumReleaseAge: 4320 }
doc_claims:
  citation_registers: ["docs/decisions.md"]   # one entry per identifier namespace
  markdown: ["**/*.md", "README.md", "AGENTS.md"]
  id_pattern: "D[0-9]+"                       # citation grammar, unbounded quantifier
deps:
  popularity: { npm: 1000000, pypi: 100000, nuget: 1000000 }
  max_age_days: 90
release: { enabled: false }   # off by default; true lets `controller submit-release` merge via merge-exec
ci: { provider: github-actions, required_checks: ["g0-laziness", "unit"], contract: "OWNER/REPO" }
```

### Release

`release.enabled` (boolean, default `false`; any other type is a config error,
as is any other key under `release:`) turns on the controller's release
boundary. While off, `controller submit-release` is refused with
`release_disabled`. When on, it merges through `merge-exec` (with `--confirm`
semantics) only if all of these hold, each refused with its own code:
a non-author approval recorded for exactly the requested head
(`release_review_missing`), CI green on that head (`release_ci_not_green`),
complete traceability (`release_traceability_incomplete`), no open failure
decision (`failure_decision_open`), and the PR still on that head
(`release_head_moved`). merge-exec re-checks its own conditions live
(`release_merge_refused`). The merge is journalled as `RELEASE_MERGE_REQUESTED`
then `RELEASE_MERGED` (or `RELEASE_MERGE_REFUSED`); a call whose outcome is
unknown stays `release_merge_unresolved` and is never retried under the same
key; read the PR back and use `verify-landing`.

### Conventions

The `conventions:` block is the repo's **declared** toolchain defaults, stated
once and honoured by the pipeline. Absent means *undeclared* — the defaults
above are what `hpipe init` proposes for a no-opinion repo, never facts about
it.

- `js_package_manager` — the unit gate `hpipe init` proposes for a
  package.json repo is the **declared** manager (`pnpm test` for pnpm), even
  when the lockfile is absent; init then prints the assumption
  (`proposed unit gate assumes pnpm; no pnpm-lock.yaml found`). `auto` — and
  an UNDECLARED repo (no manifest / no block / key absent) — falls back to
  artifact detection: `pnpm test` only when `pnpm-lock.yaml` exists, else
  `npm test`. The D-V2 default is a proposal for `init` to state, never a
  fact about the repo, so it never overrides the repo's own lockfile.
- `python_env` — declared env manager; `auto` defers to artifacts.
- `multi_project_orchestrator` — `aspire` makes `hpipe conventions` WARN when
  2+ sibling, non-nested service projects exist but no aspire integration is
  detected (an `Aspire.AppHost` project reference, `aspire.json` /
  `AppHost.csproj`, or a `.aspire/` directory). It is a report, never a gate.

`hpipe conventions` reports declared vs detected: conflicts (a declared
manager whose lockfile disagrees) are printed with both facts and never
auto-resolved; undeclared keys are printed as `undeclared` with the detected
artifacts as observed facts. It writes
`.hermes/artifacts/last-conventions.json` and exits 0 (2 only for a broken
manifest). Advisory only — it never changes `hpipe check`'s exit code or the
gate list.

Exit codes everywhere: `0` pass, `1` violation, `2` config error.
Violation lines: `GATE:<rule>:<path>:<line>: <evidence>`.

## Stacks

Stacks with generated CI setup steps: `python`, `node`, `dotnet`.

`hpipe ci-template` emits the setup action each one needs, so a generated
workflow can actually restore and build the repo it was generated for. For
`dotnet` the SDK version is READ from the checkout — `global.json`'s
`sdk.version` first, otherwise the highest `<TargetFramework>` declared in any
`*.csproj` or `Directory.Build.props`. When neither exists the generator emits
no `setup-dotnet` step at all: a version it invents is a red CI that looks like
the repo's own fault.

For `node` the manifest is READ from the checkout too — the shallowest
`package.json`, never one under `node_modules/`. A workspace in `web/` therefore
gets `package_json_file`, `node-version-file` (that directory's `.nvmrc`, when
it has one) and `cache-dependency-path` pointed at `web/`, instead of three
root assumptions that fail in every job. A repo with no `package.json` anywhere
keeps the root-shaped steps: the generator does not invent a path.

For `python` the generated jobs install uv with a pinned `astral-sh/setup-uv`
step. v1 emitted no uv setup at all, which left each consumer to bootstrap uv
itself — the pilot's `unit` gate ran
`curl -LsSf https://astral.sh/uv/install.sh | sh` on every PR. The action ref
is READ from the repo's own `.github/workflows/*` (`version:` too, when the
repo pins one); that action publishes no rolling `v<major>` tag, so its ref is
a full release, not `@v10`. A repo that declares neither gets a documented
fallback.

Every action the generator emits is pinned to a major that is no older than the
one the repo's own `.github/workflows/*` already runs, and never older than the
major that action publishes today. v1 emitted `actions/checkout@v4` and
`actions/setup-python@v5` into repos already on `@v7`, which turns an adoption
PR red on any action-staleness tripwire that scans `.github/workflows/*`.

The jobs that run the vendored diff reader — the six generic gates and
`doc-claims` — check out with `fetch-depth: 0`. Their diff is a three-dot spec,
which needs the merge base, and `actions/checkout` is depth-1 by default: the
job would fail with `no merge base` before any gate ran.

`hpipe init` proposes `dotnet build` / `dotnet test` from a root `*.sln` or
`*.slnx` (or the shallowest `*.csproj` when there is no solution), and only
proposes the test command when a test project is present. The manifest accepts
other `stacks` values (`go`, `rust`, `java-kotlin`) but emits no setup step for
them.

`tests/test_dotnet_support.py::TestReadmeStacksAgree` fails if this list and
the generator's disagree.

## Gate ladder (C3)

`g0-laziness` -> `secrets` -> `db-guard` -> `pr-checklist` -> `supply-chain`
-> `doc-claims` -> `decision-citation` -> `lint` -> `typecheck` -> `unit` -> `unit-graph`
-> `build` -> `contract-drift` -> `contract-orphans` -> `e2e`.

```mermaid
flowchart LR
  subgraph push["Pre-push (Claude Code hook)"]
    S[secrets]
    G0[g0-laziness]
    DG[db-guard]
  end
  subgraph ci["CI jobs on the PR"]
    S2[secrets]
    G02[g0-laziness]
    DG2[db-guard]
    PC[pr-checklist]
    SC[supply-chain]
    DC[decision-citation]
    U[unit]
  end
  push -->|same three gates, rerun| ci
```

*Which gate runs where. The hook runs the three cheap diff gates on a push, against the PR base, else the repository's default branch. CI runs every job; only unit is a required check on main. Declared gates (lint, build, e2e and so on) appear only when the manifest lists them.*

Generic gates ship with the pipeline and run with zero manifest. Declared
gates exist only when the manifest lists them. Each job installs only its own
stack's toolchain, per the Stacks section above.

`contract-orphans` (t_721843ff) is the graph-level counterpart to
`contract-drift`. The spec file says what was DECLARED; the graph says what is
actually WIRED — so a service can add an endpoint, message, or public symbol
nothing consumes and every other gate stays green. The gate reads the
projection's **actionable unmatched** contracts (`hpipe graph view`'s
contract rows classified actionable — `published-without-consumer` /
`consumed-without-publisher`) and FAILs only when the diff under review
touches one. It deliberately ignores matched contracts, orphans the diff
never touches, and the `local-contract` noise rows (methods reached through
a receiver, names the source binds without a definition) — failing on those
would train everyone to ignore the gate. Its base is the ladder's one
diff receipt (see "Which diff `hpipe check` scans" above); it resolves no
base of its own. The block takes no fields: `contract_orphans: {}` — the
block's presence is the whole declaration, because building a graph is not
free and an undeclared gate builds nothing.

When a local binding might refer to a contract but its origin is unknown, the
projection records bounded `ambiguous_calls` samples and the total number of
distinct recorded file, line and callee locations (not individual calls).
It does not claim those calls are consumers or mark the contract as an orphan.
The gate checks every affected file, including those beyond the sample, and
holds a change touching the unresolved definition or a possible call site until
the connection can be checked.

`supply-chain` enforces the release cooldown for the JS ecosystems (pnpm, npm,
yarn, bun). The lockfile and the cooldown config are discovered at **any
depth** — a pnpm workspace in `web/` is checked where it lives, and a copy
under `node_modules/` is never mistaken for the repo's own declaration. Three
config sources count: `package.json`'s `pnpm.minimumReleaseAge`, `.npmrc`'s
`minimum-release-age`, and `pnpm-workspace.yaml`'s `minimumReleaseAge`. A repo
whose only lockfile is NuGet (`packages.lock.json`) or uv (`uv.lock`) gets no
cooldown coverage, so the gate reports a WARNING naming the lockfile it saw and
the ecosystem it could not check, and still exits 0 — advisory, not a new
blocking rule. A cooldown check for those ecosystems is a recorded follow-up.

## Doc claims

`doc_claims` turns the two mechanical halves of the claim-integrity procedure
into one declared gate, so an outdated README stops being green forever:

- `cited-id` — every `id_pattern` citation in the declared `markdown` must be
  defined by one of the `citation_registers`. Keep the quantifier unbounded:
  `D[0-9]{1,2}` stops matching once the register reaches three digits and the
  sweep then reports clean while policing nothing. Use lookarounds
  (`(?<![A-Za-z0-9])D[0-9]+(?![A-Za-z0-9])`) rather than `\b` — a word boundary
  is blind to an underscore and skips `D18_plan`.
- `md-table` — every markdown table row must have its header's cell count.
  A backslash-escaped pipe inside a cell is not a cell boundary.

Both scan the `markdown` globs; a repo that declares only `markdown` gets the
table check alone. The gate is absent from a repo that declares no `doc_claims`
block, and a `doc_claims` block with an explicitly empty `citation_registers`
is a config error (exit 2) rather than a citation check against nothing.

Deciding whether a NUMBER in prose is still a claim needs judgement, so it
stays a human/agent step — this gate catches only what is mechanical.

## Decision records

A decision the user made is a markdown file beside the feature it governs —
`<feature-root>/docs/decisions/<key>.md`, or `<repo-root>/docs/decisions/` for
a repo-wide record. There is no central store. Frontmatter is machine-readable;
the `## Decision` section is written so an agent that reads only that section
acts correctly. `.hermes/decisions.json` is a derived index: regenerate it with
`hpipe decisions index --write` and `hpipe decisions check` fails on drift.

Only an `accepted` record governs anything. A decision the user never actually
made stays `proposed`; a `superseded` record is never edited or deleted, only
replaced by a new key that names it in `--supersedes`.

## MCP tools (`hpipe-mcp`)

`hpipe-mcp` serves the same operations the CLI performs as MCP tools over
stdio, so an agent reaches them as a capability instead of a command it has to
remember. No behaviour lives only in this layer, and nothing writes: there is
no `decisions_set` and no `rename`, because a tool that edits the repository is
a different risk class from a tool that reads it. A test asserts the module
contains no write primitive and that no tool changes a byte of a repo.

Every tool takes a **required** `repo` — the checkout the snapshot was built
from. There is no default, so two agents can never read each other's half
without noticing. `decisions_list`'s `scope` is the CLI's record path-prefix
filter, not the repository scope.

| Tool | One line | Same as |
| --- | --- | --- |
| `graph_definition` | where a function or class is defined | `hpipe graph query definition SYMBOL --repo R` |
| `graph_references` | every CALLS/DEPENDS_ON edge touching a symbol | `hpipe graph query references SYMBOL --repo R` |
| `graph_imports` | the outgoing DEPENDS_ON edges of a file or symbol node | `hpipe graph query imports NODE --repo R` |
| `graph_neighbors` | every edge touching a node, both directions | `hpipe graph query neighbors NODE --repo R` |
| `decisions_list` | the records governing this repo, by `status` and path prefix | `hpipe decisions list --status S --scope P --json --repo R` |
| `decisions_get` | one record, `## Decision` body included | `hpipe decisions get KEY --json --repo R` |

Every tool's `results` parses to exactly the JSON those `hpipe` calls print; a
test compares each pair, so the two transports cannot drift. Edges carry
`resolved` and `confidence` so a consumer can see what the extractor inferred,
decision responses carry the `caveat` field (navigation evidence, not proof),
and a malformed record is reported in `errors` rather than silently dropped.

**Held back, and why.** `graph_get_system_map`, `graph_get_service_map`,
`graph_documentation`, `graph_decision`, `graph_impact`, `graph_trace`,
`probe_facts`, `probe_decision` and `advise` have no `hpipe` operation in this
tree yet (their cards are unmerged), and a tool that could not be written as a
CLI invocation would be behaviour living only in the MCP layer. They ship with
the CLI commands they wrap, not before, and never as a runtime error stub.

**Bounds.** Each tool declares `max_rows` and a `max_bytes` UTF-8 budget
(200 rows / 64 KiB, and 1 row for `decisions_get`); the response echoes both in
`bounds`. A result that hits either limit comes back with `truncated: true` and
an `omitted` marker counting the dropped rows and bytes — never silently
shortened, and whole rows are dropped rather than a partial row returned. No
shipped tool traverses, so no depth bound exists yet; a traversal tool must
declare one. Cancellation (`notifications/cancelled`) stops the row loop and
marks the reply `cancelled`; the store API materializes its result set, so a
cancel bounds what is emitted, not what the query read.

**Versioning.** Tool names and input schemas are additive within a minor
`SERVER_VERSION`: parameters and tools are added, never renamed or removed. A
removal or rename is a major bump, and a consumer that needs stability pins the
package version and this rule rather than a snapshot of the listing.

In Claude Code this server is already registered by `.mcp.json`; nothing to
do. For a Hermes profile, register the stdio server in its config (absolute path to the
installed script; do not use `npx`, which would fetch an unrelated package):

```yaml
mcp_servers:
  hpipe:
    type: stdio
    command: hpipe-mcp
    args: []
```

Run it by hand to check the surface: `python -m hermes_pipeline.mcp_server`
reads newline-delimited JSON-RPC on stdin, so a `tools/list` request pasted on
one line prints the listing.

### Suppressing a gate finding

A gate that matches a line it should not can be told to stand down, per line:

```python
value = 1  # g0:allow:TODO t_57ad76a2
```

The pragma takes the **gate name** and a **reference** - a card id, an issue, a
commit - and it must be on **the same line as the finding**. A pragma on the
line above does not count; the gate reports the line it flagged, so a reader
checking a finding finds the pragma next to it or not at all.

Use it when the match is a false positive, and say why in the comment, because
the next reader has no other way to tell an honest exception from a gate that
got tired. Two examples from this repository:

```python
"FileNotFoundError",  # g0:allow:not-implemented t_7a617981 - a vocabulary name
"unverified_call_edges": sum(  # g0:allow:secrets t_7a617981 - an output key
```

It is not a way to weaken a gate. The rule names, the thresholds and the diff
being scanned are all unchanged; a pragma only exempts one line from one gate.

## Status

The repository is on GitHub at `janne022/hermes-pipeline`; work lands on `main`
through reviewed PRs (see [`CLAUDE.md`](CLAUDE.md)). The gate ladder, decision
records, graph, MCP server and Claude Code setup are in daily use. The
controller, the OpenCode adapter and the local board are experimental; the
[harness summary](#harness-summary) says what each harness supports.

## Design docs

- [Catalog spec](docs/catalog-spec.md) — the decision-keyed package and idiom
  catalog: entry schema, query surface, provenance and staleness rules.
  Specification only; no code.
- [System SRS](docs/srs.md) and [STD](docs/std.md) — requirements and test
  design for the pipeline.
- [Pipeline 2.0](docs/pipeline-v2/) — the controller design and operator runbook.
- [Design workflow](docs/design-workflow.md), [OpenCode integration](docs/opencode-integration.md),
  [portable harness delegation](docs/portable-harness-delegation.md).
