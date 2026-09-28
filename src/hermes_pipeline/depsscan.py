"""deps scan — popularity/advisory evidence for dependency decisions (t_57cd00ba).

`hpipe deps scan` re-verifies the committed decision records under
`.hermes/deps/` LOCALLY and with zero network (D-E2): shape, required fields,
decision completeness, threshold policy, evidence freshness. `--refresh` is the
only network path: it re-queries the evidence sources and rewrites the records.

Three popularity states, never collapsed (D-E3):

  popular         above the manifest's configured threshold
  below-threshold real evidence, under the threshold — a fact, not a violation
  unverified      the registry said "not found", or the query failed, or the
                  record carries no measurement — never rendered as a zero

Advisory over popularity (D-E6): an OSV advisory match is the headline of the
record whatever the popularity says.

A failed query is NOT a measurement (D-E2, D-E3). `--refresh` never writes an
unmeasured result over committed evidence: a query that fails keeps the last
known value, the last known advisory matches, and the original `measured_at`,
and records a `last_attempt_at` instead. A registry that is down must not turn
a record with a real advisory into a clean one, nor defeat the staleness
check. Only a source that actually ANSWERED may replace evidence — including
answering "no advisories", which is how a resolved fix gets recorded, and
answering "no such package", which is how an unpublished or typo'd package
clears a popularity claim it can no longer support. A 200 that is not a count
is not an answer: shields wears that shape for an upstream rate limit, and it
must not be committed as a measurement either. A record that has never been
measured still records `unverified`, so a query failure never becomes a
finding.

Advisory, never a gate, in this cycle (D-E7): findings are emitted in
`GATE:deps:<rule>:...` format into this command's report and into
`.hermes/artifacts/last-deps-scan.json`. `hpipe check`'s ladder, exit code and
gate list are untouched. Promotion to a FAIL gate is a follow-up card, gated on
a measured noise rate over real repos.

Two different questions, kept apart:

- INTEGRITY: does the stored state follow from the record's OWN raw value and
  its OWN recorded threshold? Failing this (`deps-state-mismatch`) means the
  snapshot contradicts itself — a hand edit or a broken intake — and is not
  evidence.
- POLICY: what does the CURRENT manifest threshold make the value? A verdict
  that flips because the manifest changed is not a defect; it is the new
  verdict, rendered as the fact that routes to Janne.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from .g0 import Violation
from .manifest import DEPS_DEFAULT_POPULARITY

DEPS_DIR = Path(".hermes") / "deps"
ARTIFACT_RELPATH = Path(".hermes") / "artifacts" / "last-deps-scan.json"

# D-E8: explicit short timeout, bounded retries. The tool must degrade to
# `unverified` on any socket error and never hang.
REQUEST_TIMEOUT_S = 10
MAX_ATTEMPTS = 2

# OSV ecosystem names (validated live for PyPI and npm during intake, D-E4;
# NuGet is the same spelling as the shields slug).
OSV_ECOSYSTEM = {"pypi": "PyPI", "npm": "npm", "nuget": "NuGet"}

POPULARITY_SOURCES = {
    "npm": "api.npmjs.org:weekly",
    "pypi": "shields:pypi/dm",
    "nuget": "shields:nuget/dt",
}
ADVISORY_SOURCE = "osv"

# shields not-found bodies (probed live during intake, card D-E4):
#   pypi/dm/zzz-not-a-real-pkg-xyz  -> "package not found"
#   npm/dm/zzz-not-real-xyz-abc     -> "package not found or too new"
#   nuget/dt/Zzz.Not.Real.Pkg       -> "package not found"
SHIELDS_NOT_FOUND_RE = re.compile(r"package not found", re.I)

VALID_ROUTES = ("package", "self_implemented")
VALID_STATES = ("popular", "below-threshold", "unverified")

NPM_WEEKLY_URL = "https://api.npmjs.org/downloads/point/last-week/{name}"
SHIELDS_URL = {
    "pypi": "https://img.shields.io/pypi/dm/{name}.json",
    "nuget": "https://img.shields.io/nuget/dt/{name}.json",
}
OSV_QUERY_URL = "https://api.osv.dev/v1/query"

USER_AGENT = "hermes-pipeline deps scan (t_57cd00ba)"

POLICY_LINE = (
    "thresholds are configured policy, not a measurement of fitness"
)


@dataclass
class ScanResult:
    exit_code: int
    findings: list[Violation] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)
    record_slugs: list[str] = field(default_factory=list)


# --- value parsing ------------------------------------------------------------

def _parse_count(raw) -> int | None:
    """Parse a count from the raw value exactly as the source stated it.

    Handles the two live shapes (D-E4): shields strings ("357M/month", "9.3G")
    and integer JSON bodies (npm weekly downloads). Anything unparseable
    returns None -> the state is `unverified`, never a guessed zero.
    """
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    if not isinstance(raw, str):
        return None
    m = re.fullmatch(
        r"([0-9][0-9,.]*)\s*([kmg])?(?:/week|/month|/day|/total)?",
        raw.strip().lower(),
    )
    if not m:
        return None
    try:
        base = float(m.group(1).replace(",", ""))
    except ValueError:
        return None
    factor = {"k": 1_000, "m": 1_000_000, "g": 1_000_000_000}.get(
        m.group(2) or "", 1
    )
    return int(base * factor)


def _parse_threshold(text) -> int | None:
    """The integer a `threshold` field names, e.g. '100000/month' -> 100000."""
    if isinstance(text, int) and not isinstance(text, bool):
        return text
    if not isinstance(text, str):
        return None
    m = re.match(r"([0-9][0-9_]*)", text.strip())
    if not m:
        return None
    try:
        return int(m.group(1).replace("_", ""))
    except ValueError:
        return None


# --- record validation --------------------------------------------------------

def _fail(findings: list[Violation], rule: str, stem: str, evidence: str) -> None:
    findings.append(
        Violation(rule, f"{DEPS_DIR}/{stem}.json", 0, evidence, gate="deps")
    )


def _popularity(obj: dict) -> dict | None:
    chosen = obj.get("chosen")
    if not isinstance(chosen, dict):
        return None
    pop = chosen.get("popularity")
    return pop if isinstance(pop, dict) else None


def _advisory_matches(obj: dict) -> list:
    adv = obj.get("advisories")
    if not isinstance(adv, dict):
        return []
    matches = adv.get("matches")
    return matches if isinstance(matches, list) else []


def _replaces(obj: dict) -> dict | None:
    replaces = obj.get("replaces")
    return replaces if isinstance(replaces, dict) else None


def _validate_shape(obj: dict) -> list[str]:
    """Required keys for BOTH routes (card 'Decision record format')."""
    problems: list[str] = []
    for key in ("slug", "ecosystem", "name", "purpose", "route",
                "decided_by", "decided_at"):
        v = obj.get(key)
        if not isinstance(v, str) or not v.strip():
            problems.append(f"missing required key `{key}`")
    if obj.get("route") not in VALID_ROUTES:
        problems.append(f"`route` must be one of {VALID_ROUTES}")
    if obj.get("ecosystem") not in DEPS_DEFAULT_POPULARITY:
        problems.append(
            f"`ecosystem` must be one of {tuple(DEPS_DEFAULT_POPULARITY)}"
        )
    chosen = obj.get("chosen")
    chosen_name = chosen.get("name") if isinstance(chosen, dict) else None
    if not isinstance(chosen_name, str) or not chosen_name.strip():
        problems.append("`chosen` must be a mapping with a non-empty `name`")
    if isinstance(chosen, dict) and obj.get("route") == "package" \
            and not isinstance(chosen.get("version"), str):
        problems.append("`chosen.version` must be a string for a package route")
    if not isinstance(obj.get("candidates"), list) or not obj.get("candidates"):
        problems.append("`candidates` must be a non-empty list")
    return problems


def _age_days(measured_at, today: date) -> int | None:
    if not isinstance(measured_at, str):
        return None
    try:
        measured = date.fromisoformat(measured_at.strip())
    except ValueError:
        return None
    return (today - measured).days


def check_record(obj, stem: str, thresholds: dict[str, int], max_age_days: int,
                 today: date, findings: list[Violation],
                 notes: list[str]) -> str:
    """Validate one decision record; append findings; return the record slug.

    Findings are attributed to the FILE (stem) — the file is the auditable
    artefact a reader is sent to; the slug inside it is the record's name.
    """
    if not isinstance(obj, dict):
        _fail(findings, "deps-record-malformed", stem,
              "record is not a JSON object")
        return stem

    slug = obj.get("slug")
    if not isinstance(slug, str) or not slug.strip():
        _fail(findings, "deps-record-malformed", stem,
              "record has no valid `slug`")
        return stem

    problems = _validate_shape(obj)
    if problems:
        for problem in problems:
            _fail(findings, "deps-record-malformed", stem, problem)
        return slug

    ecosystem = obj["ecosystem"]
    route = obj["route"]
    reason = obj.get("reason")
    pop = _popularity(obj)

    if route == "self_implemented":
        # The point of the question is that self-implementation is a legitimate
        # answer: no popularity block is REQUIRED. It needs the reason only.
        if not (isinstance(reason, str) and reason.strip()):
            _fail(findings, "deps-incomplete", stem,
                  "route self_implemented requires a non-empty `reason`")
        return slug

    # route == package
    if pop is None or not pop.get("state"):
        _fail(findings, "deps-incomplete", stem,
              "route package requires a chosen.popularity block with a state")
        return slug

    stored_state = pop.get("state")
    if stored_state not in VALID_STATES:
        _fail(findings, "deps-record-malformed", stem,
              f"chosen.popularity.state must be one of {VALID_STATES}")
        return slug

    if stored_state == "below-threshold" and not (
        isinstance(reason, str) and reason.strip()
    ):
        _fail(findings, "deps-incomplete", stem,
              "package route with state below-threshold requires a `reason` "
              "naming why janne accepted it — below-threshold is not a "
              "violation, but an unexplained acceptance is incomplete")

    # INTEGRITY: the stored state must follow from the record's OWN raw value
    # and its OWN recorded threshold. Failing this means the snapshot was
    # hand-edited or written by a broken intake — it is not evidence.
    own_threshold = _parse_threshold(pop.get("threshold"))
    raw_count = _parse_count(pop.get("value"))
    if raw_count is not None and own_threshold is not None:
        expected = "popular" if raw_count >= own_threshold else "below-threshold"
        if stored_state != expected:
            _fail(findings, "deps-state-mismatch", stem,
                  f"stored state {stored_state!r} does not follow from the raw "
                  f"value {pop.get('value')!r} under the record's own threshold "
                  f"{pop.get('threshold')!r} — the snapshot contradicts itself")

    # Freshness (D-E2's "re-verifies it locally ... freshness age").
    measured_at = pop.get("measured_at")
    age_days = _age_days(measured_at, today)
    if age_days is None:
        _fail(findings, "deps-evidence-stale", stem,
              f"chosen.popularity.measured_at is missing or not a date "
              f"(got {measured_at!r})")
    elif age_days > max_age_days:
        _fail(findings, "deps-evidence-stale", stem,
              f"popularity evidence measured {age_days} days ago "
              f"({measured_at}); policy max_age_days is {max_age_days} — "
              f"re-run `hpipe deps scan --refresh`")

    # D-E6: an advisory match is reported loudly, whatever the popularity.
    matches = _advisory_matches(obj)
    if matches:
        findings.append(
            Violation(
                "advisory-match",
                f"{DEPS_DIR}/{stem}.json",
                0,
                f"{obj['name']} {obj['chosen'].get('version', '')}: OSV reports "
                f"{len(matches)} advisory match(es) — popularity is not safety",
                gate="deps",
            )
        )
    replaces = _replaces(obj)
    advisories = obj.get("advisories")
    if isinstance(replaces, dict) and isinstance(advisories, dict) \
            and advisories.get("replaces_matches"):
        findings.append(
            Violation(
                "advisory-match",
                f"{DEPS_DIR}/{stem}.json",
                0,
                f"replaced version {replaces.get('name', '')} "
                f"{replaces.get('version', '')}: OSV reports matches — a bump "
                "that was supposed to take a fix must not pass silently",
                gate="deps",
            )
        )
    return slug


# --- refresh: the only network path (D-E2, D-E4, D-E8) ------------------------

class _FetchFailure:
    """A fetch that did not yield a usable payload; carries the reason.

    `answered` is the load-bearing bit: it says the REGISTRY REPLIED and
    "there is no such package", which is a different fact from the registry
    being down. A 404 or a shields "package not found" body refutes a
    popularity claim; a timeout, 5xx or malformed body learns nothing and
    must not overwrite committed evidence (B1). A refuted measurement kept
    forever is the same class of defect as an invented clean bill of health.
    """

    def __init__(self, note: str, answered: bool = False):
        self.note = note
        self.answered = answered


def _note_for(payload) -> str:
    if isinstance(payload, _FetchFailure):
        return payload.note
    return "no response"


def _fetch_json_with_status(url: str, data: bytes | None = None):
    """(payload_or_failure, http_status_string) with bounded retries.

    A failure is a _FetchFailure carrying the reason — it is NEVER turned into
    a zero, a finding, or a popularity verdict by this layer.
    """
    headers = {"User-Agent": USER_AGENT}
    if data is not None:
        headers["Content-Type"] = "application/json"
    last_error = "?"
    for attempt in range(MAX_ATTEMPTS):
        try:
            request = urllib.request.Request(url, data=data, headers=headers)
            with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_S) as resp:
                status = getattr(resp, "status", 200) or 200
                return json.loads(resp.read().decode("utf-8")), str(status)
        except urllib.error.HTTPError as exc:
            last_error = f"HTTP {exc.code} {exc.reason}"
            if exc.code == 404:
                # HTTP 404 IS AN ANSWER ("no such package"), not a transport
                # failure. It must be able to refute a committed popularity
                # claim; only a source that FAILED learns nothing.
                return _FetchFailure(last_error, answered=True), str(exc.code)
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            last_error = str(exc) or exc.__class__.__name__
        if attempt < MAX_ATTEMPTS - 1:
            continue
    return _FetchFailure(last_error), "?"


def _extract_value(ecosystem: str, payload: dict) -> tuple[object, bool]:
    """(value, not_found) from an already shape-validated payload.

    npm: the integer `downloads` field. pypi/nuget: the shields `value`
    string, verbatim — provenance keeps the shape the source stated.
    """
    if ecosystem == "npm":
        value = payload.get("downloads")
        if isinstance(value, int) and not isinstance(value, bool):
            return value, False
        return None, True
    value = payload.get("value")
    if isinstance(value, str) and value.strip():
        return value, False
    return None, True


def _query_popularity(ecosystem: str, name: str):
    """(payload_or_failure, http_status_string). One source per ecosystem."""
    if ecosystem == "npm":
        payload, status = _fetch_json_with_status(NPM_WEEKLY_URL.format(name=name))
    else:
        payload, status = _fetch_json_with_status(
            SHIELDS_URL[ecosystem].format(name=name)
        )
    if isinstance(payload, _FetchFailure):
        return payload, status
    if ecosystem == "npm" and isinstance(payload, dict) \
            and isinstance(payload.get("downloads"), int):
        return payload, status
    if ecosystem in ("pypi", "nuget") and isinstance(payload, dict) \
            and isinstance(payload.get("value"), str):
        value = payload["value"]
        if SHIELDS_NOT_FOUND_RE.search(value):
            # shields answers "no such package" with HTTP 200 and a body, so
            # this answer is only visible here — same fact as a 404.
            return _FetchFailure(f"registry says: {value!r}", answered=True), status
        if _parse_count(value) is None:
            # A 200 that is not a count is NOT a measurement. shields wears
            # this for an upstream rate limit ("rate limited by upstream
            # service" — the exact observation the three states exist for,
            # D-E3). It learned nothing, so it must neither overwrite the
            # committed value nor re-stamp measured_at, which would defeat
            # the staleness gate from outside CI (D-E2).
            return _FetchFailure(f"not a count: {value!r}"), status
        return payload, status
    host = "api.npmjs.org" if ecosystem == "npm" else "img.shields.io"
    return _FetchFailure(f"unrecognised response shape from {host}"), status


def _query_osv(ecosystem: str, name: str, version):
    """(matches_or_None, http_status_string) for one OSV query.

    None means THE QUERY FAILED. [] means OSV answered and there are no
    advisories. Those are different facts and the caller must never conflate
    them: writing the empty answer over a real advisory because the network
    was down is a clean bill of health invented by a connection error.
    """
    body = json.dumps({
        "package": {
            "name": name,
            "ecosystem": OSV_ECOSYSTEM.get(ecosystem, ecosystem),
        },
        "version": version,
    }).encode("utf-8")
    payload, status = _fetch_json_with_status(OSV_QUERY_URL, data=body)
    if isinstance(payload, _FetchFailure) or not isinstance(payload, dict):
        return None, status
    vulns = payload.get("vulns")
    return (vulns if isinstance(vulns, list) else []), status


def _period(ecosystem: str) -> str:
    return {"npm": "week", "pypi": "month", "nuget": "total"}.get(ecosystem, "")


def _state_from_value(ecosystem: str, value, thresholds: dict[str, int]) -> str:
    count = _parse_count(value)
    if count is None:
        return "unverified"
    threshold = thresholds.get(ecosystem)
    if threshold is None:
        return "unverified"
    return "popular" if count >= threshold else "below-threshold"


def refresh_record(obj: dict, thresholds: dict[str, int], today_iso: str,
                   notes: list[str], statuses: list[str]) -> bool:
    """Re-query evidence for one record and mutate `obj` in place.

    Returns True when the record changed and should be rewritten. Statuses
    collects one line per source query, `SOURCE name -> HTTP STATUS`.
    """
    if not isinstance(obj, dict) or obj.get("route") != "package":
        # A self_implemented route has nothing to fetch — that is the point
        # of the route (D-E5).
        return False
    ecosystem = obj.get("ecosystem")
    name = obj.get("name")
    if ecosystem not in POPULARITY_SOURCES or not isinstance(name, str) \
            or not name:
        return False

    pop = _popularity(obj)
    if pop is None:
        pop = {}
        chosen = obj.get("chosen")
        if not isinstance(chosen, dict):
            obj["chosen"] = {"name": name}
            chosen = obj["chosen"]
        chosen["popularity"] = pop

    source = POPULARITY_SOURCES[ecosystem]
    payload, status = _query_popularity(ecosystem, name)
    statuses.append(f"{source} {name} -> HTTP {status}")

    def _mark_unverified(reason: str) -> None:
        # A source that FAILED is not a measurement. Keep whatever was last
        # actually measured and record only that the re-query failed. Writing
        # an unmeasured result over real evidence invents a clean bill of
        # health from a connection error — and stamping measured_at=today
        # would also defeat the staleness check in check_record (D-E2, D-E3,
        # D-E6).
        if _parse_count(pop.get("value")) is None:
            # Nothing has ever been measured here, so there is no evidence to
            # protect: the record says what it knows, which is that the
            # popularity is unknown. Never a zero, never a finding.
            pop["state"] = "unverified"
            pop.setdefault("source", source)
            pop["value"] = None
            pop["threshold"] = f"{thresholds.get(ecosystem)}/{_period(ecosystem)}"
            pop["measured_at"] = today_iso
        else:
            pop["last_attempt_at"] = today_iso
            notes.append(
                f"deps: {name}: {reason} — kept the last measured value "
                f"({pop.get('value')!r}, measured {pop.get('measured_at')}), "
                f"refusing to guess"
            )
            return
        notes.append(f"deps: {name}: {reason} — recorded unverified, "
                     "refusing to guess")

    def _mark_not_found() -> None:
        # "package not found" IS a registry answer, not a transport failure:
        # the record learned something and may say so. It CLEARS a committed
        # reading — a withdrawn measurement must not be kept as evidence.
        pop["state"] = "unverified"
        pop["source"] = source
        pop["value"] = None
        pop["threshold"] = f"{thresholds.get(ecosystem)}/{_period(ecosystem)}"
        pop["measured_at"] = today_iso
        pop.pop("last_attempt_at", None)
        notes.append(f"deps: {name}: registry says not found — recorded "
                     "unverified, refusing to guess")

    if isinstance(payload, _FetchFailure) or payload is None:
        if isinstance(payload, _FetchFailure) and payload.answered:
            # The registry REPLIED that there is no such package. That refutes
            # a committed reading, so it clears it — a record for a package
            # that was unpublished, yanked, renamed or typo'd must not report
            # `popular` forever on the strength of a withdrawn number.
            _mark_not_found()
        else:
            _mark_unverified(f"registry did not answer with a count: "
                             f"{_note_for(payload)}")
    else:
        value, not_found = _extract_value(ecosystem, payload)
        if not_found:
            _mark_not_found()
        else:
            pop["state"] = _state_from_value(ecosystem, value, thresholds)
            pop["source"] = source
            pop["value"] = value
            pop["threshold"] = f"{thresholds.get(ecosystem)}/{_period(ecosystem)}"
            pop["measured_at"] = today_iso
            pop.pop("last_attempt_at", None)

    # -- advisories (D-E6) ---------------------------------------------------
    chosen = obj.get("chosen")
    version = chosen.get("version") if isinstance(chosen, dict) else None
    matches, adv_status = _query_osv(ecosystem, name, version)
    statuses.append(f"osv {name}@{version} -> HTTP {adv_status}")
    advisories = obj.get("advisories")
    if not isinstance(advisories, dict):
        advisories = {}
        obj["advisories"] = advisories
    advisories["source"] = ADVISORY_SOURCE
    if matches is None:
        # THE QUERY FAILED. Keep the last known matches — the matches list is
        # the only record that an advisory exists, and a bump that was
        # supposed to take a fix must not pass silently just because OSV was
        # unreachable (D-E6).
        advisories["last_attempt_at"] = today_iso
        notes.append(f"deps: {name}@{version}: OSV query failed — keeping the "
                     "last known advisory matches, refusing to guess")
    else:
        advisories["queried_at"] = today_iso
        advisories["matches"] = matches
        advisories.pop("last_attempt_at", None)

    # Query the OLD version too when a `replaces` is named (D-E6): a bump that
    # was supposed to take a fix must not pass silently.
    replaces = _replaces(obj)
    if isinstance(replaces, dict):
        old_name = replaces.get("name") or name
        old_version = replaces.get("version")
        old_matches, old_status = _query_osv(ecosystem, old_name, old_version)
        statuses.append(f"osv {old_name}@{old_version} -> HTTP {old_status}")
        if old_matches is None:
            notes.append(f"deps: {old_name}@{old_version}: OSV query failed — "
                         "keeping the last known replaces matches")
        else:
            advisories["replaces_matches"] = old_matches
    return True


# --- report -------------------------------------------------------------------

def render_record_lines(obj: dict, slug: str,
                        thresholds: dict[str, int] | None = None) -> list[str]:
    """The printed record: advisory first (D-E6), then popularity provenance,
    then route/reason. Deterministic: no clocks, no dict-order luck.

    The rendered verdict is RE-DERIVED from the raw value under the CURRENT
    manifest threshold (`thresholds`): the stored `state` is the intake's
    claim, the re-derivation is the policy check. When `thresholds` is None
    (offline rendering without policy context) the stored state is shown as
    the record states it.
    """
    lines = [f"record: {slug}"]
    if not isinstance(obj, dict):
        return lines
    matches = _advisory_matches(obj)
    advisories = obj.get("advisories")
    if matches:
        lines.append(
            f"  GATE:deps:advisory-match:{DEPS_DIR}/{slug}.json:0: "
            f"{obj.get('name', '?')}: OSV advisory match — "
            f"POPULARITY IS NOT SAFETY"
        )
        for m in matches:
            if isinstance(m, dict):
                lines.append(
                    f"    advisory: {m.get('id', '?')} {m.get('summary', '')}"
                )
            else:
                lines.append(f"    advisory: {m}")
    replaces = _replaces(obj)
    if isinstance(replaces, dict) and isinstance(advisories, dict) \
            and advisories.get("replaces_matches"):
        lines.append(
            f"  GATE:deps:advisory-match:{DEPS_DIR}/{slug}.json:0: replaced "
            f"version {replaces.get('name', '?')}@"
            f"{replaces.get('version', '?')} also matches — the bump did not "
            f"take the fix"
        )
    route = obj.get("route")
    pop = _popularity(obj)
    if route == "package" and pop is not None:
        value = pop.get("value")
        count = _parse_count(value)
        if count is None:
            # An unknown is never rendered as a zero (D-E3): the count is
            # named as absent, in words, with the provenance beside it.
            lines.append(
                f"  popularity: unverified — no trustworthy count "
                f"(source: {pop.get('source', 'unspecified')}; "
                f"threshold: {pop.get('threshold', 'unspecified')}; "
                f"measured_at: {pop.get('measured_at', 'unspecified')})"
            )
        else:
            if thresholds is not None and obj.get("ecosystem") in thresholds:
                ecosystem = obj["ecosystem"]
                threshold = thresholds.get(ecosystem)
                if threshold is not None:
                    state = "popular" if count >= threshold \
                        else "below-threshold"
                else:
                    state = "unverified"
            else:
                stored = pop.get("state")
                state = stored if stored in ("popular", "below-threshold") \
                    else "unverified"
            lines.append(
                f"  popularity: {state} — {value} "
                f"(source: {pop.get('source', 'unspecified')}; "
                f"raw: {value}; threshold: "
                f"{pop.get('threshold', 'unspecified')}; "
                f"measured_at: {pop.get('measured_at', 'unspecified')})"
            )
            if state == "popular":
                lines.append(f"    note: {POLICY_LINE}")
            elif state == "below-threshold":
                lines.append(
                    f"    note: below threshold routes to janne — a fact, "
                    f"not a violation ({POLICY_LINE})"
                )
    elif route == "self_implemented":
        lines.append("  popularity: none required (route self_implemented)")
    reason = obj.get("reason")
    if isinstance(reason, str) and reason.strip():
        lines.append(f"  reason: {reason}")
    decided_by = obj.get("decided_by")
    decided_at = obj.get("decided_at")
    if decided_by or decided_at:
        lines.append(f"  decided: by {decided_by or '?'} at {decided_at or '?'}")
    return lines


# --- entrypoints ---------------------------------------------------------------

def _read_records(deps_dir: Path):
    """(path, obj, load_error) per record file, sorted by filename."""
    for path in sorted(deps_dir.glob("*.json"), key=lambda p: p.name):
        try:
            obj = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            yield path, None, f"record is not valid JSON: {exc}"
        else:
            yield path, obj, None


def _collect(repo_root: Path, manifest, refresh: bool, today: date) -> ScanResult:
    repo_root = Path(repo_root)
    today_iso = today.isoformat()
    thresholds = dict(
        getattr(manifest, "deps_popularity", None) or DEPS_DEFAULT_POPULARITY
    )
    max_age_days = getattr(manifest, "deps_max_age_days", 90)

    deps_dir = repo_root / DEPS_DIR
    lines: list[str] = []
    notes: list[str] = []
    findings: list[Violation] = []
    statuses: list[str] = []
    record_slugs: list[str] = []

    if not deps_dir.is_dir() or not any(deps_dir.glob("*.json")):
        lines.append(f"no decision records under {DEPS_DIR}/ — nothing to verify")
        lines.append(
            "(records are written when a dependency route is settled: "
            f"{DEPS_DIR}/<slug>.json)"
        )
        return ScanResult(0, findings, notes, lines, record_slugs)

    verb = "deps scan --refresh" if refresh else "deps scan"
    count = len(list(deps_dir.glob("*.json")))
    lines.append(f"{verb}: {count} record(s) under {DEPS_DIR}/")
    lines.append(f"policy: {POLICY_LINE}; thresholds {thresholds}; "
                 f"max_age_days={max_age_days}")

    for path, obj, load_error in _read_records(deps_dir):
        stem = path.stem
        if load_error is not None:
            _fail(findings, "deps-record-malformed", stem, load_error)
            record_slugs.append(stem)
            lines.append(f"record: {stem}")
            lines.append(
                f"  GATE:deps:deps-record-malformed:{DEPS_DIR}/{stem}.json:0: "
                f"{load_error}"
            )
            continue
        if refresh:
            try:
                changed = refresh_record(
                    obj, thresholds, today_iso, notes, statuses
                )
            except OSError as exc:
                # A socket-level failure inside refresh is UNVERIFIED, never a
                # finding (D-E2). Last-resort net for errors that escape the
                # per-query handlers.
                changed = False
                notes.append(
                    f"deps: {stem}: refresh failed ({exc}); recorded "
                    "unverified — refusing to guess"
                )
            if changed:
                path.write_text(
                    json.dumps(obj, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8",
                )
        slug = check_record(
            obj, stem, thresholds, max_age_days, today, findings, notes
        )
        record_slugs.append(slug)
        lines.extend(render_record_lines(obj, slug, thresholds))

    if refresh:
        lines.append("sources queried:")
        for status_line in statuses:
            lines.append(f"  {status_line}")

    exit_code = 1 if findings else 0
    return ScanResult(exit_code, findings, notes, lines, record_slugs)


def scan_repo(repo_root: Path, manifest, today: date | None = None) -> ScanResult:
    """Offline re-verification of `.hermes/deps/*.json` against current policy.

    Zero network by construction: no socket is opened on this path (D-E2).
    """
    return _collect(repo_root, manifest, refresh=False,
                    today=today or date.today())


def refresh_repo(repo_root: Path, manifest, today: date | None = None) -> ScanResult:
    """`--refresh`: the only network path. Re-queries every package-route
    record, rewrites `.hermes/deps/*.json`, then re-verifies offline."""
    return _collect(repo_root, manifest, refresh=True,
                    today=today or date.today())


def run(repo_root: Path, manifest, refresh: bool = False,
        today: date | None = None) -> ScanResult:
    result = _collect(repo_root, manifest, refresh=refresh,
                      today=today or date.today())
    # D-E7: the command's own report AND the artifact carry the findings.
    # `hpipe check` never reads this artifact; the ladder is untouched.
    # Findings are grouped by FILE PATH — the file is what a reader opens.
    by_record: dict[str, list[str]] = {}
    for v in result.findings:
        by_record.setdefault(v.path, []).append(v.format())
    out_path = Path(repo_root) / ARTIFACT_RELPATH
    out_path.parent.mkdir(parents=True, exist_ok=True)
    # The slugs `check_record` returned can DIFFER from the file stems when a
    # record is malformed, so group by the file stem the finding names and
    # cross-reference on both slug and stem. A finding that names a file no
    # record claims still lands in the artifact — nothing is dropped.
    by_stem: dict[str, list[str]] = {}
    for path_name, formatted in by_record.items():
        stem = Path(path_name).stem
        by_stem.setdefault(stem, []).extend(formatted)
    records = []
    seen_stems: set[str] = set()
    for slug in result.record_slugs:
        findings = by_stem.get(slug, [])
        seen_stems.update(
            s for s in (slug,) if findings
        )
        records.append({"record": slug, "findings": findings})
    for stem, formatted in by_stem.items():
        if stem not in result.record_slugs:
            records.append({"record": stem, "findings": formatted})
    out_path.write_text(json.dumps({
        "exit_code": result.exit_code,
        "refreshed": refresh,
        "records": records,
        "findings": [v.format() for v in result.findings],
        "notes": result.notes,
        "lines": result.lines,
    }, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return result
