"""The ``claude`` harness for ``apipe run``: assembles the belt's ports (issue #644).

Registers ``ADAPTERS["claude"]``. ``belt.py`` stays harness-neutral and only imports this
module at its end. Every external call is injectable so tests run offline:

* ``transport_factory``: the headless ``claude`` process (``claude_adapter.ClaudeTransport``). The default
  (``RoleTransport``) starts a write role through ``spawn``, the belt's supervised launch, under its lease
  (#666), and a read-only role as a plain child of the belt;
* ``run``: ``(argv, cwd) -> (exit_code, stdout)`` for ``git`` and ``gh``;
* ``ci_observe`` / ``merge_decide``: ``ci_verdict.verdict`` and ``mergedecide.decide``;
* ``sleep`` / ``clock``: waits.

Ports
-----
implementer  ``ClaudeAdapter`` write role. A run that completed is reported ``completed`` only
             when the process exited and the worktree HEAD and an open PR on its branch (with
             that head) were read back; otherwise ``failed`` with ``infrastructure_error``.
qa           ``qa-judge`` (read-only) on the exact head. Only ``VERDICT: APPROVE`` with a
             ``HEAD:`` line equal to the requested head is an approval; everything else is
             ``DEFECTS_FOUND`` with a defect that says why. A filled ``VERDICT:``/``HEAD:`` line inside
             a code fence that disagrees with that approval also makes it ``DEFECTS_FOUND``. The approving
             lines must also be outside fences as Markdown pairs them.
ci           ``ci_verdict.verdict``.
merge        ``mergedecide.decide``, read-only; a merge is the controller's ``submit_release`` (#829).
verifier     ``plan`` returns the arguments of ``run_independent_milestone_verification`` from
             the strategy's first check. Platform support is the controller's call.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence
from urllib.parse import quote

from . import ci_verdict, gh_run, mergedecide, testing_contracts, verify_sequence
from .mergeprovenance import ControllerReview
from .belt import ADAPTERS, HOLD_LIMIT, PROMPT_LIMIT_BYTES, Ports
from .belt_prompt import review_prompt
from .claude_adapter import (DEFAULT_TIMEOUT_SECONDS, MAX_REPORT_CHARS, REVIEWER_ROLE, ClaudeAdapter,
                             ClaudeAdapterError, RoleTransport, read_recorded_stream)

Runner = Callable[[Sequence[str], Path], "tuple[int, str]"]

EXIT_WAIT_SECONDS = 30.0
EXIT_POLL_SECONDS = 0.5
QA_MAX_POLLS = 120
QA_POLL_SECONDS = 5.0
MAX_DEFECT_REPORT_CHARS = 16_000  # #745: chars of the review report one defect carries to the repair worker
GIT_TIMEOUT_SECONDS = 60
GH_TIMEOUT_CODE = 124  # the exit code a Runner reports for a gh that timed out (#771)
GH_READS = 3  # reads of one gh value that may time out before the port gives up
GH_RETRY_SECONDS = 5.0
DEFAULT_STATE_DIR = Path(".apipe/artifacts/pipeline-v2/belt")  # the parent of the default --db, plus "belt"

_VERDICT_RE = re.compile(r"^VERDICT:[ \t]*(APPROVE|REQUEST_CHANGES|CANNOT_JUDGE)[ \t]*$", re.M)
_HEAD_RE = re.compile(r"^HEAD:[ \t]*([0-9a-f]{40})[ \t]*$", re.M | re.I)
# a line that starts (after whitespace, quote/list/emphasis markers) with `VERDICT:` or `HEAD:`
_LOOSE_VERDICT_RE = re.compile(r"^[ \t>*_#+-]*VERDICT[ \t]*:.*$", re.M | re.I)
_LOOSE_HEAD_RE = re.compile(r"^[ \t>*_#+-]*HEAD[ \t]*:.*$", re.M | re.I)
_FENCE_RE = re.compile(r"^[ \t]{0,3}(```|~~~)")
# an opening fence as Markdown reads it: a backtick fence has no backtick after it (that is inline code)
_FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}(?=[^`]*$)|~{3,})")  # a leading tab is four columns: not a fence


def _fence_split(text: str) -> Iterator[tuple[bool, str]]:
    """``(inside a fence, line)`` for every line but the fence delimiters; an unclosed fence hides the rest."""
    fenced = False
    for line in text.splitlines():
        if _FENCE_RE.match(line):
            fenced = not fenced
        else:
            yield fenced, line


def _outside_fences(text: str) -> str:
    """The report without fenced code blocks; an unclosed fence hides the rest."""
    return "\n".join(line.rstrip("\r") for fenced, line in _fence_split(text) if not fenced)


def _outside_matched_fences(text: str) -> str:
    """The lines outside fences as Markdown pairs them: a fence is closed only by a bare run of the same
    character at least as long as the opener; an unclosed fence hides the rest."""
    opener, kept = "", []
    for line in re.split(r"\r\n|\r|\n", text):  # Markdown line endings only, not splitlines()'s extras
        if opener:
            if re.fullmatch(rf" {{0,3}}{opener[0]}{{{len(opener)},}}[ \t]*", line):
                opener = ""
        elif match := _FENCE_OPEN_RE.match(line):
            opener = match.group(1)
        else:
            kept.append(line)
    return "\n".join(kept)


# the unfilled lines of a report template: these say nothing, so they cannot disagree
_PLACEHOLDERS = frozenset({"VERDICT: APPROVE | REQUEST_CHANGES | CANNOT_JUDGE", "HEAD: <sha you judged>",
                           "HEAD: <40-hex sha>"})


def _fenced_disagreement(text: str, head_sha: str) -> str | None:
    """The first filled ``VERDICT:``/``HEAD:`` line inside a fence that does not say APPROVE of ``head_sha``."""
    for fenced, raw in _fence_split(text):
        line = raw.strip()
        if not fenced or line in _PLACEHOLDERS:
            continue
        if _LOOSE_VERDICT_RE.match(line):
            strict = _VERDICT_RE.fullmatch(line)
            if strict is None or strict.group(1) != "APPROVE":
                return line
        elif _LOOSE_HEAD_RE.match(line):
            strict = _HEAD_RE.fullmatch(line)
            if strict is None or strict.group(1).lower() != head_sha.lower():
                return line
    return None


_SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def default_run(argv: Sequence[str], cwd: Path) -> tuple[int, str]:
    """Run an argv (never a shell) and return ``(exit code, stdout)``; a failure to run is code 127.

    ``gh`` runs with the shared ``gh`` timeout and reports ``GH_TIMEOUT_CODE`` when it expires.
    """
    if list(argv[:1]) == ["gh"]:
        try:
            done = gh_run.run(list(argv), cwd=cwd, errors="replace")
        except subprocess.TimeoutExpired:
            return GH_TIMEOUT_CODE, ""
        except OSError:
            return 127, ""
        return done.returncode, done.stdout
    try:
        done = subprocess.run(list(argv), cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", stdin=subprocess.DEVNULL, timeout=GIT_TIMEOUT_SECONDS, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return 127, ""
    return done.returncode, done.stdout or ""


def _read_gh(run: Runner, argv: list[str], cwd: Path, sleep: Callable[[float], None]) -> tuple[int, str]:
    """A read-only ``gh`` call: after a timeout wait and read again, at most ``GH_READS`` times."""
    code, out = run(argv, cwd)
    for _ in range(GH_READS - 1):
        if code != GH_TIMEOUT_CODE:
            break
        sleep(GH_RETRY_SECONDS)
        code, out = run(argv, cwd)
    return code, out


def _timed_out(verdict: dict) -> bool:
    return verdict.get("decision") == mergedecide.BLOCKED and any(
        c.get("blocked") and gh_run.TIMED_OUT in str(c.get("evidence")) for c in verdict.get("conditions") or ())


def _failed(output: str, *, infrastructure: bool, head_sha: str | None = None) -> dict[str, Any]:
    return {"state": "failed", "output": output, "infrastructure_error": infrastructure, "failing_ids": [],
            "head_sha": head_sha}


def pid_alive(pid: int) -> bool:
    """Whether a process with this pid exists. Any uncertainty answers True (fail closed)."""
    if os.name == "posix":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except OSError:
            return True
        return True
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return kernel32.GetLastError() != 87  # ERROR_INVALID_PARAMETER: no such process
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    except (ImportError, AttributeError, OSError, ValueError):
        return True


LOCK_WAIT_SECONDS = 10.0  # bound on waiting for the run store lock (non-POSIX lock file)
CONTEXT_CAP = 20_000  # chars of resume context kept per run in the run store


def read_boot_id()-> str | None:
    """This machine's boot id (stripped), or None where it cannot be read."""
    try:
        path = Path("/proc/sys/kernel/random/boot_id")  # g0:allow:secrets #686 boot_id path, not a credential
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return text or None


