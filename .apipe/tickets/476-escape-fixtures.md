# Ticket 476-escape-fixtures: Past-escape fixtures for gates

issue: #476
branch: claude/476-escape-fixtures

## Goal
A new gate or refusal can ship without proof that it catches the mistake it was written for. Require a fixture taken from a real past escape, and give one existing gate such a fixture.

## Requirements
1. `docs/extending.md`, in the part on adding gates, gets a short rule: a new gate or refusal ships with a fixture from a real past escape that it rejects. The fixture names the PR or commit it came from, and a test asserts the rejection. If no past escape exists, the PR says so and explains why the gate is still worth having (NORTH-STAR: no rule without evidence).
2. Pick one real escape for `secrets` or `g0-laziness`: something that reached review or `main` and that the gate catches today. Look in `data/review-findings/` (labels, raw, followups), in `git log` for fixes to those gates, and in the PRs they cite. Verify it yourself: show the diff text at the cited PR or commit. Do not invent an escape or stretch a similar one.
3. Add the minimal excerpt as a fixture under `tests/fixtures/past_escapes/`, with a header or sidecar naming the PR, the commit and what escaped. A credential-like value is replaced by a fake value of the same shape, and the note says so. Keep the PR's own diff from tripping the gates: use the reviewed inline marker only if the fixture format allows it, otherwise build the text in the test. Never weaken or exclude a gate.
4. The test feeds the excerpt to the gate as an added line in a diff and asserts that the gate reports it with the expected rule. It also asserts that the corrected version passes.

## Acceptance
- [ ] `docs/extending.md` states the rule.
- [ ] The new test passes, and it fails when the rule that catches the excerpt is disabled (show this in the PR body with the command used).
- [ ] The PR body links the source PR or commit and quotes the escaped line (redacted if it looks like a credential).
- [ ] The existing tests of the chosen gate pass.

## Files
- docs/extending.md, tests/fixtures/past_escapes/, a new test file

## Out of scope
Changing any gate; fixtures for the other gates.

## Decisions
- none expected; run the decision-citation gate and cite whatever it names.
