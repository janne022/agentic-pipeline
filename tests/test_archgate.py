"""The `architecture` gate (#601): breaches are added dependency edges that a
manifest contract forbids, read from the graph extractor at head and at base."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
import yaml

from agentic_pipeline import archgate, runner
from agentic_pipeline.manifest import load_validate

CONTRACTS = """
version: 1
architecture:
  layers:
    - {name: app, paths: ["app/**"]}
    - {name: components, paths: ["components/**"]}
    - {name: lib, paths: ["lib/**"]}
    - {name: api, paths: ["pkg/api/**"]}
    - {name: core, paths: ["pkg/core/**"]}
  forbidden:
    - name: no-legacy
      from: ["pkg/api/**"]
      to: ["pkg/legacy/**"]
      reason: the legacy package is being removed
    - name: no-db-in-components
      from: ["components/**"]
      to: ["lib/db.ts"]
      reason: components reach data through lib/queries
  independent:
    - name: features-apart
      groups: [["pkg/feat_a/**"], ["pkg/feat_b/**"]]
      reason: features must not know each other
"""

FILES = {
    ".apipe/pipeline.yaml": CONTRACTS,
    "tsconfig.json": json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["./*"]}}}),
    "app/page.tsx": "import { Button } from '@/components/button';\nexport default Button;\n",
    "components/button.tsx": "import { query } from '../lib/queries';\nexport const Button = query;\n",
    "lib/queries.ts": "export const query = 1;\n",
    "lib/db.ts": "export const db = 1;\n",
    "pkg/api/views.py": "from pkg.core.models import Model\n\nview = Model\n",
    "pkg/core/models.py": "Model = 1\n",
    "pkg/legacy/old.py": "OLD = 1\n",
    "pkg/feat_a/a.py": "A = 1\n",
    "pkg/feat_b/b.py": "B = 1\n",
}


def git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
        cwd=repo, capture_output=True, text=True, check=True,
    )
    return proc.stdout.strip()


def build(tmp_path: Path, files: dict[str, str] | None = None) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    for rel, text in {**FILES, **(files or {})}.items():
        put(repo, rel, text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    return repo


def put(repo: Path, rel: str, text: str) -> None:
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def change(repo: Path, files: dict[str, str]) -> list[str]:
    git(repo, "checkout", "-q", "-b", "topic")
    for rel, text in files.items():
        put(repo, rel, text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "change")
    return sorted(files)


def gate(repo: Path, changed: list[str], **kw):
    spec = load_validate(repo / ".apipe" / "pipeline.yaml").architecture
    return archgate.run(repo, spec, changed, "main", **kw)


def test_added_forbidden_python_edge_fails(tmp_path):
    repo = build(tmp_path)
    changed = change(repo, {"pkg/api/views.py":
                            "from pkg.core.models import Model\nfrom pkg.legacy.old import OLD\n"})
    violations, _ = gate(repo, changed)
    assert len(violations) == 1
    v = violations[0]
    assert "pkg/api/views.py:2" in v
    assert "pkg/legacy/old.py" in v
    assert "'no-legacy'" in v and "the legacy package is being removed" in v


def test_added_forbidden_typescript_edge_fails_via_alias(tmp_path):
    repo = build(tmp_path)
    changed = change(repo, {"components/button.tsx":
                            "import { query } from '../lib/queries';\n"
                            "import { db } from '@/lib/db';\nexport const Button = db + query;\n"})
    violations, _ = gate(repo, changed)
    assert len(violations) == 1
    assert "components/button.tsx:2" in violations[0]
    assert "lib/db.ts" in violations[0] and "'no-db-in-components'" in violations[0]


def test_added_upward_layer_edge_fails(tmp_path):
    repo = build(tmp_path)
    changed = change(repo, {"lib/queries.ts":
                            "import { Button } from '../components/button';\nexport const query = Button;\n"})
    violations, _ = gate(repo, changed)
    assert len(violations) == 1
    assert "lib/queries.ts:1" in violations[0] and "components/button.tsx" in violations[0]
    assert "contract 'lib'" in violations[0] and "layer 'components' is above layer 'lib'" in violations[0]


def test_added_upward_python_layer_edge_fails(tmp_path):
    repo = build(tmp_path)
    changed = change(repo, {"pkg/core/models.py": "from pkg.api.views import view\nModel = view\n"})
    violations, _ = gate(repo, changed)
    assert [("pkg/core/models.py:1" in v, "'core'" in v) for v in violations] == [(True, True)]


def test_independent_breach_fails(tmp_path):
    repo = build(tmp_path)
    changed = change(repo, {"pkg/feat_a/a.py": "from pkg.feat_b.b import B\nA = B\n"})
    violations, _ = gate(repo, changed)
    assert len(violations) == 1 and "'features-apart'" in violations[0]
    assert "features must not know each other" in violations[0]


def test_unrelated_change_passes(tmp_path):
    repo = build(tmp_path)
    changed = change(repo, {"pkg/core/extra.py": "X = 1\n", "README.md": "hi\n"})
    violations, notes = gate(repo, changed)
    assert violations == []
    assert any("0 breach(es) at head" in n for n in notes)


def test_existing_breach_is_a_baseline_not_a_failure(tmp_path):
    repo = build(tmp_path, {"pkg/api/views.py": "from pkg.legacy.old import OLD\nview = OLD\n"})
    changed = change(repo, {"pkg/core/extra.py": "X = 1\n"})
    violations, notes = gate(repo, changed)
    assert violations == []
    assert any("baseline: 1 existing breach(es)" in n for n in notes)
    # --all fails on every breach, the baseline included.
    all_violations, _ = gate(repo, changed, all_breaches=True)
    assert len(all_violations) == 1 and "pkg/api/views.py:1" in all_violations[0]


def test_unextracted_language_is_listed_not_checked(tmp_path):
    repo = build(tmp_path)
    changed = change(repo, {"svc/main.go": "package main\n", "docs/a.md": "x\n"})
    violations, notes = gate(repo, changed)
    assert violations == []
    assert "not checked: svc/main.go (go)" in notes
    assert not any("a.md" in n for n in notes)


def test_strict_makes_a_glob_matching_nothing_an_error(tmp_path):
    repo = build(tmp_path)
    raw = yaml.safe_load((repo / ".apipe/pipeline.yaml").read_text())
    raw["architecture"]["forbidden"][0]["to"] = ["pkg/gone/**"]
    put(repo, ".apipe/pipeline.yaml", yaml.safe_dump(raw))
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "contracts")
    changed = change(repo, {"pkg/core/extra.py": "X = 1\n"})
    assert gate(repo, changed)[0] == []
    violations, _ = gate(repo, changed, strict=True)
    assert len(violations) == 1
    assert "architecture.forbidden[0].to[0]" in violations[0] and "pkg/gone/**" in violations[0]


def test_no_section_passes_with_a_message(tmp_path):
    violations, notes = archgate.run(tmp_path, None, [], None)
    assert violations == [] and notes == ["architecture: no architecture contracts"]


def test_no_extractor_with_contracts_is_a_failure_never_a_pass(tmp_path, monkeypatch):
    repo = build(tmp_path)
    spec = load_validate(repo / ".apipe" / "pipeline.yaml").architecture

    def missing():
        raise archgate.NoGraph("absent")

    monkeypatch.setattr(archgate, "_extractor", missing)
    violations, notes = archgate.run(repo, spec, ["lib/db.ts"], "main")
    assert len(violations) == 1 and "vendored runner" in violations[0]
    assert "gate_source" in violations[0] and "apipe gate architecture" in violations[0]
    assert not any("skipped" in n for n in notes)


def test_vendored_runner_with_contracts_fails(tmp_path):
    """The flat vendored runner has no extractor: declared contracts => FAIL."""
    import os
    import sys

    from agentic_pipeline.init import vendor_pipeline

    repo = build(tmp_path)
    change(repo, {"pkg/api/views.py": "view = 1\n"})
    vendor_pipeline(repo)
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env["APIPE_DIFF_SOURCE"] = "main...HEAD"
    proc = subprocess.run(
        [sys.executable, "-I", ".apipe/pipeline/run_gate.py", "architecture"],
        cwd=repo, capture_output=True, text=True, env=env, check=False,
    )
    out = proc.stdout + proc.stderr
    assert proc.returncode != 0, out
    assert "cannot be checked" in out


def test_plain_import_of_forbidden_module_fails(tmp_path):
    repo = build(tmp_path)
    changed = change(repo, {"pkg/api/views.py": "import pkg.legacy.old\nview = 1\n"})
    violations, _ = gate(repo, changed)
    assert len(violations) == 1 and "pkg/api/views.py:1" in violations[0]
    assert "pkg/legacy/old.py" in violations[0]


def test_plain_import_as_of_forbidden_module_fails(tmp_path):
    repo = build(tmp_path)
    changed = change(repo, {"pkg/api/views.py": "import pkg.legacy.old as old\nview = old\n"})
    violations, _ = gate(repo, changed)
    assert len(violations) == 1 and "pkg/legacy/old.py" in violations[0]


def test_from_package_import_module_reaches_the_module(tmp_path):
    repo = build(tmp_path)
    changed = change(repo, {"pkg/api/views.py": "from pkg.legacy import old\nview = old\n"})
    violations, _ = gate(repo, changed)
    assert len(violations) == 1 and "pkg/legacy/old.py" in violations[0]


def test_dynamic_python_import_is_listed_as_not_checked(tmp_path):
    repo = build(tmp_path)
    changed = change(repo, {"pkg/api/views.py":
                            "import importlib\nm = importlib.import_module('pkg.legacy.old')\n"})
    violations, notes = gate(repo, changed)
    assert violations == []
    assert "not checked: pkg/api/views.py:2 (dynamic import)" in notes


def assert_could_not_check(violations: list[str], path: str) -> None:
    assert len(violations) == 1, violations
    assert violations[0].startswith(f"GATE:architecture:{path}:0: ")
    assert "could not be checked" in violations[0] and "does not parse" in violations[0]


def test_changed_unparsable_python_file_in_scope_fails(tmp_path):
    repo = build(tmp_path)
    changed = change(repo, {"pkg/api/views.py": "from pkg.core.models import Model\ndef (:\n"})
    violations, notes = gate(repo, changed)
    assert_could_not_check(violations, "pkg/api/views.py")
    assert "not checked: pkg/api/views.py (unparsable)" in notes


def test_changed_unparsable_python_file_guesses_no_fallback_edges(tmp_path):
    repo = build(tmp_path)
    changed = change(repo, {"pkg/api/views.py": "from pkg.legacy.old import OLD\ndef (:\n"})
    violations, notes = gate(repo, changed)
    assert_could_not_check(violations, "pkg/api/views.py")
    assert any("0 breach(es) at head" in n for n in notes)


def test_changed_unparsable_file_in_an_independent_group_only_fails(tmp_path):
    repo = build(tmp_path)
    changed = change(repo, {"pkg/feat_a/a.py": "def (:\n"})
    violations, _ = gate(repo, changed)
    assert_could_not_check(violations, "pkg/feat_a/a.py")


def test_changed_unparsable_file_in_a_forbidden_from_only_fails(tmp_path):
    contracts = CONTRACTS.replace('from: ["pkg/api/**"]', 'from: ["pkg/api/**", "tools/**"]')
    repo = build(tmp_path, {".apipe/pipeline.yaml": contracts, "tools/x.py": "X = 1\n"})
    changed = change(repo, {"tools/x.py": "def (:\n"})
    violations, _ = gate(repo, changed)
    assert_could_not_check(violations, "tools/x.py")


def test_changed_unparsable_file_outside_every_contract_does_not_fail(tmp_path):
    repo = build(tmp_path)
    changed = change(repo, {"tools/x.py": "def (:\n", "pkg/legacy/old.py": "def (:\n"})
    violations, notes = gate(repo, changed)
    assert violations == []
    assert "not checked: tools/x.py (unparsable)" in notes
    assert "not checked: pkg/legacy/old.py (unparsable)" in notes


def test_unparsable_python_file_unchanged_is_not_listed(tmp_path):
    repo = build(tmp_path, {"pkg/core/broken.py": "def (:\n"})
    changed = change(repo, {"pkg/api/views.py": "from pkg.core.models import Model\n"})
    violations, notes = gate(repo, changed)
    assert violations == []
    assert not any("unparsable" in n for n in notes)


def test_unchanged_unparsable_file_keeps_the_extractor_edges(tmp_path):
    repo = build(tmp_path, {"pkg/api/broken.py": "from pkg.legacy.old import OLD\ndef (:\n"})
    changed = change(repo, {"pkg/core/extra.py": "X = 1\n"})
    violations, notes = gate(repo, changed)
    assert violations == []
    assert any("baseline: 1 existing breach(es)" in n for n in notes)
    all_violations, _ = gate(repo, changed, all_breaches=True)
    assert len(all_violations) == 1 and "pkg/api/broken.py:1" in all_violations[0]


def test_repairing_an_unparsable_file_keeps_its_old_breach_a_baseline(tmp_path):
    repo = build(tmp_path, {"pkg/api/views.py": "from pkg.legacy.old import OLD\ndef (:\n"})
    changed = change(repo, {"pkg/api/views.py": "from pkg.legacy.old import OLD\n"})
    violations, notes = gate(repo, changed)
    assert violations == []
    assert any("baseline: 1 existing breach(es)" in n for n in notes)


def test_python_file_with_a_byte_order_mark_parses(tmp_path):
    repo = build(tmp_path)
    changed = change(repo, {"pkg/api/views.py": "\ufefffrom pkg.core.models import Model\n"})
    violations, notes = gate(repo, changed)
    assert violations == []
    assert not any("unparsable" in n for n in notes)


def test_module_command_fails_on_a_changed_unparsable_non_ascii_path(tmp_path, monkeypatch, capsys):
    repo = build(tmp_path)
    change(repo, {"pkg/api/vy\u00e9.py": "def (:\n"})
    monkeypatch.chdir(repo)
    assert archgate.main(["--base", "main"]) == 1
    assert "could not be checked" in capsys.readouterr().out


def test_typescript_require_literal_is_an_edge_and_fails(tmp_path):
    repo = build(tmp_path)
    changed = change(repo, {"components/button.tsx":
                            "const db = require('../lib/db');\nexport const Button = db;\n"})
    violations, notes = gate(repo, changed)
    assert len(violations) == 1 and "components/button.tsx:1" in violations[0]
    assert "lib/db.ts" in violations[0]
    assert not [n for n in notes if "(require)" in n]


def test_typescript_export_from_is_an_edge_and_fails(tmp_path):
    repo = build(tmp_path)
    changed = change(repo, {"components/button.tsx":
                            "export { db } from '@/lib/db';\n"})
    violations, _ = gate(repo, changed)
    assert len(violations) == 1 and "components/button.tsx:1" in violations[0]
    assert "lib/db.ts" in violations[0]


def test_typescript_import_call_literal_is_an_edge_and_fails(tmp_path):
    repo = build(tmp_path)
    changed = change(repo, {"components/button.tsx":
                            "export const load = () => import('../lib/db');\n"})
    violations, _ = gate(repo, changed)
    assert len(violations) == 1 and "lib/db.ts" in violations[0]


def test_typescript_non_literal_require_is_listed_as_not_checked(tmp_path):
    repo = build(tmp_path)
    changed = change(repo, {"components/button.tsx":
                            "const name = '../lib/db';\nconst db = require(name);\n"})
    violations, notes = gate(repo, changed)
    assert violations == []
    assert "not checked: components/button.tsx:2 (require)" in notes


def test_runner_reports_a_breach_and_exit_code(tmp_path):
    repo = build(tmp_path)
    change(repo, {"pkg/api/views.py": "from pkg.legacy.old import OLD\nview = OLD\n"})
    diff = git(repo, "diff", "main...HEAD")
    code = runner.run_checks(repo, diff=diff, only=["architecture"], base_ref="main")
    assert code == 1
    artifact = json.loads((repo / ".apipe/artifacts/last-check.json").read_text())
    (entry,) = artifact["gates"]
    assert entry["name"] == "architecture" and entry["status"] == "FAIL"
    assert "pkg/legacy/old.py" in entry["violations"][0]


def test_runner_passes_a_repository_without_the_section(tmp_path):
    repo = tmp_path / "r"
    (repo / ".apipe").mkdir(parents=True)
    (repo / ".apipe/pipeline.yaml").write_text("version: 1\n")
    assert runner.run_checks(repo, diff="", only=["architecture"]) == 0
    artifact = json.loads((repo / ".apipe/artifacts/last-check.json").read_text())
    (entry,) = artifact["gates"]
    assert entry["status"] == "PASS" and "architecture: no architecture contracts" in entry["notes"]


def test_the_gate_is_planned_only_when_the_section_exists(tmp_path):
    from agentic_pipeline.manifest import plan_gates

    repo = build(tmp_path)
    names = [g["name"] for g in plan_gates(load_validate(repo / ".apipe/pipeline.yaml"))]
    assert "architecture" in names
    bare = tmp_path / "bare.yaml"
    bare.write_text("version: 1\n")
    assert "architecture" not in [g["name"] for g in plan_gates(load_validate(bare))]


@pytest.mark.parametrize("pattern,path,expected", [
    ("app/**", "app/a/b.ts", True),
    ("app", "app/a/b.ts", True),
    ("lib/*.ts", "lib/x/y.ts", False),
    ("**/x.py", "x.py", True),
    ("**/x.py", "a/b/x.py", True),
    ("pkg/?.py", "pkg/a.py", True),
])
def test_glob_semantics(pattern, path, expected):
    assert archgate.glob_matches(pattern, path) is expected
