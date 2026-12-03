"""An allow marker that touches an undecodable byte (U+FFFD) is never more lenient than main (#558).

On main the byte reads as a letter on one platform (0xE5 -> `å`) and as punctuation
on another (0x85 -> `…`). Here: a marker whose rule name contains U+FFFD excuses
nothing and no later marker on the line excuses anything, but a later marker with
no reference is still reported. Text without U+FFFD behaves exactly as before.
"""

from __future__ import annotations

import random
import re

import pytest

from agentic_pipeline.dbguard import scan_db_guard
from agentic_pipeline.g0 import g0_scan
from agentic_pipeline.secrets import scan_secrets
from test_g0_diff import make_diff

B = "�"
SECRET = "AK" + "IA" + "Q7ZX4M2WJ9PLK3VB"
NOREF = "pragma-no-reference"

# gate -> (path, trigger, marker prefix, rule, closers count as no reference)
GATES = {
    "secrets": ("s.py", "k = '" + SECRET + "'", "g0", "secrets", False),
    "g0": ("g.py", "raise Not" + "ImplementedError", "g0", "not-implemented", True),
    "db-guard": ("d.py", "DR" + "OP TABLE users", "db-guard", "db-name-guard", True),
}
# the review's byte values all decode to U+FFFD; 0xE2 0x82 is one truncated sequence
BYTES = {"0x85": B, "0xE5": B, "0xC3": B, "0xE2-0x82": B}


def _rules(gate: str, line: str) -> set[str]:
    path = GATES[gate][0]
    diff = make_diff([(path, [line], [])])
    if gate == "secrets":
        result = scan_secrets(diff)
    elif gate == "g0":
        result = g0_scan(diff, ["python"])
    else:
        result = scan_db_guard(diff)
    return {v.rule for v in result.violations if v.path == path and v.line == 1}


def _planted(gate: str) -> str:
    rules = _rules(gate, GATES[gate][1])
    assert len(rules) == 1, rules
    return next(iter(rules))


@pytest.mark.parametrize("byte", BYTES)
@pytest.mark.parametrize("gate", GATES)
class TestGarbledMarker:
    def _tail(self, gate, byte, tail):
        _p, trigger, prefix, rule, _c = GATES[gate]
        return trigger + "  # " + tail.format(P=prefix, R=rule, B=BYTES[byte])

    def test_garbled_marker_then_marker_without_reference_is_reported(self, gate, byte):
        line = self._tail(gate, byte, "{P}:allow:{B} {P}:allow:{R}")
        assert _rules(gate, line) == {NOREF}

    def test_garbled_marker_then_marker_with_reference_excuses_nothing(self, gate, byte):
        line = self._tail(gate, byte, "{P}:allow:{B} {P}:allow:{R} #558")
        assert _rules(gate, line) == {_planted(gate)}

    def test_garbled_rule_name_excuses_nothing(self, gate, byte):
        line = self._tail(gate, byte, "{P}:allow:{R}{B} {P}:allow:{R} #558")
        assert _rules(gate, line) == {_planted(gate)}

    def test_garbled_marker_alone_excuses_nothing(self, gate, byte):
        line = self._tail(gate, byte, "{P}:allow:{R}{B} #558")
        assert _rules(gate, line) == {_planted(gate)}

    def test_valid_marker_then_garbled_marker_counts_as_on_main(self, gate, byte):
        line = self._tail(gate, byte, "{P}:allow:{R} #558 {P}:allow:{B}")
        assert _rules(gate, line) == set()

    def test_each_gate_looks_at_its_own_marker_kind(self, gate, byte):
        if gate == "secrets":
            pytest.skip("secrets shares the g0 marker kind")
        _p, trigger, prefix, rule, _c = GATES[gate]
        other = "db-guard" if prefix == "g0" else "g0"
        line = f"{trigger}  # {other}:allow:{BYTES[byte]} {prefix}:allow:{rule} #558"
        assert _rules(gate, line) == set()


# --- seeded random: never more lenient than the simple pattern on main -------------

_CLOSERS = ("*/", "*/}", "*/)", "*/};", "*/,")


def _old_rules(gate: str, line: str) -> set[str]:
    """The result on main: the first `<prefix>:allow:([\\w-]+)\\s*(.*)` decides."""
    _p, _t, prefix, rule, closers = GATES[gate]
    own = re.compile(re.escape(prefix) + r":allow:([\w-]+)\s*(.*)")
    if gate == "db-guard":
        own = re.compile(r"db-guard:allow:([\w-]+)\s*(.*)")
    m = own.search(line)
    if m is None or m.group(1) != rule:
        return {_planted(gate)}
    ref = m.group(2).strip()
    if closers and ref in _CLOSERS:
        ref = ""
    return set() if ref else {NOREF}


def _fragments(gate: str):
    rule = GATES[gate][3]
    markers = [f"{p}:allow:{n}" for p in ("g0", "db-guard") for n in (rule, "x", "secrets")]
    return markers, list(_CLOSERS) + [" ", "  ", "a", "bc", "-", "#558", "ref", ""]


@pytest.mark.parametrize("gate", GATES)
def test_never_more_lenient_than_the_simple_pattern(gate):
    rng = random.Random(558)
    markers, others = _fragments(gate)
    trigger = GATES[gate][1]
    cache: dict[str, set[str]] = {}
    for _ in range(250):
        parts = []
        for _i in range(rng.randint(1, 7)):
            kind = rng.random()
            parts.append(rng.choice(markers) if kind < 0.4 else
                         "\0" if kind < 0.6 else rng.choice(others))
            if rng.random() < 0.6:
                parts.append(" ")
        text = trigger + "  # " + "".join(parts)
        if "\0" not in text:
            assert _rules(gate, text) == _old_rules(gate, text), text
            continue
        got = _rules(gate, text.replace("\0", B))
        for letter in ("å", "…"):
            old = _old_rules(gate, text.replace("\0", letter))
            assert old <= got, (text, letter, old, got)
