"""`apipe install claude` / `apipe install doctor`: the Claude Code mode on a target repo.

Installs into the target: the guard hook entry and the `agent` setting (the
main session runs as `MAIN_AGENT`) in `.claude/settings.json`
(hook run from this installed package, see `guard_hook`; two modes: `checkout`
runs the station checkout's virtualenv named by $APIPE_HOME, `release` runs
the `apipe-guard` console script next to the running interpreter), `apipe`/`apipe-dev` entries
in `.mcp.json`, the agent roles (`agent_render`), the vendored gate ladder, a
proposed manifest and the CI workflow (`init`, `citemplate`), the first-party skills
(FIRST_PARTY_SKILLS), and a marked rules block in `AGENTS.md`. Claude Code reads
that file itself, so the installer never creates a `CLAUDE.md` and migrates an existing one.

Nothing differing is overwritten without `--force`, and a skill of the user's not even with it:
`.apipe/station.json` records a hash of each skill file written, and only a missing file or one
still matching the shipped text or that hash is written; a guard entry still exactly as the
previous version wrote it is updated too (`previous_hook_command`). JSON files are merged key
by key; the AGENTS.md block is replaced only between its markers. A `CLAUDE.md`
that only imports AGENTS.md or holds the old rules block is removed; other content
of it, and of a `.claude/CLAUDE.md` that does not import AGENTS.md, moves into
AGENTS.md only with `--force`, and the file is removed after AGENTS.md is written.
The only link migrated is a root `CLAUDE.md` leading to AGENTS.md; any other link, linked
`.claude` or second name of one of these files stops the install before anything changes.
`CLAUDE.local.md` is private: never read into AGENTS.md, edited or removed. The
manifest is never written: `init` proposes `.apipe/pipeline.yaml.proposed` for review.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import shlex
import stat
import subprocess
import sys
import sysconfig
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Iterator

from . import agent_render, agent_roles, assets, guard_hook, testing_contracts
from .agentdocs import (IMPORT_BEGIN, IMPORT_END, PROBLEM_DIFFERS, PROBLEM_UNBALANCED,
                        UnreadableError, apply_managed_block, find_block, hiding_agents_md,
                        fenced_lines, relative_imports)
from .agent_render import RenderError, atomic_write
from .folder_links import is_link, leading_outside
from .manifest import DEFAULT_GATE_WHEEL_URL

HOOK_MODULE = "agentic_pipeline.guard_hook"
RELEASE_EXE = "apipe-guard"
# Every tool the guard judges: the shell and write tools, and guard_hook.SPAWN_TOOLS (#809).
HOOK_MATCHER = "Bash|PowerShell|Write|Edit|MultiEdit|NotebookEdit|Agent|Task"
HOOK_TIMEOUT = 1200
# Claude Code's `agent` setting runs the main session as this role (its prompt, tools and model).
MAIN_AGENT = "planner"
MCP_SERVERS = {"apipe": "apipe-mcp", "apipe-dev": "apipe-dev-mcp"}
BLOCK_BEGIN = "<!-- apipe:claude-rules begin (managed by `apipe install claude`) -->"
BLOCK_END = "<!-- apipe:claude-rules end -->"
# The files Claude Code would read instead of AGENTS.md: the two shared ones, which an
# install migrates, and the private one, which it only reads to warn.
SHARED_MD = ("CLAUDE.md", ".claude/CLAUDE.md")
PRIVATE_MD = "CLAUDE.local.md"
HOME_VAR = "APIPE_HOME"
GUARD_SOURCE = "src/agentic_pipeline/guard_hook.py"
GUARD_PLUGIN_SOURCE = "src/agentic_pipeline/guard_plugin.py"
REPO_URL = DEFAULT_GATE_WHEEL_URL.partition("/releases/")[0] + ".git"


def _say(*lines: str) -> str:
    """sh that prints each line to stderr; single-quoted, so nothing in it is expanded."""
    return "".join(f"echo '{line}' >&2; " for line in lines)


_HOME_TEST = '[ -n "$APIPE_HOME" ] && [ -f "$APIPE_HOME/src/agentic_pipeline/guard_hook.py" ] || '
# Refuse before uv runs: an empty or unset APIPE_HOME would make `uv --project`
# fall back to the target's own project, so the target could supply the guard.
# The refusal comes with every blocked call: keep it short (#876).
HOME_PREAMBLE = (
    _HOME_TEST
    + '{ if [ -n "$APIPE_HOME" ]; then '
    + _say("pipeline-guard: APIPE_HOME is set, but not to an agentic-pipeline checkout; blocking")
    + "else "
    + _say("pipeline-guard: APIPE_HOME not set; blocking. This repository uses agentic-pipeline, "
           "whose guard checks every tool call, and it is not set up on this machine.")
    + "fi; "
    + _say("Set it up yourself, in a terminal outside Claude Code "
           "(an agent cannot: every call is blocked):",
           f"  1. git clone {REPO_URL} <folder>",
           "  2. run uv sync in <folder>",
           "  3. set APIPE_HOME to <folder> in your shell profile, then restart Claude Code")
    + "exit 2; }; "
)
# The hook runs the checkout's virtualenv interpreter directly: `uv run` costs
# ~60 ms a call on Windows for an environment check that `uv sync` already did.
VENV_PYTHONS = (Path(".venv") / "Scripts" / "python.exe", Path(".venv") / "bin" / "python")
VENV_PICK = (
    'if [ -x "$APIPE_HOME/.venv/Scripts/python.exe" ]; then py="$APIPE_HOME/.venv/Scripts/python.exe"; '
    'elif [ -x "$APIPE_HOME/.venv/bin/python" ]; then py="$APIPE_HOME/.venv/bin/python"; '
    "else echo 'pipeline-guard: no virtualenv in $APIPE_HOME (run uv sync there, in a terminal "
    "outside Claude Code); blocking' >&2; "
    "exit 2; fi; "
)
_ABS_PROJECT_RE = re.compile(r'--project"?,?\s*"?(?!\$\{?APIPE_HOME)([^"\s,]+)')

# `--design`: the design workflow (docs/design-workflow.md), opt-in.
PENPOT_ENTRY = {"type": "http",
                "url": "http://localhost:9001/mcp/stream?userToken=${PENPOT_MCP_KEY}"}
IMPECCABLE_HOOK = '"$CLAUDE_PROJECT_DIR"/.claude/skills/impeccable/scripts/impeccable hook'
IMPECCABLE_MARK = ".claude/skills/impeccable/scripts/impeccable hook"
IMPECCABLE_SCRIPT = IMPECCABLE_MARK.removesuffix(" hook")  # what the three hooks run
DESIGN_HOOKS: dict[str, dict[str, Any]] = {
    "SessionStart": {"hooks": [{"type": "command", "command": IMPECCABLE_HOOK, "timeout": 5}]},
    "PostToolUse": {"matcher": "Edit|Write",
                    "hooks": [{"type": "command", "command": IMPECCABLE_HOOK, "timeout": 5}]},
    "Stop": {"hooks": [{"type": "command", "command": IMPECCABLE_HOOK, "timeout": 30}]},
}
DESIGN_ENV = {"IMPECCABLE_LIVE_COPY_AGENT": "chat"}
SKILLS_DIR = ".claude/skills"
AGENTS_DIR = ".claude/agents"

#: Skills `apipe run` resolves for a strategy (testing_contracts.resolve_strategy).
RUN_SKILLS = tuple(f"testing-{layer}" for layer in ("foundations", *testing_contracts.LAYERS))
#: First-party skills a plain install copies (#335). A reviewed list: only skills a target can
#: follow (#766). A test fails for a skill that is neither here nor listed there as left out.
FIRST_PARTY_SKILLS = tuple(sorted((*RUN_SKILLS, "pipeline-init", "abstraction-and-evaluation",
                                   "clean-architecture", "doc-index", "frontend-inspiration-sources",
                                   "frontend-ux", "repo-graph", "systems-under-the-hood")))
#: Hex characters of a skill hash in station.json: short enough for the target's secrets gate.
SKILL_HASH_CHARS = 16

#: "Rules" holds only what a hook, a gate or CI refuses in an installed target; the rest
#: is guidance (#475). tests/test_rule_enforcers.py checks this against docs/rule-enforcers.md.
RULES_BODY = """\
## Pipeline rules (Claude Code mode)

The guard hook (where active) and the gates (in CI) enforce the rules.
Nothing checks the guidance; follow it yourself.

### Rules

1. **Push.** Never push `main`/`master`, and never push without an explicit
   refspec.
2. **PR body.** It needs `## Requirements` and `## Acceptance`, and
   `## Decisions` citing each accepted decision (backticked key) whose scope
   the diff touches.

### Guidance

- **One change, one branch.** Work in a worktree (for example under
  `.worktrees/`). Push with `git push origin HEAD:refs/heads/<branch>` and
  open a PR. Never commit to `main`/`master` either.
- **PR body.** Write `none` under `## Decisions` if no decision applies.
- **Gates.** Run a gate locally with
  `APIPE_DIFF_SOURCE="refs/remotes/origin/<base>...HEAD" uv run --no-project --python 3.12 --with pyyaml==6.0.3 python -B .apipe/pipeline/run_gate.py <gate>`.
  An intentional finding gets a reviewed inline marker such as
  `# g0:allow:secrets <ref>`; do not weaken a gate.
- **Generated CI.** Edit `.apipe/pipeline.yaml`, then regenerate
  `.github/workflows/pipeline.yml` with `apipe ci-template --repo .`. Never
  hand-edit the generated file.
- **Independent review.** The agent that wrote a change does not approve it.
  Before merge, run the `qa-judge` subagent on the PR's exact head SHA; it
  never writes to GitHub, the requesting session posts the verdict.
  - **Merge bar.** A finding blocks only if it is a regression against the
    base branch or breaks a guarantee the PR itself states. Anything else
    becomes a follow-up issue and the reviewer approves.
  - **Round limit.** At most 3 review rounds per PR. If round 3 still
    requests changes, stop and put the remaining findings to the owner.
- **Issues.** Set relationships between issues with `gh`'s flags (`--parent`,
  `--blocked-by`), not as text; give each issue one `type/` and its `area/` label.
- **Scope.** One concern per PR. Keep refactors of security-sensitive code
  separate from features.
- **Acceptance items must be checkable:** a command, a test or an observable
  result. Open-ended investigation goes in a follow-up issue.
- **Shallow stacks.** Base a PR on the default branch unless it truly needs
  another unmerged PR.
- **Use the code graph and decision tools.** The `apipe` MCP server is
  read-only. Before changing or reviewing a symbol, use `graph_definition` to
  locate it and `graph_references` / `graph_neighbors` to find its callers
  and dependents; use `graph_imports` for module dependencies. Before writing
  a PR's `## Decisions`, check `decisions_list` / `decisions_get` for accepted
  decisions whose scope the diff touches. If a tool reports no snapshot, say
  so and fall back to Grep (`apipe graph build --repo .` builds one).
"""


#: The "Gates." lines of RULES_BODY: a target with vendored gate code, and one whose
#: manifest pins a release and so has no `.apipe/pipeline/run_gate.py` (#876).
_VENDORED_GATES = """\
- **Gates.** Run a gate locally with
  `APIPE_DIFF_SOURCE="refs/remotes/origin/<base>...HEAD" uv run --no-project --python 3.12 --with pyyaml==6.0.3 python -B .apipe/pipeline/run_gate.py <gate>`.
