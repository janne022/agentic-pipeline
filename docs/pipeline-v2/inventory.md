---
doc_id: pipeline-v2-inventory
kind: reference
title: "Source-grounded inventory and gap analysis"
status: current
covers:
  - src/agentic_pipeline/native_adapter.py
file_hashes:
  - 156b3f6109ed src/agentic_pipeline/native_adapter.py
fingerprint: sha256:d5cedd6ff9cfe79e2d8cfae0eefa76ea5c2268b6a91f863cadc10f111d4e247b
---

# Source-grounded inventory and gap analysis

## Verified checkouts and authority

- Candidate: `/home/<user>/work/pipeline-v2`, branch `feat/pipeline-v2-evidence-contracts`, based on origin/main `dcfbde146754fd143b06b01af105846e53fa9103` of `janne022/agentic-pipeline`.
- Installed apipe tree: `/home/<user>/agentic-pipeline-runtime`, detached at that same SHA when inspected. Do not edit the installed tree.
- Native Hermes: `/home/<user>/.hermes/hermes-agent`, revision `300228d24c593f779055204753921fbe9a2163c5` plus existing local patches/untracked native tests. `/home/<user>/hermes` is NOT the source checkout. An initial delegated discovery stopped at that incorrect path; its absence finding does not establish missing native APIs.
- Public launcher `/home/<user>/.local/bin/hermes` delegates to native `.apipe/bin/hermes`. `hermes --print-runtime-command` returns the supported isolated interpreter/bootstrap argv. Do not reconstruct its interpreter from redacted displayed paths or mix apipe's venv with native site packages.
- apipe candidate uses `uv sync --frozen`; Python 3.14.7; pytest 8.4.2. Existing dependencies: PyYAML, DuckDB and tree-sitter grammars. No BDD/browser driver was installed at initial discovery. Node, pnpm and Docker are available.

## Native-to-target mapping

