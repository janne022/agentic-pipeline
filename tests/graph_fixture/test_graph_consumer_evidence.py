"""Consumer evidence is not only a CALLS edge.

The contract view's actionable set was measured on this repository and 5 of 13
findings were false: a pytest fixture consumed as a test parameter, a class
reached as ``storage.GraphStore.open(...)``, a public helper imported by a test.
None of them is a ``CALLS`` edge, so a consumer search that only walks edges
calls them dead.

The rule is general. A name is consumed when something in this repository binds
it - a signature takes it, a module imports it, an attribute reads it. This file
pins each class of evidence, pins that a genuinely dead definition survives all
of them, and pins that evidence never crosses a repository boundary.
"""

from __future__ import annotations

from pathlib import Path
import subprocess
from types import GeneratorType

import pytest

from agentic_pipeline.graph_view import VERIFICATION, project_graph
import agentic_pipeline.graph_view as graph_view

LIBRARY = """
class Widget:
    def __init__(self) -> None:
        self.total = 0

    @property
    def size(self) -> int:
        return self.total

    @property
    def orphan_size(self) -> int:
        return self.total


def with_property() -> Widget:
    return Widget()


def never_used() -> int:
    return 1
"""

REGISTRY = """
import src.lib as lib


def build() -> lib.Widget:
    return lib.Widget()


def decoy(orphan_size: int) -> int:
    return 0
"""

READER = """
from src.lib import with_property


def read(widget) -> int:
    return with_property().size
"""

FIXTURE_TESTS = """
import pytest


@pytest.fixture
def alpha_fixture() -> int:
    return 1


@pytest.fixture
def beta_fixture() -> int:
    return 2


@pytest.fixture
def gamma_fixture() -> int:
    return 3


@pytest.fixture
def orphan_fixture() -> int:
    return 4


def test_uses_alpha(alpha_fixture: int) -> None:
    assert alpha_fixture == 1


def test_uses_beta(beta_fixture: int) -> None:
    assert beta_fixture == 2


def test_uses_gamma(gamma_fixture: int) -> None:
    assert gamma_fixture == 3
"""

#: A second class that owns a member of the same name. ``Entity.status`` and
#: ``Payload.status`` are different members of different types, so a bare
#: ``payload.status`` read says nothing about the property on Entity.
ENTITY = """
class Entity:
    @property
    def status(self) -> str:
        return "new"
"""

DTO = """
class Payload:
    def __init__(self) -> None:
        self.status = "new"
"""

DTO_READER = """
from src.dto import Payload


def describe(payload: Payload) -> str:
    return payload.status
"""

#: Two modules that each define a function of the same name, and a third that
#: imports one of them. Only the imported one is resolved by that import.
OURS = """
def helper() -> int:
    return 1
"""

THEIRS = """
def helper() -> int:
    return 2
"""

IMPORTER = """
from src.theirs import helper
"""

CONFTEST = """
import pytest


@pytest.fixture
def delta_fixture() -> int:
    return 4
"""

CROSS_FILE_TESTS = """
def test_uses_delta(delta_fixture: int) -> None:
    assert delta_fixture == 4
"""


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _commit(repo: Path) -> Path:
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Graph Test",
            "-c",
            "user.email=graph@example.invalid",
            "commit",
            "-q",
            "-m",
            "seed",
        ],
        cwd=repo,
        check=True,
    )
    return repo


def _evidence_repo(root: Path) -> Path:
    repo = root / "evidence-repo"
    _write(repo / "src" / "lib.py", LIBRARY)
    _write(repo / "src" / "registry.py", REGISTRY)
    _write(repo / "src" / "reader.py", READER)
    _write(repo / "tests" / "conftest.py", CONFTEST)
    _write(repo / "tests" / "test_fixtures.py", FIXTURE_TESTS)
    _write(repo / "tests" / "test_cross_file.py", CROSS_FILE_TESTS)
    return _commit(repo)


