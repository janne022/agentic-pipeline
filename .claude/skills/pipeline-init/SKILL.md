---
name: pipeline-init
description: Set up the pipeline in a target repo. Runs `apipe init --json`, asks the owner the open conventions choices in one message, and writes the answers into `.apipe/pipeline.yaml` in a PR.
---
<!-- Generated from skills/pipeline-init/SKILL.md by scripts/sync_claude_skills.py; edit the source and re-run. -->

# Pipeline init

Detection is done by `apipe init --json`. You ask the owner only what is still
open and write down the answers. You do not guess and you do not detect by hand.

## Procedure

1. **Branch.** Work on a branch or worktree of the target repo, never on its
   default branch.
2. **Facts.** Run `apipe init --json --repo <target>`. Read these fields:
   - `facts`: `stacks`, `services` (`dir`, `stack`), `package_managers`,
     `packages`, `frameworks`, `graph_languages`, `unreadable`.
   - `settings`: every key as `value` and `source` (`declared`, `detected` or
     `default`).
   - `undecided`: the keys whose source is `default`, each with `default` and
     `allowed`.
   - `gates`: the gate commands `apipe init` proposes.
   If `facts.unreadable` lists a file, tell the owner; the rest is still valid.
3. **State what you found.** Give the repo kind (`repo_kind`) and the evidence:
   the entries in `facts.frameworks` and `facts.services`. Keep `declared`
   settings as they are. Show `detected` ones and ask the owner to confirm.
4. **Ask once.** Send one message with every open choice. For each: the key,
   the allowed values, the default, and your recommendation with a reason. Ask
   only about keys that matter for the repo kind: no UI keys for a backend, no
   `design_workflow` for a library. Then wait. A key the owner does not answer
   stays undeclared: leave it out of the manifest.
5. **Write.** If there is no `.apipe/pipeline.yaml`, run `apipe init --repo
   <target>` and commit its `.apipe/pipeline.yaml.proposed` as
   `.apipe/pipeline.yaml`. Put the answers and the confirmed detections under
   `conventions:`. Change `gates:` only as `apipe init` proposed and the owner
   confirmed. Check with `apipe conventions --repo <target>`.
6. **Agent files.** If `facts.services` has more than one entry, run
   `apipe docs agents --write --repo <target>` and commit what it writes, unless
   `service_agent_files` was declared or answered `off`. It only manages marked
   blocks in `AGENTS.md`. For a single entry with `service_agent_files=on`, use
   the template in `references/graph.md`; if that `AGENTS.md` exists, do not
   overwrite it: propose an addition in the PR body.
7. **Open a PR.** The body lists each setting with its value and whether it was
   `declared`, `detected` or `answered`, in the order of `settings`.

## Which reference for which key

Read only the reference of the keys you ask about. Install commands for runners
and packages are in the references and nowhere else.

| Keys | Read |
| --- | --- |
| `ui_library`, `ui_styling` | `references/ui.md` |
| `bdd`, `bdd_runner`, `e2e_runner` | `references/bdd.md` |
| `graph_at_init`, `graph_languages`, `service_agent_files` | `references/graph.md` |
| `design_workflow` | `references/design.md` |
| `architecture`, `multi_project_orchestrator` | `references/architecture.md` |

`repo_kind`, `js_package_manager` and `python_env` need no reference. Values:
`repo_kind`: `frontend`, `backend`, `fullstack`, `library`, `cli`, `infra`,
`auto`. `js_package_manager`: `pnpm`, `npm`, `yarn`, `bun`, `auto`.
`python_env`: `uv`, `pip`, `poetry`, `conda`, `auto`. Recommend the manager
whose lockfile `facts.package_managers` shows.

## Rules for what you write

- No timestamps, run ids or absolute paths in any file or in the PR body.
- Lists in fixed order: services by `dir`, settings in `settings` order.
- Do not edit `.claude/settings*.json`, `.mcp.json` or the generated workflow.