class RunStore:
    """``{run_id: record}`` in one JSON file under the belt state dir, replaced atomically.

    Every read goes to disk, so two instances (two processes) on one directory see each other.
    """

    def __init__(self, state_dir: Path) -> None:
        self.path = Path(state_dir) / "claude-runs.json"

    def load(self) -> dict[str, dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:  # unreadable store: never guess that no run exists
            raise ClaudeAdapterError("run_store_unreadable", f"{self.path}: {type(exc).__name__}",
                                     category="INFRA_WAIT") from exc
        if not isinstance(data, dict):
            raise ClaudeAdapterError("run_store_unreadable", f"{self.path}: not an object", category="INFRA_WAIT")
        return data

    def get(self, run_id: str) -> dict[str, Any] | None:
        rec = self.load().get(run_id)
        return rec if isinstance(rec, dict) else None

    def delete(self, run_id: str) -> None:
        with self._locked():
            data = self.load()
            if data.pop(run_id, None) is not None:
                self._write(data)

    def put(self, run_id: str, record: Mapping[str, Any]) -> None:
        with self._locked():
            data = self.load()
            data[run_id] = dict(record)
            self._write(data)

    # -- per-run claim: an exclusive create, never removed while the store holds a record for the run --------

    @property
    def claim_dir(self) -> Path:
        return self.path.with_name("claude-runs.d")

    def claim_path(self, run_id: str) -> Path:
        return self.claim_dir / f"{quote(run_id, safe='')}.claim"

    def claim(self, run_id: str) -> bool:
        """Claim the run id by an exclusive create; False when it is already claimed."""
        self.claim_dir.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(self.claim_path(run_id), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            return False
        try:
            os.write(fd, f"{os.getpid()}\n".encode())
        finally:
            os.close(fd)
        return True

    def release_claim(self, run_id: str) -> None:
        """Drop a claim; only for a run that was provably not launched."""
        try:
            self.claim_path(run_id).unlink()
        except FileNotFoundError:
            pass

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        """Serialise read-modify-write: ``flock`` on POSIX, an ``O_EXCL`` lock file (bounded retry) elsewhere."""
        self.claim_dir.mkdir(parents=True, exist_ok=True)
        lock = self.claim_dir / "store.lock"
        if os.name == "posix":
            import fcntl
            fd = os.open(lock, os.O_CREAT | os.O_RDWR, 0o644)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                os.close(fd)  # closing releases the lock
            return
        deadline = time.monotonic() + LOCK_WAIT_SECONDS
        while True:
            try:
                fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                break
            except FileExistsError:
                if time.monotonic() >= deadline:
                    raise ClaudeAdapterError("run_store_locked", f"{lock}: held for {LOCK_WAIT_SECONDS:.0f}s; "
                                             f"remove it if no belt is running", category="INFRA_WAIT") from None
                time.sleep(0.01)
        os.close(fd)
        try:
            yield
        finally:
            try:
                os.unlink(lock)
            except OSError:
                pass

    def _write(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, sort_keys=True)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


class ClaudeImplementer:
    """Belt ``WorkerPort`` over ``ClaudeAdapter``.

    A run id is launched at most once across processes: the run record (session id, worktree,
    start time, pid, and the terminal observation once seen) is persisted in ``store``. A
    recorded run id is never started again; it is reported from the store, resumed with
    ``--resume`` only when nothing says it ended and its process is gone (or the machine rebooted:
    a different boot id on the same host proves the process ended), and otherwise the belt gets a
    typed wait that asks the owner to look for an orphan process. ``observe`` looks at such a wait
    again each time, so a reboot or a dead pid is noticed without a new ``start``.

    A supervised worker's stream file is recorded before the worker starts (#826). Once the controller shows that
    worker as ended (``ended``), a later process takes the run over: the terminal result in the complete stream, or a
    push that is complete (``leftover``), goes through the same checks as a result that arrived from a live process.
    """

    def __init__(self, adapter: ClaudeAdapter, project: Path, run: Runner, *, sleep: Callable[[float], None],
                 clock: Callable[[], float], exit_wait: float = EXIT_WAIT_SECONDS, store: RunStore,
                 alive: Callable[[int], bool] = pid_alive, supervised: bool = False,
                 boot_id: Callable[[], str | None] = read_boot_id,
                 nothing_started: Callable[[str], bool] | None = None,
                 ended: Callable[[str], bool] | None = None) -> None:
        self.adapter, self.project, self.run = adapter, Path(project), run
        self.sleep, self.clock, self.exit_wait = sleep, clock, exit_wait
        self.store, self.alive, self.boot_id = store, alive, boot_id
        # Workers run under the controller's process supervisor (#666). Only the process that started one can
        # verify that it ended, so a run an earlier belt process started is never resumed or relaunched here.
        self.supervised = supervised
        self.nothing_started = nothing_started  # the controller's record of a lease (#826)
        self.ended = ended  # the controller's proof that the worker of a lease ended (#826)
        self._pushes: dict[str, dict[str, Any]] = {}  # run id -> the result read from a complete push

    def start(self, task: dict, role: str, context: str, ownership: dict) -> dict:
        run_id = task["run_id"]
        try:
            stored = self.store.get(run_id)
            if stored is not None and self._never_launched(run_id, stored):
                self.store.delete(run_id)
                self.store.release_claim(run_id)
            elif stored is not None:
                return self._known(run_id, stored, context)
        except ClaudeAdapterError as exc:
            return self._wait_record(run_id, f"run store {exc}; cannot tell whether run {run_id} was started")
        owner = {"run_id": run_id, "lease_id": task.get("lease_id") or run_id, "worktree": str(self.project)}
        try:
            host, boot = socket.gethostname(), self.boot_id()
        except Exception as exc:  # noqa: BLE001 - without a host name the record is unusable: launch nothing
            return self._wait_record(run_id, f"run {run_id} was not launched: the host name could not be read "
                                             f"({type(exc).__name__})")
        try:  # the atomic claim: of two belts racing on one state dir, exactly one gets past here
            won = self.store.claim(run_id)
        except Exception as exc:  # noqa: BLE001 - any failure means nothing was launched
            return self._wait_record(run_id, f"run {run_id} was not launched: the run claim could not be created "
                                             f"({type(exc).__name__})")
        if not won:
            try:
                stored = self.store.get(run_id)
            except ClaudeAdapterError as exc:
                return self._wait_record(run_id, f"run store {exc}; cannot tell whether run {run_id} was started")
            if stored is not None:
                return self._known(run_id, stored, context)
            return self._wait_record(run_id, f"run {run_id} is claimed by another belt process "
                                             f"(claim {self.store.claim_path(run_id)}, no record yet)"
                                             f"{self._clear_hint(run_id)}")
        launching = {"run_id": run_id, "launching": True, "pid": None, "host": host, "boot_id": boot,
                     "lease_id": owner["lease_id"]}
        stream: dict[str, Any] = {}
        if self.supervised:  # #826: what a later run needs to take the result over, before the worker exists
            def on_stream(session_id: str, path: str) -> None:
                code, at = self.run(["git", "rev-parse", "HEAD"], self.project)  # what a push must go beyond
                stream.update(start_head=at.strip().lower() if code == 0 else None,
                              session_id=session_id, stream=path, role=role, feature_id=task.get("feature_id"),
                              milestone_id=task.get("milestone_id"), project_dir=str(self.adapter.project_dir),
                              started_at=time.time())
                self.store.put(run_id, {**launching, **stream})

            owner["on_stream"] = on_stream
        try:  # write-ahead: a record must exist before claude can, or a crash would allow a relaunch
            self.store.put(run_id, launching)
        except Exception as exc:  # noqa: BLE001 - any failure means nothing was launched
            try:
                if self.store.get(run_id) is None:
                    self.store.release_claim(run_id)  # no record: nothing was launched, a retry may claim again
            except Exception:  # noqa: BLE001 - the claim stays and fails closed
                pass
            return self._wait_record(run_id, f"run {run_id} was not launched: the run store could not be written "
                                             f"({type(exc).__name__}: {exc})")
        try:
            record = self.adapter.start(task, role, context, owner)
        except ClaudeAdapterError as exc:  # nothing was launched: clear the entry so a retry may launch
            try:
                self.store.delete(run_id)
                self.store.release_claim(run_id)
            except Exception:  # noqa: BLE001 - the entry stays and fails closed
                pass
            refused = exc.__cause__
            if getattr(refused, "code", None) == "lease_worker_may_run":  # #826: a wait, not a failed run
                return self._wait_record(run_id, f"run {run_id} was not launched: {refused.required_action}")
            return {"run_id": run_id, "start_error": str(exc), "retryable": exc.retryable}
        stored = {k: record.get(k) for k in ("run_id", "session_id", "project_dir", "started_at", "role",
                                             "feature_id", "milestone_id", "lease_id")}
        stored["pid"] = self.adapter.process_id(record)
        stored["host"] = host
        stored["boot_id"] = boot
        if stream:
            stored["stream"], stored["start_head"] = stream["stream"], stream["start_head"]
        stored["context"] = context[-CONTEXT_CAP:]  # kept in the run store so a later observe can resume with it
        try:
            self.store.put(run_id, stored)
        except (ClaudeAdapterError, OSError) as exc:  # the launching entry stays: restarts will wait, not relaunch
            return {**record, **self._wait_record(run_id, f"run {run_id} launched but could not be recorded "
                                                          f"({type(exc).__name__})")}
        return dict(record)

    def would_launch(self, run_id: str) -> bool:
        """#826: whether ``start`` of this run id starts a new worker: no record of it, or one the controller shows no
        start for. False for an unreadable store, where ``start`` waits."""
        try:
            stored = self.store.get(run_id)
        except ClaudeAdapterError:
            return False
        return stored is None or self._never_launched(run_id, stored)

    def _never_launched(self, run_id: str, stored: dict[str, Any]) -> bool:
        """#826: a launch record whose lease the controller shows no start for: an earlier run ended in between."""
        lease = stored.get("lease_id")
        return bool(self.supervised and self.nothing_started and stored.get("launching") and lease
                    and not self.adapter.knows(run_id) and self.nothing_started(lease))

    def _clear_hint(self, run_id: str) -> str:
        return (f"; after checking that no claude process runs on {self.project}, remove the entry {run_id} from "
                f"{self.store.path} (and {self.store.claim_path(run_id)})")

    def _wait_record(self, run_id: str, why: str) -> dict[str, Any]:
        if self.supervised:
            return {"run_id": run_id, "orphan_wait": f"{why}; {HOLD_LIMIT}"}
        return {"run_id": run_id, "orphan_wait": f"{why}; check for an orphan claude process on this worktree "
                                                  f"before running `apipe run` again"}

    def _known(self, run_id: str, stored: dict[str, Any], context: str) -> dict[str, Any]:
        public = {k: v for k, v in stored.items() if k not in ("pid", "terminal", "context")}
        if stored.get("terminal"):
            return {**public, "terminal": stored["terminal"]}
        if self.adapter.knows(run_id):  # same process: the adapter holds the live record
            return public
        if self.supervised:
            public.pop("launching", None)
            if run_id in self._pushes:
                return {**public, "terminal": self._pushes[run_id]}
            events = self._recorded_result(stored) if self._has_ended(stored) else None
            if events is not None:
                try:
                    self.adapter.take_over(stored, events)
                except ClaudeAdapterError as exc:
                    return {**public, **self._wait_record(run_id, f"run {run_id} could not be taken over ({exc})")}
                return {**public, "taken_over": True}
            return {**public, **self._wait_record(run_id, f"run {run_id} was started by an earlier belt process")}
        pid = stored.get("pid")
        if stored.get("launching") or not stored.get("session_id"):
            return {**public, **self._wait_record(
                run_id, f"run {run_id} has a launch record but no session or pid; claude may have been started"
                        f"{self._clear_hint(run_id)}")}
        other_host = bool(stored.get("host")) and stored["host"] != socket.gethostname()
        now, then = self.boot_id(), stored.get("boot_id")
        # A different boot id on the same host proves the recorded process ended, whatever its pid reads now.
        rebooted = not other_host and bool(now) and bool(then) and now != then
        if not rebooted and (type(pid) is not int or other_host or self.alive(pid)):
            why = ("pid unknown" if type(pid) is not int else
                   f"pid {pid} was recorded on host {stored['host']}; liveness unknown" if other_host else
                   f"pid {pid} is still alive")
            return {**public, **self._wait_record(
                run_id, f"run {run_id} was started by an earlier belt process ({why})")}
        try:
            self.adapter.adopt(stored)
            rec = self.adapter.recover(run_id, resume_prompt=f"Continue the interrupted work.\n\n{context}")
        except ClaudeAdapterError as exc:
            return {**public, **self._wait_record(run_id, f"run {run_id} could not be resumed ({exc})")}
        if rec.get("resumed"):
            # the new pid belongs to this boot: record it, or a later process would see the old boot id again
            self.store.put(run_id, {**stored, "pid": self.adapter.process_id(run_id), "resumed": True,
                                    "boot_id": now})
        return public

    def leftover(self, run_id: str, lease_id: str, head: str, receipts: Sequence[str]) -> str | None:
        """#826: what is left of the run an earlier process started under ``lease_id``.

        ``"finished"``: its result can be taken over by starting the same run id. ``"unfinished"``: its worker
        provably ended without one. None: nothing is known (no stream recorded, or the end is not proven), so the
        run is handled as before."""
        try:
            stored = self.store.get(run_id)
        except ClaudeAdapterError:
            return None
        if not stored or stored.get("lease_id") != lease_id or not self._has_ended(stored):
            return None
        if stored.get("terminal") or self._recorded_result(stored) is not None:
            return "finished"
        pushed = self._complete_push(head, receipts, stored.get("start_head"))
        if pushed is None:
            return "unfinished"
        self._pushes[run_id] = pushed
        return "finished"

    def ended_by_limit(self, run_id: str) -> bool:
        """#826: whether the recorded stream of ``run_id`` ends in a usage limit: that worker ended by itself."""
        try:
            stored = self.store.get(run_id)
        except ClaudeAdapterError:
            return False
        if not stored or not stored.get("stream") or not stored.get("session_id"):
            return False
        events = read_recorded_stream(Path(stored["stream"]), stored["session_id"])
        return bool(events and self.adapter._harness_limit(events[-1]))

    def _has_ended(self, stored: Mapping[str, Any]) -> bool:
        return bool(self.supervised and self.ended and stored.get("stream") and stored.get("session_id")
                    and stored.get("lease_id") and self.ended(stored["lease_id"]))

    def _recorded_result(self, stored: Mapping[str, Any]) -> list[dict[str, Any]] | None:
        """The stream's events when it holds this session's complete run with a result that says something about the
        work: a usage limit does not, so such a run is not taken over."""
        events = read_recorded_stream(Path(stored["stream"]), stored["session_id"])
        if events is None or self.adapter._harness_limit(events[-1]):
            return None
        return events

    def _complete_push(self, head: str, receipts: Sequence[str], started_at: str | None) -> dict[str, Any] | None:
        """A push without a result counts as finished only with a clean worktree, a HEAD that is a new descendant of
        ``head`` and equals the remote branch, and an open pull request at that HEAD; else None. The HEAD must also
        have moved since ``started_at``, where this worker started: a commit an earlier attempt pushed is not its
        work. A record without it proves nothing."""
        code, status = self.run(["git", "status", "--porcelain", "--no-renames", "--untracked-files=all", "-z"],  # g0:allow:secrets git status flags, not a credential
                                self.project)
        own = {f"?? {path}" for path in receipts}
        if code != 0 or any(entry and entry not in own for entry in status.split("\0")):
            return None
        code, new = self.run(["git", "rev-parse", "HEAD"], self.project)
        new = new.strip().lower()
        if code != 0 or not _SHA_RE.fullmatch(new) or not started_at or new in (head, started_at):
            return None
        if self.run(["git", "merge-base", "--is-ancestor", head, new], self.project)[0] != 0:
            return None
        code, branch = self.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], self.project)
        branch = branch.strip()
        if code != 0 or not branch or branch == "HEAD" or not self._pushed(branch, new):
            return None
        found = self._pr_for(branch, new)
        if not (isinstance(found, tuple) and found[1] == new):
            return None
        return {"state": "completed", "head_sha": new, "pr_number": found[0],
                "output": "the worker pushed and ended without a result; taken over from git and the pull request",
                "changed_paths": [], "tests_run": [], "failing_ids": [], "infrastructure_error": False}

    def observe(self, run: Mapping[str, Any]) -> dict[str, Any]:
        if run.get("start_error"):
            return {**_failed(f"claude run did not start: {run['start_error']}", infrastructure=True), "no_result": True}
        if run.get("orphan_wait"):
            again = self._reevaluate(run)
            if again is None:
                return {"state": "running", "waiting_on": run["orphan_wait"]}
            if again.get("orphan_wait"):
                return {"state": "running", "waiting_on": again["orphan_wait"]}
            run = {**run, **again}
            run.pop("orphan_wait", None)
        stored = run.get("terminal") or (self.store.get(str(run.get("run_id"))) or {}).get("terminal")
        if stored:
            return dict(stored)
        result = self._observe(run)
        if result.get("state") == "completed" or (result.get("state") == "failed"
                                                  and not result.get("infrastructure_error")):
            rec = self.store.get(str(run.get("run_id")))
            if rec is not None:
                self.store.put(rec["run_id"], {**rec, "terminal": result})
        return result

    def _reevaluate(self, run: Mapping[str, Any]) -> dict[str, Any] | None:
        """Look at a waiting run again (#686): resumed, still waiting, or None when nothing is recorded."""
        run_id = str(run.get("run_id"))
        try:
            stored = self.store.get(run_id)
            if not stored or not stored.get("session_id"):
                return None
            return self._known(run_id, stored, str(stored.get("context") or ""))
        except ClaudeAdapterError as exc:  # fail closed, but say why
            return self._wait_record(run_id, f"run {run_id} could not be re-checked ({exc})")

    def _observe(self, run: Mapping[str, Any]) -> dict[str, Any]:
        try:
            obs = self.adapter.observe(run)
        except ClaudeAdapterError as exc:
            return {**_failed(f"claude adapter refused the run: {exc}", infrastructure=True), "no_result": True}
        out = self._observe_obs(run, obs)
        if obs.get("usage") and out.get("state") != "running":  # #670: the belt records what the harness reported
            out["usage"] = dict(obs["usage"])
        return out

    def _observe_obs(self, run: Mapping[str, Any], obs: dict[str, Any]) -> dict[str, Any]:
        state = obs.get("state")
        if state == "running":
            return {"state": "running"}
        if obs.get("harness_limit"):  # #684: a usage limit stops the belt at once
            return {**_failed(f"claude hit a usage limit: {obs['harness_limit']}", infrastructure=True),
                    "harness_limit": str(obs["harness_limit"])}
        if state != "completed":
            reason = obs.get("failure_reason") or obs.get("native_status") or state
            failed = _failed(f"claude run ended {state} ({reason}); exit status {obs.get('exit_status')}",
                             infrastructure=state != "failed" or bool(obs.get("failure_reason")))
            if obs.get("native_status") is None:  # no final result event was read: not evidence of "no change" (#684)
                failed["no_result"] = True
            return failed
        return self._completed(run, obs, ended=bool(run.get("taken_over")))

    def _completed(self, run: Mapping[str, Any], obs: dict[str, Any], *, ended: bool = False) -> dict[str, Any]:
        """The adapter may report terminal before the process exits (#136/#643): wait, bounded, then read git.
        ``ended`` (#826): the process is proven to have ended, so there is no exit status to wait for."""
        deadline = self.clock() + self.exit_wait
        while not ended and obs.get("exit_status") is None and self.clock() < deadline:
            self.sleep(EXIT_POLL_SECONDS)
            obs = self.adapter.observe(run)
            if obs.get("state") != "completed":
                return _failed(f"claude run changed to {obs.get('state')} while waiting for exit", infrastructure=True)
        if not ended and obs.get("exit_status") is None:
            return _failed(f"claude reported completion but the process did not exit within {self.exit_wait:g}s; "
                           f"git state was not read", infrastructure=True)
        output = self.adapter.build_receipt(run, outcome="completed", observed=obs).get("output_excerpt") or ""
        code, head = self.run(["git", "rev-parse", "HEAD"], self.project)
        head = head.strip().lower()
        if code != 0 or not _SHA_RE.fullmatch(head):
            return _failed(f"{output}\nworker completed but the worktree HEAD could not be read", infrastructure=True)
        code, branch = self.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], self.project)
        branch = branch.strip()
        if code != 0 or not branch or branch == "HEAD":
            return _failed(f"{output}\nworker completed on a detached HEAD; no branch to find a PR for",
                           infrastructure=True, head_sha=head)
        found = self._pr_for(branch, head)
        if isinstance(found, tuple) and found[1] == head:
            return {"state": "completed", "head_sha": head, "pr_number": found[0], "output": output,
                    "changed_paths": [], "tests_run": [], "failing_ids": [], "infrastructure_error": False}
        pushed = self._pushed(branch, head)
        why = (f"PR #{found[0]} head {found[1]} differs from the worktree HEAD {head}; "
               + ("GitHub does not show the pushed commit" if pushed else "the work is not pushed")
               if isinstance(found, tuple) else f"worker completed but {_lookup_problem(branch, found)}")
        failed = _failed(f"{output}\n{why}", infrastructure=True, head_sha=head)
        if pushed:  # #792: the belt can go on from this commit and confirm the pull request before CI
            failed.update(pushed_head=head, pr_branch=branch, pr_missing=found is None, output_of_worker=output)
        return failed

    def find_pr(self, branch: str, head: str) -> tuple[int | None, str, bool]:
        """A later look for the open PR of ``branch`` at ``head`` (#792): (number, "", False), or
        (None, what was found instead, True when ``gh`` did not answer)."""
        found = self._pr_for(branch, head)
        if isinstance(found, tuple) and found[1] == head:
            return found[0], "", False
        return None, _lookup_problem(branch, found), isinstance(found, str)

    def _pushed(self, branch: str, head: str) -> bool:
        """git moves the remote-tracking ref when a push succeeds: a local read that needs no network."""
        code, out = self.run(["git", "rev-parse", "--verify", "-q", f"refs/remotes/origin/{branch}"], self.project)
        return code == 0 and out.strip().lower() == head

    def _pr_for(self, branch: str, head: str) -> tuple[int, str] | str | None:
        """The open PR of ``branch`` as (number, head), read up to ``GH_READS`` times until it shows ``head``.

        Otherwise the last answer: None if there is no PR, its (number, other head), or, if ``gh`` never
        answered, "timeout" or "error"."""
        answered, found, unread = False, None, "error"
        for attempt in range(GH_READS):
            if attempt:
                self.sleep(GH_RETRY_SECONDS)
            code, out = _read_gh(self.run, ["gh", "pr", "list", "--head", branch, "--state", "open", "--json",
                                            "number,headRefOid", "--limit", "5"], self.project, self.sleep)
            if code == GH_TIMEOUT_CODE:  # ``_read_gh`` has already read it ``GH_READS`` times
                unread = "timeout"
                break
            try:
                rows = json.loads(out) if code == 0 else None
            except ValueError:
                rows = None
            if not isinstance(rows, list):
                continue
            answered = True
            found = next(((row["number"], str(row.get("headRefOid") or "").lower()) for row in rows
                          if isinstance(row, dict) and type(row.get("number")) is int and row["number"] > 0), None)
            if found and found[1] == head:
                break
        return found if answered else unread


