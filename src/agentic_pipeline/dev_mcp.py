"""apipe-dev-mcp — dev-only MCP tools that run the shell routines agents keep re-writing.

This is NOT the `apipe-mcp` surface. `apipe-mcp` is read-only by contract and
every tool there is an `apipe` CLI operation. The tools here run processes:
`git`, `gh`, `uv` and `wsl`. Each returns a small JSON summary instead of the
raw output, because a subagent that pipes a 25-minute pytest run through
`tail` spends its context on noise.

None of these tools writes the repository's tracked files or GitHub:

- `wsl_pytest` snapshots the worktree into a temporary git index (the real
  index is untouched) and replaces `~/w/<worktree-name>` inside the
  `hermes-runner` WSL distro;
- `run_gates` lets `run_gate.py` write its gitignored
  `.apipe/artifacts/last-check.json`;
- `run_gates` and `diff_summary` fetch the base branch by default, which
  updates a remote-tracking ref.

Bounds: every result is a JSON object capped at `max_bytes` UTF-8 bytes
(default 4096). Lists are cut on whole rows with `bound_rows`, and a cut list
is named in `omitted` with its dropped row and byte counts, never shortened
silently.

Transport: the stdio JSON-RPC plumbing (`_Inbox`, `_send`, `_content`,
`_result`, `bound_rows`) is imported from `mcp_server`, unchanged.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

from . import dev_slots
from .g0 import _header_block, diff_header_paths, split_diff_lines
from .mcp_server import (
    DEFAULT_PROTOCOL_VERSION,
    _content,
    _Inbox,
    _is_cancellation_of,
    _result,
    _row_bytes,
    _send,
    bound_rows,
)

SERVER_NAME = "apipe-dev-mcp"
SERVER_VERSION = "0.2.0"
DEFAULT_MAX_BYTES = 4096
MIN_MAX_BYTES = 512
WSL_DISTRO = "hermes-runner"
WSL_USER = "dev"
DEFAULT_GATES = ("secrets", "g0-laziness", "db-guard", "pr-checklist",
                 "supply-chain", "decision-citation")
BODY_GATES = {"pr-checklist", "decision-citation"}
LINE_CLIP = 240

Cancel = Callable[[], bool]


class ToolError(Exception):
    """A refusal the caller can act on: a bad argument or a failed command."""


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------

_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def _clip(text: str, limit: int = LINE_CLIP) -> str:
    text = _ANSI.sub("", text).rstrip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _tail(lines: list[str], count: int) -> list[str]:
    kept = [_clip(line) for line in lines if line.strip()]
    return kept[-count:] if count > 0 else []


def _bytes(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def bound_payload(payload: dict[str, Any], list_keys: tuple[str, ...], max_bytes: int) -> dict[str, Any]:
    """Fit `payload` into `max_bytes`, cutting the named lists on whole rows.

    Lists are filled in `list_keys` order, so the first key is the last to lose
    rows. A cut list is reported in `omitted` as `{rows, bytes}`.
    """
    fixed = {k: v for k, v in payload.items() if k not in list_keys}
    # Room for the list keys, the omitted marker and the truncated flag.
    overhead = 40 + sum(len(k) + 48 for k in list_keys)
    budget = max_bytes - _bytes(fixed) - overhead
    omitted: dict[str, dict[str, int]] = {}
    out = dict(fixed)
    for key in list_keys:
        rows = list(payload.get(key) or [])
        kept, dropped_bytes, _ = bound_rows(rows, max_rows=len(rows), max_bytes=max(budget, 0))
        budget -= sum(_row_bytes(row) + 1 for row in kept)
        out[key] = kept
        if len(kept) < len(rows):
            omitted[key] = {"rows": len(rows) - len(kept), "bytes": dropped_bytes}
    out["truncated"] = bool(omitted)
    if omitted:
        out["omitted"] = omitted
    return out


def _run(
    cmd: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    timeout: float = 120,
    is_cancelled: Cancel | None = None,
    stdin: Any = None,
    info: dict[str, Any] | None = None,
) -> tuple[int, str, str]:
    """Run a command; returns (exit code, stdout, stderr), decoded as UTF-8.

    Exit code -1 means the command was killed: cancelled or past `timeout`.
    The whole process tree is killed. `info["timed_out"]` is set when the
    wall-clock `timeout` was the reason; output up to the kill is returned.
    Progress is reported to the client (if it asked) while the command runs.
    """
    popen_extra: dict[str, Any] = {}
    if sys.platform != "win32":
        popen_extra["start_new_session"] = True
    try:
        proc = subprocess.Popen(
            cmd, cwd=cwd, env=env, stdin=stdin if stdin is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, **popen_extra,
        )
    except OSError as exc:
        raise ToolError(f"cannot start {cmd[0]}: {exc}") from exc
    started = time.monotonic()
    deadline = started + timeout
    while True:
        try:
            out, err = proc.communicate(timeout=1)
            break
        except subprocess.TimeoutExpired:
            timed_out = time.monotonic() > deadline
            if (is_cancelled is not None and is_cancelled()) or timed_out:
                if info is not None:
                    info["timed_out"] = timed_out
                _kill_tree(proc)
                out, err = proc.communicate()
                return -1, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")
            report_progress(f"running {round(time.monotonic() - started)}s")
    return proc.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill `proc` and its descendants (taskkill /T on Windows, killpg on POSIX)."""
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, check=False)
    else:
        import signal

        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
    proc.kill()


