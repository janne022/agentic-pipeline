# Ticket 417-init-skill: pipeline-init skill

issue: #417
branch: claude/417-init-skill

## Goal
The rest of #417: a `pipeline-init` skill that runs `apipe init --json`, asks the owner the open choices in one batch, and writes the answers into `.apipe/pipeline.yaml` in a PR. Detection stays in code (done in #541 and #549).

## Requirements
1. New skill `skills/pipeline-init/`: a short `SKILL.md` plus one reference file per area: `references/ui.md`, `bdd.md`, `graph.md`, `design.md`, `architecture.md`. The entry file says which reference to read for which open setting, and to read no others. Render it with `python scripts/sync_claude_skills.py`.
2. The procedure in `SKILL.md`:
   a. Work on a branch or worktree of the target repo, never on its default branch.
   b. Run `apipe init --json` and read `facts`, `settings`, `undecided`, `gates`. Use the real field names and the real setting keys and values from `init_facts.py` and `conventions_schema.py`.
   c. State the repo kind with its evidence. Keep declared settings as they are; show detected ones for confirmation.
   d. Ask every open choice in one message, each with its allowed values, the default, and a recommendation with a reason. Ask only about settings that matter for the repo kind (no UI questions for a backend). Wait for the answer. An unanswered setting stays undeclared; do not guess.
   e. Run `apipe init` if the repo has no manifest, then write the answers under `conventions:`. Check with `apipe conventions`. Do not change `gates:` beyond what `apipe init` proposed and the owner confirmed.
   f. When the per-service agent file setting is on, write one `AGENTS.md` per detected service from the template in `references/graph.md` (or the area where it fits best). Never overwrite an existing `AGENTS.md`; propose an addition in the PR instead.
   g. Open a PR whose body lists each setting, its value, and whether it was declared, detected or answered.
3. Package guidance: `references/bdd.md` names `@cucumber/cucumber` (JS/TS), `pytest-bdd` (Python) and `Reqnroll` (.NET), with install commands. For another stack the skill searches for a maintained, popular package and reports the evidence; if none is good it says so and leaves the setting undeclared. Check each install command against the tool's official documentation, and cite the URL. `references/ui.md` points to the `pick-ui-library` skill instead of repeating it, `design.md` to `docs/design-workflow.md`.
4. Install instructions for runners and packages appear only in the reference files, not in `SKILL.md`, agent files or the templates for `AGENTS.md`.
5. Nothing the skill writes contains timestamps, run ids or absolute paths, and list order is fixed.
6. Size limit: `SKILL.md` at most 900 words, checked by a test.
7. If `apipe install claude` installs skills into target repos from a list, add this skill to it. If it does not install skills, say in the docs how a target repo gets this one. Add a short section to `docs/install-claude.md` next to `apipe init --json`.

## Acceptance
- [ ] `python scripts/sync_claude_skills.py --check` passes and `.claude/skills/pipeline-init/` exists.
- [ ] A test checks the size limit, that each reference file exists and is named in `SKILL.md`, and that no install command (`npm install`, `pnpm add`, `uv add`, `pip install`, `dotnet add`) is in `SKILL.md`.
- [ ] A test checks every setting key and value named in the skill against `conventions_schema`, so the skill cannot drift from the schema, and that each key of the schema is covered by the skill.
- [ ] A test runs `apipe init` twice on one fixture repo per kind (Python backend, TS frontend, fullstack, .NET) and finds byte-identical files.
- [ ] `pytest tests/skills tests/test_claude_code_setup.py tests/test_init.py tests/test_init_facts.py tests/test_doc_stale.py` passes.

## Files
- skills/pipeline-init/**, .claude/skills/pipeline-init/** (generated), docs/install-claude.md, tests/skills/test_pipeline_init_skill.py (new), src/agentic_pipeline/install_claude.py only for requirement 7

## Out of scope
Detection changes, new settings, `.claude/agents/**`, `.claude/settings.json`, and the BDD gate itself (#418). The PR says "Closes #417" only if every requirement of the issue is met, otherwise "Part of #417" with what is left.

## Decisions
- Run the decision-citation gate and cite whatever it names.
