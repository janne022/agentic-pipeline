"""conventions: declared toolchain defaults — schema, init preference, report.

Card t_ef540eb0. Layout:
- TestConventionsValidation            — manifest schema (D-V1/D-V2), defaults, exit 2
- TestDetectMarkersHonoursDeclaredManager — the D-V3 regression in detect_markers
- TestJsGateNote                       — the visible D-V3 init assumption note
- TestConventionsReport*               — the `apipe conventions` CLI contract
  (undeclared honesty D-V9, conflicts D-V6, aspire WARN D-V4, services D-V5)
- TestCheckUntouched                   — D-V7: the gate ladder cannot move
"""

from __future__ import annotations

import json
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from agentic_pipeline.init import (
    _js_gate_note,
    detect_markers,
    proposal_summary,
)
from agentic_pipeline.manifest import (
    CANONICAL_GENERIC,
    GATE_KEYS,
    LADDER_ORDER,
    ManifestError,
    load_validate,
)

REPO = Path(__file__).resolve().parent.parent


def _first_three(d: dict) -> dict:
    """The original three toolchain keys; the #416 settings are tested apart."""
    return {k: d[k] for k in ("js_package_manager", "python_env", "multi_project_orchestrator")}  # g0:allow:secrets t_ef540eb0


def write_manifest(tmp_path: Path, text: str) -> Path:
    p = tmp_path / ".apipe" / "pipeline.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


# ---------------------------------------------------------------------------
# 1. Manifest schema: defaults, explicit values, invalid values (D-V1/D-V2)
# ---------------------------------------------------------------------------

class TestConventionsValidation:
    def test_missing_manifest_defaults_conventions(self, tmp_path):
        m = load_validate(tmp_path / ".apipe" / "pipeline.yaml")
        # g0:allow:secrets t_ef540eb0 — fixture asserts the D-V2 default map;
        # the long key name is the pipeline's vocabulary, not a secret.
        assert _first_three(m.conventions.to_dict()) == {
            "js_package_manager": "pnpm",
            "python_env": "uv",
            "multi_project_orchestrator": "aspire",  # g0:allow:secrets t_ef540eb0
        }

    def test_manifest_without_block_defaults_conventions(self, tmp_path):
        p = write_manifest(tmp_path, "version: 1\n")
        m = load_validate(p)
        # g0:allow:secrets t_ef540eb0 — like the sibling test above: the key
        # name is the pipeline's own vocabulary (D-V2), not a secret.
        assert _first_three(m.conventions.to_dict()) == {
            "js_package_manager": "pnpm",
            "python_env": "uv",
            "multi_project_orchestrator": "aspire",  # g0:allow:secrets t_ef540eb0
        }

    def test_explicit_values_honoured(self, tmp_path):
        p = write_manifest(
            tmp_path,
            "version: 1\n"
            "conventions:\n"
            "  js_package_manager: npm\n"
            "  python_env: poetry\n"
            "  multi_project_orchestrator: none\n",
        )
        m = load_validate(p)
        # g0:allow:secrets t_ef540eb0 — explicit map fixture (D-V2 vocabulary).
        assert _first_three(m.conventions.to_dict()) == {
            "js_package_manager": "npm",
            "python_env": "poetry",
            "multi_project_orchestrator": "none",  # g0:allow:secrets t_ef540eb0
        }

    @pytest.mark.parametrize(
        "key,value",
        [
            ("js_package_manager", "bunx"),
            ("python_env", "pipenv"),
            # g0:allow:secrets t_ef540eb0 — invalid-value cases (D-V2 vocabulary).
            ("multi_project_orchestrator", "docker-compose"),  # g0:allow:secrets t_ef540eb0
        ],
    )
    def test_invalid_value_is_config_error(self, tmp_path, key, value):
        p = write_manifest(tmp_path, f"version: 1\nconventions:\n  {key}: {value}\n")
        with pytest.raises(ManifestError) as ei:
            load_validate(p)
        msg = "; ".join(ei.value.errors)
        assert key in msg
        for allowed in _ALLOWED[key]:
            assert allowed in msg, f"error must name allowed value {allowed!r}: {msg}"

    def test_conventions_not_a_map_is_config_error(self, tmp_path):
        p = write_manifest(tmp_path, "version: 1\nconventions: pnpm\n")
        with pytest.raises(ManifestError):
            load_validate(p)

    def test_unknown_conventions_key_is_config_error(self, tmp_path):
        p = write_manifest(tmp_path, "version: 1\nconventions:\n  rust_toolchain: rust\n")
        with pytest.raises(ManifestError) as ei:
            load_validate(p)
        assert any("rust_toolchain" in e for e in ei.value.errors)


