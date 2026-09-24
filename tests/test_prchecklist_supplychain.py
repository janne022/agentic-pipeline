"""pr-checklist + supply-chain gates (t_0b7d66f8 c7 section 4)."""

import json

from hermes_pipeline.prchecklist import check_pr_body
from hermes_pipeline.supplychain import check_supply_chain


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
