"""Claude Code PreToolUse hook: the pipeline-guard rules, plus diff gates on push.

Claude Code sends one JSON object on stdin (``tool_name``, ``tool_input``,
``cwd``). This adapter maps it onto the Hermes plugin's own entry point,
``agentic_pipeline.guard_plugin._on_pre_tool_call``, so the two harnesses enforce one
rule set rather than two copies that drift:

- ``Bash`` / ``PowerShell`` -> the plugin's ``terminal`` rules (default-branch
  push, workspace escape, destructive database names, hand writes to installed
  profile skills).
- ``Write`` / ``Edit`` / ``MultiEdit`` / ``NotebookEdit`` -> the plugin's
  skill-write rule and its guard-configuration rule (G-E).

A ``git push`` additionally runs the cheap diff gates (``secrets``,
``g0-laziness``, ``db-guard``) through the pushed repo's gate source (its
vendored runner, or the pinned release wheel when its manifest says so) against
``origin/<base>...HEAD``, so a push the CI gates would refuse is refused here
first. CI stays authoritative; this only moves the cheapest failures earlier.

Exit 2 blocks the call and shows stderr to the model. The hook fails closed:
an unreadable payload or a rule that raises blocks rather than allows.
``PIPELINE_GUARD_DISABLE=1`` is the plugin's deliberate bypass and is honoured
for both halves.

This is the logic that used to live in a repo-local ``pipeline_guard.py`` hook
script (retired in #484; this repo now runs the installed guard), moved into the package so the hook can start without ``uv run``. It is kept lean
on the common path: the plugin is loaded once per process, the work tree is
found by walking up from the cwd (no ``git`` subprocess); ``git`` runs only
when a push is checked.

Accepted gap: ``workspace_root`` finds the work tree by looking for ``.git`` (a
directory, or a ``gitdir:`` file as in linked worktrees and submodules). It
gives what ``git rev-parse --show-toplevel`` gives for normal repositories,
linked worktrees and subdirectories, but the ``GIT_DIR`` / ``GIT_WORK_TREE``
environment overrides and bare repositories are not honoured.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

RUN_GATE = Path(".apipe") / "pipeline" / "run_gate.py"  # relative to the pushed repo
PUSH_GATES = ("secrets", "g0-laziness", "db-guard")
# Worst case 30 + 20 + 120 + 3 * 240 = 890 s, inside the 1200 s hook timeout in
# .claude/settings.json: a hook that times out does not block the call.
GATE_TIMEOUT_S = 240
SHELL_TOOLS = {"Bash", "PowerShell"}
WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
_GIT_C_PUSH_RE = re.compile(r"""\bgit\s+-C\s+("[^"]+"|'[^']+'|\S+)\s+push\b""")
_LEADING_CD_RE = re.compile(r"""^\s*cd\s+("[^"]+"|'[^']+'|[^\s;&|]+)\s*(?:&&|;)""")

_plugin: Any = None


def _load_plugin() -> Any:
    """The pipeline-guard plugin, loaded once per process."""
    global _plugin
    if _plugin is not None:
        return _plugin
    from agentic_pipeline import guard_plugin

    # The plugin logs each block for Hermes; here stderr already carries it.
    logging.getLogger(guard_plugin.__name__).addHandler(logging.NullHandler())
    _plugin = guard_plugin
    return guard_plugin


def _block(message: str) -> int:
    print(message, file=sys.stderr)
    return 2


def _is_git_marker(path: Path) -> bool:
    """Whether ``path`` (a ``.git`` entry) is one git itself would accept.

    A directory needs a ``HEAD`` file. A file needs a first line
    ``gitdir: <path>`` naming an existing directory (a relative path is taken
    against the file's directory). Anything else is skipped, as git does.
    """
    try:
        if path.is_dir():
            return (path / "HEAD").is_file()
        if not path.is_file():
            return False
        with path.open("rb") as handle:
            first = handle.readline(4096)
        text = first.decode("utf-8", errors="replace").rstrip()
        if not text.startswith("gitdir:"):
            return False
        target = text[len("gitdir:"):].strip()
        if not target:
            return False
        return (path.parent / target).is_dir()
    except (OSError, ValueError):
        return False


def git_toplevel(start: str | Path) -> Path | None:
    """The work tree containing ``start``: the first ancestor with a ``.git``.

    ``None`` when ``start`` is not an existing directory or no ancestor has one.
    No subprocess: only stat calls.
    """
    try:
        here = Path(start).resolve()
    except (OSError, RuntimeError):
        return None
    if not here.is_dir():
        return None
    for candidate in (here, *here.parents):
        if _is_git_marker(candidate / ".git"):
            return candidate
    return None


def guard_directive(tool_name: str, tool_input: dict[str, Any], cwd: str) -> str | None:
    """Return the plugin's block message for this call, or ``None`` to allow."""
    plugin = _load_plugin()
    # The plugin reads its manifest and workspace from this variable. A Claude
    # Code session's workspace is the work tree its cwd belongs to -- not the
    # cwd itself, which may be a subdirectory the plugin would not recognise as
    # a clone (and would then skip the escape rule).
    os.environ.setdefault("HERMES_KANBAN_WORKSPACE", workspace_root(cwd))  # g0:allow:secrets #146 env var name, not a credential
    if tool_name in SHELL_TOOLS:
        directive = plugin._on_pre_tool_call(
            "terminal", {"command": tool_input.get("command")}
        )
    elif tool_name in WRITE_TOOLS:
        path = tool_input.get("file_path") or tool_input.get("notebook_path")
        directive = (plugin._check_profile_skill_write(path=path)
                     or plugin._check_guard_config_write(path=path))
    else:
        return None
    if directive and directive.get("action") == "block":
        return str(directive.get("message") or "pipeline-guard blocked this call")
    return None


DESIGNER_AGENT = "designer"
DESIGNER_DIRS = ("design",)
DESIGNER_FILES = ("PRODUCT.md", "DESIGN.md")


def designer_scope_violation(payload: dict[str, Any], cwd: str) -> str | None:
    """Block a ``designer`` subagent's write outside ``design/``, PRODUCT.md, DESIGN.md.

    Claude Code adds ``agent_type`` (and ``agent_id``) to the hook input of a
    call made inside a subagent; the main session carries neither, so it is not
    restricted here. A missing or non-matching ``agent_type`` is therefore
    "not the designer", never a block.
    """
    if payload.get("agent_type") != DESIGNER_AGENT:
        return None
    if str(payload.get("tool_name") or "") not in WRITE_TOOLS:
        return None
    tool_input = payload.get("tool_input") or {}
    raw = tool_input.get("file_path") or tool_input.get("notebook_path")
    refusal = (f"pipeline-guard: the designer may write only under {', '.join(d + '/' for d in DESIGNER_DIRS)}"
               f" and {', '.join(DESIGNER_FILES)}")
    if not isinstance(raw, str) or not raw:
        return f"{refusal} (no readable path; fail-closed)"
    root = Path(workspace_root(cwd)).resolve()
    target = Path(raw)
    target = (target if target.is_absolute() else Path(cwd) / target).resolve()
    try:
        rel = target.relative_to(root)
    except ValueError:
        return f"{refusal}: {raw} is outside the workspace"
    if rel.parts and rel.parts[0] in DESIGNER_DIRS and len(rel.parts) > 1:
        return None
    if rel.as_posix() in DESIGNER_FILES:
        return None
    return f"{refusal}: {raw} is not allowed"


def workspace_root(cwd: str) -> str:
    """The work tree containing ``cwd``; else ``CLAUDE_PROJECT_DIR``; else ``cwd``."""
    top = git_toplevel(cwd or os.getcwd())
    if top is not None:
        return str(top)
    return os.environ.get("CLAUDE_PROJECT_DIR") or cwd or os.getcwd()


def is_push(command: str) -> bool:
    """True when the line runs ``git ... push`` anywhere (the plugin's parser)."""
    return bool(_load_plugin()._push_invocations(command))


# The only options an all-deletion push may carry; every other option makes the
# push count as sending (so the gates run).
_DELETE_SAFE_OPTIONS = frozenset({"--delete", "-d", "--quiet", "-q", "--verbose", "-v"})


def _is_delete_flag(token: str) -> bool:
    return token in ("--delete", "-d")


_REDIRECT_OP = r"\d*(?:>>?|>&|>\||<|<&|<>|&>>?)"
_REDIRECT_ONLY_RE = re.compile(rf"^{_REDIRECT_OP}$")
_REDIRECT_GLUED_RE = re.compile(rf"^{_REDIRECT_OP}\S+$")


def _redirect_like(arguments: list[str]) -> set[int]:
    """Indexes of ``arguments`` that may be shell redirection syntax.

    The plugin's tokenizers split ``2>&1`` into ``2``, ``>&``, ``1`` and leave
    ``2>``/``>log`` as words, and quote removal makes a literal ``'>'`` look the
    same. So this only *suggests* a redirection: the operator word, its target,
    a glued form (``2>/dev/null``) and a digit directly before an operator.
    """
    found: set[int] = set()
    for index, token in enumerate(arguments):
        following = arguments[index + 1] if index + 1 < len(arguments) else None
        if _REDIRECT_ONLY_RE.match(token):
            found.add(index)
            if following is not None:
                found.add(index + 1)
        elif _REDIRECT_GLUED_RE.match(token):
            found.add(index)
        elif token.isdigit() and following is not None and _REDIRECT_ONLY_RE.match(following):
            found.add(index)
    return found


