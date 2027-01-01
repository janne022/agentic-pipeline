"""One reader per source. A reader never writes, and says what it read, what it skipped and why."""
from __future__ import annotations

import contextlib
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from .. import activity_ledger, lease_clock, review_findings, role_names, run_trace
from .events import FIELD_MAX, FILES_MAX, SUMMARY_MAX, Event, Link, ReadResult, clean, digest, timestamp

_PR_REF = re.compile(r"(?:\bPR\s*#?|^#|/pull/)(\d{1,7})\b", re.I)
_SHA_REF = re.compile(r"[0-9a-f]{7,40}")
# the ids the controller makes for runs, leases and reservations, and bare UUIDs (session ids), inside a text or
# a path; an underscore may stand beside one
_OWN_ID = re.compile(r"(?<![0-9a-z])(?:(?:(?:recovered-)?(?:lease|vres|exec|observe)-)?"
                     r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
                     r"|(?:exec|observe)-[0-9a-f]{32})(?![0-9a-z])", re.I)
_REPO_URL = re.compile(r"github\.com/([\w.-]+/[\w.-]+)/(?:pull|issues)/")
# The verdicts a repair answers: a full review, or a failed targeted one (#823).
_DEFECT_VERDICTS = ("SUBSTANTIVE_DEFECT_RECORDED", "TARGETED_VERIFICATION_FAILED")  # g0:allow:secrets docs/pipeline-v2/program.md public event enums, not credentials
_FINDING_EVENTS = (*_DEFECT_VERDICTS, "REVIEW_APPROVED", "REVIEW_INCONCLUSIVE", "REPAIR_RECORDED")  # g0:allow:secrets docs/pipeline-v2/program.md public event enums, not credentials
_WORKER_ROLES = {"backend-worker": "worker", "frontend-worker": "worker"}
_REVIEWER_ROLES = (*role_names.REQUIRED_ROLES, *role_names.OPTIONAL_ROLES, "independent_reviewer", "reviewer")
_SEND_BACK_CATEGORIES = ("ACCEPTANCE_GAP", "SOURCE_DEFECT", "CI_FAILURE", "SECURITY_INCIDENT")

# journal event type -> (kind, key, outcome); an unlisted type is kind "event" with the type as key.
_JOURNAL: dict[str, tuple[str, str, str]] = {
    "FEATURE_CREATED": ("feature", "created", ""),  # g0:allow:secrets docs/pipeline-v2/program.md public event enum
    "FEATURE_CARD_UPDATED": ("feature", "card_updated", ""),  # g0:allow:secrets docs/pipeline-v2/program.md public event enum
    "FEATURE_DEPENDENCIES_UPDATED": ("feature", "dependencies_updated", ""),  # g0:allow:secrets docs/pipeline-v2/program.md public event enum
    "CONTRACT_APPROVED": ("approval", "contract", "passed"),  # g0:allow:secrets docs/pipeline-v2/program.md public event enum
    "PRODUCT_DIRECTION_APPROVED": ("approval", "product_direction", "passed"),  # g0:allow:secrets #369 public event enum
    "MODEL_ROUTED": ("routing", "model", ""),
    "MODEL_DISPATCH_ROUTED": ("routing", "dispatch", ""),  # g0:allow:secrets journal event name
    "MILESTONE_SCHEDULED": ("schedule", "scheduled", ""),  # g0:allow:secrets docs/pipeline-v2/program.md public event enum
    "MILESTONE_LEASE_ACQUIRED": ("attempt", "lease", ""),  # g0:allow:secrets docs/pipeline-v2/program.md public event enum
    "MILESTONE_LEASE_EXPIRED": ("stop", "lease_expired", "stopped"),  # g0:allow:secrets docs/pipeline-v2/program.md public event enum
    "MILESTONE_CHECKPOINTED": ("checkpoint", "checkpoint", ""),  # g0:allow:secrets docs/pipeline-v2/program.md public event enum
    "RUN_EXITED_WITHOUT_TERMINAL": ("stop", "run_exited_without_terminal", "stopped"),  # g0:allow:secrets docs/pipeline-v2/program.md public event enum
    "REPAIR_RECORDED": ("repair", "repair", ""),  # g0:allow:secrets docs/pipeline-v2/program.md public event enum
    "REQUEST_MILESTONE_VERIFICATION": ("verification-request", "requested", ""),  # g0:allow:secrets docs/pipeline-v2/program.md public event enum
    "MILESTONE_VERIFIED": ("verification", "verified", "passed"),  # g0:allow:secrets docs/pipeline-v2/program.md public event enum
    "EVIDENCE_INVALIDATED_BY_MUTATION": ("stop", "evidence_invalidated", "sent-back"),  # g0:allow:secrets docs/pipeline-v2/program.md public event enum
    "CI_NOTIFICATION_PROCESSED": ("ci", "", ""),  # g0:allow:secrets docs/pipeline-v2/program.md public event enum
    "FINAL_QA_REFUSED": ("refusal", "final_qa_refused", "sent-back"),  # g0:allow:secrets docs/pipeline-v2/program.md public event enum
    "FINAL_QA_ELIGIBLE": ("admission", "final_qa", ""),  # g0:allow:secrets docs/pipeline-v2/program.md public event enum
    "REVIEW_APPROVED": ("review", "approved", "passed"),  # g0:allow:secrets docs/pipeline-v2/program.md public event enum
    "REVIEW_INCONCLUSIVE": ("review", "inconclusive", "inconclusive"),  # g0:allow:secrets docs/pipeline-v2/program.md public event enum
    "SUBSTANTIVE_DEFECT_RECORDED": ("review", "defects_found", "sent-back"),  # g0:allow:secrets docs/pipeline-v2/program.md public event enum
    "TARGETED_VERIFICATION_RECORDED": ("review", "targeted_passed", "passed"),  # g0:allow:secrets docs/pipeline-v2/program.md public event enum
    "TARGETED_VERIFICATION_FAILED": ("review", "targeted_failed", "sent-back"),  # g0:allow:secrets docs/pipeline-v2/program.md public event enum
    "LANDING_VERIFIED": ("release", "landing_verified", "passed"),  # g0:allow:secrets docs/pipeline-v2/program.md public event enum
    "RELEASE_MERGE_REQUESTED": ("release", "merge_requested", ""),  # g0:allow:secrets #277 public event enum
    "RELEASE_MERGED": ("release", "merged", "passed"),  # g0:allow:secrets #277 public event enum
    "RELEASE_UNMERGED_RESOLVED": ("release", "unmerged_resolved", ""),  # g0:allow:secrets #789 public event enum
    "RELEASE_MERGE_REFUSED": ("refusal", "release_merge_refused", "sent-back"),  # g0:allow:secrets #277 public event enum
    "BLOCKED_EXTERNAL": ("stop", "blocked_external", "stopped"),  # g0:allow:secrets docs/pipeline-v2/program.md public event enum
    "TEST_CORRECTION_REQUESTED": ("correction", "requested", ""),  # g0:allow:secrets #366 public event enum
    "TEST_CORRECTION_APPROVED": ("correction", "approved", "passed"),  # g0:allow:secrets #279 public event enum
    "TEST_CORRECTION_REJECTED": ("correction", "rejected", "sent-back"),  # g0:allow:secrets #366 public event enum
}
_CI_OUTCOMES = {"SUCCESS": "passed", "FAILED": "sent-back", "CANCELLED": "sent-back"}