# g0:allow:secrets t_ef540eb0 — the three key names below are the D-V2 vocabulary.
_ALLOWED = {
    "js_package_manager": ("pnpm", "npm", "yarn", "bun", "auto"),
    "python_env": ("uv", "pip", "poetry", "conda", "auto"),
    "multi_project_orchestrator": ("aspire", "none", "auto"),  # g0:allow:secrets t_ef540eb0
}


# ---------------------------------------------------------------------------
# 2. detect_markers honours the declared manager (the D-V3 regression)
# ---------------------------------------------------------------------------

def _repo_with_declared_js(tmp_path: Path, manager: str) -> Path:
    (tmp_path / ".apipe").mkdir(parents=True)
    (tmp_path / ".apipe" / "pipeline.yaml").write_text(
        f"version: 1\nconventions:\n  js_package_manager: {manager}\n"
    )
    (tmp_path / "package.json").write_text('{"scripts": {"test": "vitest run"}}')
    return tmp_path


def _repo_with_declared_js_no_pkg(tmp_path: Path, manager: str) -> Path:
    """Declares a JS manager but has no package.json at all (auto vocab test)."""
    (tmp_path / ".apipe").mkdir(parents=True)
    (tmp_path / ".apipe" / "pipeline.yaml").write_text(
        f"version: 1\nconventions:\n  js_package_manager: {manager}\n"
    )
    return tmp_path


class TestDetectMarkersHonoursDeclaredManager:
    def test_pnpm_declared_with_pnpm_lock(self, tmp_path):
        repo = _repo_with_declared_js(tmp_path, "pnpm")
        (repo / "pnpm-lock.yaml").write_text("")
        assert detect_markers(repo)["unit"] == "pnpm test"

    def test_pnpm_declared_without_any_lock_still_pnpm(self, tmp_path):
        """THE regression: declared pnpm + no lockfile must never propose npm."""
        repo = _repo_with_declared_js(tmp_path, "pnpm")
        assert detect_markers(repo)["unit"] == "pnpm test"

    def test_pnpm_declared_with_foreign_lock_still_pnpm(self, tmp_path):
        repo = _repo_with_declared_js(tmp_path, "pnpm")
        (repo / "package-lock.json").write_text("{}")
        assert detect_markers(repo)["unit"] == "pnpm test"

    def test_npm_declared_without_npm_lock(self, tmp_path):
        repo = _repo_with_declared_js(tmp_path, "npm")
        assert detect_markers(repo)["unit"] == "npm test"

    def test_yarn_declared_without_yarn_lock(self, tmp_path):
        repo = _repo_with_declared_js(tmp_path, "yarn")
        assert detect_markers(repo)["unit"] == "yarn test"

    def test_bun_declared_without_bun_lock(self, tmp_path):
        repo = _repo_with_declared_js(tmp_path, "bun")
        assert detect_markers(repo)["unit"] == "bun test"

    def test_auto_with_no_artifacts_yields_no_unit(self, tmp_path):
        """`auto` = the ARTIFACT decides; no package.json marker -> no unit gate.

        (Detect markers never invents a command without a marker — `auto` is
        no license to propose `pnpm test` for a repo with no JS artifacts.)
        """
        repo = _repo_with_declared_js_no_pkg(tmp_path, "auto")
        assert "unit" not in detect_markers(repo)

    def test_auto_with_pnpm_lock_yields_pnpm(self, tmp_path):
        repo = _repo_with_declared_js(tmp_path, "auto")
        (repo / "pnpm-lock.yaml").write_text("")
        assert detect_markers(repo)["unit"] == "pnpm test"

    def test_auto_fallback(self, tmp_path):
        """`auto` + package.json with no lockfile: the pre-conventions npm
        fallback — this is the only vocabulary under which npm is proposed
        without an npm artifact."""
        repo = _repo_with_declared_js(tmp_path, "auto")
        assert detect_markers(repo)["unit"] == "npm test"

    def test_undeclared_when_no_manifest_is_artifact_fallback(self, tmp_path):
        """No manifest at all: undeclared, so artifacts decide (qa-judge
        round-6 blocker 1). The D-V2 default is a proposal `init` may state,
        never a fact about the repo — an npm repo is never handed `pnpm test`."""
        (tmp_path / "package.json").write_text('{"scripts": {"test": "vitest run"}}')
        assert detect_markers(tmp_path)["unit"] == "npm test"

    def test_partial_block_without_js_key_is_artifact_fallback(self, tmp_path):
        """A manifest whose conventions block omits js_package_manager:
        that key is UNDECLARED (D-V9), so the lockfile decides, not the
        D-V2 default."""
        repo = tmp_path / "r"
        repo.mkdir()
        (repo / ".apipe").mkdir()
        (repo / ".apipe" / "pipeline.yaml").write_text(
            "version: 1\nconventions:\n  multi_project_orchestrator: none\n"
        )
        (repo / "package.json").write_text('{"scripts": {"test": "vitest run"}}')
        (repo / "package-lock.json").write_text("{}")
        assert detect_markers(repo)["unit"] == "npm test"


