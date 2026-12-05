"""The prefilter of step definitions that have no 3-character literal (#585).

Soundness: with and without it the matcher gives the same answer. Reach: with
many such definitions the budget is not spent on the ones that cannot match.
"""

from __future__ import annotations

import random
import string
import time

from test_graph_steps import _ATOMS, _EXTRA, _random_pattern, _random_text

from agentic_pipeline.repo_graph.stepmatch import (
    BEHAVE,
    CUCUMBER,
    MAX_WORK,
    PYTEST_BDD,
    Matcher,
    Meter,
    StepDef,
    compile_pattern,
)

_PARAMS = ["{int}", "{float}", "{string}", "{word}", "{}"]
_WORDS = ["a", "b", "x", "I", "go", "1", "(s)", "a/b", "(ab)", "é"]


def _random_expression(rng: random.Random) -> str:
    words = []
    for _ in range(rng.randint(1, 4)):
        if rng.random() < 0.5:
            words.append(rng.choice(_PARAMS[:4]))
        else:
            words.append(rng.choice(_WORDS))
    return " ".join(words)


def _random_definitions(rng: random.Random, count: int) -> list[StepDef]:
    out: list[StepDef] = []
    for n in range(count):
        roll = rng.random()
        if roll < 0.3:
            out.append(StepDef(f"d{n:05}", CUCUMBER, None, "expression", _random_expression(rng)))
        elif roll < 0.55:
            out.append(StepDef(f"d{n:05}", CUCUMBER, None, "regex", _random_pattern(rng), rng.choice(["", "i"])))
        elif roll < 0.85:
            out.append(StepDef(f"d{n:05}", PYTEST_BDD, None, "regex", _random_pattern(rng)))
        else:
            text = "".join(rng.choice(["{}", "{n:d}", "{x:w}", "a", "B", " ", "{f:f}"]) for _ in range(rng.randint(1, 4)))
            out.append(StepDef(f"d{n:05}", PYTEST_BDD, None, "parse", text))
    return out


def _step_text(rng: random.Random) -> str:
    alphabet = "aAbB1 x.-+_é٣"
    if rng.random() < 0.3:
        return " ".join(rng.choice(["1", "2.5", '"q"', "go", "a", "b", "-3"]) for _ in range(rng.randint(1, 4)))
    return _random_text(rng, alphabet + "".join(rng.sample(_EXTRA, 1)))


def _answer(matcher: Matcher, text: str) -> tuple:
    result = matcher.match(None, text)
    return (result.status, tuple(d.id for d in result.definitions), result.total, result.reason)


class TestPrefilterIsSound:
    def test_same_answers_with_and_without_it(self) -> None:
        rng = random.Random(585)
        cases = 0
        filtered = 0
        while cases < 24_000:
            definitions = _random_definitions(rng, 40)
            plain = Matcher(definitions, Meter(10**12), prefilter=False)
            fast = Matcher(definitions, Meter(10**12), prefilter=True)
            filtered += sum(1 for d in definitions if d.compiled().shape is not None)
            for _ in range(60):
                text = _step_text(rng)
                assert _answer(fast, text) == _answer(plain, text), (text, [(d.kind, d.value, d.flags) for d in definitions])
                cases += 1
        assert filtered > 100  # the generators do produce definitions with a prefilter

    def test_each_definition_alone_never_loses_a_match(self) -> None:
        rng = random.Random(1585)
        checked = 0
        for definition in _random_definitions(rng, 3000):
            compiled = definition.compiled()
            if not compiled.evaluated or compiled.shape is None:
                continue
            for _ in range(8):
                text = _step_text(rng)
                if compiled.text_unsafe(text) is None and compiled.matches(text):
                    assert compiled.shape.passes(text), (definition.value, text)
                    checked += 1
        assert checked > 100

    def test_shape_bounds(self) -> None:
        c = compile_pattern(PYTEST_BDD, "regex", r"^[a-c]{2}\d?$")
        assert (c.shape.lo, c.shape.hi) == (2, 3)
        assert c.shape.passes("ab1") and not c.shape.passes("a") and not c.shape.passes("zz")
        c = compile_pattern(CUCUMBER, "regex", r"x*[0-9]", "")
        assert c.shape.lo == 1 and c.shape.hi is None
        assert c.shape.passes("zz9") and not c.shape.passes("zzz")
        c = compile_pattern(CUCUMBER, "expression", "{int} {int}")
        assert c.shape.lo == 3 and c.shape.passes("1 2") and not c.shape.passes("12")
        c = compile_pattern(PYTEST_BDD, "regex", r"(a|)(b|)")  # may be empty
        assert c.shape.passes("") and c.shape.passes("ab") and not c.shape.passes("abc")
        assert compile_pattern(CUCUMBER, "regex", r"(a|)").shape is None  # a search that may be empty


