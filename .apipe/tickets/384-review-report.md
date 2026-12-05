# Ticket 384-review-report: record-review takes a qa-judge report

issue: #384
branch: claude/384-review-report

## Goal
The controller takes a `qa-judge` report as it is (#384: "Nothing yet feeds a posted qa-judge verdict's `json findings` block into `record_review_verdict(defects=...)`"). Today an operator copies the verdict, the head and the findings by hand into `record-review --verdict --head-sha --defects-json`, so findings get lost or retyped and the station statistics miss them.

## Requirements
1. `apipe controller record-review` gets `--report-file <path>` (`-` reads stdin): the final message of `qa-judge` in the format that `apipe ticket check-report --role qa-judge` accepts. It gives the head, the verdict and the defects.
2. The report must pass `tickets.check_report` for the review role and `review_findings.parse_verdict_block`; one parser each, no second copy of their rules. Extra text that those two tolerate stays tolerated.
3. Mapping: `APPROVE` to `APPROVED`, `REQUEST_CHANGES` to `DEFECTS_FOUND`, `CANNOT_JUDGE` to `INCONCLUSIVE`. `REJECTED_VISUAL` and `REJECTED_A11Y` cannot come from a report; they still use `--verdict`.
4. Defects are the entries of the `json findings` block, unchanged and in order, advisory ones included.
5. Refused before the database is opened for writing, with a message that says what to change, exit status and output in the style of the neighbours:
   a. a report that does not pass the checks, is not UTF-8, is missing, or is larger than a bounded size (1 MiB);
   b. no `json findings` block (an empty list `[]` is a block), or more than one;
   c. contradictions: `APPROVE` with a finding of severity `blocking` whose disposition is not `repaired-in-qa`, or `REQUEST_CHANGES` without a `blocking` finding;
   d. `--report-file` together with `--verdict` or `--defects-json`. `--head-sha` stays allowed next to a report and must equal the report's HEAD. Without a report, `--verdict` and `--head-sha` are required as today, with the usage error of today.
6. `--print-payload` works with a report and prints the same bytes as with the same values given by hand; so a signature over one is valid for the other. All rules of `record_review_verdict` (independence, current head, CI, budget, signature, idempotency) apply unchanged: the report is a claim of the reviewer, not a proof. The idempotency payload is the same as by hand.
7. A finding recorded this way can be cited by its `id` in `record-repair --cited-defect`. If `record_repair` does not accept the `id` of a structured finding today, make it accept it, next to the references it accepts now.
8. The findings appear in `apipe findings report --from-controller` and `apipe run-trace report` (they read the journal; no change expected).
9. Docs: `docs/review-findings.md`, the step in `docs/trial-runbook.md` that says to pass `--defects-json`, and the operator runbook if it shows the command.

## Acceptance
- [ ] Failing first: a report with two findings, recorded with one command, gives a journal event with the same findings as the block, and both reports list them (test).
- [ ] A test for each mapping of requirement 3 and each refusal of requirement 5, with features, journal, evidence, milestones and idempotency keys unchanged.
- [ ] `--print-payload` gives identical bytes for a report and for the same values by hand; a replay by hand with the same key returns the cached result of the report (tests).
- [ ] From report to repair: the `id` of a recorded finding is accepted by `record-repair`, an unknown one is refused (test).
- [ ] The controller, findings, ticket, run-trace and signed-approval tests pass in WSL.

## Files
- src/agentic_pipeline/controller.py, review_findings.py (a small function from report text to verdict, head and defects), _controller_release.py only for requirement 7, docs, tests (a new file)

## Out of scope
Reading a verdict from GitHub, the belt's QA adapter, role files and `agent_roles_data/`, the format of the report.

## Decisions
- Run the decision-citation gate and cite whatever it names; read the accepted decisions on the controller first.
