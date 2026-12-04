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
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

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
            )
        except (OSError, subprocess.SubprocessError):
            return True  # cannot tell: keep it a ref, as before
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
        super().__init__(
            f"[G-A] pipeline-guard: refused push: cannot tell which repository it runs in. "
            f"{reason} ({target!r}). The diff gates would check another repository than the "
            "one that is pushed. Write the directory literally, for example "
            "`git -C /absolute/path push ...` or `cd /absolute/path && git push ...`."
        )


_UNREAD_RE = re.compile(r"\$|`|%[A-Za-z_][^%\s]*%")
_VAR_RE = re.compile(r"\$\{(\w+)\}|\$env:(\w+)|\$(\w+)", re.IGNORECASE)
_ASSIGN_RE = re.compile(r"^(?:\$(?:env:)?)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.DOTALL)
_CD_WORDS = frozenset({"cd", "chdir", "pushd", "set-location", "sl", "push-location"})
_CD_LOST = frozenset({"popd", "pop-location"})
_DECLARERS = frozenset({"export", "declare", "local", "readonly", "typeset"})
# Words that open or close a compound command; stripped from the front of a segment.
_COMPOUND_WORDS = frozenset({"{", "}", "!", "if", "then", "else", "elif", "fi", "while",
                             "until", "do", "done", "for", "case", "esac", "function"})
# The separators after which the next command runs in the directory the last one left.
_SEQUENTIAL = frozenset({"&&", ";", "\n"})
_UNKNOWN = object()  # a variable assigned something the guard cannot read


class _Walk:
    """The directory and variables of a command line, followed segment by segment."""

    def __init__(self, command: str, cwd: str) -> None:
        self.command = command
        self.cwd: str | None = cwd
        self.lost = ""  # why cwd is unknown, once a cd went somewhere unreadable
        self.variables: dict[str, object] = {}
        self.moved = False  # a cd-like command ran before this point
        self.irregular = False  # a pipe, `||`, subshell or compound command came before

    def fork(self) -> _Walk:
        child = _Walk(self.command, self.cwd or "")
        child.cwd, child.lost = self.cwd, self.lost
        child.variables, child.moved = dict(self.variables), self.moved
        child.irregular = self.irregular
        return child

    def expand(self, token: str) -> str:
        """``token`` with ``$HOME``, ``~``, ``$PWD`` and assigned literals replaced."""
        if ("$" in token or "`" in token) and f"'{token}'" in self.command:
            return token  # single-quoted in the command text: the shell does not expand it

        def replace(match: re.Match[str]) -> str:
            name = next(group for group in match.groups() if group)
            if name == "HOME":
                return os.path.expanduser("~")
            if name == "PWD" and self.cwd is not None:
                return self.cwd
            value = self.variables.get(name, _UNKNOWN)
            if value is _UNKNOWN:
                raise UnresolvedPushTarget(token, "The target holds a variable the guard cannot read")
            return str(value)

        expanded = _VAR_RE.sub(replace, token)
        if _UNREAD_RE.search(expanded):
            raise UnresolvedPushTarget(
                token, "The target holds a variable or command substitution the guard cannot read")
        return expanded

    def step(self, token: str) -> str | None:
        """The directory ``token`` names from the current one; ``None`` if it is no directory."""
        spelled = _load_plugin()._msys_drive_path(self.expand(token), os.name == "nt")
        target = Path(os.path.expanduser(spelled))
        if not target.is_absolute():
            if self.cwd is None:
                raise UnresolvedPushTarget(
                    token, f"The directory before it is unknown ({self.lost})")
            target = Path(self.cwd) / target
        return str(target) if target.is_dir() else None

    def assign(self, name: str, value: str) -> None:
        try:
            self.variables[name] = self.expand(value)
        except UnresolvedPushTarget:
            self.variables[name] = _UNKNOWN

    def change_directory(self, words: list[str]) -> None:
        self.moved = True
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
            self.cwd, self.lost = None, "cd -"
            return
        try:
            step = self.step(target)
        except UnresolvedPushTarget:
            self.cwd, self.lost = None, f"cd {target}"
            return
        if step is not None:
            self.cwd = step


def _parser() -> Any:
    """The plugin module itself, for its parser; unaffected by a stubbed ``_load_plugin``."""
    from agentic_pipeline import guard_plugin

    return guard_plugin


def _sequence(command: str) -> list[tuple[bool, list[str]]] | None:
    """``(irregular, words)`` per command of a line, or ``None`` when it will not tokenize.

    Uses the plugin's lexer (quotes, comments, continuations, heredocs). A
    segment is irregular when something other than ``&&``, ``;`` or a newline
    came before it: a pipe, ``||``, a subshell, a redirection.
    """
    parser = _parser()
    text = parser._strip_heredoc_bodies(parser._shorten_long_words(
        parser._join_continuations(command)))
    for escapes in ((False, True) if os.name == "nt" else (True,)):
        lines = parser._logical_lines(text, escapes)
        if lines is None:
            continue
        try:
            tokens = [token for line in lines
                      for token in (*parser._split_line(line, escapes), "\n")]
        except ValueError:
            continue
        sequence: list[tuple[bool, list[str]]] = []
        current: list[str] = []
        irregular = False
        substitution = 0  # parenthesis depth inside `$( ... )`, whose commands run in a subshell
        for raw in tokens:
            # The lexer glues a run of punctuation (`);`, `&&(`) into one token.
            operators = _OPERATOR_RE.findall(raw) if _PUNCTUATION_ONLY_RE.match(raw) else [raw]
            for token in operators:
                if substitution:
                    substitution += (token == "(") - (token == ")")
                elif token == "(" and current and current[-1].endswith("$"):
                    substitution = 1
                elif token in parser._SHELL_SEPARATORS:
                    if current:
                        sequence.append((irregular, current))
                        current = []
                    irregular = irregular or token not in _SEQUENTIAL
                else:
                    current.append(token)
        if current:
            sequence.append((irregular, current))
        return sequence
    return None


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
    for irregular, segment in sequence:
        while segment and segment[0].lower() in _COMPOUND_WORDS:
            segment = segment[1:]
            irregular = True
        state.irregular = state.irregular or irregular
        if not segment:
            continue
        powershell = _assignment(segment)
        if powershell is not None:
            name, value = powershell
            if value is None:
                state.variables[name] = _UNKNOWN
            else:
                state.assign(name, value)
            continue
        index = _parser()._command_index(segment)
        if index >= len(segment):  # only assignments: `W=/path`
            for token in segment:
                match = _ASSIGN_RE.match(token)
                if match:
                    state.assign(match.group(1), match.group(2))
            continue
        for token in segment[:index]:  # `W=`pick x` cmd`: the old value is gone either way
            match = _ASSIGN_RE.match(token)
            if match and "`" in match.group(2):
                state.variables[match.group(1)] = _UNKNOWN
        word = segment[index].lower()
        if word in _DECLARERS:
            for token in segment[index + 1:]:
                match = _ASSIGN_RE.match(token)
                if match:
                    state.assign(match.group(1), match.group(2))
        elif word in _CD_WORDS:
            state.change_directory(segment[index + 1:])
        elif word in _CD_LOST:
            state.moved = True
            state.cwd, state.lost = None, word
        pushed = _push_arguments_of(segment)
        if pushed is not None:
            found.append(_push_location(pushed[0], state))
        if depth < 3:
            for previous, token in zip(segment, segment[1:]):
                if (previous in _parser()._SCRIPT_FLAGS and "git" in token
                        and "push" in token):
                    found.extend(_walk_pushes(token, state.fork(), depth + 1))
    return found


def _push_location(c_values: list[str], state: _Walk) -> str:
    """Where a push runs: the current directory, moved by each ``git -C`` in turn."""
    here, absolute = state.cwd, False
    saved = state.cwd
    for value in c_values:
        if not value:
            continue
        expanded = state.expand(value)
        absolute = absolute or Path(os.path.expanduser(expanded)).is_absolute()
        step = state.step(value)
        if step is not None:
            here = state.cwd = step
    state.cwd = saved
    if here is None:
        raise UnresolvedPushTarget(state.lost or "cd", "The directory before the push is unknown")
    if state.moved and state.irregular and not absolute:
        raise UnresolvedPushTarget(
            "cd", "A cd before the push sits in a pipe, `||` chain, subshell or compound "
            "command, so the guard cannot tell the directory the push runs in")
    return here


def push_directory(command: str, cwd: str) -> str:
    """Where the push runs: ``git -C <dir> push``, ``cd <dir> &&``, or cwd.

    The hook sees the session's cwd from before the command runs, so a push in
    another worktree is located from the command itself, following ``cd`` and
    ``-C`` in order (the last directory counts), ``$HOME``, ``~``, ``$PWD`` and
    variables the same command assigns a literal. A target that holds anything
    else the guard cannot read (a variable, a substitution, ``%VAR%``, ``$env:``),
    a cd inside a pipe, ``||`` chain or subshell, ``cd -``, ``popd``, or pushes
    from two directories, raises ``UnresolvedPushTarget``: falling back to cwd
    would run the gates on another repository (#326). Single-quoted text is a
    literal name. On Windows, Git Bash's ``/c/...`` drive spelling is converted
    as G-B3 does (#316). A literal target that is not an existing directory
    falls back to cwd: the push cannot run there, and crashing on it would be a
    false refusal.

    A push the lexer does not see as a command (``eval``, a heredoc piped to a
    shell) is located by the older text patterns below, literal targets only.
    """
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
            return str(resolved) if resolved.is_dir() else cwd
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

    top =subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd,
                         capture_output=True, text=True, timeout=30)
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
    resolved = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", f"{source}^{{commit}}"],
        cwd=cwd, capture_output=True, text=True, timeout=30)
    if resolved.returncode != 0:
        message = (f"[push-gates] the pushed ref '{source}' does not exist yet; create it in a "
                   "separate command first (the guard checks before the command runs), then push")
        if variable_refspec:
            message += (". The push's refspec uses a shell variable or substitution, which "
                        "the guard cannot expand; write the refspec literally.")
        return [message]
    base = _push_base(cwd)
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
