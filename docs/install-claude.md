# Install the Claude Code mode on another repo

```bash
cd <hermes-pipeline checkout>
uv run hpipe install claude --repo /path/to/target --dry-run   # print the plan
uv run hpipe install claude --repo /path/to/target
uv run hpipe install doctor --harness claude --repo /path/to/target
```

## What it writes in the target

| File | Content |
| --- | --- |
| `.claude/settings.json` | A `PreToolUse` hook (`Bash\|PowerShell\|Write\|Edit\|NotebookEdit`) running `uv run --project "$HPIPE_HOME" python -P -m hermes_pipeline.guard_hook`. Other keys and hooks are kept. |
| `.mcp.json` | `hpipe` and `hpipe-dev` servers, `uv run --project ${HPIPE_HOME} ...`. Other servers are kept. |
| `.claude/agents/` | The six canonical roles (same code as `hpipe agent init --harness claude`). |
| `.hermes/pipeline/` | The vendored gate ladder (same code as `hpipe init`). |
| `.hermes/pipeline.yaml.proposed` | A proposed manifest. Review it and commit it as `.hermes/pipeline.yaml`; the installer never writes that file. |
| `.github/workflows/pipeline.yml` | Generated (as `hpipe ci-template`) once `.hermes/pipeline.yaml` exists; re-run the installer after committing it. |
| `CLAUDE.md` | A rules block between `<!-- hpipe:claude-rules begin ... -->` and `<!-- hpipe:claude-rules end -->`. Text outside the markers is never touched. |

## HPIPE_HOME

The committed files hold no machine-specific path (a path would trip the
target's own `secrets` gate and break on every other clone). They name the
hermes-pipeline checkout through the environment variable `HPIPE_HOME`, which
every user of the target sets once, for example in the shell profile:

```bash
export HPIPE_HOME=/path/to/hermes-pipeline
```

`hpipe install claude` prints that line with this checkout's path. Claude Code
expands `${VAR}` and `${VAR:-default}` in `.mcp.json`
(<https://code.claude.com/docs/en/mcp>, "Environment variable expansion in
.mcp.json"). The hook command first checks that `$HPIPE_HOME` is non-empty and
holds `src/hermes_pipeline/guard_hook.py`, and otherwise exits 2 (blocks)
before `uv` runs, so an unset or empty variable can never make `uv` use the
target's own project. `doctor` reports `HPIPE_HOME` unset or wrong, and any
installed file that still holds an absolute pipeline path (the old form);
`--force` migrates it.

## The guard

The hook runs the same adapter and rules as this repo's own
`.claude/hooks/pipeline_guard.py`; nothing is copied into the target, so it
cannot drift. Push gates run the target's own `.hermes/pipeline/run_gate.py`.
`PIPELINE_GUARD_DISABLE=1` bypasses it as before. The hook needs `uv` on `PATH`.
Claude Code blocks a call only on exit 2, so the command ends in a small sh
tail that maps every status other than 0 (allow) and 2 (block) to exit 2 and
prints `pipeline-guard: guard could not start (exit N); blocking`. A missing
`uv`, a missing checkout or a crash in the guard therefore blocks the call
instead of letting it through. `doctor` flags a hook installed without that
tail ("fails open"); re-run the installer with `--force`. It loads the guard from the checkout `HPIPE_HOME` points at; if that is wrong
the hook fails closed (exit 2) and `doctor` reports it.

## How command gates get their environment

`hpipe init` proposes JS/TS gates from the target's `package.json` scripts
(`typecheck`, `lint`, `test`, `build`), run through the declared package
manager (`packageManager` field, else the lockfile). `hpipe ci-template` renders
a JS command gate (a `pnpm`/`npm`/`yarn`/`npx`/`tsc`/... command in a repo with
a `package.json`) as: checkout, package-manager setup (`pnpm/action-setup`, or
`corepack enable` for yarn), `actions/setup-node` (`node-version-file: .nvmrc`,
else `engines.node`, with the package-manager cache), a frozen-lockfile install
(`pnpm install --frozen-lockfile`, `npm ci`, `yarn install --immutable`), then
the command. A gate can override detection with `setup: node` or `setup: none`
(checkout only) in `.hermes/pipeline.yaml`; any other value is rejected.
Python gates and the diff gates are unchanged.

## Overwrite rules

Differing existing content (a changed guard entry, an `hpipe`/`hpipe-dev` server,
a gate file, an agent role, the generated workflow, the rules block) stops the
install with exit 1 and a list of conflicts; nothing is written. `--force`
replaces exactly those entries. Unreadable or invalid files exit 2.
