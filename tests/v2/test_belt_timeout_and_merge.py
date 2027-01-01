"""#841 with #829: a verification timeout stop and the auto merge of ``apipe run``.

The Belt, the Controller, ``submit_release`` and ``ClaudeMerge`` are real, GitHub is the fake of
``test_belt_auto_merge``. Nothing is merged anywhere.
"""
from __future__ import annotations

import json
import shlex
import subprocess
import sys

import pytest

from agentic_pipeline import belt_claude, mergeauth
from test_belt_auto_merge import (FID, ON, CreatingRemote, _apipe, _merged, _resolve_stop, _rig, _root, _timeout,
                                  approved_run, station)  # noqa: F401  (fixtures)
from test_belt_full_suite import SUITE

pytestmark = [pytest.mark.real_spec_verification,
              pytest.mark.skipif(not sys.platform.startswith("linux"), reason="needs the process supervisor")]


def _mark(tmp_path, head: str, contract) -> None:
    """A timeout mark in the belt's state file, as an earlier run leaves it."""
    path = tmp_path / "belt" / f"{FID}.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    state["timed_out"] = {"M1": {"head": head, "contract": contract, "seconds": 1}}
    path.write_text(json.dumps(state), encoding="utf-8")


def _marks(tmp_path) -> dict:
    return json.loads((tmp_path / "belt" / f"{FID}.json").read_text(encoding="utf-8")).get("timed_out") or {}


@pytest.mark.parametrize("no_merge", [(), ("--no-merge",)])
def test_a_timeout_stop_reaches_no_decision_suite_or_merge(tmp_path, monkeypatch, capsys, no_merge):
    _, ctrl, run = _rig(tmp_path)
    github = CreatingRemote(monkeypatch, run.implementer.worktree)
    ctrl.root = _root(tmp_path, SUITE)
    real_plan = run.verifier.plan
    run.verifier.plan = lambda *a: dict(real_plan(*a),
                                        command_argv=[sys.executable, "-c", "import time; time.sleep(60)"])
    ctrl._verification_timeout = 1
    reached = []
    with monkeypatch.context() as spies:
        spies.setattr(belt_claude.ClaudeMerge, "decide", lambda *a, **k: reached.append("decide"))
        spies.setattr(mergeauth, "full_suite_evidence", lambda *a: reached.append("suite"))
        spies.setattr(mergeauth, "dispatch_workflow", lambda *a: reached.append("dispatch"))
        spies.setattr(ctrl, "submit_release", lambda *a, **k: reached.append("submit_release"))
        ports = (run.implementer, run.verifier, run.ci, run.qa)
        code, out, _ = _apipe(tmp_path, spies, capsys, ctrl, ports, *no_merge)
    assert code == 1 and out["decision"]["evidence"]["stop"] == "verification_timeout", out
    assert reached == [] and github.merges == []
    assert shlex.split(out["decision"]["evidence"]["resume"]) == [
        "apipe", "run", "--feature", FID, "--db", str((tmp_path / "c.db").resolve()), "--json", *no_merge,
        "--verification-timeout", "2"]

    run.verifier.plan, ctrl._verification_timeout = real_plan, 300
    ctrl.root = _root(tmp_path, ON)
    code, out, _ = _apipe(tmp_path, monkeypatch, capsys, ctrl, ports, *no_merge)
    assert code == 0 and out["outcome"] == ("merge_decision" if no_merge else "merged"), out
    assert len(github.merges) == (0 if no_merge else 1) and _marks(tmp_path) == {}


def test_a_mark_of_an_earlier_head_does_not_disturb_a_merge(station, tmp_path):  # noqa: F811
    s = station()
    _mark(tmp_path, "0" * 40, s.ctrl.get_feature(FID)["contract_sha256"])
    code, out, _ = s.run()
    _merged(s, code, out)
    assert len(s.github.merges) == 1 and _marks(tmp_path) == {}


def test_a_gh_timeout_of_the_merge_is_not_a_verification_timeout(station, tmp_path):  # noqa: F811
    """Also with a mark on the head being merged."""
    s = station()
    _mark(tmp_path, s.head, s.ctrl.get_feature(FID)["contract_sha256"])
    s.github.on_merge = _timeout
    code, out, _ = s.run()
    _resolve_stop(s, code, out)
    assert out["decision"]["evidence"].get("stop") != "verification_timeout", out


@pytest.mark.parametrize("step", ["decide", "submit_release"])
def test_a_timeout_raised_by_the_merge_step_is_left_as_it_is(station, tmp_path, monkeypatch, step):  # noqa: F811
    s = station()
    _mark(tmp_path, s.head, s.ctrl.get_feature(FID)["contract_sha256"])
    before = _marks(tmp_path)

    def raise_timeout(*a, **k):
        raise subprocess.TimeoutExpired(["gh", "pr", "view"], 60)

    monkeypatch.setattr(belt_claude.ClaudeMerge if step == "decide" else s.ctrl, step, raise_timeout)
    with pytest.raises(subprocess.TimeoutExpired):
        s.run()
    assert _marks(tmp_path) == before and s.github.merges == [] and s.state == "QA_APPROVED"