# Progress notifications. MCP lets a client pass `_meta.progressToken` in a
# request; the server may then send `notifications/progress`, which resets
# Claude Code's idle timeout. This server is single-request-at-a-time, so a
# module-level reporter set by `_tools_call` is enough.
PROGRESS_EVERY_S = 30.0
PROGRESS_METHOD = "notifications/" + "progress"
_progress_state: dict[str, Any] = {"token": None, "n": 0, "last": 0.0}


def report_progress(message: str, *, force: bool = False) -> None:
    token = _progress_state["token"]
    now = time.monotonic()
    if token is None or (not force and now - _progress_state["last"] < PROGRESS_EVERY_S):
        return
    _progress_state["last"] = now
    _progress_state["n"] += 1
    params = {"progressToken": token, "progress": _progress_state["n"], "message": message}
    _send({"jsonrpc": "2.0", "method": PROGRESS_METHOD, "params": params})


def _worktree(arguments: dict[str, Any]) -> Path:
    value = arguments.get("worktree")
    if not isinstance(value, str) or not value.strip():
        raise ToolError("worktree is required: the checkout to act on, as an absolute path")
    path = Path(value).expanduser()
    if not path.is_dir():
        raise ToolError(f"worktree does not exist or is not a directory: {value}")
    return path.resolve()


def _max_bytes(arguments: dict[str, Any]) -> int:
    value = arguments.get("max_bytes", DEFAULT_MAX_BYTES)
    if not isinstance(value, int) or isinstance(value, bool) or value < MIN_MAX_BYTES:
        raise ToolError(f"max_bytes must be an integer >= {MIN_MAX_BYTES}")
    return value


def _base(arguments: dict[str, Any]) -> str:
    base = arguments.get("base") or "main"
    if not isinstance(base, str) or not re.fullmatch(r"[A-Za-z0-9._/-]+", base) or ".." in base:
        raise ToolError(f"base must be a branch name: {base!r}")
    return base


def _fetch_base(worktree: Path, base: str, arguments: dict[str, Any], is_cancelled: Cancel) -> str | None:
    if arguments.get("fetch", True) is False:
        return None
    code, _out, err = _run(["git", "fetch", "--no-tags", "--quiet", "origin", base],
                           cwd=worktree, timeout=120, is_cancelled=is_cancelled)
    return None if code == 0 else _clip(f"git fetch origin {base} failed: {err.strip()}")


def _gh_json(args: list[str], cwd: Path, is_cancelled: Cancel) -> Any:
    """`gh ... --json` output, parsed. gh exits non-zero for failing or pending
    checks while still printing JSON, so stdout decides, not the exit code."""
    code, out, err = _run(["gh", *args], cwd=cwd, timeout=120, is_cancelled=is_cancelled)
    try:
        return json.loads(out)
    except ValueError:
        raise ToolError(_clip(f"gh {' '.join(args[:3])} failed (exit {code}): {err.strip() or out.strip()}", 600))


# --------------------------------------------------------------------------
# parsers (pure, tested against fixture text)
# --------------------------------------------------------------------------

_COUNT = re.compile(r"(\d+) (passed|failed|skipped|errors?|xfailed|xpassed|deselected|warnings?)\b")
_DURATION = re.compile(r"\bin \d+(?:\.\d+)?s\b")
_SUMMARY_ITEM = re.compile(r"^(FAILED|ERROR) (.+?)(?: - (.*))?$")
_SECTION = re.compile(r"^=+ (.+?) =+$")
_BLOCK = re.compile(r"^_{3,} (.+?) _{3,}$")


def parse_pytest(text: str, *, tail_lines: int = 12) -> dict[str, Any]:
    """Counts, failing node ids and traceback tails from `pytest -q -rfE` output."""
    lines = [_ANSI.sub("", line).rstrip("\r") for line in text.splitlines()]
    counts: dict[str, int] = {}
    summary_line = None
    for line in reversed(lines):
        stripped = line.strip("= ").strip()
        if _DURATION.search(stripped) and (_COUNT.search(stripped) or stripped.startswith("no tests ran")):
            summary_line = stripped
            for number, kind in _COUNT.findall(stripped):
                key = {"error": "errors", "warning": "warnings"}.get(kind, kind)
                counts[key] = counts.get(key, 0) + int(number)
            break

    # Failure/error blocks, keyed by their headline.
    blocks: list[tuple[str, list[str]]] = []
    in_section = False
    for line in lines:
        section = _SECTION.match(line)
        if section:
            in_section = section.group(1) in {"FAILURES", "ERRORS"}
            continue
        if not in_section:
            continue
        block = _BLOCK.match(line)
        if block:
            blocks.append((block.group(1), []))
        elif blocks:
            blocks[-1][1].append(line)

    # The short summary: restricted to its section when there is one.
    start = next((i for i, line in enumerate(lines)
                  if (m := _SECTION.match(line)) and "short test summary" in m.group(1)), None)
    summary_lines = lines[start + 1:] if start is not None else lines
    failures: list[dict[str, Any]] = []
    used: set[int] = set()
    for line in summary_lines:
        if start is not None and _SECTION.match(line):
            break
        item = _SUMMARY_ITEM.match(line)
        if not item:
            continue
        kind, node, message = item.groups()
        key = node.split("::", 1)[1].replace("::", ".") if "::" in node else node
        index = next((i for i, (title, _) in enumerate(blocks) if i not in used
                      and (title == key or title.endswith(" " + key))), None)
        entry: dict[str, Any] = {"id": node, "kind": "failed" if kind == "FAILED" else "error"}
        if message:
            entry["message"] = _clip(message, 200)
        if index is not None:
            used.add(index)
            entry["tail"] = _tail(blocks[index][1], tail_lines)
        failures.append(entry)
    for index, (title, body) in enumerate(blocks):
        if index not in used:
            failures.append({"id": None, "title": _clip(title, 200), "tail": _tail(body, tail_lines)})

    return {"summary_found": summary_line is not None, "summary": summary_line,
            "counts": counts, "failures": failures}