def _lookup_problem(branch: str, found: tuple[int, str] | str | None) -> str:
    if found == "timeout":
        return f"`gh pr list` for branch {branch!r} timed out {GH_READS} times"
    if found == "error":
        return f"`gh pr list` for branch {branch!r} failed {GH_READS} times"
    if found is None:
        return f"no open PR was found for branch {branch!r}"
    return f"PR #{found[0]} of branch {branch!r} is at head {found[1] or 'unknown'}"


def parse_review(text: str, head_sha: str) -> dict[str, Any]:
    """Map a qa-judge report to a belt verdict. Anything but a matching APPROVE is a non-approval."""
    excerpt = " ".join(text.split())[:600]
    body = _outside_fences(text)
    verdicts = {m.group(1) for m in _VERDICT_RE.finditer(body)}
    heads = {m.group(1).lower() for m in _HEAD_RE.finditer(body)}
    loose = [m.group(0).strip() for m in _LOOSE_VERDICT_RE.finditer(body) if not _VERDICT_RE.fullmatch(m.group(0))]
    loose += [m.group(0).strip() for m in _LOOSE_HEAD_RE.finditer(body) if not _HEAD_RE.fullmatch(m.group(0))]
    if loose:
        # a VERDICT:/HEAD:-looking line outside a fence that is not exactly the strict form
        return {"verdict": "DEFECTS_FOUND", "reviewer": REVIEWER_ROLE, "review_content": text[:4000],
                "defects": [f"qa-judge report has a malformed VERDICT/HEAD line ({loose[0][:80]!r}; the line must be "
                            f"exactly `VERDICT: <UPPER_CASE_VALUE>` or `HEAD: <40 hex>`); not an approval. "
                            f"Report: {excerpt}"]}

    def result(verdict: str, defect: str | None) -> dict[str, Any]:
        return {"verdict": verdict, "reviewer": REVIEWER_ROLE, "review_content": text[:4000],
                "defects": [defect] if defect else []}

    if len(verdicts) != 1 or not verdicts <= {"APPROVE", "REQUEST_CHANGES"}:
        found = ", ".join(sorted(verdicts)) or "none outside code fences"
        return result("DEFECTS_FOUND", f"qa-judge report has no usable VERDICT line (found: {found}); "
                      f"not an approval. Report: {excerpt}")
    if heads != {head_sha.lower()}:
        found = ", ".join(sorted(heads)) or "none"
        return result("DEFECTS_FOUND", f"qa-judge report HEAD ({found}) is not the requested head {head_sha}; "
                      f"not an approval. Report: {excerpt}")
    if verdicts == {"REQUEST_CHANGES"}:
        return result("DEFECTS_FOUND", f"qa-judge requested changes: {excerpt}")
    other = _fenced_disagreement(text, head_sha)  # only ever turns an approval into a non-approval (#651)
    if other is not None:
        return result("DEFECTS_FOUND", f"qa-judge report fenced VERDICT/HEAD disagrees with the plain lines "
                      f"({other[:80]!r}); not an approval. Report: {excerpt}")
    matched = _outside_matched_fences(text)  # a ``~~~`` block holding ``` lines is still one block (#651)
    if ("APPROVE" not in {m.group(1) for m in _VERDICT_RE.finditer(matched)}
            or head_sha.lower() not in {m.group(1).lower() for m in _HEAD_RE.finditer(matched)}):
        return result("DEFECTS_FOUND", "qa-judge report has no usable VERDICT line (found: none outside code "
                      f"fences); not an approval. Report: {excerpt}")
    return result("APPROVED", None)


