"""Behavior tests for the self-contained pipeline-guard pre_tool_call hook."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest
import yaml


PLUGIN_DIR = Path(__file__).resolve().parents[1] / "plugins" / "pipeline-guard"
HEAD_SHA = "a" * 40
CONTRACT = "janne022/agentic-pipeline"  # g0:allow:secrets docs/decisions/agentic-pipeline-rename.md: repository name, not a secret


PLUGIN_SRC = Path(__file__).resolve().parents[1] / "src" / "agentic_pipeline" / "guard_plugin.py"


def _load_plugin():
    from agentic_pipeline import guard_plugin

    return guard_plugin


@pytest.fixture
def guard(monkeypatch, tmp_path):
    monkeypatch.delenv("PIPELINE_GUARD_DISABLE", raising=False)
    monkeypatch.setenv("HERMES_KANBAN_WORKSPACE", str(tmp_path))
    return _load_plugin()


# The only functions allowed to start a process: they serve `push_base`, which
# the Claude Code hook calls to pick a push's diff base (#307). No rule does.
PROCESS_HELPERS = {"_origin_head_branch", "_pr_base_branch"}


def _plugin_tree_without_process_helpers():
    import ast

    tree = ast.parse(PLUGIN_SRC.read_text(encoding="utf-8"))
    tree.body = [node for node in tree.body
                 if not (isinstance(node, ast.FunctionDef) and node.name in PROCESS_HELPERS)]
    return tree


def test_process_helpers_are_reached_only_from_push_base():
    import ast

    tree = ast.parse(PLUGIN_SRC.read_text(encoding="utf-8"))
    callers: dict[str, set[str]] = {name: set() for name in PROCESS_HELPERS}
    for function in tree.body:
        if not isinstance(function, ast.FunctionDef):
            continue
        for node in ast.walk(function):
            if isinstance(node, ast.Name) and node.id in PROCESS_HELPERS:
                callers[node.id].add(function.name)
    assert callers == {name: {"push_base"} for name in PROCESS_HELPERS}
    rules = {"_on_pre_tool_call", "register"}
    for function in tree.body:
        if isinstance(function, ast.FunctionDef) and function.name in rules:
            names = {n.id for n in ast.walk(function) if isinstance(n, ast.Name)}
            assert "push_base" not in names


def test_plugin_imports_only_local_standard_library_modules():
    import ast

    imported: set[str] = set()
    for node in ast.walk(_plugin_tree_without_process_helpers()):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".", 1)[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".", 1)[0])
    assert imported <= {"__future__", "logging", "os", "re", "pathlib", "typing", "shlex", "ntpath"}


def test_no_network_or_subprocess_primitives_are_used():
    import ast

    tree = _plugin_tree_without_process_helpers()
    imported: set[str] = set()
    calls: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".", 1)[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".", 1)[0])
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if isinstance(node.func.value, ast.Name):
                calls.add(f"{node.func.value.id}.{node.func.attr}")
    forbidden_modules = {"urllib", "requests", "httpx", "socket", "subprocess"}
    forbidden_calls = {"os.system", "os.popen", "subprocess.run", "subprocess.Popen"}
    assert not imported & forbidden_modules
    assert not calls & forbidden_calls


def _load_shim(monkeypatch, fake_import):
    import importlib

    monkeypatch.setattr(importlib, "import_module", fake_import)
    spec = importlib.util.spec_from_file_location("_shim_under_test", PLUGIN_DIR / "__init__.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestShimImportFallback:
    def test_other_import_errors_propagate_without_the_src_fallback(self, monkeypatch):
        calls = []

        def fake_import(name, *args):
            calls.append(name)
            raise ImportError("boom")

        paths = list(sys.path)
        monkeypatch.setattr(sys, "path", paths)
        with pytest.raises(ImportError, match="boom"):
            _load_shim(monkeypatch, fake_import)
        assert calls == ["agentic_pipeline.guard_plugin"]
        assert sys.path == paths and len(calls) == 1

    def test_module_not_found_for_another_module_propagates(self, monkeypatch):
        def fake_import(name, *args):
            raise ModuleNotFoundError("No module named 'other'", name="other")

        monkeypatch.setattr(sys, "path", list(sys.path))
        before = list(sys.path)
        with pytest.raises(ModuleNotFoundError):
            _load_shim(monkeypatch, fake_import)
        assert sys.path == before

    def test_missing_package_appends_src_and_retries(self, monkeypatch):
        src = str(Path(__file__).resolve().parents[1] / "src")
        paths = [p for p in sys.path if p != src]
        monkeypatch.setattr(sys, "path", paths)
        calls = []
        sentinel = types.ModuleType("agentic_pipeline.guard_plugin")
        sentinel.marker = "ok"

        def fake_import(name, *args):
            calls.append(name)
            if len(calls) == 1:
                raise ModuleNotFoundError("No module named 'agentic_pipeline'",
                                          name="agentic_pipeline")
            return sentinel

        module = _load_shim(monkeypatch, fake_import)
        assert len(calls) == 2
        assert sys.path[-1] == src and sys.path.count(src) == 1
        assert module.marker == "ok"


class TestManifestAndRegistration:
    def test_manifest_declares_the_pre_tool_call_hook(self):
        manifest = yaml.safe_load((PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8"))
        registered = []

        class HookContext:
            def register_hook(self, name, _callback):
                registered.append(name)

        _load_plugin().register(HookContext())
        assert manifest["kind"] == "backend"
        assert manifest["provides_hooks"] == ["pre_tool_call"]
        assert registered == ["pre_tool_call"]


class TestDefaultBranchPush:
    def test_blocks_explicit_default_branch_push(self, guard):
        result = guard._on_pre_tool_call(
            tool_name="terminal", args={"command": "git push origin main"}
        )
        assert result["action"] == "block"
        assert "G-A" in result["message"]
        assert "PR" in result["message"]

    def test_passes_explicit_feature_refspec(self, guard):
        assert guard._on_pre_tool_call(
            tool_name="terminal",
            args={"command": "git push origin HEAD:refs/heads/feat/x"},
        ) is None

    def test_blocks_default_branch_refspec_destruction(self, guard):
        result = guard._on_pre_tool_call(
            tool_name="terminal",
            args={"command": "git push origin HEAD:refs/heads/main"},
        )
        assert result["action"] == "block"
        assert "G-A" in result["message"]

    def test_blocks_bare_origin_push(self, guard):
        result = guard._on_pre_tool_call(
            tool_name="terminal", args={"command": "git push origin"}
        )
        assert result["action"] == "block"
        assert "G-A" in result["message"]

    @pytest.mark.parametrize("command", [
        # Forms the #177 reviews found passing, each verified to update main.
        "git push -u origin main",
        "git push --force origin main",
        "git push -f origin main",
        "git push --force-with-lease origin main",
        "git push --force-with-lease origin HEAD:main",
        "git push --signed origin main",
        "git push --recurse-submodules check origin main",
        "git push origin +main",
        "git push origin refs/heads/main",
        "git push origin HEAD:heads/main",
        "git push origin x:main",
        "git push origin :main",
        "git push --all origin",
        "git -C . push origin main",
        "git push origin main; echo hi",
        "git push origin `\nmain",
        "git push origin \\\nmain",
        # Launchers in front of git.
        "cmd /c git push origin main",
        "timeout 60 git push origin main",
        "nice git push origin main",
        "xargs git push origin main",
        "wsl git push origin main",
        "! git push origin main",
        "if true; then git push origin main; fi",
        "{ git push origin main; }",
        # A shell's script argument is a command too.
        'bash -c "git push origin main"',
        'pwsh -Command "git push origin main"',
        # Scripts handed to an interpreter some other way (round 3); each was
        # verified to update main against a disposable bare remote.
        "bash <<'EOF'\ngit push origin main\nEOF",
        "cat <<'EOF' | bash\ngit push origin main\nEOF",
        'eval "git push origin main && true"',
        'bash -ec "git push origin main && true"',
        'echo "git push origin main --force" | bash',
        "iex 'git push origin main --force'",
        # Message text that is not inert: substitutions still run.
        'git commit -m "$(git push origin main)"',
        "git commit -F - <<EOF\n$(git push origin main)\nEOF",
        "git commit -F - <<'EOF'\nmsg\nEOF\ngit push origin main",
        'git commit -m "x" && git push origin main',
        # Round 4: no message or heredoc exemption may hide a script.
        "cat <<'EOF' | bash; git commit --allow-empty -m wip\ngit push origin main\nEOF",
        "cat <<'EOF' | bash # gh\ngit push origin main\nEOF",
        "gh api repos/x/y -f body=x; cat <<'EOF' | bash\ngit push origin main\nEOF",
        "git commit --allow-empty -F - <<E'OF'\nmsg\nEOF\ngit push origin main\nE",
        "echo ' -m \"'; echo 'git push origin main' | bash; echo '\"'",
        "x=' -m \"'; eval 'git push origin main'; y='\"'",
        # Round 5: quotes and backslashes join words in the shell; a script
        # piped to an interpreter is seen only by the raw scan.
        "bash <<'EOF'\ngit push origin m\"\"ain\nEOF",
        "bash <<'EOF'\ngit push origin m'a'in\nEOF",
        "bash <<'EOF'\ngit push origin ma''in\nEOF",
        "bash <<'EOF'\ngit push origin ma\\in\nEOF",
        "bash <<'EOF'\ngit push origin HEAD:ma\\in\nEOF",
        "bash <<'EOF'\ngit push origin \\main\nEOF",
        "bash <<'EOF'\ngit push or\\igin main\nEOF",
        "bash <<'EOF'\ngit push o\"rig\"in main\nEOF",
        "cat <<'EOF' | bash\ng\"it\" push origin main\nEOF",
        "C:\\Program Files\\Git\\cmd\\git.exe push origin main",
        # Round 6: a shell comment ends the command, so these are bare pushes
        # (to the upstream, which is main after a clone).
        "echo 'git push #c' | bash",
        "echo 'git push origin #c' | bash",
        "eval 'git push origin #c'",
        'eval "git push --force #x"',
        "printf 'git push #x' | bash",
        # Round 7: a prefix glued to `git` (an assignment later eval'd, an
        # alias, an option value) does not hide it.
        "x='git push #c'; eval \"$x\"",
        "x='git push #c'; bash -c \"$x\"",
        "git config alias.p '!git push #c' && git p",
        "git config alias.p '!git push origin #c' && git p",
        "x" * 5000 + " ; git push origin main",
        # bash deletes backslash-newline inside a word: `ma\<NL>in` is main.
        "bash <<'EOF'\ngit push origin ma\\\nin\nEOF",
    ])
    def test_blocks_every_form_that_updates_the_default_branch(self, guard, command):
        result = guard._on_pre_tool_call(tool_name="terminal", args={"command": command})
        assert result is not None and result["action"] == "block", command
        assert "G-A" in result["message"]

    @pytest.mark.parametrize("command", [
        "git push -u origin HEAD:refs/heads/feat/x",
        "git push origin feat/x",
        "git push --force-with-lease origin feat/x",
        "git push --force-with-lease=feat/x origin feat/x",
        "git stash push -m wip",
        "git log --grep push",
        "git help push",
        "git commit -m 'push docs'",
        'grep -rn "git push" docs',
        "echo legit push origin main",
    ])
    def test_allows_feature_pushes_and_ordinary_commands(self, guard, command):
        assert guard._check_default_branch_push(command) is None, command

    @pytest.mark.parametrize("command", [
        'git commit -m "fix: git push origin main was allowed"',
        "git commit -F - <<'EOF'\nnever git push origin main\nEOF",
        'gh pr create --title t --body "run git push origin main later"',
    ])
    def test_message_text_naming_a_default_branch_push_is_refused(self, guard, command):
        """No span is exempt from the raw scan: deciding which text is inert was
        bypassed twice in review (#177), so this stays as strict as the original rule."""
        assert guard._check_default_branch_push(command) is not None, command

    def test_raw_scan_stays_fast_on_hostile_input(self, guard):
        import time
        for hostile in ("git " * 20000, "a" * 1_000_000, ("x" * 3000 + " ") * 300,
                        ";" * 1_000_000):
            start = time.monotonic()
            guard._on_pre_tool_call(tool_name="terminal", args={"command": hostile})
            assert time.monotonic() - start < 10, len(hostile)

    def test_an_oversized_command_is_refused_not_checked(self, guard):
        result = guard._on_pre_tool_call(
            tool_name="terminal", args={"command": "echo " + "a" * (256 * 1024)})
        assert result is not None and result["message"].startswith("[G-Z]")

    def test_profile_skill_path_padding_is_not_cut(self, guard):
        """Round 8: a padded path keeps its profiles/<x>/skills/ part."""
        command = ("cp SKILL.md ~/.hermes/" + "./" * 300
                   + "profiles/planner/skills/doc-index/SKILL.md")
        result = guard._on_pre_tool_call(tool_name="terminal", args={"command": command})
        assert result is not None and result["message"].startswith("[G-D]")

    @pytest.mark.parametrize("cluster", ["-" + "a" * 600 + "t ", "-" + "v" * 600 + "t ",
                                         "-" + "a" * 600 + "t"])
    def test_a_long_flag_cluster_keeps_its_target_flag(self, guard, cluster):
        """Round 9: shortening a flag cluster must not drop cp's `-t`."""
        command = ("cp " + cluster + "/home/u/.hermes/profiles/planner/skills/doc-index"
                   + " skills/a/SKILL.md")
        result = guard._on_pre_tool_call(tool_name="terminal", args={"command": command})
        assert result is not None and result["message"].startswith("[G-D]")

    def test_a_push_beside_a_very_long_word_is_still_refused(self, guard):
        # The long-word fallback skips shlex, not the rule.
        result = guard._on_pre_tool_call(
            tool_name="terminal", args={"command": "x" * 5000 + " ; git push origin main"})
        assert result is not None and "G-A" in result["message"]

    def test_does_not_block_unrelated_remote_push(self, guard):
        assert guard._on_pre_tool_call(
            tool_name="terminal",
            args={"command": "git push upstream HEAD:refs/heads/feat/x"},
        ) is None


class TestQuotedNewlines:
    """A newline inside quotes does not split a command (#311)."""

    TRIAL_1 = (
        'git add a.md && git commit -q -m "docs(design): record the owner\'s approval\n\n'
        'Co-Authored-By: C <n@a.com>" && git push -q origin HEAD:refs/heads/hermes/design-approved'
        ' 2>&1 | tail -3; gh pr create --repo o/r --base master --head hermes/design-approved'
        ' --title "t" --body-file "C:/x/pr.md"; git rev-parse HEAD'
    )
    TRIAL_2 = (
        'rm -f AGENTS.md; git add -A && git commit -q -m "fix: x\n\nPassed classes now replace'
        " the variant's own\nbody.\n\nCo-Authored-By: C <n@a.com>\" && git push -q origin "
        'HEAD:refs/heads/hermes/shadcn-button 2>&1 | grep -v "^remote:"; git rev-parse HEAD'
    )

    @staticmethod
    def _run(guard, command):
        return guard._on_pre_tool_call(tool_name="terminal", args={"command": command})

    @pytest.mark.parametrize("command", [TRIAL_1, TRIAL_2])
    def test_trial_commands_are_allowed(self, guard, command):
        assert self._run(guard, command) is None
        structural = [a for a in guard._push_invocations(command)
                      if a and a[0] == "-q" and a[1:2] == ["origin"]]
        assert structural
        assert structural[0][:2] == ["-q", "origin"]
        assert structural[0][2].startswith("HEAD:refs/heads/hermes/")
        assert "main" not in structural[0] and "master" not in structural[0]

    @pytest.mark.parametrize("command", [
        'git commit -m "a\ngit push origin main\nb"',
        'git commit -m "a\nb" && git push origin main',
        'git commit -m "a\nb" && git push',
        'git commit -m "a\n && git push origin main',
        "# it's a comment\ngit push origin main",
    ])
    def test_still_refused(self, guard, command):
        result = self._run(guard, command)
        assert result is not None and result["action"] == "block"

    def test_unbalanced_quote_is_still_one_opaque_segment(self, guard):
        command = 'git commit -m "a\n && git push origin HEAD:refs/heads/x'
        assert len(guard._command_segments(command)) == 1
        with pytest.raises(ValueError):
            guard._command_segments(command, strict=True)

    def test_newline_outside_quotes_still_separates_commands(self, guard):
        assert guard._command_segments("cd /outside\ngit status") == [
            ["cd", "/outside"], ["git", "status"]]

    def test_logical_lines_keep_quoted_newline(self, guard):
        assert guard._logical_lines('a "b\nc" d\ne', True) == ['a "b\nc" d', "e"]

    def test_logical_lines_single_quote_backslash_is_literal(self, guard):
        assert guard._logical_lines("a 'b\\'\nc", True) == ["a 'b\\'", "c"]

    def test_logical_lines_without_escapes_backslash_is_literal(self, guard):
        assert guard._logical_lines('a "b\\"\nc', False) == ['a "b\\"', "c"]
        assert guard._logical_lines('a "b\\"\nc', True) is None

    def test_logical_lines_crlf(self, guard):
        assert guard._logical_lines("a\r\nb\r\n", True) == ["a", "b"]
        assert guard._logical_lines('"a\r\nb"\r\nc', True) == ['"a\r\nb"', "c"]

    def test_logical_lines_unterminated_is_none(self, guard):
        assert guard._logical_lines('a "b\nc', True) is None
        assert guard._logical_lines("a 'b", False) is None

    def test_logical_lines_comment_ignores_quotes(self, guard):
        assert guard._logical_lines("# it's\nb", True) == ["", "b"]
        assert guard._logical_lines("a # it's\nb", True) == ["a ", "b"]
        assert guard._logical_lines("a#b'c\nd'", True) == ["a#b'c\nd'"]

    def test_ansi_c_word_is_rewritten_with_bash_escapes(self, guard):
        assert guard._logical_lines("echo $'a\\'b'; ls", True) == ["echo 'a'\"'\"'b'; ls"]
        assert guard._logical_lines("cd $'\\x2fout'", True) == ["cd '/out'"]
        assert guard._logical_lines("cd $'\\x2fout'", False) == ["cd '/out'"]
        assert guard._logical_lines("echo $'a", True) is None
        assert guard._logical_lines("echo $'a\\'", True) is None
        assert guard._logical_lines('echo "$\'" x', True) == ['echo "$\'" x']

    def test_hex_escaped_ansi_c_target_is_refused(self, guard):
        targets = guard._git_targets("git -C $'\\x2foutside' status")
        assert any(target == "/outside" for _, target in targets)

    def test_long_multiline_quote_is_linear(self, guard):
        import time

        body = "\n".join(f"line {i}" for i in range(20000))
        command = f'git commit -m "start\n{body}\nend" && git status'
        assert len(command) > 150_000
        small = f'git commit -m "start\n{chr(10).join(f"line {i}" for i in range(5000))}\nend" && git status'

        def best_of_three(text):
            best = float("inf")
            for _ in range(3):
                began = time.perf_counter()
                result = guard._command_segments(text)
                best = min(best, time.perf_counter() - began)
            return best, result

        small_time, _ = best_of_three(small)
        large_time, segments = best_of_three(command)
        # 4x the lines: linear is about 4x, quadratic about 16x.
        assert large_time / max(small_time, 1e-4) < 8
        assert large_time < 20
        assert segments[-1] == ["git", "status"]


class TestCompletionEvidence:
    @pytest.fixture
    def contract_task(self, guard, monkeypatch, tmp_path):
        manifest = tmp_path / ".apipe" / "pipeline.yaml"
        manifest.parent.mkdir()
        manifest.write_text(
            "version: 1\n"
            "db_guard:\n"
            "  pattern: test|ci\n"
            "ci:\n"
            "  contract: janne022/agentic-pipeline\n",
            encoding="utf-8",
        )
        monkeypatch.setenv("HERMES_KANBAN_TASK", "task-code")
        monkeypatch.setenv("GITHUB_REF", "refs/pull/7/head")
        monkeypatch.setenv("GITHUB_SHA", HEAD_SHA)
        return guard

    def test_blocks_missing_evidence(self, contract_task):
        result = contract_task._on_pre_tool_call(
            tool_name="kanban_complete", args={"metadata": {}}
        )
        assert result["action"] == "block"
        assert "G-B2" in result["message"]
        assert "head_sha" in result["message"]
        assert "g0-laziness" in result["message"]
        assert "secrets" in result["message"]
        assert "db-guard" in result["message"]
        assert "pr-checklist" in result["message"]
        assert "supply-chain" in result["message"]

    def test_blocks_stale_evidence(self, contract_task, monkeypatch):
        monkeypatch.setenv("GITHUB_SHA", "b" * 40)
        result = contract_task._on_pre_tool_call(
            tool_name="kanban_complete",
            args={"metadata": {"pr": 7, "head_sha": HEAD_SHA, "contract": CONTRACT}},
        )
        assert result["action"] == "block"
        assert "G-B2" in result["message"]
        assert "stale" in result["message"]

    def test_passes_valid_evidence_triple(self, contract_task):
        assert contract_task._on_pre_tool_call(
            tool_name="kanban_complete",
            args={
                "metadata": {
                    "pr": 7,
                    "head_sha": HEAD_SHA,
                    "contract": CONTRACT,
                    "published_pr": f"https://github.com/{CONTRACT}/pull/7",
                }
            },
        ) is None

    def test_allows_first_ci_pending_with_wait_plan(self, contract_task):
        assert contract_task._on_pre_tool_call(
            tool_name="kanban_complete",
            args={"metadata": {"ci_pending": True, "ci_wait_plan": "heartbeat every 30m"}},
        ) is None

    def test_passes_valid_evidence_triple_outside_ci_event(self, contract_task, monkeypatch):
        monkeypatch.delenv("GITHUB_REF", raising=False)
        monkeypatch.delenv("GITHUB_SHA", raising=False)
        assert contract_task._on_pre_tool_call(
            tool_name="kanban_complete",
            args={"metadata": {"pr": 7, "head_sha": HEAD_SHA, "contract": CONTRACT}},
        ) is None

    def test_local_only_completion_is_unaffected(self, guard, monkeypatch):
        monkeypatch.delenv("HERMES_KANBAN_TASK", raising=False)
        assert guard._on_pre_tool_call(
            tool_name="kanban_complete", args={"metadata": {}}
        ) is None

    def test_workflow_change_requires_explicit_approval(self, contract_task):
        result = contract_task._on_pre_tool_call(
            tool_name="kanban_complete",
            args={
                "metadata": {
                    "pr": 7,
                    "head_sha": HEAD_SHA,
                    "contract": CONTRACT,
                    "changed_files": [".github/workflows/pipeline.yml"],
                }
            },
        )
        assert result["action"] == "block"
        assert "G-B2" in result["message"]
        assert "workflows_change_approved" in result["message"]

        assert contract_task._on_pre_tool_call(
            tool_name="kanban_complete",
            args={
                "metadata": {
                    "pr": 7,
                    "head_sha": HEAD_SHA,
                    "contract": CONTRACT,
                    "changed_files": [".github/workflows/pipeline.yml"],
                    "workflows_change_approved": True,
                }
            },
        ) is None


class TestWorkspaceEscape:
    """G-B3: a git command whose target resolves outside the worker's workspace."""

    @pytest.fixture
    def workspace_repos(self, guard, monkeypatch, tmp_path):
        """Workspace is a live clone (the ``dir``-kind case); ``outside`` is a sibling."""
        inside = tmp_path / "workspace"
        outside = tmp_path / "elsewhere"
        for path in (inside, outside):
            path.mkdir()
            subprocess.run(["git", "init", "-q", str(path)], check=True)
        monkeypatch.setenv("HERMES_KANBAN_WORKSPACE", str(inside))  # g0:allow:secrets t_f213080e
        return inside, outside

    def test_blocks_git_c_escaping_the_workspace(self, guard, workspace_repos):
        inside, outside = workspace_repos
        result = guard._on_pre_tool_call(
            tool_name="terminal", args={"command": f"git -C {outside} status"}
        )
        assert result["action"] == "block"
        assert result["message"].startswith("[G-B3]")
        assert str(inside) in result["message"]
        assert str(outside) in result["message"]

    def test_relative_cd_refusal_explains_the_resolution_base(self, guard, workspace_repos):
        result = guard._on_pre_tool_call(
            tool_name="terminal", args={"command": "cd ../elsewhere && git status"}
        )
        assert result["action"] == "block"
        assert "git after cd" in result["message"]
        assert "relative cd is resolved against the workspace root" in result["message"]

    def test_absolute_cd_refusal_has_no_relative_cd_sentence(self, guard, workspace_repos):
        _inside, outside = workspace_repos
        result = guard._on_pre_tool_call(
            tool_name="terminal", args={"command": f"cd {outside} && git status"}
        )
        assert result["action"] == "block"
        assert "git after cd" in result["message"]
        assert "relative cd is resolved" not in result["message"]

    @pytest.fixture
    def project_layout(self, guard, monkeypatch, tmp_path):
        """Main checkout with two worktrees; the session workspace is worktree ``a``."""
        project = tmp_path / "project"
        project.mkdir()
        subprocess.run(["git", "init", "-q", str(project)], check=True)
        trees = {}
        for name in ("a", "b"):
            tree = project / ".worktrees" / name
            tree.mkdir(parents=True)
            (tree / ".git").write_text("gitdir: ../../.git/worktrees/x\n", encoding="utf-8")
            trees[name] = tree
        sibling = tmp_path / "sibling"
        sibling.mkdir()
        subprocess.run(["git", "init", "-q", str(sibling)], check=True)
        monkeypatch.setenv("HERMES_KANBAN_WORKSPACE", str(trees["a"]))  # g0:allow:secrets t_f213080e
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(project))
        return project, trees, sibling

    def _run(self, guard, command):
        return guard._on_pre_tool_call(tool_name="terminal", args={"command": command})

    def test_project_dir_allows_git_at_project_root(self, guard, project_layout):
        project, _trees, _sibling = project_layout
        assert self._run(guard, f"git -C {project} status") is None
        assert self._run(guard, f"cd {project} && git worktree add x") is None

    def test_project_dir_allows_sibling_worktree_and_paths_inside(self, guard, project_layout):
        _project, trees, _sibling = project_layout
        assert self._run(guard, f"git -C {trees['b']} status") is None
        assert self._run(guard, f"git -C {trees['b']}/sub/dir status") is None

    def test_project_dir_still_blocks_repo_outside_project(self, guard, project_layout):
        _project, _trees, sibling = project_layout
        result = self._run(guard, f"git -C {sibling} status")
        assert result["action"] == "block"
        assert result["message"].startswith("[G-B3]")

    def test_project_dir_still_blocks_parent_and_dotdot_escape(self, guard, project_layout):
        project, trees, _sibling = project_layout
        for command in (
            f"git -C {project.parent} status",
            f"cd {project}/.. && git status",
            f"git -C {trees['a']}/../../.. status",
        ):
            result = self._run(guard, command)
            assert result["action"] == "block", command
            assert result["message"].startswith("[G-B3]")

    def test_project_dir_does_not_widen_through_a_symlink_out(self, guard, project_layout):
        project, _trees, sibling = project_layout
        link = project / "link"
        try:
            link.symlink_to(sibling, target_is_directory=True)
        except OSError:
            pytest.skip("symlinks unavailable")
        assert self._run(guard, f"git -C {link} status")["action"] == "block"

    def test_project_dir_unset_keeps_old_behaviour(self, guard, project_layout, monkeypatch):
        project, trees, _sibling = project_layout
        for value in (None, "", str(project.parent / "missing")):
            if value is None:
                monkeypatch.delenv("CLAUDE_PROJECT_DIR")
            else:
                monkeypatch.setenv("CLAUDE_PROJECT_DIR", value)
            assert self._run(guard, f"git -C {project} status")["action"] == "block"
            assert self._run(guard, f"git -C {trees['b']} status")["action"] == "block"
            assert self._run(guard, f"git -C {trees['a']} status") is None

    def test_project_dir_elsewhere_keeps_old_behaviour(self, guard, project_layout, monkeypatch):
        project, trees, sibling = project_layout
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(sibling))
        assert self._run(guard, f"git -C {project} status")["action"] == "block"
        assert self._run(guard, f"git -C {trees['b']} status")["action"] == "block"
        assert self._run(guard, f"git -C {trees['a']} status") is None

    @pytest.mark.parametrize(
        ("target", "windows", "expected"),
        [
            ("/c/Users/x", True, "C:/Users/x"),
            ("/D/work", True, "D:/work"),
            ("/c", True, "C:/"),
            ("/c/Users/x", False, "/c/Users/x"),
            ("/cc/x", True, "/cc/x"),
            ("C:/Users/x", True, "C:/Users/x"),
            ("/c/../d/x", True, "C:/../d/x"),
        ],
    )
    def test_msys_drive_paths_are_normalised_on_windows_only(self, guard, target, windows, expected):
        assert guard._msys_drive_path(target, windows) == expected

    @pytest.mark.skipif(os.name != "nt", reason="MSYS drive paths only exist on Windows")
    @pytest.mark.parametrize(
        "template",
        ["cd {p} && git status", "git -C {p} status", 'git -C "{p}" status'],
    )
    def test_allows_msys_spelling_of_a_workspace_path(self, guard, workspace_repos, template):
        inside, _outside = workspace_repos
        msys = "/" + inside.drive[0].lower() + inside.as_posix()[2:]
        assert guard._on_pre_tool_call(
            tool_name="terminal", args={"command": template.format(p=msys)}
        ) is None

    @pytest.mark.skipif(os.name != "nt", reason="MSYS drive paths only exist on Windows")
    @pytest.mark.parametrize(
        "template",
        [
            "cd {p} && git status",
            "git -C {p} status",
            "git -C {p}/../elsewhere status",
            "git -C /{other}/definitely/not/here status",
        ],
    )
    def test_blocks_msys_spelling_of_a_path_outside(self, guard, workspace_repos, template):
        inside, outside = workspace_repos
        letter = inside.drive[0].lower()
        other = "d" if letter != "d" else "e"
        p = "/" + letter + outside.as_posix()[2:]
        if "{other}" in template:
            command = template.format(other=other)
        else:
            command = template.format(p=p if "elsewhere" not in template else "/" + letter + inside.as_posix()[2:])
        result = guard._on_pre_tool_call(tool_name="terminal", args={"command": command})
        assert result["action"] == "block"
        assert result["message"].startswith("[G-B3]")

    def test_linux_slash_c_is_still_an_ordinary_path(self, guard, workspace_repos, monkeypatch):
        """Off Windows `/c/x` is a real path outside the workspace and stays refused."""
        if os.name == "nt":
            pytest.skip("POSIX semantics")
        result = guard._on_pre_tool_call(
            tool_name="terminal", args={"command": "git -C /c/definitely/not/here status"}
        )
        assert result["action"] == "block"

    def test_blocks_push_to_a_remote_outside_the_workspace(self, guard, workspace_repos):
        _inside, outside = workspace_repos
        result = guard._on_pre_tool_call(
            tool_name="terminal",
            args={"command": f"git push {outside} HEAD:refs/heads/feat/x"},
        )
        assert result["action"] == "block"
        assert result["message"].startswith("[G-B3]")
        assert str(outside) in result["message"]

    def test_blocks_relative_git_c_escaping_the_workspace(self, guard, workspace_repos):
        result = guard._on_pre_tool_call(
            tool_name="terminal", args={"command": "git -C ../elsewhere status"}
        )
        assert result["action"] == "block"
        assert result["message"].startswith("[G-B3]")

    def test_allows_command_targeting_the_workspace_clone(self, guard, workspace_repos):
        inside, _outside = workspace_repos
        assert guard._on_pre_tool_call(
            tool_name="terminal",
            args={"command": f"git -C {inside} push origin HEAD:refs/heads/feat/x"},
        ) is None
        assert guard._on_pre_tool_call(
            tool_name="terminal",
            args={"command": "git push origin HEAD:refs/heads/feat/x"},
        ) is None

    def test_allows_escaping_target_outside_any_work_tree(self, guard, tmp_path):
        """The common scratch case: the workspace is not a clone, so there is nothing to escape."""
        plain = tmp_path / "plain"
        plain.mkdir()
        assert guard._on_pre_tool_call(
            tool_name="terminal", args={"command": f"git -C {plain} init"}
        ) is None

    def test_blocks_cd_escaping_the_workspace(self, guard, workspace_repos):
        _inside, outside = workspace_repos
        result = guard._on_pre_tool_call(
            tool_name="terminal", args={"command": f"cd {outside} && git status"}
        )
        assert result["action"] == "block"
        assert result["message"].startswith("[G-B3]")

    def test_backslash_reading_keeps_path_separators(self, guard):
        """The Windows reading of a command leaves backslashes in a path token (any OS)."""
        assert guard._command_segments(r"git -C C:\other\repo status", escapes=False) == [
            ["git", "-C", r"C:\other\repo", "status"]
        ]
        assert guard._command_segments(r'git -C "C:\other repo\x" status', escapes=False) == [
            ["git", "-C", r"C:\other repo\x", "status"]
        ]
        assert guard._command_segments(r"git -C \\srv\share\r status", escapes=False) == [
            ["git", "-C", r"\\srv\share\r", "status"]
        ]

    @pytest.mark.skipif(os.name != "nt", reason="backslash paths are Windows paths")
    @pytest.mark.parametrize(
        "template",
        [
            "git -C {p} status",
            'git -C "{p}" status',
            "git -C '{p}' status",
            "cd {p} && git status",
            'cd "{p}" && git status',
            "git push {p} HEAD:refs/heads/feat/x",
            r"git -C {inside}\..\elsewhere status",
            r"git -C ..\elsewhere status",
            r"git -C \\server\share\repo status",
            r"git -C Z:\other\repo status",
            r"cd Z:\ && git status",
        ],
    )
    def test_blocks_backslash_paths_outside_the_workspace(self, guard, workspace_repos, template):
        inside, outside = workspace_repos
        command = template.format(p=str(outside), inside=str(inside))
        result = guard._on_pre_tool_call(tool_name="terminal", args={"command": command})
        assert result is not None and result["message"].startswith("[G-B3]"), command

    @pytest.mark.skipif(os.name != "nt", reason="backslash paths are Windows paths")
    @pytest.mark.parametrize(
        "template",
        [
            "git -C {p} status",
            'git -C "{p}" status',
            "cd {p} && git status",
            r"git -C {p}\sub\.. status",
            r"git -C .\sub status",
        ],
    )
    def test_allows_backslash_paths_inside_the_workspace(self, guard, workspace_repos, template):
        inside, _outside = workspace_repos
        (inside / "sub").mkdir(exist_ok=True)
        command = template.format(p=str(inside))
        assert guard._on_pre_tool_call(tool_name="terminal", args={"command": command}) is None, command

    # --- #319: a mid-word `#` and ANSI-C `$'...'` quoting must not hide a target ---

    @pytest.mark.parametrize(
        "template",
        [
            # bash reads `a#b` as one word; shlex's commenters="#" cut the line there.
            "git status a#b; git -C {outside} status",
            "git log --format=%h#%s && cd {outside} && git status",
            "echo x#y\ngit -C {outside} status",
            # In $'...' a backslash escapes the quote, so `$'a\'b'` is one word and
            # what follows runs. A plain-quote reading pairs the quotes wrongly.
            "echo $'a\\'b'; cd {outside} && git status",
            "echo $'a\\'b'; cd {outside} && git status; echo 'x'",
            "echo $'a\\'b'\ncd {outside} && git status\necho 'x'",
            "echo $'\\''; git -C {outside} status",
            # A mid-word `#` followed by a stray quote: bash sees an open quote, so
            # the line cannot be read; the conservative opaque fallback refuses.
            "git status a#b'; git -C {outside} status",
        ],
    )
    def test_blocks_target_hidden_by_hash_or_ansi_c_quoting(self, guard, workspace_repos, template):
        _inside, outside = workspace_repos
        command = template.format(outside=outside)
        result = guard._on_pre_tool_call(tool_name="terminal", args={"command": command})
        assert result is not None and result["message"].startswith("[G-B3]"), command

    @pytest.mark.parametrize(
        "command",
        [
            "git status a#b",
            "git log --format=%h#%s",
            "echo a#b && git status",
            "git status # it's a comment",
            "# it's a comment\ngit status",
            "git status\n  # don't\n",
            "echo $'it\\'s' && git status",
            "printf $'a\\tb\\n' && git status",
            "echo '$' && git status",
            "echo \"a#b\" 'c#d' && git status",
        ],
    )
    def test_hash_and_ansi_c_forms_inside_the_workspace_are_allowed(
        self, guard, workspace_repos, command
    ):
        assert guard._on_pre_tool_call(tool_name="terminal", args={"command": command}) is None, command

    # --- #218: the Windows reading, forced on any OS through the `_on_windows` seam ---
    # The cases below are the native-Windows ones above, run everywhere so Linux CI
    # covers the parse. Native Windows still confirms filesystem semantics
    # (drive letters, symlinks) with the skipif versions above.

    @pytest.fixture
    def forced_windows(self, guard, monkeypatch):
        monkeypatch.setattr(guard, "_on_windows", lambda: True, raising=True)
        return guard

    def test_on_windows_seam_defaults_to_the_host(self, guard):
        assert guard._on_windows() is (os.name == "nt")

    @pytest.mark.parametrize(
        "template",
        [
            "git -C {p} status",
            'git -C "{p}" status',
            "git -C '{p}' status",
            "cd {p} && git status",
            'cd "{p}" && git status',
            "git push {p} HEAD:refs/heads/feat/x",
            r"git -C {inside}\..\elsewhere status",
            r"git -C ..\elsewhere status",
            r"git -C \\server\share\repo status",
            r"git -C Z:\other\repo status",
            r"cd Z:\ && git status",
            r"git -C C:\Users\other\repo status",
            r'cd "C:\Users\other\repo" && git status',
            r"C:\Program Files\Git\cmd\git.exe -C Z:\x status",
        ],
    )
    def test_forced_windows_blocks_backslash_paths_outside(
        self, forced_windows, workspace_repos, template
    ):
        inside, outside = workspace_repos
        command = template.format(p=str(outside), inside=str(inside))
        result = forced_windows._on_pre_tool_call(tool_name="terminal", args={"command": command})
        assert result is not None and result["message"].startswith("[G-B3]"), command

    @pytest.mark.parametrize(
        "template",
        [
            "git -C {p} status",
            'git -C "{p}" status',
            "cd {p} && git status",
            r"git -C {p}\sub\.. status",
            r"git -C .\sub status",
            r"git -C {p}\sub status",
        ],
    )
    def test_forced_windows_allows_backslash_paths_inside(
        self, forced_windows, workspace_repos, template
    ):
        inside, _outside = workspace_repos
        (inside / "sub").mkdir(exist_ok=True)
        command = template.format(p=str(inside))
        assert forced_windows._on_pre_tool_call(
            tool_name="terminal", args={"command": command}) is None, command

    @pytest.mark.parametrize(
        "command",
        [
            'git -C "C:\\Users\\other status',   # unbalanced quote around a path
            "git -C C:\\Users\\other\\'x status",  # stray quote after a backslash
        ],
    )
    def test_forced_windows_unparseable_path_fails_closed(
        self, forced_windows, workspace_repos, command
    ):
        result = forced_windows._on_pre_tool_call(tool_name="terminal", args={"command": command})
        assert result is not None and result["message"].startswith("[G-B3]"), command

    @pytest.mark.parametrize("command", [r"git -C .\. status", r"cd .\. && git status"])
    def test_forced_windows_dot_backslash_dot_is_not_a_parent_step(
        self, forced_windows, workspace_repos, command
    ):
        # `.\.` is the workspace as typed, but the escape reading `..` is its parent.
        result = forced_windows._on_pre_tool_call(tool_name="terminal", args={"command": command})
        assert result is not None and result["message"].startswith("[G-B3]"), command

    def test_forced_windows_real_escape_stays_checked(self, forced_windows, workspace_repos):
        inside, outside = workspace_repos
        command = f"git -C {outside}\\ x status"  # an escaped space is not a path separator
        result = forced_windows._on_pre_tool_call(tool_name="terminal", args={"command": command})
        assert result is not None and result["message"].startswith("[G-B3]"), command

    def test_does_not_block_non_git_commands(self, guard, workspace_repos):
        assert guard._on_pre_tool_call(
            tool_name="terminal", args={"command": "ls -la ../elsewhere"}
        ) is None

    @pytest.mark.parametrize(
        "template",
        [
            "git commit -am 'do not use git -C {outside} anymore' && git status",
            "git commit -am 'revert the git push {outside} attempt' && git status",
            "git commit -am 'remove cd step, mirror {outside}' && git status",
            "git commit -F - <<'EOF'\ndrop the git -C {outside} detour\nEOF",
            'git commit -am "git -C {outside} was the old shape"',
            "echo 'cd {outside} && git status'",
        ],
    )
    def test_allows_a_path_mentioned_in_prose(self, guard, workspace_repos, template):
        """A path named in a message is data, not a command target.

        This repo's own commits discuss ``git -C`` and ``cd``; a refusal rule
        that blocks those commits is broken.
        """
        _inside, outside = workspace_repos
        assert guard._on_pre_tool_call(
            tool_name="terminal", args={"command": template.format(outside=outside)}
        ) is None

    def test_blocks_a_real_escape_alongside_prose(self, guard, workspace_repos):
        """Masking prose must not mask a real target later in the same line."""
        _inside, outside = workspace_repos
        result = guard._on_pre_tool_call(
            tool_name="terminal",
            args={"command": f"git commit -am 'drop git -C {outside}' && git -C {outside} status"},
        )
        assert result["action"] == "block"
        assert result["message"].startswith("[G-B3]")

    @pytest.mark.parametrize(
        "template",
        [
            "FOO=1 git -C {outside} status",
            "sudo git -C {outside} status",
            "env FOO=1 git -C {outside} status",
            "nohup git -C {outside} status",
            "cd {outside}\n\ngit status",
            "cd {outside}; git status",
            "(cd {outside} && git status)",
        ],
    )
    def test_blocks_escape_past_a_wrapper_or_separator(self, guard, workspace_repos, template):
        """A wrapper, assignment or line break is not a way around the rule."""
        _inside, outside = workspace_repos
        result = guard._on_pre_tool_call(
            tool_name="terminal", args={"command": template.format(outside=outside)}
        )
        assert result["action"] == "block"
        assert result["message"].startswith("[G-B3]")

    @pytest.mark.parametrize(
        "template",
        [
            'git -C "{outside} status',
            "git -C '{outside} status",
            'cd "{outside} && git status',
            'git push "{outside} HEAD:refs/heads/feat/x',
        ],
    )
    def test_blocks_an_unbalanced_quote_on_a_target(self, guard, workspace_repos, template):
        _inside, outside = workspace_repos
        result = guard._on_pre_tool_call(
            tool_name="terminal", args={"command": template.format(outside=outside)}
        )
        assert result is not None and result["message"].startswith("[G-B3]")

    @pytest.mark.parametrize(
        "template",
        [
            "call git -C {outside} status",
            'start "" git -C {outside} status',
            "start /b git -C {outside} status",
            "cmd /c git -C {outside} status",
            "cmd.exe /c git.exe -C {outside} status",
            'cmd /c "git -C {outside} status"',
            "env git -C {outside} status",
            "env FOO=1 git -C {outside} status",
            "& git -C {outside} status",
            "exec git -C {outside} status",
            "command git -C {outside} status",
            "nohup git -C {outside} status",
            "echo x | xargs git -C {outside} status",
            "sudo git -C {outside} status",
            "time git -C {outside} status",
            "powershell -Command \"git -C '{outside}' status\"",
            "pwsh -c \"git -C {outside} status\"",
            "bash -c \"git -C {outside} status\"",
            "sh -c 'git -C {outside} status'",
            "bash -lc 'git -C {outside} status'",
            "bash -c \"bash -c 'git -C {outside} status'\"",
            "call git push file:///{outside_url} HEAD:refs/heads/feat/x",
            "bash -c 'git push file:///{outside_url} HEAD:refs/heads/feat/x'",
            "bash -c 'cd {outside} && git status'",
            'echo " ; git -C {outside} status',
            "echo ' ; git -C {outside} status",
            'echo "a ; git push file:///{outside_url} HEAD:refs/heads/feat/x',
            "bash -c 'git -C {outside} status",
        ],
    )
    def test_blocks_escape_through_a_launcher_or_script(self, guard, workspace_repos, template):
        _inside, outside = workspace_repos
        command = template.format(outside=outside, outside_url=outside.as_posix().lstrip("/"))
        result = guard._on_pre_tool_call(tool_name="terminal", args={"command": command})
        assert result is not None and result["message"].startswith("[G-B3]"), command

    def test_a_script_nested_past_the_limit_is_refused(self, guard, workspace_repos):
        _inside, outside = workspace_repos
        command = f"git -C {outside} status"
        for _ in range(5):
            command = "sh -c " + __import__("shlex").quote(command)
        result = guard._on_pre_tool_call(tool_name="terminal", args={"command": command})
        assert result is not None and result["message"].startswith("[G-B3]")

    @pytest.mark.parametrize(
        "command",
        [
            "git status",
            "git -C .worktrees/x log",
            "git -C ./sub log --oneline",
            "git commit -m \"it's fine\"",
            "git commit -m 'it'\"'\"'s fine'",
            "git commit -m 'do not call git -C /x here'",
            "git push origin HEAD:refs/heads/feat/x",
            "uv run pytest -q tests/test_git.py",
            "bash script.sh",
            "bash -c 'echo hello'",
            "bash -c 'git status'",
            "sh -c \"git -C . log\"",
            "env FOO=1 git status",
            "call git status",
            "cmd /c git status",
            "powershell -Command \"git status\"",
            "echo \" ; echo no git here",
            "git status && echo don't",
            "git commit -m \"first line\nit's second line\"",
            "xargs -n1 echo",
        ],
    )
    def test_allows_ordinary_in_workspace_commands(self, guard, workspace_repos, command):
        inside, _outside = workspace_repos
        (inside / "sub").mkdir(exist_ok=True)
        (inside / ".worktrees" / "x").mkdir(parents=True, exist_ok=True)
        result = guard._on_pre_tool_call(tool_name="terminal", args={"command": command})
        assert result is None or not result["message"].startswith("[G-B3]"), command

    def test_percent_decoder_pins_nul_and_invalid_escapes(self, guard):
        """The stdlib-free decoder: a valid escape decodes (``%00`` is NUL, which no
        path can contain, so the target stays outside nothing it is not already);
        an invalid or truncated escape is left as written."""
        assert guard.unquote("a%00b") == "a\x00b"
        assert guard.unquote("%zz") == "%zz"
        assert guard.unquote("%4") == "%4"
        assert guard.unquote("100%") == "100%"
        assert guard.unquote("%2e%2e/x") == "../x"
        assert guard.unquote("%e2%82%ac") == "€"
        assert guard.unquote("%ff") == "\udcff"  # an invalid UTF-8 byte round-trips

    def test_allows_an_unbalanced_quote_outside_a_target(self, guard, workspace_repos):
        assert guard._on_pre_tool_call(
            tool_name="terminal", args={"command": "git status && echo don't"}
        ) is None

    @pytest.mark.parametrize(
        "launcher",
        [
            "git.exe", "GIT.EXE", "git.cmd", "Git.Cmd",
            "/usr/bin/git", "/mingw64/bin/git.exe",
            "C:/Program Files/Git/cmd/git.exe",
            r"C:\Program Files\Git\cmd\git.exe",
        ],
    )
    @pytest.mark.parametrize("template", ["{git} -C {outside} status", "cd {outside} && {git} status"])
    def test_blocks_escape_through_a_git_executable_name(
        self, guard, workspace_repos, launcher, template
    ):
        if "\\" in launcher and os.name != "nt":
            pytest.skip("backslash launcher paths are a Windows spelling")
        _inside, outside = workspace_repos
        git = f'"{launcher}"' if " " in launcher else launcher
        result = guard._on_pre_tool_call(
            tool_name="terminal", args={"command": template.format(git=git, outside=outside)}
        )
        assert result is not None and result["message"].startswith("[G-B3]")

    @pytest.mark.parametrize("name", ["git.exe", "git.cmd", "GIT.EXE"])
    def test_default_branch_push_is_refused_for_every_git_name(self, guard, name):
        result = guard._on_pre_tool_call(
            tool_name="terminal", args={"command": f"{name} push origin main"}
        )
        assert result["action"] == "block"
        assert result["message"].startswith("[G-A]")

    @pytest.mark.parametrize(
        ("target", "windows", "expected"),
        [
            ("file:///tmp/x", False, "/tmp/x"),
            ("FILE:///tmp/x", False, "/tmp/x"),
            ("file://localhost/tmp/x", False, "/tmp/x"),
            ("file:///C:/x", True, "C:/x"),
            ("file:///C:/x", False, "/C:/x"),
            ("file:///a%20b", False, "/a b"),
            ("file://host/share/x", False, "//host/share/x"),
            ("file:rel/x", False, "rel/x"),
            ("origin", False, "origin"),
        ],
    )
    def test_file_url_path(self, guard, target, windows, expected):
        assert guard._file_url_path(target, windows) == expected

    @pytest.mark.parametrize(
        "template",
        [
            "git push {url} HEAD:refs/heads/feat/x",
            "git -C {url} status",
            "git push file://localhost{path} HEAD:refs/heads/feat/x",
            "git push file://remotehost/share/x HEAD:refs/heads/feat/x",
            "git push file://../elsewhere HEAD:refs/heads/feat/x",
        ],
    )
    def test_blocks_file_url_push_targets_outside(self, guard, workspace_repos, template):
        _inside, outside = workspace_repos
        path = outside.as_posix()
        url = "file:///" + path.lstrip("/")
        result = guard._on_pre_tool_call(
            tool_name="terminal",
            args={"command": template.format(url=url, path="/" + path.lstrip("/"))},
        )
        assert result is not None and result["message"].startswith("[G-B3]")

    def test_allows_a_file_url_push_target_inside(self, guard, workspace_repos):
        inside, _outside = workspace_repos
        url = "file:///" + inside.as_posix().lstrip("/")
        assert guard._on_pre_tool_call(
            tool_name="terminal",
            args={"command": f"git push {url} HEAD:refs/heads/feat/x"},
        ) is None

    def test_blocks_escape_after_unbalanced_quotes(self, guard, workspace_repos):
        """A broken quote must not swallow the rest of the line into data."""
        _inside, outside = workspace_repos
        result = guard._on_pre_tool_call(
            tool_name="terminal",
            args={"command": f"git commit -am 'unbalanced ' && git -C {outside} status"},
        )
        assert result["action"] == "block"
        assert result["message"].startswith("[G-B3]")

    @pytest.mark.parametrize("template", [
        # Round 8: a path is never shortened, so padding cannot push the
        # escaping part past a cut.
        "git -C {inside}/{pad}../elsewhere log",
        "cd {inside}/{pad}../elsewhere && git log",
        "git -C {inside}{slashes}../elsewhere log",
    ])
    def test_path_padding_does_not_hide_an_escape(self, guard, workspace_repos, template):
        inside, _outside = workspace_repos  # the fixture's sibling is `elsewhere`
        command = template.format(inside=inside.as_posix(), pad="./" * 300, slashes="/" * 600)
        result = guard._on_pre_tool_call(tool_name="terminal", args={"command": command})
        assert result is not None and result["message"].startswith("[G-B3]"), command[:80]

    @pytest.mark.parametrize("template", [
        "echo {long} && cd {outside} && git status",
        "cd {outside} && git status # {long}",
        "echo {long} ; git -C {outside} status",
        "echo {long}\ngit -C {outside} status",
        "true {long} | git -C {outside} log",
    ])
    def test_a_very_long_word_does_not_hide_an_escape(self, guard, workspace_repos, template):
        """The long-word shortening (#177) keeps every separator and target."""
        _inside, outside = workspace_repos
        command = template.format(long="x" * 600, outside=outside)
        result = guard._on_pre_tool_call(tool_name="terminal", args={"command": command})
        assert result is not None and result["message"].startswith("[G-B3]"), command


