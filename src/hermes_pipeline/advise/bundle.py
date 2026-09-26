"""Advice bundle: the evidence contract `hpipe advise` emits.

One bundle, two signals, no decision. The `--json` rendering of the dicts built
here IS the contract; the human rendering is a convenience on top.

Three rules are enforced in code, not in prose (D3.1):

* every `detected` / `benefit` / `cost` / `blocked_by` entry carries a
  non-empty ``evidence`` string — `validate_bundle` raises otherwise;
* ``recommendation.confidence`` is capped at `CONFIDENCE_CEILING`; a generator
  asking for 1.0 still gets 0.8, because the tool informs and a human decides;
* ``as_of`` and ``evidence_age_hours`` are computed from when each fact was
  actually established, so advice built on last week's registry facts says so.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable

CONFIDENCE_CEILING = 0.8
VERDICTS = ("candidate", "not-a-candidate", "unknown", "keep-current")


class AdviceError(Exception):
    """Invalid advice request or a bundle that violates the evidence contract."""


@dataclass(frozen=True)
class Claim:
    """A single asserted statement, inseparable from the evidence for it."""

    text: str
    evidence: str
    confidence: float = 1.0

    def as_dict(self) -> dict[str, Any]:
        return {"fact": self.text, "evidence": self.evidence, "confidence": self.confidence}


@dataclass(frozen=True)
class Detected:
    """A detector's outcome: detected, not detected, or inconclusive."""

    detector: str
    status: str  # "detected" | "not-detected" | "unknown"
    text: str
    evidence: str
    confidence: float = 1.0
    fetched_at: datetime | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "detector": self.detector,
            "status": self.status,
            "fact": self.text,
            "evidence": self.evidence,
            "confidence": self.confidence,
        }


@dataclass
class Option:
    """One priced option: what it buys, what it costs, what blocks it."""

    id: str
    benefits: list[dict[str, str]] = field(default_factory=list)
    costs: list[dict[str, str]] = field(default_factory=list)
    blocked_by: list[dict[str, str]] = field(default_factory=list)

    def benefit(self, claim: str, evidence: str) -> None:
        self.benefits.append({"claim": claim, "evidence": evidence})

    def cost(self, claim: str, evidence: str) -> None:
        self.costs.append({"claim": claim, "evidence": evidence})

    def block(self, package: str, reason: str, evidence: str) -> None:
        self.blocked_by.append(
            {"package": package, "reason": reason, "evidence": evidence}
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "benefits": self.benefits,
            "costs": self.costs,
            "blocked_by": self.blocked_by,
        }


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def build_bundle(
    *,
    signal: str,
    detected: list[Detected],
    verdict: str,
    options: list[Option],
    recommendation_id: str | None,
    confidence: float,
    reason: str,
    now: datetime,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble a contract-valid bundle from detector output.

    `now` is the moment the run happened. `evidence_age_hours` is measured from
    the OLDEST fact in the bundle, because one stale input makes the whole
    bundle as old as that input.
    """
    if verdict not in VERDICTS:
        raise AdviceError(f"unknown verdict: {verdict}")

    fact_times = [d.fetched_at for d in detected if d.fetched_at is not None]
    oldest = min((_as_utc(t) for t in fact_times), default=_as_utc(now))
    age_hours = round((_as_utc(now) - oldest).total_seconds() / 3600, 3)
    if age_hours < 0:
        age_hours = 0.0

    bundle: dict[str, Any] = {
        "signal": signal,
        "detected": [d.as_dict() for d in detected],
        "verdict": verdict,
        "options": [o.as_dict() for o in options],
        "recommendation": {
            "id": recommendation_id,
            "confidence": min(round(float(confidence), 3), CONFIDENCE_CEILING),
            "reason": reason,
            "advisory": True,
        },
        "as_of": oldest.date().isoformat(),
        "evidence_age_hours": age_hours,
        "generated_at": _as_utc(now).isoformat(),
        "advisory": (
            "Advisory evidence only: a human decides. Confidence is capped at "
            f"{CONFIDENCE_CEILING} because this tool measures, it does not choose."
        ),
    }
    if extra:
        bundle.update(extra)
    validate_bundle(bundle)
    return bundle


def _iter_evidence_slots(bundle: dict[str, Any]) -> Iterable[tuple[str, dict[str, Any]]]:
    for fact in bundle.get("detected", []):
        yield f"detected[{fact.get('detector', '?')}]", fact
    for option in bundle.get("options", []):
        for kind in ("benefits", "costs"):
            for claim in option.get(kind, []):
                yield f"{option.get('id', '?')}.{kind}", claim
        for blocked in option.get("blocked_by", []):
            yield f"{option.get('id', '?')}.blocked_by", blocked


def validate_bundle(bundle: dict[str, Any]) -> None:
    """Raise `AdviceError` unless the bundle satisfies the D3.1 contract."""
    for key in (
        "signal", "detected", "verdict", "options",
        "recommendation", "as_of", "evidence_age_hours",
    ):
        if key not in bundle:
            raise AdviceError(f"bundle is missing the required key: {key}")

    if bundle["verdict"] not in VERDICTS:
        raise AdviceError(f"unknown verdict: {bundle['verdict']}")

    for label, entry in _iter_evidence_slots(bundle):
        if not str(entry.get("evidence", "")).strip():
            raise AdviceError(
                f"{label}: every claim needs a non-empty evidence string "
                f"(entry={entry!r})"
            )

    recommendation = bundle["recommendation"]
    confidence = recommendation.get("confidence")
    if not isinstance(confidence, (int, float)) or isinstance(confidence, bool):
        raise AdviceError(f"recommendation.confidence must be a number: {confidence!r}")
    if confidence > CONFIDENCE_CEILING:
        raise AdviceError(
            f"recommendation.confidence {confidence} exceeds the advisory "
            f"ceiling {CONFIDENCE_CEILING}: the tool informs, a human decides"
        )
    if not str(recommendation.get("reason", "")).strip():
        raise AdviceError("recommendation.reason must not be empty")
