"""Milestone verification and worktree-availability methods of the Controller (#278).

A pure move out of the hub module ``agentic_pipeline.controller``; method bodies are unchanged except where a
body reads a name that tests patch on ``agentic_pipeline.controller`` (``_git_source_is_current`` and
``_milestone_evidence_current`` are read through a call-time hub import).
"""
from __future__ import annotations

from collections.abc import Iterator
import contextlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
from typing import Any
import uuid

from . import lease_clock, test_correction
from ._controller_git import git_text, run_git
from .acceptance_executor import digest, verify_artifacts, verify_frozen
from .approval_signature import signers_path_for_freeze, touched_paths
from .process_supervisor import prove_root_ended, read_boot_id
from .process_supervisor import run_group_with_timeout as _run_group_with_timeout
from .protected_set import diff_findings
from .testing_contracts import LAYERS, SHA, skill_file, validate_contract
from ._controller_base import (
    VERIFICATION_COMMAND_TIMEOUT,
    verification_reservation_ttl,
    ControllerError,
    _is_supervised_metadata,
    _generated_receipt_paths,
    _invalidate_stale_milestones,
    _now_iso,
    _require_request_actor,
    _require_safe_receipt_path,
    _stranded_release_recorded,
    _worktree_paths_overlap,
)


_VERIFIER_ENV_ALLOW = frozenset({"PATH", "HOME", "LANG", "TMPDIR", "TERM", "PYTHONHASHSEED"})
_VERIFIER_ENV_DENY_PREFIXES = ("APIPE_LEASE", "APIPE_WORKER")
_VERIFIER_ENV_DENY_PARTS = ("TOKEN", "SECRET", "CREDENTIAL", "PASSWORD", "API_KEY")


def scrub_verifier_env(env: dict[str, str]) -> dict[str, str]:
    """Environment for the isolated verifier (#276). Pure; never mutates ``env``.

    There is no single lease credential variable today: lease ids live in the
    controller database and are handed to workers by argument. The scrub is
    therefore an allowlist (PATH, HOME, LANG, LC_*, TMPDIR, TERM) with a
    deny filter on top: APIPE_LEASE*/APIPE_WORKER* and any name containing
    TOKEN, SECRET, CREDENTIAL, PASSWORD or API_KEY (case-insensitive) are dropped
    even when allowlisted-looking, so a future lease credential variable cannot
    leak by default. PYTHON* is dropped (PYTHONPATH, PYTHONSTARTUP and
    PYTHONHOME inject code into the verifier) except PYTHONHASHSEED, which
    only fixes hash randomisation. APIPE_VERIFIER=1 marks the verifier.
    """
    out: dict[str, str] = {}
    for name, value in env.items():
        upper = name.upper()
        if upper.startswith(_VERIFIER_ENV_DENY_PREFIXES) or any(p in upper for p in _VERIFIER_ENV_DENY_PARTS):
            continue
        if name in _VERIFIER_ENV_ALLOW or name.startswith("LC_"):
            out[name] = value
    out["APIPE_VERIFIER"] = "1"
    return out


_LOG = logging.getLogger(__name__)
_TEMP_ROOT_ENV = "PYTEST_DEBUG_TEMPROOT"
#: Longest wait for the removal of a command's temp root; far below the reservation's margin.
_TEMP_REMOVAL_TIMEOUT = 30.0


def _make_directories_writable(root: str) -> None:
    """Give the owner rwx on ``root`` and on the directories below it, so ``rmtree`` can empty them.

    Each mode is changed through the descriptor ``fwalk`` opened without following a link, so
    nothing outside ``root`` is touched. A directory that cannot be opened is left as it is.
    """
    if sys.platform != "win32":  # no fwalk there; a read-only directory does not stop a removal
        with contextlib.suppress(OSError):
            for _path, _directories, _files, descriptor in os.fwalk(root):
                with contextlib.suppress(OSError):
                    os.fchmod(descriptor, stat.S_IMODE(os.fstat(descriptor).st_mode) | stat.S_IRWXU)


def _remove_temp_root(root: str, identity: tuple[int, int]) -> None:
    """Remove the directory ``root`` with identity (device, inode), waiting ``_TEMP_REMOVAL_TIMEOUT`` at most.

    The command ran as this user and may have replaced it: then nothing is deleted. ``rmtree``
    removes links inside without following them. After an error the rest is still removed. Never
    raises, so a result is never changed.
    """
    problem: list[str] = []

    def remove() -> None:
        try:
            found = os.lstat(root)
            if not stat.S_ISDIR(found.st_mode) or (found.st_dev, found.st_ino) != identity:
                problem.append("it was replaced, so nothing was deleted")
                return
            _make_directories_writable(root)
            try:
                shutil.rmtree(root)
            except OSError as exc:  # rmtree stops at the first error: name it, then remove the rest
                problem.append(f"{type(exc).__name__}: {exc}")
                shutil.rmtree(root, ignore_errors=True)
        except OSError as exc:
            problem.append(f"{type(exc).__name__}: {exc}")

    try:
        worker = threading.Thread(target=remove, name="apipe-temp-removal", daemon=True)
        worker.start()
        worker.join(_TEMP_REMOVAL_TIMEOUT)
        if worker.is_alive():
            problem.append(f"removal took longer than {_TEMP_REMOVAL_TIMEOUT} s")
    except RuntimeError as exc:  # no thread could be started
        problem.append(str(exc))
    # Still there after any other failure, too; gone (the command removed it) is no problem.
    if os.path.lexists(root):
        problem.append("it is still there")
    if problem:
        _LOG.warning("temporary directory %s of a verification command was not removed: %s", root, problem[0])


