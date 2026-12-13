"""The worker prompt rendered from the package of the real Controller and an approved contract (#664).

A hand-built package (tests/test_belt_worker_prompt.py) hid #663; this one cannot drift from what
``Controller.build_session_package`` returns.
"""
from __future__ import annotations

import pytest

from agentic_pipeline.belt_prompt import worker_prompt
from test_belt_real_e2e import FID, _rig
from test_verify_slug_cases import REFUSED, SAVED

pytestmark = pytest.mark.real_spec_verification


def test_prompt_from_a_real_package_states_the_contract_and_one_completion_rule(tmp_path):
    _, ctrl, _ = _rig(tmp_path)
    package = ctrl.build_session_package(FID, "M1")
    text = worker_prompt(package)
    contract = package["contract"]
    assert contract["requirements"], "the real package carries the milestone's requirements"
    for req in contract["requirements"]:
        assert req["description"] in text
    assert f"- {SAVED} (layer: unit)" in text
    assert f"- {REFUSED} (layer: integration)" in text
    assert '@pytest.mark.case("<slug>")' in text
    assert package["canonical_worktree"] in text and package["branch"] in text
    assert text.count("Completion requires") == 1
    assert "open PR" in text
    # the package's own rule stays in the package, not in the prompt
    assert "completion_rule" in package
    assert "milestone_done" not in text and "feature_done" not in text
