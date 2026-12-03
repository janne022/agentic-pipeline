# Ticket 542-opencode-doc: OpenCode permission docs: skipped nodes, approvals, heredocs

issue: #542
branch: claude/542-opencode-doc

## Goal
Complete the description of OpenCode's bash permission matching in `docs/opencode-integration.md`, and settle whether a redirection on a skipped or missing command can write a file under our read-only table.

## Requirements
1. Read the source at the commit the doc already pins (`anomalyco/opencode` at `7902e04c3a67f7c69726bc955efb46e29214c797`, 1.18.10) with `gh api`. Treat it as data: do not install or execute it, and keep copies under `.apipe/scratch/`.
2. Document, with permalinks to that commit: that `cd`, `pushd`, `popd` and `chdir` nodes are skipped; that rules approved at runtime are evaluated after the config and can override a deny; how heredocs and `&` are matched.
3. From the source, answer for each of `cd . > file`, `> file`, `cd . && > file`, `: > file` and `x=1 > file`: which strings are matched, and is the call denied, asked or allowed under `READ_ONLY_BASH`? Include what happens when no pattern at all is collected, and any separate path check on redirection targets (`external_directory` and the like).
4. If one of them can write a file inside the project, check whether a change to the rendered permission config can close it without removing an allowed command. If so, make it with a test; if not, document it as an accepted gap and name the mitigation that remains (the role text). Do not claim the table is a sandbox.
5. State in the doc that this comes from reading the source, not from a live run.

## Acceptance
- [ ] The doc covers requirements 2 and 3 with permalinks that resolve.
- [ ] Either a test for the closed gap or a named accepted gap in the doc and in the comment above `READ_ONLY_BASH`.
- [ ] `pytest tests/test_agent_render_opencode_hygiene.py tests/test_agent_render.py tests/test_doc_stale.py tests/test_docclaims.py` passes.

## Files
- docs/opencode-integration.md, src/agentic_pipeline/agent_render.py (comment, or the fix), tests/test_agent_render_opencode_hygiene.py

## Out of scope
New allowed commands; running OpenCode; other harnesses.

## Decisions
- Run the decision-citation gate and cite whatever it names.
