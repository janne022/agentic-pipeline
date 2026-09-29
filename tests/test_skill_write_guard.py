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


class TestReviewBlockerRegressions:
    """The four shapes the re-verified review proved live at `9e02619`.

    Each is asserted through the real hook entry point on the VERDICT (block
    dict vs None), not on a message substring: the review found all four by
    probing exactly that way, and the shipped Ten asserted only shapes the
    author had already modeled.
    """

    # --- B1: cp's GNU dest-first form -----------------------------------

    def test_blocks_cp_t_dest_first_form(self, guard):
        """`cp -t DEST SRC` writes into DEST first; a cp that only models
        dest-last extracted the SOURCE as its target here."""
        result = guard._on_pre_tool_call(
            tool_name="terminal",
            args={
                "command": (
                    "cp -t /home/hermes/.hermes/profiles/planner/skills/doc-index/ "
                    "/tmp/src.md"
                )
            },
        )
        assert result is not None
        assert result["action"] == "block"

    def test_blocks_cp_t_dest_first_with_two_sources(self, guard):
        """With `-t`, every trailing operand is a source; the profile
        directory named after `-t` is the one thing being written."""
        result = guard._on_pre_tool_call(
            tool_name="terminal",
            args={
                "command": (
                    "cp -t /home/hermes/.hermes/profiles/planner/skills/doc-index/ "
                    "/tmp/a.md /tmp/b.md"
                )
            },
        )
        assert result is not None
        assert result["action"] == "block"

    def test_blocks_cp_long_target_directory_form(self, guard):
        """GNU `cp --target-directory=DIR SRC` is the same dest-first arm."""
        result = guard._on_pre_tool_call(
            tool_name="terminal",
            args={
                "command": (
                    "cp --target-directory="
                    "/home/hermes/.hermes/profiles/planner/skills/doc-index/ /tmp/src.md"
                )
            },
        )
        assert result is not None
        assert result["action"] == "block"

    def test_allows_cp_from_a_profile_copy_to_a_non_profile_path(self, guard):
        """Reading a profile copy (a backup, a diff) is not a write: only the
        destination is extracted, so `cp <profile copy> /tmp/x` stays allowed."""
        assert (
            guard._on_pre_tool_call(
                tool_name="terminal",
                args={
                    "command": (
                        "cp /home/hermes/.hermes/profiles/planner/skills/doc-index/SKILL.md "
                        "/tmp/backup.md"
                    )
                },
            )
            is None
        )

    # --- B1b: cp's packed dest-first arm --------------------------------

    def test_blocks_cp_packed_t_attached_dir(self, guard):
        """`cp -tDEST SRC` is GNU's dest-first arm with the DIR attached: the
        remainder after `t` in the cluster is the destination, not an operand."""
        result = guard._on_pre_tool_call(
            tool_name="terminal",
            args={
                "command": (
                    "cp -t/home/hermes/.hermes/profiles/planner/skills/doc-index/ "
                    "/tmp/src.md"
                )
            },
        )
        assert result is not None
        assert result["action"] == "block"

    def test_blocks_cp_packed_at_spaced_dir(self, guard):
        """`cp -at DEST SRC`: `t` inside the cluster still names DEST, and with
        no remainder the next token is the DIR."""
        result = guard._on_pre_tool_call(
            tool_name="terminal",
            args={
                "command": (
                    "cp -at /home/hermes/.hermes/profiles/planner/skills/doc-index/ "
                    "/tmp/src.md"
                )
            },
        )
        assert result is not None
        assert result["action"] == "block"

    def test_blocks_cp_packed_rt_spaced_dir(self, guard):
        """The recursion flag packed in front of `-t` is the same arm."""
        result = guard._on_pre_tool_call(
            tool_name="terminal",
            args={
                "command": (
                    "cp -rt /home/hermes/.hermes/profiles/planner/skills/doc-index/ "
                    "/tmp/src.md"
                )
            },
        )
        assert result is not None
        assert result["action"] == "block"

    def test_blocks_cp_packed_at_attached_dir(self, guard):
        """`cp -atDEST SRC`: the remainder after `t` (not just after the last
        flag letter) is the DIR."""
        result = guard._on_pre_tool_call(
            tool_name="terminal",
            args={
                "command": (
                    "cp -at/home/hermes/.hermes/profiles/planner/skills/doc-index/ "
                    "/tmp/src.md"
                )
            },
        )
        assert result is not None
        assert result["action"] == "block"

    def test_blocks_cp_suffix_cluster_does_not_shadow_dest_last(self, guard):
        """`-S` consumes the rest of its own cluster as SUFFIX, so a `t` inside
        it is not the target-directory arm; the real destination is still the
        last operand and it is a profile copy."""
        result = guard._on_pre_tool_call(
            tool_name="terminal",
            args={
                "command": (
                    "cp -St.bak /tmp/src.md "
                    "/home/hermes/.hermes/profiles/planner/skills/doc-index/SKILL.md"
                )
            },
        )
        assert result is not None
        assert result["action"] == "block"

    def test_allows_cp_packed_t_to_a_non_profile_dir(self, guard):
        """The positive arm of the same arm: `cp -t /tmp/dest <profile copy>`
        writes into /tmp, so extracting the DEST correctly must still allow it."""
        assert (
            guard._on_pre_tool_call(
                tool_name="terminal",
                args={
                    "command": (
                        "cp -t /tmp/restore "
                        "/home/hermes/.hermes/profiles/planner/skills/doc-index/SKILL.md"
                    )
                },
            )
            is None
        )

    # --- B2: packed short flags ----------------------------------------

    def test_blocks_packed_i_with_script_cluster(self, guard):
        """`sed -is/a/b/ FILE`: shlex yields one packed `-i…` token, GNU/BSD
        both accept it, and the old reader consumed the file as the script."""
        result = guard._on_pre_tool_call(
            tool_name="terminal",
            args={
                "command": (
                    "sed -is/a/b/ "
                    "/home/hermes/.hermes/profiles/planner/skills/doc-index/SKILL.md"
                )
            },
        )
        assert result is not None
        assert result["action"] == "block"

    def test_blocks_packed_i_tilde_suffix(self, guard):
        """GNU sed also accepts `-i~` (suffix form) as a packed token."""
        result = guard._on_pre_tool_call(
            tool_name="terminal",
            args={
                "command": (
                    "sed -i~s/a/b/ "
                    "/home/hermes/.hermes/profiles/planner/skills/doc-index/SKILL.md"
                )
            },
        )
        assert result is not None
        assert result["action"] == "block"

    def test_blocks_packed_i_with_separate_script(self, guard):
        """`-i<cluster>` followed by a separate script still writes in place."""
        result = guard._on_pre_tool_call(
            tool_name="terminal",
            args={
                "command": (
                    "sed -i~ 's/a/b/' "
                    "/home/hermes/.hermes/profiles/planner/skills/doc-index/SKILL.md"
                )
            },
        )
        assert result is not None
        assert result["action"] == "block"

    def test_blocks_long_in_place_option(self, guard):
        """`--in-place` and its suffixed form name the same writer."""
        for token in ("--in-place", "--in-place=.bak"):
            result = guard._on_pre_tool_call(
                tool_name="terminal",
                args={
                    "command": (
                        f"sed {token} s/a/b/ "
                        "/home/hermes/.hermes/profiles/planner/skills/doc-index/SKILL.md"
                    )
                },
            )
            assert result is not None, token
            assert result["action"] == "block", token

    # --- B3: the carve-out is per stage, not a whole-command substring ---

    def test_blocks_mechanism_named_then_hand_edit_semicolon(self, guard):
        """`bash scripts/sync-skills.sh; sed -i … <profile copy>`: naming the
        mechanism in one stage never exempts the next one."""
        result = guard._on_pre_tool_call(
            tool_name="terminal",
            args={
                "command": (
                    "bash scripts/sync-skills.sh; "
                    "sed -i s/a/b/ "
                    "/home/hermes/.hermes/profiles/planner/skills/doc-index/SKILL.md"
                )
            },
        )
        assert result is not None
        assert result["action"] == "block"

    def test_blocks_mechanism_named_then_hand_edit_and_and(self, guard):
        """Same smuggle through `&&`."""
        result = guard._on_pre_tool_call(
            tool_name="terminal",
            args={
                "command": (
                    "bash scripts/sync-skills.sh && "
                    "sed -i s/a/b/ "
                    "/home/hermes/.hermes/profiles/planner/skills/doc-index/SKILL.md"
                )
            },
        )
        assert result is not None
        assert result["action"] == "block"

    def test_blocks_mechanism_named_then_hand_write_by_redirect(self, guard):
        """The redirect arm also stays live in the shadow of the mechanism."""
        result = guard._on_pre_tool_call(
            tool_name="terminal",
            args={
                "command": (
                    "bash scripts/sync-skills.sh; "
                    "cat /tmp/w.md > "
                    "/home/hermes/.hermes/profiles/planner/skills/doc-index/SKILL.md"
                )
            },
        )
        assert result is not None
        assert result["action"] == "block"

    def test_blocks_mechanism_stage_inside_a_pipeline_does_not_leak(self, guard):
        """A mechanism-named stage and an unrelated writing stage around a
        pipe: only the mechanism stage is carved out."""
        result = guard._on_pre_tool_call(
            tool_name="terminal",
            args={
                "command": (
                    "bash scripts/sync-skills.sh | "
                    "tee /home/hermes/.hermes/profiles/planner/skills/doc-index/SKILL.md"
                )
            },
        )
        assert result is not None
        assert result["action"] == "block"

    # --- B4: read-only sed is not a writer ------------------------------

    def test_allows_a_read_only_sed_over_a_profile_copy(self, guard):
        """`sed -n` has no in-place arm: it cannot modify the file, and the
        read-only probe a reviewer runs must stay usable."""
        assert (
            guard._on_pre_tool_call(
                tool_name="terminal",
                args={
                    "command": (
                        "sed -n 1,10p "
                        "/home/hermes/.hermes/profiles/planner/skills/doc-index/SKILL.md"
                    )
                },
            )
            is None
        )

    def test_allows_a_read_only_substitution_print_over_a_profile_copy(self, guard):
        """`sed '/45/s//295/'` without -i prints; it must not refuse."""
        assert (
            guard._on_pre_tool_call(
                tool_name="terminal",
                args={
                    "command": (
                        "sed '/45/s//295/' "
                        "/home/hermes/.hermes/profiles/planner/skills/doc-index/SKILL.md"
                    )
                },
            )
            is None
        )

    def test_allows_read_only_sed_with_a_non_profile_redirect(self, guard):
        """`sed -n … > /tmp/out` writes nothing a guard owns; the redirect
        target is not the profile tree."""
        assert (
            guard._on_pre_tool_call(
                tool_name="terminal",
                args={
                    "command": (
                        "sed -n 1,10p "
                        "/home/hermes/.hermes/profiles/planner/skills/doc-index/SKILL.md "
                        "> /tmp/out.md"
                    )
                },
            )
            is None
        )

    def test_still_blocks_a_redirect_onto_a_profile_copy(self, guard):
        """A read-only sed stage with a redirect ONTO the profile tree is a
        writer through its redirect, not through sed."""
        result = guard._on_pre_tool_call(
            tool_name="terminal",
            args={
                "command": (
                    "cat /tmp/src.md > "
                    "/home/hermes/.hermes/profiles/planner/skills/doc-index/SKILL.md"
                )
            },
        )
        assert result is not None
        assert result["action"] == "block"


