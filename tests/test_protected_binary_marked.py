"""The weakened-test check and the correction hash see files that git marks as binary.

`protected_set.diff_findings` reads its diff through `gitdiff.read_range_diff`, so a
protected test file marked `binary`, `-diff` or with a textconv driver, or holding a
NUL, loses nothing from view; a protected file that stays binary and was modified is a
finding of its own (`binary_protected_modified`). `test_correction.correction_diff_hash`
covers the full content of such a file.
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

import pytest

from agentic_pipeline import gitdiff
from agentic_pipeline import test_correction as tc
from agentic_pipeline.protected_set import detect_weakening, diff_findings

BEFORE = b"def test_a():\n    assert x == 1\n    assert y == 2\n"
AFTER = b"def test_a():\n    assert x == 1\n"
NUL_BEFORE = b"# a\x00comment\n" + BEFORE
NUL_AFTER = b"# a\x00comment\n" + AFTER
TEXTCONV = {"diff.drvtc.textconv": "echo CONVERTED"}
SPEC = ("HEAD~1", "HEAD")


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
                          cwd=repo, check=check, capture_output=True)


def make_repo(root: Path, base: dict[str, bytes], work: dict[str, bytes | None],
              config: dict[str, str] | None = None, name: str = "repo") -> tuple[Path, str]:
    """A base commit with `base`, then a commit with `work` (None deletes); returns the base sha."""
    repo = root / name
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    for key, value in {"core.autocrlf": "false", "core.quotepath": "false", **(config or {})}.items():
        _git(repo, "config", key, value)
    (repo / "base.txt").write_text("base\n")
    for rel, data in base.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_bytes(data)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    sha = _git(repo, "rev-parse", "HEAD").stdout.decode().strip()
    for rel, data in work.items():
        if data is None:
            (repo / rel).unlink()
        else:
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_bytes(data)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "work")
    return repo, sha


def modes(repo: Path, base: str) -> list[tuple[str, str]]:
    return [(f.mode, f.path) for f in diff_findings(repo, base)]


# --- requirement 1: the same finding for a binary-marked file ---------------------

MARKS = {
    "binary": (b"tests/test_a.py binary\n", {}, BEFORE, AFTER),
    "nodiff": (b"tests/test_a.py -diff\n", {}, BEFORE, AFTER),
    "driver_binary": (b"tests/test_a.py diff=drvbin\n", {"diff.drvbin.binary": "true"}, BEFORE, AFTER),
    "textconv": (b"tests/test_a.py diff=drvtc\n", TEXTCONV, BEFORE, AFTER),
    "nul_comment": (b"", {}, NUL_BEFORE, NUL_AFTER),
    "nul_and_binary_attr": (b"tests/test_a.py binary\n", {}, NUL_BEFORE, NUL_AFTER),
}


def test_plain_file_baseline(tmp_path):
    repo, base = make_repo(tmp_path, {"tests/test_a.py": BEFORE}, {"tests/test_a.py": AFTER})
    assert modes(repo, base) == [("deleted_assertion", "tests/test_a.py")]


@pytest.mark.parametrize("kind", sorted(MARKS))
def test_a_binary_marked_test_file_gives_the_same_finding(tmp_path, kind):
    attrs, config, before, after = MARKS[kind]
    repo, base = make_repo(tmp_path, {".gitattributes": attrs, "tests/test_a.py": before},
                           {"tests/test_a.py": after}, config)
    out = subprocess.run(["git", "diff", "-U0", base, "HEAD"], cwd=repo, capture_output=True).stdout
    assert b"assert y" not in out  # git alone does not show the removed line
    assert modes(repo, base) == [("deleted_assertion", "tests/test_a.py")]


def test_a_marked_test_file_with_a_skip_marker_and_a_deleted_test(tmp_path):
    work = b"import pytest\n@pytest.mark." + b"skip\ndef test_b():\n    assert 1\n"
    repo, base = make_repo(tmp_path, {".gitattributes": b"*.py binary\n", "tests/test_a.py": BEFORE},
                           {"tests/test_a.py": work})
    assert sorted(m for m, _p in modes(repo, base)) == ["deleted_test", "skip_marker_added"]


def test_a_rename_is_a_delete_and_an_add(tmp_path):
    repo, base = make_repo(tmp_path, {"tests/test_a.py": BEFORE},
                           {"tests/test_a.py": None, "tests/test_b.py": BEFORE})
    assert modes(repo, base) == [("deleted_protected_file", "tests/test_a.py")]


# --- requirement 2: a protected file that stays binary ----------------------------

PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x10"
PNG2 = PNG + b"\x00\x01\x02"
GARBAGE = b"\xff\xfe\x00\x01\x00\x00\x80\x81binary data\x00\x00"


def test_a_changed_image_baseline_is_not_a_finding(tmp_path):
    repo, base = make_repo(tmp_path, {"tests/snap/home.png": PNG, "tests/data/f.bin": GARBAGE},
                           {"tests/snap/home.png": PNG2, "tests/data/f.bin": GARBAGE + b"x"})
    assert modes(repo, base) == []


def test_a_test_file_replaced_by_binary_data_is_a_finding(tmp_path):
    feature = b"Feature: a\n  Then it works\n"
    repo, base = make_repo(tmp_path, {"tests/a.feature": feature}, {"tests/a.feature": GARBAGE})
    assert modes(repo, base) == [("binary_protected_modified", "tests/a.feature")]


def test_a_python_test_file_replaced_by_binary_data_is_read_as_text(tmp_path):
    """A listed extension is read whatever the content: the lost test is the finding."""
    repo, base = make_repo(tmp_path, {"tests/test_a.py": BEFORE}, {"tests/test_a.py": GARBAGE})
    assert modes(repo, base) == [("deleted_test", "tests/test_a.py")]


def test_a_binary_data_file_without_a_binary_extension_is_a_finding(tmp_path):
    repo, base = make_repo(tmp_path, {"tests/fixture.dat": GARBAGE}, {"tests/fixture.dat": GARBAGE + b"x"})
    assert modes(repo, base) == [("binary_protected_modified", "tests/fixture.dat")]


def test_an_unprotected_binary_file_is_no_finding(tmp_path):
    repo, base = make_repo(tmp_path, {"src/blob.dat": GARBAGE}, {"src/blob.dat": GARBAGE + b"x"})
    assert modes(repo, base) == []


def test_an_added_and_a_deleted_binary_file(tmp_path):
    repo, base = make_repo(tmp_path, {"tests/old.dat": GARBAGE, "tests/old.png": PNG},
                           {"tests/old.dat": None, "tests/old.png": None, "tests/new.dat": GARBAGE})
    assert sorted(modes(repo, base)) == [("deleted_protected_file", "tests/old.dat"),
                                         ("deleted_protected_file", "tests/old.png")]


def test_the_binary_finding_is_not_read_from_a_diff_without_such_files():
    diff = ("diff --git a/tests/test_a.py b/tests/test_a.py\nindex 1..2 100644\n--- a/tests/test_a.py\n"
            "+++ b/tests/test_a.py\n@@ -1 +0,0 @@\n-    assert a\n")
    assert [f.mode for f in detect_weakening(diff)] == ["deleted_assertion"]
    binary = ("diff --git a/tests/t.dat b/tests/t.dat\nindex 1..2 100644\n"
              "Binary files a/tests/t.dat and b/tests/t.dat differ\n")
    assert [f.mode for f in detect_weakening(binary)] == ["binary_protected_modified"]
    added = binary.replace("index 1..2 100644", "new file mode 100644\nindex 0..2")
    assert detect_weakening(added) == []


# --- requirement 5: a failing git command is refused ------------------------------


def test_a_failing_git_command_raises(tmp_path):
    repo, base = make_repo(tmp_path, {"tests/test_a.py": BEFORE}, {"tests/test_a.py": AFTER})
    with pytest.raises(subprocess.CalledProcessError):
        diff_findings(repo, "no-such-ref")
    with pytest.raises(ValueError):
        diff_findings(repo, "--output=x")
    with pytest.raises(OSError):
        diff_findings(tmp_path / "missing", base)


@pytest.mark.parametrize("failing", ["--numstat", "--raw"])
def test_a_failing_later_command_raises(tmp_path, monkeypatch, failing):
    repo, base = make_repo(tmp_path, {".gitattributes": b"*.py binary\n", "tests/test_a.py": BEFORE},
                           {"tests/test_a.py": AFTER})
    real = subprocess.run

    def run(argv, *a, **kw):
        if failing in argv:
            return subprocess.CompletedProcess(argv, 128, b"", b"fatal: boom")
        return real(argv, *a, **kw)

    monkeypatch.setattr(gitdiff.subprocess, "run", run)
    with pytest.raises(subprocess.CalledProcessError):
        diff_findings(repo, base)


# --- requirement 4: the hash of a binary-marked file ------------------------------


def _blob_prefix(data: bytes, digits: int = 4) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()[:digits]


def _colliding_pair(prefix_digits: int = 4) -> tuple[bytes, bytes]:
    seen: dict[str, bytes] = {}
    i = 0
    while True:
        data = b"assert %d\n" % i
        key = _blob_prefix(data, prefix_digits)
        if key in seen:
            return seen[key], data
        seen[key] = data
        i += 1


def _hash_of(tmp_path: Path, name: str, attrs: bytes, config: dict[str, str], content: bytes) -> str:
    repo, base = make_repo(tmp_path, {".gitattributes": attrs, "tests/test_a.py": BEFORE},
                           {"tests/test_a.py": content}, config, name)
    return tc.correction_diff_hash(repo, base, ["tests/test_a.py"])


def test_two_contents_with_the_same_abbreviated_id_differ_in_the_hash(tmp_path):
    one, two = _colliding_pair()
    assert one != two and _blob_prefix(one) == _blob_prefix(two)
    cfg = {"core.abbrev": "4"}
    for attrs in (b"tests/test_a.py binary\n", b"tests/test_a.py -diff\n"):
        a = _hash_of(tmp_path, "a" + str(len(attrs)), attrs, cfg, one)
        b = _hash_of(tmp_path, "b" + str(len(attrs)), attrs, cfg, two)
        assert a != b


def test_two_contents_behind_one_textconv_text_differ_in_the_hash(tmp_path):
    attrs = b"tests/test_a.py diff=drvtc\n"
    a = _hash_of(tmp_path, "a", attrs, TEXTCONV, b"assert 1\n")
    b = _hash_of(tmp_path, "b", attrs, TEXTCONV, b"assert 2\n")
    assert a != b


def test_a_plain_diff_keeps_the_hash_it_always_had(tmp_path):
    repo, base = make_repo(tmp_path, {"tests/test_a.py": BEFORE}, {"tests/test_a.py": AFTER})
    legacy = subprocess.check_output(
        ["git", "diff", "--no-renames", "--no-ext-diff", "-U0", base, "HEAD", "--", "tests/test_a.py"], cwd=repo)
    assert tc.correction_diff_hash(repo, base, ["tests/test_a.py"]) == hashlib.sha256(legacy).hexdigest()


def test_the_hash_of_a_binary_marked_file_is_stable_and_covers_the_content(tmp_path):
    attrs = b"tests/test_a.py binary\n"
    repo, base = make_repo(tmp_path, {".gitattributes": attrs, "tests/test_a.py": BEFORE},
                           {"tests/test_a.py": AFTER})
    first = tc.correction_diff_hash(repo, base, ["tests/test_a.py"])
    assert first == tc.correction_diff_hash(repo, base, ["tests/test_a.py"])
    legacy = subprocess.check_output(
        ["git", "diff", "--no-renames", "--no-ext-diff", "-U0", base, "HEAD", "--", "tests/test_a.py"], cwd=repo)
    assert b"Binary files" in legacy and first != hashlib.sha256(legacy).hexdigest()


# --- requirement 6 ----------------------------------------------------------------


def _range(tmp_path: Path, base: dict[str, bytes], work: dict[str, bytes], config=None):
    repo, _sha = make_repo(tmp_path, base, work, config)
    return repo, gitdiff.read_range_diff(repo, "HEAD~1...HEAD")


def test_a_small_file_with_a_few_nuls_is_read(tmp_path):
    """No extension, no `#!`: more than 1 byte in 8 is a NUL, but it is no UTF-16."""
    _repo, got = _range(tmp_path, {}, {"tool": b"a\x00\x00b\x00c\n"})
    assert got.returncode == 0 and got.binary_as_text == ["tool"] and "Binary files" not in got.text


@pytest.mark.parametrize("data", [
    b"\xff\xfeh\x00i\x00\n\x00",
    b"h\x00i\x00 \x00t\x00h\x00e\x00r\x00e\x00",
    b"\x00h\x00i\x00 \x00t\x00h\x00e\x00r\x00e",
    b"ab\x00" + b"\x00" * 20,
])
def test_utf16_and_zero_filled_files_stay_unread(tmp_path, data):
    _repo, got = _range(tmp_path, {}, {"tool": data})
    assert got.binary_as_text == [] and "Binary files" in got.text


@pytest.mark.skipif(sys.platform == "win32", reason="these file names cannot exist on Windows")
def test_a_glob_does_not_pull_in_a_neighbour_that_stays_unread(tmp_path):
    odd = ["a*b.dat", "q?.dat", "[x].dat"]
    neighbours = ["aab.dat", "qz.dat", "x.dat"]  # a glob would match these
    work = {n: b"k = 1\n\x00" for n in odd}
    work.update({n: b"\xff\xfe\x01\x00\x80binary" for n in neighbours})
    repo, got = _range(tmp_path, {".gitattributes": b"*.dat binary\n"}, work)
    assert got.returncode == 0 and sorted(got.binary_as_text) == sorted(odd)
    for n in neighbours:
        assert f"Binary files /dev/null and b/{n} differ" in got.text


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need a privilege on Windows")
def test_the_probe_of_a_worktree_symlink_is_its_target_not_the_file_behind_it(tmp_path):
    """Git diffs a link by its target text; a link must never make us open (and judge) the
    file it points to, inside the repository or outside it."""
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"secret outside the repo")
    repo = tmp_path / "r"
    repo.mkdir()
    (repo / "inside.bin").write_bytes(b"inside the repo")
    (repo / "to_inside").symlink_to("inside.bin")
    (repo / "to_outside").symlink_to(outside)
    assert gitdiff._worktree_head(repo, "to_inside") == b"inside.bin"
    assert gitdiff._worktree_head(repo, "to_outside") == str(outside).encode()
    assert gitdiff._worktree_head(repo, "inside.bin") == b"inside the repo"
    with pytest.raises(gitdiff._Failed):
        gitdiff._worktree_head(repo, "missing")


@pytest.mark.parametrize("name", ["x.png", "x.jpg", "x.zip", "x.pdf", "x.sqlite", "x.wasm"])
def test_a_known_binary_extension_with_a_nul_is_unread_but_the_same_bytes_without_it_are_read(tmp_path, name):
    data = b"a\x00b = 1\n"
    _repo, got = _range(tmp_path, {}, {name: data, "plain": data})
    assert got.binary_as_text == ["plain"]
    assert f"Binary files /dev/null and b/{name} differ" in got.text