def pushed_source(command: str, resolves: Callable[[str], bool] | None = None) -> str | None:
    """The local ref a push sends: the first non-deletion refspec's source, else ``HEAD``.

    ``git push origin other:refs/heads/other`` sends ``other``, so that is what
    the gates must diff; a bare name pushes itself; ``HEAD`` falls back to
    ``HEAD``. A deletion (``:dst``, or any refspec under ``--delete``/``-d``)
    sends no commits: ``None`` when every refspec of every push in the command
    is one, and the caller then skips the diff gates (#430). A push with no
    refspec at all is not a deletion.

    Shell redirections after the push (``2>&1``, ``> log``) are ignored when
    ``resolves`` is given: a redirect-like word whose source does not resolve to
    a local object cannot be a pushed ref (git aborts on it), so it is skipped as
    a source candidate. It still counts as sending. Without ``resolves`` every
    word is a ref, as before (#488).
    """
    plugin = _load_plugin()
    invocations = plugin._push_invocations(command)
    sends = not invocations
    source_found: str | None = None
    for arguments in invocations:
        positional, _all = plugin._push_positionals(arguments)
        refspecs = positional[1:]
        like = {arguments[i] for i in _redirect_like(arguments)} if resolves else set()
        deleting = any(_is_delete_flag(token) for token in arguments)
        # Allowlist, not denylist: git accepts abbreviations (`--tag`, `--mir`),
        # so any option not known to be harmless means the push may send refs.
        unknown_option = any(token.startswith("-") and token not in _DELETE_SAFE_OPTIONS
                             for token in arguments)
        if not refspecs or unknown_option:
            sends = True
        for refspec in refspecs:
            if deleting or refspec.removeprefix("+").startswith(":"):
                continue
            sends = True
            source = refspec.removeprefix("+").split(":", 1)[0]
            if refspec in like and resolves is not None and not resolves(source):
                continue
            if source and source != "HEAD" and source_found is None:
                source_found = source
    if not sends:
        return None
    return source_found or "HEAD"


def _local_resolver(directory: str) -> Callable[[str], bool]:
    """True when a name resolves to an object in ``directory``; errors count as yes.

    No ``^{commit}`` peel: a ref to a tree or blob still exists, so it stays a
    ref and the push gate's own commit check refuses it.
    """
    def resolves(name: str) -> bool:
        try:
            proc = subprocess.run(
                ["git", "rev-parse", "--verify", "--quiet", name],
                cwd=directory, capture_output=True, text=True, timeout=30,
                encoding="utf-8", errors="surrogateescape",  # only the exit code is used
            )
        except (OSError, ValueError, subprocess.SubprocessError):
            return True  # cannot tell (or name not encodable): keep it a ref, as before
        return proc.returncode == 0
    return resolves


def _push_base(cwd: str) -> str:
    """The diff base for a push: the plugin's ``push_base`` order (#307)."""
    return _load_plugin().push_base(cwd)


class UnresolvedPushTarget(Exception):
    """The directory a push runs in cannot be read from the command (#326).

    The message is the refusal text (rule G-A): it names the target and says to
    write the path literally. The gates must never fall back to the session cwd
    here, since they would check another repository than the one pushed.
    """

    def __init__(self, target: str, reason: str) -> None:
        self.target = target
        self.reason = reason
        super().__init__(
            f"[G-A] pipeline-guard: refused push: cannot tell which repository it runs in. "
            f"{reason} ({target!r}). The diff gates would check another repository than the "
            "one that is pushed. Write the directory literally, for example "
            "`git -C /absolute/path push ...` or `cd /absolute/path && git push ...` "
            "(a cd in a branch, a loop, a function, after `||`, or behind a command that "
            "can fail must be a literal `cd /path && git push` of its own)."
        )


