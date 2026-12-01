"""``_command_segments`` must return what the original shlex path returned.

The guard reads every shell call through ``_command_segments``. Its line
tokenizer replaced ``shlex.shlex`` to be linear on long quoted arguments, so
this module keeps the original shlex path as a reference and compares both on
every string constant of the guard test files plus generated shapes: the same
tokens, or a ``ValueError`` from both.
"""
from __future__ import annotations

import ast
import itertools
import random
import shlex
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent


from agentic_pipeline import guard_plugin as plugin


def _command_segments_reference(command: str, escapes: bool = True, strict: bool = False):
    """The shlex-based implementation, as it was before the linear tokenizer."""
    command = plugin._shorten_long_words(command)
    try:
        tokens: list[str] = []
        lines = plugin._logical_lines(plugin._strip_heredoc_bodies(command), escapes)
        if lines is None:
            raise ValueError("No closing quotation")
        for line in lines:
            lexer = shlex.shlex(line, posix=True, punctuation_chars=plugin._SHELL_PUNCTUATION)
            lexer.whitespace_split = True
            lexer.commenters = ""
            if not escapes:
                lexer.escape = ""
                lexer.escapedquotes = ""
            line_tokens = list(lexer)
            if line_tokens:
                tokens.extend(line_tokens)
                tokens.append("\n")
    except ValueError:
        if strict:
            raise
        return [plugin._shell_tokens(command, escapes)]
    segments: list[list[str]] = []
    current: list[str] = []
    for token in tokens:
        if token in plugin._SHELL_SEPARATORS:
            if current:
                segments.append(current)
            current = []
        else:
            current.append(token)
    if current:
        segments.append(current)
    return segments


def _outcome(func, command, escapes, strict):
    try:
        return ("ok", func(command, escapes, strict))
    except ValueError:
        return ("error", None)


def _collected() -> list[str]:
    names = [
        "test_pipeline_guard.py",
        "test_claude_code_setup.py",
        *sorted(p.name for p in HERE.glob("test_guard_*.py")),
    ]
    found: set[str] = set()
    for name in dict.fromkeys(names):
        path = HERE / name
        if path == Path(__file__).resolve() or not path.exists():
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if 0 < len(node.value) < 4000:
                    found.add(node.value)
    return sorted(found)


_ATOMS = [
    "git", "status", "-C", "/out", "a b", "'", '"', "\\", "$'", "'x'", '"y z"', "#", " #c",
    ";", "&&", "||", "|", "&", "(", ")", "<", ">", "<<", "<<EOF", "EOF", "\n", "\r\n", "\r",
    " ", "\t", "\\\n", "\\\"", "\\'", "$'a\\'b'", "x=1", "~", "*", "\x0b", "é",
]


def _generated() -> list[str]:
    cases = ["", " ", "'", '"', "\\", "a\\", '"\\', "'\\'", '"a\\"b"', "echo 'a\"b'",
             'echo "a\'b"', 'echo "a\\\\" b', 'echo "a\\qb"', "a;;b&&&c|||d", "((a))",
             "echo hi <<EOF\nbody; rm\nEOF\ngit status", "git commit -m 'a\nb' && git push",
             "echo $'a\\'b' ; ls", "echo a # it's\nb", "echo ''", 'echo ""x', "a''b\"\"c",
             "echo a\\ b", "x\r\ny", "git -C \"/out\" status\r\n"]
    cases += ["".join(p) for p in itertools.product(_ATOMS[:14], repeat=3)]
    rng = random.Random(20260101)
    for _ in range(4000):
        cases.append("".join(rng.choice(_ATOMS) for _ in range(rng.randint(1, 12))))
    return cases


@pytest.mark.parametrize("escapes", [True, False])
@pytest.mark.parametrize("strict", [True, False])
def test_segments_match_shlex_reference(escapes, strict):
    cases = _collected() + _generated()
    assert len(cases) > 1000
    for command in cases:
        got = _outcome(plugin._command_segments, command, escapes, strict)
        want = _outcome(_command_segments_reference, command, escapes, strict)
        assert got == want, (command, escapes, strict)


@pytest.mark.parametrize("escapes", [True, False])
def test_long_quoted_argument_matches_reference(escapes):
    body = "\n".join(f'line {i} "q" \\x' for i in range(300))
    for command in (
        f'git commit -m "start\n{body}\nend" && git status',
        f"git commit -m 'start\n{body}\nend' && git status",
        f"echo {'a' * 600}'{body}' b",
    ):
        assert (_outcome(plugin._command_segments, command, escapes, False)
                == _outcome(_command_segments_reference, command, escapes, False))