| Concern | Actual current source/API | Target and gap |
|---|---|---|
| Card/run persistence | `hermes_cli/kanban_db.py`: `tasks`, `task_runs`, `task_events`; `create_task`, `claim_task`, `claim_review_task`, `write_txn`, run ownership fences | Retain native cards/runs. Add dedicated controller journal and milestone states/evidence; native broad card statuses alone do not express RFC hierarchical state. |
| Completion | `complete_task(conn, task_id, *, result=None, summary=None, metadata=None, created_cards=None, expected_run_id=None, fire_lifecycle_hook=True, force=False)` | Existing summary/nonempty/PR/parent/ownership validation is not requirement-level completion. Controller must translate worker completion to milestone verification request. Never invoke force to bypass gates. |
| Planner approval | `complete_task` lines 2717 onward, controlled by `planner_final_approval` | Currently non-local implementation completion is refused; QA approved metadata hands to planner; planner delivery checks merged PR plus delivery/branch-cleanup journal. Preserve until authorized cutover. |
| Review request | `request_review(conn, task_id, *, summary=None, metadata=None, reviewer=None, expected_run_id=None, force=False, with_reason=False)` | `with_reason` returns `(ok, reason)`; strings are not the requested structured error schema. Add independent pre-QA admission before native call. |
| Review budget | `request_review` counts all `task_runs.outcome='changes_requested'`; bounded-v1 chooses comprehensive/targeted phase from that count and caps after more than one | Direct source explains administrative-outcome contamination risk. New journal needs authenticated substantive verdict ledger, distinct admin/CI/protocol counters; do not reset old history. |
| Targeted metadata | `request_review` requires `metadata.verification` object with nonempty `cited_defects` list, nonblank `repair_diff` string, nonempty `affected_paths` list, nonempty `ci` list | Preserve exact native shape in adapter; add field-level structured validation so flat or wrong-type payloads never consume review. |
| CI waits | `hermes_cli/kanban_db_scheduled_wait.py`: `begin_scheduled_wait(conn, task_id, *, expected_run_id, caller, consumer, due_at, reviewer=None, board=None)` and `apply_scheduled_wait_result` | Existing atomic persisted no-agent wait is reusable. It is a locally patched/untracked native module, not guaranteed upstream API; compatibility probe must fail precisely if absent. |
| CI wait outcome | Native shared `_handoff_transition` routes passed wait to review and synthesizes `published_pr`; failed wait currently synthesizes `changes_requested` | In v2 route CI failures as CI outcomes, not source QA. Adapt public calls/outbox; never compose nested write transactions around helpers that open their own transaction. |
| apipe CI adapter | `ci_wait.begin(task_id, pr_url, reviewer, *, delay=300)`, `ci_wait.tick(*, limit=20)`; native imports via `_native()` | Reuse polling/check normalization, but add exact-head contract/evidence/milestone admission before review. A zero-result tick is not proof of a missing worker. |
| Run deadline | `kanban_db_dispatch.enforce_max_runtime`: per-attempt run clock, fingerprinted owned PID, TERM then KILL, retry same native phase; failure breaker may block | Candidate-preserving milestone checkpoint/fenced lease recovery and distinct runtime-continuation accounting are still required. No feature completion from timeout. |
| No terminal protocol | Dispatcher `_classify_worker_exit`/`_exit_code_kind` distinguishes rc0 clean exit while still running, rate limit, signaled/nonzero/unknown | Native classification exists, but durable same-milestone recovery/evidence reconciliation must be added and proven; do not report rc0 as delivery. |
| Existing exact-head CI | apipe `ci_verdict.py`, `mergeauth.py`, `kanban_pr_acceptance.py:collect_acceptance` | Reuse provider pagination/rerun/current-head logic; add contract/test/fixture tuple and scenario completeness. |
| Independent QA | `mergereview.py`, `mergeprovenance.py` plus native review runs | Reuse genuine receipt validation; add explicit typed verdict, requirement defects, actual fetched content and review-role separation. Worker-written approval headings are never authority. |
| Merge | `mergedecide.decide(repo, number, *, repo_path=None, base='main', sleep=...)` plus `cli.py` merge-exec, `mergerepo.py` | Existing five-condition exact-head gate and final head/base reread must remain. Controller adds all acceptance requirements, frozen policy and reviewed candidate; landing must verify content/deletions and merge-result policy. |
| Test DB guard | `dbguard.py` is a static added-line scanner, default delimiter-separated test/ci token | Not a runtime fixture authorization boundary. New fixture allocator must validate suffix/name/service/ownership before writes using isolated credentials. Do not weaken scanner or claim it proves runtime safety. |
| Skills | `skills/` source + `.apipe/skills-to-profiles.tsv`, `scripts/sync-skills.sh` | Create/refine testing contracts in repository first. Do not hand-edit or synchronize other profiles during candidate development. Prepare/verify staged installation only. |
| Standard gates | `.apipe/pipeline.yaml`: implicit generic gates plus `unit: uv run pytest -q`, GitHub CI contract `janne022/agentic-pipeline` | Preserve all existing gates. Current broad pytest suite is not seven separately evidenced layers. Add classified execution/fixtures without renaming mock tests into integration evidence. |

## Protected boundaries

Existing native modifications are operator-owned local patches. Inventory is read-only. No updater, profile model/tool permissions, active card, existing counter, production fixture, protected workflow/instruction or merge-permission mutation is authorized by implementation alone. The new pipeline can be built and tested on a candidate and disposable fixtures before any live activation decision.

## Failure causality and required regression gates

1. Partial feature: native completion summaries and PR admission do not enumerate planner-owned product obligations. Required milestone/coverage/evidence admission must reject the no-theme/no-PR historical replay before final QA and continue unfinished work.
2. Pending CI/review budget: native bounded review counts `changes_requested` outcomes without a dedicated substantive-verdict ledger; failed CI waits also use that outcome. New accounting must distinguish CI/admin events, keep original history, and permit bounded source repair/targeted verification.
3. Protocol/runtime: native recovery classifications and fingerprinted process cleanup exist. Preserve them; prove restart pins the same milestone/worktree and does not authorize completion or erase work.
4. False green: the new `acceptance_reports.py` rejects malformed/empty/nonpassing/incomplete result selections, but deliberately reports `oracle_verified=False`. Runtime assertions, protected harness and negative controls remain mandatory unfinished work; a report parser cannot prove semantic adequacy.

## Reproduction evidence to retain

Public CLI help and source inspections establish signatures, not end-to-end compatibility. Full disposable-native-board lifecycle probes, actual Cucumber/browser/PostgreSQL runs, fault injections, pilot/rollback and final exact-head CI/independent QA are still required and OPEN in the program ledger.
