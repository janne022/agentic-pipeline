"""Rule G-E: a heredoc body that is only data is not a write to guard config (#395)."""

from __future__ import annotations

import pytest

from agentic_pipeline import guard_plugin


@pytest.fixture
def guard(monkeypatch, tmp_path):
    monkeypatch.delenv("PIPELINE_GUARD_DISABLE", raising=False)  # g0:allow:secrets #395 env var name, not a credential
    monkeypatch.setenv("HERMES_KANBAN_WORKSPACE", str(tmp_path))  # g0:allow:secrets #395 env var name, not a credential
    monkeypatch.chdir(tmp_path)
    return guard_plugin


def _blocked(result) -> bool:
    return bool(result) and result.get("action") == "block"


ALLOWED = [
    "cat > /tmp/x/notes.md <<'EOF'\nrun bash .claude/hooks/pipeline_guard.py\nEOF",
    "cat > /tmp/x/notes.md <<EOF\nrun bash .claude/hooks/pipeline_guard.py\nEOF",
    "tee /tmp/x/n.md <<'EOF'\nedit .mcp.json with python\nEOF",
    "cat > /tmp/x <<'EOF'\n$(echo hi > .mcp.json)\nEOF",
    'cat > /tmp/x <<"EOF"\n$(echo hi > .mcp.json)\nEOF',
    "cat > /tmp/x <<'EOF'\n`echo hi > .mcp.json`\nEOF",
    "cat > notes.md <<EOF\nedit .mcp.json later\nEOF",
    "cat <<EOF\n$(date)\nEOF",
    "cat <<EOF\n$((1+1)) .mcp.json\nEOF",
    "cat <<EOF\n$((n * 2)) .mcp.json\nEOF",
]

BLOCKED = [
    "cat > /tmp/x <<EOF\n$(echo hi > .mcp.json)\nEOF",
    "cat > /tmp/x <<EOF\n`echo hi > .mcp.json`\nEOF",
    "cat <<EOF\n$(cp x .claude/settings.json)\nEOF",
    "cat <<EOF\n$( (echo x) > .mcp.json)\nEOF",
    "cat <<EOF\n$((echo x) > .mcp.json)\nEOF",
    "cat <<EOF\n$((echo x)>.mcp.json)\nEOF",
    "cat <<'EOF' | bash\necho x > .claude/settings.json\nEOF",
    "bash <<'EOF'\necho x > .mcp.json\nEOF",
    "python - <<'EOF'\nopen('.claude/settings.json','w')\nEOF",
    "cat > .claude/settings.json <<'EOF'\n{}\nEOF",
    "tee .mcp.json <<'EOF'\n{}\nEOF",
    "cat > /tmp/x <<EOF\n$(bash -c 'echo hi' > .mcp.json)\nEOF",
    "git -c alias.x='!sh' x <<'EOF'\nbash .claude/hooks/x\nEOF",
    "git bisect run python - <<'EOF'\nopen('.mcp.json','w')\nEOF",
    "git submodule foreach python - <<'EOF'\nopen('.mcp.json','w')\nEOF",
    "git rebase -x python HEAD~1 <<'EOF'\nopen('.mcp.json','w')\nEOF",
    "git bisect run bash -s <<'EOF'\ncp x .claude/settings.json\nEOF",
    "gh extension exec python - <<'EOF'\nopen('.mcp.json','w')\nEOF",
    "sort -o .claude/settings.json <<'EOF'\nbash\nEOF",
    "sort --output=.mcp.json <<'EOF'\nbash\nEOF",
    "uniq - .mcp.json <<'EOF'\nbash\nEOF",
    "touch .mcp.json <<'EOF'\nbash\nEOF",
    "cat .mcp.json <<'EOF'\nbash\nEOF",
    "git -cx.y=z foo <<'EOF'\nbash .claude/hooks/x\nEOF",
    "cat <<A <<B > /tmp/x\nbash .claude/hooks/x\nA\nB",
]


@pytest.mark.parametrize("command", ALLOWED)
def test_data_heredoc_naming_guard_config_is_allowed(guard, command):
    assert not _blocked(guard._on_pre_tool_call("terminal", {"command": command})), command


@pytest.mark.parametrize("command", BLOCKED)
def test_heredoc_that_can_execute_or_write_stays_refused(guard, command):
    assert _blocked(guard._on_pre_tool_call("terminal", {"command": command})), command
