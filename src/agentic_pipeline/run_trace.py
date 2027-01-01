"""run_trace: per-feature run trace, intervention log and station attribution report (#265 phase 0b).

The trace is a read model over data the controller already keeps (journal events,
spec-verification verdicts, the failure ledger) plus one append-only journal event,
``RUN_TRACE_NOTE``, that a person or an orchestrating session writes with
``apipe run-trace note``. Nothing here writes outside that one event.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import re
import sqlite3
import sys
from bisect import bisect_right
from pathlib import Path
from typing import Any

NOTE_EVENT = "RUN_TRACE_NOTE"  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
KINDS = ("intervention", "defect", "observation")
STATIONS = (
    "spec", "product-direction", "planner-contract", "spec-verification", "worker",
    "milestone-verification", "ci", "qa-review", "release", "gate", "pipeline-tooling",
)
UNKNOWN_STATION = "unknown"
_GATE_RE = re.compile(r"gate:[a-z0-9][a-z0-9_-]{0,63}")
_CODE_RE = re.compile(r"[a-z][a-z0-9_]{1,80}")
DEFAULT_DB = Path(".apipe/artifacts/pipeline-v2/controller.db")

# Every event_type controller.py appends maps to the station that owns the step.
EVENT_STATIONS: dict[str, str] = {
    "FEATURE_CREATED": "spec",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "FEATURE_CARD_UPDATED": "spec",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "FEATURE_DEPENDENCIES_UPDATED": "spec",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "CONTRACT_APPROVED": "planner-contract",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "MODEL_ROUTED": "planner-contract",
    "MODEL_DISPATCH_ROUTED": "planner-contract",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "MILESTONE_SCHEDULED": "worker",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "MILESTONE_LEASE_ACQUIRED": "worker",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "MILESTONE_LEASE_EXPIRED": "worker",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "WORKER_NOTE_RECORDED": "worker",  # g0:allow:secrets #826 public event enum, not a credential
    "FAILURE_DECISION_RESOLVED": "worker",  # g0:allow:secrets #826 public event enum, not a credential
    "MILESTONE_CHECKPOINTED": "worker",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "RUN_EXITED_WITHOUT_TERMINAL": "worker",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "REPAIR_RECORDED": "worker",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "REQUEST_MILESTONE_VERIFICATION": "milestone-verification",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "MILESTONE_VERIFIED": "milestone-verification",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "EVIDENCE_INVALIDATED_BY_MUTATION": "milestone-verification",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "CI_NOTIFICATION_PROCESSED": "ci",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "FINAL_QA_REFUSED": "qa-review",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "FINAL_QA_ELIGIBLE": "qa-review",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "REVIEW_APPROVED": "qa-review",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "REVIEW_INCONCLUSIVE": "qa-review",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "SUBSTANTIVE_DEFECT_RECORDED": "qa-review",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "TARGETED_VERIFICATION_RECORDED": "qa-review",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "TARGETED_VERIFICATION_FAILED": "qa-review",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "LANDING_VERIFIED": "release",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "RELEASE_MERGE_REQUESTED": "release",  # g0:allow:secrets #277 public event enum, not a credential
    "RELEASE_MERGED": "release",  # g0:allow:secrets #277 public event enum, not a credential
    "PRODUCT_DIRECTION_APPROVED": "product-direction",  # g0:allow:secrets #369 public event enum, not a credential
    "TEST_CORRECTION_APPROVED": "spec-verification",  # g0:allow:secrets #279 signed-approval event, not a credential
    "TEST_CORRECTION_REQUESTED": "spec-verification",  # g0:allow:secrets #366 public event enum, not a credential
    "TEST_CORRECTION_REJECTED": "spec-verification",  # g0:allow:secrets #366 public event enum, not a credential
    "RELEASE_UNMERGED_RESOLVED": "release",  # g0:allow:secrets #789 public event enum, not a credential
    "RELEASE_MERGE_REFUSED": "release",  # g0:allow:secrets #277 public event enum, not a credential
    "BLOCKED_EXTERNAL": "pipeline-tooling",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    NOTE_EVENT: "pipeline-tooling",  # replaced by the note's own station
}


# Controller method that refused -> station that owns the step (refusals live in the ``refusals`` table).
REFUSAL_METHOD_STATIONS: dict[str, str] = {
    **dict.fromkeys(("create_feature", "update_feature_card", "set_feature_dependencies"), "spec"),
    **dict.fromkeys(("approve_contract", "resolve_milestone_routing", "record_dispatch_routing"), "planner-contract"),
    "approve_product_direction": "product-direction",
    **dict.fromkeys(("record_spec_verification", "request_test_correction", "approve_test_correction", "reject_test_correction"), "spec-verification"),
    **dict.fromkeys((
        "schedule_next_milestone", "acquire_lease", "expire_leases", "build_session_package", "record_checkpoint",
        "register_owned_resource", "spawn_supervised_process", "recover_interrupted_worker", "record_failed_attempt",
        "plan_retry", "resolve_failure_decision", "record_repair"), "worker"),
    **dict.fromkeys((
        "request_milestone_verification", "verify_milestone_from_worker_claim",
        "run_independent_milestone_verification", "detect_source_or_contract_mutation"), "milestone-verification"),
    **dict.fromkeys(("observe_ci", "process_ci_notification"), "ci"),
    **dict.fromkeys(("request_final_qa", "record_review_verdict", "record_targeted_verification"), "qa-review"),
    **dict.fromkeys(("evaluate_release", "submit_release", "verify_landing", "resolve_unmerged"), "release"),
}


class RunTraceError(ValueError):
    pass


def station_for_event(event_type: str) -> str:
    return EVENT_STATIONS.get(event_type, UNKNOWN_STATION)


def valid_station(value: Any) -> bool:
    return isinstance(value, str) and (value in STATIONS or bool(_GATE_RE.fullmatch(value)))


def base_station(value: str) -> str:
    return "gate" if value.startswith("gate:") else value


def normalize_note(*, kind: str, station: str, reason: str, found_at: str | None = None,
                   ref: str | None = None, code: str | None = None,
                   recorded_by: str = "operator") -> dict[str, Any]:
    """Validate a note and return its canonical, hashable payload."""
    if kind not in KINDS:
        raise RunTraceError(f"kind must be one of {', '.join(KINDS)}: {kind!r}")
    if not valid_station(station):
        raise RunTraceError(f"station must be one of {', '.join(STATIONS)} (gate may be gate:<name>): {station!r}")
    if found_at is not None and not valid_station(found_at):
        raise RunTraceError(f"found-at must be a station: {found_at!r}")
    if not isinstance(reason, str) or not reason.strip():
        raise RunTraceError("reason must be a nonempty string")
    if code is not None and not _CODE_RE.fullmatch(code):
        raise RunTraceError(f"code must be a lowercase refusal code: {code!r}")
    if not isinstance(recorded_by, str) or not recorded_by.strip():
        raise RunTraceError("recorded-by must be a nonempty string")
    return {"kind": kind, "station": station, "found_at": found_at, "reason": reason.strip(),
            "ref": ref.strip() if isinstance(ref, str) and ref.strip() else None, "code": code,
            "recorded_by": recorded_by.strip()}


def default_idempotency_key(feature_id: str, note: dict[str, Any]) -> str:
    """Content-derived key: recording the identical note again is a replay, not a second record.

    Pass an explicit key to record the same words twice on purpose.
    """
    digest = hashlib.sha256(json.dumps([feature_id, note], sort_keys=True).encode()).hexdigest()
    return f"run-trace-note-{digest[:32]}"


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone() is not None


def _json(text: str | None, default: Any) -> Any:
    try:
        return json.loads(text) if text else default
    except (TypeError, ValueError):
        return default


def _snapshot_stage(snapshot: Any) -> str | None:
    if not isinstance(snapshot, dict):
        return None
    stage = snapshot.get("feature_state")
    if stage is None and isinstance(snapshot.get("state"), dict):
        stage = snapshot["state"].get("feature_state")
    return stage if isinstance(stage, str) else None


def _refusal_codes(event_type: str, details: dict[str, Any]) -> list[str]:
    if event_type == "FINAL_QA_REFUSED":  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
        return [str(r) for r in details.get("reasons", []) if isinstance(r, str)]
    return []


def defined_refusal_codes(source: Path | None = None) -> list[str]:
    """Refusal codes written as literal first arguments of ``ControllerError(`` in controller.py and its _controller_*.py modules."""
    if source is not None:
        paths = [source]
    else:
        here = Path(__file__).parent
        paths = [here / "controller.py", *sorted(here.glob("_controller_*.py"))]
    text = "\n".join(p.read_text(encoding="utf-8") for p in paths)
    return sorted(set(re.findall(r'ControllerError\(\s*"([a-z][a-z0-9_]+)"', text)))


def _in_order(entries: list[dict[str, Any]]) -> None:
    """Sort ``entries`` into the order in which things happened, and mark a clock that went back (#860).

    ``entries`` come in with each source in its own order, which is kept. The journal's order is the
    frame: an entry of another table gets a slot, the number of journal entries that come before it.
    A failure attempt with a journal position takes that position; every other row goes by its stamp,
    compared with stamps that never go back (the running maximum of its source).
    """
    last: dict[str, str] = {}
    high: dict[str, str] = {}
    for e in entries:
        source = e["source"]
        if e["at"] < last.get(source, ""):
            e["clock_back"] = True
        last[source] = e["at"]
        high[source] = e["_high"] = max(e["at"], high.get(source, ""))
    journal = [e for e in entries if e["source"] == "journal"]
    seqs = [e["_seq"] for e in journal]
    highs = [e["_high"] for e in journal]
    others = [e for e in entries if e["source"] != "journal"]
    # backwards: a row without a position does not come after a later row of its table that has one
    ceiling: dict[str, int] = {}
    for e in reversed(others):
        limit = ceiling.get(e["source"], len(journal))
        if e["_seq"] is None:
            e["_slot"] = min(bisect_right(highs, e["_high"]), limit)
        else:
            e["_slot"] = bisect_right(seqs, e["_seq"])
            ceiling[e["source"]] = min(e["_slot"], limit)
    floor: dict[str, int] = {}
    for e in others:
        floor[e["source"]] = e["_slot"] = max(e["_slot"], floor.get(e["source"], 0))
    for i, e in enumerate(journal):
        e["_slot"] = i
    # in one slot: the other tables' rows (by stamp), then the journal entry
    entries.sort(key=lambda e: (e["_slot"], e["source"] == "journal", e["_high"], e["_o"]))
    for i, e in enumerate(entries, 1):
        e["n"] = i
        del e["_o"], e["_seq"], e["_high"], e["_slot"]


def feature_trace(conn: sqlite3.Connection, feature_id: str) -> dict[str, Any]:
    """Build one feature's timeline and summary from an open (read-only) connection."""
    entries: list[dict[str, Any]] = []
    order = 0

    def add(at: str, source: str, kind: str, station: str, label: str, seq: int | None = None,
            **extra: Any) -> None:
        nonlocal order
        order += 1
        entries.append({"at": at, "source": source, "kind": kind, "station": station, "label": label,
                        "_o": order, "_seq": seq, **extra})

    stage: str | None = None
    rows = conn.execute("SELECT * FROM journal_events WHERE feature_id = ? ORDER BY seq", (feature_id,)).fetchall()
    for r in rows:
        et = r["event_type"]
        details = _json(r["details_json"], {})
        details = details if isinstance(details, dict) else {}
        if et == NOTE_EVENT:
            kind = details.get("kind", "observation")
            add(r["occurred_at"], "journal", kind, details.get("station") or UNKNOWN_STATION, et, seq=r["seq"],
                reason=details.get("reason"), found_at=details.get("found_at"), ref=details.get("ref"),
                code=details.get("code"), recorded_by=details.get("recorded_by"))
            continue
        station = station_for_event(et)
        new_stage = _snapshot_stage(_json(r["result_snapshot_json"], {}))
        extra: dict[str, Any] = {}
        codes = _refusal_codes(et, details)
        if codes:
            extra["refusal_codes"] = codes
        if et == "CI_NOTIFICATION_PROCESSED" and "ci_state" in details:  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
            extra["ci_state"] = details["ci_state"]
        if et in ("REVIEW_APPROVED", "REVIEW_INCONCLUSIVE", "SUBSTANTIVE_DEFECT_RECORDED"):  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
            extra["verdict"] = et.removeprefix("REVIEW_").removesuffix("_RECORDED")
        add(r["occurred_at"], "journal", "event", station, et, seq=r["seq"], actor=r["actor_role"], **extra)
        if et in QA_FINDING_EVENTS:
            for d in (details.get("defects") if isinstance(details.get("defects"), list) else []):
                if _structured_finding(d):
                    add(r["occurred_at"], "journal", "qa_finding", d["escaped_from"], d["id"], seq=r["seq"],
                        severity=d["severity"], finding_class=d["class"], escaped_from=d["escaped_from"],
                        found_at=d["found_at"], disposition=d["disposition"], reason=d["summary"])
        if new_stage is not None and new_stage != stage:
            add(r["occurred_at"], "journal", "stage", station, f"{stage or '-'} -> {new_stage}", seq=r["seq"])
            stage = new_stage
    if _table_exists(conn, "spec_verifications"):
        for r in conn.execute("SELECT * FROM spec_verifications WHERE feature_id = ? ORDER BY rowid", (feature_id,)):
            add(r["recorded_at"], "spec_verifications", "verdict", "spec-verification", f"spec verification {r['verdict']}",
                verdict=r["verdict"], actor=r["verifier"])
    if _table_exists(conn, "failure_attempts"):
        for r in conn.execute("SELECT * FROM failure_attempts WHERE feature_id = ? ORDER BY attempt_id", (feature_id,)):
            add(r["created_at"], "failure_attempts", "failure_attempt", "worker",
                f"{r['milestone_id']} attempt {r['attempt_no']}",
                seq=r["journal_seq"] if "journal_seq" in r.keys() else None,  # noqa: SIM118 - a sqlite3.Row
                classification=r["classification"],
                decision=r["decision"], actor=r["recorded_by"])
    if _table_exists(conn, "refusals"):
        for r in conn.execute("SELECT * FROM refusals WHERE feature_id = ? ORDER BY refusal_id", (feature_id,)):
            add(r["occurred_at"], "refusals", "refusal", REFUSAL_METHOD_STATIONS.get(r["method"], UNKNOWN_STATION),
                r["code"], refusal_code=r["code"], field_path=r["field_path"], method=r["method"],
                category=r["category"], retryable=bool(r["retryable"]), milestone_id=r["milestone_id"],
                actor=r["actor"])
    _in_order(entries)
    return {"feature_id": feature_id, "timeline": entries, "summary": _summarize(entries)}


QA_FINDING_EVENTS = ("SUBSTANTIVE_DEFECT_RECORDED", "REPAIR_RECORDED")  # g0:allow:secrets docs/pipeline-v2/program.md public event enums, not credentials


def _structured_finding(defect: Any) -> bool:
    from . import review_findings
    return review_findings.is_structured(defect) and not review_findings.validate_finding(defect)


def _bump(table: dict[str, int], key: str, by: int = 1) -> None:
    table[key] = table.get(key, 0) + by


def _summarize(entries: list[dict[str, Any]]) -> dict[str, Any]:
    interventions: dict[str, int] = {}
    escapes: dict[str, int] = {}
    found: dict[str, int] = {}
    found_late = 0
    refusals: dict[str, int] = {}
    controller_refusals: dict[str, int] = {}
    refusals_by_station: dict[str, int] = {}
    failures: dict[str, int] = {}
    unknown: dict[str, int] = {}
    fired: dict[str, int] = {}
    qa_class: dict[str, int] = {}
    qa_escaped: dict[str, int] = {}
    qa_disp: dict[str, int] = {}
    order = {s: i for i, s in enumerate(STATIONS)}
    for e in entries:
        kind = e["kind"]
        if kind == "intervention":
            _bump(interventions, e["station"])
        elif kind == "defect":
            _bump(escapes, e["station"])
            where = e.get("found_at") or "unspecified"
            _bump(found, where)
            if e.get("found_at") and valid_station(e["found_at"]) and valid_station(e["station"]) \
                    and order[base_station(e["found_at"])] > order[base_station(e["station"])]:
                found_late += 1
        elif kind == "qa_finding":
            _bump(qa_class, e["finding_class"])
            _bump(qa_escaped, e["escaped_from"])
            _bump(qa_disp, e["disposition"])
        elif kind == "refusal":
            _bump(controller_refusals, e["refusal_code"])
            _bump(refusals_by_station, e["station"])
        elif kind == "failure_attempt":
            _bump(failures, e["classification"])
        if e["station"] == UNKNOWN_STATION and kind == "event":
            _bump(unknown, e["label"])
        for code in e.get("refusal_codes", []):
            _bump(refusals, code)
        if kind in KINDS and e.get("code"):
            _bump(refusals, e["code"])
        if e["station"].startswith("gate:"):
            _bump(fired, e["station"])
    return {
        "interventions_by_station": dict(sorted(interventions.items())),
        "defects_by_escaping_station": dict(sorted(escapes.items())),
        "defects_by_found_at": dict(sorted(found.items())),
        "defects_found_late": found_late,
        "refusals_by_code": dict(sorted(refusals.items())),
        "controller_refusals_by_code": dict(sorted(controller_refusals.items())),
        "controller_refusals_by_station": dict(sorted(refusals_by_station.items())),
        "failure_attempts_by_classification": dict(sorted(failures.items())),
        "gates_recorded": dict(sorted(fired.items())),
        "unmapped_event_types": dict(sorted(unknown.items())),
        "qa_findings_by_class": dict(sorted(qa_class.items())),
        "qa_findings_by_escaped_from": dict(sorted(qa_escaped.items())),
        "qa_findings_by_disposition": dict(sorted(qa_disp.items())),
    }


def _open(db: Path) -> sqlite3.Connection:
    if not Path(db).is_file():
        raise RunTraceError(f"controller database not found: {db}")
    conn = sqlite3.connect(f"{Path(db).resolve().as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def build_report(db: Path, feature_id: str) -> dict[str, Any]:
    with contextlib.closing(_open(db)) as conn:
        if conn.execute("SELECT 1 FROM features WHERE feature_id = ?", (feature_id,)).fetchone() is None:
            raise RunTraceError(f"feature not found: {feature_id}")
        return feature_trace(conn, feature_id)


def build_aggregate(db: Path, *, source: Path | None = None) -> dict[str, Any]:
    with contextlib.closing(_open(db)) as conn:
        ids = [r[0] for r in conn.execute("SELECT feature_id FROM features ORDER BY feature_id")]
        traces = [feature_trace(conn, f) for f in ids]
        if _table_exists(conn, "refusals"):  # refused before any feature row (e.g. create_feature): count them too
            orphans = conn.execute(
                "SELECT code, method FROM refusals WHERE feature_id IS NULL"
                " OR feature_id NOT IN (SELECT feature_id FROM features)").fetchall()
            if orphans:
                by_code: dict[str, int] = {}
                by_station: dict[str, int] = {}
                for r in orphans:
                    _bump(by_code, r["code"])
                    _bump(by_station, REFUSAL_METHOD_STATIONS.get(r["method"], UNKNOWN_STATION))
                traces.append({"summary": {"controller_refusals_by_code": by_code,
                                           "controller_refusals_by_station": by_station}})
    total: dict[str, Any] = {}
    for t in traces:
        for key, val in t["summary"].items():
            if isinstance(val, dict):
                bucket = total.setdefault(key, {})
                for k, v in val.items():
                    _bump(bucket, k, v)
            else:
                total[key] = total.get(key, 0) + val
    total = {k: (dict(sorted(v.items())) if isinstance(v, dict) else v) for k, v in sorted(total.items())}
    seen = set(total.get("refusals_by_code", {})) | set(total.get("controller_refusals_by_code", {}))
    never = [c for c in defined_refusal_codes(source) if c not in seen]
    return {"features": ids, "summary": total, "refusal_codes_never_recorded": never}


def _fmt_counts(table: dict[str, int]) -> str:
    return ", ".join(f"{k}={v}" for k, v in table.items()) if table else "none"


def _summary_lines(summary: dict[str, Any]) -> list[str]:
    labels = (
        ("interventions_by_station", "interventions by station"),
        ("defects_by_escaping_station", "defects by escaping station"),
        ("defects_by_found_at", "defects by where found"),
        ("refusals_by_code", "refusals by code (QA reasons and notes)"),
        ("controller_refusals_by_code", "controller refusals by code"),
        ("controller_refusals_by_station", "controller refusals by station"),
        ("failure_attempts_by_classification", "failure attempts by classification"),
        ("gates_recorded", "gate results recorded"),
        ("unmapped_event_types", "unmapped event types"),
        ("qa_findings_by_class", "structured QA findings by class"),
        ("qa_findings_by_escaped_from", "structured QA findings by escaped_from"),
        ("qa_findings_by_disposition", "structured QA findings by disposition"),
    )
    lines = [f"  {text}: {_fmt_counts(summary.get(key, {}))}" for key, text in labels]
    lines.insert(3, f"  defects found late: {summary.get('defects_found_late', 0)}")
    return lines


def render_text(report: dict[str, Any]) -> str:
    out = [f"run trace: {report['feature_id']}", "timeline:"]
    for e in report["timeline"]:
        mark = ["clock-back"] if e.get("clock_back") else []
        bits = [f"{e['n']:>3}", e["at"], *mark, f"[{e['station']}]", e["kind"], e["label"]]
        for key in ("actor", "severity", "finding_class", "escaped_from", "disposition", "verdict", "ci_state", "classification", "decision", "found_at", "code", "refusal_code", "method", "ref", "recorded_by"):
            if e.get(key):
                bits.append(f"{key}={e[key]}")
        if e.get("refusal_codes"):
            bits.append("refusals=" + ",".join(e["refusal_codes"]))
        if e.get("reason"):
            bits.append(f"reason={e['reason']}")
        out.append("  " + " ".join(bits))
    out.append("summary:")
    out.extend(_summary_lines(report["summary"]))
    return "\n".join(out)


def render_aggregate_text(agg: dict[str, Any]) -> str:
    out = [f"run trace: all features ({len(agg['features'])}): {', '.join(agg['features']) or 'none'}", "summary:"]
    out.extend(_summary_lines(agg["summary"]))
    never = agg["refusal_codes_never_recorded"]
    fired = agg["summary"].get("controller_refusals_by_code", {})
    out.append(f"  refusal codes that fired: {len(fired)}")
    out.extend(f"    {c}: {n}" for c, n in fired.items())
    out.append(f"  refusal codes defined but never fired in recorded features: {len(never)}")
    out.extend(f"    {c}" for c in never)
    out.append("  note: never fired in recorded features (not proof the rule is dead); refusals are recorded "
               "from the point this table existed, and codes raised with a non-literal first argument are not listed.")
    return "\n".join(out)


def run_trace_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="apipe run-trace")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="path to controller SQLite database")
    sub = parser.add_subparsers(dest="subcommand", required=True)
    p_note = sub.add_parser("note", help="append an intervention, defect or observation to the trace")
    p_note.add_argument("--feature", required=True)
    p_note.add_argument("--kind", required=True, choices=KINDS)
    p_note.add_argument("--station", required=True, help="station that acted, or for a defect should have caught it")
    p_note.add_argument("--reason", required=True)
    p_note.add_argument("--found-at", default=None, help="station where a defect was actually found")
    p_note.add_argument("--ref", default=None, help="PR, commit or URL")
    p_note.add_argument("--code", default=None, help="refusal code observed, if any")
    p_note.add_argument("--recorded-by", default="operator")
    p_note.add_argument("--idempotency-key", default=None,
                        help="default derives from the content; pass one to record identical text twice")
    p_rep = sub.add_parser("report", help="print the run trace and station attribution summary")
    group = p_rep.add_mutually_exclusive_group(required=True)
    group.add_argument("--feature")
    group.add_argument("--all", action="store_true", dest="all_features")
    p_rep.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)
    try:
        if args.subcommand == "note":
            from .controller import Controller, ControllerError
            note = normalize_note(kind=args.kind, station=args.station, reason=args.reason, found_at=args.found_at,
                                  ref=args.ref, code=args.code, recorded_by=args.recorded_by)
            key = args.idempotency_key or default_idempotency_key(args.feature, note)
            try:
                out = Controller(args.db).record_run_trace_note(args.feature, note=note, idempotency_key=key)
            except ControllerError as exc:
                print(json.dumps({"ok": False, "error": exc.to_dict()}, sort_keys=True), file=sys.stderr)
                return 1
            print(json.dumps(out, sort_keys=True))
            return 0
        if args.all_features:
            agg = build_aggregate(args.db)
            print(json.dumps(agg, sort_keys=True, indent=2) if args.as_json else render_aggregate_text(agg))
        else:
            rep = build_report(args.db, args.feature)
            print(json.dumps(rep, sort_keys=True, indent=2) if args.as_json else render_text(rep))
        return 0
    except RunTraceError as exc:
        print(f"apipe run-trace: {exc}", file=sys.stderr)
        return 2