def _text(value: Any, limit: int = SUMMARY_MAX) -> str:
    """``clean`` without ids. They go first: a cut through an id would leave a part that no longer reads as one."""
    return clean(None if value is None else _OWN_ID.sub("<id>", str(value)), limit)


def _json(text: Any, default: Any) -> Any:
    try:
        value = json.loads(text)
    except (TypeError, ValueError, RecursionError):
        return default
    return value if isinstance(value, type(default)) else default


def _files(values: Any) -> tuple[str, ...]:
    """Paths (or file:line refs, cut to the path), deduplicated and bounded."""
    out: dict[str, None] = {}
    for value in values if isinstance(values, (list, tuple)) else ():
        path = re.sub(r":\d+(?:[-–]\d+)?$", "", _text(value, FIELD_MAX)).replace("\\", "/")
        if path:
            out[path] = None
    return tuple(out)[:FILES_MAX]


def _pr_number(value: Any) -> int | None:
    return value if type(value) is int and value > 0 else None


def _same_as(finding: Any) -> str:
    """The id of the finding a row says it may repeat."""
    name = clean(finding, FIELD_MAX)
    return f"finding:{name}" if name else ""


def _who(name: Any) -> str:
    """Who reviewed: a pipeline role as recorded, anybody else only as "a person", for names stay in the source."""
    return name if name in _REVIEWER_ROLES else "a person"


def _unit(pr: int | None, repository: str, feature: str) -> str:
    if pr:
        return f"pr:{repository}#{pr}" if repository else f"pr:{pr}"
    return f"feature:{feature}" if feature else ""


def open_read_only(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True, timeout=30.0)
    conn.row_factory = sqlite3.Row
    return conn


# the tables of the controller database that record what a station column or a pattern counts
_TABLES = ("journal_events", "refusals", "failure_attempts", "spec_verifications", "verification_runs")
BAD_ROW = "a journal row that is not as the controller writes it"
_LISTS = ("reasons", "defects", "affected_paths", "cited_defects")


def _details(row: dict) -> dict | None:
    """The details of a journal row; None when they are not the object with lists that the controller writes."""
    text = row.get("details_json")
    if text in (None, ""):
        return {}
    try:
        value = json.loads(text)
    except (TypeError, ValueError, RecursionError):
        return None
    if not isinstance(value, dict):
        return None
    return value if all(isinstance(value.get(name), (list, type(None))) for name in _LISTS) else None