"""
_RELEASE_GATES = """\
- **Gates.** Run a gate locally with
  `APIPE_DIFF_SOURCE="refs/remotes/origin/<base>...HEAD" apipe gate <gate>`.
  Here `apipe` comes from an installed agentic-pipeline
  (`uv tool install <release wheel>`); CI runs the release pinned under
  `gate_source` in `.apipe/pipeline.yaml`.
"""


class InstallError(ValueError):
    """A target file cannot be read or merged."""


def rules_block(release: bool = False) -> str:
    """The managed block; `release` for a target whose manifest pins a released wheel."""
    body = RULES_BODY.replace(_VENDORED_GATES, _RELEASE_GATES) if release else RULES_BODY
    return f"{BLOCK_BEGIN}\n{body}{BLOCK_END}\n"


def find_rules(text: str) -> tuple[tuple[int, int] | None, str | None]:
    """`find_block` for the rules block; its heading tells a written block from a quoted one."""
    return find_block(text, BLOCK_BEGIN, BLOCK_END, RULES_BODY.split("\n", 1)[0])


def running_checkout() -> Path | None:
    """The station checkout the running package comes from; None for an installed wheel."""
    from . import station_update as su

    return su.running_checkout()


def scripts_dir() -> Path:
    """Where this interpreter's console scripts live (the venv's bin or Scripts)."""
    return Path(sysconfig.get_path("scripts"))


def release_exe(name: str = RELEASE_EXE) -> Path:
    return scripts_dir() / (name + (".exe" if os.name == "nt" else ""))


def install_mode() -> str:
    return "checkout" if running_checkout() is not None else "release"


def hook_command(mode: str | None = None) -> str:
    """The hook command for `mode` (default: the mode this package runs in).

    checkout: machine-independent, the checkout comes from $APIPE_HOME at run time.
    release: the `apipe-guard` executable next to the running interpreter, as an
    absolute path. No PATH lookup and nothing from the target; a missing file blocks.
    """
    mode = mode or install_mode()
    if mode == "checkout":
        return guard_hook.fail_closed_command(
            HOME_PREAMBLE + VENV_PICK + f'"$py" -P -m {HOOK_MODULE}')
    exe = shlex.quote(release_exe().as_posix())
    return guard_hook.fail_closed_command(
        f'g={exe}; [ -x "$g" ] || {{ echo "pipeline-guard: $g is missing '
        f'(reinstall agentic-pipeline); blocking" >&2; exit 2; }}; "$g"')


def previous_hook_command() -> str:
    """The checkout hook command before its refusals gave setup steps (#876), exactly.

    Frozen text: an install that still holds it is an older version of ours, not a changed one.
    """
    return guard_hook.fail_closed_command(
        _HOME_TEST
        + '{ echo "pipeline-guard: APIPE_HOME not set to a agentic-pipeline checkout; blocking" >&2; '
        'exit 2; }; '
        'if [ -x "$APIPE_HOME/.venv/Scripts/python.exe" ]; then py="$APIPE_HOME/.venv/Scripts/python.exe"; '
        'elif [ -x "$APIPE_HOME/.venv/bin/python" ]; then py="$APIPE_HOME/.venv/bin/python"; '
        "else echo 'pipeline-guard: no virtualenv in $APIPE_HOME (run uv sync there); blocking' >&2; "
        'exit 2; fi; "$py" -P -m agentic_pipeline.guard_hook')


def _previous_hook_entry() -> dict[str, Any]:
    entry = hook_entry("checkout")
    entry["hooks"][0]["command"] = previous_hook_command()
    return entry


def command_mode(command: str) -> str:
    """The mode an installed hook command was rendered in."""
    return "release" if RELEASE_EXE in command and HOOK_MODULE not in command else "checkout"


def command_exe(command: str) -> str | None:
    """The executable path a release-mode command names, else None."""
    try:
        first = shlex.split(command.split("; ", 1)[0])[0]
    except (ValueError, IndexError):
        return None
    return first[2:] if first.startswith("g=") else None


def venv_python(root: Path) -> Path | None:
    """The checkout's virtualenv interpreter the hook command would run, if any."""
    for rel in VENV_PYTHONS:
        if (Path(root) / rel).is_file():
            return Path(root) / rel
    return None


def ensure_venv(root: Path, dry_run: bool) -> None:
    """`uv sync` in the checkout when it has no virtualenv. A failure only warns."""
    if venv_python(root) is not None:
        return
    if dry_run:
        print(f"would run `uv sync` in {root} (no .venv; the guard hook needs it)")
        return
    print(f"running `uv sync` in {root} (no .venv; the guard hook needs it)")
    try:
        done = subprocess.run(["uv", "sync"], cwd=root, capture_output=True, text=True,
                              timeout=900)
        failed = done.returncode != 0
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"warning: uv sync failed to run ({exc!r}); run it in {root}", file=sys.stderr)
        return
    if failed:
        print(f"warning: `uv sync` failed in {root}; the guard hook blocks every call "
              "until it succeeds", file=sys.stderr)


def hook_entry(mode: str | None = None) -> dict[str, Any]:
    return {"matcher": HOOK_MATCHER,
            "hooks": [{"type": "command", "command": hook_command(mode),
                       "timeout": HOOK_TIMEOUT}]}


def mcp_entry(script: str, mode: str | None = None) -> dict[str, Any]:
    if (mode or install_mode()) == "release":
        return {"command": release_exe(script).as_posix(), "args": []}
    return {"command": "uv", "args": ["run", "--quiet", "--project", "${APIPE_HOME}", script]}


