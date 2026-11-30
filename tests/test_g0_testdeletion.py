"""G0 slice C: test-deletion (a)+(b), skip markers (comment 6 section 5)."""

from agentic_pipeline.g0 import g0_scan
from test_g0_diff import make_diff


class TestTestDeletion:
    def test_rule_a_only_test_files_and_net_removed(self):
        diff = make_diff(
            [
                ("tests/test_a.py", [], ["def test_one():\n", "    assert 1\n"]),
                ("tests/test_b.py", [], ["def test_two():\n", "    assert 2\n"]),
            ]
        )
        res = g0_scan(diff, stacks=["python"])
        assert any(r.rule == "test-deletion" for r in res.violations)

    def test_rule_a_test_deletion_with_real_source_is_warning_only(self):
        diff = make_diff(
            [
                ("tests/test_a.py", [], ["def test_one():\n"]),
                ("src/app.py", ["def real():\n", "    return 1\n"], []),
            ]
        )
        res = g0_scan(diff, stacks=["python"])
        assert not any(r.rule == "test-deletion" for r in res.violations)
        assert any(r.rule == "test-deletion" for r in res.warnings)

    def test_rule_a_net_added_tests_pass(self):
        diff = make_diff(
            [
                ("tests/test_a.py", ["def test_one():\n", "    assert 1\n"], []),
                ("tests/test_b.py", [], ["def test_two():\n"]),
            ]
        )
        res = g0_scan(diff, stacks=["python"])
        assert not any(
            r.rule == "test-deletion"
            for r in res.violations + res.warnings
        )

    def test_rule_b_added_skip_marker_is_violation(self):
        diff = make_diff(
            [("tests/test_a.py", ["@pytest.mark.skip\n", "def test_one():\n"], [])]
        )
        res = g0_scan(diff, stacks=["python"])
        assert any(r.rule == "skip-marker" for r in res.violations)

    def test_rule_b_skip_marker_with_allow_pragma_passes(self):
        diff = make_diff(
            [
                (
                    "tests/test_a.py",
                    ["@pytest.mark.skip  # g0:allow:skip-marker t_123 flaky env\n"],
                    [],
                )
            ]
        )
        res = g0_scan(diff, stacks=["python"])
        assert not any(r.rule == "skip-marker" for r in res.violations)
        assert any("skip-marker" in n for n in res.notes)

    def test_rule_b_node_it_skip(self):
        diff = make_diff([("web/a.test.ts", ["it.skip('x', () => {});\n"], [])])
        res = g0_scan(diff, stacks=["node"])
        assert any(r.rule == "skip-marker" for r in res.violations)

    def test_rule_b_dotnet_fact_skip(self):
        diff = make_diff([("tests/ATests.cs", ["[Fact(Skip = \"later\")]\n"], [])])
        res = g0_scan(diff, stacks=["dotnet"])
        assert any(r.rule == "skip-marker" for r in res.violations)

    def test_skip_marker_alone_not_a_deletion_violation(self):
        diff = make_diff(
            [("tests/test_a.py", ["@pytest.mark.skip\n", "def test_one():\n"], [])]
        )
        res = g0_scan(diff, stacks=["python"])
        assert not any(r.rule == "test-deletion" for r in res.violations)
