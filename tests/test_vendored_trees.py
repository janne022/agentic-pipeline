"""Manifest `vendored:` list: reviewed exclusion of third-party trees from the
secrets / g0-laziness / db-guard diff gates, with mandatory provenance."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from agentic_pipeline.manifest import ManifestError, load_validate  # noqa: E402
from agentic_pipeline.runner import run_checks  # noqa: E402
from agentic_pipeline.secrets import JSON_PROPERTY_REASONS, scan_secrets  # noqa: E402
from test_g0_diff import make_diff  # noqa: E402

GOOD_SHA = "0123456789abcdef" * 2 + "01234567"
GOOD_PROV = f"source: https://github.com/example/skill\ncommit: {GOOD_SHA}\n"
GATES = ("secrets", "g0-laziness", "db-guard")

# One violation per gate, each on a single added line.
BAD = {
    "secrets": "token = \"" + "AKIA" + "IOSFODNN7EXAMPLQ\"",
    "g0-laziness": "# TO" + "DO: finish this",
    "db-guard": "TRUN" + "CATE TABLE users;",
}


def _manifest(tmp_path, body):
    p = tmp_path / ".apipe" / "pipeline.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("version: 1\n" + body)
    return p


def _repo(tmp_path, vendored=("skills/imp",), prov=GOOD_PROV):
    lst = "".join(f"  - {v}\n" for v in vendored)
    _manifest(tmp_path, f"vendored:\n{lst}")
    if prov is not None:
        d = tmp_path / "skills" / "imp"
        d.mkdir(parents=True, exist_ok=True)
        (d / "VENDORED.md").write_text(prov)
    return tmp_path


def _gate(repo, name, diff):
    code = run_checks(repo, diff=diff, only=[name])
    data = json.loads((repo / ".apipe/artifacts/last-check.json").read_text())
    return code, data["gates"][0]


class TestManifestVendored:
    def test_absent_is_empty(self, tmp_path):
        assert load_validate(_manifest(tmp_path, "")).vendored == []

    def test_valid_list_normalized(self, tmp_path):
        m = load_validate(_manifest(tmp_path, "vendored:\n  - skills/a\n  - .claude/skills/a/\n"))
        assert m.vendored == ["skills/a", ".claude/skills/a"]

    @pytest.mark.parametrize("entry", [
        "/abs/path", "../up", "skills/../x", "skills/*", "skills/a?b", "skills/[ab]",
        "skills\\a", "C:/x", '""', "'.'",
    ])
    def test_invalid_entries_rejected(self, tmp_path, entry):
        with pytest.raises(ManifestError) as ei:
            load_validate(_manifest(tmp_path, f"vendored:\n  - {entry}\n"))
        assert any("vendored[0]" in e for e in ei.value.errors)

    def test_duplicate_rejected(self, tmp_path):
        with pytest.raises(ManifestError) as ei:
            load_validate(_manifest(tmp_path, "vendored:\n  - skills/a\n  - skills/a/\n"))
        assert any("duplicate" in e for e in ei.value.errors)

    def test_non_list_rejected(self, tmp_path):
        with pytest.raises(ManifestError):
            load_validate(_manifest(tmp_path, "vendored: skills/a\n"))

    def test_non_string_entry_rejected(self, tmp_path):
        with pytest.raises(ManifestError):
            load_validate(_manifest(tmp_path, "vendored:\n  - 5\n"))


@pytest.mark.parametrize("gate", GATES)
class TestGateSkips:
    def test_vendored_skipped_nonvendored_still_flagged(self, tmp_path, gate):
        repo = _repo(tmp_path)
        diff = make_diff([
            ("skills/imp/a.js", [BAD[gate]], []),
            ("src/app.py", [BAD[gate]], []),
        ])
        code, g = _gate(repo, gate, diff)
        assert code == 1
        assert len(g["violations"]) == 1 and "src/app.py" in g["violations"][0]
        assert f"{gate}: skipped 1 vendored file(s) under skills/imp" in g["notes"]

    def test_only_vendored_passes_with_note(self, tmp_path, gate):
        repo = _repo(tmp_path)
        diff = make_diff([("skills/imp/a.js", [BAD[gate]], []),
                          ("skills/imp/b/c.md", [BAD[gate]], [])])
        code, g = _gate(repo, gate, diff)
        assert code == 0, g
        assert f"{gate}: skipped 2 vendored file(s) under skills/imp" in g["notes"]

    def test_vendored_md_itself_is_scanned(self, tmp_path, gate):
        repo = _repo(tmp_path)
        diff = make_diff([("skills/imp/VENDORED.md", [BAD[gate]], [])])
        code, g = _gate(repo, gate, diff)
        assert not any("skipped" in n for n in g["notes"])
        if gate == "g0-laziness":
            # g0 has no rules for .md content; the point is it was not skipped.
            return
        assert code == 1
        assert "skills/imp/VENDORED.md" in g["violations"][0]

    def test_prefix_sharing_sibling_not_skipped(self, tmp_path, gate):
        repo = _repo(tmp_path)
        diff = make_diff([("skills/imp-other/a.js", [BAD[gate]], [])])
        code, g = _gate(repo, gate, diff)
        assert code == 1
        assert "skills/imp-other/a.js" in g["violations"][0]

    @pytest.mark.parametrize("prov,why", [
        (None, "missing"),
        ("just prose\n", "lacks"),
        (f"source: http://insecure.example/x\ncommit: {GOOD_SHA}\n", "source"),
        ("source: https://example.com/x\ncommit: abc123\n", "commit"),
        (f"commit: {GOOD_SHA}\n", "source"),
    ])
    def test_missing_or_malformed_provenance_fails(self, tmp_path, gate, prov, why):
        repo = _repo(tmp_path, prov=prov)
        diff = make_diff([("skills/imp/a.js", ["clean line"], [])])
        code, g = _gate(repo, gate, diff)
        assert code == 1
        assert any("vendored-provenance" in v and why in v for v in g["violations"]), g

    def test_case_insensitive_keys_accepted(self, tmp_path, gate):
        repo = _repo(tmp_path, prov=f"Source: https://x.example/y\nCOMMIT: {GOOD_SHA.upper()}\n")
        code, _ = _gate(repo, gate, make_diff([("skills/imp/a.js", ["x"], [])]))
        assert code == 0

    def test_pure_deletion_needs_no_provenance(self, tmp_path, gate):
        repo = _repo(tmp_path, prov=None)
        diff = (
            "diff --git a/skills/imp/a.js b/skills/imp/a.js\n"
            "deleted file mode 100644\n--- a/skills/imp/a.js\n+++ /dev/null\n"
            "@@ -1 +0,0 @@\n-gone\n"
        )
        code, g = _gate(repo, gate, diff)
        assert code == 0, g


def test_unlisted_dir_unaffected_without_manifest_key(tmp_path):
    _manifest(tmp_path, "")
    diff = make_diff([("skills/imp/a.js", [BAD["g0-laziness"]], [])])
    code, _ = _gate(tmp_path, "g0-laziness", diff)
    assert code == 1


def test_guard_plugin_parses_manifest_with_vendored_list():
    from test_pipeline_guard import _load_plugin

    plugin = _load_plugin()
    lines = (
        "version: 1\nvendored:\n  - skills/a\n  - .claude/skills/a\n"
        "gates:\n  unit: { cmd: \"x\" }\n"
    ).splitlines()
    parsed = plugin._minimal_pipeline_yaml(lines)
    assert "gates" in parsed and parsed["version"] == "1"


def test_impeccable_live_copy_agent_json_property_exempt():
    KEY = "IMPECCABLE_LIVE_" + "COPY_AGENT"
    assert KEY in JSON_PROPERTY_REASONS

    diff = make_diff([("skills/x/settings.json", ['  "' + KEY + '": "codex-agent-session"'], [])])
    assert scan_secrets(diff).violations == []


NL = chr(10)
EVIL_DIR = "src/q b/skills/imp/evil.py"


@pytest.mark.parametrize("gate", GATES)
class TestHeaderPathForgery:
    def test_directory_named_with_space_b_is_not_vendored(self, tmp_path, gate):
        # git emits `diff --git a/src/q b/skills/imp/evil.py b/src/q b/skills/imp/evil.py`;
        # splitting on " b/" would read it as skills/imp/evil.py.
        repo = _repo(tmp_path)
        diff = make_diff([(EVIL_DIR, [BAD[gate]], [])])
        code, g = _gate(repo, gate, diff)
        assert code == 1, g
        assert EVIL_DIR in g["violations"][0]
        assert not any("skipped" in n for n in g["notes"])

    def test_rename_out_of_vendored_dir_is_scanned(self, tmp_path, gate):
        repo = _repo(tmp_path)
        diff = NL.join([
            "diff --git a/skills/imp/a.py b/src/moved.py",
            "similarity index 90%",
            "rename from skills/imp/a.py",
            "rename to src/moved.py",
            "--- a/skills/imp/a.py",
            "+++ b/src/moved.py",
            "@@ -0,0 +1 @@",
            "+" + BAD[gate],
            "",
        ])
        code, g = _gate(repo, gate, diff)
        assert code == 1, g
        assert "src/moved.py" in g["violations"][0]

    def test_rename_into_vendored_dir_is_scanned(self, tmp_path, gate):
        repo = _repo(tmp_path)
        diff = NL.join([
            "diff --git a/src/a.py b/skills/imp/a.py",
            "similarity index 90%",
            "rename from src/a.py",
            "rename to skills/imp/a.py",
            "--- a/src/a.py",
            "+++ b/skills/imp/a.py",
            "@@ -0,0 +1 @@",
            "+" + BAD[gate],
            "",
        ])
        code, _ = _gate(repo, gate, diff)
        assert code == 1

    def test_rename_within_vendored_dir_is_skipped(self, tmp_path, gate):
        repo = _repo(tmp_path)
        diff = NL.join([
            "diff --git a/skills/imp/a.py b/skills/imp/b.py",
            "rename from skills/imp/a.py",
            "rename to skills/imp/b.py",
            "--- a/skills/imp/a.py",
            "+++ b/skills/imp/b.py",
            "@@ -0,0 +1 @@",
            "+" + BAD[gate],
            "",
        ])
        code, g = _gate(repo, gate, diff)
        assert code == 0, g

    def test_header_only_binary_under_vendored_dir_is_skipped(self, tmp_path, gate):
        repo = _repo(tmp_path)
        diff = NL.join([
            "diff --git a/skills/imp/logo.png b/skills/imp/logo.png",
            "new file mode 100644",
            "index 0000000..1111111",
            "Binary files /dev/null and b/skills/imp/logo.png differ",
            "",
        ])
        code, g = _gate(repo, gate, diff)
        assert code == 0, g
        assert f"{gate}: skipped 1 vendored file(s) under skills/imp" in g["notes"]

    def test_ambiguous_header_only_file_is_scanned_not_skipped(self, tmp_path, gate):
        repo = _repo(tmp_path)
        diff = NL.join([
            "diff --git a/src/q b/skills/imp/logo.png b/src/q b/skills/imp/logo.png",
            "new file mode 100644",
            "Binary files /dev/null and b/src/q b/skills/imp/logo.png differ",
            "",
        ])
        # Path is not skipped (kept in the scanned diff); binary has no lines to flag.
        _, g = _gate(repo, gate, diff)
        assert not any("skipped" in n for n in g["notes"])

    def test_quoted_path_under_vendored_dir_is_skipped(self, tmp_path, gate):
        # A quoted path is decoded (diff-quoted-paths): both sides are inside
        # `skills/imp`, so the file is skipped like its plain neighbours.
        repo = _repo(tmp_path)
        q = chr(34)
        diff = NL.join([
            f"diff --git {q}a/skills/imp/caf" + chr(92) + f"303" + chr(92) + f"251.py{q} {q}b/skills/imp/x.py{q}",
            f"--- {q}a/skills/imp/x.py{q}",
            f"+++ {q}b/skills/imp/x.py{q}",
            "@@ -0,0 +1 @@",
            "+" + BAD[gate],
            "",
        ])
        code, g = _gate(repo, gate, diff)
        assert code == 0, g
        assert f"{gate}: skipped 1 vendored file(s) under skills/imp" in g["notes"]

    def test_quoted_path_outside_vendored_dir_is_scanned(self, tmp_path, gate):
        repo = _repo(tmp_path)
        q = chr(34)
        diff = NL.join([
            f"diff --git {q}a/src/caf" + chr(92) + f"303" + chr(92) + f"251.py{q} {q}b/src/caf" + chr(92) + f"303" + chr(92) + f"251.py{q}",
            f"--- {q}a/src/caf" + chr(92) + f"303" + chr(92) + f"251.py{q}",
            f"+++ {q}b/src/caf" + chr(92) + f"303" + chr(92) + f"251.py{q}",
            "@@ -0,0 +1 @@",
            "+" + BAD[gate],
            "",
        ])
        code, g = _gate(repo, gate, diff)
        assert not any("skipped" in n for n in g["notes"])
        assert code == 1, g


@pytest.mark.parametrize("gate", GATES)
class TestDotSegmentPaths:
    @pytest.mark.parametrize("path", [
        "skills/imp/../../src/escape.py",
        "skills/imp/./a.py",
        "skills/imp//a.py",
        r"skills/imp/..\..\src\escape.py",
    ])
    def test_dotdot_path_is_scanned_not_skipped(self, tmp_path, gate, path):
        repo = _repo(tmp_path)
        code, g = _gate(repo, gate, make_diff([(path, [BAD[gate]], [])]))
        assert code == 1, g
        assert path in g["violations"][0]
        assert not any("skipped" in n for n in g["notes"])


MANIFEST_DIFF = (
    "diff --git a/.apipe/pipeline.yaml b/.apipe/pipeline.yaml\n"
    "--- a/.apipe/pipeline.yaml\n+++ b/.apipe/pipeline.yaml\n"
)


def _list_notes(g):
    return [n for n in g["notes"] if "VENDORED LIST CHANGED" in n]


@pytest.mark.parametrize("gate", GATES)
class TestVendoredListChangeNote:
    def test_newly_added_vendored_entry_is_noted(self, tmp_path, gate):
        repo = _repo(tmp_path, vendored=("skills/imp", "skills/new"))
        # manifest lines: 1 version, 2 vendored:, 3 skills/imp, 4 skills/new
        diff = MANIFEST_DIFF + "@@ -2,2 +2,3 @@\n vendored:\n   - skills/imp\n+  - skills/new\n"
        code, g = _gate(repo, gate, diff)
        assert code == 0, g  # a note, not a failure
        notes = _list_notes(g)
        assert len(notes) == 1 and "added: skills/new" in notes[0]
        assert notes[0].startswith(f"{gate}: ")

    def test_removed_entry_is_named(self, tmp_path, gate):
        repo = _repo(tmp_path)
        diff = MANIFEST_DIFF + "@@ -2,3 +2,2 @@\n vendored:\n   - skills/imp\n-  - skills/gone/\n"
        code, g = _gate(repo, gate, diff)
        assert code == 0, g
        assert "removed: skills/gone" in _list_notes(g)[0]

    def test_hunk_without_the_key_is_attributed_by_position(self, tmp_path, gate):
        repo = _repo(tmp_path, vendored=("skills/a", "skills/imp", "skills/b"))
        # hunk starts at line 4 (inside the block) and shows no `vendored:` line
        diff = MANIFEST_DIFF + "@@ -3,1 +4,2 @@\n   - skills/imp\n+  - skills/b\n"
        _, g = _gate(repo, gate, diff)
        assert "added: skills/b" in _list_notes(g)[0]

    def test_other_list_items_are_not_vendored_entries(self, tmp_path, gate):
        repo = _repo(tmp_path)
        diff = MANIFEST_DIFF + "@@ -9,1 +9,2 @@\n   - old\n+  - unrelated/item\n"
        _, g = _gate(repo, gate, diff)
        assert _list_notes(g) == []

    def test_unchanged_list_prints_no_note(self, tmp_path, gate):
        repo = _repo(tmp_path)
        diff = make_diff([("src/app.py", ["x = 1"], [])])
        _, g = _gate(repo, gate, diff)
        assert _list_notes(g) == []

    def test_removing_the_whole_key_is_noted(self, tmp_path, gate):
        _manifest(tmp_path, "gates:\n  unit: { cmd: \"x\" }\n")
        diff = MANIFEST_DIFF + "@@ -2,3 +2,0 @@\n-vendored:\n-  - skills/imp\n-  - skills/two\n"
        _, g = _gate(tmp_path, gate, diff)
        assert "removed: skills/imp, skills/two" in _list_notes(g)[0]


def test_codeowners_gives_the_owner_the_manifest():
    text = (Path(__file__).parent.parent / ".github" / "CODEOWNERS").read_text()
    rules = [ln.split() for ln in text.splitlines() if ln.strip() and not ln.startswith("#")]
    assert ["/.apipe/pipeline.yaml", "@janne022"] in rules


def test_zero_context_removal_of_the_first_entry_is_noted(tmp_path):
    # `git diff --unified=0` (what the gates run) reports a removal at the line before it.
    repo = _repo(tmp_path, vendored=("skills/imp",))
    diff = MANIFEST_DIFF + "@@ -3 +2,0 @@\n-  - skills/first\n"
    _, g = _gate(repo, "secrets", diff)
    assert "removed: skills/first" in _list_notes(g)[0]
