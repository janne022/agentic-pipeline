"""`apipe controller record-review --report-file`: a qa-judge report gives head, verdict and defects (#384)."""
from __future__ import annotations

import io
import json
import sqlite3

import pytest

from agentic_pipeline import review_findings as rf
from agentic_pipeline.controller import controller_cli_main
from repair_repo import head
from test_structured_qa_findings import ADVISORY, BLOCKING, REPAIRED, _ctrl


def _report(verdict: str, head_sha: str, findings: list | None, *, blocks: int = 1, summary: str = "x",
            blocking_lines: int | None = None, after: str = "") -> str:
    """A report as the role file asks: one `[blocking]` line per blocking finding that is not repaired-in-qa."""
    if blocking_lines is None:
        blocking_lines = 1 if findings is None else sum(
            1 for f in findings if f["severity"] == "blocking" and f["disposition"] != "repaired-in-qa")
    lines = "".join("- [blocking] src/a.py:33 flag accepted -> the gate never fires\n" for _ in range(blocking_lines))
    text = (f"VERDICT: {verdict}\nHEAD: {head_sha}\nEVIDENCE:\n- acceptance 1 -> ran pytest, 3 passed {summary}\n"
            f"FINDINGS:\n{lines or '- none' + chr(10)}FOLLOW-UPS:\n- none\n")
    if findings is not None:
        for _ in range(blocks):
            text += "\n```json findings\n" + json.dumps(findings, indent=2) + "\n```\n"
    return text + after


def _dump(db) -> list[str]:
    conn = sqlite3.connect(db)
    try:
        return list(conn.iterdump())
    finally:
        conn.close()


@pytest.fixture
def env(tmp_path):
    ctrl = _ctrl(tmp_path)
    return tmp_path, ctrl, tmp_path / "controller.db", ctrl.get_feature("feature")["head_sha"]


def _run(env, extra, capsys, *, key="k", stdin=None, monkeypatch=None):
    tmp, _, db, _ = env
    if stdin is not None:
        monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(stdin)))
    rc = controller_cli_main(["--db", str(db), "--repo", str(tmp), "record-review", "--feature", "feature",
                              "--reviewer", "reviewer", "--idempotency-key", key, *extra])
    cap = capsys.readouterr()
    return rc, cap.out, cap.err


def _file(tmp, text, name="report.md", raw: bytes | None = None):
    p = tmp / name
    p.write_bytes(raw if raw is not None else text.encode("utf-8"))
    return str(p)


def test_report_with_two_findings_is_recorded_and_listed(env, capsys):
    tmp, ctrl, db, h = env
    f = _file(tmp, _report("REQUEST_CHANGES", h, [BLOCKING, ADVISORY]))
    rc, out, _ = _run(env, ["--report-file", f], capsys)
    assert rc == 0
    assert json.loads(out)["verdict"] == "DEFECTS_FOUND"
    ev = [e for e in ctrl.list_events("feature") if e["event_type"] == "SUBSTANTIVE_DEFECT_RECORDED"]  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    assert ev[-1]["details"]["defects"] == [BLOCKING, ADVISORY]
    from agentic_pipeline import run_trace
    rep = run_trace.build_report(db, "feature")
    assert [e["finding_class"] for e in rep["timeline"] if e["kind"] == "qa_finding"] == [
        "fail-open", "missing-negative-test"]


