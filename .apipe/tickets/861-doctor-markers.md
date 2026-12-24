# Ticket 861-doctor-markers: One rules block, and a doctor that names what is damaged

issue: none
branch: none

## Goal
The installer never adds a second rules block to `AGENTS.md`, and `apipe install doctor` says exactly what is wrong with a damaged one (rest of #861).

## Requirements
1. **No second block (F6).** Markers that do not count as whole lines outside a fence but look like ours make `install claude` stop as a conflict, with nothing changed, also with `--force`, and with the line numbers: a begin or end marker that is indented by hand, and a real block that lies between two stray fences. Before #850 these were a conflict; today the install writes a second block and the doctor passes.
   - Must keep working: a marker quoted in the user's own text or shown as an example inside a properly closed code fence (`docs/install-claude.md` promises that it is left alone), CRLF files, a file without any marker, one good block.
   - Decide the rule in `agentdocs.py` in one place (`find_block` and what it uses), for the installer and the doctor. State it in the document in two sentences. Where a case cannot be told from a quoted example, say which way it goes and why; never delete or rewrite the user's text.
2. **The doctor names the damage (F7).** `doctor` uses the second value of `find_block` (today ignored, `install_claude.py`, "AGENTS.md rules block missing"): repeated or unbalanced markers are a finding with the lines to fix. The check "differs from this version" looks at the block that was found, not at whether the current text occurs anywhere in the file: today a fenced copy of the current block hides a stale real one.
3. **Read-only files on Windows (F8).** A read-only `opencode.json` (and any other file the renderer renews through `atomic_write`) is either renewed or refused before the first write with its path, as the document says for read-only files; no `.tmp` file stays behind. First find out what happens today, on Windows and in WSL; if it is fine already, say so with the test and change nothing.
4. **Message (F1 of #862).** `install claude --no-graph` on an `.apipe` that cannot be entered names the folder again (`.apipe is not readable`), as before #862, not `.apipe/pipeline.yaml: Permission denied`. Correct the docstring of `_written_in_folders`.
5. **Document (F2 of #862).** "Linked folders" says that a folder that cannot be looked at is refused too, also by `apipe init`.

## Acceptance
- [ ] Indented begin, indented end, both indented, and a real block between two stray fences: exit 1, the file is byte for byte unchanged, also with `--force`; the message names the lines. Each fails on the old code.
- [ ] A quoted marker, a fenced example, CRLF, no marker, one good block behave as before (existing tests unchanged).
- [ ] The doctor reports repeated and unbalanced markers with lines, and a stale block beside a fenced copy of the current one. Each fails on the old code.
- [ ] Read-only file: result and no leftover, on Windows and in WSL.
- [ ] `--no-graph` on an unreadable `.apipe`: the message of requirement 4.
- [ ] A second `install claude` on a good target changes nothing.

## Files
`src/agentic_pipeline/agentdocs.py`, `src/agentic_pipeline/install_claude.py`, `src/agentic_pipeline/agent_render.py` if F8 needs it, `docs/install-claude.md`, the tests beside them.

## Out of scope
Whether a linked `.claude` is refused (owner's decision). The generated workflow: the doctor warns already, and the document says why it is a warning.

## Decisions
Check `decisions_list` for the touched paths; `user-extensions` and `deterministic-ci-waits` are in scope by path.
