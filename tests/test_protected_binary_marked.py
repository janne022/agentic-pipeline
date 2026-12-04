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


# --- a type change: git prints two blocks for one path ----------------------------

PLAIN_FLAGS = ["--unified=0", "--no-ext-diff", "--no-textconv", "--no-color",
               "--src-prefix=a/", "--dst-prefix=b/"]
LINK = ("120000", b"target")
SUBMODULE = ("160000", "1" * 40)
TEXT_FILE = ("100644", b"k = 1\n")
NUL_FILE = ("100644", b"a\x00b\n")
DAT_FILE = ("100644", GARBAGE)


def _git_hash(repo: Path, data: bytes) -> str:
    proc = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=repo, input=data,
                          capture_output=True, check=True)
    return proc.stdout.decode().strip()


def _set_entries(repo: Path, entries: dict[str, tuple[str, object]]) -> None:
    """Put entries into the index only (`update-index --cacheinfo`), so that a link or a
    submodule needs no privilege on Windows; a str is a commit id, bytes a blob."""
    for rel, (mode, data) in entries.items():
        oid = _git_hash(repo, data) if isinstance(data, bytes) else data
        _git(repo, "update-index", "--add", "--cacheinfo", f"{mode},{oid},{rel}")


def type_change_repo(root: Path, base: dict[str, tuple[str, object]], attrs: bytes,
                     changes: dict[str, tuple[str, object]]) -> Path:
    repo = root / "tc"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    for key, value in {"core.autocrlf": "false", "core.quotepath": "false"}.items():
        _git(repo, "config", key, value)
    (repo / ".gitattributes").write_bytes(attrs)
    _git(repo, "add", ".gitattributes")
    _set_entries(repo, base)
    _git(repo, "commit", "-q", "-m", "base")
    _set_entries(repo, changes)
    _git(repo, "commit", "-q", "-m", "work")
    return repo


def _plain(repo: Path, *extra: str) -> str:
    out = subprocess.run(["git", "diff", *PLAIN_FLAGS, *extra, "HEAD~1...HEAD"], cwd=repo,
                         capture_output=True, check=True).stdout
    return out.decode("utf-8", "replace")


def _headers(text: str) -> list[str]:
    return [ln for ln in text.split("\n") if ln.startswith("diff --git ")]


# (id, base entry, attributes, new entry, is the new side read as text)
FILE = ("100644", b"a\x00b\n")
TYPE_CHANGES = [
    ("binary_file_to_link", {"f": FILE}, b"", {"f": LINK}, False),
    ("marked_text_to_link", {"f": TEXT_FILE}, b"f binary\n", {"f": LINK}, False),
    ("link_to_binary_file", {"f": LINK}, b"", {"f": NUL_FILE}, True),
    ("link_to_marked_text", {"f": LINK}, b"f binary\n", {"f": TEXT_FILE}, True),
    ("link_to_marked_py", {"f.py": LINK}, b"*.py binary\n", {"f.py": ("100644", b"k = 1\x00\n")}, True),
    ("link_to_real_binary", {"f.dat": LINK}, b"", {"f.dat": DAT_FILE}, False),
    ("binary_file_to_submodule", {"f": FILE}, b"", {"f": SUBMODULE}, False),
    ("marked_text_to_submodule", {"f": TEXT_FILE}, b"f binary\n", {"f": SUBMODULE}, False),
    ("submodule_to_binary_file", {"f": SUBMODULE}, b"", {"f": NUL_FILE}, True),
    ("submodule_to_marked_text", {"f": SUBMODULE}, b"f binary\n", {"f": TEXT_FILE}, True),
]


@pytest.mark.parametrize("case", TYPE_CHANGES, ids=[c[0] for c in TYPE_CHANGES])
def test_a_type_change_keeps_both_blocks_in_gits_order(tmp_path, case):
    _name, base, attrs, changes, read = case
    repo = type_change_repo(tmp_path, base, attrs, changes)
    plain = _plain(repo)
    assert len(_headers(plain)) == 2  # the old side deleted, then the new side added
    got = gitdiff.read_range_diff(repo, "HEAD~1...HEAD")
    assert got.returncode == 0, got.stderr
    assert _headers(got.text) == _headers(plain)
    if read:
        assert got.text == _plain(repo, "--text")
        assert got.binary_as_text == list(changes)
        assert "Binary files" not in got.text
    else:
        assert got.text == plain and got.binary_as_text == []


