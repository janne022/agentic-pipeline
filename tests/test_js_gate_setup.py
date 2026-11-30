"""JS command gates render with Node/pnpm setup and a frozen install (#291)."""
import json

import pytest
import yaml

from agentic_pipeline.citemplate import generate_workflow
from agentic_pipeline.init import detect_markers, propose_manifest_yaml
from agentic_pipeline.manifest import ManifestError, load_validate

SCRIPTS = {"typecheck": "tsc --noEmit", "lint": "next lint", "test": "vitest run",
           "build": "next build"}


def _repo(tmp_path, *, pm=None, lock=None, nvmrc="20", engines=None):
    pkg = {"name": "app", "scripts": SCRIPTS}
    if pm:
        pkg["packageManager"] = pm
    if engines:
        pkg["engines"] = {"node": engines}
    (tmp_path / "package.json").write_text(json.dumps(pkg))
    if lock:
        (tmp_path / lock).write_text("")
    if nvmrc:
        (tmp_path / ".nvmrc").write_text(nvmrc + "\n")
    return tmp_path


def _manifest(tmp_path, body):
    p = tmp_path / ".apipe" / "pipeline.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body)
    return load_validate(p)


def _jobs(tmp_path, body):
    text = generate_workflow(_manifest(tmp_path, body), repo_root=tmp_path)
    return yaml.safe_load(text)["jobs"]


GATES = ("version: 1\ngates:\n  typecheck: { cmd: \"%s typecheck\" }\n"
         "  unit: { cmd: \"%s test\" }\n")


def test_init_proposes_package_script_gates_for_pnpm(tmp_path):
    _repo(tmp_path, pm="pnpm@10.22.0", lock="pnpm-lock.yaml")
    assert detect_markers(tmp_path) == {
        "typecheck": "pnpm typecheck", "lint": "pnpm lint",
        "unit": "pnpm test", "build": "pnpm build",
    }
    text = propose_manifest_yaml(tmp_path)
    assert 'typecheck: { cmd: "pnpm typecheck" }' in text
    assert 'build: { cmd: "pnpm build" }' in text


def test_init_proposes_only_scripts_that_exist(tmp_path):
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"lint": "x"}}))
    (tmp_path / "yarn.lock").write_text("")
    assert detect_markers(tmp_path) == {"lint": "yarn lint"}


def test_init_npm_uses_run(tmp_path):
    _repo(tmp_path, lock="package-lock.json")
    assert detect_markers(tmp_path)["lint"] == "npm run lint"


def test_pnpm_typecheck_job_step_order(tmp_path):
    _repo(tmp_path, pm="pnpm@10.22.0", lock="pnpm-lock.yaml")
    steps = _jobs(tmp_path, GATES % ("pnpm", "pnpm"))["typecheck"]["steps"]
    uses = [s.get("uses", "").split("@")[0] for s in steps]
    # setup-node first: the pnpm installer needs a modern node, and
    # `cache: pnpm` cannot work before pnpm exists.
    assert uses[:3] == ["actions/checkout", "actions/setup-node", "pnpm/action-setup"]
    assert steps[2]["with"] == {"dest": "${{ runner.temp }}/setup-pnpm"}
    assert steps[1]["with"] == {"node-version-file": ".nvmrc"}
    assert steps[3]["run"] == "pnpm install --frozen-lockfile"
    assert steps[4]["run"] == "pnpm typecheck"
    assert len(steps) == 5
    assert all("@v" in s["uses"] for s in steps if "uses" in s)


def test_npm_variant_uses_npm_ci_and_engines(tmp_path):
    _repo(tmp_path, lock="package-lock.json", nvmrc=None, engines=">=20")
    steps = _jobs(tmp_path, GATES % ("npm run", "npm"))["unit"]["steps"]
    assert [s.get("uses", "").split("@")[0] for s in steps[:2]] == [
        "actions/checkout", "actions/setup-node"]
    assert steps[1]["with"] == {"node-version": ">=20", "cache": "npm"}
    assert steps[2]["run"] == "npm ci"


def test_yarn_variant_enables_corepack(tmp_path):
    _repo(tmp_path, pm="yarn@4.1.0", lock="yarn.lock")
    steps = _jobs(tmp_path, GATES % ("yarn", "yarn"))["unit"]["steps"]
    assert steps[1]["run"] == "corepack enable"
    assert steps[2]["with"]["cache"] == "yarn"
    assert steps[3]["run"] == "yarn install --immutable"
    home = "${{ runner.temp }}/corepack"
    assert steps[1]["env"] == {"COREPACK_HOME": home}
    assert steps[3]["env"] == {"COREPACK_HOME": home}


def test_pnpm_without_packagemanager_keeps_version_and_dest(tmp_path):
    _repo(tmp_path, lock="pnpm-lock.yaml")
    steps = _jobs(tmp_path, GATES % ("pnpm", "pnpm"))["typecheck"]["steps"]
    assert steps[2]["with"] == {"dest": "${{ runner.temp }}/setup-pnpm", "version": 10}


def test_setup_none_overrides_detection(tmp_path):
    _repo(tmp_path, pm="pnpm@10.22.0", lock="pnpm-lock.yaml")
    body = "version: 1\ngates:\n  unit: { cmd: \"pnpm test\", setup: none }\n"
    steps = _jobs(tmp_path, body)["unit"]["steps"]
    assert [s.get("uses", s.get("run")).split("@")[0] for s in steps] == [
        "actions/checkout", "pnpm test"]


def test_setup_node_forces_setup_for_unrecognised_command(tmp_path):
    _repo(tmp_path, pm="pnpm@10.22.0", lock="pnpm-lock.yaml")
    body = "version: 1\ngates:\n  unit: { cmd: \"make check\", setup: node }\n"
    runs = [s.get("run") for s in _jobs(tmp_path, body)["unit"]["steps"]]
    assert "pnpm install --frozen-lockfile" in runs


def test_python_gate_in_repo_with_package_json_is_unchanged(tmp_path):
    body = "version: 1\nstacks: [python]\ngates:\n  unit: { cmd: \"pytest -q\" }\n"
    plain = _jobs(tmp_path, body)["unit"]["steps"]
    _repo(tmp_path, pm="pnpm@10.22.0", lock="pnpm-lock.yaml")
    assert _jobs(tmp_path, body)["unit"]["steps"] == plain
    assert not any("pnpm" in str(s) or "node" in str(s) for s in plain)


def test_manifest_rejects_unknown_setup(tmp_path):
    with pytest.raises(ManifestError, match="setup"):
        _manifest(tmp_path, "version: 1\ngates:\n  unit: { cmd: \"x\", setup: ruby }\n")
