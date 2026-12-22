"""Every ``gh`` call of a run has a timeout (#771).

The child processes here are local Python scripts that stand in for ``gh``; nothing reaches the network.
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from agentic_pipeline import belt_claude, ci_verdict, gh_run, mergeauth, mergedecide, mergerepo, mergereview
from agentic_pipeline import portable_ci

SRC = Path(__file__).resolve().parents[1] / "src" / "agentic_pipeline"
SHA = "a" * 40

# ------------------------------------------------------------------ the call-site inventory

#: Every place under src/ that builds a ``gh`` command: (file, function) -> the calls that receive it.
SITES = {
    ("belt.py", "check_gh"): {"run"},
    ("belt_claude.py", "_pr_for"): {"_read_gh"},
    ("belt_claude.py", "_repo_name"): {"_read_gh"},
    ("dev_mcp.py", "_gh_json"): {"_run"},
    ("dev_mcp.py", "_ci_failure"): {"_run"},
    ("guard_plugin.py", "_pr_base_branch"): {"subprocess.run"},
    ("handoff.py", "collect"): {"_gh_list"},
    ("labels.py", "_default_gh"): {"subprocess.run"},
    ("mergeauth.py", "gh_api"): {"_run_gh"},
    ("mergeauth.py", "pr_mergeability"): {"_run_gh"},
    ("mergeauth.py", "pr_base_branch"): {"_run_gh"},
    ("mergeauth.py", "_gh_api_pages"): {"_run_gh"},
    ("mergeauth.py", "_no_classic_rules"): {"_run_gh"},
    ("mergeauth.py", "merge_sha_after_rebase"): {"_run_gh"},
    ("mergedecide.py", "_check_pr_body"): {"gh_run.run"},
    ("mergedecide.py", "merge_exec"): {"gh_run.run"},
    ("mergerepo.py", "_gh"): {"gh_run.run"},
    ("mergereview.py", "pr_author"): {"gh_run.run"},
    ("mergereview.py", "issue_comments"): {"gh_run.run"},
    ("worktrees.py", "_gh_pr"): {"subprocess.run"},
}

#: A receiver that is not itself a timed call -> the (file, function) that has to make the timed one.
WRAPPERS = {
    ("belt.py", "run"): ("belt.py", "_gh_probe"),
    ("belt_claude.py", "_read_gh"): ("belt_claude.py", "default_run"),
    ("dev_mcp.py", "_run"): None,  # the call itself must pass timeout=
    ("handoff.py", "_gh_list"): ("handoff.py", "_default_runner"),
    ("mergeauth.py", "_run_gh"): ("mergeauth.py", "_run_gh"),
}


def _dotted(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return node.attr if base == "self" else f"{base}.{node.attr}"
    return ""


def _timed(call: ast.Call) -> bool:
    name = _dotted(call.func)
    if name == "gh_run.run":
        return True
    return any(k.arg == "timeout" and not (isinstance(k.value, ast.Constant) and k.value.value is None)
               for k in call.keywords)


def _functions(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node


def _is_gh(node: ast.AST, gh_paths: set[str]) -> bool:
    if not isinstance(node, (ast.List, ast.Tuple)) or not node.elts:
        return False
    first = node.elts[0]
    if isinstance(first, ast.Constant):
        return first.value == "gh"
    return isinstance(first, ast.Name) and first.id in gh_paths  # path = shutil.which("gh")


def _sites(source: str) -> dict[str, list[ast.Call | None]]:
    """function name -> the call that receives each ``gh`` command in it (None: no call found)."""
    tree = ast.parse(source)
    found: dict[str, list[ast.Call | None]] = {}
    inner: set[int] = set()
    scopes = [(f.name, f) for f in _functions(tree)] + [("<module>", tree)]
    for name, scope in scopes:
        nodes = list(ast.walk(scope))
        gh_paths = {t.id for n in nodes if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call)
                    and _dotted(n.value.func) == "shutil.which"
                    and [getattr(a, "value", None) for a in n.value.args] == ["gh"]
                    for t in n.targets if isinstance(t, ast.Name)}
        calls = [n for n in nodes if isinstance(n, ast.Call)]
        inner |= {id(side) for n in nodes if isinstance(n, ast.Compare)  # argv == ["gh"] runs nothing
                  for side in (n.left, *n.comparators)}
        for literal in (n for n in nodes if _is_gh(n, gh_paths) and id(n) not in inner):
            inner.add(id(literal))
            names = {t.id for n in nodes if isinstance(n, ast.Assign) and n.value is literal
                     for t in n.targets if isinstance(t, ast.Name)}
            receivers = [c for c in calls
                         if any(a is literal or (isinstance(a, ast.Name) and a.id in names) for a in c.args)
                         # ' '.join(argv) only words an error message
                         and not (isinstance(c.func, ast.Attribute) and isinstance(c.func.value, ast.Constant))]
            found.setdefault(name, []).extend(receivers or [None])
    return found


def _problems(files: dict[str, str], sites: dict, wrappers: dict) -> list[str]:
    problems: list[str] = []
    seen: dict[tuple[str, str], set[str]] = {}
    for rel, source in files.items():
        for func, calls in _sites(source).items():
            for call in calls:
                if call is None:
                    problems.append(f"{rel} ({func}): a gh command is built and no call receives it")
                    continue
                name = _dotted(call.func)
                seen.setdefault((rel, func), set()).add(name)
                if _timed(call):
                    continue
                if wrappers.get((rel, name)) is None:
                    problems.append(f"{rel}:{call.lineno} ({func}): gh call without a timeout ({name})")
    for (rel, name), target in wrappers.items():
        if target is None or target[0] not in files:
            continue
        body = next((f for f in _functions(ast.parse(files[target[0]])) if f.name == target[1]), None)
        if body is None or not any(isinstance(n, ast.Call) and _timed(n) for n in ast.walk(body)):
            problems.append(f"{rel}: wrapper {name} -> {target} makes no timed call")
    for key in sorted(set(seen) | set(sites)):
        if seen.get(key) != sites.get(key):
            problems.append(f"{key}: listed receivers {sites.get(key)}, found {seen.get(key)}")
    return problems


def test_every_gh_call_site_has_a_timeout():
    files = {p.relative_to(SRC).as_posix(): p.read_text(encoding="utf-8") for p in SRC.rglob("*.py")}
    assert _problems(files, SITES, WRAPPERS) == []


@pytest.mark.parametrize("body", [
    'subprocess.run(["gh", "x"])',
    'subprocess.run(["gh", "x"], timeout=None)',
    'argv = ["gh", "x"]\n    subprocess.check_output(argv)',
    'exe = shutil.which("gh")\n    subprocess.run([exe, "x"])',
    'somewrapper(["gh", "x"])',
    'argv = ["gh", "x"]',
])
def test_the_inventory_catches_a_call_without_a_timeout(body):
    source = f"def f():\n    {body}\n"
    assert _problems({"a.py": source}, {}, {})


def test_the_inventory_checks_what_a_wrapper_does():
    source = 'def w(a):\n    subprocess.run(a)\ndef f():\n    w(["gh", "x"])\n'
    problems = _problems({"a.py": source}, {("a.py", "f"): {"w"}}, {("a.py", "w"): ("a.py", "w")})
    assert problems == ["a.py: wrapper w -> ('a.py', 'w') makes no timed call"]


def test_the_default_timeout_is_one_minute():
    assert gh_run.GH_TIMEOUT_SECONDS == 60


# ------------------------------------------------------------------ a gh that never ends

#: Stands in for ``gh``: logs its arguments, then answers or hangs with a child of its own.
FAKE_GH = """
import json, os, subprocess, sys, time
here = os.path.dirname(os.path.abspath(__file__))
args = sys.argv[1:]
with open(os.path.join(here, "calls.log"), "a", encoding="utf-8") as log:
    log.write(json.dumps(args) + "\\n")
