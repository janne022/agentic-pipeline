# Local board

The board is an experimental local web UI over a controller database
(`src/hermes_pipeline/local_board.py`). It creates features and edits card
metadata. Lifecycle authority stays with the controller; the board does not
verify CI or review fields.

## Start

```bash
hpipe board --init-db PATH     # create a NEW controller database; never overwrites
hpipe board --db PATH          # serve an existing, initialised controller database
hpipe board --db PATH --port 9000
```

`--db` and `--init-db` are mutually exclusive and one is required. `--db`
refuses a file that is not an initialised controller database. The default port
is 8765; `--port 0` picks a free port. The server prints the bound address on
start: `Board: http://127.0.0.1:<port>/`.

The server binds `127.0.0.1` only. Requests must carry the matching `Host`
header, and writes also need the matching `Origin` and a per-process
`X-Board-Token`, which is regenerated on every start and embedded in the served
page.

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
not request lifecycle transitions.

## Stop and restart

The board runs in the foreground. Stop it with Ctrl-C (or terminate the
process). Restart by running the same `hpipe board --db PATH` command. A restart
changes the token, so reload the page. The board keeps no state of its own; do
not use `--init-db` to restart, as it refuses an existing file.

## Where state lives

All state is in the controller SQLite database named by `--db` (and its `-wal`
file). The default controller location used by other commands is
`.hermes/artifacts/pipeline-v2/controller.db`. Nothing is stored in the browser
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
