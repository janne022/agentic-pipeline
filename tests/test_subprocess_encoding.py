"""Text-mode ``git``/``gh`` subprocess calls must name ``encoding="utf-8"`` (#558).

Without it Python decodes with the locale code page (cp1252 on Windows), so UTF-8
output from git or gh crashes or is garbled. Decoding stays strict: no ``errors=``
is added, so Linux behaves as before.

Calls that run other programs (a version probe, a harness) are left as they were:
those tools may print in the system code page, and strict UTF-8 would turn that
output into a crash. The runner decodes its gate output itself (``_run_program``). The rule, read from the AST of every module
under ``src/agentic_pipeline``:

* a call is a *subprocess call* when it is ``subprocess.run|check_output|check_call|
  call|Popen``, reached through ``import subprocess [as sp]`` or
  ``from subprocess import run [as r]`` or ``from subprocess import *``;
* it is a *text call* when it passes ``text=True`` or ``universal_newlines=True``
  or ``encoding=``/``errors=``;
* if its first argument is a list/tuple literal whose first item is a string literal,
  ``git``/``gh`` (also ``git.exe`` or a path ending in ``git``/``gh``) must pass
  ``encoding="utf-8"`` and anything else is ignored;
* a ``**kwargs`` argument at the call hides ``encoding``, so such a call counts as
  a variable command;
* a call named in ``NOT_UTF8`` is not checked (see there);
* any other text call has a variable command. It must be named by file and function
  in ``GIT_GH_VARIABLE`` (runs only git/gh, must pass ``encoding="utf-8"``) or in
  ``OTHER_PROGRAMS`` (runs other programs; not checked, #558 leaves them as they were). A name that no longer
  matches a call fails the test, and an unnamed call fails until it is classified.

Known gaps: a subprocess function stored in another variable or reached through
``getattr``, and a program held in a variable inside a list literal, are not seen.
"""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "agentic_pipeline"

# Left for the guard's own PR (issue #613): security-sensitive, not changed with #558.
EXCEPTIONS = {
    "guard_adapter.py": "issue #613",
    "guard_plugin.py": "issue #613",
}

# Variable command, and every caller passes git or gh: keeps encoding="utf-8".
GIT_GH_VARIABLE = {
    ("mergeauth.py", "_run_gh"): "wrapper; every caller passes a gh argv",
    ("mergerepo.py", "_run"): "wrapper; every caller passes a git argv, refs and paths stay strict",
    ("mergedecide.py", "_check_pr_body"): "argv is a gh list built just above",
    ("mergereview.py", "pr_author"): "argv is a gh list built just above",
    ("model_routing.py", "policy_root"): "cmd is a git list built just above",
    ("handoff.py", "_default_runner"): "runs the gh argv handoff builds",
}

# Calls that may hold bytes that are not UTF-8 and are not checked (none: #558 gave the
# diff text, the runner output and the unused ``gh api`` output their own handling).
NOT_UTF8: dict[tuple[str, str], str] = {}

# Variable command that runs other programs: left as it was, no encoding named.
# Not changed by #558: a tool may print in the system code page, and strict UTF-8
# would turn that into a decode error that the callers do not catch.
OTHER_PROGRAMS: dict[tuple[str, str], str] = {
    ("runner.py", "_run_program"): "binary capture, **kwargs; decodes the bytes itself (#558)",
    ("acceptance_executor.py", "execute"): "runs the acceptance test command",
    # ``**kwargs`` at the call; none of these decodes text, or it names its own encoding.
    ("acceptance_executor.py", "execute_layer"): "binary Popen to a log file, **group",
    ("claude_adapter.py", "launch"): "binary Popen of claude, **kwargs",
    ("dev_mcp.py", "_run"): "binary Popen of a dev command, **popen_extra",
    ("native_adapter.py", "probe_native_environment"): "version and capability probes of hermes",
    ("native_adapter.py", "_run_native_code"): "runs python against the hermes install",
    ("codex_adapter.py", "probe_version"): "codex --version",
    ("codex_adapter.py", "start"): "codex app-server (already utf-8 on main)",
    ("opencode_adapter.py", "probe_version"): "opencode --version",
    ("opencode_adapter.py", "probe_live_capabilities"): "opencode capability probe",
    ("opencode_adapter.py", "start"): "opencode serve (already utf-8 on main)",
    ("harness_inventory.py", "inventory"): "--version of each harness binary",
}

_FUNCS = {"run", "check_output", "check_call", "call", "Popen"}


def _subprocess_names(tree: ast.AST) -> tuple[set[str], set[str]]:
    """Names bound to the subprocess module, and names bound to its run-like functions."""
    modules: set[str] = set()
    funcs: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules |= {a.asname or a.name for a in node.names if a.name == "subprocess"}
        elif isinstance(node, ast.ImportFrom) and node.module == "subprocess":
            for a in node.names:
                if a.name == "*":
                    funcs |= _FUNCS
                elif a.name in _FUNCS:
                    funcs.add(a.asname or a.name)
    return modules, funcs


