"""Re-export chains: a consumer resolves through ``export { x } from`` /
``export * from`` (TypeScript) and ``from .a import x`` in ``__init__.py``
(Python) to the defining symbol. Chains are bounded and cycle-safe, and a chain
that cannot be proven attributes nothing: the call stays ambiguous."""
import subprocess
from pathlib import Path

import pytest

from agentic_pipeline.graph_view import project_graph


def _rows(repo: Path, files: dict[str, str]) -> dict:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    for args in [("init", "-q", "-b", "main"), ("config", "user.name", "test"),
                 ("config", "user.email", "test@example.com"), ("add", "."),
                 ("commit", "-qm", "fixture")]:
        subprocess.run(["git", *args], cwd=repo, check=True)
    return {row["id"].rsplit("/", 1)[-1]: row
            for row in project_graph(repo, build=True)["contracts"]}


def _key(rows: dict, suffix: str) -> dict:
    return next(row for key, row in rows.items() if key.endswith(suffix))


def _consumed_by(row: dict, filename: str) -> bool:
    return any(consumer.split("#")[0].endswith(f"/{filename}") for consumer in row["consumers"])


def _ambiguous_from(row: dict, filename: str) -> bool:
    return any(call["file"] == filename for call in row.get("ambiguous_calls", []))


IMPL = "export function chained_job() {}\n"
USE = ("import { chained_job } from './barrel';\n"
       "export function invoke_chain() {\n  return chained_job();\n}\n")
DECOY = "export function chained_job() {}\n"


@pytest.mark.parametrize("barrel", [
    "export { chained_job } from './impl';\n",
    "export * from './impl';\n",
    "export { chained_job as chained_job } from './impl';\n",
])
def test_ts_reexport_resolves_to_the_defining_symbol(tmp_path, barrel):
    rows = _rows(tmp_path, {"impl.ts": IMPL, "decoy.ts": DECOY, "barrel.ts": barrel, "use.ts": USE})
    assert _key(rows, "impl.ts#chained_job")["matched"]
    assert _consumed_by(_key(rows, "impl.ts#chained_job"), "use.ts")
    assert not _consumed_by(_key(rows, "decoy.ts#chained_job"), "use.ts")


def test_ts_renamed_reexport_and_two_hop_chain(tmp_path):
    rows = _rows(tmp_path, {
        "impl.ts": IMPL, "decoy.ts": DECOY,
        "mid.ts": "export { chained_job as renamed_job } from './impl';\n",
        "barrel.ts": "export * from './mid';\n",
        "use.ts": "import { renamed_job as go } from './barrel';\n"
                  "export function invoke_chain() {\n  return go();\n}\n",
    })
    assert _consumed_by(_key(rows, "impl.ts#chained_job"), "use.ts")
    assert not _consumed_by(_key(rows, "decoy.ts#chained_job"), "use.ts")


def test_ts_local_export_wins_over_a_star_export(tmp_path):
    rows = _rows(tmp_path, {
        "impl.ts": IMPL,
        "barrel.ts": "export * from './impl';\nexport function chained_job() {}\n",
        "use.ts": USE,
    })
    assert _consumed_by(_key(rows, "barrel.ts#chained_job"), "use.ts")
    assert not _consumed_by(_key(rows, "impl.ts#chained_job"), "use.ts")


@pytest.mark.parametrize("files", [
    # A star cycle never reaches a definition.
    {"a.ts": "export * from './b';\n", "b.ts": "export * from './a';\n"},
    # A named re-export cycle.
    {"a.ts": "export { chained_job } from './b';\n", "b.ts": "export { chained_job } from './a';\n"},
    # A re-export from a package is not a first-party file.
    {"a.ts": "export { chained_job } from 'some-package';\n", "b.ts": "export const unrelated = 1;\n"},
    # Two stars reaching different declarations are ambiguous.
    {"a.ts": "export * from './b';\nexport * from './c';\n", "b.ts": IMPL, "c.ts": IMPL},
    # A namespace re-export is not the function.
    {"a.ts": "export * as chained_job from './b';\n", "b.ts": IMPL},
])
def test_ts_unprovable_chains_attribute_nothing(tmp_path, files):
    files = {**files, "decoy.ts": DECOY,
             "use.ts": USE.replace("./barrel", "./a")}
    rows = _rows(tmp_path, files)
    for key, row in rows.items():
        if key.endswith("#chained_job"):
            assert not _consumed_by(row, "use.ts"), key
    assert _ambiguous_from(_key(rows, "decoy.ts#chained_job"), "use.ts")


def test_ts_chain_longer_than_the_bound_attributes_nothing(tmp_path):
    files = {f"m{i}.ts": f"export {{ chained_job }} from './m{i + 1}';\n" for i in range(12)}
    files["m12.ts"] = IMPL
    files["use.ts"] = USE.replace("./barrel", "./m0")
    rows = _rows(tmp_path, files)
    assert not _consumed_by(_key(rows, "m12.ts#chained_job"), "use.ts")
    assert _ambiguous_from(_key(rows, "m12.ts#chained_job"), "use.ts")


