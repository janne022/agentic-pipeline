"""e2e journeys pre-check (spec §4): every *.feature stem must be @journey-tagged.

Acceptance: "e2e journeys pre-check fails on a feature stem with no
@journey:<stem> tag".
"""

import json

from hermes_pipeline.runner import run_checks

CLEAN_DIFF = "diff --git a/src/app.py b/src/app.py\n--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1,2 @@\n+def real():\n+    return 1\n"

E2E_MANIFEST = (
    "version: 1\n"
    "gates:\n"
    '  e2e: { cmd: "true" }\n'
)


def make_repo(tmp_path):
    d = tmp_path / ".hermes"
    d.mkdir(exist_ok=True)
    (d / "pipeline.yaml").write_text(E2E_MANIFEST)
    j = tmp_path / ".hermes" / "journeys"
    j.mkdir(parents=True, exist_ok=True)
    return tmp_path


class TestJourneysPrecheck:
    def test_missing_journey_tag_fails_e2e(self, tmp_path):
        """A .feature stem with no @journey:<stem> tag in e2e sources -> FAIL."""
        repo = make_repo(tmp_path)
        (repo / ".hermes" / "journeys" / "checkout-flow.feature").write_text(
            "Feature: checkout\n"
        )
        code = run_checks(repo, diff=CLEAN_DIFF, only=["e2e"])
        assert code == 1
        data = json.loads((repo / ".hermes/artifacts/last-check.json").read_text())
        gate = data["gates"][0]
        assert gate["status"] == "FAIL"
        assert any(
            "@journey:checkout-flow" in v for v in gate["violations"]
        )

    def test_tagged_stem_passes(self, tmp_path):
        repo = make_repo(tmp_path)
        (repo / ".hermes" / "journeys" / "checkout-flow.feature").write_text(
            "Feature: checkout\n"
        )
        spec = repo / "tests" / "e2e"
        spec.mkdir(parents=True)
        (spec / "checkout.spec.ts").write_text(
            "// @journey:checkout-flow\ntest('checkout', () => {});\n"
        )
        code = run_checks(repo, diff=CLEAN_DIFF, only=["e2e"])
        assert code == 0
        data = json.loads((repo / ".hermes/artifacts/last-check.json").read_text())
        gate = data["gates"][0]
        assert gate["status"] == "PASS", gate
        assert any("journeys pre-check" in n for n in gate["notes"])

    def test_no_journeys_dir_skips_precheck(self, tmp_path):
        """D-B3: an absent journeys dir is a SKIP that says so — never a silent pass."""
        repo = tmp_path / "r"
        repo.mkdir()
        (repo / ".hermes").mkdir()
        (repo / ".hermes" / "pipeline.yaml").write_text(E2E_MANIFEST)
        code = run_checks(repo, diff=CLEAN_DIFF, only=["e2e"])
        assert code == 0
        data = json.loads((repo / ".hermes/artifacts/last-check.json").read_text())
        gate = data["gates"][0]
        assert gate["status"] == "PASS"
        assert any(
            "journeys pre-check skipped" in n for n in gate["notes"]
        ), gate["notes"]
