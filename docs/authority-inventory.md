---
doc_id: authority-inventory
kind: feature
title: "Authority inventory: where a name string grants authority (#279)"
status: current
covers:
  - src/agentic_pipeline/approval_signature.py
  - src/agentic_pipeline/ci_admission.py
  - src/agentic_pipeline/_controller_approvals.py
  - src/agentic_pipeline/_controller_features.py
  - src/agentic_pipeline/_controller_release.py
file_hashes:
  - bc97b3196041 src/agentic_pipeline/_controller_approvals.py
  - ea7625a9c029 src/agentic_pipeline/_controller_features.py
  - aad6bd9e79f8 src/agentic_pipeline/_controller_release.py
  - fcd116e58bf9 src/agentic_pipeline/approval_signature.py
  - 167bcaeb47cb src/agentic_pipeline/ci_admission.py
fingerprint: sha256:899c60a9e1cedb5099f001d7cd38a02ac7c682af1d946b1863702af3293f1325
---

# Authority inventory: where a name string grants authority (#279)

NORTH-STAR belief 8: a constraint the agent can write is only a suggestion. In the controller,
approvers, reviewers, verifiers, deciders and the `human-board` actor are plain strings the
caller supplies. The checks around them (self-approval, worker-lease overlap) catch honest
mistakes, not a caller that lies about who it is. This table lists every place such a string
grants authority, who should hold that authority, and the source an agent cannot forge.

Threat model: the agent runs with the owner's GitHub token and can run any CLI or Python call
the owner's session can, so a GitHub login (`gh api user`) is **not** a credential. The
credential has to be a secret the agent's environment never holds. The chosen mechanism here is
an SSH signature (`ssh-keygen -Y sign`, namespace `apipe-approval`) checked against an
`allowed_signers` file the owner controls. Other sources are named where SSH signing does not fit.

