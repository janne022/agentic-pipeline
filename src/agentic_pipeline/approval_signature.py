"""SSH-signed approvals (#279): an approval is a signature an agent cannot forge, not a name string.

An approver or reviewer name is a free string. When ``approvals.require_signature`` in
``.apipe/pipeline.yaml`` lists a kind, the controller instead demands an ``ssh-keygen -Y sign``
signature over a canonical payload that names exactly what is approved (the diff and contract
hashes of a test correction; the head, verdict and findings of a review; the head, contract, verdict and any
findings of a targeted verification, which ``review_verdict`` covers too, #794). The verifier checks it
against ``approvals.allowed_signers`` (an OpenSSH allowed_signers file the owner controls), so the
authority is possession of a private key that never enters the agent's environment. A GitHub token
is not a credential here: agents run with the owner's token.

The payload has no nonce or timestamp. The controller rebuilds it from its own state to verify, so
every field must be derivable there. A stored signature therefore verifies again whenever the same
statement is made, and the controller must refuse the second use itself: a test correction leaves
REQUESTED; a further review (#763) is refused for a head that already has a verdict of the feature, also
when the head moved back to it; a targeted verification is refused for such a head too, since with two repairs
(#823) a later one can end on it, and ``record_repair`` refuses that head first. A ``review_verdict`` payload does
not name the contract.

Signing (owner, outside the agent's reach)::

    apipe controller record-review ... --print-payload > payload.json
    ssh-keygen -Y sign -f ~/.ssh/apipe_approver -n apipe-approval payload.json   # writes payload.json.sig
    apipe controller record-review ... --signature-file payload.json.sig

A test correction is signed the same way; ``--print-payload`` is read only and refuses (typed error on
stderr, exit 1) when the request is unknown, already decided or stale, so it never yields a payload for a
request that could not be approved::

    apipe controller approve-test-correction --feature F --correction-id N --approver owner \\
        --diff-hash H --contract-hash C --print-payload > payload.json
    ssh-keygen -Y sign -f ~/.ssh/apipe_approver -n apipe-approval payload.json
    apipe controller approve-test-correction ... --signature-file payload.json.sig

stdout carries the exact payload bytes, with no trailing newline.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Any, Callable, Mapping

NAMESPACE = "apipe-approval"
KINDS = ("test_correction", "review_verdict")
PAYLOAD_VERSION = 1
_FINGERPRINT = re.compile(r"\bkey (SHA256:[A-Za-z0-9+/=]+)")

# runner(argv, stdin_bytes) -> CompletedProcess; injectable so tests can avoid a real ssh-keygen.
Runner = Callable[[list[str], bytes], "subprocess.CompletedProcess[bytes]"]


class ApprovalSignatureError(Exception):
    """A signature could not be verified. ``code`` is machine-readable; the message is for people."""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code


@dataclass(frozen=True)
class Verified:
    principal: str
    fingerprint: str


@dataclass(frozen=True)
class ApprovalConfig:
    required: frozenset[str]
    allowed_signers: Path | None  # absolute, inside the controller root; None when nothing is required


def _run(argv: list[str], stdin: bytes) -> "subprocess.CompletedProcess[bytes]":
    try:
        return subprocess.run(argv, input=stdin, capture_output=True, timeout=30, check=False)
    except FileNotFoundError as exc:
        raise ApprovalSignatureError("ssh_keygen_missing", "ssh-keygen is not installed") from exc
    except subprocess.TimeoutExpired as exc:
        raise ApprovalSignatureError("ssh_keygen_timeout", "ssh-keygen did not finish") from exc


def canonical_payload(fields: Mapping[str, Any]) -> bytes:
    """JSON with sorted keys and compact separators: the exact bytes that are signed and verified."""
    return json.dumps(dict(fields), sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def findings_digest(findings: Any) -> str:
    return hashlib.sha256(canonical_payload({"findings": findings or []})).hexdigest()


def signature_digest(signature: str) -> str:
    return hashlib.sha256(signature.encode("utf-8")).hexdigest()


def test_correction_fields(*, repository: str, feature_id: str, correction_id: int, diff_hash: str,
                           contract_hash: str, signer: str) -> dict[str, Any]:
    return {"version": PAYLOAD_VERSION, "kind": "test_correction", "repository": repository, "feature_id": feature_id,
            "correction_id": correction_id, "diff_hash": diff_hash, "contract_hash": contract_hash, "signer": signer}


def review_verdict_fields(*, repository: str, feature_id: str, head_sha: str, verdict: str, findings: Any,
                          signer: str) -> dict[str, Any]:
    return {"version": PAYLOAD_VERSION, "kind": "review_verdict", "repository": repository, "feature_id": feature_id,
            "head_sha": head_sha, "verdict": verdict, "findings_digest": findings_digest(findings), "signer": signer}


def targeted_verification_fields(*, repository: str, feature_id: str, head_sha: str, contract_sha256: str,
                                 verdict: str, signer: str, findings: Any = None) -> dict[str, Any]:
    """The targeted review after a repair (#794). Its ``kind`` keeps it apart from a ``review_verdict`` signature."""
    return {"version": PAYLOAD_VERSION, "kind": "targeted_verification", "repository": repository,
            "feature_id": feature_id, "head_sha": head_sha, "contract_sha256": contract_sha256, "verdict": verdict,
            "signer": signer, **({"findings_digest": findings_digest(findings)} if findings else {})}


test_correction_fields.__test__ = False  # not a pytest test despite the name


def _signature_file(directory: str, signature: str) -> str:
    path = Path(directory) / "approval.sig"
    path.write_text(signature if signature.endswith("\n") else signature + "\n", encoding="utf-8")
    return str(path)


def find_principals(signature_armored: str, *, allowed_signers_path: Path, runner: Runner | None = None) -> list[str]:
    """Principals in ``allowed_signers`` whose key made ``signature_armored`` (empty when none)."""
    with tempfile.TemporaryDirectory() as tmp:
        proc = (runner or _run)(["ssh-keygen", "-Y", "find-principals", "-f", str(allowed_signers_path),
                                 "-s", _signature_file(tmp, signature_armored)], b"")
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.decode("utf-8", "replace").splitlines() if line.strip()]


