"""Tests for the profile-skill write guard (rule G-D) in plugins/pipeline-guard.

The defect this closes: a worker can write a profile's installed skill copy by
hand, and nothing detects it. `scripts/sync-skills.sh` guards the repo ->
profile direction; a profile-local edit is the direction it cannot see, and
`--check` is a one-shot command nobody was running at the moment it mattered.

The load-bearing property is the REFUSAL path. A guard nobody has watched
refuse is a guard nobody can trust, so the refusal message is asserted to
name the mechanism to use instead -- not merely to say no.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

import pytest


PLUGIN_DIR = Path(__file__).resolve().parents[1] / "plugins" / "pipeline-guard"


def _load_plugin():
    module_name = "hermes_plugins.pipeline_skill_write_guard_under_test"
    package_name = "hermes_plugins"
    if package_name not in sys.modules:
        package = types.ModuleType(package_name)
        package.__path__ = []
        sys.modules[package_name] = package
    spec = importlib.util.spec_from_file_location(
        module_name,
        PLUGIN_DIR / "__init__.py",
        submodule_search_locations=[str(PLUGIN_DIR)],
    )
    module = importlib.util.module_from_spec(spec)
    module.__package__ = module_name
    module.__path__ = [str(PLUGIN_DIR)]
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def guard(monkeypatch, tmp_path):
    # g0:allow:secrets t_9147cda0 — the env var NAMES below are long identifiers,
    # not secret values; the entropy rule cannot tell an env var from a token.
    monkeypatch.delenv("PIPELINE_GUARD_DISABLE", raising=False)  # g0:allow:secrets t_9147cda0
    monkeypatch.setenv("HERMES_KANBAN_WORKSPACE", str(tmp_path))  # g0:allow:secrets t_9147cda0
    return _load_plugin()


# --- the refusal path, which is the whole point -----------------------------


class TestProfileSkillWriteRefusal:
    def test_blocks_a_hand_write_to_a_profile_skill(self, guard, tmp_path):
        """The exact defect: a hand edit into a profile's installed copy."""
        target = tmp_path / "home/.hermes/profiles/planner/skills/pipeline-worker/SKILL.md"
        result = guard._on_pre_tool_call(
            tool_name="write_file",
            args={"path": str(target), "content": "hand-written\n"},
        )
        assert result is not None
        assert result["action"] == "block"
        assert "G-D" in result["message"]

    def test_refusal_names_the_mechanism_to_use_instead(self, guard, tmp_path):
        """A refusal that only says no leaves the caller with no next action.

        The card this closes is explicit about the cost: a guard that also
        blocks legitimate work is only tolerable if it names the way through.
        """
        target = tmp_path / "home/.hermes/profiles/qa-judge/skills/gatekeeper/SKILL.md"
        result = guard._on_pre_tool_call(
            tool_name="write_file", args={"path": str(target), "content": "extra\n"}
        )
        assert result is not None
        message = result["message"]
        assert "sync-skills.sh" in message, (
            "the refusal must name the mechanism to use instead of a hand write"
        )
        assert ".hermes/skills-to-profiles.tsv" in message, (
            "the refusal must name where a profile's destination is declared, so "
            "a genuinely new destination can be added rather than worked around"
        )

    def test_blocks_a_hand_edit_that_targets_a_nested_category_depth(self, guard, tmp_path):
        """A real depth this repo uses, so the rule is not root-only."""
        target = (
            tmp_path / "home/.hermes/profiles/backend-worker"
            "/skills/software-development/pipeline-worker/SKILL.md"
        )
        result = guard._on_pre_tool_call(
            tool_name="write_file", args={"path": str(target), "content": "x\n"}
        )
        assert result is not None
        assert result["action"] == "block"
        assert "G-D" in result["message"]

    def test_blocks_a_shell_redirect_into_a_profile_skill(self, guard):
        """The same hand write expressed as a shell redirect."""
        result = guard._on_pre_tool_call(
            tool_name="terminal",
            args={
                "command": (
                    "cat extra.md > "
                    "/home/hermes/.hermes/profiles/planner/skills/pipeline-worker/SKILL.md"
                )
            },
        )
        assert result is not None
        assert result["action"] == "block"
        assert "G-D" in result["message"]

    def test_blocks_a_cp_of_a_skill_into_a_profile(self, guard):
        """A plain `cp` is the shape the card was written about."""
        result = guard._on_pre_tool_call(
            tool_name="terminal",
            args={
                "command": (
                    "cp skills/pipeline-worker/SKILL.md "
                    "/home/hermes/.hermes/profiles/planner/skills/software-development/"
                    "pipeline-worker/SKILL.md"
                )
            },
        )
        assert result is not None
        assert result["action"] == "block"
        assert "G-D" in result["message"]

    def test_blocks_the_patch_tool_on_a_profile_skill(self, guard, tmp_path):
        """write_file is not the only write path a worker has."""
        target = tmp_path / "home/.hermes/profiles/planner/skills/gatekeeper/SKILL.md"
        result = guard._on_pre_tool_call(
            tool_name="patch",
            args={"path": str(target), "old_string": "a", "new_string": "b"},
        )
        assert result is not None
        assert result["action"] == "block"
        assert "G-D" in result["message"]

    def test_blocks_an_in_place_sed_into_a_profile_skill(self, guard):
        """`sed -i` writes in place: its destination is a file argument, not
        the script tail.

        The pattern that matches the redirect/cp/tee shapes captures the wrong
        token here, so a hand edit expressed as `sed -i s/a/b/ <profile copy>`
        walked straight past the rule. Found by a live probe of the shipped
        guard, not by reading the pattern.
        """
        result = guard._on_pre_tool_call(
            tool_name="terminal",
            args={
                "command": (
                    "sed -i s/45/295/ "
                    "/home/hermes/.hermes/profiles/planner/skills/software-development/"
                    "pipeline-worker/SKILL.md"
                )
            },
        )
        assert result is not None
        assert result["action"] == "block"
        assert "G-D" in result["message"]

    def test_blocks_a_tee_into_a_profile_skill(self, guard):
        """`tee` is the fourth shape, and it is the one a shell loop uses."""
        result = guard._on_pre_tool_call(
            tool_name="terminal",
            args={
                "command": (
                    "printf 'x\\n' | tee "
                    "/home/hermes/.hermes/profiles/qa-judge/skills/doc-index/SKILL.md"
                )
            },
        )
        assert result is not None
        assert result["action"] == "block"
        assert "G-D" in result["message"]


