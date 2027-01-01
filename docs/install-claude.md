---
doc_id: install-claude
kind: feature
title: "Install the Claude Code mode on another repo"
status: current
covers:
  - src/agentic_pipeline/install_claude.py
  - src/agentic_pipeline/guard_hook.py
  - src/agentic_pipeline/guard_adapter.py
  - src/agentic_pipeline/guard_plugin.py
  - src/agentic_pipeline/folder_links.py
file_hashes:
  - 11f734076066 src/agentic_pipeline/folder_links.py
  - 0598f86b472d src/agentic_pipeline/guard_adapter.py
  - 150451ff172c src/agentic_pipeline/guard_hook.py
  - 3abefba031a8 src/agentic_pipeline/guard_plugin.py
  - df19c7fe06bb src/agentic_pipeline/install_claude.py
fingerprint: sha256:440371fe53f3b89184badfe12d0365082b4c64cb03850095acb9c00465160482
---

# Install the Claude Code mode on another repo

```bash
cd <agentic-pipeline checkout>
uv run apipe install claude --repo /path/to/target --dry-run   # print the plan
uv run apipe install claude --repo /path/to/target
uv run apipe install doctor --harness claude --repo /path/to/target
```

## What it writes in the target

| File | Content |
| --- | --- |
| `.claude/settings.json` | A `PreToolUse` hook (`Bash\|PowerShell\|Write\|Edit\|MultiEdit\|NotebookEdit\|Agent\|Task`) running the `$APIPE_HOME` virtualenv's `python -P -m agentic_pipeline.guard_hook` (no `uv run`). Sets `"agent": "planner"`: the main session runs as the planner role; a differing value is a conflict until `--force`, and a personal override goes in `.claude/settings.local.json`. Adds `mcp__apipe` (the read-only server: graph and decision queries) to `permissions.allow`. Other keys and hooks are kept. |
| `.mcp.json` | `apipe` and `apipe-dev` servers, `uv run --project ${APIPE_HOME} ...`. Other servers are kept. `apipe-dev` is dev-only: it runs `git`, `gh`, `uv` and `wsl` jobs and returns bounded summaries, and writes neither tracked files nor GitHub. How to use it is in the role files under `src/agentic_pipeline/agent_roles_data/`. |
| `.claude/agents/` | The six canonical roles: `planner`, `researcher`, `spec-verifier`, `backend-worker`, `frontend-worker`, `qa-judge` (same code as `apipe agent init --harness claude`). `qa-judge` is told to stay read-only, but it has Bash; no sandbox enforces it. The `planner` is the main-session orchestrator: its file also carries Bash, Edit/Write, the apipe-dev tools and an `Agent(...)` allow-list; as a subagent it stays read-only. |
| `.claude/skills/` | The first-party skills (`FIRST_PARTY_SKILLS` in `install_claude`): the `testing-*` set, `pipeline-init` and the general ones (`frontend-ux`, `repo-graph`, `doc-index` and others). Kanban-only skills are not copied; vendored design skills come with `--design`, and the installer and doctor name the missing ones. See "Your own skills" below. |
| `.apipe/pipeline/` | The vendored gate ladder (same code as `apipe init`). |
| `.apipe/pipeline.yaml.proposed` | A proposed manifest. Written while there is no `.apipe/pipeline.yaml`. Review it and commit it under that name; the installer only edits that file to add `vendored:` entries with `--design`. |
| `.github/workflows/pipeline.yml` | Generated (as `apipe ci-template`) once `.apipe/pipeline.yaml` exists; re-run the installer after committing it. |
| `AGENTS.md` | A rules block between `<!-- apipe:claude-rules begin ... -->` and `<!-- apipe:claude-rules end -->`. Text outside the markers is never touched: its bytes and line endings stay, and the block is written with the line ending of its begin marker (a new block: of the file). The block has a "Rules" part (what the guard hook and the gates enforce) and a "Guidance" part, whose gate command follows `gate_source` ("Pinned gates"). A block of another version is a conflict until `--force` (see "Overwrite rules"). |
| `CLAUDE.md`, `.claude/CLAUDE.md` | Never written. An existing one is migrated into `AGENTS.md` and removed (see "Migrating `CLAUDE.md`" below). `CLAUDE.local.md` is never touched. |
| `.gitignore`, `.github/pull_request_template.md` | The local artifact entries are appended to `.gitignore`; the PR template is written only when there is none. |
| `.apipe/station.json` | Which station the target was installed from (see "Updating"). |

It also builds the code graph snapshot of the target unless `--no-graph` is given.

## When Claude Code reads `AGENTS.md`

