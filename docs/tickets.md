---
doc_id: tickets
kind: feature
title: "Tickets: elephant and goldfish"
status: current
covers:
  - src/agentic_pipeline/tickets.py
  - src/agentic_pipeline/tournaments.py
file_hashes:
  - 7ba57afcdfae src/agentic_pipeline/tickets.py
  - 35c1740ce6be src/agentic_pipeline/tournaments.py
fingerprint: sha256:5a4aa3bda0f0ed9c95cf0c0ef695036a1eaf77227353df0367dbc8fb97a45b1d
---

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
(required) and optionally `## Prototypes`, `## Files`, `## Out of scope`,
`## Decisions`, in that order.

`## Prototypes` belongs to the prototype tournament at planning forks (#509). It
holds the options to build, the frozen rubric (one criterion per line, fixed
before any prototype runs) and the budgets (time, tool calls, lines changed)
each prototype worker gets. The judge must not be the planner.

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

## Hold labels (#475)

`apipe ticket new` refuses an issue that carries a label of the `hold:` list of
`.apipe/labels.yaml` (for example `triage`, the owner's drafts). The issue is
`--issue` when given, otherwise the leading number of the ticket id
(`475-triage-refusal` is issue 475). It writes nothing, exits 2 and names the
issue, the label and the owner as the one who removes it. `--force` does not
override this. It reads the labels with `gh api` on the `origin` repository,
with the time limit of `gh_run`.

Without an issue number, or with an empty `hold:` list, there is no lookup.
When the labels cannot be read (no `gh`, offline, a timeout, no such issue, no
`origin` remote, a missing or invalid `.apipe/labels.yaml`) the ticket is
written and one warning on stderr says that the check did not run and why. So
this is a check for the normal case, not a barrier: only `ticket new` makes it,
and `--issue` with another number checks that other issue.

## Report shapes

- worker (`backend-worker`, `frontend-worker`, `designer`, 2000 bytes):
  `STATUS`, `COMMIT`, `FILES`, `TESTS`, `UNVERIFIED`. `done` needs a 40-hex
  commit and a real test line.
- review (`qa-judge`, 3000 bytes plus an optional `json findings` block):
  `VERDICT`, `HEAD`, `EVIDENCE`, `FINDINGS`, `FOLLOW-UPS`. `REQUEST_CHANGES`
  needs a `[blocking]` finding.
- notes (`spec-verifier`, `researcher`, `planner`, 2000 bytes): `SUMMARY`,
  `FINDINGS`, `SOURCES`.
- prototype (role `prototype`, 2500 bytes; #509 tournament): `OPTION`,
  `BRANCH` (must start with `spike/`), `STATUS`, `COMMANDS` (`<command> ->
  <result>`; `done` needs a real one), `RESULTS` (`<criterion>: <evidence>`, one
  per rubric criterion, `<criterion>: missing` allowed), `BUDGET` (must include
  lines starting `time:`, `tool calls:` and `lines changed:`), `UNVERIFIED`.
- judge (role `prototype-judge`, 4000 bytes; #509 tournament): `PICK` (an option
  name or `NONE`), `TABLE` (`<option> | <criterion> | <evidence or missing>`,
  exactly three fields per row; a `PICK` other than `NONE` must be the option of
  a row), `REASONS`, `UNVERIFIED`. The judge must not be the planner.

Text before the first key or after the last list is a violation.

## Prototype tournaments (#509)

`apipe tournament log --ticket ID [--issue N] --options A,B[,C] --prior A --judge B|NONE --owner A [--note TEXT]` appends one record (names and choices only) to `.apipe/tournaments.jsonl`, which is committed as evidence. `apipe report tournaments [--since YYYY-MM-DD] [--json]` summarises how often the judge differed from the prior, the owner took the judge, and the owner overrode the prior. Intent: if the tournament never changes a decision, remove the step.