def _many_definitions() -> list[StepDef]:
    """1500 definitions without 3 characters of literal text: regexes with a short
    separator and parameter-only expressions (each class of letters, length and
    separator a shape of its own)."""
    out: list[StepDef] = []
    for g in range(6):
        low, high = string.ascii_lowercase[g * 4], string.ascii_lowercase[g * 4 + 3]
        for sep in ("-", "_"):
            for k in range(1, 21):
                for j in range(1, 7):
                    out.append(StepDef(
                        f"r{len(out):04}", PYTEST_BDD, None, "regex",
                        rf"[{low}-{high}]{{{k}}}\{sep}\d{{{j}}}"))
    for kind in ("{int}", "{word}", "{string}"):
        for n in range(1, 21):
            out.append(StepDef(f"e{len(out):04}", CUCUMBER, None, "expression", " ".join([kind] * n)))
    assert len(out) == 1500
    return out


def _many_steps() -> list[str]:
    rng = random.Random(7)
    out = []
    for _ in range(5000):
        roll = rng.random()
        if roll < 0.8:
            g = rng.randrange(6)
            letters = string.ascii_lowercase[g * 4:g * 4 + 4]
            out.append("".join(rng.choice(letters) for _ in range(rng.randint(1, 20)))
                       + rng.choice("-_") + "".join(rng.choice("0123456789") for _ in range(rng.randint(1, 6))))
        elif roll < 0.9:
            out.append(" ".join(str(rng.randint(0, 99)) for _ in range(rng.randint(1, 20))))
        else:
            out.append("".join(rng.choice("abcxyz-_ 12") for _ in range(rng.randint(1, 30))))
    return out


class TestReach:
    def test_many_short_definitions_are_all_matched_within_the_budget(self) -> None:
        definitions = _many_definitions()
        steps = _many_steps()
        truth = Matcher(definitions, Meter(10**12), prefilter=False)
        started = time.perf_counter()
        meter = Meter()
        fast = Matcher(definitions, meter)
        results = {s: fast.match(None, s) for s in dict.fromkeys(steps)}
        elapsed = time.perf_counter() - started
        matched = 0
        for text, got in results.items():
            want = truth.match(None, text)
            assert want.status != "unknown"
            assert (got.status, tuple(d.id for d in got.definitions)) == (
                want.status, tuple(d.id for d in want.definitions)), text
            matched += got.status != "unmatched"
        assert matched > 3000
        assert not meter.spent, meter.work
        assert elapsed < 60, elapsed  # stated bound for the build of the matches
        print(f"prefilter: {len(results)} steps in {elapsed:.2f} s, work {meter.work}")

    def test_without_the_prefilter_steps_are_left_unknown(self) -> None:
        """The same test on ``main``: the budget is spent and steps are unknown."""
        matcher = Matcher(_many_definitions(), Meter(), prefilter=False)
        unknown = sum(matcher.match(None, s).status == "unknown" for s in dict.fromkeys(_many_steps()))
        assert unknown > 0


def test_behave_regexes_stay_refused() -> None:
    assert not StepDef("b", BEHAVE, None, "regex", "^a$").compiled().evaluated