class ControllerReader:
    """The controller database: journal, refusals, failure attempts, spec verdicts, unfinished runs."""

    name = "controller"

    def __init__(self, path: Path, label: str = ""):
        self.path = Path(path)
        self.label = label or str(path)
        self.tag = ""
        self.named = ""  # the database as `--db` gave it: a missing one of those was asked for and not read

    def paths(self) -> list[Path]:
        return [self.path]

    def read(self) -> ReadResult:
        result = ReadResult(self.name, self.label)
        if not self.path.is_file():
            result.status = "missing"
            result.skip("the file does not exist")
            if self.named:
                result.partly.update(_TABLES)
            return result
        try:
            with contextlib.closing(open_read_only(self.path)) as conn:
                conn.execute("BEGIN")  # one snapshot across the tables
                _Controller(conn, result, self).read()
        except sqlite3.Error as exc:
            result = ReadResult(self.name, self.label, status="unreadable", partly=set(_TABLES))
            result.skip(f"sqlite: {clean(exc, FIELD_MAX)}")
        return result


class _Controller:
    """The state of one read."""

    def __init__(self, conn: sqlite3.Connection, result: ReadResult, reader: ControllerReader):
        self.conn, self.result, self.reader = conn, result, reader
        self.tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        self.features: dict[str, dict] = {}
        self.events: dict[str, dict] = {}
        self.links: set[Link] = set()
        self.contracts: dict[tuple, str] = {}
        self.created: dict[str, str] = {}
        self.leases: dict[str, str] = {}
        self.seqs: dict[str, int] = {}  # event id -> journal position
        self.requests: dict[tuple, str] = {}
        self.verified: dict[tuple, str] = {}
        self.reviews: dict[tuple, str] = {}
        self.repairs: dict[tuple, str] = {}
        # (feature, head) -> the findings of the last defect verdict on that head, with the names a repair may cite
        self.answerable: dict[tuple, list[tuple[str, set[str]]]] = {}
        self.unrecorded: set[tuple] = set()  # failed targeted reviews an older version journaled without defects
        self.seen_findings: set[tuple[str, str, str]] = set()
        self.entered: dict[tuple, tuple[str, str]] = {}  # (station, key) -> (event id, time)

    def rows(self, table: str, order: str) -> list[dict]:
        if table not in self.tables:
            self.result.status = "partial"
            self.result.skip(f"the table {table} is absent")
            self.result.partly.add(table)
            return []
        rows = [dict(r) for r in self.conn.execute(f"SELECT * FROM {table} ORDER BY {order}")]
        self.result.count(table, len(rows))
        return rows

    def add(self, event_id: str, feature: str = "", **fields: Any) -> str:
        info = self.features.get(feature, {})
        pr = fields.pop("pr", None) or _pr_number(info.get("pr_number"))
        repository = clean(info.get("repository"), FIELD_MAX)
        where = fields.pop("where", "")
        run = fields.get("run")
        fields["run"] = digest(run) if run else ""  # a run id is not shown; equal runs still read as equal
        for name in ("key", "milestone", "attempt", "commit", "evidence"):
            fields[name] = _text(fields.get(name), FIELD_MAX)
        fields["summary"] = _text(fields.get("summary"))
        fields.setdefault("source", "controller")
        fields["at"] = timestamp(fields.get("at"))
        fields["evidence"] = fields["evidence"] or f"{self.reader.label}: {where or event_id}"
        self.events[event_id] = {"id": event_id, "feature": clean(feature, FIELD_MAX), "pr": pr,
                                 "unit": _unit(pr, repository, clean(feature, FIELD_MAX)), **fields}
        return event_id

    def link(self, src: str | None, kind: str, dst: str | None) -> None:
        if src and dst and src != dst:
            self.links.add(Link(src, kind, dst))

    def time_pair(self, station: str, key: tuple, event_id: str) -> None:
        """Close the open entry of ``key``; the duration goes on the entry event."""
        entry = self.entered.pop((station, *key), None)
        if entry not in self.events or event_id not in self.events:
            return
        start, end = self.events[entry]["at"], self.events[event_id]["at"]
        if start and end and end >= start:
            from datetime import datetime
            seconds = (datetime.fromisoformat(end[:-1]) - datetime.fromisoformat(start[:-1])).total_seconds()
            self.events[entry].update(seconds=seconds, timed=station)

    def enter(self, station: str, key: tuple, event_id: str) -> None:
        self.entered.setdefault((station, *key), event_id)

    def read(self) -> None:
        if "features" in self.tables:
            self.features = {r["feature_id"]: dict(r) for r in self.conn.execute("SELECT * FROM features")}
        else:
            self.result.status = "partial"
            self.result.skip("the table features is absent")
        self.journal_rows()
        self.refusals()
        self.failures()
        self.spec_verdicts()
        self.unfinished()
        self.result.events = [Event(**e) for e in self.events.values()]
        self.result.links = sorted(self.links)

    # ------------------------------------------------------------------ journal

    def journal_rows(self) -> None:
        """Every journal row; one that cannot be read is skipped and named, and leaves nothing behind."""
        rows = self.rows("journal_events", "seq")
        bad = 0
        for row in rows:
            details, before = _details(row), len(self.events)
            try:
                if details is None:
                    bad += 1
                    continue
                self.journal(row, details)
            except (TypeError, ValueError, KeyError, AttributeError, OverflowError):
                bad += 1
                for added in list(self.events)[before:]:
                    del self.events[added]
        if bad:
            self.result.status = "partial"
            self.result.skip(BAD_ROW, bad)
            self.result.partly.add("journal_events")
            if bad == len(rows):
                del self.result.read["journal_events"]  # none was read: its numbers are unknown, not zero

    def journal(self, row: dict, details: dict) -> None:
        event_type = str(row.get("event_type"))
        feature = str(row.get("feature_id") or "")
        milestone = str(row.get("milestone_id") or "")
        head = str(row.get("source_head_sha") or "")
        contract = str(row.get("contract_hash") or "")
        lease = str(row.get("lease_id") or "")
        eid = f"journal:{clean(row.get('event_id') or row.get('seq'), FIELD_MAX)}"
        self.seqs[eid] = row.get("seq")
        base = {"at": row.get("occurred_at"), "milestone": milestone, "run": row.get("run_id"), "commit": head,
                "evidence": details.get("review_url"), "where": f"journal_events seq {row.get('seq')}"}
        if event_type == run_trace.NOTE_EVENT:
            self.note(eid, feature, details, base)
            return
        kind, key, outcome = _JOURNAL.get(event_type, ("event", event_type, ""))
        station = run_trace.station_for_event(event_type)
        summary = event_type
        files: tuple[str, ...] = ()
        if kind == "ci":
            state = str(details.get("ci_state") or "")
            key = state.lower()
            outcome = "ignored" if details.get("ignored") else _CI_OUTCOMES.get(state, "")
            summary = f"CI {state}"
        elif event_type == "FINAL_QA_REFUSED":  # g0:allow:secrets docs/pipeline-v2/program.md public event enum
            reasons = [r for r in details.get("reasons") or [] if isinstance(r, str)]
            key = reasons[0] if reasons else key
            summary = f"final QA refused: {', '.join(reasons)}"
        elif event_type == "REPAIR_RECORDED":  # g0:allow:secrets docs/pipeline-v2/program.md public event enum
            files = _files(details.get("affected_paths"))
            summary = f"repair of {str(details.get('old_head_sha'))[:12]} -> {head[:12]}: {', '.join(files)}"
        elif kind == "review":
            who = details.get("reviewer")
            summary = f"{event_type} by {_who(who)}" if who else event_type
        self.add(eid, feature, station=station, kind=kind, key=key, outcome=outcome, summary=summary, files=files,
                 **base)

        if event_type == "FEATURE_CREATED":  # g0:allow:secrets docs/pipeline-v2/program.md public event enum
            self.created[feature] = eid
            self.enter("planner-contract", (feature,), eid)
        elif event_type == "CONTRACT_APPROVED":  # g0:allow:secrets docs/pipeline-v2/program.md public event enum
            self.contracts[(feature, contract)] = eid
            self.link(eid, "belongs-to", self.created.get(feature))
            self.time_pair("planner-contract", (feature,), eid)
            if feature in self.created:
                self.events[self.created[feature]]["outcome"] = "passed"
        elif event_type == "MILESTONE_LEASE_ACQUIRED":  # g0:allow:secrets docs/pipeline-v2/program.md public event enum
            self.leases[lease] = eid
            self.link(eid, "belongs-to", self.contracts.get((feature, contract)))
            self.enter("worker", (lease,), eid)
        elif kind in ("checkpoint", "stop") and lease in self.leases:
            self.link(eid, "belongs-to", self.leases[lease])
            self.time_pair("worker", (lease,), eid)
        elif event_type == "REQUEST_MILESTONE_VERIFICATION":  # g0:allow:secrets docs/pipeline-v2/program.md public event enum
            self.requests[(feature, milestone, head)] = eid
            self.link(eid, "belongs-to", self.leases.get(lease))
            self.time_pair("worker", (lease,), eid)
            if lease in self.leases:
                self.events[self.leases[lease]].update(outcome="passed", commit=clean(head, FIELD_MAX))
            self.enter("milestone-verification", (feature, milestone), eid)
        elif event_type == "MILESTONE_VERIFIED":  # g0:allow:secrets docs/pipeline-v2/program.md public event enum
            request = self.requests.get((feature, milestone, head))
            self.link(eid, "belongs-to", request or self.contracts.get((feature, contract)))
            self.verified[(feature, head)] = eid
            self.time_pair("milestone-verification", (feature, milestone), eid)
        elif kind == "ci" and outcome != "ignored":
            if key in ("success", "failed", "cancelled"):
                self.time_pair("ci", (feature, head), eid)
            else:
                self.enter("ci", (feature, head), eid)
            self.link(self.repairs.get((feature, head)), "followed-by", eid)
        elif event_type == "FINAL_QA_ELIGIBLE":  # g0:allow:secrets docs/pipeline-v2/program.md public event enum
            self.enter("qa-review", (feature, head), eid)
        elif kind == "review":
            self.time_pair("qa-review", (feature, head), eid)
            # the review looked at this commit: what verified it is where the defect was built
            self.link(eid, "found-in", self.verified.get((feature, head)))
            self.link(self.verified.get((feature, head)), "followed-by", eid)
            self.link(self.repairs.get((feature, head)), "followed-by", eid)
            self.reviews[(feature, head)] = eid
        elif event_type == "RELEASE_MERGE_REQUESTED":  # g0:allow:secrets #277 public event enum
            self.enter("release", (feature,), eid)
        elif kind == "release" and details.get("submitted_by_controller") is not False:  # #855: by hand
            self.time_pair("release", (feature,), eid)
        elif event_type == "REPAIR_RECORDED":  # g0:allow:secrets docs/pipeline-v2/program.md public event enum
            self.repair(eid, feature, details)
        if event_type in _DEFECT_VERDICTS:
            self.answerable[(feature, head)] = []
            if "defects" not in details:
                self.unrecorded.add((feature, head))
        if event_type in _FINDING_EVENTS:
            self.findings(eid, feature, event_type, details, base)

    def repair(self, eid: str, feature: str, details: dict) -> None:
        old, new = str(details.get("old_head_sha") or ""), str(details.get("new_head_sha") or "")
        self.repairs[(feature, new)] = eid
        self.link(self.reviews.get((feature, old)), "followed-by", eid)
        cited = self.cited(details)
        for finding, names in self.answerable.get((feature, old), []):
            if names & cited:  # only a repair that names a finding of the verdict it answers repairs it
                self.link(finding, "repaired-by", eid)

    @staticmethod
    def cited(details: dict) -> set[str]:
        values = details.get("cited_defects")
        return {c.strip() for c in values if isinstance(c, str)} if isinstance(values, list) else set()

    def findings(self, parent: str, feature: str, event_type: str, details: dict, base: dict) -> None:
        defects = details.get("defects")
        repair = event_type == "REPAIR_RECORDED"  # g0:allow:secrets docs/pipeline-v2/program.md public event enum
        old = (feature, str(details.get("old_head_sha") or ""))
        head = (feature, str(base["commit"] or ""))
        for number, defect in enumerate(defects if isinstance(defects, list) else [], 1):
            structured = review_findings.is_structured(defect) and not review_findings.validate_finding(defect)
            record = defect if isinstance(defect, dict) else {}
            text = record.get("summary") or record.get("description") or (defect if isinstance(defect, str) else "")
            name = str(record.get("id") or record.get("defect_id") or "")
            # a repair carries what was repaired in QA, or the defects an older failed targeted review did not record
            legacy = repair and old in self.unrecorded
            if repair and not legacy and (not structured or (feature, name, str(text)) in self.seen_findings):
                continue
            self.seen_findings.add((feature, name, str(text)))
            names = {str(v).strip() for v in (name, text, record.get("defect_id"), record.get("description")) if v}
            fields = {"station": "unknown", "key": "unclassified", "severity": "", "found_at": "qa-review",
                      "attribution": "derived", "files": ()}
            if structured:
                fields.update(station=defect["escaped_from"], key=defect["class"], severity=defect["severity"],
                              found_at=defect["found_at"], attribution="reviewer", files=_files(defect["evidence"]),
                              outcome=defect["disposition"])
            eid = self.add(f"{parent}/{number}", feature, kind="finding", summary=f"{name}: {text}" if name else text,
                           **{**base, **fields})
            self.link(eid, "belongs-to", parent)
            if not repair:
                self.link(eid, "found-in", parent)
                if head in self.answerable and event_type in _DEFECT_VERDICTS:
                    self.answerable[head].append((eid, names))
                continue
            if legacy:
                self.link(eid, "found-in", self.reviews.get(old))
            if (legacy and names & self.cited(details)) or fields.get("outcome") == "repaired-in-qa":
                self.link(eid, "repaired-by", parent)

    def note(self, eid: str, feature: str, details: dict, base: dict) -> None:
        recorded = str(details.get("kind") or "observation")
        ref = _text(details.get("ref"), FIELD_MAX)
        pr = _PR_REF.search(ref)
        kind = {"defect": "finding", "intervention": "intervention"}.get(recorded, "note")
        station = str(details.get("station") or "")
        where = str(details.get("found_at") or "")
        base = {**base, "commit": ref if _SHA_REF.fullmatch(ref) else "", "evidence": ref}
        self.add(eid, feature, station=station if run_trace.valid_station(station) else "unknown", kind=kind,
                 key=details.get("code") or ("unclassified" if kind == "finding" else recorded),
                 found_at=where if kind == "finding" and run_trace.valid_station(where) else "",
                 summary=details.get("reason"), attribution="person", pr=int(pr.group(1)) if pr else None, **base)

    # ------------------------------------------------------------------ side tables

    def _id(self, prefix: str, number: Any) -> str:
        return f"{prefix}:{number}{self.reader.tag}"

    def refusals(self) -> None:
        for row in self.rows("refusals", "refusal_id"):
            category = str(row.get("category") or "")
            eid = self.add(self._id("refusal", row.get("refusal_id")), str(row.get("feature_id") or ""),
                     at=row.get("occurred_at"), where=f"refusals refusal_id {row.get('refusal_id')}",
                     station=run_trace.REFUSAL_METHOD_STATIONS.get(row.get("method"), run_trace.UNKNOWN_STATION),
                     kind="refusal", key=row.get("code"), milestone=row.get("milestone_id"),
                     outcome="sent-back" if category in _SEND_BACK_CATEGORIES else "refused",
                     summary=f"{row.get('method')} refused at {row.get('field_path')} [{category}]")
            self.link(eid, "belongs-to", self.created.get(str(row.get("feature_id") or "")))

    def failures(self) -> None:
        attempts: list[tuple[str, str, str, str, int | None]] = []
        for row in self.rows("failure_attempts", "attempt_id"):
            feature, milestone = str(row.get("feature_id") or ""), str(row.get("milestone_id") or "")
            ids = [_text(i, FIELD_MAX) for i in _json(row.get("failing_ids_json"), [])]
            eid = self.add(self._id("attempt", row.get("attempt_id")), feature, at=row.get("created_at"),
                           where=f"failure_attempts attempt_id {row.get('attempt_id')}",
                           station="worker", kind="failure", key=row.get("classification"), milestone=milestone,
                           attempt=row.get("attempt_no"), commit=row.get("head_sha"),
                           outcome="sent-back" if row.get("classification") == "product" else "stopped",
                           summary=f"attempt {row.get('attempt_no')} -> {row.get('decision')}; failing: {', '.join(ids)}")
            # the request for the same head is what failed; without one, the contract it was under
            self.link(eid, "belongs-to", self.requests.get((feature, milestone, str(row.get("head_sha") or "")))
                      or self.contracts.get((feature, str(row.get("contract_hash") or ""))))
            attempts.append((eid, feature, milestone, self.events[eid]["at"], row.get("journal_seq")))
        leases = sorted((e["at"], e["id"], e["feature"], e["milestone"]) for e in self.events.values()
                        if e["kind"] == "attempt")
        for eid, feature, milestone, at, after in attempts:
            mine = [(t, i) for t, i, f, m in leases if (f, m) == (feature, milestone)]
            if after is None:  # recorded before the position was stored: by stamps
                following = next((i for t, i in mine if t >= at), None)
            else:  # the journal decides, not the clock (#860)
                later = [(self.seqs[i], i) for _, i in mine if self.seqs[i] > after]
                following = min(later)[1] if later else None
            self.link(eid, "followed-by", following)

    def spec_verdicts(self) -> None:
        for position, row in enumerate(self.rows("spec_verifications", "rowid"), 1):
            feature = str(row.get("feature_id") or "")
            verdict = str(row.get("verdict") or "")
            number = sum(1 for e in self.events if e.startswith(f"spec:{feature}:")) + 1
            eid = self.add(self._id(f"spec:{feature}", number), feature, at=row.get("recorded_at"),
                           where=f"spec_verifications row {position} by rowid",
                           station="spec-verification", kind="verification", key=verdict.lower(),
                           outcome="passed" if verdict == "ACCEPTED" else "sent-back",
                           summary=f"spec verification {verdict}"
                           + (f" by {_who(row['verifier'])}" if row.get("verifier") else ""))
            self.link(eid, "belongs-to", self.contracts.get((feature, str(row.get("contract_hash") or ""))))

    def unfinished(self) -> None:
        reading = lease_clock.read()
        for position, row in enumerate(self.rows("verification_runs", "reservation_id"), 1):
            ends = self.reservation_end(row.get("reservation_id"), reading)
            summary = "a verification was started and is not recorded as finished"
            if ends is None:
                kind, key, outcome = "verification", "verification_not_finished", ""
                summary += "; whether it still runs cannot be told"
            elif ends > reading[0]:  # its reservation is live: it still runs, which is no stop
                kind, key, outcome = "verification", "verification_running", ""
                summary = "a verification is running"
                self.result.stale_after = min(self.result.stale_after or ends, ends)
            else:
                kind, key, outcome = "stop", "verification_unfinished", "stopped"
            eid = self.add(self._id("verification-run", digest(row.get("reservation_id"))),
                     str(row.get("feature_id") or ""), where=f"verification_runs row {position} by reservation_id",
                     station="milestone-verification", kind=kind, key=key, milestone=row.get("milestone_id"),
                     outcome=outcome, summary=summary)
            self.link(eid, "belongs-to", self.created.get(str(row.get("feature_id") or "")))

    def reservation_end(self, reservation_id: Any, reading: lease_clock.Reading) -> float | None:
        """When the reservation of a verification run ends, 0 when it has none; None when that cannot be told."""
        if "verification_reservations" not in self.tables:
            return None
        try:
            row = self.conn.execute("SELECT reserved_at, expires_at FROM verification_reservations "
                                    "WHERE reservation_id = ?", (reservation_id,)).fetchone()
            if row is None:
                return 0.0
            if "boot_deadlines" not in self.tables:
                reading = (reading[0], None)
            return lease_clock.ends_at(self.conn, reservation_id, row[0], row[1], reading)
        except (sqlite3.Error, TypeError, ValueError, OverflowError):
            return None


