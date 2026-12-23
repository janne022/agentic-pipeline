"""cli merge-decision / merge-exec: the D-M1 command surface (t_690fe63b)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from agentic_pipeline import gh_run, cli, mergedecide

REPO = "janne022/agentic-pipeline"  # g0:allow:secrets t_690fe63b
HEAD = "5ea89e3" + "0" * 33


class _Res:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _view(payload):
    return _Res(stdout=json.dumps(payload))


def make_script(monkeypatch, mapping):
    def run(argv, **kw):
        text = " ".join(str(a) for a in argv)
        for key, responder in mapping.items():
            if key in text:
                out = responder(argv)
                if isinstance(out, Exception):
                    raise out
                return out
        return _Res(returncode=1, stderr=f"unmatched: {text}")
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(gh_run, "run", run)
    return run


def _stub_all(monkeypatch, *, head=HEAD, verdict=None):
    """Patch decided() by stubbing the seams decide() reads."""
    launch = {}

    def fake_decide(repo, number, **kw):
        launch["repo"] = repo
        launch["number"] = number
        launch["kwargs"] = kw
        return verdict

    monkeypatch.setattr(cli, "_decide", fake_decide)
    return launch


V_OK = mergedecide.Verdict(pr=16, repo=REPO, head_sha=HEAD,
                           decision=mergedecide.NOT_YET,
                           conditions=[
                               mergedecide.Condition(
                                   "a-required-contexts", False,
                                   "no workflow runs at head 5ea89e300000")])
V_OK_DECISION = mergedecide.Verdict(pr=16, repo=REPO, head_sha=HEAD,
                                    decision=mergedecide.MERGEABLE,
                                    conditions=[
                                        mergedecide.Condition(
                                            "a-required-contexts", True,
                                            "unit: success")])


class TestMergeDecisionCli:
    def test_not_yet_prints_verdict_and_exits_1(self, monkeypatch, capsys):
        _stub_all(monkeypatch, verdict=V_OK)
        rc = cli.main(["merge-decision", "--repo", REPO, "--pr", "16"])
        assert rc == 1
        out = capsys.readouterr().out
        assert "not yet" in out
        assert "a-required-contexts" in out
        assert "5ea89e3" in out

    def test_mergeable_prints_verdict_and_exits_0(self, monkeypatch, capsys):
        _stub_all(monkeypatch, verdict=V_OK_DECISION)
        rc = cli.main(["merge-decision", "--repo", REPO, "--pr", "16"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "mergeable" in out

    def test_passes_repo_path_when_given(self, monkeypatch):
        launch = _stub_all(monkeypatch, verdict=V_OK)
        rc = cli.main(["merge-decision", "--repo", REPO, "--pr", "16",
                       "--repo-path", "."])
        assert rc == 1
        assert launch["kwargs"].get("repo_path") is not None


class TestMergeExecCli:
    def test_refuses_on_not_yet(self, monkeypatch, capsys):
        calls = []

        def fake_exec(repo, number, **kw):
            calls.append((repo, number))
            return {"ok": False, "refused": "not yet",
                    "decision": "not yet",
                    "note": "D-M3/D-M4: nothing acts on a not yet verdict"}
        monkeypatch.setattr(cli, "_merge_exec", fake_exec)
        rc = cli.main(["merge-exec", "--repo", REPO, "--pr", "16"])
        assert rc == 3
        out = capsys.readouterr().out
        assert "not yet" in out

    def test_reports_landed_paths_on_success(self, monkeypatch, capsys):
        monkeypatch.setattr(cli, "_merge_exec", lambda repo, number, **kw: {
            "ok": True,
            "decision": "executed",
            "head_sha": HEAD,
            "landed_paths": ["src/agentic_pipeline/mergedecide.py"],
            "land_sha": "a" * 40,
            "pr_state": "MERGED",
        })
        rc = cli.main(["merge-exec", "--repo", REPO, "--pr", "16"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "mergedecide.py" in out
        assert "MERGED" in out
