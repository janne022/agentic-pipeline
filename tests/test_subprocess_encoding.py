"""Text-mode ``git``/``gh`` subprocess calls must name ``encoding="utf-8"`` (#558).

Without it Python decodes with the locale code page (cp1252 on Windows), so UTF-8
output from git or gh crashes or is garbled. Decoding stays strict: no ``errors=``
is added, so Linux behaves as before.

The rule, read from the AST of every module under ``src/agentic_pipeline``:

* a call is a *subprocess call* when it is ``subprocess.run|check_output|check_call|
  call|Popen`` or a bare name of one of them;
* it is a *text call* when it passes ``text=True`` or ``universal_newlines=True``
  or ``encoding=``/``errors=``;
* if its first argument is a list/tuple literal whose first item is a string literal
  other than ``git``/``gh``, it runs another program and is ignored;
* every other text call (``git``/``gh`` literal, or a command not visible at the
  call) must pass ``encoding=``, unless its file is a named exception below.
"""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "agentic_pipeline"

# Left for later PRs: the guard (own PR) and files PR #555 is changing.
EXCEPTIONS = {
    "guard_adapter.py",
    "guard_plugin.py",
    "manifest.py",
    "repo_graph/cochange.py",
    "repo_graph/extract.py",
}

_FUNCS = {"run", "check_output", "check_call", "call", "Popen"}


def _is_subprocess_call(node: ast.Call) -> bool:
    f = node.func
    if isinstance(f, ast.Attribute):
        return isinstance(f.value, ast.Name) and f.value.id == "subprocess" and f.attr in _FUNCS
    return isinstance(f, ast.Name) and f.id in _FUNCS


def _kw(node: ast.Call, name: str) -> ast.keyword | None:
    return next((k for k in node.keywords if k.arg == name), None)


def _is_text_call(node: ast.Call) -> bool:
    for name in ("text", "universal_newlines"):
        k = _kw(node, name)
        if k is not None and not (isinstance(k.value, ast.Constant) and k.value.value is False):
            return True
    return _kw(node, "encoding") is not None or _kw(node, "errors") is not None


def _runs_other_program(node: ast.Call) -> bool:
    if not node.args or not isinstance(node.args[0], (ast.List, ast.Tuple)):
        return False
    elts = node.args[0].elts
    if not elts or not (isinstance(elts[0], ast.Constant) and isinstance(elts[0].value, str)):
        return False
    return elts[0].value not in {"git", "gh"}


def _has_utf8(node: ast.Call) -> bool:
    k = _kw(node, "encoding")
    return k is not None and isinstance(k.value, ast.Constant) and k.value.value == "utf-8"


def find_offenders(files: dict[str, str]) -> tuple[list[str], set[str]]:
    """Return (offending call sites outside the exceptions, exception files with a gap)."""
    offenders: list[str] = []
    gaps: set[str] = set()
    for rel, source in files.items():
        for node in ast.walk(ast.parse(source)):
            if not (isinstance(node, ast.Call) and _is_subprocess_call(node)):
                continue
            if not _is_text_call(node) or _runs_other_program(node) or _has_utf8(node):
                continue
            if rel in EXCEPTIONS:
                gaps.add(rel)
            else:
                offenders.append(f"{rel}:{node.lineno}")
    return offenders, gaps


def _sources() -> dict[str, str]:
    return {p.relative_to(SRC).as_posix(): p.read_text(encoding="utf-8") for p in SRC.rglob("*.py")}


def test_text_git_gh_calls_name_utf8_encoding() -> None:
    offenders, _ = find_offenders(_sources())
    assert not offenders, "text subprocess call without encoding='utf-8': " + ", ".join(sorted(offenders))


def test_exceptions_are_still_needed() -> None:
    _, gaps = find_offenders(_sources())
    stale = sorted(EXCEPTIONS - gaps)
    assert not stale, f"exception no longer needed, remove it: {stale}"


def test_rule_catches_a_removed_encoding() -> None:
    good = 'import subprocess\nsubprocess.run(["git", "x"], text=True, encoding="utf-8")\n'
    bad = 'import subprocess\nsubprocess.run(["git", "x"], text=True)\n'
    other = 'import subprocess\nsubprocess.run(["uv", "x"], text=True)\n'
    dynamic = "import subprocess\nsubprocess.run(cmd, capture_output=True, text=True)\n"
    assert find_offenders({"a.py": good}) == ([], set())
    assert find_offenders({"a.py": bad})[0] == ["a.py:2"]
    assert find_offenders({"a.py": other}) == ([], set())
    assert find_offenders({"a.py": dynamic})[0] == ["a.py:2"]
    assert find_offenders({"guard_adapter.py": bad}) == ([], {"guard_adapter.py"})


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
