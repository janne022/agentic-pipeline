"""pr-checklist + supply-chain gates (t_0b7d66f8 c7 section 4)."""

import json
from pathlib import Path

from agentic_pipeline.prchecklist import check_pr_body
from agentic_pipeline.supplychain import check_supply_chain


class TestPrChecklist:
    def test_both_headings_pass(self):
        body = "## Requirements\n- thing\n\n## Acceptance\n- other\n"
        res = check_pr_body(body)
        assert not res.violations

    def test_case_insensitive(self):
        body = "## requirements\n- thing\n\n## acceptance criteria\n- other\n"
        res = check_pr_body(body)
        assert not res.violations

    def test_missing_acceptance_is_violation(self):
        body = "## Requirements\n- thing\n"
        res = check_pr_body(body)
        assert any("Acceptance" in v.evidence for v in res.violations)

    def test_missing_both_lists_both(self):
        body = "just some text"
        res = check_pr_body(body)
        assert len(res.violations) == 2

    def test_none_body_violates(self):
        res = check_pr_body(None)
        assert len(res.violations) == 2


class TestSupplyChain:
    def test_no_lockfile_skips(self, tmp_path):
        res = check_supply_chain(tmp_path, pnpm_minimum_release_age=4320)
        assert res.skipped is True
        assert not res.violations

    def test_pnpm_lock_without_config_violates(self, tmp_path):
        (tmp_path / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n")
        res = check_supply_chain(tmp_path, pnpm_minimum_release_age=4320)
        assert res.skipped is False
        assert res.violations

    def test_pnpm_package_json_cooldown_ok(self, tmp_path):
        (tmp_path / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n")
        (tmp_path / "package.json").write_text(
            json.dumps({"pnpm": {"minimumReleaseAge": 4320}})
        )
        res = check_supply_chain(tmp_path, pnpm_minimum_release_age=4320)
        assert not res.violations

    def test_pnpm_package_json_below_minimum_violates(self, tmp_path):
        (tmp_path / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n")
        (tmp_path / "package.json").write_text(
            json.dumps({"pnpm": {"minimumReleaseAge": 60}})
        )
        res = check_supply_chain(tmp_path, pnpm_minimum_release_age=4320)
        assert res.violations

    def test_npmrc_cooldown_ok(self, tmp_path):
        (tmp_path / "package-lock.json").write_text("{}\n")
        (tmp_path / ".npmrc").write_text("minimum-release-age=4320\n")
        res = check_supply_chain(tmp_path, pnpm_minimum_release_age=4320)
        assert not res.violations

    def test_npmrc_below_minimum_violates(self, tmp_path):
        (tmp_path / "package-lock.json").write_text("{}\n")
        (tmp_path / ".npmrc").write_text("minimum-release-age=100\n")
        res = check_supply_chain(tmp_path, pnpm_minimum_release_age=4320)
        assert res.violations


class TestSupplyChainDiscoveryAtAnyDepth:
    """t_6493ed91 defect 4: a root-only scan reported SKIP over a repo that had
    a committed cooldown (skafferi's workspace is `web/`). A green-looking
    check that verified nothing is the defect, not a pass."""

    @staticmethod
    def _skafferi_shape(root: Path) -> None:
        (root / "web").mkdir(parents=True, exist_ok=True)
        (root / "web" / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n")
        (root / "web" / "package.json").write_text('{"name": "web"}\n')
        (root / "web" / "pnpm-workspace.yaml").write_text(
            "packages:\n  - .\nminimumReleaseAge: 4320\n"
        )

    def test_nested_workspace_cooldown_passes_without_skipping(self, tmp_path):
        self._skafferi_shape(tmp_path)
        res = check_supply_chain(tmp_path, pnpm_minimum_release_age=4320)
        assert res.skipped is False
        assert not res.violations
        assert any("4320" in note for note in res.notes), res.notes

    def test_nested_package_json_cooldown_passes_too(self, tmp_path):
        (tmp_path / "web").mkdir()
        (tmp_path / "web" / "pnpm-lock.yaml").write_text("")
        (tmp_path / "web" / "package.json").write_text(
            json.dumps({"pnpm": {"minimumReleaseAge": 4320}})
        )
        res = check_supply_chain(tmp_path, pnpm_minimum_release_age=4320)
        assert not res.violations

    def test_nested_lock_without_config_still_violates_and_names_it(self, tmp_path):
        (tmp_path / "web").mkdir()
        (tmp_path / "web" / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n")
        res = check_supply_chain(tmp_path, pnpm_minimum_release_age=4320)
        assert res.skipped is False
        assert [v.rule for v in res.violations] == ["cooldown-missing"]
        assert "web/pnpm-lock.yaml" in res.violations[0].format()

    def test_nested_workspace_cooldown_below_minimum_violates(self, tmp_path):
        (tmp_path / "web").mkdir()
        (tmp_path / "web" / "pnpm-lock.yaml").write_text("")
        (tmp_path / "web" / "pnpm-workspace.yaml").write_text("minimumReleaseAge: 60\n")
        res = check_supply_chain(tmp_path, pnpm_minimum_release_age=4320)
        assert [v.rule for v in res.violations] == ["cooldown-below-minimum"]

    def test_an_installed_lockfile_is_not_the_repos_lockfile(self, tmp_path):
        (tmp_path / "node_modules" / "dep").mkdir(parents=True)
        (tmp_path / "node_modules" / "dep" / "pnpm-lock.yaml").write_text("")
        res = check_supply_chain(tmp_path, pnpm_minimum_release_age=4320)
        assert res.skipped is True

    def test_skip_note_names_what_was_looked_for(self, tmp_path):
        res = check_supply_chain(tmp_path, pnpm_minimum_release_age=4320)
        assert res.skipped is True
        assert "no JS lockfile" in " ".join(res.notes)
