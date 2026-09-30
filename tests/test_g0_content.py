"""G0 slice B: tokens, allow-pragma, empty-body rules (comment 6 section 5)."""

from hermes_pipeline.g0 import g0_scan
from test_g0_diff import make_diff


class TestTodoTokens:
    def test_todo_token_violation_with_line_number(self):
        diff = make_diff([("src/app.py", ["# TODO fix this\n"], [])])
        v = g0_scan(diff, stacks=["python"])
        assert any(r.rule == "todo-token" for r in v)
        hit = next(r for r in v if r.rule == "todo-token")
        assert hit.path == "src/app.py" and hit.line == 1

    def test_all_four_todo_tokens_word_boundary(self):
        for token in ("TODO", "FIXME", "XXX", "HACK"):
            diff = make_diff([("src/a.py", [f"x = 1  # {token} now\n"], [])])
            v = g0_scan(diff, stacks=["python"])
            assert any(r.rule == "todo-token" for r in v), token

    def test_word_substring_is_not_a_token(self):
        diff = make_diff([("src/a.py", ["todoist_client = load()\n"], [])])
        v = g0_scan(diff, stacks=["python"])
        assert not any(r.rule == "todo-token" for r in v)

    def test_multi_mode_applies_only_same_language_files(self):
        diff = make_diff(
            [
                ("src/a.py", ["# TODO py one\n"], []),
                ("web/b.ts", ["// TODO ts one\n"], []),
            ]
        )
        v = g0_scan(diff, stacks=[])
        # MULTI mode: both violations, each on its own file
        assert {r.path for r in v if r.rule == "todo-token"} == {"src/a.py", "web/b.ts"}


class TestNotImplemented:
    def test_python_notimplementederror(self):
        diff = make_diff([("src/a.py", ["raise NotImplementedError\n"], [])])
        assert any(r.rule == "not-implemented" for r in g0_scan(diff, stacks=["python"]))

    def test_dotnet_notimplementedexception(self):
        diff = make_diff([("src/A.cs", ["throw new NotImplementedException();\n"], [])])
        assert any(r.rule == "not-implemented" for r in g0_scan(diff, stacks=["dotnet"]))

    def test_rust_todo_bang(self):
        diff = make_diff([("src/a.rs", ["todo!(\"later\")\n"], [])])
        assert any(r.rule == "not-implemented" for r in g0_scan(diff, stacks=["rust"]))

    def test_node_throw_not_implemented(self):
        diff = make_diff([("src/a.ts", ["throw new Error('Not implemented');\n"], [])])
        assert any(r.rule == "not-implemented" for r in g0_scan(diff, stacks=["node"]))


class TestAllowPragma:
    def test_pragma_with_reference_passes_with_note(self):
        diff = make_diff(
            [
                (
                    "src/a.py",
                    ["x = 1  # TODO: defer  # g0:allow:TODO t_57ad76a2\n"],
                    [],
                )
            ]
        )
        res = g0_scan(diff, stacks=["python"])
        assert not any(r.rule == "todo-token" for r in res.violations)
        assert any("TODO" in n for n in res.notes)

    def test_pragma_without_reference_is_violation(self):
        diff = make_diff(
            [("src/a.py", ["x = 1  # TODO: defer  # g0:allow:TODO\n"], [])]
        )
        res = g0_scan(diff, stacks=["python"])
        assert any(r.rule == "pragma-no-reference" for r in res.violations)

    def test_pragma_allows_not_implemented_with_reference(self):
        """§5: the allow-pragma is generic — every rule, not just todo."""
        diff = make_diff(
            [("src/a.py", ["raise NotImplementedError  # g0:allow:not-implemented t_123\n"], [])]
        )
        res = g0_scan(diff, stacks=["python"])
        assert not any(r.rule == "not-implemented" for r in res.violations)
        assert any("not-implemented" in n for n in res.notes)

    def test_pragma_allows_empty_body_with_reference(self):
        diff = make_diff(
            [("src/a.py", ["def later():  # g0:allow:empty-body t_123\n", "    pass\n"], [])]
        )
        res = g0_scan(diff, stacks=["python"])
        assert not any(r.rule == "empty-body" for r in res.violations)
        assert any("empty-body" in n for n in res.notes)

    def test_pragma_allows_skip_marker_with_reference(self):
        diff = make_diff(
            [("tests/test_a.py", ["@pytest.mark.skip  # g0:allow:skip-marker t_123\n"], [])]
        )
        res = g0_scan(diff, stacks=["python"])
        assert not any(r.rule == "skip-marker" for r in res.violations)


class TestEmptyBody:
    def test_python_pass_body_violation(self):
        diff = make_diff([("src/a.py", ["def later():\n", "    pass\n"], [])])
        v = g0_scan(diff, stacks=["python"])
        assert any(r.rule == "empty-body" for r in v)

    def test_python_ellipsis_body_violation(self):
        diff = make_diff([("src/a.py", ["def later():\n", "    ...\n"], [])])
        assert any(r.rule == "empty-body" for r in g0_scan(diff, stacks=["python"]))

    def test_abstractmethod_exempt(self):
        diff = make_diff(
            [("src/a.py", ["@abstractmethod\n", "def later(self):\n", "    ...\n"], [])]
        )
        res = g0_scan(diff, stacks=["python"])
        assert not any(r.rule == "empty-body" for r in res.violations)

    def test_protocol_class_exempt(self):
        diff = make_diff(
            [
                ("src/a.py", ["class Repo(Protocol):\n", "    def get(self):\n", "        ...\n"], [])
            ]
        )
        res = g0_scan(diff, stacks=["python"])
        assert not any(r.rule == "empty-body" for r in res.violations)

    def test_node_empty_arrow_body_violation(self):
        diff = make_diff([("src/a.ts", ["const later = () => {};\n"], [])])
        v = g0_scan(diff, stacks=["node"])
        assert any(r.rule == "empty-body" for r in v)

    def test_node_dts_exempt(self):
        diff = make_diff([("types.d.ts", ["declare function later(): void;\n"], [])])
        res = g0_scan(diff, stacks=["node"])
        assert not any(r.rule == "empty-body" for r in res.violations)


def test_a_fresh_vendor_does_not_self_flag(tmp_path):
    """The generator's output must pass the toolkit's own g0 scan.

    Measured (card t_dd885124): staging a fresh `vendor_pipeline()` tree as an
    all-added diff flagged three lines of the vendored `g0.py` — its own
    ``TODO_RE`` literal, the token literal `_empty_python_body` compares
    against, and the comment naming the token rule. So every repository that
    adopted the toolkit began by failing g0-laziness on the toolkit's own
    source, and its first `hpipe init` commit could not go green. The escapes
    belong in the vendored source (see dbguard.py for the same paradox), not in
    a hand-edited copy that the next re-vendor erases.
    """
    from hermes_pipeline.init import VENDORED_MODULES, vendor_pipeline

    vendor_pipeline(tmp_path)
    vendored = tmp_path / ".hermes" / "pipeline"
    diff = make_diff(
        [
            (
                f".hermes/pipeline/{name}",
                (vendored / name).read_text(encoding="utf-8").splitlines(),
                [],
            )
            for name in VENDORED_MODULES
        ]
    )
    res = g0_scan(diff, stacks=["python"])
    assert [v.format() for v in res.violations] == []
