# Ticket 326-guard-push-dir: Guard checks the repository that is pushed

issue: #326
branch: claude/326-guard-push-dir

## Goal
Two open guard items of #326: the push-time gates check the repository that is really pushed, and the workspace boundary does not grow to a directory that is no checkout.

## Requirements
1. `guard_adapter.push_directory`: when the target of `git -C <target> push` or of the leading `cd <target> &&` holds an unresolved variable or command substitution (`$`, a backtick, `%VAR%` and `$env:` in PowerShell commands), the push is refused with a message that names the target and tells the agent to write the path literally. Today it falls back to `cwd`, so the gates may check another repository than the one that is pushed.
   a. A variable that the same command assigns a literal value to before its use (`W=/path; git -C "$W" push ...`, `W=... && cd "$W" && ...`) is resolved, if the guard has or can simply get that from its existing parser. If not, it is refused too. `$HOME`, `~` and `$PWD` are resolved.
   b. A literal target that is not an existing directory behaves as today.
   c. The last directory counts: `cd a && cd b && git push`, a `cd` directly before the push in a longer command, `git -C a -C b push`. If the code handles only some of these today, either handle them or refuse what is not understood. Do not scan the wrong directory. State each form in the PR.
   d. Single-quoted `'$x'` is a literal name.
2. `guard_plugin._widen_to_project`: when neither `CLAUDE_PROJECT_DIR` nor an ancestor holds `.git`, the workspace is returned unchanged. A `.git` that is found above the home directory or at a drive root does not widen the boundary beyond what is sensible: check what happens today and say so; change it only if it is clearly wrong.
3. No new false refusals in ordinary pushes: `git push origin HEAD:refs/heads/x` alone, with a literal `-C`, with a literal `cd`, from a worktree, with `$VAR` in other places of the command (branch name, message file), and in a command that only mentions a push.
4. The text of the refusal and the docs ("The guard" in `docs/install-claude.md`) describe the rule. The rule keeps its existing id or uses the id of the push check; `docs/rule-enforcers.md` stays true.

## Acceptance
- [ ] Failing first: `D=$(pick); cd "$D" && git push origin HEAD:refs/heads/x` is refused, and the gates do not run on `cwd` (test through the hook entry point with a payload as Claude Code sends it, for Bash and PowerShell).
- [ ] A table test of the forms in requirements 1 and 3 with the directory that is checked, or the refusal.
- [ ] A test that a `CLAUDE_PROJECT_DIR` without `.git` does not widen the workspace.
- [ ] The existing guard tests pass in WSL; native Windows gives the same failures as on `main` and no others (give both numbers).

## Files
- src/agentic_pipeline/guard_adapter.py, guard_plugin.py, docs/install-claude.md, tests beside the existing guard tests

## Out of scope
Other items of #326, protection of the guard files (#414), `.claude/**`. The PR says "Part of #326" and names the two items.

## Decisions
- Run the decision-citation gate and cite whatever it names; read the accepted decisions on the guard first.