class TestCompletionEvidenceShape:
    """G-B4: a ``done`` must state evidence even on the local-only path."""

    @pytest.fixture
    def local_only_task(self, guard, monkeypatch, tmp_path):
        manifest = tmp_path / ".apipe" / "pipeline.yaml"
        manifest.parent.mkdir()
        manifest.write_text("version: 1\nci:\n  contract: local-only\n", encoding="utf-8")
        monkeypatch.setenv("HERMES_KANBAN_TASK", "task-code")
        return guard

    @pytest.mark.parametrize("summary", ["", "   ", "\n\t "])
    def test_blocks_evidence_free_completion(self, local_only_task, summary):
        result = local_only_task._on_pre_tool_call(
            tool_name="kanban_complete", args={"summary": summary, "metadata": {}}
        )
        assert result["action"] == "block"
        assert result["message"].startswith("[G-B4]")
        assert "summary" in result["message"]

    def test_blocks_evidence_free_completion_without_a_manifest(self, guard, monkeypatch):
        monkeypatch.setenv("HERMES_KANBAN_TASK", "task-code")
        result = guard._on_pre_tool_call(
            tool_name="kanban_complete", args={"metadata": {}}
        )
        assert result["action"] == "block"
        assert result["message"].startswith("[G-B4]")

    def test_allows_stated_summary_on_local_only(self, local_only_task):
        assert local_only_task._on_pre_tool_call(
            tool_name="kanban_complete", args={"summary": "did the thing", "metadata": {}}
        ) is None

    def test_allows_result_only_completion(self, local_only_task):
        """``result`` is the tool's documented fallback for ``summary``; mirror it."""
        assert local_only_task._on_pre_tool_call(
            tool_name="kanban_complete", args={"result": "did the thing", "metadata": {}}
        ) is None

    def test_contract_path_keeps_g_b2_not_a_g_b4_message(self, guard, monkeypatch, tmp_path):
        """G-B2 owns the contract path; G-B4 must not shadow its message with a confusing one."""
        manifest = tmp_path / ".apipe" / "pipeline.yaml"
        manifest.parent.mkdir()
        manifest.write_text("version: 1\nci:\n  contract: janne022/agentic-pipeline\n", encoding="utf-8")
        monkeypatch.setenv("HERMES_KANBAN_TASK", "task-code")
        result = guard._on_pre_tool_call(
            tool_name="kanban_complete", args={"summary": "", "metadata": {}}
        )
        assert "G-B2" in result["message"]
        assert "G-B4" not in result["message"]


