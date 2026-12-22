"""apipe-dev-mcp: the output parsers and the byte bound, on fixture text.

No test here needs WSL, `gh` or the network: the parsers are pure functions
over captured output, and the tool bodies that shell out are exercised with
`_gh_json`/`_run` replaced by fixtures.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from agentic_pipeline import dev_mcp

PYTEST_OUT = """\
..F.s..E                                                                 [100%]
==================================== ERRORS ====================================
_____________________ ERROR at setup of test_needs_fixture _____________________
file /w/tests/test_b.py, line 3
  def test_needs_fixture(missing):
E       fixture 'missing' not found
=================================== FAILURES ===================================
____________________________ TestThing.test_adds[2] ____________________________

self = <test_a.TestThing object at 0x7f>
x = 2

    def test_adds(self, x):
>       assert x + 1 == 4
E       assert (2 + 1) == 4

tests/test_a.py:9: AssertionError
=========================== short test summary info ============================
FAILED tests/test_a.py::TestThing::test_adds[2] - assert (2 + 1) == 4
ERROR tests/test_b.py::test_needs_fixture
1 failed, 5 passed, 1 skipped, 1 error in 3.21s
"""


def test_parse_pytest_counts_ids_and_tails() -> None:
    parsed = dev_mcp.parse_pytest(PYTEST_OUT, tail_lines=2)
    assert parsed["counts"] == {"failed": 1, "passed": 5, "skipped": 1, "errors": 1}
    assert parsed["summary"] == "1 failed, 5 passed, 1 skipped, 1 error in 3.21s"
    failed, error = parsed["failures"]
    assert failed == {
        "id": "tests/test_a.py::TestThing::test_adds[2]",
        "kind": "failed",
        "message": "assert (2 + 1) == 4",
        "tail": ["E       assert (2 + 1) == 4", "tests/test_a.py:9: AssertionError"],
    }
    assert error["id"] == "tests/test_b.py::test_needs_fixture"
    assert error["kind"] == "error"
    assert error["tail"] == ["  def test_needs_fixture(missing):", "E       fixture 'missing' not found"]


def test_parse_pytest_handles_banner_summary_and_no_summary() -> None:
    banner = "x\n======== 12 passed, 3 warnings in 0.50s ========\n"
    assert dev_mcp.parse_pytest(banner)["counts"] == {"passed": 12, "warnings": 3}
    assert dev_mcp.parse_pytest("no tests ran in 0.01s\n")["summary_found"] is True
    setup_failure = dev_mcp.parse_pytest("error: lockfile needs to be updated\n")
    assert setup_failure == {"summary_found": False, "summary": None, "counts": {}, "failures": []}


GATE_OUT = """\
PASS: secrets
FAIL: g0-laziness
  src/x.py:3: marker comment without an issue reference
  src/y.py:9: pass in except
SKIP: db-guard
  note: no governed database scope
WARN: supply-chain
  WARNING: pyyaml cooldown unknown
"""


def test_parse_gate_output() -> None:
    gates = dev_mcp.parse_gate_output(GATE_OUT)
    assert gates["secrets"] == {"status": "PASS", "findings": []}
    assert gates["g0-laziness"]["findings"] == [
        "src/x.py:3: marker comment without an issue reference", "src/y.py:9: pass in except"]
    assert gates["db-guard"] == {"status": "SKIP", "findings": ["note: no governed database scope"]}
    assert gates["supply-chain"]["status"] == "WARN"


FAILED_LOG = (
    "unit\tRun tests\t2026-11-15T10:00:00.0000000Z ============ short test summary info ============\n"
    "unit\tRun tests\t2026-11-15T10:00:00.1000000Z FAILED tests/test_a.py::test_x - KeyError: 'k'\n"
    "unit\tRun tests\t2026-11-15T10:00:00.2000000Z \x1b[31m1 failed, 9 passed in 4.00s\x1b[0m\n"
    "unit\tRun tests\t2026-11-15T10:00:00.3000000Z ##[error]Process completed with exit code 1.\n"
    "g0-laziness\tGate\t2026-11-15T10:00:01.0000000Z FAIL: g0-laziness\n"
    "g0-laziness\tGate\t2026-11-15T10:00:01.1000000Z   src/x.py:3: marker comment without an issue reference\n"
    "build\tSetup\t﻿2026-11-15T10:00:02.0000000Z something odd happened\n"
)


def test_failed_log_is_split_per_job_and_summarized() -> None:
    jobs = dev_mcp.split_failed_log(FAILED_LOG)
    assert set(jobs) == {"unit", "g0-laziness", "build"}
    unit = dev_mcp.summarize_job_log(jobs["unit"])
    assert unit["pytest"]["counts"] == {"failed": 1, "passed": 9}
    assert unit["pytest"]["failures"][0]["id"] == "tests/test_a.py::test_x"
    assert unit["errors"] == ["Process completed with exit code 1."]
    gate = dev_mcp.summarize_job_log(jobs["g0-laziness"])
    assert gate["gates"]["g0-laziness"]["findings"] == ["src/x.py:3: marker comment without an issue reference"]
    assert dev_mcp.summarize_job_log(jobs["build"]) == {"tail": ["something odd happened"]}


BODY = """\
## Requirements
- [x] not counted

