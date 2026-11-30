"""#191: `--- `/`+++ ` are file headers only inside a header block; in a hunk
they are ordinary removed/added content and every gate must scan them."""

import subprocess
from pathlib import Path

from agentic_pipeline.dbguard import scan_db_guard
from agentic_pipeline.g0 import g0_scan, parse_diff
from agentic_pipeline.secrets import scan_secrets

# Assembled so this file does not trip the repo's own gates.
_KEY = "AK" + "IA" + "ABCDEFGHIJKLMNOP"
_MARK = "TO" + "DO"
_DROP = "DROP " + "TABLE users;"


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "core.quotepath=off", *args],
        cwd=cwd, check=True, capture_output=True, text=True, encoding="utf-8",
    )
    return done.stdout


def _real_diff(root: Path, name: str, before: str, after: str) -> str:
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "t")
    target = root / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(before, encoding="utf-8", newline="\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    target.write_text(after, encoding="utf-8", newline="\n")
    return _git(root, "diff")


def _plus_plus_diff(root: Path, name: str, content: str) -> str:
    diff = _real_diff(root, name, "x = 1\n", "x = 1\n" + content + "\n")
    # Sanity: the content line really shows up as a `+++ ` hunk line.
    assert any(ln.startswith("+++ ") and ln != "+++ b/" + name for ln in diff.splitlines())
    return diff


class TestAddedPlusPlusLinesAreScanned:
    def test_secret_on_plus_plus_line_fails_secrets(self, tmp_path):
        diff = _plus_plus_diff(tmp_path, "a.py", '++ key = "' + _KEY)
        res = scan_secrets(diff)
        assert res.violations

    def test_marker_on_plus_plus_line_fails_g0(self, tmp_path):
        diff = _plus_plus_diff(tmp_path, "a.py", "++ # " + _MARK + ": finish this")
        res = g0_scan(diff)
        assert res.violations

    def test_drop_on_plus_plus_line_fails_db_guard(self, tmp_path):
        diff = _plus_plus_diff(tmp_path, "m.sql", "++ " + _DROP)
        res = scan_db_guard(diff)
        assert res.violations


class TestRemovedDashDashLines:
    def test_removed_sql_comment_is_content_not_header(self, tmp_path):
        diff = _real_diff(tmp_path, "m.sql", "-- note\nselect 1;\n", "select 1;\n")
        assert any(ln.startswith("--- ") and ln != "--- a/m.sql" for ln in diff.splitlines())
        (parsed,) = parse_diff(diff)
        assert [t for _, t in parsed.removed] == ["-- note"]
        assert parsed.added == []


class TestHeadersStillHeaders:
    def test_normal_header_not_reported_as_content(self, tmp_path):
        diff = _real_diff(tmp_path, "x", "a\n", "b\n")
        assert "--- a/x" in diff and "+++ b/x" in diff
        (parsed,) = parse_diff(diff)
        assert parsed.path == "x"
        assert [t for _, t in parsed.added] == ["b"]
        assert [t for _, t in parsed.removed] == ["a"]

    def test_headers_of_every_file_skipped_after_a_hunk(self):
        diff = (
            "diff --git a/p b/p\n--- a/p\n+++ b/p\n@@ -1 +1 @@\n-o\n+n\n"
            "diff --git a/q b/q\n--- a/q\n+++ b/q\n@@ -1 +1 @@\n-o\n+n\n"
        )
        first, second = parse_diff(diff)
        assert (first.path, second.path) == ("p", "q")
        assert first.added == [(1, "n")] and second.added == [(1, "n")]
        assert second.removed == [(1, "o")]

    def test_deleted_file_flag_survives(self):
        diff = (
            "diff --git a/g b/g\ndeleted file mode 100644\nindex 1..0\n"
            "--- a/g\n+++ /dev/null\n@@ -1 +0,0 @@\n-gone\n"
        )
        (parsed,) = parse_diff(diff)
        assert parsed.deleted and [t for _, t in parsed.removed] == ["gone"]


class TestPathLabelsRegression185:
    def test_path_with_spaces_and_b_slash(self, tmp_path):
        name = "dir q b/sub dir/f x.py"
        diff = _real_diff(tmp_path, name, "a = 1\n", "a = 2\n")
        (parsed,) = parse_diff(diff)
        assert parsed.path == name
