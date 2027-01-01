"""Every ``gh`` call of a run has a timeout (#771).

The child processes here are local Python scripts that stand in for ``gh``; nothing reaches the network.
"""

from __future__ import annotations

import ast
import os
import signal
import subprocess
import sys
import threading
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
    ("belt_claude.py", "github_review_base"): {"_read_gh"},
    ("ci_events.py", "start_gh"): {"gh_run.follow"},  # the limit: gh's own --timeout, set by follow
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
    ("mergeauth.py", "unmerged_reads"): {"_run_gh"},
    ("mergeauth.py", "pr_merge_state"): {"_run_gh"},
    ("mergeauth.py", "dispatch_workflow"): {"gh_run.run"},
    ("mergedecide.py", "_check_pr_body"): {"gh_run.run"},
    ("mergedecide.py", "merge_exec"): {"gh_run.run"},
    ("mergerepo.py", "_gh"): {"gh_run.run"},
    ("mergereview.py", "pr_author"): {"gh_run.run"},
    ("mergereview.py", "issue_comments"): {"gh_run.run"},
    ("tickets.py", "refuse_held_issue"): {"gh_run.run"},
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
    return _which_gh(first) or (isinstance(first, ast.Name) and first.id in gh_paths)


_SHELLS = {"os.system", "os.popen", "asyncio.create_subprocess_exec", "asyncio.create_subprocess_shell"}


def _says_gh(node: ast.AST) -> bool:
    """A string or f-string whose first word is ``gh``."""
    if isinstance(node, ast.JoinedStr) and node.values:
        node = node.values[0]
    return (isinstance(node, ast.Constant) and isinstance(node.value, str)
            and (node.value == "gh" or node.value.startswith("gh ")))


def _which_gh(node: ast.AST) -> bool:
    return (isinstance(node, ast.Call) and _dotted(node.func) == "shutil.which"
            and [getattr(a, "value", None) for a in node.args] == ["gh"])


def _split_gh(node: ast.AST) -> bool:
    """``"gh pr list".split()`` or ``shlex.split("gh pr list")``."""
    if not isinstance(node, ast.Call):
        return False
    if _dotted(node.func) == "shlex.split":
        return bool(node.args) and _says_gh(node.args[0])
    return isinstance(node.func, ast.Attribute) and node.func.attr == "split" and _says_gh(node.func.value)


def _assigned(nodes: list, matches) -> set[str]:
    return {t.id for n in nodes if isinstance(n, ast.Assign) and matches(n.value)
            for t in n.targets if isinstance(t, ast.Name)}


def _runs_text(call: ast.Call) -> bool:
    """A call that takes its program as text: a shell, or ``subprocess``."""
    name = _dotted(call.func)
    return (name in _SHELLS or name.startswith("subprocess.")
            or any(k.arg == "shell" for k in call.keywords))


def _is_program(value: ast.AST) -> bool:
    """``GH = "gh"``, ``exe = shutil.which("gh")``."""
    return _which_gh(value) or (isinstance(value, ast.Constant) and value.value == "gh")


def _which_other(node: ast.AST) -> bool:
    """``shutil.which`` of a program that is written out and is not ``gh``."""
    if not (isinstance(node, ast.Call) and _dotted(node.func) == "shutil.which" and node.args):
        return False
    program = getattr(node.args[0], "value", None)
    return isinstance(program, str) and program not in ("gh", "gh.exe")


def _other_programs(tree: ast.AST) -> set[int]:
    """ids of the lists and tuples led by a name that their own function takes from another program.

    The module scope sees the names of every function; ``path`` for ``claude`` in one is not ``path`` for
    ``gh`` in another. A name that the function also takes from ``gh`` is not left out.
    """
    other: set[int] = set()
    for function in _functions(tree):
        nodes = list(ast.walk(function))
        names = set()
        for assign in (n for n in nodes if isinstance(n, ast.Assign)):
            for target in assign.targets:
                pairs = (zip(target.elts, assign.value.elts, strict=False)
                         if isinstance(target, ast.Tuple) and isinstance(assign.value, ast.Tuple)
                         else [(target, assign.value)])
                names |= {t.id for t, value in pairs if isinstance(t, ast.Name) and _which_other(value)}
        names -= _assigned(nodes, _is_program)
        other |= {id(n) for n in nodes if isinstance(n, (ast.List, ast.Tuple)) and n.elts
                  and isinstance(n.elts[0], ast.Name) and n.elts[0].id in names}
    return other


