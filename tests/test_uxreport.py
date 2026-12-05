"""`apipe ux-report` — deterministic, advisory flow-cost and clutter counts.

Card t_58efce76. Every test here also guards the *non*-goal: this report is
NOT a gate. If a future change makes any of these counts block CI, the D-C1
tests in this file turn red.
"""

from __future__ import annotations

import ast
import json
import socket
import subprocess
from pathlib import Path

from agentic_pipeline import uxreport
from agentic_pipeline.cli import main

RULE_IDS = {
    "flow-steps",
    "flow-failure-longer-than-happy",
    "surface-interactive-count",
    "surface-form-field-count",
    "surface-competing-primaries",
}
# D-C2: a single scalar hides which rule fired. None of these may appear as a
# JSON key at ANY level of the report.
FORBIDDEN_KEYS = {"score", "total", "index", "grade", "overall", "percent"}
NETWORK_IMPORTS = {
    "requests", "urllib", "urllib3", "httpx", "aiohttp", "socket",
    "playwright", "selenium", "openai", "anthropic", "http",
}
# The ladder frozen at origin/main 7fc86fb6d7, extended by t_721843ff (the
# graph gate) and by #601 (the declared `architecture` gate, between doc-claims
# and decision-citation) — ux-report must not add to it.
LADDER_AT_ORIGIN_MAIN = (
    "g0-laziness",
    "secrets",
    "db-guard",
    "pr-checklist",
    "supply-chain",
    "doc-claims",
    "architecture",
    "decision-citation",
    "lint",
    "typecheck",
    "unit",
    "unit-graph",
    "build",
    "contract-drift",
    "contract-orphans",
    "e2e",
)
CLEAN_DIFF = (
    "diff --git a/src/app.py b/src/app.py\n"
    "--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1,2 @@\n"
    "+def real():\n+    return 1\n"
)

HAPPY_ONLY = """Feature: Checkout
  Scenario: buy one item
    Given a stocked item
    When the user pays
    Then the order is placed
"""
# failure path 6 steps > happy path 3 steps
FAILURE_LONGER = """Feature: Checkout
  Scenario: buy one item
    Given a stocked item
    When the user pays
    Then the order is placed

  @failure
  Scenario: payment declined
    Given a stocked item
    When the user pays
    And the card is declined
    Then an error banner is shown
    And the cart is preserved
    And a retry hint is shown
"""
# failure path 2 steps < happy path 3 steps
FAILURE_SHORTER = """Feature: Checkout
  Scenario: buy one item
    Given a stocked item
    When the user pays
    Then the order is placed

  @empty
  Scenario: empty cart
    Given an empty cart
    Then a hint is shown
"""

FIELDS = "\n".join(f'      <input name="f{i}" />' for i in range(1, 13))
BIG_FORM = f"""export function BigForm() {{
  return (
    <form>
{FIELDS}
      <button variant="default" type="button">Save</button>
      <button variant="primary" type="button">Publish</button>
    </form>
  );
}}
"""
SMALL_FORM = """export function SmallForm() {
  return (
    <form>
      <input name="email" />
      <button variant="default" type="submit">Send</button>
    </form>
  );
}
"""


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)


def _fixture(root: Path, files: dict[str, str], branch: str = "feature") -> Path:
    """A git repo whose BASE (main) holds no UI files; `files` land on a branch.

    The report scopes its surface counts to the *changed* UI files, so the
    fixture has to have a real diff against a resolvable base.
    """
    root.mkdir(parents=True, exist_ok=True)
    repo = root / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "fixture")
    _git(repo, "config", "user.email", "fixture@example.com")
    _git(repo, "remote", "add", "origin", "https://github.com/acme/widgets.git")
    _git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/heads/main")
    (repo / "README.md").write_text("# base\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "base")
    _git(repo, "checkout", "-b", branch)
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "feature")
    return repo


def _rule(payload: dict, name: str) -> dict:
    matches = [r for r in payload["rules"] if r["rule"] == name]
    assert matches, f"rule {name} is missing from the report"
    return matches[0]