@pytest.fixture
def evidence(tmp_path: Path) -> dict:
    return project_graph(_evidence_repo(tmp_path), build=True)


@pytest.fixture
def positioned(tmp_path: Path) -> dict:
    """A repository whose only evidence for two names is a position, not a call."""
    repo = tmp_path / "positions-repo"
    _write(repo / "src" / "positions.py", POSITIONS)
    return project_graph(_commit(repo), build=True)


def _rows(view: dict) -> dict[str, dict]:
    return {row["name"]: row for row in view["contracts"]}


def test_source_evidence_invariants_are_computed_once_per_projection(tmp_path, monkeypatch):
    scans = {"classes": 0, "functions": 0, "paths": 0}

    def counted_frozenset(values=()):
        if isinstance(values, GeneratorType):
            constants = values.gi_code.co_consts
            if "class" in constants:
                scans["classes"] += 1
            if frozenset({"function", "method"}) in constants:
                scans["functions"] += 1
        return frozenset(values)

    def counted_sorted(values, *args, **kwargs):
        if isinstance(values, dict) and values and all(
            isinstance(value, graph_view.FileEvidence) for value in values.values()
        ):
            scans["paths"] += 1
        return sorted(values, *args, **kwargs)

    monkeypatch.setattr(graph_view, "frozenset", counted_frozenset, raising=False)
    monkeypatch.setattr(graph_view, "sorted", counted_sorted, raising=False)
    view = project_graph(_evidence_repo(tmp_path), build=True)
    assert len(view["contracts"]) > 1
    assert scans == {"classes": 1, "functions": 1, "paths": 1}


def _by_name_and_file(view: dict) -> dict[tuple[str, str], dict]:
    """Rows keyed by name *and* defining file.

    Two modules can define the same name, and the guard under test is exactly
    the one that tells those two rows apart, so a name-only key would let one
    row's verdict stand in for the other's.
    """
    return {(row["name"], row.get("file")): row for row in view["contracts"]}


def test_local_callback_call_does_not_consume_an_unrelated_definition(tmp_path):
    repo = tmp_path / "callback-repo"
    _write(repo / "src" / "library.py", "def callback():\n    return 1\n")
    _write(
        repo / "tests" / "consumer.py",
        "def invoke():\n    callback = lambda: 2\n    return callback()\n",
    )
    view = project_graph(_commit(repo), build=True)
    row = next(r for r in view["contracts"] if r["id"].endswith("/src/library.py#callback"))
    assert row["actionable"] is True
    assert not row["consumers"]
    assert row["verification"] == VERIFICATION["none"]
    assert not any(r["id"] == "name:callback" for r in view["contracts"])


def test_qualified_class_call_outranks_an_import_of_the_same_class(tmp_path):
    repo = tmp_path / "class-call-repo"
    _write(
        repo / "src" / "library.py",
        "class Carrier:\n    @classmethod\n    def open(cls):\n        return cls()\n",
    )
    _write(
        repo / "src" / "consumer.py",
        "import src.library as lib\nfrom src.library import Carrier\n"
        "def invoke():\n    return lib.Carrier.open()\n",
    )
    row = _rows(project_graph(_commit(repo), build=True))["Carrier"]
    assert row["consumers"]
    assert row["verification"] == VERIFICATION["call_edge"]


class TestParameterBindingEvidence:
    def test_a_fixture_consumed_as_a_test_parameter_is_not_a_finding(
        self, evidence: dict
    ) -> None:
        rows = _rows(evidence)

        # No CALLS edge names alpha_fixture anywhere: pytest supplies it to the
        # test by name, so the binding is the signature that consumes it.
        assert rows["alpha_fixture"]["actionable"] is False
        assert rows["alpha_fixture"]["verification"] == VERIFICATION["parameter"]

    @pytest.mark.parametrize("name", ["alpha_fixture", "beta_fixture", "gamma_fixture"])
    def test_the_rule_resolves_any_fixture_without_a_code_change(
        self, evidence: dict, name: str
    ) -> None:
        # None of the three is named in the implementation. One rule, three
        # names: a special-cased name would pass a one-fixture test and fail
        # here.
        rows = _rows(evidence)
        assert rows[name]["actionable"] is False
        assert rows[name]["verification"] == VERIFICATION["parameter"]