_UNREAD_RE = re.compile(r"\$|`|%[A-Za-z_][^%\s]*%")
_VAR_RE = re.compile(r"\$\{(\w+)\}|\$env:(\w+)|\$(\w+)", re.IGNORECASE)
_ASSIGN_RE = re.compile(r"^(?:\$(?:env:)?)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.DOTALL)
_APPEND_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\+=")
_DOLLAR_RUN_RE = re.compile(r"(?<!\\)\$[\w{}:]*")
_DOLLAR_RUN_LIMIT = 256
_GLOB_RE =re.compile(r"[*?\[]")
_NAMEREF_FLAG_RE = re.compile(r"^-[A-Za-z]*n[A-Za-z]*$")
_CD_TEXT_RE = re.compile(r"(?<![\w-])(?:cd|chdir|pushd|popd|set-location|sl)(?![\w-])", re.IGNORECASE)
_CD_WORDS = frozenset({"cd", "chdir", "pushd", "set-location", "sl", "push-location"})
_CD_LOST = frozenset({"popd", "pop-location"})
_DECLARERS =frozenset({"export", "declare", "local", "readonly", "typeset"})
_READERS = frozenset({"read", "mapfile", "readarray", "getopts"})  # builtins that set the variables they name
_LET_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*(?:[-+*/%&|^]|<<|>>)?=")
# Words that open or close a compound command; stripped from the front of a segment.
_COMPOUND_WORDS = frozenset({"{", "}", "!", "if", "then", "else", "elif", "fi", "while",
                             "until", "do", "done", "for", "case", "esac", "function",
                             "foreach", "elseif", "switch", "try", "catch", "finally"})
_BLOCK_WORDS = frozenset({"else", "elseif", "switch", "try", "catch", "finally"})
_LITERAL_DOLLAR = "\x00"  # stands for an escaped `\$` while a token is expanded
_UNKNOWN = object()  # a variable assigned something the guard cannot read


def _is_dir(path: Path, spelled: str) -> bool:
    """Whether ``path`` is a directory; a path the file system rejects (too long, a NUL) is a refusal."""
    try:
        return path.is_dir()
    except (OSError, ValueError) as exc:
        raise UnresolvedPushTarget(
            spelled[:200], f"The file system rejects the path ({type(exc).__name__}: {exc})") from exc


_GONE = object()  # a variable that is no longer set (in a layer over the variables below it)


class _Vars:
    """The variables of a place: immutable, so a place is kept without copying them.

    A write makes a new value from the old one plus a small layer of changes;
    the layer is folded into the base when it outgrows the square root of it,
    so n writes cost O(n sqrt n) instead of a copy of everything per place.
    """

    __slots__ = ("base", "layer")

    def __init__(self, base: dict[str, object] | None = None,
                 layer: dict[str, object] | None = None) -> None:
        self.base = base if base is not None else {}
        self.layer = layer if layer is not None else {}

    def get(self, name: str, default: object = None) -> object:
        value = self.layer.get(name, self.base.get(name, default))
        return default if value is _GONE else value

    def __contains__(self, name: str) -> bool:
        return self.get(name, _GONE) is not _GONE

    def __getitem__(self, name: str) -> object:
        return self.get(name)

    def names(self) -> set[str]:
        return {name for name in {*self.base, *self.layer} if name in self}

    def with_layer(self, layer: dict[str, object]) -> _Vars:
        """These variables over ``layer`` (a name set to ``_GONE`` is removed); folded when it is long."""
        if len(layer) > max(16, math.isqrt(len(self.base))):
            return _Vars({k: v for k, v in {**self.base, **layer}.items() if v is not _GONE})
        return _Vars(self.base, layer)

    def set(self, name: str, value: object) -> _Vars:
        return self.with_layer({**self.layer, name: value})

    @staticmethod
    def merge(arms: list[_Vars]) -> _Vars:
        """The variables after branches that ended in ``arms``: a value they disagree on is unknown."""
        first = arms[0]
        if all(arm is first for arm in arms):
            return first
        if all(arm.base is first.base for arm in arms):
            names = {name for arm in arms for name in arm.layer}  # the base is the same for all
            base = first.base
        else:
            names = {name for arm in arms for name in arm.names()}
            base = {}
        layer: dict[str, object] = {}
        for name in names:
            if not any(name in arm for arm in arms):
                value = _GONE
            else:
                values = [arm.get(name, _UNKNOWN) for arm in arms]
                value = values[0] if all(v is values[0] or v == values[0] for v in values)                     else _UNKNOWN
            if (name in base and base[name] is value) or (value is _GONE and name not in base):
                continue
            layer[name] = value
        return _Vars(base).with_layer(layer)


class _Files:
    """Whether a command that may make directories ran earlier in the text (shared by substitutions)."""

    def __init__(self) -> None:
        self.may_make = False
        self.option_env = False  # the text sets a variable that gives a checker options
        self.caches = False  # a checker ran that makes cache directories (``_CACHE_MAKERS``)
        self.missed = ""  # a cd or -C target that is no directory now (#672)
        self.pushed = False  # a push was located in any walk of the text, substitutions and scripts too
        self.concurrent = False  # a `|`, `|&` or `&` came after that miss: later commands may race it


# the checkers on the list below make these directories (black's cache is under ``~/.cache``);
# a later cd or -C to one, or below one, is refused: it may exist by then and it is missing now
_CACHE_MAKERS = frozenset({"pytest", "ruff", "mypy", "flake8", "black"})
_CACHE_DIRECTORIES = frozenset({
    ".pytest_cache", ".ruff_cache", ".mypy_cache", ".hypothesis", "__pycache__", ".cache",
    "Caches"})


def _in_cache_directory(path: Path) -> bool:
    return any(part in _CACHE_DIRECTORIES for part in path.parts)


_NO_DIRECTORIES = frozenset({
    "cd", "chdir", "pushd", "popd", "set-location", "sl", "push-location", "pop-location", "echo",
    "printf", "true", "false", ":", "test", "[", "[[", "export", "declare", "local", "readonly",
    "typeset", "unset", "read", "mapfile", "readarray", "getopts", "let", "set", "shopt", "pwd",
    "ls", "cat", "head", "tail", "wc", "grep", "egrep", "fgrep", "rg", "sort", "uniq", "cut", "tr",
    "basename", "dirname", "realpath", "readlink", "date", "whoami", "hostname", "uname", "exit",
    "return", "break", "continue", "wait", "write-host", "write-output", "get-location",
    # checkers, filters and file tools that make files or caches but not a directory a cd names
    # (`make`, `uv`, `npm` and unknown scripts can make directories: they stay off this list)
    "pytest", "ruff", "mypy", "flake8", "black", "diff", "sed", "tee", "rm", "touch", "sleep",
    "stat", "which", "type", "jq"})
_GIT_NO_DIRECTORIES = frozenset({
    "add", "commit", "status", "diff", "log", "show", "branch", "fetch", "push", "rev-parse",
    "config", "remote", "tag", "ls-files", "describe", "rev-list", "symbolic-ref", "var"})


# A checker makes no directory a cd could name only if every option it gets is one of these: an
# option can name a directory to make (`--basetemp`, `-o cache_dir=`, `--junitxml`, `--cache-dir`)
# or load code (`-p`, `-c`, `--rootdir`). Plain positional arguments are allowed.
_SAFE_OPTIONS = {
    "pytest": re.compile(r"-[qvxs]+|-r[a-zA-Z]+|--tb=[a-z]+|-k|-m|--lf|--ff|--quiet|--verbose"),
    "ruff": re.compile(r"--check|--diff|--fix|-q|--quiet"),
    "mypy": re.compile(r"--strict|-q|--quiet|-v|--verbose"),
    "flake8": re.compile(r"-q|-v|--quiet|--verbose|--count|--statistics"),
    "black": re.compile(r"--check|--diff|-q|--quiet|-v|--verbose"),
}


# Variables that give a checker options (a directory to make) outside its command line. The guard
# does not read the checkers' config files (pytest.ini, pyproject.toml, ...): see docs/install-claude.md.
_OPTION_VARIABLES = frozenset({
    "PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTEST_DEBUG_TEMPROOT", "RUFF_CACHE_DIR",
    "MYPY_CACHE_DIR", "BLACK_CACHE_DIR", "PYTHONPYCACHEPREFIX", "XDG_CACHE_HOME",
    "HYPOTHESIS_STORAGE_DIRECTORY",  # g0:allow:secrets #592 env variable name, not a secret
})
_OPTION_VARIABLE_RE = re.compile(r"^(?:\$env:)?([A-Za-z_][A-Za-z0-9_]*)\+?=")


def _sets_option_variable(segment: list[str]) -> bool:
    """Whether a token of the segment assigns one of ``_OPTION_VARIABLES`` (prefix, export, plain)."""
    for token in segment:
        match = _OPTION_VARIABLE_RE.match(token)
        if match and match.group(1) in _OPTION_VARIABLES:
            return True
    return False


def _only_safe_options(word: str, segment: list[str], index: int, env: bool = False) -> bool:
    safe = _SAFE_OPTIONS.get(word)
    if safe is None:
        return True
    if env or _OPTION_VARIABLES.intersection(os.environ):  # the hook's environment is the command's
        return False
    if _sets_option_variable(segment[:index]):
        return False
    args = segment[index + 1:]
    if any(arg.startswith("@") for arg in args):  # an args file names options the guard cannot see
        return False
    return all(safe.fullmatch(arg) for arg in args if arg.startswith("-"))


def _may_make_directories(segment: list[str], index: int, env: bool = False) -> bool:
    """Whether the command at ``index`` of the segment is one that may make a directory.

    Every command is, but the few on the lists above and the read-only ``git`` and ``gh``
    commands: the guard cannot know what ``git worktree add``, ``cp -r`` or a script does.
    A checker on the list counts only when all its options are plain (``_SAFE_OPTIONS``).
    """
    word = segment[index].lower()
    if word in _NO_DIRECTORIES:
        return not _only_safe_options(word, segment, index, env)
    parser = _parser()
    if parser._is_git_command(segment[index]):
        at = index + 1
        while at < len(segment) and segment[at].startswith("-"):
            at += 2 if segment[at] == "-C" or segment[at] in parser._GIT_OPTIONS_WITH_VALUE else 1
        sub = segment[at] if at < len(segment) else ""
        return not (sub in _GIT_NO_DIRECTORIES or (
            sub == "worktree" and segment[at + 1:at + 2] == ["list"]))
    if word == "gh":
        args = segment[index + 1:index + 3] + ["", ""]
        return not (args[0] in ("issue", "api", "label") or (
            args[0] == "pr" and args[1] != "checkout") or (
            args[0] == "run" and args[1] in ("list", "view", "watch")))
    return True


class _Place(NamedTuple):
    """Where the command is: the directory (``None`` once lost, with the reason) and the variables."""

    cwd: str | None
    lost: str
    variables: _Vars


class _Chain:
    """The ``&&`` / ``||`` chain the walk is in."""

    def __init__(self, entry: _Place, pure: bool = True) -> None:
        self.entry = entry  # the place where the chain began
        self.pure = pure  # every earlier command of the chain is a cd or an assignment
        self.maybe = False  # a cd after a command that can fail
        self.or_seen = False
        self.missed = False  # a cd of the chain went where the guard saw no directory


class _Pipe:
    """The pipeline the walk is in: where it began, and whether a ``|`` was seen."""

    def __init__(self) -> None:
        self.base: _Place | None = None
        self.piped = False


class _Frame:
    """A construct the walk is inside: a subshell, a brace group, an if/loop/case, a function."""

    def __init__(self, kind: str, entry: _Place, outer: tuple[_Chain, _Pipe, _Place]) -> None:
        self.kind = kind
        self.entry = entry
        self.outer = outer  # the chain, pipeline and list start around the construct
        self.arms: list[_Place] = []  # the place at the end of each finished branch
        self.opened = False  # `then` / `do` seen: a bash block, not a PowerShell `{ }` block
        self.has_else = False
        self.cond_end: _Place | None = None  # the place where the condition ended
        self.loop = False  # the body runs again: a push in it may see a later cd of the body
        self.log_start = 0  # how many pushes were found before the construct
        self.name = ""  # the name of a function
        self.relative_start = 0  # how many relative cds ran before the construct


_CLOSERS = {")": ("subshell",), "}": ("brace", "function", "block"), "fi": ("if",),
            "done": ("loop",), "esac": ("case",)}
_OPENED_KINDS = {"(": "subshell", "if": "if", "while": "loop", "until": "loop", "for": "loop",
                 "foreach": "loop", "case": "case"}
_KIND_NAMES = {"if": "an if", "loop": "a loop", "case": "a case",
               "function": "a function body", "block": "a block"}


class _Walk:
    """The directory and variables of a command line, followed through its structure.

    The directory is known unless a ``cd`` ran in a place where it may or may
    not have run, or its effect cannot be read: after ``||``, after ``&&`` behind
    a command that can fail, in a branch of an if/for/while/case/function, or to
    a target the guard cannot read. A ``cd`` in ``( )``, a pipe element or a
    background command ends with it. A push inherits the directory of the place
    it stands in.
    """

    def __init__(self, command: str, cwd: str) -> None:
        self.command = command
        self.ticks = _UNESCAPED_TICK_RE.search(command) is not None  # a backquote that is no `\``
        self.cwd: str | None = cwd
        self.lost = ""  # why cwd is unknown
        self.variables = _Vars()
        self.nameref = False  # `declare -n` made variables aliases of each other
        self.frames: list[_Frame] = []
        self.list_base = self.snapshot()  # place where the current list began (for `&`)
        self.pipe = _Pipe()
        self.chain = _Chain(self.list_base)
        self.files = _Files()  # what earlier commands may have done to the file system
        self.brace = ""  # what the next `{` opens: "function" or a PowerShell "block"
        self._between_quotes: set[str] | None = None  # the text between each two single quotes
        self._dollar_prefixes: set[str] | None = None  # what an unescaped `$` is followed by
        self.for_next = False
        self.empty_paren = False
        self.negated = False
        self.ps_ready = False
        self.relative_cds = 0  # cds to a path relative to the directory they run in
        self.push_log: list[str] = []  # the directory of every push found so far
        self.last_word = ""  # the first word of the last command: the name of a function that follows
        self.pushing: dict[str, str | None] = {}  # functions with a push in the body: where they were defined

    def fork(self, command: str) -> _Walk:
        """A walk of the script text ``command`` (``bash -c "..."``) from the place here."""
        child = _Walk(command, self.cwd or "")
        child.cwd, child.lost = self.cwd, self.lost
        child.variables, child.nameref = self.variables, self.nameref
        child.pushing = dict(self.pushing)
        child.files = self.files  # the file system is shared
        child.list_base = child.snapshot()
        child.chain = _Chain(child.list_base)
        return child

    def snapshot(self) -> _Place:
        return _Place(self.cwd, self.lost, self.variables)

    def restore(self, place: _Place) -> None:
        self.cwd, self.lost, self.variables = place.cwd, place.lost, place.variables

    def setvar(self, name: str, value: object) -> None:
        self.variables = self.variables.set(name, value)

    def lose(self, reason: str) -> None:
        self.cwd, self.lost = None, reason
        self.setvar("OLDPWD", _UNKNOWN)  # `cd -` would go to a directory nobody knows

    def begin(self) -> None:
        if self.pipe.base is None:
            self.pipe.base = self.snapshot()
        self.empty_paren = self.ps_ready = False
        self._clear_function()

    def _clear_function(self) -> None:
        if self.brace == "function":
            self.brace = ""

    def leave_pipe(self, *, only_piped: bool = True) -> None:
        """The pipeline ends: its elements ran in subshells, so their cds are gone."""
        if self.pipe.base is not None and (self.pipe.piped or not only_piped):
            self.restore(self.pipe.base)

    def end_chain(self) -> None:
        chain = self.chain
        if chain.maybe and self.cwd is not None and self.cwd != chain.entry.cwd:
            self.lose("a cd after `&&` that may not have run (behind a command that can fail)")
        self.chain = _Chain(self.snapshot())

    def merge(self, arms: list[_Place], kind: str) -> None:
        """The place after a construct whose branches ended in ``arms``."""
        self.variables = _Vars.merge([arm.variables for arm in arms])
        if len({arm.cwd for arm in arms}) > 1:
            self.lose(f"a cd inside {kind} (it may or may not have run)")
        else:
            self.cwd, self.lost = arms[0].cwd, arms[0].lost
            if self.cwd is None:
                self.setvar("OLDPWD", _UNKNOWN)

    def close(self, frame: _Frame) -> None:
        if frame.loop and self.cwd != frame.entry.cwd and self.push_log[frame.log_start:] and (
                self.relative_cds > frame.relative_start
                or any(d != self.cwd for d in self.push_log[frame.log_start:])):
            raise UnresolvedPushTarget(
                "a cd inside a loop", "A push in a loop runs again after the cd that ends the "
                "loop body, so it may run in another directory than the first round")
        arms = [*frame.arms, self.snapshot()]
        if not (frame.kind == "if" and frame.has_else):
            arms.append(frame.entry)  # the branch that did not run
        self.merge(arms, _KIND_NAMES[frame.kind])

    def pop(self, *kinds: str) -> _Frame | None:
        if self.frames and self.frames[-1].kind in kinds:
            return self.frames.pop()
        return None

    def end_list(self, word: str) -> None:
        """The pipeline, the background command and the chain of this list end here."""
        self.leave_pipe()
        self.pipe = _Pipe()
        if word == "&":
            self.restore(self.list_base)
        self.end_chain()

    def start_list(self, pure: bool = True) -> None:
        self.list_base = self.snapshot()
        self.chain = _Chain(self.list_base, pure)

    def open(self, word: str, ready: bool) -> None:
        """A construct starts: its commands form lists of their own."""
        function_next = self.brace == "function"
        self._clear_function()
        top = self.frames[-1] if self.frames else None
        if self.pipe.base is None:
            self.pipe.base = self.snapshot()  # the construct may be the first element of a pipe
        outer = (self.chain, self.pipe, self.list_base)
        kind = _OPENED_KINDS.get(word, "brace")
        if word == "{":
            if function_next:
                kind = "function"
            elif self.brace == "block":
                kind = "block"
            elif ready and top is not None and top.kind in ("if", "loop") and not top.opened:
                kind = "block"  # a PowerShell `if (..) {`: the block is the branch
                self.frames.pop()
                outer = top.outer
            self.brace = ""
        frame = _Frame(kind, self.snapshot(), outer)
        frame.loop = kind == "loop" or (kind == "block" and top is not None
                                        and top.kind == "loop" and not top.opened)
        frame.log_start = len(self.push_log)
        frame.name = self.last_word
        frame.relative_start = self.relative_cds
        self.frames.append(frame)
        self.empty_paren = word == "("
        self.for_next = self.for_next or word in ("for", "foreach")
        self.pipe = _Pipe()
        self.start_list()

    def close_construct(self, word: str) -> None:
        """``)``, ``}``, ``fi``, ``done``, ``esac``: the construct ends; the place merges."""
        self.end_list(word)
        frame = self.pop(*_CLOSERS[word])
        if frame is None:  # a case pattern's `)`, or a stray closer
            self.start_list()
            return
        if frame.kind == "subshell":
            self.restore(frame.entry)
            top = self.frames[-1] if self.frames else None
            # PowerShell `if (..) {`: the `)` closes the condition, a `{` follows at once
            self.ps_ready = top is not None and top.kind in ("if", "loop") and not top.opened
            if self.empty_paren:  # `name ( )` opens a function body
                self.brace = "function"
            else:
                self._clear_function()
        elif frame.kind != "brace":
            if frame.kind == "function" and len(self.push_log) > frame.log_start:
                self.pushing[frame.name] = frame.entry.cwd  # its push runs where it is called
            self.close(frame)
        moved = self.cwd is not None and self.cwd != frame.entry.cwd
        self.chain, self.pipe, self.list_base = frame.outer
        if moved and self.chain.or_seen:
            self.lose("a cd after `||`, which may not have run")
        elif moved and not self.chain.pure:
            self.chain.maybe = True
        self.chain.pure = False  # a compound command is not a bare cd or assignment

    def op(self, token: str) -> None:
        """A separator or compound word between commands."""
        word = token.lower()
        if word in ("|", "|&", "&") and self.files.missed:
            self.files.concurrent = True  # what follows runs at the same time as the missed cd (#672)
        ready, self.ps_ready = self.ps_ready, False
        if word == "!":
            self.negated = True  # `! cmd` succeeds when cmd fails: what `&&` runs next flips
            return
        if word in ("&&", "||"):
            self.leave_pipe()
            self.pipe = _Pipe()
            if word == "||":
                if self.chain.maybe:
                    self.end_chain()
                self.chain.pure, self.chain.or_seen = False, True
            return
        if word in ("|", "|&"):
            self.leave_pipe(only_piped=False)
            self.pipe.piped, self.chain.pure = True, False
            return
        if word in ("(", "{", "if", "while", "until", "for", "foreach", "case"):
            self.open(word, ready)
            return
        if word in (")", "}", "fi", "done", "esac"):
            self.close_construct(word)
            return
        self.end_list(word)
        self._clear_function()
        top = self.frames[-1] if self.frames else None
        if word == "function":
            self.brace = "function"
        elif word in ("then", "do"):
            if top is not None:
                top.opened = True
                top.cond_end = self.snapshot()  # where the condition ended, if it succeeded
        elif word in ("else", "elif", ";;", ";&") and top is not None \
                and top.kind == ("case" if word[0] == ";" else "if"):
            top.arms.append(self.snapshot())  # this branch ends; the next starts where the construct began
            self.restore(top.entry)
            top.has_else = top.has_else or word == "else"
            if top.cond_end is not None and top.cond_end.cwd != top.entry.cwd:
                # `if cd a; then ..; else ..`: the cd ran before the condition failed
                self.lose("a cd in an if condition (the next branch may start in it)")
            top.cond_end = None
        elif word in _BLOCK_WORDS:
            self.brace = "block"  # PowerShell: the `{ }` that follows is a branch
        self.start_list()

    def single_quoted(self, token: str) -> bool:
        """Whether ``'token'`` is in the command text; one scan of the text, then a lookup."""
        if "'" in token:
            return f"'{token}'" in self.command
        if self._between_quotes is None:
            quotes = [i for i, char in enumerate(self.command) if char == "'"]
            self._between_quotes = {self.command[a + 1:b] for a, b in zip(quotes, quotes[1:])}
        return token in self._between_quotes

    def _written_unescaped(self, text: str) -> bool:
        """Whether ``text`` (``$name``, ``${name}``, ``$env:name``) is in the command text, not behind a backslash."""
        if len(text) > _DOLLAR_RUN_LIMIT:
            return re.search(r"(?<!\\)" + re.escape(text), self.command) is not None
        if self._dollar_prefixes is None:
            prefixes: set[str] = set()
            for found in _DOLLAR_RUN_RE.finditer(self.command):
                run = found.group(0)[:_DOLLAR_RUN_LIMIT]
                prefixes.update(run[:end] for end in range(1, len(run) + 1))
            self._dollar_prefixes = prefixes
        return text in self._dollar_prefixes

    def expand(self, token: str) -> str:
        """``token`` with ``$HOME``, ``~``, ``$PWD`` and assigned literals replaced."""
        if ("$" in token or "`" in token) and self.single_quoted(token):
            return token  # single-quoted in the command text: the shell does not expand it

        def replace(match: re.Match[str]) -> str:
            if not self._written_unescaped(match.group(0)):
                return match.group(0).replace("$", _LITERAL_DOLLAR)  # only ever written `\$d`
            if self.nameref:
                raise UnresolvedPushTarget(
                    token, "`declare -n` makes variables aliases of each other (declare -n)")
            name = next(group for group in match.groups() if group)
            if name == "HOME":
                return self._home(token)
            if name == "PWD" and "PWD" not in self.variables and self.cwd is not None:
                return self.cwd
            value = self.variables.get(name, _UNKNOWN)
            if value is _UNKNOWN:
                raise UnresolvedPushTarget(token, "The target holds a variable the guard cannot read")
            return str(value)

        expanded = _VAR_RE.sub(replace, token)
        if _UNREAD_RE.search(expanded):
            raise UnresolvedPushTarget(
                token, "The target holds a variable or command substitution the guard cannot read")
        return expanded.replace(_LITERAL_DOLLAR, "$")

    def _home(self, token: str) -> str:
        if "HOME" not in self.variables:
            return os.path.expanduser("~")
        value = self.variables["HOME"]
        if value is _UNKNOWN:
            raise UnresolvedPushTarget(token, "HOME was reassigned to something the guard cannot read")
        return str(value)

    def step(self, token: str) -> tuple[str | None, bool]:
        """The directory ``token`` names from the current one (``None`` if it is no directory),
        and whether the target was relative to the current directory."""
        target, relative = self.locate(token)
        exists = _is_dir(target, token)
        if _GLOB_RE.search(token) and not exists:
            raise UnresolvedPushTarget(token, "The target holds a glob the guard cannot expand")
        if not exists and self.files.may_make:
            raise UnresolvedPushTarget(
                token, "The directory does not exist now, and an earlier command may have made it "
                       "(mkdir, git worktree add, git clone, cp, tar, ...). The guard cannot know "
                       "which: run that command first, then push in a separate command")
        if not exists and self.files.caches and _in_cache_directory(target):
            raise UnresolvedPushTarget(
                token, "The directory does not exist now, and an earlier checker (pytest, ruff, "
                       "mypy, flake8, black) may have made it as a cache directory. Run the "
                       "checker first, then push in a separate command")
        if not exists:
            self.files.missed = self.files.missed or token
        return (str(target) if exists else None), relative

    def locate(self, token: str) -> tuple[Path, bool]:
        """The path ``token`` names from the current directory, and whether it was relative."""
        expanded = self.expand(token)
        if expanded == "~" or expanded.startswith(("~/", "~\\")):
            expanded = self._home(token) + expanded[1:]
        spelled = _load_plugin()._msys_drive_path(expanded, os.name == "nt")
        target = Path(os.path.expanduser(spelled))
        relative = not target.is_absolute()
        if relative:
            if self.cwd is None:
                raise UnresolvedPushTarget(
                    token, f"The directory before it is unknown ({self.lost})")
            target = Path(self.cwd) / target
        return target, relative

    def assign(self, name: str, value: str) -> None:
        if self.chain.or_seen or not self.chain.pure:  # behind a command that can fail: may not have run
            self.setvar(name, _UNKNOWN)
            return
        try:
            self.setvar(name, self.expand(value))
        except UnresolvedPushTarget:
            self.setvar(name, _UNKNOWN)

    def change_directory(self, words: list[str], cdpath: bool = False) -> None:
        certain = self._change_directory(words, cdpath)
        if not certain:
            self.chain.missed = True  # a later cd of this chain may start from another place
        if self.negated:  # `! cd a`: the status is the opposite of what the chain reads
            self.lose("a cd behind `!`")
        elif self.chain.or_seen:  # `x || cd a`: it ran only if x failed
            self.lose("a cd after `||`, which may not have run")
        elif not self.chain.pure:  # `x && cd a`: settled when the chain ends
            self.chain.maybe = True
        if not certain:  # it may have failed: the `&&` commands after it did not run then
            self.chain.pure = False

    def _change_directory(self, words: list[str], cdpath: bool) -> bool:
        """Apply a cd; False when it failed or may have failed, True when it surely ran."""
        target: str | None = None
        index = 0
        while index < len(words):
            word = words[index]
            if word.lower() in ("-path", "-literalpath") and index + 1 < len(words):
                target = words[index + 1]
                break
            if word.startswith("-") and word != "-":
                index += 1
                continue
            target = word
            break
        if target is None:
            target = "~"
        if target == "-":
            before = self.variables.get("OLDPWD", _UNKNOWN)
            if before is _UNKNOWN or not _is_dir(Path(str(before)), target):
                self.lose("cd -")  # without a previous directory it fails, else it goes to an unknown one
                return False
            self._moved(str(before))
            return True
        if (cdpath or "CDPATH" in self.variables) and not (target.startswith(("./", "../", "~")) or Path(target).is_absolute()):
            self.lose(f"cd {target} with CDPATH set")
            return False
        try:
            step, relative = self.step(target)
        except UnresolvedPushTarget as exc:
            self.lose(f"cd {target} ({exc.reason})")
            return False
        if step is None:
            return False
        if self.chain.missed and relative:
            # an earlier cd of this chain went to a directory that may exist when it runs
            self.lose(f"cd {target} after a cd to a directory that does not exist")
            return False
        self.relative_cds += relative
        self._moved(step)
        return True

    def _moved(self, directory: str) -> None:
        self.setvar("OLDPWD", self.cwd if self.cwd is not None else _UNKNOWN)
        self.setvar("PWD", _GONE)
        self.cwd = directory


def _parser() -> Any:
    """The plugin module itself, for its parser; unaffected by a stubbed ``_load_plugin``."""
    from agentic_pipeline import guard_plugin

    return guard_plugin


def _sequence(command: str) -> list[str | list[str]] | None:
    """The commands (word lists) and the separators between them, in order; ``None`` if it will not tokenize.

    Uses the plugin's lexer (quotes, comments, continuations, heredocs).
    Redirections and their targets are dropped; the separators (``&&``, ``||``,
    ``|``, ``;``, ``&``, ``(``, ``)``, newline) stay as strings.
    """
    parser = _parser()
    # The bodies go first: a body line that ends in a backquote or a backslash would otherwise be
    # joined with its terminator, and the rest of the text would be read as part of the body.
    text = parser._shorten_long_words(parser._join_continuations(
        _strip_heredoc_bodies(command)))
    for escapes in ((False, True) if os.name == "nt" else (True,)):
        lines = parser._logical_lines(text, escapes)
        if lines is None:
            continue
        try:
            tokens = [token for line in lines
                      for token in (*parser._split_line(line, escapes), "\n")]
        except ValueError:
            continue
        flat: list[str] = []
        for raw in tokens:
            # The lexer glues a run of punctuation (`);`, `&&(`) into one token.
            flat.extend(_OPERATOR_RE.findall(raw) if _PUNCTUATION_ONLY_RE.match(raw) else [raw])
        if _UNESCAPED_TICK_RE.search(text) and not _TICK_IN_QUOTES_RE.search(text):
            flat = _join_backticks(flat)
        sequence: list[str | list[str]] = []
        current: list[str] = []
        substitution = 0  # parenthesis depth inside `$( ... )`, whose commands run in a subshell
        inner: list[str] | None = None  # the words of that `$( ... )`, kept to be walked on their own
        redirect = False  # the last operator was a redirection: its target is no command
        for position, token in enumerate(flat):
            following = flat[position + 1] if position + 1 < len(flat) else ""
            if substitution:
                substitution += (token == "(") - (token == ")")
                if inner is not None and substitution:
                    inner.append(token)
                elif inner is not None:
                    current[-1] += "(" + _joined(inner) + ")"
                    inner = None
            elif token in _REDIRECTS or (token == "&" and following in (">", ">>")):
                redirect = True  # `>`, `2>&1`, `&>`, `<<EOF`: part of a command, not a separator
            elif redirect and token in ("&", "|"):
                continue  # the second half of `>&` / `>|`
            elif redirect and token == "(":
                substitution, redirect = 1, False  # process substitution `<( ... )`
            elif redirect and token not in parser._SHELL_SEPARATORS:
                redirect = False  # the redirection target
            elif token == "(" and current and current[-1].endswith("$"):
                substitution, inner = 1, []
            elif token in parser._SHELL_SEPARATORS:
                redirect = False
                if current:
                    sequence.append(current)
                    current = []
                sequence.append(token)
            else:
                current.append(token)
        if current:
            sequence.append(current)
        return sequence
    return None


_REDIRECTS = frozenset({"<", ">", "<<", ">>", "<<<"})
_NEEDS_QUOTES_RE = re.compile(r"""[\s;&|()<>'"\\]""")
_UNESCAPED_TICK_RE = re.compile(r"(?<!\\)`")
_TICK_IN_QUOTES_RE =re.compile(r"'[^'`]*`[^']*'")  # a backquote inside single quotes is no substitution


def _joined(words: list[str]) -> str:
    """The text of the words of a substitution, as the lexer split them, to be lexed again."""
    parts: list[str] = []
    for word in words:
        if word != "\n" and not _OPERATOR_RE.fullmatch(word) and _NEEDS_QUOTES_RE.search(word):
            word = '"' + word.replace("\\", "\\\\").replace('"', '\\"') + '"'
        if word == "(" and parts and parts[-1].endswith("$"):
            parts[-1] += word  # `$(` of a substitution inside it
        else:
            parts.append(word)
    return " ".join(parts)


def _join_backticks(words: list[str]) -> list[str]:
    """The words with each pair of backquotes (and what is between them) made one word."""
    joined: list[str] = []
    index = 0
    while index < len(words):
        word = words[index]
        closing = None
        if word.count("`") % 2:
            closing = next((k for k in range(index + 1, len(words)) if words[k].count("`") % 2), None)
        if closing is None:
            joined.append(word)
            index += 1
        else:
            joined.append(_joined(words[index:closing + 1]))
            index = closing + 1
    return joined


_SIMPLE_PART_RE = re.compile(r"\s*(?:;|&&|\|\||\||&)\s*")
_INNERMOST_SUBSTITUTION_RE = re.compile(r"\$\(([^()`]*)\)")
_NOT_SIMPLE_RE =re.compile(r"[`()<>{}\\\n]")


def _inert(script: str) -> bool:
    """Whether a substitution can neither push nor make a directory: simple commands off the lists.

    Walking it would find nothing and change nothing outside its subshell, so a command with
    thousands of ``$(date)`` is not lexed thousands of times.
    """
    if "push" in script:
        return False
    while (inner := _INNERMOST_SUBSTITUTION_RE.search(script)) is not None:
        if not _inert(inner.group(1)):
            return False
        script = script[:inner.start()] + "x" + script[inner.end():]
    if _NOT_SIMPLE_RE.search(script):
        return False
    for part in _SIMPLE_PART_RE.split(script):
        words = part.split()
        if words and ("=" in words[0] or _may_make_directories(words, 0)):
            return False
    return True


def _substitutions(token: str) -> list[str]:
    """The text inside each ``$( ... )`` and each pair of backquotes of ``token``."""
    found: list[str] = []
    index = 0
    while index < len(token):
        if token.startswith("$(", index):
            depth, end = 1, index + 2
            while end < len(token) and depth:
                depth += (token[end] == "(") - (token[end] == ")")
                end += 1
            if depth:
                break
            found.append(token[index + 2:end - 1])
            index = end
        elif token[index] == "`" and (end := token.find("`", index + 1)) >= 0:
            found.append(token[index + 1:end])
            index = end + 1
        else:
            index += 1
    return found


_PUNCTUATION_ONLY_RE = re.compile(r"^[();<>|&]+$")
_OPERATOR_RE = re.compile(r"&&|\|\||\|&|;;|;&|<<<|<<|>>|[();<>|&]")


def _assignment(segment: list[str]) -> tuple[str, str | None] | None:
    """A PowerShell ``$W = "x"`` / ``$env:W = "x"`` as ``(name, value)``; value ``None`` if unreadable."""
    first = segment[0]
    if not first.startswith("$"):
        return None
    if "=" in first:
        name, _, value = first[1:].partition("=")
        readable = len(segment) == 1
    elif len(segment) >= 2 and segment[1] == "=":
        name, value = first[1:], segment[2] if len(segment) >= 3 else ""
        readable = len(segment) == 3
    else:
        return None
    name = name.removeprefix("env:")
    if not re.fullmatch(r"[A-Za-z_]\w*", name):
        return None
    return name, value if readable else None


def _push_arguments_of(segment: list[str]) -> tuple[list[str], int] | None:
    """The ``-C`` values of ``git ... push`` in a segment, and where ``git`` is."""
    parser = _parser()
    for start, word in enumerate(segment):
        if not parser._is_git_command(word):
            continue
        values: list[str] = []
        index = start + 1
        while index < len(segment):
            token = segment[index]
            if token == "-C":
                if index + 1 >= len(segment):
                    break
                values.append(segment[index + 1])
                index += 2
            elif token in parser._GIT_OPTIONS_WITH_VALUE:
                index += 2
            elif token.startswith("-"):
                index += 1
            else:
                break
        if index < len(segment) and segment[index] == "push":
            return values, start
    return None


def _walk_pushes(command: str, state: _Walk, depth: int = 0) -> list[str]:
    """The directory of every ``git push`` in the command, followed through cd and variables."""
    sequence = _sequence(command)
    if sequence is None:
        return []
    found: list[str] = []
    for item in sequence:
        if isinstance(item, str):
            state.op(item)
            continue
        segment = item
        named_function = False
        while segment and segment[0].lower() in _COMPOUND_WORDS:
            state.op(segment[0])
            named_function = segment[0].lower() == "function"
            segment = segment[1:]
        if not segment:
            continue
        state.last_word = segment[0]
        state.begin()
        if named_function:  # `function f {`: the `{` after the name opens the body
            state.brace = "function"
            if segment[1:2] == ["{"]:
                state.op("{")
                segment = segment[2:]
                if not segment:
                    continue
        if state.for_next:  # `for b in ...`: the loop variable changes every round
            state.for_next = False
            state.setvar(segment[0].lstrip("$"), _UNKNOWN)
        bare = _walk_command(segment, state, found, depth) and not state.negated
        state.negated = False
        if not bare:
            state.chain.pure = False
    return found


def _walk_command(segment: list[str], state: _Walk, found: list[str], depth: int) -> bool:
    """Apply one command to the state; True when it is only a cd or an assignment."""
    if depth < 3:  # a substitution runs first, in a subshell that starts where the command is
        for token in segment:
            if ("$(" in token or (state.ticks and "`" in token)) and not state.single_quoted(token):
                for script in _substitutions(token):
                    if _inert(script) and not state.files.option_env:
                        continue
                    pushes = _walk_pushes(script, state.fork(script), depth + 1)
                    found.extend(pushes)
                    state.push_log.extend(pushes)
    if _sets_option_variable(segment):  # set earlier in the text, exported or not
        state.files.option_env = True
    powershell = _assignment(segment)
    if powershell is not None:
        name, value = powershell
        if value is None:
            state.setvar(name, _UNKNOWN)
        else:
            state.assign(name, value)
        return True
    while segment:  # `d+=x`: the old value is gone
        appended = _APPEND_RE.match(segment[0])
        if not appended:
            break
        state.setvar(appended.group(1), _UNKNOWN)
        segment = segment[1:]
    if not segment:
        return True
    index = _parser()._command_index(segment)
    if index >= len(segment):  # only assignments: `W=/path`
        for token in segment:
            match = _ASSIGN_RE.match(token)
            if match:
                state.assign(match.group(1), match.group(2))
        return True
    cdpath = False
    for token in segment[:index]:  # `W=`pick x` cmd`: the old value is gone either way
        match = _ASSIGN_RE.match(token)
        if match and "`" in match.group(2):
            state.setvar(match.group(1), _UNKNOWN)
        cdpath = cdpath or token.startswith("CDPATH=")
    if index + 1 < len(segment) and segment[index].lower() == "builtin":
        index += 1  # `builtin cd a` is `cd a`
    word = segment[index].lower()
    rest = segment[index + 1:]
    bare = False
    if word in state.pushing and state.cwd != state.pushing[word]:
        raise UnresolvedPushTarget(
            word, "A function with a push in its body is called in another directory than "
                  "the one it was defined in")
    if word in _DECLARERS:
        bare = True
        # `local` fails outside a function, and `local D` empties D: neither leaves a value to read
        local_here = word == "local" and any(frame.kind == "function" for frame in state.frames)
        for token in rest:
            match = _ASSIGN_RE.match(token)
            if match and (word != "local" or local_here):
                state.assign(match.group(1), match.group(2))
            elif word == "local" and not token.startswith("-"):
                state.setvar(token.partition("=")[0], _UNKNOWN)
        if any(_NAMEREF_FLAG_RE.match(token) for token in rest):
            state.nameref = True
    elif word in _READERS:  # `read D`, `mapfile D`, `getopts spec D`: D is whatever came in
        names = [token for token in rest if not token.startswith("-")]
        for name in names or ["REPLY"]:
            state.setvar(name, _UNKNOWN)
    elif word == "printf" and "-v" in rest[:-1]:  # `printf -v D ...`
        state.setvar(rest[rest.index("-v") + 1], _UNKNOWN)
    elif word == "let":  # `let D=1`, `let "D+=1"`
        for token in rest:
            match = _LET_RE.match(token)
            if match:
                state.setvar(match.group(1), _UNKNOWN)
    elif word in _CD_WORDS:
        bare = True
        state.change_directory(rest, cdpath)
    elif word in _CD_LOST:
        state.lose(word)
    elif word == "unset":
        for token in rest:
            if not token.startswith("-"):
                state.setvar(token, _UNKNOWN)  # `cd $d` would go home, not where d was
    elif word == "eval" and any(_CD_TEXT_RE.search(token) for token in rest):
        state.lose("eval with a cd")
    pushed = _push_arguments_of(segment)
    if pushed is not None:
        if any(token == "-C" or token.startswith("--chdir") for token in segment[:pushed[1]]):
            raise UnresolvedPushTarget("env -C", "`env -C` runs the push in another directory")
        found.append(_push_location(pushed[0], state))
        state.push_log.append(found[-1])
        state.files.pushed = True
    if _may_make_directories(segment, index, state.files.option_env):
        if state.files.concurrent and state.files.missed and state.files.pushed:
            raise UnresolvedPushTarget(
                state.files.missed, "The directory does not exist now, and a command that runs at "
                "the same time (a later pipe stage or a background command) may have made it "
                "(mkdir, git worktree add, git clone, cp, tar, ...). Run that command first, "
                "then push in a separate command")
        state.files.may_make = True
    if segment[index].lower() in _CACHE_MAKERS:
        state.files.caches = True
    if depth < 3:
        for previous, token in zip(segment, segment[1:]):
            if previous in _parser()._SCRIPT_FLAGS and "git" in token and "push" in token:
                found.extend(_walk_pushes(token, state.fork(token), depth + 1))
    return bare


def _push_location(c_values: list[str], state: _Walk) -> str:
    """Where a push runs: the current directory, moved by each ``git -C`` in turn."""
    here = state.cwd
    saved = state.cwd
    for value in c_values:
        if not value:
            continue
        step, _ = state.step(value)
        if step is not None:
            here = state.cwd = step
    state.cwd = saved
    if here is None:
        raise UnresolvedPushTarget(
            state.lost or "cd",
            f"The directory before the push is unknown: it was lost at {state.lost or 'a cd'}")
    return here


_SHAPE_CHARS_RE = re.compile(r"""[\\'"`()$]""")  # the only characters the scan below looks at
_SHAPE_HINT_RE = re.compile(r"""\$\(|`|[<>]\s*["']?\(""")
_BODY_PUSH_RE = re.compile(r"(?<![\w-])push(?![\w-])")
_PUSH_IN_HEREDOC = "a push in a substitution in the body of a heredoc whose delimiter is not quoted"
_BODY_EFFECT_RE =re.compile(r"(?<![\w-])(?:push|mkdir|md|cd|chdir|pushd)(?![\w-])")
# a substitution or a process substitution right after a redirection operator (`> "$(..)"`, `<<< $(..)`, `<(..)`)
_REDIRECT_SUBSTITUTION_RE = re.compile(r"""(?:<<<|[<>]&?)\s*["']?(?:\$\(|`|\()""")
_TICK_AT_LINE_END_RE = re.compile(r"`\r?\n")
_CASE_IN_SUBSTITUTION_RE = re.compile(r"\$\([^)]*(?<![\w-])case(?![\w-])")


_HEREDOC_MARKER_RE = re.compile(r"""<<-?\s*(['"]?)([A-Za-z_]\w*)['"]?""")
_ARITHMETIC_RE = re.compile(r"\$\(\(.*?\)\)")  # `$((1<<n))`: a shift, not a heredoc (#584)
_STRIP_MARKER_RE = re.compile(r"""(?<!<)<<(?!<)-?\s*['"]?([A-Za-z_]\w*)['"]?""")


def _strip_heredoc_bodies(command: str) -> str:
    """The plugin's ``_strip_heredoc_bodies``, except that ``<<`` inside ``$(( ))`` opens no heredoc."""
    terminator = ""
    kept: list[str] = []
    for line in command.split("\n"):
        if terminator:
            if line.strip() == terminator:
                terminator = ""
            continue
        kept.append(line)
        marker = _STRIP_MARKER_RE.search(_ARITHMETIC_RE.sub("", line))
        if marker:
            terminator = marker.group(1)
    return "\n".join(kept)


def _heredoc_bodies(command: str) -> tuple[list[tuple[bool, str]], bool]:
    """``(delimiter quoted, body)`` of each heredoc, found as ``_strip_heredoc_bodies`` finds them.

    The second value is False when the last heredoc has no terminator line (the rest is its body).
    """
    bodies: list[tuple[bool, str]] = []
    terminator, quoted, body = "", False, []
    for line in command.split("\n"):
        if terminator:
            if line.strip() == terminator:
                bodies.append((quoted, "\n".join(body)))
                terminator, body = "", []
            else:
                body.append(line)
            continue
        marker = _HEREDOC_MARKER_RE.search(_ARITHMETIC_RE.sub("", line))
        if marker:
            quoted, terminator = bool(marker.group(1)), marker.group(2)
    if terminator:
        bodies.append((quoted, "\n".join(body)))
    return bodies, not terminator


_DIRECTORY_COMMANDS = frozenset({
    "cd", "chdir", "pushd", "popd", "push", "mkdir", "md", "set-location", "sl", "push-location",
    "pop-location", "new-item", "ni"})
_COMMAND_PREFIXES = frozenset({
    "{", "!", "then", "do", "else", "elif", "if", "while", "until", "time", "command", "builtin",
    "exec", "sudo", "env", "nohup"})
_COMMAND_BOUNDARY_RE =re.compile(r"[;&|\n()`]+|\$\(")


def _substitution_region(text: str, start: int) -> str:
    """The text of the substitution opened at ``start`` (``$(`` or a backquote), read generously.

    The end is the closing parenthesis counted without regard to quotes; when counting the
    parentheses outside quotes gives another end (a quoted parenthesis the lexer may have read
    as a real one), the region runs to the end of the text.
    """
    if text[start] == "`":
        end = text.find("`", start + 1)
        return text[start:] if end < 0 else text[start:end]
    depth = quoted_depth = 0
    plain_end = quote_end = -1
    quote = ""
    for at in range(start + 1, len(text)):
        char = text[at]
        depth += (char == "(") - (char == ")")
        if depth == 0:
            plain_end = at
            break
    for at in range(start + 1, len(text)):
        char = text[at]
        if quote:
            quote = "" if char == quote else quote
            continue
        if char in "'\"":
            quote = char
        elif char in "()":
            quoted_depth += 1 if char == "(" else -1
            if quoted_depth == 0:
                quote_end = at
                break
    if plain_end < 0 or plain_end != quote_end:
        return text[start:]
    return text[start:plain_end]


def _can_change_directory(region: str) -> bool:
    """Whether a command word of the text is a push, a cd, a mkdir or such (quoted words are data)."""
    for part in _COMMAND_BOUNDARY_RE.split(region):
        words = part.split()
        while words and (words[0] in _COMMAND_PREFIXES or (
                "=" in words[0] and not words[0].startswith("="))):
            words = words[1:]  # a keyword, `{`, `!` or a variable assignment in front of the command
        if words and words[0].strip("\"'\\").lower() in _DIRECTORY_COMMANDS:
            return True
        if any(word.lower() == "push" for word in words):  # `git push`, `git -C d push`
            return True
    return False


def _shape_the_walk_cannot_read(command: str) -> str:
    """Why the substitutions of the text are not read (or ``""``): shapes the lexer gets wrong.

    A substitution in the body of a heredoc whose delimiter is not quoted, one as the target of a
    redirection or as a process substitution, a ``case`` in ``$( )``, a quote inside ``$( )``
    inside double quotes (the lexer ends the double quotes there), a quoted or escaped ``(`` or
    ``)`` inside ``$( )``, and a backquote written both with and without a backslash. One scan of
    the text, only when it holds one of the openers.
    """
    if _SHAPE_HINT_RE.search(command) is None:
        return ""
    text = command
    if "<<" in command:
        text = _strip_heredoc_bodies(command)  # what the walk reads
        bodies, closed = _heredoc_bodies(command)
        if not closed:
            return "a heredoc without a terminator line"
        for quoted, body in bodies:
            if not quoted and ("$(" in body or "`" in body):
                if _BODY_PUSH_RE.search(body):  # the walk loses this push: refused with or without a cd
                    return _PUSH_IN_HEREDOC
                if _BODY_EFFECT_RE.search(body):
                    return "a command substitution in the body of a heredoc whose delimiter is not quoted"
    if _TICK_AT_LINE_END_RE.search(text):
        return "a backquote at the end of a line (the lexer reads it as a PowerShell continuation)"
    if _REDIRECT_SUBSTITUTION_RE.search(text):
        return "a command or process substitution as the target of a redirection"
    if _CASE_IN_SUBSTITUTION_RE.search(text):
        return "a case in a command substitution"
    stack: list[list[Any]] = []  # frames [kind, parentheses seen]: "dq", "sub", "paren", "tick"
    plain_tick = escaped_tick = quoted_tick = bare_tick = danger_tick = False
    index = 0

    verdicts: dict[int, bool] = {}

    def in_double_quotes_of_a_substitution() -> bool:
        """Whether a quote here is one inside ``$( )`` inside double quotes that can matter.

        The lexer ends the double quotes at such a quote, so the walk may misread the text
        around it; that matters only when the substitution (read generously, see
        ``_substitution_region``) holds a cd, push, mkdir or such as a command word.
        """
        kinds = [frame[0] for frame in stack]
        if "dq" not in kinds:
            return False
        for frame in stack[kinds.index("dq"):]:
            if frame[0] in ("sub", "tick"):
                if frame[2] not in verdicts:
                    verdicts[frame[2]] = _can_change_directory(_substitution_region(text, frame[2]))
                return verdicts[frame[2]]
        return False

    while (found := _SHAPE_CHARS_RE.search(text, index)) is not None:
        index = found.start()
        char = text[index]
        top = stack[-1][0] if stack else ""
        inside = any(frame[0] in ("sub", "tick") for frame in stack)
        if char == "\\":
            following = text[index + 1:index + 2]
            if following == "`":
                escaped_tick = True
            elif inside and following in ("(", ")"):
                return "a quoted parenthesis inside a command substitution"
            elif following == '"' and in_double_quotes_of_a_substitution():
                return "a quote inside a command substitution inside double quotes"
            index += 2
            continue
        if char == "'" and top != "dq":
            end = text.find("'", index + 1)
            if end < 0:
                break
            if inside and text.count("(", index, end) != text.count(")", index, end):
                return "a quoted parenthesis inside a command substitution"
            if '"' in text[index:end] and in_double_quotes_of_a_substitution():
                return "a quote inside a command substitution inside double quotes"
            if "`" in text[index:end]:
                # a bare backquote pair is joined only when no single-quoted backquote is there; the
                # phantom substitution the walk reads in a single-quoted one matters only if it can
                # cd, push or make a directory (#584)
                quoted_tick = True
                danger_tick = danger_tick or any(
                    _can_change_directory(piece) for piece in text[index:end].split("`")[1::2])
            index = end + 1
            continue
        if char == '"':
            if in_double_quotes_of_a_substitution():
                return "a quote inside a command substitution inside double quotes"
            if top == "dq":
                if stack.pop()[1]:
                    return "a quoted parenthesis inside a command substitution"
            else:
                stack.append(["dq", 0, index])
        elif text.startswith("$(", index):
            stack.append(["sub", 0, index])
            index += 1
        elif char == "`":
            if top == "tick":
                stack.pop()
            else:
                # a backquote pair inside double quotes is one word to the lexer, joined or not;
                # one outside them spans words and needs the join that a single-quoted one stops
                plain_tick = True
                bare_tick = bare_tick or not any(frame[0] in ("dq", "sub") for frame in stack)
                stack.append(["tick", 0, index])
        elif char == "(" and top in ("sub", "paren"):
            stack.append(["paren", 0, index])
        elif char == "(" and top == "dq" and inside:
            stack[-1][1] += 1
        elif char == ")" and top in ("sub", "paren"):
            stack.pop()
        elif char == ")" and top == "dq" and inside:
            stack[-1][1] -= 1
        index += 1
    if plain_tick and escaped_tick:
        return "a backquote written both with and without a backslash"
    if (bare_tick and quoted_tick) or (plain_tick and danger_tick):  # the lexer then reads no backquote as a substitution at all
        return "a backquote substitution and a backquote in single quotes in one text"
    return ""


def push_directory(command: str, cwd: str) -> str:
    """Where the push runs: ``git -C <dir> push``, ``cd <dir> &&``, or cwd.

    The hook sees the session's cwd from before the command runs, so a push in
    another worktree is located from the command itself, following ``cd`` and
    ``-C`` in order (the last directory counts), ``$HOME``, ``~``, ``$PWD`` and
    variables the same command assigns a literal. A target that holds anything
    else the guard cannot read (a variable, a substitution, ``%VAR%``, ``$env:``),
    a cd whose effect on the directory is unknown (inside an if/for/while/case or
    function body, after ``||``, behind a command that can fail; a cd in ``( )``,
    a pipe element or a background command ends with it), ``cd -``, ``popd``,
    ``eval`` with a cd, ``CDPATH``, a glob, ``env -C``, or pushes from two
    directories, raises ``UnresolvedPushTarget``: falling back to cwd
    would run the gates on another repository (#326). Single-quoted text is a
    literal name. On Windows, Git Bash's ``/c/...`` drive spelling is converted
    as G-B3 does (#316). A literal target that is not an existing directory
    falls back to cwd: the push cannot run there, and crashing on it would be a
    false refusal.

    A push the lexer does not see as a command (``eval``, a heredoc piped to a
    shell) is located by the older text patterns below, literal targets only.
    """
    shape = _shape_the_walk_cannot_read(command)
    if shape and (shape == _PUSH_IN_HEREDOC or _CD_TEXT_RE.search(command)):
        raise UnresolvedPushTarget(
            shape, f"The guard does not read {shape}, and the command has a cd or such a push. "
                   "Put the push in a command of its own, without a substitution around it")
    directories = _walk_pushes(command, _Walk(command, cwd))
    distinct = {os.path.normcase(os.path.normpath(d)) for d in directories}
    if len(distinct) > 1:
        raise UnresolvedPushTarget(
            ", ".join(sorted(set(directories))), "The command pushes from different directories")
    if directories:
        return directories[0]
    for pattern in (_GIT_C_PUSH_RE, _LEADING_CD_RE):
        match = pattern.search(command)
        if match:
            spelled = _load_plugin()._msys_drive_path(match.group(1).strip("\"'"), os.name == "nt")
            target = Path(os.path.expanduser(spelled))
            resolved = target if target.is_absolute() else Path(cwd) / target
            return str(resolved) if _is_dir(resolved, match.group(1)) else cwd
    return cwd


class GateSourceError(Exception):
    """The pinned gate wheel could not be obtained or verified."""


def gate_wheel_cache_dir() -> Path:
    """Where verified gate wheels are cached, one directory per sha256."""
    override = os.environ.get("APIPE_GATE_CACHE")
    if override:
        return Path(override)
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = str(Path.home() / "Library" / "Caches")
    else:
        base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "agentic-pipeline" / "gate-wheels"


def _download(url: str, dest: Path) -> None:
    """Fetch `url` (https only: the manifest validates it) into `dest`."""
    import urllib.request

    if not url.startswith("https://"):
        raise GateSourceError(f"refusing a non-https gate wheel url: {url}")
    with urllib.request.urlopen(url, timeout=120) as response, dest.open("wb") as out:  # noqa: S310
        while chunk := response.read(1 << 20):
            out.write(chunk)


def _sha256_of(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def ensure_gate_wheel(source: Any) -> Path:
    """The verified wheel for a pinned `gate_source`, from the cache or a download.

    A cache entry is trusted only after its sha256 is recomputed; a download is
    verified before it is moved into the cache, so unverified bytes never sit
    where a later push would find them.

    The returned path is a private copy (a fresh 0o700 temp dir, same wheel
    filename, re-hashed), not the cache path, so the cache cannot be swapped
    between verification and use. The caller removes ``path.parent`` after use.
    """
    import tempfile

    cache = gate_wheel_cache_dir() / source.sha256
    target = cache / source.wheel_name
    try:
        if target.is_file() and _sha256_of(target) == source.sha256:
            return _private_copy(target, source)
        cache.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            staged = Path(tmp) / source.wheel_name
            _download(source.url, staged)
            got = _sha256_of(staged)
            if got != source.sha256:
                raise GateSourceError(
                    f"sha256 mismatch for {source.url}: manifest pins "
                    f"{source.sha256}, the download is {got}")
            os.replace(staged, target)
        return _private_copy(target, source)
    except GateSourceError:
        raise
    except OSError as exc:
        raise GateSourceError(f"cannot fetch the pinned gate wheel {source.url}: {exc}") from exc


def _private_copy(verified: Path, source: Any) -> Path:
    """Copy verified wheel bytes into a fresh private temp dir and re-hash the copy."""
    import shutil
    import tempfile

    private = Path(tempfile.mkdtemp(prefix="apipe-gate-"))
    try:
        if os.name == "posix":
            private.chmod(0o700)
        copy = private / source.wheel_name
        shutil.copyfile(verified, copy)
        got = _sha256_of(copy)
        if got != source.sha256:
            raise GateSourceError(
                f"the gate wheel changed after verification: pinned {source.sha256}, "
                f"the private copy is {got}")
    except BaseException:
        shutil.rmtree(private, ignore_errors=True)
        raise
    return copy


def _pins_release(repo: Path) -> bool:
    """True when the manifest's raw YAML (safe_load only) says gate_source.mode == release.

    False when the text cannot be read or parsed, or is not a mapping.
    """
    try:
        import yaml

        text = (repo / ".apipe" / "pipeline.yaml").read_text(encoding="utf-8")
        data = yaml.safe_load(text)
    except Exception:
        return False
    gate_source = data.get("gate_source") if isinstance(data, dict) else None
    return isinstance(gate_source, dict) and gate_source.get("mode") == "release"


def _load_gate_source(repo: Path) -> tuple[Any, str | None]:
    """(gate_source, None), or (None, why) when the manifest cannot be read.

    No manifest file means the default (vendored). yaml is imported here, on
    the push path only.
    """
    manifest_path = repo / ".apipe" / "pipeline.yaml"
    if not manifest_path.is_file():
        from agentic_pipeline.manifest import GateSource

        return GateSource(), None
    try:
        from agentic_pipeline.manifest import ManifestError, load_validate

        return load_validate(manifest_path).gate_source, None
    except ManifestError as exc:
        return None, "; ".join(exc.errors)
    except Exception as exc:  # unreadable file, bad YAML, anything: fail closed below
        return None, f"{type(exc).__name__}: {exc}"


def push_gate_failures(cwd: str, source: str = "HEAD",
                       variable_refspec: bool = False) -> list[str]:
    """Run the cheap diff gates as CI would; return one report per failing gate.

    Follows the pushed repository's `gate_source`, as its CI does:

    - vendored (default): its own `.apipe/pipeline/run_gate.py`; a repository
      without one has no pipeline gates to run;
    - release: the pinned wheel, sha256-verified and cached by digest, run with
      `uvx ... apipe gate <name>`;
    - manifest unreadable: the vendored copy when there is one, otherwise a
      blocking failure (an unreadable manifest must not turn the gates off).
      Exception: a manifest whose raw YAML pins `gate_source.mode: release` but
      fails validation blocks; it never downgrades to the vendored copy.
    """
    import shutil

    private_wheels: list[Path] = []
    try:
        return _push_gate_failures(cwd, source, private_wheels, variable_refspec)
    finally:  # the private wheel copy never outlives the gate run
        for wheel_path in private_wheels:
            shutil.rmtree(wheel_path.parent, ignore_errors=True)


def _push_gate_failures(cwd: str, source: str, private_wheels: list[Path],
                        variable_refspec: bool = False) -> list[str]:
    import subprocess  # only the push path spawns processes

    # surrogateescape keeps non-UTF-8 path bytes distinct instead of raising or garbling
    top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd,
                         capture_output=True, text=True, timeout=30,
                         encoding="utf-8", errors="surrogateescape")
    if top.returncode != 0:
        return []
    repo = Path(top.stdout.strip())
    runner = repo / RUN_GATE
    gate_source, problem = _load_gate_source(repo)
    wheel: Path | None = None
    if gate_source is None:
        if _pins_release(repo):
            return [f"[gate-source] .apipe/pipeline.yaml pins release gates but does not "
                    f"validate ({problem}); refusing to fall back to the vendored copy. "
                    "Fix the manifest."]
        if not runner.is_file():
            return [f"[gate-source] .apipe/pipeline.yaml is unreadable ({problem}) and "
                    f"the repository has no vendored {RUN_GATE.as_posix()}: no pipeline gate "
                    "can run, so the push is refused (fail-closed). Fix the manifest."]
    elif gate_source.mode == "release":
        try:
            wheel = ensure_gate_wheel(gate_source)
            private_wheels.append(wheel)
        except GateSourceError as exc:
            return [f"[gate-source] release gates unavailable: {exc}"]
    elif not runner.is_file():
        return []
    cwd = str(repo)
    try:
        resolved = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", f"{source}^{{commit}}"],
            cwd=cwd, capture_output=True, text=True, timeout=30,
            encoding="utf-8", errors="surrogateescape")
        resolved_ok = resolved.returncode == 0
    except ValueError:  # a ref name that cannot be encoded for the command line: refuse
        resolved_ok = False
    if not resolved_ok:
        message = (f"[push-gates] the pushed ref '{source}' does not exist yet; create it in a "
                   "separate command first (the guard checks before the command runs), then push")
        if variable_refspec:
            message += (". The push's refspec uses a shell variable or substitution, which "
                        "the guard cannot expand; write the refspec literally.")
        return [message]
    try:
        base = _push_base(cwd)
    except ValueError as exc:  # a base ref name that is not UTF-8: refuse (#613)
        return [f"[push-gates] cannot decide the push's diff base: {exc}. Push refused "
                "(fail-closed); set APIPE_PUSH_BASE to the base branch."]
    subprocess.run(
        ["git", "fetch", "--quiet", "--no-tags", "origin",
         f"+refs/heads/{base}:refs/remotes/origin/{base}"],
        cwd=cwd, capture_output=True, timeout=120,
    )
    diff = f"refs/remotes/origin/{base}...{source}"
    env = dict(os.environ, APIPE_DIFF_SOURCE=diff, PYTHONUTF8="1")
    failures = []
    for gate in PUSH_GATES:
        if wheel is not None:
            command = ["uvx", "--from", str(wheel), "--python", "3.12", "apipe", "gate", gate]
        else:
            command = ["uv", "run", "--quiet", "--no-project", "--python", "3.12",
                       "--with", "pyyaml==6.0.3", "python", str(runner), gate]
        try:
            proc = subprocess.run(
                command, cwd=cwd, env=env, capture_output=True, text=True,
                encoding="utf-8", errors="replace",  # report text only; the exit code decides
                timeout=GATE_TIMEOUT_S,
            )
        except FileNotFoundError:
            if wheel is None:
                raise
            failures.append(f"[{gate}] could not run `{command[0]}`: not found on PATH "
                            "(fail-closed). Release-mode gates need uv installed.")
            break
        if proc.returncode != 0:
            report = (proc.stdout + proc.stderr).strip()[-3000:]
            failures.append(f"[{gate}] against {diff} failed:\n{report}")
    return failures