def _refused(why: str, content: str = "") -> dict[str, Any]:
    """A non-approval the belt records."""
    return {"verdict": "DEFECTS_FOUND", "reviewer": REVIEWER_ROLE, "review_content": content, "defects": [why]}


def _clipped(body: str) -> str:
    """Up to ``MAX_DEFECT_REPORT_CHARS`` of a text: its start, its end and how much is left out."""
    if len(body) <= MAX_DEFECT_REPORT_CHARS:
        return body
    half = MAX_DEFECT_REPORT_CHARS // 2
    return f"{body[:half]}\n[... {len(body) - 2 * half} characters omitted ...]\n{body[-half:]}"


def _with_report(review: dict[str, Any], report: str) -> dict[str, Any]:
    """#745: put the report's findings where a repair worker reads them.

    ``review_content`` is the whole report. Each defect ends with up to ``MAX_DEFECT_REPORT_CHARS`` of it instead
    of ``parse_review``'s 600-character excerpt; a longer report keeps its start and its end and says how much
    is left out. The verdict is already decided, from the whole report.
    """
    body = _clipped(report.strip())
    short = " ".join(report.split())[:600]  # the excerpt parse_review appends
    defects = [f"{d.removesuffix(short).rstrip()} {body}" for d in review["defects"]]
    return {**review, "review_content": report, "defects": defects}


