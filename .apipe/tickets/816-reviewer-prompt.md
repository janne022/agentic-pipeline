# Ticket 816-reviewer-prompt: Belt prompts stay within their limit and say what is missing

issue: none
branch: none

## Goal
The prompts that the belt builds stay within their size limit and tell the reader what is missing (#816, and the prompt items of #759).

## Requirements
1. **A cut file list:** when the list of changed files or their diffs do not fit, the reviewer prompt says how many files are missing and what the reviewer must do: read those files in the worktree, and list under FOLLOW-UPS what it could not see. Files that are part of the contract's cases or milestones are listed first, so many early-sorting files cannot push them out.
2. **Untracked names** are dropped before anything else when space is short; their count stays.
3. **Ignored files:** the prompt says when the worktree has an untracked `.gitignore` or ignored files that hide changes, and `docs/trial-runbook.md` says no more than what is checked.
4. **Another base branch:** the diff for a pull request into a branch other than the default one contains all of its commits.
5. **One time limit** covers the two GitHub reads for the base together.
6. **Prompt size** is bounded by encoded bytes, as the program receives them (non-ASCII text grows when escaped), for the reviewer prompt and for defect text in the repair prompt. A long defect is cut with a visible mark, never the contract.
7. **Untrusted text:** the repair prompt marks reviewer defect text as data, not instructions. Check first what is there since #755.
8. The reviewer prompt states the merge bar: a blocking finding names the stated guarantee or the regression it breaks. A fail-open, a leaked secret or lost data in the changed code blocks even if the contract does not name it.

## Acceptance
- [ ] Each requirement has a test through the real prompt builder, with a contract near the size limit where size matters.
- [ ] A defect of 16000 characters of non-ASCII text gives a prompt under the limit, and no `prompt_too_large` stop.
- [ ] A test with 500 changed files, where a contract file sorts last, still lists it.
- [ ] No evidence of another head or an unread source is shown as current (the present tests hold).

## Files
- `src/agentic_pipeline/belt_prompt.py`, `src/agentic_pipeline/belt_git.py`, their tests, `docs/trial-runbook.md`

## Out of scope
- `belt.py`, `belt_claude.py` and the controller: three open branches change them. When a requirement needs a line there, leave it and list it in the PR (`_git_at_head`, the leading text of a malformed verdict, "did not report back", short defect ids).

- A third verdict for changes the reviewer cannot see: moved to #763, because the belt cannot handle it yet.

## Decisions
- `deterministic-ci-waits`, `user-extensions`: independent review is spine; incomplete evidence fails closed.
