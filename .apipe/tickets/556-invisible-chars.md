# Ticket 556-invisible-chars: Invisible characters in gate paths, strict JSON from init

issue: #556
branch: claude/556-invisible-chars

## Goal
A proposed .NET gate command looks like what it runs, and `apipe init --json` is JSON that a strict parser accepts (#556).

## Requirements
1. `init._unsafe_reason` (`src/agentic_pipeline/init.py`) also refuses Unicode category Cf (format characters such as U+202E, U+2066, U+200B, U+200D, U+FEFF), with a reason of its own such as "an invisible format character". The printed reason and the manifest comment show the character escaped, as `escape_path` does today.
2. `apipe init --json` never contains a lone surrogate escape. A file name that is not valid UTF-8 is shown with its undecodable bytes escaped, in every field that can hold a path (`facts.services`, `facts.unreadable`, `gates_refused` and any other). One helper, applied in one place, so that new fields are covered. Two different names must not become the same text.
3. Output for repos without such names is byte-identical to today's.
4. Say the form in the `apipe init --json` section of `docs/install-claude.md`, in one or two sentences.

## Acceptance
- [ ] Tests, failing first: each character named in requirement 1 gives no gate and an escaped reason, in the printed output, the manifest and `init --json`.
- [ ] Linux test: a service directory and an unreadable `package.json` under directory names that are not valid UTF-8; the `init --json` text has no `\ud800`-`\udfff` escape outside a valid pair, and `json.loads(text)` can be encoded as UTF-8.
- [ ] A valid astral character (an emoji in a directory name) is kept.
- [ ] `pytest tests/test_init.py tests/test_init_facts.py tests/test_cli.py tests/test_conventions.py tests/test_doc_stale.py` passes in WSL, and `tests/test_init.py tests/test_init_facts.py` natively on Windows.

## Files
- src/agentic_pipeline/init.py, init_facts.py, docs/install-claude.md, tests/test_init.py, tests/test_init_facts.py

## Out of scope
Other stacks' commands and other commands' JSON. The PR says "Closes #556".

## Decisions
- Run the decision-citation gate and cite whatever it names.
