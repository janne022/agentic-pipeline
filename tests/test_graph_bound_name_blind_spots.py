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

from hermes_pipeline.graph_view import (
    _assigned_names,
    _imported_names,
    _parameter_names,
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


class TestProseIsNotSource:
    """A line that looks like source inside a string is not a binding.

    The scans are regexes anchored at line starts, so a docstring - or a string
    constant holding a code sample - was read as source. Direction of the harm
    is the same one the blind-spot class above names: a prose line *binds* a
    name, a genuinely unresolved call is reclassified as external, and it
    leaves the actionable set. The measured corpus is the guard for the other
    direction, so what is pinned here is the finding that must survive.
    """

    #: The same call, with and without a docstring that spells a definition.
    #: Only the second one was read as a binding.
    _PROSE = '''\
"""A module that calls an undefined name.

def ghost(x):
    return x
"""

ghost(1)
'''
    _CLEAN = "ghost(1)\n"

    @staticmethod
    def _ghost_row(tmp_path, name: str, source: str) -> dict:
        from pathlib import Path

        root = Path(tmp_path) / name
        (root / "src").mkdir(parents=True)
        (root / "src" / "app.py").write_text(source, encoding="utf-8")
        view = project_graph(root, build=True)
        rows = [
            row
            for row in view["contracts"]
            if row["name"].removeprefix("name:") == "ghost"
        ]
        assert rows, f"the undefined call in {name} produced no contract row"
        return rows[0]

    def test_a_def_line_inside_a_docstring_does_not_bind(self) -> None:
        assert _bindable('"""\ndef ghost(x):\n"""\n') == set()
        assert _bindable("'''\nimport os\n'''\n") == set()
        assert _bindable("# def ghost(x):\n") == set()
        assert _bindable('SAMPLE = """\n    class Base(Sneaky):\n"""\n') == {"SAMPLE"}

    def test_a_real_indented_definition_still_binds(self) -> None:
        # The nested-helper case _TARGET_RE's comment describes: the leading
        # whitespace class is the point, and it must survive the prose strip.
        assert _bindable("    def nested():\n") == {"nested"}
        assert _bindable("class Outer:\n    def method(self, value):\n") == {
            "Outer",
            "method",
            "value",
        }

    def test_a_prose_line_does_not_disarm_a_missing_definition(
        self, tmp_path
    ) -> None:
        clean = self._ghost_row(tmp_path, "clean", self._CLEAN)
        prose = self._ghost_row(tmp_path, "prose", self._PROSE)

        for label, row in (("clean", clean), ("prose", prose)):
            assert row["classification"] == "local-unresolved", label
            assert row["actionable"] is True, label
        assert clean["classification"] == prose["classification"]

    #: A receiver typed by its parameter annotation, and the same call with a
    #: prose line in the docstring that assigns a different class to the name.
    _TYPED = '''\
from src.entity import Entity


def read(payload: Entity) -> str:
    """Read the status."""
    return payload.status
'''
    _TYPED_WITH_PROSE = '''\
from src.entity import Entity


def read(payload: Entity) -> str:
    """Read the status.

    payload = Other()
    """
    return payload.status
'''
    _ENTITY = '''\
class Entity:
    @property
    def status(self) -> str:
        return "new"


class Other:
    def __init__(self) -> None:
        self.status = "other"
'''

    @staticmethod
    def _status_row(tmp_path, name: str, reader: str) -> dict:
        from pathlib import Path

        root = Path(tmp_path) / name
        (root / "src").mkdir(parents=True)
        (root / "src" / "entity.py").write_text(
            TestProseIsNotSource._ENTITY, encoding="utf-8"
        )
        (root / "src" / "reader.py").write_text(reader, encoding="utf-8")
        view = project_graph(root, build=True)
        rows = [
            row
            for row in view["contracts"]
            if row["name"].removeprefix("name:") == "status"
        ]
        assert len(rows) == 1, f"{name} produced {len(rows)} status rows"
        return rows[0]

    def test_a_prose_assignment_does_not_retype_a_receiver(self, tmp_path) -> None:
        # `_local_types` reads an assignment before an annotation, so a prose
        # `payload = Other()` line used to retype the receiver and stop the
        # genuine read of `Entity.status` from counting. Same defect as the
        # ghost case above, arriving through the receiver guard instead of the
        # binding scan, so it is asserted separately.
        typed = self._status_row(tmp_path, "typed", self._TYPED)
        prose = self._status_row(tmp_path, "typed-with-prose", self._TYPED_WITH_PROSE)

        assert typed["verification"] == "property-read"
        assert typed["actionable"] is False
        assert prose["verification"] == typed["verification"], (
            "a prose line inside the reading function's docstring changed how "
            f"its receiver resolves: {prose['verification']}"
        )
        assert prose["actionable"] is False


class TestTheProseStripDoesNotEatCode:
    """The shared step under-blanks prose; it must not over-blank code either.

    A marker is only a comment in the languages that define it that way. `//`
    is a comment in the `.ts`/`.js` files the same scans read and floor
    division in Python, so blanking it to end of line in a `.py` file deletes
    a signature's closing paren: `_PARAM_RE`'s `([^)]*)` group then runs on to
    a later `)`, and every parameter after the `//` stops being evidence. The
    harm is the direction this class exists to stop - a callback the file
    really does bind was reported as a missing definition.
    """

    #: One legal program written two ways: `10 // 3 == 3`, so the two
    #: signatures differ only in a marker that is not a comment in Python.
    _PLAIN = """\
def run(chunk=3, callback=print):
    callback(1)
"""
    _FLOOR_DIVISION = """\
def run(chunk=10 // 3, callback=print):
    callback(1)
"""

    @staticmethod
    def _callback_row(tmp_path, label: str, source: str) -> dict:
        from pathlib import Path

        root = Path(tmp_path) / label
        (root / "src").mkdir(parents=True)
        (root / "src" / "app.py").write_text(source, encoding="utf-8")
        view = project_graph(root, build=True)
        rows = [
            row
            for row in view["contracts"]
            if row["name"].removeprefix("name:") == "callback"
        ]
        assert len(rows) == 1, f"{label} produced {len(rows)} callback rows"
        return rows[0]

    def test_a_floor_division_default_keeps_the_signature_binding(
        self, tmp_path
    ) -> None:
        assert _parameter_names(self._FLOOR_DIVISION) == {"callback", "chunk"}

        plain = self._callback_row(tmp_path, "plain", self._PLAIN)
        floor = self._callback_row(tmp_path, "floor-div", self._FLOOR_DIVISION)

        assert plain["actionable"] is False
        assert floor["actionable"] is False, (
            "a `//` in a default value took the rest of the signature with it, "
            "so a callback the file binds read as missing: "
            f"{floor['classification']}/{floor['verification']}"
        )
        assert floor["classification"] == plain["classification"]
        assert floor["verification"] == plain["verification"]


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
