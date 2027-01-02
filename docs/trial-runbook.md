---
doc_id: trial-runbook
kind: feature
title: "Trial runbook: one feature, supervised, end to end"
status: current
covers:
  - tests/test_trial_runbook.py
  - src/agentic_pipeline/ci_admission.py
file_hashes:
  - 167bcaeb47cb src/agentic_pipeline/ci_admission.py
  - 0af441034ef9 tests/test_trial_runbook.py
fingerprint: sha256:5839774304372201bc58835eb9d0032d9d0efd2908f0e87dde0c285a79f7ab9f
---

# Trial runbook: one feature, supervised, end to end

Part of #265 (phase 0c), for the trial in #273. It describes how to take one
feature from the owner's draft to a merge on a target repository, with the
orchestrating Claude Code session driving the controller by hand. Read
`NORTH-STAR.md` first: when output is wrong, name the station that let it
through (see `docs/run-trace.md`) and fix the station, not the output.

The worked example is the trial target `janne022/andaluz-casa-nextjs`: a private
Next.js 16 repo with pnpm and vitest, GitHub Actions CI on `ubuntu-latest`
(lint, typecheck, test, build) and Vercel deploys from `master`. A merge there
reaches production. Substitute your own repo, branch and CI as needed.

Every `apipe` command in the code blocks of this file is checked against the real
command line by `tests/test_trial_runbook.py`, so a renamed command or flag fails
the test suite. Placeholders are written `<like-this>`.

## What is automated and what is not