def _skips(result: ReadResult) -> int:
    return sum(result.skipped.values())


def _jsonl(path: Path, result: ReadResult, prefix: str = "") -> list[tuple[int, dict]]:
    """(line number, object) of every readable line; an unreadable one is counted, never fatal."""
    rows: list[tuple[int, dict]] = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").split("\n")
    except OSError as exc:
        result.status = "partial"
        result.skip(f"{prefix}not readable ({type(exc).__name__})")
        return rows
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        parsed = activity_ledger.parse_lines([line])
        if parsed:
            rows.append((number, parsed[0]))
        else:
            result.skip(f"{prefix}a line that is not a JSON object")
    return rows


_FINDING_FILES = ("raw", "manual", "later", "recovered")  # one row shape; the last two may be absent


class FindingsReader:
    """The committed review findings dataset (data/review-findings)."""

    name = "findings"

    def __init__(self, directory: Path, label: str = ""):
        self.directory = Path(directory)
        self.label = label or str(directory)

    def paths(self) -> list[Path]:
        return [self.directory / f"{n}.jsonl" for n in
                ("verdicts", *_FINDING_FILES, "labels", "unparsed", "recovered-unmapped")]

    def _rows(self, name: str, result: ReadResult) -> list[dict]:
        path = self.directory / f"{name}.jsonl"
        if not path.is_file():
            if name in ("verdicts", "raw", "labels"):
                result.status = "partial"
                result.skip(f"{name}.jsonl is absent")
                result.partly.add(f"{name}.jsonl")
            return []
        before = _skips(result)
        rows = [row for _, row in _jsonl(path, result, f"{name}.jsonl: ")]
        if _skips(result) > before:
            result.partly.add(f"{name}.jsonl")
        # `read` names only what was read: a file without one readable line is not an empty file
        if rows or _skips(result) == before:
            result.count(f"{name}.jsonl", len(rows))
        return rows

    def read(self) -> ReadResult:
        result = ReadResult(self.name, self.label)
        if not any(p.is_file() for p in self.paths()):
            result.status = "missing"
            result.skip("no dataset files")
            return result
        verdicts = self._rows("verdicts", result)
        by_file = {name: self._rows(name, result) for name in _FINDING_FILES}
        findings = [row for rows in by_file.values() for row in rows]
        # no finding read, and one of the files unread or the required one absent: the empty ones say nothing
        if not findings and any((n == "raw" or (self.directory / f"{n}.jsonl").is_file())
                                and f"{n}.jsonl" not in result.read for n in _FINDING_FILES):
            for name in _FINDING_FILES:
                result.read.pop(f"{name}.jsonl", None)
        by_hand = {str(row.get("id")) for row in by_file["manual"]}
        labels = {str(x.get("id")): x for x in self._rows("labels", result)}
        unparsed = self._rows("unparsed", result)
        if unparsed:
            result.skip("verdicts whose findings the harvest could not read (unparsed.jsonl)", len(unparsed))
        unmapped = sum(n if type(n := row.get("findings")) is int else 1
                       for row in self._rows("recovered-unmapped", result))
        if unmapped:
            result.skip("findings of reviews that have no pull request (recovered-unmapped.jsonl)", unmapped)
        if any(k.endswith("not a JSON object") for k in result.skipped):
            result.status = "partial"

        repositories: dict[int, str] = {}
        for row in [*verdicts, *findings]:
            match = _REPO_URL.search(str(row.get("url") or ""))
            if match and _pr_number(row.get("pr")):
                repositories.setdefault(row["pr"], match.group(1))

        only = next(iter(set(repositories.values()))) if len(set(repositories.values())) == 1 else ""

        def common(row: dict) -> dict:
            pr = _pr_number(row.get("pr"))
            # a row without a URL (recovered from a session log) is of the dataset's one repository
            return {"source": "findings", "pr": pr, "unit": _unit(pr, repositories.get(pr, only), ""),
                    "evidence": _text(row.get("url"), FIELD_MAX)}

        reviews: dict[str, Event] = {}
        by_pr: dict[int, list[tuple]] = {}
        for row in verdicts:
            verdict = str(row.get("verdict") or "")
            eid = f"review:{clean(row.get('id'), FIELD_MAX)}"
            reviews[str(row.get("id"))] = event = Event(
                id=eid, at=timestamp(row.get("created_at")), station="qa-review", kind="review",
                key=_text(verdict, FIELD_MAX).lower(), outcome="passed" if verdict == "APPROVE" else "sent-back",
                commit=_text(row.get("head"), 40), run=_text(row.get("id"), FIELD_MAX),
                attempt=_text(row.get("ordinal"), 20), attribution="reviewer",
                summary=f"qa verdict {_text(verdict, 40)}, round {_text(row.get('round'), 20)}", **common(row))
            result.events.append(event)
            by_pr.setdefault(event.pr or 0, []).append((event.at, str(row.get("ordinal")).zfill(6), eid))
        for pr, rounds in by_pr.items():
            if pr:
                ordered = [eid for _, _, eid in sorted(rounds)]
                result.links.extend(Link(a, "followed-by", b) for a, b in zip(ordered, ordered[1:], strict=False))

        for row in findings:
            fid = str(row.get("id"))
            review = reviews.get(str(row.get("verdict")))
            structured = row.get("structured") if isinstance(row.get("structured"), dict) else None
            # the labels are one reviewer's reading of the dataset (docs/review-findings.md); manual.jsonl is a person's
            label, who = labels.get(fid), "person" if fid in by_hand else "reviewer"
            if label is None and structured is not None and not review_findings.validate_finding(structured):
                label = review_findings.finding_label(dict(structured, id=fid))
            fields = {"station": "unknown", "key": "unlabelled", "outcome": "", "attribution": "derived",
                      "found_at": "qa-review" if review else ""}
            if label is not None and not review_findings.validate_label(label):
                fields = {"station": _text(label["escaped_from"], FIELD_MAX),
                          "found_at": _text(label["found_at"], FIELD_MAX), "key": label["class"],
                          "outcome": label["disposition"], "attribution": who}
                if label.get("post_merge"):
                    fields["found_at"] = "post-merge"
            refs = row.get("refs") or (structured or {}).get("evidence")
            eid = f"finding:{clean(fid, FIELD_MAX)}"
            result.events.append(Event(
                id=eid, at=review.at if review else timestamp(row.get("reviewed_on")), kind="finding",
                severity=_text(row.get("severity"), 20),
                commit=review.commit if review else _text(row.get("head"), 40),
                run=_text(row.get("verdict"), FIELD_MAX), files=_files(refs), summary=_text(row.get("text")),
                duplicate_of=_same_as(row.get("maybe_posted_as")),
                **fields, **common(row)))
            if review:
                result.links.append(Link(eid, "found-in", review.id))
        return result


