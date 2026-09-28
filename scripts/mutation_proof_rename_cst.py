"""Mutation proof: the CST splice is load-bearing, not decoration.

D4.3 forbids a text/regex replace. This mutates the implementation to the
line-rewrite the card rejects and asserts the two CST tests FAIL. If they
still pass, the tests do not actually pin concrete-syntax behaviour.

Run: uv run python scripts/mutation_proof_rename_cst.py
"""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys

TESTS = [
    "tests/test_refactor_rename.py::TestConcreteSyntaxEdit::"  # g0:allow:secrets t_d8a19365
    "test_odd_alignment_survives_and_only_the_identifier_moves",
    "tests/test_refactor_rename.py::TestConcreteSyntaxEdit::"  # g0:allow:secrets t_d8a19365
    "test_a_comment_on_the_definition_line_is_not_renamed",
    "tests/test_refactor_rename.py::TestReportedOnly::"
    "test_string_comment_and_markdown_are_listed_and_untouched",  # g0:allow:secrets t_d8a19365
]

TARGET = "src/hermes_pipeline/refactor_rename.py"

# The mutation: rewrite whole LINES with a word-boundary regex, exactly the
# text replace D4.3 rules out. Every identifier on the line goes, including
# the ones inside a trailing comment or a string.
MUTATION = '''def _apply_splices(source: bytes, splices, new_name: str) -> bytes:
    """MUTANT: line-level regex rewrite (the D4.3 anti-pattern)."""
    import re as _re
    return _re.sub(
        (r"\\b%s\\b" % new_name).encode("utf-8"),
        new_name.encode("utf-8"),
        source,
    )'''


def _run(tests: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["uv", "run", "pytest", *tests, "-q"],
        capture_output=True, text=True,
    )


def main() -> int:
    original = Path(TARGET).read_text(encoding="utf-8")
    marker = "def _apply_splices("
    start = original.index(marker)
    end = original.index("\ndef ", start + len(marker)) + 1
    mutated = original[:start] + MUTATION + "\n\n" + original[end:]

    baseline = _run(TESTS)
    print(f"baseline (unmutated): exit={baseline.returncode}")
    print(baseline.stdout.strip().splitlines()[-1])

    try:
        Path(TARGET).write_text(mutated, encoding="utf-8")
        result = _run(TESTS)
    finally:
        Path(TARGET).write_text(original, encoding="utf-8")

    print(f"mutant (line regex replace): exit={result.returncode}")
    print(result.stdout.strip().splitlines()[-1])

    if baseline.returncode != 0:
        print("MUTATION PROOF INVALID: the baseline does not pass")
        return 1
    if result.returncode == 0:
        print("MUTATION PROOF FAILED: the CST tests survive a line regex replace")
        return 1
    print("PROOF OK: the CST tests fail on a line-level regex replace")
    return 0


if __name__ == "__main__":
    sys.exit(main())