def _forbidden_keys(node) -> set[str]:
    hits: set[str] = set()
    if isinstance(node, dict):
        for key, value in node.items():
            if key.lower() in FORBIDDEN_KEYS:
                hits.add(key)
            hits |= _forbidden_keys(value)
    elif isinstance(node, list):
        for value in node:
            hits |= _forbidden_keys(value)
    return hits


def _imported_top_levels(source: str) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    return names


class TestReportShape:
    def test_emits_the_five_rule_ids_with_counts_and_evidence(self, tmp_path, capsys):
        repo = _fixture(tmp_path, {
            ".apipe/journeys/checkout.feature": HAPPY_ONLY,
            "src/BigForm.tsx": BIG_FORM,
        })
        assert main(["ux-report", "--repo", str(repo), "--json"]) == 0
        payload = json.loads(capsys.readouterr().out)

        assert {r["rule"] for r in payload["rules"]} == RULE_IDS
        for rule in payload["rules"]:
            assert isinstance(rule["count"], int), f"{rule['rule']} has no count"
            assert rule["count"] >= 0
            assert rule["evidence"], f"{rule['rule']} shipped a count with no evidence"

    def test_only_changed_ui_files_are_scoped_in(self, tmp_path, capsys):
        repo = _fixture(tmp_path, {
            ".apipe/journeys/checkout.feature": HAPPY_ONLY,
            "src/BigForm.tsx": BIG_FORM,
            "docs/notes.md": "<button variant=\"primary\">not UI source</button>\n",
        })
        assert main(["ux-report", "--repo", str(repo), "--json"]) == 0
        payload = json.loads(capsys.readouterr().out)

        assert payload["scope"]["ui_files"] == 1
        assert payload["scope"]["changed_files"] == 3
        assert "docs/notes.md" not in json.dumps(payload)

    def test_human_output_is_grouped_by_rule_and_prints_the_scope(self, tmp_path, capsys):
        repo = _fixture(tmp_path, {
            ".apipe/journeys/checkout.feature": HAPPY_ONLY,
            "src/BigForm.tsx": BIG_FORM,
        })
        assert main(["ux-report", "--repo", str(repo)]) == 0
        out = capsys.readouterr().out
        assert "scope: diff" in out
        for rule in RULE_IDS:
            assert f"{rule}:" in out


class TestNoCompositeScore:
    """D-C2: named per-rule counts only. A scalar score is a reject."""

    def test_json_has_no_scalar_score_key_at_any_level(self, tmp_path, capsys):
        repo = _fixture(tmp_path, {
            ".apipe/journeys/checkout.feature": FAILURE_LONGER,
            "src/BigForm.tsx": BIG_FORM,
        })
        assert main(["ux-report", "--repo", str(repo), "--json"]) == 0
        payload = json.loads(capsys.readouterr().out)

        assert _forbidden_keys(payload) == set()
        # ... and the per-rule counts it must have instead are really present.
        assert all("count" in r for r in payload["rules"])

    def test_human_output_never_prints_a_percentage_or_grade(self, tmp_path, capsys):
        repo = _fixture(tmp_path, {
            ".apipe/journeys/checkout.feature": FAILURE_LONGER,
            "src/BigForm.tsx": BIG_FORM,
        })
        assert main(["ux-report", "--repo", str(repo)]) == 0
        out = capsys.readouterr().out.lower()
        assert "%" not in out
        for word in ("grade", "overall score", "ux score"):
            assert word not in out