class ClaudeQA:
    """Belt ``qa`` port: one read-only ``qa-judge`` run per review.

    Every completed run is a review result: an approval or ``DEFECTS_FOUND``. A run that did not complete (timeout,
    crash, usage limit, not started, end not established), as the adapter's run state says, never approves and is
    marked ``no_verdict``, so the belt asks a new reviewer instead of recording it (#746). If such a run wrote
    ``REQUEST_CHANGES`` anywhere, it is recorded as defects.
    """

    def __init__(self, adapter: ClaudeAdapter, *, sleep: Callable[[float], None], max_polls: int = QA_MAX_POLLS,
                 poll_seconds: float = QA_POLL_SECONDS) -> None:
        self.adapter, self.sleep, self.max_polls, self.poll_seconds = adapter, sleep, max_polls, poll_seconds
        self._n = 0

    def review(self, feature_id: str, *, head_sha: str, pr_number: int,
               prompt: str | None = None) -> dict[str, Any]:
        """`prompt` is the belt's, with the pipeline's evidence (#747); without it every part is named missing."""
        self._n += 1
        # unique across processes: a later run's reviewer is a new run, with its own usage record
        run_id = f"qa-{feature_id}-{head_sha[:12]}-{self._n}-{uuid.uuid4().hex[:6]}"
        task = {"feature_id": feature_id, "milestone_id": "final-qa", "run_id": run_id}
        if prompt is None:
            prompt = review_prompt(feature_id, head_sha=head_sha, pr_number=pr_number, evidence={},
                                   limit=PROMPT_LIMIT_BYTES)
        try:
            run = self.adapter.start(task, REVIEWER_ROLE, prompt, {"run_id": run_id, "lease_id": run_id})
            for i in range(self.max_polls):
                obs = self.adapter.observe(run)
                if obs.get("state") != "running":
                    break
                if i + 1 < self.max_polls:
                    self.sleep(self.poll_seconds)
            else:
                why = f"qa-judge run {run_id} timed out; not an approval"
                if self.adapter.cancel(run).get("state") == "completed":  # it completed: recorded, never approved
                    return _refused(why)
                return self._uncompleted(run_id, why)
            extra = {"run_id": run_id, **({"usage": dict(obs["usage"])} if obs.get("usage") else {})}  # #670
            if obs.get("state") != "completed":
                limit = str(obs.get("harness_limit") or "")  # #684: the harness refuses further work
                why = (f"qa-judge hit a usage limit: {limit}" if limit else
                       f"qa-judge run ended {obs.get('state')}; not an approval")
                out = self._uncompleted(run_id, why) | extra
                return out | {"harness_limit": limit} if limit and "no_verdict" in out else out
            text, size = self.adapter.final_report(run)  # #745: the whole report or nothing, never the excerpt
        except ClaudeAdapterError as exc:
            return self._uncompleted(run_id, f"qa-judge run failed: {exc}; not an approval")
        if text is None:
            why = (f"report was too long: {size} characters, limit {MAX_REPORT_CHARS}; it was not read"
                   if size is not None and size > MAX_REPORT_CHARS else
                   f"run {run_id} has no complete final report recorded")
            return _refused(f"qa-judge {why}; not an approval") | extra
        return _with_report(parse_review(text, head_sha), text) | extra

    def _uncompleted(self, run_id: str, why: str) -> dict[str, Any]:
        said = self.adapter.change_request(run_id)
        if said is None:
            return _refused(why) | {"no_verdict": why}
        return _refused(f"{why}. It wrote REQUEST_CHANGES before it ended: {_clipped(said.strip())}", said)