def test_type_changes_among_other_files_keep_the_order_and_lose_nothing(tmp_path):
    base = {"a": FILE, "b": LINK, "c": ("100644", b"x\x00y\n"), "d": SUBMODULE, "e": LINK, "z": FILE}
    changes = {"a": LINK, "b": TEXT_FILE, "c": ("100644", b"x\x00z\n"), "d": ("100644", b"k = 4\x00\n"),
               "e": DAT_FILE, "z": SUBMODULE}
    attrs = b"b binary\nc binary\nd binary\n"
    repo = type_change_repo(tmp_path, base, attrs, changes)
    plain = _plain(repo)
    got = gitdiff.read_range_diff(repo, "HEAD~1...HEAD")
    assert got.returncode == 0, got.stderr
    assert _headers(got.text) == _headers(plain)
    assert len(_headers(got.text)) == 11  # a, b, d, e and z twice, c once
    assert sorted(got.binary_as_text) == ["b", "c", "d"]
    expected = _plain(repo, "--text")
    for line in ("+k = 1", "+k = 4\x00", "-target"):
        assert got.text.count(line) == expected.count(line) >= 1
    assert got.text.count("Binary files") == 3  # a and z deleted, e stays binary
    # the order of the blocks is that of git's plain diff
    assert [ln for ln in got.text.split("\n") if ln.startswith(("deleted file", "new file"))] == \
        [ln for ln in plain.split("\n") if ln.startswith(("deleted file", "new file"))]


def test_a_type_change_in_the_findings_does_not_fail(tmp_path):
    repo = type_change_repo(tmp_path, {"tests/test_a.py": ("100644", BEFORE)}, b"*.py binary\n",
                            {"tests/test_a.py": LINK})
    assert modes(repo, "HEAD~1") == [("deleted_protected_file", "tests/test_a.py")]
    (tmp_path / "two").mkdir()
    repo2 = type_change_repo(tmp_path / "two", {"tests/test_a.py": LINK}, b"*.py binary\n",
                             {"tests/test_a.py": ("100644", AFTER)})
    assert [m for m, _p in modes(repo2, "HEAD~1")] == ["deleted_protected_file"]


def _patched_text_read(monkeypatch, edit):
    real = gitdiff._git

    def run(root, args, *how):
        out = real(root, args, *how)
        return edit(out) if "--text" in args else out

    monkeypatch.setattr(gitdiff, "_git", run)


@pytest.mark.parametrize("edit", [
    lambda out: out.split(b"diff --git ", 2)[0] + b"diff --git " + out.split(b"diff --git ", 2)[2],  # one lost
    lambda out: out + out,  # doubled
    lambda out: out.replace(b"-target", b"-other"),  # the old side is no longer the one first read
], ids=["lost", "doubled", "old_side_changed"])
def test_a_second_read_that_does_not_match_the_first_still_fails_closed(tmp_path, monkeypatch, edit):
    repo = type_change_repo(tmp_path, {"f": LINK}, b"f binary\n", {"f": TEXT_FILE})
    _patched_text_read(monkeypatch, edit)
    got = gitdiff.read_range_diff(repo, "HEAD~1...HEAD")
    assert got.returncode != 0 and got.text == ""
    with pytest.raises(subprocess.CalledProcessError):
        diff_findings(repo, "HEAD~1")


def test_a_binary_count_that_differs_from_the_numstat_still_fails_closed(tmp_path, monkeypatch):
    repo = type_change_repo(tmp_path, {"f": FILE}, b"", {"f": LINK})
    real = gitdiff._numstat
    monkeypatch.setattr(gitdiff, "_numstat", lambda *a, **k: real(*a, **k) + [(True, None, "ghost")])
    assert gitdiff.read_range_diff(repo, "HEAD~1...HEAD").returncode != 0


# --- BINARY_EXTENSIONS ------------------------------------------------------------

LISTED = (".png .jpg .zip .pdf .sqlite .wasm .npy .npz .parquet .feather .arrow .avro .orc .pkl .pickle "
          ".joblib .h5 .hdf5 .onnx .pt .safetensors .duckdb .mdb .heic .avif .icns .psd .webm .mkv .m4a .flac "
          ".aac .zst .lz4 .lzma .whl .egg .nupkg .apk .deb .rpm .iso .dmg .msi .xlsx .xls .docx .doc .pptx "
          ".ppt .odt .ods .gmo").split()