class TestQualifiedReferenceEvidence:
    def test_a_class_reached_through_a_module_alias_is_consumed(
        self, evidence: dict
    ) -> None:
        rows = _rows(evidence)

        # lib.Widget() arrives as a dotted callee, so the edge names
        # ``lib.Widget`` and never the bare symbol. The class is consumed by
        # being the receiver of that call.
        assert rows["Widget"]["actionable"] is False
        assert rows["Widget"]["verification"] == VERIFICATION["call_edge"]


class TestPropertyReadEvidence:
    def test_a_property_read_as_an_attribute_is_consumed(self, evidence: dict) -> None:
        rows = _rows(evidence)

        # size is defined behind @property and read as `.size`. No CALLS edge
        # names it: a property read is not a call.
        assert rows["size"]["actionable"] is False
        assert rows["size"]["verification"] == VERIFICATION["property_read"]


#: The two positions that are not calls and not attributes: a name held in a
#: ``with`` item, and a name that names a decorator. Neither produces a ``CALLS``
#: edge, so a consumer search that walks edges alone reports both as dead.
POSITIONS = """
def traced(fn):
    return fn


def hold():
    return None


def orphan():
    return 1


@traced
def decorated() -> int:
    return 1


def use() -> None:
    with hold:
        return None
"""


class TestWithAndDecoratorPositions:
    def test_a_name_used_only_as_a_with_item_is_consumed(
        self, positioned: dict
    ) -> None:
        row = _rows(positioned)["hold"]

        # The with item is a bare name, which is the syntactic position the pass
        # reads as a ``with`` use; a call there would already have an edge.
        assert row["actionable"] is False
        assert row["verification"] == VERIFICATION["reference"]

    def test_a_name_used_only_as_a_decorator_is_consumed(
        self, positioned: dict
    ) -> None:
        row = _rows(positioned)["traced"]

        assert row["actionable"] is False
        assert row["verification"] == VERIFICATION["reference"]

    def test_the_control_in_the_same_file_stays_a_finding(self, positioned: dict) -> None:
        # If the class cleared everything in the file, the two rows above would
        # hide it. Nothing names orphan.
        assert _rows(positioned)["orphan"]["actionable"] is True


class TestParameterBindingNeedsBodyConsumption:
    def test_a_property_nobody_reads_is_still_reported(self, evidence: dict) -> None:
        rows = _rows(evidence)

        # orphan_size is defined behind @property and read by nothing. A
        # signature elsewhere in the module declares a parameter of the same
        # name whose body never uses it, which binds the *parameter*, not the
        # property. Clearing the property on that basis is a false negative -
        # a real dead symbol dropped to improve a rate, which is the failure
        # this view is being fixed for.
        assert rows["orphan_size"]["actionable"] is True, (
            "a @property that is never read was cleared by an unrelated "
            "same-named parameter"
        )
        assert rows["orphan_size"]["verification"] == VERIFICATION["none"]

    def test_a_signature_that_does_not_use_its_parameter_binds_nothing(
        self, evidence: dict
    ) -> None:
        rows = _rows(evidence)

        # decoy(orphan_size) is a definition in its own right that nothing
        # calls. It is not evidence for any other row either.
        assert rows["decoy"]["actionable"] is True

    def test_a_fixture_taken_from_another_file_in_the_module_still_resolves(
        self, evidence: dict
    ) -> None:
        rows = _rows(evidence)

        # delta_fixture lives in tests/conftest.py and is consumed in
        # tests/test_fixtures.py. Two files, one module: the module fallback is
        # what keeps this resolving, and the body of the test uses the value.
        assert rows["delta_fixture"]["actionable"] is False
        assert rows["delta_fixture"]["verification"] == VERIFICATION["parameter"]