class ClaudeCI:
    def __init__(self, observe: Callable[[str, int], dict]) -> None:
        self._observe = observe

    def observe(self, repo: str, pr_number: int) -> dict:
        return self._observe(repo, pr_number)


def github_review_base(project: Path, run: Runner, sleep: Callable[[float], None]) -> Callable[[str, str], str | None]:
    """``belt.Ports.review_base`` (#747): the merge base of a head with the repository's default branch, both
    reads answered by GitHub; no local ref, remote or branch takes part."""
    def read(endpoint: str, jq: str) -> str | None:
        code, out = _read_gh(run, ["gh", "api", endpoint, "--jq", jq], project, sleep)
        sha = out.strip()
        return sha if code == 0 and re.fullmatch(r"[0-9a-f]{40}", sha) else None

    def review_base(repository: str, head: str) -> str | None:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9_.-]+", repository):
            return None
        tip = read(f"repos/{repository}/commits/HEAD", ".sha")
        return tip and read(f"repos/{repository}/compare/{tip}...{head}?per_page=1", ".merge_base_commit.sha")

    return review_base


class ClaudeMerge:
    """Read-only merge decision for the PR; never merges."""

    def __init__(self, project: Path, run: Runner, decide: Callable[..., Any], *, repo: str | None = None,
                 base: str = "main", sleep: Callable[[float], None] = time.sleep,
                 review_source: ControllerReview | None = None) -> None:
        self.project, self.run, self._decide, self._repo, self.base = Path(project), run, decide, repo, base
        self.sleep = sleep
        self.source = {} if review_source is None else {"review_source": review_source}  # #794

    def _repo_name(self) -> str:
        if self._repo is None:
            code, out = _read_gh(self.run, ["gh", "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"],
                                 self.project, self.sleep)
            if code == GH_TIMEOUT_CODE:
                raise RuntimeError(f"could not resolve the GitHub repository (gh timed out {GH_READS} times)")
            if code != 0 or not out.strip():
                raise RuntimeError("could not resolve the GitHub repository (gh repo view failed)")
            self._repo = out.strip()
        return self._repo

    def decide(self, pr_number: int, head_sha: str) -> dict[str, Any]:
        repo = self._repo_name()
        for i in range(GH_READS):
            verdict = self._decide(repo, pr_number, repo_path=self.project, base=self.base, **self.source)
            out = dict(verdict.to_dict() if hasattr(verdict, "to_dict") else verdict)
            if not _timed_out(out) or i + 1 == GH_READS:
                break
            self.sleep(GH_RETRY_SECONDS)  # the decision only reads, so it is taken again
        live = str(out.get("head_sha") or "")
        if live and live != head_sha and out.get("decision") == mergedecide.MERGEABLE:
            out["decision"] = mergedecide.NOT_YET
            out["conditions"] = list(out.get("conditions") or []) + [{
                "name": "approved_head_is_current", "met": False, "blocked": False,
                "evidence": f"PR head {live} is not the approved head {head_sha}"}]
        return out


