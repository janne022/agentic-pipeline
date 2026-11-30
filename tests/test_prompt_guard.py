"""prompt_guard: the UserPromptSubmit hook blocks pasted credentials (#314).

Fixtures are assembled at runtime so no secret-shaped literal sits in the diff.
"""

from __future__ import annotations

import io
import json
import time

import pytest

from agentic_pipeline import prompt_guard

BODY = "aB3dE5gH7jK9" + "mN1pQ3sT5vW7yZ"  # 26 chars, high variety
TAIL = "0123456789" + "Qx7Lm2Pz9R"


def _run(monkeypatch, capsys, stdin: str):
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    code = prompt_guard.main()
    cap = capsys.readouterr()
    return code, cap.out, cap.err


def _prompt(text: str) -> str:
    return json.dumps({"prompt": text})


CASES = {
    "private-key": "-----" + "BEGIN RSA PRIVATE " + "KEY-----",
    "aws-key": "AK" + "IA" + "ABCDEFGHIJKLMNOP",
    "github-token": "gh" + "p_" + BODY + TAIL,
    "provider-key": "s" + "k-" + BODY,
    "slack-token": "xo" + "xb-" + "12345678" + "90-abcdefghij",
    "jwt": "ey" + "JhbGciOiJIUzI1NiJ9." + "ey" + "JzdWIiOiIxMjM0NTY3ODkwIn0." + "abcdEFGH1234ijkl",
    "api-key": "api_key = '" + BODY + "'",
    "high-entropy": "use \"" + BODY + "\" for the cms",
}


@pytest.mark.parametrize("detector", sorted(CASES))
def test_each_detector_blocks_and_never_leaks(monkeypatch, capsys, detector):
    text = f"please call the API with {CASES[detector]} thanks"
    code, out, err = _run(monkeypatch, capsys, _prompt(text))
    assert code == 0
    decision = json.loads(out)
    assert decision["decision"] == "block"
    assert decision["hookSpecificOutput"] == {
        "hookEventName": "UserPromptSubmit",
        "suppress" + "OriginalPrompt": True,
    }
    assert CASES[detector] not in out
    reason = decision["reason"]
    assert detector in reason
    assert ".env" in reason and "environment variable" in reason
    for secret in (CASES[detector], BODY, "aB3dE5gH7jK9"):
        assert secret not in reason
    assert "…" in reason


@pytest.mark.parametrize(
    "text",
    [
        "Please refactor the guard module and add tests for the failure path.",
        "see https://github.com/janne022/agentic-pipeline/pull/314 for context",
        "https://example.com/docs?page=2&q=token",
        "commit " + "a1b2c3d4e5" * 4 + " broke it",
        "id 123e4567-e89b-12d3-a456-426614174000 is the run",
        "set the token in an env var, password = '<your-password>'",
    ],
)
def test_ordinary_prompts_pass(monkeypatch, capsys, text):
    code, out, err = _run(monkeypatch, capsys, _prompt(text))
    assert (code, out) == (0, "")


def test_allow_marker_first_line_passes(monkeypatch, capsys):
    text = "#allow-secret\n" + CASES["provider-key"]
    assert _run(monkeypatch, capsys, _prompt(text))[:2] == (0, "")


def test_allow_marker_not_first_line_does_not_pass(monkeypatch, capsys):
    text = "hello\n#allow-secret\n" + CASES["provider-key"]
    code, out, _ = _run(monkeypatch, capsys, _prompt(text))
    assert json.loads(out)["decision"] == "block"


def test_allow_marker_must_be_exact(monkeypatch, capsys):
    text = "#allow-secret please\n" + CASES["provider-key"]
    _, out, _ = _run(monkeypatch, capsys, _prompt(text))
    assert json.loads(out)["decision"] == "block"


@pytest.mark.parametrize("stdin", ["not json{", "", json.dumps({"prompt": 5})])
def test_internal_error_fails_open_with_warning(monkeypatch, capsys, stdin):
    code, out, err = _run(monkeypatch, capsys, stdin)
    assert code == 0 and out == ""
    assert err.startswith("apipe-prompt-guard:") and len(err.strip().splitlines()) == 1


def test_large_prompt_is_fast(monkeypatch, capsys):
    text = ("ordinary words about the pipeline and its gates. " * 21 + "\n") * 1000
    assert len(text) > 1_000_000
    start = time.monotonic()
    code, out, _ = _run(monkeypatch, capsys, _prompt(text))
    assert (code, out) == (0, "")
    assert time.monotonic() - start < 5


PREFIXED = {
    "provider-key": "sk-",
    "github-token": "ghp_",
    "slack-token": "xoxb-",
    "aws-key": "AKIA",
    "jwt": "eyJ",
}


@pytest.mark.parametrize("detector", sorted(PREFIXED))
def test_known_prefix_detectors_show_only_prefix_and_length(monkeypatch, capsys, detector):
    value = CASES[detector]
    _, out, _ = _run(monkeypatch, capsys, _prompt(f"here: {value}"))
    reason = json.loads(out)["reason"]
    assert f"{PREFIXED[detector]}\u2026({len(value)} chars)" in reason
    assert value[len(PREFIXED[detector]) : len(PREFIXED[detector]) + 4] not in reason


@pytest.mark.parametrize("detector", ["api-key", "high-entropy"])
def test_other_detectors_show_no_characters_of_the_value(monkeypatch, capsys, detector):
    _, out, _ = _run(monkeypatch, capsys, _prompt(f"x {CASES[detector]}"))
    reason = json.loads(out)["reason"]
    assert f"\u2026({len(BODY)} chars)" in reason
    assert BODY[:4] not in reason


def test_short_quoted_credential_is_fully_hidden(monkeypatch, capsys):
    _, out, _ = _run(monkeypatch, capsys, _prompt("pass" + "word = '" + "abcd" + "1234'"))
    reason = json.loads(out)["reason"]
    assert "abcd" not in reason and "\u2026(8 chars)" in reason


def test_reason_states_exact_first_line_escape_hatch(monkeypatch, capsys):
    _, out, _ = _run(monkeypatch, capsys, _prompt(CASES["provider-key"]))
    assert "exact first line" in json.loads(out)["reason"]
    assert "#allow-secret" in json.loads(out)["reason"]
