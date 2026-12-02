"""Past-escape fixtures: a gate rejects the excerpt of a real escape (#476).

Source of each fixture: the sidecar `.md` next to it in
tests/fixtures/past_escapes/.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from agentic_pipeline.runner import run_checks  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures" / "past_escapes"
GOOD_SHA = "0123456789abcdef" * 2 + "01234567"
# Fake value with the shape of an AWS access key id; built here so this file
# does not itself trip the secrets gate.
FAKE_SECRET = "".join(["tok", "en = ", '"', "AK", "IA", "IOSFODNN7", "EXAMPLQ", '"'])


def _repo(tmp_path):
    (tmp_path / ".apipe").mkdir()
    (tmp_path / ".apipe" / "pipeline.yaml").write_text("version: 1\nvendored:\n  - skills/imp\n")
    d = tmp_path / "skills" / "imp"
    d.mkdir(parents=True)
    (d / "VENDORED.md").write_text(
        f"source: https://github.com/example/skill\ncommit: {GOOD_SHA}\n"
    )
    return tmp_path


def _secrets(repo, diff):
    code = run_checks(repo, diff=diff, only=["secrets"])
    data = json.loads((repo / ".apipe/artifacts/last-check.json").read_text())
    return code, data["gates"][0]


def _fixture(added):
    text = (FIXTURES / "pr185_vendored_header_forgery.diff").read_text()
    return text.replace("{ADDED}", added)


def test_pr185_header_forged_vendored_path_is_scanned(tmp_path):
    code, g = _secrets(_repo(tmp_path), _fixture(FAKE_SECRET))
    assert code == 1, g
    assert "src/q b/skills/imp/evil.py" in g["violations"][0]
    assert not any("skipped" in n for n in g["notes"])


def test_pr185_corrected_version_passes(tmp_path):
    repo = _repo(tmp_path)
    # Same forged header, line without a credential: nothing to report.
    code, g = _secrets(repo, _fixture("x = 1"))
    assert code == 0, g
    # A genuinely vendored file is still skipped, so the fix did not over-scan.
    vendored = _fixture(FAKE_SECRET).replace("src/q b/skills/imp/evil.py", "skills/imp/a.py")
    code, g = _secrets(repo, vendored)
    assert code == 0, g
    assert any("skipped 1 vendored file(s) under skills/imp" in n for n in g["notes"])