class TestDestructiveDatabaseGuard:
    def test_blocks_city_production_and_passes_delimited_token(self, guard):
        result = guard._on_pre_tool_call(
            tool_name="terminal",
            args={"command": "psql -c '" + "DROP " + "DATABASE " + "city" + "_" + "production;'"},
        )
        assert result["action"] == "block"
        assert guard._on_pre_tool_call(
            tool_name="terminal", args={"command": "psql -c 'DROP DATABASE app_test;'"}
        ) is None

    def test_blocks_production_database(self, guard):
        result = guard._on_pre_tool_call(
            tool_name="terminal",
            args={"command": "psql -c 'DROP DATABASE skafferi;'"},
        )
        assert result["action"] == "block"
        assert "G-C" in result["message"]
        assert "test|ci" in result["message"]

    def test_passes_ci_database(self, guard):
        assert guard._on_pre_tool_call(
            tool_name="terminal",
            args={"command": "psql -c 'drop database skafferi_ci'"},
        ) is None

    def test_blocks_unparseable_target(self, guard):
        result = guard._on_pre_tool_call(
            tool_name="terminal", args={"command": "truncate table users"}
        )
        assert result["action"] == "block"
        assert "G-C" in result["message"]
        assert "database name" in result["message"]

    def test_blocks_seed_fake_data_without_safe_database(self, guard):
        result = guard._on_pre_tool_call(
            tool_name="terminal",
            args={"command": "supabase db:schema:load --file schema.sql"},
        )
        assert result["action"] == "block"
        assert "G-C" in result["message"]

    def test_blocks_unparsed_migrate_down(self, guard):
        result = guard._on_pre_tool_call(
            tool_name="terminal", args={"command": "alembic migrate --down"}
        )
        assert result["action"] == "block"
        assert "G-C" in result["message"]
        assert "database name" in result["message"]

    def test_passes_explicit_test_database_for_cli_operation(self, guard):
        assert guard._on_pre_tool_call(
            tool_name="terminal",
            args={"command": "scripts/db drop --db skafferi_test"},
        ) is None

    def test_does_not_block_migration_up_path(self, guard):
        assert guard._on_pre_tool_call(
            tool_name="terminal", args={"command": "alembic upgrade head"}
        ) is None


