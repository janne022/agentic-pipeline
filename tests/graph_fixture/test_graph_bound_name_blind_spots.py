"""The binding regexes have known blind spots. Pin what each one costs.

``_bound_names`` silences a finding when it recognises a name as bound. A
blind spot therefore cannot cause a *missing* finding - the name stays
unbound - so the risk is the opposite: a name the repository really does bind
is reported as a missing definition. That is a false positive, and a reader who
trusts the actionable count will act on it.

A delegated review named the blind spots (tuple unpacking, ``import x``,
``for``/``with``/``except`` targets, walrus, star imports). Each is asserted
here as *currently harmless*, with the reason, so the day one stops being
harmless the suite says so instead of the finding count quietly drifting.

A test that pins "this is fine" is worth more than no test: the alternative is
relying on a reviewer's judgement that no future change re-opens it.
"""

from __future__ import annotations

import textwrap

import pytest

from agentic_pipeline.graph_view import (
    _assigned_names,
    _imported_names,
    project_graph,
)


def _bindable(source: str) -> set[str]:
    return _imported_names(source) | _assigned_names(source)


class TestKnownBlindSpots:
    @pytest.mark.parametrize(
        "label,source",
        [
            ("plain import", "import json\njson.dumps({})\n"),
            ("aliased import", "import numpy as np\nnp.array([1])\n"),
            ("tuple unpacking", "a, b = 1, 2\nprint(a, b)\n"),
            ("for target", "for item in [1, 2]:\n    print(item)\n"),
            ("with-as target", "with open('f') as fh:\n    fh.read()\n"),
            ("except-as target", "try:\n    pass\nexcept ValueError as exc:\n    print(exc)\n"),
            ("walrus", "if (n := 10) > 5:\n    print(n)\n"),
            ("star import", "from os.path import *\n"),
        ],
    )
    def test_the_regex_does_not_see_this_binding(self, label, source) -> None:
        # Documented, not endorsed: the point is that a change which starts
        # matching one of these is a behaviour change someone should notice.
        assert _bindable(source) == set(), (
            f"{label} is now matched by the binding regexes. If that is "
            "intentional, update this test and say why; the blind spot list in "
            "the review was written against the previous behaviour."
        )


class TestBlindSpotsProduceNoFalsePositive:
    """The harm a blind spot could do is a false positive, not a miss."""

    def test_a_plain_import_is_not_reported_as_a_missing_definition(
        self, tmp_path
    ) -> None:
        import shutil
        from pathlib import Path

        root = Path(tmp_path) / "repo"
        (root / "src").mkdir(parents=True)
        (root / "src" / "app.py").write_text(
            textwrap.dedent(
                """
                import json

                def load(raw):
                    return json.loads(raw)

                def run():
                    return load("{}")
                """
            ),
            encoding="utf-8",
        )
        view = project_graph(root, build=True)
        unresolved = [
            row
            for row in view["contracts"]
            if row["classification"] == "local-unresolved"
        ]
        assert unresolved == [], (
            f"a plain `import x` is bound by the language but not by the "
            f"regex, and it was reported as missing: {[r['name'] for r in unresolved]}"
        )

    def test_a_tuple_unpacked_target_is_not_reported_as_missing(
        self, tmp_path
    ) -> None:
        from pathlib import Path

        root = Path(tmp_path) / "repo2"
        (root / "src").mkdir(parents=True)
        (root / "src" / "app.py").write_text(
            textwrap.dedent(
                """
                handler, other = None, None

                def dispatch():
                    return handler()

                def build():
                    global handler
                    handler = lambda: "ok"
                    return dispatch
                """
            ),
            encoding="utf-8",
        )
        view = project_graph(root, build=True)
        unresolved = [
            row
            for row in view["contracts"]
            if row["classification"] == "local-unresolved"
        ]
        assert unresolved == [], (
            f"a tuple-unpacked target was reported as a missing definition: "
            f"{[r['name'] for r in unresolved]}"
        )