def test_ts_chain_within_the_bound_is_followed(tmp_path):
    files = {f"m{i}.ts": f"export {{ chained_job }} from './m{i + 1}';\n" for i in range(4)}
    files["m4.ts"] = IMPL
    files["use.ts"] = USE.replace("./barrel", "./m0")
    rows = _rows(tmp_path, files)
    assert _consumed_by(_key(rows, "m4.ts#chained_job"), "use.ts")


PY_IMPL = "def chained_job():\n    return 1\n"
PY_DECOY = "def chained_job():\n    return 2\n"
PY_USE = "from pkg import chained_job\n\n\ndef invoke_chain():\n    return chained_job()\n"


@pytest.mark.parametrize("init", [
    "from .impl import chained_job\n",
    "from .mid import chained_job\n",
    "from pkg.impl import chained_job\n",
])
def test_python_init_reexport_resolves_to_the_defining_symbol(tmp_path, init):
    rows = _rows(tmp_path, {
        "pkg/__init__.py": init, "pkg/impl.py": PY_IMPL,
        "pkg/mid.py": "from .impl import chained_job\n",
        "other/decoy.py": PY_DECOY, "use.py": PY_USE,
    })
    assert _consumed_by(_key(rows, "impl.py#chained_job"), "use.py")
    assert not _consumed_by(_key(rows, "decoy.py#chained_job"), "use.py")


def test_python_reexport_renamed_along_the_chain(tmp_path):
    rows = _rows(tmp_path, {
        "pkg/__init__.py": "from .mid import renamed_job as chained_job\n", "pkg/impl.py": PY_IMPL,
        "pkg/mid.py": "from .impl import chained_job as renamed_job\n",
        "other/decoy.py": PY_DECOY, "use.py": PY_USE,
    })
    assert _consumed_by(_key(rows, "impl.py#chained_job"), "use.py")


@pytest.mark.parametrize("files", [
    # An import cycle never reaches a definition.
    {"pkg/__init__.py": "from .a import chained_job\n", "pkg/a.py": "from .b import chained_job\n",
     "pkg/b.py": "from .a import chained_job\n"},
    # A second binding of the name makes the re-export untrusted.
    {"pkg/__init__.py": "from .impl import chained_job\nchained_job = None\n", "pkg/impl.py": PY_IMPL},
    {"pkg/__init__.py": "try:\n    from .impl import chained_job\nexcept ImportError:\n"
                        "    from .fallback import chained_job\n",
     "pkg/impl.py": PY_IMPL, "pkg/fallback.py": PY_IMPL},
    # A star import hides what the module binds.
    {"pkg/__init__.py": "from .impl import *\n", "pkg/impl.py": PY_IMPL},
    # A re-export of something outside the repository.
    {"pkg/__init__.py": "from thirdparty import chained_job\n", "pkg/impl.py": "x = 1\n"},
])
def test_python_unprovable_chains_attribute_nothing(tmp_path, files):
    rows = _rows(tmp_path, {**files, "other/decoy.py": PY_DECOY, "use.py": PY_USE})
    for key, row in rows.items():
        if key.endswith("#chained_job"):
            assert not _consumed_by(row, "use.py"), key
    assert _ambiguous_from(_key(rows, "decoy.py#chained_job"), "use.py")


def test_python_chain_longer_than_the_bound_attributes_nothing(tmp_path):
    files = {f"pkg/m{i}.py": f"from .m{i + 1} import chained_job\n" for i in range(12)}
    files["pkg/m12.py"] = PY_IMPL
    files["pkg/__init__.py"] = "from .m0 import chained_job\n"
    rows = _rows(tmp_path, {**files, "other/decoy.py": PY_DECOY, "use.py": PY_USE})
    assert not _consumed_by(_key(rows, "m12.py#chained_job"), "use.py")


# Follow-ups from the #205 review.

def test_sibling_nested_def_inside_a_method_is_seen_by_its_sibling(tmp_path):
    rows = _rows(tmp_path, {
        "svc.py": "class Svc:\n    def run(self):\n"
                  "        def first_step():\n            return 1\n\n"
                  "        def second_step():\n            return first_step()\n\n"
                  "        return second_step()\n",
        "other.py": "def first_step():\n    return 2\n",
    })
    nested = next(row for key, row in rows.items()
                  if key.startswith("svc.py#") and key.split("#")[1].split("@")[0].endswith("first_step"))
    assert any(consumer.split("#")[0].endswith("/svc.py") for consumer in nested["consumers"])
    assert not _consumed_by(_key(rows, "other.py#first_step"), "svc.py")


def test_member_call_in_a_file_that_renames_the_import_away(tmp_path):
    rows = _rows(tmp_path, {
        "candidate.ts": "export function worker() {}\n",
        "caller.ts": "import { worker as run } from './candidate';\n"
                     "export function invoke(obj: any) {\n  return obj.worker();\n}\n",
    })
    row = _key(rows, "candidate.ts#worker")
    # ``obj.worker()`` names a member of an unknown receiver: it is not the import.
    assert not _consumed_by(row, "caller.ts")
    assert _ambiguous_from(row, "caller.ts")