# Assembled so the db-guard diff gate does not read this file as SQL.
_TRUNCATE = "TRUNC" + "ATE"
_DROP_DB = "DROP " + "DATABASE"


class TestDatabaseGuardJudgesWhatRuns:
    """G-C judges executed text, not SQL words in heredoc bodies or search patterns (#308)."""

    @pytest.mark.parametrize("command", [
        "grep -n 'TRUNC''ATE' plugins/pipeline-guard/__init__.py",
        f"grep -n '{_TRUNCATE}' file.py",
        f"rg -n '{_DROP_DB} prod' src",
        f"git grep -n '{_TRUNCATE} TABLE'",
        f"rg -n -C3 --glob '*.py' -e '{_TRUNCATE}' src",
        f"grep -rnE --include=*.sql '{_DROP_DB}' .",
        f"git -C . grep -n -- '{_TRUNCATE}'",
        f"Select-String -Path x.py -Pattern '{_DROP_DB} prod'",
        f"gh issue create --title t --body-file - <<'EOF'\n"
        f"G-C fires on {_TRUNCATE} users and {_DROP_DB} prod\nEOF",
        f"cat <<EOF > notes.md\n{_TRUNCATE} users\nEOF",
        f"git commit -F - <<\"EOF\"\nexplain {_DROP_DB} prod handling\nEOF",
        f"gh pr comment 1 --body-file - <<'EOF'\n{_DROP_DB} prod;\nEOF",
        f"gh api repos/x/y/issues -F body=@- <<'EOF'\n{_DROP_DB} prod;\nEOF",
        f"git -C some/dir commit -F - <<'EOF'\n{_DROP_DB} prod;\nEOF",
    ])
    def test_allows_sql_words_that_are_only_data(self, guard, command):
        assert guard._on_pre_tool_call(tool_name="terminal", args={"command": command}) is None

    @pytest.mark.parametrize("command", [
        f"psql -c '{_DROP_DB} prod'",
        f"sudo psql -c '{_DROP_DB} prod'",
        f"psql <<'EOF'\n{_DROP_DB} prod;\nEOF",
        f"cat <<'EOF' | psql\n{_DROP_DB} prod;\nEOF",
        f"cat <<'EOF' \\\n| psql\n{_DROP_DB} prod;\nEOF",
        f"grep '{_DROP_DB} prod' dump.sql | psql",
        f"grep x $(psql -c '{_DROP_DB} prod')",
        f"grep \"$(psql -c '{_DROP_DB} prod')\" f",
        f"grep x `psql -c '{_DROP_DB} prod'`",
        f"cat <<EOF\n$(psql -c '{_DROP_DB} prod')\nEOF",
        f"echo 'a <<EOF'\npsql -c '{_DROP_DB} prod'\nEOF",
        f"cat <<'EOF'\nfoo\\\nEOF\npsql -c '{_DROP_DB} prod'",
        f"cat <<<'EOF'\npsql -c '{_DROP_DB} prod'\nEOF",
        f"grep x f # ; psql -c '{_DROP_DB} prod'",
        f"grep -e x f; psql -c '{_DROP_DB} prod'",
        f"grep x f > out.txt; {_TRUNCATE} t",
        f"rg --pre psql '{_DROP_DB} prod'",
        # Search options that run a command (qa-judge round 1 on #310).
        f"git grep -O'psql -c \"{_DROP_DB} prod\"' foo",
        f"git grep --open-files-in-pager='psql -c \"{_DROP_DB} prod\"' foo",
        f"git -C . grep -O'psql -c \"{_DROP_DB} prod\"' x",
        f"git grep -Opsql x {_DROP_DB} prod",
        f"git grep -nO'psql -c \"{_DROP_DB} prod\"' x",
        f"rg --hostname-bin 'psql -c \"{_DROP_DB} prod\"' x",
        f"rg --unknown-option '{_DROP_DB} prod' x",
        f"git -c alias.x='!psql' grep '{_DROP_DB} prod'",
        f"python - <<'EOF'\nrun('{_DROP_DB} prod')\nEOF",
        f"{_TRUNCATE} table users",
        # git/gh are inert only for non-executing subcommands (#457).
        f"git bisect run psql <<'EOF'\n{_DROP_DB} prod_main;\nEOF",
        f"git submodule foreach psql <<'EOF'\n{_DROP_DB} prod_main;\nEOF",
        f"git -cfoo=bar log <<'EOF'\n{_DROP_DB} prod_main;\nEOF",
        f"git myalias <<'EOF'\n{_DROP_DB} prod_main;\nEOF",
        f"gh extension exec x <<'EOF'\n{_DROP_DB} prod_main;\nEOF",
        f"gh myext <<'EOF'\n{_DROP_DB} prod_main;\nEOF",
        f"gh repo clone x/y <<'EOF'\n{_DROP_DB} prod_main;\nEOF",
        f"git config --edit <<'EOF'\n{_DROP_DB} prod_main;\nEOF",
        f"grep 'unbalanced; psql -c \"{_DROP_DB} prod\"",
    ])
    def test_still_blocks_sql_that_runs(self, guard, command):
        result = guard._on_pre_tool_call(tool_name="terminal", args={"command": command})
        assert result is not None and result["action"] == "block", command
        assert "G-C" in result["message"]

    def test_safe_database_inside_a_client_still_passes(self, guard):
        assert guard._on_pre_tool_call(
            tool_name="terminal", args={"command": f"psql -c '{_DROP_DB} app_test'"}
        ) is None


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                          text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.delenv("APIPE_PUSH_BASE", raising=False)
    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init", "-q", "-b", "master")
    return path