class ClaudeVerifier:
    def __init__(self, project: Path | None = None) -> None:
        self.project = Path(project) if project is not None else None
        self._bound: dict | None = None

    def plan(self, feature: dict, milestone: dict, strategy: dict) -> dict[str, Any]:
        """Arguments of ``run_independent_milestone_verification`` covering every strategy check.

        One check is passed as is. Several run as one supervised command
        (``verify_sequence``) so the controller sees a single pass only when all pass;
        the evidence carries the first check's layer and the union of case ids.
        A strategy with no check yields an empty argv, which the controller refuses
        (``invalid_command_argv``); the belt records that as a failed attempt.
        """
        own = list(milestone.get("case_ids") or [])
        if strategy.get("checks"):
            # #656: run and submit the milestone's own cases; an unmappable case raises ContractError
            worktree = Path(feature.get("canonical_worktree") or self.project or ".")
            strategy = testing_contracts.bind_milestone_cases(
                strategy, own, worktree, testing_contracts.case_layer_sets(feature.get("contract")))
            self._bound = strategy
        checks = strategy.get("checks") or []
        first = checks[0] if checks else {}
        if len(checks) <= 1:
            return {"command_argv": list(first.get("command_argv") or []),
                    "case_ids": own or list(first.get("case_ids") or []),
                    "layer": first.get("layer", ""), "environment": first.get("environment", "")}
        cases = own or list(dict.fromkeys(c for ck in checks for c in ck.get("case_ids") or []))
        return {"command_argv": [sys.executable, "-m", "agentic_pipeline.verify_sequence",
                                 json.dumps([list(ck.get("command_argv") or []) for ck in checks])],
                "case_ids": cases,
                "layer": first.get("layer", ""), "environment": first.get("environment", "")}

    def diagnose(self, strategy: dict, exit_code: int) -> dict[str, Any] | None:
        """Layer and failing case ids of the check that ``verify_sequence`` reported by exit code."""
        bound = getattr(self, "_bound", None)  # the plan's strategy, with the milestone cases bound (#656)
        if bound is not None and len(bound.get("checks") or []) == len(strategy.get("checks") or []):
            strategy = bound
        checks = strategy.get("checks") or []
        index = exit_code - verify_sequence.FAIL_BASE
        if len(checks) <= 1 or not 0 <= index < len(checks):
            return None
        return {"layer": checks[index].get("layer", ""), "failing_ids": list(checks[index].get("case_ids") or [])}


