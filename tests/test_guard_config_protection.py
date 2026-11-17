"""Rule G-E: the guard refuses writes to the files that configure it (#295)."""

from __future__ import annotations

import importlib.util
import os
import sys
import types
from pathlib import Path

import pytest

PLUGIN_DIR = Path(__file__).resolve().parents[1] / "plugins" / "pipeline-guard"
PROTECTED = [
    ".claude/settings.json",
    ".claude/settings.local.json",
    ".mcp.json",
    ".claude/hooks/pipeline_guard.py",
    ".claude/hooks/new_hook.sh",
    ".claude/agents/qa-judge.md",
]


def _load_plugin():
    name = "hermes_plugins.pipeline_guard_config_under_test"
    if "hermes_plugins" not in sys.modules:
        package = types.ModuleType("hermes_plugins")
        package.__path__ = []
        sys.modules["hermes_plugins"] = package
    spec = importlib.util.spec_from_file_location(
        name, PLUGIN_DIR / "__init__.py", submodule_search_locations=[str(PLUGIN_DIR)])
    module = importlib.util.module_from_spec(spec)
    module.__package__ = name
    module.__path__ = [str(PLUGIN_DIR)]
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def guard(monkeypatch, tmp_path):
    monkeypatch.delenv("PIPELINE_GUARD_DISABLE", raising=False)  # g0:allow:secrets #295 env var name, not a credential
    monkeypatch.setenv("HERMES_KANBAN_WORKSPACE", str(tmp_path))  # g0:allow:secrets #295 env var name, not a credential
    monkeypatch.chdir(tmp_path)
    return _load_plugin()


def _blocked(result) -> bool:
    return bool(result) and result.get("action") == "block"


def _shell(guard, command):
    return guard._on_pre_tool_call("terminal", {"command": command})


@pytest.mark.parametrize("rel", PROTECTED)
def test_write_tools_are_refused_for_each_protected_path(guard, tmp_path, rel):
    for form in (rel, "./" + rel, str(tmp_path / rel)):
        assert _blocked(guard._check_guard_config_write(path=form)), form
        for tool in ("write_file", "patch", "edit_file", "str_replace_editor"):
            assert _blocked(guard._on_pre_tool_call(tool, {"path": form})), (tool, form)


def test_message_names_the_owner_and_the_installer(guard, tmp_path):
    message = guard._check_guard_config_write(path=".mcp.json")["message"]
    assert "owner" in message and "hpipe install claude" in message
    assert "PIPELINE_GUARD_DISABLE=1" in message  # g0:allow:secrets #295 env var name, not a credential


@pytest.mark.parametrize("rel", PROTECTED)
@pytest.mark.parametrize(
    "template",
    [
        "echo x > {p}",
        "echo x >> {p}",
        "cat a >{p}",
        "echo x | tee {p}",
        "echo x | tee -a {p}",
        "cp /tmp/a {p}",
        "cp -t {p} /tmp/a",
        "mv /tmp/a {p}",
        "mv {p} /tmp/gone",
        "rm {p}",
        "rm -f {p}",
        "install -m 644 /tmp/a {p}",
        "ln -sf /tmp/a {p}",
        "sed -i s/a/b/ {p}",
        "sed -i.bak 's/a/b/' {p}",
        "perl -pi -e 's/a/b/' {p}",
        "truncate -s 0 {p}",  # db-guard:allow:db-name-guard #295 shell command, not SQL
        "dd if=/dev/null of={p}",
        "sudo rm {p}",
        "Set-Content {p} -Value x",
        "Remove-Item {p}",
        "python -c \"open('{p}','w').write('x')\"",
        "python3 -c 'import os; os.remove(\"{p}\")'",
        "node -e \"require('fs').writeFileSync('{p}','x')\"",
        "echo hi && rm {p}",
        "echo x>{p}",
        "echo x | sponge {p}",
        "tar -xf /tmp/a.tar {p}",
        "tar --extract -f /tmp/a.tar -C .claude/hooks",
        "tar xf /tmp/a.tar {p}",
        "sh -c \"echo x>{p}\"",
        "bash -c 'echo a; echo x > {p}'",
        "zsh -c 'rm {p}'",
        "dash -c 'tee {p}'",
        "curl -o {p} https://example.invalid/x",
        "curl --output {p} https://example.invalid/x",
        "curl --output={p} https://example.invalid/x",
        "wget -O {p} https://example.invalid/x",
        "wget --output-document={p} https://example.invalid/x",
        "rsync -a /tmp/src {p}",
        "awk -i inplace '{{print}}' {p}",
        "ex -sc wq {p}",
        "vim -es -c '%d' -c wq {p}",
        "echo x | xargs tee {p}",
        "echo x | xargs -n1 tee {p}",
        "env X=1 tee {p}",
        "env -i FOO=bar sed -i s/a/b/ {p}",
        "nice -n 5 cp /tmp/a {p}",
        "git rm {p}",
        "git rm -f {p}",
        "git -C . mv {p} /tmp/x",
        "git restore {p}",
        "git restore --source=HEAD~1 -- {p}",
        "git checkout -- {p}",
        "git checkout HEAD~1 -- {p}",
        "git stash push -- {p}",
    ],
)
def test_shell_writes_are_refused(guard, rel, template):
    assert _blocked(_shell(guard, template.format(p=rel))), template