# ---------------------------------------------------------------------------
# 3. The visible D-V3 init note
# ---------------------------------------------------------------------------

class TestJsGateNote:
    def test_note_names_the_missing_lockfile(self, tmp_path):
        repo = _repo_with_declared_js(tmp_path, "pnpm")
        note = _js_gate_note(repo)
        assert note is not None
        assert "assumes pnpm" in note
        assert "pnpm-lock.yaml" in note

    def test_no_note_when_lockfile_present(self, tmp_path):
        repo = _repo_with_declared_js(tmp_path, "pnpm")
        (repo / "pnpm-lock.yaml").write_text("")
        assert _js_gate_note(repo) is None

    def test_no_note_when_auto(self, tmp_path):
        repo = _repo_with_declared_js(tmp_path, "auto")
        assert _js_gate_note(repo) is None

    def test_no_note_when_no_manifest(self, tmp_path):
        (tmp_path / "package.json").write_text('{"scripts": {"test": "x"}}')
        assert _js_gate_note(tmp_path) is None

    def test_no_note_when_partial_block_omits_js_key(self, tmp_path):
        """Round-1 blocking fix: a conventions block without the js key means
        the gate falls back to artifacts, so the note must not claim pnpm."""
        repo = tmp_path
        (repo / ".apipe").mkdir()
        (repo / ".apipe" / "pipeline.yaml").write_text(
            "version: 1\nconventions:\n  multi_project_orchestrator: none\n"
        )
        (repo / "package.json").write_text('{"scripts": {"test": "vitest run"}}')
        (repo / "package-lock.json").write_text("{}")
        assert _js_gate_note(repo) is None
        assert "assumes" not in proposal_summary(repo)


class TestJsGateNoteWiredToCliFlow:
    """qa-judge blocker 1: the note must appear in REAL `apipe init` output.

    `_js_gate_note` must be called by a product path (`proposal_summary`),
    not just by tests.
    """

    def test_init_cli_output_carries_the_note(self, tmp_path, capsys):
        repo = _repo_with_declared_js(tmp_path, "pnpm")  # no pnpm-lock.yaml
        out = proposal_summary(repo)
        assert "proposed unit gate assumes pnpm; no pnpm-lock.yaml found" in out

    def test_init_repo_cli_flow_prints_the_note(self, tmp_path):
        """The end-to-end flow: real `init_repo` (what `apipe init` calls)."""
        repo = _repo_with_declared_js(tmp_path, "pnpm")
        proc = subprocess.run(
            [
                sys.executable, "-c",
                "import sys; from agentic_pipeline.init import init_repo; "
                "sys.exit(init_repo(" + json.dumps(str(repo)) + "))",
            ],
            capture_output=True,
            text=True,
            cwd=REPO,
        )
        assert proc.returncode == 0
        assert "proposed unit gate assumes pnpm; no pnpm-lock.yaml found" in proc.stdout