def claude_ports(project: Path, *, transport_factory: Callable[[], Any] | None = None,
                 run: Runner = default_run, ci_observe: Callable[[str, int], dict] = ci_verdict.verdict,
                 merge_decide: Callable[..., Any] = mergedecide.decide, repo: str | None = None,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
                 exit_wait: float = EXIT_WAIT_SECONDS, adapter: ClaudeAdapter | None = None,
                 state_dir: Path | None = None, spawn: Callable[..., Any] | None = None,
                 worker_wait_seconds: float = 0.0, review_source: ControllerReview | None = None,
                 nothing_started: Callable[[str], bool] | None = None,
                 worker_ended: Callable[[str], bool] | None = None) -> Ports:
    """``spawn`` is the belt's supervised-launch capability (``belt.Spawn``). A write role is started through it,
    under its lease. Without it the default transport refuses to start a write role: nothing unsupervised runs.
    A reviewer holds no lease, so it starts as a plain child of the belt. ``worker_wait_seconds`` is how long the
    belt waits for a worker; a run may last that long, and at least ``DEFAULT_TIMEOUT_SECONDS``.
    ``review_source`` names the controller receipt the merge decision reads (#794). The implementer counts as
    supervised only with the default transport and no ``adapter`` of the caller's, whose transport is unknown."""
    project = Path(project)
    state_root = Path(state_dir) if state_dir is not None else project / DEFAULT_STATE_DIR
    default_transport = transport_factory is None
    supervised = default_transport and adapter is None and spawn is not None  # before ``adapter`` is filled in
    if transport_factory is None:
        transport_factory = lambda: RoleTransport(spawn, state_root / "streams")  # noqa: E731
    adapter = adapter or ClaudeAdapter(project_dir=project, transport_factory=transport_factory,
                                       timeout_seconds=max(DEFAULT_TIMEOUT_SECONDS, worker_wait_seconds))
    store = RunStore(state_root)
    return Ports(implementer=ClaudeImplementer(adapter, project, run, sleep=sleep, clock=clock, exit_wait=exit_wait,
                                               store=store, supervised=supervised,
                                               nothing_started=nothing_started, ended=worker_ended),
                 verifier=ClaudeVerifier(project), ci=ClaudeCI(ci_observe), qa=ClaudeQA(adapter, sleep=sleep),
                 merge=ClaudeMerge(project, run, merge_decide, repo=repo, sleep=sleep, review_source=review_source),
                 review_base=github_review_base(project, run, sleep))


ADAPTERS["claude"] = claude_ports