_VARIABLE_TEXT_RE = re.compile(r"\$\(|\$\{|\$[A-Za-z_]|`")


def _has_variable_refspec(command: str) -> bool:
    """True when a push's words or the raw text after `push` use `$` or a backtick."""
    for arguments in _load_plugin()._push_invocations(command):
        if any("$" in word or "`" in word for word in arguments):
            return True
    _, found, tail = command.partition("push")
    return bool(found and _VARIABLE_TEXT_RE.search(tail))


def _print_nudge(tool_name: str, tool_input: dict[str, Any]) -> None:
    """Print the search nudge as hook JSON; never raises, never sets a permission decision."""
    if tool_name not in SHELL_TOOLS:
        return
    try:
        text = _load_plugin().nudge("terminal", {"command": tool_input.get("command")})
        if text:
            print(json.dumps({"hookSpecificOutput": {
                "hookEventName": "PreToolUse", "additionalContext": text}}))
    except Exception:  # noqa: BLE001 - a nudge failure must neither block nor crash
        return


def main() -> int:
    if os.environ.get("PIPELINE_GUARD_DISABLE") == "1":  # g0:allow:secrets #146 env var name, not a credential
        return 0
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        tool_name = str(payload.get("tool_name") or "")
        tool_input = payload.get("tool_input") or {}
        cwd = str(payload.get("cwd") or os.getcwd())
        if not isinstance(tool_input, dict):
            return _block("pipeline-guard: unreadable tool_input (fail-closed)")
        message = designer_scope_violation(payload, cwd) or guard_directive(tool_name, tool_input, cwd)
        if message:
            return _block(message)
        command = tool_input.get("command") if tool_name in SHELL_TOOLS else None
        if isinstance(command, str) and is_push(command):
            try:
                directory = push_directory(command, cwd)
            except UnresolvedPushTarget as refusal:
                return _block(str(refusal))
            source = pushed_source(command, _local_resolver(directory))
            failures = ([] if source is None else push_gate_failures(
                directory, source, _has_variable_refspec(command)))
            if failures:
                return _block(
                    "pipeline-guard: the diff gates CI runs would refuse this push. "
                    "Fix the findings (or add a reviewed allow marker), then push again.\n\n"
                    + "\n\n".join(failures)
                )
        _print_nudge(tool_name, tool_input)
        return 0
    except Exception as exc:  # fail closed, like the plugin
        return _block(f"pipeline-guard internal error (fail-closed): {exc!r}")


if __name__ == "__main__":
    sys.exit(main())