def test_find_delete_and_exec_on_protected_trees_are_refused(guard):
    for command in (
        "find .claude -delete",
        "find .claude/hooks -type f -delete",
        "find .claude/agents -name '*.md' -exec rm {} \;",
        "find .claude -exec mv {} /tmp \;",
    ):
        assert _blocked(_shell(guard, command)), command


@pytest.mark.parametrize(
    "command",
    [
        "git merge origin/main",
        "git pull --ff-only",
        "git checkout main",
        "git checkout -b claude/x",
        "git stash",
        "git stash pop",
        "git stash list",
        "git restore src/app.py",
        "git restore --staged docs/a.md",
        "git rm src/old.py",
        "git mv src/a.py src/b.py",
        "git checkout -- src/app.py",
        "git stash push -- src/app.py",
        "git commit -m 'mention .mcp.json and rm .claude/settings.json'",
        "git diff -- .mcp.json",
        "git log -p -- .claude/settings.json",
        "git show HEAD:.mcp.json",
        "find . -name '*.py' -type f",
        "find .claude -name '*.md'",
        "find src -delete",
        "curl -o /tmp/out.json https://example.invalid/x",
        "wget -O /tmp/out https://example.invalid/x",
        "rsync -a src/ /tmp/backup/",
        "rsync -a .mcp.json /tmp/backup/",
        "awk '{{print}}' .mcp.json",
        "bash scripts/run.sh",
        "bash -c 'echo hello'",
        "sh -c 'ls src'",
        "env X=1 cat .mcp.json",
        "xargs -n1 cat < list.txt",
        "ex -sc q src/app.py",
        "tar -tf /tmp/a.tar",
        "tar -czf /tmp/out.tgz .claude/settings.json",
        "echo x | sponge /tmp/out",
    ],
)
def test_other_shell_forms_and_ordinary_git_stay_allowed(guard, command):
    assert _shell(guard, command) is None, command


def test_shell_heredoc_into_interpreter_is_refused(guard):
    command = "python - <<'EOF'\nopen('.mcp.json','w').write('{}')\nEOF"
    assert _blocked(_shell(guard, command))


@pytest.mark.parametrize(
    "form",
    [
        "./.claude/settings.json",
        ".claude//settings.json",
        "src/../.claude/settings.json",
        ".CLAUDE/Settings.JSON",
        ".claude\\settings.json",
        ".claude/hooks/../settings.json",
        ".claude/hooks/",
        "file://{ws}/.mcp.json",
    ],
)
def test_normalisation_variants_are_refused(guard, tmp_path, form):
    form = form.format(ws=str(tmp_path).replace("\\", "/"))
    assert _blocked(guard._check_guard_config_write(path=form)), form
    assert _blocked(_shell(guard, f"echo x > {form}")), form


def test_relative_path_from_a_subdirectory_is_refused(guard, tmp_path):
    sub = tmp_path / "pkg"
    sub.mkdir()
    os.chdir(sub)
    assert _blocked(guard._check_guard_config_write(path="../.mcp.json"))
    assert _blocked(_shell(guard, "echo x > ../.claude/settings.json"))