def _sites(source: str) -> dict[str, list[ast.Call | None]]:
    """function name -> the call that receives each ``gh`` command in it (None: no call found)."""
    tree = ast.parse(source)
    found: dict[str, list[ast.Call | None]] = {}
    inner: set[int] = _other_programs(tree)
    scopes = [(f.name, f) for f in _functions(tree)] + [("<module>", tree)]
    for name, scope in scopes:
        nodes = list(ast.walk(scope))
        gh_paths = _assigned(nodes, _is_program) | _assigned(tree.body, _is_program)
        texts = _assigned(nodes, _says_gh) | _assigned(tree.body, _says_gh)
        calls = [n for n in nodes if isinstance(n, ast.Call)]
        inner |= {id(side) for n in nodes if isinstance(n, ast.Compare)  # argv == ["gh"] runs nothing
                  for side in (n.left, *n.comparators)}
        for call in calls:  # a command given as text: os.system("gh ..."), run("gh ...", shell=True)
            program = call.args[0] if call.args else next((k.value for k in call.keywords if k.arg == "args"), None)
            if (program is not None and id(call) not in inner and _runs_text(call)
                    and (_says_gh(program) or (isinstance(program, ast.Name) and program.id in texts))):
                inner.add(id(call))
                found.setdefault(name, []).append(call)
        for literal in (n for n in nodes if (_is_gh(n, gh_paths) or _split_gh(n)) and id(n) not in inner):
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
    'subprocess.run("gh pr list".split())',
    'argv = "gh pr list".split()\n    subprocess.run(argv)',
    'subprocess.run("gh pr list", shell=True)',
    'cmd = f"gh pr view {n}"\n    subprocess.check_output(cmd, shell=True)',
    'os.system("gh pr list")',
    'os.popen("gh pr list")',
    'asyncio.create_subprocess_exec("gh", "pr", "list")',
    'asyncio.create_subprocess_shell("gh pr list")',
    'subprocess.run([GH, "x"])',
    'exe = "gh"\n    subprocess.run([exe, "x"])',
    'subprocess.run([shutil.which("gh"), "x"])',
])
def test_the_inventory_catches_a_call_without_a_timeout(body):
    source = f'GH = "gh"\ndef f():\n    {body}\n'
    assert _problems({"a.py": source}, {}, {})


@pytest.mark.parametrize("source", [
    'subprocess.run(["gh", "x"])\n',
    'exe = shutil.which("gh")\nsubprocess.run([exe, "x"])\n',
    # one function's ``exe`` for another program does not hide a gh ``exe`` at module level or in another function
    'exe = shutil.which("gh")\nsubprocess.run([exe])\ndef f():\n    exe = shutil.which("claude")\n',
    'def f():\n    exe = shutil.which("claude")\ndef g():\n    exe = shutil.which("gh")\n    subprocess.run([exe])\n',
    'def f():\n    exe = shutil.which("claude")\n    exe = shutil.which("gh")\n    subprocess.run([exe])\n',
    'def f():\n    exe = shutil.which("gh")\n    g(exe)\ndef g(exe):\n    subprocess.run([exe])\n',
])
def test_the_inventory_catches_a_gh_call_beside_other_programs(source):
    assert _problems({"a.py": source}, {}, {})


def test_the_inventory_keeps_the_names_of_another_program_apart():
    source = ('def f(run):\n    path = shutil.which("gh")\n    run([path])\n'
              'def g(run):\n    path, found = shutil.which("claude"), "none"\n    run([path, "--version"])\n')
    assert list(_sites(source)) == ["f"]


@pytest.mark.parametrize("body", [
    'raise SourceError(f"gh {path}: failed")',
    'log.append("gh pr list")',
    'subprocess.run("ghost --run", shell=True)',
])
def test_the_inventory_ignores_words_about_gh(body):
    assert _problems({"a.py": f"def f():\n    {body}\n"}, {}, {}) == []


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
        except (FileNotFoundError, ProcessLookupError):  # reaped while it was read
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
    assert implementer._pr_for("b", SHA) == (5, SHA)
    assert len(waits) == 1 and len(fake_gh.calls()) == 2


def test_the_merge_port_gives_up_on_a_repository_name_that_always_times_out(fake_gh, tmp_path):
    merge = belt_claude.ClaudeMerge(tmp_path, belt_claude.default_run, None, sleep=lambda _: None)
    with pytest.raises(RuntimeError, match="gh timed out"):
        merge._repo_name()
    assert len(fake_gh.calls()) == belt_claude.GH_READS


