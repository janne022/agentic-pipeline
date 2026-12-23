"""The generated native config against the `architecture` gate (#634 item 1).

The rules of a generated file are evaluated here with the semantics of the tool:
neither import-linter nor dependency-cruiser is a test dependency.
"""

from __future__ import annotations

import itertools
import json
import re
import subprocess
import tomllib
from pathlib import Path

import pytest

from agentic_pipeline import archexport, archgate, cli
from agentic_pipeline.manifest import ManifestError, load_validate

GOLDEN = Path(__file__).parent / "golden_archexport"
TOOL_OF = {"python": ("import-linter", "toml"), "typescript": ("dependency-cruiser", "cjs")}
MANIFEST_OF = {"python": GOLDEN / "pipeline.yaml", "typescript": GOLDEN / "typescript.yaml"}

FILES = {
    "python": [
        "src/shop/__init__.py",
        "src/shop/api/__init__.py", "src/shop/api/views.py",
        "src/shop/domain/__init__.py", "src/shop/domain/order.py",
        "src/shop/infra/__init__.py", "src/shop/infra/sql.py",
        "src/shop/web/__init__.py", "src/shop/web/http.py",
        "src/shop/db.py",
        "src/shop/billing/__init__.py", "src/shop/billing/invoice.py",
        "src/shop/catalog/__init__.py", "src/shop/catalog/item.py",
    ],
    "typescript": [
        "app/page.tsx", "app/api/route.ts",
        "components/button.tsx",
        "lib/db/client.ts", "lib/queries.ts",
        "features/billing/a.ts", "features/search/b.ts",
    ],
}


def _spec(language: str):
    return load_validate(MANIFEST_OF[language]).architecture


def _manifest(tmp_path: Path, body: str):
    path = tmp_path / "pipeline.yaml"
    path.write_text("version: 1\narchitecture:\n" + body, encoding="utf-8")
    return load_validate(path).architecture


def _generate(spec, language: str, files=None):
    return archexport.generate(spec, TOOL_OF[language][0],
                               FILES[language] if files is None else files)


# -- golden files ------------------------------------------------------------


@pytest.mark.parametrize("language", ["python", "typescript"])
@pytest.mark.parametrize("kind", ["all", "layers", "forbidden", "independent"])
def test_golden(language, kind):
    spec = _spec(language)
    if kind != "all":
        spec = type(spec)(**{kind: getattr(spec, kind)})
    tool, suffix = TOOL_OF[language]
    # `importlinter.toml` is the Python fixture with every contract type.
    stem = "importlinter" if (language, kind) == ("python", "all") else f"{language}-{kind}"
    tsconfig = "tsconfig.json" if language == "typescript" else None
    text = archexport.generate(spec, tool, FILES[language], tsconfig).text
    assert text == (GOLDEN / f"{stem}.{suffix}").read_text(encoding="utf-8")


# -- the gate's verdict against the generated rules --------------------------


def _module(path: str) -> str:
    return path.removeprefix("src/").removesuffix(".py").removesuffix("/__init__").replace("/", ".")


def _under(module: str, parent: str) -> bool:
    return module == parent or module.startswith(parent + ".")


def _config(text: str) -> dict:
    """The object a generated dependency-cruiser file exports (comments removed)."""
    body = text.split("module.exports = ", 1)[1].rstrip().rstrip(";")
    return json.loads(re.sub(r"  // [^\n]*", "", body))


#: import-linter's two behaviours for overlapping source and forbidden modules.
VERSIONS = ("2.12-2.17", "2.18")


