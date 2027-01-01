"""doc-stale.py --settle: a merge conflict only in stamp lines is settled by stamping again (#867)."""
import importlib.util
import pathlib
import subprocess
import sys

_TOOL = pathlib.Path(__file__).resolve().parent.parent / "scripts" / "doc-stale.py"
_spec = importlib.util.spec_from_file_location("doc_stale_settle", _TOOL)
assert _spec is not None and _spec.loader is not None
ds = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ds)

DOC = "---\ndoc_id: demo\nkind: feature\ncovers:\n  - src/demo.py\n---\n\n# Demo\n\nFirst.\n\nMiddle.\n\nLast.\n"
CODE = "".join(f"V{i} = {i}\n" for i in range(12))


def git(root, *args, check=True):
    return subprocess.run(["git", *args], cwd=root, check=check, capture_output=True, text=True).stdout.strip()


def write(root, rel, text):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def commit(root, message="c"):
    git(root, "add", "-A")
    git(root, "commit", "-qm", message)


def repo(tmp_path, doc=DOC):
    root = tmp_path / "r"
    root.mkdir()
    git(root, "init", "-qb", "main")
    git(root, "config", "user.name", "t")
    git(root, "config", "user.email", "t@example.invalid")
    write(root, "src/demo.py", CODE)
    write(root, "src/other.py", CODE)
    write(root, "docs/demo.md", doc)
    ds.stamp(root / "docs/demo.md", str(root))
    commit(root, "base")
    return root


def side(root, name, edit, stamp=True):
    git(root, "checkout", "-qb", name, "main")
    edit(root)
    if stamp:
        ds.stamp(root / "docs/demo.md", str(root))
    commit(root, name)


def code(old, new):
    return lambda root: write(root, "src/demo.py", (root / "src/demo.py").read_text().replace(old, new))


def text(old, new):
    def edit(root):
        code("V0 = 0", "V0 = 100")(root)
        write(root, "docs/demo.md", (root / "docs/demo.md").read_text().replace(old, new))
    return edit


def merge(root, first="a", second="b"):
    git(root, "checkout", "-q", first)
    git(root, "merge", "--no-ff", "--no-commit", second, check=False)


def state(root):
    return ds.check_doc(root / "docs/demo.md", str(root))["state"]


def test_stamp_only_conflict_is_settled(tmp_path):
    root = repo(tmp_path)
    side(root, "a", code("V1 = 1", "V1 = 10"))
    side(root, "b", code("V9 = 9", "V9 = 90"))
    merge(root)
    assert "docs/demo.md" in git(root, "diff", "--name-only", "--diff-filter=U")
    settled, kept = ds.settle(str(root))
    assert (settled, kept) == (["docs/demo.md"], {})
    assert state(root) == "ok"
    assert not git(root, "ls-files", "-u")
    assert "<<<<<<<" not in (root / "docs/demo.md").read_text()


def test_command_settles_and_reports(tmp_path):
    root = repo(tmp_path)
    side(root, "a", code("V1 = 1", "V1 = 10"))
    side(root, "b", code("V9 = 9", "V9 = 90"))
    merge(root)
    done = subprocess.run([sys.executable, "-B", str(_TOOL), "--settle", "--root", str(root)],
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "SETTLED docs/demo.md" in done.stdout


def test_text_conflict_is_kept_and_named(tmp_path):
    root = repo(tmp_path)
    side(root, "a", text("Middle.", "Middle of a."))
    side(root, "b", text("Middle.", "Middle of b."))
    merge(root)
    settled, kept = ds.settle(str(root))
    assert settled == []
    assert "text" in kept["docs/demo.md"]
    assert "<<<<<<<" in (root / "docs/demo.md").read_text()


def test_covers_conflict_is_kept(tmp_path):
    root = repo(tmp_path)

    def add(name):
        def edit(r):
            write(r, f"src/{name}.py", "X = 1\n")
            write(r, "docs/demo.md", (r / "docs/demo.md").read_text().replace(
                "  - src/demo.py\n", f"  - src/demo.py\n  - src/{name}.py\n", 1))
        return edit
    side(root, "a", add("one"))
    side(root, "b", add("two"))
    merge(root)
    settled, kept = ds.settle(str(root))
    assert settled == [] and "covers" in kept["docs/demo.md"]


def test_a_code_conflict_stays_and_the_document_is_not_stamped(tmp_path):
    root = repo(tmp_path)
    side(root, "a", code("V1 = 1", "V1 = 10"))
    side(root, "b", code("V1 = 1", "V1 = 11"))
    merge(root)
    settled, kept = ds.settle(str(root))
    assert settled == []
    assert set(kept) == {"src/demo.py", "docs/demo.md"}


def test_a_stale_parent_is_not_stamped(tmp_path):
    root = repo(tmp_path)
    side(root, "a", code("V1 = 1", "V1 = 10"))
    side(root, "b", code("V9 = 9", "V9 = 90"), stamp=False)
    merge(root)
    settled, kept = ds.settle(str(root))
    assert settled == [] and state(root) != "ok"
    # b did not touch the document, so git merged it without a conflict: still not stamped
    assert kept == {}


def test_a_stale_parent_in_a_conflict_is_kept(tmp_path):
    root = repo(tmp_path)
    side(root, "a", code("V1 = 1", "V1 = 10"))
    git(root, "checkout", "-qb", "b", "main")
    code("V9 = 9", "V9 = 90")(root)
    ds.stamp(root / "docs/demo.md", str(root))
    code("V8 = 8", "V8 = 80")(root)  # stale again
    commit(root, "b")
    merge(root)
    settled, kept = ds.settle(str(root))
    assert settled == [] and "ok in both" in kept["docs/demo.md"]


def test_stale_after_a_clean_merge_is_stamped(tmp_path):
    root = repo(tmp_path, DOC.replace("  - src/demo.py\n", "  - src/demo.py\n  - src/other.py\n"))

    def other(r):
        write(r, "src/other.py", CODE.replace("V1 = 1", "V1 = 10"))
    side(root, "a", other)
    # b stamps nothing new: a second document of its own covers nothing of a
    side(root, "b", code("V9 = 9", "V9 = 90"))
    merge(root)
    settled, kept = ds.settle(str(root))
    assert (settled, kept) == (["docs/demo.md"], {})
    assert state(root) == "ok"


def test_without_a_merge_in_progress_it_refuses(tmp_path):
    root = repo(tmp_path)
    done = subprocess.run([sys.executable, "-B", str(_TOOL), "--settle", "--root", str(root)],
                          capture_output=True, text=True)
    assert done.returncode == 2 and "no merge in progress" in done.stderr


def test_a_covered_file_outside_the_repository_is_never_stamped(tmp_path):
    (tmp_path / "secret").write_text("s\n")
    root = repo(tmp_path, DOC.replace("  - src/demo.py\n", "  - src/demo.py\n  - ../secret\n"))
    side(root, "a", code("V1 = 1", "V1 = 10"))
    side(root, "b", code("V9 = 9", "V9 = 90"))
    merge(root)
    settled, kept = ds.settle(str(root))
    assert settled == [] and "docs/demo.md" in kept


def test_strip_keeps_anything_that_is_not_a_stamp_line():
    doc = "---\nfile_hashes:\n  - 0123456789ab a.py\n  - not a hash\nfingerprint: by hand\n---\nfingerprint: x\n"
    assert ds.strip_stamps(doc) == "---\n  - not a hash\nfingerprint: by hand\n---\nfingerprint: x\n"
