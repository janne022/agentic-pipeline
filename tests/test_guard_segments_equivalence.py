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
import time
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


def _shell_tokens_reference(value: str, escapes: bool = True) -> list[str]:
    value = plugin._shorten_long_words(value)
    try:
        lexer = shlex.shlex(plugin._comment_free(value, escapes), posix=True)
        lexer.whitespace_split = True
        lexer.commenters = ""
        if not escapes:
            lexer.escape = ""
            lexer.escapedquotes = ""
        return list(lexer)
    except ValueError:
        return value.split()


def _quotes_balance_reference(command: str, escapes: bool) -> bool:
    try:
        lexer = shlex.shlex(
            plugin._comment_free(
                plugin._strip_heredoc_bodies(plugin._shorten_long_words(command)), escapes),
            posix=True,
        )
        lexer.whitespace_split = True
        lexer.commenters = ""
        if not escapes:
            lexer.escape = ""
            lexer.escapedquotes = ""
        list(lexer)
    except ValueError:
        return False
    return True


_RANDOM_ALPHABET = list("'\"\\ \t\n\r;|&()<>#$abc") + [
    "\x0b", "\x0c", "\x00", "\x1c", "\x1d", "\x1e", "\x1f", "\x85", "\xa0"]


def _random_corpus() -> list[str]:
    rng = random.Random(491)
    return ["".join(rng.choice(_RANDOM_ALPHABET) for _ in range(rng.randint(0, 14)))
            for _ in range(6000)]


@pytest.mark.parametrize("escapes", [True, False])
def test_fallback_tokenizers_match_shlex_reference(escapes):
    cases = _collected() + _generated() + _random_corpus()
    for command in cases:
        assert (plugin._shell_tokens(command, escapes)
                == _shell_tokens_reference(command, escapes)), (command, escapes)
        assert (plugin._quotes_balance(command, escapes)
                == _quotes_balance_reference(command, escapes)), (command, escapes)


def _best_of(func, text, reps=7) -> float:
    best = float("inf")
    for _ in range(reps):
        start = time.perf_counter()
        func(text)
        best = min(best, time.perf_counter() - start)
    return best


# Scaling check (#587): the input grows 16x, so a linear tokenizer measures
# about 16 and a quadratic one about 256. The bound 64 is the geometric mean of
# the two: load noise on a shared runner would have to quadruple the ratio to
# fail a linear tokenizer, while a quadratic one still fails with 4x margin.
# Best-of-7 timings drop most load spikes.
SCALE_SMALL, SCALE_LARGE, SCALE_MAX_RATIO = 5_000, 80_000, 64


def _scale_ratio(func, make_text) -> float:
    return (_best_of(func, make_text(SCALE_LARGE))
            / max(_best_of(func, make_text(SCALE_SMALL)), 1e-6))


def _min_scale_ratio(func, make_text, attempts: int = 3) -> float:
    """Smallest ratio of up to ``attempts`` measurements (#680).

    Stops at the first attempt below SCALE_MAX_RATIO, so a passing run costs
    one measurement. A quadratic scanner is above the bound on every attempt;
    a linear one hit by a load spike passes one of them.
    """
    best = float("inf")
    for _ in range(attempts):
        best = min(best, _scale_ratio(func, make_text))
        if best < SCALE_MAX_RATIO:
            break
    return best


@pytest.mark.parametrize("escapes", [True, False])
def test_fallback_tokenizers_scale_linearly(escapes):
    def command(n):
        return "echo '" + "a b " * n + "' && echo \"" + "c d " * n + '"'

    for func in (
        lambda text: plugin._quotes_balance(text, escapes),
        lambda text: plugin._shell_tokens(text, escapes),
    ):
        ratio = _min_scale_ratio(func, command)
        assert ratio < SCALE_MAX_RATIO, ratio


def test_scale_check_fails_a_quadratic_tokenizer():
    def quadratic(text):
        for i in range(0, len(text), 256):
            text[i:].count("a")

    ratio = _scale_ratio(quadratic, lambda n: "a b " * n)
    assert ratio >= SCALE_MAX_RATIO, ratio


def scaling_ratios_unbalanced(mod, escapes: bool) -> dict[str, float]:
    """N vs 4N ratios of the paths that take one huge unbalanced quoted token.

    Direct: ``_quotes_balance`` and ``_shell_tokens`` (their ``ValueError``
    path). Public: non-strict ``_command_segments``, which falls back to
    ``_shell_tokens``, and ``_git_targets``, which also calls ``_quotes_balance``.
    """
    def command(n):
        return "git -C \"/out " + "a b " * n  # the quote never closes

    funcs = {
        "_quotes_balance": lambda text: mod._quotes_balance(text, escapes),
        "_shell_tokens": lambda text: mod._shell_tokens(text, escapes),
        "_command_segments": lambda text: mod._command_segments(text, escapes),
        "_git_targets": lambda text: mod._git_targets(text),
    }
    return {
        name: _min_scale_ratio(func, command)
        for name, func in funcs.items()
    }


@pytest.mark.parametrize("escapes", [True, False])
def test_unbalanced_huge_token_scales_linearly(escapes):
    command = "git -C \"/out " + "a b " * 10
    with pytest.raises(ValueError):
        plugin._command_segments(command, escapes, strict=True)
    assert plugin._quotes_balance(command, escapes) is False
    for name, ratio in scaling_ratios_unbalanced(plugin, escapes).items():
        assert ratio < SCALE_MAX_RATIO, (name, ratio)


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