class TestImportEvidence:
    def test_a_name_imported_by_another_module_is_consumed(self, evidence: dict) -> None:
        rows = _rows(evidence)

        # reader.py imports with_property. The import is a declaration, not a
        # call, so it is the only evidence that names it.
        assert rows["with_property"]["verification"] in {
            VERIFICATION["call_edge"],
            VERIFICATION["import"],
        }
        assert rows["with_property"]["actionable"] is False


#: One name at three directory depths, each consumed by a relative statement
#: with the dot count Python actually resolves to it. The rule was read off the
#: import system rather than from memory: from ``a/b/c/pkg/deep/``, ``.theirs``
#: is ``a.b.c.pkg.deep.theirs``, ``..theirs`` is ``a.b.c.pkg.theirs`` and
#: ``...theirs`` is ``a.b.c.theirs`` - N dots climb N-1 levels out of the
#: importing file's own directory. At every depth a same-named module the
#: statement does *not* name is the control: that is what keeps the module
#: guard honest, so resolving the dots cannot hand every same-named symbol to
#: one import.
REL_PACKAGE = {
    "one/__init__.py": "",
    "one/theirs.py": "def helper() -> int:\n    return 1\n",
    "one/sibling.py": "def helper() -> int:\n    return 2\n",
    "one/user.py": "from .theirs import helper\n",
    "two/__init__.py": "",
    "two/theirs.py": "def helper() -> int:\n    return 3\n",
    "two/deep/__init__.py": "",
    "two/deep/user.py": "from ..theirs import helper\n",
    "three/__init__.py": "",
    "three/theirs.py": "def helper() -> int:\n    return 4\n",
    "three/other.py": "def helper() -> int:\n    return 5\n",
    "three/deep/__init__.py": "",
    "three/deep/deeper/__init__.py": "",
    "three/deep/deeper/user.py": "from ...theirs import helper\n",
    # A package's own __init__: `.service` there names a module *inside* the
    # package, not a module inside __init__.
    "four/__init__.py": "from .service import helper\n",
    "four/service.py": "def helper() -> int:\n    return 6\n",
    # Over-climbing statements. The tree root is not a package here, so src/
    # is the top-level package and N dots are legal only up to the file's own
    # depth (measured against the import system: at depth d under a
    # non-package root, 1..d dots are legal and d+1 is not).
    "user.py": "from ..theirs import helper\n",
    "over/deep/user.py": "from ....theirs import helper\n",
    # The same-named modules those two statements must NOT reach.
    "theirs.py": "def helper() -> int:\n    return 7\n",
    "over/deep/theirs.py": "def helper() -> int:\n    return 8\n",
    "over/deep/deeper/theirs.py": "def helper() -> int:\n    return 9\n",
}

#: The same boundary from the other side: at the repository root, one dot is
#: legal only when the root is itself a package. Measured against the import
#: system rather than assumed - a guard that reads the root as a non-package
#: drops a real consumer, which is the same defect pointed the other way. Kept
#: in its own fixture because a root ``__init__.py`` would make every
#: over-climbing case in REL_PACKAGE legal too, which is the opposite of the
#: point those cases make.
ROOT_PACKAGE = {
    "__init__.py": "",
    "root_user.py": "from .theirs import helper\n",
    "theirs.py": "def helper() -> int:\n    return 10\n",
}