class TestPushBase:
    """The push diff base: env, PR base, manifest default_branch, origin/HEAD, main (#307)."""

    @pytest.fixture
    def no_pr(self, guard, monkeypatch):
        monkeypatch.setattr(guard, "_pr_base_branch", lambda _repo: "")
        return guard

    def _manifest(self, repo: Path, text: str) -> None:
        (repo / ".apipe").mkdir(exist_ok=True)
        (repo / ".apipe" / "pipeline.yaml").write_text(text, encoding="utf-8")

    def test_manifest_default_branch_master_without_a_pr(self, no_pr, repo):
        self._manifest(repo, "version: 1\nrepo:\n  owner: o\n  name: n\n  default_branch: master\n")
        assert no_pr.push_base(str(repo)) == "master"

    def test_manifest_flow_mapping_wins_over_origin_head(self, no_pr, repo):
        _git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
        self._manifest(repo, "version: 1\nrepo: { owner: o, name: n, default_branch: master }  # c\n")
        assert no_pr.push_base(str(repo)) == "master"

    def test_origin_head_without_a_manifest_branch(self, no_pr, repo):
        _git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/master")
        self._manifest(repo, "version: 1\nrepo: { owner: o, name: n }\n")
        assert no_pr.push_base(str(repo)) == "master"

    def test_main_when_nothing_names_a_branch(self, no_pr, repo):
        assert no_pr.push_base(str(repo)) == "main"

    def test_pr_base_wins_over_the_manifest(self, guard, repo, monkeypatch):
        monkeypatch.setattr(guard, "_pr_base_branch", lambda _repo: "release")
        self._manifest(repo, "repo:\n  default_branch: master\n")
        assert guard.push_base(str(repo)) == "release"

    def test_env_wins_over_everything(self, guard, repo, monkeypatch):
        monkeypatch.setattr(guard, "_pr_base_branch", lambda _repo: "release")
        monkeypatch.setenv("APIPE_PUSH_BASE", "develop")
        assert guard.push_base(str(repo)) == "develop"

    def test_unreadable_manifest_falls_through(self, no_pr, repo):
        self._manifest(repo, "repo:\n\tdefault_branch: master\n")
        _git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
        assert no_pr.push_base(str(repo)) == "trunk"


