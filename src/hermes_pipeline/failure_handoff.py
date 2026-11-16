"""Bounded failure-recovery handoff artifact (issue #151, part 1).

Pure and deterministic: builds the compact record a repair attempt receives
instead of a replayed conversation. No controller wiring lives here.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass

from .ci_verdict import _safe_error

CLASSIFICATIONS = ("product", "oracle", "infrastructure", "flaky", "spec-ambiguity")
ACTION_REPAIR = "repair"
ACTION_ESCALATE = "escalate"
# Classes that consume the source-repair budget when they fail an attempt.
_BUDGET_CLASSES = frozenset({"product", "oracle", "flaky", "spec-ambiguity"})
_LINE_CHUNK = 1000
_TOKEN_RE = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16})\b"
)


@dataclass(frozen=True)
class HandoffConfig:
    """Tunable limits. Defaults are the #151 memo recommendation (D5)."""

    max_excerpt_bytes: int = 8192
    max_source_repair_attempts: int = 2


@dataclass(frozen=True)
class FailureEvidence:
    """Structured signals from one failed attempt."""

    head_sha: str
    contract_version: str
    attempt: int  # 1-based number of this failed attempt
    failing_ids: tuple[str, ...] = ()
    output: str = ""
    infrastructure_error: bool = False  # runner/network/timeout, no verdict
    oracle_invalid: bool = False  # the check itself is wrong or broken
    spec_ambiguous: bool = False  # requirement admits several readings
    passed_on_rerun: bool = False  # same head failed then passed
    prior_source_repair_attempts: int | None = None  # defaults to attempt - 1


@dataclass(frozen=True)
class FailureHandoff:
    classification: str
    action: str
    head_sha: str
    contract_version: str
    attempt: int
    source_repair_attempts_used: int
    retry_budget: int
    failing_ids: tuple[str, ...]
    excerpt: str
    excerpt_truncated: bool

    def to_dict(self) -> dict:
        return asdict(self)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, ensure_ascii=False)


def classify(evidence: FailureEvidence) -> str:
    """Precedence: infrastructure, flaky, oracle, spec-ambiguity, product."""
    if evidence.infrastructure_error:
        return "infrastructure"
    if evidence.passed_on_rerun:
        return "flaky"
    if evidence.oracle_invalid:
        return "oracle"
    if evidence.spec_ambiguous:
        return "spec-ambiguity"
    return "product"


def redact(text: str) -> str:
    """Redact credentials line by line (the shared helper caps at 1200 chars)."""
    out: list[str] = []
    for line in text.splitlines():
        for i in range(0, max(len(line), 1), _LINE_CHUNK):
            out.append(_TOKEN_RE.sub("[redacted]", _safe_error(Exception(line[i : i + _LINE_CHUNK]))))
    return "\n".join(out)


def _cap_bytes(text: str, limit: int) -> tuple[str, bool]:
    """Keep the tail (failures usually end the log) within `limit` UTF-8 bytes."""
    data = text.encode("utf-8")
    if len(data) <= limit:
        return text, False
    return data[len(data) - limit :].decode("utf-8", errors="ignore"), True


def build_handoff(evidence: FailureEvidence, config: HandoffConfig | None = None) -> FailureHandoff:
    cfg = config or HandoffConfig()
    cls = classify(evidence)
    prior = evidence.prior_source_repair_attempts
    if prior is None:
        prior = max(evidence.attempt - 1, 0)
    used = prior + (1 if cls in _BUDGET_CLASSES else 0)
    action = ACTION_ESCALATE if used > cfg.max_source_repair_attempts else ACTION_REPAIR
    ids = tuple(sorted(set(evidence.failing_ids)))
    ids_cost = len(json.dumps(ids, ensure_ascii=False).encode("utf-8"))
    excerpt, truncated = _cap_bytes(redact(evidence.output), max(cfg.max_excerpt_bytes - ids_cost, 0))
    return FailureHandoff(
        classification=cls,
        action=action,
        head_sha=evidence.head_sha,
        contract_version=evidence.contract_version,
        attempt=evidence.attempt,
        source_repair_attempts_used=used,
        retry_budget=cfg.max_source_repair_attempts,
        failing_ids=ids,
        excerpt=excerpt,
        excerpt_truncated=truncated,
    )