def _read_json(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as exc:
        raise InstallError(f"cannot read {path}: {exc}") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise InstallError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise InstallError(f"{path} must hold a JSON object")
    return data


def _dump(data: dict[str, Any]) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def _read_raw(path: Path) -> str | None:
    """The file's text with its own line endings; None when there is no file."""
    try:
        return path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        raise InstallError(f"cannot read {path}: {exc}") from exc


def _read_text(path: Path) -> str | None:
    text = _read_raw(path)
    return None if text is None else text.replace("\r\n", "\n")


def _is_our_hook(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    inner = entry.get("hooks")
    if not isinstance(inner, list):
        return False
    return any(isinstance(h, dict) and _names_our_guard(str(h.get("command", "")))
               for h in inner)


def _names_our_guard(command: str) -> bool:
    return HOOK_MODULE in command or RELEASE_EXE in command


_LEGACY_MODULE = re.compile(r"^(?:[A-Za-z_]\w*\.)+guard_(?:hook|adapter)$")


def _names_legacy_guard(command: str) -> bool:
    """True when a token names an earlier guard form: a `-m <pkg>.guard_hook|guard_adapter`
    module target (also the pre-rename `hermes_pipeline.guard_hook`), a script path ending in
    `pipeline_guard.py`, or the pre-rename `hpipe-guard` executable. Whole tokens only, so
    another tool's hook that merely contains one of those words does not match."""
    try:
        raw = shlex.split(command, posix=True)
    except ValueError:
        raw = command.split()
    tokens = [t.strip("\"'").rstrip(";&|)").strip("\"'") for t in raw]
    for i, tok in enumerate(tokens):
        if i > 0 and tokens[i - 1] == "-m" and _LEGACY_MODULE.match(tok):
            return True
        base = re.split(r"[\\/]", tok)[-1]
        if base.endswith("pipeline_guard.py") or base in ("hpipe-guard", "hpipe-guard.exe"):
            return True
    return False


def _guard_commands(entry: Any) -> list[str]:
    """Commands of a PreToolUse entry that name our guard or a legacy form of it."""
    if not isinstance(entry, dict) or not isinstance(entry.get("hooks"), list):
        return []
    cmds = [str(h.get("command", "")) for h in entry["hooks"] if isinstance(h, dict)]
    return [c for c in cmds if _names_our_guard(c) or _names_legacy_guard(c)]


def _is_guard_like(entry: Any) -> bool:
    """Our guard entry or a legacy/foreign form of it (see _names_legacy_guard)."""
    return bool(_guard_commands(entry))


_SCRIPT_PATH = re.compile(r"""[^\s"']+\.py""")


def _missing_guard_scripts(pre: list, target: Path) -> list[str]:
    """`.py` paths named by guard-like commands that do not exist under `target`."""
    missing: list[str] = []
    for entry in pre:
        for command in _guard_commands(entry):
            if _names_our_guard(command):
                continue  # our own form: the other doctor checks cover it
            for raw in _SCRIPT_PATH.findall(command):
                shown = raw.replace("${CLAUDE_PROJECT_DIR}", "$CLAUDE_PROJECT_DIR")
                path = Path(shown.replace("$CLAUDE_PROJECT_DIR", str(target)))
                if not path.is_file() and shown not in missing:
                    missing.append(shown)
    return missing


#: One server-level rule (Claude Code: `mcp__<server>` allows every tool of that server), so
#: a new tool needs no settings change and no per-tool literal for the secrets gate to flag.
#: Only the read-only `apipe` server; never `apipe-dev`.
APIPE_ALLOW = "mcp__apipe"


def apipe_allow_entries() -> list[str]:
    return [APIPE_ALLOW]


def merge_settings(data: dict[str, Any], force: bool, mode: str | None = None
                   ) -> tuple[dict[str, Any], list[str]]:
    """Return (merged settings, conflicts)."""
    data, conflicts = _merge_hook(data, force, mode)
    if "agent" not in data:
        data["agent"] = MAIN_AGENT
    elif not isinstance(data["agent"], str):
        raise InstallError("settings.json: 'agent' must be a string")
    elif data["agent"] != MAIN_AGENT:
        if force:
            data["agent"] = MAIN_AGENT
        else:
            conflicts.append("settings.json: agent differs")
    perms = data.setdefault("permissions", {})
    if not isinstance(perms, dict):
        raise InstallError("settings.json: 'permissions' must be an object")
    allow = perms.setdefault("allow", [])
    if not isinstance(allow, list):
        raise InstallError("settings.json: permissions.allow must be a list")
    allow += [e for e in apipe_allow_entries() if e not in allow]
    return data, conflicts


def _merge_hook(data: dict[str, Any], force: bool, mode: str | None = None
                ) -> tuple[dict[str, Any], list[str]]:
    want = hook_entry(mode)
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise InstallError("settings.json: 'hooks' must be an object")
    pre = hooks.setdefault("PreToolUse", [])
    if not isinstance(pre, list):
        raise InstallError("settings.json: hooks.PreToolUse must be a list")
    idx = [i for i, entry in enumerate(pre) if _is_guard_like(entry)]
    if not idx:
        pre.append(want)
        return data, []
    if len(idx) == 1 and _is_our_hook(pre[idx[0]]):
        if pre[idx[0]] == want:
            return data, []
        # untouched since an older install wrote it: ours to update, like an outdated skill
        outdated = (mode or install_mode()) == "checkout" and pre[idx[0]] == _previous_hook_entry()
        if not force and not outdated:
            return data, ["settings.json: hooks.PreToolUse guard entry differs"]
    elif not force:
        return data, ["settings.json: hooks.PreToolUse has a legacy/duplicate guard entry"]
    first = idx[0]
    hooks["PreToolUse"] = [want if i == first else e for i, e in enumerate(pre)
                           if i == first or i not in idx]
    return data, []


def merge_mcp(data: dict[str, Any], force: bool, mode: str | None = None
              ) -> tuple[dict[str, Any], list[str]]:
    servers = data.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise InstallError(".mcp.json: 'mcpServers' must be an object")
    conflicts = []
    for name, script in MCP_SERVERS.items():
        want = mcp_entry(script, mode)
        if name in servers and servers[name] != want and not force:
            conflicts.append(f".mcp.json: mcpServers.{name} differs")
            continue
        servers[name] = want
    return data, conflicts


def _hook_is_impeccable(entry: Any) -> bool:
    inner = entry.get("hooks") if isinstance(entry, dict) else None
    return isinstance(inner, list) and any(
        isinstance(h, dict) and IMPECCABLE_MARK in str(h.get("command", "")) for h in inner)


def merge_design_settings(data: dict[str, Any], force: bool, with_hooks: bool = True
                          ) -> tuple[dict[str, Any], list[str]]:
    """Add the impeccable hooks after whatever is there (the guard stays first). Without
    `with_hooks` (their script is not there) the hooks of `data` are left as they are."""
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise InstallError("settings.json: 'hooks' must be an object")
    conflicts: list[str] = []
    for event, want in DESIGN_HOOKS.items() if with_hooks else ():
        lst = hooks.setdefault(event, [])
        if not isinstance(lst, list):
            raise InstallError(f"settings.json: hooks.{event} must be a list")
        if want in lst:
            continue
        for i, entry in enumerate(lst):
            if _hook_is_impeccable(entry):
                if not force:
                    conflicts.append(f"settings.json: hooks.{event} impeccable entry differs")
                else:
                    lst[i] = want
                break
        else:
            lst.append(want)
    env = data.setdefault("env", {})
    if not isinstance(env, dict):
        raise InstallError("settings.json: 'env' must be an object")
    for key, value in DESIGN_ENV.items():
        if key in env and env[key] != value and not force:
            conflicts.append(f"settings.json: env.{key} differs")
        else:
            env[key] = value
    return data, conflicts


def merge_design_mcp(data: dict[str, Any], force: bool
                     ) -> tuple[dict[str, Any], list[str]]:
    servers = data.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise InstallError(".mcp.json: 'mcpServers' must be an object")
    if "penpot" in servers and servers["penpot"] != PENPOT_ENTRY and not force:
        return data, [".mcp.json: mcpServers.penpot differs"]
    servers["penpot"] = dict(PENPOT_ENTRY)
    return data, []


def _design_source(root: Path | None, rel: str) -> Path:
    return assets.path(rel) if root is None else root / rel


def design_files(root: Path | None = None) -> dict[str, tuple[bytes, bool]]:
    """Target-relative path -> (content, compare with line endings normalised).

    The designer comes from the role manifest; the `impeccable-*` agents and the
    vendored skills (every skill folder with a `VENDORED.md`) are copied byte for
    byte from `root`, or, with no root, from the checkout or the packaged assets.
    Agent files are compared with line endings normalised, vendored files are not.
    """
    files: dict[str, tuple[bytes, bool]] = {}
    try:
        designer = agent_roles.render_all(optional=True)["designer"]
    except agent_roles.RoleError as exc:
        raise InstallError(f"designer role: {exc}") from exc
    files[f"{AGENTS_DIR}/designer.md"] = (designer.encode("utf-8"), True)
    for path in sorted(_design_source(root, AGENTS_DIR).glob("impeccable-*.md")):
        files[f"{AGENTS_DIR}/{path.name}"] = (path.read_bytes(), True)
    skills_root = _design_source(root, SKILLS_DIR)
    skills = sorted(p.parent for p in skills_root.glob("*/VENDORED.md"))
    if not any(p.name == "impeccable" for p in skills) or len(files) < 2:
        raise InstallError(f"{root or 'the package'} lacks the vendored design sources "
                           f"({SKILLS_DIR}/impeccable, {AGENTS_DIR}/impeccable-*.md)")
    for skill in skills:
        for path in sorted(skill.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts:
                files[f"{SKILLS_DIR}/{path.relative_to(skills_root).as_posix()}"] = (
                    path.read_bytes(), False)
    return files


def skill_files(root: Path | None = None) -> dict[str, tuple[bytes, bool]]:
    """Target-relative path -> (LF content, True) for FIRST_PARTY_SKILLS, from the rendered
    copies of `root`, or, with no root, of the checkout or the packaged assets."""
    files: dict[str, tuple[bytes, bool]] = {}
    skills_root = _design_source(root, SKILLS_DIR)
    for name in FIRST_PARTY_SKILLS:
        if not (skills_root / name / "SKILL.md").is_file():
            raise InstallError(f"{root or 'the package'} lacks {SKILLS_DIR}/{name}/SKILL.md")
        for path in sorted((skills_root / name).rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts:
                files[f"{SKILLS_DIR}/{path.relative_to(skills_root).as_posix()}"] = (
                    _lf(path.read_bytes()), True)
    return files


def _skill_hash(data: bytes) -> str:
    return hashlib.sha256(_lf(data)).hexdigest()[:SKILL_HASH_CHARS]


def _recorded_skills(record: dict[str, Any] | None) -> dict[str, str]:
    """rel -> hash of what an earlier install wrote; nothing from a missing or malformed record."""
    have = record.get("skills") if record else None
    if not isinstance(have, dict):
        return {}
    return {k: v for k, v in have.items() if isinstance(k, str) and isinstance(v, str)}


def _skill_dir(rel: str) -> str:
    return "/".join(rel.split("/")[:3])


def _obstacle(target: Path, rel: str) -> tuple[str, str] | None:
    """(path, what it is) of the first part of `rel` below `target` that an install must not
    write into or through; None when `rel` is a real file or can become one."""
    parts = rel.split("/")
    for i in range(1, len(parts) + 1):
        here = "/".join(parts[:i])
        try:
            st = os.lstat(target / here)
        except FileNotFoundError:
            return None
        except OSError:
            return here, "not readable"
        if is_link(st):
            return here, "a link"
        if i < len(parts) and not stat.S_ISDIR(st.st_mode):
            return here, "not a folder"
    if not stat.S_ISREG(st.st_mode):
        return rel, "not a file"
    try:
        os.stat(target / rel)  # follows what lstat does not: Windows can refuse only here
    except OSError:
        return rel, "not readable"
    return None


def _unusable_dir(path: Path) -> str | None:
    """What `path` is when it cannot serve as a directory; None when it is one (also
    through a link) or does not exist yet."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        return "not readable"
    try:
        followed = os.stat(path)
    except OSError:  # dangling, a loop, or a link Windows cannot follow (made by WSL)
        return "a link that leads nowhere" if is_link(st) else "not readable"
    return None if stat.S_ISDIR(followed.st_mode) else "not a folder"


def _unusable_folder(path: Path) -> str | None:
    """`_unusable_dir`, and also a folder whose files cannot be listed and opened."""
    if what := _unusable_dir(path):
        return what
    return "not readable" if path.exists() and not os.access(path, os.R_OK | os.X_OK) else None


def _unwritable_target(target: Path, rel: str) -> tuple[str, str] | None:
    """(path, what it is) of what stops a write of file `rel`; None when it can be written.

    Every folder on the way is usable, the nearest one that exists can be written, and so can
    the file if it is there. A link that works is followed.
    """
    parts = rel.split("/")
    folder = "."
    for i in range(1, len(parts)):
        here = "/".join(parts[:i])
        if what := _unusable_folder(target / here):
            return here, what
        if not os.path.lexists(target / here):
            break
        folder = here
    if not os.access(target / folder, os.W_OK | os.X_OK):
        return folder, "read-only"
    path = target / rel
    if not os.path.lexists(path):
        return None
    try:
        st = os.stat(path)
    except FileNotFoundError:  # a dangling link: a write creates its target, if it can
        if os.path.isdir(os.path.dirname(os.path.realpath(path))):
            return None
        return rel, "a link that leads nowhere"
    except OSError:
        return rel, "a link that leads nowhere" if os.path.islink(path) else "not readable"
    if not stat.S_ISREG(st.st_mode):
        return rel, "not a file"
    if not os.access(path, os.R_OK):
        return rel, "not readable"
    return None if os.access(path, os.W_OK) else (rel, "read-only")


def _preflight(target: Path, writes: Iterable[str] = ()) -> tuple[str, str] | None:
    """(path, what it is) of the first target the install cannot use; None when all can be.

    Looks at the folders the install reads and, once the plan is known, at every file in
    `writes`. The skill files are not among them: what cannot be written there is kept and
    named instead (`_obstacle`), as is a design file behind `_design_obstacle`.
    """
    def first(*rels: str) -> tuple[str, str] | None:
        return next(((r, what) for r in rels if (what := _unusable_folder(target / r))), None)

    if found := first(os.path.dirname(AGENTS_DIR), AGENTS_DIR, ".apipe", ".github"):
        return found
    needed = [] if _release_gate_source(target)[0] is not None else [".apipe/pipeline"]
    if os.path.isfile(target / ".apipe" / "pipeline.yaml"):  # then a workflow is written
        needed.append(".github/workflows")
    if found := first(*needed):
        return found
    return next((found for rel in writes if (found := _unwritable_target(target, rel))), None)


def _written_in_folders(target: Path, graph: bool) -> Iterator[str]:
    """One file per folder of this repository's own files an install may write in, for
    `leading_outside`.

    `.claude` is not listed: it holds settings that people share between repositories, so a
    link there is followed, and below `.claude/skills` the skill and design checks
    (`_obstacle`, `_design_obstacle`) decide. Lazy: the manifest is looked for only after the
    `.apipe` paths before it were checked for links. That check does not judge permissions, so
    `_release_gate_source` must not raise on an `.apipe` that cannot be entered; then the look
    at `.apipe/pipeline` names that folder.
    """
    yield from (".apipe/station.json", ".github/pull_request_template.md")
    if graph:
        yield ".apipe/graph/_"
    if _release_gate_source(target)[0] is None:
        yield ".apipe/pipeline/_"
    if os.path.isfile(target / ".apipe" / "pipeline.yaml"):
        yield ".github/workflows/pipeline.yml"


def _design_obstacle(target: Path, rel: str) -> tuple[str, str] | None:
    """(path, what it is) of the first part of design file `rel` that cannot be used; None
    when it is a file or can become one. Unlike `_obstacle`, a link that works is followed."""
    parts = rel.split("/")
    for i in range(1, len(parts)):
        here = "/".join(parts[:i])
        if what := _unusable_dir(target / here):
            return here, what
    try:
        st = os.lstat(target / rel)
    except FileNotFoundError:
        return None
    except OSError:
        return rel, "not readable"
    try:
        followed = os.stat(target / rel)
    except OSError:
        return rel, "a link that leads nowhere" if is_link(st) else "not readable"
    return None if stat.S_ISREG(followed.st_mode) else (rel, "not a file")


def _script_usable(target: Path) -> bool:
    if _design_obstacle(target, IMPECCABLE_SCRIPT):
        return False
    try:
        (target / IMPECCABLE_SCRIPT).read_bytes()
    except OSError:
        return False
    return True


def _unwritable(target: Path, rel: str) -> tuple[str, str] | None:
    """(path, why) when `rel`, which has no obstacle, cannot be written in place."""
    path = target / rel
    if path.exists():
        if path.stat().st_nlink > 1:
            return rel, "a hard link"
        return None if os.access(path, os.W_OK) else (rel, "read-only")
    parent = path.parent
    while not parent.exists():
        parent = parent.parent
    if os.access(parent, os.W_OK | os.X_OK):
        return None
    return parent.relative_to(target).as_posix(), "read-only"


@dataclass
class SkillState:
    """What an install may do with the shipped skill files, settled before its first write."""

    missing: list[str] = field(default_factory=list)
    outdated: list[str] = field(default_factory=list)
    #: folder -> its files that differ and are the user's
    kept: dict[str, list[str]] = field(default_factory=dict)
    #: path that stops a write -> (what it is, the skill folders it stops)
    blocked: dict[str, tuple[str, set[str]]] = field(default_factory=dict)
    #: folder nothing is written in -> its shipped files that are not there
    held: dict[str, list[str]] = field(default_factory=dict)


def _skill_state(target: Path, files: dict[str, tuple[bytes, bool]], recorded: dict[str, str]
                 ) -> SkillState:
    """A file is outdated while it is what an install wrote.

    Any other differing file is the user's, and so is its whole skill folder; so is a folder
    with a path that cannot be written safely (a link, a file for a folder, read-only...).
    Nothing in such a folder is missing or outdated.
    """
    state = SkillState()
    absent: dict[str, list[str]] = {}

    def block(path: str, what: str, rel: str) -> None:
        state.blocked.setdefault(path, (what, set()))[1].add(_skill_dir(rel))

    for rel, (want, _norm) in files.items():
        folder = _skill_dir(rel)
        if found := _obstacle(target, rel):
            block(*found, rel)
            continue
        path = target / rel
        if not path.exists():
            absent.setdefault(folder, []).append(rel)
            if found := _unwritable(target, rel):
                block(*found, rel)
            else:
                state.missing.append(rel)
            continue
        try:
            have = path.read_bytes()
        except OSError:
            block(rel, "not readable", rel)
            continue
        if _lf(have) == want:
            continue
        if recorded.get(rel) != _skill_hash(have):
            state.kept.setdefault(folder, []).append(rel)
        elif found := _unwritable(target, rel):
            block(*found, rel)
        else:
            state.outdated.append(rel)
    held = set(state.kept).union(*(folders for _, folders in state.blocked.values()))
    state.held = {f: absent.get(f, []) for f in held}
    state.missing = [r for r in state.missing if _skill_dir(r) not in held]
    state.outdated = [r for r in state.outdated if _skill_dir(r) not in held]
    return state


def _kept_lines(target: Path, state: SkillState) -> list[str]:
    again = f"run `apipe install claude --repo {target}` again"

    def names(folder: str, rels: list[str]) -> str:
        return ", ".join(r[len(folder) + 1:] for r in rels)

    lines = []
    for folder, rels in sorted(state.kept.items()):
        gone = state.held[folder]
        lines.append(
            f"note: kept your own {folder} ({names(folder, rels)}), which differs from the "
            "shipped skill" + (f"; also missing from it: {names(folder, gone)}" if gone else "")
            + f"; to take the shipped version, remove "
            f"{'that file' if len(rels) == 1 else 'those files'} and {again}")
    for path, (what, folders) in sorted(state.blocked.items()):
        gone = [r for f in sorted(folders) for r in state.held[f]]
        lines.append(
            f"note: kept {path}, which is {what}; nothing is written in "
            f"{', '.join(sorted(folders))}"
            + (f" (missing: {names(SKILLS_DIR, gone)})" if gone else "")
            + f"; to take the shipped files, remove or replace {path} and {again}")
    return lines


def _design_skill_note(target: Path, root: Path | None) -> str | None:
    """One line naming the vendored design skills the target lacks: roles and skills name some."""
    sources = _design_source(root, SKILLS_DIR).glob("*/VENDORED.md")
    absent = []
    for name in sorted(p.parent.name for p in sources):
        rel = f"{SKILLS_DIR}/{name}/SKILL.md"
        # behind an obstacle `--design` cannot install it, so it is not advised
        if not _obstacle(target, rel) and not (target / rel).is_file():
            absent.append(name)
    if not absent:
        return None
    return (f"note: design skills not installed: {', '.join(absent)}; "
            f"`apipe install claude --design --repo {target}` adds them")


def design_vendored_dirs(files: dict[str, tuple[bytes, bool]]) -> list[str]:
    prefix = SKILLS_DIR + "/"
    return sorted({prefix + rel[len(prefix):].split("/", 1)[0]
                   for rel in files if rel.startswith(prefix)})


def _design_file_state(target: Path, files: dict[str, tuple[bytes, bool]]
                       ) -> tuple[list[str], list[str], list[str]]:
    """(missing, differing, notes) for the design files in the target.

    A file behind a path that `_design_obstacle` names, or that cannot be read, is kept:
    it is neither missing nor differing, and a note names the path.
    """
    missing, differing = [], []
    kept: dict[tuple[str, str], int] = {}
    for rel, (want, norm) in files.items():
        found = _design_obstacle(target, rel)
        path = target / rel
        if not found:
            if not path.exists():
                missing.append(rel)
                continue
            try:
                have = path.read_bytes()
            except OSError:
                found = (rel, "not readable")
        if found:
            kept[found] = kept.get(found, 0) + 1
            continue
        if norm:
            have, want = have.replace(b"\r\n", b"\n"), want.replace(b"\r\n", b"\n")
        if have != want:
            differing.append(rel)
    notes = [f"note: kept {path}, which is {what}; design files there are neither written nor "
             f"compared ({count}); to take the shipped ones, remove or replace {path} and run "
             f"`apipe install claude --design --repo {target}` again"
             for (path, what), count in sorted(kept.items())]
    return missing, differing, notes


def _manifest_vendored(text: str) -> list[str] | None:
    import yaml
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return None
    if not isinstance(data, dict):
        return None
    val = data.get("vendored") or []
    return [v for v in val if isinstance(v, str)] if isinstance(val, list) else None


def add_vendored(text: str, dirs: list[str]) -> tuple[str, str | None]:
    """Add `dirs` to the manifest's top-level `vendored:` list, touching nothing else.

    Returns (new text, problem). A shape this cannot edit safely is a problem.
    """
    have = _manifest_vendored(text)
    if have is None:
        return text, "`vendored:` is not a list of strings; add the design skill dirs by hand"
    new = [d for d in dirs if d not in have]
    if not new:
        return text, None
    lines = text.split("\n")
    start = next((i for i, ln in enumerate(lines)
                  if re.match(r"vendored:\s*(\[\s*\])?\s*(#.*)?$", ln)), None)
    if start is None and any(ln.startswith("vendored:") for ln in lines):
        return text, "`vendored:` is written in a form this cannot edit; add the dirs by hand"
    if start is None:
        body = text if text.endswith("\n") or not text else text + "\n"
        out = body + ("\n" if body else "") + "vendored:\n" + "".join(f"  - {d}\n" for d in new)
    else:
        last, indent = start, "  "
        for i in range(start + 1, len(lines)):
            m = re.match(r"(\s+)-\s", lines[i])
            if m:
                last, indent = i, m.group(1)
            elif lines[i].strip() and not lines[i].lstrip().startswith("#"):
                break
        if "[" in lines[start]:
            lines[start] = "vendored:"
        lines[last + 1:last + 1] = [f"{indent}- {d}" for d in new]
        out = "\n".join(lines)
    after = _manifest_vendored(out)
    if after is None or any(d not in after for d in dirs):
        return text, "could not edit `vendored:` safely; add the design skill dirs by hand"
    return out, None


GITATTRIBUTES_COMMENT = ("# Vendored byte for byte (apipe install claude --design): "
                         "no line-ending conversion.")


def add_gitattributes(text: str | None, dirs: list[str]) -> str:
    """Append `<dir>/** -text` for each dir lacking that exact line, at the end.

    Later `.gitattributes` lines win, so the new lines go last; existing lines are
    untouched and the input is returned unchanged when nothing is missing. The
    input keeps its own line endings (it is a prefix of the result); the appended
    part uses CRLF if the last line ending of the input is CRLF, else LF.
    """
    text = text or ""
    have = {ln.strip() for ln in text.split("\n")}
    new = [f"{d}/** -text" for d in dirs if f"{d}/** -text" not in have]
    if not new:
        return text
    last = text.rfind("\n")
    eol = "\r\n" if last > 0 and text[last - 1] == "\r" else "\n"
    body = text if text.endswith("\n") or not text else text + eol
    return body + GITATTRIBUTES_COMMENT + eol + "".join(f"{ln}{eol}" for ln in new)


def _eol(text: str, at: int) -> str:
    """The line ending of the line that holds position `at`, else of the last line ending."""
    end = text.find("\n", at)
    if end == -1:
        end = text.rfind("\n")
    return "\r\n" if end > 0 and text[end - 1] == "\r" else "\n"


def apply_block(text: str | None, force: bool, release: bool = False) -> tuple[str, list[str]]:
    """Insert or replace the rules block; a differing block needs force.

    `text` keeps its own line endings: every byte outside the block stays, and the block is
    written with the line ending of its begin marker (appended: of the last line). A problem
    ending in "fix by hand" is one that force does not pass.
    """
    text = text or ""
    flat = text.replace("\r\n", "\n")
    block = rules_block(release)
    new, problems = apply_managed_block(flat, BLOCK_BEGIN, BLOCK_END, block, force,
                                        RULES_BODY.split("\n", 1)[0])
    wording = {
        PROBLEM_UNBALANCED: "AGENTS.md: unbalanced apipe markers; fix by hand",
        PROBLEM_DIFFERS: "AGENTS.md: managed rules block differs",
    }
    if problems or new == flat:
        return text, [wording.get(p.split(" on lines ")[0], f"AGENTS.md: {p}; fix by hand")
                      for p in problems]
    span = find_rules(text)[0]
    if span is None:
        eol = _eol(text, len(text))
        sep = "" if not text else eol if text.endswith("\n") else eol * 2
        return text + sep + block.replace("\n", eol), []
    start, stop = span
    return text[:start] + block.replace("\n", _eol(text, start)) + text[stop:], []


def _strip_block(text: str) -> str:
    """`text` without its managed rules block (unchanged when there is none)."""
    span = find_rules(text)[0]
    return text if span is None else text[:span[0]] + text[span[1]:]


def _hiding(target: Path) -> list[str]:
    try:
        return hiding_agents_md(target)
    except UnreadableError as exc:
        raise InstallError(str(exc)) from exc


@dataclass(frozen=True)
class Removal:
    """A shared CLAUDE.md to remove once AGENTS.md is written, as it was when planned."""

    rel: str
    link: str | None  # where the name points, when it is a link
    data: bytes | None  # None: only a link to AGENTS.md goes
    note: str


@dataclass
class DocsPlan:
    agents: str
    removals: list[Removal] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    #: CLAUDE.local.md keeps Claude Code from reading AGENTS.md
    private_hides: bool = False


def _link_of(path: Path) -> str | None:
    return os.readlink(path) if os.path.islink(path) else None


def _links_to_claude_md(path: Path) -> bool:
    """Some step of the links from `path` has the name of a CLAUDE.md."""
    seen: set[Path] = set()
    while path not in seen and os.path.islink(path):
        seen.add(path)
        path = path.parent / os.readlink(path)
        if path.name.lower() in ("claude.md", "claude.local.md"):
            return True
    return False


def _refuse_outside(target: Path, rel: str) -> None:
    inside = Path(os.path.realpath(target))
    for name in ("AGENTS.md", rel):
        if not Path(os.path.realpath(target / name)).is_relative_to(inside):
            raise InstallError(f"{target / name} resolves outside the repository, so {rel} is "
                               "not migrated; nothing was written or removed")


def _same_file(path: Path, other: Path) -> bool:
    """One file on disk (device and inode), through links: so hard links too."""
    try:
        return os.path.samefile(path, other)
    except OSError:
        return False


def _leads_through(path: Path, entry: Path) -> bool:
    """A step of the links from `path` is the directory entry `entry`."""
    try:
        want = os.lstat(entry)
    except OSError:
        return False
    for _ in range(40):  # more steps than the system follows: a loop
        if not os.path.islink(path):
            return False
        path = Path(os.path.realpath(path.parent)) / os.readlink(path)
        try:
            if os.path.samestat(os.lstat(path), want):
                return True
        except OSError:
            return False
    return False


def _link_to_agents_md(target: Path) -> bool:
    """The root CLAUDE.md is a link that leads to the root AGENTS.md, a regular file: the
    one linked CLAUDE.md that is migrated."""
    path, agents = target / SHARED_MD[0], target / "AGENTS.md"
    return (os.path.islink(path) and not os.path.islink(agents) and os.path.isfile(agents)
            and os.path.realpath(path) == os.path.realpath(agents))


def _refuse_linked(target: Path, needed: list[str]) -> None:
    """Refuse to migrate `needed` when a link or a second name makes it unclear what a move
    or a removal would lose or expose. Only reads; raises InstallError."""
    def refuse(what: str, by_hand: str) -> None:
        raise InstallError(f"{target / what}, so {' and '.join(needed)} is not migrated; "
                           f"nothing was written or removed. By hand: {by_hand}, then run "
                           "the install again")

    agents = target / "AGENTS.md"

    def move(rel: str) -> str:
        return f"move the text of {rel} that is for everyone into AGENTS.md"

    found = [rel for rel in SHARED_MD if os.path.lexists(target / rel) and not (
        _link_to_agents_md(target) if rel == SHARED_MD[0]
        # Claude Code reads AGENTS.md through it
        else os.path.realpath(target / rel) == os.path.realpath(agents))]
    # links first: their advice names the link, which is the thing to delete
    for rel in found:
        path, folder = target / rel, os.path.dirname(rel)
        if os.path.islink(path):
            refuse(f"{rel} is a link to {os.readlink(path)} ({os.path.realpath(path)})",
                   f"{move(rel)} and delete the link {rel}")
        if folder and is_link(os.lstat(target / folder)):
            refuse(f"{rel} is reached through the link {folder}, which leads to "
                   f"{os.path.realpath(target / folder)}",
                   f"{move(rel)} and delete {rel} there, or replace the link {folder} "
                   "with a folder")
    for rel in (*SHARED_MD, PRIVATE_MD):
        for gone in needed:
            if rel not in needed and _leads_through(target / rel, target / gone):
                refuse(f"{rel} is a link to {os.readlink(target / rel)}, which leads through "
                       f"{gone}", f"delete the link {rel} or make it a file of its own")
    for rel in found:
        for other in (*SHARED_MD, PRIVATE_MD, "AGENTS.md"):
            if other == rel or not _same_file(target / rel, target / other):
                continue
            link = os.path.islink(target / other) and other != "AGENTS.md"
            if link and rel not in needed:  # a link to a file that stays loses nothing
                continue
            refuse(f"{rel} is the same file as {other} ({os.path.realpath(target / other)})",
                   f"delete the link {other} or make it a file of its own" if link else
                   f"{move(rel)} and delete {rel}, leaving {other} as it is")


def _own_text(text: str, root_file: bool) -> str:
    """What `text` says beyond the rules block, the markers of `apipe docs agents` and, in
    the root CLAUDE.md, the import of AGENTS.md. Lines in a code fence are all kept."""
    drop = {IMPORT_BEGIN, IMPORT_END}
    if root_file:
        drop |= {"@AGENTS.md", "@./AGENTS.md"}
    lines = _strip_block(text).split("\n")
    return "\n".join(ln for ln, code in zip(lines, fenced_lines(lines), strict=True)
                     if code or ln.strip() not in drop).strip()


def _insert(agents: str, texts: list[str]) -> str:
    """`agents` with each of `texts` that it does not hold yet, before the managed block."""
    have = "\n\n" + agents.replace("\r\n", "\n").lstrip("\ufeff").strip() + "\n\n"
    new: list[str] = []
    for text in texts:  # one an earlier, interrupted install moved is not moved again
        if text and text not in new and f"\n\n{text}\n\n" not in have:
            new.append(text)
    if not new:
        return agents
    span = find_rules(agents)[0]
    idx = len(agents) if span is None else span[0]
    before, rest = agents[:idx], agents[idx:]
    eol = _eol(agents, idx)
    head = before.rstrip("\r\n") + eol * 2 if before.strip() else ""
    tail = eol * 2 + rest if rest else eol
    return head + "\n\n".join(new).replace("\n", eol) + tail


def plan_docs(target: Path, agents: str | None, force: bool) -> DocsPlan:
    """The AGENTS.md text (the rules block and what moves into it) and the shared CLAUDE.md
    files to remove. Reads only. Content moves only with force."""
    release = _release_gate_source(target)[0] is not None
    agents_new, conflicts = apply_block(agents, force, release)
    if _links_to_claude_md(target / "AGENTS.md"):
        raise InstallError(f"{target / 'AGENTS.md'} is a link to a CLAUDE.md; make it a file of "
                           "its own. Nothing was written or removed")
    hiding = _hiding(target)
    plan = DocsPlan(agents_new, conflicts=conflicts, private_hides=PRIVATE_MD in hiding)
    moved: list[str] = []
    root_md, nested_md = SHARED_MD
    needed = [root_md] if os.path.lexists(target / root_md) else []
    if nested_md in hiding and (os.path.realpath(target / nested_md)
                                != os.path.realpath(target / "AGENTS.md")):
        needed.append(nested_md)
    if needed:
        _refuse_linked(target, needed)
    for rel in needed:
        path, root_file = target / rel, rel == root_md
        _refuse_outside(target, rel)
        link = _link_of(path)
        if root_file and _link_to_agents_md(target):
            plan.removals.append(Removal(rel, link, None, "a link to AGENTS.md, which is "
                                         "not touched"))
            continue
        text = _read_raw(path)
        if text is None:
            raise InstallError(f"cannot read {path}: a link that leads nowhere")
        flat = text.replace("\r\n", "\n").lstrip("\ufeff")
        if problem := find_rules(flat)[1]:  # nothing to move safely
            plan.conflicts.append(f"{rel}: {problem}; fix by hand")
            continue
        body = _own_text(flat, root_file)
        if not root_file and (names := relative_imports(_strip_block(flat))):
            plan.conflicts.append(
                f"{rel}: its relative imports ({', '.join('@' + n for n in names)}) would "
                "resolve differently in AGENTS.md, so --force does not move it; add "
                "@../AGENTS.md to it, or move the text yourself (a plain mention that is no "
                "import can be put in backticks); fix by hand")
            continue
        if not force and (body or not root_file):
            plan.conflicts.append(
                f"{rel}: holds content; --force moves it into AGENTS.md" if root_file else
                f"{rel}: does not import AGENTS.md, so Claude Code would not read that; "
                "--force moves it into AGENTS.md")
            continue
        moved.append(body)
        plan.removals.append(Removal(
            rel, link, path.read_bytes(),
            "its content moved into AGENTS.md" if body else
            "migrated to AGENTS.md, which Claude Code reads itself"))
    plan.agents = _insert(agents_new, moved)
    if plan.agents != agents_new and find_rules(plan.agents)[0] is None:
        plan.conflicts.append("AGENTS.md: the moved text would hide the rules block; fix by hand")
    return plan


def _as_planned(target: Path, agents: str, removal: Removal) -> bool:
    """AGENTS.md is what was planned, and the file to remove still is what was read."""
    path = target / removal.rel
    try:
        return ((target / "AGENTS.md").read_bytes() == agents.encode("utf-8")
                and _link_of(path) == removal.link
                and (removal.data is None or path.read_bytes() == removal.data))
    except OSError:
        return False


def _remove_migrated(target: Path, plan: DocsPlan, writes: _Writes, dry_run: bool) -> int:
    """Remove what `plan` migrated; 1 when a file is kept because it, or AGENTS.md, is not
    what was planned."""
    status = 0
    for removal in plan.removals:
        rel = removal.rel
        if dry_run:
            print(f"would remove {rel} ({removal.note})")
            continue
        if not os.path.lexists(target / rel):
            continue
        if not _as_planned(target, plan.agents, removal):
            print(f"warning: kept {rel}: it or AGENTS.md changed while the installer ran; run "
                  "the install again", file=sys.stderr)
            status = 1
            continue
        with writes.removing(rel):
            (target / rel).unlink()
        print(f"removed {rel} ({removal.note})")
    return status


def _native(text: str) -> bytes:
    """The bytes `Path.write_text` would write: this platform's line endings."""
    return text.replace("\n", os.linesep).encode("utf-8")


def _lf(data: bytes) -> bytes:
    """CRLF -> LF; the vendored ladder files are all text, installed with LF."""
    return data.replace(b"\r\n", b"\n")


def _release_gate_source(target: Path) -> tuple[Any, str | None]:
    """(pin, None) when the target's manifest pins a release; (None, why) when it
    declares a malformed pin; (None, None) for vendored mode or no manifest."""
    from .manifest import ManifestError, load_validate

    path = target / ".apipe" / "pipeline.yaml"
    if not os.path.isfile(path):  # False, without raising, when `.apipe` cannot be entered
        return None, None
    try:
        source = load_validate(path).gate_source
    except ManifestError as exc:
        bad = [e for e in exc.errors if e.startswith("gate_source")]
        return None, "; ".join(bad) or None
    return (source, None) if source.mode == "release" else (None, None)


def _ladder_state(target: Path) -> tuple[list[str], list[str]]:
    """(missing, differing) vendored gate files for the target."""
    from .init import vendored_files

    missing, differing = [], []
    for name, content in vendored_files().items():
        path = target / ".apipe" / "pipeline" / name
        if not path.is_file():
            missing.append(name)
        elif _lf(path.read_bytes()) != content:
            differing.append(name)
    return missing, differing


def snapshot_exists(target: Path) -> bool:
    from .repo_graph.service import active_graph_store_path

    return active_graph_store_path(target).is_file()


def build_snapshot(target: Path) -> None:
    """The default (incremental) `apipe graph build`; a first build takes minutes."""
    from .repo_graph import build_graph

    build_graph(target, incremental=True)


@dataclass
class _Writes:
    """What an install has written, for the message when a later step fails."""

    done: list[str] = field(default_factory=list)
    now: str | None = None
    removed: list[str] = field(default_factory=list)
    removing_now: str | None = None

    @contextmanager
    def removing(self, rel: str) -> Iterator[None]:
        self.removing_now = rel
        yield
        self.removed.append(rel)
        self.removing_now = None

    @contextmanager
    def __call__(self, rel: str) -> Iterator[None]:
        self.now = rel
        yield
        self.done.append(rel)
        self.now = None


def install(target: Path, *, force: bool = False, dry_run: bool = False,
            root: Path | None = None, design: bool = False, graph: bool = True) -> int:
    writes = _Writes()
    try:
        return _install(target, writes, force=force, dry_run=dry_run, root=root,
                        design=design, graph=graph)
    except OSError as exc:  # what the preflight cannot see: a lock, an ACL, a full disk
        where = exc.filename or (writes.now and target.resolve() / writes.now) or target
        if not writes.done and writes.now is None and writes.removing_now is None:
            state = "nothing was written"
        else:
            state = f"already written: {', '.join(writes.done) or 'no whole file'}"
            if writes.now is not None:
                state += f"; {writes.now} may be incomplete"
            if writes.removed:
                state += f"; removed: {', '.join(writes.removed)}"
            if writes.removing_now is not None:
                state += f"; {writes.removing_now} was not removed"
        print(f"apipe install: {where}: {exc.strerror or exc}; {state}. Fix that and run the "
              "install again.", file=sys.stderr)
        return 2


def _install(target: Path, writes: _Writes, *, force: bool, dry_run: bool, root: Path | None,
             design: bool, graph: bool) -> int:
    from .citemplate import generate_workflow
    from .init import (ensure_artifacts_gitignored, gitignore_update, kept_note,
                       proposal_would_write, vendor_pipeline, vendored_stale,
                       write_manifest_proposal, write_pr_template)
    from .manifest import ManifestError, load_validate

    target = target.resolve()
    if not target.is_dir():
        print(f"apipe install: {target} is not a directory", file=sys.stderr)
        return 2
    root = root or running_checkout()
    mode = "checkout" if root is not None else "release"
    if root is None:
        for exe in (release_exe(RELEASE_EXE), *(release_exe(n) for n in MCP_SERVERS.values())):
            if not exe.is_file():
                print(f"apipe install: {exe} is missing; reinstall agentic-pipeline "
                      "(`uv tool install <wheel>`)", file=sys.stderr)
                return 2
    def refuse(found: tuple[str, str]) -> int:
        print(f"apipe install: {target / found[0]} is {found[1]}; nothing was written. Make it "
              "usable (or remove or replace it) and run the install again.", file=sys.stderr)
        return 2

    if blocked := (leading_outside(target, _written_in_folders(target, graph))
                   or _preflight(target)):
        return refuse(blocked)
    settings_path = target / ".claude" / "settings.json"
    mcp_path = target / ".mcp.json"
    try:
        settings_before, mcp_before = _read_json(settings_path), _read_json(mcp_path)
        settings, c1 = merge_settings(_read_json(settings_path), force, mode)
        mcp, c2 = merge_mcp(_read_json(mcp_path), force, mode)
        agents_before = _read_raw(target / "AGENTS.md")
        docs = plan_docs(target, agents_before, force)
        agents_md, c3 = docs.agents, docs.conflicts
        roles = agent_render.validate("claude", target)
        sfiles = skill_files(root)
        from . import station_update as su
        rec = su.read_record(target)
        recorded = _recorded_skills(rec)
        sstate = _skill_state(target, sfiles, recorded)
        dfiles: dict[str, tuple[bytes, bool]] = {}
        dmissing: list[str] = []
        ddiffering: list[str] = []
        dnotes: list[str] = []
        c4: list[str] = []
        hooked = False  # whether this run may add the impeccable hooks
        if design:
            dfiles = design_files(root)
            dmissing, ddiffering, dnotes = _design_file_state(target, dfiles)
            hooked = IMPECCABLE_SCRIPT in dmissing + ddiffering or _script_usable(target)
            settings, c4a = merge_design_settings(settings, force, hooked)
            mcp, c4b = merge_design_mcp(mcp, force)
            c4 = c4a + c4b + [f"{r} differs" for r in ddiffering]
        manifest_path = target / ".apipe" / "pipeline.yaml"
        workflow_path = target / ".github" / "workflows" / "pipeline.yml"
        manifest_text = _read_text(manifest_path) if design else None
        attrs_path = target / ".gitattributes"
        attrs_raw = attrs_new = ""
        if design:
            attrs_raw = _read_raw(attrs_path) or ""
            attrs_new = add_gitattributes(attrs_raw, design_vendored_dirs(dfiles))
        workflow = have_workflow = None
        if manifest_path.is_file():
            workflow = generate_workflow(load_validate(manifest_path), target)
            have_workflow = _read_text(workflow_path)
    except (InstallError, RenderError) as exc:
        print(f"apipe install: {exc}", file=sys.stderr)
        return 2
    except ManifestError as exc:
        print(f"apipe install: {manifest_path} is invalid: {'; '.join(exc.errors)}",
              file=sys.stderr)
        return 2
    pinned_gates = _release_gate_source(target)[0] is not None
    missing, differing = ([], []) if pinned_gates else _ladder_state(target)
    conflicts = c1 + c2 + c3 + c4
    conflicts += [f".apipe/pipeline/{n} differs" for n in differing]
    conflicts += [f".claude/agents: {m}" for m in roles["misconfigured"]]
    workflow_changes = workflow is not None and have_workflow != workflow.replace("\r\n", "\n")
    if workflow_changes and have_workflow is not None:
        conflicts.append(".github/workflows/pipeline.yml differs from the generated workflow")
    vendored_new: str | None = None
    if design and manifest_text is not None:
        edited, problem = add_vendored(manifest_text, design_vendored_dirs(dfiles))
        if problem:
            conflicts.append(f".apipe/pipeline.yaml: {problem}")
        elif edited != manifest_text:
            vendored_new = edited

    now = su.station_state(root)
    short = now["commit"][:su.SHORT] if now["commit"] else None

    def record_is_current(skills: dict[str, str]) -> bool:
        return rec is not None and (rec.get("version"), rec.get("commit"), rec.get("channel"),
                                    rec.get("source"), rec.get("skills")) == (
            now["version"], short, now["channel"], now["source"], skills)

    def skill_record(unwritten: set[str]) -> dict[str, str]:
        # a kept folder keeps what was recorded for it; everything written holds the shipped text
        return recorded | {rel: _skill_hash(data) for rel, (data, _) in sfiles.items()
                           if _skill_dir(rel) not in sstate.held and rel not in unwritten}

    planned = [rel for rel, changes in (
        (".claude/settings.json", settings_before != settings or not settings_path.exists()),
        (".mcp.json", mcp_before != mcp or not mcp_path.exists()),
        ("AGENTS.md", agents_before != agents_md),
        (".apipe/pipeline.yaml", vendored_new is not None),
        (".gitattributes", attrs_new != attrs_raw),
        (".gitignore", gitignore_update(target) is not None),
        (".github/pull_request_template.md",
         not (target / ".github" / "pull_request_template.md").exists()),
        (".github/workflows/pipeline.yml", workflow_changes),
        (".apipe/pipeline.yaml.proposed",
         workflow is None and proposal_would_write(target, force=force)),
        (".apipe/station.json", not record_is_current(skill_record(set()))),
    ) if changes]
    planned += [r.rel for r in docs.removals]
    planned += [f"{AGENTS_DIR}/{n.split(':')[0]}.md"
                for k in ("missing", "misconfigured", "removed") for n in roles[k]]
    planned += dmissing + ddiffering
    if missing or differing:
        planned += [f".apipe/pipeline/{n}" for n in vendored_stale(target)]
    if blocked := _preflight(target, planned):
        return refuse(blocked)
    if broken := [c for c in c3 if c.endswith("fix by hand")]:  # --force cannot tell what to take
        for c in broken:
            print(f"apipe install: {c}; nothing was written", file=sys.stderr)
        return 1
    if conflicts and not force:
        print("refusing to overwrite (use --force):", file=sys.stderr)
        for c in conflicts:
            print(f"  conflict: {c}", file=sys.stderr)
        return 1

    if root is not None:
        ensure_venv(root, dry_run)
    verb = "would write" if dry_run else "wrote"
    for before, data, label, path in (
        (settings_before, settings,
         ".claude/settings.json (guard hook, main agent, impeccable hooks)" if hooked
         else ".claude/settings.json (guard hook, main agent)", settings_path),
        (mcp_before, mcp,
         ".mcp.json (apipe, apipe-dev, penpot)" if design else ".mcp.json (apipe, apipe-dev)",
         mcp_path),
    ):
        if before == data and path.exists():
            print(f"unchanged {label}")
            continue
        print(f"{verb} {label}")
        if not dry_run:
            with writes(path.relative_to(target).as_posix()):
                atomic_write(path, _native(_dump(data)))
    if agents_before == agents_md:
        print("unchanged AGENTS.md rules block")
    else:
        print(f"{verb} AGENTS.md rules block")
        if not dry_run:
            with writes("AGENTS.md"):
                atomic_write(target / "AGENTS.md", agents_md.encode("utf-8"))
    status = _remove_migrated(target, docs, writes, dry_run)  # only after AGENTS.md is written
    changed_roles = len(roles["missing"]) + len(roles["misconfigured"]) + len(roles["removed"])
    if changed_roles:
        print(f"{verb} .claude/agents ({changed_roles} roles)")
        if not dry_run:
            with writes(f"{AGENTS_DIR}/"):
                agent_render.init("claude", target, force=True)
    else:
        print("unchanged .claude/agents")
    changed_skills = sstate.missing + sstate.outdated
    unwritten: set[str] = set()
    if changed_skills:
        print(f"{verb} first-party skills: {len(changed_skills)} of {len(sfiles)} files "
              f"in {SKILLS_DIR}/")
        if not dry_run:
            for rel in changed_skills:
                try:
                    atomic_write(target / rel, sfiles[rel][0])
                    writes.done.append(rel)
                except OSError as exc:  # what planning cannot see (a lock, an ACL, a full disk)
                    unwritten.add(rel)
                    print(f"warning: skill file not written: {rel} ({exc}); doctor reports it "
                          "until an install writes it", file=sys.stderr)
    else:
        print("unchanged first-party skills")
    for line in _kept_lines(target, sstate):
        print(line)
    if not design and (note := _design_skill_note(target, root)):
        print(note)
    if design:
        changed = dmissing + ddiffering
        if changed:
            print(f"{verb} design workflow: {len(changed)} of {len(dfiles)} files "
                  f"(designer, impeccable agents, vendored skills)")
            for rel in changed:
                print(f"  {rel}")
            if not dry_run:
                for rel in changed:
                    with writes(rel):
                        dest = target / rel
                        atomic_write(dest, dfiles[rel][0])
                        src = _design_source(root, rel)
                        if src.is_file() and (os.access(src, os.X_OK)
                                              or dfiles[rel][0].startswith(b"#!")):
                            dest.chmod(dest.stat().st_mode | 0o111)
        else:
            print("unchanged design workflow files")
        for line in dnotes:
            print(line)
        if not hooked:
            print(f"warning: design workflow incomplete: {IMPECCABLE_SCRIPT} cannot be used, "
                  "so no impeccable hook is added")
        if manifest_text is None:
            print("note: no .apipe/pipeline.yaml yet; commit the proposed manifest and "
                  "re-run `apipe install claude --design` to list the vendored skill "
                  "dirs under `vendored:`")
        elif vendored_new is not None:
            print(f"{verb} .apipe/pipeline.yaml (vendored: design skill dirs)")
            if not dry_run:
                with writes(".apipe/pipeline.yaml"):
                    raw = manifest_path.read_bytes()
                    out = (vendored_new.replace("\n", "\r\n") if b"\r\n" in raw
                           else vendored_new)
                    atomic_write(manifest_path, out.encode("utf-8"))
        else:
            print("unchanged .apipe/pipeline.yaml vendored list")
        if attrs_new != attrs_raw:
            print(f"{verb} .gitattributes (vendored design skills: -text)")
            if not dry_run:
                # the original bytes stay an unchanged prefix of the new text
                with writes(".gitattributes"):
                    atomic_write(attrs_path, attrs_new.encode("utf-8"))
        else:
            print("unchanged .gitattributes")
    if pinned_gates:
        print("skipped gate ladder: gate_source is release (gate code comes from the "
              "pinned wheel)")
    elif missing or differing:
        print(f"{verb} gate ladder: {len(missing) + len(differing)} files in .apipe/pipeline/")
    else:
        print("unchanged gate ladder (.apipe/pipeline/)")
    if not dry_run:
        if missing or differing:
            with writes(".apipe/pipeline/"):
                vendor_pipeline(target)
        if gitignore_update(target) is not None:
            with writes(".gitignore"):
                ensure_artifacts_gitignored(target)
        if not (target / ".github" / "pull_request_template.md").exists():
            with writes(".github/pull_request_template.md"):
                write_pr_template(target)
    if workflow is not None:
        if _read_text(workflow_path) == workflow.replace("\r\n", "\n"):
            print("unchanged .github/workflows/pipeline.yml")
        else:
            print(f"{verb} .github/workflows/pipeline.yml")
            if not dry_run:
                with writes(".github/workflows/pipeline.yml"):
                    atomic_write(workflow_path, _native(workflow))
    else:
        if not dry_run and proposal_would_write(target, force=force):
            with writes(".apipe/pipeline.yaml.proposed"):
                proposed, written = write_manifest_proposal(target, force=force)
        else:  # nothing to write: only say whether the file was kept
            proposed, written = write_manifest_proposal(target, force=force, dry_run=True)
        if not written:
            print(kept_note(target, proposed, "apipe install claude"))
        else:
            print("would propose .apipe/pipeline.yaml.proposed" if dry_run
                  else "proposed manifest: .apipe/pipeline.yaml.proposed")
        print("next: review it and commit as .apipe/pipeline.yaml, then run "
              "`apipe ci-template --repo .` (or re-run `apipe install claude`)")
    skills = skill_record(unwritten)
    if record_is_current(skills):
        print("unchanged .apipe/station.json")
    else:
        print(f"{verb} .apipe/station.json (station {now['version']})")
        if not dry_run:
            with writes(su.STATION_FILE.as_posix()):
                atomic_write(target / su.STATION_FILE,
                             _native(su.record_text(root, skills=skills)))
    if not dry_run:
        if root is not None:
            print(f"next: set {HOME_VAR} to this agentic-pipeline checkout in the shell profile "
                  f"of every user of the target (the committed files hold no path):\n"
                  f"  export {HOME_VAR}={root}")
        else:
            print("next: this is a release install; the committed hook names the "
                  f"{RELEASE_EXE} executable of this machine, so every user installs "
                  "agentic-pipeline the same way (`uv tool install <wheel>`) and runs "
                  "`apipe install claude --force` to render their own path")
        if not manifest_path.is_file():
            print("next: the `pipeline-init` skill in a Claude Code session asks the open "
                  "settings and writes the manifest")
        if design:
            print("next: export PENPOT_MCP_KEY (never written to a file) and open Penpot "
                  "with File > MCP Server > Connect; see docs/install-claude.md")
        print("next: `apipe install doctor --harness claude --repo .` checks the install")
    if graph:
        _graph_step(target, dry_run)
    else:
        print("skipped graph snapshot (--no-graph)")
    if docs.private_hides:
        print(f"warning: {PRIVATE_MD} does not import AGENTS.md, so Claude Code does not read "
              f"AGENTS.md in this checkout; add a line `@AGENTS.md` to {PRIVATE_MD} (it is "
              "yours: the installer does not edit it)", file=sys.stderr)
    return status


def _graph_step(target: Path, dry_run: bool) -> None:
    """Build the graph snapshot the apipe MCP tools read. A failure only warns."""
    if dry_run:
        print("would build the graph snapshot (`apipe graph build`; the first build takes minutes)")
        return
    print("building the graph snapshot (`apipe graph build`; the first build takes minutes)")
    try:
        build_snapshot(target)
    except Exception as exc:  # not a safety control: the install stands without it
        print(f"warning: graph snapshot not built ({type(exc).__name__}: {exc}); the apipe "
              f"graph tools will report no snapshot. Run `apipe graph build --repo {target}`",
              file=sys.stderr)
    else:
        print("built the graph snapshot")


def _skill_findings(target: Path, root: Path | None) -> tuple[list[str], list[str]]:
    """(findings, notes): shipped skills that are missing or outdated, with the fixing command;
    the user's own skills of a shipped name are only noted."""
    from . import station_update as su
    try:
        state = _skill_state(target, skill_files(root),
                             _recorded_skills(su.read_record(target)))
    except InstallError as exc:
        return [f"skills cannot be checked: {exc}"], []
    fix = f"apipe install claude --repo {target}"
    return ([f"skill file missing: {r}; run `{fix}`" for r in state.missing]
            + [f"skill file outdated: {r}; run `{fix}`" for r in state.outdated],
            _kept_lines(target, state))


def _design_findings(target: Path, root: Path | None, settings: dict[str, Any],
                     mcp: dict[str, Any]) -> tuple[list[str], list[str]]:
    """(findings, notes) on the drift of a design install; nothing at all when `--design`
    was never used."""
    servers = mcp.get("mcpServers") if isinstance(mcp.get("mcpServers"), dict) else {}
    hooks = settings.get("hooks") if isinstance(settings.get("hooks"), dict) else {}
    present = ("penpot" in servers
               # os.path answers False, without raising, for what Windows cannot follow
               or os.path.isfile(target / AGENTS_DIR / "designer.md")
               or os.path.isdir(target / SKILLS_DIR / "impeccable")
               or any(_hook_is_impeccable(e) for lst in hooks.values()
                      if isinstance(lst, list) for e in lst))
    if not present:
        return [], []
    out: list[str] = []
    try:
        files = design_files(root)
    except InstallError as exc:
        return [f"design install present but cannot be checked: {exc}"], []
    missing, differing, notes = _design_file_state(target, files)
    out += [f"design file missing: {r}" for r in missing]
    out += [f"design file differs: {r}" for r in differing]
    if "penpot" not in servers:
        out.append(".mcp.json: mcpServers.penpot missing (design install)")
    elif servers["penpot"] != PENPOT_ENTRY:
        out.append(".mcp.json: mcpServers.penpot differs from the installed form")
    usable = _script_usable(target)
    if not usable:
        gone = (not _design_obstacle(target, IMPECCABLE_SCRIPT)
                and not os.path.lexists(target / IMPECCABLE_SCRIPT))
        again = f"run `apipe install claude --design --repo {target}`"
        out.append(f"design workflow incomplete: {IMPECCABLE_SCRIPT} "
                   f"{'is missing' if gone else 'cannot be used'}, so the impeccable hooks "
                   f"cannot run; {again + ' again' if gone else 'replace that path and ' + again}")
    for event, want in DESIGN_HOOKS.items() if usable else ():
        lst = hooks.get(event)
        if not isinstance(lst, list) or want not in lst:
            out.append(f".claude/settings.json: hooks.{event} impeccable hook missing or differs")
    manifest = _read_text(target / ".apipe" / "pipeline.yaml")
    if manifest is not None:
        have = _manifest_vendored(manifest) or []
        out += [f".apipe/pipeline.yaml: vendored lacks {d}"
                for d in design_vendored_dirs(files) if d not in have]
    attrs = {ln.strip() for ln in (_read_text(target / ".gitattributes") or "").split("\n")}
    out += [f".gitattributes: lacks {d}/** -text"
            for d in design_vendored_dirs(files) if f"{d}/** -text" not in attrs]
    return out, notes


def _decision_enforcer_findings(target: Path) -> list[str]:
    """An accepted decision in the compiled .apipe/decisions.json without enforced_by (#602).

    A target whose json predates the field is told to add it to each record and
    run `apipe decisions index --write`.
    """
    text = _read_text(target / ".apipe" / "decisions.json")
    if text is None:
        return []
    try:
        entries = json.loads(text).get("decisions", {})
    except (ValueError, AttributeError):
        return [".apipe/decisions.json: not valid JSON"]
    return [
        f".apipe/decisions.json: accepted decision '{key}' has no enforced_by; add it to the "
        "record and run `apipe decisions index --write`"
        for key, entry in sorted(entries.items())
        if isinstance(entry, dict) and entry.get("status") == "accepted"
        and not entry.get("enforced_by")
    ]


def _architecture_warnings(target: Path) -> list[str]:
    """`warning:` lines for the manifest's `architecture:` section (#601): a manifest
    error, and each glob that matches no tracked file (an error only in the gate's
    strict mode)."""
    from . import archgate, manifest

    path = target / ".apipe" / "pipeline.yaml"
    if not path.is_file():
        return []
    try:
        spec = manifest.load_validate(path).architecture
    except manifest.ManifestError as exc:
        return [f"warning: .apipe/pipeline.yaml: {e}" for e in exc.errors
                if e.startswith("architecture")]
    if spec is None:
        return []
    files = archgate.tracked_files(target)
    if files is None:
        return ["warning: architecture: git cannot list tracked files, so globs are not checked"]
    return [f"warning: .apipe/pipeline.yaml: {where}: glob {glob!r} matches no tracked file"
            for where, glob in archgate.unmatched_globs(spec, files)]


def _workflow_warnings(target: Path) -> list[str]:
    """A `warning:` when the workflow is not what `apipe ci-template` makes for the manifest.

    Never a finding: a deliberate change, damage and the output of an older station are
    the same differing bytes.
    """
    from . import citemplate, manifest

    path = target / ".apipe" / "pipeline.yaml"
    if not path.is_file():
        return []
    rel = ".github/workflows/pipeline.yml"
    try:
        want = citemplate.generate_workflow(manifest.load_validate(path), target)
        have = _read_text(target / rel)
    except (OSError, ValueError, manifest.ManifestError) as exc:  # InstallError: a ValueError
        return [f"warning: {rel} cannot be compared with the manifest: {exc}"]
    if have == want.replace("\r\n", "\n"):
        return []
    what = "is missing" if have is None else "differs from what the manifest generates"
    return [f"warning: {rel} {what}; if that is not your own change, run "
            f"`apipe ci-template --repo {target}` and commit the workflow"]


# MCP servers the Claude Code client itself provides: never in a target's .mcp.json.
_CLIENT_PROVIDED_MCP = frozenset({"Claude_Browser"})


def _role_mcp_findings(target: Path, servers: dict) -> tuple[list[str], list[str]]:
    """Each `mcp__<server>__<tool>` a role's `tools:` lists must be reachable (#335): its
    server is in .mcp.json and, for the two first-party servers, the tool exists there.

    Returns (findings, notes); a role file that cannot be read is only noted."""
    from . import dev_mcp_tools, mcp_tools

    known = {"apipe": set(mcp_tools.TOOL_NAMES), "apipe-dev": set(dev_mcp_tools.TOOL_NAMES)}
    agents = target / ".claude" / "agents"
    out: list[str] = []
    notes: list[str] = []
    for path in sorted(agents.glob("*.md")) if os.path.isdir(agents) else []:
        try:
            text = _read_text(path) or ""
        except InstallError as exc:
            notes.append(f"note: {exc}; the MCP tools it lists are not checked")
            continue
        lines = text.replace("\r\n", "\n").split("\n")
        if not lines or lines[0].strip() != "---":
            continue
        tools_line = ""
        for ln in lines[1:]:
            if ln.strip() == "---":
                break
            if ln.startswith("tools:"):
                tools_line = ln[len("tools:"):]
                break
        for tool in (t.strip() for t in tools_line.split(",")):
            if not tool.startswith("mcp__"):
                continue
            server, sep, name = tool[len("mcp__"):].partition("__")
            if not sep or not name:
                continue
            if server in _CLIENT_PROVIDED_MCP:
                continue
            if server not in servers:
                out.append(f"agent role {path.stem}: tool {tool} is unreachable: server "
                           f"{server!r} is not in .mcp.json mcpServers")
            elif server in known and name not in known[server]:
                out.append(f"agent role {path.stem}: tool {tool} is unreachable: server "
                           f"{server!r} has no tool {name!r}")
    return out, notes


def _not_migratable(target: Path) -> str:
    """Why `apipe install claude --force` would not migrate the CLAUDE.md files; "" when
    it would."""
    try:
        plan = plan_docs(target, _read_raw(target / "AGENTS.md"), True)
    except InstallError as exc:
        return str(exc)
    return "; ".join(c for c in plan.conflicts if c.endswith("fix by hand"))


def doctor(target: Path, *, root: Path | None = None) -> int:
    """Exit 0 clean, 1 findings, 2 unreadable."""
    target = target.resolve()
    if not target.is_dir():
        print(f"apipe install doctor: {target} is not a directory", file=sys.stderr)
        return 2
    root = root or running_checkout()
    findings: list[str] = []
    gate_notes: list[str] = []
    try:
        settings = _read_json(target / ".claude" / "settings.json")
        local_settings = _read_json(target / ".claude" / "settings.local.json")
        mcp = _read_json(target / ".mcp.json")
        agents_md = _read_text(target / "AGENTS.md")
        _read_text(target / "CLAUDE.md")  # unreadable: exit 2
        hiding = _hiding(target)
        roles = agent_render.validate("claude", target)
    except (InstallError, RenderError) as exc:
        print(f"apipe install doctor: {exc}", file=sys.stderr)
        return 2

    hooks = settings.get("hooks")
    pre = hooks.get("PreToolUse") if isinstance(hooks, dict) else None
    ours = [e for e in pre if _is_our_hook(e)] if isinstance(pre, list) else []
    mode = "checkout"
    guard_like = [e for e in pre if _is_guard_like(e)] if isinstance(pre, list) else []
    if len(guard_like) > 1:
        findings.append(f".claude/settings.json: hooks.PreToolUse has {len(guard_like)} guard "
                        "entries (more than one guard entry); run "
                        "`apipe install claude --force` outside the session")
    for script in (_missing_guard_scripts(pre, target) if isinstance(pre, list) else []):
        findings.append(f".claude/settings.json: a guard entry names a script that does not "
                        f"exist: {script}; run `apipe install claude --force` outside the "
                        "session")
    if not ours:
        findings.append("guard hook entry missing from .claude/settings.json")
    else:
        command = next(h["command"] for h in ours[0]["hooks"]
                       if isinstance(h, dict) and _names_our_guard(str(h.get("command", ""))))
        mode = command_mode(command)
        if not command.endswith(guard_hook.FAIL_CLOSED_TAIL):
            findings.append("guard hook command fails open (a missing uv or a guard crash "
                            "does not block the call); re-run with --force")
        if ours[0].get("matcher") != HOOK_MATCHER:
            findings.append(f"guard hook matcher is outdated (not {HOOK_MATCHER!r}), so the "
                            "guard does not see every tool it judges; run "
                            "`apipe install claude --force` outside the session")
        older = command == previous_hook_command()
        if older:
            update = ("run `apipe install claude`" if ours[0] == _previous_hook_entry()
                      else "re-run with --force: `apipe install claude --force`")
            findings.append(f"guard hook command is an older version; to update it, {update} "
                            "outside the session")
        elif mode == "checkout":
            if " -P " not in command:
                findings.append("guard hook command lacks `python -P`: the target's working "
                                "directory could shadow the guard; re-run with --force")
            if "$APIPE_HOME" not in command or not command.startswith(HOME_PREAMBLE):
                findings.append("guard hook command does not take the checkout from "
                                "$APIPE_HOME (old absolute-path form?); re-run with --force")
        else:
            exe = command_exe(command)
            if exe is None or not Path(exe).is_file():
                findings.append(f"release-mode guard executable no longer exists: {exe}; "
                                "reinstall agentic-pipeline and re-run with --force")
        if not older and command != hook_command(mode):
            findings.append("guard hook command differs from the installed form; "
                            "re-run with --force unless the change is yours")
    for label, data in ((".claude/settings.json", settings),
                        (".claude/settings.local.json", local_settings)):
        env = data.get("env")
        if isinstance(env, dict) and "APIPE_HOME" in env:
            findings.append(f"{label} sets env.APIPE_HOME: it can point the guard at "
                            "a different checkout; remove it")
    home = os.environ.get(HOME_VAR, "")
    if mode == "release":
        pass  # a release install needs no checkout: the hook runs an installed executable
    elif not home:
        findings.append(f"{HOME_VAR} is not set: the guard hook blocks every call and the "
                        "MCP servers cannot start")
    elif not all((Path(home) / rel).is_file() for rel in (GUARD_SOURCE, GUARD_PLUGIN_SOURCE)):
        findings.append(f"{HOME_VAR}={home} is not a agentic-pipeline checkout "
                        f"(no {GUARD_SOURCE} or {GUARD_PLUGIN_SOURCE})")
    elif venv_python(Path(home)) is None:
        findings.append(f"no virtualenv in {HOME_VAR}={home}: the guard hook blocks every "
                        "call; run `uv sync` there")
    for rel in (".claude/settings.json", ".mcp.json"):
        text = _read_text(target / rel) or ""
        old = _ABS_PROJECT_RE.search(text.replace('\\"', '"'))
        if old:
            findings.append(f"{rel} still contains an absolute pipeline path "
                            f"({old.group(1)}); re-run with --force to migrate")
    if mode == "checkout" and shutil.which("uv") is None:
        findings.append("uv is not on PATH: the MCP servers and `uv sync` run through it")
    servers = mcp.get("mcpServers") if isinstance(mcp.get("mcpServers"), dict) else {}
    for name, script in MCP_SERVERS.items():
        if name not in servers:
            findings.append(f".mcp.json: mcpServers.{name} missing")
        elif servers[name] != mcp_entry(script, mode):
            findings.append(f".mcp.json: mcpServers.{name} differs from the installed package")
    role_findings, role_notes = _role_mcp_findings(target, servers)
    findings += role_findings
    gate_notes += role_notes
    perms = settings.get("permissions")
    allow = perms.get("allow") if isinstance(perms, dict) else None
    if not isinstance(allow, list) or APIPE_ALLOW not in allow:
        findings.append(f".claude/settings.json: permissions.allow lacks {APIPE_ALLOW!r}: agents "
                        "are prompted on the first apipe graph/decision call (re-run install)")
    agent = settings.get("agent")
    if agent is None:
        findings.append(f".claude/settings.json: agent is not set: sessions do not start as the "
                        f"{MAIN_AGENT} (re-run install)")
    elif agent != MAIN_AGENT:
        findings.append(f".claude/settings.json: agent is {agent!r}, not {MAIN_AGENT!r} "
                        "(re-run install with --force, or set your own in "
                        ".claude/settings.local.json)")
    for n in roles["missing"]:
        findings.append(f"agent role missing: {n}")
    for n in roles["misconfigured"]:
        findings.append(f"agent role misconfigured: {n}")
    pin, pin_problem = _release_gate_source(target)
    if pin_problem:
        findings.append(f".apipe/pipeline.yaml: {pin_problem}")
    if pin is not None or pin_problem:
        # Release mode: the gate code is the pinned wheel, not this tree. A
        # vendored copy is unused, and its bytes are deliberately not compared.
        if (target / ".apipe" / "pipeline").is_dir():
            gate_notes.append("note: .apipe/pipeline/ is unused (gate_source is release); "
                              "delete it once CI runs the pinned wheel")
    else:
        missing, differing = _ladder_state(target)
        for n in missing:
            findings.append(f"gate ladder file missing: .apipe/pipeline/{n}")
        for n in differing:
            findings.append(f"gate ladder file differs: .apipe/pipeline/{n}")
    if not (target / ".apipe" / "pipeline.yaml").is_file():
        findings.append(".apipe/pipeline.yaml missing (review .apipe/pipeline.yaml.proposed)")
    span, problem = find_rules(agents_md or "")
    if problem:
        findings.append(f"AGENTS.md: {problem}; fix by hand")
    elif span is None:
        findings.append("AGENTS.md rules block missing")
    elif agents_md[span[0]:span[1]] != rules_block(pin is not None):
        findings.append("AGENTS.md rules block differs from this version")
    by_hand = _not_migratable(target)
    if os.path.lexists(target / "CLAUDE.md"):
        findings.append("CLAUDE.md: Claude Code reads AGENTS.md itself; " + (
            f"the installer does not migrate it: {by_hand}" if by_hand else
            f"run `apipe install claude --repo {target}` to migrate it"))
    remedy = {
        ".claude/CLAUDE.md": "add `@../AGENTS.md` to it, or " + (
            f"migrate by hand: {by_hand}" if by_hand else
            f"run `apipe install claude --force --repo {target}` to move it into AGENTS.md"),
        PRIVATE_MD: "add `@AGENTS.md` to it",
    }
    findings += [f"{name}: hides AGENTS.md; {remedy[name]}" for name in hiding]
    skill_findings, skill_notes = _skill_findings(target, root)
    findings += skill_findings
    gate_notes += skill_notes
    if note := _design_skill_note(target, root):
        gate_notes.append(note)
    findings += _decision_enforcer_findings(target)
    from .citemplate import decision_step_findings
    findings += decision_step_findings(target)
    design_findings, design_notes = _design_findings(target, root, settings, mcp)
    findings += design_findings
    gate_notes += design_notes
    from . import station_update as su
    sfind, snotes = su.doctor_lines(target, root)
    findings += sfind
    gate_notes += _architecture_warnings(target)
    gate_notes += _workflow_warnings(target)
    for f in findings:
        print(f"finding: {f}")
    for line in snotes + gate_notes:
        print(line)
    try:
        has_snapshot = snapshot_exists(target)
    except Exception:
        has_snapshot = False
    if not has_snapshot:
        print("note: no graph snapshot: the apipe graph tools report no snapshot until "
              f"`apipe graph build --repo {target}` has run")
    if findings:
        return 1
    print("ok: Claude Code mode is installed")
    return 0


def install_cli_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="apipe install")
    sub = parser.add_subparsers(dest="install_command", required=True)
    p = sub.add_parser("claude", help="install the Claude Code mode into a target repo")
    p.add_argument("--repo", default=".", type=Path)
    p.add_argument("--force", action="store_true",
                   help="overwrite differing content (never your own skill files)")
    p.add_argument("--dry-run", action="store_true", help="print the plan, write nothing")
    p.add_argument("--design", action="store_true",
                   help="also install the design workflow (designer, impeccable, Penpot MCP)")
    p.add_argument("--no-graph", action="store_true",
                   help="do not build the graph snapshot the apipe MCP tools read")
    d = sub.add_parser("doctor", help="check an install")
    d.add_argument("--harness", required=True, choices=("claude",))
    d.add_argument("--repo", default=".", type=Path)
    args = parser.parse_args(argv)
    if args.install_command == "claude":
        return install(args.repo, force=args.force, dry_run=args.dry_run, design=args.design,
                       graph=not args.no_graph)
    return doctor(args.repo)