class TestRelativeImportEvidence:
    """A relative import names a module only against its own package.

    ``from .theirs import helper`` is a ``relative_import`` node, not the
    ``dotted_name`` an absolute statement produces. When the collector recorded
    only ``dotted_name`` it returned before recording anything, and a genuinely
    consumed symbol was reported as unconsumed with a confident
    ``no-consumer-found`` - the same false negative this evidence class has
    already produced twice, reintroduced by the very guard that fixed the
    first one.

    Resolving the dots is the whole of the fix, and it is scoped to the
    importing file's own package: ``from .theirs import helper`` in
    ``one/user.py`` reaches only ``one/theirs.py`` and nothing else.
    """

    @pytest.fixture
    def rel_repo(self, tmp_path: Path) -> Path:
        repo = tmp_path / "rel-repo"
        for relative, content in REL_PACKAGE.items():
            _write(repo / "src" / relative, content)
        return _commit(repo)

    @pytest.fixture
    def rel_rows(self, rel_repo: Path) -> dict[tuple[str, str], dict]:
        return _by_name_and_file(project_graph(rel_repo, build=True))

    @pytest.mark.parametrize(
        ("own", "dots"),
        [
            ("src/one/theirs.py", "from .theirs import helper"),
            ("src/two/theirs.py", "from ..theirs import helper"),
            ("src/three/theirs.py", "from ...theirs import helper"),
        ],
    )
    def test_a_module_imported_relatively_is_consumed(
        self, rel_rows: dict[tuple[str, str], dict], own: str, dots: str
    ) -> None:
        row = rel_rows[("helper", own)]

        assert row["actionable"] is False, (
            f"a helper consumed by ``{dots}`` in a sibling module was reported "
            f"as unconsumed: that statement names {own}"
        )
        assert row["verification"] == VERIFICATION["import"]

    @pytest.mark.parametrize(
        "own",
        [
            "src/one/sibling.py",
            "src/three/other.py",
        ],
    )
    def test_a_same_named_definition_in_another_module_stays_a_finding(
        self, rel_rows: dict[tuple[str, str], dict], own: str
    ) -> None:
        # The control the module guard exists for, at each dot depth: rounds
        # 1-3 found this exact shape on the CALLS path, and the relative form
        # must not hand every same-named symbol in the package to one import.
        row = rel_rows[("helper", own)]

        assert row["actionable"] is True, (
            f"the function in {own} is imported by nobody and was cleared by a "
            "relative import naming a different module"
        )
        assert row["verification"] == VERIFICATION["none"]

    def test_a_relative_import_in_a_package_init_is_consumed(
        self, rel_rows: dict[tuple[str, str], dict]
    ) -> None:
        row = rel_rows[("helper", "src/four/service.py")]

        assert row["actionable"] is False, (
            "``from .service import helper`` in a package's own __init__ names "
            "four/service.py; the __init__ is the package, so the leading dot "
            "does not climb out of it"
        )
        assert row["verification"] == VERIFICATION["import"]

    def test_a_relative_import_does_not_cross_into_another_package(
        self, rel_rows: dict[tuple[str, str], dict]
    ) -> None:
        # Each package is reached only by the dot count its own depth needs, so
        # the statements cannot stand in for one another: the one-dot import in
        # src/one/user.py does not reach src/three/theirs.py, which only the
        # three-dot import in src/three/deep/user.py names.
        assert rel_rows[("helper", "src/one/theirs.py")]["actionable"] is False
        assert rel_rows[("helper", "src/three/other.py")]["actionable"] is True

    @pytest.mark.parametrize(
        ("statement", "own"),
        [
            # src/user.py is at depth 1 under a non-package root, so two dots
            # are one too many; src/over/deep/user.py is at depth 3, so four
            # are. Each must reach nothing - and a single-segment module name
            # used to reach *every* same-named file at any depth.
            ("from ..theirs import helper", "src/theirs.py"),
            ("from ..theirs import helper", "src/over/deep/theirs.py"),
            ("from ..theirs import helper", "src/over/deep/deeper/theirs.py"),
            ("from ....theirs import helper", "src/theirs.py"),
            ("from ....theirs import helper", "src/over/deep/deeper/theirs.py"),
        ],
    )
    def test_a_dot_count_cpython_rejects_evidence_for_nothing(
        self, rel_rows: dict[tuple[str, str], dict], statement: str, own: str
    ) -> None:
        # The tree root is not a package, so src/ is the top-level package and
        # CPython raises "attempted relative import beyond top-level package"
        # for both statements. The view used to climb anyway, land on a
        # single-segment module name and let the string-suffix match clear
        # *every* same-named file at any depth - one statement, several rows,
        # all falsely dropped. That is a dead symbol dropped on a confident
        # claim: the fourth round this class appeared on, and the one the card
        # exists to close.
        row = rel_rows[("helper", own)]

        assert row["actionable"] is True, (
            f"{own} was cleared by ``{statement}``, which CPython rejects: an "
            "over-climbing relative import names no module at all"
        )
        assert row["verification"] == VERIFICATION["none"]

    def test_a_root_package_makes_one_dot_legal(self, tmp_path: Path) -> None:
        # The other side of the same boundary. With a root __init__.py CPython
        # accepts ``from .theirs import helper`` in root_user.py; without one it
        # raises "no known parent package". A guard that assumed the root was
        # never a package would drop a real consumer - the same defect pointed
        # the other way, and the reason the rule reads the root from the tree
        # rather than assuming it.
        repo = tmp_path / "root-repo"
        for relative, content in ROOT_PACKAGE.items():
            _write(repo / relative, content)
        rows = _by_name_and_file(project_graph(_commit(repo), build=True))

        assert rows[("helper", "theirs.py")]["actionable"] is False, (
            "a root-level module is consumed by a one-dot relative import when "
            "the repository root is a package, which CPython accepts"
        )
        assert rows[("helper", "theirs.py")]["verification"] == VERIFICATION["import"]


