# Ticket 421-tested-by: TESTED_BY edges and the tests and untested queries

issue: #421
branch: claude/421-tested-by

## Goal
First part of #421: the graph links a function or class to the test files that import and call it, and answers "which tests cover this?" and "what has no linked test?".

## Requirements
1. `TESTED_BY` edges from a code node (function, class) to a test node. The target is the test function that holds the call, if the extractor can tell; otherwise the test file. State which in the PR. An edge exists only when a test file imports the module that defines the symbol, or the symbol itself, and calls or instantiates that name. The same bare name in an unrelated module gives no edge. Handle `import a.b`, `import a.b as m`, `from a.b import f`, `from a.b import f as g`, relative imports, names re-exported through an `__init__.py` if the present resolver supports that, and the TypeScript equivalents that the extractor already resolves. State what is not handled.
2. Provenance as for other edges: `resolved` is `syntactic` or `semantic` by the meaning those have today, with a confidence, its own pass name and the span of the call in the test file.
3. One definition of "test file", shared by `impact.py` and this pass. Today `impact._is_test`, `g0.is_test_path` and `graph_view._is_test_module` differ. Pick one for the graph and do not change the behaviour of `g0` or the results of `impact`.
4. The edges depend on two files. Incremental builds give the same edges as a full rebuild when the code file, the test file or an `__init__.py` between them changes, is renamed or is deleted. Look at how the doc edges and declared features are recomputed on each build. Building this repo must not become noticeably slower: measure it on a temp repo of about 500 files and report the time before and after.
5. Queries, CLI only: `apipe graph query tests SYMBOL` (name or node id) returns the tests with spans and provenance, per matching symbol if several share the name. `apipe graph query untested` lists functions and classes outside test files with no `TESTED_BY` edge, in a fixed order, with the caveat used for orphans: a missing edge is not proof. Both results stay within the byte bound used for `feature-map`, and report what was omitted. Reuse that code instead of copying it.
6. `orphans`, `impact`, `references`, `neighbors` of other nodes, the graph view and existing counts: adding `TESTED_BY` must not make code look used or change their results, except that `neighbors` of a code node may show the new edges. Check each consumer that reads all edges.
7. Document both queries where the others are documented.

## Acceptance
- [ ] On a fixture, a function imported and called by a test file gets a `TESTED_BY` edge with the span of the call (test), for each import form of requirement 1.
- [ ] No edge for a same-named function in another module, for an import without a call, and for a call without an import (tests).
- [ ] Incremental equals full for each case of requirement 4 (tests, on duckdb and sqlite).
- [ ] `untested` lists a function without a test, not one with a test, and carries the caveat (test). Byte bound and omissions (test).
- [ ] `orphans` and `impact` results on a fixture are the same with and without the new pass (test).

## Files
- src/agentic_pipeline/repo_graph/ (a new module for the pass, extract.py, store.py, service.py), cli.py, impact.py only for the shared helper, docs, tests/test_graph_tested_by.py (new, small temp repos that work with `--noconftest`)

## Out of scope
Edges from milestone `case_ids`, step definitions and scenarios (later parts of #421), and MCP tools (they change the generated role files, which only the owner can update). The PR says "Part of #421".

## Decisions
- Run the decision-citation gate and cite whatever it names; read the accepted decisions on the graph before designing.
