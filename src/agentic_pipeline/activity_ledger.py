"""Activity ledger: record which agent made each tool call, and report it.

A Claude Code hook payload (PostToolUse, SubagentStart, SubagentStop, Stop) is
reduced to a fixed set of fields and appended to
`<root>/.apipe/runs/<session_id>.jsonl`. Command text, prompts and file
contents are never stored: they may hold secrets. See docs/activity-ledger.md.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

from agentic_pipeline.command_wrappers import command_from

WRITE_TOOLS = frozenset({"Write", "Edit", "MultiEdit", "NotebookEdit"})
SPAWN_TOOLS = frozenset({"Agent", "Task"})
_SESSION_RE = re.compile(r"[A-Za-z0-9_-]+")
MAX_STOP_LINES = 5000
MAX_LINE_BYTES = 4096


def git_toplevel(start: str | Path | None) -> Path | None:
    """Git toplevel of `start`, or None when it is not inside a repository."""
    if not start:
        return None
    try:
        out = subprocess.run(
            ["git", "-C", str(start), "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, encoding="utf-8", timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    top = out.stdout.strip()
    return Path(top) if out.returncode == 0 and top else None


def find_root(payload: dict, env: dict | None = None) -> Path | None:
    import os

    env = os.environ if env is None else env
    return git_toplevel(env.get("CLAUDE_PROJECT_DIR")) or git_toplevel(payload.get("cwd"))


def _clean(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def build_entry(payload: dict) -> dict:
    """The ledger line for one payload: only the documented safe fields."""
    tool = _clean(payload.get("tool_name"))
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        tool_input = {}
    agent_id = _clean(payload.get("agent_id"))
    agent_type = _clean(payload.get("agent_type"))
    actor = (agent_type or "main") if not agent_id else (agent_type or "subagent")
    path = None
    if tool in WRITE_TOOLS:
        path = _clean(tool_input.get("file_path")) or _clean(tool_input.get("notebook_path"))
    entry = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "event": _clean(payload.get("hook_event_name")),
        "actor": actor,
        "agent_id": agent_id,
        "tool": tool,
        "path": path,
    }
    if tool in SPAWN_TOOLS:
        entry["spawn"] = _clean(tool_input.get("subagent_type")) or "general-purpose"
        entry["model"] = _clean(tool_input.get("model"))
    if tool in ("Bash", "PowerShell"):
        misuse = misuse_categories(tool_input.get("command"), tool == "PowerShell")
        if misuse:
            entry["misuse"] = misuse
        names = apipe_subcommands(tool_input.get("command"), tool == "PowerShell")
        if names:
            entry["apipe"] = names
    return entry


def record(payload: dict, root: Path | None = None) -> None:
    """Append one ledger line for `payload`. `root` None resolves it from env/cwd."""
    session = payload.get("session_id")
    if not isinstance(session, str) or not _SESSION_RE.fullmatch(session):
        return
    if root is None:
        root = find_root(payload)
        if root is None:
            return
    runs = Path(root) / ".apipe" / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    ignore = runs / ".gitignore"
    if not ignore.exists():
        ignore.write_text("*\n", encoding="utf-8")
    line = json.dumps(build_entry(payload), separators=(",", ":"))
    data = (line + "\n").encode("utf-8")
    if len(data) > MAX_LINE_BYTES:  # a pathological path; keep the append atomic
        entry = json.loads(line)
        entry["path"] = None
        data = (json.dumps(entry, separators=(",", ":")) + "\n").encode("utf-8")
    with open(runs / f"{session}.jsonl", "ab") as fh:
        fh.write(data)


_RULE_PREFIX_RE = re.compile(r"\[(G-[A-Z0-9]+)\]")


def refusal_rule_id(message: str) -> str:
    """Rule id of a guard refusal message; only the leading text counts."""
    message = message or ""
    m = _RULE_PREFIX_RE.match(message)
    if m:
        return m.group(1)
    if message.startswith("pipeline-guard: the main session orchestrates"):
        return "fence-W"
    if message.startswith("pipeline-guard: the main session may only spawn"):
        return "fence-S"
    if message.startswith("pipeline-guard: the diff gates CI runs would refuse"):
        return "push-gates"
    if "internal error (fail-closed)" in message or message.startswith("pipeline-guard (fail-closed)"):
        return "internal"
    return "other"


_SEPARATORS = frozenset(";&|\n\r")
_MAX_SCAN_CHARS = 8192
_COMMAND_TOKEN_RE = re.compile(r"[A-Za-z0-9._/\\-]+")
_DRIVE_RE = re.compile(r"[A-Za-z]:(?=[\\/])")
_ASSIGN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
_SAFE_WORD_RE = re.compile(r"[a-z0-9._-]+")
_GIT_OPTS_WITH_VALUE = frozenset({"-c", "-C", "--git-dir", "--work-tree", "--namespace",
                                  "--exec-path", "--super-prefix", "--config-env"})
MAX_SHAPE_SEGMENTS = 4
MAX_SHAPE_CHARS = 200
_MAX_SEGMENT_TOKENS = 40


def _safe_word(word: str) -> str:
    word = word.lower()
    return word if _SAFE_WORD_RE.fullmatch(word) else "?"


def _segments(text: str, powershell: bool) -> list[list[str]]:
    """Quote-aware split of `text` into command segments of tokens.

    Only the first _MAX_SCAN_CHARS characters are scanned. Separators inside
    quotes do not split; a quoted string is part of one token, so words inside
    it never become command words. Raises ValueError on an unbalanced quote.
    """
    segments: list[list[str]] = []
    current: list[str] = []
    token: list[str] = []
    in_token = False
    quote = ""
    i = 0
    text = text[:_MAX_SCAN_CHARS]
    n = len(text)

    def end_token() -> None:
        nonlocal in_token
        if in_token and len(current) < _MAX_SEGMENT_TOKENS:
            current.append("".join(token))
        token.clear()
        in_token = False

    stopped = False
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if quote != "'" and (ch == "`" or (ch == "$" and nxt == "(")):
            stopped = True  # command substitution: its inside is not scanned
            break
        if not quote and ((ch == "#" and not in_token) or (ch == "<" and nxt == "<")):
            stopped = True  # comment or heredoc: the rest is not commands
            break
        if quote:
            if ch == quote:
                quote = ""
            elif ch == "\\" and quote == '"' and not powershell and i + 1 < n:
                i += 1
                token.append(text[i])
            else:
                token.append(ch)
        elif ch in "'\"":
            quote = ch
            in_token = True
        elif ch == "\\" and not powershell and i + 1 < n:
            i += 1
            token.append(text[i])
            in_token = True
        elif ch in _SEPARATORS:
            end_token()
            segments.append(current)
            current = []
        elif ch.isspace():
            end_token()
        else:
            token.append(ch)
            in_token = True
        i += 1
    if quote and not stopped:
        raise ValueError("unbalanced quote")
    end_token()
    segments.append(current)
    return segments, stopped


SHAPE_COMMANDS = frozenset({
    "git", "gh", "cd", "pushd", "popd", "ls", "cat", "echo", "printf", "grep", "rg", "find",
    "sed", "awk", "head", "tail", "wc", "sort", "cp", "mv", "rm", "mkdir", "touch", "chmod",
    "ln", "tee", "xargs", "env", "sudo", "bash", "sh", "zsh", "pwsh", "powershell", "cmd",
    "python", "python3", "py", "uv", "uvx", "pip", "pytest", "node", "npm", "npx", "pnpm",
    "yarn", "make", "docker", "kubectl", "curl", "wget", "psql", "mysql", "sqlite3", "dropdb",
    "createdb", "apipe", "wsl", "set-location", "get-childitem", "remove-item",
    "invoke-expression", "iex",
})
SHAPE_GIT_SUBCOMMANDS = frozenset({
    "status", "log", "diff", "add", "commit", "push", "pull", "fetch", "checkout", "switch",
    "branch", "merge", "rebase", "reset", "restore", "stash", "tag", "worktree", "clone",
    "init", "remote", "show", "rev-parse", "config", "cherry-pick", "revert", "clean", "grep",
    "ls-files", "submodule", "apply", "am", "bisect", "blame", "describe", "gc", "mv", "rm",
    "notes", "reflog", "sparse-checkout",
})


def _command_word(token: str) -> str:
    token = _DRIVE_RE.sub("", token, count=1) if _DRIVE_RE.match(token) else token
    if not _COMMAND_TOKEN_RE.fullmatch(token):
        return "?"
    base = re.split(r"[/\\]", token)[-1].lower()
    for ext in (".exe", ".cmd"):
        if base.endswith(ext):
            base = base[: -len(ext)]
    return base if base in SHAPE_COMMANDS else "?"


_SEARCH_WORDS = frozenset({"grep", "rg", "find", "cat", "head", "tail", "select-string", "get-content"})
_POLL_WORDS = frozenset({"sleep", "start-sleep"})
_LOOP_KEYWORDS = frozenset({"do", "then", "else", "{", "(", "!", "time", "while", "until"})
_SED_QUIET_RE = re.compile(r"-[nEer]*n[nEer]*|--quiet|--silent")


def _plain_word(token: str) -> str:
    token = _DRIVE_RE.sub("", token, count=1) if _DRIVE_RE.match(token) else token
    if token in _LOOP_KEYWORDS:
        return token
    if not _COMMAND_TOKEN_RE.fullmatch(token):
        return "?"
    base = re.split(r"[/\\]", token)[-1].lower()
    for ext in (".exe", ".cmd"):
        if base.endswith(ext):
            base = base[: -len(ext)]
    return base


def misuse_categories(command: object, powershell: bool = False) -> list[str]:
    """Sorted categories ("poll", "shell-search") of a command; never raises."""
    if not isinstance(command, str):
        return []
    try:
        segments, _stopped = _segments(command, powershell)
    except Exception:  # noqa: BLE001 - unparseable: record nothing, never break the ledger
        return []
    found: set[str] = set()
    for tokens in segments:
        i = 0
        while i < len(tokens) and (_ASSIGN_RE.match(tokens[i]) or tokens[i] in _LOOP_KEYWORDS):
            i += 1
        tokens = command_from(tokens[i:])
        if not tokens:
            continue
        i = 0
        word = _plain_word(tokens[i])
        if word in _SEARCH_WORDS:
            found.add("shell-search")
        elif word == "sed" and any(_SED_QUIET_RE.fullmatch(t) for t in tokens[i + 1:]):
            found.add("shell-search")
        elif word in _POLL_WORDS:
            found.add("poll")
    return sorted(found)


APIPE_COMMAND_NAMES = (
    "advise", "analytics export", "analytics list", "analytics patterns", "analytics refresh",
    "analytics show", "analytics stations", "analytics trace", "agent doctor", "agent init", "architecture export", "board", "capabilities", "check", "ci-template",
    "ci-verdict", "ci-wait begin", "ci-wait observe", "ci-wait tick", "controller",
    "conventions", "decisions check", "decisions get", "decisions index", "decisions list",
    "decisions set", "deps scan", "docs agents", "ext", "ext validate", "features readme",
    "findings", "flow", "flow show", "gate", "graph build", "graph query", "graph view",
    "handoff", "harnesses", "impact", "init", "install claude", "install doctor", "labels",
    "labels apply", "labels check", "labels list", "labels propose", "labels suggest",
    "labels sync", "labels work", "merge-decision", "merge-exec", "opencode capabilities",
    "opencode config", "opencode version", "probe facts", "refactor", "report delegation",
    "report guard", "report tools", "report tournaments", "report usage", "routing show", "run",
    "run-trace note", "run-trace report", "spec lint", "ticket", "ticket brief",
    "ticket check-report", "ticket list", "ticket new", "tournament log", "trace", "update",
    "ux-report", "worktrees",
)
# `controller` stays one name: its operations are one subsystem. A bare dispatcher or one with
# an unknown second word (`apipe ticket <secret>`) records the dispatcher name only.
_APIPE_SINGLE = frozenset(n for n in APIPE_COMMAND_NAMES if " " not in n)
_APIPE_DOUBLE = frozenset(n for n in APIPE_COMMAND_NAMES if " " in n)
_UV_OPTS_WITH_VALUE = frozenset({
    "--project", "--python", "-p", "--with", "--with-editable", "--with-requirements",
    "--directory", "--package", "--extra", "--group", "--env-file", "--no-group", "--only-group",
})


def _apipe_name(rest: list[str]) -> str | None:
    """A known `apipe` command name from the tokens after `apipe`, else "?"; never an argument."""
    if not rest:
        return None
    if len(rest) > 1 and f"{rest[0]} {rest[1]}" in _APIPE_DOUBLE:
        return f"{rest[0]} {rest[1]}"
    # a bare dispatcher, or one with an unknown second word, records the dispatcher only
    return rest[0] if rest[0] in _APIPE_SINGLE else "?"


def _apipe_rest(tokens: list[str]) -> list[str] | None:
    """Tokens after `apipe` for `apipe ...` or `uv run [options] apipe ...`, else None."""
    if not tokens:
        return None
    word = _plain_word(tokens[0])
    if word == "apipe":
        return tokens[1:]
    if word == "uv" and len(tokens) > 2 and tokens[1] == "run":
        i = 2
        while i < len(tokens) and tokens[i].startswith("-"):
            i += 2 if tokens[i] in _UV_OPTS_WITH_VALUE else 1
        if i < len(tokens) and _plain_word(tokens[i]) == "apipe":
            return tokens[i + 1:]
    return None


def apipe_subcommands(command: object, powershell: bool = False) -> list[str]:
    """Sorted `apipe` command names (a known name or "?") in a command; never raises."""
    if not isinstance(command, str):
        return []
    try:
        segments, _stopped = _segments(command, powershell)
    except Exception:  # noqa: BLE001 - unparseable: record nothing, never break the ledger
        return []
    found: set[str] = set()
    for tokens in segments:
        try:
            i = 0
            while i < len(tokens) and (_ASSIGN_RE.match(tokens[i]) or tokens[i] in _LOOP_KEYWORDS):
                i += 1
            rest = _apipe_rest(command_from(tokens[i:]))
            name = _apipe_name(rest) if rest is not None else None
        except Exception:  # noqa: BLE001
            continue
        if name:
            found.add(name)
    return sorted(found)


def _segment_shape(tokens: list[str]) -> str | None:
    i = 0
    while i < len(tokens) and _ASSIGN_RE.match(tokens[i]):
        i += 1
    if i >= len(tokens):
        return None
    word = _command_word(tokens[i])
    if word != "git":
        return word
    i += 1
    while i < len(tokens) and tokens[i].startswith("-"):
        i += 2 if tokens[i] in _GIT_OPTS_WITH_VALUE else 1
    if i < len(tokens):
        sub = tokens[i].lower()
        return f"git {sub if sub in SHAPE_GIT_SUBCOMMANDS else '?'}"
    return "git"


def command_shape(tool_name: object, tool_input: object) -> str:
    """A normalised, argument-free shape of a tool call, safe to store."""
    tool = _safe_word(tool_name) if isinstance(tool_name, str) and tool_name else "?"
    # keep the tool's own capitalisation for readability; it is matched against a known set
    if isinstance(tool_name, str) and re.fullmatch(r"[A-Za-z0-9._-]+", tool_name):
        tool = tool_name
    if not isinstance(tool_input, dict):
        tool_input = {}
    if tool in ("Bash", "PowerShell"):
        command = tool_input.get("command")
        shapes: list[str] = []
        if isinstance(command, str):
            try:
                segments, stopped = _segments(command, tool == "PowerShell")
            except ValueError:
                return f"{tool}: ?"
            for segment in segments:
                shape = _segment_shape(segment)
                if shape is None or (shapes and shapes[-1] == shape):
                    continue
                shapes.append(shape)
                if len(shapes) >= MAX_SHAPE_SEGMENTS:
                    break
            if stopped and len(shapes) < MAX_SHAPE_SEGMENTS and (not shapes or shapes[-1] != "?"):
                shapes.append("?")
        out = f"{tool}: " + " ; ".join(shapes) if shapes else tool
        return out[:MAX_SHAPE_CHARS]
    if tool in SPAWN_TOOLS:
        sub = tool_input.get("subagent_type")
        sub = _safe_word(sub) if isinstance(sub, str) and sub else "general-purpose"
        return f"Agent: {sub}"[:MAX_SHAPE_CHARS]
    return tool[:MAX_SHAPE_CHARS]


def record_refusal(payload: dict, rule_id: str, shape: str, root: Path | None = None) -> None:
    """Append one `guard_refusal` ledger line: rule id and command shape only."""
    session = payload.get("session_id")
    if not isinstance(session, str) or not _SESSION_RE.fullmatch(session):
        return
    if root is None:
        root = find_root(payload)
        if root is None:
            return
    base = build_entry(payload)
    entry = {
        "ts": base["ts"],
        "event": "guard_refusal",
        "actor": base["actor"],
        "agent_id": base["agent_id"],
        "tool": base["tool"],
        "rule_id": str(rule_id)[:64],
        "shape": str(shape)[:MAX_SHAPE_CHARS],
    }
    runs = Path(root) / ".apipe" / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    ignore = runs / ".gitignore"
    if not ignore.exists():
        ignore.write_text("*\n", encoding="utf-8")
    data = (json.dumps(entry, separators=(",", ":")) + "\n").encode("utf-8")
    with open(runs / f"{session}.jsonl", "ab") as fh:
        fh.write(data)


def parse_lines(raw: list[str]) -> list[dict]:
    out = []
    for line in raw:
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def summarize(entries: list[dict]) -> dict:
    """Per actor: tool-call tallies by tool, write count, spawns by type."""
    result: dict[str, dict] = {}
    for e in entries:
        if e.get("event") == "guard_refusal":
            continue
        actor = e.get("actor") or "main"
        row = result.setdefault(actor, {"calls": {}, "writes": 0, "spawns": {}})
        tool = e.get("tool")
        if tool:
            row["calls"][tool] = row["calls"].get(tool, 0) + 1
            if tool in WRITE_TOOLS:
                row["writes"] += 1
        if e.get("spawn"):
            row["spawns"][e["spawn"]] = row["spawns"].get(e["spawn"], 0) + 1
    return result


def _fmt_counts(tallies: dict[str, int], sep: str = " ") -> str:
    return ", ".join(f"{k}{sep}{v}" for k, v in sorted(tallies.items())) or "-"


def format_table(summary: dict) -> str:
    if not summary:
        return "no activity recorded"
    header = ("actor", "calls", "writes", "tools", "spawned")
    rows = [header]
    for actor in sorted(summary, key=lambda a: (a != "main", a)):
        r = summary[actor]
        rows.append((
            actor,
            str(sum(r["calls"].values())),
            str(r["writes"]),
            _fmt_counts(r["calls"], "="),
            _fmt_counts(r["spawns"], "="),
        ))
    widths = [max(len(row[i]) for row in rows) for i in range(len(header))]
    return "\n".join(
        "  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip() for row in rows
    )


def turn_line(entries: list[dict]) -> str:
    """`this turn: main 0 edits · frontend-worker 14 edits · spawned: qa-judge×1`."""
    summary = summarize(entries)
    parts = []
    for actor in sorted(summary, key=lambda a: (a != "main", a)):
        n = summary[actor]["writes"]
        parts.append(f"{actor} {n} edit{'' if n == 1 else 's'}")
    spawned: dict[str, int] = {}
    for r in summary.values():
        for k, v in r["spawns"].items():
            spawned[k] = spawned.get(k, 0) + v
    if spawned:
        parts.append("spawned: " + ", ".join(f"{k}×{v}" for k, v in sorted(spawned.items())))
    if not parts:
        return "this turn: no recorded activity"
    return "this turn: " + " · ".join(parts)


def since_last_stop(entries: list[dict]) -> list[dict]:
    """Lines after the previous Stop, excluding the current (final) Stop line."""
    stops = [i for i, e in enumerate(entries) if e.get("event") == "Stop"]
    if stops and stops[-1] == len(entries) - 1:
        end = len(entries) - 1
        start = stops[-2] + 1 if len(stops) > 1 else 0
    else:
        end = len(entries)
        start = stops[-1] + 1 if stops else 0
    return entries[start:end]


def read_tail(path: Path, limit: int = MAX_STOP_LINES) -> list[dict]:
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        tail = deque(fh, maxlen=limit)  # streams; memory bounded to `limit` entries
    return parse_lines(tail)


def hook_main(stdin=None, stdout=None, stderr=None) -> int:
    """Hook entry point. Always returns 0: the ledger must never break a session."""
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    stderr = stderr or sys.stderr
    try:
        payload = json.loads(stdin.read())
        if not isinstance(payload, dict):
            raise ValueError("payload is not a JSON object")
        root = find_root(payload)
        if root is None:
            return 0
        record(payload, root)
        session = payload.get("session_id")
        if payload.get("hook_event_name") == "Stop" and isinstance(session, str) \
                and _SESSION_RE.fullmatch(session):
            entries = read_tail(root / ".apipe" / "runs" / f"{session}.jsonl")
            print(json.dumps({"systemMessage": turn_line(since_last_stop(entries))},
                             ensure_ascii=False), file=stdout)
    except Exception as exc:  # noqa: BLE001 - never block the session
        print(f"activity-ledger: {type(exc).__name__}: {exc}"[:200], file=stderr)
    return 0


def report_main(repo: Path, session: str | None, show_all: bool) -> int:
    """`apipe report delegation`: print the delegation table."""
    runs = Path(repo) / ".apipe" / "runs"
    files = sorted(runs.glob("*.jsonl"), key=lambda p: p.stat().st_mtime) if runs.is_dir() else []
    if session:
        if not _SESSION_RE.fullmatch(session):
            print(f"apipe report: invalid session id {session!r}", file=sys.stderr)
            return 2
        files = [runs / f"{session}.jsonl"]
        if not files[0].is_file():
            print(f"apipe report: no ledger for session {session}", file=sys.stderr)
            return 2
    elif not files:
        print(f"apipe report: no ledger files under {runs}", file=sys.stderr)
        return 2
    elif not show_all:
        files = files[-1:]
    entries: list[dict] = []
    for f in files:
        entries.extend(parse_lines(f.read_text(encoding="utf-8", errors="replace").splitlines()))
    print(format_table(summarize(entries)))
    return 0


def tools_report_main(repo: Path, session: str | None, show_all: bool) -> int:
    """`apipe report tools`: Bash calls, shell-search and poll counts per session."""
    runs = Path(repo) / ".apipe" / "runs"
    files = sorted(runs.glob("*.jsonl"), key=lambda p: p.stat().st_mtime) if runs.is_dir() else []
    if session:
        if not _SESSION_RE.fullmatch(session):
            print(f"apipe report: invalid session id {session!r}", file=sys.stderr)
            return 2
        files = [runs / f"{session}.jsonl"]
        if not files[0].is_file():
            print(f"apipe report: no ledger for session {session}", file=sys.stderr)
            return 2
    elif not files:
        print(f"apipe report: no ledger files under {runs}", file=sys.stderr)
        return 2
    elif not show_all:
        files = files[-1:]
    rows: list[tuple[str, int, int, int]] = []
    for f in files:
        calls = search = poll = 0
        for entry in parse_lines(f.read_text(encoding="utf-8", errors="replace").splitlines()):
            if entry.get("tool") not in ("Bash", "PowerShell") or entry.get("event") == "guard_refusal":
                continue
            calls += 1
            misuse = entry.get("misuse")
            if isinstance(misuse, list):
                search += "shell-search" in misuse
                poll += "poll" in misuse
        if calls:
            rows.append((f.stem, calls, search, poll))
    if not rows:
        print("no tool-misuse data recorded")
        return 0
    print("session  bash-calls  shell-search  poll")
    for name, calls, search, poll in rows:
        print(f"{name}  {calls}  {search}  {poll}")
    return 0


def guard_report_main(repo: Path, session: str | None) -> int:
    """`apipe report guard`: refusals per rule id, with the top command shapes."""
    runs = Path(repo) / ".apipe" / "runs"
    if session:
        if not _SESSION_RE.fullmatch(session):
            print(f"apipe report: invalid session id {session!r}", file=sys.stderr)
            return 2
        files = [runs / f"{session}.jsonl"]
        if not files[0].is_file():
            print(f"apipe report: no ledger for session {session}", file=sys.stderr)
            return 2
    else:
        files = sorted(runs.glob("*.jsonl")) if runs.is_dir() else []
        if not files:
            print(f"apipe report: no ledger files under {runs}", file=sys.stderr)
            return 2
    per_rule: dict[str, dict[str, int]] = {}
    for f in files:
        with open(f, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(obj, dict) or obj.get("event") != "guard_refusal":
                    continue
                rule = obj.get("rule_id") if isinstance(obj.get("rule_id"), str) else "other"
                shape = obj.get("shape") if isinstance(obj.get("shape"), str) else "?"
                shapes = per_rule.setdefault(rule, {})
                shapes[shape] = shapes.get(shape, 0) + 1
    if not per_rule:
        print("no guard refusals recorded")
        return 0
    totals = {rule: sum(shapes.values()) for rule, shapes in per_rule.items()}
    for rule in sorted(totals, key=lambda r: (-totals[r], r)):
        print(f"{rule}  {totals[rule]}")
        top = sorted(per_rule[rule].items(), key=lambda kv: (-kv[1], kv[0]))[:5]
        for shape, count in top:
            print(f"    {count}  {shape}")
    return 0


if __name__ == "__main__":
    sys.exit(hook_main())
