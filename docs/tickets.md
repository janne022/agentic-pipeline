# Tickets: elephant and goldfish

The main session (planner) is the elephant: it keeps the plan. Workers,
`qa-judge`, `spec-verifier` and `researcher` are goldfish: each starts from one
ticket-sized brief and returns one short fixed-shape report. The ticket file is
the only durable channel; transcripts are never passed on.

## The file

`.apipe/tickets/<id>.md`, committed on the task's branch so the PR carries its
ticket and `qa-judge` reads it at the exact head. Ids match
`^[a-z0-9][a-z0-9-]{0,63}$`. Layout: `# Ticket <id>: <title>`, `issue: #<n>|none`,
`branch: <branch>|none`, then `## Goal`, `## Requirements`, `## Acceptance`
(required) and optionally `## Files`, `## Out of scope`, `## Decisions`.

The main session creates tickets with `apipe ticket new`, because the guard
fence blocks its Edit/Write tools.

## Commands

- `apipe ticket new <id> --title T --from DRAFT [--issue N] [--branch B] [--repo .] [--force]`
  writes the ticket from a Markdown draft with `## <Section>` headings and
  prints the path.
- `apipe ticket brief <id> --role R [--findings FILE] [--max-bytes N] [--repo .]`
  prints the brief (default 6000 bytes, minimum 500): the ticket verbatim, any
  earlier findings, and the report shape. Findings are cut first when space is
  short; a ticket that alone does not fit is refused, never trimmed.
- `apipe ticket check-report --role R [--from FILE|-]` prints the normalised
  report and exits 0; a shape violation prints `apipe ticket: <problems>` and
  exits 1.
- `apipe ticket list [--repo .] [--json]` lists `id  issue  title`.

Other errors exit 2.

## Report shapes

- worker (`backend-worker`, `frontend-worker`, `designer`, 2000 bytes):
  `STATUS`, `COMMIT`, `FILES`, `TESTS`, `UNVERIFIED`. `done` needs a 40-hex
  commit and a real test line.
- review (`qa-judge`, 3000 bytes plus an optional `json findings` block):
  `VERDICT`, `HEAD`, `EVIDENCE`, `FINDINGS`, `FOLLOW-UPS`. `REQUEST_CHANGES`
  needs a `[blocking]` finding.
- notes (`spec-verifier`, `researcher`, `planner`, 2000 bytes): `SUMMARY`,
  `FINDINGS`, `SOURCES`.

Text before the first key or after the last list is a violation.

## Prototype tournaments (#509)

`apipe tournament log --ticket ID [--issue N] --options A,B[,C] --prior A --judge B|NONE --owner A [--note TEXT]` appends one record (names and choices only) to `.apipe/tournaments.jsonl`, which is committed as evidence. `apipe report tournaments [--since YYYY-MM-DD] [--json]` summarises how often the judge differed from the prior, the owner took the judge, and the owner overrode the prior. Intent: if the tournament never changes a decision, remove the step.