LEFT_OUT = ".obj .mat .lib .nc .br .pth .mo .pdb .tfstate.backup".split()


def test_every_requested_extension_is_listed_and_the_text_ones_are_not():
    assert set(LISTED) <= gitdiff.BINARY_EXTENSIONS
    assert not set(LEFT_OUT) & gitdiff.BINARY_EXTENSIONS


def test_a_listed_extension_with_a_nul_stays_unread_a_left_out_one_is_read(tmp_path):
    data = b"a\x00b = 1\n"
    work = {f"x{ext}": data for ext in LISTED + LEFT_OUT}
    _repo, got = _range(tmp_path, {}, work)
    assert got.returncode == 0
    assert sorted(got.binary_as_text) == sorted(f"x{e}" for e in LEFT_OUT)
    for ext in LISTED:
        assert f"Binary files /dev/null and b/x{ext} differ" in got.text


def test_a_text_file_with_a_listed_extension_and_no_nul_is_read(tmp_path):
    """The list only matters for a file with a NUL: `binary`-marked text is read."""
    work = {f"x{ext}": b"b = 1\n" for ext in LISTED}
    repo, got = _range(tmp_path, {".gitattributes": b"x.* binary\n"}, work)
    assert got.returncode == 0 and sorted(got.binary_as_text) == sorted(work)
    assert "Binary files" not in got.text and got.text.count("+b = 1") == len(LISTED)
    plain = subprocess.run(["git", "diff", "--unified=0", "HEAD~1...HEAD"], cwd=repo, capture_output=True)
    assert b"Binary files" in plain.stdout  # git alone shows nothing of them


# --- what the first review could not run ------------------------------------------

from agentic_pipeline.dbguard import scan_db_guard  # noqa: E402
from agentic_pipeline.g0 import g0_scan  # noqa: E402
from agentic_pipeline.secrets import scan_secrets  # noqa: E402


def scanner_violations(text: str) -> list:
    return [*scan_secrets(text).violations, *g0_scan(text, ["python", "node"]).violations,
            *scan_db_guard(text).violations]


def test_a_filter_driver_gives_the_same_finding(tmp_path):
    cfg = {"filter.keep.clean": "cat", "filter.keep.smudge": "cat", "filter.keep.required": "true"}
    for kind, attrs in (("filter", b"tests/test_a.py filter=keep\n"),
                        ("filter_binary", b"tests/test_a.py filter=keep binary\n")):
        repo, base = make_repo(tmp_path, {".gitattributes": attrs, "tests/test_a.py": BEFORE},
                               {"tests/test_a.py": AFTER}, cfg, kind)
        assert modes(repo, base) == [("deleted_assertion", "tests/test_a.py")], kind


def test_a_textconv_driver_gives_the_same_finding_for_the_marked_file_and_a_neighbour(tmp_path):
    attrs = b"tests/test_a.py diff=drvtc\ntests/test_b.py diff=drvtc binary\n"
    repo, base = make_repo(
        tmp_path, {".gitattributes": attrs, "tests/test_a.py": BEFORE, "tests/test_b.py": BEFORE},
        {"tests/test_a.py": AFTER, "tests/test_b.py": AFTER}, TEXTCONV)
    assert modes(repo, base) == [("deleted_assertion", "tests/test_a.py"), ("deleted_assertion", "tests/test_b.py")]


@pytest.mark.parametrize("marked", [False, True])
def test_a_quoted_non_ascii_name_is_found_under_its_own_name(tmp_path, marked):
    name = "tests/test_äö 你.py"
    attrs = b"*.py binary\n" if marked else b""
    repo, base = make_repo(tmp_path, {".gitattributes": attrs, name: BEFORE}, {name: AFTER},
                           {"core.quotepath": "true"}, f"q{marked}")
    plain = subprocess.run(["git", "diff", "-U0", base, "HEAD"], cwd=repo, capture_output=True).stdout
    assert rb"\303\244" in plain  # git quotes the name in octal, marked or not
    assert modes(repo, base) == [("deleted_assertion", name)]


def test_a_bad_base_revision_raises(tmp_path):
    repo, _base = make_repo(tmp_path, {".gitattributes": b"*.py binary\n", "tests/test_a.py": BEFORE},
                            {"tests/test_a.py": AFTER})
    for bad in ("0" * 40, "no-such-ref", "HEAD~9"):
        with pytest.raises(subprocess.CalledProcessError):
            diff_findings(repo, bad)
    for bad in ("", "-p", "--output=x"):
        with pytest.raises(ValueError):
            diff_findings(repo, bad)


