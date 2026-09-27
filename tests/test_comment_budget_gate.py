"""The comment-budget gate must stay a gate.

Lives in tests/ because pyproject sets `testpaths = ["tests"]` -- a test under scripts/
is never collected, so a check nobody runs is not a check. scripts/test_comment_budget.py
remains the standalone self-check; this asserts the same distinctions through pytest so
CI fails if the rule inverts.
"""
import importlib.util
import pathlib
import subprocess
import sys

_SCRIPTS = pathlib.Path(__file__).resolve().parent.parent / "scripts"


def _load():
    spec = importlib.util.spec_from_file_location(
        "comment_budget", _SCRIPTS / "comment-budget.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


cb = _load()

# The real 6-line note from PR #38 explaining the `only=` gate. It is dense, long, and
# every sentence is about the code it annotates -- the opposite of bloat. It must pass.
WHY_NOTE = "\n".join("#" + l for l in [
    "An `only=` name that selects nothing means the caller asked for a gate this",
    "repo cannot run. Filtering it away leaves an empty plan, and an empty",
    "plan is indistinguishable from a clean run: `gates: []`, exit 0, on a",
    "diff that may contain a real hit. Since every generated CI job invokes",
    "the ladder with its own name as the sole `only=` value, that is a green",
    "job that ran nothing -- the exact defect card t_9e963c3f exists to",
    "remove, one layer down. Exit 2 is this runner's existing config-error",
    "code (an untrustworthy manifest); a caller naming a gate that is not in",
    "the plan is the same class of mistake.",
])

# A narrative of the same length: nothing in it is about a line of code.
NARRATIVE = "\n".join("#" + l for l in [
    "The history of this module began when the graph projection was first",
    "considered, and several designs were evaluated before the current one",
    "was chosen. The earlier approach would have been simpler, but it could",
    "not represent the relationship between a decision and the code that it",
    "governs, which is the central concern of this whole subsystem and the",
    "reason that the third design was ultimately chosen over the second one.",
    "This paragraph exists to explain that history rather than the code, and",
    "it therefore belongs in a markdown file next to the feature instead.",
    "It is nine lines long and reads as prose rather than as an explanation.",
])


class TestCommentBudget:
    def test_code_explaining_note_is_allowed(self):
        """Length alone must never be the trigger."""
        assert cb.check_text(WHY_NOTE + "\nx = 1\n", "t.py") == []

    def test_narrative_block_is_a_violation(self):
        v = cb.check_text(NARRATIVE + "\nx = 1\n", "t.py")
        assert len(v) == 1
        assert v[0]["kind"] == "hash-block"

    def test_prose_docstring_is_a_violation(self):
        v = cb.check_text(
            'def f():\n    """' + "This is prose that goes on. " * 40 + '"""\n', "t.py")
        assert len(v) == 1 and v[0]["kind"] == "docstring"

    def test_signature_docstring_stays(self):
        """A long signature IS the contract and belongs next to the code."""
        v = cb.check_text(
            'def f():\n    """' + "a_b: int, b: str -> None\n" * 30 + '"""\n', "t.py")
        assert v == []

    def test_yaml_headers_are_not_judged(self):
        assert cb.check_text(WHY_NOTE + "\nkey: value\n", "t.yaml") == []

    def test_only_added_lines_are_judged(self):
        """Existing bloat is not a new PR's business."""
        diff = "\n".join(["--- a/t.py", "+++ b/t.py", "@@ -1,9 +1,10 @@"]
                         + [" # ctx"] * 9 + ["+x = 1"])
        assert cb.check_diff(diff) == []

    def test_cli_exits_nonzero_on_violation(self):
        p = subprocess.run([sys.executable, str(_SCRIPTS / "comment-budget.py"), "--diff"],
                           input=f"--- a/t.py\n+++ b/t.py\n@@ -0,0 +1,10 @@\n"
                                 + "\n".join("+" + l for l in NARRATIVE.splitlines()) + "\n+x=1\n",
                           capture_output=True, text=True)
        assert p.returncode == 1, p.stdout
        assert "beside the feature" in p.stdout

    def test_cli_exits_zero_on_clean_input(self):
        p = subprocess.run([sys.executable, str(_SCRIPTS / "comment-budget.py"), "--diff"],
                           input="--- a/t.py\n+++ b/t.py\n@@ -0,0 +1,2 @@\n+x = 1\n+y = 2\n",
                           capture_output=True, text=True)
        assert p.returncode == 0, p.stdout