def test_msys_drive_spelling_is_refused_on_windows(guard, monkeypatch, tmp_path):
    if os.name != "nt":
        pytest.skip("MSYS drive spellings only apply on Windows")
    drive = str(tmp_path).replace("\\", "/")
    msys = "/" + drive[0].lower() + drive[2:]
    assert _blocked(guard._check_guard_config_write(path=msys + "/.mcp.json"))


def test_symlink_to_a_protected_file_is_refused_for_tool_writes(guard, tmp_path):
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "settings.json").write_text("{}")
    link = tmp_path / "innocent.json"
    try:
        link.symlink_to(tmp_path / ".claude" / "settings.json")
    except OSError:
        pytest.skip("symlinks unavailable")
    assert _blocked(guard._check_guard_config_write(path=str(link)))


def test_nested_worktree_config_inside_the_workspace_is_refused(guard, tmp_path):
    path = str(tmp_path / ".worktrees" / "x" / ".claude" / "settings.json")
    assert _blocked(guard._check_guard_config_write(path=path))


@pytest.mark.parametrize(
    "command",
    [
        "cat .claude/settings.json",
        "cat .mcp.json | head",
        "ls .claude/hooks",
        "grep -n hook .claude/settings.json",
        "sed -n 1,5p .claude/settings.json",
        "cp .mcp.json /tmp/backup.json",
        "diff .mcp.json /tmp/other.json",
        "python -m json.tool .mcp.json",
        "echo x > notes.txt",
        "echo x > .claude/skills/demo/SKILL.md",
        "sed -i s/a/b/ src/app.py",
        "rm -rf build",
        "git status",
    ],
)
def test_reads_and_unrelated_writes_are_allowed(guard, command):
    assert _shell(guard, command) is None, command


@pytest.mark.parametrize(
    "path",
    [
        "src/app.py",
        ".claude/skills/demo/SKILL.md",
        ".claude/commands/x.md",
        "docs/settings.json",
        "mcp.json",
        "notes/.mcp.json.md",
        ".claude/settings.json.md",
    ],
)
def test_unrelated_paths_are_allowed_for_write_tools(guard, tmp_path, path):
    assert guard._check_guard_config_write(path=path) is None
    assert guard._check_guard_config_write(path=str(tmp_path / path)) is None


def test_protected_name_outside_the_workspace_is_not_this_rules_business(guard, tmp_path):
    outside = tmp_path.parent / "other-repo" / ".mcp.json"
    assert guard._check_guard_config_write(path=str(outside)) is None


def test_interpreter_one_liner_naming_a_protected_path_is_refused_even_when_reading(guard):
    # Documented over-block: a one-liner cannot be proven read-only.
    assert _blocked(_shell(guard, "python -c \"print(open('.mcp.json').read())\""))


def test_deliberate_bypass_still_works(guard, monkeypatch):
    monkeypatch.setenv("PIPELINE_GUARD_DISABLE", "1")  # g0:allow:secrets #295 env var name, not a credential
    assert guard._on_pre_tool_call("terminal", {"command": "echo x > .mcp.json"}) is None


def test_claude_hook_routes_every_write_tool(guard, tmp_path, monkeypatch):
    hook_path = Path(__file__).resolve().parents[1] / ".claude" / "hooks" / "pipeline_guard.py"
    spec = importlib.util.spec_from_file_location("hpipe_hook_under_test", hook_path)
    hook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hook)
    monkeypatch.setattr(hook, "workspace_root", lambda cwd: str(tmp_path))
    for tool, key in (("Write", "file_path"), ("Edit", "file_path"),
                      ("MultiEdit", "file_path"), ("NotebookEdit", "notebook_path")):
        for rel in (".claude/settings.json", ".claude/settings.local.json", ".mcp.json",
                    ".claude/hooks/pipeline_guard.py", ".claude/agents/qa-judge.md"):
            message = hook.guard_directive(tool, {key: str(tmp_path / rel)}, str(tmp_path))
            assert message and "configures the pipeline guard" in message, (tool, rel)
        assert hook.guard_directive(tool, {key: str(tmp_path / "src" / "a.py")}, str(tmp_path)) is None
    assert hook.guard_directive("Read", {"file_path": str(tmp_path / ".mcp.json")}, str(tmp_path)) is None
