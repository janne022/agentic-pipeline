# Ticket 420-feature-map: Declared features and a feature-map graph query

issue: #420
branch: claude/420-feature-map

## Goal
Second part of #420: declare features in the manifest, and ask the graph what belongs to a feature, by exact or approximate name. The first part (#548) added `feature` and `scenario` nodes from `.feature` files.

## Requirements
1. Manifest: an optional top-level `features:` list. An entry is a name (string) or a mapping with `name` and optional `paths` (repo-relative POSIX files or directories that belong to the feature). Validate in `src/agentic_pipeline/manifest.py`: non-empty names, no duplicates after normalising case and whitespace, unknown keys refused, and the same path rules as `vendored:` (share the path check, do not copy it; `vendored:` messages and behaviour stay the same). A manifest without `features:` behaves as today.
2. Graph build: each declared feature without a matching `.feature` feature (same normalised name) becomes a `feature` node with `resolved: declared` in its props, and the manifest file as its source. A declared feature that does match adds no second node; its `paths` still count for the query. An invalid or missing manifest never fails the build and gives no declared nodes.
3. Incremental builds: adding, renaming or removing an entry updates the nodes even if no other file changed; adding or deleting a matching `.feature` file removes or brings back the declared node. An unrelated change leaves the nodes as they were.
4. Query `feature-map NAME` (`apipe graph query feature-map NAME --repo .`, beside the kinds in `cli.py`, `repo_graph/service.py` and `store.py`). It returns the feature (or features, if several files use the name), its scenarios with spans, its docs and its governing decisions. Docs and decisions come from the existing `documentation` logic, applied to the feature's file and the declared `paths`, without duplicates. Edges and records keep their provenance. Include an explicit field saying that step definitions and code are not linked yet (#421), so that an empty list is not read as "no code".
5. Lookup: exact name or node id first, then normalised name, then approximate matches using the standard library only. Approximate matches are returned as `candidates` with a score, in a deterministic order and limited in number. They are never presented as the feature itself. No match gives an empty result, not an error.
6. The result stays within a byte bound, using the bounding helper other graph results already use if there is one. Cut on whole rows and report what was omitted.
7. Document the manifest key and the query where the other keys and kinds are documented.

## Acceptance
- [ ] Manifest tests: valid strings and mappings, each refused form, and no `features:` key.
- [ ] A declared feature without scenarios appears with `resolved: declared`; one that matches a `.feature` file gives a single node (tests).
- [ ] Incremental tests for each case of requirement 3, comparing the incremental result with a full rebuild.
- [ ] `feature-map` on a fixture returns scenarios, docs and decisions; a large fixture stays within the byte bound and reports omissions (tests).
- [ ] Lookup tests: exact, id, different case, a typo (candidates only), two files with one name, no match.
- [ ] `orphans` and `impact` results for code are the same with and without declared features (test).
- [ ] The generated CI file and vendored gate copies are in sync if `manifest.py` is one of their sources.

## Files
- src/agentic_pipeline/manifest.py, cli.py, repo_graph/ (extract.py, store.py, service.py, a new module for the lookup if it helps), docs, tests/test_graph_feature_map.py (new, small temp repos that work with `--noconftest`), manifest tests

## Out of scope
The MCP tool `graph_feature_map` (it changes the generated role files, which only the owner can update), step definitions and TESTED_BY (#421), and adding a `features:` list to this repo's own manifest. Do not change `gates:`. The PR says "Part of #420".

## Decisions
- Run the decision-citation gate and cite whatever it names; read the accepted decisions on the graph and the manifest before designing.