_GATE_HEAD = re.compile(r"^(PASS|FAIL|SKIP|WARN): (\S+)\s*$")


def parse_gate_output(text: str) -> dict[str, dict[str, Any]]:
    """`run_gate.py` stdout -> {gate: {status, findings}}. Findings are the
    indented lines `format_gate_report` prints under a gate's status line."""
    gates: dict[str, dict[str, Any]] = {}
    current: dict[str, Any] | None = None
    for raw in text.splitlines():
        line = _ANSI.sub("", raw).rstrip("\r")
        head = _GATE_HEAD.match(line.strip()) if not line.startswith("  ") else None
        if head:
            current = {"status": head.group(1), "findings": []}
            gates[head.group(2)] = current
        elif current is not None and line.startswith("  ") and line.strip():
            current["findings"].append(_clip(line.strip()))
        elif line.strip():
            current = None
    return gates


_LOG_LINE = re.compile(r"^([^\t]*)\t([^\t]*)\t﻿?(?:\d{4}-\d\d-\d\dT[\d:.]+Z ?)?(.*)$")


def split_failed_log(text: str) -> dict[str, list[str]]:
    """`gh run view --log-failed` output -> {job name: content lines}."""
    jobs: dict[str, list[str]] = {}
    for raw in text.splitlines():
        match = _LOG_LINE.match(raw.rstrip("\r"))
        if not match:
            continue
        job, _step, content = match.groups()
        jobs.setdefault(job, []).append(_ANSI.sub("", content))
    return jobs


def summarize_job_log(lines: list[str], *, tail_lines: int = 12) -> dict[str, Any]:
    """Only the parts of a failed job's log a fixer needs."""
    text = "\n".join(lines)
    result: dict[str, Any] = {}
    pytest = parse_pytest(text, tail_lines=tail_lines)
    if pytest["summary_found"] or pytest["failures"]:
        result["pytest"] = pytest
    gates = {name: gate for name, gate in parse_gate_output(text).items() if gate["status"] != "PASS"}
    if gates:
        result["gates"] = gates
    errors = [_clip(line.split("##[error]", 1)[1]) for line in lines if "##[error]" in line]
    if errors:
        result["errors"] = errors[-5:]
    if "pytest" not in result and "gates" not in result:
        result["tail"] = _tail([line for line in lines if "##[" not in line], tail_lines)
    return result


def acceptance_counts(body: str) -> dict[str, int]:
    """Ticked and unticked checkboxes under `## Acceptance`."""
    section = re.search(r"^##\s+Acceptance\s*$(.*?)(?=^##\s|\Z)", body or "", re.M | re.S)
    text = section.group(1) if section else ""
    ticked = len(re.findall(r"^\s*[-*] \[[xX]\]", text, re.M))
    unticked = len(re.findall(r"^\s*[-*] \[ \]", text, re.M))
    return {"ticked": ticked, "unticked": unticked, "section_found": bool(section)}


_VERDICT = re.compile(r"^\W*VERDICT:\W*(APPROVE|REQUEST_CHANGES|CANNOT_JUDGE)\b", re.M)
_HEAD_LINE = re.compile(r"^\W*HEAD:\W*([0-9a-f]{7,40})\b", re.M)
# Verdict lines posted on PRs, heading or plain, with optional bold:
# "## qa-judge (Sonnet), round 1 (`2673bbd`): APPROVE",
# "**qa-judge round 2: APPROVE** at head `<sha>`", "qa-judge verdict: **APPROVE** on head `<sha>`."
_VERDICT_HEADING = re.compile(
    r"^(?P<pre>[ \t#*_]*)qa-judge\b(?P<rest>[^\n]*?)[ \t]*:[ \t*_`]*"
    r"(?P<verdict>APPROVE|REQUEST_CHANGES|CANNOT_JUDGE)\b(?P<tail>[^\n]*)$", re.M)
_ROUND = re.compile(r"\bround[ \t]+(\d+)", re.I)
# A SHA after head/at/on, or in backticks, needs no digit; a bare one does.
_ANCHORED_SHA = re.compile(
    r"(?:\b(?:head|at|on)[ \t]+`?|`)([0-9a-f]{7,40})\b`?(?![0-9a-zA-Z])", re.I)
_BARE_SHA = re.compile(r"\b((?=[0-9a-f]*\d)[0-9a-f]{7,40})\b")
_ANCHOR_WORD = re.compile(r"\b(?:at|on)[ \t]+(?:head[ \t]+)?`?[0-9a-f]{7,40}\b", re.I)
_VERDICT_WORD = re.compile(r"\bverdict\b", re.I)


def _short_sha(text: str) -> str | None:
    sha = _ANCHORED_SHA.search(text) or _BARE_SHA.search(text)
    return sha.group(1) if sha else None


def _is_verdict_line(match: re.Match[str]) -> bool:
    """Headings count as is; other lines also need `verdict`, `round N` or `at|on [head] <sha>`."""
    if "#" in match.group("pre"):
        return True
    text = match.group("rest") + " " + match.group("tail")
    return bool(_VERDICT_WORD.search(text) or _ROUND.search(text) or _ANCHOR_WORD.search(text))