class TestKnownOverMatchIsDeclared:
    """A single-segment module matches every same-named stem. Still true.

    ``_module_resolves`` compares a dotted module against a slash-separated
    stem as a *string suffix*, so a module that resolves to one segment
    matches ``theirs.py``, ``src/theirs.py`` and every other depth at once.
    A legal root one-dot import therefore clears a ``src/theirs.py`` that
    CPython never reaches.

    This is **not** the class round 5 fixed: it needs a *legal* statement, it
    dates from ``86d81ac`` (before relative imports were resolved at all), and
    on this repository it fires on 0 rows - every one of its 83 single-segment
    import records names a stdlib or third-party module. The asymmetry is
    deliberate and stated in the PR body: a rejected statement must name
    nothing (BLOCKING 5, fixed), and tightening the legal one-segment case
    would drop ``from theirs import helper`` resolving to a root
    ``theirs.py``, which CPython accepts and which this repo's own layout
    depends on.

    It is pinned here so the limit is a claim the suite makes, not something a
    reader has to rediscover: if a future change tightens this, these go red
    and the PR body has to be updated with them.
    """

    @pytest.fixture
    def shadowed_repo(self, tmp_path: Path) -> Path:
        repo = tmp_path / "shadow-repo"
        for relative, content in ROOT_PACKAGE.items():
            _write(repo / relative, content)
        _write(repo / "src" / "__init__.py", "")
        _write(repo / "src" / "theirs.py", "def helper() -> int:\n    return 12\n")
        return _commit(repo)

    def test_a_legal_one_segment_import_reaches_a_row_it_does_not_name(
        self, shadowed_repo: Path
    ) -> None:
        rows = _by_name_and_file(project_graph(shadowed_repo, build=True))

        # The declared limit, asserted so it cannot change silently.
        assert rows[("helper", "src/theirs.py")]["actionable"] is False, (
            "the one-segment over-match no longer fires: _module_resolves now "
            "matches a module as path segments. Update this test and the PR "
            "body's stated asymmetry together - and check that a root "
            "``from theirs import helper`` still resolves, or the fix has "
            "dropped a real consumer instead"
        )

    def test_the_same_class_is_reachable_from_an_absolute_import(
        self, shadowed_repo: Path
    ) -> None:
        # Confirms the limit is in the module guard and predates relative
        # import resolution: the identical over-match fires without a single
        # relative statement in the tree.
        repo = shadowed_repo.parent / "absolute-repo"
        _write(repo / "__init__.py", "")
        _write(repo / "theirs.py", "def helper() -> int:\n    return 1\n")
        _write(repo / "src" / "__init__.py", "")
        _write(repo / "src" / "theirs.py", "def helper() -> int:\n    return 2\n")
        _write(repo / "user.py", "from theirs import helper\n")
        rows = _by_name_and_file(project_graph(_commit(repo), build=True))

        assert rows[("helper", "src/theirs.py")]["actionable"] is False


