"""The guard ships inside the wheel (step 2, B1).

Builds the wheel once, installs it into a fresh venv and runs the hook from a
scratch git repo outside the checkout. Also checks the Hermes shim in
``plugins/pipeline-guard/__init__.py``.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

import agentic_pipeline as _REAL_PACKAGE

ROOT = Path(__file__).resolve().parents[1]
SHIM = ROOT / "plugins" / "pipeline-guard" / "__init__.py"
PUSH_MAIN = {"tool_name": "Bash", "tool_input": {"command": "git push origin main"}}
ALLOW = {"tool_name": "Bash", "tool_input": {"command": "ls"}}

pytestmark = pytest.mark.skipif(shutil.which("uv") is None, reason="uv not on PATH")


def _clean_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items()
           if k not in {"APIPE_HOME", "PYTHONPATH", "PIPELINE_GUARD_DISABLE", "VIRTUAL_ENV"}}  # g0:allow:secrets #311 env var names, not credentials
    env["HERMES_KANBAN_WORKSPACE"] = ""  # g0:allow:secrets #311 env var name, not a credential
    return env


@pytest.fixture(scope="module")
def installed(tmp_path_factory):
    base = tmp_path_factory.mktemp("guard-wheel")
    dist = base / "dist"
    subprocess.run(["uv", "build", "--wheel", "-o", str(dist), str(ROOT)],
                   check=True, capture_output=True, text=True, timeout=600)
    wheels = list(dist.glob("*.whl"))
    assert len(wheels) == 1
    venv = base / "venv"
    subprocess.run(["uv", "venv", "--python", f"{sys.version_info.major}.{sys.version_info.minor}",
                    str(venv)], check=True, capture_output=True, text=True, timeout=300)
    python = venv / ("Scripts" if os.name == "nt" else "bin") / ("python.exe" if os.name == "nt" else "python")
    subprocess.run(["uv", "pip", "install", "--python", str(python), str(wheels[0])],
                   check=True, capture_output=True, text=True, timeout=600)
    repo = base / "scratch"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
    return {"wheel": wheels[0], "python": python, "repo": repo}


def _run_hook(installed, payload: dict) -> subprocess.CompletedProcess:
    payload = {**payload, "cwd": str(installed["repo"])}
    return subprocess.run(
        [str(installed["python"]), "-P", "-m", "agentic_pipeline.guard_hook"],
        input=json.dumps(payload), capture_output=True, text=True, cwd=installed["repo"],
        env=_clean_env(), timeout=120)


def test_wheel_contains_guard_plugin(installed):
    with zipfile.ZipFile(installed["wheel"]) as zf:
        assert "agentic_pipeline/guard_plugin.py" in zf.namelist()


def test_installed_hook_blocks_push_to_main(installed):
    result = _run_hook(installed, PUSH_MAIN)
    assert result.returncode == 2, result.stderr
    assert "G-A" in result.stderr


def test_installed_hook_allows_ls(installed):
    result = _run_hook(installed, ALLOW)
    assert result.returncode == 0, result.stderr


def test_adapter_loads_canonical_module():
    from agentic_pipeline import guard_adapter, guard_plugin

    assert guard_adapter._load_plugin() is guard_plugin
    assert guard_adapter._load_plugin() is guard_adapter._load_plugin()


def _is_pkg_key(name: str) -> bool:
    return name == "agentic_pipeline" or name.startswith("agentic_pipeline.") or name.startswith("hermes_plugins")


@pytest.fixture(autouse=True)
def _restore_sys_modules():
    """Put the agentic_pipeline entries of sys.modules back exactly, dropping any a test added."""
    saved = {n: m for n, m in sys.modules.items() if _is_pkg_key(n)}
    yield
    for name in [n for n in sys.modules if _is_pkg_key(n) and n not in saved]:
        del sys.modules[name]
    sys.modules.update(saved)
    assert sys.modules["agentic_pipeline"] is _REAL_PACKAGE


def _load_shim_without_src(monkeypatch):
    """Load the shim by path, as Hermes does, with src and the package not importable."""
    src = str((ROOT / "src").resolve())
    kept = [p for p in sys.path if str(Path(p or ".").resolve()) != src]
    monkeypatch.setattr(sys, "path", kept)
    for name in [n for n in sys.modules if n == "agentic_pipeline" or n.startswith("agentic_pipeline.")]:
        monkeypatch.delitem(sys.modules, name)
    spec = importlib.util.spec_from_file_location(
        "hermes_plugins.pipeline_guard_shim_under_test", SHIM, submodule_search_locations=[str(SHIM.parent)])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_shim_registers_hook_and_matches_canonical(monkeypatch, tmp_path):
    monkeypatch.delenv("PIPELINE_GUARD_DISABLE", raising=False)  # g0:allow:secrets #311 env var name, not a credential
    monkeypatch.setenv("HERMES_KANBAN_WORKSPACE", str(tmp_path))  # g0:allow:secrets #311 env var name, not a credential
    shim = _load_shim_without_src(monkeypatch)
    registered = []

    class Ctx:
        def register_hook(self, name, _callback):
            registered.append(name)

    shim.register(Ctx())
    assert registered == ["pre_tool_call"]
    from agentic_pipeline import guard_plugin

    args = {"command": "git push origin main"}
    got = shim._on_pre_tool_call(tool_name="terminal", args=args)
    assert got["action"] == "block"
    assert got == guard_plugin._on_pre_tool_call(tool_name="terminal", args=args)


@pytest.mark.parametrize("body", [
    "raise ImportError('boom inside guard_plugin')",
    "import agentic_pipeline_no_such_dependency",
])
def test_shim_propagates_import_errors_inside_guard_plugin(monkeypatch, tmp_path, body):
    """An import failure inside guard_plugin must not trigger the src fallback."""
    pkg = tmp_path / "agentic_pipeline"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "guard_plugin.py").write_text(body + "\n", encoding="utf-8")
    src = str((ROOT / "src").resolve())
    kept = [p for p in sys.path if str(Path(p or ".").resolve()) != src]
    monkeypatch.setattr(sys, "path", [str(tmp_path), *kept])
    for name in [n for n in sys.modules if n == "agentic_pipeline" or n.startswith("agentic_pipeline.")]:
        monkeypatch.delitem(sys.modules, name)
    spec = importlib.util.spec_from_file_location(
        "hermes_plugins.pipeline_guard_shim_err", SHIM, submodule_search_locations=[str(SHIM.parent)])
    module = importlib.util.module_from_spec(spec)
    with pytest.raises(ImportError) as info:
        spec.loader.exec_module(module)
    assert not isinstance(info.value, ModuleNotFoundError) or info.value.name == "agentic_pipeline_no_such_dependency"
    assert src not in [str(Path(p or ".").resolve()) for p in sys.path]


def test_shim_exposes_the_canonical_public_names(monkeypatch):
    shim = _load_shim_without_src(monkeypatch)
    from agentic_pipeline import guard_plugin

    for name in ("register", "RULE_IDS", "push_base", "_on_pre_tool_call", "_push_invocations",
                 "_msys_drive_path", "_EXTENSION_DIRS"):
        assert getattr(shim, name) is getattr(guard_plugin, name), name


def test_real_package_is_in_sys_modules_after_shim_tests():
    assert sys.modules.get("agentic_pipeline") is _REAL_PACKAGE
