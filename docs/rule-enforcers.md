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
  - 49d897d8edea tests/test_rule_enforcers.py
fingerprint: sha256:c58454308fde3200dc8d880c84e8a235ef9a91e27a6184828b8d90d8fa044148
---

# Rule to enforcer table

Which rule of the root `AGENTS.md` is enforced by what, and whether it ever
stopped anything (#475). NORTH-STAR says to remove rules that never fire; this
table is where to find them. There is no root `CLAUDE.md`. The managed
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
| The main session does not edit files in the work tree; it delegates to subagents. | test:tests/test_guard_main_thread_fence.py::test_main_write_inside_repo_refused<br>code:src/agentic_pipeline/guard_hook.py::main_thread_fence | Write/Edit tools only; Bash writes by the main thread are an accepted gap | none found |
| Any `git ... push` in a command's text counts as a push, even inside a commit or PR message. | hook:G-A<br>test:tests/test_claude_code_setup.py::test_hook_blocks_default_branch_and_ambiguous_pushes<br>test:tests/test_pipeline_guard.py::test_message_text_naming_a_default_branch_push_is_refused | all | none found (#314 counted G-A refusals in a trial, all false positives) |
| Without `uv` on PATH, a push is blocked. | code:src/agentic_pipeline/guard_adapter.py::push_gate_failures | the gates run through `uv`, and a gate that cannot start blocks the push; in checkout mode the refusal is the generic internal-error one, which names `uv` | none found |
| Edit `skills/`, never the copies in `.claude/skills/` | test:tests/test_claude_code_setup.py::test_rendered_skills_match_their_sources | a copy that differs from its source; editing both passes | none found |
| Vendored code is excluded from the diff gates only through the `vendored:` list | test:tests/test_vendored_trees.py::test_vendored_skipped_nonvendored_still_flagged | the gates skip only listed trees | PR #534 (an escape through a forged path, fixed; not a catch) |
| Never edit vendored files, also not to add allow markers. | none:#475 | nothing (`test_vendored_skills_are_rendered_byte_for_byte` compares the copies only); a gate on added markers in vendored directories is decided and still open in [#475](https://github.com/janne022/agentic-pipeline/issues/475) | none found |
| Here, regenerate CI with `PYTHONUTF8=1 uv run apipe ci-template --repo .`. | test:tests/test_ci_workflow_runs_the_ladder.py::test_committed_workflow_is_exactly_what_the_generator_emits | a workflow that differs from the generator output; not the command or the env var | none found |
| PR body rules are in "Pipeline rules" below.<br>The decision records are in `.apipe/decisions.json`. | gate:pr-checklist<br>gate:decision-citation<br>ci:pr-checklist<br>ci:decision-citation<br>test:tests/test_decision_citation_gate.py::test_change_under_an_accepted_scope_without_a_citation_fails | the PR body headings and the citation of a decision whose scope the diff touches | https://github.com/janne022/agentic-pipeline/actions/runs/43536432324 (pr-checklist: missing headings)<br>https://github.com/janne022/agentic-pipeline/actions/runs/44903278148<br>https://github.com/janne022/agentic-pipeline/actions/runs/44860733027<br>https://github.com/janne022/agentic-pipeline/actions/runs/44685011283 |
| Every pipeline job must pass: all ten are required on `main`. | github:main-ruleset-required-unit | ruleset 23960963 requires `unit`, `unit-graph`, `lint`, `e2e`, `secrets`, `g0-laziness`, `db-guard`, `supply-chain`, `pr-checklist` and `decision-citation` on `main` and has no bypass actor (checked by hand on 1 January 2027) | none found |
| A green run counts only for the head SHA it ran on. | test:tests/test_ci_admission.py::test_receipt_for_a_different_head_is_refused | the controller's admission of a CI receipt; not a human merge | none found |
| Issues labelled `triage` are the owner's drafts: agents may expand, review and comment on them when asked, but never plan or implement them until the owner removes the label. | code:src/agentic_pipeline/tickets.py::refuse_held_issue<br>test:tests/test_ticket_hold.py::test_hold_label_is_refused_and_leaves_no_file | `apipe ticket new` for the issue of `--issue` or of the ticket id; not planning or implementing without a ticket, and not when the labels cannot be read | none found |
| `uv run apipe labels work` lists pickable issues. | test:tests/test_labels_hold.py::test_work_lists_open_issues_without_hold_labels | the listing | none found |
| Import contracts are in `[tool.apipe.architecture]` of `pyproject.toml`, checked in the `unit` job | test:tests/test_architecture.py::test_contract_holds<br>test:tests/test_architecture.py::test_the_layers_of_the_ticket_are_all_written_down<br>test:tests/test_architecture.py::test_banned_calls_fail<br>test:tests/test_lint.py::test_lint_matches_baseline<br>test:tests/test_types.py::test_types_match_baseline | ruff (S602/S604/S605) also flags `shell=True` repo-wide and mypy --strict checks the guard modules, `role_names`, `_controller_git` and `controller` (#600, #618), both as ratchets against a baseline that may only shrink; the guard stays standard library only and isolated, `repo_graph` is a library, entry points are not imported, the controller runs no subprocess outside `_controller_git`, no `os.system`, no `shell=True`; each exception names an issue | none found (new in #599, #600) |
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
| do not work around it | no enforcer; owner decision in #475 |
| UI work follows `docs/design-workflow.md`: design under `design/` comes before React. | no enforcer; owner decision in #475 |
| To hand over to a subagent, write a ticket and run `apipe ticket brief` (`docs/tickets.md`). | no enforcer; owner decision in #475 |
| Prefer the `apipe-dev` MCP tools | no enforcer; owner decision in #475 |
| Post review verdicts with `apipe findings comment`. | the merge queue reads only that form; posting is not enforced; owner decision in #475 |
| Review independent PRs concurrently. | no enforcer; owner decision in #475 |
| Workers and `qa-judge` run on Sonnet. | no enforcer; owner decision in #475 |
| The orchestrating session writes executable plans | no enforcer; owner decision in #475 |
| A rewrite of security-sensitive parsing, such as the guard, states its threat model and accepted gaps. | no enforcer; owner decision in #475 |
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
| Set relationships between issues with `gh`'s flags (`--parent`, `--blocked-by`), not as text; give each issue one `type/` and its `area/` label. | G-I refuses `gh issue create`/`edit` whose body states a relationship as text, where it can read the body; the labels are not enforced; #892 |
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
| It says which changes are worth making. | describes NORTH-STAR.md |
| Full suite: `uv run pytest -q` | a command, not a duty |
| Linux CI is authoritative. | a fact about CI |
| Some tests need bash/WSL and fail on plain Windows. | a fact about the suite |
