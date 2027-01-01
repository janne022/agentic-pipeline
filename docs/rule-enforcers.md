---
doc_id: rule-enforcers
kind: feature
title: "Rule to enforcer table"
status: current
covers:
  - src/agentic_pipeline/enforcers.py
  - tests/test_rule_enforcers.py
file_hashes:
  - 7fdd999666b1 src/agentic_pipeline/enforcers.py
  - 7fa4d90fe535 tests/test_rule_enforcers.py
fingerprint: sha256:bcf6850d702dac986976c471eceffb10a19afda967d798fe5dee52b6cbf608f3
---

# Rule to enforcer table

Which rule of the root `AGENTS.md` is enforced by what, and whether it ever
stopped anything (#475). NORTH-STAR says to remove rules that never fire; this
table is where to find them. `CLAUDE.md` only imports `AGENTS.md`. The managed
"Pipeline rules" block of `AGENTS.md` is covered too.
`tests/test_rule_enforcers.py` keeps the table true: it needs no network and
fails when a named enforcer is missing, a quote is gone from `AGENTS.md`, or a
new rule has no row.

## Format

- **Rule**: one or more exact quotes from `AGENTS.md` (white space normalised),
  each unique in the file, joined with `<br>`. Rows follow the order of the file.
- **Enforcers**: typed forms joined with `<br>`, from this closed set:
  - `gate:<name>`: a gate of `.apipe/pipeline.yaml` or a canonical gate of the manifest;
  - `ci:<job>`: a job of `.github/workflows/pipeline.yml`;
  - `hook:<id>`: a rule id of the guard (`guard_plugin.RULE_IDS`);
  - `test:<path>::<name>`: a test function that exercises the rule;
  - `code:<path>::<name>`: a function or class that implements it, with no rule id;
  - `github:<setting>`: a repository setting, checked by hand through the GitHub API
    (listed in the test: `main-ruleset-required-unit`, `main-ruleset-pull-request`);
  - `lint:ruff:<code>`: a ruff rule selected in `[tool.ruff.lint]` of `pyproject.toml`
    (`select` covers a code by prefix; `ignore` removes it);
  - `lint:mypy:<setting-or-module>`: a `[tool.mypy]` key that is set (for example
    `strict`), or a module that `files` or a `[[tool.mypy.overrides]]` entry configures;
  - `contract:<name>`: the `name` of a `[[tool.apipe.architecture.contracts]]` entry of
    `pyproject.toml`, or of a `layers`, `forbidden` or `independent` entry of the manifest's
    `architecture:` section (#601; this repository's manifest has none);
  - `none:#<n>`: nothing enforces it; `#<n>` is an open issue about enforcing or
    dropping it. `none:#475` means no better issue exists yet. `none` is never mixed
    with another form.
- **Covers**: what the enforcer really checks, when that is less than the whole rule.
- **Evidence**: a PR, issue or CI run (full URL or number) where the rule stopped
  something, or `none found`. Search done on 2026-12-04: PR and issue titles of the
  repository for each guard rule id, the failed `pipeline.yml` runs (the failing
  jobs of the latest 140), and the issues cited below. The guard's refusals are in
  the activity ledger of the machine that ran the session, not in the repository,
  so a refusal that stopped something real is not findable here.

## Decisions name their enforcer

Every `accepted` record of `docs/decisions/*.md` carries a non-empty `enforced_by:`
list in its front matter, in the forms above (#602). The decisions compiler
(`apipe decisions index --write`, `apipe decisions check`) rejects a record without it,
an unknown form, and an enforcer that does not exist, naming the record, the entry and
the reason. Other statuses may carry the field and are checked if they do. The checks
live in `src/agentic_pipeline/enforcers.py`, shared with `tests/test_rule_enforcers.py`.
`.apipe/decisions.json` and `apipe decisions list|get` show it, and `apipe install doctor`
reports an accepted record without it.
When nothing enforces a decision, write `none:#<issue>` with an issue about enforcing
or dropping it; do not invent an enforcer. A plan that introduces a structural rule
names the lint rule, contract or test that enforces it (the planner and spec-verifier
roles say so).

## Coverage rule

A unit of `AGENTS.md` is a rule when it is a list item (a line starting `- ` or
`1. `, with its wrapped lines; a nested item is its own unit), or a sentence with
an imperative marker (see `MARKER_RE` in the test). Headings and code fences are
skipped. Every unit must hold a quote of a row below, of the guidance or of the
exclusions, and a quote is listed once over the three tables. Under a "Rules"
heading (the managed block), its subheadings included, every sentence, with or
without a marker, must hold a quote of a row that names an enforcer.

The limit of the check: it finds text, not meaning. A sentence in a paragraph
that holds none of the marker words is not seen ("Sign your commits."), and the
markers are exact words, so "ensures" or "avoids" do not count. A sentence added
to a unit that already holds a quote is covered by that quote. Review catches
these; a list item is always seen.

## Rules

| Rule | Enforcers | Covers | Evidence |
|---|---|---|---|
| is the installed guard | test:tests/test_claude_code_setup.py::test_settings_wire_the_hook_and_the_mcp_server<br>test:tests/test_claude_code_setup.py::test_this_repo_runs_the_installed_guard_and_nothing_else | that the settings wire the guard hook; not the "enforced only after merge" rollout fact | none found |
| An unset `APIPE_HOME` blocks every call; restart sessions after pulling a settings change. | test:tests/test_hook_fail_closed.py::test_unset_apipe_home_blocks_the_repo_command | the block; not the restart | none found |
| plus the main-thread fence: the main session may not Write/Edit in the work tree (subagents may), so it delegates. | test:tests/test_guard_main_thread_fence.py::test_main_write_inside_repo_refused<br>code:src/agentic_pipeline/guard_hook.py::main_thread_fence | Write/Edit tools only; Bash writes by the main thread are an accepted gap | none found |
| no push to `main`/`master`, and no push without an explicit refspec.<br>Any `git ... push` in the command text counts, even in a script or a commit/PR message. | hook:G-A<br>test:tests/test_claude_code_setup.py::test_hook_blocks_default_branch_and_ambiguous_pushes<br>test:tests/test_pipeline_guard.py::test_message_text_naming_a_default_branch_push_is_refused | all | none found (#314 counted G-A refusals in a trial, all false positives) |
| no git command aimed outside the session's workspace; | hook:G-B3<br>test:tests/test_claude_code_setup.py::test_hook_blocks_git_aimed_outside_the_workspace | all | none found (#314 counted G-B3 refusals in a trial, all false positives) |
| no destructive database command on a name that is not test/CI-only; | hook:G-C<br>test:tests/test_claude_code_setup.py::test_hook_blocks_destructive_sql_on_a_non_test_database | all | none found |
| no hand writes to an installed profile's skill copies; | hook:G-D<br>test:tests/test_claude_code_setup.py::test_hook_blocks_a_write_to_an_installed_profile_skill | all | none found |
| no writes to the files that configure the guard<br>Only the owner changes them, or `apipe install claude` outside the session; agents cannot; | hook:G-E<br>test:tests/test_guard_config_protection.py::test_write_tools_are_refused_for_each_protected_path | writes the guard recognises (a pattern guard); not who may change them | #395 (a G-E false positive; not a catch) |
| no shell command over 256 KiB (refused; write large content with the Write tool or to a file); | hook:G-Z<br>test:tests/test_pipeline_guard.py::test_an_oversized_command_is_refused_not_checked | all | none found |
| no `sleep`/`Start-Sleep` polling (G-P): a background command notifies you. | hook:G-P<br>test:tests/test_guard_nudge.py::test_poll_refused | all | none found (the 70 polling loops of #424 predate the rule) |
| Shell `grep`, `rg`, `find`, `cat`, `head`, `sed -n` is allowed but gets a hint to use the Grep and Read tools. | test:tests/test_guard_nudge.py::test_grep_allowed_with_additional_context | the hint, which never blocks | none found |
| A push also runs the `secrets`, `g0-laziness` and `db-guard` diff gates through `uv run`; without `uv` on PATH the push is blocked. | gate:secrets<br>gate:g0-laziness<br>gate:db-guard<br>test:tests/test_claude_code_setup.py::test_push_gates_block_a_branch_that_adds_a_secret | the secrets gate on a push; not each gate or the missing `uv` case | none found |
| `PIPELINE_GUARD_DISABLE=1` is the deliberate bypass.<br>A guard that cannot start or crashes blocks (exit 2). | test:tests/test_hook_fail_closed.py::test_installed_hook_maps_a_crashing_venv_python_to_a_block<br>test:tests/test_hook_fail_closed.py::test_any_status_other_than_0_or_2_blocks | the fail-closed part | none found |
| `planner`, `researcher`, `spec-verifier`, `backend-worker`, `frontend-worker`, `qa-judge` (roles defined in #146) | test:tests/test_claude_code_setup.py::test_agents_define_the_canonical_roles_with_least_privilege | the role set and tool limits | none found |
| Edit `skills/`, never the copies. | test:tests/test_claude_code_setup.py::test_rendered_skills_match_their_sources | a copy that differs from its source; editing both passes | none found |
| `apipe` (approved on first use) gives read-only graph and decision queries. | test:tests/test_claude_code_setup.py::test_settings_wire_the_hook_and_the_mcp_server | that the server is wired; not that it is read-only | none found |
| `apipe-dev` (dev-only) runs routine shell jobs and returns bounded summaries; how to use them is in each role file under `src/agentic_pipeline/agent_roles_data/`.<br>It runs `git`, `gh`, `uv` and `wsl`, but writes neither tracked files nor GitHub. | test:tests/test_dev_mcp.py::test_bound_payload_cuts_whole_rows_and_reports_them | the byte bound; not the no-write claim | none found |
| impeccable and Emil Kowalski's skills are vendored; do not edit them. | test:tests/test_claude_code_setup.py::test_vendored_skills_are_rendered_byte_for_byte | that the rendered copy equals the source; not that the source is unedited | none found |
| Gates `pr-checklist`, `decision-citation`; decisions: `.apipe/decisions.json`. | gate:pr-checklist<br>gate:decision-citation<br>ci:pr-checklist<br>ci:decision-citation<br>test:tests/test_decision_citation_gate.py::test_change_under_an_accepted_scope_without_a_citation_fails | the PR body headings and the citation of a decision whose scope the diff touches | https://github.com/janne022/agentic-pipeline/actions/runs/43536432324 (pr-checklist: missing headings)<br>https://github.com/janne022/agentic-pipeline/actions/runs/44903278148<br>https://github.com/janne022/agentic-pipeline/actions/runs/44860733027<br>https://github.com/janne022/agentic-pipeline/actions/runs/44685011283 |
| Vendored code is excluded from the diff gates only through the `vendored:` list | test:tests/test_vendored_trees.py::test_vendored_skipped_nonvendored_still_flagged | the gates skip only listed trees | PR #534 (an escape through a forged path, fixed; not a catch) |
| Never edit vendored files to add allow markers. | none:#475 | nothing; a gate on added markers in vendored directories is decided and still open in [#475](https://github.com/janne022/agentic-pipeline/issues/475) | none found |
| Use `PYTHONUTF8=1 uv run apipe ci-template --repo .`. | test:tests/test_ci_workflow_runs_the_ladder.py::test_committed_workflow_is_exactly_what_the_generator_emits | a workflow that differs from the generator output; not the command or the env var | none found |
| `qa-judge` is told to stay read-only, but it has Bash; no sandbox enforces it. | test:tests/test_agent_roles.py::test_reviewers_are_read_only | no write tool in the role; Bash is unrestricted, as the rule says | none found |
| `unit`, `pr-checklist` and `decision-citation` are required on `main`, and every pipeline job must pass. | github:main-ruleset-required-unit | ruleset 23960963 requires `unit`, `pr-checklist` and `decision-citation` on `main`; other jobs may fail without blocking a merge | none found |
| A green run counts only for the head SHA it ran on. | test:tests/test_ci_admission.py::test_receipt_for_a_different_head_is_refused | the controller's admission of a CI receipt; not a human merge | none found |
| Issues labelled `triage` are the owner's drafts: agents may expand, review and comment on them when asked, but never plan or implement them until the owner removes the label.<br>`apipe ticket new` refuses such an issue. | code:src/agentic_pipeline/tickets.py::refuse_held_issue<br>test:tests/test_ticket_hold.py::test_hold_label_is_refused_and_leaves_no_file | `apipe ticket new` for the issue of `--issue` or of the ticket id; not planning or implementing without a ticket, and not when the labels cannot be read | none found |
| `uv run apipe labels work` lists pickable issues. | test:tests/test_labels_hold.py::test_work_lists_open_issues_without_hold_labels | the listing | none found |
| Layers and forbidden imports are contracts in `[tool.apipe.architecture]` of `pyproject.toml`, checked by `tests/test_architecture.py` in the `unit` job. | test:tests/test_architecture.py::test_contract_holds<br>test:tests/test_architecture.py::test_the_layers_of_the_ticket_are_all_written_down<br>test:tests/test_architecture.py::test_banned_calls_fail<br>test:tests/test_lint.py::test_lint_matches_baseline<br>test:tests/test_types.py::test_types_match_baseline | ruff (S602/S604/S605) also flags `shell=True` repo-wide and mypy --strict checks the guard modules, `role_names`, `_controller_git` and `controller` (#600, #618), both as ratchets against a baseline that may only shrink; the guard stays standard library only and isolated, `repo_graph` is a library, entry points are not imported, the controller runs no subprocess outside `_controller_git`, no `os.system`, no `shell=True`; each exception names an issue | none found (new in #599, #600) |
| Never push `main`/`master`, and never push without an explicit refspec. | hook:G-A<br>test:tests/test_claude_code_setup.py::test_hook_blocks_default_branch_and_ambiguous_pushes<br>github:main-ruleset-pull-request | a push to `origin` from a shell tool; a push to another named remote is not refused; the ruleset requires a PR on `main` here (bypass actors not checked) | none found |
| It needs `## Requirements` and `## Acceptance`, and `## Decisions` citing each accepted decision (backticked key) whose scope the diff touches. | gate:pr-checklist<br>gate:decision-citation<br>test:tests/test_prchecklist_supplychain.py::test_missing_acceptance_is_violation<br>test:tests/test_decision_citation_gate.py::test_change_under_an_accepted_scope_without_a_citation_fails | the two headings and the citation, in CI on a pull request; the gates run once the manifest is committed, and block a merge only where they are required checks | https://github.com/janne022/agentic-pipeline/actions/runs/44903278148 |

## Guidance

Not rules: nothing enforces them, and they are kept because they help (#475,
owner decision of 23 December 2026). `AGENTS.md` says "guidance" where each one
stands, or it stands under a "Guidance" heading, and the test fails when neither
holds. A quote is never listed both here and under "Rules".

The managed "Pipeline rules" block has a "Rules" and a "Guidance" part. Its
source is `RULES_BODY` in `src/agentic_pipeline/install_claude.py`, shipped to
targets, so "Rules" there holds only what an installed target refuses. Every
sentence under "Rules" needs a row above with an enforcer.
A target whose manifest pins a released wheel gets the same block with another
"Gates." command (`apipe gate`); the test checks the table against that
rendering too.

| Guidance | Why no rule |
|---|---|
| read [`NORTH-STAR.md`](NORTH-STAR.md) first. | no enforcer; owner decision in #475 |
| to mention one, write the message to a file and pass `-F <file>`, under `.apipe/scratch/` (git-ignored) or in the session scratchpad, not in the work tree root or `.worktrees/`; | no enforcer; owner decision in #475 |
| UI work follows `docs/design-workflow.md`: design is stored under `design/` (plus `PRODUCT.md`, `DESIGN.md`) before React is built, and presentational components stay separate from logic. | no enforcer; owner decision in #475 |
| to hand over to a subagent, write a ticket and run `apipe ticket brief` (`docs/tickets.md`). | no enforcer; owner decision in #475 |
| a PR whose acceptance asks for it is not finished without one. | no enforcer; owner decision in #475 |
| Review independent PRs concurrently. | no enforcer; owner decision in #475 |
| Workers and `qa-judge` run on Sonnet. | no enforcer; owner decision in #475 |
| The orchestrating session writes executable plans | no enforcer; owner decision in #475 |
| A rewrite of security-sensitive parsing such as the guard states its threat model and accepted gaps. | no enforcer; owner decision in #475 |
| Independent work must not wait behind an epic-sized base. | no enforcer; owner decision in #475 |
| Work in a worktree (for example under `.worktrees/`). | no enforcer; owner decision in #475 |
| Push with `git push origin HEAD:refs/heads/<branch>` and open a PR. | G-A refuses the pushes under "Rules"; this form and opening a PR are not enforced; owner decision in #475 |
| Never commit to `main`/`master` either. | a local commit is not refused; owner decision in #475 |
| Write `none` under `## Decisions` if no decision applies. | `decision-citation` asks only for the keys that apply; owner decision in #475 |
| Run a gate locally with | a command, no enforcer; owner decision in #475 |
| An intentional finding gets a reviewed inline marker such as `# g0:allow:secrets <ref>`; do not weaken a gate. | no enforcer for the review or for weakening; owner decision in #475 |
| Edit `.apipe/pipeline.yaml`, then regenerate `.github/workflows/pipeline.yml` with `apipe ci-template --repo .`.<br>Never hand-edit the generated file. | no enforcer in an installed target; in this repository the `unit` job fails on a workflow that differs from the generator output (the row under "Rules" for this file); owner decision in #475 |
| The agent that wrote a change does not approve it. | no enforcer; owner decision in #475 |
| Before merge, run the `qa-judge` subagent on the PR's exact head SHA; it never writes to GitHub, the requesting session posts the verdict. | the role has no write tool; the run and the posting are not enforced; owner decision in #475 |
| A finding blocks only if it is a regression against the base branch or breaks a guarantee the PR itself states.<br>Anything else becomes a follow-up issue and the reviewer approves. | no enforcer; owner decision in #475 |
| At most 3 review rounds per PR.<br>If round 3 still requests changes, stop and put the remaining findings to the owner. | no enforcer; owner decision in #475 |
| One concern per PR.<br>Keep refactors of security-sensitive code separate from features. | no enforcer; owner decision in #475 |
| Acceptance items must be checkable<br>Open-ended investigation goes in a follow-up issue. | no enforcer; owner decision in #475 |
| Base a PR on the default branch unless it truly needs another unmerged PR. | no enforcer; owner decision in #475 |
| Use the code graph and decision tools.<br>The `apipe` MCP server is read-only. | no enforcer; owner decision in #475 |
| Before changing or reviewing a symbol, use `graph_definition` to locate it | no enforcer; owner decision in #475 |
| Before writing a PR's `## Decisions`, check `decisions_list` / `decisions_get` for accepted decisions whose scope the diff touches. | the citation is a rule; the lookup is not enforced; owner decision in #475 |
| If a tool reports no snapshot, say so and fall back to Grep | no enforcer; owner decision in #475 |

## Not a rule

Text with an imperative marker that states a fact, a command or a purpose, so
there is nothing to enforce.

| Not a rule | Reason |
|---|---|
| It says what the pipeline is for and which changes are worth making | describes NORTH-STAR.md |
| the guard hook, the gates and the role split are enforced or expected, not optional. | summary of the rules below |
| Core rules are in the "Pipeline rules" block below. Additions: | a pointer |
| Internals: "The guard" in `docs/install-claude.md`. | a pointer |
| Full suite: `uv run pytest -q`. | a command, not a duty |
| Linux CI is authoritative. | a fact about CI |
| Some tests need bash/WSL and fail on plain Windows. | a fact about the suite |
