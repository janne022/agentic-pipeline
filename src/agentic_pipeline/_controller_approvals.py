"""Signed-approval enforcement shared by approve_test_correction and the two QA verdict writes (#279, #794).

Module-level functions only: the Controller method set is frozen. See ``approval_signature`` for the
threat model and the payload format."""
from __future__ import annotations

from pathlib import Path
import subprocess
from typing import Any, Callable

from . import approval_signature as sig
from ._controller_base import ControllerError
from ._controller_git import run_git

#: Payload kind -> (payload builder, the ``require_signature`` entry that demands it).
_KINDS: dict[str, tuple[Callable[..., dict[str, Any]], str]] = {
    "test_correction": (sig.test_correction_fields, "test_correction"),
    "review_verdict": (sig.review_verdict_fields, "review_verdict"),
    "targeted_verification": (sig.targeted_verification_fields, "review_verdict"),
}


def _repository(root: Path) -> str:
    from .manifest import ManifestError, load_validate
    try:
        m = load_validate(Path(root) / ".apipe" / "pipeline.yaml")
    except ManifestError:
        return ""
    return f"{m.owner}/{m.name}" if m.owner and m.name else ""


def payload_for(root: Path, kind: str, **fields: Any) -> bytes:
    """Canonical bytes the owner signs; ``fields`` are the kind's subject fields plus ``signer``."""
    return sig.canonical_payload(_KINDS[kind][0](repository=_repository(root), **fields))


def signature_binding(signature: str | None) -> str | None:
    return sig.signature_digest(signature) if signature else None


def _config(root: Path) -> sig.ApprovalConfig:
    try:
        return sig.load_config(root)
    except sig.ApprovalSignatureError as exc:
        raise ControllerError("approval_signature_invalid", "$.approvals", "valid approvals config", exc.code,
                              category="SECURITY_INCIDENT", retryable=False,
                              required_action="fix .apipe/pipeline.yaml approvals; signed approvals fail closed") from exc


def main_checkout(worktree: str) -> Path | None:
    """The main checkout of the repository that ``worktree`` belongs to; None when git cannot tell."""
    try:
        out = run_git(worktree, ["worktree", "list", "--porcelain"], check=True, timeout=30).stdout
    except (OSError, TypeError, subprocess.SubprocessError):
        return None
    first = out.decode("utf-8", "replace").split("\n", 1)[0]
    return Path(first[len("worktree "):]) if first.startswith("worktree ") else None


def demanding_roots(kind: str, *, root: Path | None, worktree: str | None) -> list[Path]:
    """The pipeline roots whose ``require_signature`` demands a signature for a QA verdict of ``kind`` (#794).

    Read: ``root`` (the controller's, as for a test correction) and the main checkout of the feature's worktree.
    ``apipe run`` builds its controller without ``--repo``, so ``root`` alone would not see the target's setting.
    One demand is enough; the manifest of a linked worktree (the candidate) is not read. A broken config raises."""
    found: list[Path] = []
    for candidate in (root, main_checkout(worktree) if worktree else None):
        if candidate is None or (path := Path(candidate).resolve()) in found:
            continue
        if _KINDS[kind][1] in _config(path).required:
            found.append(path)
    return found


def require_signed_verdict(root: Path, worktree: str, kind: str, *, name: str, signature: str | None,
                           **fields: Any) -> dict[str, str] | None:
    """``require_signed_approval`` against every root that demands a signature; None when none does."""
    signed = None
    for demanding in demanding_roots(kind, root=root, worktree=worktree):
        signed = require_signed_approval(demanding, kind, name=name, signature=signature, **fields)
    return signed


def require_signed_approval(root: Path, kind: str, *, name: str, signature: str | None,
                            runner: sig.Runner | None = None, **fields: Any) -> dict[str, str] | None:
    """Evidence ``{signer, key_fingerprint, signature_sha256}`` when ``kind`` demands a signature, else None.

    Refuses with ``approval_signature_required`` (none given), ``approval_signature_invalid`` (not a valid
    signature of exactly this payload by an allowed key, or the config is unusable) or
    ``approval_signer_mismatch`` (valid signer, but not the name the caller claims)."""
    cfg = _config(root)
    if _KINDS[kind][1] not in cfg.required:
        return None
    if not isinstance(signature, str) or not signature.strip():
        raise ControllerError("approval_signature_required", "$.signature", "ssh-keygen -Y sign signature by an allowed signer",
                              None, category="SECURITY_INCIDENT", retryable=False,
                              required_action=f"owner signs the {kind} payload (namespace {sig.NAMESPACE}) and passes the signature")
    assert cfg.allowed_signers is not None
    try:
        principals = sig.find_principals(signature, allowed_signers_path=cfg.allowed_signers, runner=runner)
        if principals and name not in principals:
            raise ControllerError("approval_signer_mismatch", "$.signer", "name equal to the signature's principal",
                                  {"claimed": name, "signed_by": principals}, category="SECURITY_INCIDENT",
                                  retryable=False, required_action="use the name of the key that signed")
        verified = sig.verify(payload_for(root, kind, signer=name, **fields), signature,
                              allowed_signers_path=cfg.allowed_signers, principal=name, runner=runner)
    except sig.ApprovalSignatureError as exc:
        raise ControllerError("approval_signature_invalid", "$.signature", "valid signature over this exact approval",
                              exc.code, category="SECURITY_INCIDENT", retryable=False,
                              required_action="sign the current payload with an allowed key") from exc
    return {"signer": verified.principal, "key_fingerprint": verified.fingerprint,
            "signature_sha256": sig.signature_digest(signature)}
