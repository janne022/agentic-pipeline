"""contract-orphans: the DECLARED graph gate (t_721843ff).

The gate reads the graph projection's actionable unmatched contracts and
fails when the diff under review touches one. Everything else — matched
contracts, the local-contract noise rows, orphans the diff never touches —
passes, and every run says what it scanned.

The fixtures mirror test_graph_projection's seeded repo: one matched pair
(greet -> make_greeting), one runner entry point, one name-mentioned
unmatched contract (the noise class), and one true orphan.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from hermes_pipeline.graph_view import project_graph
from hermes_pipeline.manifest import (
    LADDER_ORDER,
    ManifestError,
    load_validate,
    plan_gates,
)
from hermes_pipeline.runner import run_checks

DECLARED_MANIFEST = "version: 1\ngates:\n  contract_orphans: {}\n"

APP_PY = (
    "from .service import make_greeting\n"
    "from .dispatch import notify_all\n"
    "\n"
    "def greet(name: str) -> str:\n"
    "    return make_greeting(name)\n"
    "\n"
    "NOTIFIERS = [notify_all]\n"
    "\n"
    "def main() -> None:\n"
    "    greet('Ada')\n"
)

SERVICE_PY = "def make_greeting(name: str) -> str:\n    return f'Hi {name}'\n"

MAILER_PY = (
    "def send_welcome_email(address: str) -> None:\n"
    "    return None\n"
)

DISPATCH_PY = (
    "def notify_all(address: str) -> None:\n"
    "    return None\n"
)


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _fixture(tmp_path: Path, manifest: str = DECLARED_MANIFEST) -> Path:
    repo = tmp_path / "orphans-fixture"
    _write(repo / ".hermes" / "pipeline.yaml", manifest)
    _write(repo / "src" / "app.py", APP_PY)
    _write(repo / "src" / "service.py", SERVICE_PY)
    _write(repo / "src" / "mailer.py", MAILER_PY)
    _write(repo / "src" / "dispatch.py", DISPATCH_PY)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com",
         "commit", "-q", "-m", "seed"],
        cwd=repo, check=True,
    )
    return repo


def _diff(path: str) -> str:
    return (
        f"diff --git a/{path} b/{path}\n"
        f"--- a/{path}\n"
        f"+++ b/{path}\n"
        "@@ -1 +1,2 @@\n"
        "+def touched() -> None:\n"
        "+    return None\n"
    )


def _gate(repo: Path) -> dict:
    data = json.loads(
        (repo / ".hermes" / "artifacts" / "last-check.json").read_text()
    )
    return {g["name"]: g for g in data["gates"]}["contract-orphans"]


class TestDeclaredGate:
    def test_declared_gate_is_in_the_plan_as_toolkit_implemented(self, tmp_path):
        m = load_validate(_write(
            tmp_path / "m" / ".hermes" / "pipeline.yaml", DECLARED_MANIFEST))
        plan = {g["name"]: g for g in plan_gates(m)}
        entry = plan["contract-orphans"]
        assert entry["kind"] == "declared"
        # Toolkit-implemented: no user command; the engine reads the projection.
        assert entry["cmd"] is None

    def test_undeclared_gate_is_absent_from_the_plan(self, tmp_path):
        m = load_validate(_write(tmp_path / "m" / ".hermes" / "pipeline.yaml",
                                 "version: 1\n"))
        assert all(g["name"] != "contract-orphans" for g in plan_gates(m))

    def test_undeclared_gate_builds_no_graph(self, tmp_path):
        repo = _fixture(tmp_path, manifest="version: 1\n")
        assert run_checks(repo, diff=_diff("src/app.py")) == 0
        assert not (repo / ".hermes" / "graph").exists()

    def test_takes_no_options(self, tmp_path):
        p = _write(
            tmp_path / "m" / ".hermes" / "pipeline.yaml",
            "version: 1\ngates:\n  contract_orphans: { base: main }\n",
        )
        with pytest.raises(ManifestError) as ei:
            load_validate(p)
        assert any("contract_orphans" in e for e in ei.value.errors)

    def test_sits_after_contract_drift_before_e2e(self):
        names = [name for name, _kind in LADDER_ORDER]
        assert names.index("contract-drift") < names.index("contract-orphans")
        assert names.index("contract-orphans") < names.index("e2e")


class TestVerdict:
    def test_ambiguous_gate_checks_files_beyond_the_call_sample(self, tmp_path, monkeypatch):
        from hermes_pipeline import contractorphans

        row = {"name": "worker", "file": "src/definition.py", "actionable": False,
               "ambiguous_call_count": 11, "ambiguous_calls": [{"file": f"src/{i}.py"} for i in range(10)],
               "ambiguous_files": [f"src/{i}.py" for i in range(11)]}
        monkeypatch.setattr(contractorphans, "_actionable_rows", lambda repo: ([row], []))
        violations, _ = contractorphans.run(tmp_path, _diff("src/10.py"))
        assert len(violations) == 1 and "unresolved possible calls" in violations[0]

    @pytest.mark.parametrize("caller", [
        "def invoke(value):\n    worker = value\n    return worker()\n",
        "import src.candidate as module\ndef invoke(value):\n    module = value\n    return module.worker()\n",
    ])
    def test_unresolved_possible_call_holds_touched_definition_and_call_site(self, tmp_path, caller):
        repo = _fixture(tmp_path)
        _write(repo / "src" / "candidate.py", "def worker():\n    return 1\n")
        _write(repo / "src" / "caller.py", caller)
        subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com",
                        "commit", "-qm", "candidate"], cwd=repo, check=True)
        for path in ("src/candidate.py", "src/caller.py"):
            assert run_checks(repo, diff=_diff(path), only=["contract-orphans"]) == 1
            assert any("unresolved possible calls" in item for item in _gate(repo)["violations"])
        assert run_checks(repo, diff=_diff("src/app.py"), only=["contract-orphans"]) == 0

    def test_orphan_in_diff_fails_and_names_contract_file_and_why(
        self, tmp_path
    ):
        repo = _fixture(tmp_path)
        code = run_checks(repo, diff=_diff("src/mailer.py"),
                          only=["contract-orphans"])
        assert code == 1
        gate = _gate(repo)
        assert gate["status"] == "FAIL"
        violation = gate["violations"][0]
        assert violation.startswith("GATE:contract-orphans:src/mailer.py:")
        assert "send_welcome_email" in violation
        # why it was classified actionable: the projection's own reading
        assert "published-without-consumer" in violation
        assert "actionable" in violation.lower()

    def test_diff_touching_only_matched_contracts_passes(self, tmp_path):
        repo = _fixture(tmp_path)
        code = run_checks(repo, diff=_diff("src/app.py"),
                          only=["contract-orphans"])
        assert code == 0
        assert _gate(repo)["status"] == "PASS"

    def test_unrelated_orphans_do_not_fail_a_matched_diff(self, tmp_path):
        """Scoping: the repo HOLDS an orphan, but the diff never touches it."""
        repo = _fixture(tmp_path)
        view = project_graph(repo, build=True)
        assert any(
            r["name"] == "send_welcome_email" and r["actionable"]
            for r in view["contracts"]
        ), "fixture must actually hold the orphan for this to mean anything"
        code = run_checks(repo, diff=_diff("src/app.py"),
                          only=["contract-orphans"])
        assert code == 0
        gate = _gate(repo)
        assert gate["status"] == "PASS"
        assert all("send_welcome_email" not in v for v in gate["violations"])

    def test_local_contract_noise_is_never_reported(self, tmp_path):
        """notify_all is unmatched (no caller) but name-mentioned in source,
        so the projection marks it NOT actionable. The gate must keep that
        distinction: a diff touching its file still passes."""
        repo = _fixture(tmp_path)
        view = project_graph(repo, build=True)
        row = next(r for r in view["contracts"] if r["name"] == "notify_all")
        assert row["matched"] is False
        assert row["classification"] == "local-contract"
        assert row["actionable"] is False
        code = run_checks(repo, diff=_diff("src/dispatch.py"),
                          only=["contract-orphans"])
        assert code == 0
        gate = _gate(repo)
        assert gate["status"] == "PASS"
        assert all("notify_all" not in v for v in gate["violations"])

    def test_empty_diff_passes_while_saying_what_it_scanned(self, tmp_path):
        repo = _fixture(tmp_path)
        code = run_checks(repo, diff="", only=["contract-orphans"])
        assert code == 0
        gate = _gate(repo)
        assert gate["status"] == "PASS"
        notes = "\n".join(gate["notes"])
        # "nothing to scan" is said out loud, and the considered set is named:
        # an empty scan and a clean scan must not read the same.
        assert "0 file(s)" in notes
        assert "send_welcome_email" in notes

    def test_no_match_diff_names_the_contracts_it_considered(self, tmp_path):
        repo = _fixture(tmp_path)
        code = run_checks(repo, diff=_diff("src/app.py"),
                          only=["contract-orphans"])
        assert code == 0
        notes = "\n".join(_gate(repo)["notes"])
        assert "send_welcome_email" in notes
        assert "src/mailer.py" in notes


class TestGraphReader:
    def test_actionable_rows_are_read_uncapped(self, tmp_path):
        """The gate reads the full population; the projection's 250-row cap
        must not hide an actionable row from the verdict."""
        from hermes_pipeline import graph_view
        from hermes_pipeline.graph_view import actionable_unmatched_contracts

        repo = _fixture(tmp_path)
        project_graph(repo, build=True)  # index once; both reads are uncapped
        original = dict(graph_view.NODE_CAPS)
        try:
            graph_view.NODE_CAPS["contracts"] = 1
            view = project_graph(repo, build=False)
            assert view["truncation"]["contracts"]["truncated"], (
                "the cap must bind for this test to mean anything"
            )
            assert len(view["contracts"]) == 1
            rows = actionable_unmatched_contracts(repo, build=False)
        finally:
            graph_view.NODE_CAPS.clear()
            graph_view.NODE_CAPS.update(original)
        names = {r["name"] for r in rows}
        assert "send_welcome_email" in names
        assert all(r["actionable"] and not r["matched"] for r in rows)


class TestVendoredCopy:
    def test_module_imports_standalone_in_the_flat_vendored_env(self, tmp_path):
        """The vendored runner imports contractorphans at module level; the
        flat copy must import with no package context (graph_view stays lazy
        so the gate can report a loud skip where no graph can be built)."""
        from hermes_pipeline.init import vendor_pipeline

        target = tmp_path / "target"
        vendor_pipeline(target)
        import sys

        sys.path.insert(0, str(target / ".hermes" / "pipeline"))
        try:
            import contractorphans  # noqa: F401
        finally:
            sys.path.remove(str(target / ".hermes" / "pipeline"))
            sys.modules.pop("contractorphans", None)

    def test_vendored_copy_is_revendored(self):
        """The committed .hermes/pipeline/ copy must match its generator."""
        import filecmp
        import tempfile

        from hermes_pipeline.init import vendor_pipeline

        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as raw:
            generated = Path(raw) / ".hermes" / "pipeline"
            generated.parent.mkdir(parents=True, exist_ok=True)
            vendor_pipeline(Path(raw))
            assert filecmp.cmp(
                generated / "contractorphans.py",
                repo / ".hermes" / "pipeline" / "contractorphans.py",
                shallow=False,
            ), "run tools/revendor.py — the committed vendored copy drifted"
