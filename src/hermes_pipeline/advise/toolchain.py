"""One toolchain fact: which TypeScript release line is current, and since when.

Kept separate from `registry.py` because it answers a different question — the
*tool* line rather than a *package's* declarations — and because the
`ts-version-drift` detector must be able to run with this fact unknown and say
so, instead of guessing a version from model memory.

Sources, in preference order, all recorded in `evidence`:

1. `https://registry.npmjs.org/typescript` → `dist-tags.latest`
2. the project's own lockfile pin, used only to show the *pinned* line

Verified live on 2026-09-25: `dist-tags.latest == 7.0.2`, `beta == 6.0.0-beta`,
`rc == 7.0.1-rc`. Anything this module cannot establish is `state="unknown"`,
never a remembered number.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import urllib.error
import urllib.request

TYPESCRIPT_PACKAGE = "https://registry.npmjs.org/typescript"
TIMEOUT_SECONDS = 10
USER_AGENT = "hpipe-advise/0.1 (toolchain fact; one registry document per run)"


@dataclass(frozen=True)
class ToolchainFacts:
    """The current compiler release line, as established from a source."""

    latest_version: str
    latest_major: int
    evidence: str
    state: str = "known"  # "known" | "unknown"
    fetched_at: datetime | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "state": self.state,
            "latest_version": self.latest_version,
            "latest_major": self.latest_major,
            "evidence": self.evidence,
            "fetched_at": self.fetched_at.isoformat() if self.fetched_at else None,
        }


def unknown_toolchain(now: datetime) -> ToolchainFacts:
    return ToolchainFacts(
        latest_version="", latest_major=0, state="unknown",
        evidence=(
            "no toolchain fact was fetched: the run was offline, or the registry "
            "document for `typescript` was unreachable or malformed"
        ),
        fetched_at=now,
    )


def current_typescript(
    *, offline: bool = False, now: datetime | None = None
) -> ToolchainFacts:
    """Establish the current stable TypeScript release line from the registry."""
    moment = now or datetime.now(timezone.utc)
    if offline:
        return unknown_toolchain(moment)

    request = urllib.request.Request(
        TYPESCRIPT_PACKAGE, headers={"User-Agent": USER_AGENT}
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            document = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError, json.JSONDecodeError) as exc:
        return ToolchainFacts(
            latest_version="", latest_major=0, state="unknown",
            evidence=(
                f"GET {TYPESCRIPT_PACKAGE} failed ({type(exc).__name__}); the current "
                "release line is unknown and no version is guessed"
            ),
            fetched_at=moment,
        )

    tags = document.get("dist-tags") or {}
    latest = tags.get("latest")
    if not isinstance(latest, str) or not latest[:1].isdigit():
        return ToolchainFacts(
            latest_version="", latest_major=0, state="unknown",
            evidence=f"{TYPESCRIPT_PACKAGE} has no usable dist-tags.latest: {tags!r}",
            fetched_at=moment,
        )
    major = int(latest.split(".")[0])
    published = (document.get("time") or {}).get(latest)
    others = ", ".join(
        f"{tag}={tags[tag]}" for tag in ("beta", "rc", "dev", "next") if tag in tags
    )
    return ToolchainFacts(
        latest_version=latest,
        latest_major=major,
        evidence=(
            f"{TYPESCRIPT_PACKAGE} dist-tags.latest={latest} (published {published})"
            + (f"; other tags: {others}" if others else "")
        ),
        fetched_at=moment,
    )
