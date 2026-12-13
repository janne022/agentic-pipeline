"""Step definitions in the repository graph (part of #421).

Three layers: the matcher on plain data (no build), the gherkin reader, and
small temp repos built with both store backends. Everything here works with
``--noconftest``.
"""

from __future__ import annotations

import json
from pathlib import Path
import queue
import random
import shutil
import subprocess
import sys
import threading
import time

import pytest

from agentic_pipeline.repo_graph import build_graph, query_graph
from agentic_pipeline.repo_graph import extract as extraction
from agentic_pipeline.repo_graph import store as storage
from agentic_pipeline.repo_graph.gherkin import parse_feature
from agentic_pipeline.repo_graph.orphans import inbound_references
from agentic_pipeline.repo_graph.store import GraphStore
from agentic_pipeline.repo_graph.stepmatch import (
    BEHAVE,
    CACHE_LIMIT,
    CUCUMBER,
    LIMIT_REASON,
    MAX_WORK,
    MAX_CANDIDATES,
    NOT_EVALUATED_LIMIT,
    PYTEST_BDD,
    Matcher,
    StepDef,
    compile_pattern,
    effective_keywords,
    Meter,
    match_scenario,
)

# --------------------------------------------------------------------------
# The matcher, on plain data
# --------------------------------------------------------------------------


def _expr(text: str, step: str) -> bool:
    compiled = compile_pattern(CUCUMBER, "expression", text)
    assert compiled.evaluated, compiled.reason
    return compiled.matches(step)


class TestPatternForms:
    def test_plain_text_is_exact(self) -> None:
        assert _expr("I am here", "I am here")
        assert not _expr("I am here", "I am here too")
        assert not _expr("I am here", "i am here")

    def test_cucumber_parameters(self) -> None:
        assert _expr("I have {int} cukes", "I have -3 cukes")
        assert not _expr("I have {int} cukes", "I have x cukes")
        assert _expr("price {float}", "price 3.5")
        assert _expr("a {word} b", "a hello b")
        assert not _expr("a {word} b", "a two words b")
        assert _expr("say {string}", 'say "hi there"')
        assert _expr("say {string}", "say 'hi'")
        assert not _expr("say {string}", "say hi")
        assert _expr("anything {}", "anything at all")

    def test_optional_text_and_alternation(self) -> None:
        assert _expr("I have {int} cuke(s)", "I have 1 cuke")
        assert _expr("I have {int} cuke(s)", "I have 2 cukes")
        assert _expr("I eat/drink it", "I eat it")
        assert _expr("I eat/drink it", "I drink it")
        assert not _expr("I eat/drink it", "I sleep it")

    def test_escapes_in_expressions(self) -> None:
        assert _expr(r"cost \(net\)", "cost (net)")
        assert _expr(r"a\/b", "a/b")

    def test_custom_parameter_type_is_not_evaluated_with_the_reason(self) -> None:
        compiled = compile_pattern(CUCUMBER, "expression", "I am {color}")
        assert not compiled.evaluated
        assert "custom parameter type {color}" in compiled.reason

    def test_parse_and_cfparse_fields(self) -> None:
        for kind in ("parse", "cfparse"):
            compiled = compile_pattern(PYTEST_BDD, kind, "I have {n:d} {what}")
            assert compiled.evaluated
            assert compiled.matches("I have 3 cukes")
            assert compiled.matches("i HAVE 3 Cukes"), "parse ignores case"
            assert not compiled.matches("I have x cukes")
        assert compile_pattern(PYTEST_BDD, "parse", "{{literal}} {a:w}").matches("{literal} abc")

    def test_parse_format_outside_the_simple_fields_is_not_evaluated(self) -> None:
        for text in ("{n:Color}", "{n:3d}", "{n:Number+}", "{a} and {a}"):
            assert not compile_pattern(PYTEST_BDD, "cfparse", text).evaluated, text

    def test_pytest_bdd_string_is_exact_and_case_sensitive(self) -> None:
        compiled = compile_pattern(PYTEST_BDD, "literal", "I have {n}")
        assert compiled.matches("I have {n}")
        assert not compiled.matches("I have 3")

    def test_regular_expressions(self) -> None:
        js = compile_pattern(CUCUMBER, "regex", r"I eat (\d+) of them")
        assert js.matches("then I eat 3 of them today"), "Cucumber.js does not anchor"
        assert not js.matches("I eat x of them")
        anchored = compile_pattern(CUCUMBER, "regex", r"^I eat (\d+)$")
        assert anchored.matches("I eat 3") and not anchored.matches("so I eat 3")
        py = compile_pattern(PYTEST_BDD, "regex", r"I eat (?P<n>\d+)")
        assert py.matches("I eat 3") and not py.matches("so I eat 3"), "pytest-bdd matches the whole text"
        assert compile_pattern(CUCUMBER, "regex", r"^hello$", "i").matches("HELLO")

    def test_flags_and_syntax_python_reads_differently_are_not_evaluated(self) -> None:
        assert not compile_pattern(CUCUMBER, "regex", "a", "g").evaluated
        assert not compile_pattern(CUCUMBER, "regex", "a", "u").evaluated
        assert compile_pattern(CUCUMBER, "regex", r"(?<n>a)").evaluated
        assert not compile_pattern(PYTEST_BDD, "regex", r"(?<n>a)").evaluated
        assert compile_pattern(PYTEST_BDD, "regex", r"(?P<n>a)").evaluated
        assert not compile_pattern(CUCUMBER, "regex", r"(?P<n>a)").evaluated
        for pattern in (r"(?=a)a", r"(?!a)b", r"(?<=a)b", r"\bword", r"(a)\1", r"(?i)a", r"a*+", r"a{,3}",
                        r"[[a]]", r"[]a]", r"[a-\d]", r"a**", r"*a", r"(?P<n>a)(?P=n)", r"\Aa"):
            assert not compile_pattern(PYTEST_BDD, "regex", pattern).evaluated, pattern
        assert not compile_pattern(CUCUMBER, "regex", r"\p{L}+").evaluated
        assert not compile_pattern(CUCUMBER, "regex", r"(").evaluated
        assert not compile_pattern(PYTEST_BDD, "regex", "a", "i").evaluated
        assert not compile_pattern(BEHAVE, "regex", "a").evaluated

    def test_a_pattern_the_extractor_could_not_read_keeps_its_reason(self) -> None:
        compiled = compile_pattern(CUCUMBER, "unknown", None, "", "computed pattern (identifier)")
        assert compiled.reason == "computed pattern (identifier)"


class TestSlowPatterns:
    """No pattern from a repository can hang the build.

    ``re`` is never run on them: they are parsed and simulated as a set of
    states. The time limit is far above the normal cost (milliseconds).
    """

    SLOW = [
        (r"^(a+)+$", "a" * 40 + "!"),
        (r"^(a|a)*$", "a" * 40 + "!"),
        (r"^(a|aa)+$", "a" * 40 + "!"),
        (r"^(\w+\s?)*$", "word " * 8 + "!"),
        (r"^(.*)*x$", "a" * 60),
        (r"^(a*)*$", "a" * 40 + "!"),
        (r"(x+x+)+y", "x" * 40),
        (r"^\d+\d+\d+\d+$", "1" * 60 + "x"),
        (r"(a?){50}a{50}", "a" * 50),
        ("(a|a)?" * 26 + "b", "a" * 26),
        ("a?" * 25 + "a" * 25, "a" * 25),
        ("(.*)" * 20 + "x", "a" * 150),
        (".*" * 30 + "x", "a" * 150),
        ("(a|b|ab)*c" * 3, "ab" * 60),
        ("(a{1,20}){1,10}b", "a" * 100),
        (r"^(([a-z])+.)+[A-Z]([a-z])+$", "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa!"),
        (r"(?:x*)*y", "x" * 150),
    ]

    @pytest.mark.parametrize("pattern,text", SLOW)
    def test_known_slow_patterns_finish_at_once(self, pattern: str, text: str) -> None:
        started = time.perf_counter()
        for flavor in (CUCUMBER, PYTEST_BDD):
            compiled = compile_pattern(flavor, "regex", pattern)
            assert compiled.evaluated, (flavor, pattern, compiled.reason)
            assert compiled.matches(text) in (True, False)
            result = Matcher([StepDef("d", flavor, None, "regex", pattern)]).match(None, text)
            assert result.status in ("matched", "unmatched")
        # A backtracking engine takes hours on several of these.
        assert time.perf_counter() - started < 2.0

    def test_the_answers_of_the_slow_patterns_are_right(self) -> None:
        def js(pattern: str, text: str) -> bool:
            return compile_pattern(CUCUMBER, "regex", pattern).matches(text)

        def py(pattern: str, text: str) -> bool:
            return compile_pattern(PYTEST_BDD, "regex", pattern).matches(text)

        assert not js("(a|a)?" * 26 + "b", "a" * 26)
        assert js("a?" * 25 + "a" * 25, "a" * 25) and py("a?" * 25 + "a" * 25, "a" * 25)
        assert not py("a?" * 25 + "a" * 25, "a" * 24), "fullmatch needs 25"
        assert not js(r"^(a+)+$", "a" * 40 + "!") and js(r"^(a+)+$", "a" * 40)
        assert js("(.*)" * 20 + "x", "a" * 100 + "x") and not js("(.*)" * 20 + "x", "a" * 100)

    def test_expressions_and_parse_patterns_with_many_wildcards_are_cheap(self) -> None:
        started = time.perf_counter()
        for text in ("{}" * 60 + "x", "{} " * 40 + "x", "{int}" * 40 + "x", "{string}{}" * 15 + "x"):
            compiled = compile_pattern(CUCUMBER, "expression", text)
            assert compiled.evaluated, (text, compiled.reason)
            assert not compiled.matches("a" * 150), text
        for kind in ("parse", "cfparse"):
            for text in ("{}" * 60 + "x", "{:d}" * 5 + "{}" * 20 + "x"):
                compiled = compile_pattern(PYTEST_BDD, kind, text)
                assert compiled.evaluated, (text, compiled.reason)
                assert not compiled.matches("a" * 150), text
        assert time.perf_counter() - started < 2.0

    def test_harmless_patterns_stay_evaluated(self) -> None:
        for pattern in (r"^I have (\d+) cukes$", r"^(?:a|b) and (\w+)$", r"(x+)y", r"^a{2,5}b?$"):
            assert compile_pattern(CUCUMBER, "regex", pattern).evaluated, pattern
            assert compile_pattern(PYTEST_BDD, "regex", pattern).evaluated, pattern

    def test_limits_on_pattern_states_depth_and_text(self) -> None:
        assert "longer" in compile_pattern(PYTEST_BDD, "regex", "a" * 400).reason
        assert not compile_pattern(CUCUMBER, "expression", "x" * 400).evaluated
        assert "states" in compile_pattern(PYTEST_BDD, "regex", "(a{100}){100}").reason
        assert "states" in compile_pattern(PYTEST_BDD, "regex", "a{100}" * 11).reason
        assert compile_pattern(PYTEST_BDD, "regex", "a{100}" * 9).evaluated
        assert "above" in compile_pattern(PYTEST_BDD, "regex", "a{101}").reason
        assert "nested" in compile_pattern(PYTEST_BDD, "regex", "(" * 60 + "a" + ")" * 60).reason
        assert compile_pattern(PYTEST_BDD, "regex", "(" * 30 + "a" + ")" * 30).evaluated
        matcher = Matcher([StepDef("d", CUCUMBER, None, "expression", "short {int}")])
        assert matcher.match(None, "y" * 500).status == "unknown"

    def test_a_text_with_a_line_break_or_astral_character_is_not_answered(self) -> None:
        matcher = Matcher([StepDef("d", CUCUMBER, None, "regex", "a.c")])
        assert matcher.match(None, "abc").status == "matched"
        broken = matcher.match(None, "a\nc")
        assert broken.status == "unknown" and "line break" in broken.reason
        assert matcher.match(None, "a\U0001F600c").status == "unknown", "JavaScript counts UTF-16 units"
        py = Matcher([StepDef("d", PYTEST_BDD, None, "regex", "a.c")])
        assert py.match(None, "a\U0001F600c").status == "matched"

    def test_the_total_budget_makes_the_remaining_steps_unknown_in_a_fixed_order(self) -> None:
        definitions = [
            StepDef("p", CUCUMBER, None, "expression", "count {int} things"),
            StepDef("x", CUCUMBER, None, "expression", "plain text"),
        ]

        compile_cost = Matcher(definitions, Meter(10**9)).meter.work
        assert compile_cost > 0, "compiling is charged to the budget"

        def run(extra: int) -> list[tuple[str, str | None]]:
            limit = 10**9 if extra > 10**8 else compile_cost + extra
            matcher = Matcher(definitions, Meter(limit))
            out = []
            for n in range(40):
                result = matcher.match(None, f"count {n} things")
                out.append((result.status, result.reason))
            out.append((matcher.match(None, "plain text").status, None))
            return out

        full = run(10**9)
        assert {status for status, _ in full[:40]} == {"matched"}
        cut = run(300)
        assert cut == run(300), "the same input gives the same answer"
        statuses = [status for status, _ in cut[:40]]
        first = statuses.index("unknown")
        assert 0 < first < 40
        assert set(statuses[:first]) == {"matched"} and set(statuses[first:]) == {"unknown"}
        assert "limit" in cut[first][1]
        assert cut[40][0] == "matched", "a plain text pattern is looked up, not simulated"

    def test_many_steps_times_many_heavy_definitions_stay_within_the_time(self) -> None:
        started = time.perf_counter()
        definitions = [
            StepDef(f"d{i:04d}", CUCUMBER, None, "regex", "(?:[ab]|[ac]){1,100}(?:a?|b?){1,30}z" + str(i))
            for i in range(1000)
        ]
        meter = Meter()
        matcher = Matcher(definitions, meter)
        statuses = {matcher.match(None, "a" * 150 + str(n)).status for n in range(10000)}
        assert "unknown" in statuses and statuses <= {"unmatched", "unknown"}
        assert meter.work < 11_000_000
        assert time.perf_counter() - started < 20.0

    def test_a_class_with_many_items_costs_no_more_than_a_small_one(self) -> None:
        pattern = "[" + "".join(chr(0x4E00 + i) for i in range(120)) + "]{100}x"
        started = time.perf_counter()
        compiled = compile_pattern(PYTEST_BDD, "regex", pattern)
        assert compiled.evaluated
        assert not compiled.matches("丁" * 150)
        assert time.perf_counter() - started < 1.0

    def test_plain_text_is_looked_up_not_simulated(self) -> None:
        meter = Meter()
        matcher = Matcher([StepDef(f"d{i}", CUCUMBER, None, "expression", f"step {i}") for i in range(500)], meter)
        compiled = meter.work
        for i in range(500):
            assert matcher.match(None, f"step {i}").status == "matched"
        assert meter.work == compiled, "matching them cost nothing, only compiling did"

    def test_the_engine_reads_nothing_through_re(self) -> None:
        """No call of ``re`` compiles a repository pattern: the module has no ``re.compile``."""
        import inspect

        from agentic_pipeline.repo_graph import stepmatch

        source = inspect.getsource(stepmatch)
        assert "re.compile(value" not in source and "re.fullmatch(" not in source
        assert "re.search(" not in source and "re.match(" not in source