## Acceptance
- [x] `uv run pytest -q tests/test_dev_mcp.py` passes
- [ ] CI unit green
* [X] qa-judge posted

## Decisions
none
"""


def test_acceptance_counts_only_the_acceptance_section() -> None:
    assert dev_mcp.acceptance_counts(BODY) == {"ticked": 2, "unticked": 1, "section_found": True}
    assert dev_mcp.acceptance_counts("no sections")["section_found"] is False


def test_last_verdict_takes_the_newest_and_compares_the_head() -> None:
    items = [
        {"author": {"login": "a"}, "createdAt": "2026-11-15T09:00:00Z",
         "body": "VERDICT: REQUEST_CHANGES\nHEAD: aaaaaaa"},
        {"author": {"login": "b"}, "submittedAt": "2026-11-15T11:00:00Z",
         "body": "**VERDICT: APPROVE**\nHEAD: `abc1234`\n"},
        {"author": {"login": "c"}, "createdAt": "2026-11-15T12:00:00Z", "body": "thanks"},
    ]
    verdict = dev_mcp.last_verdict(items, "abc1234def")
    assert verdict == {"verdict": "APPROVE", "round": None, "head": "abc1234",
                       "head_matches": True, "author": "b", "at": "2026-11-15T11:00:00Z"}
    assert dev_mcp.last_verdict([{"body": "lgtm"}], "abc") is None


def test_last_verdict_parses_heading_comments_across_rounds() -> None:
    items = [
        {"author": {"login": "o"}, "createdAt": "2026-11-16T08:00:00Z",
         "body": "## qa-judge (Sonnet), round 1 (`1111111`): REQUEST_CHANGES\n\n"
                 "FINDINGS:\n- [blocking] x.py:1 bug\n"},
        {"author": {"login": "o"}, "createdAt": "2026-11-16T09:00:00Z",
         "body": "## qa-judge (Sonnet), round 2 (`2673bbd`): APPROVE\n\nEVIDENCE: ok\n\n"
                 "Orchestrator note: posted by the session."},
        {"author": {"login": "o"}, "createdAt": "2026-11-16T10:00:00Z",
         "body": "Asked qa-judge to re-run; VERDICT pending, will post."},
    ]
    verdict = dev_mcp.last_verdict(items, "2673bbdcafe")
    assert verdict["verdict"] == "APPROVE" and verdict["round"] == 2
    assert verdict["head"] == "2673bbd" and verdict["head_matches"] is True
    assert dev_mcp.last_verdict(items, "9999999")["head_matches"] is False
    assert dev_mcp.last_verdict(items[:1], "1111111aa")["verdict"] == "REQUEST_CHANGES"
    assert dev_mcp.last_verdict(items[2:], "1111111aa") is None


_SHA_A = "e7cefd638760"


@pytest.mark.parametrize("body, verdict, head, round_no", [
    # PR 428
    (f"**qa-judge verdict: APPROVE** on head `{_SHA_A}`", "APPROVE", _SHA_A, None),
    ("**qa-judge verdict, round 2: APPROVE** on head `de3557104d7b`",
     "APPROVE", "de3557104d7b", 2),
    # PR 438: prose line plus VERDICT/HEAD lines
    ("qa-judge verdict, round 2, at head `2e007948acee`\n\n"
     "VERDICT: APPROVE\nHEAD: 2e007948acee",
     "APPROVE", "2e007948acee", None),
    # PR 442: sha before the colon, plus a bare VERDICT line
    ("**qa-judge at dcaedd11127d: APPROVE**\n\nVERDICT: APPROVE", "APPROVE", "dcaedd11127d", None),
    # PR 443: round after the sha
    ("**qa-judge verdict: APPROVE** at head `7748d56db66a` (round 2).",
     "APPROVE", "7748d56db66a", 2),
    # PR 446: "at `sha`" without "head"
    ("**qa-judge round 1: REQUEST_CHANGES** at `0b79733e1e38`.",
     "REQUEST_CHANGES", "0b79733e1e38", 1),
    ("**qa-judge round 2: APPROVE** at head `f1c6bc97405e`.",
     "APPROVE", "f1c6bc97405e", 2),
    # PR 449 / 453: bold on the verdict only
    ("qa-judge verdict: **APPROVE** on head `5a57c2cefdaf`.",
     "APPROVE", "5a57c2cefdaf", None),
    ("qa-judge verdict: **APPROVE** on head `6f006fc7633b`.",
     "APPROVE", "6f006fc7633b", None),
    # PR 454 / 455
    ("**qa-judge verdict: APPROVE** on head `662c09eb5d1d`",
     "APPROVE", "662c09eb5d1d", None),
    ("**qa-judge verdict: APPROVE** on head `adf6063aede4`",
     "APPROVE", "adf6063aede4", None),
    # PR 493: round and sha on the line, VERDICT/HEAD below
    ("**qa-judge round 3: APPROVE** at head `93d9a88276b2`\n\n"
     "VERDICT: APPROVE\nHEAD: 93d9a88276b2",
     "APPROVE", "93d9a88276b2", 3),
    # VERDICT line wins over the qa-judge line; round from the line, sha from HEAD:
    ("**qa-judge round 1: APPROVE** at head `1111111`\n\nVERDICT: REQUEST_CHANGES\nHEAD: 2222222",
     "REQUEST_CHANGES", "2222222", 1),
    # HEAD: line fills in when the line has no sha
    ("**qa-judge round 2: APPROVE**\n\nHEAD: 3333333", "APPROVE", "3333333", 2),
])
def test_last_verdict_parses_posted_comment_forms(body, verdict, head, round_no) -> None:
    got = dev_mcp.last_verdict([{"body": body, "createdAt": "2026-11-20T00:00:00Z"}], head)
    assert got is not None
    assert (got["verdict"], got["head"], got["round"]) == (verdict, head, round_no)
    assert got["head_matches"] is True


@pytest.mark.parametrize("body", [
    "I will ask qa-judge to review this: APPROVE pending",
    "qa-judge was run",
    "Asked qa-judge: verdict will follow",
    "> qa-judge round 1: APPROVE at head abc1234",
    "qa-judge: APPROVE this when CI is green",
])
def test_last_verdict_ignores_prose_mentions(body) -> None:
    assert dev_mcp.last_verdict([{"body": body}], "abc1234") is None


@pytest.mark.parametrize("body,head,round_no", [
    ("**qa-judge round 2: APPROVE** at head `abcdefa`", "abcdefa", 2),
    ("qa-judge verdict: APPROVE on head abcdefab", "abcdefab", None),
])
def test_last_verdict_reads_all_letter_shas(body, head, round_no) -> None:
    got = dev_mcp.last_verdict([{"body": body}], head)
    assert got is not None
    assert (got["verdict"], got["head"], got["round"]) == ("APPROVE", head, round_no)


CHECKS = json.loads("""[
  {"name": "unit", "workflow": "pipeline", "bucket": "fail", "state": "FAILURE"},
  {"name": "secrets", "workflow": "pipeline", "bucket": "pass", "state": "SUCCESS"},
  {"name": "e2e", "workflow": "pipeline", "bucket": "pending", "state": "IN_PROGRESS"},
  {"name": "docs", "workflow": "docs", "bucket": "fail", "state": "FAILURE"}
]""")


def test_summarize_checks_splits_required() -> None:
    summary = dev_mcp.summarize_checks(CHECKS, [CHECKS[0]])
    assert summary["required"] == {"buckets": {"fail": 1}, "failing": ["unit"], "pending": []}
    assert summary["other"] == {"buckets": {"pass": 1, "pending": 1, "fail": 1},
                                "failing": ["docs"], "pending": ["e2e"]}


def test_parse_hunk_headers() -> None:
    diff = (
        "diff --git a/src/a.py b/src/a.py\nindex 1..2 100644\n--- a/src/a.py\n+++ b/src/a.py\n"
        "@@ -3 +3,2 @@ def f():\n-x\n+y\n+z\n"
        "diff --git a/new.txt b/new.txt\nnew file mode 100644\n@@ -0,0 +1 @@\n+hi\n"
    )
    assert dev_mcp.parse_hunk_headers(diff) == [
        {"file": "src/a.py", "hunks": ["-3,1 +3,2 def f():"]},
        {"file": "new.txt", "hunks": ["-0,0 +1,1"]},
    ]


def test_bound_payload_cuts_whole_rows_and_reports_them() -> None:
    rows = [{"id": f"tests/test_{i}.py::t", "tail": ["x" * 100] * 3} for i in range(50)]
    out = dev_mcp.bound_payload({"tool": "t", "exit_code": 1, "failures": rows}, ("failures",), 1024)
    encoded = json.dumps(out, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    assert len(encoded) <= 1024
    assert out["truncated"] is True
    assert out["omitted"]["failures"]["rows"] == 50 - len(out["failures"])
    assert out["failures"] == rows[: len(out["failures"])]
    small = dev_mcp.bound_payload({"tool": "t", "failures": rows[:1]}, ("failures",), 4096)
    assert small["truncated"] is False and "omitted" not in small


def test_remote_script_quotes_args_and_keeps_the_ported_steps() -> None:
    script = dev_mcp.remote_pytest_script("wt-1", ["-q", "-k", "a and b", "tests/x.py"], 3000)
    assert script.startswith("rm -rf ~/w/wt-1 && mkdir -p ~/w/wt-1 && cd ~/w/wt-1 && tar xf -")
    assert "git init -q" in script and "commit -qm snapshot" in script
    assert "UV_PYTHON=3.12 uv sync --frozen -q" in script
    assert script.endswith("PYTHONPATH=src timeout 3000 uv run pytest -q -k 'a and b' tests/x.py")
    assert dev_mcp._pytest_args({"args": "tests/x.py"}) == ["-rfE", "-q", "tests/x.py"]
    assert dev_mcp._pytest_args({"args": ["-q", "-rf"]}) == ["-q", "-rf"]


def test_wsl_pytest_refuses_an_unsafe_folder_name(tmp_path: Path) -> None:
    bad = tmp_path / "has space"
    bad.mkdir()
    with pytest.raises(dev_mcp.ToolError, match="not safe"):
        dev_mcp.call_tool("wsl_pytest", {"worktree": str(bad)})


def test_wsl_target_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("APIPE_DEV_WSL_DISTRO", raising=False)  # g0:allow:secrets env var name (false positive)
    monkeypatch.delenv("APIPE_DEV_WSL_USER", raising=False)
    assert (dev_mcp.WSL_DISTRO, dev_mcp.WSL_USER) == ("hermes-runner", "dev")
    assert dev_mcp.wsl_target() == ("hermes-runner", "dev")


def test_wsl_target_env_override_reaches_the_wsl_argv(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("APIPE_DEV_WSL_DISTRO", "my.distro-1")  # g0:allow:secrets env var name (false positive)
    monkeypatch.setenv("APIPE_DEV_WSL_USER", "me_x")
    assert dev_mcp.wsl_target() == ("my.distro-1", "me_x")
    wt = tmp_path / "wt-1"
    wt.mkdir()
    seen: list[list[str]] = []

    class _Slot:
        def release(self) -> None:
            pass

    def fake_run(cmd, **kwargs):
        seen.append(cmd)
        return 0, "1 passed in 0.1s\n", ""

    class _Archive:
        stdout = None

        def wait(self) -> int:
            return 0

    monkeypatch.setattr(dev_mcp.dev_slots, "acquire", lambda *a, **k: (_Slot(), 0, []))
    monkeypatch.setattr(dev_mcp, "_snapshot_tree", lambda *a, **k: "t" * 40)
    monkeypatch.setattr(dev_mcp.subprocess, "Popen", lambda *a, **k: _Archive())
    monkeypatch.setattr(dev_mcp, "_run", fake_run)
    dev_mcp.call_tool("wsl_pytest", {"worktree": str(wt)})
    assert seen[0][:5] == ["wsl", "-d", "my.distro-1", "-u", "me_x"]


@pytest.mark.parametrize("var", ["APIPE_DEV_WSL_DISTRO", "APIPE_DEV_WSL_USER"])  # g0:allow:secrets env var names (false positive)
def test_wsl_target_invalid_value_is_a_tool_error(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, var: str) -> None:
    monkeypatch.setenv(var, "bad name; rm")
    with pytest.raises(dev_mcp.ToolError, match=var):
        dev_mcp.wsl_target()
    wt = tmp_path / "wt-1"
    wt.mkdir()
    with pytest.raises(dev_mcp.ToolError, match=var):
        dev_mcp.call_tool("wsl_pytest", {"worktree": str(wt)})


def test_pr_state_assembles_from_gh_json(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    view = {"number": 7, "state": "OPEN", "url": "u", "headRefName": "feat", "headRefOid": "abc1234f",
            "baseRefName": "main", "mergeable": "MERGEABLE", "mergeStateStatus": "BLOCKED",
            "isDraft": False, "body": BODY, "reviews": [],
            "comments": [{"author": {"login": "o"}, "createdAt": "t", "body": "VERDICT: APPROVE\nHEAD: abc1234f"}]}

    def fake_gh(args, _cwd, _cancel):
        if args[:2] == ["pr", "view"]:
            return view
        return [CHECKS[0]] if "--required" in args else CHECKS

    monkeypatch.setattr(dev_mcp, "_gh_json", fake_gh)
    monkeypatch.setattr(dev_mcp, "_run", lambda *a, **k: (0, "abc1234f\n", ""))
    out = dev_mcp.call_tool("pr_state", {"worktree": str(tmp_path), "pr": "#7"})
    assert out["head_sha"] == "abc1234f" and out["local_head_matches"] is True
    assert out["required_checks"]["failing"] == ["unit"]
    assert out["acceptance"]["unticked"] == 1
    assert out["qa_verdict"]["verdict"] == "APPROVE" and out["qa_verdict"]["head_matches"]
    assert len(json.dumps(out).encode()) <= dev_mcp.DEFAULT_MAX_BYTES


def test_run_gates_reports_findings_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen = {}

    def fake_run(cmd, **kwargs):
        if cmd[0] == "uv":
            seen["env"] = kwargs["env"]
            return 1, GATE_OUT, ""
        return 0, "", ""

    monkeypatch.setattr(dev_mcp, "_run", fake_run)
    out = dev_mcp.call_tool("run_gates", {"worktree": str(tmp_path), "base": "main",
                                          "gates": ["secrets", "g0-laziness", "db-guard", "supply-chain"]})
    assert seen["env"]["APIPE_DIFF_SOURCE"] == "refs/remotes/origin/main...HEAD"
    assert out["passed"] == ["secrets"]
    assert [g["gate"] for g in out["gates"]] == ["g0-laziness", "supply-chain", "db-guard"]
    assert out["gates"][0]["findings"][0].startswith("src/x.py:3")


@pytest.mark.parametrize("is_draft", [True, False])
def test_run_gates_passes_the_prs_draft_state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                              is_draft: bool) -> None:
    seen = {}

    def fake_run(cmd, **kwargs):
        if cmd[0] == "uv":
            event = Path(kwargs["env"]["GITHUB_EVENT_PATH"])
            seen["event"] = json.loads(event.read_text(encoding="utf-8"))
        return 0, "", ""

    monkeypatch.setattr(dev_mcp, "_run", fake_run)
    monkeypatch.setattr(dev_mcp, "_gh_json", lambda *a: {"body": "b", "isDraft": is_draft})
    dev_mcp.call_tool("run_gates", {"worktree": str(tmp_path), "pr": 1, "gates": ["pr-checklist"]})
    assert seen["event"] == {"pull_request": {"body": "b", "draft": is_draft}}


def test_stdio_lists_the_tools() -> None:
    frames = "\n".join(json.dumps(m) for m in (
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    )) + "\n"
    proc = subprocess.run([sys.executable, "-m", "agentic_pipeline.dev_mcp"], input=frames,
                          capture_output=True, text=True, timeout=60)
    init, listing = (json.loads(line) for line in proc.stdout.splitlines())
    assert init["result"]["serverInfo"]["name"] == "apipe-dev-mcp"
    names = {tool["name"] for tool in listing["result"]["tools"]}
    assert names == {"wsl_pytest", "pr_state", "ci_failure", "run_gates", "diff_summary"}
    for tool in listing["result"]["tools"]:
        assert "max_bytes" in tool["inputSchema"]["properties"]


def test_cancellation_poll_keeps_the_end_of_stdin() -> None:
    """stdin closing while a call polls must still end `main()`."""
    import io
    import time

    inbox = dev_mcp._DevInbox(io.StringIO(json.dumps({"jsonrpc": "2.0", "method": "ping", "id": 9}) + "\n"))
    inbox.start()
    deadline = time.monotonic() + 5
    while inbox._frames.qsize() < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert inbox.cancellation(1)() is False
    assert inbox.get() == {"jsonrpc": "2.0", "method": "ping", "id": 9}
    assert inbox.get() is None


def test_stdio_frames_are_utf8_whatever_the_console_code_page() -> None:
    frame = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": "nope—é", "arguments": {}}}
    env = {**__import__("os").environ, "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"}
    proc = subprocess.run([sys.executable, "-m", "agentic_pipeline.dev_mcp"],
                          input=(json.dumps(frame, ensure_ascii=False) + "\n").encode("utf-8"),
                          capture_output=True, env=env, timeout=60)
    reply = json.loads(proc.stdout.decode("utf-8"))
    assert reply["result"]["content"][0]["text"] == "unknown tool: nope—é"
