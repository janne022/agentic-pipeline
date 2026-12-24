"""Per-run CI admission credential issued by the launcher (Linux only).

Threat model: a worker or other caller of the controller can pass any ``ci_state``
string. Admission therefore needs a ``ci_verdict`` receipt for the exact head plus a
credential only the launcher can mint: ``HMAC-SHA256(secret, run_id|head|expiry)``.
The secret lives in the launcher/controller process memory; it is never written into
worktrees, the database or worker environments. Only the credential for one run and
head, with an expiry, is handed to the observer.

The expiry is a reading of ``CLOCK_BOOTTIME`` (as in ``lease_clock``), not a date: no wall-clock change
moves that clock, and it keeps counting while the machine is suspended (#854). Where it is missing,
``time.monotonic`` is used; admission is refused on those platforms anyway. Such a reading means nothing
after a reboot, but the secret does not survive the process, so no credential does either.

Accepted gaps: the credential is a bearer token for (run, head, expiry), so whoever
holds it can present any receipt for that head; the receipt body itself is not
signed. A process that can read the launcher's memory defeats this. On non-Linux
platforms there is no such boundary, so admission is refused as
``ci_admission_unsupported_platform`` rather than trusting callers.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import sys
import time
from typing import Any, Callable

UNSUPPORTED_CODE = "ci_admission_unsupported_platform"
DEFAULT_TTL_SECONDS = 900
_HEAD = re.compile(r"[0-9a-f]{40}")


def platform_supported() -> bool:
    return sys.platform.startswith("linux")


def _lifetime_now() -> float:
    """Seconds on the clock that measures credential lifetimes; see the module text."""
    boottime = getattr(time, "CLOCK_BOOTTIME", None)
    return time.monotonic() if boottime is None else time.clock_gettime(boottime)


class CIAdmissionAuthority:
    """Held by the launcher/controller process; mints and verifies run credentials."""

    def __init__(self, secret: bytes | None = None, *, clock: Callable[[], float] = _lifetime_now):
        self._secret = secret if secret is not None else secrets.token_bytes(32)
        if len(self._secret) < 16:
            raise ValueError("admission secret too short")
        self._clock = clock

    def _mac(self, run_id: str, head: str, expiry: int) -> str:
        # JSON encoding is injective, so a separator inside run_id cannot alias another tuple.
        message = json.dumps([run_id, head, expiry], separators=(",", ":")).encode()
        return hmac.new(self._secret, message, hashlib.sha256).hexdigest()

    def issue(self, run_id: str, head: str, *, ttl: int = DEFAULT_TTL_SECONDS) -> str:
        if not _HEAD.fullmatch(head):
            raise ValueError("head must be a 40-hex SHA")
        expiry = int(self._clock()) + int(ttl)
        return f"{expiry}.{self._mac(run_id, head, expiry)}"

    def verify(self, run_id: str, head: str, credential: object) -> bool:
        if not isinstance(credential, str) or not isinstance(run_id, str) or not run_id:
            return False
        if not isinstance(head, str) or not _HEAD.fullmatch(head):
            return False
        expiry_text, _, mac = credential.partition(".")
        if not (expiry_text.isascii() and expiry_text.isdigit()) or not mac or not mac.isascii():
            return False
        expiry = int(expiry_text)
        if not hmac.compare_digest(mac, self._mac(run_id, head, expiry)):
            return False
        return self._clock() <= expiry

    def simulated_admission(self, head: str, run_id: str = "sim-run") -> dict[str, Any]:
        """Keyword arguments for an in-process simulation or test; not a real observation."""
        return {
            "ci_receipt": {"state": "passed", "head": head, "base": "main", "simulated": True},
            "ci_run_id": run_id,
            "ci_credential": self.issue(run_id, head),
        }