class TestEvidenceNeedsItsOwnOwner:
    """A same-named member of another type is not a consumer.

    The ``CALLS`` path learned this the hard way and grew ``_shadowed_names``:
    ``lines.append(x)`` on a local list must not make ``G0Result.lines`` look
    used. The two evidence classes this view adds are matched repository-wide by
    bare name, so the same defect arrives one path over - a DTO field
    ``Payload.status`` clears ``Entity.status``, and an unrelated module's
    ``from theirs import helper`` clears ``ours.helper``. Both are false
    negatives: a real dead symbol silently dropped, which is the failure this
    card exists to close.
    """

    @pytest.fixture
    def entity_repo(self, tmp_path: Path) -> Path:
        repo = tmp_path / "entity-repo"
        _write(repo / "src" / "entity.py", ENTITY)
        _write(repo / "src" / "dto.py", DTO)
        _write(repo / "src" / "dto_reader.py", DTO_READER)
        return _commit(repo)

    @pytest.fixture
    def import_repo(self, tmp_path: Path) -> Path:
        repo = tmp_path / "import-repo"
        _write(repo / "src" / "ours.py", OURS)
        _write(repo / "src" / "theirs.py", THEIRS)
        _write(repo / "src" / "importer.py", IMPORTER)
        return _commit(repo)

    def test_a_dto_field_of_the_same_name_is_not_a_property_read(
        self, entity_repo: Path
    ) -> None:
        rows = _rows(project_graph(entity_repo, build=True))

        # Entity.status is a @property nobody reads. Payload.status is an
        # attribute of an unrelated class, read as ``payload.status``.
        assert rows["status"]["actionable"] is True, (
            "a @property that nobody reads was cleared by a same-named field "
            "on an unrelated type"
        )
        assert rows["status"]["verification"] == VERIFICATION["none"]

    def test_a_genuine_read_of_the_property_still_clears_it(
        self, entity_repo: Path
    ) -> None:
        # The other side of the guard: after it, a real read of the property
        # must still clear the row. A guard that stops the class firing would
        # pass the test above while putting the false positives back.
        repo = entity_repo.parent / "genuine-repo"
        _write(repo / "src" / "entity.py", ENTITY)
        _write(repo / "src" / "dto.py", DTO)
        _write(repo / "src" / "dto_reader.py", DTO_READER)
        _write(
            repo / "src" / "entity_reader.py",
            "from src.entity import Entity\n\n\n"
            "def describe(entity: Entity) -> str:\n    return entity.status\n",
        )
        rows = _rows(project_graph(_commit(repo), build=True))

        assert rows["status"]["actionable"] is False
        assert rows["status"]["verification"] == VERIFICATION["property_read"]

    def test_an_import_of_a_same_named_name_in_another_module_is_not_a_consumer(
        self, import_repo: Path
    ) -> None:
        rows = _by_name_and_file(project_graph(import_repo, build=True))

        # src/importer.py imports theirs.helper. ours.helper is dead, imported
        # by nobody: a name is resolved by the module that defines it, not by
        # any same-named name anywhere in the repository.
        assert rows[("helper", "src/ours.py")]["actionable"] is True, (
            "a function imported by nobody was cleared by an unrelated module "
            "importing a same-named function"
        )
        assert rows[("helper", "src/ours.py")]["verification"] == VERIFICATION["none"]
        # The imported one is genuinely consumed, so the guard is the only
        # thing separating the two rows and must not clear both.
        assert rows[("helper", "src/theirs.py")]["actionable"] is False

    def test_a_receiver_annotated_to_a_builtin_type_returns_nothing(
        self, tmp_path: Path
    ) -> None:
        # ``result = summarize(...)`` where ``summarize() -> dict`` types the
        # receiver as a builtin, not as an instance of any repo type: a
        # ``result.lines`` read is a list of text in some dict, not a proof
        # about any ``def lines`` in the repository. Two dead ``def lines``
        # must both stay actionable - the receiver guard's rejection classes
        # cover classes and functions, and this is the third shape.
        repo = tmp_path / "builtins-repo"
        _write(
            repo / "src" / "summary.py",
            "def summarize() -> dict:\n    return {}\n\nclass A:\n    def lines(self) -> list:\n        return []\n",
        )
        _write(
            repo / "src" / "printer.py",
            "from src.summary import summarize\n\n\ndef show() -> None:\n    result = summarize()\n    for line in result.lines:\n        print(line)\n",
        )
        rows = _rows(project_graph(_commit(repo), build=True))

        assert rows["lines"]["actionable"] is True, (
            "a property read whose receiver types to a builtin dict cleared a "
            "dead def lines; a builtin is not an instance of a repo type"
        )
        assert rows["lines"]["verification"] == VERIFICATION["none"]