def last_verdict(items: list[dict[str, Any]], head_sha: str) -> dict[str, Any] | None:
    """The newest comment or review carrying a qa-judge `VERDICT:` line."""
    found = None
    for item in sorted(items, key=lambda i: i.get("createdAt") or i.get("submittedAt") or ""):
        body = item.get("body") or ""
        verdicts = _VERDICT.findall(body)
        head = _HEAD_LINE.search(body)
        judged = head.group(1) if head else None
        matches = [m for m in _VERDICT_HEADING.finditer(body) if _is_verdict_line(m)]
        line_round = line_sha = None
        if matches:
            line = matches[-1]
            text = line.group("rest") + " " + line.group("tail")
            rnd = _ROUND.search(text)
            line_round = int(rnd.group(1)) if rnd else None
            line_sha = _short_sha(text)
        if not verdicts:
            if not matches:
                continue
            verdicts = [matches[-1].group("verdict")]
            judged = line_sha or judged
        else:
            judged = judged or line_sha
        round_no = line_round
        found = {
            "verdict": verdicts[-1],
            "round": round_no,
            "head": judged,
            "head_matches": bool(judged) and head_sha.startswith(judged),
            "author": (item.get("author") or {}).get("login"),
            "at": item.get("createdAt") or item.get("submittedAt"),
        }
    return found


def summarize_checks(all_checks: list[dict[str, Any]], required: list[dict[str, Any]]) -> dict[str, Any]:
    """`gh pr checks --json` rows -> counts and failing/pending names, split by required."""
    def key(check: dict[str, Any]) -> tuple[str, str]:
        return (check.get("workflow") or "", check.get("name") or "")

    required_keys = {key(c) for c in required}

    def group(rows: list[dict[str, Any]]) -> dict[str, Any]:
        buckets: dict[str, int] = {}
        failing: list[str] = []
        pending: list[str] = []
        for check in rows:
            bucket = check.get("bucket") or "unknown"
            buckets[bucket] = buckets.get(bucket, 0) + 1
            name = check.get("name") or "?"
            if bucket in {"fail", "cancel"}:
                failing.append(name)
            elif bucket == "pending":
                pending.append(name)
        return {"buckets": buckets, "failing": failing, "pending": pending}

    return {
        "required": group(required),
        "other": group([c for c in all_checks if key(c) not in required_keys]),
    }


_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@ ?(.*)$")


def parse_hunk_headers(diff: str) -> list[dict[str, Any]]:
    """`git diff -U0` -> [{file, hunks: ["-a,b +c,d ctx", ...]}]."""
    files: list[dict[str, Any]] = []
    all_lines = split_diff_lines(diff)
    for idx, line in enumerate(all_lines):
        line = line.rstrip("\r")  # a diff line ends at LF only
        if line.startswith("diff --git "):
            found = diff_header_paths(_header_block(all_lines, idx))
            if found:  # the shared header parser: quoted paths, a space in a name
                name = found[1]
            else:
                match = re.match(r"^diff --git a/(.*?) b/(.*)$", line)
                name = match.group(2) if match else line[11:]
            files.append({"file": name, "hunks": []})
        elif line.startswith("@@") and files:
            match = _HUNK.match(line)
            if match:
                a, b, c, d, ctx = match.groups()
                text = f"-{a},{b or 1} +{c},{d or 1}"
                if ctx.strip():
                    text += " " + _clip(ctx.strip(), 80)
                files[-1]["hunks"].append(text)
    return files


# --------------------------------------------------------------------------
# tool bodies
# --------------------------------------------------------------------------

_SAFE_NAME = re.compile(r"^[A-Za-z0-9._-]+$")


def _pytest_args(arguments: dict[str, Any]) -> list[str]:
    raw = arguments.get("args", [])
    if isinstance(raw, str):
        args = shlex.split(raw)
    elif isinstance(raw, list) and all(isinstance(a, str) for a in raw):
        args = list(raw)
    else:
        raise ToolError("args must be a string or a list of strings (pytest arguments)")
    if "-q" not in args and "--quiet" not in args:
        args.insert(0, "-q")
    if not any(a.startswith("-r") for a in args):
        args.insert(0, "-rfE")
    return args


def remote_pytest_script(name: str, args: list[str], timeout_s: int) -> str:
    """The bash the distro runs: a fresh copy of the snapshot, then pytest."""
    quoted = " ".join(shlex.quote(a) for a in args)
    return (
        f"rm -rf ~/w/{name} && mkdir -p ~/w/{name} && cd ~/w/{name} && tar xf - "
        "&& git init -q && git add -A >/dev/null 2>&1 "
        "&& git -c user.name=t -c user.email=t@example.invalid commit -qm snapshot "
        "&& UV_PYTHON=3.12 uv sync --frozen -q "
        f"&& PYTHONPATH=src timeout {timeout_s} uv run pytest {quoted}"
    )


