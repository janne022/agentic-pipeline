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
_LINE_MAX = 1000
_ID_MAX = 128
_FIELD_MAX = 64
# Smallest cap that always holds the fixed fields (<= ~1.2 KiB worst case with
# JSON escaping) plus ids (limited to a quarter of the cap).
MIN_CAP = 4096
_TOKEN_RE = re.compile(
    r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16}"
)


class HandoffConfigError(ValueError):
    """Invalid handoff limits."""


@dataclass(frozen=True)
class HandoffConfig:
    """Tunable limits. Defaults are the #151 memo recommendation (D5)."""

    max_excerpt_bytes: int = 8192
    max_source_repair_attempts: int = 2

    def __post_init__(self) -> None:
        if self.max_excerpt_bytes < MIN_CAP:
            raise HandoffConfigError(f"max_excerpt_bytes must be >= {MIN_CAP}")
        if self.max_source_repair_attempts < 0:
            raise HandoffConfigError("max_source_repair_attempts must be >= 0")


@dataclass(frozen=True)
class FailureEvidence:
    """Structured signals from one failed attempt."""

    head_sha: str
    contract_version: str
    attempt: int  # 1-based number of this failed attempt
    prior_source_repair_attempts: int  # explicit: earlier attempts that were source repairs
    failing_ids: tuple[str, ...] = ()
    output: str = ""
    infrastructure_error: bool = False  # runner/network/timeout, no verdict
    oracle_invalid: bool = False  # the check itself is wrong or broken
    spec_ambiguous: bool = False  # requirement admits several readings
    passed_on_rerun: bool = False  # same head failed then passed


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
    failing_ids_omitted: int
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


def _clean(text: str) -> str:
    """Replace lone surrogates so later UTF-8 encoding cannot raise."""
    return text.encode("utf-8", "replace").decode("utf-8")


def redact(text: str) -> str:
    """Redact credentials. Known token shapes are removed over the whole text
    first; then each line is cut to _LINE_MAX (the shared helper caps at 1200
    chars) so no keyword/value pair is split across chunks."""
    text = _TOKEN_RE.sub("[redacted]", _clean(text))
    out = []
    for line in text.splitlines():
        if len(line) > _LINE_MAX:
            line = line[:_LINE_MAX] + "...[line truncated]"
        out.append(_safe_error(Exception(line)))
    return "\n".join(out)


def _tail(text: str, chars: int) -> str:
    return text[len(text) - chars :] if chars > 0 else ""


def build_handoff(evidence: FailureEvidence, config: HandoffConfig | None = None) -> FailureHandoff:
    """`len(to_json().encode())` is always <= `max_excerpt_bytes` (which
    HandoffConfig guarantees is >= MIN_CAP)."""
    cfg = config or HandoffConfig()
    cls = classify(evidence)
    used = evidence.prior_source_repair_attempts + (1 if cls in _BUDGET_CLASSES else 0)
    action = ACTION_ESCALATE if used > cfg.max_source_repair_attempts else ACTION_REPAIR
    all_ids = sorted({_clean(i)[:_ID_MAX] for i in evidence.failing_ids})
    kept = list(all_ids)
    while kept and len(json.dumps(kept, ensure_ascii=False).encode("utf-8")) > cfg.max_excerpt_bytes // 4:
        kept.pop()

    def make(excerpt: str, truncated: bool) -> FailureHandoff:
        return FailureHandoff(
            classification=cls, action=action, head_sha=_clean(evidence.head_sha)[:_FIELD_MAX],
            contract_version=_clean(evidence.contract_version)[:_FIELD_MAX], attempt=evidence.attempt,
            source_repair_attempts_used=used, retry_budget=cfg.max_source_repair_attempts,
            failing_ids=tuple(kept), failing_ids_omitted=len(all_ids) - len(kept),
            excerpt=excerpt, excerpt_truncated=truncated,
        )

    def size(h: FailureHandoff) -> int:
        return len(h.to_json().encode("utf-8"))

    text = redact(evidence.output)
    full = make(text, False)
    if size(full) <= cfg.max_excerpt_bytes:
        return full
    lo, hi = 0, len(text)  # largest tail (in chars) that fits; size is monotone in it
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if size(make(_tail(text, mid), True)) <= cfg.max_excerpt_bytes:
            lo = mid
        else:
            hi = mid - 1
    return make(_tail(text, lo), True)