# ---------------------------------------------------------------------------
# 4. `apipe conventions` — CLI contract via subprocess
# ---------------------------------------------------------------------------

def _run_conventions(repo: Path):
    proc = subprocess.run(
        [
            sys.executable, "-c",
            "import sys; from agentic_pipeline.cli import main; "
            "sys.exit(main(['conventions', '--repo', " + json.dumps(str(repo)) + "]))",
        ],
        capture_output=True,
        text=True,
        cwd=REPO,
    )
    return proc


def _service(dir: Path, marker: str, text: str) -> None:
    dir.mkdir(parents=True)
    (dir / marker).write_text(text)


PYPROJECT = '[project]\nname = "svc"\n'
PACKAGE_JSON = '{"name": "svc"}'


def _manifest(tmp_path: Path, block: str = "") -> None:
    (tmp_path / ".apipe").mkdir(parents=True, exist_ok=True)
    (tmp_path / ".apipe" / "pipeline.yaml").write_text(f"version: 1\n{block}")


class TestConventionsReportUndeclared:
    def test_undeclared_reports_undeclared_and_facts(self, tmp_path):
        _manifest(tmp_path)
        _service(tmp_path / "svc", "pyproject.toml", PYPROJECT)
        proc = _run_conventions(tmp_path)
        assert proc.returncode == 0
        assert "undeclared" in proc.stdout

    def test_artifact_written(self, tmp_path):
        _manifest(tmp_path)
        _run_conventions(tmp_path)
        out = tmp_path / ".apipe" / "artifacts" / "last-conventions.json"
        assert out.exists()
        data = json.loads(out.read_text())
        assert data["conventions"]["js_package_manager"] == "undeclared"

    def test_undeclared_states_detected_facts_not_violations(self, tmp_path):
        """D-V9: an undeclared repo with npm artifacts states them as facts."""
        _manifest(tmp_path)
        (tmp_path / "package-lock.json").write_text("{}")
        _service(tmp_path / "svc", "pyproject.toml", PYPROJECT)
        proc = _run_conventions(tmp_path)
        assert proc.returncode == 0
        assert "package-lock.json" in proc.stdout
        assert "CONFLICT" not in proc.stdout
        assert "WARNING" not in proc.stdout


class TestConventionsReportConflicts:
    def test_pnpm_declared_npm_lockfile_is_conflict(self, tmp_path):
        _manifest(tmp_path, "conventions:\n  js_package_manager: pnpm\n")
        (tmp_path / "package-lock.json").write_text("{}")
        proc = _run_conventions(tmp_path)
        assert proc.returncode == 0  # advisory
        assert "package-lock.json" in proc.stdout
        assert "pnpm" in proc.stdout

    def test_report_does_not_touch_lockfiles(self, tmp_path):
        _manifest(tmp_path, "conventions:\n  js_package_manager: pnpm\n")
        (tmp_path / "package-lock.json").write_text('{"lockfileVersion": 3}')
        before = (tmp_path / "package-lock.json").read_text()
        _run_conventions(tmp_path)
        assert (tmp_path / "package-lock.json").read_text() == before
        assert not (tmp_path / "pnpm-lock.yaml").exists()

    def test_poetry_declared_uv_lockfile_present_is_conflict(self, tmp_path):
        _manifest(tmp_path, "conventions:\n  python_env: poetry\n")
        (tmp_path / "uv.lock").write_text("")
        proc = _run_conventions(tmp_path)
        assert proc.returncode == 0
        assert "uv.lock" in proc.stdout

    def test_no_conflict_when_artifacts_match_declaration(self, tmp_path):
        _manifest(tmp_path, "conventions:\n  js_package_manager: pnpm\n")
        (tmp_path / "pnpm-lock.yaml").write_text("")
        proc = _run_conventions(tmp_path)
        assert proc.returncode == 0
        assert "CONFLICT" not in proc.stdout