@contextlib.contextmanager
def _child_temp_root(env: dict[str, str], worktree: str) -> Iterator[dict[str, str]]:
    """``env`` with a fresh ``PYTEST_DEBUG_TEMPROOT`` for one verification command, removed afterwards (#859).

    Without one, a pytest run in the command removes old directories under the shared
    ``pytest-of-<user>`` when it exits, inside the command's time limit. A value already in ``env``
    is kept. If no directory can be made outside ``worktree``, ``env`` is used as it is.
    """
    if _TEMP_ROOT_ENV in env:
        yield env
        return
    try:
        root = os.path.realpath(tempfile.mkdtemp(prefix="apipe-vt-"))  # short: socket paths are limited
        made = os.lstat(root)
    except OSError as exc:
        _LOG.warning("no temporary directory for the verification command: %s", exc)
        yield env
        return
    try:
        if _worktree_paths_overlap(root, worktree):
            _LOG.warning("temporary directory %s lies in the work tree and is not used", root)
            yield env
        else:
            yield {**env, _TEMP_ROOT_ENV: root}
    finally:
        _remove_temp_root(root, (made.st_dev, made.st_ino))


class _VerificationMixin:
    """Milestone verification methods and the worktree, reservation and receipt helpers they rely on."""

    #: Verify command timeout in seconds; the reservation TTL is derived from it (#370).
    _verification_timeout: float = VERIFICATION_COMMAND_TIMEOUT

    def _worktree_conflict(self, conn: sqlite3.Connection, worktree: str,
                           *, excluding_lease: str | None = None, owner: str | None = None) -> sqlite3.Row | None:
        # ``owner``'s own ACTIVE lease is its tracked writer, fenced by lease
        # identity elsewhere; only other leases, or its own ended ones whose
        # writer may linger, hold the worktree. This scans every lease row and
        # calls realpath on each, so cost grows linearly with the lease count
        # (#169); deliberately unindexed at current scale, ACTIVE rows sort first.
        for lease in conn.execute("SELECT lease_id, feature_id, canonical_worktree, status FROM leases ORDER BY status = 'ACTIVE' DESC"):
            if lease["status"] == "ACTIVE" and owner is not None and lease["feature_id"] == owner:
                continue
            if (lease["lease_id"] != excluding_lease and _worktree_paths_overlap(lease["canonical_worktree"], worktree)
                    and not (self._writers_terminated(lease) and not self._start_unaccounted(conn, lease["lease_id"]))
                    and not self._stranded_hold_released(conn, lease)
                    and not self._ended_without_a_start(conn, lease)):
                return lease
        return None

    def _start_unaccounted(self, conn: sqlite3.Connection, lease_id: str) -> bool:
        """#824: a start intent was not removed. No attestation about the lease's recorded processes covers it."""
        return conn.execute("SELECT 1 FROM spawn_intents WHERE lease_id = ?", (lease_id,)).fetchone() is not None

    def _nothing_started(self, conn: sqlite3.Connection, lease_id: str) -> bool:
        """#824: the lease was taken without a worker and neither a process start nor any resource is recorded."""
        return conn.execute(
            "SELECT 1 FROM takeover_leases t WHERE t.lease_id = ? "
            "AND NOT EXISTS (SELECT 1 FROM spawn_intents s WHERE s.lease_id = t.lease_id) "
            "AND NOT EXISTS (SELECT 1 FROM owned_resources o WHERE o.lease_id = t.lease_id)",
            (lease_id,)).fetchone() is not None

    def _ended_without_a_start(self, conn: sqlite3.Connection, lease: dict[str, Any] | sqlite3.Row) -> bool:
        """#824: True for an ended taken-over lease under which nothing was started. It needs no proof that a run
        ended: a start needs an ACTIVE lease, so nothing can be started under it any more."""
        return lease["status"] in ("EXPIRED", "FENCED", "RELEASED") and self._nothing_started(conn, lease["lease_id"])

    def _stranded_hold_released(self, conn: sqlite3.Connection, lease: dict[str, Any] | sqlite3.Row) -> bool:
        """True when ``release_stranded_worker_holds`` recorded proof (#735) for every supervised root of this ended lease."""
        if lease["status"] == "ACTIVE":
            return False
        rows = [r for r in conn.execute("SELECT status, metadata_json FROM owned_resources WHERE lease_id = ? "
                                        "AND resource_type = 'process'", (lease["lease_id"],))
                if _is_supervised_metadata(r["metadata_json"])]
        return bool(rows) and all(
            r["status"] == "CLEANED" and _stranded_release_recorded(json.loads(r["metadata_json"])) for r in rows)

    def _legacy_verifier_history_unknown(self, conn: sqlite3.Connection) -> bool:
        marker = conn.execute("SELECT initialized_without_legacy_schema FROM controller_verifier_history WHERE id = 1").fetchone()
        return marker is None or marker[0] != 1

    def _require_known_verifier_history(self, conn: sqlite3.Connection) -> None:
        if self._legacy_verifier_history_unknown(conn):
            raise ControllerError("worktree_history_unknown", "$.canonical_worktree", "known verifier history", None,
                                  category="ACCEPTANCE_GAP", retryable=False,
                                  required_action="legacy verifier history is unknown; trusted supervision is not yet supported")

    def _require_worktree_available(self, conn: sqlite3.Connection, worktree: str,
                                    *, excluding_lease: str | None = None, owner: str | None = None) -> None:
        self._require_known_verifier_history(conn)
        lease = self._worktree_conflict(conn, worktree, excluding_lease=excluding_lease, owner=owner)
        if lease is None:
            return
        if lease["status"] == "ACTIVE":
            raise ControllerError("worktree_lease_busy", "$.canonical_worktree", "no overlapping active lease",
                                  worktree, category="INFRA_WAIT", retryable=True,
                                  required_action="an active lease exists; termination must also be verified before reuse")
        raise ControllerError("worktree_writer_unverified", "$.canonical_worktree", "verified termination of prior writers",
                              worktree, category="ACCEPTANCE_GAP", retryable=False,
                              required_action=f"lease {lease['lease_id']} ended and the end of its worker is not proven here; "
                                              "only the process that started it, or proof that it ended (#735), releases "
                                              "the hold ('Operating worktree holds' in docs/portable-lifecycle-contract.md): "
                                              "apipe run releases it on proof that the worker and the earlier run ended; "
                                              "do not reuse this worktree")

    def _require_no_verification_reservation(self, conn: sqlite3.Connection, worktree: str,
                                             *, for_verification: bool = False) -> None:
        """Refuse while a verification holds the worktree. Call inside BEGIN IMMEDIATE (#168).

        A reservation past ``expires_at`` is stale (its verifier crashed) and is dropped, the
        same way an ACTIVE lease past its TTL is expired. Its verifier may still run: a writer
        (not ``for_verification``) is also refused while ``_unfinished_verification`` says so (#817).
        """
        reading = lease_clock.read()
        for r in conn.execute("SELECT reservation_id, reserved_at, expires_at FROM verification_reservations").fetchall():
            if lease_clock.is_over(conn, r["reservation_id"], r["reserved_at"], r["expires_at"], reading):
                conn.execute("DELETE FROM verification_reservations WHERE reservation_id = ?", (r["reservation_id"],))
                lease_clock.forget(conn, r["reservation_id"])
        for held in conn.execute("SELECT canonical_worktree FROM verification_reservations"):
            if _worktree_paths_overlap(held["canonical_worktree"], worktree):
                raise ControllerError("worktree_verification_in_progress", "$.canonical_worktree",
                                      "no verification reservation on the worktree", worktree,
                                      category="INFRA_WAIT", retryable=True,
                                      required_action="a milestone verification holds this worktree; retry after it ends")
        pending = None if for_verification else self._unfinished_verification(conn, worktree)
        if pending:
            raise ControllerError("worktree_verification_in_progress", "$.canonical_worktree",
                                  "no verifier left running on the worktree", worktree,
                                  category="INFRA_WAIT", retryable=True, required_action=pending)

    def _unfinished_verification(self, conn: sqlite3.Connection, worktree: str) -> str | None:
        """#817: why a verification of ``worktree`` that was never recorded as finished forbids a writer, or None.

        A row goes only with proof that its verifier ended: another boot id, or ``prove_root_ended`` on the
        recorded identity (nothing left under its pid, session or process group).
        """
        for row in conn.execute("SELECT * FROM verification_runs").fetchall():
            if not _worktree_paths_overlap(row["canonical_worktree"], worktree):
                continue
            try:
                meta = json.loads(row["metadata_json"])
                boot, current = meta.get("boot_id"), read_boot_id()
            except (ValueError, AttributeError):
                meta, boot, current = {}, None, None
            if (boot and current and boot != current) or prove_root_ended(meta) is not None:
                conn.execute("DELETE FROM verification_runs WHERE reservation_id = ?", (row["reservation_id"],))
                continue
            who = f"verifier pid {meta['pid']}" if "pid" in meta else "verifier process not recorded"
            return (f"an interrupted or running verification of milestone {row['milestone_id']} of feature "
                    f"{row['feature_id']} was never recorded as finished and its verifier is not proven to have "
                    f"ended ({who}); it ends when that process, its session and its process group end, or at a reboot")
        return None

    def _run_recorded_verifier(self, run: tuple[str, str, str, str], argv: list[str], *,
                               env: dict[str, str]) -> tuple[int, dict[str, Any] | None]:
        """Run the verify command with a durable record around it (#817). ``run`` is the row's key columns.

        The row is written before the process starts and removed only when the run is known to be over: it
        returned, it timed out (both after its processes were killed) or nothing was started. The removal of
        its temp root comes after that and does not decide it. A killed or
        interrupted caller leaves it for ``_unfinished_verification``. Linux only: elsewhere no hold is ever
        released and nothing could prove the row away.
        """
        reservation_id, _feature_id, _milestone_id, worktree = run
        meta: dict[str, Any] = {"boot_id": read_boot_id()}
        if sys.platform.startswith("linux"):
            with self._connect() as conn:
                conn.execute("INSERT INTO verification_runs VALUES (?, ?, ?, ?, ?)", (*run, json.dumps(meta)))
        spawned = over = False
        unrecorded: tuple[Exception, dict[str, int] | None] | None = None  # the identity write failed

        def on_spawn(identity: dict[str, int] | None) -> None:
            nonlocal spawned, unrecorded
            spawned = True
            try:
                with self._connect() as conn:
                    conn.execute("UPDATE verification_runs SET metadata_json = ? WHERE reservation_id = ?",
                                 (json.dumps({**meta, **(identity or {})}), reservation_id))
            except Exception as exc:
                unrecorded = (exc, identity)
                raise

        try:
            isolation = None
            # Without a process supervisor the command inherits the controller's environment, not ``env``.
            with _child_temp_root(env if self.process_supervisor is not None else dict(os.environ),
                                  worktree) as child_env:
                try:
                    if self.process_supervisor is not None:
                        returncode, _output, isolation = self.process_supervisor.run_isolated(
                            argv, cwd=worktree, env=child_env, timeout=self._verification_timeout,
                            on_spawn=on_spawn)
                    else:
                        returncode = _run_group_with_timeout(argv, cwd=worktree, env=child_env,
                                                             timeout=self._verification_timeout, on_spawn=on_spawn)
                except subprocess.TimeoutExpired:
                    over = True
                    raise
                except Exception as exc:
                    # #820: without an identity in the row nothing but a reboot removes it. The write error comes out
                    # only when killing the verifier raised nothing; the recorded identity must also prove it gone.
                    if unrecorded and exc is unrecorded[0] and prove_root_ended(unrecorded[1]) is not None:
                        over = True
                    raise
                over = True  # before the temp root is removed: an interrupt there leaves no row
            return returncode, isolation
        finally:
            if over or not spawned:
                with self._connect() as conn:
                    conn.execute("DELETE FROM verification_runs WHERE reservation_id = ?", (reservation_id,))

    def _reserve_verification(self, feature_id: str, milestone_id: str, worktree: str) -> str:
        """Atomically reserve ``worktree`` for a verification run, or raise a typed refusal.

        One BEGIN IMMEDIATE transaction checks writer leases and other reservations and inserts,
        so of a concurrent claim and verification exactly one succeeds.
        """
        self.expire_leases()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                self._require_no_verification_reservation(conn, worktree, for_verification=True)
                for lease in conn.execute("SELECT canonical_worktree FROM leases WHERE status = 'ACTIVE'"):
                    if _worktree_paths_overlap(lease["canonical_worktree"], worktree):
                        raise ControllerError("verification_writer_active", "$.canonical_worktree",
                                              "no active writer lease on the worktree", worktree,
                                              category="INFRA_WAIT", retryable=True,
                                              required_action="release or expire the worker lease before verifying")
                reservation_id = "vres-" + str(uuid.uuid4())
                now, boot = lease_clock.read()
                lifetime = verification_reservation_ttl(self._verification_timeout)
                conn.execute(
                    "INSERT INTO verification_reservations VALUES (?, ?, ?, ?, ?, ?)",
                    (reservation_id, feature_id, milestone_id, worktree, now, now + lifetime),
                )
                lease_clock.record(conn, reservation_id, boot, lifetime)
                conn.execute("COMMIT")
                return reservation_id
            except BaseException:
                conn.execute("ROLLBACK")
                raise

    def _release_verification(self, reservation_id: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM verification_reservations WHERE reservation_id = ?", (reservation_id,))
            lease_clock.forget(conn, reservation_id)

    def _writers_terminated(self, lease: dict[str, Any] | sqlite3.Row) -> bool:
        return (self.supervisor is not None and lease["status"] != "ACTIVE"
                and self.supervisor.attests_writers_terminated(lease["canonical_worktree"], lease["lease_id"]) is True)

    def _require_verifier_supervision(self, feature_id: str, milestone_id: str) -> None:
        if self.supervisor is not None and self.supervisor.attests_verifier_isolation(feature_id, milestone_id) is True:
            return
        raise ControllerError("verification_supervision_unsupported", "$.command_argv",
                              "trusted isolated verifier with durable worktree reservation", None,
                              category="ACCEPTANCE_GAP", retryable=False,
                              required_action="verification requires a trusted supervisor; do not execute this command")

    def _require_verified_dependencies(self, conn: sqlite3.Connection, feature_id: str, milestone: sqlite3.Row) -> None:
        from . import controller as _hub  # tests patch _milestone_evidence_current on agentic_pipeline.controller
        feature = self._require_feature_row(conn, feature_id)
        for dep in json.loads(milestone["depends_on_json"]):
            if not _hub._milestone_evidence_current(conn, feature, feature["head_sha"], dep):
                raise ControllerError("milestone_dependency_unsatisfied", "$.depends_on",
                                      f"dependency {dep} verified on current head and contract", dep)

    def _owned_receipt_paths(self, conn: sqlite3.Connection, feature: sqlite3.Row) -> set[str]:
        entries = conn.execute(
            "SELECT j.milestone_id AS milestone_id, j.details_json AS details_json, e.artifacts_json AS artifacts_json "
            "FROM journal_events j LEFT JOIN evidence_records e ON e.feature_id = j.feature_id "
            "AND e.milestone_id = j.milestone_id AND e.evidence_id = "
            "CASE WHEN json_valid(j.details_json) THEN json_extract(j.details_json, '$.evidence_id') END "
            "WHERE j.feature_id = ? AND j.event_type = 'MILESTONE_VERIFIED' ORDER BY j.seq",
            (feature["feature_id"],),
        ).fetchall()
        paths: set[str] = set()
        for entry in entries:
            try:
                details = json.loads(entry["details_json"])
                marker = details.get("controller_generated_artifacts")
                if entry["artifacts_json"] is None or not isinstance(marker, list) or marker != json.loads(entry["artifacts_json"]):
                    continue
                generated = _generated_receipt_paths(entry["milestone_id"], marker, None)
                if generated:
                    verify_artifacts(Path(feature["canonical_worktree"]), marker)
                    paths.update(generated)
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue
        return paths

    def verification_leftovers(self, feature_id: str) -> dict[str, Any]:
        """What in the worktree can make a verification refuse before its command starts. Read only: nothing is
        removed; what git or the file system cannot answer is left out.

        ``head``: git HEAD, "" when unknown. ``files``: the dirty paths and the paths that differ from the frozen
        harness, sorted, also git-ignored ones; a name that is not UTF-8 keeps its bytes as surrogates. Of those,
        ``ignored`` are new git-ignored files and ``lost`` were in the approved harness without git tracking them.
        ``receipts``: verification receipts of VERIFIED milestones that are missing or changed, with the content
        each had (None when it cannot be told)."""
        from . import controller as _hub  # tests patch freeze on agentic_pipeline.controller
        with self._connect() as conn:
            feature = self._require_feature_row(conn, feature_id)
            owned = self._owned_receipt_paths(conn, feature)
            verified = conn.execute(
                "SELECT m.milestone_id, e.head_sha, e.artifacts_json FROM milestones m JOIN evidence_records e "
                "ON e.evidence_id = m.verified_evidence_id AND e.feature_id = m.feature_id "
                "AND e.milestone_id = m.milestone_id WHERE m.feature_id = ? AND m.state = 'VERIFIED'",
                (feature_id,)).fetchall()
        worktree = Path(feature["canonical_worktree"])

        def listed(*args: str, paths: set[str] | None = None) -> set[str]:
            named = sorted(paths or ())  # in parts: a command can leave more names than one argument list holds
            parts = [[]] if paths is None else [["--", *named[i:i + 500]] for i in range(0, len(named), 500)]
            try:
                out = b"".join(run_git(worktree, [*args, "-z", *part], config=("--literal-pathspecs",), check=True).stdout
                               for part in parts)
            except (OSError, ValueError, subprocess.SubprocessError):
                return set()
            return {os.fsdecode(item) for item in out.split(b"\0") if item}

        try:
            head = run_git(worktree, ["rev-parse", "HEAD"], check=True).stdout.decode("ascii").strip()
        except (OSError, ValueError, subprocess.SubprocessError):
            head = ""
        dirty = (listed("diff", "--name-only") | listed("diff", "--cached", "--name-only")
                 | listed("ls-files", "--others", "--exclude-standard")) - owned
        frozen: set[str] = set()
        baseline: dict[str, Any] = {}
        try:
            baseline = json.loads(feature["harness_baseline_json"] or "{}")
            if baseline and feature["harness_sha256"]:
                current = _hub.freeze(worktree)
                frozen = {key.removesuffix("#line") for key in set(baseline) | set(current)
                          if baseline.get(key) != current.get(key)}
        except (OSError, ValueError, RuntimeError):
            pass
        ignored, lost = set(), set()
        if frozen:
            ignored = listed("ls-files", "--others", "--ignored", "--exclude-standard", paths=frozen) - set(baseline)
            lost = (frozen & set(baseline)) - listed("ls-files", paths=frozen)
        receipts: dict[str, str | None] = {}
        for row in verified:
            try:
                artifacts = json.loads(row["artifacts_json"])
                for artifact in artifacts:
                    try:
                        verify_artifacts(worktree, [artifact])
                    except (OSError, ValueError, KeyError, TypeError):
                        content = json.dumps({"milestone_id": row["milestone_id"], "head_sha": row["head_sha"]},
                                             sort_keys=True)
                        receipts[str(artifact["path"])] = (
                            content if digest(content.encode()) == artifact["sha256"] else None)
            except (ValueError, KeyError, TypeError):
                continue
        return {"head": head, "files": sorted((dirty | frozen) - set(receipts)), "ignored": sorted(ignored),
                "lost": sorted(lost), "receipts": receipts}

    def request_milestone_verification(
        self,
        feature_id: str,
        milestone_id: str,
        *,
        lease_id: str,
        head_sha: str,
        summary: str,
        worker_claim: dict[str, Any] | None = None,
        expected_revision: int,
        idempotency_key: str,
        actor_role: str = "worker",
    ) -> dict[str, Any]:
        """Translate worker completion (e.g. kanban_complete) to REQUEST_MILESTONE_VERIFICATION."""
        _require_request_actor(actor_role)
        if not isinstance(head_sha, str) or not re.fullmatch(SHA, head_sha):
            raise ControllerError("invalid_head_sha", "$.head_sha", SHA, head_sha)
        if not isinstance(summary, str) or not summary.strip():
            raise ControllerError("empty_completion_summary", "$.summary", "nonblank summary", summary)
        idem_payload = {
            "op": "request_milestone_verification",
            "feature_id": feature_id,
            "milestone_id": milestone_id,
            "lease_id": lease_id,
            "head_sha": head_sha,
            "summary": summary.strip(),
        }
        if actor_role != "worker":
            idem_payload["actor_role"] = actor_role
        self._terminate_supervised_before_txn(feature_id, milestone_id, lease_id, idempotency_key=idempotency_key,
                                              expected_revision=expected_revision)
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                cached = self._check_idempotency(conn, idempotency_key, idem_payload)
                if cached is not None:
                    cached = self._historical_worker_receipt(conn, feature_id, milestone_id, lease_id, cached, "verification_requested")
                    conn.execute("COMMIT")
                    return cached
                f_row = self._require_feature_row(conn, feature_id)
                self._require_revision(f_row, expected_revision)
                l_row = self._require_active_lease(conn, feature_id, milestone_id, lease_id)
                self._refuse_weakened_protected_set(conn, f_row, defer_if_uncomputable=True)
                self._stop_supervised_writers_for_release(conn, lease_id)
                conn.execute(
                    "UPDATE leases SET status = 'RELEASED', fenced_reason = 'verification_requested' WHERE lease_id = ?",
                    (lease_id,),
                )
                conn.execute(
                    "UPDATE milestones SET state = 'VERIFYING', active_lease_id = NULL WHERE feature_id = ? AND milestone_id = ?",
                    (feature_id, milestone_id),
                )
                new_rev = int(f_row["revision"]) + 1
                conn.execute(
                    "UPDATE features SET head_sha = ?, revision = ?, updated_at = ? WHERE feature_id = ?",
                    (head_sha, new_rev, _now_iso(), feature_id),
                )
                invalidated = _invalidate_stale_milestones(conn, feature_id, head_sha, f_row["contract_sha256"])
                state = self._serialize_feature(conn, feature_id)
                self._append_journal(
                    conn,
                    feature_id=feature_id,
                    milestone_id=milestone_id,
                    event_type="REQUEST_MILESTONE_VERIFICATION",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
                    actor_role=actor_role,
                    run_id=l_row["run_id"],
                    lease_id=lease_id,
                    expected_revision=expected_revision,
                    new_revision=new_rev,
                    source_head_sha=head_sha,
                    contract_hash=f_row["contract_sha256"],
                    evidence_ids=[],
                    idempotency_key=idempotency_key,
                    payload_for_idempotency=idem_payload,
                    details={
                        "summary": summary.strip(),
                        "worker_claim_trusted": False,
                        "worker_claim_ignored": bool(worker_claim),
                        **({"invalidated_milestones": invalidated} if invalidated else {}),  # #669
                    },
                    result_snapshot=state,
                )
                conn.execute("COMMIT")
                return state
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def _refuse_weakened_protected_set(
        self, conn: Any, f_row: Any, baseline: dict[str, Any] | None = None, *, defer_if_uncomputable: bool = False,
    ) -> None:
        """Raise protected_set_weakened when the worktree weakens the protected set without an approved correction.

        ``defer_if_uncomputable`` (request time only): when git cannot produce the diff (placeholder base sha, not a
        repository, git missing) the check is skipped and left to independent verification, which runs it again and
        does not defer. The verification path keeps its previous behaviour and lets such an error propagate.
        """
        if baseline is None:
            baseline = json.loads(f_row["harness_baseline_json"]) if f_row["harness_baseline_json"] else {}
        worktree = Path(f_row["canonical_worktree"])
        try:
            findings = diff_findings(worktree, f_row["base_sha"], baseline)
        except (subprocess.CalledProcessError, OSError, ValueError):
            if not defer_if_uncomputable:
                raise
            return
        weakened = test_correction.uncovered(findings, self._valid_corrections(conn, f_row, worktree))
        if weakened:
            raise ControllerError(
                "protected_set_weakened",
                "$.protected_set",
                "no skipped, deleted or loosened protected checks",
                [f"{w.mode}:{w.path}:{w.detail}" for w in weakened[:20]],
                category="SECURITY_INCIDENT",
                retryable=False,
                required_action="restore the weakened tests; a test correction needs independent approval",
            )

    def verify_milestone_from_worker_claim(
        self, feature_id: str, milestone_id: str, *, worker_evidence: dict[str, Any]
    ) -> None:
        """Hard guard: worker-supplied verified flags or evidence payloads never certify a milestone."""
        raise ControllerError(
            "untrusted_worker_evidence",
            "$.worker_evidence",
            "independently reproduced executor receipt",
            worker_evidence,
            category="SECURITY_INCIDENT",
            retryable=False,
            required_action="run run_independent_milestone_verification via the deterministic executor",
        )

    def run_independent_milestone_verification(
        self,
        feature_id: str,
        milestone_id: str,
        *,
        command_argv: list[str],
        case_ids: list[str],
        layer: str,
        environment: str,
        artifacts: list[dict[str, str]] | None = None,
        expected_revision: int,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Execute verification only after trusted supervision and worktree reservation are available.

        The worktree is reserved (#168) from the checks to the evidence commit and released on
        success, failure or exception; a crash leaves it to expire after VERIFICATION_RESERVATION_TTL.
        """
        held: list[str] = []
        try:
            return self._run_reserved_verification(
                feature_id, milestone_id, held, command_argv=command_argv, case_ids=case_ids, layer=layer,
                environment=environment, artifacts=artifacts, expected_revision=expected_revision,
                idempotency_key=idempotency_key)
        finally:
            for reservation_id in held:
                self._release_verification(reservation_id)

    def _run_reserved_verification(
        self,
        feature_id: str,
        milestone_id: str,
        held: list[str],
        *,
        command_argv: list[str],
        case_ids: list[str],
        layer: str,
        environment: str,
        artifacts: list[dict[str, str]] | None,
        expected_revision: int,
        idempotency_key: str,
    ) -> dict[str, Any]:
        from . import controller as _hub  # tests patch _git_source_is_current, _milestone_evidence_current on agentic_pipeline.controller
        if layer not in LAYERS:
            raise ControllerError("invalid_layer", "$.layer", repr(LAYERS), layer)
        if environment in {"frontend-preview", "frontend preview", "mock-db", "mocked database"}:
            raise ControllerError(
                "environment_mismatch",
                "$.environment",
                "real-served-browser or isolated database environment",
                environment,
                category="ACCEPTANCE_GAP",
                retryable=False,
                required_action="supply evidence from the required real served or database testing boundary",
            )
        if not isinstance(command_argv, list) or not command_argv or any(type(x) is not str or not x for x in command_argv):
            raise ControllerError("invalid_command_argv", "$.command_argv", "nonempty argv list", command_argv)
        idem_payload = {
            "op": "run_independent_milestone_verification",
            "feature_id": feature_id,
            "milestone_id": milestone_id,
            "command_argv": command_argv,
            "case_ids": case_ids,
            "layer": layer,
            "environment": environment,
            "artifacts": artifacts,
        }
        with self._connect() as conn:
            self._require_feature_dependencies(conn, feature_id)
            self._require_verifier_supervision(feature_id, milestone_id)
            cached = self._check_idempotency(conn, idempotency_key, idem_payload)
            if cached is not None:
                current = self._require_feature_row(conn, feature_id)
                worktree = Path(current["canonical_worktree"])
                if (current["revision"] != cached.get("revision")
                        or not _hub._milestone_evidence_current(conn, current, current["head_sha"], milestone_id)):
                    raise ControllerError("stale_verification_receipt", "$.idempotency_key", "current verification receipt",
                                          idempotency_key, category="ACCEPTANCE_GAP", retryable=False)
                evidence = conn.execute(
                    "SELECT e.artifacts_json FROM milestones m JOIN evidence_records e "
                    "ON e.evidence_id = m.verified_evidence_id AND e.feature_id = m.feature_id "
                    "AND e.milestone_id = m.milestone_id WHERE m.feature_id = ? AND m.milestone_id = ?",
                    (feature_id, milestone_id),
                ).fetchone()
                try:
                    artifact_rows = json.loads(evidence["artifacts_json"]) if evidence is not None else None
                    if not isinstance(artifact_rows, list) or not artifact_rows:
                        raise ValueError("missing verification artifacts")
                    verify_artifacts(worktree, artifact_rows)
                    allowed_untracked = (_generated_receipt_paths(milestone_id, artifact_rows, artifacts)
                                         | self._owned_receipt_paths(conn, current))
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    raise ControllerError("stale_verification_receipt", "$.artifacts", "current verification artifacts",
                                          None, category="ACCEPTANCE_GAP", retryable=False) from exc
                if not _hub._git_source_is_current(worktree, current["head_sha"], allowed_untracked):
                    raise ControllerError("stale_verification_receipt", "$.idempotency_key", "current verification source",
                                          idempotency_key, category="ACCEPTANCE_GAP", retryable=False)
                return cached
            f_row = self._require_feature_row(conn, feature_id)
            self._require_revision(f_row, expected_revision)
            m_row = conn.execute(
                "SELECT * FROM milestones WHERE feature_id = ? AND milestone_id = ?",
                (feature_id, milestone_id),
            ).fetchone()
            if m_row is None:
                raise ControllerError("milestone_not_found", "$.milestone_id", "existing milestone", milestone_id)
            if m_row["state"] not in {"VERIFYING", "RUNNING", "QUEUED"}:
                raise ControllerError(
                    "illegal_milestone_transition",
                    "$.milestone.state",
                    "VERIFYING",
                    m_row["state"],
                )
            if m_row["active_lease_id"] is not None:
                raise ControllerError("verification_lease_active", "$.milestone.active_lease_id", "released worker lease",
                                      m_row["active_lease_id"], category="ACCEPTANCE_GAP", retryable=True)
            self._require_verified_dependencies(conn, feature_id, m_row)

            worktree = Path(f_row["canonical_worktree"])
            held.append(self._reserve_verification(feature_id, milestone_id, str(worktree)))
            baseline =json.loads(f_row["harness_baseline_json"]) if f_row["harness_baseline_json"] else {}
            if baseline and f_row["harness_sha256"]:
                try:
                    verify_frozen(worktree, baseline, f_row["harness_sha256"])
                except ValueError as exc:
                    raise ControllerError(
                        "frozen_oracle_modified",
                        "$.harness",
                        f"unchanged frozen harness {f_row['harness_sha256']}",
                        str(exc),
                        category="SECURITY_INCIDENT",
                        retryable=False,
                        required_action="revert unauthorized test/contract changes or record an approved contract change",
                    ) from exc

            signers_rel = signers_path_for_freeze(self.root)  # trusted root manifest, not the candidate's
            if signers_rel and touched_paths(worktree, f_row["base_sha"], signers_rel):
                raise ControllerError(
                    "approval_signers_modified", "$.approvals.allowed_signers", "allowed_signers unchanged by the candidate",
                    signers_rel, category="SECURITY_INCIDENT", retryable=False,
                    required_action="revert the change; only the owner changes who may sign approvals")
            head_sha = git_text(worktree, ["rev-parse", "HEAD"]).strip()
            if head_sha != f_row["head_sha"]:
                raise ControllerError("stale_verification_head", "$.head_sha", "current recorded head", head_sha,
                                      category="ACCEPTANCE_GAP", retryable=False)
            self._refuse_weakened_protected_set(conn, f_row, baseline)

            prior_receipts = self._owned_receipt_paths(conn, f_row)
            if not _hub._git_source_is_current(worktree, head_sha, prior_receipts):
                raise ControllerError(
                    "dirty_worktree_cannot_verify",
                    "$.dirty",
                    "clean git worktree (dirty=False)",
                    True,
                    category="ACCEPTANCE_GAP",
                    retryable=True,
                    required_action="commit or clean untracked/modified files before independent verification",
                )

            required_cases = set(json.loads(m_row["case_ids_json"]))
            if not required_cases.issubset(set(case_ids)):
                raise ControllerError(
                    "missing_required_cases",
                    "$.case_ids",
                    repr(sorted(required_cases)),
                    case_ids,
                    category="ACCEPTANCE_GAP",
                )

            # Verify artifacts if provided
            artifact_rows = list(artifacts or [])
            if artifact_rows:
                try:
                    verify_artifacts(worktree, artifact_rows)
                except ValueError as exc:
                    raise ControllerError(
                        "artifact_verification_failed",
                        "$.artifacts",
                        "valid content-addressed artifacts inside worktree",
                        str(exc),
                        category="ACCEPTANCE_GAP",
                    ) from exc

            # Execute actual verification command in worktree
            # TimeoutExpired propagates exactly as it does from subprocess.run.
            returncode, isolation = self._run_recorded_verifier(
                (held[0], feature_id, milestone_id, str(worktree)), command_argv,
                env=scrub_verifier_env(dict(os.environ)))
            if returncode != 0:
                failed = ControllerError(
                    "verification_command_failed",
                    "$.exit_code",
                    "exit_code == 0",
                    returncode,
                    category="ACCEPTANCE_GAP",
                )
                failed.exit_code = returncode  # lets the caller name the failing check of a sequence (#646)
                raise failed

            if not _hub._git_source_is_current(worktree, head_sha, prior_receipts):
                raise ControllerError("verification_source_changed", "$.head_sha", "unchanged verified source",
                                      None, category="ACCEPTANCE_GAP", retryable=False)
            if not artifact_rows:
                art_dir = worktree / ".apipe" / "artifacts" / "controller"
                rec_path = art_dir / f"{milestone_id}-{uuid.uuid4()}.json"
                _require_safe_receipt_path(worktree, rec_path)
                art_dir.mkdir(parents=True, exist_ok=True)
                _require_safe_receipt_path(worktree, rec_path)
                rec_bytes = json.dumps({"milestone_id": milestone_id, "head_sha": head_sha}, sort_keys=True).encode()
                with rec_path.open("xb") as receipt:
                    receipt.write(rec_bytes)
                artifact_rows = [{"path": str(rec_path.relative_to(worktree)), "sha256": digest(rec_bytes)}]
            allowed_untracked = prior_receipts | _generated_receipt_paths(milestone_id, artifact_rows, artifacts)
            if not _hub._git_source_is_current(worktree, head_sha, allowed_untracked):
                raise ControllerError("verification_source_changed", "$.head_sha", "unchanged verified source",
                                      None, category="ACCEPTANCE_GAP", retryable=False)
            try:
                verify_artifacts(worktree, artifact_rows)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise ControllerError("artifact_verification_failed", "$.artifacts", "unchanged verification artifacts",
                                      None, category="ACCEPTANCE_GAP", retryable=False) from exc

            skill_sha = digest(skill_file(self.root, layer).read_bytes())
            fixture_path = self.root / "features" / "support" / "fixture.ts"
            fixture_sha = digest(fixture_path.read_bytes()) if fixture_path.is_file() else ("0" * 64)
            runner_sha = digest(
                {p: digest((self.root / p).read_bytes()) for p in ("cucumber.mjs", "pnpm-lock.yaml") if (self.root / p).is_file()}
            )
            run_id = "exec-" + str(uuid.uuid4())
            evidence_doc = validate_contract(
                "evidence",
                {
                    "feature_id": feature_id,
                    "milestone_id": milestone_id,
                    "repository": f_row["repository"],
                    "head_sha": head_sha,
                    "dirty": False,
                    "contract_sha256": f_row["contract_sha256"],
                    "harness_sha256": f_row["harness_sha256"] or ("0" * 64),
                    "fixture_sha256": fixture_sha,
                    "runner_sha256": runner_sha,
                    "run_id": run_id,
                    "layer": layer,
                    "environment": environment,
                    "command_argv": command_argv,
                    "case_ids": list(case_ids),
                    "exit_code": 0,
                    "artifacts": artifact_rows,
                    "skill_sha256": skill_sha,
                },
            )

        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                f_row = self._require_feature_row(conn, feature_id)
                self._require_revision(f_row, expected_revision)
                current_milestone = conn.execute(
                    "SELECT * FROM milestones WHERE feature_id = ? AND milestone_id = ?", (feature_id, milestone_id)
                ).fetchone()
                if current_milestone is None or current_milestone["state"] not in {"VERIFYING", "RUNNING", "QUEUED"}:
                    raise ControllerError("illegal_milestone_transition", "$.milestone.state", "verifiable milestone",
                                          current_milestone["state"] if current_milestone else None)
                if current_milestone["active_lease_id"] is not None:
                    raise ControllerError("verification_lease_active", "$.milestone.active_lease_id", "released worker lease",
                                          current_milestone["active_lease_id"], category="ACCEPTANCE_GAP", retryable=True)
                self._require_verified_dependencies(conn, feature_id, current_milestone)
                try:
                    verify_artifacts(worktree, artifact_rows)
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    raise ControllerError("artifact_verification_failed", "$.artifacts", "unchanged verification artifacts",
                                          None, category="ACCEPTANCE_GAP", retryable=False) from exc
                if not _hub._git_source_is_current(worktree, head_sha, allowed_untracked):
                    raise ControllerError("verification_source_changed", "$.head_sha", "unchanged verified source",
                                          None, category="ACCEPTANCE_GAP", retryable=False)
                evidence_id = "ev-" + str(uuid.uuid4())
                conn.execute(
                    """
                    INSERT INTO evidence_records (
                        evidence_id, feature_id, milestone_id, repository, head_sha,
                        dirty, contract_sha256, harness_sha256, fixture_sha256,
                        runner_sha256, skill_sha256, run_id, layer, environment,
                        command_argv_json, case_ids_json, exit_code, artifacts_json,
                        valid, created_at
                    ) VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, 1, ?)
                    """,
                    (
                        evidence_id,
                        feature_id,
                        milestone_id,
                        f_row["repository"],
                        head_sha,
                        f_row["contract_sha256"],
                        evidence_doc["harness_sha256"],
                        fixture_sha,
                        runner_sha,
                        skill_sha,
                        run_id,
                        layer,
                        environment,
                        json.dumps(command_argv),
                        json.dumps(list(case_ids)),
                        json.dumps(artifact_rows),
                        _now_iso(),
                    ),
                )
                conn.execute(
                    """
                    UPDATE milestones
                       SET state = 'VERIFIED',
                           active_lease_id = NULL,
                           verified_head_sha = ?,
                           verified_contract_sha256 = ?,
                           verified_evidence_id = ?
                     WHERE feature_id = ? AND milestone_id = ?
                    """,
                    (head_sha, f_row["contract_sha256"], evidence_id, feature_id, milestone_id),
                )
                all_verified = _hub._milestone_evidence_current(conn, f_row, head_sha)
                new_f_state = "INTEGRATION_READY" if all_verified else "ACTIVE"
                new_rev = int(f_row["revision"]) + 1
                conn.execute(
                    "UPDATE features SET feature_state = ?, head_sha = ?, revision = ?, updated_at = ? WHERE feature_id = ?",
                    (new_f_state, head_sha, new_rev, _now_iso(), feature_id),
                )
                state = self._serialize_feature(conn, feature_id)
                self._append_journal(
                    conn,
                    feature_id=feature_id,
                    milestone_id=milestone_id,
                    event_type="MILESTONE_VERIFIED",
                    actor_role="deterministic-executor",
                    run_id=run_id,
                    lease_id=None,
                    expected_revision=expected_revision,
                    new_revision=new_rev,
                    source_head_sha=head_sha,
                    contract_hash=f_row["contract_sha256"],
                    evidence_ids=[evidence_id],
                    idempotency_key=idempotency_key,
                    payload_for_idempotency=idem_payload,
                    details={"evidence_id": evidence_id, "evidence": evidence_doc,
                             "controller_generated_artifacts": artifact_rows if not artifacts else [],
                             **({"verifier_isolation": isolation} if isolation is not None else {})},
                    result_snapshot=state,
                )
                conn.execute("COMMIT")
                return state
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def detect_source_or_contract_mutation(
        self,
        feature_id: str,
        *,
        current_head_sha: str,
        current_contract_sha256: str | None = None,
        expected_revision: int,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Invalidate verified milestones/QA when source HEAD or contract hash mutates."""
        if not isinstance(current_head_sha, str) or not re.fullmatch(SHA, current_head_sha):
            raise ControllerError("invalid_head_sha", "$.current_head_sha", SHA, current_head_sha)
        idem_payload = {
            "op": "detect_source_or_contract_mutation",
            "feature_id": feature_id,
            "current_head_sha": current_head_sha,
            "current_contract_sha256": current_contract_sha256,
        }
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                cached = self._check_idempotency(conn, idempotency_key, idem_payload)
                if cached is not None:
                    conn.execute("COMMIT")
                    return cached
                f_row = self._require_feature_row(conn, feature_id)
                self._require_revision(f_row, expected_revision)
                target_contract = current_contract_sha256 or f_row["contract_sha256"]
                _invalidate_stale_milestones(conn, feature_id, current_head_sha, target_contract)
                new_rev = int(f_row["revision"]) + 1
                conn.execute(
                    """
                    UPDATE features
                       SET head_sha = ?,
                           contract_sha256 = ?,
                           feature_state = CASE WHEN feature_state = 'DRAFT' THEN 'DRAFT' ELSE 'ACTIVE' END,
                           qa_state = 'NOT_REQUESTED',
                           ci_state = CASE WHEN ci_state = 'SUCCESS' THEN 'STALE' ELSE ci_state END,
                           revision = ?,
                           updated_at = ?
                     WHERE feature_id = ?
                    """,
                    (current_head_sha, target_contract, new_rev, _now_iso(), feature_id),
                )
                state = self._serialize_feature(conn, feature_id)
                state["evidence_invalidated"] = True
                self._append_journal(
                    conn,
                    feature_id=feature_id,
                    milestone_id=None,
                    event_type="EVIDENCE_INVALIDATED_BY_MUTATION",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
                    actor_role="controller",
                    run_id=None,
                    lease_id=None,
                    expected_revision=expected_revision,
                    new_revision=new_rev,
                    source_head_sha=current_head_sha,
                    contract_hash=target_contract,
                    evidence_ids=[],
                    idempotency_key=idempotency_key,
                    payload_for_idempotency=idem_payload,
                    details={"current_head_sha": current_head_sha, "contract_sha256": target_contract},
                    result_snapshot=state,
                )
                conn.execute("COMMIT")
                return state
            except Exception:
                conn.execute("ROLLBACK")
                raise