def _linter_forbids(version: str, contract: dict, modules: set[str], a: str, b: str) -> bool:
    """Whether one `forbidden` contract breaks on the direct import of ``b`` by ``a``."""
    as_packages = contract.get("as_packages", True)

    def inside(parent: str) -> set[str]:
        return {m for m in modules if _under(m, parent)} if as_packages else {parent}

    for source in contract["source_modules"]:
        for target in contract["forbidden_modules"]:
            if source == target:
                continue
            sources, targets = inside(source), inside(target)
            if version == "2.18":
                # The shared modules are taken out of the outer package.
                shared = sources & targets
                if len(sources) >= len(targets):
                    sources -= shared
                else:
                    targets -= shared
            elif as_packages and (_under(source, target) or _under(target, source)):
                continue  # before 2.18 an overlapping pair is skipped, and reported kept
            if a in sources and b in targets:
                return True
    return False


def _tool_forbids(language: str, text: str, src: str, dst: str, files=None,
                  version: str = "2.18") -> bool:
    if language == "python":
        contracts = tomllib.loads(text)["tool"]["importlinter"]["contracts"]
        assert all(c["type"] == "forbidden" and c["allow_indirect_imports"] is True
                   for c in contracts), "any other contract follows indirect chains"
        modules = {_module(f) for f in files or FILES["python"]}
        return any(_linter_forbids(version, c, modules, _module(src), _module(dst))
                   for c in contracts)
    config = _config(text)

    def hit(side: dict, path: str) -> bool:
        return bool(re.search(side["path"], path)) and not (
            "pathNot" in side and re.search(side["pathNot"], path))

    return any(hit(r["from"], src) and hit(r["to"], dst) for r in config["forbidden"])


def _assert_agrees(spec, language: str, files: list[str]) -> None:
    text = archexport.generate(spec, TOOL_OF[language][0], files).text
    verdicts = set()
    for src, dst in itertools.permutations(files, 2):
        gate = bool(archgate.breaches_of(spec, {(src, dst): 1}))
        for version in VERSIONS:
            tool = _tool_forbids(language, text, src, dst, files, version)
            assert tool == gate, (version, src, dst)
        verdicts.add(gate)
    assert verdicts == {True, False}


@pytest.mark.parametrize("language", ["python", "typescript"])
def test_generated_rules_forbid_the_edges_the_gate_forbids(language):
    _assert_agrees(_spec(language), language, FILES[language])


def test_dependency_cruiser_keeps_the_first_matching_layer(tmp_path):
    spec = _manifest(tmp_path, """  layers:
    - {name: ui, paths: ["app/ui/**"]}
    - {name: app, paths: ["app/**"]}
    - {name: lib, paths: ["lib/**", "app/shared/**"]}
""")
    _assert_agrees(spec, "typescript",
                   ["app/ui/a.ts", "app/ui/b.ts", "app/x.ts", "app/shared/s.ts", "lib/l.ts"])


def test_dependency_cruiser_reads_what_the_gate_reads():
    text = archexport.generate(_spec("typescript"), "dependency-cruiser",
                               FILES["typescript"], "tsconfig.json").text
    options = _config(text)["options"]
    # `import type` is an edge of the gate.
    assert options["tsPreCompilationDeps"] is True  # g0:allow:secrets #634: an option name
    assert options["tsConfig"] == {"fileName": "tsconfig.json"}
    assert options["exclude"] == {"path": "node_modules"}


def test_dependency_cruiser_accepts_the_regexes():
    # It refuses a quantified group ("unsafe regular expression") and reads nothing.
    text = _generate(_spec("typescript"), "typescript").text
    config = _config(text)
    for rule in config["forbidden"]:
        for rx in (*rule["from"].values(), *rule["to"].values()):
            assert not re.search(r"\)[*+?{]", rx), rx


def test_too_many_wildcards_for_dependency_cruiser_are_refused(tmp_path):
    globs = ", ".join(f'"p{i}/**/*.ts"' for i in range(20))
    spec = _manifest(tmp_path, f"""  forbidden:
    - {{name: wide, from: [{globs}], to: ["lib/**"], reason: r}}
""")
    with pytest.raises(archexport.ExportError) as exc:
        archexport.generate(spec, "dependency-cruiser")
    assert "'wide'" in exc.value.errors[0]