class TestCountsAreReal:
    """D-C3: count what is countable, and let the fixture decide the count."""

    def test_failure_path_longer_than_the_happy_path_is_reported(self, tmp_path, capsys):
        repo = _fixture(tmp_path, {".apipe/journeys/checkout.feature": FAILURE_LONGER})
        assert main(["ux-report", "--repo", str(repo), "--json"]) == 0
        rule = _rule(json.loads(capsys.readouterr().out),
                     "flow-failure-longer-than-happy")

        assert rule["count"] == 1
        assert "payment declined" in " ".join(rule["evidence"])

    def test_failure_path_equal_or_shorter_is_not_reported(self, tmp_path, capsys):
        repo = _fixture(tmp_path, {".apipe/journeys/checkout.feature": FAILURE_SHORTER})
        assert main(["ux-report", "--repo", str(repo), "--json"]) == 0
        rule = _rule(json.loads(capsys.readouterr().out),
                     "flow-failure-longer-than-happy")

        assert rule["count"] == 0

    def test_step_count_is_the_number_of_step_lines(self, tmp_path, capsys):
        repo = _fixture(tmp_path, {".apipe/journeys/checkout.feature": FAILURE_LONGER})
        assert main(["ux-report", "--repo", str(repo), "--json"]) == 0
        rule = _rule(json.loads(capsys.readouterr().out), "flow-steps")

        assert rule["count"] == 9  # 3 happy + 6 failure
        assert "journeys/checkout.feature" in " ".join(rule["evidence"])

    def test_twelve_fields_in_one_form_region_are_reported(self, tmp_path, capsys):
        repo = _fixture(tmp_path, {"src/BigForm.tsx": BIG_FORM})
        assert main(["ux-report", "--repo", str(repo), "--json"]) == 0
        rule = _rule(json.loads(capsys.readouterr().out), "surface-form-field-count")

        assert rule["count"] == 12
        assert "12" in " ".join(rule["evidence"])

    def test_interactive_elements_are_counted_per_changed_file(self, tmp_path, capsys):
        repo = _fixture(tmp_path, {
            "src/BigForm.tsx": BIG_FORM,      # 12 inputs + 2 buttons
            "src/SmallForm.tsx": SMALL_FORM,  # 1 input + 1 button
        })
        assert main(["ux-report", "--repo", str(repo), "--json"]) == 0
        rule = _rule(json.loads(capsys.readouterr().out), "surface-interactive-count")

        assert rule["count"] == 16
        evidence = " ".join(rule["evidence"])
        assert "src/BigForm.tsx=14" in evidence
        assert "src/SmallForm.tsx=2" in evidence

    def test_two_candidate_primaries_in_one_region_compete(self, tmp_path, capsys):
        repo = _fixture(tmp_path, {
            "src/BigForm.tsx": BIG_FORM,      # 2 primaries in one <form>
            "src/SmallForm.tsx": SMALL_FORM,  # 1 primary
        })
        assert main(["ux-report", "--repo", str(repo), "--json"]) == 0
        rule = _rule(json.loads(capsys.readouterr().out), "surface-competing-primaries")

        assert rule["count"] == 1
        assert "src/BigForm.tsx" in " ".join(rule["evidence"])


class TestSkipsAreHonest:
    def test_absent_journeys_dir_is_a_skip_not_a_fabricated_zero(self, tmp_path, capsys):
        repo = _fixture(tmp_path, {"src/BigForm.tsx": BIG_FORM})
        assert main(["ux-report", "--repo", str(repo), "--json"]) == 0
        payload = json.loads(capsys.readouterr().out)

        for name in ("flow-steps", "flow-failure-longer-than-happy"):
            rule = _rule(payload, name)
            assert rule["state"] == "SKIP"
            assert rule["count"] is None
            assert rule["evidence"]

    def test_absent_journeys_dir_is_skipped_on_stdout_too(self, tmp_path, capsys):
        repo = _fixture(tmp_path, {"src/BigForm.tsx": BIG_FORM})
        assert main(["ux-report", "--repo", str(repo)]) == 0
        out = capsys.readouterr().out
        assert "flow-steps: SKIP" in out

    def test_not_measured_section_names_the_proxy_and_the_rejected_question(
        self, tmp_path, capsys
    ):
        repo = _fixture(tmp_path, {".apipe/journeys/checkout.feature": HAPPY_ONLY})
        assert main(["ux-report", "--repo", str(repo)]) == 0
        out = capsys.readouterr().out

        assert "NOT MEASURED" in out
        lowered = out.lower()
        assert "proxy" in lowered
        assert "logical placement" in lowered

    def test_every_count_ships_its_selector_and_what_it_misses(self, tmp_path, capsys):
        repo = _fixture(tmp_path, {
            ".apipe/journeys/checkout.feature": FAILURE_LONGER,
            "src/BigForm.tsx": BIG_FORM,
        })
        assert main(["ux-report", "--repo", str(repo), "--json"]) == 0
        payload = json.loads(capsys.readouterr().out)

        for rule in payload["rules"]:
            if rule["state"] != "MEASURED":
                continue
            text = " ".join(rule["evidence"]).lower()
            assert "missing" in text or "does not" in text or "misses" in text, (
                f"{rule['rule']} does not state what it cannot see"
            )


