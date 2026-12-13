"""Gates and the runner give a result for text in another encoding (#558).

A branch diff can hold a cp1252 file (a lone 0xE9 or 0xE5) and a UTF-8 file with
``Í`` (C3 8D, and 0x8D is undefined in cp1252). Reading the diff with the locale
code page ended in ``AttributeError`` on Windows and in ``UnicodeDecodeError`` on
Linux. The diff is now decoded as UTF-8 with undecodable bytes turned into U+FFFD,
so every ASCII character stays and a finding is still found at its line.

Trigger text is built at run time from harmless parts so that the repo's own gates
do not flag this file. The child processes run without PYTHONUTF8 on purpose.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from agentic_pipeline.init import vendor_pipeline

_IDENT = ["-c", "user.email=t@t", "-c", "user.name=t"]
# Built from parts: a gate finding of the g0 gate, and of the secrets gate.
LAZY = "raise Not" + "ImplementedError"
SECRET = "AK" + "IA" + "Q7ZX4M2WJ9PLK3VB"

CP1252 = b"\xe5"          # a lone byte: invalid UTF-8
UTF8_I = "Í".encode("utf-8")  # C3 8D: 8D has no cp1252 character


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *_IDENT, *args], cwd=repo, check=True, capture_output=True)


def _repo(tmp_path: Path, files: dict[str, bytes]) -> Path:
    repo = tmp_path / "r"
    (repo / ".apipe").mkdir(parents=True)
    vendor_pipeline(repo)
    (repo / ".apipe" / "pipeline.yaml").write_text("version: 1\nstacks: [python]\n")
    (repo / ".gitignore").write_text(".apipe/artifacts/\n.apipe/pipeline/__pycache__/\n")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    (repo / "a.py").write_text("x = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    for name, data in files.items():
        (repo / name).write_bytes(data)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "work")
    return repo


def _env(tmp_path: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("GITHUB_", "APIPE_", "PYTHONUTF8", "PYTHONIOENCODING"))}
    env.update(HOME=str(tmp_path), APIPE_DIFF_SOURCE="HEAD~1...HEAD")
    return env


def _out(proc: subprocess.CompletedProcess) -> str:
    return (proc.stdout + proc.stderr).decode("utf-8", "replace")


def _vendored(repo: Path, env, *gates: str):
    return subprocess.run(
        [sys.executable, str(repo / ".apipe" / "pipeline" / "run_gate.py"), *gates],
        cwd=repo, env=env, capture_output=True, timeout=120)


def _apipe_gate(repo: Path, env, *gates: str):
    return subprocess.run(
        [sys.executable, "-c",
         "import sys; from agentic_pipeline.cli import main; sys.exit(main())",
         "gate", *gates],
        cwd=repo, env=env, capture_output=True, timeout=120)


def _apipe_check(repo: Path, env, *gates: str):
    return subprocess.run(
        [sys.executable, "-c",
         "import sys; from agentic_pipeline.cli import main; sys.exit(main())",
         "check", "--diff-source", "HEAD~1...HEAD", *gates],
        cwd=repo, env=env, capture_output=True, timeout=120)


def _planted(byte: bytes) -> bytes:
    """Line 1 clean, line 2 a finding on the same line as the byte, line 3 after it."""
    return (b"def f():\n    " + LAZY.encode() + b"  # " + byte + b"\n    " + LAZY.encode() + b"\n")


SCENARIOS = {
    "cp1252": {"c.py": _planted(CP1252)},
    "utf8-i": {"c.py": _planted(UTF8_I)},
    "both-files": {"c.py": _planted(CP1252), "d.py": _planted(UTF8_I)},
    "both-one-file": {"c.py": _planted(CP1252 + UTF8_I)},
}


@pytest.mark.parametrize("runner", [_vendored, _apipe_gate], ids=["vendored", "apipe-gate"])
@pytest.mark.parametrize("scenario", sorted(SCENARIOS))
def test_g0_finds_the_planted_lines_next_to_undecodable_bytes(tmp_path, scenario, runner):
    repo = _repo(tmp_path, SCENARIOS[scenario])
    proc = runner(repo, _env(tmp_path), "g0-laziness")
    text = _out(proc)
    assert "Traceback" not in text, text
    assert proc.returncode == 1, text
    for name in SCENARIOS[scenario]:
        assert f"{name}:2:" in text and f"{name}:3:" in text, text


@pytest.mark.parametrize("scenario", sorted(SCENARIOS))
def test_apipe_check_reads_the_same_diff(tmp_path, scenario):
    repo = _repo(tmp_path, SCENARIOS[scenario])
    proc = _apipe_check(repo, _env(tmp_path), "g0-laziness")
    text = _out(proc)
    assert "Traceback" not in text, text
    assert proc.returncode == 1, text
    for name in SCENARIOS[scenario]:
        assert f"{name}:2:" in text and f"{name}:3:" in text, text


@pytest.mark.parametrize("runner", [_vendored, _apipe_gate], ids=["vendored", "apipe-gate"])
@pytest.mark.parametrize("scenario", sorted(SCENARIOS))
def test_secrets_finds_a_planted_secret_next_to_undecodable_bytes(tmp_path, scenario, runner):
    files = {n: b"v = 1  # " + CP1252 + UTF8_I + b"\nk = '" + SECRET.encode() + b"'\n"
             for n in SCENARIOS[scenario]}
    repo = _repo(tmp_path, files)
    proc = runner(repo, _env(tmp_path), "secrets")
    text = _out(proc)
    assert "Traceback" not in text, text
    assert proc.returncode == 1, text
    for name in files:
        assert f"{name}:2" in text, text


@pytest.mark.parametrize("gate", ["db-guard", "supply-chain", "pr-checklist", "decision-citation"])
def test_other_gates_give_a_result_on_undecodable_bytes(tmp_path, gate):
    repo = _repo(tmp_path, {"c.py": b"v = 1  # " + CP1252 + UTF8_I + b"\n"})
    proc = _vendored(repo, _env(tmp_path), gate)
    text = _out(proc)
    assert "Traceback" not in text, text
    assert proc.returncode in (0, 1), text


def test_a_report_with_a_replacement_character_prints_on_a_cp1252_stream():
    import io

    from agentic_pipeline.runner import print_report_line

    buf = io.BytesIO()
    stream = io.TextIOWrapper(buf, encoding="cp1252", errors="strict")
    print_report_line("FAIL: x � and ☃", stream)
    stream.flush()
    assert b"x " in buf.getvalue() and b"\\ufffd" in buf.getvalue()


def test_gate_report_prints_on_a_cp1252_stdout(tmp_path):
    """The report holds the line text, so with U+FFFD it must print on a cp1252 console."""
    repo = _repo(tmp_path, {"c.py": b"def f():\n    " + LAZY.encode() + b"\n"})
    env = _env(tmp_path)
    env["PYTHONIOENCODING"] = "cp1252"
    proc = _vendored(repo, env, "g0-laziness")
    assert proc.returncode == 1, _out(proc)
    assert b"Traceback" not in proc.stderr


# --- valid UTF-8 diff: same text as before ------------------------------------

LINE_ENDS = {
    "cr": b"\r", "crlf": b"\r\n", "vt": b"\x0b", "ff": b"\x0c",
    "nel": "\x85".encode("utf-8"), "ls": " ".encode("utf-8"),
}


@pytest.mark.parametrize("kind", sorted(LINE_ENDS))
def test_valid_utf8_diff_text_is_what_text_mode_gave(tmp_path, kind):
    """For valid UTF-8 the diff text equals the strict UTF-8 text, character for
    character. It used to equal it with universal newlines (``text=True``); a diff
    line now ends at LF only, so a lone CR stays in its line (test_diff_line_ends)."""
    from agentic_pipeline.diffsource import read_diff

    body = b"a = 1" + LINE_ENDS[kind] + b"b = '\xc3\x8d'\n" + LAZY.encode() + b"\n"
    repo = _repo(tmp_path, {"c.py": body})
    receipt = read_diff(repo, diff_source="HEAD~1...HEAD")
    raw = subprocess.run(["git", "diff", "--unified=0", "HEAD~1...HEAD"], cwd=repo,
                         capture_output=True, check=True).stdout
    expected = raw.decode("utf-8")
    assert receipt.text == expected
    assert receipt.text.split("\n") == expected.split("\n")


@pytest.mark.parametrize("kind", sorted(LINE_ENDS))
def test_undecodable_byte_does_not_change_line_splitting(tmp_path, kind):
    """Replacing the bad byte only swaps one character: the line count of the diff is
    the one of the same diff with a plain ASCII character there."""
    from agentic_pipeline.diffsource import read_diff

    def lines(byte: bytes) -> list[str]:
        body = b"a = 1" + LINE_ENDS[kind] + b"b = '" + byte + b"'\n" + LAZY.encode() + b"\n"
        sub = tmp_path / (kind + byte.hex())
        sub.mkdir()
        repo = _repo(sub, {"c.py": body})
        text = read_diff(repo, diff_source="HEAD~1...HEAD").text.splitlines()
        return [x for x in text if not x.startswith("index ")]  # blob ids differ

    bad, plain = lines(CP1252), lines(b"?")
    assert len(bad) == len(plain)
    assert [x.replace("�", "?") for x in bad] == plain


# --- the runner's program output --------------------------------------------

EMITS = {
    "e5": b"before \xe5 after\n",
    "utf8-i": "before Í after\n".encode("utf-8"),
    "both": b"before \xe5 \xc3\x8d after\n",
}


@pytest.mark.parametrize("code", [0, 3])
@pytest.mark.parametrize("emit", sorted(EMITS))
def test_gate_command_output_never_raises_and_status_follows_the_exit_code(tmp_path, emit, code):
    from agentic_pipeline.runner import _run_gate

    script = tmp_path / "emit.py"
    script.write_text(
        "import sys\n"
        f"sys.stdout.buffer.write({EMITS[emit]!r})\n"
        f"sys.stderr.buffer.write({EMITS[emit]!r})\n"
        f"sys.exit({code})\n",
        encoding="ascii",
    )
    gate = {"name": "unit", "kind": "declared",
            "cmd": subprocess.list2cmdline([sys.executable, str(script)])}
    entry = _run_gate(gate, tmp_path, None, "", None)
    assert entry["status"] == ("PASS" if code == 0 else "FAIL")
    if code:
        detail = " ".join(str(v) for v in entry["violations"])
        assert "before" in detail and "after" in detail
        if emit == "utf8-i":
            assert "Í" in detail


def test_decode_output_rules():
    from agentic_pipeline.runner import _decode_output

    assert _decode_output(None) == ""
    assert _decode_output("Í".encode("utf-8")) == "Í"
    assert _decode_output(b"a\r\nb\rc\n") == "a\nb\nc\n"
    mixed = _decode_output(b"\xe5 \xc3\x8d")
    if os.name == "nt":
        import locale

        assert mixed == b"\xe5 \xc3\x8d".decode(locale.getpreferredencoding(False), errors="replace")
    else:
        assert mixed == "� Í"