_SPAWN_STATIONS = {"planner": "planner-contract", "spec-verifier": "spec-verification", "backend-worker": "worker",
                   "frontend-worker": "worker", "qa-judge": "qa-review"}


class LedgerReader:
    """The activity ledger (.apipe/runs): guard refusals, agent spawns, file edits, tool misuse."""

    name = "ledger"

    def __init__(self, repo: Path, label: str = ".apipe/runs"):
        self.repo = Path(repo)
        self.directory = self.repo / ".apipe" / "runs"
        self.label = label

    def paths(self) -> list[Path]:
        return sorted(self.directory.glob("*.jsonl")) if self.directory.is_dir() else []

    def _relative(self, path: str) -> str:
        """A path below the repository (or one of its worktrees); else the file name alone."""
        text = path.replace("\\", "/")
        root = str(self.repo.resolve()).replace("\\", "/").rstrip("/") + "/"
        if text.lower().startswith(root.lower()):
            return re.sub(r"^\.worktrees/[^/]+/", "", text[len(root):])
        return text.rsplit("/", 1)[-1] if re.match(r"^(?:[A-Za-z]:)?/", text) else text

    def read(self) -> ReadResult:
        result = ReadResult(self.name, self.label)
        files = self.paths()
        if not files:
            result.status = "missing"
            result.skip("no session files")
            return result
        lines, unread = 0, False
        for position, path in enumerate(files, 1):
            result.count("sessions")
            before = _skips(result)
            rows = _jsonl(path, result)
            if _skips(result) > before:
                result.status = "partial"
                result.partly.add("lines")
            unread = unread or (not rows and _skips(result) > before)
            lines += len(rows)
            # a ledger file is named after its session, which is not shown: by hash in ids, by place in evidence
            place = f"{self.label}: file {position} of {len(files)} in name order"
            for number, row in rows:
                self._entry(result, path.stem, place, number, row)
        if lines or not unread:
            result.count("lines", lines)
        return result

    def _entry(self, result: ReadResult, session: str, place: str, number: int, row: dict) -> None:
        actor = _text(row.get("actor"), 60)

        def add(suffix: str, **fields: Any) -> None:
            fields["key"] = _text(fields.get("key"), FIELD_MAX)
            fields["summary"] = _text(fields.get("summary"))
            result.events.append(Event(
                id=f"ledger:{digest(session, number)}{suffix}", at=timestamp(row.get("ts")), source="ledger",
                run=digest(session), evidence=f"{place}, line {number}", **fields))

        found = False
        if row.get("event") == "guard_refusal":
            add("", station="gate", kind="refusal", key=row.get("rule_id") or "other", outcome="refused",
                summary=f"guard refused {actor}: {row.get('shape')}")
            return
        if isinstance(row.get("spawn"), str):
            found = True
            add("", station=_SPAWN_STATIONS.get(row["spawn"], "unknown"), kind="spawn", key=row["spawn"],
                summary=f"{actor} spawned {row['spawn']}")
        if row.get("event") != "PreToolUse" and isinstance(row.get("path"), str):
            found = True
            path = self._relative(row["path"])
            add("/edit", station=_WORKER_ROLES.get(actor, "unknown"), kind="edit", key=row.get("tool"), files=_files([path]),
                summary=f"{actor} {row.get('tool')} {path}")
        for category in row.get("misuse") if isinstance(row.get("misuse"), list) else []:
            found = True
            add(f"/{_text(category, 40)}", station="unknown", kind="misuse", key=category,
                summary=f"{actor}: {category}")
        if not found:
            result.skip("a tool call with nothing to analyse (see `apipe report usage`)")
