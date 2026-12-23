# Ticket 634-arch-config: Generate a native architecture config from the manifest

issue: none
branch: none

## Goal
`apipe` can generate a native architecture config from the manifest (#634 item 1).

## Requirements
1. From the manifest's `architecture:` section, generate an import-linter config (Python) or a dependency-cruiser config (TypeScript), chosen by the languages of the contracts. Only on request (a flag or a subcommand, whichever fits the existing CLI), never silently.
2. The generated config allows and forbids the same edges as the `architecture` gate for a fixture. What the tool cannot express is listed in a comment in the file and on stderr, not dropped silently.
3. An existing config that the user wrote is kept; the file carries a marker that it was generated, and a second run gives the same bytes.
4. No new runtime dependency. If import-linter is available through the existing test dependencies, run it; otherwise use golden files and say so.
5. The docs list the supported tools and what is not covered.

## Acceptance
- [ ] Golden-file tests for a Python and a TypeScript fixture, and for each contract type the manifest knows.
- [ ] A test that compares the gate's verdict with the generated rules for allowed and forbidden edges.
- [ ] Tests for an existing config, a second run and an unsupported contract.
- [ ] `wsl_pytest tests -k "arch or init or manifest or features" -m "not slow"` passes.

## Files
- a new module, src/agentic_pipeline/cli.py, features.py if commands are listed there
- tests, docs, README.md

## Out of scope
- The extractor (item 4), required checks (item 3), init.py's handling of kept files (PR #791).

## Decisions
Check `decisions_list` for the changed paths.
