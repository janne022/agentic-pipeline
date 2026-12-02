# Ticket 416-manifest-settings: Manifest: per-repo pipeline settings in conventions

issue: #416
branch: claude/416-manifest-settings

## Goal
`conventions:` in the manifest has three keys. Add the per-repo settings that the pipeline keeps in prose today, so the agent-led init (#417) and BDD (#418) can read them.

## Requirements
1. New flat keys in `conventions_schema.py`, with today's semantics: absent = undeclared default, `auto` = detect, a stated value = declared fact, `is_declared(key)` per key.
   - `repo_kind`: frontend, backend, fullstack, library, cli, infra, auto. Default auto.
   - `ui_library`: shadcn, heroui, mui, radix, other, none, auto. Default auto.
   - `ui_styling`: tailwind, css-modules, vanilla-extract, styled-components, css, other, none, auto. Default auto.
   - `design_workflow`: on, off. Default off.
   - `bdd`: on, off. Default on.
   - `bdd_runner`: cucumber-js, pytest-bdd, reqnroll, other, none, auto. Default auto.
   - `e2e_runner`: playwright, cypress, other, none, auto. Default auto.
   - `architecture`: vertical-slice, layered, clean, modular-monolith, other, auto. Default vertical-slice: a proposal, so it reads "not declared" until stated.
   - `graph_at_init`: on, off. Default on.
   - `graph_languages`: a nonempty list without duplicates, or `auto`. Allowed values are the languages the graph extractor really parses; find them in `repo_graph/` and tie the two with a test, since the schema may not import that package. Default auto.
   - `service_agent_files`: on, off. Default off.
2. YAML trap: PyYAML reads unquoted `on`/`off`/`yes`/`no` as booleans. For on/off keys accept `true`/`false` and the strings `on`/`off`, stored as `on`/`off`. Booleans for any other key stay errors.
3. An unknown value is an error that names the key and every allowed value.
4. `apipe conventions` lists each new key and prints "not declared" for absent ones. Detect a value only where `conventions.py` already reads the needed artifact; otherwise report "not detected". Invent no new detection.
5. Stdlib only, no import of `conventions.py`. Nothing enters `GATE_KEYS`, and no gate exit code changes. Declaring a setting changes no behaviour yet; say so in the docs.
6. Re-vendor `.apipe/pipeline/` with the repo's own mechanism (`init.vendor_pipeline`), never by hand.
7. Document the keys where `conventions:` is documented.

## Acceptance
- [ ] One test per key: a valid value loads and is declared; an unknown value exits 2 with the allowed values listed.
- [ ] Tests: unquoted `on`/`off` in real YAML text; absent keys print "not declared"; a partial block declares only its own keys; `to_dict()` has every key.
- [ ] `pytest` passes on the new tests and every existing test that covers conventions, the manifest, init, the vendored copy and the gate ladder (find them with Grep; list them in the PR).

## Files
- src/agentic_pipeline/conventions_schema.py, conventions.py, manifest.py if needed; .apipe/pipeline/ (re-vendored); tests; docs

## Out of scope
Any consumer of the settings (#417, #418); this repo's own `.apipe/pipeline.yaml`.

## Decisions
- `user-extensions`, `deterministic-ci-waits`: path scope only.
