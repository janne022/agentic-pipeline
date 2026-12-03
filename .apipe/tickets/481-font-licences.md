# Ticket 481-font-licences: Font sources and the font-licence rule

issue: #481
branch: claude/481-font-licences

## Goal
Fontshare has families under SIL OFL and under ITF's Free Font License (FFL). According to #481, FFL forbids committing the font files to a public repository. This repo is public and agents could commit such files. Add a font-sources section with a licence rule.

## Requirements
1. First read the licence at its source: open https://www.fontshare.com/licenses/itf-ffl with the browser tools (the page is rendered by JavaScript). Confirm what #481 claims about section 02: public repositories, subsetting, format conversion, offering the font to third parties. Quote only what you read there, with the licence version, the link and the date you checked. If the page does not load or contradicts the issue, do not write from memory or from third-party sites: report `blocked` with what you saw.
2. Add a `## Font sources and licences` section to `skills/frontend-inspiration-sources/SKILL.md`, in the skill's style (verified state with a date, a probe to re-verify), and bump its version.
3. Allowed ways to use an FFL family: the Fontshare CSS API (state the privacy cost and that there is no availability guarantee) or a private deploy artifact. OFL families may be committed together with their `OFL.txt`.
4. The designer records each font's licence (`ofl`, `itf_ffl`, `google-ofl`, ...) next to the font family token in `design/tokens/*.json` and in `DESIGN.md`.
5. Mention passing Fontshare names to `impeccable font-match --rank ... --candidates`. Do not edit the vendored `skills/impeccable`.
6. Run `python scripts/sync_claude_skills.py` to regenerate `.claude/skills/`; never edit the copy.

## Acceptance
- [ ] The section quotes FFL section 02 with version, link and check date, and holds the rules of requirements 3-5.
- [ ] `python scripts/sync_claude_skills.py --check` passes.
- [ ] `git diff --stat origin/main...HEAD -- skills/impeccable .claude/skills/impeccable` is empty.

## Files
- skills/frontend-inspiration-sources/SKILL.md and its generated copy

## Out of scope
A gate for committed font binaries; adding any font file.

## Decisions
- none expected; run the decision-citation gate and cite whatever it names.