# -- what cannot be expressed -------------------------------------------------


@pytest.mark.parametrize("language", ["python", "typescript"])
def test_what_is_not_covered_is_in_the_file(language):
    config = _generate(_spec(language), language)
    assert any("adds" in note for note in config.notes)
    mark = "#" if language == "python" else "//"
    for note in config.notes:
        assert f"{mark} - {note}\n" in config.text


def test_contract_of_the_other_language_is_listed_not_dropped(tmp_path):
    spec = _manifest(tmp_path, """  forbidden:
    - {name: py-rule, from: ["pkg/a/**"], to: ["pkg/b/**"], reason: r}
    - {name: ts-rule, from: ["web/**"], to: ["lib/**"], reason: r}
""")
    files = ["pkg/a/x.py", "pkg/b/y.py", "web/p.ts", "lib/q.ts"]
    linter = archexport.generate(spec, "import-linter", files)
    contracts = tomllib.loads(linter.text)["tool"]["importlinter"]["contracts"]
    assert [c["name"] for c in contracts] == ["py-rule"]
    assert any("'ts-rule'" in n and "not in this file" in n for n in linter.notes)
    cruiser = archexport.generate(spec, "dependency-cruiser", files)
    assert any("'py-rule'" in n and "Python" in n for n in cruiser.notes)


def test_no_contract_in_the_tools_language_is_refused():
    with pytest.raises(archexport.ExportError) as exc:
        archexport.generate(_spec("typescript"), "import-linter", FILES["typescript"])
    assert "no contract" in exc.value.errors[-1]


# -- overlapping modules ------------------------------------------------------

OVERLAP_FILES = [
    "pkg/__init__.py", "pkg/a.py", "pkg/db.py",
    "pkg/sub/__init__.py", "pkg/sub/c.py", "pkg/sub/d.py",
    "top/__init__.py", "top/t.py",
]
NOBODY_IMPORTS_DB = """  forbidden:
    - {name: nobody-imports-db, from: ["pkg/**"], to: ["pkg/db.py"], reason: r}
"""
OVERLAPS = {
    "the docs' example": NOBODY_IMPORTS_DB,
    "source inside forbidden": """  forbidden:
    - {name: n, from: ["pkg/sub/**"], to: ["pkg/**"], reason: r}
""",
    "the same package": """  forbidden:
    - {name: n, from: ["pkg/sub/**"], to: ["pkg/sub/**"], reason: r}
""",
    "a package's own __init__": """  forbidden:
    - {name: n, from: ["pkg/__init__.py"], to: ["pkg/db.py"], reason: r}
""",
    "a later layer inside an earlier one": """  layers:
    - {name: top, paths: ["top/**"]}
    - {name: all, paths: ["pkg/**"]}
    - {name: nested, paths: ["pkg/sub/**"]}
""",
    "an earlier layer inside a later one": """  layers:
    - {name: sub, paths: ["pkg/sub/**"]}
    - {name: rest, paths: ["pkg/**"]}
""",
    "independent groups": """  independent:
    - {name: i, groups: [["pkg/**"], ["pkg/sub/**"]], reason: r}
""",
}


@pytest.mark.parametrize("body", OVERLAPS.values(), ids=OVERLAPS)
def test_overlapping_modules_are_checked_by_every_version(tmp_path, body):
    _assert_agrees(_manifest(tmp_path, body), "python", OVERLAP_FILES)


def test_overlapping_modules_are_listed_one_by_one_and_noted(tmp_path):
    config = archexport.generate(_manifest(tmp_path, NOBODY_IMPORTS_DB), "import-linter",
                                 OVERLAP_FILES)
    (contract,) = tomllib.loads(config.text)["tool"]["importlinter"]["contracts"]
    assert contract["as_packages"] is False
    assert contract["source_modules"] == ["pkg", "pkg.a", "pkg.db", "pkg.sub", "pkg.sub.c",
                                          "pkg.sub.d"]
    assert contract["forbidden_modules"] == ["pkg.db"]
    (note,) = [n for n in config.notes if "'nobody-imports-db'" in n]
    assert "before 2.18" in note and "added later" in note and "2.3" in note
    assert f"# - {note}\n" in config.text