answers = json.load(open(os.path.join(here, "answers.json"), encoding="utf-8"))
for key, value in answers.items():
    if key in " ".join(args):
        sys.stdout.buffer.write(value.encode("utf-8"))
        sys.exit(0)
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
with open(os.path.join(here, "pids"), "a", encoding="utf-8") as pids:
    pids.write(f"{os.getpid()}\\n{child.pid}\\n")
sys.stdout.write("x" * 4_000_000)  # more than any pipe buffer holds
sys.stdout.flush()
time.sleep(600)
"""


class FakeGh:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.script = directory / "fake_gh.py"
        self.script.write_text(FAKE_GH, encoding="utf-8")
        self.answer({})

    def answer(self, answers: dict[str, str]) -> None:
        import json

        (self.directory / "answers.json").write_text(json.dumps(answers), encoding="utf-8")

    def calls(self) -> list[list[str]]:
        import json

        log = self.directory / "calls.log"
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []

    def pids(self) -> list[int]:
        return [int(line) for line in (self.directory / "pids").read_text(encoding="utf-8").split()]


def _running(pid: int) -> bool:
    if os.name == "posix":
        try:
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        except FileNotFoundError:
            return False
        return stat.rsplit(")", 1)[1].split()[0] not in {"Z", "X"}  # a zombie has ended
    return belt_claude.pid_alive(pid)


def assert_all_gone(fake: FakeGh) -> None:
    pids = fake.pids()
    assert pids
    deadline = time.monotonic() + 10
    while (left := [pid for pid in pids if _running(pid)]) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert left == []


@pytest.fixture
def fake_gh(tmp_path, monkeypatch):
    fake = FakeGh(tmp_path)
    real = subprocess.Popen

    class Popen(real):
        def __init__(self, args, *rest, **kwargs):
            if isinstance(args, list) and args[:1] == ["gh"]:
                args = [sys.executable, str(fake.script), *args[1:]]
            super().__init__(args, *rest, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", Popen)
    # long enough for the stand-in to start its own child, also on a loaded Windows machine
    monkeypatch.setattr(gh_run, "GH_TIMEOUT_SECONDS", 4)
    return fake


def test_a_hung_gh_and_its_child_are_ended_and_the_full_output_does_not_block(fake_gh):
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        gh_run.run(["gh", "api", "repos/o/r"])
    assert time.monotonic() - started < 30
    assert_all_gone(fake_gh)


def test_large_utf8_output_is_read_whole(fake_gh):
    fake_gh.answer({"api": "Í" * 1_000_000 + "\r\n"})
    done = gh_run.run(["gh", "api", "x"])
    assert (done.returncode, done.stdout) == (0, "Í" * 1_000_000 + "\n")


def test_undecodable_output_is_refused_unless_the_caller_allows_it(fake_gh, tmp_path):
    fake_gh.script.write_text("import sys\nsys.stdout.buffer.write(b'\\xff')\n", encoding="utf-8")
    with pytest.raises(UnicodeDecodeError):
        gh_run.run(["gh", "x"])
    assert gh_run.run(["gh", "x"], errors="replace").stdout == "�"


def test_a_hung_read_is_a_transient_ci_error(fake_gh):
    receipt = ci_verdict.verdict("o/r", 7)
    assert (receipt["state"], receipt["retry_after"], receipt["unrecognised_error"]) == ("transient_error", 60, False)
    assert "gh timed out after 4 s" in receipt["diagnostic"]
    assert len(fake_gh.calls()) == 1  # the belt reads again, not this read
    assert_all_gone(fake_gh)


@pytest.mark.parametrize("read", [
    lambda: mergeauth.gh_api("repos/o/r"),
    lambda: mergeauth.required_checks_for_branch("o/r", "main"),
    lambda: mergerepo.pr_oid("o/r", 7),
    lambda: mergereview.pr_author("o/r", 7),
    lambda: mergereview.issue_comments("o/r", 7),
    lambda: mergedecide._check_pr_body("o/r", 7, SHA),
], ids=["gh_api", "pages", "pr_oid", "pr_author", "comments", "pr_body"])
def test_every_merge_read_names_its_timeout(fake_gh, read):
    with pytest.raises((mergeauth.SourceError, mergerepo.PullNumberError, mergereview.ReviewGhError)) as exc:
        read()
    assert "gh timed out after 4 s" in str(exc.value)
    assert ci_verdict._classify(str(exc.value), "o/r") == "transient_error"
    assert len(fake_gh.calls()) == 1


def test_mergeability_reads_again_after_a_timeout_and_gives_up_with_the_budget(fake_gh):
    with pytest.raises(mergeauth.SourceError, match="never resolved") as exc:
        mergeauth.pr_mergeability("o/r", 7, sleep=lambda _: None, rounds=2)
    assert "gh timed out" in str(exc.value)
    assert len(fake_gh.calls()) == 2


def test_portable_ci_hides_the_repository_name_when_it_classifies(monkeypatch):
    def fail(*_a, **_k):
        raise mergeauth.SourceError("gh pr view 7: GraphQL: o/connection-timeout is disabled")

    monkeypatch.setattr(mergeauth, "gh_api", fail)
    out = portable_ci.observe_ci("o/connection-timeout", 7, head=SHA, base_branch="main", base_sha=SHA)
    assert out["state"] == "unavailable"


# ------------------------------------------------------------------ belt ports


def test_the_implementer_reads_the_pull_request_again_after_a_timeout(fake_gh, tmp_path):
    waits: list[float] = []

    def sleep(seconds):
        waits.append(seconds)
        fake_gh.answer({"pr list": '[{"number": 5, "headRefOid": "%s"}]' % SHA})

    implementer = belt_claude.ClaudeImplementer(None, tmp_path, belt_claude.default_run, sleep=sleep,
                                                clock=time.monotonic, store=None)
    assert implementer._pr_for("b") == (5, SHA)
    assert len(waits) == 1 and len(fake_gh.calls()) == 2


def test_the_merge_port_gives_up_on_a_repository_name_that_always_times_out(fake_gh, tmp_path):
    merge = belt_claude.ClaudeMerge(tmp_path, belt_claude.default_run, None, sleep=lambda _: None)
    with pytest.raises(RuntimeError, match="gh timed out"):
        merge._repo_name()
    assert len(fake_gh.calls()) == belt_claude.GH_READS


@pytest.mark.parametrize("timeouts, decision", [(1, "mergeable"), (9, "blocked")])
def test_the_merge_port_decides_again_when_a_read_timed_out(tmp_path, timeouts, decision):
    calls = []

    def decide(*_a, **_k):
        calls.append(1)
        if len(calls) <= timeouts:
            return {"decision": "blocked", "head_sha": SHA, "conditions": [
                {"name": "c", "met": False, "blocked": True, "evidence": f"unreadable: {gh_run.TIMED_OUT} 60 s"}]}
        return {"decision": "mergeable", "head_sha": SHA, "conditions": []}

    merge = belt_claude.ClaudeMerge(tmp_path, None, decide, repo="o/r", sleep=lambda _: None)
    assert merge.decide(7, SHA)["decision"] == decision
    assert len(calls) == min(timeouts + 1, belt_claude.GH_READS)


def test_the_merge_port_does_not_decide_again_for_another_block(tmp_path):
    calls = []

    def decide(*_a, **_k):
        calls.append(1)
        return {"decision": "blocked", "head_sha": SHA,
                "conditions": [{"name": "c", "met": False, "blocked": True, "evidence": "HTTP 404"}]}

    assert belt_claude.ClaudeMerge(tmp_path, None, decide, repo="o/r").decide(7, SHA)["decision"] == "blocked"
    assert len(calls) == 1


# ------------------------------------------------------------------ a mutating call that times out


@pytest.fixture
def mergeable(monkeypatch):
    """merge_exec up to the merge itself; ``gh pr merge`` and the re-read after it go to the stand-in."""
    verdict = mergedecide.Verdict(pr=7, repo="o/r", head_sha=SHA, decision=mergedecide.MERGEABLE)
    monkeypatch.setattr(mergedecide, "decide", lambda *a, **k: verdict)
    monkeypatch.setattr(mergeauth, "pr_base_branch", lambda *a: "main")
    monkeypatch.setattr(mergerepo, "pr_oid", lambda *a: SHA)
    monkeypatch.setattr(mergedecide, "enforcement_diff_paths", lambda *a, **k: {
        "readable": True, "enforcement_paths": [], "workflow_or_gates": False})
    monkeypatch.setattr(mergedecide, "_pr_changed_paths", lambda *a, **k: ["a.py"])


def _merges(fake: FakeGh) -> int:
    return sum(call[:2] == ["pr", "merge"] for call in fake.calls())


def test_a_merge_that_times_out_is_read_again_and_reported_unknown_not_repeated(fake_gh, mergeable):
    fake_gh.answer({"pr view": '{"state": "OPEN", "mergedAt": null, "mergeCommit": null}'})
    out = mergedecide.merge_exec("o/r", 7, confirm=True, sleep=lambda _: None)
    assert out["ok"] is False and out["result_unknown"] is True
    assert "unknown" in out["refused"] and "gh timed out after 4 s" in out["refused"]
    assert _merges(fake_gh) == 1
    assert any(call[:2] == ["pr", "view"] for call in fake_gh.calls())
    assert_all_gone(fake_gh)


def test_a_merge_that_timed_out_and_shows_as_merged_is_asserted_as_landed(fake_gh, mergeable):
    fake_gh.answer({"pr view": '{"state": "MERGED", "mergedAt": "now", "mergeCommit": {"oid": "%s"}}' % ("b" * 40),
                    "contents": "{}"})
    out = mergedecide.merge_exec("o/r", 7, confirm=True, sleep=lambda _: None)
    assert (out["ok"], out["land_sha"]) == (True, "b" * 40)
    assert "gh timed out" in out["note"]
    assert _merges(fake_gh) == 1


def test_a_landing_check_that_times_out_is_not_reported_as_a_missing_path(fake_gh, mergeable):
    fake_gh.answer({"pr merge": "",
                    "pr view": '{"state": "MERGED", "mergedAt": "now", "mergeCommit": {"oid": "%s"}}' % ("b" * 40)})
    out = mergedecide.merge_exec("o/r", 7, confirm=True, sleep=lambda _: None)
    assert out["ok"] is False and out["land_sha"] == "b" * 40
    assert "could not be checked" in out["refused"] and "unasserted" in out["refused"]