Status: **implemented** = enforced by this change when `approvals.require_signature` lists the
kind (opt-in; empty list keeps today's behaviour). **gap** = still an unauthenticated string.

| Place (file:function) | What the name string authorizes | Who should hold it | Unforgeable source | Status |
|---|---|---|---|---|
| `_controller_features.py:approve_test_correction` (`approver`) | Rewriting a protected test and invalidating milestone evidence | Owner / independent human | SSH signature over `{correction_id, diff_hash, contract_hash}` | **implemented** (kind `test_correction`) |
| `_controller_release.py:record_review_verdict` (`reviewer`, `reviewer_role`) | A review verdict (APPROVED unlocks release; DEFECTS_FOUND spends repair budget) | Independent reviewer (qa-judge's human principal) | SSH signature over `{head_sha, verdict, findings digest}` | **implemented** (kind `review_verdict`) |
| `cievidence.py:judge` (condition d of the merge decision, #838) | Meets a command gate without a local run: the merge decision takes the gate's CI job on the exact head | GitHub Actions, the generated workflow | Reads live: workflow path, `pull_request`, same repository, head, newest run and attempt, `success`; a diff that changes what CI runs gets no CI evidence | **implemented**; GitHub and its runner are trusted, there is no second run |
| `_controller_release.py:_independent_review_on_head` / `evaluate_release` / `submit_release` (release-boundary non-author check) | Merge through merge-exec: needs an approving review on the exact head by someone not in `leases.worker_id` | Controller, from a signed review | Compares free strings (`reviewer` vs `worker_id`). With `review_verdict` signatures required the recorded reviewer is a verified principal, so a worker cannot pose as a reviewer; the worker-id side stays a launcher-supplied string | **partly covered**: reviewer side signed; worker-id side gap (launcher credential #132) |
| qa-judge verdict path (`.claude/agents/qa-judge.md` -> session posts PR verdict -> `record_review_verdict`) | The review verdict reaches the controller through the session that ran qa-judge | Owner's key, not the agent | The session cannot sign; the owner signs the printed payload (`record-review --print-payload`) | **implemented** for the controller record; the GitHub PR comment itself stays a gap |
| `_controller_features.py:approve_contract` (`approver`, journaled as `actor_role`) | Freezes the test contract and the harness baseline; basis for later independence checks | Planner / owner | SSH signature over `{contract_sha256}` (same module, new kind) | gap |
| `_controller_features.py:approve_product_direction` (`approver`, `requester`) | Product direction approval gating contract approval | Owner | SSH signature over the artifact hash | gap |
| `_controller_features.py:record_spec_verification` (`verifier`) + `spec_verification.conflicting_roles` | Spec verified by an actor distinct from planner and workers | Independent spec-verifier | SSH signature over the spec hash, or a separate verifier process with its own credential | gap |
| `_controller_features.py:request_test_correction` (`requester`) | Who asked for a protected-test change; basis of the self-approval refusal | Worker | Launcher credential (#132) naming the worker | gap |
| `_controller_features.py:resolve_failure_decision` (`decider`) | Grants a new attempt budget and a new allowance for killed workers (#826), resolves an owner-decision block; journaled as `FAILURE_DECISION_RESOLVED` with the decider as `actor_role` | Owner | SSH signature over `{feature, milestone, resolution}` | gap |
| `_controller_release.py:record_targeted_verification` (`reviewer`; a given `original_reviewer` is only checked against it) | Targeted re-verification after repair counts toward release | Independent reviewer | SSH signature over `{head_sha, contract_sha256, verdict, findings digest when given}` | **implemented** (kind `targeted_verification`, demanded by `review_verdict`, #794) |
| `_controller_release.py:resolve_unmerged` (`approver`) | Returns a `MERGING` feature whose merge did not happen to `QA_APPROVED` (#789); a name that held a lease on the feature is refused | Owner | SSH signature over `{feature, request, head}` | gap |
| `_controller_features.py:reject_test_correction` (`decider`) | Closes a pending correction request; it can only refuse a weakening, and the requester may withdraw | Any named decider | none needed | accepted |
| `_controller_base.py:_require_request_actor` / `REQUEST_ACTOR_ROLES = {worker, human-board}`; `native_adapter` `actor_role`; `local_board.py` | `human-board` actor on native compat requests: board moves that the controller treats as the human's | Human on the board | Launcher credential (#132): the board process holds a secret the worker process does not; or a signed request | gap |
| `_controller_core.py:_append_journal` `actor_role` | Role recorded on every event (`worker`, `controller`, `planner`, reviewer role) | Controller | The controller derives it from the credential, not the caller | gap (here only the signed events carry a verified signer) |
| `_controller_dispatch.py` lease `worker_id`, `run_id` | Which worker holds a lease; basis for all "not a worker" independence checks | Launcher | Launcher credential (#132) | gap |
| `mergereview.py`, `mergeauth.py`, `mergeprovenance.py` (GitHub reviewer / author logins) | Merge-time review and author identity read from the GitHub API | Reviewer, author | Forgeable: the agent holds the owner's token. Needs the signed review to be the merge-time evidence, which only the controller receipt (next row) does | gap (kanban path) |
| `mergeprovenance.py:controller_receipt` (`reviewer` of the latest QA approval, #794) | Meets the review condition of the merge decision for a controller feature (`apipe run`, `submit_release`, `merge-decision` / `merge-exec` with `--feature`); a name that held a lease on the feature is refused | Independent reviewer | The signature of the approval, verified again at the decision | **implemented** (kind `review_verdict`); without the setting a plain string from the local database |
| `manifest.py` `repo.owner` / `release.enabled` / `release.auto_merge` / `release.owner_paths` / `release.full_suite` | Which repo, whether release is on, whether `apipe run` merges on its own, which paths it then leaves to the owner, and which workflow has to pass on the head first (#829) | Owner | Config is read from the controller's own root (`Controller.root`), never the candidate worktree; changes are reviewed PRs | accepted (reviewed) |

## What this change enforces

- `.apipe/pipeline.yaml`:

  ```yaml
  approvals:
    allowed_signers: .apipe/allowed_signers      # repo-relative, no '..'
    require_signature: [test_correction, review_verdict]
  ```

  Empty or absent `require_signature` changes nothing. A set `require_signature` with a missing or
  unreadable `allowed_signers`, an invalid manifest, or no `ssh-keygen` refuses with
  `approval_signature_invalid` (it fails closed; it never turns the requirement off).
- The config is read from `Controller.root` (the controller's own checkout), not from the
  candidate worktree, so a worker cannot switch the requirement off by editing the manifest in its branch.
  For the two QA verdict kinds the main checkout of the feature's worktree can demand a signature too (#794):
  `docs/portable-lifecycle-contract.md`.
- Refusals: `approval_signature_required` (none given), `approval_signature_invalid` (not a valid
  signature of exactly this payload by an allowed key), `approval_signer_mismatch` (a valid signer, but
  not the name the caller claimed).
- `allowed_signers` protection: `acceptance_executor.freeze` adds the configured file to the frozen
  harness (so `verify_frozen` reports `frozen_oracle_modified`), and milestone verification refuses with
  `approval_signers_modified` when the candidate's `base..HEAD` diff touches that path, using the path
  from the controller's own manifest.
- Journal: the verified principal, the key fingerprint and `sha256(signature)` are recorded (review:
  in the verdict event, and for the two QA verdict kinds also the signature itself; test correction: a new `TEST_CORRECTION_APPROVED` event that does not bump the
  revision). Replay (`verify_journal_replay`) and idempotent retries do not re-run `ssh-keygen`; the
  idempotency payload includes the signature digest. The merge decision on a controller receipt does run
  `ssh-keygen` again, on the recorded signature of the approval (#794).

## Signing flow (the owner, outside the agent's environment)

```bash
apipe controller --repo . record-review --feature F --head-sha SHA --verdict APPROVED \
    --reviewer owner --idempotency-key K --print-payload > payload.json
ssh-keygen -Y sign -f ~/.ssh/apipe_approver -n apipe-approval payload.json   # writes payload.json.sig
apipe controller --repo . record-review ... --reviewer owner --idempotency-key K --signature-file payload.json.sig
```

`allowed_signers` lines look like `owner namespaces="apipe-approval" ssh-ed25519 AAAA...`. For a test
correction, the same flow works with `approve-test-correction --feature F --correction-id N --approver owner
--diff-hash H --contract-hash C --print-payload > payload.json`, then sign it and pass `--signature-file`.
`verify-targeted` takes `--print-payload` and `--signature-file` too; give both runs the same `--defects-json` for a
failed verification, since the signature covers the findings and a second repair needs them (#823).
For a test correction `--print-payload` is read only and refuses (`correction_not_pending`, `stale_test_correction`) when the request
is unknown, decided or stale. All three `--print-payload` commands write the exact bytes, with no trailing newline.

## Known limits of this change

- The private key must live where the agent cannot read it (the owner's machine or a hardware key). If
  the agent can read the key file, the signature proves nothing.
- The payload carries no nonce or timestamp (the controller must rebuild it from its own state).
  Replaying a signature repeats the same statement about the same hashes, so the controller refuses the second
  use: a further signed review of a head that already has a verdict of the feature is refused
  (`review_head_already_reviewed`, #763), also when the head moved back to it; only a new commit gets another
  review. A targeted verification is refused for such a head too: with two repairs per contract (#823) a later
  one can end on it, so `record_repair` refuses that head first. The `review_verdict` payload does not name the contract, so a signature that was never recorded, or one
  replayed into a new controller database for the same feature id, is still accepted under a later contract (#811).
- Revocation (`ssh-keygen -r`) and key expiry are not wired; remove the line from `allowed_signers`.
- `allowed_signers` itself is protected from the candidate worktree, but the owner must review any PR that
  changes it on the base branch.
