---
doc_id: traceability-ledger
kind: feature
title: Requirement-to-evidence traceability ledger (apipe trace)
status: current
covers:
  - src/agentic_pipeline/traceability.py
file_hashes:
  - 4da4b8d349e8 src/agentic_pipeline/traceability.py
fingerprint: sha256:d3305470cef99db0758f35441a06c069038e3c4ade182367b7b9df894ca7f912
---

`apipe trace <feature>` prints a read-only ledger that joins each requirement of a
feature's testing contract to its acceptance cases and to the evidence receipts that name
those cases. (`apipe run-trace` is a different command; see `docs/run-trace.md`.)

# Requirement-to-evidence traceability ledger

## What it does

The ledger is built from the controller database only. It never writes the database or
the worktree (the CLI opens the database with `mode=ro`).

## Using it

```bash
apipe trace FEATURE                       # text ledger
apipe trace FEATURE --json                # JSON export
apipe trace FEATURE --check               # exit 1 when any requirement is not verified
apipe trace FEATURE --db PATH             # default .apipe/artifacts/pipeline-v2/controller.db
```

Exit codes: 0 on success, 1 when `--check` finds a requirement that is not `verified`,
2 when the database is missing, unreadable or the feature is unknown (the message goes to
stderr as `apipe trace: ...`).

## Behaviour worth knowing

### Requirement and case IDs

Requirement IDs come from the `requirements` list of the feature's `contract_json`. Case
IDs come from the contract `coverage` rows (`requirement_id` plus `case_ids`); a
requirement's cases are the union of its coverage rows, without duplicates. A requirement
with no coverage row has no case and is `missing`.

### Link rules

A requirement links to its cases through `coverage`. A case links to a receipt when the
case ID appears in the receipt's `case_ids_json` (an evidence record of the same feature).
A receipt only counts if the milestone that recorded it lists the requirement under its
`requirements` in the contract; otherwise it is `unsupported` ("receipt milestone does
not own this requirement").

### Statuses

Per receipt, then per case, then per requirement:

- `verified`: a receipt passes every check.
- `stale`: a receipt is intact but was recorded at another head or contract hash, or has
  been invalidated.
- `missing`: no receipt names the case, or the requirement has no case.
- `unsupported`: receipts name the case but none verifies. Causes include artifacts that
  are not JSON or empty, a different repository, a dirty or non-zero-exit receipt, a
  milestone that does not own the requirement, and artifact digests that do not match the
  bytes in the feature worktree.

A case is `verified` if any receipt is verified, else `stale` if any is stale, else
`unsupported` if it has receipts, else `missing`. A requirement takes the worst state of
its cases, ranked verified, stale, missing, unsupported (worst last).

### Invalidation

A receipt is checked against the feature row. If the receipt's `head_sha` differs from
the feature's `head_sha`, or its `contract_sha256` differs from the feature's, it is
`stale` ("recorded head moved" or "contract version moved"). This is checked before the
artifact digests, because a later run legitimately overwrites old artifacts. A receipt
marked invalid in the database is also `stale`. Moving the feature's head or contract
therefore turns every previously verified link stale until new receipts are recorded.

### JSON export format

`--json` prints the ledger with sorted keys and two-space indent:

- `feature_id`, `head_sha`, `contract_version`, `contract_sha256`
- `requirements`: a list of `{requirement_id, state, cases}`; each case is
  `{case_id, state, receipts}`; each receipt is
  `{evidence_id, state, reason, head_sha, contract_sha256}`
- `summary`: a count of requirements per state (`verified`, `missing`, `stale`,
  `unsupported`)

### Where it is enforced

`request_final_qa` and release evaluation refuse with `TRACEABILITY_INCOMPLETE:<id>:<state>,...`
(at most 20 ids, then `...+N more`) unless every requirement is `verified` for the
feature row's current head and contract hash. The head passed by the caller does not
change the ledger. If the ledger cannot be built (unknown feature, unreadable evidence
JSON), the reason is `TRACEABILITY_UNREADABLE:<ExceptionName>`. The local board shows the
summary counts on each card, read-only.

## Known limitations

- The ledger trusts the contract stored on the feature row; it does not re-read any
  contract file.
- It reports state; it does not record or repair evidence.

## Changing it

Keep it read-only, and keep unreadable input a typed refusal rather than a traceback.

## Verification

```bash
uv run pytest -q tests/v2/test_traceability.py
```
