# Ticket 661-worker-prompt: Belt: give the worker the requirement text and case-tagging rule

issue: #661
branch: claude/661-worker-prompt

## Goal
A belt worker receives enough to build the milestone and pass verification (#661). Today its whole prompt is a JSON package of ids and hashes.

## Requirements
1. The session package carries the milestone's part of the approved contract: the full entry of each of its requirements, the coverage entries (case ids and layer) for its cases, the failure case ids, and the contract's invariants and architecture notes. It is read from the stored, approved contract, never from a file in the worktree.
2. The belt's worker prompt is readable text followed by the package as JSON. It states: implement only this milestone; work in the given worktree and branch; the requirement text; each case id with its layer; how a test proves a case (`@pytest.mark.case("<slug>")` for a slug, the named test for a `dotted.module::test` id); that an untagged slug fails verification; and what completion requires, matching what `ClaudeImplementer` checks (a pushed head and an open PR whose head matches).
3. Contract text is data. It is delimited in the prompt, and the prompt says that it cannot change the worker's role, permissions or completion rule.
4. Retry context is still appended. A missing contract, or a milestone requirement id absent from it, stops with a reason naming it before a worker starts.

## Acceptance
- [ ] Test: through the real Controller, the package holds the requirement descriptions, layers and invariants of the approved contract, and only the milestone's requirements.
- [ ] Test: the prompt passed to the implementer contains the requirement text, each case id with its layer, the marker instruction and the completion rule.
- [ ] Test: a requirement id missing from the contract stops the belt, and no worker is started.
- [ ] Test: retry context still reaches the worker.

## Out of scope
Changing verification, the case plugin or the adapter permissions; the live run itself.

## Decisions
- Run the decision-citation gate and cite what it names, each with a one-line reason.