def test_modules_that_do_not_overlap_stay_packages():
    # A package covers the modules added to it later; a list of modules does not.
    assert "as_packages" not in _generate(_spec("python"), "python").text


def test_a_nested_later_layer_with_no_file_of_its_own_is_noted(tmp_path):
    spec = _manifest(tmp_path, OVERLAPS["a later layer inside an earlier one"])
    config = archexport.generate(spec, "import-linter", OVERLAP_FILES)
    names = [c["name"] for c in tomllib.loads(config.text)["tool"]["importlinter"]["contracts"]]
    assert names == ["all"]
    assert any("'nested'" in n and "not in this file" in n for n in config.notes)


@pytest.mark.parametrize(("files", "why"), [
    (None, "tracked files"),
    # `pkg/plain` has no __init__.py: the tool cannot be given its modules.
    (["pkg/__init__.py", "pkg/plain/x.py"], "__init__.py"),
])
def test_an_overlap_that_cannot_be_listed_is_refused(tmp_path, files, why):
    spec = _manifest(tmp_path, """  forbidden:
    - {name: n, from: ["pkg/plain/**"], to: ["pkg/**"], reason: r}
""")
    with pytest.raises(archexport.ExportError) as exc:
        archexport.generate(spec, "import-linter", files)
    assert "'n'" in exc.value.errors[0] and why in exc.value.errors[0]


@pytest.mark.parametrize("name", ['"a\\n"', '"a\\nb"'])
def test_contract_name_with_a_newline_is_refused(tmp_path, name):
    with pytest.raises(ManifestError):
        _manifest(tmp_path, f"""  forbidden:
    - {{name: {name}, from: ["a/**"], to: ["b/**"], reason: r}}
""")


def test_glob_segment_with_a_trailing_newline_is_no_module():
    with pytest.raises(ValueError, match="identifier"):
        archexport.glob_to_module("pkg/sub\n/**")


@pytest.mark.parametrize(("files", "tool"), [
    (FILES["python"], "import-linter"),
    (FILES["typescript"], "dependency-cruiser"),
])
def test_tool_follows_the_language_of_the_contracts(files, tool):
    language = "python" if tool == "import-linter" else "typescript"
    assert archexport.choose_tool(_spec(language), files) == tool


@pytest.mark.parametrize("files", [None, [], ["pkg/a/x.py", "web/p.ts", "lib/q.ts"]])
def test_tool_is_not_guessed(tmp_path, files):
    spec = _manifest(tmp_path, """  forbidden:
    - {name: a, from: ["pkg/a/**"], to: ["web/**"], reason: r}
""")
    with pytest.raises(archexport.ExportError) as exc:
        archexport.choose_tool(spec, files)
    assert "--tool" in exc.value.errors[0]


# -- the command --------------------------------------------------------------