# --------------------------------------------------------------------------
# The engine against Python's re, on random small patterns
# --------------------------------------------------------------------------

_ATOMS = ["a", "b", "A", "1", " ", "_", "-", ".", r"\d", r"\w", r"\s", r"\D", r"\W", r"\S", r"\.", r"\-",
          "[ab]", "[^a1]", "[a-c]", r"[\d_]", r"[^\s]", "[A-Cb]", r"[\w-]", "[.]", "[+-]", r"\x61"]
_EXTRA = ["é", "É", "٣", " "]


def _random_pattern(rng: random.Random, depth: int = 0) -> str:
    branches = []
    for _ in range(rng.choice([1, 1, 1, 2, 3])):
        pieces = []
        for _ in range(rng.choice([0, 1, 2, 2, 3, 4])):
            roll = rng.random()
            if roll < 0.07:
                pieces.append(rng.choice(["^", "$"]))
                continue
            if roll < 0.28 and depth < 3:
                inner = _random_pattern(rng, depth + 1)
                atom = "(" + inner + ")" if rng.random() < 0.5 else "(?:" + inner + ")"
            else:
                atom = rng.choice(_ATOMS)
            # A repeated group may hold a repetition: `re` backtracks exponentially
            # on some of these, so the reference runs in `_Reference`, with a timeout.
            if rng.random() < 0.4:
                atom += rng.choice(["*", "+", "?", "{2}", "{1,2}", "{0,3}", "{2,}", "{0}"])
                if rng.random() < 0.3:
                    atom += "?"
            pieces.append(atom)
        branches.append("".join(pieces))
    return "|".join(branches)


def _random_text(rng: random.Random, alphabet: str) -> str:
    return "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 7)))


_REFERENCE_WORKER = """
import json, re, sys
for line in sys.stdin:
    pattern, flags, whole, texts = json.loads(line)
    try:
        compiled = re.compile(pattern, flags)
        answer = [
            (compiled.fullmatch(t) if whole else compiled.search(t)) is not None for t in texts
        ]
    except re.error as error:
        answer = {"error": str(error)}
    sys.stdout.write(json.dumps(answer) + "\\n")
    sys.stdout.flush()
"""