class TestDeterminism:
    """D-C8: identical inputs, byte-identical output."""

    def test_two_runs_are_byte_identical_json(self, tmp_path, capsys):
        repo = _fixture(tmp_path, {
            ".apipe/journeys/checkout.feature": FAILURE_LONGER,
            "src/BigForm.tsx": BIG_FORM,
            "src/SmallForm.tsx": SMALL_FORM,
        })
        assert main(["ux-report", "--repo", str(repo), "--json"]) == 0
        first = capsys.readouterr().out
        assert main(["ux-report", "--repo", str(repo), "--json"]) == 0
        second = capsys.readouterr().out

        assert first == second

    def test_two_runs_are_byte_identical_human_output(self, tmp_path, capsys):
        repo = _fixture(tmp_path, {".apipe/journeys/checkout.feature": FAILURE_LONGER})
        assert main(["ux-report", "--repo", str(repo)]) == 0
        first = capsys.readouterr().out
        assert main(["ux-report", "--repo", str(repo)]) == 0
        second = capsys.readouterr().out

        assert first == second


class TestOfflineAndAdvisory:
    """D-C4 (no network/model/browser) and D-C1 (never a gate)."""

    def test_module_imports_nothing_network_shaped(self):
        source = Path(uxreport.__file__).read_text(encoding="utf-8")

        assert _imported_top_levels(source) & NETWORK_IMPORTS == set()

    def test_a_run_works_with_sockets_blocked(self, tmp_path, capsys, monkeypatch):
        repo = _fixture(tmp_path, {
            ".apipe/journeys/checkout.feature": HAPPY_ONLY,
            "src/BigForm.tsx": BIG_FORM,
        })

        def _blocked(*args, **kwargs):
            raise AssertionError("ux-report tried to open a socket")

        monkeypatch.setattr(socket, "socket", _blocked)
        monkeypatch.setattr(socket, "create_connection", _blocked)
        assert main(["ux-report", "--repo", str(repo), "--json"]) == 0

    def test_the_gate_ladder_is_unchanged(self):
        from agentic_pipeline.manifest import LADDER_ORDER

        assert tuple(name for name, _kind in LADDER_ORDER) == LADDER_AT_ORIGIN_MAIN
        assert not any(name in RULE_IDS for name in LADDER_AT_ORIGIN_MAIN)

    def test_the_report_does_not_touch_the_check_artifact_or_exit_code(
        self, tmp_path, capsys
    ):
        repo = _fixture(tmp_path, {
            ".apipe/journeys/checkout.feature": HAPPY_ONLY,
            "src/BigForm.tsx": BIG_FORM,
        })
        patch = tmp_path / "clean.patch"
        patch.write_text(CLEAN_DIFF)

        before = _check(repo, patch)
        assert main(["ux-report", "--repo", str(repo), "--json"]) == 0
        capsys.readouterr()
        after = _check(repo, patch)

        assert before == after