class TestPushBaseNonUtf8:
    """A ref or branch name that is not UTF-8 refuses the push (#613)."""

    @staticmethod
    def _fake_run(stdout: bytes):
        def run(argv, *args, **kwargs):
            assert kwargs.get("encoding") == "utf-8"
            assert kwargs.get("errors") in (None, "strict")
            stdout.decode(kwargs["encoding"])  # what text mode does: raises on bad bytes
            return subprocess.CompletedProcess(argv, 0, stdout.decode("utf-8"), "")
        return run

    @pytest.mark.parametrize("helper", ["_origin_head_branch", "_pr_base_branch"])
    def test_helpers_raise_on_non_utf8(self, guard, repo, monkeypatch, helper):
        monkeypatch.setattr(subprocess, "run", self._fake_run(b"origin/caf\xe9\n"))
        with pytest.raises(guard.PushBaseDecodeError):
            getattr(guard, helper)(repo)

    def test_helpers_decode_utf8(self, guard, repo, monkeypatch):
        monkeypatch.setattr(subprocess, "run", self._fake_run("origin/main\n".encode()))
        assert guard._origin_head_branch(repo) == "main"

    def test_push_gates_refuse_when_the_base_is_not_utf8(self, guard, repo, monkeypatch):
        from agentic_pipeline import guard_adapter

        (repo / "scripts").mkdir(exist_ok=True)
        runner = repo / guard_adapter.RUN_GATE
        runner.parent.mkdir(parents=True, exist_ok=True)
        runner.write_text("", encoding="utf-8")
        _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
             "--allow-empty", "-m", "x")
        monkeypatch.setattr(guard, "_pr_base_branch", lambda _r: (_ for _ in ()).throw(
            guard.PushBaseDecodeError("gh printed a base name that is not UTF-8")))
        calls: list[list[str]] = []
        real_run = subprocess.run

        def spy(argv, *args, **kwargs):
            calls.append(list(argv))
            return real_run(argv, *args, **kwargs)

        monkeypatch.setattr(subprocess, "run", spy)
        out = guard_adapter._push_gate_failures(str(repo), "master", [])
        assert len(out) == 1 and "refused" in out[0] and "not UTF-8" in out[0]
        assert not any(c[:2] == ["git", "fetch"] for c in calls)


