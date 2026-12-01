# Ticket docs-480: skills: record evaluated sources in frontend-inspiration-sources

issue: #480
branch: claude/docs-480-inspiration-sources

## Goal
Record the evaluated design-inspiration sources in `skills/frontend-inspiration-sources/SKILL.md`, using only facts verified on 2026-12-01 (below), so agents know what to use, what to only look at, and what not to touch. Fixes #480.

## Requirements
Edit `skills/frontend-inspiration-sources/SKILL.md` (Tier 0 is a table at ~line 39, Tier 2 a bullet list at ~line 60, "Re-verification probes" a bash fence at ~line 145). Follow its existing style and its Rule 0: every figure carries "(checked 2026-12-01)" or sits under a dated heading, and nothing unverifiable is stated as fact. Then regenerate `.claude/skills/` with `python scripts/sync_claude_skills.py` (never edit `.claude/skills/` by hand), and bump the frontmatter `version` patch number.

Verified facts (2026-12-01; use these and only these):

1. **21st.dev, add under Tier 2.**
   - It is a community catalogue of React + Tailwind components. Its own claim is "12,000+".
   - `https://21st.dev/llms.txt` exists.
   - Append `.md` to supported pages, or send `Accept: text/markdown`. Examples: `https://21st.dev/@<author>/components/<slug>.md`, `https://21st.dev/@<author>.md`.
   - Retrieval: the free (Hobby) plan allows 2 component copies, retrievals or installs per day across Web, MCP and CLI. MCP `search` is free; `get_component` is paid retrieval. Builder is $6/mo billed yearly. Pricing is at `https://21st.dev/pricing.md`.
   - Licence: search and install responses carry no licence field. A licence exists only as a free-text `license` on publish metadata (OpenAPI). Rule: copy code only when the component page states an OSI licence (MIT, Apache-2.0, BSD, ISC); if no licence is stated, do not copy.
   - Keys: the API key goes in a header (`Authorization: Bearer` or `x-api-key`), never in a URL. Never paste a key into a URL or a committed file.
   - Do not vendor the `21st-cli-use` skill. It tells agents "Always search before hand-writing a component" and to "search 21st before hand-writing UI", which conflicts with the design-first workflow in docs/design-workflow.md, and it does no licence check.
2. **Supahero (`https://www.supahero.io`), add under Tier 0** (look only, no code). It is a curated gallery of website hero sections, now part of screensdesign.com. The site states "All rights reserved"; no code or licence was found.
3. **`Leonxlnx/taste-skill`** (`https://github.com/Leonxlnx/taste-skill`). Record it where the file keeps reviewed skills, or in the new list below if no better place exists.
   - MIT licence; v2.5.1; last push 2026-11-26.
   - Scope: company and marketing websites, static by default.
   - Its `scripts/icons.mjs` fetches brand SVGs over the network. Brand logos are third-party trademarks whatever the repo licence says, so do not reuse fetched brand icons in product UI.
   - Verdict: reference for copy tells and gate design; not for app UI.
4. **New section "Evaluated, not adopted" (checked 2026-12-01)**, one line each:
   - Originkit (`https://www.originkit.dev`): free animated components; source needs a free key; no component licence found (no `/terms` page).
   - MotionSites (`https://motionsites.ai`): paid prompts and templates; its terms forbid redistributing or republishing the prompt text, source code or library.
   - Annnimate (`https://annnimate.com`): paid GSAP motion components (Solo from €87/quarter); its terms forbid repackaging into other libraries, templates or marketplaces and forbid sharing standalone snippets. See #402.
5. **Re-verification probes**: add `curl -sS -o /dev/null -w '%{http_code}\n' https://21st.dev/llms.txt` (expect 200) and `curl -sS https://api.fontshare.com/v2/fonts | head -c 200` (expect JSON with `count`, `has_more`, `fonts`), in the style of the existing probes.

## Acceptance
- `python scripts/sync_claude_skills.py --check` exits 0 after regenerating (paste the output).
- `grep -n "21st.dev\|Supahero\|taste-skill\|Evaluated, not adopted\|api.fontshare.com" skills/frontend-inspiration-sources/SKILL.md` shows each entry (paste the output).
- Any test covering skills or their sync passes (Grep tests/ for `sync_claude_skills` or `frontend-inspiration-sources`; run those files with wsl_pytest, with explicit names). run_gates (secrets, g0-laziness, db-guard) passes. A gate finding on the curl lines or the URLs must be fixed by rewording, not by an allow marker, unless it is plainly a false positive.

## Files
- skills/frontend-inspiration-sources/SKILL.md
- .claude/skills/frontend-inspiration-sources/** (regenerated only)

## Out of scope
- #481 (font licence rule), vendoring anything.

## Decisions
none
