# Ticket 475-rule-enforcers: Rule-to-enforcer table with an existence check

issue: #475
branch: claude/475-rule-enforcers

## Goal
One table maps each rule in the root `AGENTS.md` to what enforces it, and a test keeps the table true (#475). `CLAUDE.md` only imports `AGENTS.md`, so the rules live there now.

## Requirements
1. New `docs/rule-enforcers.md`. One row per imperative rule in `AGENTS.md`, in the order of the file: the rule (an exact quote from `AGENTS.md`, short but unique in it), the enforcers, and the evidence that it fired. State the format above the table.
2. Enforcers use a closed set of typed forms, for example `gate:<name>`, `test:<path>::<name>`, `hook:<rule id>`, `ci:<job>`, `github:<setting>`, `none:#<issue>`. A row may have several. Use the real ids: gates from `.apipe/pipeline.yaml`, hook rules from the guard's own ids, jobs from the generated workflow.
3. An enforcer is named only if the code really enforces the rule. Read the code before you write the row. If it enforces only a part, the row says which part.
4. Evidence is something a reader can open: a PR, an issue, a CI run or a commit where the rule stopped something. If you find none, write `none found`. Do not invent or guess evidence. Limit the search to a reasonable effort and state how it was done.
5. A rule with no enforcer gets `none:#<issue>` with an open issue that is about enforcing or dropping that rule (for example #469). Do not remove rules from `AGENTS.md` and do not edit it. Rules without a suitable issue are listed in your report, with a one-line proposal each (enforce how, or drop); until they have an issue the row says `none:#475`.
6. `tests/test_rule_enforcers.py` checks, without network:
   a. each enforcer exists: the gate in the manifest, the test file and function (by parsing the file, not by running it), the hook rule id in the guard, the job in the workflow;
   b. each quoted rule is still in `AGENTS.md` exactly once (after normalising white space, since lines wrap);
   c. coverage: every list item and every sentence of `AGENTS.md` with an imperative marker is covered by a row or by an explicit exclusion list in the test or the document with a reason. Choose a simple, stated rule for what counts, and make a newly added rule fail the test until it has a row;
   d. unknown enforcer forms and an empty enforcer cell fail.
7. The checking code takes its inputs as arguments, so that the failing cases are tested with small fixtures.
8. Link the table from where the docs list maintenance documents. If the docs need registering (fingerprints, doc-stale, README lists), do it.

## Acceptance
- [ ] The table covers every rule of `AGENTS.md` by the stated coverage rule (test).
- [ ] The test fails for a row that names a missing gate, test, hook rule or job, for a rule that is no longer in `AGENTS.md`, for a new rule without a row, and for an empty or unknown enforcer (one fixture test each).
- [ ] Every row without an enforcer links an issue (test for the form; the report lists the issues).
- [ ] `pytest tests/test_rule_enforcers.py tests/test_doc_stale.py tests/test_claude_code_setup.py` passes in WSL and the new file natively on Windows.

## Files
- docs/rule-enforcers.md (new), tests/test_rule_enforcers.py (new), a link in the docs

## Out of scope
Changing `AGENTS.md`, role files, guard, gates or the manifest. Rules in skills and role files. The PR says "Closes #475" only if every item of the issue is met; "or is removed" is an owner choice, so rules that point at #475 itself mean "Part of #475".

## Decisions
- Run the decision-citation gate and cite whatever it names.
