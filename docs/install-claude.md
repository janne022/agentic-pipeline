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
| `.claude/settings.json` | A `PreToolUse` hook (`Bash\|PowerShell\|Write\|Edit\|MultiEdit\|NotebookEdit`) running `uv run --project <checkout> python -P -m hermes_pipeline.guard_hook`. Other keys and hooks are kept. |
| `.mcp.json` | `hpipe` and `hpipe-dev` servers, `uv run --project <checkout> ...`. Other servers are kept. |
| `.claude/agents/` | The six canonical roles (same code as `hpipe agent init --harness claude`). |
| `.hermes/pipeline/` | The vendored gate ladder (same code as `hpipe init`). |
| `.hermes/pipeline.yaml.proposed` | A proposed manifest. Review it and commit it as `.hermes/pipeline.yaml`; the installer never writes that file. |
| `.github/workflows/pipeline.yml` | Generated (as `hpipe ci-template`) once `.hermes/pipeline.yaml` exists; re-run the installer after committing it. |
| `CLAUDE.md` | A rules block between `<!-- hpipe:claude-rules begin ... -->` and `<!-- hpipe:claude-rules end -->`. Text outside the markers is never touched. |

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
tail ("fails open"); re-run the installer with `--force`. It loads the guard from the hermes-pipeline source checkout (or editable
install) the command was installed from; if that checkout moves, the hook
fails closed (exit 2) and `doctor` reports it. Re-run the installer from the
new location with `--force`.

## The guard protects its own configuration

Rule G-E refuses `Write`, `Edit`, `MultiEdit` and `NotebookEdit` calls, and shell
commands that write, move or delete a protected path and that it can recognise
in the command text: redirects (`>`, `>>`, also glued as `x>f`), `tee`, `cp`, `mv`,
`rm`, `install`, `ln`, `sed -i`, `perl -i`, `awk -i inplace`, `dd of=`, `curl -o`,
`wget -O`, `rsync` (destination), `ex`/`vim` with commands, `find -delete` or
`-exec rm|mv...` on a protected start path, `git rm|mv|restore|checkout|stash|reset|clean`
naming a protected path, PowerShell `Set-Content`/`Remove-Item` and kin, behind
wrappers such as `sudo`, `env X=1`, `xargs` or `nice`, and `python -c`/`node -e`/
`sh -c`/`bash -c` one-liners or heredoc scripts that name the path. The target
must be, inside the session's workspace:

- `.claude/settings.json` and `.claude/settings.local.json`;
- `.mcp.json`;
- anything under `.claude/hooks/`;
- anything under `.claude/agents/` (the installed role definitions: editing
  qa-judge's instructions weakens review as surely as removing the hook).

Paths are compared after normalisation (`./`, `..`, absolute, `\`, case,
MSYS `/c/...`, `file:` URLs, symlinks for tool writes). Reading stays allowed,
and so do other `.claude/` files such as `skills/` and `commands/`. These files
are changed by the owner, or by `hpipe install claude` / `hpipe agent init` run
outside the agent session; `PIPELINE_GUARD_DISABLE=1` is the owner's deliberate
bypass. This applies to this repository's own agents too.

Not protected (accepted gaps): user- and enterprise-level Claude Code settings
(outside the repo); a script written first and run later; paths assembled at run
time (variables, `os.path.join`); `cd .claude && echo > settings.json`; a symlink
created and written through in one shell command; bulk git operations that never name the path
(`git checkout .`, `git restore .`, `git apply`, `git am`, `git reset --hard`, a
merge or pull that changes the files); `find . -name settings.json -delete`
(the name is not a start path); `rsync --remove-source-files` sources; Windows 8.3 names and alternate data streams. A read-only
interpreter one-liner that names a protected path is refused too, because it
cannot be proven read-only.

`doctor` also warns when `.claude/settings.json` or `.claude/settings.local.json`
sets `env.HPIPE_HOME` (it can point the guard at another checkout) or when the
hook command differs from the installed form.

## Overwrite rules

Differing existing content (a changed guard entry, an `hpipe`/`hpipe-dev` server,
a gate file, an agent role, the generated workflow, the rules block) stops the
install with exit 1 and a list of conflicts; nothing is written. `--force`
replaces exactly those entries. Unreadable or invalid files exit 2.