class TestScope:
    """The diff is authoritative; a missing base is said out loud, never hidden."""

    def test_worktree_scope_counts_when_no_base_resolves(self, tmp_path, capsys):
        plain = tmp_path / "plain"
        (plain / ".apipe" / "journeys").mkdir(parents=True)
        (plain / ".apipe" / "journeys" / "checkout.feature").write_text(FAILURE_LONGER)
        (plain / "src").mkdir()
        (plain / "src" / "BigForm.tsx").write_text(BIG_FORM)

        assert main(["ux-report", "--repo", str(plain), "--json"]) == 0
        payload = json.loads(capsys.readouterr().out)

        assert payload["scope"]["kind"] == "worktree"
        assert payload["scope"]["ui_files"] == 1
        assert _rule(payload, "surface-form-field-count")["count"] == 12

    def test_worktree_scope_is_named_on_stdout(self, tmp_path, capsys):
        plain = tmp_path / "plain"
        plain.mkdir()
        (plain / "src").mkdir()
        (plain / "src" / "BigForm.tsx").write_text(BIG_FORM)

        assert main(["ux-report", "--repo", str(plain)]) == 0
        assert "scope: worktree" in capsys.readouterr().out

    def test_no_changed_ui_file_is_a_diff_scoped_zero_not_a_worktree_scan(
        self, tmp_path, capsys
    ):
        repo = _fixture(tmp_path, {"docs/notes.md": "no ui source here\n"})
        assert main(["ux-report", "--repo", str(repo), "--json"]) == 0
        payload = json.loads(capsys.readouterr().out)

        assert payload["scope"]["kind"] == "diff"
        assert payload["scope"]["ui_files"] == 0
        assert _rule(payload, "surface-interactive-count")["count"] == 0

    def test_output_carries_no_absolute_machine_path(self, tmp_path, capsys):
        repo = _fixture(tmp_path, {
            ".apipe/journeys/checkout.feature": FAILURE_LONGER,
            "src/BigForm.tsx": BIG_FORM,
        })
        assert main(["ux-report", "--repo", str(repo), "--json"]) == 0

        assert str(repo) not in capsys.readouterr().out

    def test_journeys_dir_override_is_honoured(self, tmp_path, capsys):
        repo = _fixture(tmp_path, {"specs/login.feature": FAILURE_LONGER})
        assert main(["ux-report", "--repo", str(repo),
                     "--journeys-dir", "specs", "--json"]) == 0
        rule = _rule(json.loads(capsys.readouterr().out), "flow-steps")

        assert rule["state"] == "MEASURED"
        assert "specs/login.feature" in " ".join(rule["evidence"])

    def test_the_default_journeys_dir_is_used_without_an_override(self, tmp_path, capsys):
        repo = _fixture(tmp_path, {"specs/login.feature": FAILURE_LONGER})
        assert main(["ux-report", "--repo", str(repo), "--json"]) == 0

        assert _rule(json.loads(capsys.readouterr().out), "flow-steps")["state"] == "SKIP"


class TestUsageErrors:
    def test_a_journeys_path_that_is_a_file_is_a_config_error(self, tmp_path, capsys):
        repo = _fixture(tmp_path, {"src/BigForm.tsx": BIG_FORM})
        not_a_dir = repo / "README.md"

        assert main(["ux-report", "--repo", str(repo),
                     "--journeys-dir", str(not_a_dir)]) == 2
        assert "apipe ux-report" in capsys.readouterr().err

    def test_a_repo_that_is_not_a_directory_is_a_config_error(self, tmp_path):
        assert main(["ux-report", "--repo", str(tmp_path / "nope")]) == 2

    def test_a_failed_diff_command_is_a_config_error(self, tmp_path, monkeypatch):
        from agentic_pipeline.diffsource import DiffCommandError

        def _boom(*args, **kwargs):
            raise DiffCommandError("boom", returncode=128,
                                   command="git diff --unified=0 main...HEAD",
                                   stderr="boom")

        monkeypatch.setattr(uxreport, "read_diff", _boom)

        assert main(["ux-report", "--repo", str(tmp_path)]) == 2


def _check(repo: Path, patch: Path) -> tuple[int, list[str]]:
    """`apipe check` on a fixed diff: (exit code, gate names in the artifact)."""
    code = main(["check", "--repo", str(repo), "--diff", str(patch)])
    artifact = json.loads(
        (repo / ".apipe" / "artifacts" / "last-check.json").read_text(encoding="utf-8")
    )
    return code, [gate["name"] for gate in artifact["gates"]]
