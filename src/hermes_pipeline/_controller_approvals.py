"""Signed-approval enforcement shared by approve_test_correction and record_review_verdict (#279).

Module-level functions only: the Controller method set is frozen. See ``approval_signature`` for the
threat model and the payload format."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from . import approval_signature as sig
from ._controller_base import ControllerError


def _repository(root: Path) -> str:
    from .manifest import ManifestError, load_validate
    try:
        m = load_validate(Path(root) / ".hermes" / "pipeline.yaml")
    except ManifestError:
        return ""
    return f"{m.owner}/{m.name}" if m.owner and m.name else ""


def payload_for(root: Path, kind: str, **fields: Any) -> bytes:
    """Canonical bytes the owner signs; ``fields`` are the kind's subject fields plus ``signer``."""
    build: Callable[..., dict[str, Any]] = (
        sig.test_correction_fields if kind == "test_correction" else sig.review_verdict_fields)
    return sig.canonical_payload(build(repository=_repository(root), **fields))


def signature_binding(signature: str | None) -> str | None:
    return sig.signature_digest(signature) if signature else None


def require_signed_approval(root: Path, kind: str, *, name: str, signature: str | None,
                            runner: sig.Runner | None = None, **fields: Any) -> dict[str, str] | None:
    """Evidence ``{signer, key_fingerprint, signature_sha256}`` when ``kind`` demands a signature, else None.

    Refuses with ``approval_signature_required`` (none given), ``approval_signature_invalid`` (not a valid
    signature of exactly this payload by an allowed key, or the config is unusable) or
    ``approval_signer_mismatch`` (valid signer, but not the name the caller claims)."""
    try:
        cfg = sig.load_config(root)
    except sig.ApprovalSignatureError as exc:
        raise ControllerError("approval_signature_invalid", "$.approvals", "valid approvals config", exc.code,
                              category="SECURITY_INCIDENT", retryable=False,
                              required_action="fix .hermes/pipeline.yaml approvals; signed approvals fail closed") from exc
    if kind not in cfg.required:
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