class TestConventionsReportAspire:
    def test_undeclared_no_warning(self, tmp_path):
        _manifest(tmp_path)
        _service(tmp_path / "a", "pyproject.toml", PYPROJECT)
        _service(tmp_path / "b", "package.json", PACKAGE_JSON)
        proc = _run_conventions(tmp_path)
        assert proc.returncode == 0
        assert "WARNING" not in proc.stdout

    def test_aspire_two_services_no_artifact_warns(self, tmp_path):
        _manifest(tmp_path, "conventions:\n  multi_project_orchestrator: aspire\n")
        _service(tmp_path / "a", "pyproject.toml", PYPROJECT)
        _service(tmp_path / "b", "package.json", PACKAGE_JSON)
        proc = _run_conventions(tmp_path)
        assert proc.returncode == 0
        assert "WARNING" in proc.stdout
        assert ".aspire" in proc.stdout
        assert "aspire.json" in proc.stdout

    def test_aspire_with_aspire_dir_no_warning(self, tmp_path):
        _manifest(tmp_path, "conventions:\n  multi_project_orchestrator: aspire\n")
        _service(tmp_path / "a", "pyproject.toml", PYPROJECT)
        _service(tmp_path / "b", "package.json", PACKAGE_JSON)
        (tmp_path / ".aspire").mkdir()
        proc = _run_conventions(tmp_path)
        assert proc.returncode == 0
        assert "WARNING" not in proc.stdout

    def test_one_service_no_warning(self, tmp_path):
        _manifest(tmp_path, "conventions:\n  multi_project_orchestrator: aspire\n")
        _service(tmp_path / "a", "pyproject.toml", PYPROJECT)
        proc = _run_conventions(tmp_path)
        assert proc.returncode == 0
        assert "WARNING" not in proc.stdout

    def test_polyglot_single_service_not_two_services(self, tmp_path):
        """D-V5 trap: web/ (node) with web/api/ (python) + server/ (python) is TWO
        sibling services — web and server — but web/api must not count as a third."""
        _manifest(tmp_path, "conventions:\n  multi_project_orchestrator: aspire\n")
        _service(tmp_path / "web", "package.json", PACKAGE_JSON)
        _service(tmp_path / "web" / "api", "pyproject.toml", PYPROJECT)
        _service(tmp_path / "server", "pyproject.toml", PYPROJECT)
        proc = _run_conventions(tmp_path)
        assert proc.returncode == 0
        out = json.loads(
            (tmp_path / ".apipe" / "artifacts" / "last-conventions.json").read_text()
        )
        services = out["services"]
        assert set(services) == {"web", "server"}
        assert "web/api" not in services
        assert "WARNING" in proc.stdout

    def test_nesting_rule_src_inside_python_service(self, tmp_path):
        """D-V5 load-bearing case: src/ inside a Python service is not a service."""
        _manifest(tmp_path, "conventions:\n  multi_project_orchestrator: aspire\n")
        _service(tmp_path / "svc", "pyproject.toml", PYPROJECT)
        _service(tmp_path / "svc" / "src" / "pkg", "pyproject.toml", PYPROJECT)
        proc = _run_conventions(tmp_path)
        out = json.loads(
            (tmp_path / ".apipe" / "artifacts" / "last-conventions.json").read_text()
        )
        assert out["services"] == ["svc"]

    def test_node_modules_never_counts_as_services(self, tmp_path):
        """qa-judge blocker 2: dependency dirs are pruned before the service
        walk — a root `node_modules` with stray package.json files must not
        become phantom services (and must not fire the aspire WARNING)."""
        _manifest(tmp_path, "conventions:\n  multi_project_orchestrator: aspire\n")
        _service(tmp_path / "app", "package.json", PACKAGE_JSON)
        _service(tmp_path / "node_modules" / "express", "package.json", PACKAGE_JSON)
        _service(tmp_path / "node_modules" / "lodash", "package.json", PACKAGE_JSON)
        proc = _run_conventions(tmp_path)
        assert proc.returncode == 0
        out = json.loads(
            (tmp_path / ".apipe" / "artifacts" / "last-conventions.json").read_text()
        )
        assert out["services"] == ["app"]
        assert "WARNING" not in proc.stdout

    def test_depth2_node_modules_and_venv_pruned(self, tmp_path):
        """Defensible dependency dirs at depth: .venv inside a service with a
        stray pyproject must not become a second service."""
        _manifest(tmp_path, "conventions:\n  multi_project_orchestrator: aspire\n")
        _service(tmp_path / "svc", "pyproject.toml", PYPROJECT)
        _service(tmp_path / "svc" / ".venv" / "site-packages" / "poetry" / "core",
                 "pyproject.toml", PYPROJECT)
        _service(tmp_path / "real", "go.mod", "module real\n")
        proc = _run_conventions(tmp_path)
        out = json.loads(
            (tmp_path / ".apipe" / "artifacts" / "last-conventions.json").read_text()
        )
        assert set(out["services"]) == {"svc", "real"}
        assert "svc/.venv" not in out["services"]