def _kw(node: ast.Call, name: str) -> ast.keyword | None:
    return next((k for k in node.keywords if k.arg == name), None)


def _is_text_call(node: ast.Call) -> bool:
    for name in ("text", "universal_newlines"):
        k = _kw(node, name)
        if k is not None and not (isinstance(k.value, ast.Constant) and k.value.value is False):
            return True
    return (_kw(node, "encoding") is not None or _kw(node, "errors") is not None
            or _has_double_star(node))


def _has_double_star(node: ast.Call) -> bool:
    return any(k.arg is None for k in node.keywords)


def _literal_program(node: ast.Call) -> str | None:
    """Program of a list/tuple literal command (``git.exe`` and paths reduced to
    ``git``), else None."""
    if _has_double_star(node) or not node.args or not isinstance(node.args[0], (ast.List, ast.Tuple)):
        return None
    elts = node.args[0].elts
    if elts and isinstance(elts[0], ast.Constant) and isinstance(elts[0].value, str):
        name = elts[0].value.replace("\\", "/").rsplit("/", 1)[-1].lower()
        return name[:-4] if name.endswith(".exe") else name
    return None


def _has_utf8(node: ast.Call) -> bool:
    k = _kw(node, "encoding")
    return k is not None and isinstance(k.value, ast.Constant) and k.value.value == "utf-8"


def _calls(source: str):
    """Yield (enclosing function name, call) for every subprocess call."""
    tree = ast.parse(source)
    modules, funcs = _subprocess_names(tree)

    def is_subprocess_call(node: ast.Call) -> bool:
        f = node.func
        if isinstance(f, ast.Attribute):
            return isinstance(f.value, ast.Name) and f.value.id in modules and f.attr in _FUNCS
        return isinstance(f, ast.Name) and f.id in funcs

    def walk(node: ast.AST, func: str):
        for child in ast.iter_child_nodes(node):
            name = child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else func
            if isinstance(child, ast.Call) and is_subprocess_call(child):
                yield func, child
            yield from walk(child, name)

    yield from walk(tree, "<module>")


def find_problems(
    files: dict[str, str],
    git_gh_variable: dict | None = None,
    other_programs: dict | None = None,
    not_utf8: dict | None = None,
) -> tuple[list[str], set[str], set[tuple[str, str]]]:
    """Return (problems, exception files with a gap, classification names that matched)."""
    gg = GIT_GH_VARIABLE if git_gh_variable is None else git_gh_variable
    other = OTHER_PROGRAMS if other_programs is None else other_programs
    raw = NOT_UTF8 if not_utf8 is None else not_utf8
    problems: list[str] = []
    gaps: set[str] = set()
    matched: set[tuple[str, str]] = set()
    for rel, source in files.items():
        for func, node in _calls(source):
            if not _is_text_call(node):
                continue
            where = f"{rel}:{node.lineno} ({func})"
            program = _literal_program(node)
            key = (rel, func)
            if key in raw:
                matched.add(key)
                continue
            if program is not None:
                if program not in {"git", "gh"} or _has_utf8(node):
                    continue
                msg = f"{where}: {program} call without encoding='utf-8'"
            elif key in gg:
                matched.add(key)
                if _has_utf8(node) and not _has_double_star(node):
                    continue
                msg = f"{where}: git/gh call without encoding='utf-8'"
            elif key in other:
                matched.add(key)
                continue
            else:
                msg = f"{where}: variable command, classify it in GIT_GH_VARIABLE, OTHER_PROGRAMS or NOT_UTF8"
            if rel in EXCEPTIONS:
                gaps.add(rel)
            else:
                problems.append(msg)
    return problems, gaps, matched


def _sources() -> dict[str, str]:
    return {p.relative_to(SRC).as_posix(): p.read_text(encoding="utf-8") for p in SRC.rglob("*.py")}


def test_text_git_gh_calls_name_utf8_encoding() -> None:
    problems, _, _ = find_problems(_sources())
    assert not problems, "subprocess encoding rule broken: " + "; ".join(sorted(problems))


def test_exceptions_are_still_needed() -> None:
    _, gaps, _ = find_problems(_sources())
    stale = sorted(set(EXCEPTIONS) - gaps)
    assert not stale, f"exception no longer needed, remove it: {stale}"


def test_classified_names_are_still_needed() -> None:
    _, _, matched = find_problems(_sources())
    stale = sorted((set(GIT_GH_VARIABLE) | set(OTHER_PROGRAMS) | set(NOT_UTF8)) - matched)
    assert not stale, f"classification matches no text call, remove it: {stale}"


