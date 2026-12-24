# Ticket 861-links-outside: Install and init refuse folders that lead outside the target

issue: none
branch: none

## Goal
The installer never writes outside the repository the user named because a folder in it is a link.

## Requirements
Part of #861 (first item, F4 of the review of #850). `apipe install claude` and `apipe init` follow a linked folder in the target (`.apipe`, `.github`, or one below them) and write into the place it leads to, outside the repository the user named. `_preflight` (`install_claude.py`) asks only whether a folder is usable. The skill and design files have their own check already (`_obstacle`, `_design_obstacle`).

Corrected before the review: requirements 1, 4 and 6 and the first acceptance item also refused a `.claude` that leads outside, which removes something main supports on purpose (a shared settings folder) and needs the owner's decision.

1. Before the first write, `install` and `init` refuse when `.apipe`, `.github` or a FOLDER below them on the way to a file they write leads outside the resolved target: a symlink, a Windows junction or another name surrogate, also a dangling one. `.claude` and everything below it behave as before. Exit 2, nothing written, and the message names the link, where it leads, and what to do. `--force` does not override it. A `--dry-run` says the same.
2. A linked folder that stays inside the target keeps working. A linked FILE (for example `AGENTS.md`) keeps working too, as `docs/install-claude.md` says ("a symlink to it stays").
3. The target itself may be reached through a link: it is resolved first, as today.
4. One place decides this, for both commands and for every path they write below `.apipe` and `.github`: `.apipe/station.json`, the proposals, the gate ladder, the graph store, the PR template, the workflow, labels. Derive the list from the code. The behaviour for skill and design files stays (kept and named, not refused).
5. `apipe install doctor` and `apipe station update` do not get worse: say what each does on such a target, with a test.
6. The check reads; it follows no link to write, and an entry it cannot look at is refused with the reason. Folder permissions stay with the preflight.
7. A link swapped in between the check and the write stays possible: say so in the docs, do not try to close it here.

## Acceptance
- [ ] For each of `.apipe`, `.apipe/pipeline`, `.github` and `.github/workflows` as a link to a folder outside: `install` and (where it writes there) `init` exit 2, name the link and its goal, the outside folder is byte for byte and entry for entry unchanged, and so is the target. Each test fails on the old code wherever that wrote outside; the PR lists what the old code did per case. A `.claude` or `.claude/agents` link leading outside is followed as before.
- [ ] The same with a junction on Windows (skipped elsewhere, run by hand on Windows), and with a dangling link.
- [ ] A link that stays inside the target, a linked `AGENTS.md` and a target reached through a link install as before.
- [ ] `docs/install-claude.md` says which links are refused and which are followed.

## Files
`src/agentic_pipeline/install_claude.py` (`_preflight`, `_install`), `init.py` (`init_repo`, `vendor_pipeline`, `write_manifest_proposal`, `write_pr_template`), perhaps `agent_render.py`. Tests beside `tests/test_install_claude_skill_paths.py` (it has `link`, `junction`, `dangling_junction` helpers). Derive the related test files with Grep, do not guess.

## Out of scope
The other items of #861; a rewrite of the writers.

## Decisions
`user-extensions`, `deterministic-ci-waits`: neither changes; check with `decisions_list`.
