# Ticket 764-acceptance-parser: Find every open acceptance item

issue: none
branch: none

## Goal
`pr-checklist` finds an open acceptance item however it is written, and a merge decision looks at open items too (#764).

## Requirements
1. Fence and comment markers inside indented code, block quotes and list items are not paired with markers outside them, so they cannot hide an open item. A `# x` line inside an HTML `<pre>` block does not end the section.
2. `- - [ ] open`, `1. - [ ] open` and a box on the line after its marker are found.
3. When the structure is unclear, the gate counts the item as open (it fails closed), and the message names the line.
4. `mergedecide` uses the same function: a ready PR with an open acceptance item is not a merge.
5. No new dependency: the gate runs standalone in a target. No body that fails on main passes.

## Acceptance
- [ ] Table tests for every form above, with a body that GitHub shows as open and one that it shows as code.
- [ ] A test: `mergedecide` refuses a body with an open item and accepts it when ticked.
- [ ] The vendored copies equal their sources, and the standalone gate test passes.
- [ ] `wsl_pytest tests -k "checklist or mergedecide or init"` passes.

## Files
- src/agentic_pipeline/prchecklist.py, mergedecide.py
- .apipe/pipeline/ copies (through the vendoring command)
- tests/test_prchecklist_acceptance.py and the mergedecide tests

## Out of scope
- Making `pr-checklist` a required check: owner decision.

## Decisions
Check `decisions_list` for the changed paths.
