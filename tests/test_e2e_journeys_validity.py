"""Journey validity rules 2 and 4, enforced by the e2e pre-check (D-B1..D-B7).

Rule 2: a feature with forms, lists, or network calls needs at least one
failure and one empty-state scenario — a happy-path-only feature is invalid.
Rule 4: scenario titles are shaped ``Capability - state``.
"""

import json

from hermes_pipeline.runner import run_checks

CLEAN_DIFF = (
    "diff --git a/src/app.py b/src/app.py\n"
    "--- a/src/app.py\n"
    "+++ b/src/app.py\n"
    "@@ -1 +1,2 @@\n"
    "+def real():\n"
    "    return 1\n"
)

E2E_MANIFEST = "version: 1\ngates:\n  e2e: { cmd: \"true\" }\n"


def make_repo(tmp_path, feature_text: str, stem: str = "add-recipe", tag: bool = True):
    repo = tmp_path / "repo"
    (repo / ".hermes").mkdir(parents=True)
    (repo / ".hermes" / "pipeline.yaml").write_text(E2E_MANIFEST)
    journeys = repo / ".hermes" / "journeys"
    journeys.mkdir()
    (journeys / f"{stem}.feature").write_text(feature_text)
    if tag:
        specs = repo / "tests" / "e2e"
        specs.mkdir(parents=True)
        (specs / "journey.spec.ts").write_text(
            f"// @journey:{stem}\ntest('x', () => {{}});\n"
        )
    return repo


def gate_after(repo):
    code = run_checks(repo, diff=CLEAN_DIFF, only=["e2e"])
    data = json.loads((repo / ".hermes/artifacts/last-check.json").read_text())
    return code, data["gates"][0]


HAPPY_ONLY = (
    "Feature: Add a recipe\n"
    "  Scenario: Add a recipe - happy path\n"
    "    Given the app is open on the recipes view\n"
    "    When I fill the recipe form with a title and submit the form\n"
    "    Then the recipe appears in the list\n"
)

COMPLETE = (
    "Feature: Add a recipe\n"
    "  Scenario: Add a recipe - happy path\n"
    "    When I fill the recipe form and submit\n"
    "    Then the recipe appears in the list\n"
    "\n"
    "  Scenario: Add a recipe - validation failure\n"
    "    When I submit the form with the title empty\n"
    "    Then the title field shows an error\n"
    "\n"
    "  Scenario: Recipes - empty state\n"
    "    Given I have no recipes\n"
    "    Then I see an empty recipes list\n"
)

NO_TRIGGER = (
    "Feature: Save a recipe\n"
    "  Scenario: Recipes - overview\n"
    "    Given the app is open\n"
    "    Then I see the recipes title\n"
)

# Words that merely start with a trigger token (format/formula, listen, postal,
# tablet, selection) must NOT raise the rule-2 trigger — the match is
# whole-word only. A happy-path-only feature like this is exempt.
NO_TRIGGER_PREFIX_PROSE = (
    "Feature: Read a report\n"
    "  Scenario: Report page - overview\n"
    "    Given the report is shown in a compact format\n"
    "    And a formula explains the totals\n"
    "    When I listen to the postal digest\n"
    "    And the tablet preview renders\n"
    "    Then the selection is visible\n"
)

# Ordinary-prose homographs of the trigger vocabulary must NOT raise rule 2.
# `put` is in the token list only as the HTTP verb; `table` ("table of
# contents") and `row` ("a row of tabs") are common container nouns. A false
# FAIL blocks a real PR (D-B5). Regression for the round-3 review.
NO_TRIGGER_HOMOGRAPHS = (
    "Feature: Browse the report\n"
    "  Scenario: Report page - overview\n"
    "    When I put the device in landscape\n"
    "    And the table of contents is shown\n"
    "    And a row of tabs is visible\n"
    "    Then the report renders\n"
)

NO_SEPARATOR = (
    "Feature: Add a recipe\n"
    "  Scenario: Add a recipe happy path\n"
    "    Then it works\n"
)


class TestRule2:
    def test_happy_path_only_feature_fails(self, tmp_path):
        repo = make_repo(tmp_path, HAPPY_ONLY)
        code, gate = gate_after(repo)
        assert code == 1
        assert gate["status"] == "FAIL"
        assert any("rule 2" in v for v in gate["violations"]), gate
        notes = " ".join(gate["notes"])
        assert "Add a recipe - happy path" in notes, gate

    def test_failure_and_empty_scenarios_pass(self, tmp_path):
        repo = make_repo(tmp_path, COMPLETE)
        code, gate = gate_after(repo)
        assert code == 0, gate
        assert gate["status"] == "PASS"

    def test_feature_without_forms_lists_or_network_is_exempt(self, tmp_path):
        repo = make_repo(tmp_path, NO_TRIGGER)
        code, gate = gate_after(repo)
        assert code == 0, gate
        assert gate["status"] == "PASS"

    def test_token_prefix_words_do_not_trigger(self, tmp_path):
        """`format`, `listen`, `postal`, `tablet`, `selection` are not triggers."""
        repo = make_repo(tmp_path, NO_TRIGGER_PREFIX_PROSE)
        code, gate = gate_after(repo)
        assert code == 0, gate
        assert gate["status"] == "PASS"

    def test_english_homographs_do_not_trigger(self, tmp_path):
        """`put`, `table`, `row` in ordinary prose are not form/list triggers."""
        repo = make_repo(tmp_path, NO_TRIGGER_HOMOGRAPHS)
        code, gate = gate_after(repo)
        assert code == 0, gate
        assert gate["status"] == "PASS"


class TestRule4:
    def test_scenario_title_without_state_separator_fails(self, tmp_path):
        repo = make_repo(tmp_path, NO_SEPARATOR)
        code, gate = gate_after(repo)
        assert code == 1
        assert gate["status"] == "FAIL"
        assert any("rule 4" in v for v in gate["violations"]), gate


class TestSkip:
    def test_absent_journeys_dir_skips_with_note(self, tmp_path):
        repo = tmp_path / "repo"
        (repo / ".hermes").mkdir(parents=True)
        (repo / ".hermes" / "pipeline.yaml").write_text(E2E_MANIFEST)
        code, gate = gate_after(repo)
        assert code == 0
        assert gate["status"] == "PASS"
        assert any("journeys pre-check skipped" in n for n in gate["notes"]), gate

    def test_empty_journeys_dir_skips_with_note(self, tmp_path):
        repo = make_repo(tmp_path, "Feature: x\n", tag=False)
        (repo / ".hermes" / "journeys" / "add-recipe.feature").unlink()
        code, gate = gate_after(repo)
        assert code == 0
        assert gate["status"] == "PASS"
        assert any("journeys pre-check skipped" in n for n in gate["notes"]), gate


class TestEncoding:
    def test_non_utf8_feature_is_read_tolerantly_not_a_crash(self, tmp_path):
        """A cp1252 byte must not raise out of the pre-check (no gate status)."""
        repo = make_repo(tmp_path, COMPLETE)
        feature = repo / ".hermes" / "journeys" / "add-recipe.feature"
        feature.write_bytes(COMPLETE.encode("utf-8") + b"  # en dash \x96 latin-1\n")
        code, gate = gate_after(repo)
        assert code == 0, gate
        assert gate["status"] == "PASS"
