#!/usr/bin/env python3
"""Self-check for comment-budget.py. Assert-based, no framework.

Run: python3 test_comment_budget.py
"""
import importlib.util
import sys

import pathlib
_here = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location(
    "cb", _here / "comment-budget.py")
cb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cb)

fails = 0


def check(name, got, want):
    global fails
    ok = got == want
    if not ok:
        fails += 1
    print(f"  [{'ok ' if ok else 'FAIL'}] {name}: want={want!r} got={got!r}")


print("docstring budget:")
long_prose = "x = 1\n"  # padding so the file parses
check("600-char docstring is fine",
      len(cb.check_text('def f():\n    """' + "short. " * 40 + '"""\n', "t.py")), 0)
check("a 1200-char docstring is a violation",
      len(cb.check_text('def f():\n    """' + "This is prose that goes on. " * 40 + '"""\n', "t.py")), 1)
check("signature-only docstring of any size is NOT prose",
      len(cb.check_text('def f():\n    """' + "a_b: int, b: str -> None\n" * 30 + '"""\n', "t.py")), 0)

print("hash-block budget:")
check("5 comment lines pass", len(cb.check_text("# 1\n# 2\n# 3\n# 4\n# 5\nx=1\n", "t.py")), 0)
check("9 one-word comment lines are not bloat", len(cb.check_text("\n".join(f"# {i}" for i in range(9)) + "\nx=1\n", "t.py")), 0)
# The correction from real PR #38: length alone is not bloat. A 9-line note that explains
# the code it sits on is correct; a 9-line narrative is a document in the wrong place.
why_block = "\n".join("#" + l for l in [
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
check("a 9-line code-explaining block is ALLOWED", len(cb.check_text(why_block + "\nx=1\n", "t.py")), 0)
narrative = "\n".join("#" + l for l in [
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
check("a 9-line NARRATIVE block violates", len(cb.check_text(narrative + "\nx=1\n", "t.py")), 1)
check("yaml headers are not judged", len(cb.check_text(why_block + "\nkey: v\n", "t.yaml")), 0)

print("prose_ratio:")
check("a spec reads as prose", round(cb.prose_ratio(
    "This subsystem began as a projection and it grew into a planner. The history of "
    "the module is therefore longer than the code. It was decided that the loader would "
    "check the floor rather than trust it, because a paraphrase is indistinguishable "
    "from a correct one at read time."), 1), 1)
check("a signature does not read as prose", cb.prose_ratio("name: str, count: int -> None"), 0)

print("only ADDED lines are judged (existing bloat is not this PR's business):")
diff = "\n".join([
    "--- a/t.py", "+++ b/t.py", "@@ -1,3 +1,4 @@",
    " # a", " # b", " # c", " # d", " # e", " # f", " # g", " # h",  # 8 context lines
    "+x = 1",
])
check("8 context comment lines + 1 added line -> no violation",
      len(cb.check_diff(diff)), 0)

print("\n" + ("ALL PASS" if not fails else f"{fails} FAILURE(S)"))
sys.exit(1 if fails else 0)