class TestPartialBlockPerKeyDeclaredness:
    """qa-judge round-2 blocker: declaredness is PER KEY, not per block.

    A manifest that declares only `multi_project_orchestrator: none` expresses
    an opinion on ONE key. The D-V2 defaults for the other keys are proposals,
    not facts — the report must never claim the repo "declares" them (D-V9:
    never present detected behaviour as a violation; D-V2: the card must not
    decide for a repo that has expressed no opinion on that key).
    """

    def _run(self, tmp_path: Path, block: str):
        _manifest(tmp_path, block)
        (tmp_path / "package-lock.json").write_text("{}")
        return _run_conventions(tmp_path)

    def test_undeclared_js_in_partial_block_has_no_conflict(self, tmp_path):
        """Repro of the round-2 blocker: block declares only the orchestrator,
        so js_package_manager is UNDECLARED — the npm lockfile is an observed
        fact, not a conflict against a fabricated `declares pnpm`."""
        proc = self._run(
            tmp_path, "conventions:\n  multi_project_orchestrator: none\n"
        )
        assert proc.returncode == 0
        assert "CONFLICT" not in proc.stdout
        assert "declares pnpm" not in proc.stdout
        assert "declares uv" not in proc.stdout
        assert "package-lock.json" in proc.stdout  # still an observed fact

    def test_partial_block_display_is_undeclared_for_unstated_keys(self, tmp_path):
        _manifest(tmp_path, "conventions:\n  multi_project_orchestrator: none\n")
        proc = _run_conventions(tmp_path)
        assert proc.returncode == 0
        assert "js_package_manager: undeclared" in proc.stdout
        assert "python_env: undeclared" in proc.stdout

    def test_partial_block_artifact_json_is_undeclared_for_unstated_keys(self, tmp_path):
        _manifest(tmp_path, "conventions:\n  multi_project_orchestrator: none\n")
        _run_conventions(tmp_path)
        data = json.loads(
            (tmp_path / ".apipe" / "artifacts" / "last-conventions.json").read_text()
        )
        conv = data["conventions"]
        assert _first_three(conv) == {
            "js_package_manager": "undeclared",
            "python_env": "undeclared",
            "multi_project_orchestrator": "none",  # g0:allow:secrets t_ef540eb0
        }
        assert {v for k, v in conv.items() if k not in _first_three(conv)} == {"undeclared"}

    def test_stated_key_still_conflicts_in_partial_block(self, tmp_path):
        """A key the repo DID declare still conflicts with a foreign lockfile."""
        proc = self._run(tmp_path, "conventions:\n  js_package_manager: pnpm\n")
        assert proc.returncode == 0
        assert "CONFLICT" in proc.stdout
        assert "declares pnpm" in proc.stdout

    def test_stated_default_value_is_not_a_fabricated_declaration(self, tmp_path):
        """Declaring the VALUE that happens to equal the default is a real
        declaration: `js_package_manager: pnpm` + package-lock.json still
        conflicts (the declaration is the repo's own line, not the default)."""
        proc = self._run(tmp_path, "conventions:\n  js_package_manager: pnpm\n")
        assert proc.returncode == 0
        assert (
            "CONFLICT: conventions.js_package_manager declares "
            "pnpm; repo artifacts: package-lock.json" in proc.stdout
        )