def test_rule_catches_a_removed_encoding() -> None:
    good = 'import subprocess\nsubprocess.run(["git", "x"], text=True, encoding="utf-8")\n'
    bad = 'import subprocess\nsubprocess.run(["git", "x"], text=True)\n'
    other = 'import subprocess\nsubprocess.run(["uv", "x"], text=True)\n'
    dynamic = "import subprocess\ndef f(cmd):\n    subprocess.run(cmd, text=True)\n"
    assert find_problems({"a.py": good}, {}, {})[0] == []
    assert len(find_problems({"a.py": bad}, {}, {})[0]) == 1
    assert find_problems({"a.py": other}, {}, {})[0] == []
    assert len(find_problems({"a.py": dynamic}, {}, {})[0]) == 1
    # classified as other programs: not checked
    assert find_problems({"a.py": dynamic}, {}, {("a.py", "f"): "x"})[0] == []
    forced = dynamic.replace("text=True", 'text=True, encoding="utf-8"')
    # classified as git/gh: needs the encoding
    assert len(find_problems({"a.py": dynamic}, {("a.py", "f"): "x"}, {})[0]) == 1
    assert find_problems({"a.py": forced}, {("a.py", "f"): "x"}, {})[0] == []
    assert find_problems({"guard_adapter.py": bad}, {}, {})[1] == {"guard_adapter.py"}
    # named as holding non-UTF-8 bytes: not checked
    named = "import subprocess\ndef f():\n    subprocess.run(['git', 'x'], text=True)\n"
    assert find_problems({"a.py": named}, {}, {}, {("a.py", "f"): "x"})[0] == []


def test_rule_sees_aliases_program_names_and_double_star() -> None:
    head = "import subprocess as sp\nfrom subprocess import run as r\n"
    for body in (
        'sp.run(["git", "x"], text=True)',
        'r(["git", "x"], text=True)',
        'r(["git.exe", "x"], text=True)',
        'r(["C:\\\\Git\\\\bin\\\\git.exe", "x"], text=True)',
        'r(["/usr/bin/gh", "x"], text=True)',
        'r(["git", "x"], **kw)',
        'r(["git", "x"], encoding="utf-8", **kw)',
    ):
        assert len(find_problems({"a.py": head + body + "\n"}, {}, {}, {})[0]) == 1, body
    ok = head + 'r(["/usr/bin/git", "x"], text=True, encoding="utf-8")\nr(["uv", "x"], text=True)\n'
    assert find_problems({"a.py": ok}, {}, {}, {})[0] == []
    # a name that is not subprocess is not a subprocess call
    assert find_problems({"a.py": 'import os\nos.run(["git"], text=True)\n'}, {}, {}, {})[0] == []


def test_default_gh_decodes_utf8_with_a_byte_cp1252_lacks(tmp_path, monkeypatch) -> None:
    """A fake ``gh`` prints ``Í`` (UTF-8 C3 8D); 0x8D is undefined in cp1252 (#558)."""
    import subprocess
    import sys

    from agentic_pipeline import labels as lb

    fake = tmp_path / "fake_gh.py"
    fake.write_text(
        "import sys\nsys.stdout.buffer.write('{\"name\": \"Í\"}'.encode('utf-8'))\n",
        encoding="utf-8",
    )
    real_run = subprocess.run
    seen: list[list[str]] = []

    def run_fake_gh(argv, *args, **kwargs):
        assert argv[0] == "gh"
        seen.append(list(argv))
        return real_run([sys.executable, str(fake), *argv[1:]], *args, **kwargs)

    monkeypatch.setattr(lb.subprocess, "run", run_fake_gh)
    assert lb._default_gh(["api", "x"]) == '{"name": "Í"}'
    assert seen == [["gh", "api", "x"]]


def test_rule_sees_a_star_import() -> None:
    star = 'from subprocess import *\nrun(["git", "x"], text=True)\n'
    assert len(find_problems({"a.py": star}, {}, {}, {})[0]) == 1
    ok = 'from subprocess import *\nrun(["git", "x"], text=True, encoding="utf-8")\n'
    assert find_problems({"a.py": ok}, {}, {}, {})[0] == []


def test_merge_exec_decodes_gh_pr_merge_and_not_the_contents_call() -> None:
    """``gh pr merge`` keeps strict UTF-8; ``gh api .../contents`` uses only the
    return code, so it is not decoded at all (#558)."""
    source = (SRC / "mergedecide.py").read_text(encoding="utf-8")
    calls = [n for f, n in _calls(source) if f == "merge_exec"]
    by_verb = {}
    for node in calls:
        argv = [e.value for e in node.args[0].elts if isinstance(e, ast.Constant)]
        by_verb[tuple(argv[:2])] = node
    merge = by_verb[("gh", "pr")]
    assert _has_utf8(merge) and not _has_double_star(merge)
    contents = by_verb[("gh", "api")]
    assert not _is_text_call(contents)


def test_only_the_guard_modules_are_named_exceptions() -> None:
    """manifest.py, repo_graph/** and mergedecide.py are checked like any module (#558)."""
    assert set(EXCEPTIONS) == {"guard_adapter.py", "guard_plugin.py"}
    assert all("#613" in reason for reason in EXCEPTIONS.values())
    assert not NOT_UTF8
