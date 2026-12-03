"""`apipe init --json` (#417): detected facts and the settings still open."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from agentic_pipeline.cli import main
from agentic_pipeline.conventions_schema import Conventions, schema_allowed, schema_default


def put(root: Path, rel: str, text: str = "") -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def pkg(**sections: dict) -> str:
    return json.dumps(sections)


def run_json(root: Path, capsys, *extra: str) -> dict:
    assert main(["init", "--json", "--repo", str(root), *extra]) == 0
    out = capsys.readouterr().out
    return json.loads(out)


def snapshot(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*")) if p.is_file()
    }


def sources(doc: dict) -> dict[str, str]:
    return {k: v["source"] for k, v in doc["settings"].items()}


def test_python_backend(tmp_path, capsys):
    put(tmp_path, "pyproject.toml",
        '[project]\nname = "x"\ndependencies = ["fastapi>=0.1", "pytest-bdd"]\n'
        '[dependency-groups]\ndev = ["pytest"]\n')
    put(tmp_path, "uv.lock")
    put(tmp_path, "app/main.py", "x = 1\n")
    doc = run_json(tmp_path, capsys)

    assert doc["schema_version"] == 1
    facts = doc["facts"]
    assert facts["stacks"] == ["python"]
    assert facts["services"] == [{"dir": ".", "stack": "python"}]
    assert facts["graph_languages"] == ["python"]
    assert facts["frameworks"]["server"] == [{"name": "fastapi", "file": "pyproject.toml"}]
    assert facts["packages"]["bdd"] == [{"name": "pytest-bdd", "file": "pyproject.toml"}]
    assert facts["packages"]["test"] == [{"name": "pytest", "file": "pyproject.toml"}]
    assert facts["package_managers"] == [
        {"ecosystem": "python", "manager": "uv", "file": "uv.lock"}]
    assert doc["gates"] == {"unit": "pytest -q"}
    s = doc["settings"]
    assert s["repo_kind"] == {"value": "backend", "source": "detected"}
    assert s["python_env"] == {"value": "uv", "source": "detected"}
    assert s["bdd_runner"] == {"value": "pytest-bdd", "source": "detected"}
    assert s["graph_languages"] == {"value": ["python"], "source": "detected"}
    assert s["ui_library"]["source"] == "default"
    assert set(doc["undecided"]) == {k for k, v in sources(doc).items() if v == "default"}
    assert "repo_kind" not in doc["undecided"]
    assert doc["undecided"]["ui_library"]["default"] == "auto"
    assert "shadcn" in doc["undecided"]["ui_library"]["allowed"]


def test_typescript_frontend(tmp_path, capsys):
    put(tmp_path, "package.json", pkg(
        dependencies={"react": "1", "@mui/material": "5"},
        devDependencies={"tailwindcss": "3", "vitest": "1", "@playwright/test": "1"}))
    put(tmp_path, "pnpm-lock.yaml")
    put(tmp_path, "src/App.tsx", "export {}\n")
    put(tmp_path, "src/util.ts", "export {}\n")
    doc = run_json(tmp_path, capsys)

    facts = doc["facts"]
    assert facts["stacks"] == ["node"]
    assert facts["graph_languages"] == ["tsx", "typescript"]
    assert facts["packages"]["ui"] == [{"name": "@mui/material", "file": "package.json"}]
    assert facts["packages"]["styling"] == [{"name": "tailwindcss", "file": "package.json"}]
    assert facts["packages"]["test"] == [{"name": "vitest", "file": "package.json"}]
    assert facts["packages"]["e2e"] == [{"name": "@playwright/test", "file": "package.json"}]
    s = doc["settings"]
    assert s["repo_kind"]["value"] == "frontend"
    assert s["ui_library"] == {"value": "mui", "source": "detected"}
    assert s["ui_styling"] == {"value": "tailwind", "source": "detected"}
    assert s["e2e_runner"] == {"value": "playwright", "source": "detected"}
    assert s["js_package_manager"] == {"value": "pnpm", "source": "detected"}
    assert s["graph_languages"]["value"] == ["tsx", "typescript"]
    assert "ui_library" not in doc["undecided"]
    assert "bdd_runner" in doc["undecided"]


def test_fullstack_two_services(tmp_path, capsys):
    put(tmp_path, "web/package.json", pkg(dependencies={"vue": "3"}))
    put(tmp_path, "web/package-lock.json")
    put(tmp_path, "api/pyproject.toml", '[project]\nname = "api"\ndependencies = ["flask"]\n')
    doc = run_json(tmp_path, capsys)

    assert doc["facts"]["services"] == [
        {"dir": "api", "stack": "python"}, {"dir": "web", "stack": "node"}]
    assert doc["facts"]["stacks"] == ["node", "python"]
    assert doc["settings"]["repo_kind"] == {"value": "fullstack", "source": "detected"}
    assert doc["settings"]["js_package_manager"] == {"value": "npm", "source": "detected"}
    assert {"name": "vue", "file": "web/package.json"} in doc["facts"]["frameworks"]["ui"]
    assert doc["facts"]["package_managers"] == [
        {"ecosystem": "js", "manager": "npm", "file": "web/package-lock.json"}]


def test_dotnet(tmp_path, capsys):
    put(tmp_path, "Api/Api.csproj",
        '<Project Sdk="Microsoft.NET.Sdk.Web"><ItemGroup>'
        '<PackageReference Include="Reqnroll" Version="2" />'
        '<PackageReference Include="xunit" Version="2" /></ItemGroup></Project>')
    put(tmp_path, "AppHost/AppHost.csproj",
        '<Project Sdk="Aspire.AppHost.Sdk/9.0.0"></Project>')
    doc = run_json(tmp_path, capsys)

    assert doc["facts"]["stacks"] == ["dotnet"]
    assert doc["facts"]["services"] == [
        {"dir": "Api", "stack": "dotnet"}, {"dir": "AppHost", "stack": "dotnet"}]
    assert doc["facts"]["packages"]["bdd"] == [{"name": "reqnroll", "file": "Api/Api.csproj"}]
    assert doc["facts"]["packages"]["test"] == [{"name": "xunit", "file": "Api/Api.csproj"}]
    assert "build" in doc["gates"]
    s = doc["settings"]
    assert s["repo_kind"] == {"value": "backend", "source": "detected"}
    assert s["bdd_runner"] == {"value": "reqnroll", "source": "detected"}
    assert s["multi_project_orchestrator"] == {"value": "aspire", "source": "detected"}


def test_declared_beats_detected(tmp_path, capsys):
    put(tmp_path, "package.json", pkg(dependencies={"react": "1", "@mui/material": "5"}))
    put(tmp_path, ".apipe/pipeline.yaml",
        "version: 1\nconventions:\n  ui_library: heroui\n  repo_kind: auto\n")
    doc = run_json(tmp_path, capsys)

    assert doc["settings"]["ui_library"] == {"value": "heroui", "source": "declared"}
    assert "ui_library" not in doc["undecided"]
    # a declared `auto` counts as undeclared: the evidence decides
    assert doc["settings"]["repo_kind"] == {"value": "frontend", "source": "detected"}
    assert doc["facts"]["packages"]["ui"] == [{"name": "@mui/material", "file": "package.json"}]


def test_conflicting_evidence_is_undecided(tmp_path, capsys):
    put(tmp_path, "package.json", pkg(
        dependencies={"@mui/material": "5", "@heroui/react": "2"}))
    put(tmp_path, "pnpm-lock.yaml")
    put(tmp_path, "yarn.lock")
    doc = run_json(tmp_path, capsys)

    assert doc["settings"]["ui_library"]["source"] == "default"
    assert "ui_library" in doc["undecided"]
    assert {e["name"] for e in doc["facts"]["packages"]["ui"]} == {"@mui/material", "@heroui/react"}
    assert doc["settings"]["js_package_manager"]["source"] == "default"
    assert {e["manager"] for e in doc["facts"]["package_managers"]} == {"pnpm", "yarn"}


def test_shadcn_is_not_a_second_library_next_to_radix(tmp_path, capsys):
    put(tmp_path, "package.json", pkg(dependencies={"@radix-ui/react-dialog": "1"}))
    put(tmp_path, "components.json", '{"$schema": "https://ui.shadcn.com/schema.json"}')
    doc = run_json(tmp_path, capsys)
    assert doc["settings"]["ui_library"] == {"value": "shadcn", "source": "detected"}
    assert {"name": "shadcn", "file": "components.json"} in doc["facts"]["packages"]["ui"]


def test_broken_package_json_and_manifest(tmp_path, capsys):
    put(tmp_path, "bad/package.json", "{not json")
    put(tmp_path, "list/package.json", "[]")
    put(tmp_path, "py/pyproject.toml", "[broken")
    put(tmp_path, "ok/package.json", pkg(dependencies={"express": "4"}))
    put(tmp_path, ".apipe/pipeline.yaml", "version: 1\nconventions:\n  repo_kind: nonsense\n")
    doc = run_json(tmp_path, capsys)

    reasons = {u["path"]: u["reason"] for u in doc["facts"]["unreadable"]}
    assert reasons["bad/package.json"] == "invalid JSON"
    assert reasons["list/package.json"] == "not a JSON object"
    assert reasons["py/pyproject.toml"] == "invalid TOML"
    assert reasons[".apipe/pipeline.yaml"].startswith("invalid manifest:")
    assert [u["path"] for u in doc["facts"]["unreadable"]] == sorted(reasons)
    assert {"dir": "ok", "stack": "node"} in doc["facts"]["services"]
    assert doc["settings"]["repo_kind"] == {"value": "backend", "source": "detected"}


def test_non_utf8_manifest_does_not_crash(tmp_path, capsys):
    (tmp_path / "package.json").write_bytes(b"\xff\xfe\x00")
    (tmp_path / "pyproject.toml").write_bytes(b"\xff\xfe\x00")
    doc = run_json(tmp_path, capsys)
    assert {u["reason"] for u in doc["facts"]["unreadable"]} >= {"not valid UTF-8"}


def test_every_schema_key_is_in_settings(tmp_path, capsys):
    doc = run_json(tmp_path, capsys)
    keys = set(Conventions().to_dict())
    assert set(doc["settings"]) == keys
    assert set(doc["undecided"]) == keys  # an empty repo has nothing detected
    for key, entry in doc["undecided"].items():
        assert entry["default"] == schema_default(key)
        assert entry["allowed"] == schema_allowed(key)
        assert doc["settings"][key]["source"] == "default"
    assert doc["facts"]["services"] == []
    assert doc["gates"] == {}


def test_walk_skips_dependency_dirs_vendored_and_symlinks(tmp_path, capsys):
    put(tmp_path, "node_modules/x/package.json", pkg(dependencies={"react": "1"}))
    put(tmp_path, ".venv/pyproject.toml", "[project]\nname='v'\n")
    put(tmp_path, ".worktrees/w/package.json", "{}")
    put(tmp_path, "third/lib/package.json", pkg(dependencies={"vue": "3"}))
    put(tmp_path, ".apipe/pipeline.yaml", "version: 1\nvendored:\n  - third/lib\n")
    put(tmp_path, "real/package.json", "{}")
    try:
        os.symlink(tmp_path / "real", tmp_path / "link", target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")
    doc = run_json(tmp_path, capsys)
    assert doc["facts"]["services"] == [{"dir": "real", "stack": "node"}]
    assert doc["facts"]["frameworks"]["ui"] == []


def test_writes_nothing_and_is_deterministic(tmp_path, capsys):
    put(tmp_path, "web/package.json", pkg(dependencies={"react": "1"}))
    put(tmp_path, "api/pyproject.toml", '[project]\nname = "a"\ndependencies = ["django"]\n')
    before = snapshot(tmp_path)
    assert main(["init", "--json", "--repo", str(tmp_path)]) == 0
    first = capsys.readouterr()
    assert main(["init", "--json", "--repo", str(tmp_path)]) == 0
    second = capsys.readouterr()
    assert snapshot(tmp_path) == before
    assert first.out == second.out
    assert first.err == "" and first.out.endswith("}\n")
    assert str(tmp_path) not in first.out
    assert json.loads(first.out)["schema_version"] == 1


@pytest.mark.parametrize("extra", [
    ["--gate-source", "vendored"],
    ["--gate-source", "release", "--version", "1.2.3", "--sha256", "0" * 64],
    ["--version", "1.2.3"],
    ["--sha256", "0" * 64],
    ["--url", "https://example.com/x.whl"],
])
def test_json_refuses_write_options(tmp_path, capsys, extra):
    assert main(["init", "--json", "--repo", str(tmp_path), *extra]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "--json" in captured.err
    assert snapshot(tmp_path) == {}


def test_plain_init_twice_is_byte_identical(tmp_path, capsys):
    put(tmp_path, "pyproject.toml", '[project]\nname = "x"\n[tool.pytest.ini_options]\n')
    assert main(["init", "--repo", str(tmp_path)]) == 0
    first = snapshot(tmp_path)
    assert main(["init", "--repo", str(tmp_path)]) == 0
    capsys.readouterr()
    assert snapshot(tmp_path) == first
    assert ".apipe/pipeline.yaml.proposed" in first


ASPIRE = '<Project><ItemGroup><PackageReference Include="Aspire.AppHost.Sdk" /></ItemGroup></Project>'


def test_non_utf8_csproj_is_listed_once_and_rest_reported(tmp_path, capsys):
    (tmp_path / "App.csproj").write_bytes(b"\xff\xfe<Project/>")
    put(tmp_path, "web/package.json", pkg(dependencies={"express": "4"}))
    doc = run_json(tmp_path, capsys)
    bad = [u for u in doc["facts"]["unreadable"] if u["path"] == "App.csproj"]
    assert bad == [{"path": "App.csproj", "reason": "not valid UTF-8"}]
    assert {"dir": ".", "stack": "dotnet"} in doc["facts"]["services"]
    assert doc["settings"]["repo_kind"]["value"] == "backend"


def _mk_bytes_dir(root: Path, name: bytes, files: dict[bytes, bytes]) -> None:
    base = os.fsencode(root) + b"/" + name
    try:
        os.makedirs(base)
        for fname, data in files.items():
            with open(base + b"/" + fname, "wb") as fh:
                fh.write(data)
    except OSError:
        pytest.skip("this file system refuses non-UTF-8 names")


_LONE = __import__("re").compile(
    r"\\u[dD][89abAB][0-9a-fA-F]{2}(?!\\u[dD][c-fC-F][0-9a-fA-F]{2})"
    r"|(?<!\\u[dD][89abAB][0-9a-fA-F]{2})\\u[dD][c-fC-F][0-9a-fA-F]{2}"
)


@pytest.mark.skipif(os.name == "nt", reason="Windows names are UTF-16: none is invalid UTF-8")
def test_non_utf8_names_give_strict_json(tmp_path, capsys):
    _mk_bytes_dir(tmp_path, b"bad\xffdir", {b"package.json": b"\xff\xfe"})
    _mk_bytes_dir(tmp_path, b"ok", {b"package.json": b'{"dependencies": {}}'})
    assert main(["init", "--json", "--repo", str(tmp_path)]) == 0
    raw = capsys.readouterr().out
    assert not _LONE.search(raw), raw
    doc = json.loads(raw)
    json.dumps(doc, ensure_ascii=False).encode("utf-8")
    assert {"dir": "bad\\xffdir", "stack": "node"} in doc["facts"]["services"]
    assert any(u["path"] == "bad\\xffdir/package.json" for u in doc["facts"]["unreadable"])


@pytest.mark.skipif(os.name == "nt", reason="needs a name with an undecodable byte")
def test_escaped_name_differs_from_a_name_that_spells_the_escape(tmp_path, capsys):
    _mk_bytes_dir(tmp_path, b"a\xff", {b"package.json": b"{}"})
    _mk_bytes_dir(tmp_path, b"a\\xff", {b"package.json": b"{}"})
    doc = run_json(tmp_path, capsys)
    dirs = [s["dir"] for s in doc["facts"]["services"]]
    assert len(dirs) == len(set(dirs)) == 2


def test_json_keeps_astral_and_clean_names_unchanged(tmp_path, capsys):
    from agentic_pipeline.init_facts import _json_safe

    put(tmp_path, "\U0001F600/package.json", "{}")
    doc = run_json(tmp_path, capsys)
    assert {"dir": "\U0001F600", "stack": "node"} in doc["facts"]["services"]
    for clean in ("src/a b", "a\\b", "äpp", "\U0001F600"):
        assert _json_safe(clean) == clean
    assert _json_safe({"k\udcff": ["x\udcff"]}) == {"k\\xff": ["x\\xff"]}
    assert _json_safe("a\udcff") != _json_safe("a\\xff")
    assert _json_safe("a\udcff\\") != _json_safe("a\\xff\\")


def test_conventions_command_survives_non_utf8_csproj(tmp_path):
    from agentic_pipeline.conventions import _aspire_artifact
    (tmp_path / "App.csproj").write_bytes(b"\xff\xfe<Project/>")
    assert _aspire_artifact(tmp_path) is None


def test_bom_package_json_is_read_normally(tmp_path, capsys):
    (tmp_path / "package.json").write_bytes(
        b"\xef\xbb\xbf" + pkg(dependencies={"react": "1"}).encode())
    doc = run_json(tmp_path, capsys)
    assert doc["facts"]["unreadable"] == []
    assert doc["facts"]["frameworks"]["ui"] == [{"name": "react", "file": "package.json"}]


def test_directory_and_wrong_shape_inputs_do_not_crash(tmp_path, capsys):
    (tmp_path / "package.json").mkdir()
    put(tmp_path, "svc/package.json", '{"scripts": 5, "dependencies": []}')
    put(tmp_path, "svc/pyproject.toml",
        'tool = 5\nbuild-system = []\n[project]\ndependencies = "x"\n')
    put(tmp_path, "App/App.csproj", "<Project/>")
    (tmp_path / "App" / "Dir.csproj").mkdir()
    doc = run_json(tmp_path, capsys)
    paths = [u["path"] for u in doc["facts"]["unreadable"]]
    assert "svc/package.json" not in paths  # wrong shape is valid JSON, just no deps
    assert {"dir": "svc", "stack": "node"} in doc["facts"]["services"]


def test_non_utf8_pyproject_at_root_does_not_lose_gates(tmp_path, capsys):
    (tmp_path / "pyproject.toml").write_bytes(b"\xff\xfe\x00")
    put(tmp_path, "tsconfig.json", "{}")
    doc = run_json(tmp_path, capsys)
    assert doc["gates"] == {"typecheck": "tsc --noEmit"}
    assert [u["path"] for u in doc["facts"]["unreadable"]] == ["pyproject.toml"]


@pytest.mark.parametrize("where", ["third/host", "node_modules/x", ".worktrees/w"])
def test_aspire_csproj_in_skipped_dir_is_no_evidence(tmp_path, capsys, where):
    put(tmp_path, where + "/AppHost.csproj", ASPIRE)
    put(tmp_path, ".apipe/pipeline.yaml", "version: 1\nvendored:\n  - third/host\n")
    doc = run_json(tmp_path, capsys)
    assert doc["settings"]["multi_project_orchestrator"]["source"] == "default"


def test_aspire_csproj_outside_skipped_dirs_is_detected(tmp_path, capsys):
    put(tmp_path, "host/Host.csproj", ASPIRE)
    doc = run_json(tmp_path, capsys)
    assert doc["settings"]["multi_project_orchestrator"] == {
        "value": "aspire", "source": "detected"}


@pytest.mark.parametrize("where", ["node_modules/x", "third/host", ".worktrees/w", "symlink"])
def test_csproj_in_skipped_dir_proposes_no_dotnet_gate(tmp_path, capsys, where):
    if where == "symlink":
        put(tmp_path, ".apipe/pipeline.yaml", "version: 1\n")
        outside = tmp_path.parent / (tmp_path.name + "-outside")
        put(outside, "App.Tests.csproj", "<Project/>")
        try:
            os.symlink(outside, tmp_path / "link", target_is_directory=True)
        except OSError:
            pytest.skip("symlinks unavailable")
    else:
        put(tmp_path, ".apipe/pipeline.yaml", "version: 1\nvendored:\n  - third/host\n")
        put(tmp_path, where + "/App.Tests.csproj", "<Project/>")
    doc = run_json(tmp_path, capsys)
    assert doc["gates"] == {}
    from agentic_pipeline.init import propose_manifest_yaml
    assert "dotnet" not in propose_manifest_yaml(tmp_path)


def test_real_csproj_wins_over_vendored_one(tmp_path, capsys):
    put(tmp_path, ".apipe/pipeline.yaml", "version: 1\nvendored:\n  - third/host\n")
    put(tmp_path, "third/host/Vendored.Tests.csproj", "<Project/>")
    put(tmp_path, "src/deep/er/App.csproj", "<Project/>")
    doc = run_json(tmp_path, capsys)
    # the vendored project is shallower and a test project: neither may count
    assert doc["gates"] == {"build": "dotnet build src/deep/er/App.csproj"}


def test_unreadable_manifest_gives_no_vendored_skips(tmp_path, capsys):
    put(tmp_path, ".apipe/pipeline.yaml", "version: [unclosed\n")
    put(tmp_path, "third/host/App.csproj", "<Project/>")
    doc = run_json(tmp_path, capsys)
    assert doc["gates"] == {"build": "dotnet build third/host/App.csproj"}


def test_python_lockfile_beats_weaker_evidence(tmp_path, capsys):
    put(tmp_path, "pyproject.toml", '[project]\nname = "x"\n')
    put(tmp_path, "uv.lock")
    put(tmp_path, "requirements.txt")
    doc = run_json(tmp_path, capsys)
    assert doc["settings"]["python_env"] == {"value": "uv", "source": "detected"}
    managers = {(m["manager"], m["file"]) for m in doc["facts"]["package_managers"]}
    assert {("uv", "uv.lock"), ("pip", "requirements.txt")} <= managers


def test_two_python_lockfiles_leave_python_env_undecided(tmp_path, capsys):
    put(tmp_path, "uv.lock")
    put(tmp_path, "poetry.lock")
    doc = run_json(tmp_path, capsys)
    assert doc["settings"]["python_env"]["source"] == "default"
    assert "python_env" in doc["undecided"]
    managers = {m["manager"] for m in doc["facts"]["package_managers"]}
    assert {"uv", "poetry"} <= managers