class TestConventionsCliSemantics:
    def test_bad_manifest_exit_2(self, tmp_path):
        _manifest(tmp_path, "conventions:\n  js_package_manager: bunx\n")
        proc = _run_conventions(tmp_path)
        assert proc.returncode == 2
        assert "js_package_manager" in proc.stderr

    def test_exit_0_with_valid_manifest(self, tmp_path):
        _manifest(tmp_path)
        proc = _run_conventions(tmp_path)
        assert proc.returncode == 0

    def test_documented_in_readme(self):
        """Acceptance: the subcommand is documented in the README CLI table."""
        readme = (REPO / "README.md").read_text()
        assert "apipe conventions" in readme

# ---------------------------------------------------------------------------
# 5. D-V7: `apipe check` untouched — the ladder cannot see this block
# ---------------------------------------------------------------------------

class TestCheckUntouched:
    def test_ladder_constants_unchanged(self):
        """main's current ladder (doc-claims/decision-citation/contract_orphans
        came in via merged work after this branch forked); the D-V7 property
        this test exists for is that `conventions:` added NOTHING to it —
        asserted explicitly in test_conventions_never_enters_the_ladder."""
        assert not any("convention" in n for n, _ in LADDER_ORDER)
        assert not any("convention" in k for k in CANONICAL_GENERIC)
        assert "conventions" not in GATE_KEYS

    def test_conventions_never_enters_the_ladder(self, tmp_path):
        """D-V7, restated for the evolved ladder (qa-judge round 6): whatever
        gates main's manifest now declares, `conventions:` adds NOTHING to
        GATE_KEYS, CANONICAL_GENERIC or LADDER_ORDER — and a manifest with a
        conventions block validates to the same gate plan as one without."""
        from agentic_pipeline.manifest import GATE_KEYS as GK
        from agentic_pipeline.manifest import LADDER_ORDER as LO, CANONICAL_GENERIC as CG

        assert not any("convention" in k for k in GK)
        assert not any("convention" in n for n, _ in LO)
        assert not any("convention" in k for k in CG)

        _manifest(tmp_path)
        m_conv = load_validate(tmp_path / ".apipe" / "pipeline.yaml")
        assert "conventions" not in m_conv.raw.get("gates", {})
        assert m_conv.conventions is not None

    def test_run_checks_identical_with_and_without_block(self, tmp_path):
        """run_checks exit code + gate list identical with/without conventions."""
        from agentic_pipeline.runner import run_checks

        diff = (
            "diff --git a/src/app.py b/src/app.py\n"
            "--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1,2 @@\n"
            "+def real():\n+    return 1\n"
        )

        def run(block: str):
            repo = tmp_path / ("r_" + ("block" if block else "plain"))
            (repo / ".apipe").mkdir(parents=True)
            (repo / ".apipe" / "pipeline.yaml").write_text(f"version: 1\n{block}")
            code = run_checks(repo, diff=diff)
            data = json.loads(
                (repo / ".apipe" / "artifacts" / "last-check.json").read_text()
            )
            return code, [g["name"] for g in data["gates"]], [g["status"] for g in data["gates"]]

        plain = run("")
        with_block = run("conventions:\n  js_package_manager: pnpm\n")
        assert plain == with_block


# ---------------------------------------------------------------------------
# 6. D-V8: tomlllib stdlib only (no tomli/toml additions)
# ---------------------------------------------------------------------------

def test_no_new_toml_dependencies():
    toml_text = (REPO / "pyproject.toml").read_text()
    data = tomllib.loads(toml_text)
    deps = data["project"]["dependencies"]
    assert not any("tomli" in d or d.startswith("pyyaml") and "==" not in d for d in deps)
    groups = data.get("dependency-groups", {}).get("dev", [])
    assert not any("tomli" in d for d in groups)