def verify(payload_bytes: bytes, signature_armored: str, *, allowed_signers_path: Path, principal: str,
           namespace: str = NAMESPACE, runner: Runner | None = None) -> Verified:
    """Verify ``signature_armored`` over ``payload_bytes`` for ``principal``; raise ApprovalSignatureError otherwise."""
    if not isinstance(signature_armored, str) or not signature_armored.strip():
        raise ApprovalSignatureError("signature_empty", "no signature given")
    if not isinstance(principal, str) or not principal.strip() or principal.startswith("-"):
        raise ApprovalSignatureError("principal_invalid", "principal must be a non-empty name")
    if not Path(allowed_signers_path).is_file():
        raise ApprovalSignatureError("allowed_signers_missing", f"{allowed_signers_path} is not a file")
    with tempfile.TemporaryDirectory() as tmp:
        argv = ["ssh-keygen", "-Y", "verify", "-f", str(allowed_signers_path), "-I", principal, "-n", namespace,
                "-s", _signature_file(tmp, signature_armored)]
        proc = (runner or _run)(argv, payload_bytes)
    if proc.returncode != 0:
        raise ApprovalSignatureError("signature_invalid", proc.stderr.decode("utf-8", "replace").strip()[:200]
                                     or proc.stdout.decode("utf-8", "replace").strip()[:200] or "verification failed")
    out = proc.stdout.decode("utf-8", "replace")
    match = _FINGERPRINT.search(out)
    if match is None:
        raise ApprovalSignatureError("signature_invalid", "verifier output carried no key fingerprint")
    return Verified(principal=principal, fingerprint=match.group(1))


def sign(payload_bytes: bytes, key_path: Path, *, namespace: str = NAMESPACE) -> str:
    """``ssh-keygen -Y sign`` for tests and docs. The owner signs outside the agent's environment."""
    with tempfile.TemporaryDirectory() as tmp:
        data = Path(tmp) / "payload"
        data.write_bytes(payload_bytes)
        proc = subprocess.run(["ssh-keygen", "-Y", "sign", "-f", str(key_path), "-n", namespace, str(data)],
                              capture_output=True, timeout=30, check=False)
        if proc.returncode != 0:
            raise ApprovalSignatureError("sign_failed", proc.stderr.decode("utf-8", "replace").strip()[:200])
        return (Path(tmp) / "payload.sig").read_text(encoding="utf-8")


def _safe_relative(value: str) -> bool:
    posix = value.replace("\\", "/")
    return bool(posix) and not posix.startswith("/") and not re.match(r"^[A-Za-z]:", posix) and ".." not in posix.split("/")


def _read_approvals(manifest_path: Path) -> tuple[list[str], str | None]:
    """The ``approvals:`` block alone. An error in an unrelated section (``release:``) must not disable or
    block approvals, but an unreadable file or an invalid ``approvals:`` block fails closed."""
    import yaml
    from .manifest import _validate_approvals
    if not manifest_path.exists():
        return [], None
    try:
        raw = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    except (yaml.YAMLError, OSError, UnicodeDecodeError) as exc:
        raise ApprovalSignatureError("config_invalid", f"manifest unreadable: {exc}") from exc
    if raw is None:
        return [], None
    if not isinstance(raw, dict):
        raise ApprovalSignatureError("config_invalid", "manifest top level must be a mapping")
    errors: list[str] = []
    rel, required = _validate_approvals(raw.get("approvals"), errors)
    if errors:
        raise ApprovalSignatureError("config_invalid", "; ".join(errors))
    return required, rel


def load_config(root: Path) -> ApprovalConfig:
    """Approvals config from the controller's own ``root`` manifest (never the candidate worktree).

    Raises ``ApprovalSignatureError('config_invalid')`` when the manifest does not validate, so a broken
    manifest cannot silently turn the requirement off."""
    required, rel = _read_approvals(Path(root) / ".apipe" / "pipeline.yaml")
    if not required:
        return ApprovalConfig(frozenset(), None)
    if rel is None or not _safe_relative(rel):
        raise ApprovalSignatureError("config_invalid", "approvals.allowed_signers missing or unsafe")
    path = (Path(root) / rel).resolve()
    if not path.is_relative_to(Path(root).resolve()):
        raise ApprovalSignatureError("config_invalid", "approvals.allowed_signers escapes the repository")
    return ApprovalConfig(frozenset(required), path)


def signers_path_for_freeze(root: Path) -> str | None:
    """Repo-relative allowed_signers path of ``root``, for the frozen harness; None when unset or unreadable."""
    try:
        _, rel = _read_approvals(Path(root) / ".apipe" / "pipeline.yaml")
    except ApprovalSignatureError:
        return None
    return rel if rel and _safe_relative(rel) else None


def touched_paths(worktree: Path, base_sha: str, rel_path: str) -> bool:
    """True when ``base_sha``..HEAD of ``worktree`` changes ``rel_path`` (add, modify, delete or rename)."""
    if not base_sha or base_sha.startswith("-"):
        raise ValueError("invalid base revision")
    out = subprocess.check_output(["git", "diff", "--name-only", "--no-renames", "-z", base_sha, "HEAD", "--", rel_path],
                                  cwd=worktree)
    return bool(out.strip(b"\0"))
