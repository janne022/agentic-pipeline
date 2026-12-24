"""The spawn rule rests on checked names (#827).

Built-in agent names, the role entries a manifest may add, and the Workflow tool.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from agentic_pipeline import activity_ledger, extensions, guard_hook, role_names
from agentic_pipeline.guard_hook import main_thread_fence

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
SRC = Path(__file__).resolve().parents[1] / "src"

# docs/install-claude.md, "Claude Code's own agent names" says where each comes from.
BUILTIN_NAMES = (
    "general-purpose", "claude", "statusline-setup", "claude-code-guide", "web-fetch",
    "Explore", "Plan", "fork", "output-style-setup", "worker", "workflow-subagent",
)
# Built-ins on the guard's fixed list: allowed with or without a manifest entry.
ON_FIXED_LIST = {"Explore", "Plan", "claude-code-guide", "web-fetch"}

GOOD = "  db-worker:\n    slot: implementer\n    extends: backend-worker\n    description: Migrations.\n"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    top = tmp_path / "repo"
    top.mkdir()
    subprocess.run(["git", "init", "-q", str(top)], check=True)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(top))
    monkeypatch.delenv("PIPELINE_GUARD_DISABLE", raising=False)  # g0:allow:secrets #827 env var name, not a credential
    return top.resolve()


def manifest(repo: Path, text: str | bytes) -> None:
    (repo / ".apipe").mkdir(exist_ok=True)
    (repo / ".apipe" / "pipeline.yaml").write_bytes(
        text.encode("utf-8") if isinstance(text, str) else text)


def spawn(name: str, **extra):
    return {"tool_name": "Agent", "tool_input": {"subagent_type": name, "prompt": "x"}, **extra}


def refused(repo: Path, name: str) -> str:
    message = main_thread_fence(spawn(name))
    assert message and message.startswith("pipeline-guard: the main session may only spawn"), message
    assert activity_ledger.refusal_rule_id(message) == "fence-S"
    return message


# --- built-in names ---------------------------------------------------------


def test_the_list_holds_exactly_the_checked_names():
    assert role_names.CLAUDE_AGENTS == frozenset(BUILTIN_NAMES)


@pytest.mark.parametrize("name", BUILTIN_NAMES)
def test_listing_a_builtin_name_gives_no_permission(repo, name):
    entry = {"slot": "implementer", "extends": "backend-worker", "description": "d"}
    before = main_thread_fence(spawn(name))
    manifest(repo, json.dumps({"roles": {name: entry}}))
    assert not role_names.is_added_role_name(name)
    if name in ON_FIXED_LIST:
        assert before is None and main_thread_fence(spawn(name)) is None
    else:
        assert before is not None
        refused(repo, name)


# --- role entries -----------------------------------------------------------


def test_a_valid_role_is_allowed(repo):
    manifest(repo, "version: 1\nroles:\n" + GOOD)
    assert main_thread_fence(spawn("db-worker")) is None


def test_a_valid_role_with_an_override_of_a_builtin_is_allowed(repo):
    manifest(repo, "roles:\n  designer: {remove: true}\n" + GOOD)
    assert main_thread_fence(spawn("db-worker")) is None


@pytest.mark.parametrize("entry", [
    "{}",
    "{slot: implementer}",
    "{slot: implementer, description: d}",
    "{slot: nothing, extends: backend-worker, description: d}",
    "{slot: implementer, extends: nobody, description: d}",
    "{slot: implementer, extends: backend-worker, description: d, surprise: 1}",
    "{slot: implementer, extends: backend-worker, description: d, body: .apipe/roles/no.md}",
    "{slot: reviewer, extends: backend-worker, description: d}",
    "{slot: implementer, extends: backend-worker, description: d, tools: [Agent]}",
])
def test_an_entry_ext_validate_rejects_is_refused_by_name(repo, entry):
    manifest(repo, f"roles:\n  db-worker: {entry}\n")
    with pytest.raises(extensions.ExtensionError):
        extensions.load(repo)
    assert "roles.db-worker" in refused(repo, "db-worker")


@pytest.mark.parametrize("bad, named", [
    ("  other: {}\n", "roles.other"),
    ("  other:\n", "roles.other"),
    ("  qa-judge: {slot: helper}\n", "roles.qa-judge"),
])
def test_a_valid_role_beside_an_invalid_one_is_refused(repo, bad, named):
    manifest(repo, "roles:\n" + GOOD + bad)
    assert named in refused(repo, "db-worker")


@pytest.mark.parametrize("text, named", [
    ("roles:\n" + GOOD + GOOD, "db-worker"),
    ("roles:\n" + GOOD + '  "db-worker": {}\n', "db-worker"),
    ("roles:\n" + GOOD + "roles:\n" + GOOD, "roles"),
    ("roles:\n" + GOOD + "  x-role: {}\n  x-role: {}\n", "x-role"),
    ("roles:\n" + GOOD + "    slot: implementer\n", "slot"),
], ids=["role-twice", "quoted", "roles-twice", "other-role-twice", "key-in-entry"])
def test_a_duplicate_key_is_refused_by_name(repo, text, named):
    manifest(repo, text)
    message = refused(repo, "db-worker")
    assert "duplicate key" in message and repr(named) in message


def test_a_duplicate_key_outside_roles_does_not_drop_the_roles(repo):
    manifest(repo, "version: 1\nversion: 1\nroles:\n" + GOOD)
    assert main_thread_fence(spawn("db-worker")) is None


def test_an_error_outside_roles_does_not_drop_the_roles(repo):
    manifest(repo, "nonsense: 1\nroles:\n" + GOOD)
    assert main_thread_fence(spawn("db-worker")) is None


@pytest.mark.parametrize("content", ["roles: [db-worker\n", b"roles:\n# \xff\n"],
                         ids=["bad-yaml", "bad-encoding"])
def test_an_unreadable_manifest_allows_no_added_role(repo, content):
    manifest(repo, content)
    refused(repo, "db-worker")


@pytest.mark.parametrize("failure", [ImportError("no yaml"), TypeError("boom")])
def test_a_validation_that_cannot_run_allows_no_added_role(repo, monkeypatch, failure):
    manifest(repo, "roles:\n" + GOOD)

    def fail(*_args):
        raise failure

    monkeypatch.setattr(extensions, "load", fail)
    assert "could not validate" in refused(repo, "db-worker")


def test_an_extensions_import_that_fails_blocks(repo, monkeypatch):
    manifest(repo, "roles:\n" + GOOD)
    import agentic_pipeline

    monkeypatch.delattr(agentic_pipeline, "extensions", raising=False)
    monkeypatch.setitem(sys.modules, "agentic_pipeline.extensions", None)
    refused(repo, "db-worker")


def test_validation_is_not_imported_for_a_fixed_role(repo):
    manifest(repo, "roles:\n" + GOOD)
    code = ("import sys\nfrom agentic_pipeline import guard_hook\n"
            "assert guard_hook.main_thread_fence({'tool_name': 'Agent', "
            "'tool_input': {'subagent_type': 'qa-judge'}}) is None\n"
            "print('agentic_pipeline.extensions' in sys.modules)")
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         check=True, env=env)
    assert out.stdout.strip() == "False"


@pytest.mark.parametrize("name", sorted(guard_hook.ALLOWED_SPAWNS) + ["impeccable-manual-edit-applier"])
def test_fixed_names_stay_allowed_beside_a_broken_manifest(repo, name):
    manifest(repo, "roles:\n  other: {}\n  other: {}\n")
    assert main_thread_fence(spawn(name)) is None


# --- Workflow ---------------------------------------------------------------

SCRIPT = ("export const meta = { name: 'audit', description: 'Audit' }\n"
          "return await agent('Fix it', { agentType: 'general-purpose' })\n")


def workflow(tool_input, **extra):
    """A PreToolUse payload as code.claude.com/docs/en/hooks shapes it."""
    return {"session_id": "abc123", "transcript_path": "/x/abc123.jsonl",
            "permission_mode": "default", "hook_event_name": "PreToolUse",
            "tool_name": "Workflow", "tool_input": tool_input, "tool_use_id": "toolu_01", **extra}


@pytest.mark.parametrize("tool_input", [
    {"script": SCRIPT},
    {"script": "export const meta = {name: 'a', description: 'b'}\nreturn await agent('x')\n"},
    {"script": SCRIPT.replace("general-purpose", "backend-worker")},
    {"name": "deep-research", "args": "question"},
    {"scriptPath": "/tmp/audit.js", "resumeFromRunId": "wf_1"},
    {},
], ids=["script", "default-agent", "listed-type", "by-name", "by-path", "empty"])
def test_a_main_session_workflow_is_refused(repo, tool_input):
    message = main_thread_fence(workflow(tool_input, cwd=str(repo)))
    assert message and "Workflow" in message and "Agent tool" in message
    assert activity_ledger.refusal_rule_id(message) == "fence-S"


def test_a_worker_role_main_session_workflow_is_refused(repo):
    assert main_thread_fence(workflow({"script": SCRIPT}, agent_type="backend-worker"))


def test_a_subagent_workflow_and_the_opt_out_pass(repo):
    assert main_thread_fence(workflow({"script": SCRIPT}, agent_id="a1")) is None
    manifest(repo, "claude: {main_thread_writes: allow}\n")
    assert main_thread_fence(workflow({"script": SCRIPT})) is None


def test_the_hook_process_refuses_a_workflow_call_and_an_invalid_role(repo):
    manifest(repo, "roles:\n  db-worker: {}\n")
    env = {k: v for k, v in os.environ.items() if k != "PIPELINE_GUARD_DISABLE"}  # g0:allow:secrets #827 env var name, not a credential
    env.update(PYTHONPATH=str(SRC), CLAUDE_PROJECT_DIR=str(repo))
    for payload, expected in ((workflow({"script": SCRIPT}), "Workflow"),
                              (spawn("db-worker"), "roles.db-worker")):
        result = subprocess.run(
            [sys.executable, "-P", "-m", "agentic_pipeline.guard_hook"], input=json.dumps(payload),
            text=True, capture_output=True, cwd=repo, env=env, timeout=120)
        assert result.returncode == 2, result.stderr
        assert expected in result.stderr