@pytest.mark.parametrize("answers, answered", [({}, 0), ({"commits/HEAD": SHA}, 1)], ids=["tip", "merge_base"])
def test_the_review_base_is_none_after_a_read_that_always_times_out(fake_gh, tmp_path, answers, answered):
    fake_gh.answer(answers)
    waits: list[float] = []
    review_base = belt_claude.github_review_base(tmp_path, belt_claude.default_run, waits.append)
    assert review_base("o/r", SHA) is None
    assert len(fake_gh.calls()) == answered + belt_claude.GH_READS
    assert waits == [belt_claude.GH_RETRY_SECONDS] * (belt_claude.GH_READS - 1)
    assert_all_gone(fake_gh)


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
    assert "did not merge" in out["refused"] and "resolve-unmerged" in out["refused"]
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


# ------------------------------------------------------------------ a signal that ends the caller


@pytest.mark.skipif(os.name != "posix", reason="Windows sends Ctrl-C to the whole console; there is no SIGTERM")
@pytest.mark.parametrize("signum", ["SIGTERM", "SIGHUP"])
def test_a_signal_that_ends_the_caller_ends_its_gh_and_the_child(tmp_path, signum):
    fake = FakeGh(tmp_path)
    code = ("import sys; from agentic_pipeline import gh_run; "
            "gh_run.run([sys.executable, sys.argv[1], 'api'])")
    parent = subprocess.Popen([sys.executable, "-c", code, str(fake.script)],
                              env={**os.environ, "PYTHONPATH": str(SRC.parent)})
    try:
        deadline = time.monotonic() + 30
        pids = tmp_path / "pids"
        while not (pids.exists() and len(pids.read_text(encoding="utf-8").split()) == 2):
            assert time.monotonic() < deadline and parent.poll() is None
            time.sleep(0.05)
        number = getattr(signal, signum)
        parent.send_signal(number)
        assert parent.wait(timeout=20) == -number  # it still ends by that signal
        assert_all_gone(fake)
    finally:
        parent.kill()


_SIGNAL_WHILE_STARTING = """
import os, signal, subprocess, sys
from agentic_pipeline import gh_run
real = subprocess.Popen
class Popen(real):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        with open(sys.argv[1], "w") as out:
            out.write(str(self.pid))
        os.kill(os.getpid(), signal.SIGTERM)
subprocess.Popen = Popen
gh_run.run([sys.executable, "-c", "import time; time.sleep(600)"])
"""


@pytest.mark.skipif(os.name != "posix", reason="POSIX signals")
def test_a_signal_while_the_child_is_started_still_ends_the_child(tmp_path):
    pid = tmp_path / "pid"
    done = subprocess.run([sys.executable, "-c", _SIGNAL_WHILE_STARTING, str(pid)], timeout=30, check=False,
                          env={**os.environ, "PYTHONPATH": str(SRC.parent)})
    assert done.returncode == -signal.SIGTERM
    deadline = time.monotonic() + 10
    while _running(int(pid.read_text())) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _running(int(pid.read_text()))


@pytest.mark.skipif(os.name != "posix", reason="POSIX signals")
def test_the_signal_handling_is_put_back_and_leaves_other_handlers_alone():
    def mine(_signum, _frame):
        pass

    before = signal.signal(signal.SIGHUP, mine), signal.signal(signal.SIGTERM, signal.SIG_DFL)
    try:
        with gh_run._ends_with_caller():
            assert signal.getsignal(signal.SIGHUP) is mine
            assert signal.getsignal(signal.SIGTERM) not in (signal.SIG_DFL, signal.SIG_IGN, None)
        assert signal.getsignal(signal.SIGTERM) == signal.SIG_DFL
        assert signal.getsignal(signal.SIGHUP) is mine
    finally:
        signal.signal(signal.SIGHUP, before[0])
        signal.signal(signal.SIGTERM, before[1])


def test_gh_runs_from_a_thread_that_cannot_take_signals(fake_gh):
    fake_gh.answer({"api": "ok"})
    results: list[str] = []
    thread = threading.Thread(target=lambda: results.append(gh_run.run(["gh", "api", "x"]).stdout))
    thread.start()
    thread.join(timeout=60)
    assert results == ["ok"]