class TestTruePositivesSurvive:
    def test_a_genuinely_dead_definition_is_still_reported(self, evidence: dict) -> None:
        rows = _rows(evidence)

        # never_used is defined, never imported, never called, never bound by
        # a signature and never read as an attribute. Silencing a true positive
        # to improve a rate is the failure this view is being fixed for.
        assert rows["never_used"]["actionable"] is True
        assert rows["never_used"]["unmatched_reason"] == "published-without-consumer"  # g0:allow:secrets t_4cedd072 — vocabulary value

    def test_a_fixture_nothing_consumes_is_still_reported(self, evidence: dict) -> None:
        rows = _rows(evidence)

        # orphan_fixture is defined but no test takes it as a parameter, so the
        # parameter rule does not fire and the row stays a finding.
        assert rows["orphan_fixture"]["actionable"] is True


class TestVerificationIsAlwaysStated:
    def test_every_row_names_how_its_consumer_evidence_was_established(
        self, evidence: dict
    ) -> None:
        known = set(VERIFICATION.values())

        assert evidence["contracts"]
        for row in evidence["contracts"]:
            assert row["verification"] in known, (
                f"{row['name']} carries no stated basis for its consumer "
                f"evidence: {row['verification']!r}"
            )

    def test_the_vocabulary_is_published_with_its_reading(self, evidence: dict) -> None:
        for value in VERIFICATION.values():
            assert value in evidence["contract_summary"]["verifications"]


class TestEvidenceDoesNotCrossRepositories:
    def test_a_name_bound_only_in_another_repository_does_not_resolve(
        self, tmp_path: Path
    ) -> None:
        # Two repositories that each define a fixture of the same name. Only one
        # of them binds that name as a parameter; the other defines it and
        # nothing consumes it. A consumer search that walked outside the
        # projected repository would clear the second one too.
        def build(name: str, consumed: bool) -> Path:
            repo = tmp_path / name
            tests = (
                "def test_uses(shared_fixture: int) -> None:\n"
                "    assert shared_fixture == 1\n"
                if consumed
                else "def test_nothing() -> None:\n    assert True\n"
            )
            _write(
                repo / "tests" / "test_shared.py",
                "import pytest\n\n\n"
                "@pytest.fixture\n"
                "def shared_fixture() -> int:\n"
                "    return 1\n\n\n" + tests,
            )
            return _commit(repo)

        consumed = project_graph(build("consumed-repo", True), build=True)
        unconsumed = project_graph(build("unconsumed-repo", False), build=True)

        assert _rows(consumed)["shared_fixture"]["actionable"] is False
        assert _rows(unconsumed)["shared_fixture"]["actionable"] is True, (
            "a fixture nothing consumes was cleared by a binding in a different "
            "repository; consumer evidence must not cross the projection boundary"
        )