def _snapshot_tree(worktree: Path, is_cancelled: Cancel) -> str:
    """Tracked and untracked files as a tree, through a throwaway index."""
    code, out, err = _run(["git", "rev-parse", "--git-path", "index"], cwd=worktree)
    if code != 0:
        raise ToolError(_clip(f"not a git worktree: {err.strip()}"))
    index = Path(out.strip())
    if not index.is_absolute():
        index = worktree / index
    fd, tmp = tempfile.mkstemp(prefix="apipe-dev-index-")
    os.close(fd)
    try:
        if index.is_file():
            Path(tmp).write_bytes(index.read_bytes())
        else:
            os.unlink(tmp)
        env = {**os.environ, "GIT_INDEX_FILE": tmp}
        code, _out, err = _run(["git", "add", "-A"], cwd=worktree, env=env, timeout=300,
                               is_cancelled=is_cancelled)
        if code != 0:
            raise ToolError(_clip(f"git add -A (temporary index) failed: {err.strip()}"))
        code, tree, err = _run(["git", "write-tree"], cwd=worktree, env=env)
        if code != 0:
            raise ToolError(_clip(f"git write-tree failed: {err.strip()}"))
        return tree.strip()
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _wsl_pytest(arguments: dict[str, Any], is_cancelled: Cancel) -> tuple[dict[str, Any], tuple[str, ...]]:
    worktree = _worktree(arguments)
    name = worktree.name
    if not _SAFE_NAME.match(name) or name in {".", ".."}:
        raise ToolError(f"worktree folder name is not safe as ~/w/<name>: {name!r}")
    timeout_arg = arguments.get("timeout_s")
    if timeout_arg is not None and (
            not isinstance(timeout_arg, int) or isinstance(timeout_arg, bool)
            or not 1 <= timeout_arg <= 6 * 3600):
        raise ToolError("timeout_s must be an integer between 1 and 21600")
    run_limit = timeout_arg if timeout_arg is not None else dev_slots.run_limit_s()
    tail_lines = arguments.get("tail_lines", 12)
    if not isinstance(tail_lines, int) or isinstance(tail_lines, bool) or tail_lines < 0:
        raise ToolError("tail_lines must be a non-negative integer")
    args = _pytest_args(arguments)

    started = time.monotonic()
    wait_s = dev_slots.wait_limit_s()
    slot, waited, holders = dev_slots.acquire(
        str(worktree), wait_s=wait_s, is_cancelled=is_cancelled,
        on_wait=lambda w: report_progress(f"waiting for a test slot {round(w)}s"),
    )
    if slot is None:
        return {
            "busy": True,
            "message": "busy: another test run holds the slot",
            "holders": holders,
            "waited_s": round(waited),
            "slots": dev_slots.slot_count(),
            "exit_code": None,
            "killed": False,
            "timed_out": False,
        }, ("holders",)
    try:
        # Wait + run stays under the client's idle timeout.
        limit = int(dev_slots.clamp_run(run_limit, waited))
        tree = _snapshot_tree(worktree, is_cancelled)
        archive = subprocess.Popen(
            ["git", "-c", "core.autocrlf=false", "archive", "--format=tar", tree],
            cwd=worktree, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        info: dict[str, Any] = {}
        try:
            env = {**os.environ, "MSYS_NO_PATHCONV": "1"}
            # The remote `timeout` gets a little less than the wall clock so
            # pytest's own report usually wins over the hard kill.
            script = remote_pytest_script(name, args, max(1, limit - 60))
            code, out, err = _run(
                ["wsl", "-d", WSL_DISTRO, "-u", WSL_USER, "--", "bash", "-c", script],
                env=env, timeout=limit, is_cancelled=is_cancelled, stdin=archive.stdout,
                info=info,
            )
        finally:
            if archive.stdout is not None:
                archive.stdout.close()
            archive.wait()
    finally:
        slot.release()

    parsed = parse_pytest(out, tail_lines=tail_lines)
    hard_timeout = bool(info.get("timed_out"))
    payload: dict[str, Any] = {
        "exit_code": code,
        "killed": code == -1,
        "timed_out": code == 124 or hard_timeout,
        "waited_s": round(waited),
        "run_limit_s": limit,
        "tree": tree,
        "remote_dir": f"~/w/{name}",
        "args": args,
        "seconds": round(time.monotonic() - started),
        "summary": parsed["summary"],
        "counts": parsed["counts"],
        "failures": parsed["failures"],
    }
    if not parsed["summary_found"] or hard_timeout:
        # Setup failed or pytest never reported: the last lines say why.
        payload["output_tail"] = _tail((out + "\n" + err).splitlines(), 25)
    return payload, ("failures", "output_tail")


def _pr_number(value: Any) -> str:
    text = str(value or "").strip().lstrip("#")
    if not text.isdigit():
        raise ToolError(f"pr must be a PR number: {value!r}")
    return text


def _repo_args(arguments: dict[str, Any]) -> list[str]:
    repo = arguments.get("repo")
    if repo is None:
        return []
    if not isinstance(repo, str) or not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        raise ToolError(f"repo must be OWNER/NAME: {repo!r}")
    return ["-R", repo]


def _pr_state(arguments: dict[str, Any], is_cancelled: Cancel) -> tuple[dict[str, Any], tuple[str, ...]]:
    worktree = _worktree(arguments)
    pr = _pr_number(arguments.get("pr"))
    repo = _repo_args(arguments)
    view = _gh_json(["pr", "view", pr, *repo, "--json",
                     "number,state,url,headRefName,headRefOid,baseRefName,mergeable,"
                     "mergeStateStatus,isDraft,body,comments,reviews"], worktree, is_cancelled)
    head = view.get("headRefOid") or ""
    try:
        all_checks = _gh_json(["pr", "checks", pr, *repo, "--json", "name,state,bucket,workflow"],
                              worktree, is_cancelled)
    except ToolError:
        all_checks = []  # gh refuses when the head has no checks yet
    try:
        required = _gh_json(["pr", "checks", pr, *repo, "--required", "--json",
                             "name,state,bucket,workflow"], worktree, is_cancelled)
    except ToolError:
        required = []  # gh refuses when the base branch requires no check
    code, local, _err = _run(["git", "rev-parse", "HEAD"], cwd=worktree)
    local_head = local.strip() if code == 0 else None
    checks = summarize_checks(all_checks or [], required or [])
    payload = {
        "pr": int(pr),
        "url": view.get("url"),
        "state": view.get("state"),
        "draft": view.get("isDraft"),
        "head_ref": view.get("headRefName"),
        "head_sha": head,
        "base_ref": view.get("baseRefName"),
        "local_head": local_head,
        "local_head_matches": local_head == head,
        "mergeable": view.get("mergeable"),
        "merge_state": view.get("mergeStateStatus"),
        "checks_for_sha": head,
        "required_checks": checks["required"],
        "other_checks": checks["other"],
        "acceptance": acceptance_counts(view.get("body") or ""),
        "qa_verdict": last_verdict(list(view.get("comments") or []) + list(view.get("reviews") or []),
                                   head),
    }
    return payload, ()


_RUN_URL = re.compile(r"/actions/runs/(\d+)")


def _ci_failure(arguments: dict[str, Any], is_cancelled: Cancel) -> tuple[dict[str, Any], tuple[str, ...]]:
    worktree = _worktree(arguments)
    repo = _repo_args(arguments)
    target = str(arguments.get("pr_or_run") or "").strip()
    tail_lines = arguments.get("tail_lines", 12)
    if not isinstance(tail_lines, int) or isinstance(tail_lines, bool) or tail_lines < 0:
        raise ToolError("tail_lines must be a non-negative integer")
    kind, _, value = target.partition(":") if ":" in target else ("", "", target)
    value = value.lstrip("#")
    if not value.isdigit():
        raise ToolError("pr_or_run must be a PR number, a run id, `pr:N` or `run:ID`")
    if not kind:
        kind = "run" if len(value) >= 8 else "pr"

    payload: dict[str, Any] = {"target": f"{kind}:{value}"}
    if kind == "pr":
        view = _gh_json(["pr", "view", value, *repo, "--json", "headRefOid"], worktree, is_cancelled)
        payload["head_sha"] = view.get("headRefOid")
        checks = _gh_json(["pr", "checks", value, *repo, "--json", "name,bucket,link"],
                          worktree, is_cancelled)
        run_ids = sorted({m.group(1) for c in checks or [] if c.get("bucket") in {"fail", "cancel"}
                          and (m := _RUN_URL.search(c.get("link") or ""))})
    elif kind == "run":
        run_ids = [value]
    else:
        raise ToolError(f"unknown target kind {kind!r}: use pr: or run:")

    jobs: list[dict[str, Any]] = []
    for run_id in run_ids:
        run = _gh_json(["run", "view", run_id, *repo, "--json", "headSha,conclusion,jobs,workflowName"],
                       worktree, is_cancelled)
        failed = [j.get("name") for j in run.get("jobs") or []
                  if j.get("conclusion") in {"failure", "cancelled", "timed_out"}]
        _code, log, _err = _run(["gh", "run", "view", run_id, *repo, "--log-failed"], cwd=worktree,
                                timeout=300, is_cancelled=is_cancelled)
        logs = split_failed_log(log)
        for name in failed or list(logs):
            entry: dict[str, Any] = {"run": int(run_id), "head_sha": run.get("headSha"),
                                     "workflow": run.get("workflowName"), "job": name}
            entry.update(summarize_job_log(logs.get(name, []), tail_lines=tail_lines))
            jobs.append(entry)
    payload["failed_jobs"] = jobs
    if not run_ids:
        payload["note"] = "no failing check links a workflow run"
    return payload, ("failed_jobs",)


def _gate_env(arguments: dict[str, Any], base: str, worktree: Path, gates: list[str],
              is_cancelled: Cancel) -> tuple[dict[str, str], str | None]:
    env = {**os.environ, "APIPE_DIFF_SOURCE": f"refs/remotes/origin/{base}...HEAD", "PYTHONUTF8": "1"}
    for name in ("GITHUB_EVENT_PATH", "GITHUB_EVENT_NAME", "GITHUB_BASE_REF"):
        env.pop(name, None)
    if not set(gates) & BODY_GATES:
        return env, None
    body: str | None = None
    if arguments.get("pr") is not None:
        view = _gh_json(["pr", "view", _pr_number(arguments["pr"]), *_repo_args(arguments),
                         "--json", "body"], worktree, is_cancelled)
        body = view.get("body") or ""
    elif isinstance(arguments.get("body_file"), str):
        body = Path(arguments["body_file"]).read_text(encoding="utf-8")
    if body is None:
        return env, None
    fd, event = tempfile.mkstemp(prefix="apipe-dev-event-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"pull_request": {"body": body}}, fh)
    env["GITHUB_EVENT_PATH"] = event
    env["GITHUB_EVENT_NAME"] = "pull_request"
    return env, event


def _run_gates(arguments: dict[str, Any], is_cancelled: Cancel) -> tuple[dict[str, Any], tuple[str, ...]]:
    worktree = _worktree(arguments)
    base = _base(arguments)
    gates = arguments.get("gates") or list(DEFAULT_GATES)
    if not isinstance(gates, list) or not all(isinstance(g, str) and re.fullmatch(r"[\w-]+", g) for g in gates):
        raise ToolError("gates must be a list of gate names")
    fetch_error = _fetch_base(worktree, base, arguments, is_cancelled)
    env, event = _gate_env(arguments, base, worktree, gates, is_cancelled)
    try:
        code, out, err = _run(
            ["uv", "run", "--no-project", "--python", "3.12", "--with", "pyyaml==6.0.3",
             "python", ".apipe/pipeline/run_gate.py", *gates],
            cwd=worktree, env=env, timeout=900, is_cancelled=is_cancelled,
        )
    finally:
        if event:
            os.unlink(event)
    parsed = parse_gate_output(out)
    rows = []
    for gate in gates:
        found = parsed.get(gate)
        row: dict[str, Any] = {"gate": gate, "status": found["status"] if found else "NOT_RUN"}
        if found and found["status"] != "PASS" and found["findings"]:
            row["findings"] = found["findings"]
        rows.append(row)
    # Failures first, so the byte cap drops passes before findings.
    rows.sort(key=lambda r: {"FAIL": 0, "WARN": 1, "NOT_RUN": 2, "SKIP": 3}.get(r["status"], 4))
    payload: dict[str, Any] = {
        "exit_code": code,
        "diff_source": env["APIPE_DIFF_SOURCE"],
        "pr_body": "from PR" if arguments.get("pr") is not None else (
            "from body_file" if arguments.get("body_file") else "none (body gates see no PR)"),
        "passed": sorted(r["gate"] for r in rows if r["status"] == "PASS"),
        "gates": [r for r in rows if r["status"] != "PASS"],
    }
    if fetch_error:
        payload["fetch_error"] = fetch_error
    if code not in (0, 1) or not parsed:
        payload["stderr_tail"] = _tail(err.splitlines(), 15)
    return payload, ("gates", "stderr_tail")


def _diff_summary(arguments: dict[str, Any], is_cancelled: Cancel) -> tuple[dict[str, Any], tuple[str, ...]]:
    worktree = _worktree(arguments)
    base = _base(arguments)
    fetch_error = _fetch_base(worktree, base, arguments, is_cancelled)
    spec = f"refs/remotes/origin/{base}...HEAD"
    code, stat, err = _run(["git", "diff", "--stat=160", spec], cwd=worktree, is_cancelled=is_cancelled)
    if code != 0:
        raise ToolError(_clip(f"git diff {spec} failed: {err.strip()}", 600))
    _code, diff, _err = _run(["git", "diff", "-U0", "--no-color", spec], cwd=worktree,
                             is_cancelled=is_cancelled)
    stat_lines = [line.rstrip() for line in stat.splitlines() if line.strip()]
    max_hunks = arguments.get("max_hunks_per_file", 15)
    files = []
    for entry in parse_hunk_headers(diff):
        hunks = entry["hunks"]
        if isinstance(max_hunks, int) and len(hunks) > max_hunks:
            entry = {"file": entry["file"], "hunks": hunks[:max_hunks],
                     "more_hunks": len(hunks) - max_hunks}
        files.append(entry)
    payload: dict[str, Any] = {
        "diff_source": spec,
        "stat_total": stat_lines[-1].strip() if stat_lines else "no changes",
        "files": files,
        "stat": stat_lines[:-1],
    }
    if fetch_error:
        payload["fetch_error"] = fetch_error
    return payload, ("files", "stat")


# --------------------------------------------------------------------------
# the published surface
# --------------------------------------------------------------------------

_WORKTREE = {"type": "string", "description": "Absolute path of the worktree to act on."}
_MAX_BYTES = {"type": "integer", "minimum": MIN_MAX_BYTES, "default": DEFAULT_MAX_BYTES,
              "description": "UTF-8 byte cap on the returned JSON (lists are cut on whole rows)."}
_BASE = {"type": "string", "default": "main", "description": "Base branch; the diff is origin/<base>...HEAD."}
_FETCH = {"type": "boolean", "default": True, "description": "git fetch origin <base> first."}
_REPO = {"type": "string", "description": "OWNER/NAME for gh; default: the worktree's remote."}
_TAIL = {"type": "integer", "minimum": 0, "default": 12, "description": "Traceback lines kept per failure."}


def _schema(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": {**properties, "max_bytes": _MAX_BYTES},
            "required": required, "additionalProperties": False}


_TABLE: tuple[tuple[str, str, dict[str, Any], Callable], ...] = (
    (
        "wsl_pytest",
        "Run pytest on a snapshot of the worktree (tracked + untracked files, LF) inside the "
        "hermes-runner WSL distro, as CI does. Returns exit code, pass/fail/skip/error counts, "
        "failing node ids and the last lines of each traceback. Use instead of `wsl ... pytest | tail`.",
        _schema({
            "worktree": _WORKTREE,
            "args": {"description": "pytest arguments, a list or one shell-quoted string. "
                                    "`-q -rfE` are added when missing.",
                     "anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}]},
            "timeout_s": {"type": "integer", "minimum": 1,
                          "description": "Wall-clock limit of the run in seconds (default "
                                         "APIPE_DEV_TEST_TIMEOUT_S, 1500); clamped so slot "
                                         "wait + run stays under 1700 s."},
            "tail_lines": _TAIL,
        }, ["worktree"]),
        _wsl_pytest,
    ),
    (
        "pr_state",
        "One PR's state for its current head: head SHA, base, whether the local HEAD equals the "
        "head, mergeability, required and other checks (failing and pending named), acceptance "
        "checkbox counts, and the last qa-judge VERDICT line. Use instead of several `gh pr` calls.",
        _schema({"worktree": _WORKTREE, "pr": {"type": ["integer", "string"]}, "repo": _REPO},
                ["worktree", "pr"]),
        _pr_state,
    ),
    (
        "ci_failure",
        "Why CI failed: the failed jobs of a PR's failing runs (or of one run), with only the "
        "pytest summary, failure tails, gate findings and ##[error] lines from --log-failed.",
        _schema({
            "worktree": _WORKTREE,
            "pr_or_run": {"type": ["integer", "string"],
                          "description": "PR number, run id, `pr:N` or `run:ID`. Bare numbers of 8+ "
                                         "digits are run ids."},
            "repo": _REPO,
            "tail_lines": _TAIL,
        }, ["worktree", "pr_or_run"]),
        _ci_failure,
    ),
    (
        "run_gates",
        "Run the diff gates via .apipe/pipeline/run_gate.py with "
        "APIPE_DIFF_SOURCE=refs/remotes/origin/<base>...HEAD. Returns the passing gate names and "
        "only the findings of the others. Pass `pr` (or `body_file`) so pr-checklist and "
        "decision-citation see the PR body.",
        _schema({
            "worktree": _WORKTREE,
            "base": _BASE,
            "gates": {"type": "array", "items": {"type": "string"}, "default": list(DEFAULT_GATES)},
            "pr": {"type": ["integer", "string"], "description": "Read the PR body from this PR."},
            "body_file": {"type": "string", "description": "Read the PR body from this file."},
            "repo": _REPO,
            "fetch": _FETCH,
        }, ["worktree"]),
        _run_gates,
    ),
    (
        "diff_summary",
        "The branch's change against its base: `git diff --stat` and the hunk headers per file. "
        "Read the files you need afterwards with Read offset/limit.",
        _schema({
            "worktree": _WORKTREE,
            "base": _BASE,
            "fetch": _FETCH,
            "max_hunks_per_file": {"type": "integer", "minimum": 1, "default": 15},
        }, ["worktree"]),
        _diff_summary,
    ),
)

TOOLS: tuple[dict[str, Any], ...] = tuple(
    {"name": name, "description": description, "inputSchema": schema}
    for name, description, schema, _handler in _TABLE
)
_HANDLERS: dict[str, Callable] = {name: handler for name, _d, _s, handler in _TABLE}


def call_tool(name: str, arguments: dict[str, Any] | None = None,
              is_cancelled: Cancel | None = None) -> dict[str, Any]:
    """Run one tool and return its bounded payload. Raises `ToolError` to refuse."""
    handler = _HANDLERS.get(name)
    if handler is None:
        raise ToolError(f"unknown tool: {name}")
    arguments = arguments or {}
    max_bytes = _max_bytes(arguments)
    payload, list_keys = handler(arguments, is_cancelled or (lambda: False))
    return bound_payload({"tool": name, **payload}, list_keys, max_bytes)


# --------------------------------------------------------------------------
# stdio transport (plumbing shared with mcp_server)
# --------------------------------------------------------------------------


class _DevInbox(_Inbox):
    """`_Inbox` whose cancellation poll keeps the end-of-stdin sentinel.

    The base poll reads a `None` frame (stdin closed) as "no frame" and drops
    it, so a client that closes stdin while a call runs leaves `main()`
    blocked forever. Every frame here, `None` included, is deferred in order.
    These tools run for minutes, so that window is real here.
    """

    def cancellation(self, request_id: Any) -> Callable[[], bool]:
        def is_cancelled() -> bool:
            while not self._frames.empty():
                message = self._frames.get_nowait()
                if _is_cancellation_of(message, request_id):
                    return True
                self._deferred.append(message)
            return False

        return is_cancelled


def _tools_call(params: dict[str, Any], is_cancelled: Cancel) -> dict[str, Any]:
    name = str(params.get("name") or "")
    token = (params.get("_meta") or {}).get("progressToken") if isinstance(params.get("_meta"), dict) else None
    _progress_state.update(token=token if isinstance(token, (str, int)) else None, n=0, last=time.monotonic())
    try:
        payload = call_tool(name, params.get("arguments") or {}, is_cancelled=is_cancelled)
    except ToolError as exc:
        return _content(str(exc), is_error=True)
    except (OSError, ValueError) as exc:
        return _content(f"{name} failed: {exc}", is_error=True)
    finally:
        _progress_state["token"] = None
    return _content(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))


def main() -> int:
    """Serve the dev tools on stdio until stdin closes."""
    # JSON-RPC frames are UTF-8. On Windows the console default is a code page
    # (cp1252), which writes a non-ASCII character as an invalid UTF-8 byte.
    for stream in (sys.stdin, sys.stdout):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8")
    inbox = _DevInbox(sys.stdin)
    inbox.start()
    while True:
        message = inbox.get()
        if message is None:
            return 0
        if "method" not in message:
            _send(message)
            continue
        request_id = message.get("id")
        method = message.get("method")
        if request_id is None:
            continue
        if method == "initialize":
            requested = (message.get("params") or {}).get("protocolVersion")
            _send(_result(request_id, {
                "protocolVersion": requested if isinstance(requested, str) and requested
                else DEFAULT_PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            }))
        elif method == "tools/list":
            _send(_result(request_id, {"tools": list(TOOLS)}))
        elif method == "tools/call":
            _send(_result(request_id, _tools_call(message.get("params") or {},
                                                  inbox.cancellation(request_id))))
        elif method == "ping":
            _send(_result(request_id, {}))
        else:
            _send({"jsonrpc": "2.0", "id": request_id,
                   "error": {"code": -32601, "message": f"method not found: {method}"}})


if __name__ == "__main__":
    raise SystemExit(main())
