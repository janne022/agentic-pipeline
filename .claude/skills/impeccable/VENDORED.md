# Vendored: impeccable

source: https://github.com/pbakaus/impeccable
- Upstream: (Apache-2.0, see LICENSE and NOTICE.md)
- Release: Skill 4.9.1 (tag `skill-v4.9.1`)
commit: acb4cfe14470b1fdf51e855431af618d936b7db8
- Vendored: 2026-11-15
- Copied from: `.claude/skills/impeccable/` at that commit (SKILL.md, reference/, scripts/, data/), plus the repository LICENSE and NOTICE.md.

Do not edit; re-vendor to update.

`.claude/skills/impeccable/` is generated from this directory by
`scripts/sync_claude_skills.py`, byte for byte (vendored skills keep their full
frontmatter). Do not edit the generated copy either.

`scripts/impeccable` is a POSIX `sh` launcher (hooks and the skill invoke it
through `sh`; on Windows use Git Bash, or `scripts/impeccable.cmd`). It verifies
and, on first use, downloads the pinned engine binary; see docs/design-workflow.md.
Line endings are significant (`impeccable.cmd` must stay CRLF, the launcher LF),
which is why `.gitattributes` marks vendored skills `-text`.

The four `impeccable-*` subagents in `.claude/agents/` come from the same commit;
only their `model: inherit` line was changed to `model: sonnet`.

---

Generated from skills/impeccable/ by scripts/sync_claude_skills.py (byte-for-byte copy); edit nothing here, re-vendor the source instead.
