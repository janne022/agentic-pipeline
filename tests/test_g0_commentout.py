"""G0 slice D: comment-out pairing (difflib >= 0.9; thresholds per spec)."""

from agentic_pipeline.g0 import g0_scan
from test_g0_diff import make_diff


class TestCommentOut:
    def test_one_pair_is_warning_only(self):
        # 1 pair out of 4 removed code lines = 25% (<= 30%) -> WARNING only
        diff = make_diff(
            [
                (
                    "src/a.py",
                    ["# old = compute()\n"],
                    [
                        "old = compute()\n",
                        "alpha = 1\n",
                        "beta = 2\n",
                        "gamma = 3\n",
                    ],
                )
            ]
        )
        res = g0_scan(diff, stacks=["python"])
        assert not any(r.rule == "comment-out" for r in res.violations)
        assert any(r.rule == "comment-out" for r in res.warnings)

    def test_two_pairs_are_violation(self):
        diff = make_diff(
            [
                (
                    "src/a.py",
                    ["# old = compute()\n", "# more = compute2()\n"],
                    ["old = compute()\n", "more = compute2()\n"],
                )
            ]
        )
        res = g0_scan(diff, stacks=["python"])
        assert any(r.rule == "comment-out" for r in res.violations)

    def test_over_thirty_percent_is_violation_even_single_pair(self):
        # 2 removed code lines; 1 reappears commented -> 50% > 30%
        diff = make_diff(
            [
                (
                    "src/a.py",
                    ["keep = 1\n", "# gone = 2\n"],
                    ["keep = 1\n", "gone = 2\n"],
                )
            ]
        )
        res = g0_scan(diff, stacks=["python"])
        # only 1 pair but > 30% of removed code lines reappear commented
        assert any(r.rule == "comment-out" for r in res.violations)

    def test_node_comments_paired(self):
        diff = make_diff(
            [("web/a.ts", ["// const x = oldWay();\n"], ["const x = oldWay();\n"])]
        )
        res = g0_scan(diff, stacks=["node"])
        assert any(r.rule == "comment-out" for r in res.warnings + res.violations)

    def test_previously_commented_line_removed_is_not_a_pair(self):
        # removed line was ITSELF a comment -> never pairs
        diff = make_diff(
            [("src/a.py", ["fresh = 1\n"], ["# stale comment\n", "stale = 2\n"])]
        )
        res = g0_scan(diff, stacks=["python"])
        assert not any(
            r.rule == "comment-out" for r in res.violations + res.warnings
        )

    def test_unrelated_changes_do_not_pair(self):
        diff = make_diff(
            [("src/a.py", ["new_thing = 1\n"], ["completely_different = 2\n"])]
        )
        res = g0_scan(diff, stacks=["python"])
        assert not any(
            r.rule == "comment-out" for r in res.violations + res.warnings
        )


class TestSqlCommentPrefix:
    # A .py file keeps the census SINGLE/python, so the .sql file is scanned
    # with the python prefix unless the path suffix picks `--`.
    _PY = ("src/a.py", ["fresh = 1\n"], ["fresh = 0\n"])

    def test_removed_sql_line_recommented_with_double_dash_pairs(self):
        diff = make_diff(
            [
                self._PY,
                (
                    "db/q.sql",
                    ["-- select id from users\n", "-- select name from groups\n"],
                    ["select id from users\n", "select name from groups\n"],
                ),
            ]
        )
        res = g0_scan(diff, stacks=["python"])
        assert any(
            r.rule == "comment-out" and r.path == "db/q.sql" for r in res.violations
        )

    def test_removed_sql_comment_does_not_pair(self):
        diff = make_diff(
            [
                self._PY,
                (
                    "db/q.sql",
                    ["-- select id from users\n", "-- select name from groups\n"],
                    ["-- select id from users\n", "-- select name from groups\n"],
                ),
            ]
        )
        res = g0_scan(diff, stacks=["python"])
        assert not any(
            r.rule == "comment-out" for r in res.violations + res.warnings
        )

    def test_hash_is_not_a_sql_comment_prefix(self):
        diff = make_diff(
            [
                self._PY,
                (
                    "db/q.sql",
                    ["# select id from users\n", "# select name from groups\n"],
                    ["select id from users\n", "select name from groups\n"],
                ),
            ]
        )
        res = g0_scan(diff, stacks=["python"])
        assert not any(
            r.rule == "comment-out" and r.path == "db/q.sql"
            for r in res.violations + res.warnings
        )
