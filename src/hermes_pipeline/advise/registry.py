"""The one registry lookup `advise` needs: does this package publish types?

This is deliberately a single narrow function, not a dependency scanner. The
`hpipe deps scan` card (t_57cd00ba) owns popularity, advisories, and the
committed `.hermes/deps/` snapshot; this module owns exactly one question that
`advise` must answer to name an untyped dependency *per package*: does the
package's own manifest declare `types`/`typings`, or does it ship a `.d.ts`?

Three states, never collapsed (same trap as the deps card's D-E3):

``typed``      — declarations ship with the package.
``untyped``    — no declarations, and (optionally) a `@types/*` substitute.
``unknown``    — the registry did not answer. Never rendered as "untyped".

`offline=True` never touches a socket; unknown callers must handle
`state == "unknown"` as an inconclusive fact, not as a finding.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import re
import urllib.error
import urllib.parse
import urllib.request

REGISTRY = "https://registry.npmjs.org"
UNPKG = "https://unpkg.com"
TIMEOUT_SECONDS = 10
USER_AGENT = "hpipe-advise/0.1 (evidence bundle; one registry lookup per package)"


class RegistryError(Exception):
    """The registry could not be reached or answered unintelligibly."""


@dataclass(frozen=True)
class PackageTypes:
    """The answer to "does <name>@<spec> publish type declarations?"."""

    name: str
    version: str
    state: str  # "typed" | "untyped" | "unknown"
    reason: str
    evidence: str
    fetched_at: datetime
    types_package: str | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "package": self.name,
            "version": self.version,
            "state": self.state,
            "reason": self.reason,
            "evidence": self.evidence,
            "types_package": self.types_package,
        }


def _version_key(value: str) -> tuple:
    """Order a semver string, keeping prereleases below their release."""
    core, _, pre = value.partition("-")
    parts: list[int] = []
    for chunk in core.split("."):
        digits = "".join(c for c in chunk if c.isdigit())
        parts.append(int(digits) if digits else 0)
    while len(parts) < 3:
        parts.append(0)
    return (parts[0], parts[1], parts[2], 0 if pre else 1, pre)


def _satisfies(version: str, spec: str) -> bool:
    """True when `version` satisfies the `package.json` range `spec`.

    Supports the four range forms that actually appear in a `package.json`:
    exact pin, `^` caret, `~` tilde and `*`/`latest`. Anything else is refused
    rather than guessed — a wrong "it matches" is worse than an explicit miss.
    """
    spec = spec.strip()
    if spec in {"", "*", "latest", "x"}:
        return True
    if spec.startswith("npm:"):
        return False
    if _is_exact_version(spec):
        # An exact pin, prerelease or not, is only satisfied by itself.
        return version == spec
    if not _version_key(version)[3]:  # a prerelease never satisfies a plain range
        return False
    if spec[0] in {"^", "~"}:
        base = _version_key(spec[1:])
        candidate = _version_key(version)
        if base[3] == 0:  # a prerelease base only matches that exact line
            return candidate[:3] == base[:3]
        if spec[0] == "^":
            if base[0] > 0:
                return candidate[0] == base[0] and candidate[:3] >= base[:3]
            if base[1] > 0:
                return candidate[0] == 0 and candidate[1] == base[1] and candidate[:3] >= base[:3]
            return candidate[:2] == base[:2] and candidate[:3] >= base[:3]
        return candidate[0] == base[0] and candidate[1] == base[1] and candidate[:3] >= base[:3]
    return False


def _is_exact_version(value: str) -> bool:
    return bool(re.fullmatch(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?", value))


def resolve_version(spec: str, packument: dict | None) -> str | None:
    """Resolve a `package.json` range to a concrete published version.

    A range is not a version: the registry indexes versions, so handing
    `^4.21.2` to the version endpoint 404s for every real package. Returns the
    highest published version satisfying `spec`, or None when the packument is
    unreadable, the range is a form this tool does not implement, or nothing
    matches — never a guess.
    """
    if not isinstance(packument, dict):
        return None
    versions = packument.get("versions")
    if not isinstance(versions, dict) or not versions:
        return None
    published = [v for v in versions if isinstance(v, str)]
    matching = [v for v in published if _satisfies(v, spec)]
    if not matching:
        return None
    return max(matching, key=_version_key)


def package_types(
    name: str,
    spec: str,
    *,
    offline: bool = False,
    now: datetime | None = None,
) -> PackageTypes:
    """Look up one package's type-declaration status from the npm registry."""
    fetched_at = now or datetime.now(timezone.utc)
    if offline:
        return PackageTypes(
            name=name, version=spec, state="unknown",
            reason=(
                "offline run: no registry lookup was made, so this package's "
                "declaration status is unknown, not untyped"
            ),
            evidence="advise --offline: registry deliberately not queried",
            fetched_at=fetched_at,
        )

    quoted_name = urllib.parse.quote(name, safe="@")
    packument = _get_json(f"{REGISTRY}/{quoted_name}")
    version = resolve_version(spec, packument)
    if version is None:
        return PackageTypes(
            name=name, version=spec, state="unknown",
            reason=(
                f"the registry does not publish a version of {name} satisfying "
                f"{spec} (or the query failed); the declaration status is unknown, "
                "not untyped"
            ),
            evidence=(
                f"{REGISTRY}/{name} -> no published version satisfies {spec}, "
                "or the packument was unreadable"
            ),
            fetched_at=fetched_at,
        )

    document = _get_json(f"{REGISTRY}/{quoted_name}/{urllib.parse.quote(version, safe='')}")
    if not isinstance(document, dict) or not document.get("version"):
        # The packument already carries the version manifest when the dedicated
        # endpoint is unavailable; only a total failure lands here.
        document = (packument.get("versions") or {}).get(version) if isinstance(packument, dict) else None
    if not isinstance(document, dict):
        return PackageTypes(
            name=name, version=version, state="unknown",
            reason=(
                f"the version document for {name}@{version} was unreadable; the "
                "declaration status is unknown, not untyped"
            ),
            evidence=f"{REGISTRY}/{name}/{version} -> not found / unreadable",
            fetched_at=fetched_at,
        )

    version = str(document.get("version", spec))
    declared = document.get("types") or document.get("typings")
    if declared:
        return PackageTypes(
            name=name, version=version, state="typed",
            reason=f"registry manifest declares types={declared}",
            evidence=f"{REGISTRY}/{name}/{version} types={declared}",
            fetched_at=fetched_at,
        )

    shipped = _shipped_declarations(name, version)
    if shipped is None:
        return PackageTypes(
            name=name, version=version, state="unknown",
            reason=(
                f"the published file listing for {name}@{version} was unreadable, so "
                "whether it ships .d.ts files is unknown, not untyped"
            ),
            evidence=f"{UNPKG}/{name}@{version}/?meta -> not found / unreadable",
            fetched_at=fetched_at,
        )

    total_files, dts_files = shipped
    if dts_files:
        return PackageTypes(
            name=name, version=version, state="typed",
            reason=(
                f"registry manifest declares no `types` field, but the tarball ships "
                f"{dts_files} .d.ts file(s) among its {total_files} published files"
            ),
            evidence=f"{UNPKG}/{name}@{version}/?meta lists {dts_files} .d.ts file(s)",
            fetched_at=fetched_at,
        )

    substitute = _types_substitute(name)
    reason = (
        f"no `types` field in the registry manifest for {name}@{version} and no "
        f".d.ts file among its {total_files} published files"
    )
    if substitute:
        reason += (
            f"; declarations live in the separate {substitute} package, so every "
            "consumer needs that extra dependency"
        )
    return PackageTypes(
        name=name, version=version, state="untyped", reason=reason,
        evidence=(
            f"{REGISTRY}/{name}/{version} (types absent) + "
            f"{UNPKG}/{name}@{version}/?meta ({dts_files} .d.ts of {total_files} files) + "
            f"{REGISTRY}/@types/{name}/latest"
            + (f" -> {substitute}" if substitute else " -> 404")
        ),
        types_package=substitute,
        fetched_at=fetched_at,
    )


def _shipped_declarations(name: str, version: str) -> tuple[int, int] | None:
    """Return (published file count, .d.ts count) for the tarball, or None.

    None means "we could not look" — which is an unknown, not a zero. A readable
    listing with no .d.ts files is a real answer, so (N, 0) is returned, and the
    caller must keep the published-file total distinct from the .d.ts count.
    """
    listing = _get_json(f"{UNPKG}/{name}@{version}/?meta")
    if not isinstance(listing, dict):
        return None
    raw = listing.get("files")
    if not isinstance(raw, list):
        return None
    files = [f.get("path", "") for f in raw if isinstance(f, dict)]
    if not files:
        return None
    return len(files), sum(1 for f in files if f.endswith(".d.ts"))


def _types_substitute(name: str) -> str | None:
    """Return `name@version` of `@types/<name>` when the registry has one."""
    if name.startswith("@"):
        return None
    document = _get_json(f"{REGISTRY}/@types/{name}/latest")
    if isinstance(document, dict) and document.get("version"):
        return f"@types/{name}@{document['version']}"
    return None


def _get_json(url: str) -> dict | None:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError, json.JSONDecodeError):
        return None