UTF16_TEXTS = {
    "latin": "café = 1\nname = 'naïve'\n",
    "cyrillic": "привет = 1\nмир = 2\n",
    "chinese": "你好 = 1\n世界 = 2\n",
}


@pytest.mark.parametrize("bom", [True, False])
@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be"])
@pytest.mark.parametrize("script", sorted(UTF16_TEXTS))
def test_utf16_text_stays_unread_and_gives_no_finding(tmp_path, script, encoding, bom):
    """UTF-16 (a mark, or ASCII-range NULs on one parity) is never read: git shows
    "Binary files ... differ", the gates see no line and `diff_findings` no finding. A name
    with a text extension is read whatever the bytes: the NULs stay in the lines and no
    rule matches them."""
    mark = {"utf-16-le": b"\xff\xfe", "utf-16-be": b"\xfe\xff"}[encoding] if bom else b""
    data = mark + UTF16_TEXTS[script].encode(encoding)
    repo, got = _range(tmp_path, {}, {"tool": data, "src/data": data})
    assert got.returncode == 0 and got.binary_as_text == []
    assert "Binary files /dev/null and b/tool differ" in got.text
    assert scanner_violations(got.text) == []
    assert diff_findings(repo, "HEAD~1") == []  # unprotected paths
    as_text = tmp_path / "txt"
    as_text.mkdir()
    repo2, got2 = _range(as_text, {}, {"tests/data.txt": data, "notes.txt": data})
    assert got2.returncode == 0 and sorted(got2.binary_as_text) == ["notes.txt", "tests/data.txt"]
    assert scanner_violations(got2.text) == []
    assert diff_findings(repo2, "HEAD~1") == []


REAL = {
    "png": b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x10\x00\x00\x00\x10\x08\x06\x00\x00\x00\x1f\xf3\xff\x61",
    "zip": b"PK\x03\x04\x14\x00\x00\x00\x08\x00\x00\x00!\x00\xde\xad\xbe\xef\x00\x00\x00\x00\x00\x00\x00",
    "woff2": b"wOF2\x00\x01\x00\x00\x00\x00\x0b\xe4\x00\x0c\x00\x00\x00\x00\x17\xd8\x00\x00\x0b\x93",
    "pdf": b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n1 0 obj\n<< /Length 4 >>\nstream\n\x00\x01\x80\xff\nendstream\n",
    "sqlite": b"SQLite format 3\x00\x10\x00\x01\x01\x00@  \x00\x00\x00\x01\x00\x00\x00\x02",
    "elf": b"\x7fELF\x02\x01\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00\x03\x00>\x00\x01\x00\x00\x00",
    "pyc": b"\xa7\r\r\n\x00\x00\x00\x00\x9b\x8e\x1e`\x10\x00\x00\x00\xe3\x00\x00\x00\x00\x00\x00",
}


@pytest.mark.parametrize("kind", sorted(REAL))
@pytest.mark.parametrize("named", ["with_extension", "without_extension"])
def test_real_binary_files_stay_unread_and_give_no_finding(tmp_path, kind, named):
    name = f"data.{kind}" if named == "with_extension" else "data"
    base = {f"src/{name}": REAL[kind], f"tests/{name}": REAL[kind]}
    work = {f"src/{name}": REAL[kind] + b"\x00\x01", f"tests/{name}": REAL[kind] + b"\x00\x01"}
    repo, sha = make_repo(tmp_path, base, work)
    got = gitdiff.read_range_diff(repo, "HEAD~1...HEAD")
    assert got.returncode == 0 and got.binary_as_text == []
    assert got.text.count("Binary files") == 2
    assert scanner_violations(got.text) == []
    # `src/` is not protected. A changed `tests/` fixture is a finding unless its extension is
    # on the list; the pyc, elf and sqlite ones are (`.pyc`, `.sqlite`) or are not (`.elf`).
    found = [(f.mode, f.path) for f in diff_findings(repo, sha)]
    listed = named == "with_extension" and f".{kind}" in gitdiff.BINARY_EXTENSIONS
    assert found == ([] if listed else [("binary_protected_modified", f"tests/{name}")])