def _repo(tmp_path: Path, language: str) -> Path:
    repo = tmp_path / "repo"
    (repo / ".apipe").mkdir(parents=True)
    (repo / ".apipe" / "pipeline.yaml").write_bytes(MANIFEST_OF[language].read_bytes())
    for rel in FILES[language]:
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text("", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    return repo


def _export(repo: Path, *args: str) -> int:
    return cli.main(["architecture", "export", "--repo", str(repo), *args])


@pytest.mark.parametrize("language", ["python", "typescript"])
def test_cli_chooses_the_tool_warns_and_repeats_the_same_bytes(tmp_path, capsys, language):
    repo = _repo(tmp_path, language)
    assert _export(repo, "--output", "out.cfg") == 0
    first = (repo / "out.cfg").read_bytes()
    assert f"--tool {TOOL_OF[language][0]}".encode() in first.splitlines()[0]
    assert "warning: not covered: " in capsys.readouterr().err
    assert _export(repo, "--output", "out.cfg") == 0
    assert (repo / "out.cfg").read_bytes() == first


@pytest.mark.parametrize("content", [
    b'[tool.importlinter]\nroot_package = "mine"\n',
    b"module.exports = {};\n",
    b"",
    b"\xff\xfe not text",
])
def test_cli_keeps_a_config_the_user_wrote(tmp_path, capsys, content):
    repo = _repo(tmp_path, "python")
    (repo / "mine.toml").write_bytes(content)
    assert _export(repo, "--output", "mine.toml") == 2
    assert (repo / "mine.toml").read_bytes() == content
    assert "kept" in capsys.readouterr().err


def test_cli_replaces_its_own_output_after_a_manifest_change(tmp_path):
    repo = _repo(tmp_path, "python")
    assert _export(repo, "--output", "c.toml") == 0
    first = (repo / "c.toml").read_bytes()
    (repo / ".apipe" / "pipeline.yaml").write_text(
        "version: 1\narchitecture:\n  forbidden:\n    - {name: n, from: ['src/shop/api/**'],"
        " to: ['src/shop/db.py'], reason: r}\n", encoding="utf-8")
    assert _export(repo, "--output", "c.toml") == 0
    assert (repo / "c.toml").read_bytes() != first


@pytest.mark.parametrize("language", ["python", "typescript"])
def test_cli_keeps_an_edited_generated_file_unless_forced(tmp_path, capsys, language):
    repo = _repo(tmp_path, language)
    out = repo / "out.cfg"
    assert _export(repo, "--output", "out.cfg") == 0
    generated = out.read_bytes()
    for edited in (generated + b"# mine\n",
                   generated.replace(b"adds", b"mine", 1),
                   # No hash line: nothing says the file is as apipe wrote it.
                   b"\n".join(line for line in generated.split(b"\n")
                              if b"apipe-sha256" not in line)):
        out.write_bytes(edited)
        assert _export(repo, "--output", "out.cfg") == 2
        assert out.read_bytes() == edited
        assert "--force" in capsys.readouterr().err
    assert _export(repo, "--output", "out.cfg", "--force") == 0
    assert out.read_bytes() == generated


def test_cli_takes_a_crlf_checkout_of_its_output_as_unedited(tmp_path):
    repo = _repo(tmp_path, "python")
    assert _export(repo, "--output", "c.toml") == 0
    out = repo / "c.toml"
    out.write_bytes(out.read_bytes().replace(b"\n", b"\r\n"))
    assert _export(repo, "--output", "c.toml") == 0


def test_cli_force_does_not_replace_a_config_the_user_wrote(tmp_path):
    repo = _repo(tmp_path, "python")
    (repo / "mine.toml").write_bytes(b"[tool.importlinter]\n")
    assert _export(repo, "--output", "mine.toml", "--force") == 2
    assert (repo / "mine.toml").read_bytes() == b"[tool.importlinter]\n"


def test_cli_refuses_an_output_it_cannot_read(tmp_path, capsys):
    repo = _repo(tmp_path, "python")
    (repo / "dir").mkdir()
    assert _export(repo, "--output", "dir") == 2
    assert "error:" in capsys.readouterr().err


def test_cli_refuses_a_contract_it_cannot_express(tmp_path, capsys):
    repo = _repo(tmp_path, "python")
    (repo / ".apipe" / "pipeline.yaml").write_text(
        "version: 1\narchitecture:\n  forbidden:\n    - {name: bad, from: ['src/*/api/**'],"
        " to: ['src/shop/db.py'], reason: r}\n", encoding="utf-8")
    assert _export(repo, "--output", "c.toml") == 2
    assert "'bad'" in capsys.readouterr().err
    assert not (repo / "c.toml").exists()