Supervised mode means a person or the orchestrating session performs every
step below by hand, or hands a feature whose contract is approved and spec-verified
to `apipe run` (#275, #666), described after the table.

| Step | Status in this trial |
| --- | --- |
| `apipe run --harness claude` | on Linux, from an approved, spec-verified contract to a merge decision: it starts the workers (`claude -p`) under the controller's `ProcessSupervisor`, verifies each milestone, waits for CI, runs the reviewer and prints the merge decision. With `release.auto_merge` it then merges through `submit_release` and verifies the landing (#829). See "Running `apipe run`" below. |
| Install into the target (`apipe install claude`) | automated command |
| Owner draft to contract JSON | by hand: the orchestrating session asks the `planner` agent for a plan, then writes the contract file itself (the planner agent is read-only when spawned as a subagent) |
| `spec lint`, approvals, schedule, lease, verification request, QA admission, review record | controller commands, each run by hand |
| Implementation | by hand: the orchestrating session starts the `backend-worker` or `frontend-worker` subagent in a worktree; no adapter starts it (#274) |
| QA | by hand: the session runs `qa-judge` on the exact head and posts the verdict on the PR itself (`qa-judge` never writes to GitHub) |
| Merge | by `apipe run` with `release.auto_merge`; otherwise `merge-decision` and `merge-exec --confirm`, run by hand |
| `verify-milestone` | on Linux the CLI wires in the `ProcessSupervisor` and runs the command in its own session and process group with a scrubbed environment (no `APIPE_LEASE*`, `APIPE_WORKER*`, token, secret, credential, password or API-key variables); the journal records pgid, sid and env names. On Windows and macOS it is still refused with `verification_supervision_unsupported`: do not work around it, take milestone evidence from the target's CI (#276). |
| `submit-release` | refused with `release_disabled` unless `release.enabled: true` (#277, on in this repository); then it merges through `merge-exec`. |
| Approver and verifier names | plain strings (#279); only `approvals.require_signature` authenticates them, for test corrections and review verdicts. The controller catches self-approval by name, not a caller who lies. |

Say plainly in every trace note when you did something by hand that a station
should have done; that is the point of the trial.

### Running `apipe run`

```
apipe run --feature <f> --harness claude --worker-wait-hours 6 --ci-wait-hours 4
```

- **Linux only.** The run builds one `ProcessSupervisor` for the controller. Without
  one (Windows, macOS, no child subreaper) it exits 2 with
  `process_supervision_unavailable` before any worker starts.
- **Merging (#829).** With `release: {enabled: true, auto_merge: true}` in the
  manifest of the checkout `apipe` runs from, a run merges an approved,
  `mergeable` pull request and ends with `merged`. A pull request on the fixed
  pipeline paths, on a path in `release.owner_paths` (default: the agent
  instructions) or on a file a gate command names is left to the owner. The first
  line on stderr says whether this run will. `--no-merge` ends one run with the
  decision. A decision that is not `mergeable` (a CI job still running, for
  example) ends the run with exit 0 and a note that this run merged nothing; the run
  does not wait, so run the same command again. A merge whose outcome is not
  known is not repeated: check the pull request and follow the stop's command.
  With `release.full_suite` the merge also waits for that workflow to have
  succeeded on the exact head. `apipe run` starts it (once per head) and ends; run
  the same command again when it has finished. A failed suite is not started again
  by itself. The suite runs on the head, not on the merge result with a newer base,
  and it can be dispatched only once its file is on the default branch: until then
  nothing is merged.
  When it merges and when it stops: README, "`apipe run` merging on its own".
- **One process from the first worker to the merge decision.** Workers that hold a
  milestone lease are started through `Controller.spawn_supervised_process`, and
  only the process that started them can verify that they ended. Stay in the
  foreground, or under `tmux`/`screen`.
- **What a restart can continue from (#735, #817).** Run the same `apipe run`
  command again. It releases a worktree hold only when it can prove now, on Linux,
  that every recorded worker of the lease and the earlier `apipe run` have ended,
  and that no living process carries the lease's supervision token (#826).
  That covers a worker that finished normally (also a feature waiting in
  `QA_DEFECTS` for its repair worker) and one whose run crashed or was stopped.
  Otherwise it prints the lease and the reason (worker still running, earlier
  `apipe run` still running, a verify command an earlier run left running,
  incomplete record), starts no second worker and does
  not go on. You do not clear a hold by hand. A run that was stopped between a
  finished CI fix worker and its hand-over goes on too, and the lease it takes
  over leaves no hold (#824). A worker that finished after its run was killed
  hands over its result to the next run, which starts no second one: the result
  in its stream file, or a complete push (clean worktree, new commit on the
  remote branch, open pull request at it, moved since that worker started). A
  worker that ended without either gets one successor that continues on the
  unfinished changes (#826). A worker killed with its run costs nothing twice per
  contract (repair and CI fix: per head); from the third on it is a failed
  attempt of the milestone, one of the repair's two tries, or the end of the CI
  fix for that head. A run killed before its worker started counts the same way.
  Each killed call counts for the quota ceilings. A dependent milestone
  goes on in a changed worktree when its own ended worker was the last one
  there; otherwise the run stops with `stale_dependency_worktree`, the files and
  both heads. Edits you make in the feature's worktree count as the worker's. A run that was killed after it took a lease and
  before its worker started goes on too (#826). While an earlier worker may live,
  no second one starts, also when the run's state file is lost: the run waits
  (exit 3) and names the lease, except in the repair stage, where it stops with
  `owner_decision` (exit 1). A hold whose record cannot show what was started
  (from before these rules, or a run that ended during a worker start) stays: after checking that no worker runs on the worktree, continue
  in a new worktree outside it, on a new branch, as a new feature. The full rule is
  in "Releasing a stranded hold" in `docs/portable-lifecycle-contract.md`.
- **Waits.** The run waits `--worker-wait-hours` (default 4) for a running worker
  and `--ci-wait-hours` (default 4) for pending CI. A worker may run that long (at
  least one hour). Set the worker wait for the longest milestone you expect. Both
  limits are elapsed time on a monotonic clock, however long each read takes; a
  wait can end one read after its limit. On Linux that clock stands still while
  the machine is suspended. `apipe run` needs Linux, so on a Windows PC it runs
  under WSL; whether a sleeping Windows PC stops that clock in the same way has
  not been observed.
- **One run per feature, and a held worktree (#820).** A second `apipe run` of a
  feature, on the same controller database, exits 2 with `run_in_progress` and does
  nothing. The lock ends with the run that holds it, so after a stop, a wait or a
  killed run the next command is not refused for it. A run whose verification does
  not start because another verification or a writer lease holds the worktree
  (`worktree_verification_in_progress`, `verification_writer_active`) ends waiting
  (exit 3): nothing is charged, and a verification timeout noted before (below)
  stays noted. Every `resume:` line keeps the options of the run (`--db`,
  `--no-merge` and the others): run it as printed.
- **Verification limit (#841).** One verification run may take 300 s. A run that
  takes longer is ended with its process group and the belt stops with
  `owner_decision`: nothing is recorded, no budget is used and no worker starts.
  Run it again with `--verification-timeout SECONDS` (a whole number from 1 to
  86400); the stop's `resume:` line is that command with twice the limit used
  and the other options of the run. At 86400
  no higher limit exists: make the command faster; the line then has no limit
  option. The limit applies to the run it is given to, so repeat the option
  on later runs. The worktree reservation of a verification lasts longer than
  the limit set. A run that ends with this stop reads no merge decision, starts
  no full suite and merges nothing, also with `release.auto_merge` on. A timeout
  of `gh` while merging is not this stop: the merge's outcome is then not known
  (see "Merging (#829)").
- **Files a timed-out verification left (#841).** The belt never deletes them.
  The stop's `needed:` line names up to 10 dirty files and files that differ
  from the frozen harness, also git-ignored ones: remove or stash them, then run
  the `resume:` line. `git stash -u` does not remove ignored files; the line
  names those to delete. It also names a verification receipt of an earlier
  milestone that is gone or changed, with the content to restore. `git stash -u`
  also takes the receipts under `.apipe/artifacts/` where git does not ignore
  them, so stash only the named files. While the same milestone, head and
  contract stay, a verification that is refused because of what is left stops
  the same way (the stop's first line carries the refusal code), with no budget
  used and no worker. This ends when a verification runs, or with a new commit
  or contract: a committed change of the harness is then handled as without a
  timeout. Without the belt's state file (`belt/<feature>.json` beside the
  database), such a refusal is a failed attempt, as after any other cause.
- **How the CI wait works (#795).** The belt starts
  `gh event listen --follow` for the pull request (check suite completed, PR state
  changed, head changed) and reads CI once the listener has said it is attached.
  It then reads again when the listener writes anything, at most once in 10 s,
  and without an event after 5 minutes. Events only wake the belt: it takes
  results from the same read as before. Events are not replayed, so after a lost
  connection or a sleeping PC the 5 minute read catches up. A required commit
  status that is not a check suite sends no event, so its result can take 5
  minutes. A read that failed is repeated after 30 s, whether or not an event
  arrives in that time. Events need `gh` 2.105.0 or later, an account that has
  them, and a `github.com` repository. If the listener cannot be started, does
  not attach, ends or writes more than 1 MiB, the belt says so once
  (`CI events are not used`) and reads every 30 s for the rest of the run; an
  older `gh` works that way. The listener is ended with the wait, and carries
  `--timeout` so that it also ends by itself if the belt is killed outright
  (`SIGKILL`, or a killed process on Windows). Each wait creates or reuses a
  subscription, which GitHub expires after 24 hours; an account can hold a
  limited number.
- **Quota ceilings (#670).** The belt records the usage each worker and reviewer
  reports and checks, before each milestone dispatch, the totals of that milestone
  summed over its retries. Defaults: `APIPE_BELT_MAX_CALLS` 400 (turns),
  `APIPE_BELT_MAX_WALL_TIME_SECONDS` 14400 (4 h), `APIPE_BELT_MAX_TOKENS` 2000000
  (input + output; cache tokens are not counted). A total at or over a ceiling stops
  the run with `budget_exhausted`, naming the ceiling and the measured value. Usage
  the harness did not report is not measured and counts as nothing. Final-QA reviewer
  usage is recorded but belongs to no milestone, so it never blocks a dispatch. A
  value that is not a positive number exits 2 with `quota_invalid`.
- **Reviewer.** The `qa-judge` run holds no lease, so it is started as a plain child
  of the belt in the belt's session, with a process group of its own, and leaves no
  worktree hold.
- **What the reviewer loads (#781).** Nothing from the worktree or your user settings: managed settings, the
  station's guard hook, the role instructions and the belt's prompt. No project hooks, agents, skills, MCP
  servers or `CLAUDE.md`; it reads the worktree's files only as the code under review. It needs Claude Code
  2.1.248 or later (`claude --restricted`); `apipe run` stops with `claude_unsuitable` before any worker
  otherwise. Run the belt from a station outside the feature's worktree, or the reviewer is refused. Workers
  still load the worktree's settings, hooks, agents, skills and `CLAUDE.md`, so what one worker writes there
  reaches the next. Details: `docs/portable-lifecycle-contract.md`.
- **What the reviewer gets and cannot do (#747).** For the exact head the belt puts
  into its prompt: the approved contract; each milestone's current verification
  evidence (layer, environment, case ids, exit code); the last CI result the
  controller recorded for the head (state, and up to 100 check runs; commit
  statuses are not listed); the changed files and `git diff <base>...<head>`;
  and for a targeted review the defects the repair answers. `<base>` is the
  merge base of the head with the repository's default branch, both read from
  GitHub (never a local ref or branch), so a base branch merged into the feature
  is not shown as the feature's change; when GitHub does not answer, or the
  answer is not between the feature's base commit and the head, it is the
  feature's base commit, and the prompt says that merged changes are included.
  Files of the worktree that git does not track and no `.gitignore` ignores are
  counted and warned about, and so is an untracked `.gitignore` that no tracked
  `.gitignore` covers; the local exclude files are not applied. Files that a
  tracked `.gitignore` ignores are neither listed nor counted. All of it comes from the controller and git, not from the
  worker's report or the pull request text, and is marked as data. A part that is
  missing, unreadable or of another head or contract is named as missing. The
  reviewer can only read files in the worktree (`Read`, `Grep`, `Glob`): no shell,
  no tests, no gates, no `gh`, so it verifies nothing by running it, and green CI
  in the prompt says only what those checks ran. The prompt is one command-line
  argument of at most 131071 UTF-8 bytes. What does not fit is cut in this order,
  and the prompt says so: the names of untracked files (their count stays); file
  diffs, whole, the smallest being kept first, each named with its size for the
  reviewer to read in the worktree (it then sees the file, not the change); the
  middle of long defect texts, which the reviewer cannot read elsewhere; and last
  rows of the list of files (files the contract or its cases name are kept first),
  with the number not listed. When something is cut or unreadable the prompt
  says what is missing, and the reviewer is told to list under FOLLOW-UPS what it
  could not see; for files it cannot see it is told to read them in the worktree.
  Its verdicts stay `APPROVE` or `REQUEST_CHANGES`. A finding blocks if it is a
  regression or breaks a guarantee of the contract; a fail-open, a leaked secret
  or lost data in the changed code blocks even if the contract does not name it.
  Contract, evidence and
  rules are never cut: when they do not fit, the run stops with `owner_decision`
  (`prompt_too_large`) before a reviewer starts and without counting a try.
- **Repair after QA defects (#746).** When final QA records defects, the run starts
  one repair worker under a repair lease, records the pushed new head with
  `record_repair`, verifies every milestone again, waits for CI on the new head and
  asks the reviewer for the targeted review. A feature left in `QA_DEFECTS` by an
  earlier run continues the same way with the same `apipe run` command. The run
  stops (with `needed:` and `resume:`) when the repair worker twice ends without a
  pushed new commit, when the repaired head fails verification or CI, or when the
  targeted review finds defects after the second repair: the controller allows two
  repairs per contract (#823), and a targeted review that finds defects after the
  first starts the second by itself, with that review's defects. A repair
  lease needs the worktree at the recorded head; a `stale_dependency_worktree` stop
  means an earlier repair run left commits or edits there that were never recorded.
  A repair run that waited past its lease stops with `stale_or_fenced_lease`: run
  `apipe run` again. It releases the hold once it can prove the repair worker
  ended (#735); the pushed head is kept
  and no second repair worker starts for it. `apipe controller expire-leases`
  does not release a hold: it cannot prove that, and it only marks a lapsed lease
  expired. No command releases a repair lease for which a worker start is recorded
  without its process; after checking that no worker runs on the worktree, continue in a new
  worktree outside it, on a new branch, as a new feature. On the repaired head only an
  infrastructure failure (a controller wait included) is verified again by the next
  run, without a worker; the same one twice, or any other failure, stops for good.
- **Reviewer run that did not complete (#746).** Every completed reviewer run is
  recorded: without a usable approval (also a malformed, too long, cut or empty
  report) it is a defect. A run that did not complete (timeout, crash, usage
  limit, not started, end not established) never approves. It is not recorded and
  the next `apipe run` starts a new reviewer, for the first review and the
  targeted one; if what it wrote contains `REQUEST_CHANGES` (any case), it is
  recorded as a defect instead. A run is counted before it starts; after three on
  one head without a completed one the run stops with `budget_exhausted` and
  starts no further reviewer. A usage limit gives the count back.
- **Failed CI (#756).** A required check that concluded `failure` is given to a
  worker, and so is one that ended `cancelled` after a step of its own job failed
  (`ci.cancel_run_on_failure` ends a failing job like that; #792). The worker is
  told the check and the step, and messages say "cancelled after step X failed".
  The newest job of the check decides: a job without a failed step, a job whose
  steps cannot be read or tied to the check on this head, and a newer job that
  passed or is still running leave it "cancelled". The run files a failed attempt on the last milestone and starts one
  worker under `acquire_lease(ci_fix=True)` with the check names, links and a
  bounded excerpt, all marked as data. A pushed new head is verified and goes
  through CI again before any review; nothing recorded for the old head counts
  for it. There is one run per failed head and two per contract, fewer when the
  retry budget says so. A run without a new pushed commit counts as a failed
  attempt and stops with `budget_exhausted`; `apipe run` on the same head stops
  again without a worker, and goes on if the checks were re-run and pass. A fix
  run that did not start, returned no result or hit an infrastructure error is
  filed as an infrastructure failure instead: it spends no budget, the head gets
  one more run, and after two such runs the run stops with `owner_decision`. Once
  you fixed the cause, `apipe run` starts up to two more. A new budget after an
  exhausted one is granted only by the Python call
  `Controller.resolve_failure_decision`; no CLI command does it.
  No worker starts, and the run stops with `owner_decision`, when a required
  check was cancelled without a failed step, timed out, skipped or ended in another
  way than `failure`,
  when no required check is named, or when the head came out of the QA repair
  (the targeted review accepts no further commit). A check that never ran is a
  wait. If the CI fix run leaves the worktree off the head (unpushed commit,
  changed file), nothing is verified until you restore it. When the fix lease
  expired after a push on a milestone with dependencies, the stop says which
  `git reset --keep` commands to run.
- **A push whose pull request cannot be read (#792).** After a worker ends, the
  lookup of its PR is read up to three times. If it still does not show the
  worker's commit and the remote-tracking ref `refs/remotes/origin/<branch>` does,
  the run goes on from that commit: it is verified, and before CI is read the run
  looks for the PR again. Until GitHub shows the commit on an open PR of that
  branch there is no CI admission, review or merge decision. When `gh` does not
  answer, the run exits waiting (3): run `apipe run` again. When `gh` answers
  without it, the run stops with `owner_decision` (`pr_unconfirmed`): open or
  update the PR, then run `apipe run`. A milestone worker on a feature with no PR
  yet, for which GitHub answers that there is none, is a failed run as before, so
  that the retry opens one. A push that did not move the remote-tracking ref (a
  push to a URL, or a remote not named `origin`) is treated as not pushed.
- **New code after failed CI.** A commit pushed by hand is not picked up, and
  `approve-contract` is refused in this state. Only when no milestone depends on
  another and no QA review ran does a stop name
  `apipe controller invalidate-mutation --head-sha <pushed head>`, after which
  `apipe run` sends the milestones to workers again. Otherwise no command takes
  new code for the feature: finish the pull request by hand, outside the belt.
- **Station upgraded during a feature (#776).** You can upgrade the station and run
  `apipe run` again; do not upgrade the feature's worktree. A role file there is
  accepted when it equals the station's rendering, or when the working file, the
  index and `HEAD` all equal the same path at the base commit the controller
  recorded for the feature (line endings aside, a symbolic link never). The run
  then goes on with one `note:` naming those roles and the base commit; the note is
  printed with the run's result. The worker keeps the base commit's role file
  (`claude --agent` reads the worktree); the reviewer's verdict format comes from
  the station's prompt. The run stops with `agent_role_preflight_failed` for a role
  changed after the base, a missing role, a base commit that is unknown or cannot
  be read, or a base that is not an ancestor of `HEAD`; restore the file as the
  message says, or render this station's roles with `apipe agent init --force` and
  commit them. A role that a newer station adds is reported missing. `apipe agent
  doctor` still reports older roles as misconfigured.
  The upgrade can also stop a feature elsewhere, and the belt does not migrate
  these: a newer contract `schema_version` (no migration; re-plan), new required
  sections in a testing skill the target keeps in its own `skills/`
  (`INVALID_SKILL`), and a change to which files the frozen harness covers
  (`frozen_oracle_modified`). The guard that the worktree's hooks call is always
  the installed station's.
- **Testing skills.** The `testing-*` skills come from the target's `skills/`, else
  from the pipeline's source checkout, else from the installed wheel. If none has
  them the run exits 2 with `testing_skills_missing` and the paths it looked at,
  before any lease or worker.
- **Not covered here:** a live `claude` run (the tests use a stub executable),
  dependent milestones whose workers each add a commit (the controller verifies a
  dependent milestone only while its dependencies' evidence is for the current head).

## 1. Pre-flight checklist

Work through this once before the first feature. Tick every line.

- [ ] Host is WSL (Linux). CI admission (`observe-ci`) and process supervision
  need Linux. The trial checkout is inside the WSL filesystem (for example
  `~/src/andaluz-casa-nextjs`), not under `/mnt/c`.
- [ ] `uv --version` works (the push gates run through `uv`; without it the
  guard blocks the push).
- [ ] `claude --version` is 2.1.248 or later. `apipe run` refuses to start otherwise
  (`claude_unsuitable`).
- [ ] `gh api --help` lists `--slurp`. `apipe run` refuses to start without it
  (`gh_unsuitable`). Ubuntu 26.04's packaged gh 2.46.0 lacks it; the official
  release (https://github.com/cli/cli/releases) has it.
- [ ] `gh auth status` shows an account with access to the private target repo,
  with `repo` scope. `merge-decision`, `observe-ci` and `merge-exec` use it.
- [ ] `node --version` and `pnpm --version` match the target's `engines` and
  `packageManager` fields; `pnpm install --frozen-lockfile` succeeds.
- [ ] The target's own checks pass on a clean checkout of the default branch:
  `pnpm lint`, `pnpm typecheck`, `pnpm test`, `pnpm build` (names as in its
  `package.json`).
- [ ] The target's CI runs on pull requests and the required checks are named
  (for andaluz: lint, typecheck, test, build). `merge-exec` waits for all of them
  on the exact head.
- [ ] The agentic-pipeline checkout is in a stable place. The hook loads the
  guard from it; if it moves, re-run the installer with `--force`.
- [ ] The merge policy is agreed with the owner. For andaluz: merge on green CI
  after an independent `qa-judge` APPROVE on the exact head, no per-merge owner
  approval. If a merge breaks the live site, record a station defect and stop the
  next feature until it is fixed.

Install, in this order (from the agentic-pipeline checkout):

```bash
apipe install claude --repo <target-checkout> --dry-run
apipe install claude --repo <target-checkout>
apipe install doctor --harness claude --repo <target-checkout>
```

Show the owner the dry-run plan before the real install. Details and overwrite
rules are in `docs/install-claude.md`. Review
`.apipe/pipeline.yaml.proposed` in the target, commit it as
`.apipe/pipeline.yaml`, then run the installer again so it generates
`.github/workflows/pipeline.yml`. `doctor` must exit 0 before the first feature.
Open the install as its own PR on the target.

## 2. Per feature

Conventions used below:

- The controller database is the default `.apipe/artifacts/pipeline-v2/controller.db`
  under the directory you run from. Pass `--db` to `apipe controller` and
  `apipe run-trace` if you keep it elsewhere. Keep one database per trial.
- `<f>` is the feature id, for example `andaluz-test-setup`.
- `--idempotency-key` is any unique string for that call; a retry with the same
  key replays the first result. `--expected-revision` is the `revision` that
  `apipe controller status --feature <f>` printed last; refresh it after each call.
- Work in a worktree of the target under `.worktrees/<f>`, branch `claude/<f>`.

### Step 1: the owner's draft becomes a contract

The owner writes the requirement in plain words: the finished result, what must
be true, and what must never happen (see `docs/writing-requirements.md`).

1. The orchestrating session asks the `planner` agent to turn the draft into a
   plan with requirements, acceptance, risks and failure paths.
2. The session writes the contract JSON from that plan. The shape is the one in
   `tests/v2/fixtures/spec_lint_clean.json` (use it as the template).
3. Lint it. Findings are advice; they never block:

```bash
apipe spec lint <contract.json>
apipe spec lint <contract.json> --json
```

   Verification finds the tests of a slug case by a marker. Tag each test that
   proves a case with `@pytest.mark.case("<case-slug>")` (see
   `docs/writing-requirements.md`); `apipe spec lint <contract.json> --repo .`
   advises about milestone cases no test is tagged with. A case with no tagged
   test fails verification.
4. Hand the findings to the owner. The owner revises the draft or the contract.
   Repeat until the findings are gone or accepted on purpose.

Record every edit the owner makes after linting as a `spec` note (see "Recording"
below). That measures how much help requirement writing needs.

### Step 2: create the feature and approve it

Create the feature record. `--base-sha` is the target's default branch head the
worktree was cut from.

```bash
apipe controller create-feature --feature <f> --repository <owner/name> --worktree <abs-worktree-path> --branch claude/<f> --base-sha <sha> --idempotency-key <f>-create
```

If the feature is UI work (the contract sets `requires_product_direction`), the
product direction must be approved first. The worktree needs `PRODUCT.md`,
`DESIGN.md` and `design/APPROVED.md` (see `docs/design-workflow.md`). Read the
current hash, show the artifacts to the owner, and record the approval with the
hash the owner reviewed. The approver must differ from the requester and from
every worker.

```bash
apipe controller product-direction-status --feature <f> --json
apipe controller approve-product-direction --feature <f> --approver <owner-name> --requester <session-name> --artifact-hash <current-hash>
```

Approve the contract. The owner is the approver:

```bash
apipe controller approve-contract --feature <f> --contract-file <contract.json> --expected-revision <n> --approver <owner-name> --idempotency-key <f>-contract
```

`approve-contract` refuses a contract without `schema_version: 2` (or with any
other version); there is no migration, so re-plan an old-schema contract. It
also checks milestones at their effective defaults: an omitted `risk` is `high`
and omitted `surfaces` is `["controller"]`, so such a milestone needs an
invariant and a failure-path case.

Risk, surfaces, visible behaviour and invariants also choose the verification
layers (`unit` always; `integration` for db/api/auth/controller; `security` for
`risk: high` or db/auth; and so on, see `docs/writing-requirements.md`). Each
demanded layer needs a case of that milestone in a `coverage` row of that layer;
verification runs exactly those cases, never the pipeline's own PostgreSQL or
harness case. `approve-contract` refuses a missing one with `layer_without_cases`
(it names the milestone, layer and reason); `apipe spec lint <contract.json>`
reports it first. Fix it by adding a case in that layer, or by changing
`risk`/`surfaces` on purpose.

Record independent spec verification. Run the `spec-verifier` subagent against
the contract, then record its verdict. The verifier must differ from the
planner, from whoever approved the contract and from every worker. The contract
hash is computed by `approve-contract` from the contract text (sha256 of the
contract without its `contract_sha256` field, as canonical JSON: sorted keys,
separators `,` and `:`). Leave `contract_sha256` as the all-zero placeholder: it
is replaced by the computed hash, which the `approve-contract` output and the
`CONTRACT_APPROVED` journal event carry. A different non-zero value is refused
as `contract_hash_mismatch`, and `apipe spec lint` reports it as
`contract-hash-mismatch`. Do not hash the file by hand. Features approved before
this change keep the hash they were approved with; nothing rewrites stored rows.
Any change to the contract makes the verdict stale.

```bash
apipe controller record-spec-verification --feature <f> --verifier spec-verifier --planner planner --contract-hash <hash> --verdict ACCEPTED --finding "<one finding per flag>"
```

A `REJECTED` or `INCONCLUSIVE` verdict goes back to the owner (step 1), not
forward.

### Step 3: schedule, lease, implement, request verification

```bash
apipe controller status --feature <f>
apipe controller schedule --feature <f> --expected-revision <n> --idempotency-key <f>-schedule-1
apipe controller acquire-lease --feature <f> --milestone <milestone-id> --worker backend-worker --run-id <run-id> --expected-revision <n> --idempotency-key <f>-lease-1
apipe controller session-package --feature <f> --milestone <milestone-id>
```

`schedule` names the next ready milestone. `acquire-lease` is refused until the
spec verdict is ACCEPTED for the current contract hash. `session-package` prints
the pinned brief for the worker. Give it to the `backend-worker` (or
`frontend-worker` for UI) subagent, which works in the lease's worktree. The
worker never edits the owner's acceptance tests; a wrong test goes through an
approved test correction.

When the worker has committed, request verification for that head:

```bash
apipe controller request-verification --feature <f> --milestone <milestone-id> --lease-id <lease-id> --head-sha <sha> --summary "<what changed>" --expected-revision <n> --idempotency-key <f>-verify-1
```

`verify-milestone` is the independent re-execution step. It runs on Linux and is
refused elsewhere (#276). If you skip it, run the target's own checks in the worktree
(`pnpm lint`, `pnpm typecheck`, `pnpm test`, `pnpm build`) and let CI be the
evidence. If the worker dies, use `apipe controller recover-worker`
(see `docs/pipeline-v2/operator-runbook.md`).

### Step 4: CI, then QA

Push the branch and open the PR on the target (`git push origin HEAD:refs/heads/claude/<f>`, then `gh pr create`). The PR body needs `## Requirements`, `## Acceptance` and
`## Decisions`. The push guard runs the gates.

Let CI finish. On Linux, record it through the observer, which reads the PR's
exact head and admits only a passed receipt:

```bash
apipe controller observe-ci --feature <f> --pr <pr-number>
apipe controller request-qa --feature <f> --head-sha <sha> --pr <pr-number> --expected-revision <n> --idempotency-key <f>-qa-1
```

`process-ci --ci-state SUCCESS` is refused by design; do not try it. A
refusal from `request-qa` (for example missing milestones, CI not green on this
head) is a finding: note it with `--code`.

Then run the `qa-judge` subagent on the exact head SHA, in a fresh context that
did not write the code. `qa-judge` is read-only: the session that asked for the
review posts the verdict as a PR comment, and records it in the controller. The
reviewer name must differ from `--author`.

```bash
apipe controller record-review --feature <f> --report-file <qa-judge-report.md> --reviewer qa-judge --reviewer-role qa-judge --author backend-worker --review-url <pr-comment-url> --expected-revision <n> --idempotency-key <f>-review-1
```

`--report-file` (`-` reads stdin) takes the final message of `qa-judge` as it is (save
it unchanged: no heading or note, and the part before the json block stays within the
3000 byte cap of `apipe ticket check-report`) and gives the head, the verdict and the findings (`APPROVE` is `APPROVED`,
`REQUEST_CHANGES` is `DEFECTS_FOUND`, `CANNOT_JUDGE` is `INCONCLUSIVE`); do not
retype them. Without a report, give `--head-sha` and `--verdict` by hand.
Verdicts are `APPROVED`, `DEFECTS_FOUND`, `INCONCLUSIVE`, `REJECTED_VISUAL` and
`REJECTED_A11Y`; the last two cannot come from a report and use `--verdict`. On
`DEFECTS_FOUND` by hand, pass the defects with `--defects-json`. The worker repairs, then:

```bash
apipe controller record-repair --help
apipe controller verify-targeted --help
```

(use their `--help` for the exact arguments, and see the operator runbook for the
budget: one substantive review, up to two more after a new commit replaced an
approved head, and two repairs per contract). A failed `verify-targeted` takes the
defects with `--defects-json`; without them no second repair starts. `record-repair` needs
the real commits: the controller reads old head..new head in the feature worktree and
refuses unless `--affected-path` is exactly the set of changed paths (repo-relative
POSIX, no `./`, no duplicates); `--repair-diff` is a description. A push after the
verdict changes the head: every earlier verdict and CI result is stale, so
re-run CI, admission and review on the new head.

The repo's merge bar applies: a finding blocks only if it is a regression
against the base branch or breaks a guarantee the PR states. Everything else
becomes a follow-up issue.

### Step 5: merge

A run with `release.auto_merge` has done this step itself. Otherwise, or when the
run stopped because the change is the owner's to merge:

Check the verdict, then merge. `merge-exec` without `--confirm` only prints the
verdict. With `--confirm` it merges and targets the exact head.

The gate condition runs the diff gates, and every gate without a CI job, on this
machine. A command gate with its own job in the generated workflow is read from
that job on the exact head instead (#838), so the machine does not need the
gate's toolchain, and the test suite is not run a second time before the merge.
A queued or running job says that it waits: decide again when CI has ended. A PR
that changes a workflow, the manifest, an extension or `.apipe/pipeline/` runs
every gate locally, so there the machine does need the toolchain. So does a gate
with `env`, `e2e` with `services` or a journeys pre-check, and `contract-drift`.
A run made before the PR's base branch was changed does not count: push a commit.

```bash
apipe merge-decision --repo <owner/name> --pr <pr-number> --repo-path <target-checkout> --base origin/master --feature <f> --db <controller.db>
apipe merge-exec --repo <owner/name> --pr <pr-number> --repo-path <target-checkout> --base origin/master --feature <f> --db <controller.db>
apipe merge-exec --repo <owner/name> --pr <pr-number> --repo-path <target-checkout> --base origin/master --feature <f> --db <controller.db> --confirm
```

`--feature` names the controller feature whose final QA receipt is the review
(#794); `--db` defaults to `.apipe/artifacts/pipeline-v2/controller.db` under the
current directory. Without `--feature` the review condition reads kanban
provenance, which a Claude run does not have, so the verdict cannot be
`mergeable`. `apipe run` and `submit-release` name the feature themselves. The
receipt is local: GitHub did not authenticate it. A negative review comment that
names the head still blocks. So does a feature worktree that git cannot read,
with or without `approvals.require_signature`: keep the worktree until the PR is
merged. A run that ended with a merge decision before this
update gives a new one when `apipe run` is started again.

Use `--base origin/master` for andaluz (the default is `origin/main`). A change
to the pipeline itself (`.github/workflows/**`, `.apipe/pipeline.yaml`, the
vendored gates, extensions or the guard's configuration) needs
`--workflows-change-approved`, which records the owner's out-of-band approval;
do not pass it on your own. `submit-release` cannot pass that approval: use
`merge-exec` for such a change. Never merge with plain `gh pr merge`.

After the merge, check the deployment on Vercel is healthy and look at the live
site. A merge you made yourself, on GitHub or with `merge-exec`, is recorded by
the next `apipe run` of the feature (#855), which merges nothing; keep the
feature's worktree until then. Note the merge commit with `apipe run-trace note`
(section 3).

`verify-landing` records the same by hand: of a feature that is `QA_APPROVED`
and merged by hand, or `MERGING`, the state `submit-release` (by hand or in a
run) sets when it requests a merge. If that landing is not recorded yet, use the
merge commit:

```bash
apipe controller verify-landing --feature <f> --landing-sha <merge-commit> --target-branch master --idempotency-key <f>-landing
apipe controller evaluate-release --feature <f> --expected-head-sha <sha>
```

`evaluate-release` is read-only evidence. `submit-release` is disabled unless
`release.enabled: true` is set in the `.apipe/pipeline.yaml` of its `--repo` root,
which is the current directory by default (README, "Release"); this repository
has it on. `merge-exec` stays the manual merge command; it writes nothing to the
controller, so record its merge with `apipe run` or `verify-landing`.

## 3. Recording: what to note at each step

Record with `apipe run-trace note` the moment it happens, not at the end. The
station vocabulary and event mapping are in `docs/run-trace.md`.

```bash
apipe run-trace note --feature <f> --kind intervention --station <station> --reason "<what you did by hand>" --ref <pr-or-commit-or-url>
apipe run-trace note --feature <f> --kind defect --station <station-that-should-have-caught-it> --found-at <station-where-found> --reason "<what was wrong>" --ref <pr-or-commit-or-url>
apipe run-trace note --feature <f> --kind observation --station <station> --reason "<what you saw>" --code <refusal-code>
```

- `--kind intervention`: you did something a station should have done. `--station`
  is the station whose job it was.
- `--kind defect`: `--station` is the station that SHOULD have caught it,
  `--found-at` is where it was found. Found later than it should have been is
  "found late", the number to bring down.
- `--kind observation`: anything useful that is neither.
- `--code`: add it every time the controller refused you. The controller journals
  its own refusals (`run-trace.md`); `--code` is for one you saw outside it.
  Use the `code` field of the refusal output, for example
  `spec_verification_required` or `ci_receipt_required`.
- `--ref`: the PR, commit or URL that shows it.

| Step | Note when | Station |
| --- | --- | --- |
| 1 draft, lint | the owner edits the draft after linting; lint found something it should not have missed, or missed something found later | `spec` |
| 2 product direction | the owner rejects or changes the direction | `product-direction` |
| 2 contract | you hand-edit the planner's contract; the contract was ambiguous or incomplete | `planner-contract` |
| 2 spec verification | a verdict was wrong or missing a gap found later | `spec-verification` |
| 3 worker | you fixed code or a test by hand; the worker broke an acceptance test; a lease or checkpoint problem | `worker` |
| 3 verification | you skipped `verify-milestone` (always, off Linux) | `milestone-verification` (observation, `--code verification_supervision_unsupported`) |
| 4 CI | CI failed for a cause the pipeline should have caught earlier, a flaky or offline runner | `ci` |
| 4 QA | a defect reached `qa-judge`, or QA missed one later found | `qa-review` |
| 4 gates | a diff gate fired or should have | `gate:<name>` |
| 5 merge | `merge-decision` blocked unexpectedly; a merge broke production | `release` |
| any | the pipeline itself misbehaved: a controller bug, a hook error, a missing tool | `pipeline-tooling` |

A defect found in production after a merge is `--found-at release`. The
station to blame is the earliest one that could have caught it, usually `spec`
or `qa-review`.

## 4. Reading the report and filing a station defect

```bash
apipe run-trace report --feature <f>
apipe run-trace report --feature <f> --json
apipe run-trace report --all
```

Read the summary, top down:

1. **interventions by station**: where a person had to step in. The target is
   fewer per feature over the trial.
2. **defects by escaping station** and **by where found**: the station that
   should have caught the defect, against where it surfaced. The gap between the
   two is the "found late" count.
3. **refusals by code**: which rules fired. With `--all`, refusal codes defined in
   the controller but never recorded are "never seen in the trace", not proof a
   rule is dead.
4. **failure attempts by classification** and **unmapped event types**: the second
   should be `none`; anything else is a tooling bug.

One incident is a sample, not a pattern. File a station-defect issue when a
station escaped the same kind of defect more than once across features, or once
when the harm is severe (a broken production site, a leaked secret). Otherwise
keep noting and wait for the next feature.

Issue template (title: `Station defect: <station>: <one line>`):

```
## Station
<spec | planner-contract | spec-verification | worker | ci | qa-review | release | gate:<name> | pipeline-tooling>

## What escaped
<the defect, in one or two sentences, and its class if known (spec-gap,
missing-negative-test, test-weakening, logic-bug, integration-regression,
security, docs-drift, tooling)>

## Trace
- feature(s): <ids>
- found at: <station>, how late: <n stations later>
- run-trace report excerpt: <paste the lines for the notes and the summary counts>
- evidence: <PR, commit, review comment URLs>

## Why the station let it through
<what the station checks today and what it does not>

## Proposed change to the station
<a check, a rule or a prompt change in the station, not a correction of the output>

## How we will know
<an acceptance check: a test that fails without the change, or a trace count that should move>

Part of #265.
```

Fix the station, not the output. A fix that only corrects one PR is recorded as
an intervention and does not close the issue.

## 5. Stopping rules

Stop the line and put the finding to the owner when:

- a controller refusal cannot be explained, or the same refusal repeats;
- the same station escapes a defect on two features in a row;
- a merge breaks the live site (the next feature does not start until the station
  defect is fixed);
- round 3 of review still requests changes (the repo's round limit);
- you would have to weaken an acceptance test, a gate or a guard to proceed.

Do not bypass the guard (`PIPELINE_GUARD_DISABLE=1`) during the trial. If it
blocks something legitimate, note it as `pipeline-tooling` and ask the owner.
