# Ticket 591-push-substitution: Guard refuses a push with a non-literal refspec

issue: #591
branch: claude/591-push-substitution

## Goal
The guard refuses a `git push` whose remote or refspec is not literal text (a backquote substitution, `$( )`, `<( )`, or a variable), because such a refspec can expand to `main`, `HEAD:main` or `--all` and slip past "no push to main/master" (#591).

`guard_adapter._has_variable_refspec` already treats such refspecs as unknown for the directory question; the plugin's push rules (`plugins/pipeline-guard` / `src/agentic_pipeline/guard_plugin.py`, find the push-to-main and explicit-refspec rules) do not.

Threat model: an agent (not a hostile human) that writes `git push origin $(...)` or `git push origin "$B"` and pushes to a protected branch without the guard seeing the name. Accepted gaps: aliases and git config (`push.default`, remote.*.push) set earlier in the same session are out of scope as today; a script file that runs git push is handled by the existing "push in any command text" rule only as far as today.

## Requirements
1. In every reading the guard already makes of the command (bash and PowerShell), a push whose remote or any refspec token is or contains a backquote substitution, `$( … )`, `<( … )`, a `$VAR`/`${VAR}` (bash) or `$var`/`$env:X` (PowerShell) expansion is refused, with a message telling the agent to write the remote and refspec literally (e.g. `git push origin HEAD:refs/heads/<branch>`).
2. Literal pushes are unchanged: every existing allowed row in the guard push tests stays allowed, including `git push origin HEAD:refs/heads/claude/x`, `-u`, `--force-with-lease` variants, and `-F`/message files that merely mention push.
3. Text inside a quoted commit/PR message that the guard already treats as data stays as it is today (do not widen refusals to messages beyond what the existing "push in command text" rule does).
4. Docstring/threat-model comment in the plugin and the guard rules list in docs/install-claude.md mention the new refusal.

## Acceptance
- [ ] Rows added to the `PUSH` table of `tests/test_guard_push_refs.py` (or its real equivalent) for backquote, `$( )`, `<( )`, bash variable, PowerShell variable refspecs and remotes; they fail on main and pass here.
- [ ] A differential of the whole guard decision against main over the existing guard test corpora/fuzz inputs: every difference is a push with a non-literal remote or refspec (show the count and a sample in the PR body).
- [ ] Guard test files pass in WSL via wsl_pytest (`-k guard`).

## Files
- src/agentic_pipeline/guard_plugin.py (and plugins/pipeline-guard if the rule lives there)
- tests/test_guard_push_refs.py
- docs/install-claude.md

## Out of scope
UTF-8 decoding in guard_plugin (#613, separate PR). Any change to the main-thread fence.

## Decisions
- Run the decision-citation gate and cite what it names, each with a one-line reason.
