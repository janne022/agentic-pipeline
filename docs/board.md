---
doc_id: board
kind: feature
title: "Local board"
status: current
covers:
  - src/agentic_pipeline/local_board.py
file_hashes:
  - a16387e47c58 src/agentic_pipeline/local_board.py
fingerprint: sha256:b378e91213ec7f544d622e1b14d1bc9e4c3384cfcc75f8d210eafb0957eee3c0
---

# Local board

The board is an experimental local web UI over a controller database
(`src/agentic_pipeline/local_board.py`). It creates features and edits card
metadata. Lifecycle authority stays with the controller; the board does not
verify CI or review fields.

## Start

```bash
apipe board --init-db PATH     # create a NEW controller database; never overwrites
apipe board --db PATH          # serve an existing, initialised controller database
apipe board --db PATH --port 9000
```

`--db` and `--init-db` are mutually exclusive and one is required. `--db`
refuses a file that is not an initialised controller database. The default port
is 8765; `--port 0` picks a free port. The server prints the bound address on
start: `Board: http://127.0.0.1:<port>/`.

The server binds `127.0.0.1` only. Requests must carry the matching `Host`
header, and writes also need the matching `Origin` and a per-process
`X-Board-Token`, which is regenerated on every start and embedded in the served
page.

## Widget

`/widget` is a small read-only page that answers one question: is the run moving,
stuck, or waiting for you? It is meant to stay open in its own window.

Against the default controller database, from the repository root:

```bash
apipe board --db .apipe/artifacts/pipeline-v2/controller.db
# then open http://127.0.0.1:8765/widget
```

On Windows with the pipeline in WSL, run that command inside WSL and open the
page as its own window from PowerShell. WSL forwards `127.0.0.1` to Windows by
default (`localhostForwarding`); keep the address as `127.0.0.1` with the same
port, because any other `Host` is refused.

```powershell
start msedge "--app=http://127.0.0.1:8765/widget"   # or: start chrome "--app=..."
```

It shows the feature with the latest journal event: its five steps (worker,
verification, CI, review, merge), the time since the last recorded
progress, whether a worker lease is recorded, the pull request link and the
latest events. Other features are listed in one line each.

| verdict | meaning |
|---------|---------|
| Moving | progress was recorded recently |
| Waiting for CI | the controller has no passing CI record yet |
| Quiet worker step | a worker lease is recorded and nothing has been recorded for 20 minutes, but the lease's own lifetime has not passed; a worker records nothing while it runs, so this can be normal |
| Stalled | no recorded progress for 20 minutes (`STALL_AFTER_SECONDS`), or 3 schedule requests in a row selected no milestone while no lease is recorded (`EMPTY_SCHEDULES_STALL`) |
| Waiting for you | contract or product direction not approved, paused, blocked, a declared feature dependency, or an approved feature with no recorded merge |
| Merged, Cancelled, Superseded | nothing left to do; Merged means the landing is verified |

Empty schedule requests, refused review admissions, trace notes and title edits
do not count as progress. The page only reports what the database records: it
cannot say whether a worker process is alive, and the CI and review values are
the controller's records. A worker step that stays quiet past its lease's
lifetime is shown as stalled. When the review found defects, the reason says so
and whether a repair lease is recorded.

A worktree hold alone changes no verdict: the board has no process supervisor,
so the controller reports a hold from the moment a worker lease is released,
also in a healthy run. A stalled run with a hold names it in the reason.

A feature that cannot be read is listed as "Cannot be read"; the others are
shown as usual.

The page refreshes every 5 seconds while visible. If the server cannot be
reached it keeps the last data and says how old it is. It sends `GET` requests
only (`GET /api/widget`), has no token, and the payload carries no lease ids,
run ids, idempotency keys or event details.

## Traceability summary

Each card shows a read-only `Traceability` row: the count of requirements per ledger
status (verified, missing, stale, unsupported), or `Unavailable` when the ledger cannot
be read. It adds no action; see `docs/traceability.md`.

## Keyboard use and history

Every action is reachable with the keyboard: Tab moves between controls, Enter
or Space activates a card or button, and Escape closes the open panel (new
feature or feature details) and returns focus to the control that opened it.
Opening a card moves focus to its heading. Save and error messages are announced
through polite live regions.

The feature details panel has an "Event history" section. It lists the latest
events, and "Load full history" fetches every journal event for the feature,
oldest first, from `GET /api/cards/<id>/history`. The endpoint is read only
(same loopback `Host` check as other reads; `POST` to it is refused) and
returns sequence, event type, time, actor role, milestone, run and revision.
Lease IDs, idempotency keys and event details are not exposed. The board does
not request lifecycle transitions through the history endpoint.

## Requesting transitions

For a milestone that has an active run, the details panel offers exactly three
requests: **Request checkpoint**, **Block on external prerequisite** (needs a
reason) and **Request verification**. They are `POST
/api/cards/<id>/actions/checkpoint|block|request-verification` and sit behind
the same write protections as every other write (loopback `Host`, same-origin
`Origin`, `X-Board-Token`, 64 KiB body cap, exact key set). The body is
`milestone_id`, `expected_revision`, `idempotency_key` (plus `reason` for
`block`). The board looks up the active lease and head itself; the browser
never holds lease IDs.

The controller remains the authority. A stale revision (409), a milestone
without an active run, or any other refusal is shown as `Request refused:
<message>` in a live region, using the controller's code and message only.

A human cannot approve, merge, release or cancel from the board. There is no
such endpoint (unknown actions return 404) and no such button; tests assert
both. These stay with the trusted roles in the controller.

The browser tests (`node --test tests/local_board.browser.test.cjs`, run in
CI by the `e2e` gate) click each of the three buttons and check that the
journal records `human-board`; the Python tests in `tests/test_local_board.py`
cover each action.

## Stop and restart

The board runs in the foreground. Stop it with Ctrl-C (or terminate the
process). Restart by running the same `apipe board --db PATH` command. A restart
changes the token, so reload the page. The board keeps no state of its own; do
not use `--init-db` to restart, as it refuses an existing file.

## Where state lives

All state is in the controller SQLite database named by `--db` (and its `-wal`
file). The default controller location used by other commands is
`.apipe/artifacts/pipeline-v2/controller.db`. Nothing is stored in the browser
or the server process.

## Recovery

- Board crashed or was killed: restart it against the same database. Committed
  writes are in the database; an in-flight request may need to be repeated.
- Stale page after a restart: reload to pick up the new token.
- `stale_revision` (409): the card changed since the page loaded; reload.
- Interrupted workers, leases and outbox entries are recovered by the
  controller, not the board; see `docs/portable-lifecycle-contract.md`
  ("Durable waits and recovery").
- `Worktree hold` row with next action `WAIT FOR WORKTREE SUPERVISION`: another
  lease or an unverified earlier writer holds an overlapping worktree. The
  board cannot release it; see "Operating worktree holds" in
  `docs/portable-lifecycle-contract.md`.
- Corrupt or wrong database: `--db` rejects it. Restore the database from your
  own backup; the board provides no backup.
