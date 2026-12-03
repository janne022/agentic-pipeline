# Ticket 420-feature-nodes: Graph: feature and scenario nodes from .feature files

issue: #420
branch: claude/420-feature-nodes

## Goal
First part of #420: `.feature` files become `feature` and `scenario` nodes in the repo graph, so later queries can list what a feature contains.

## Requirements
1. New module `src/agentic_pipeline/repo_graph/gherkin.py`: a small deterministic line parser on the standard library, with no new dependency. It returns the feature (name, tags, line span) and its scenarios (keyword, name, tags, line span, steps with keyword, text and line). It handles `Feature`, `Rule`, `Background`, `Scenario`, `Example`, `Scenario Outline`, `Scenario Template`, `Examples`, `Scenarios`, comments, tags over several lines, doc strings (`"""` and ```` ``` ````) and data tables. Keywords inside doc strings are text. CRLF and a BOM are handled.
2. `extract.py`: each parsed `.feature` file gives one `feature` node and one `scenario` node per scenario, with `CONTAINS` edges file -> feature -> scenario, and provenance and source spans as other nodes have. Use the existing node, edge and file-fact types, and the existing id scheme. Ids are stable when an unrelated scenario is added, and unique when two scenarios share a name (a counter in file order among equal names).
3. A `.feature` file that cannot be parsed (no `Feature:`, not UTF-8, or a `# language:` other than English) keeps its file node, gets no feature node, and is marked in the way the extractor already marks degraded files. It never fails the build.
4. Incremental builds re-extract only a changed `.feature` file; deleting it removes its nodes and edges. If stored facts from an older extractor need a rebuild, use the store's existing version mechanism.
5. The `definition` and `neighbors` queries find feature and scenario nodes by name and id. `orphans`, `impact` and the graph view must not report scenarios as dead code or change their results for code: check how each treats unknown node kinds and add a test for each. Update any list of node kinds (`ir.py`, schemas, docs).
6. The fallback mode without tree-sitter gives the same feature and scenario nodes.

## Acceptance
- [ ] A fixture repo with two `.feature` files gives 2 feature nodes and their scenario nodes with `CONTAINS` edges and correct line spans (test).
- [ ] Parser tests for each construct of requirement 1, and for the three unparseable cases.
- [ ] Incremental test: one changed file is re-extracted, the other's facts are reused; a deleted file leaves nothing behind.
- [ ] Tests for requirement 5 (orphans and impact unchanged) and requirement 6.
- [ ] This repo's `features/pipeline-v2/*.feature` parse, with the scenario counts stated in the test.

## Files
- src/agentic_pipeline/repo_graph/gherkin.py (new), extract.py, ir.py if needed, docs for the graph, tests/test_graph_feature_nodes.py (new, small temp repos that work with `--noconftest`)

## Out of scope
The manifest `features:` list, the `feature_map` query, fuzzy lookup, MCP tools, step definitions and TESTED_BY (#421). The PR says "Part of #420".

## Decisions
- Run the decision-citation gate and cite whatever it names; read every accepted decision on the graph before designing.