def test_findings_report_lists_report_findings(env, capsys):
    from agentic_pipeline.cli import main as cli_main
    tmp, _, db, h = env
    rc, _, _ = _run(env, ["--report-file", _file(tmp, _report("REQUEST_CHANGES", h, [BLOCKING, ADVISORY]))], capsys)
    assert rc == 0
    assert cli_main(["findings", "report", "--from-controller", "--db", str(db), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["findings"] == 2


@pytest.mark.parametrize("verdict,mapped,findings", [
    ("APPROVE", "APPROVED", [ADVISORY]),
    ("APPROVE", "APPROVED", [dict(BLOCKING, disposition="repaired-in-qa")]),
    ("REQUEST_CHANGES", "DEFECTS_FOUND", [BLOCKING]),
    ("CANNOT_JUDGE", "INCONCLUSIVE", []),
])
def test_verdict_mapping(env, capsys, verdict, mapped, findings):
    tmp, _, _, h = env
    rc, out, err = _run(env, ["--report-file", _file(tmp, _report(verdict, h, findings))], capsys)
    assert rc == 0, err
    assert json.loads(out)["verdict"] == mapped


def test_crlf_report_file(env, capsys):
    tmp, _, _, h = env
    rc, out, err = _run(env, ["--report-file", _file(tmp, _report("APPROVE", h, [ADVISORY]).replace("\n", "\r\n"))],
                        capsys)
    assert rc == 0, err
    assert json.loads(out)["defects"] == [ADVISORY]


def test_crlf_non_ascii_and_stdin(env, capsys, monkeypatch):
    tmp, _, _, h = env
    body = _report("APPROVE", h, [ADVISORY], summary="Ärende ✓").replace("\n", "\r\n").encode("utf-8")
    rc, out, err = _run(env, ["--report-file", "-"], capsys, stdin=body, monkeypatch=monkeypatch)
    assert rc == 0, err
    assert json.loads(out)["verdict"] == "APPROVED"


def _refused(env, capsys, extra, needle, *, before=None):
    tmp, _, db, _ = env
    snap = _dump(db)
    rc, out, err = _run(env, extra, capsys)
    assert rc == 1 and out == ""
    assert needle in json.loads(err)["error"]["expected_schema"]
    assert _dump(db) == snap


def test_refusals_leave_the_database_unchanged(env, capsys):
    tmp, _, db, h = env
    good = _report("REQUEST_CHANGES", h, [BLOCKING])
    _refused(env, capsys, ["--report-file", _file(tmp, "", raw=b"\xff\xfe\x00bad")], "not UTF-8")
    _refused(env, capsys, ["--report-file", str(tmp / "missing.md")], "cannot read")
    _refused(env, capsys, ["--report-file", _file(tmp, "", raw=b"a" * (1024 * 1024 + 1))], "byte limit")
    _refused(env, capsys, ["--report-file", _file(tmp, "VERDICT: APPROVE\n")], "check-report")
    _refused(env, capsys, ["--report-file", _file(tmp, _report("REQUEST_CHANGES", h, None))], "0 `json findings`")
    _refused(env, capsys, ["--report-file", _file(tmp, _report("REQUEST_CHANGES", h, [BLOCKING], blocks=2))],
             "2 `json findings`")
    _refused(env, capsys, ["--report-file", _file(tmp, _report("APPROVE", h, [BLOCKING]))], "repaired-in-qa")
    _refused(env, capsys, ["--report-file", _file(tmp, _report("REQUEST_CHANGES", h, [ADVISORY], blocking_lines=1))],
             "no blocking")
    _refused(env, capsys, ["--report-file", _file(tmp, good), "--verdict", "APPROVED"], "alone")
    _refused(env, capsys, ["--report-file", _file(tmp, good), "--defects-json", "[]"], "alone")
    _refused(env, capsys, ["--report-file", _file(tmp, good), "--head-sha", "0" * 40], "differs")


def test_head_sha_next_to_report_must_match_and_is_allowed(env, capsys):
    tmp, _, _, h = env
    rc, _, err = _run(env, ["--report-file", _file(tmp, _report("REQUEST_CHANGES", h, [BLOCKING])),
                            "--head-sha", h], capsys)
    assert rc == 0, err


def test_without_report_verdict_and_head_are_required(env, capsys):
    with pytest.raises(SystemExit) as exc:
        _run(env, ["--head-sha", "a" * 40], capsys)
    assert exc.value.code == 2
    assert "--verdict" in capsys.readouterr().err
    with pytest.raises(SystemExit) as exc:
        _run(env, ["--verdict", "APPROVED"], capsys)
    assert exc.value.code == 2
    assert "--head-sha" in capsys.readouterr().err


def test_stale_head_and_existing_rules_still_apply(env, capsys):
    tmp, _, db, _ = env
    snap = _dump(db)
    rc, _, err = _run(env, ["--report-file", _file(tmp, _report("REQUEST_CHANGES", "b" * 40, [BLOCKING]))], capsys)
    assert rc == 1 and json.loads(err)["error"]["code"] == "stale_review_head"
    assert [r for r in _dump(db) if "journal_events" in r and "INSERT" in r] == \
        [r for r in snap if "journal_events" in r and "INSERT" in r]


def test_print_payload_equals_by_hand_and_replay_returns_cached(env, capsys):
    tmp, _, _, h = env
    f = _file(tmp, _report("REQUEST_CHANGES", h, [BLOCKING, ADVISORY]))
    by_hand = ["--head-sha", h, "--verdict", "DEFECTS_FOUND", "--defects-json", json.dumps([BLOCKING, ADVISORY])]
    rc, a, _ = _run(env, ["--report-file", f, "--print-payload"], capsys)
    rc2, b, _ = _run(env, by_hand + ["--print-payload"], capsys)
    assert rc == rc2 == 0 and a == b and a
    rc, first, _ = _run(env, ["--report-file", f], capsys, key="same")
    rc2, again, _ = _run(env, by_hand, capsys, key="same")
    assert rc == rc2 == 0 and first == again


def test_recorded_finding_id_is_citable_in_repair(env, tmp_path):
    from pytest import raises
    from agentic_pipeline.controller import ControllerError
    tmp, ctrl, _, h = env
    rc = controller_cli_main(["--db", str(tmp / "controller.db"), "--repo", str(tmp), "record-review",
                              "--feature", "feature", "--reviewer", "reviewer", "--idempotency-key", "r",
                              "--report-file", _file(tmp, _report("REQUEST_CHANGES", h, [BLOCKING, REPAIRED]))])
    assert rc == 0
    args = dict(old_head_sha=h, new_head_sha=head(tmp / "wt"), repair_diff="fix", affected_paths=["file"])
    with raises(ControllerError) as exc:
        ctrl.record_repair("feature", cited_defects=["F9"], idempotency_key="bad", **args)
    assert exc.value.code == "unknown_repair_defect"
    assert ctrl.record_repair("feature", cited_defects=["F1"], idempotency_key="ok", **args)["cited_defects"] == ["F1"]


def test_report_to_review_returns_findings_unchanged_in_order():
    h = "c" * 40
    got = rf.report_to_review(_report("REQUEST_CHANGES", h, [ADVISORY, BLOCKING]).encode())
    assert got == (h, "DEFECTS_FOUND", [ADVISORY, BLOCKING])


# ---------------------------------------------------------------- argument parsing parity with main (F1, F2)

MAIN_OPTIONS = ["--help", "--feature", "--head-sha", "--verdict", "--reviewer", "--reviewer-role", "--author",
                "--defects-json", "--visual-json", "--review-url", "--expected-revision", "--idempotency-key",
                "--signature-file", "--print-payload"]
_REQUIRED = {"--feature": "feature", "--head-sha": "a" * 40, "--verdict": "APPROVED", "--reviewer": "r",
             "--idempotency-key": "k"}


def _parse(tmp_path, capsys, argv):
    """'parsed' when argparse accepts argv (whatever the command then does, on an empty database), else the
    exit code and stderr of its refusal."""
    try:
        controller_cli_main(["--db", str(tmp_path / "parse.db"), "--repo", str(tmp_path), "record-review", *argv])
    except SystemExit as exc:
        return exc.code, capsys.readouterr().err
    except Exception:  # noqa: BLE001 - past the parser, any outcome means the arguments were accepted
        pass
    capsys.readouterr()
    return "parsed", ""


def _argv_with(option: str, spelled: str) -> list[str]:
    base = {k: v for k, v in _REQUIRED.items() if k != option}
    argv = [x for k, v in base.items() for x in (k, v)]
    if option == "--print-payload":
        return argv + [spelled]
    value = "1" if option == "--expected-revision" else "x"
    return argv + [spelled, value] if option not in _REQUIRED else argv + [spelled, _REQUIRED[option]]


def test_every_abbreviation_behaves_as_on_main(tmp_path, capsys):
    for option in MAIN_OPTIONS[1:]:
        for n in range(3, len(option)):
            prefix = option[:n]
            on_main = prefix in MAIN_OPTIONS or sum(o.startswith(prefix) for o in MAIN_OPTIONS) == 1  # exact or unique prefix
            got, err = _parse(tmp_path, capsys, _argv_with(option, prefix))
            assert (got == "parsed") == on_main, (prefix, got, err)
            assert on_main or got == 2, (prefix, got)
    for argv in (["--rep", "x"], ["--repo", "x"], ["--report", "x"], ["--report-fil", "x"]):
        got, err = _parse(tmp_path, capsys, [x for k, v in _REQUIRED.items() for x in (k, v)] + argv)
        assert got == 2 and "unrecognized arguments" in err, (argv, got, err)
    got, _ = _parse(tmp_path, capsys, [x for k, v in _REQUIRED.items() for x in (k, v)] + ["--report-file", "f"])
    assert got == "parsed"


def test_missing_options_give_the_usage_error_of_main(tmp_path, capsys):
    prog = "apipe controller record-review"
    for given, missing in ((["--head-sha", "a" * 40], "--verdict"), (["--verdict", "APPROVED"], "--head-sha"), ([], "--head-sha, --verdict")):
        argv = ["--feature", "f", "--reviewer", "r", "--idempotency-key", "k", *given]
        code, err = _parse(tmp_path, capsys, argv)
        assert code == 2
        assert err.startswith(f"usage: {prog} ")
        assert err.rstrip().splitlines()[-1] == f"{prog}: error: the following arguments are required: {missing}"
    code, err = _parse(tmp_path, capsys, [])
    assert code == 2 and err.rstrip().splitlines()[-1].endswith(
        "required: --feature, --head-sha, --verdict, --reviewer, --idempotency-key")


# ---------------------------------------------------------------- text and block agree (F3, F4, F5)

def test_text_and_block_must_agree_on_blocking(env, capsys):
    tmp, _, _, h = env
    repaired = dict(BLOCKING, disposition="repaired-in-qa")
    for verdict, findings, lines in (
            ("APPROVE", [ADVISORY], 1),                      # blocking line in the text, none in the block
            ("APPROVE", [repaired], 2),                      # more lines than blocking findings
            ("REQUEST_CHANGES", [BLOCKING], 2),
            ("REQUEST_CHANGES", [BLOCKING, dict(BLOCKING, id="F2")], 1),   # a blocking finding without its line
    ):
        _refused(env, capsys, ["--report-file", _file(tmp, _report(verdict, h, findings, blocking_lines=lines))],
                 "`[blocking]` line")


@pytest.mark.parametrize("verdict,two_findings,lines", [
    ("APPROVE", False, 0), ("APPROVE", False, 1), ("REQUEST_CHANGES", True, 1), ("REQUEST_CHANGES", True, 2)])
def test_text_without_the_line_of_a_repaired_finding_is_accepted(env, capsys, verdict, two_findings, lines):
    tmp, _, _, h = env
    repaired = dict(BLOCKING, disposition="repaired-in-qa", id="F2")
    findings = [BLOCKING, repaired] if two_findings else [repaired]
    rc, _, err = _run(env, ["--report-file", _file(tmp, _report(verdict, h, findings, blocking_lines=lines))], capsys)
    assert rc == 0, err


def test_blocking_marker_case_and_spacing_count(env, capsys):
    tmp, _, _, h = env
    text = _report("APPROVE", h, [ADVISORY], blocking_lines=0).replace("FINDINGS:\n- none", "FINDINGS:\n- [ Blocking ] a.py:1 x")
    _refused(env, capsys, ["--report-file", _file(tmp, text)], "`[blocking]` line")


def test_deeply_nested_and_duplicate_key_blocks_are_refused_normally(env, capsys):
    tmp, _, _, h = env
    deep = _report("CANNOT_JUDGE", h, None, blocking_lines=0) + "\n```json findings\n" + "[" * 100000 + "\n```\n"
    _refused(env, capsys, ["--report-file", _file(tmp, deep)], "nested too deeply")
    dup = _report("APPROVE", h, [ADVISORY]).replace('"id"', '"id": "Z", "id"', 1)
    _refused(env, capsys, ["--report-file", _file(tmp, dup)], "duplicate key")


def test_old_comments_with_such_blocks_count_as_invalid_and_others_are_unchanged():
    ok = "**qa-judge** APPROVE round 1\n\n```json findings\n" + json.dumps([ADVISORY]) + "\n```\n"
    nested = ok.replace(json.dumps([ADVISORY]), "[" * 100000)
    dup = ok.replace('"id"', '"id": "Z", "id"', 1)
    assert rf.parse_comment(ok)["findings_block"] == "present"
    assert rf.parse_comment(nested)["findings_block"] == "invalid"
    assert rf.parse_comment(dup)["findings_block"] == "invalid"


def test_text_after_the_block_has_its_own_message(env, capsys):
    tmp, _, _, h = env
    _refused(env, capsys, ["--report-file", _file(tmp, _report("APPROVE", h, [ADVISORY], after="Thanks, done.\n"))],
             "text after the json findings block")
    _refused(env, capsys, ["--report-file", _file(tmp, _report("APPROVE", h, [ADVISORY]).replace("\n```\n", "\n"))],
             "not closed")
