import json

import pytest

from agentic_pipeline import capabilities
from agentic_pipeline.harness_inventory import HARNESSES

FAKE_INV = lambda: [{"harness": h, "status": "available", "version": "1.2.3"} for h in HARNESSES]  # noqa: E731

TABLE = """### Per-harness capability table

| Harness | Run | Cancel |
| --- | --- | --- |
| `codex` | supported ([t](../tests/x.py)) | unverified |
| `opencode` | supported no link | unsupported: nope |
| `claude` | unverified (no run) | UNVERIFIED |

## Next
"""


def _doc(tmp_path, text=TABLE):
    p = tmp_path / "doc.md"
    p.write_text(text, encoding="utf-8")
    return p


def test_unverified_never_reported_supported(tmp_path):
    data = capabilities.report(_doc(tmp_path), FAKE_INV)
    by = {h["harness"]: h["capabilities"] for h in data["harnesses"]}
    assert by["codex"]["Run"]["state"] == "supported"
    assert by["codex"]["Cancel"]["state"] == "unverified"
    assert by["opencode"]["Run"]["state"] == "unverified"  # no evidence link
    assert by["opencode"]["Cancel"]["state"] == "unsupported"
    assert all(c["state"] == "unverified" for c in by["claude"].values())


def test_real_doc_unverified_cells_stay_unverified():
    data = capabilities.report(inventory_fn=FAKE_INV)
    text = capabilities.DOC.read_text(encoding="utf-8")
    claude_row = next(l for l in text.splitlines() if l.startswith("| `claude`"))
    claude = next(h for h in data["harnesses"] if h["harness"] == "claude")
    assert claude["capabilities"], "table must be parsed"
    for cap, cell in zip(claude["capabilities"].values(), capabilities._cells(claude_row)[1:]):
        if cell.startswith("unverified"):
            assert cap["state"] == "unverified"


def test_missing_doc_fails_closed(tmp_path):
    data = capabilities.report(tmp_path / "absent.md", FAKE_INV)
    assert data["source_readable"] is False
    assert [h["harness"] for h in data["harnesses"]] == list(HARNESSES)


def test_harness_without_row_is_unverified(tmp_path):
    doc = _doc(tmp_path, TABLE.replace("| `claude` | unverified (no run) | UNVERIFIED |\n", ""))
    data = capabilities.report(doc, FAKE_INV)
    claude = next(h for h in data["harnesses"] if h["harness"] == "claude")
    assert {c["state"] for c in claude["capabilities"].values()} == {"unverified"}


def test_json_shape(capsys):
    assert capabilities.main(["--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert set(data) == {"source", "source_readable", "harnesses"}
    for h in data["harnesses"]:
        assert set(h) == {"harness", "install_status", "version", "capabilities"}
        for cell in h["capabilities"].values():
            assert cell["state"] in capabilities.STATES


def test_unknown_harness(capsys):
    assert capabilities.main(["--harness", "nope"]) == 2
    assert "unknown harness" in capsys.readouterr().out


def test_known_harness_filter(capsys):
    assert capabilities.main(["--json", "--harness", "claude"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert [h["harness"] for h in data["harnesses"]] == ["claude"]


@pytest.mark.parametrize("cell,state", [
    ("supported ([a](b))", "supported"), ("supported", "unverified"),
    ("unsupported: x", "unsupported"), ("", "unverified"),
])
def test_classify(cell, state):
    assert capabilities.classify(cell) == state
