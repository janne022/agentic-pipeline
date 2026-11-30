"""`fit_envelope` keeps its byte contract even when the frame alone is too big (#326 / #318).

The last-resort branch drops `caveat` and `errors` once every row is gone. If
what is left (here a very long repo path) is still over `max_bytes`, the
response must still come back within the bound, marked truncated, rather than
silently exceeding it.
"""

from __future__ import annotations

import pytest

from agentic_pipeline.mcp_server import MIN_BYTES, _envelope, _size, fit_envelope


def _big_frame(repo_len: int, *, rows: int = 3, errors: int = 2) -> dict:
    return _envelope(
        "decisions_list",
        "/" + "r" * repo_len,
        [{"key": f"k{i}", "body": "x" * 200} for i in range(rows)],
        {"max_rows": 50, "max_bytes": MIN_BYTES},
        truncated=False,
        cancelled=False,
        omitted={"rows": 0, "bytes": 0},
        caveat="c" * 300,
        errors=[f"docs/decisions/{i}.md: unreadable" for i in range(errors)],
    )


@pytest.mark.parametrize("repo_len", [MIN_BYTES, 4 * MIN_BYTES, 64 * MIN_BYTES])
def test_frame_over_the_bound_is_still_cut_to_max_bytes(repo_len: int) -> None:
    out = fit_envelope(_big_frame(repo_len), MIN_BYTES)

    assert _size(out) <= MIN_BYTES, (
        "fit_envelope returned a response over max_bytes after dropping caveat and errors"
    )
    assert out["truncated"] is True
    assert out["results"] == []


def test_a_frame_that_fits_after_dropping_caveat_is_unchanged_in_shape() -> None:
    # Control: when dropping rows and caveat/errors is enough, the existing
    # behaviour (tool, bounds and results keys present) is kept.
    out = fit_envelope(_big_frame(200), MIN_BYTES)

    assert _size(out) <= MIN_BYTES
    assert out["tool"] == "decisions_list"
    assert "results" in out and "bounds" in out


@pytest.mark.parametrize("max_bytes", [MIN_BYTES, 1500])
@pytest.mark.parametrize("char", ["\x00", "é", "日", "😀", '"', "\\"])
def test_minimal_envelope_holds_the_bound_for_any_tool_and_repo(
    char: str, max_bytes: int
) -> None:
    frame = _big_frame(10)
    frame["tool"] = char * 5000
    frame["repo"] = char * 5000

    out = fit_envelope(frame, max_bytes)

    assert _size(out) <= max_bytes
    assert out["truncated"] is True
