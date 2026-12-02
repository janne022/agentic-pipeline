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


def push_directory(command: str, cwd: str) -> str:
    """Where the push runs: ``git -C <dir> push``, a leading ``cd <dir> &&``, or cwd.

    The hook sees the session's cwd from before the command runs, so a push in
    another worktree is located from the command itself. Anything less direct
    (variables, subshells) falls back to cwd. On Windows, Git Bash's ``/c/...``
    drive spelling is converted as G-B3 does (#316). A target that is not an
    existing directory also falls back to cwd: the push cannot run there, and
    crashing on it would be a false refusal.
    """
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
            directory = push_directory(command, cwd)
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