Claude Code reads `AGENTS.md` itself when no `CLAUDE.md`, `.claude/CLAUDE.md` or
`CLAUDE.local.md` is in the working directory or above it
([memory documentation](https://code.claude.com/docs/en/memory.md)). The
installer and `doctor` look only at the files in the target. **One in a directory
above the target also hides `AGENTS.md` and is not detected.**

An installed target therefore needs Claude Code 2.1.277 or later, and 2.1.281 or
later for some sessions, such as those on Amazon Bedrock or with telemetry
disabled. There is no `CLAUDE.md` fallback for older versions. `AGENTS.md` is
also not read while the built-in plugin that reads it is disabled (`/plugin`),
and in some cases in the first session after an upgrade from 2.1.276 or earlier.

In the target, an import counts when an `@path` outside code resolves to the root
`AGENTS.md` from the file that holds it: `@../AGENTS.md` in `.claude/CLAUDE.md`,
`@AGENTS.md` in `CLAUDE.local.md`. Imports through further files are not
followed, so such a file is reported.

## Migrating `CLAUDE.md`

| File in the target | `apipe install claude` |
| --- | --- |
| Root `CLAUDE.md` holding only `@AGENTS.md`, the old rules block, or both | Removed, and the run says so. No `--force` needed. |
| Root `CLAUDE.md` with other content | Conflict until `--force`, which moves the content into `AGENTS.md` (before the managed block) and removes the file. |
| `.claude/CLAUDE.md` that does not import the root `AGENTS.md` | The same: conflict until `--force`. |
| The same with relative `@path` imports | Conflict also with `--force`, which names them: in `AGENTS.md` they would resolve to other files. Add `@../AGENTS.md` to the file, or move the text yourself. |
| `.claude/CLAUDE.md` that imports the root `AGENTS.md` | Left alone. |
| `CLAUDE.local.md` that does not import the root `AGENTS.md` | Private: never read into `AGENTS.md`, edited or removed, also with `--force`. The install finishes and warns; add `@AGENTS.md` to the file. |

`AGENTS.md` is written before anything is removed, and a file that changed after
the installer read it (or an `AGENTS.md` that did) is kept, with exit 1. Text
that `AGENTS.md` already holds as a paragraph of its own is not moved again, so
running the install again after a failure is safe. `--dry-run` lists what would
be removed.

A line `@AGENTS.md` inside a code fence is text, not the import, and moves with the
rest. A plain `@mention` that is no import can be put in backticks.

Links and second names. One linked `CLAUDE.md` is migrated: a root one that is a
symlink leading to the root `AGENTS.md`, a regular file; it is unlinked. A
`.claude/CLAUDE.md` that leads to the root `AGENTS.md` is left alone. Otherwise,
when there is something to migrate, the install stops with exit 2, also with
`--force`, and writes and removes nothing, if:

- `CLAUDE.md` or `.claude/CLAUDE.md` is a symlink, or `.claude/CLAUDE.md` is
  reached through a linked `.claude` folder;
- one of the two is the same file (a hard link) as the other, as
  `CLAUDE.local.md` or as `AGENTS.md`;
- `CLAUDE.local.md` or `.claude/CLAUDE.md` is a link that leads through a file
  the install would remove.

The message names the link, where it leads and what to do by hand. A hard link to
any other name is an ordinary file. The install also stops when `AGENTS.md` is a
link to a file named `CLAUDE.md` or `CLAUDE.local.md`, or resolves outside the
repository while there is something to migrate.

`apipe install doctor` reports any root `CLAUDE.md`, and a `.claude/CLAUDE.md` or
`CLAUDE.local.md` that does not import the root `AGENTS.md`; where `--force`
would not migrate, it says what to do by hand. `apipe docs agents` creates no
`CLAUDE.md`. Without a root one, `--write` and `--check` report a
`.claude/CLAUDE.md` that does not import `AGENTS.md` as a problem (`--write` then
writes nothing). For `CLAUDE.local.md`, one developer's private file, they only
print a warning or note. Neither file is edited.

## APIPE_HOME

The committed files hold no machine-specific path (a path would trip the
target's own `secrets` gate and break on every other clone). They name the
agentic-pipeline checkout through the environment variable `APIPE_HOME`, which
every user of the target sets once, for example in the shell profile:

```bash
export APIPE_HOME=/path/to/agentic-pipeline
```

`apipe install claude` prints that line with this checkout's path. Claude Code
expands `${VAR}` and `${VAR:-default}` in `.mcp.json`
(<https://code.claude.com/docs/en/mcp>, "Environment variable expansion in
.mcp.json"). The hook command first checks that `$APIPE_HOME` is non-empty and
holds `src/agentic_pipeline/guard_hook.py`, and otherwise exits 2 (blocks)
before any interpreter runs, so an unset or empty variable can never make the
hook use the target's own project. The refusal says whether the variable is unset
or does not name a checkout (without printing its value) and gives the setup
steps, for the person to run in a terminal outside Claude Code: `git clone
https://github.com/janne022/agentic-pipeline.git <folder>`, `uv sync` there, set
`APIPE_HOME` to that folder in the shell profile, restart Claude Code. `doctor` reports `APIPE_HOME` unset or wrong, and any
installed file that still holds an absolute pipeline path (the old form);
`--force` migrates it.

## The guard

The hook runs the adapter and rules in `agentic_pipeline.guard_adapter`; this
repo runs the same installed guard (checkout mode, `APIPE_HOME` = the main
checkout; the former `.claude/hooks/pipeline_guard.py` was retired in #484).
Nothing is copied into the target, so it cannot drift. The guard code is
whatever the main checkout's `.venv` runs, so a guard change made in a worktree
is enforced only after merge, pull and `uv sync` in the main checkout. An unset
`APIPE_HOME` blocks every call, and sessions must be restarted after pulling a
settings change. Push gates run the target's own `.apipe/pipeline/run_gate.py`, or the pinned
wheel in a release target ("Pinned gates").
`PIPELINE_GUARD_DISABLE=1` bypasses it as before.

On `git push` the hook also runs the `secrets`, `g0-laziness` and `db-guard`
diff gates against `origin/<base>...HEAD`. The base is the PR base, else the
manifest's `repo.default_branch`, else `origin/HEAD`, else `main`. Set
`APIPE_PUSH_BASE` to override it. The hook itself needs no `uv`, but these gates
run through `uv run` (`uvx` in release mode): with `uv` missing from `PATH` the
push is blocked (the guard raises and exits 2, or reports a fail-closed finding
in release mode).

A push whose remote or any refspec is not literal text is refused (#591): a
backquote, `$( )`, `<( )`, `$VAR`/`${VAR}` (bash) or `$var`/`$env:X`
(PowerShell) can expand to `main`, `HEAD:main` or `--all` without the guard
seeing the name. Write them literally (`git push origin
HEAD:refs/heads/<branch>`). The same holds for what the shell expands before
git runs (#691): brace lists and sequences (`{main,x}`, `{a..b}`), PowerShell
`@(...)`, globs (`*`, `?`, `[`) and a leading `~`; no valid ref name contains
them. `HEAD~1` and `HEAD@{upstream}` stay literal. Message text that only
mentions such a push is treated as today. Accepted gaps: aliases and git config (`push.default`,
`remote.*.push`) set earlier in the session, and a script file that runs a push.

The gates run in the repository that is pushed, which the hook reads from the
command (`push_directory`): `cd` and `git -C` are followed in order, so the last
directory counts (`cd a && cd b && git push`, `git -C a -C b push`, `cd a && git
-C b push`). `$HOME`, `~`, `$PWD` and a variable the same command assigned a
literal (`W=/path; git -C "$W" push`, `$W = "C:/path"` in PowerShell) are
resolved; single-quoted text is a literal name. A literal target that is no
directory is skipped as a `cd` that fails would be (the directory stays the
session cwd), unless an earlier command in the same text may have made it
(see below). Anything else is refused under
G-A instead of falling back to the cwd, because the gates would then check
another repository: a variable or command substitution the guard cannot read
(`$D`, `$(...)`, a backtick, `%VAR%`, `$env:X` that the command did not assign),
`cd -` with no known previous directory, `popd`, `eval` with a cd, `CDPATH`, a
glob in a target, `env -C`, a `declare -n` variable, and pushes from two
different directories in one command. The directory becomes unknown only
through a `cd` in a place where it may or may not have run, or whose effect
cannot be read: in an if/for/while/case or function body, after `||`, behind a
command that can fail (`test -d x && cd x; git push`), or behind `!`. Three
more cases are refused because the `cd` may have run before the command failed
or went to a place the guard did not see: a `cd` in the condition of an `if`
when the push is in its `else`/`elif` branch (`if cd a && false; then ..; else
git push; fi`), a relative `cd` after a `cd` to a directory that does not exist
or that an earlier command may have made (`cd new && cd x; git push`), and a
`cd` after a `cd` that failed in an `&&` chain (`cd - && cd a; git push`). A
pipe, a
redirection or a compound command without such a `cd` changes nothing, and a
push inherits the directory of the place it stands in (`( )`, `{ }`, a pipe
element, `if`, `for`, `xargs`). A `cd` in `( )`, a pipe element or a background
command ends with it; a `cd` in `{ }` counts as at the top level; a branch
construct whose branches all end in the same directory leaves it known; a push
right after the `cd` in the same branch knows its directory. A push in a loop
whose body ends in another directory than the push ran in is refused. An escaped
`\$d` is a literal name. The refusal names the construct that made the directory
unknown and says to write the path literally (`cd /path && git push ...`).

A push inside `$( )` or backquotes is located in a subshell that starts where
the command stands, so `cd a && x=$(git push ...)` checks `a`, and a `cd` inside
the substitution stays there. A function whose body holds a push is refused when
it is called in another directory than the one it was defined in
(`f() { git push ...; }; cd a; f`); a `function name { ... }` is read like
`name() { ... }`. `read`, `mapfile`, `readarray`, `getopts`, `printf -v`, `let`
and `local` make the variables they set unknown, so a later `cd "$D"` or
`git -C "$D"` is refused; `local` outside a function sets nothing.

A `cd` or `git -C` to a directory that does not exist is refused when an earlier
command of the same text may have made one. Every command may, except `cd` and
its relatives, `echo`, `printf`, `test`, `[`, `export`, `read`, `pytest`, `ruff` and the like
(`_NO_DIRECTORIES` in `guard_adapter.py`; `make`, `uv`, `npm` and scripts stay
off it, they can make directories), the read-only `git` commands (`add`,
`commit`, `status`, `diff`, `log`, `fetch`, `push`, `config`, `remote`, `tag`,
`worktree list`, ...) and `gh pr/issue/api`. So `mkdir -p n && cd n`, `mkdir -p
{a,b}; cd a`, `git worktree add ../n && cd ../n`, `git clone u n && cd n`, `cp
-r a n && cd n`, `tar xf f.tar && cd n` and `make dirs; git -C n push` are all
refused, however the path is spelled (`~/n`, `$HOME/n`, absolute, relative). The
guard cannot know what such a command made, so the refusal says to run it first
and to push in a separate command. A `cd` into a directory that exists is never
refused for this reason, and a text without such a command before the `cd`
follows a missing directory as a `cd` that fails (the directory stays).
A path the file system rejects (a component over 255 characters, a NUL) is a
normal refusal that names the path.

Which commands are on that list was decided in #584, one row of the test for each
(`tests/test_guard_push_directory.py`; removing an entry fails it). `sed -i`,
`tee` and `touch` make files, not directories, and `rm`, `diff`, `stat`, `which`,
`type`, `jq` and `sleep` make none. `pytest`, `ruff` and `mypy` make cache
directories (`.pytest_cache`, `.ruff_cache`, `.mypy_cache`, `__pycache__`, black's
`~/.cache`): a `cd` or `git -C` to a missing directory that is, or lies below, one
of these is refused after such a checker, because the checker makes it; any other
missing directory stays a failed `cd`. `npm test`, `npm run <x>` and `make test`
run a script of the project, which can make any directory; `uv run pytest` and
`uv run ruff` make `.venv` and run a command the guard does not read. None of
these five is on the list: a `cd` to a missing directory after one of them is
refused.

A checker can also be told a directory outside its command line (#592). A
checker with an `@`-argument (pytest's args file), or run with `PYTEST_ADDOPTS`,
`RUFF_CACHE_DIR`, `MYPY_CACHE_DIR` and the like (`_OPTION_VARIABLES`) assigned in
front of it, exported or set earlier in the same text, counts as a command that
may make directories. So does any checker when one of these variables is set in
the hook's own environment (`os.environ`), which the command text does not show.
The guard does not read the checkers' config files (pytest `addopts` and
`cache_dir` in `pytest.ini`, `pyproject.toml`, `tox.ini`, `setup.cfg`; ruff
`cache-dir`; mypy `cache_dir`): it would add file reads and a parser per tool to
every push check, and a config can include others. This is a known limit: a `cd`
to a missing directory that a config makes, after a plain `pytest`, is located as
a failed `cd`.

The lexer reads these shapes of `$( )` wrongly. When the text also holds a
`cd` and a push they are refused (the message names the shape and says to push
in a command of its own, without a substitution around it): a heredoc whose
delimiter is not quoted and whose body has a `$( )` or backquote and one of the
words `push`, `mkdir`, `cd` (a `push` there is refused even without a `cd`); a heredoc without a terminator line; a
substitution or a process substitution `<( )` / `>( )` as the target of a
redirection (`> "$(...)"`, `<<< "$(...)"`); a `case` inside `$( )`; a quote
inside a `$( )` that is itself inside double quotes (`"a $(echo "$(...)")"`,
`"$(echo '"'; ...)"`) when that substitution holds a `cd`, `pushd`, `popd`, `push`,
`mkdir` or such as a command word (or a parenthesis in quotes that makes its end
unclear: then the rest of the text counts), so `X="$(cat "$F")"; cd d && git push ...`
and `gh pr create --body "$(cat "$F")"` are located; a quoted or escaped `(` or `)` inside `$( )`; a backquote
written both with and without a backslash in one text (`` `echo \`...\`` ``); a
backquote substitution outside double quotes in a text that also has a backquote
inside single quotes, or a backquote in double quotes in a text whose single-quoted
backquote pair holds a `cd`, `push`, `mkdir` or such (the lexer then reads no backquote
outside quotes as a substitution, and one in single quotes as a phantom one); and a
backquote at the end of a line. A commit message with a backquote in double quotes and
another with one in single quotes (`-m "fix: `x`" -m 'a `y`'`) is located, and so is
`$((1<<n))` (arithmetic: its `<<` opens no heredoc, #584). These stay data and are not refused: the body of
a heredoc with a quoted delimiter (also in `"$(cat <<'EOF' ... EOF)"`, the form of
a commit message), a text with only escaped backquotes, and anything in single
quotes.

Accepted gaps: a push the lexer does not see as a command (`eval "..."`, a
heredoc piped to a shell) is located by the older text patterns, literal targets
only; `GIT_DIR`, `--git-dir`, `CDPATH` or `HOME` exported outside the command,
`source`/`.` scripts, aliases, and `{a,b}` brace expansion are not followed; a
command that does not tokenize (an unclosed quote) is located by the text
patterns as well. Arithmetic assignments (`(( D=1 ))`) are not followed.
Also not followed, and found by comparing 10,000 broad commands with real bash
(the same answers on `main`): a command word held in a variable (`f=cd; $f
/path`), `time { cd /path; git push ...; }`, `~user`, `~-`, a quoted `"~"`, an
operator in quotes that the lexer reads as an operator (`echo "&&" cd a && git
push`), and a script given to a shell (`bash <<EOF ... EOF`, `echo "..." | sh`,
`eval`), whose directory is that of the text around it.
A user whose home directory is itself the
repository (a dotfiles repository at `~`) loses the widening to home: the
workspace stays the directory the session is in.

`CLAUDE_PROJECT_DIR` widens the workspace boundary of rule G-B3 (a worktree may
reach its sibling worktrees and the main checkout) only to the nearest ancestor
that holds `.git`. With no such ancestor, or when it is a filesystem root, the
home directory or a directory above it, the workspace is left as it is.

The hook command does not go through `uv run`: it runs the checkout's virtualenv
interpreter directly, `"$APIPE_HOME/.venv/Scripts/python.exe"` if that exists,
else `"$APIPE_HOME/.venv/bin/python"`, with `-P -m agentic_pipeline.guard_hook`.
That saves the `uv` start-up on every tool call. The checkout therefore needs a
virtualenv: `apipe install claude` runs `uv sync` in it when `.venv` is missing,
and without one the hook prints `pipeline-guard: no virtualenv in $APIPE_HOME
(run uv sync there, in a terminal outside Claude Code); blocking` and exits 2. `doctor` reports a missing venv.
The work tree is found by walking up to `.git` (no `git` subprocess; the
`GIT_DIR`/`GIT_WORK_TREE` overrides and bare repositories are not honoured), and
`yaml` is imported only for a target that has a `.apipe/pipeline.yaml`.

Claude Code blocks a call only on exit 2, so the command ends in a small sh
tail that maps every status other than 0 (allow) and 2 (block) to exit 2 and
prints `pipeline-guard: guard could not start (exit N); blocking`. A missing
virtualenv, a missing checkout or a crash in the guard therefore blocks the call
instead of letting it through. `doctor` flags a hook installed without that
tail ("fails open"); re-run the installer with `--force`. It loads the guard from the checkout `APIPE_HOME` points at; if that is wrong
the hook fails closed (exit 2) and `doctor` reports it.

`--force` also replaces a legacy guard entry (the old `pipeline_guard.py` dev hook or a
pre-rename `guard_hook` form) and removes duplicates, so one guard entry remains and other
`PreToolUse` hooks are kept; without `--force` such an entry is a conflict and nothing is
written. `doctor` flags more than one guard entry and a guard entry naming a missing script.

### Main-thread fence

The main session orchestrates; workers implement. Before the other rules, the
hook refuses (exit 2) a main-session `Write`/`Edit`/`MultiEdit`/`NotebookEdit`
whose path is inside the project's git work tree (including `.worktrees/**`),
a main-session `Workflow` call (below), and a main-session `Agent`/`Task` spawn of anything but the pipeline roles,
`Explore`, `Plan`, `claude-code-guide`, `web-fetch`, `impeccable-*` and the roles
the repository adds (below) (a bare
`general-purpose` spawn is refused). The main session is a call without
`agent_id`; a session started with `--agent` or the `agent` setting carries that
agent's name as `agent_type` and is still the main session. A session started
as a worker role (`--agent backend-worker` or `frontend-worker`, as the belt
starts its write worker) is a worker and may edit; the planner (the `agent`
setting) is still fenced, and the spawn rule is unchanged. Accepted gap: an
owner who starts `claude --agent backend-worker` by hand can edit, by choice.
Subagent calls are never affected. Writes outside the repository (a scratchpad) are allowed.

To let the main session spawn a role of your own, list it under `roles:` in
`.apipe/pipeline.yaml` at the work tree root ([extending.md](extending.md)). For a spawn, the
guard reads that file only when the name is outside the fixed list. The name must be
kebab-case and none of Claude Code's own agents (the table below), and its entry a mapping
without a `remove` key. The guard adds no role at all when the manifest is missing or is not
valid YAML, when `roles:` has another shape, when `roles:`, a role name or a key of a role
entry is written twice, when any entry under `roles:` is one that `apipe ext validate`
rejects (an empty mapping, for one), or when that check cannot run; the refusal names the
entry. An error that `ext validate` reports outside `roles` does not take the roles away.
Removing a role on the fixed
list does not take it off that list. `apipe agent init` and `apipe install claude` add the
roles to the planner's `Agent(...)` allow-list, so run one of them after adding a role (an
edited rendered file is a conflict until `--force`). Everything else is refused: a spawn
that names no role, Claude Code's other built-in agents, and agents you define only in
`.claude/agents/` or a plugin.

**The `Workflow` rule has no effect until the hook's matcher names `Workflow`.**
`apipe install claude` does not write that name yet, so in an installed repository a
`Workflow` call runs unjudged. Where the hook does receive a main-session `Workflow` call, it
refuses it: the tool runs a script that starts agents
([workflows](https://code.claude.com/docs/en/workflows)), by default the built-in
`workflow-subagent`, or a type the script names (its `agentType` option). The guard cannot
tell from a script, a saved workflow's name or a script path which agents will start, so it
refuses the call whatever it holds. A subagent's call is not judged, and the opt-out below
turns this rule off too. Other ways to start an agent than `Agent`, `Task` and `Workflow`
are not judged.

The rule needs the installed matcher (see
"What it writes in the target") to name `Agent` and `Task`. A repository installed before it
did keeps the old matcher: `apipe install doctor` reports it as outdated, and
`apipe install claude --force`, run outside the session, replaces the guard entry and keeps
your other hooks. The opt-out below turns off both the write and the spawn rule.

Accepted gap: Bash/PowerShell writes by the main thread (sed, heredocs,
scripts) are not fenced, because a pattern guard cannot reliably tell a file
write from a read. The fence makes the default path delegate and the role
split visible; it is not a sandbox.

The hook runs from `$APIPE_HOME`, so the fence applies immediately to every
installed target repository. To opt out, set in the target's
`.apipe/pipeline.yaml`:

```yaml
claude:
  main_thread_writes: allow
```

A missing key keeps the fence on; so does an unreadable manifest or any other
value. `PIPELINE_GUARD_DISABLE=1` disables it with the rest of the guard.

#### Claude Code's own agent names

Listing one of these under `roles:` gives no permission to spawn it
(`role_names.CLAUDE_AGENTS`). "Documentation" is
[code.claude.com/docs/en/sub-agents](https://code.claude.com/docs/en/sub-agents), read on
23 December 2026; "program" is the strings of an installed `claude` 2.1.346.

| Name | Source | Main session |
|---|---|---|
| `Explore`, `Plan`, `claude-code-guide`, `web-fetch` | documentation, program | allowed (fixed list) |
| `general-purpose`, `statusline-setup` | documentation, program | refused |
| `claude` | documentation | refused |
| `fork` | documentation, program | refused |
| `worker` | program only (the agent of coordinator mode) | refused |
| `workflow-subagent` | program only (the default agent of the `Workflow` tool) | refused |
| `output-style-setup` | neither today; refused before, so kept | refused |

## The prompt secret guard (opt-in, not installed yet)

`agentic_pipeline.prompt_guard` (also `apipe-prompt-guard`) is a
`UserPromptSubmit` hook that blocks a prompt containing a pasted credential
before it reaches the model. The block message does not echo the prompt
(`suppressOriginalPrompt`). It does not erase it from disk: a blocked prompt
can still appear in the session transcript and your prompt history, so rotate
any secret you did paste. It reuses the `secrets` gate's detectors
(private key blocks, AWS keys, quoted credential assignments, quoted
high-entropy strings, GitHub tokens) and adds `sk-`, Slack `xox` and JWT shapes.
The block reason names the detector and shows a redacted form (first 4
characters and the length), never the value, and tells you to use an
environment variable or a gitignored `.env`. Not detected: a bare unquoted
token with no known prefix.

- A prompt whose first line is exactly `#allow-secret` is passed through. This
  is deliberate, for false positives.
- It fails open: on an internal error (bad JSON, crash) it exits 0 and prints
  one warning line on stderr, so a broken guard cannot lock you out of the chat.

`apipe install claude` does not write it yet. To enable it, add this to
`.claude/settings.json` yourself (the guard protects that file from agents):

```json
{
  "hooks": {
    "UserPromptSubmit": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "uv run --project \"$APIPE_HOME\" python -P -m agentic_pipeline.prompt_guard"
          }
        ]
      }
    ]
  }
}
```

## Decision records in CI

When the repository has decision records (a `docs/decisions/*.md` with
frontmatter), `apipe ci-template` adds a "Check decision records" step to the
`decision-citation` job. It fails on a record that does not parse and on a
`.apipe/decisions.json` that does not match the records (fix the second with
`apipe decisions index --write`). A committed `.apipe/decisions.json` gets the
step too. A repository with neither gets no step.

The step is chosen when the workflow is generated. After adding the first record,
regenerate the workflow. Until then `apipe decisions check` fails and `apipe
install doctor` reports a finding, both naming `apipe ci-template --repo .`. A
workflow that `apipe ci-template` did not generate is not judged.

`apipe ci-template` also warns on stderr when a `.apipe/pipeline/` file the
workflow runs is missing; run `apipe init` to add it.

- Vendored gates run `.apipe/pipeline/decisionscheck.py`. A target adopted
  before that file existed re-runs `apipe init` to get it; until then the step
  fails. This form does not check `enforced_by`; `apipe decisions check` does.
- With pinned gates (below) the step runs `apipe decisions check` from the
  pinned wheel.

As with the vendored gates, the vendored check is code from the pull request's
own tree, so a pull request can edit it.

## How command gates get their environment

`apipe init` proposes JS/TS gates from the target's `package.json` scripts
(`typecheck`, `lint`, `test`, `build`), run through the declared package
manager (`packageManager` field, else the lockfile). `apipe ci-template` renders
a JS command gate (a `pnpm`/`npm`/`yarn`/`npx`/`tsc`/... command in a repo with
a `package.json`) as: checkout, package-manager setup (`pnpm/action-setup`, or
`corepack enable` for yarn), `actions/setup-node` (`node-version-file: .nvmrc`,
else `engines.node`, with the package-manager cache), a frozen-lockfile install
(`pnpm install --frozen-lockfile`, `npm ci`, `yarn install --immutable`), then
the command. A gate can override detection with `setup: node` or `setup: none`
(checkout only) in `.apipe/pipeline.yaml`; any other value is rejected.
Python gates and the diff gates are unchanged.

### Self-hosted runners

Several self-hosted runners under one OS user share `HOME`, so tools that
default to a path under `~` collide when jobs run concurrently
(`pnpm/action-setup` writes `~/setup-pnpm`). Prefer one OS user per runner, or
a per-runner `HOME` set in the runner's `.env` file. The generator keeps its
own installs under `runner.temp`: `pnpm/action-setup` gets
`dest: ${{ runner.temp }}/setup-pnpm`, and the yarn steps set
`COREPACK_HOME` to `${{ runner.temp }}/corepack`. Anything your own gate
commands write under `~` is not covered.

## Polling and search nudges (#424)

Rule G-P refuses a shell command whose executed command word is `sleep` or
`Start-Sleep` (also in a `while`/`until`/`for` body): "don't poll; you are
notified when a background command finishes." `sleep` inside a quoted argument,
a commit or PR message, a heredoc body or a comment is data and is allowed.
The command word is read through the wrappers `timeout`, `env`, `xargs`, `nohup`,
`time` and `command` (their own options and operands are skipped, nested up to
8 deep), so `timeout 5 sleep 1` is refused and `timeout 5 pytest -k sleep` is
not. `env -S`, `command -v` and a wrapper with no command left resolve to
nothing. Accepted gaps: `bash -c`, `$(...)` and scripts.

A shell command whose command word is `grep`, `rg`, `find`, `cat`, `head`,
`sed -n`, `Select-String` or `Get-Content` is allowed, with a hint to the model:
the hook prints `{"hookSpecificOutput": {"hookEventName": "PreToolUse",
"additionalContext": "..."}}` and exits 0. It sets no `permissionDecision`, so
the normal permission flow is unchanged, and a failure of the nudge never
blocks. `PIPELINE_GUARD_DISABLE=1` turns both off. It is a nudge, not a
boundary: `bash -c` or a script evades it.

## Issue relationships written as text (#892)

Rule G-I refuses `gh issue create` and `gh issue edit` (also with `--repo`/`-R`,
and behind the wrappers G-P reads) when the body states a relationship as text,
which GitHub does not show as one. The message names the line and the flags:
`--parent`, `--blocked-by`, `--blocking` for a new issue; `--parent`,
`--add-sub-issue`, `--add-blocked-by`, `--add-blocking` for an existing one.

Refused, in any case, at the start of a line (after list markers, quote marks,
heading marks or emphasis) or of a sentence: `part of`, `parent`, `blocked by`,
`depends on`, `blocks`, `blocking`, `needs` or `sub-issue of`, followed directly
(a colon may stand between) by an issue reference; a checklist item that is only
a reference, also one appended to a variable (`steps="$steps- [ ] #$n"`); and a
heading of one of those words over a list item that holds only references. A
reference is `#12`, `owner/repo#12`, a GitHub issue URL, or a number filled in
later: `#EPIC`, `#N`, `#<n>`, `#$n`, `#${n}`. Fenced code, inline code and text
in double quotes are ignored. "found in #12", "fixed by #34", "see #5", a list
item with text of its own, comments and pull requests are allowed.

The body is read from:

- `--body`/`-b`, also `--body "$(cat <<EOF ... EOF)"`, by its literal text;
- a `--body-file`/`-F` that is a regular UTF-8 file of at most 256 KiB (a
  relative path against the tool call's cwd and literal `cd`s in the command);
- every literal heredoc in the same command, wherever it is written to, as long
  as the command creates or edits an issue somewhere, also in a function, a loop
  or `$(...)`. Not read: a heredoc of `gh pr`, `gh issue comment`/`close` or
  `git commit`, on its stdin, in a `$(...)` argument or piped to it by `cat`.

It is a help, not a security boundary: it runs after every other rule and, in
the Claude Code hook, after the push gates of the same command, and an error of
its own allows the call. Its cost is bounded, because a hook that runs out of
time does not block. Beyond a limit the rest is allowed:

- a line over 2000 characters is judged only by its beginning, and is never
  taken for a heading or an item that is only a reference;
- 256 KiB of text per command is judged (heredocs, body arguments and files
  together);
- each body path is read once, at most 16 files per command;
- a command with more than 1000 `$(...)` and backticks, or more than 20 inside
  each other, is not judged at all, and after `cd`s that build a path over 4096
  characters relative body files are not read.

Accepted gaps:

- a body with shell expansion other than an issue number (`"$BODY"`, an unquoted
  heredoc with `$EXTRA` or a backtick outside `$(cat <<EOF)`), a pipe from
  anything but a heredoc or a `<` redirect into `--body-file -`, and
  `--editor`, `--web`, `--recover`, `--template` or the prompts;
- a `--body-file` that is missing, too large, or preceded in the same command
  by anything that could have written it (a redirect, or a command other than
  `cd`, `gh`, `echo`, `cat`, `grep` and a few more);
- text the command builds otherwise: quoted strings given to `echo`, `printf`,
  `sed` or a variable (except the checklist item above), a checklist item whose
  assignment has another variable or text before it;
- `bash -c`, scripts, aliases, `gh api` and other tools; a `case` pattern
  without `(` inside `$(...)`;
- a relationship in other words, a list under another heading, or a URL of a
  pull request;
- without a cwd (the Hermes plugin gets none), relative body files are not read.

False refusals are possible: a heredoc in such a command is judged also when it
goes elsewhere (notes, or a file that `gh pr create -F` reads later), and so is
a function that is never called. Run the two in separate commands.

## The guard protects its own configuration

Rule G-E refuses `Write`, `Edit`, `MultiEdit` and `NotebookEdit` calls, and shell
commands that write, move or delete a protected path and that it can recognise
in the command text: redirects (`>`, `>>`, also glued as `x>f`), `tee`, `cp`, `mv`,
`rm`, `install`, `ln`, `sed -i`, `perl -i`, `awk -i inplace`, `dd of=`, `sponge`, `tar -x`, `curl -o`,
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
are changed by the owner, or by `apipe install claude` / `apipe agent init` run
outside the agent session; `PIPELINE_GUARD_DISABLE=1` is the owner's deliberate
bypass. This applies to this repository's own agents too.

An unquoted heredoc whose body has `$(...)` or backticks and mentions a protected
path is refused, because the shell runs the substitution before the text is
written. Quote the delimiter (`<<'EOF'`) so the body stays literal, or write the
text to a file under `.apipe/scratch/` instead. Only balanced arithmetic such
as `$((1+1))` (no inner parentheses) is not treated as a substitution and is
allowed.

Not protected (accepted gaps): user- and enterprise-level Claude Code settings
(outside the repo); a script written first and run later; paths assembled at run
time (variables, `os.path.join`, `$(...)`); `cd .claude && echo > settings.json`;
a symlink created and written through in one shell command; bulk git operations
that never name the path (`git checkout .`, `git restore .`, `git apply`,
`git am`, `git reset --hard`, a merge or pull that changes the files);
`find . -name settings.json -delete` (the name is not a start path);
`rsync --remove-source-files` sources; Windows 8.3 names and alternate data
streams; an `env` block set anywhere the doctor does not read. A read-only
interpreter one-liner that names a protected path is refused too, because it
cannot be proven read-only.

`doctor` also warns when `.claude/settings.json` or `.claude/settings.local.json`
sets `env.APIPE_HOME` (it can point the guard at another checkout) or when the
hook command differs from the installed form. A checkout-mode hook command from
before the refusals gave setup steps is reported as an older version instead: a
plain `apipe install claude` updates it while the rest of the guard entry is as
installed; otherwise it takes `--force`, like any changed entry.

## Vendored code and the diff gates

Third-party code that is vendored byte-for-byte is excluded from the `secrets`,
`g0-laziness` and `db-guard` diff gates only by listing its directory under a
top-level `vendored:` list in `.apipe/pipeline.yaml` (repo-relative POSIX
directories; no globs, `..` or duplicates; matched by path component). Each
listed directory must carry a `VENDORED.md` with `source: <https URL>` and
`commit: <40-hex sha>` lines; a directory with changes and no valid
`VENDORED.md` fails the gate. `VENDORED.md` itself is always scanned, and each
gate prints a `note: <gate>: skipped <n> vendored file(s) under <dir>` line.
Never edit vendored files to add allow markers.

## `--design`: the design workflow (opt-in)

`apipe install claude --design` also installs what `docs/design-workflow.md`
needs in a target repo. The default install is unchanged without the flag.

- the `designer` role (rendered from the role manifest like the other roles) and
  the four `impeccable-*` agents, in `.claude/agents/`;
- the vendored design skills in `.claude/skills/<name>/`: `impeccable` and
  Emil Kowalski's skills (every skill folder of this checkout that carries a
  `VENDORED.md`), copied byte for byte with their `VENDORED.md`, launcher
  executable bit kept;
- the target's `.apipe/pipeline.yaml` `vendored:` list gains each copied
  directory (edited in place, the rest of the file untouched), so the
  `secrets`, `g0-laziness` and `db-guard` gates skip them as vendored. Without a
  committed manifest the install says so; commit the proposed manifest and
  re-run `--design`;
- the target's `.gitattributes` gains `<dir>/** -text` for each copied
  directory (after a comment line, at the end of the file because later lines
  win; existing lines and CRLF endings are kept), so a `* text=auto eol=lf`
  rule cannot rewrite line endings such as the CRLF `impeccable.cmd`. It is
  never a conflict; without `--design` the file is not touched, and doctor
  reports `.gitattributes: lacks <dir>/** -text`;
- the `penpot` entry in `.mcp.json`
  (`http://localhost:9001/mcp/stream?userToken=${PENPOT_MCP_KEY}`; the key is
  never written, only that reference) and the impeccable hooks
  (`SessionStart`, `PostToolUse` on `Edit|Write`, `Stop`) plus
  `env.IMPECCABLE_LIVE_COPY_AGENT`, appended after the guard hook, which stays
  first.

It is idempotent. `--dry-run` lists the design files and writes nothing.
Differing existing design files, hooks or the `penpot` entry are conflicts
(exit 1, nothing written) until `--force`. `apipe install doctor --harness
claude` reports a design install that has drifted (missing or differing file,
`penpot` entry, hook, or `vendored:` entry), and says nothing about design
when none of it is present.

Prerequisites to use it: export `PENPOT_MCP_KEY` in the environment of the
session, run a Penpot with the MCP plugin (`tools/penpot/up.sh` lives in the
agentic-pipeline checkout, not in the target), and keep a Penpot tab open
connected through File > MCP Server > Connect. The impeccable launcher
downloads its pinned engine on first use.

Run the install yourself, outside an agent session: it writes
`.claude/agents/**`, `.claude/settings.json` and `.mcp.json`, which the guard
(rule G-E, below) refuses an agent to write.

## Overwrite rules

Differing existing content (a changed guard entry, an `apipe`/`apipe-dev` server,
a gate file, an agent role, the generated workflow, the rules block) stops the
install with exit 1 and a list of conflicts; nothing is written. `--force`
replaces exactly those entries. Unreadable or invalid files exit 2.

The install also stops with exit 2 before its first write, also with `--force`
and `--dry-run`, when a target cannot be used. The message names the path.

- A directory it needs is not one, is a link that leads nowhere (dangling, a
  loop, or one Windows cannot follow) or cannot be listed and entered:
  `.claude`, its `agents` folder, `.apipe`, `.apipe/pipeline` (vendored gates
  only), `.github`, and `.github/workflows` (with a manifest only).
- A file it is about to write is read-only, or the folder it goes into (the
  nearest one that exists) is. This covers the design files. A file or folder
  that needs no change may be read-only. Skill files follow "Your own skills"
  instead: they are kept and named.

### Linked folders

`apipe install claude` and `apipe init` do not write through a linked `.apipe` or
`.github` folder into a place outside the repository you name. They stop with
exit 2 before the first write, also with `--force` and `--dry-run`, when such a
folder, or one they write in below it, is a symlink, a Windows junction or
another name surrogate that:

- leads outside the target, also a dangling one (the message names the link and
  where it leads);
- leads nowhere (dangling, a loop, or a kind Python cannot follow).

A folder on the way that cannot be looked at (no permission to enter the folder
above it, for example) may be such a link, so both commands refuse it too, with
`is not readable`.

Remove the link, or replace it with a folder inside the target, and run the
command again. The folders: `.apipe`, `.apipe/pipeline` (vendored gates only),
`.apipe/graph` (`install claude` without `--no-graph`), `.github` and
`.github/workflows` (`install claude` with a manifest). `apipe init` writes in
`.apipe`, `.apipe/pipeline` and `.github`, and looks at no others.

These are followed, as before:

- a linked folder whose destination is inside the target;
- a linked file, `AGENTS.md` for example, wherever it leads (except as said
  under "Migrating `CLAUDE.md`");
- a target that is itself reached through a link;
- a working link at `.claude` or below it, also one that leads outside the
  target. Settings and roles are written through it; the skill files follow
  "Your own skills". A `.claude` or agents-folder link that leads nowhere stops
  the install, as for any directory it needs.

The two differ because `.claude` holds settings that people share between
repositories, while `.apipe` and `.github` hold files of this repository only.

`apipe install doctor` only reads: it looks through such a link and writes
nothing. `apipe update --apply` runs `install claude --force`, so it ends with
the refusal and exit 2; the station is already updated by then.

The check is made once, before the first write. A link put in a folder's place
between the check and the write is not caught.

A write can still fail after that (a lock, an ACL Python cannot read, a full
disk). The install then exits 2 and names the path, what was already written and
what may be incomplete; run it again once the cause is fixed. Each file is
replaced through a temporary file beside it, so it holds its old or its new
bytes, never a part; its mode and a symlink to it stay (a hard link does not).

A marker of the rules block counts as a whole line that is not indented and not
inside a closed code fence, and when exactly one begin and end marker count, in
that order, any other copy of a marker is your quotation and is left alone.
Without that pair, a marker line indented by hand, or a fenced one followed by the
block's heading, is taken as a damaged block rather than as an example, because
the two cannot be told apart and stopping changes nothing while adding a block
could leave you with two: as for two blocks, or a begin or end marker without the
other, the install exits 1, also with `--force`, and `install doctor` names the
lines to fix by hand.

`.apipe/pipeline.yaml.proposed` follows the rule of "Running `apipe init`
again": an edited one is kept and named, `--force` replaces it.

### Your own skills

A skill file under `.claude/skills/` of a shipped name is written only when it is
missing, already holds the shipped text (line endings ignored), or still holds
what an earlier install wrote (a short hash per file in `.apipe/station.json`).
Anything else is yours, and so is its whole skill folder: nothing in it is
written, also with `--force`. The installer and `install doctor` name it in a
note, with the shipped files it lacks; neither fails because of it. To take the
shipped version, remove the named files and run
`apipe install claude --repo <target>` again.

The same holds for a folder with a path the installer will not write through: a
symlink or Windows junction anywhere from `.claude` down to the file (also a
dangling one), a file where a folder belongs or the reverse (a committed symlink
checked out with `core.symlinks=false` is such a file), a hard-linked or
read-only file that would need writing, or an unreadable one. The note names the
path to fix; the rest of the install is done. These rules cover the first-party
skills only, not the settings or the roles. A record without hashes (written by an
older station) keeps every differing file.

The `--design` files (the vendored skills included) follow the rule above this
section, and a link that works is followed. Only a path that cannot be used (a
dangling link, a loop, a link Windows cannot follow such as one WSL made, a file
where a folder belongs or the reverse, an unreadable file) is kept and named,
also with `--force`, and `install doctor` notes it. If that leaves
`.claude/skills/impeccable/scripts/impeccable` unusable, no impeccable hook is
added, the install says that the design workflow is incomplete and the doctor
reports a finding. First-party skills differ: they keep a working link too,
because every `install claude` writes them without being asked, while the design
files are written only with `--design`.

`apipe run` does not read these copies: it takes its `testing-*` skills from the
target's own `skills/`, then from the station, then from the package.

## The generated workflow in `install doctor`

With a `.apipe/pipeline.yaml`, `doctor` compares `.github/workflows/pipeline.yml`
(line endings ignored) with what `apipe ci-template` makes for that manifest, and
prints a `warning:` when it differs, is missing or cannot be compared. A warning
does not change the exit code: a change you made on purpose, a damaged file and
the output of an older station are the same differing bytes, so `doctor` cannot
tell them apart.

## Updating

The station is the checkout `APIPE_HOME` points to. `apipe install claude`
records where a target came from in `.apipe/station.json` (`version`, `commit`,
`channel`, `source`, `installed_at`, and `skills`, the hashes of "Your own skills";
`source` is `checkout` or `release`, and a release install has `commit: null`;
commit it with the install). `install doctor`
compares it with the station: `ok` when they match, a `finding` (exit 1) when
the station moved, `note: no station.json` for installs that predate the file.

```bash
apipe update --check                  # exit 0 up to date, 10 update available
apipe update                          # release channel: checkout --detach v<latest>, uv sync
apipe update --channel main           # git pull --ff-only on main, uv sync
apipe update --target ~/src/andaluz   # also prints the re-install command
```

`--station PATH` overrides `APIPE_HOME`; without either, the package's own
checkout is used if it is a git repo. `--check` fetches tags and reports the
current version and commit, the latest `v*` release (read with
`git ls-remote --tags origin`, semver order) and the commits behind
`origin/main`. An update is available on the release channel when the latest
tag is newer than the station version, on the main channel when the station is
behind `origin/main`. An update refuses a dirty tree, a detached HEAD that is
not a release tag, and (main channel) any branch but `main`; it never resets
or forces.

Re-installing writes guard-protected files, so run it yourself, outside the
Claude session: `apipe install claude --force --repo <repo>`. Without `--force`
a rules block or workflow that the new version renders differently is a conflict
and nothing is written.

`--force` does not tell an old version from a change you made on purpose: it also
replaces your own edits to the generated workflow, the role files and the gate
files (and the rest under "Overwrite rules"). To see them first, run the same
command with `--dry-run` without `--force`, which lists each conflict; or commit
before you run it and read `git diff` afterwards. It also moves the content of a
`CLAUDE.md` into `AGENTS.md` and removes the file ("Migrating `CLAUDE.md`").

`--apply` runs
it for you, but not when `CLAUDECODE=1` or `CLAUDE_CODE_ENTRYPOINT` is set
(exit 3, command printed instead).

## Install from a release

No checkout and no `APIPE_HOME` needed. Install the wheel of a release as a uv
tool, then install into the target repo, outside a Claude Code session:

```bash
uv tool install https://github.com/janne022/agentic-pipeline/releases/download/v<X.Y.Z>/agentic_pipeline-<X.Y.Z>-py3-none-any.whl
apipe install claude --repo <target>
apipe install doctor --harness claude --repo <target>
apipe update --check                  # exit 0 up to date, 10 update available
apipe update                          # download, verify, uv tool install --force
```

The design files (`--design`), the ASVS data and the contract table ship inside
the wheel (`agentic_pipeline/assets/`, read through `agentic_pipeline.assets`; a
checkout reads its own files).

In this mode the hook command and the `apipe`/`apipe-dev` MCP entries name the
`apipe-guard`, `apipe-mcp` and `apipe-dev-mcp` executables next to the
interpreter that ran the install, as absolute paths. There is no `PATH` lookup
and nothing comes from the target. A missing `apipe-guard` blocks the call
(exit 2); `install doctor` reports it. The paths are those of this machine: each
user runs the install themselves (the committed files differ per machine, so
use `apipe install claude --force` after a pull, or keep the files uncommitted).

The `apipe-dev` `wsl_pytest` tool runs in a WSL distro. By default that is
distro `hermes-runner`, user `dev`; set `APIPE_DEV_WSL_DISTRO` and
`APIPE_DEV_WSL_USER` in the MCP server's environment to use your own. A value
must match `[A-Za-z0-9._-]+` (not start with `-`); anything else makes
`wsl_pytest` fail with a clear error.

`apipe update` with no station checkout reads the latest `vX.Y.Z` release of
`janne022/agentic-pipeline` from the GitHub REST API (`GITHUB_TOKEN` is used if
set), downloads `SHA256SUMS` and the wheel, checks the wheel's sha256 against
`SHA256SUMS` and only then runs `uv tool install --force <wheel>`. A mismatch
installs nothing and exits 1. Both files come from the same release, so this
detects a corrupt or truncated download, not a tampered release. After an update
re-run `apipe install claude --force --repo <target>` outside the session
(`--apply` is refused here). The `main` channel needs a checkout.

## `apipe init --json`

`apipe init --json [--repo <target>]` prints one JSON object to stdout, writes
no file and exits 0, so a later skill can ask the owner only what is still
open. It refuses `--gate-source`, `--version`, `--sha256`, `--url` and `--force` (exit 2).
Plain `apipe init` is unchanged. Output is deterministic: sorted keys and
lists, repo-relative POSIX paths, no timestamps. The walk skips `.git`,
`.worktrees`, `node_modules`, virtualenvs, build output and the manifest's
`vendored:` directories, and does not follow symlinked directories. The text is
strict JSON: an undecodable byte in a file name is written `\xNN`;
a string that has one, or that already contains such text, has its backslashes
doubled, so it differs from a name that spells `\xNN`. `gates_refused` reasons
are the exception: they have the same text as the printed ones.

| Key | Content |
| --- | --- |
| `schema_version` | `1` |
| `facts.stacks` | `node`, `python`, `dotnet`, for each marker found |
| `facts.services` | `{dir, stack}` for each directory holding a `package.json`, `pyproject.toml` or `*.csproj` (`.` is the root) |
| `facts.package_managers` | `{ecosystem, manager, file}` from lockfiles and `pyproject.toml` (the `apipe conventions` scans) |
| `facts.packages` | `ui`, `styling`, `test`, `bdd`, `e2e`: `{name, file}` for the package and the file that declares it |
| `facts.frameworks` | `ui` and `server` framework packages, `{name, file}` |
| `facts.graph_languages` | graph-parsed languages found by file extension |
| `facts.unreadable` | `{path, reason}` for a broken `package.json`, `pyproject.toml`, `*.csproj` or manifest; the rest is still reported |
| `gates` | the output of `init.detect_markers` |
| `gates_refused` | `{gate: reason}` for a `dotnet` gate withheld because its project or solution path holds `$`, a backtick, `"`, `%`, `!`, a backslash, a control character or text that is not UTF-8; the path in the reason is escaped to ASCII. Added without a `schema_version` bump; `{}` when none |
| `settings` | every key of `Conventions.to_dict()` as `{value, source}`; `source` is `declared`, `detected` or `default` |
| `undecided` | the keys whose source is `default`, each with `default` and `allowed` |

A declared value (anything but `auto`) always wins. A value is `detected` only
from a file, and only when the evidence agrees: two UI libraries, or two
lockfile managers, leave the key undecided and `facts` lists both. For the
Python manager a lockfile (`uv.lock`, `poetry.lock`) beats weaker evidence:
`uv.lock` next to `requirements.txt` gives `uv`, and both files are still listed
in `facts.package_managers`; `uv.lock` next to `poetry.lock` leaves
`python_env` undecided. Evidence under `vendored:` directories, dependency
directories and symlinked directories is ignored, Aspire detection and the proposed `gates` (a `dotnet` gate from a
`*.csproj`) included.
Files read as UTF-8, with a leading BOM accepted; any other bytes are listed in
`facts.unreadable`. `repo_kind`
is derived only from a UI framework (`frontend`), a server framework
(`backend`) or both (`fullstack`).

### The `pipeline-init` skill

`skills/pipeline-init` turns that JSON into a PR for a target repo: it asks the
owner every open setting in one message, writes the answers under
`conventions:` in `.apipe/pipeline.yaml` and, when `service_agent_files` is
`on`, writes the per-service `AGENTS.md` files (`apipe docs agents --write` when
there are several services). Detection stays in `apipe init --json`. `apipe install claude`
installs this skill with the other first-party skills. Runner and package
install commands are kept in the skill's `references/` files only.

## Running `apipe init` again

A second run does not destroy what the repository changed. CRLF line ends alone
are not a change.

| File | Second run |
|---|---|
| `.apipe/pipeline/*.py` that `init` vendors, and `run_gate.py` | Always replaced: a stale gate copy is worse than a lost edit. Other files there are not touched. Not written in release mode. |
| `.github/pull_request_template.md` | Replaced when it equals a template that apipe wrote, now or earlier. Otherwise kept. |
| `.apipe/pipeline.yaml.proposed`, `.apipe/labels.yaml.proposed` | Replaced when untouched: the last line holds the hash of the rest. Otherwise kept. A proposal from before that line, and no longer equal to the new one, is kept. `labels.yaml.proposed` is not written once `.apipe/labels.yaml` exists. |
| `.gitignore` | Missing entries are appended; the existing bytes stay. |

A kept file is named in the output. To renew only that file, delete it and run
`apipe init` again; `apipe init --force` replaces every kept file. With
`--gate-source release`, a kept proposal is not rewritten: when it does not
already hold the given sha256, the output says that the sha256 was not recorded.

## Pinned gates

By default `apipe init` copies the gate code into the target's
`.apipe/pipeline/` and CI runs that copy. A target can instead pin a released
wheel in `.apipe/pipeline.yaml`:

```yaml
gate_source:
  mode: release
  version: "X.Y.Z"
  sha256: "<64 hex: sha256 of agentic_pipeline-X.Y.Z-py3-none-any.whl>"
  # url: https://...whl   # optional, https only; default is the GitHub release asset
```

`mode: vendored` (also the default when the key is absent) takes no other key.

To pin, take the digest from the release's `SHA256SUMS` and run
`apipe init --gate-source release --version X.Y.Z --sha256 <hex> --repo <target>`.
It proposes the key in `.apipe/pipeline.yaml.proposed` and skips vendoring.
Commit the manifest, then run `apipe ci-template --repo <target>`. Each diff-gate
job then downloads the wheel into the runner temp dir, checks its sha256 (a
mismatch fails the job before any gate runs) and runs
`uvx --from <local wheel> --python 3.12 apipe gate <name>`. `apipe gate` shares
its code with `.apipe/pipeline/run_gate.py` (`agentic_pipeline.gate_entry`), so
exit codes and reports match.

The "Gates." line of the `AGENTS.md` rules block follows the committed manifest:
a release target is told to run `apipe gate <gate>` locally, with an installed
`apipe` (`uv tool install <wheel>`), every other target the vendored
`run_gate.py`. A local `apipe` is the version installed on that machine, which
can differ from the pin. After a change of `mode`, `apipe install doctor` reports
the block as differing, and `apipe install claude --force` (outside the session)
rewrites it, as for any block of another version.

The proposed `sha256` line ends in
`# g0:allow:secrets public wheel checksum, see SHA256SUMS of agentic-pipeline vX.Y.Z`,
because the `secrets` gate flags a quoted 64-character value. The marker covers
that line only. The generated workflow holds the checksum unquoted, which the
gate does not flag.

To update the pin, change `version` and `sha256` together in the manifest (and
the version named in the marker; a hand-written `sha256` line needs the marker
too) and commit; the generated workflow reads both from the manifest, so re-run
`apipe ci-template --repo <target>` and commit its output too. Once CI runs the pinned wheel, delete `.apipe/pipeline/`; until then
`apipe install doctor` reports it as unused and does not compare its bytes.

Security: gate code then comes from the pinned release, not from the PR's tree,
so a PR cannot edit the gate that judges it. The fork guard on self-hosted
runners (#298) still applies. The push hook follows the same key: it verifies
the wheel, caches it by sha256 under the user cache dir (`APIPE_GATE_CACHE`
overrides the location) and runs it with `uvx`. If the manifest cannot be read
the hook falls back to a vendored copy when one exists, and otherwise refuses
the push.