class TestKillSwitchAndFailClosed:
    @pytest.mark.parametrize(
        "tool_name,args",
        [
            ("terminal", {"command": "git push origin main"}),
            ("terminal", {"command": "drop database skafferi"}),
            (
                "kanban_complete",
                {"metadata": {"pr": 7, "head_sha": HEAD_SHA, "contract": CONTRACT}},
            ),
        ],
    )
    def test_kill_switch_allows_every_rule(self, guard, monkeypatch, tool_name, args):
        monkeypatch.setenv("PIPELINE_GUARD_DISABLE", "1")
        assert guard._on_pre_tool_call(tool_name=tool_name, args=args) is None

    @pytest.mark.parametrize(
        "rule",
        ["_check_workspace_escape", "_check_stated_evidence"],
    )
    def test_kill_switch_allows_new_rules(self, guard, monkeypatch, rule, tmp_path):
        inside = tmp_path / "workspace"
        inside.mkdir()
        monkeypatch.setenv("HERMES_KANBAN_WORKSPACE", str(inside))  # g0:allow:secrets t_f213080e
        monkeypatch.setenv("HERMES_KANBAN_TASK", "task-code")
        if rule == "_check_workspace_escape":
            (inside / ".git").mkdir()
            tool, args = "terminal", {"command": "git -C ../elsewhere status"}
        else:
            tool, args = "kanban_complete", {"summary": "", "metadata": {}}
        monkeypatch.setenv("PIPELINE_GUARD_DISABLE", "1")  # g0:allow:secrets t_f213080e
        assert guard._on_pre_tool_call(tool_name=tool, args=args) is None

    @pytest.mark.parametrize("rule", ["_check_workspace_escape", "_check_stated_evidence"])
    def test_new_rules_fail_closed_on_an_internal_error(self, guard, monkeypatch, rule, tmp_path):
        (tmp_path / ".git").mkdir()
        monkeypatch.setenv("HERMES_KANBAN_TASK", "task-code")
        monkeypatch.setenv("HERMES_KANBAN_WORKSPACE", str(tmp_path))  # g0:allow:secrets t_f213080e

        def explode(*_args, **_kwargs):
            raise RuntimeError("boom")

        monkeypatch.setattr(guard, rule, explode)
        tool = "terminal" if rule == "_check_workspace_escape" else "kanban_complete"
        assert guard._on_pre_tool_call(tool_name=tool, args={"command": "git status"}) == {
            "action": "block",
            "message": "pipeline-guard internal error (fail-closed)",
        }

    def test_rule_exception_returns_legible_fail_closed_block(self, guard, monkeypatch):
        def explode(_command):
            raise RuntimeError("boom")

        monkeypatch.setattr(guard, "_check_default_branch_push", explode)
        result = guard._on_pre_tool_call(
            tool_name="terminal", args={"command": "git push origin main"}
        )
        assert result == {
            "action": "block",
            "message": "pipeline-guard internal error (fail-closed)",
        }
