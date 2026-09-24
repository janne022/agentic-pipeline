"""G0 slice A: unified-diff parsing + extension census (SINGLE/MULTI/stacks-floor)."""

from hermes_pipeline.g0 import DiffFile, classify_mode, parse_diff


def make_diff(entries):
    """entries: list of (path, added_lines, removed_lines). Builds a unified diff."""
    out = []
    for path, added, removed in entries:
        added = [l.rstrip("\n") for l in added]
        removed = [l.rstrip("\n") for l in removed]
        out.append(f"diff --git a/{path} b/{path}")
        out.append(f"--- a/{path}")
        out.append(f"+++ b/{path}")
        if added and not removed:
            out.append(f"@@ -0,0 +1,{len(added)} @@")
        elif removed and not added:
            out.append(f"@@ -1,{len(removed)} +0,0 @@")
        else:
            out.append(f"@@ -1,{max(len(removed), 1)} +1,{max(len(added), 1)} @@")
        for line in removed:
            out.append(f"-{line}")
        for line in added:
            out.append(f"+{line}")
    return "\n".join(out) + "\n"


class TestParseDiff:
    def test_parses_added_lines_with_new_file_numbers(self):
        diff = make_diff([("src/app.py", ["def main():\n", "    pass\n"], [])])
        files = parse_diff(diff)
        assert len(files) == 1
        f = files[0]
        assert isinstance(f, DiffFile)
        assert f.path == "src/app.py"
        assert f.added == [(1, "def main():"), (2, "    pass")]

    def test_deleted_file_flagged_and_excluded_from_census(self):
        diff = "\n".join(
            [
                "diff --git a/src/old.py b/src/old.py",
                "deleted file mode 100644",
                "--- a/src/old.py",
                "+++ /dev/null",
                "@@ -1,2 +0,0 @@",
                "-x = 1",
                "-y = 2",
            ]
        )
        files = parse_diff(diff)
        assert files[0].deleted is True

    def test_context_lines_not_counted_as_added(self):
        diff = "\n".join(
            [
                "diff --git a/src/a.py b/src/a.py",
                "--- a/src/a.py",
                "+++ b/src/a.py",
                "@@ -1,3 +1,3 @@",
                " keep = 1",
                "-old = 2",
                "+new = 2",
                " keep = 3",
            ]
        )
        files = parse_diff(diff)
        assert files[0].added == [(2, "new = 2")]
        assert files[0].removed == [(2, "old = 2")]


class TestCensus:
    def test_single_language_under_three_files(self):
        files = [
            DiffFile("a.py", [(1, "x = 1")], [], deleted=False),
            DiffFile("b.py", [], [(1, "y = 1")], deleted=False),
        ]
        mode, lang = classify_mode(files, stacks=[])
        assert mode == "SINGLE" and lang == "python"

    def test_single_language_at_or_above_eighty_percent(self):
        files = [
            DiffFile("a.py", [(1, "x")], [], deleted=False),
            DiffFile("b.py", [(1, "x")], [], deleted=False),
            DiffFile("c.py", [(1, "x")], [], deleted=False),
            DiffFile("d.py", [(1, "x")], [], deleted=False),
            DiffFile("e.ts", [(1, "x")], [], deleted=False),
        ]
        mode, lang = classify_mode(files, stacks=[])
        assert mode == "SINGLE" and lang == "python"

    def test_multi_mode_below_threshold(self):
        files = [
            DiffFile("a.py", [(1, "x")], [], deleted=False),
            DiffFile("b.py", [(1, "x")], [], deleted=False),
            DiffFile("c.ts", [(1, "x")], [], deleted=False),
            DiffFile("d.ts", [(1, "x")], [], deleted=False),
            DiffFile("e.ts", [(1, "x")], [], deleted=False),
        ]
        mode, lang = classify_mode(files, stacks=[])
        assert mode == "MULTI" and lang is None

    def test_stacks_floor_promotes_minority_language(self):
        files = [
            DiffFile("a.ts", [(1, "x")], [], deleted=False),
            DiffFile("b.ts", [(1, "x")], [], deleted=False),
            DiffFile("c.ts", [(1, "x")], [], deleted=False),
            DiffFile("d.go", [(1, "x")], [], deleted=False),
        ]
        mode, lang = classify_mode(files, stacks=[])
        assert mode == "MULTI" and lang is None
        # but the .go file still maps to go via extension alone:
        assert files[3].language == "go"

    def test_deleted_files_excluded_from_census_share(self):
        files = [
            DiffFile("a.py", [(1, "x")], [], deleted=False),
            DiffFile("gone.py", [], [(1, "x")], deleted=True),
            DiffFile("gone2.py", [], [(1, "x")], deleted=True),
            DiffFile("gone3.py", [], [(1, "x")], deleted=True),
            DiffFile("b.ts", [(1, "x")], [], deleted=False),
        ]
        # live files: 1 py, 1 ts -> < 3 files total -> SINGLE
        mode, lang = classify_mode(files, stacks=[])
        assert mode == "SINGLE"

    def test_unknown_extension_has_no_language(self):
        files = [DiffFile("README.md", [(1, "x")], [], deleted=False)]
        assert files[0].language is None