# --- the second install tree: profiles/<name>/plugins/ ---------------------


class TestProfilePluginWriteRefusal:
    """`profiles/<name>/plugins/` is an install tree too, and it was unguarded.

    Probed, not reasoned: the parent card's rule stopped at `skills/`, so the
    hand write it exists to refuse walked past it one directory over -- and the
    manifest had no plugin row either, so the mechanism could not have
    delivered the copy that was hand-written. Both halves of that gap close
    here: this class, and the plugin row in the manifest.
    """

    def test_blocks_a_hand_write_to_a_profile_plugin(self, guard, tmp_path):
        target = (
            tmp_path / "home/.hermes/profiles/backend-worker"
            "/plugins/pipeline-guard/__init__.py"
        )
        result = guard._on_pre_tool_call(
            tool_name="write_file", args={"path": str(target), "content": "x\n"}
        )
        assert result is not None
        assert result["action"] == "block"
        assert "G-D" in result["message"]
        assert "plugins/<name>" in result["message"], (
            "the refusal must name the tree the caller has to edit instead, the "
            "same way the skills refusal names `skills/<name>/`"
        )

    def test_blocks_a_cp_of_a_plugin_into_a_profile(self, guard):
        result = guard._on_pre_tool_call(
            tool_name="terminal",
            args={
                "command": (
                    "cp plugins/pipeline-guard/__init__.py "
                    "/home/hermes/.hermes/profiles/planner/plugins/"
                    "pipeline-guard/__init__.py"
                )
            },
        )
        assert result is not None
        assert result["action"] == "block"
        assert "G-D" in result["message"]

    def test_blocks_a_redirect_into_a_profile_plugin(self, guard):
        """The redirect arm is a different arm from the token reader, so the
        widened scope is asserted on it separately."""
        result = guard._on_pre_tool_call(
            tool_name="terminal",
            args={
                "command": (
                    "cat /tmp/guard.py > "
                    "/home/hermes/.hermes/profiles/qa-judge/plugins/"
                    "pipeline-guard/__init__.py"
                )
            },
        )
        assert result is not None
        assert result["action"] == "block"

    def test_allows_a_plugins_own_cache_subtree(self, guard, tmp_path):
        """A plugin's own scratch is working state, not an install.

        The `cache/scratch` exemption the parent card required is this same
        class: without it, the first plugin that keeps a cache directory
        reports as drift forever and is un-repairable through the mechanism.
        """
        target = (
            tmp_path / "home/.hermes/profiles/backend-worker"
            "/plugins/pipeline-guard/cache/state.json"
        )
        assert (
            guard._on_pre_tool_call(
                tool_name="write_file", args={"path": str(target), "content": "{}"}
            )
            is None
        )

    def test_the_cache_carve_out_is_anchored_not_a_substring(self, guard, tmp_path):
        """The two paths a `"cache" in path` rule would wrongly exempt."""
        for rel in (
            "plugins/cache/state.json",  # a plugin *named* cache IS an install
            "plugins/pipeline-guard/cachex/state.json",  # cachex is not cache/
        ):
            target = tmp_path / "home/.hermes/profiles/backend-worker" / rel
            result = guard._on_pre_tool_call(
                tool_name="write_file", args={"path": str(target), "content": "x"}
            )
            assert result is not None, rel
            assert result["action"] == "block", rel

    def test_a_cache_path_that_walks_back_out_is_not_exempt(self, guard, tmp_path):
        """`.../cache/../__init__.py` is not inside the cache it reads as in."""
        target = (
            tmp_path / "home/.hermes/profiles/backend-worker"
            "/plugins/pipeline-guard/cache/../__init__.py"
        )
        result = guard._on_pre_tool_call(
            tool_name="write_file", args={"path": str(target), "content": "x"}
        )
        assert result is not None
        assert result["action"] == "block"

    def test_allows_writing_a_plugin_inside_the_repository(self, guard):
        """The repo copy is the source of truth and is edited normally."""
        for path in (
            "plugins/pipeline-guard/__init__.py",
            "/home/hermes/projects/hermes-pipeline/plugins/pipeline-guard/__init__.py",
        ):
            assert (
                guard._on_pre_tool_call(
                    tool_name="write_file", args={"path": path, "content": "x\n"}
                )
                is None
            ), path

    def test_does_not_block_a_plugin_tree_inside_a_scratch_worktree(
        self, guard, tmp_path
    ):
        """cache/scratch/.../repo/plugins/ is a checkout, not an install."""
        target = (
            tmp_path / "home/.hermes/profiles/qa-judge/cache/scratch/pr27/repo"
            "/plugins/pipeline-guard/__init__.py"
        )
        assert (
            guard._on_pre_tool_call(
                tool_name="write_file", args={"path": str(target), "content": "x"}
            )
            is None
        )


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
