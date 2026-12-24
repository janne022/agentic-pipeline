# Ticket 842-rust-guide: Rust guide for the desktop app

issue: none
branch: none

## Goal
`docs/rust-guide.md`: the rules a worker follows when writing the desktop app's Rust code, in the repository before the first line of Rust (#842; the owner asked for best practices first).

## Requirements
1. The guide is made from the research draft (path in the worker's prompt): the folder tree, errors and panics, async and child processes, WSL, state and types, protocol, security, tests, tools and the ten mistakes. Short rules a worker can follow; each with its reason in one clause.
2. Every rule says how it is checked: a tool (clippy lint, rustfmt, cargo-deny, a test) or review. A rule nobody can check is dropped or marked as advice.
3. The research marks what it did not verify. Check what can be checked from the primary pages (Tauri 2, the Cargo and Rust books, Clippy, Tokio, Microsoft's WSL pages) and cite the page; what stays unverified is listed as "to try first on a real PC", not written as a rule.
4. Disputed points get one choice for this project and one sentence why: `panic = "unwind"`, `opt-level`, few crates, no isolation pattern while all content is bundled.
5. Exact versions are named as "at the time of writing" in one table only.
6. It follows `docs/doc-standard.md` and `docs/comment-standard.md`, is listed where the other guides are listed, and is at most about 400 lines.

## Acceptance
- [ ] Each rule names its check or is marked as advice.
- [ ] Each statement about a tool's behaviour has a source link that was opened, or stands in the "to try first" list.
- [ ] Code examples: compiled with the installed toolchain in a temporary folder where they need only std, tokio, serde or thiserror; the PR says which were and which were not.
- [ ] `uv run python scripts/doc-stale.py docs`: 0 not ok, and the repository-wide document tests pass.

## Files
`docs/rust-guide.md` and the documentation index.

## Out of scope
`desktop/` itself, CI jobs, `.apipe/pipeline.yaml`, AGENTS.md and the role files.

## Decisions
None expected; check `decisions_list` for `docs/`.
