"""Trusted worker process supervision for the candidate controller (#168).

The controller process is the only source of process identities that this
module trusts. Identifiers supplied by a worker or caller are never signalled.

Scope and limits (also documented in docs/portable-lifecycle-contract.md):

* Linux only. The controller process becomes a child subreaper with
  ``prctl(PR_SET_CHILD_SUBREAPER, 1)``. On any other platform, or when the
  prctl call fails, the supervisor is *unavailable* and every attestation is
  False (fail closed).
* Attestation is limited to the lifetime of one supervisor instance in one
  controller process. A supervisor created after a restart does not know the
  processes an earlier instance spawned and refuses to attest for them.
* It is not containment against a hostile process. A descendant that leaves
  the controller's process tree by other means (a privileged helper, ptrace,
  another supervisor or container runtime) is outside this boundary. A fork
  rate that outruns the bounded termination deadline is reported unverified.

Descendant attribution rule
---------------------------
Because the controller is a child subreaper, every live descendant of a
supervised root is at all times either reachable through ``ppid`` links from
a live member of that root's tree, or has been reparented directly to the
controller process. Supervised roots start in a new session, and no process
can join an existing foreign session, so a supervised descendant never shares
the controller's session id.

Each scan therefore builds the *candidate universe*: every process whose
``ppid`` is the controller and whose session differs from the controller's
session, plus all of their descendants. A process in that universe belongs to
lease L when, walking up its ``ppid`` chain inside the universe, it reaches:

1. a supervised root of L whose identity (pid and kernel start time) still
   matches the spawn record; or
2. a process identity (pid and start time) recorded as a member of L at an
   earlier scan; or
3. a top-level reparented process whose session id is led by a session
   leader whose exact identity still exists: an unreaped root of L, or a
   recorded member of L that led a session and whose pid and start time are
   still present in ``/proc``. Its start time must not be earlier than the
   leader's. A session id alone is never proof once its leader is gone: the
   pid, and so the sid value, can then be reused by an unrelated process that
   starts its own session; or
4. a top-level reparented process whose initial environment carries L's
   supervision token (inherited, so it survives double forks and ``setsid``).

Any other live process in the universe that started at or after the earliest
spawn of L's roots is *unattributed*. It is never signalled or reaped, and its
presence makes L's termination ``termination_unverified``: the supervisor
cannot prove it is not one of L's writers.

Liveness is per thread group. A process is dead only when its ``/proc`` entry
is gone (reaped) or its leader is a zombie and every entry under
``/proc/<pid>/task`` is a zombie or gone. A leader whose main thread exited
reads ``Z`` while other threads keep running; it is alive, is signalled
(signals reach the thread group), and blocks verification. ``waitpid`` targets
only fully dead children of the controller whose exact identity was recorded
for the lease.

Identity and signalling
-----------------------
A process identity is ``(pid, start_time)``, where start time is field 22 of
``/proc/<pid>/stat``. Before every signal the identity is re-read; where the
kernel supports pidfds the signal is sent through a pidfd opened before the
identity check, so a reused pid can never receive it. Without pidfd support
(kernels older than 5.3) the fallback re-reads the identity and then calls
``os.kill``; a reuse in that window is a residual race (TOCTOU). Exposure is
limited to processes the scan saw in the controller's own reparented tree,
and ``capabilities()`` reports ``pidfd_signals``. A supervised root's pid
cannot be reused while the supervisor holds its unreaped ``Popen`` handle, so
the root's process group is signalled only while the root is unreaped and its
identity matches.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Iterable
import uuid

PR_SET_CHILD_SUBREAPER = 36
PR_GET_CHILD_SUBREAPER = 37
RUN_MARK_ENV = "APIPE_VERIFIER_RUN_MARK"  # g0:allow:secrets #384 environment variable name, not a credential
TOKEN_ENV = "HERMES_SUPERVISION_TOKEN"  # g0:allow:secrets #168 environment variable name, not a credential


class SupervisorUnavailable(RuntimeError):
    """The supervisor cannot supervise (not Linux, closed, subreaper lost)."""


def _no_process_remains(exc: Exception) -> None:
    """#824: state on a failed start that no program of it runs, so a caller may forget the start. Set only where
    that is certain; an error without it says nothing."""
    exc.no_process_remains = True


def _popen(argv: list[str], **kwargs: Any) -> subprocess.Popen:
    """``subprocess.Popen`` whose error says whether a child of this start can still run (#824).

    The exception's type does not say it: ``Popen`` can raise ``OSError`` after the fork, while the child runs. So
    the object is read. No fork happened when ``_child_created`` is false (argument errors, a failed fork). When
    ``exec`` or ``chdir`` failed in the child, CPython waits for it before raising, which sets ``returncode``.
    Anything else, an interrupt included, states nothing.
    """
    popen = subprocess.Popen.__new__(subprocess.Popen)
    try:
        popen.__init__(argv, **kwargs)
    except (OSError, ValueError, TypeError, subprocess.SubprocessError) as exc:
        if not getattr(popen, "_child_created", True) or getattr(popen, "returncode", None) is not None:
            _no_process_remains(exc)
        raise
    return popen


_SUBREAPER_LOCK = threading.Lock()
_SUBREAPER_USERS = 0
_SUBREAPER_PREVIOUS: int | None = None


@dataclass(frozen=True)
class ProcInfo:
    pid: int
    ppid: int
    pgid: int
    sid: int
    state: str
    start_time: int
    # True only when the leader is a zombie AND no thread of the group is live.
    # A leader whose main thread exited reads "Z" while other threads still run.
    defunct: bool = False

    @property
    def identity(self) -> tuple[int, int]:
        return (self.pid, self.start_time)


@dataclass
class SupervisedProcess:
    """Controller-observed identity of one supervised root process."""

    lease_id: str
    handle_id: str
    pid: int
    pgid: int
    sid: int
    start_time: int
    spawned_at: float
    supervisor_instance: str
    token: str
    argv: list[str]
    popen: subprocess.Popen = field(repr=False)
    outcome: dict[str, Any] | None = None
    # Identity of the supervising (belt) process itself, so a later instance can prove it ended (#735).
    belt: dict[str, Any] = field(default_factory=dict)

    def metadata(self) -> dict[str, Any]:
        return {
            "supervised": True,
            "supervisor_instance": self.supervisor_instance,
            "pid": self.pid,
            "pgid": self.pgid,
            "sid": self.sid,
            "start_time": self.start_time,
            **self.belt,
        }


def read_boot_id() -> str | None:
    """This machine's boot id, or None where it cannot be read."""
    try:
        with open("/proc/sys/kernel/random/boot_id", encoding="utf-8") as fh:  # g0:allow:secrets boot id path, not a credential
            return fh.read().strip() or None
    except OSError:
        return None


def prove_belt_ended(meta: Any, *, snapshot: Any = None, boot_id: Any = None) -> dict[str, Any] | None:
    """Proof that the belt process that recorded ``meta`` has ended (#735), or None.

    Needs ``belt_pid`` and ``belt_start_time`` in the record; a record without them (older rows) is not proven
    (the hold is kept). Proven: the recorded boot id differs from this machine's current one (a reboot), no
    process has that pid, or the process at that pid has another start time. Anything unknown answers None.
    """
    if not sys.platform.startswith("linux") or not isinstance(meta, dict):
        return None
    pid, start = meta.get("belt_pid"), meta.get("belt_start_time")
    if type(pid) is not int or type(start) is not int or pid < 1 or start < 0:
        return None
    procs = (snapshot or _snapshot)()
    if os.getpid() not in procs:
        return None
    recorded_boot, current_boot = meta.get("belt_boot_id"), (boot_id or read_boot_id)()
    if isinstance(recorded_boot, str) and recorded_boot and current_boot and recorded_boot != current_boot:
        return {"how": "boot_id_differs", "belt_pid": pid, "belt_start_time": start}
    info = procs.get(pid)
    if info is None:
        if os.path.exists(f"/proc/{pid}"):
            return None
        how = "no_such_pid"
    elif info.start_time != start:
        how = "start_time_differs"
    else:
        return None
    return {"how": how, "belt_pid": pid, "belt_start_time": start}


def _libc():
    import ctypes

    return ctypes.CDLL(None, use_errno=True)


def _get_subreaper() -> int | None:
    try:
        import ctypes

        value = ctypes.c_int(0)
        if _libc().prctl(PR_GET_CHILD_SUBREAPER, ctypes.byref(value), 0, 0, 0) != 0:
            return None
        return int(value.value)
    except (OSError, AttributeError):
        return None


def _set_subreaper(value: int) -> str | None:
    """Return None on success or an error description."""
    try:
        import ctypes

        libc = _libc()
        if libc.prctl(PR_SET_CHILD_SUBREAPER, int(value), 0, 0, 0) != 0:
            return f"prctl(PR_SET_CHILD_SUBREAPER) failed: errno {ctypes.get_errno()}"
    except (OSError, AttributeError) as exc:
        return f"prctl unavailable: {exc}"
    return None


def read_proc(pid: int) -> ProcInfo | None:
    """Parse /proc/<pid>/stat; None if the process does not exist."""
    try:
        with open(f"/proc/{int(pid)}/stat", "rb") as fh:
            raw = fh.read().decode("utf-8", "replace")
    except (FileNotFoundError, ProcessLookupError, PermissionError, OSError):
        return None
    # comm is parenthesised and may contain spaces or parentheses.
    close = raw.rfind(")")
    if close < 0:
        return None
    rest = raw[close + 2:].split()
    if len(rest) < 20:
        return None
    try:
        state = rest[0]
        return ProcInfo(pid=int(pid), state=state, ppid=int(rest[1]), pgid=int(rest[2]),
                        sid=int(rest[3]), start_time=int(rest[19]),
                        defunct=state in ("Z", "X") and _all_threads_dead(int(pid)))
    except ValueError:
        return None


def _all_threads_dead(pid: int) -> bool:
    """True when every thread of the group is a zombie or gone.

    Unknown counts as alive: an unreadable task list never makes a process dead.
    """
    try:
        tids = os.listdir(f"/proc/{int(pid)}/task")
    except FileNotFoundError:
        return True  # whole group gone between the stat read and this one
    except OSError:
        return False
    for tid in tids:
        try:
            with open(f"/proc/{int(pid)}/task/{tid}/stat", "rb") as fh:
                raw = fh.read().decode("utf-8", "replace")
        except FileNotFoundError:
            continue  # this thread exited
        except OSError:
            return False
        rest = raw[raw.rfind(")") + 2:].split()
        if not rest or rest[0] not in ("Z", "X"):
            return False
    return True


def _snapshot() -> dict[int, ProcInfo]:
    procs: dict[int, ProcInfo] = {}
    try:
        names = os.listdir("/proc")
    except OSError:
        return procs
    for name in names:
        if name.isdigit():
            info = read_proc(int(name))
            if info is not None:
                procs[info.pid] = info
    return procs


def prove_root_ended(meta: Any, *, snapshot: Any = None) -> dict[str, Any] | None:
    """Proof that a recorded supervised root of ANOTHER supervisor instance has ended (#735), or None.

    ``meta`` is the stored ``SupervisedProcess.metadata()``: pid, start_time (field 22 of ``/proc/<pid>/stat``),
    sid and pgid. Proven ended means no process has that pid, or the process at that pid has another start time
    (the pid was reused), and no other process still sits in the recorded session or process group and is at least
    as young as the root. A descendant that detached into a new session is out of reach of this check: it is
    reparented away from a dead supervisor and carries no identity that was recorded. Anything unknown (not Linux,
    ``/proc`` unreadable, a field missing or not an int, the process alive or a zombie) answers None.
    """
    if not sys.platform.startswith("linux") or not isinstance(meta, dict):
        return None
    fields = {k: meta.get(k) for k in ("pid", "start_time", "sid", "pgid")}
    if any(type(v) is not int or v < 0 for v in fields.values()) or fields["pid"] < 1:
        return None
    procs = (snapshot or _snapshot)()
    if os.getpid() not in procs:  # an empty or partial /proc proves nothing
        return None
    pid, start = fields["pid"], fields["start_time"]
    info = procs.get(pid)
    if info is None:
        if os.path.exists(f"/proc/{pid}"):  # listed by the kernel but unreadable: not proof
            return None
        how = "no_such_pid"
    elif info.start_time != start:
        how = "start_time_differs"
    else:
        return None
    for other in procs.values():
        if other.pid != pid and other.start_time >= start and (other.sid == fields["sid"] or other.pgid == fields["pgid"]):
            return None
    return {"how": how, **fields}


def _read_env_value(pid: int, name: str) -> str | None:
    try:
        with open(f"/proc/{int(pid)}/environ", "rb") as fh:
            raw = fh.read()
    except OSError:
        return None
    prefix = (name + "=").encode()
    for entry in raw.split(b"\0"):
        if entry.startswith(prefix):
            return entry[len(prefix):].decode("utf-8", "replace")
    return None


def _read_token(pid: int) -> str | None:
    return _read_env_value(pid, TOKEN_ENV)


def find_token_holder(lease_id: str) -> int | None:
    """Pid of a living process whose supervision token names ``lease_id`` (#826), or None.

    A process whose environment cannot be read (another user's) is no evidence either way, as in the supervisor's
    own attribution; a process that cleared its environment is not found.
    """
    me = os.getpid()
    for info in _snapshot().values():
        if info.pid != me and not info.defunct and (_read_token(info.pid) or "").split(":")[1:2] == [lease_id]:
            return info.pid
    return None


class ProcessSupervisor:
    """Spawn, track, terminate and attest worker process trees (Linux)."""

    def __init__(self, *, deadline_s: float = 10.0) -> None:
        self.instance_id = "sup-" + uuid.uuid4().hex
        self.deadline_s = float(deadline_s)
        self._pid = os.getpid()
        self._lock = threading.RLock()
        self._roots: dict[str, list[SupervisedProcess]] = {}
        self._members: dict[str, dict[tuple[int, int], int]] = {}  # identity -> sid at observation
        self._closed = False
        self._lost_reason: str | None = None
        self._holds_subreaper = False
        self._reason: str | None = None
        self._pidfd = hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal")
        if not sys.platform.startswith("linux"):
            self._reason = f"platform {sys.platform!r} is not Linux"
        elif not os.path.isdir("/proc/self"):
            self._reason = "/proc is not mounted"
        else:
            self._reason = self._acquire_subreaper()
        self._self_sid = os.getsid(0) if self._reason is None else -1

    # -- capability -----------------------------------------------------
    def _acquire_subreaper(self) -> str | None:
        global _SUBREAPER_USERS, _SUBREAPER_PREVIOUS
        with _SUBREAPER_LOCK:
            previous = _get_subreaper()
            if previous is None:
                return "prctl(PR_GET_CHILD_SUBREAPER) unavailable"
            err = _set_subreaper(1)
            if err is not None:
                return err
            if _get_subreaper() != 1:
                return "child subreaper flag did not take effect"
            if _SUBREAPER_USERS == 0:
                _SUBREAPER_PREVIOUS = previous
            _SUBREAPER_USERS += 1
            self._holds_subreaper = True
        return None

    def _check_alive_capability(self) -> bool:
        if self._reason is not None or self._closed:
            return False
        if os.getpid() != self._pid:
            self._lost_reason = self._lost_reason or "supervisor used from a forked process"
        elif _get_subreaper() != 1:
            self._lost_reason = self._lost_reason or "child subreaper flag was cleared"
        return self._lost_reason is None

    @property
    def available(self) -> bool:
        return self._check_alive_capability()

    def capabilities(self) -> dict[str, Any]:
        available = self._check_alive_capability()
        reason = self._reason or self._lost_reason or ("supervisor closed" if self._closed else None)
        return {
            "available": available,
            "reason": None if available else reason,
            "platform": sys.platform,
            "instance_id": self.instance_id,
            "controller_pid": self._pid,
            "child_subreaper": self._reason is None and _get_subreaper() == 1,
            "pidfd_signals": self._pidfd,
            "attests_across_restart": False,
            "verifies_containers": False,
            "verifies_database_namespaces": False,
            "hostile_process_containment": False,
        }

    def close(self) -> None:
        """Stop acting as subreaper once no other instance in this process needs it."""
        global _SUBREAPER_USERS
        with self._lock:
            if self._closed:
                return
            self._closed = True
            if self._holds_subreaper:
                with _SUBREAPER_LOCK:
                    _SUBREAPER_USERS -= 1
                    if _SUBREAPER_USERS == 0 and _SUBREAPER_PREVIOUS == 0 and os.getpid() == self._pid:
                        _set_subreaper(0)
                self._holds_subreaper = False

    def __enter__(self) -> "ProcessSupervisor":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # -- spawn ----------------------------------------------------------
    def spawn(self, lease_id: str, argv: list[str], *, cwd: str | os.PathLike | None,
              env: dict[str, str] | None = None, stdin: Any = None, stdout: Any = None,
              stderr: Any = None) -> SupervisedProcess:
        """Start ``argv`` as a supervised root. ``stdin``, ``stdout`` and ``stderr`` are passed to ``Popen``
        unchanged (``None`` inherits), so a caller can give the worker a regular file to write to instead of a
        pipe nobody reads: such a worker can never block on its output.

        An error carries ``no_process_remains = True`` only when no program of this start can still run (#824):
        it was refused before ``Popen``, or ``Popen`` failed without leaving a child."""
        try:
            if not self._check_alive_capability():
                raise RuntimeError("process supervision unavailable: " + str(self.capabilities()["reason"]))
            if not isinstance(lease_id, str) or not lease_id:
                raise ValueError("lease_id must be a nonempty string")
            if not argv or not all(isinstance(a, str) for a in argv):
                raise ValueError("argv must be a nonempty list of strings")
            token = f"{self.instance_id}:{lease_id}:{secrets.token_hex(16)}"
            child_env = dict(os.environ if env is None else env)
            child_env[TOKEN_ENV] = token
        except Exception as exc:
            _no_process_remains(exc)
            raise
        with self._lock:
            spawned_at = time.time()
            popen = _popen(list(argv), cwd=cwd, env=child_env, start_new_session=True,
                           stdin=stdin, stdout=stdout, stderr=stderr)
            # The child is unreaped while we hold the handle, so its /proc entry
            # (even as a zombie) still describes this exact process.
            info = read_proc(popen.pid)
            if info is None:
                popen.kill()
                popen.wait()
                # #824: no statement: the root ran and may have started a child in another session.
                raise RuntimeError("spawned process identity could not be observed")
            me = read_proc(os.getpid())
            belt = {"belt_pid": os.getpid(), "belt_start_time": me.start_time, "belt_boot_id": read_boot_id()} \
                if me is not None else {}
            proc = SupervisedProcess(belt=belt,
                lease_id=lease_id, handle_id=f"{info.pid}@{info.start_time}", pid=info.pid, pgid=info.pgid,
                sid=info.sid, start_time=info.start_time, spawned_at=spawned_at,
                supervisor_instance=self.instance_id, token=token, argv=list(argv), popen=popen)
            self._roots.setdefault(lease_id, []).append(proc)
            self._members.setdefault(lease_id, {})
        return proc

    def run_isolated(self, argv: list[str], *, cwd: str | os.PathLike, env: dict[str, str],
                     timeout: float, on_spawn: Callable[[dict[str, int] | None], None] | None = None,
                     ) -> tuple[int, str, dict[str, Any]]:
        """Run ``argv`` in its own session and process group with exactly ``env`` (#276).

        Output (stdout and stderr combined) goes to an unlinked temp file, so a
        leftover descendant holding the descriptor cannot block the call. After
        the root exits, or on timeout, every remaining member of the group is
        sent SIGTERM, then SIGKILL, and zombies reparented to this subreaper are
        reaped. A timeout raises ``subprocess.TimeoutExpired`` once the group is
        gone; a group that survives SIGKILL raises ``RuntimeError``.

        Escapees (#384): a descendant that left the group (``setsid``, double
        fork) is killed too, through ``_signal_identity``. It is attributed to
        this run by a per-run random marker, added to the child environment as
        ``RUN_MARK_ENV`` and read back from ``/proc/<pid>/environ``, or by
        descent from the root seen in a scan just before the group is killed.
        Processes of other runs, leases or the controller carry neither and are
        never signalled. The marker is an addition to ``env`` (the only one); it
        is not listed in ``env_keys`` and its value is never recorded. The scan
        repeats until nothing is left, so an escapee that forks again is caught.
        Limit: a process that clears its environment AND double-forks before
        any scan sees it is not attributable and may survive.

        Returns ``(returncode, output, record)``; the record holds pgid, sid,
        the sorted env key names (never values) and ``escapees_killed``, the
        sorted pids of escapees that were killed.

        ``on_spawn`` is called once the root exists, with its identity (None if unreadable); if it raises,
        the group is killed like after any other error (#817), and its exception becomes the cause of the
        ``RuntimeError`` when something survived (#826).
        """
        import tempfile

        if not self._check_alive_capability():
            raise SupervisorUnavailable("process supervision unavailable: " + str(self.capabilities()["reason"]))
        if not argv or not all(isinstance(a, str) for a in argv):
            raise ValueError("argv must be a nonempty list of strings")
        child_env = dict(env)
        mark = secrets.token_hex(16)
        spawn_env = dict(child_env)
        spawn_env[RUN_MARK_ENV] = mark
        with tempfile.TemporaryFile() as out:
            popen = subprocess.Popen(list(argv), cwd=cwd, env=spawn_env, stdin=subprocess.DEVNULL,
                                     stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
            pgid = popen.pid  # session leader: pid == pgid == sid
            info = read_proc(pgid)  # the root is unreaped, so this is its exact identity
            root_ident = info.identity if info else None
            record: dict[str, Any] = {"pgid": info.pgid if info else pgid, "sid": info.sid if info else pgid,
                                      "env_keys": sorted(child_env), "escapees_killed": []}
            timed_out = False
            seen: dict[tuple[int, int], None] = {}
            survivors: list[int] = []
            escaped: set[int] = set()
            failed: Exception | None = None
            try:
                try:
                    if on_spawn is not None:
                        on_spawn(_identity(info))
                    # The root stays a zombie (not reaped) until the group is killed and the
                    # descent recorded, so its pid, pgid and sid cannot be reused meanwhile (#384).
                    timed_out = not self._wait_exit(popen.pid, timeout)
                    if root_ident is not None:
                        self._note_descent(popen.pid, seen, root_ident)
                finally:
                    survivors = self._kill_group(pgid, keep=popen.pid)
                    try:
                        popen.wait(timeout=5)  # reaps the root and stores its return code
                    except subprocess.TimeoutExpired:
                        pass
                    killed, escaped = self._kill_escapees(mark, seen)
                    record["escapees_killed"] = sorted(killed)
            except Exception as exc:  # noqa: BLE001 - kept, and raised below
                failed = exc  # raised again below, unless something survived: that must not be hidden (#826)
            if survivors:
                raise RuntimeError(f"verifier process group {pgid} survived SIGKILL: {survivors}") from failed
            if escaped:
                raise RuntimeError(f"verifier escapee processes survived SIGKILL: {sorted(escaped)}") from failed
            if failed is not None:
                raise failed
            if timed_out:
                out.seek(0)
                raise subprocess.TimeoutExpired(list(argv), timeout, out.read())
            out.seek(0)
            return popen.returncode, out.read().decode("utf-8", "replace"), record

    @staticmethod
    def _wait_exit(pid: int, timeout: float) -> bool:
        """Wait until child ``pid`` has exited without reaping it; False on timeout.

        The child stays a zombie, so its pid cannot be reused until the caller
        reaps it (``Popen.wait``). A pidfd becomes readable on exit (no polling);
        without one, ``waitid(WNOHANG | WNOWAIT)`` is retried until the deadline.
        """
        import select

        flags = os.WEXITED | os.WNOWAIT
        deadline = time.monotonic() + timeout
        try:
            fd = os.pidfd_open(pid)
        except (AttributeError, OSError):
            fd = None
        if fd is not None:
            try:
                poller = select.poll()
                poller.register(fd, select.POLLIN)
                return bool(poller.poll(max(0.0, timeout) * 1000))
            finally:
                os.close(fd)
        while True:
            if os.waitid(os.P_PID, pid, flags | os.WNOHANG) is not None:
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.01)

    def _group_members(self, pgid: int, keep: int | None = None) -> list[ProcInfo]:
        """Live members of the group; zombies reparented to us are reaped and dropped.

        ``keep`` is a pid never reaped here (the root, which ``Popen.wait`` reaps
        so that its return code is stored).
        """
        live = []
        for info in _snapshot().values():
            if info.pgid != pgid:
                continue
            if info.defunct:
                if info.ppid == os.getpid() and info.pid != keep:
                    try:
                        os.waitpid(info.pid, os.WNOHANG)
                    except ChildProcessError:
                        pass
                continue
            live.append(info)
        return live

    def _kill_group(self, pgid: int, keep: int | None = None) -> list[int]:
        for sig, wait_s in ((signal.SIGTERM, 2.0), (signal.SIGKILL, 5.0)):
            try:
                os.killpg(pgid, sig)
            except (ProcessLookupError, PermissionError):
                pass
            deadline = time.monotonic() + wait_s
            while True:
                members = self._group_members(pgid, keep)
                if not members:
                    return []
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.02)
        return [m.pid for m in self._group_members(pgid, keep)]

    def _note_descent(self, root_pid: int, seen: dict[tuple[int, int], None],
                      root_ident: tuple[int, int]) -> None:
        """Record identities of the root's current descendants (attribution by descent).

        Only for the root's recorded identity ``(pid, start_time)``; if the pid
        now belongs to another process nothing is recorded.
        """
        now = read_proc(root_pid)
        if now is None or now.identity != root_ident:
            return
        for info in self.descendants(root_pid):
            seen[info.identity] = None

    def _escapee_candidates(self, mark: str, seen: dict[tuple[int, int], None]) -> list[ProcInfo]:
        """Live processes of this run: marked, or recorded/descended from a recorded one."""
        procs = _snapshot()
        me = os.getpid()
        marked = set(seen)
        for info in procs.values():
            if info.pid == me or info.defunct:
                continue
            if _read_env_value(info.pid, RUN_MARK_ENV) == mark:
                marked.add(info.identity)
        # Children of attributed processes belong to the run as well.
        known = {ident[0] for ident in marked if procs.get(ident[0]) is not None
                 and procs[ident[0]].start_time == ident[1]}
        for desc in [d for pid in list(known) for d in self.descendants(pid, procs)]:
            marked.add(desc.identity)
        out = []
        for ident in marked:
            info = procs.get(ident[0])
            if info is None or info.start_time != ident[1] or info.pid == me:
                continue
            if info.defunct:
                if info.ppid == me:
                    try:
                        os.waitpid(info.pid, os.WNOHANG)
                    except ChildProcessError:
                        pass
                continue
            out.append(info)
        for info in out:
            seen[info.identity] = None
        return out

    def _kill_escapees(self, mark: str, seen: dict[tuple[int, int], None]) -> tuple[set[int], set[int]]:
        """SIGTERM then SIGKILL every live process of this run; returns (killed, survivors)."""
        signalled: set[int] = set()
        survivors: list[ProcInfo] = []
        for sig, wait_s in ((signal.SIGTERM, 2.0), (signal.SIGKILL, 5.0)):
            deadline = time.monotonic() + wait_s
            sent: set[tuple[int, int]] = set()
            while True:
                survivors = self._escapee_candidates(mark, seen)
                if not survivors:
                    return signalled, set()
                for info in survivors:
                    if info.identity not in sent and self._signal_identity(info.identity, sig):
                        sent.add(info.identity)
                        signalled.add(info.pid)
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.02)
        left = {i.pid for i in self._escapee_candidates(mark, seen)}
        return signalled - left, left

    def discard(self, proc: SupervisedProcess) -> None:
        """Kill a just-spawned root whose controller record could not be written.

        The lease can no longer be attested: the root is marked unverified.
        """
        with self._lock:
            self._signal_group(proc, signal.SIGKILL)
            try:
                proc.popen.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass  # recorded as unverified below
            self._record(proc, "termination_unverified", root_status="discarded", signalled=True,
                         reason="spawn_record_failed")

    def roots(self, lease_id: str) -> list[SupervisedProcess]:
        with self._lock:
            return list(self._roots.get(lease_id, []))

    def owns(self, lease_id: str, handle_id: str) -> bool:
        return any(p.handle_id == handle_id for p in self.roots(lease_id))

    def root_exit_status(self, lease_id: str, handle_id: str) -> int | None:
        """Exit status of a root this instance spawned, ``None`` while it runs (negative: killed by that signal).

        The root is observed with ``waitid(WNOWAIT)`` and is not reaped. It stays a zombie, so its pid, group and
        session stay reserved and attributable until ``terminate_lease`` reaps it and verifies its tree.
        """
        for root in self.roots(lease_id):
            if root.handle_id != handle_id:
                continue
            with self._lock:
                if root.popen.returncode is not None:
                    return root.popen.returncode
                try:
                    done = os.waitid(os.P_PID, root.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
                except ChildProcessError:
                    return root.popen.returncode
            if done is None or done.si_pid == 0:
                return None
            return done.si_status if done.si_code == os.CLD_EXITED else -done.si_status
        return None

    # -- discovery ------------------------------------------------------
    @staticmethod
    def descendants(root_pid: int, procs: dict[int, ProcInfo] | None = None) -> list[ProcInfo]:
        """All processes reachable from ``root_pid`` through ppid links (root excluded)."""
        procs = _snapshot() if procs is None else procs
        children: dict[int, list[ProcInfo]] = {}
        for info in procs.values():
            children.setdefault(info.ppid, []).append(info)
        out: list[ProcInfo] = []
        stack = [int(root_pid)]
        seen = {int(root_pid)}
        while stack:
            for child in children.get(stack.pop(), []):
                if child.pid not in seen:
                    seen.add(child.pid)
                    out.append(child)
                    stack.append(child.pid)
        return out

    def _root_matches(self, root: SupervisedProcess, procs: dict[int, ProcInfo]) -> bool:
        info = procs.get(root.pid)
        return info is not None and info.start_time == root.start_time and root.popen.returncode is None

    def _scan(self) -> tuple[dict[str, list[ProcInfo]], list[ProcInfo], dict[int, ProcInfo]]:
        """Attribute the candidate universe to leases. Returns (members, unattributed, snapshot)."""
        procs = _snapshot()
        me = self._pid
        children: dict[int, list[ProcInfo]] = {}
        for info in procs.values():
            children.setdefault(info.ppid, []).append(info)
        with self._lock:
            root_by_identity: dict[tuple[int, int], str] = {}
            sid_owner: dict[int, tuple[str, float]] = {}
            token_owner: dict[str, str] = {}
            for lease_id, roots in self._roots.items():
                for root in roots:
                    token_owner[root.token] = lease_id
                    if self._root_matches(root, procs):
                        root_by_identity[(root.pid, root.start_time)] = lease_id
                        sid_owner[root.sid] = (lease_id, root.start_time)
            member_owner: dict[tuple[int, int], str] = {}
            for lease_id, members in self._members.items():
                for ident in members:
                    member_owner[ident] = lease_id
                    # A recorded session leader (sid == pid) vouches for its session only
                    # while that exact leader identity still exists (alive or unreaped).
                    # Once it is gone its pid, and so the sid value, can be reused by an
                    # unrelated process with its own session.
                    leader = procs.get(ident[0])
                    if members[ident] == ident[0] and leader is not None and leader.start_time == ident[1]:
                        sid_owner.setdefault(ident[0], (lease_id, ident[1]))
            found: dict[str, list[ProcInfo]] = {}
            unattributed: list[ProcInfo] = []

            def walk(info: ProcInfo, owner: str | None) -> None:
                ident = info.identity
                owner = root_by_identity.get(ident) or member_owner.get(ident) or owner
                if owner is not None:
                    found.setdefault(owner, []).append(info)
                elif not info.defunct:
                    unattributed.append(info)
                for child in children.get(info.pid, []):
                    walk(child, owner)

            for top in children.get(me, []):
                if top.sid == self._self_sid:
                    continue  # The controller's own children; never a supervised descendant.
                owner = root_by_identity.get(top.identity) or member_owner.get(top.identity)
                if owner is None and top.sid in sid_owner and top.start_time >= sid_owner[top.sid][1]:
                    owner = sid_owner[top.sid][0]
                if owner is None:
                    owner = token_owner.get(_read_token(top.pid) or "")
                walk(top, owner)
            for lease_id, infos in found.items():
                members = self._members.setdefault(lease_id, {})
                for info in infos:
                    if (info.pid, info.start_time) not in root_by_identity:
                        members[info.identity] = info.sid
        return found, unattributed, procs

    def refresh(self) -> None:
        """Record current descendants so later reparented processes stay attributable."""
        if self._check_alive_capability():
            self._scan()

    # -- signalling -----------------------------------------------------
    def _signal_identity(self, ident: tuple[int, int], sig: int) -> bool:
        pid, start = ident
        if self._pidfd:
            try:
                fd = os.pidfd_open(pid)
            except OSError:
                return False
            try:
                info = read_proc(pid)
                if info is None or info.start_time != start:
                    return False  # pid reused or gone; never signal a different process
                signal.pidfd_send_signal(fd, sig)
                return True
            except OSError:
                return False
            finally:
                os.close(fd)
        info = read_proc(pid)
        if info is None or info.start_time != start:
            return False
        try:
            os.kill(pid, sig)
            return True
        except OSError:
            return False

    def _signal_group(self, root: SupervisedProcess, sig: int) -> None:
        # Only while the root is unreaped (its pid, and therefore its pgid, is reserved).
        info = read_proc(root.pid)
        if root.popen.returncode is None and info is not None and info.start_time == root.start_time:
            try:
                os.killpg(root.pgid, sig)
            except OSError:
                pass  # group already empty; per-identity signals follow

    def _reap(self, lease_id: str, infos: Iterable[ProcInfo]) -> None:
        """waitpid only fully dead children of the controller whose exact identity was recorded for the lease."""
        recorded = self._members.get(lease_id, {})
        for info in infos:
            if info.defunct and info.ppid == self._pid and info.identity in recorded:
                try:
                    os.waitpid(info.pid, os.WNOHANG)
                except ChildProcessError:
                    continue

    # -- termination ----------------------------------------------------
    def terminate_lease(self, lease_id: str, *, grace_s: float = 2.0) -> list[dict[str, Any]]:
        """Terminate every supervised tree of ``lease_id`` and report verified outcomes.

        Already verified roots are returned unchanged without new signals.
        Signals go only to identities this supervisor observed; a root whose
        identity no longer matches stops all signalling for the lease.
        """
        with self._lock:
            roots = list(self._roots.get(lease_id, []))
            if not roots:
                return []
            pending = [r for r in roots if not (r.outcome and r.outcome["outcome"] == "terminated_verified")]
            if not pending:
                return [dict(r.outcome or {}) for r in roots]
            if not self._check_alive_capability():
                for r in pending:
                    self._record(r, "termination_unverified", root_status="unknown", signalled=False,
                                 reason="supervisor_unavailable")
                return [dict(r.outcome or {}) for r in roots]
            root_ids = {(r.pid, r.start_time) for r in roots}
            root_status: dict[str, str] = {}
            procs = _snapshot()
            for r in pending:
                info = procs.get(r.pid)
                if r.popen.returncode is not None:
                    root_status[r.handle_id] = "reaped_earlier"
                elif info is None or info.start_time != r.start_time:
                    root_status[r.handle_id] = "identity_mismatch"
                elif info.defunct:
                    root_status[r.handle_id] = "exited_before_recovery"
                else:
                    root_status[r.handle_id] = "running"
            lease_signal_ok = "identity_mismatch" not in root_status.values()
            signalled: set[int] = set()

            def non_root(found: dict[str, list[ProcInfo]]) -> list[ProcInfo]:
                return [i for i in found.get(lease_id, []) if i.identity not in root_ids]

            def send(sig: int) -> None:
                found, _, _ = self._scan()  # record members before any of them can be reparented
                for r in pending:
                    self._signal_group(r, sig)
                for info in found.get(lease_id, []):
                    # A zombie leader with live threads is alive; signalling it reaches the thread group.
                    if not info.defunct and self._signal_identity(info.identity, sig):
                        signalled.add(info.pid)

            def settle(until: float) -> list[ProcInfo]:
                while True:
                    found, _, _ = self._scan()
                    members = non_root(found)
                    self._reap(lease_id, members)
                    if not members:
                        # Reap roots last: an unreaped root keeps its pid, pgid and sid reserved.
                        for r in pending:
                            if r.popen.returncode is None:
                                r.popen.poll()
                    roots_done = all(r.popen.returncode is not None for r in pending)
                    if (roots_done and not members) or time.monotonic() >= until:
                        return members
                    time.sleep(0.02)

            if lease_signal_ok:
                start = time.monotonic()
                send(signal.SIGTERM)
                members = settle(start + max(0.0, grace_s))
                deadline = start + max(0.0, grace_s) + self.deadline_s
                while (members or any(r.popen.returncode is None for r in pending)) and time.monotonic() < deadline:
                    send(signal.SIGKILL)
                    members = settle(min(deadline, time.monotonic() + 0.25))
            final_found, final_unattributed, _ = self._scan()
            survivors = sorted({i.pid for i in final_found.get(lease_id, [])})
            earliest = min(r.start_time for r in roots)
            blocking = sorted(u.pid for u in final_unattributed if u.start_time >= earliest)
            for r in pending:
                reaped = r.popen.returncode is not None
                verified = lease_signal_ok and reaped and not survivors and not blocking
                if verified:
                    reason = None
                elif not lease_signal_ok:
                    reason = "identity_mismatch"
                elif not reaped:
                    reason = "root_not_reaped"
                elif survivors:
                    reason = "descendants_survived"
                else:
                    reason = "unattributed_reparented_processes"
                self._record(r, "terminated_verified" if verified else "termination_unverified",
                             root_status=root_status[r.handle_id], signalled=lease_signal_ok, reason=reason,
                             surviving_pids=survivors, unattributed_pids=blocking,
                             descendants_signalled=sorted(signalled - {r.pid}))
            return [dict(r.outcome or {}) for r in roots]

    def outcomes(self, lease_id: str) -> list[dict[str, Any]]:
        """Stored termination outcomes for the lease's roots, without sending any signal.

        A root that was never terminated is reported unverified (``termination_not_attempted``).
        """
        out = []
        for r in self.roots(lease_id):
            if r.outcome is not None:
                out.append(dict(r.outcome))
            else:
                out.append({"handle_id": r.handle_id, "lease_id": r.lease_id, "pid": r.pid,
                            "start_time": r.start_time, "supervisor_instance": r.supervisor_instance,
                            "termination_requested": False, "signals_sent": False, "root_status": "not_terminated",
                            "outcome": "termination_unverified", "reason": "termination_not_attempted",
                            "exit_code": r.popen.returncode, "surviving_pids": [], "unattributed_pids": [],
                            "descendants_signalled": []})
        return out

    def _record(self, root: SupervisedProcess, outcome: str, *, root_status: str, signalled: bool,
                reason: str | None, surviving_pids: list[int] | None = None,
                unattributed_pids: list[int] | None = None,
                descendants_signalled: list[int] | None = None) -> dict[str, Any]:
        root.outcome = {
            "handle_id": root.handle_id,
            "lease_id": root.lease_id,
            "pid": root.pid,
            "start_time": root.start_time,
            "supervisor_instance": root.supervisor_instance,
            "termination_requested": True,
            "signals_sent": signalled,
            "root_status": root_status,
            "outcome": outcome,
            "reason": reason,
            "exit_code": root.popen.returncode,
            "surviving_pids": surviving_pids or [],
            "unattributed_pids": unattributed_pids or [],
            "descendants_signalled": descendants_signalled or [],
        }
        return dict(root.outcome)

    def attests_writers_terminated(self, lease_id: str) -> bool:
        """True only if this instance spawned every root of the lease and verified each tree's exit."""
        if not self._check_alive_capability():
            return False
        roots = self.roots(lease_id)
        return bool(roots) and all(
            r.supervisor_instance == self.instance_id
            and r.outcome is not None
            and r.outcome["outcome"] == "terminated_verified"
            and r.popen.returncode is not None
            for r in roots)


def _identity(info: ProcInfo | None) -> dict[str, int] | None:
    """The fields ``prove_root_ended`` needs, or None."""
    return None if info is None else {"pid": info.pid, "start_time": info.start_time,
                                      "sid": info.sid, "pgid": info.pgid}


def run_group_with_timeout(argv: list[str], *, cwd: Path, timeout: float,
                           on_spawn: Callable[[dict[str, int] | None], None] | None = None,
                           env: dict[str, str] | None = None) -> int:
    """``subprocess.run`` equivalent whose timeout kills the whole process group and reaps it (#370).

    Plain ``subprocess.run`` kills only the direct child, leaving grandchildren running after the
    reservation is released. On POSIX the child leads its own session, so ``killpg`` reaches all of it;
    elsewhere it falls back to killing the child (a Windows job object is not implemented).

    The child is not reaped until the group is killed (#384): on POSIX the exit is awaited without
    reaping, so the child stays a zombie and its pid and pgid cannot be reused while ``killpg`` runs.
    The group is killed after every run (also after a normal exit, a child that closed its output and
    lives on, or an exception such as KeyboardInterrupt) and only then is the child reaped. Output is
    discarded, as it always was, so no pipe held by a descendant can block the wait.
    """
    posix = os.name == "posix"
    exited = True
    with subprocess.Popen(argv, cwd=cwd, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
                          env=env, start_new_session=posix) as proc:
        try:
            if on_spawn is not None:
                on_spawn(_identity(read_proc(proc.pid)))
            if posix:
                exited = ProcessSupervisor._wait_exit(proc.pid, timeout)
            else:
                try:
                    proc.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    exited = False
        finally:
            if posix:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
            elif proc.poll() is None:
                proc.kill()
            proc.wait()
        if not exited:
            raise subprocess.TimeoutExpired(argv, timeout)
        return proc.returncode