class _Reference:
    """Python's `re` in a child process that is killed when one answer takes too long.

    `re` backtracks, and a repeated group that holds a repetition can take
    exponential time on it. One child answers many cases; a case that does not
    answer within `timeout` seconds gives None (it is skipped, never a
    difference) and the child is replaced. `close` always kills the child.
    """

    def __init__(self, timeout: float = 1.0) -> None:
        self.timeout = timeout
        self.process: subprocess.Popen[bytes] | None = None
        self.lines: queue.Queue[bytes] = queue.Queue()

    def __enter__(self) -> "_Reference":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _start(self) -> None:
        self.lines = lines = queue.Queue()
        process = subprocess.Popen(
            [sys.executable, "-I", "-c", _REFERENCE_WORKER],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        self.process = process

        def read() -> None:
            assert process.stdout is not None
            for line in process.stdout:
                lines.put(line)
            lines.put(b"")

        threading.Thread(target=read, daemon=True).start()

    def close(self) -> None:
        process, self.process = self.process, None
        if process is None:
            return
        process.kill()
        process.wait()
        for pipe in (process.stdin, process.stdout):
            if pipe is not None:
                pipe.close()

    def ask(self, pattern: str, flags: int, whole: bool, texts: list[str]) -> list[bool] | None:
        if self.process is None:
            self._start()
        assert self.process is not None and self.process.stdin is not None
        request = json.dumps([pattern, int(flags), whole, texts]) + "\n"
        try:
            self.process.stdin.write(request.encode("ascii"))
            self.process.stdin.flush()
            line = self.lines.get(timeout=self.timeout)
        except (queue.Empty, OSError):
            self.close()
            return None
        answer = json.loads(line) if line else None
        if isinstance(answer, dict):
            raise AssertionError((pattern, answer["error"]))
        if answer is None:
            self.close()
        return answer


#: A larger share of cases whose reference timed out would make the test empty.
MAX_SKIPPED_SHARE = 0.05


class TestEngineAgainstRe:
    ASCII = "abAB1 _-.+"

    @staticmethod
    def _compare_python(compile_fn, count: int, seed: int) -> tuple[int, int, list[tuple[str, str]]]:
        """Cases checked, patterns skipped (reference timed out) and the differences."""
        rng = random.Random(seed)
        checked = skipped = 0
        differences: list[tuple[str, str]] = []
        with _Reference() as reference:
            for _ in range(count):
                pattern = _random_pattern(rng)
                if len(pattern) > 300:
                    continue
                texts = [_random_text(rng, TestEngineAgainstRe.ASCII + "".join(rng.sample(_EXTRA, 2)))
                         for _ in range(6)]
                expected = reference.ask(pattern, 0, True, texts)
                if expected is None:
                    skipped += 1
                    continue
                compiled = compile_fn(pattern)
                assert compiled.evaluated, (pattern, compiled.reason)
                for text, want in zip(texts, expected):
                    checked += 1
                    if compiled.matches(text) != want:
                        differences.append((pattern, text))
        return checked, skipped, differences

    def test_python_semantics_on_random_patterns(self, record_property) -> None:
        started = time.perf_counter()
        checked, skipped, differences = self._compare_python(
            lambda pattern: compile_pattern(PYTEST_BDD, "regex", pattern), 2500, 421
        )
        record_property("skipped_reference_patterns", skipped)
        print(f"python semantics: {checked} cases checked, {skipped} patterns skipped "
              f"(reference timed out), {time.perf_counter() - started:.1f} s")
        assert not differences, differences[:3]
        assert checked > 10000
        assert skipped <= 2500 * MAX_SKIPPED_SHARE, skipped

    def test_a_wrong_matcher_is_caught(self) -> None:
        class Wrong:
            evaluated = True
            reason = None

            def __init__(self, inner) -> None:
                self.inner = inner

            def matches(self, text: str) -> bool:
                return self.inner.matches(text[:-1] if len(text) > 3 else text)

        _, _, differences = self._compare_python(
            lambda pattern: Wrong(compile_pattern(PYTEST_BDD, "regex", pattern)), 300, 421
        )
        assert differences

    def test_a_reference_that_hangs_is_skipped_and_leaves_no_process(self) -> None:
        with _Reference(timeout=0.5) as reference:
            assert reference.ask("(a+)+$", 0, True, ["a" * 40 + "b"]) is None
            process = reference.process
            assert process is None  # the child was killed, not left running
            assert reference.ask("a+", 0, True, ["aa", "b"]) == [True, False]
            process = reference.process
            assert process is not None and process.poll() is None
        assert process.poll() is not None

    def test_javascript_semantics_on_random_patterns(self, record_property) -> None:
        import re

        rng = random.Random(422)
        skipped = checked = 0
        with _Reference() as reference:
            for _ in range(2500):
                pattern = _random_pattern(rng)
                if len(pattern) > 300:
                    continue
                for flags, js_flags in ((0, ""), (re.IGNORECASE, "i")):
                    texts = [_random_text(rng, self.ASCII) for _ in range(4)]
                    expected = reference.ask(pattern, re.ASCII | flags, False, texts)
                    if expected is None:
                        skipped += 1
                        continue
                    compiled = compile_pattern(CUCUMBER, "regex", pattern, js_flags)
                    assert compiled.evaluated, (pattern, js_flags, compiled.reason)
                    for text, want in zip(texts, expected):
                        checked += 1
                        assert compiled.matches(text) == want, (pattern, js_flags, text)
        record_property("skipped_reference_patterns", skipped)
        print(f"javascript semantics: {checked} cases checked, {skipped} skipped (reference timed out)")
        assert checked > 10000
        assert skipped <= 5000 * MAX_SKIPPED_SHARE, skipped

    def test_parse_format_is_a_whole_case_insensitive_match(self) -> None:
        import re

        rng = random.Random(423)
        pieces = [("{}", ".+"), ("{n:d}", r"[-+ ]?\d+"), ("{x:w}", r"\w+"), ("{f:f}", r"[-+ ]?\d+\.\d+"),
                  ("a", "a"), ("B", "B"), (" ", " "), ("{{", r"\{"), (".", r"\.")]
        for _ in range(1500):
            chosen = [rng.choice(pieces) for _ in range(rng.randint(1, 5))]
            names = [p for p, _ in chosen if p.startswith("{") and p != "{{" and p != "{}"]
            if len(set(names)) != len(names):
                continue
            text = "".join(p for p, _ in chosen)
            regex = "".join(r for _, r in chosen)
            compiled = compile_pattern(PYTEST_BDD, "parse", text)
            if not compiled.evaluated:
                continue
            reference = re.compile(regex, re.IGNORECASE | re.DOTALL)
            for _ in range(5):
                step = _random_text(rng, "aAbB1 .-+{f")
                assert compiled.matches(step) == (reference.fullmatch(step) is not None), (text, step)

    def test_javascript_differs_from_python_where_the_tools_differ(self) -> None:
        for pattern, text in ((r"\d", "٣"), (r"\w", "é"), (r"a$", "a")):
            js = compile_pattern(CUCUMBER, "regex", pattern).matches(text)
            py = compile_pattern(PYTEST_BDD, "regex", pattern).matches(text)
            assert js is (pattern == r"a$") and py is True
        assert compile_pattern(CUCUMBER, "regex", r"^\s$").matches(" ")
        assert compile_pattern(CUCUMBER, "regex", r"^\s$").matches("﻿")
        assert not compile_pattern(CUCUMBER, "regex", r"^\s$").matches("\x1c")
        assert compile_pattern(PYTEST_BDD, "regex", r"\s").matches("\x1c")
        assert not compile_pattern(CUCUMBER, "regex", "^k$", "i").matches("K")
        assert compile_pattern(CUCUMBER, "regex", "^É$", "i").matches("é")


class TestMatching:
    @staticmethod
    def _matcher(*defs: tuple[str, str, str | None, str, str]) -> Matcher:
        return Matcher([StepDef(i, f, k, kind, v) for i, f, k, kind, v in defs])

    def test_keyword_does_not_matter_in_cucumber(self) -> None:
        matcher = self._matcher(("d", CUCUMBER, None, "expression", "x"))
        for keyword in ("given", "when", "then"):
            assert matcher.match(keyword, "x").status == "matched"

    def test_keyword_matters_in_pytest_bdd_and_behave(self) -> None:
        matcher = self._matcher(
            ("g", PYTEST_BDD, "given", "literal", "x"),
            ("w", BEHAVE, "when", "parse", "x"),
            ("s", BEHAVE, None, "parse", "y"),
        )
        assert [d.id for d in matcher.match("given", "x").definitions] == ["g"]
        assert [d.id for d in matcher.match("when", "x").definitions] == ["w"]
        assert matcher.match("then", "x").status == "unmatched"
        assert matcher.match("then", "y").status == "matched", "behave step ignores the keyword"

    def test_and_and_but_take_the_keyword_before_them_and_star_has_none(self) -> None:
        assert effective_keywords(["Given", "And", "When", "But", "*", "Then", "And"]) == [
            "given", "given", "when", "when", None, "then", "then",
        ]
        assert effective_keywords(["And", "Given"]) == [None, "given"]

    def test_a_leading_and_is_unknown_when_only_a_keyed_definition_matches(self) -> None:
        matcher = self._matcher(("g", PYTEST_BDD, "given", "literal", "x"))
        result = matcher.match(None, "x")
        assert result.status == "unknown" and "leading" in result.reason

    def test_matched_ambiguous_unmatched_unknown(self) -> None:
        matcher = self._matcher(
            ("a", CUCUMBER, None, "expression", "same"),
            ("b", CUCUMBER, None, "regex", "^same$"),
            ("c", CUCUMBER, None, "expression", "only {int}"),
            ("u", CUCUMBER, None, "expression", "custom {thing}"),
        )
        assert matcher.match("given", "only 3").status == "matched"
        ambiguous = matcher.match("given", "same")
        assert ambiguous.status == "ambiguous"
        assert [d.id for d in ambiguous.definitions] == ["a", "b"]
        unknown = matcher.match("given", "something else")
        assert unknown.status == "unknown"
        assert [d.id for d in unknown.definitions] == ["u"]
        assert Matcher([StepDef("x", CUCUMBER, None, "expression", "a")]).match(
            "given", "b"
        ).status == "unmatched"

    def test_a_definition_that_was_not_evaluated_never_hides_a_match(self) -> None:
        matcher = self._matcher(
            ("a", CUCUMBER, None, "expression", "x"),
            ("u", CUCUMBER, None, "expression", "{thing} y"),
        )
        assert matcher.match("given", "x").status == "matched"

    def test_readme_short_literals_are_unindexed_and_a_cut_definition_makes_single_hits_unknown(self) -> None:
        # README: fewer than 3 characters of literal text is unindexed ...
        short = self._matcher(
            ("a", CUCUMBER, None, "expression", "{int} {string}"),
            ("b", CUCUMBER, None, "expression", "a {int}"),
            ("c", CUCUMBER, None, "expression", "abc {int}"),
            ("d", CUCUMBER, None, "expression", "{word}(s)"),
        )
        fit = short._fit_of(None)
        names = {id_: n for n, (d, _) in enumerate(fit.live) for id_ in [d.id]}
        # (those with a prefilter are in ``shaped``, the others in ``unindexed``)
        unkeyed = sorted([*fit.unindexed, *(p for _, ps in fit.shaped.values() for p in ps)])
        assert sorted(names[i] for i in ("a", "b", "d")) == unkeyed
        assert names["c"] not in unkeyed
        # ... and a definition the compile budget cut makes a single hit unknown.
        cut = Matcher([
            StepDef("a", CUCUMBER, None, "expression", "a plain step"),
            StepDef("b", CUCUMBER, None, "expression", "another {int} step", "", None, NOT_EVALUATED_LIMIT),
        ])
        found = cut.match("given", "a plain step")
        assert (found.status, found.reason) == ("unknown", LIMIT_REASON)

    def test_a_keyed_unevaluated_definition_of_another_keyword_cannot_match(self) -> None:
        matcher = Matcher([StepDef("u", PYTEST_BDD, "given", "unknown", None, "", "computed")])
        assert matcher.match("when", "x").status == "unmatched"
        assert matcher.match("given", "x").status == "unknown"


def _steps(*items: tuple[str, str, int]) -> list[dict]:
    return [{"keyword": k, "text": t, "line": n} for k, t, n in items]


class TestScenarioMatching:
    def test_background_steps_are_matched_for_the_scenario(self) -> None:
        matcher = Matcher([
            StepDef("bg", CUCUMBER, None, "expression", "setup"),
            StepDef("s", CUCUMBER, None, "expression", "act"),
        ])
        linked, problems = match_scenario(
            matcher, _steps(("Given", "setup", 3)), _steps(("When", "act", 7))
        )
        assert {k: v.lines for k, v in linked.items()} == {"bg": [3], "s": [7]}
        assert problems == []

    def test_outline_steps_are_matched_per_example_row(self) -> None:
        matcher = Matcher([
            StepDef("one", CUCUMBER, None, "expression", "I eat 1"),
            StepDef("two", CUCUMBER, None, "expression", "I eat 2"),
        ])
        examples = [{"header": ["n"], "rows": [["1"], ["2"], ["3"]], "truncated": False}]
        linked, problems = match_scenario(
            matcher, [], _steps(("When", "I eat <n>", 5)), examples
        )
        assert sorted(linked) == ["one", "two"]
        assert [(p["line"], p["status"]) for p in problems] == [(5, "unmatched")]

    def test_rows_beyond_the_limit_make_a_parameterised_step_unknown_not_matched(self) -> None:
        matcher = Matcher([StepDef("one", CUCUMBER, None, "expression", "I eat {int}")])
        examples = [{"header": ["n"], "rows": [["1"]], "truncated": True}]
        linked, problems = match_scenario(matcher, [], _steps(("When", "I eat <n>", 5)), examples)
        assert sorted(linked) == ["one"]
        assert [p["status"] for p in problems] == ["unknown"]

    def test_an_outline_without_rows_is_matched_as_written(self) -> None:
        matcher = Matcher([StepDef("d", CUCUMBER, None, "expression", "I eat <n>")])
        linked, _ = match_scenario(matcher, [], _steps(("When", "I eat <n>", 5)), [])
        assert sorted(linked) == ["d"]


# --------------------------------------------------------------------------
# The Gherkin reader
# --------------------------------------------------------------------------

RULES = """\
Feature: Rules
  Background:
    Given feature background

  Scenario: top level
    When top

  Rule: first
    Background:
      Given rule background

    Scenario Outline: in rule
      When <a> and <b>
        | a | b |
        | data table | row |
      Then doc
        \"\"\"
        Given not a step
        \"\"\"

      Examples: one
        | a | b |
        | 1 | 2 |
        | 3 | x \\| y |

      Examples: two
        | a | b |
        | 5 | 6 |

  Rule: second
    Scenario: elsewhere
      Then plain
"""


class TestGherkin:
    def test_background_of_the_feature_and_of_the_rule_belong_to_their_scenarios(self) -> None:
        feature = parse_feature(RULES)
        by_name = {s.name: s for s in feature.scenarios}

        assert [s.text for s in by_name["top level"].background] == ["feature background"]
        assert [s.text for s in by_name["in rule"].background] == [
            "feature background", "rule background",
        ]
        assert [s.text for s in by_name["elsewhere"].background] == ["feature background"]

    def test_data_table_and_doc_string_lines_are_not_steps(self) -> None:
        scenario = next(s for s in parse_feature(RULES).scenarios if s.name == "in rule")

        assert [(s.keyword, s.text) for s in scenario.steps] == [
            ("When", "<a> and <b>"), ("Then", "doc"),
        ]

    def test_example_tables_keep_header_and_rows(self) -> None:
        scenario = next(s for s in parse_feature(RULES).scenarios if s.name == "in rule")

        assert [(t.header, t.rows) for t in scenario.examples] == [
            (("a", "b"), (("1", "2"), ("3", "x | y"))),
            (("a", "b"), (("5", "6"),)),
        ]

    def test_example_rows_are_limited(self) -> None:
        rows = "\n".join(f"      | {i} |" for i in range(250))
        text = f"Feature: F\n  Scenario Outline: o\n    When <n>\n    Examples:\n      | n |\n{rows}\n"
        scenario = parse_feature(text).scenarios[0]

        assert len(scenario.examples[0].rows) == 100
        assert scenario.examples[0].truncated


# --------------------------------------------------------------------------
# Small repositories
# --------------------------------------------------------------------------

LIB_TS = """\
export function cook(n: number): number {
  return n;
}

export function plate(): string {
  return 'plate';
}

export function untouched(): number {
  return 0;
}
"""

STEPS_TS = """\
import { Given as G, When, Then, defineStep } from '@cucumber/cucumber';
import * as cucumber from '@cucumber/cucumber';
import { cook, plate } from '../../src/lib';

G('I have {int} cukes', async function (n: number) {
  cook(n);
});

When(/^I eat (\\d+)$/, () => {
  plate();
});

Then('it works', function () {});
Then('twice', () => {});
Then('twice', () => {});
defineStep('anything goes', () => {});
cucumber.Given('namespaced', () => {});
When(`template`, () => {});
When('a' + 'b', () => {});
When('custom {color}', () => {});
"""

FEATURE = """\
Feature: Cukes
  Background:
    Given I have 5 cukes

  Scenario: first
    When I eat 3
    Then it works
    And nothing like this
    Then twice

  Scenario: second
    When I eat 4
    Then it works
"""


def _w(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8"))
    return path


def _cucumber_repo(tmp_path: Path, name: str = "app") -> Path:
    repo = tmp_path / name
    _w(repo / "src" / "lib.ts", LIB_TS)
    _w(repo / "features" / "support" / "steps.ts", STEPS_TS)
    _w(repo / "features" / "cukes.feature", FEATURE)
    return repo


@pytest.fixture(params=["duckdb", "sqlite"])
def backend(request, monkeypatch) -> str:
    if request.param == "sqlite":
        monkeypatch.setattr(storage, "duckdb_available", lambda: False)
    else:
        pytest.importorskip("duckdb")
    return request.param


@pytest.fixture(autouse=True)
def _tree_sitter() -> None:
    if not extraction.tier_a_available():
        pytest.skip("tree-sitter is not installed")


def _fm(report, name: str = "Cukes") -> dict:
    return query_graph(report.store_path, "feature-map", name)["features"][0]


def _scenario(entry: dict, name: str) -> dict:
    return next(s for s in entry["scenarios"] if s["name"] == name)


def _patterns(scenario: dict) -> list[str]:
    return [d["name"] for d in scenario["step_definitions"]]


def _edges(report, edge_type: str) -> list[tuple]:
    store = GraphStore.open(report.store_path, mode="read")
    try:
        return [
            tuple(r) for r in store.connection.execute(
                "SELECT src, dst, resolved, confidence, pass_name, span_start, props_json "
                f"FROM edges WHERE type = '{edge_type}' ORDER BY src, dst"
            ).fetchall()
        ]
    finally:
        store.close()


class TestCucumberRepository:
    def test_a_definition_matched_by_two_scenarios_links_to_both(self, tmp_path: Path, backend: str) -> None:
        report = build_graph(_cucumber_repo(tmp_path), incremental=False)

        entry = _fm(report)

        assert "/^I eat (\\d+)$/" in _patterns(_scenario(entry, "first"))
        assert "/^I eat (\\d+)$/" in _patterns(_scenario(entry, "second"))
        edges = _edges(report, "STEP_DEFINED_BY")
        eat = [e for e in edges if e[1].endswith("#step@L9C0")]
        assert len(eat) == 2
        assert {e[0].rsplit("/", 1)[-1] for e in eat} == {"first", "second"}

    def test_the_edge_carries_the_step_lines_and_a_lower_confidence_for_placeholders(
        self, tmp_path: Path, backend: str
    ) -> None:
        report = build_graph(_cucumber_repo(tmp_path), incremental=False)

        rows = {(e[0].rsplit("/", 1)[-1], e[1].rsplit("#", 1)[-1]): e for e in _edges(report, "STEP_DEFINED_BY")}

        parameterised = rows[("first", "step@L5C0")]
        assert (parameterised[2], parameterised[3], parameterised[4]) == ("syntactic", 0.8, "step-match")
        assert json.loads(parameterised[6])["lines"] == [3]
        plain = rows[("first", "step@L13C0")]
        assert plain[3] == 0.95
        assert json.loads(plain[6])["lines"] == [7]

    def test_unmatched_ambiguous_and_unknown_steps_are_listed_and_never_guessed(
        self, tmp_path: Path, backend: str
    ) -> None:
        report = build_graph(_cucumber_repo(tmp_path), incremental=False)

        first = _scenario(_fm(report), "first")

        assert [(s["line"], s["name"]) for s in first["ambiguous"]] == [(9, "twice")]
        assert len(first["ambiguous"][0]["candidates"]) == 2
        # `custom {color}` and the computed pattern were not evaluated and could
        # match, so the step with no match is unknown, not unmatched.
        assert [(s["line"], s["name"]) for s in first["unknown"]] == [(8, "nothing like this")]
        assert first["unmatched"] == []
        assert not any("twice" in p for p in _patterns(first))

    def test_without_unevaluated_definitions_a_step_with_no_match_is_unmatched(
        self, tmp_path: Path, backend: str
    ) -> None:
        repo = _cucumber_repo(tmp_path)
        _w(repo / "features" / "support" / "steps.ts", STEPS_TS.replace(
            "When('a' + 'b', () => {});\nWhen('custom {color}', () => {});\n", ""
        ))

        report = build_graph(repo, incremental=False)

        first = _scenario(_fm(report), "first")
        assert [s["name"] for s in first["unmatched"]] == ["nothing like this"]
        assert first["unknown"] == []

    def test_definitions_are_nodes_with_pattern_keyword_span_and_the_reason_when_not_evaluated(
        self, tmp_path: Path, backend: str
    ) -> None:
        report = build_graph(_cucumber_repo(tmp_path), incremental=False)
        store = GraphStore.open(report.store_path, mode="read")
        try:
            nodes = store.connection.execute(
                "SELECT name, span_start, span_end, props_json FROM nodes WHERE type = 'step' "
                "ORDER BY span_start"
            ).fetchall()
        finally:
            store.close()

        props = {n[0]: json.loads(n[3]) for n in nodes}
        assert len(nodes) == 10
        assert nodes[0][1:3] == (5, 7)
        assert props["'I have {int} cukes'"]["keyword"] == "Given", "the alias does not hide the keyword"
        assert props["'I have {int} cukes'"]["evaluated"] is True
        assert props["'anything goes'"]["keyword"] == "defineStep"
        assert props["'namespaced'"]["keyword"] == "Given"
        assert props["`template`"]["value"] == "template"
        computed = props["'a' + 'b'"]
        assert computed["evaluated"] is False and "computed" in computed["reason"]
        assert "{color}" in props["'custom {color}'"]["reason"]

    def test_code_a_step_calls_is_in_the_feature_map_of_the_feature(
        self, tmp_path: Path, backend: str
    ) -> None:
        report = build_graph(_cucumber_repo(tmp_path), incremental=False)

        entry = _fm(report)

        assert [c["name"] for c in entry["code"]] == ["cook", "plate"]
        assert entry["code"][0]["steps_total"] == 1
        top = query_graph(report.store_path, "feature-map", "Cukes")["code"]
        assert top["linked"] is True and top["step_definitions"] == 10
        assert top["step_definitions_not_evaluated"] == 2
        assert "static trace" in top["caveat"]

    def test_the_tests_query_shows_step_definitions_and_their_scenarios(
        self, tmp_path: Path, backend: str
    ) -> None:
        report = build_graph(_cucumber_repo(tmp_path), incremental=False)

        result = query_graph(report.store_path, "tests", "plate")

        test = result["symbols"][0]["tests"][0]
        assert test["type"] == "step" and test["name"] == "/^I eat (\\d+)$/"
        assert sorted(s["name"] for s in test["scenarios"]) == ["first", "second"]
        assert test["scenarios"][0]["lines"] == [6]

    def test_a_step_file_that_is_not_a_test_file_gets_no_edge_to_the_file_node(
        self, tmp_path: Path, backend: str
    ) -> None:
        report = build_graph(_cucumber_repo(tmp_path), incremental=False)

        tested = _edges(report, "TESTED_BY")

        assert tested and all("#step@" in e[1] for e in tested)

    def test_untouched_code_stays_untested(self, tmp_path: Path, backend: str) -> None:
        report = build_graph(_cucumber_repo(tmp_path), incremental=False)

        names = {s["name"] for s in query_graph(report.store_path, "untested", "")["symbols"]}

        assert "untouched" in names and "cook" not in names

    def test_a_repository_without_step_definitions_reports_nothing_unmatched(
        self, tmp_path: Path, backend: str
    ) -> None:
        repo = _cucumber_repo(tmp_path)
        (repo / "features" / "support" / "steps.ts").unlink()

        report = build_graph(repo, incremental=False)

        first = _scenario(_fm(report), "first")
        assert first["step_definitions"] == first["unmatched"] == first["unknown"] == []
        top = query_graph(report.store_path, "feature-map", "Cukes")["code"]
        assert top["step_definitions"] == 0 and "no step definition" in top["note"]

    def test_a_function_named_given_that_is_not_from_cucumber_is_not_a_step(
        self, tmp_path: Path, backend: str
    ) -> None:
        repo = _cucumber_repo(tmp_path)
        _w(repo / "features" / "support" / "fake.ts", (
            "import { Given } from './local';\n"
            "function When(p: string, f: () => void) {}\n"
            "Given('fake one', () => {});\nWhen('fake two', () => {});\n"
        ))

        report = build_graph(repo, incremental=False)

        store = GraphStore.open(report.store_path, mode="read")
        try:
            count = store.connection.execute(
                "SELECT COUNT(*) FROM nodes WHERE type = 'step' AND file LIKE '%fake.ts'"
            ).fetchone()[0]
        finally:
            store.close()
        assert count == 0

    def test_a_re_exported_given_is_not_a_step_where_it_is_exported_or_imported_again(
        self, tmp_path: Path, backend: str
    ) -> None:
        repo = _cucumber_repo(tmp_path)
        _w(repo / "features" / "support" / "bdd.ts", (
            "export { Given, When } from '@cucumber/cucumber';\n"
            "import { Then } from '@cucumber/cucumber';\n"
            "export { Then };\n"
        ))
        _w(repo / "features" / "support" / "again.ts", (
            "import { Given, Then as T } from './bdd';\n"
            "Given('again one', () => {});\nT('again two', () => {});\n"
        ))

        report = build_graph(repo, incremental=False)

        store = GraphStore.open(report.store_path, mode="read")
        try:
            files = [r[0] for r in store.connection.execute(
                "SELECT DISTINCT file FROM nodes WHERE type = 'step'"
            ).fetchall()]
        finally:
            store.close()
        assert files == ["features/support/steps.ts"], "the import decides, a re-export is not followed"

    def test_default_and_namespace_imports_and_aliases_of_the_package_work(
        self, tmp_path: Path, backend: str
    ) -> None:
        repo = tmp_path / "ns"
        _w(repo / "features" / "support" / "a.ts", (
            "import * as cuke from '@cucumber/cucumber';\n"
            "import { Given as Gv, defineStep as Def } from '@cucumber/cucumber';\n"
            "cuke.Then('ns then', () => {});\nGv('aliased given', () => {});\nDef('aliased define', () => {});\n"
            "cuke.Before(() => {});\n"
        ))
        _w(repo / "features" / "support" / "b.py", (
            "import pytest_bdd as bdd\nfrom pytest_bdd import parsers as p\n\n\n"
            "@bdd.given(p.parse('py {n:d}'))\ndef one():\n    return 1\n\n\n"
            "@bdd.scenario('x.feature', 'y')\ndef scen():\n    return 1\n"
        ))
        _w(repo / "f.feature", "Feature: F\n  Scenario: s\n    Given aliased given\n    Then ns then\n")

        report = build_graph(repo, incremental=False)

        store = GraphStore.open(report.store_path, mode="read")
        try:
            names = sorted(r[0] for r in store.connection.execute(
                "SELECT name FROM nodes WHERE type = 'step'"
            ).fetchall())
        finally:
            store.close()
        assert names == [
            "'aliased define'", "'aliased given'", "'ns then'", "p.parse('py {n:d}')",
        ]


PY_STEPS = """\
import re
import pytest_bdd
from pytest_bdd import given as g, when, then, parsers
from app.lib import cook, plate


@g("I have cukes")
def have():
    cook()


@when(parsers.parse("I eat {n:d} of them"), target_fixture="eaten")
@when("I eat one")
def eat(n=1):
    plate()


@then(parsers.re(r"it is (?P<state>\\w+)"))
def state():
    return 1


@then(re.compile(r"compiled"))
def compiled():
    return 1


@pytest_bdd.then("namespaced")
def namespaced():
    return 1


@then(f"computed {1}")
def computed():
    return 1


@then("shared")
def shared_a():
    return 1


@then("shared")
def shared_b():
    return 1


@given("not imported")
def not_imported():
    return 1
"""

PY_FEATURE = """\
Feature: Py cukes
  Scenario: py first
    Given I have cukes
    When I eat 5 of them
    Then it is fine
    And compiled
    And namespaced
    And shared
    And never defined
    When I eat one
    Then not imported
"""


def _py_repo(tmp_path: Path, name: str = "pyapp") -> Path:
    repo = tmp_path / name
    _w(repo / "app" / "__init__.py", "")
    _w(repo / "app" / "lib.py", "def cook():\n    return 1\n\n\ndef plate():\n    return 2\n")
    _w(repo / "steps" / "test_steps.py", PY_STEPS)
    _w(repo / "features" / "py.feature", PY_FEATURE)
    return repo


class TestPytestBddRepository:
    def test_each_pattern_form_and_the_keyword_rules(self, tmp_path: Path, backend: str) -> None:
        report = build_graph(_py_repo(tmp_path), incremental=False)

        scenario = _scenario(_fm(report, "Py cukes"), "py first")

        linked = {d["name"]: d["lines"] for d in scenario["step_definitions"]}
        assert linked['"I have cukes"'] == [3]
        assert linked['parsers.parse("I eat {n:d} of them")'] == [4]
        assert linked['"I eat one"'] == [10]
        assert linked['parsers.re(r"it is (?P<state>\\w+)")'] == [5]
        assert linked['re.compile(r"compiled")'] == [6]
        assert linked['"namespaced"'] == [7], "And takes the keyword Then"
        assert [(s["line"], s["name"]) for s in scenario["ambiguous"]] == [(8, "shared")]
        # Not given by pytest_bdd: `given` was never imported, so nothing defines it.
        names = {s["name"] for s in scenario["unknown"] + scenario["unmatched"]}
        assert {"never defined", "not imported"} <= names

    def test_the_computed_pattern_is_kept_not_evaluated_with_a_reason(self, tmp_path: Path, backend: str) -> None:
        report = build_graph(_py_repo(tmp_path), incremental=False)
        store = GraphStore.open(report.store_path, mode="read")
        try:
            rows = store.connection.execute(
                "SELECT name, props_json FROM nodes WHERE type = 'step' ORDER BY span_start, id"
            ).fetchall()
        finally:
            store.close()

        props = {name: json.loads(raw) for name, raw in rows}
        assert len(rows) == 9
        computed = props['f"computed {1}"']
        assert computed["evaluated"] is False and "f-string" in computed["reason"]
        assert all(p["flavor"] == "pytest-bdd" for p in props.values())

    def test_stacked_decorators_give_one_node_each_and_both_get_the_calls(
        self, tmp_path: Path, backend: str
    ) -> None:
        report = build_graph(_py_repo(tmp_path), incremental=False)

        result = query_graph(report.store_path, "tests", "plate")

        names = sorted(t["name"] for t in result["symbols"][0]["tests"])
        assert names == ['"I eat one"', 'parsers.parse("I eat {n:d} of them")']

    def test_code_called_by_a_python_step_is_in_the_feature_map(self, tmp_path: Path, backend: str) -> None:
        report = build_graph(_py_repo(tmp_path), incremental=False)

        assert sorted(c["name"] for c in _fm(report, "Py cukes")["code"]) == ["cook", "plate"]


BEHAVE_STEPS = """\
from behave import given, when, then, step, use_step_matcher


@given("I have {n:d} items")
def have(context, n):
    return 1


@step("it is shared")
def shared(context):
    return 1
"""

BEHAVE_FEATURE = """\
Feature: Behave
  Scenario: b
    Given I have 3 items
    Then it is shared
    When it is shared
    Then I have 3 items
"""


class TestBehaveRepository:
    def test_given_keyword_matters_and_step_does_not(self, tmp_path: Path, backend: str) -> None:
        repo = tmp_path / "bh"
        _w(repo / "features" / "steps" / "s.py", BEHAVE_STEPS.replace(", use_step_matcher", ""))
        _w(repo / "features" / "b.feature", BEHAVE_FEATURE)

        report = build_graph(repo, incremental=False)

        scenario = _scenario(_fm(report, "Behave"), "b")
        assert {d["name"]: d["lines"] for d in scenario["step_definitions"]} == {
            '"I have {n:d} items"': [3], '"it is shared"': [4, 5],
        }
        assert [s["line"] for s in scenario["unmatched"]] == [6]

    def test_use_step_matcher_makes_every_behave_pattern_unknown(self, tmp_path: Path, backend: str) -> None:
        repo = tmp_path / "bh"
        _w(repo / "features" / "steps" / "s.py", BEHAVE_STEPS + "\nuse_step_matcher('re')\n")
        _w(repo / "features" / "b.feature", BEHAVE_FEATURE)

        report = build_graph(repo, incremental=False)

        scenario = _scenario(_fm(report, "Behave"), "b")
        assert scenario["step_definitions"] == []
        assert {s["line"] for s in scenario["unknown"]} == {3, 4, 5, 6}


# --------------------------------------------------------------------------
# The rest of the graph is as it was
# --------------------------------------------------------------------------


class TestOtherResultsAreUnchanged:
    def test_whole_graph_readers_see_no_step_nodes_and_no_step_edges(
        self, tmp_path: Path, backend: str
    ) -> None:
        report = build_graph(_cucumber_repo(tmp_path), incremental=False)
        store = GraphStore.open(report.store_path, mode="read")
        try:
            nodes, edges = store.all_nodes(), store.all_edges()
            facts = store.all_facts()
        finally:
            store.close()

        assert not [n for n in nodes if n["type"] == "step"]
        assert not [e for e in edges if e["type"] in ("TESTED_BY", "STEP_DEFINED_BY")]
        assert facts["nodes"] == nodes
        assert not [e for e in facts["edges"] if e["type"] in ("TESTED_BY", "STEP_DEFINED_BY")]
        assert not [e for e in edges if "#step@" in e["src"] + e["dst"]]

    def test_the_graph_of_a_repo_without_the_step_file_is_the_same_but_for_the_step_file(
        self, tmp_path: Path, backend: str
    ) -> None:
        with_steps = build_graph(_cucumber_repo(tmp_path, "a"), incremental=False)
        without = _cucumber_repo(tmp_path, "b")
        _w(without / "features" / "support" / "steps.ts", "export const x = 1;\n")
        plain = build_graph(without, incremental=False)

        def shape(report) -> tuple:
            store = GraphStore.open(report.store_path, mode="read")
            try:
                return (
                    sorted(n["type"] for n in store.all_nodes() if n["file"] != "features/support/steps.ts"),
                    sorted(
                        (e["type"]) for e in store.all_edges()
                        if "steps.ts" not in e["src"] and "steps.ts" not in e["dst"]
                        and e["type"] != "CALLS"
                    ),
                )
            finally:
                store.close()

        assert shape(with_steps) == shape(plain)

    def test_neighbors_of_a_scenario_show_its_step_edges_and_the_step_shows_none(
        self, tmp_path: Path, backend: str
    ) -> None:
        report = build_graph(_cucumber_repo(tmp_path), incremental=False)
        scenario = next(s for s in _fm(report)["scenarios"] if s["name"] == "second")

        shown = query_graph(report.store_path, "neighbors", scenario["id"])
        step_id = scenario["step_definitions"][0]["id"]
        on_step = query_graph(report.store_path, "neighbors", step_id)

        assert {e["type"] for e in shown} >= {"STEP_DEFINED_BY", "CONTAINS"}
        assert not [e for e in on_step if e["type"] in ("STEP_DEFINED_BY",)]

    def test_inbound_references_leave_out_the_coverage_edges(self) -> None:
        nodes = [
            {"id": "f:a", "type": "file", "file": "src/a.py", "name": "a.py"},
            {"id": "f:b", "type": "file", "file": "tests/test_a.py", "name": "test_a.py"},
            {"id": "f:c", "type": "file", "file": "features/steps.ts", "name": "steps.ts"},
            {"id": "s:1", "type": "scenario", "file": "features/a.feature", "name": "s"},
            {"id": "f:d", "type": "file", "file": "features/a.feature", "name": "a.feature"},
        ]
        base = {"resolved": "syntactic", "confidence": 0.8, "pass_name": "x"}
        for edge_type, src, dst in [
            ("TESTED_BY", "f:a", "f:b"),
            ("STEP_DEFINED_BY", "s:1", "f:c"),
            ("CONTAINS", "f:a", "f:b"),
        ]:
            assert inbound_references(nodes, [{**base, "type": edge_type, "src": src, "dst": dst}]) == {}
        counted = inbound_references(
            nodes, [{**base, "type": "CALLS", "src": "f:b", "dst": "f:a"}]
        )
        assert counted == {"src/a.py": {"tests/test_a.py"}}


# --------------------------------------------------------------------------
# Re-exports
# --------------------------------------------------------------------------


class TestLastReexportWins:
    def test_the_later_import_of_a_name_in_an_init_replaces_the_earlier(
        self, tmp_path: Path, backend: str
    ) -> None:
        repo = tmp_path / "re"
        _w(repo / "src" / "pkg" / "__init__.py", "from .a import run\nfrom .b import run\n")
        _w(repo / "src" / "pkg" / "a.py", "def run():\n    return 1\n")
        _w(repo / "src" / "pkg" / "b.py", "def run():\n    return 2\n")
        _w(repo / "tests" / "test_x.py", "from pkg import run\n\n\ndef test_it():\n    run()\n")

        report = build_graph(repo, incremental=False)

        untested = {s["file"] for s in query_graph(report.store_path, "untested", "")["symbols"]}
        assert untested == {"src/pkg/a.py"}, "b.py's run is the one the package exports"


# --------------------------------------------------------------------------
# Incremental builds equal full builds
# --------------------------------------------------------------------------


def _state(report) -> dict:
    store = GraphStore.open(report.store_path, mode="read")
    try:
        rows = lambda sql: sorted(  # noqa: E731
            json.dumps(list(r), sort_keys=True, default=str)
            for r in store.connection.execute(sql).fetchall()
        )
        return {
            "nodes": rows("SELECT * FROM nodes"),
            "edges": rows("SELECT * FROM edges"),
            "results": rows("SELECT * FROM step_results"),
        }
    finally:
        store.close()


def _same_as_full(repo: Path, tmp_path: Path, incremental) -> None:
    full_repo = tmp_path / "full" / repo.name
    shutil.rmtree(full_repo.parent, ignore_errors=True)
    shutil.copytree(repo, full_repo, ignore=shutil.ignore_patterns("graph", ".apipe"))
    full = build_graph(full_repo, incremental=False)
    a, b = _state(incremental), _state(full)
    # Node ids carry the service name (the directory name), which is the same.
    assert a == b


class TestIncrementalEqualsFull:
    def test_each_edit_and_deletion_of_a_feature_a_step_file_and_called_code(
        self, tmp_path: Path, backend: str
    ) -> None:
        repo = _cucumber_repo(tmp_path)
        build_graph(repo, incremental=False)
        feature = repo / "features" / "cukes.feature"
        steps = repo / "features" / "support" / "steps.ts"
        lib = repo / "src" / "lib.ts"
        edits = [
            (feature, FEATURE.replace("Then it works\n    And", "Then it works\n    And I eat 9\n    And")),
            (steps, STEPS_TS.replace("'it works'", "'it works!'")),
            (lib, LIB_TS.replace("export function plate", "export function plate2")),
            (steps, STEPS_TS.replace("  plate();", "  plate2();")),
            (feature, FEATURE),
            (steps, STEPS_TS),
            (lib, LIB_TS),
        ]
        for path, content in edits:
            _w(path, content)
            _same_as_full(repo, tmp_path, build_graph(repo))
        for path in (feature, lib, steps):
            original = path.read_bytes()
            path.unlink()
            _same_as_full(repo, tmp_path, build_graph(repo))
            path.write_bytes(original)
            _same_as_full(repo, tmp_path, build_graph(repo))

    def test_a_seeded_series_of_random_edits(self, tmp_path: Path, backend: str) -> None:
        repo = _cucumber_repo(tmp_path)
        _w(repo / "app" / "__init__.py", "")
        _w(repo / "app" / "lib.py", "def cook():\n    return 1\n\n\ndef plate():\n    return 2\n")
        _w(repo / "steps" / "test_steps.py", PY_STEPS)
        _w(repo / "features" / "py.feature", PY_FEATURE)
        sources = {
            repo / "features" / "cukes.feature": [FEATURE, FEATURE.replace("it works", "twice"), ""],
            repo / "features" / "support" / "steps.ts": [STEPS_TS, STEPS_TS.replace("twice", "double"), "export {};\n", ONE_LINE_TS],
            repo / "src" / "lib.ts": [LIB_TS, "", LIB_TS.replace("cook", "bake")],
            repo / "steps" / "test_steps.py": [PY_STEPS, PY_STEPS.replace("I eat one", "I eat two"), "x = 1\n"],
            repo / "features" / "py.feature": [PY_FEATURE, PY_FEATURE.replace("I eat one", "I eat two")],
            repo / "app" / "lib.py": ["def cook():\n    return 1\n", "def cook():\n    return 1\n\n\ndef plate():\n    return 2\n"],
        }
        build_graph(repo, incremental=False)
        rng = random.Random(421)
        paths = sorted(sources)
        for _ in range(12):
            for path in rng.sample(paths, rng.randint(1, 3)):
                if rng.random() < 0.2:
                    path.unlink(missing_ok=True)
                else:
                    _w(path, rng.choice(sources[path]))
            _same_as_full(repo, tmp_path, build_graph(repo))

    @pytest.mark.parametrize("old", [0, 2])
    def test_a_store_built_before_step_definitions_were_read_reads_its_files_again(
        self, tmp_path: Path, backend: str, old: int
    ) -> None:
        repo = _cucumber_repo(tmp_path)
        build_graph(repo, incremental=False)
        # Make the stored facts look like an older build's: no version.
        state = next((repo / ".apipe" / "graph").glob("*.state.json"))
        data = json.loads(state.read_text(encoding="utf-8"))
        for facts in data["files"].values():
            facts["version"] = old  # 2: before the statement of a definition was recorded
            facts["nodes"] = [n for n in facts["nodes"] if n["type"] != "step"]
        state.write_text(json.dumps(data), encoding="utf-8")

        previous, sha, _ = storage.load_state(state.with_name(state.name.replace(".state.json", "")))
        extracted = extraction.extract_repository(repo, previous_files=previous, previous_git_sha=sha)

        assert "features/support/steps.ts" in extracted.files
        assert "features/cukes.feature" in extracted.files
        assert extracted.steps.definitions == 10


# --------------------------------------------------------------------------
# The byte bound
# --------------------------------------------------------------------------


class TestBound:
    def test_a_feature_map_with_many_unmatched_steps_is_cut_on_whole_rows(
        self, tmp_path: Path, backend: str
    ) -> None:
        repo = _cucumber_repo(tmp_path)
        scenarios = "\n".join(
            f"  Scenario: s{i}\n" + "\n".join(f"    Given no match {i} {j}" for j in range(30))
            for i in range(60)
        )
        _w(repo / "features" / "big.feature", f"Feature: Big\n{scenarios}\n")
        report = build_graph(repo, incremental=False)

        result = query_graph(report.store_path, "feature-map", "Big")

        assert len(json.dumps(result, sort_keys=True).encode("utf-8")) <= 16 * 1024
        assert result["omitted"]["rows"] > 0
        by_list = result["omitted"]["by_list"]
        assert by_list.get("scenarios", 0) + by_list.get("unknown", 0) + by_list.get("unmatched", 0) > 0
        for scenario in result["features"][0]["scenarios"]:
            for row in scenario["unmatched"] + scenario["unknown"]:
                assert row["name"].startswith("no match")

    def test_many_scenarios_candidates_and_long_names_fit_the_bound(
        self, tmp_path: Path, backend: str
    ) -> None:
        repo = _cucumber_repo(tmp_path)
        shared = "\n".join(
            f"Given('shared step', () => {{}});  // copy {i}" for i in range(40)
        )
        long_pattern = "x" * 3000
        _w(repo / "features" / "support" / "many.ts", (
            "import { Given, When } from '@cucumber/cucumber';\nimport { cook } from '../../src/lib';\n"
            + shared + "\n"
            + "".join(f"When('{long_pattern}{i}', () => {{ cook({i}); }});\n" for i in range(30))
        ))
        scenarios = "\n".join(
            f"  Scenario: scenario {i} " + "n" * 700 + "\n"
            f"    Given shared step\n    When {long_pattern}{i % 30}\n    Then " + "u" * 900 + f" {i}\n"
            for i in range(150)
        )
        _w(repo / "features" / "big.feature", f"Feature: Big\n{scenarios}\n")
        report = build_graph(repo, incremental=False)

        for kind, value in (("feature-map", "Big"), ("tests", "cook")):
            result = query_graph(report.store_path, kind, value)
            raw = json.dumps(result, sort_keys=True).encode("utf-8")
            assert len(raw) <= 16 * 1024, (kind, len(raw))
            assert result["omitted"]["rows"] > 0, kind
            # Every row kept is whole: rows are dropped, never cut in the middle.
            json.loads(raw)

    def test_a_lone_surrogate_in_the_query_is_shown_escaped_not_a_crash(
        self, tmp_path: Path, backend: str
    ) -> None:
        report = build_graph(_cucumber_repo(tmp_path), incremental=False)

        for kind in ("feature-map", "tests"):
            result = query_graph(report.store_path, kind, "\ud800 Cukes")
            raw = json.dumps(result, sort_keys=True).encode("utf-8")
            assert len(raw) <= 16 * 1024
            assert result["query"] == "\\ud800 Cukes"


# --------------------------------------------------------------------------
# What a whole build costs
# --------------------------------------------------------------------------


def _many_repo(tmp_path: Path, name: str, definitions: int, scenarios: int, pattern: str) -> Path:
    """``definitions`` step definitions made from ``pattern`` and ``scenarios`` of 3 unmatched steps."""
    repo = tmp_path / name
    body = "\n".join(
        "Given(" + pattern.format(i=i) + ", () => {});" for i in range(definitions)
    )
    _w(repo / "steps.ts", "import { Given } from '@cucumber/cucumber';\n" + body + "\n")
    text = "\n".join(
        f"  Scenario: s{i}\n    Given nothing {i} a\n    When nothing {i} b\n    Then nothing {i} c"
        for i in range(scenarios)
    )
    _w(repo / "f.feature", f"Feature: F\n{text}\n")
    return repo


class TestWholeBuildCost:
    def test_an_unknown_step_stores_a_fixed_number_of_candidates_and_the_total(self) -> None:
        defs = [StepDef(f"d{i:04d}", CUCUMBER, None, "expression", f"custom {{color}} {i}") for i in range(500)]
        matcher = Matcher(defs)

        result = matcher.match("given", "nothing")

        assert result.status == "unknown" and result.total == 500
        assert [d.id for d in result.definitions] == [f"d{i:04d}" for i in range(MAX_CANDIDATES)]
        _, problems = match_scenario(matcher, [], _steps(("Given", "nothing", 3)))
        assert problems[0]["candidates"] == [f"d{i:04d}" for i in range(MAX_CANDIDATES)]
        assert problems[0]["total"] == 500

    def test_an_ambiguous_step_stores_a_fixed_number_of_candidates_and_the_total(self) -> None:
        defs = [StepDef(f"d{i:03d}", PYTEST_BDD, None, "regex", ".*") for i in range(60)]
        matcher = Matcher(defs)

        result = matcher.match("given", "anything")

        assert result.status == "ambiguous" and result.total == 60
        assert [d.id for d in result.definitions] == [f"d{i:03d}" for i in range(MAX_CANDIDATES)]

    def test_candidates_of_an_outline_are_the_first_over_all_rows_and_the_total_the_largest(self) -> None:
        defs = [
            StepDef(f"d{i}", CUCUMBER, None, "expression", f"{word} {{color}}")
            for i, word in enumerate(["aa", "ab", "ac", "ad", "ae", "af", "ag"])
        ]
        matcher = Matcher(defs)
        examples = [{"header": ["n"], "rows": [["x"], ["y"]], "truncated": False}]

        _, problems = match_scenario(matcher, [], _steps(("When", "no <n>", 4)), examples)

        assert problems[0]["candidates"] == ["d0", "d1", "d2", "d3", "d4"]
        assert problems[0]["total"] == 7

    def test_the_answer_cache_is_bounded_and_answers_stay_the_same(self) -> None:
        matcher = Matcher([StepDef("d", CUCUMBER, None, "expression", "known {int}")])
        first = [matcher.match("given", f"known {n}").status for n in range(CACHE_LIMIT + 50)]
        assert len(matcher._cache) <= CACHE_LIMIT
        assert first == [matcher.match("given", f"known {n}").status for n in range(CACHE_LIMIT + 50)]
        assert set(first) == {"matched"}

    def test_compiling_is_charged_and_the_rest_is_not_evaluated_in_id_order(self) -> None:
        defs = [
            StepDef(f"d{i:03d}", PYTEST_BDD, None, "regex", "(?:[ab]|[ac]){1,50}x" + str(i))
            for i in range(200)
        ]
        one = compile_pattern(PYTEST_BDD, "regex", defs[0].value).cost
        assert one > 50

        def run() -> Matcher:
            return Matcher(defs, Meter(one * 30 + 5))

        matcher = run()
        assert 25 <= matcher.evaluated <= 35 and matcher.cut == 200 - matcher.evaluated
        assert (run().evaluated, run().cut) == (matcher.evaluated, matcher.cut)
        result = matcher.match("given", "x")
        assert result.status == "unknown" and result.reason == LIMIT_REASON
        # The evaluated ones cannot match the step (they are at least 2 long and start
        # with a, b or c: the prefilter), so they are not counted.
        assert result.total == matcher.cut
        first = matcher.evaluated  # in id order: the first cut one follows the evaluated
        assert [d.id for d in result.definitions] == [f"d{i:03d}" for i in range(first, first + MAX_CANDIDATES)]

    def test_a_step_file_past_its_compile_budget_keeps_the_rest_as_not_evaluated(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from agentic_pipeline.repo_graph import stepdefs

        monkeypatch.setattr(stepdefs, "MAX_FILE_WORK", 1500)
        repo = _many_repo(tmp_path, "budget", 60, 3, "/^word {i} (\\d+) [a-z]*x$/")

        extracted = extraction.extract_repository(repo)

        nodes = [n for k in extracted.files.values() for n in k.nodes if n.type == "step"]
        nodes.sort(key=lambda n: n.span[0])
        flags = [bool(n.props["evaluated"]) for n in nodes]
        assert len(nodes) == 60 and flags[0] and not flags[-1]
        assert flags == sorted(flags, reverse=True), "the first in the file are evaluated, in order"
        last = nodes[-1].props
        assert last["limit"] is True and "limit" in last["reason"]
        assert extracted.steps.cut == flags.count(False) > 0
        assert extracted.steps.evaluated == flags.count(True)
        first_unknown = next(r for r in extracted.steps.rows if r[4] == "unknown")
        assert "limit" in json.loads(first_unknown[5])["reason"]

    @pytest.mark.parametrize("size", [100, 400])
    def test_matching_stops_at_the_limit_whatever_the_size(self, size: int) -> None:
        # No literal text the index could filter by: every step is tried against all.
        defs = [StepDef(f"d{i:04d}", CUCUMBER, None, "regex", "^(?:w|x|y|z)[a-z]*(\\d+) [a-z]*x$") for i in range(size)]
        limit = 60_000
        meter = Meter(limit)
        matcher = Matcher(defs, meter)
        statuses = [matcher.match("given", f"word {n} 12 abc").status for n in range(size)]
        assert meter.work <= limit + 5_000
        assert "unknown" in statuses, "the limit is reached at both sizes"
        # (a step the prefilter would reject, say "never seen before", is not tried at all)
        last = matcher.match("given", "zzzz never seen before")
        assert last.status == "unknown" and len(last.definitions) <= MAX_CANDIDATES
        assert last.total == size

    def test_the_work_of_a_whole_build_grows_in_step_with_its_size(self, tmp_path: Path) -> None:
        pattern = "'custom {{color}} {i}'"
        small = extraction.extract_repository(_many_repo(tmp_path, "small", 100, 60, pattern)).steps
        large = extraction.extract_repository(_many_repo(tmp_path, "large", 400, 240, pattern)).steps

        assert small.definitions == 100 and large.definitions == 400
        assert 0 < small.work and large.work <= 5 * small.work, (small.work, large.work)
        assert (len(small.rows), len(large.rows)) == (3 * 60, 3 * 240)
        for row in large.rows:
            assert len(row[5]) < 400, "a stored result does not grow with the definitions"
            assert json.loads(row[5])["total"] == 400 and len(json.loads(row[5])["candidates"]) == MAX_CANDIDATES

    def test_regular_expression_definitions_cost_the_same_at_both_sizes_past_the_limit(
        self, tmp_path: Path
    ) -> None:
        pattern = "/^(\\w+) (\\d+) (\\d+)$/"  # no literal text: the index filters nothing
        works = []
        for size in (60, 240):
            repo = _many_repo(tmp_path, f"re{size}", size, size, pattern)
            extracted = extraction.extract_repository(repo)
            works.append(extracted.steps.work)
        assert works[1] <= 20 * works[0] + 10_000, works  # not the product of the two sizes

    def test_a_whole_build_with_many_unknown_steps_is_fast_and_its_feature_map_small(
        self, tmp_path: Path, backend: str
    ) -> None:
        repo = _many_repo(tmp_path, "big", 1500, 30, "'custom {{color}} {i}'")
        started = time.perf_counter()
        report = build_graph(repo, incremental=False)
        built = time.perf_counter() - started
        result = query_graph(report.store_path, "feature-map", "F")
        store = GraphStore.open(report.store_path, mode="read")
        try:
            size = store.connection.execute("SELECT SUM(LENGTH(detail_json)) FROM step_results").fetchone()[0]
            count = store.connection.execute("SELECT COUNT(*) FROM step_results").fetchone()[0]
        finally:
            store.close()

        assert built < 60, built  # 4000 x 300 took 130 s before the candidates were capped
        assert count == 90 and size / count < 400
        assert len(json.dumps(result, sort_keys=True).encode("utf-8")) <= 16 * 1024
        row = next(r for sc in result["features"][0]["scenarios"] for r in sc["unknown"])
        assert len(row["candidates"]) == MAX_CANDIDATES and row["candidates_total"] == 1500


ONE_LINE_TS = """\
import { Given, When } from '@cucumber/cucumber';
import { cook, plate } from '../../src/lib';
Given('first', () => { cook(1); }); When('second', () => { plate(); });
Given('third', () => {
  cook(2);
});
When('fourth', () => {
  plate();
});
Given('fifth', () => {
  cook(3); }); When('sixth', () => { plate(); });
"""


class TestTwoDefinitionsOnOneLine:
    def _targets(self, report) -> dict[str, set[str]]:
        out: dict[str, set[str]] = {}
        for src, dst, *_ in _edges(report, "TESTED_BY"):
            out.setdefault(src.rsplit("#", 1)[-1], set()).add(dst.rsplit("#", 1)[-1])
        return out

    def test_a_call_that_two_definitions_could_own_gets_no_edge(self, tmp_path: Path, backend: str) -> None:
        repo = _cucumber_repo(tmp_path)
        _w(repo / "features" / "support" / "steps.ts", ONE_LINE_TS)

        targets = self._targets(build_graph(repo, incremental=False))

        # line 3 holds two definitions; cook(1) and plate() there have no owner.
        # cook(2) (line 5) and plate() (line 8) are inside one definition each.
        # line 11 ends `fifth` and starts `sixth`: cook(3) could be either.
        assert targets["cook"] == {"step@L4C0"}
        assert targets["plate"] == {"step@L7C0"}

    def test_definitions_on_separate_lines_still_own_their_calls(self, tmp_path: Path, backend: str) -> None:
        repo = _cucumber_repo(tmp_path)

        targets = self._targets(build_graph(repo, incremental=False))

        assert targets["cook"] == {"step@L5C0"}
        assert targets["plate"] == {"step@L9C0"}

    def test_stacked_decorators_of_one_function_both_own_its_calls(self, tmp_path: Path, backend: str) -> None:
        repo = _py_repo(tmp_path)

        report = build_graph(repo, incremental=False)

        owners = {dst for src, dst, *_ in _edges(report, "TESTED_BY") if src.endswith("#plate")}
        assert len(owners) == 2 and all("#step@" in o for o in owners)

    def test_the_innermost_rule_in_one_place(self) -> None:
        from agentic_pipeline.repo_graph.ir import GraphNode
        from agentic_pipeline.repo_graph.tested_by import _innermost

        def step(name: str, start: int, end: int, holder: str) -> GraphNode:
            return GraphNode(name, name, "s", "typescript", "step", "f.ts", {"holder": holder}, [start, end])

        outer, inner = step("outer", 1, 9, "L1C0"), step("inner", 3, 5, "L3C2")
        assert _innermost([outer, inner]) == ["inner"], "an enclosing definition is passed over"
        assert _innermost([step("a", 4, 4, "L4C0"), step("b", 4, 4, "L4C20")]) is None
        assert _innermost([step("a", 1, 4, "L1C0"), step("b", 4, 6, "L4C9")]) is None
        assert _innermost([step("a", 2, 6, "L2C0"), step("b", 2, 6, "L2C0")]) == ["a", "b"]


# --------------------------------------------------------------------------
# The step index (#581): a filter in front of the matcher, never a decision
# --------------------------------------------------------------------------


def _unindexed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Match every step against every definition, as a build without the index does."""
    monkeypatch.setattr(Matcher, "_choose_keys", lambda self: [None] * len(self._rest))


_WORDS = [
    "apple", "Apple", "pear", "ab", "abc", "ABC", "K", "x", "kiwi", "Kiwi", "cook", "go",
    "plum", "fig", "lime", "date", "nut", "bean", "oat", "rye", "corn", "kale",
]
_KELVIN = "K"


def _random_definitions(rng: random.Random, count: int) -> list[StepDef]:
    def word() -> str:
        return rng.choice(_WORDS)

    out: list[StepDef] = []
    for n in range(count):
        roll = rng.random()
        ident = f"d{n:04d}"
        keyword = rng.choice([None, "given", "when", "then"])
        if roll < 0.3:
            parts = [rng.choice([word(), "{int}", "{string}", word() + "(s)", "a/b", word() + "/" + word()])
                     for _ in range(rng.randint(1, 3))]
            parts.insert(rng.randint(0, len(parts)), word() if rng.random() < 0.9 else "{word}")
            out.append(StepDef(ident, CUCUMBER, None, "expression", " ".join(parts)))
        elif roll < 0.45:
            body = rng.choice([
                f"^{word()} (\\d+) {word()}$", f"{word()}.*{word()}", f"({word()}|{word()}) {word()}+",
                f"^{word()} [a-z]+ {word()}{{2,3}}", f"(?:{word()} )?{word()}{word()}", "^\\w+$",
                f"{word()}?{word()}{word()}",
            ])
            out.append(StepDef(ident, CUCUMBER, None, "regex", body, rng.choice(["", "i"])))
        elif roll < 0.6:
            body = rng.choice([f"^{word()} {word()}$", f"{word()}{{1,2}} x[a-z]*", f"{word()}.*", f"{word()}\\d+{word()}"])
            out.append(StepDef(ident, PYTEST_BDD, keyword, "regex", body))
        elif roll < 0.8:
            parts = [rng.choice([word(), "{n:d}", "{s}", "{:w}", "{{", "}}"]) for _ in range(rng.randint(1, 3))]
            parts.insert(rng.randint(0, len(parts)), word())
            out.append(StepDef(ident, PYTEST_BDD, keyword, rng.choice(["parse", "cfparse"]), " ".join(parts)))
        elif roll < 0.9:
            out.append(StepDef(ident, PYTEST_BDD, keyword, "literal", f"{word()} {word()}"))
        else:
            out.append(StepDef(ident, BEHAVE, keyword, "parse", f"{word()} {{n:d}} {word()}"))
    return out


def _random_steps(rng: random.Random, count: int) -> list[tuple[str | None, str]]:
    def word() -> str:
        return rng.choice(_WORDS + [word_.swapcase() for word_ in _WORDS] + [_KELVIN, "ſ", "İ"])

    out = []
    for _ in range(count):
        parts = [
            rng.choice([word(), str(rng.randint(0, 99)), '"q q"', "'z'", word() + "s", "a", "b"])
            for _ in range(rng.randint(1, 5))
        ]
        text = rng.choice([" ", " ", "  ", ""]).join(parts)
        if rng.random() < 0.05:
            text += rng.choice(["\n", " ", "\U0001F600"])
        out.append((rng.choice([None, "given", "when", "then", "given", "when", "then"]), text))
    return out


def _answer(result) -> tuple:
    return (
        result.status, tuple(d.id for d in result.definitions), result.reason,
        result.placeholders, result.total,
    )


class TestStepIndex:
    @pytest.mark.parametrize("seed", range(8))
    def test_the_index_gives_the_answers_of_matching_every_step_against_every_definition(
        self, seed: int, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rng = random.Random(581 + seed)
        definitions = _random_definitions(rng, 250)
        steps = _random_steps(rng, 600)
        indexed = Matcher(definitions)
        assert any(key is not None for key in indexed._choose_keys()), "the index is used"
        with monkeypatch.context() as patch:
            _unindexed(patch)
            plain = Matcher(definitions)
            expected = [_answer(plain.match(k, t)) for k, t in steps]
            plain_work = plain.meter.work
        got = [_answer(indexed.match(k, t)) for k, t in steps]
        assert got == expected
        assert "matched" in {a[0] for a in expected} and len({a[0] for a in expected}) >= 3
        assert indexed.meter.work < plain_work, "the index saves work"

    def test_the_results_of_scenarios_are_the_same_too(self, monkeypatch: pytest.MonkeyPatch) -> None:
        rng = random.Random(5810)
        definitions = _random_definitions(rng, 120)
        steps = [{"keyword": rng.choice(["Given", "And", "*"]), "text": t, "line": n}
                 for n, (_, t) in enumerate(_random_steps(rng, 80), 1)]
        examples = [{"header": ["n"], "rows": [["1"], ["apple"]], "truncated": False}]
        steps.append({"keyword": "When", "text": "apple <n>", "line": 99})
        got = match_scenario(Matcher(definitions), [], steps, examples)
        with monkeypatch.context() as patch:
            _unindexed(patch)
            expected = match_scenario(Matcher(definitions), [], steps, examples)
        assert got == expected

    def test_the_answers_do_not_depend_on_the_order_of_the_definitions(self) -> None:
        rng = random.Random(7)
        definitions = _random_definitions(rng, 150)
        steps = _random_steps(rng, 200)
        shuffled = list(definitions)
        rng.shuffle(shuffled)
        a, b = Matcher(definitions), Matcher(shuffled)
        assert [_answer(a.match(k, t)) for k, t in steps] == [_answer(b.match(k, t)) for k, t in steps]

    def test_the_answers_do_not_depend_on_the_hash_seed(self) -> None:
        import subprocess
        import sys

        code = (
            "import random, sys, hashlib\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "import test_graph_steps as t\n"
            "rng = random.Random(3)\n"
            "defs = t._random_definitions(rng, 150)\n"
            "m = t.Matcher(defs)\n"
            "out = [t._answer(m.match(k, x)) for k, x in t._random_steps(rng, 300)]\n"
            "print(hashlib.sha1(repr((out, m.meter.work)).encode()).hexdigest())\n"
        )
        import os

        digests = set()
        for seed in ("1", "2", "3"):
            env = {**os.environ, "PYTHONHASHSEED": seed}
            done = subprocess.run(
                [sys.executable, "-c", code, str(Path(__file__).parent)],
                capture_output=True, text=True, env=env, timeout=120, check=False,
            )
            assert done.returncode == 0, done.stderr[-500:]
            digests.add(done.stdout.strip())
        assert len(digests) == 1

    def test_runs_are_what_every_match_contains(self) -> None:
        def runs(flavor: str, kind: str, value: str, flags: str = "") -> set[tuple[str, bool]]:
            compiled = compile_pattern(flavor, kind, value, flags)
            assert compiled.evaluated, compiled.reason
            return set(compiled.runs)

        assert runs(CUCUMBER, "expression", "I have {int} cukes in {string}") == {
            ("I have ", False), (" cukes in ", False)}
        assert runs(CUCUMBER, "expression", "I have {int} cuke(s) now") == {
            ("I have ", False), (" cuke", False), (" now", False)}
        assert runs(CUCUMBER, "regex", "^abc(?:xyz)?def+$") == {("abc", False)} | set()
        assert runs(CUCUMBER, "regex", "(abc|abd)xyz") == {("xyz", False)}
        assert runs(CUCUMBER, "regex", "(?:foo){2}bar") == {("foo", False), ("bar", False)}
        assert runs(CUCUMBER, "regex", "(?:foo)*bar") == {("bar", False)}
        assert runs(CUCUMBER, "regex", "ab+c") == set(), "runs shorter than the index piece are not used"
        assert runs(CUCUMBER, "regex", "Hello", "i") == {("hello", True)}
        assert runs(PYTEST_BDD, "parse", "Count {n:d} Items") == {("count ", True), (" items", True)}
        assert runs(PYTEST_BDD, "regex", "café au lait", "") == {("café au lait", False)}
        assert runs(PYTEST_BDD, "parse", "café au lait") == {("caf", True), (" au lait", True)}, "non-ASCII that ignores case ends a run"
        assert runs(CUCUMBER, "regex", "^$") == set()

    def test_what_ignores_case_is_found_in_every_form_it_can_take(self) -> None:
        """The folded text of every character that can equal an ASCII character, ignoring case."""
        from agentic_pipeline.repo_graph.stepmatch import Char, _fold_char

        ascii_chars = [chr(c) for c in range(32, 127)]
        for js in (False, True):
            tests = {c: Char([(c, c)], False, js, True) for c in ascii_chars}
            candidates = [chr(c) for c in range(0x3000)] + [chr(c) for c in range(0xFB00, 0xFB07)]
            candidates += [chr(c) for c in range(0xFF00, 0xFF5F)]
            for other in candidates:
                for c, test in tests.items():
                    if test.test(other):
                        assert _fold_char(other) == c.lower(), (js, c, other)

    def test_a_dotted_capital_i_folds_to_i(self) -> None:
        from agentic_pipeline.repo_graph.stepmatch import _fold

        assert _fold("İstanbul") == "istanbul"

    def test_a_definition_whose_text_is_not_in_the_step_is_not_tried(self) -> None:
        meter = Meter()
        matcher = Matcher(
            [StepDef(f"d{i:03d}", CUCUMBER, None, "expression", f"user{i:03d} has {{int}} items") for i in range(300)],
            meter,
        )
        assert matcher.match(None, "user123 has 4 items").status == "matched"
        before = meter.work  # the index itself is built by the first step
        assert matcher.match(None, "user124 has 4 items").definitions[0].id == "d124"
        assert matcher.match(None, "nobody has 4 items").status == "unmatched"
        assert meter.work - before < 600, meter.work - before  # not 300 definitions per step

    def test_a_definition_without_literal_text_is_always_a_candidate(self) -> None:
        matcher = Matcher([
            StepDef("a", CUCUMBER, None, "expression", "{int} {string}"),
            StepDef("b", CUCUMBER, None, "expression", "known {int}"),
        ])
        assert matcher.match(None, '3 "x"').definitions[0].id == "a"
        assert matcher.match(None, "known 3").definitions[0].id == "b"

    def test_a_step_that_needs_the_index_still_sees_a_text_with_a_line_break_as_unknown(self) -> None:
        defs = [StepDef(f"d{i}", CUCUMBER, None, "expression", f"word{i} {{int}}") for i in range(5)]
        result = Matcher(defs).match(None, "word1 3\n")
        assert result.status == "unknown" and result.total == 5 and "line break" in result.reason

    def test_the_index_is_linear_and_charged_to_the_limit(self) -> None:
        def build(size: int) -> int:
            meter = Meter()
            matcher = Matcher(
                [StepDef(f"d{i:05d}", CUCUMBER, None, "expression", f"user{i} has {{int}} items") for i in range(size)],
                meter,
            )
            before = meter.work
            matcher.match(None, "nobody")
            return meter.work - before

        small, large = build(200), build(1600)
        assert small > 200, "the index is charged to the work limit"
        assert large <= 10 * small, (small, large)

    def test_past_the_limit_a_step_with_one_match_is_unknown_when_a_regex_was_not_tried(self) -> None:
        plain = StepDef("a", CUCUMBER, None, "expression", "step one")
        other = StepDef("b", CUCUMBER, None, "regex", "^step.*$")
        cost = compile_pattern(CUCUMBER, "expression", "step one").cost + compile_pattern(
            CUCUMBER, "regex", "^step.*$").cost
        # Compiling spends all of it: the regex definition is evaluated but never tried.
        spent = Matcher([plain, other], Meter(cost))
        result = spent.match(None, "step one")
        assert result.status == "unknown" and result.reason == LIMIT_REASON
        assert [d.id for d in result.definitions] == ["a", "b"] and result.total == 2
        # Within the limit the same step is ambiguous (it matches both).
        assert Matcher([plain, other]).match(None, "step one").status == "ambiguous"
        # A step only the plain definition can match is still matched when nothing could differ.
        alone = Matcher([plain], Meter(cost))
        assert alone.match(None, "step one").status == "matched"

    def test_past_the_limit_a_definition_cut_by_it_could_match_too(self) -> None:
        plain = StepDef("a", CUCUMBER, None, "expression", "step one")
        other = StepDef("b", CUCUMBER, None, "regex", "^step.*$")
        cost = compile_pattern(CUCUMBER, "expression", "step one").cost
        spent = Matcher([plain, other], Meter(cost))
        assert spent.cut == 1
        result = spent.match(None, "step one")
        assert result.status == "unknown" and result.reason == LIMIT_REASON
        assert result.total == 2 and [d.id for d in result.definitions] == ["a", "b"]

    def test_a_definition_that_cannot_be_evaluated_for_another_reason_does_not_hide_a_match(self) -> None:
        matcher = Matcher([
            StepDef("a", CUCUMBER, None, "expression", "step one"),
            StepDef("u", CUCUMBER, None, "expression", "{custom} one"),
        ])
        assert matcher.match(None, "step one").status == "matched"

    def test_1500_definitions_with_parameters_match_5000_steps_within_the_limit(self) -> None:
        started = time.perf_counter()
        definitions = [
            StepDef(f"d{i:04d}", CUCUMBER, None, "expression", f"user{i:04d} has {{int}} items in {{string}}")
            for i in range(1500)
        ]
        meter = Meter()
        matcher = Matcher(definitions, meter)
        results = [
            matcher.match("given", f'user{n % 1500:04d} has {n} items in "box {n}"') for n in range(5000)
        ]
        elapsed = time.perf_counter() - started
        assert {r.status for r in results} == {"matched"}
        assert all(r.definitions[0].id == f"d{n % 1500:04d}" for n, r in enumerate(results))
        assert matcher.match("given", "nobody has 3 items in 'x'").status == "unmatched"
        assert meter.work < MAX_WORK // 5, meter.work
        assert elapsed < 60, elapsed

    def test_the_same_with_unrelated_wording_that_shares_its_pieces(self) -> None:
        # Every definition starts the same way and ends the same way: the pieces chosen
        # are the ones that tell them apart.
        definitions = [
            StepDef(f"d{i:04d}", CUCUMBER, None, "expression", f"the order {{int}} of item{i:04d} is shipped to {{string}}")
            for i in range(1500)
        ]
        matcher = Matcher(definitions)
        statuses = {
            matcher.match(None, f'the order {n} of item{n % 1500:04d} is shipped to "x"').status
            for n in range(3000)
        }
        assert statuses == {"matched"}


class TestIncrementalBuildKeepsTheSteps:
    @staticmethod
    def _count(monkeypatch: pytest.MonkeyPatch) -> list[int]:
        calls: list[int] = []
        real = extraction.derive_steps

        def counting(*args, **kwargs):
            calls.append(1)
            return real(*args, **kwargs)

        monkeypatch.setattr(extraction, "derive_steps", counting)
        return calls

    def test_a_build_without_a_change_in_a_feature_or_step_file_does_not_derive_the_steps(
        self, tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = _cucumber_repo(tmp_path)
        full = _state(build_graph(repo, incremental=False))
        calls = self._count(monkeypatch)

        assert _state(build_graph(repo)) == full and calls == []
        _w(repo / "notes.md", "# notes\n")
        _w(repo / "src" / "lib.ts", LIB_TS + "export const unrelated = 1;\n")
        report = build_graph(repo)
        assert calls == []
        _same_as_full(repo, tmp_path, report)
        calls.clear()  # the comparison build derives them
        (repo / "notes.md").unlink()
        report = build_graph(repo)
        assert calls == []
        _same_as_full(repo, tmp_path, report)

    def test_a_changed_removed_or_new_feature_or_step_file_derives_them_again(
        self, tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = _cucumber_repo(tmp_path)
        build_graph(repo, incremental=False)
        calls = self._count(monkeypatch)
        feature = repo / "features" / "cukes.feature"
        steps = repo / "features" / "support" / "steps.ts"
        original = {feature: feature.read_bytes(), steps: steps.read_bytes()}
        edits = [
            lambda: _w(feature, FEATURE.replace("it works", "it works twice")),
            lambda: _w(steps, STEPS_TS.replace("'it works'", "'it works twice'")),
            lambda: feature.unlink(),
            lambda: feature.write_bytes(original[feature]),
            lambda: steps.unlink(),
            lambda: steps.write_bytes(original[steps]),
            lambda: _w(repo / "features" / "more.feature", "Feature: More\n  Scenario: s\n    Given I eat 3\n"),
            lambda: _w(repo / "features" / "support" / "extra.ts", "import { Given } from '@cucumber/cucumber';\nGiven('extra', () => {});\n"),
        ]
        for n, edit in enumerate(edits, 1):
            edit()
            calls.clear()
            report = build_graph(repo)
            assert len(calls) == 1, n
            _same_as_full(repo, tmp_path, report)

    def test_the_first_build_and_a_forced_full_build_derive_them(
        self, tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = _cucumber_repo(tmp_path)
        calls = self._count(monkeypatch)
        build_graph(repo)
        build_graph(repo, incremental=False)
        assert len(calls) == 2
