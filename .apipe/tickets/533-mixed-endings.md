# Ticket 533-mixed-endings: Keep mixed line endings in .gitattributes

issue: #533
branch: claude/533-mixed-endings

## Goal
`apipe install claude --design` rewrites a `.gitattributes` with mixed line endings: it reads normalised text and writes everything back as CRLF if the file holds any CRLF. The install must only append.

## Requirements
1. In the `.gitattributes` step of `install` (`src/agentic_pipeline/install_claude.py`, ~806-817), the original bytes are an unchanged prefix of the new file. Only the appended part is encoded, followed by the write.
2. The appended lines use CRLF if the file's last line ending is CRLF, else LF. A file without a trailing newline gets one first, in the file's own style (LF if it has no line ending at all).
3. The duplicate check stays as it is: a line already present is not added again, whatever its line ending. A second install writes nothing.
4. `add_gitattributes` and its callers keep one source for the appended text; do not build the lines in two places. Pure LF, pure CRLF and missing files give the same bytes as today.
5. `.apipe/pipeline.yaml` (~797-803) has a similar conversion. Leave it; it is not an append.

## Acceptance
- [ ] Install-level test with a mixed-ending `.gitattributes`: `new.startswith(old)` on bytes, and a second install leaves the bytes unchanged.
- [ ] Install-level test with no trailing newline (LF and CRLF content).
- [ ] `pytest` on the test files that cover `install claude --design` passes (name them in the PR).

## Files
- src/agentic_pipeline/install_claude.py and its existing test file

## Out of scope
The manifest rewrite; any other installed file.

## Decisions
- Run the decision-citation gate and cite whatever it names.