# --- the guard must not break the mechanism or unrelated work --------------


class TestCarveOuts:
    def test_allows_the_sync_script_itself(self, guard):
        """The fix must not block the mechanism that performs the install.

        `scripts/sync-skills.sh` writes into profile skills/ directories by
        design. If the guard refused that, the documented way through would be
        the one refused path -- a guard that blocks its own remedy.
        """
        assert (
            guard._on_pre_tool_call(
                tool_name="terminal",
                args={"command": "bash scripts/sync-skills.sh"},
            )
            is None
        )
        assert (
            guard._on_pre_tool_call(
                tool_name="terminal",
                args={"command": "bash scripts/sync-skills.sh --check"},
            )
            is None
        )

    def test_allows_writing_a_skill_inside_the_repository(self, guard):
        """The repo copy is the source of truth and is edited normally."""
        assert (
            guard._on_pre_tool_call(
                tool_name="write_file",
                args={"path": "skills/pipeline-worker/SKILL.md", "content": "x\n"},
            )
            is None
        )
        assert (
            guard._on_pre_tool_call(
                tool_name="write_file",
                args={"path": "/home/hermes/projects/hermes-pipeline/skills/x/SKILL.md", "content": "y\n"},
            )
            is None
        )

    def test_does_not_block_an_unrelated_profile_path(self, guard, tmp_path):
        """Only skills/ is protected; a profile's own memories are not installs."""
        target = tmp_path / "home/.hermes/profiles/planner/memories/notes.md"
        assert (
            guard._on_pre_tool_call(
                tool_name="write_file", args={"path": str(target), "content": "note\n"}
            )
            is None
        )

    def test_does_not_block_a_scratch_review_worktree(self, guard, tmp_path):
        """cache/scratch holds review worktrees, not installs.

        The card requires this be said out loud: 20 pipeline-worker copies live
        there, and a reader must not conclude the install is chaos. A guard
        that refused them would make the review path unusable for no reason.
        """
        target = (
            tmp_path / "home/.hermes/profiles/qa-judge/cache/scratch/pr24b"
            "/skills/pipeline-worker/SKILL.md"
        )
        assert (
            guard._on_pre_tool_call(
                tool_name="write_file", args={"path": str(target), "content": "x\n"}
            )
            is None
        )

    def test_kill_switch_still_allows_the_rule(self, guard, monkeypatch, tmp_path):
        monkeypatch.setenv("PIPELINE_GUARD_DISABLE", "1")  # g0:allow:secrets t_9147cda0
        target = tmp_path / "home/.hermes/profiles/planner/skills/pipeline-worker/SKILL.md"
        assert (
            guard._on_pre_tool_call(
                tool_name="write_file", args={"path": str(target), "content": "x\n"}
            )
            is None
        )

    def test_fails_closed_when_the_rule_raises(self, guard, monkeypatch, tmp_path):
        """An exception in the new rule must block, not silently allow."""
        # g0:allow:secrets t_9147cda0 — a private attribute name, not a value.
        monkeypatch.setattr(  # g0:allow:secrets t_9147cda0
            guard, "_check_profile_skill_write", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("boom"))  # g0:allow:secrets t_9147cda0
        )
        target = tmp_path / "home/.hermes/profiles/planner/skills/pipeline-worker/SKILL.md"
        result = guard._on_pre_tool_call(
            tool_name="write_file", args={"path": str(target), "content": "x\n"}
        )
        assert result == {
            "action": "block",
            "message": "pipeline-guard internal error (fail-closed)",
        }


# --- the guard must be reachable from the plugin surface --------------------


def test_plugin_manifest_still_declares_only_the_pre_tool_call_hook():
    import yaml

    manifest = yaml.safe_load((PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8"))
    assert manifest["provides_hooks"] == ["pre_tool_call"]


def test_dispatch_reaches_the_rule_for_every_write_tool():
    """A rule wired into one tool only is a rule the other tool walks past.

    Every tool that can put bytes on disk is asserted individually, so adding a
    write tool without routing it here fails this test rather than silently
    creating a gap.
    """
    module = _load_plugin()
    from pathlib import Path as _P

    target = str(
        _P("/home/hermes/.hermes/profiles/planner/skills/pipeline-worker/SKILL.md")
    )
    for tool_name in ("write_file", "patch", "edit_file", "str_replace_editor"):
        result = module._on_pre_tool_call(
            tool_name=tool_name, args={"path": target, "content": "x"}
        )
        assert result is not None, f"{tool_name} was not routed to the skill-write rule"
        assert result["action"] == "block"
