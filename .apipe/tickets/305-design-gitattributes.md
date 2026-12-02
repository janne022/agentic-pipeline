# Ticket 305-design-gitattributes: install claude --design: write .gitattributes for vendored skills

issue: #305
branch: claude/305-design-gitattributes

## Goal
`apipe install claude --design` copies vendored skills that depend on exact line endings (`impeccable.cmd` is CRLF) but adds no `.gitattributes` lines, so a target with `* text=auto eol=lf` breaks the Windows launcher. Make the installer add them.

## Requirements
1. New pure function in `install_claude.py`, next to `add_vendored`: `add_gitattributes(text: str | None, dirs: list[str]) -> str`. It appends `<dir>/** -text` for each dir that lacks that exact line (compare stripped lines), after one comment line saying the files are vendored byte for byte. It leaves every existing line untouched and returns the input unchanged when nothing is missing. Missing lines go at the end of the file, because later lines win in `.gitattributes`.
2. `install(design=True)` applies it with `design_vendored_dirs(dfiles)`, prints `wrote`/`would write`/`unchanged .gitattributes ...` in the same style as the manifest step, honours `--dry-run`, preserves CRLF in an existing file, and works with or without a manifest. It is never a conflict. Without `--design`, `.gitattributes` is not touched.
3. `_design_findings` (doctor) reports `.gitattributes: lacks <dir>/** -text` per missing dir.
4. Document it in the `--design` part of `docs/install-claude.md`.

## Acceptance
- [ ] `pytest tests/test_install_claude_design.py tests/test_install_claude.py` passes with new tests: lines added to a missing file and to an existing file with `* text=auto eol=lf`; second run is byte-identical; `--dry-run` writes nothing; CRLF file stays CRLF; install without `--design` creates no file; doctor reports a removed line.
- [ ] A test with real git in a tmp repo whose `.gitattributes` starts with `* text=auto eol=lf`: after install and `git add`, the blob of `.claude/skills/impeccable/scripts/impeccable.cmd` is byte-identical to the source (contains CRLF).

## Files
- src/agentic_pipeline/install_claude.py
- tests/test_install_claude_design.py
- docs/install-claude.md

## Out of scope
This repo's own `.gitattributes`; the `.apipe/pipeline` ladder files.

## Decisions
- `user-extensions`, `deterministic-ci-waits`: path scope only.
