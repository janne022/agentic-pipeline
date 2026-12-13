"""The diff of a range, with the text of files that git shows as binary.

`git diff --unified=0 <spec>` prints "Binary files ... differ" for a file with a
`-diff` or `binary` attribute and for a file with a NUL byte, and no gate sees an
added line of it. Both readers (`gate_entry._read_diff`, `diffsource._run_diff`)
call `read_range_diff`, which runs that same command and then reads the files
below again with `git diff --text`, so a secret, a placeholder or a database
statement in them is found as in any other file.

A binary-marked file is read as text when
  * its new version has no NUL byte in the first 8000 bytes (git's own test), or
  * its extension is on `TEXT_EXTENSIONS` (the languages the gates have rules for
    and text formats where secrets are usual), or its name is a known text name
    (`Dockerfile`, `Makefile`, `Jenkinsfile`, ... and `Dockerfile.prod`), or
  * it starts with `#!` (after a UTF-8 BOM and leading NULs): bash and others run
    such a file whatever else it holds, or
  * its extension is not on `BINARY_EXTENSIONS` and the first 64 KiB, with the
    NULs removed, are valid UTF-8 without control characters other than tab, LF,
    CR, FF and ESC, and it is no UTF-16 (a byte order mark, or NULs on one parity of
    the offsets filling 3/4 of that parity's slots) and no more than half of its
    bytes are NULs. A small file with a few NULs is read. A file that is cut off
    at 64 KiB in the middle of a character is read; what lies after 64 KiB is not
    judged and the file is read.
What stays "Binary files ... differ" (unread): a deleted file (it needs no text);
a submodule entry (it holds a commit id, no text); a file with a NUL whose
extension is on `BINARY_EXTENSIONS`; and a file with a NUL, no text name and no
`#!` line, whose first 64 KiB are not UTF-8 text (images, archives, fonts, pdf,
sqlite, UTF-16 and Latin-1 text, ...). Accepted gap: a script with a NUL whose
extension is unknown, that starts without `#!`, and that holds bytes which are no
UTF-8 or a control character in its first 64 KiB, is not read.

`BINARY_EXTENSIONS` only matters for a file with a NUL (or one that stays binary): a
text file with such an extension and no NUL is read like any other. A binary fixture
whose extension is not on the list (`.dat`, `.mat`, `.obj`, `.nc`, ...) and that a
protected path holds is a `binary_protected_modified` finding when it changes
(`protected_set`); the user then files a test correction naming the path (the
approved correction covers the finding by path), or renames the fixture to a listed
extension.

A type change (a file replaced by a symlink or a submodule, and back) is printed by
git as two blocks for one path: the old side deleted, then the new side added. Both
stay, in git's order. The deleted side needs no text; if the new side is binary-marked
it is read as text under the rules above, and the old side must be the block the first
read printed, or the read fails.

User and repository configuration cannot change the text: external diff drivers,
textconv, colour and path prefixes are fixed on the command line, and paths go to
git literally. When a later git command fails, the whole read fails with that
command's exit code and error; a partial diff is never returned.

Stdlib and `g0` only: this module is vendored with the gates.
"""

from __future__ import annotations

import codecs
import os
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

from .g0 import EXTENSION_LANG, decode_diff

NUL_PROBE_BYTES = 8000
CONTENT_PROBE_BYTES = 65536
# Windows allows 32767 characters on a command line; stay well below it.
MAX_ARGV_CHARS = 8000
NOTE_MAX_FILES = 10

# Text formats where a secret or a statement is usual, next to the languages the
# gates have rules for.
TEXT_EXTENSIONS = frozenset(EXTENSION_LANG) | frozenset({
    ".sql", ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".env",
    ".properties", ".xml", ".sh", ".ps1", ".md", ".txt", ".dockerfile",
})
TEXT_NAMES = ("dockerfile", "containerfile", "makefile", "jenkinsfile", "procfile",
              "gemfile", "rakefile", "vagrantfile", "justfile")
# Known binary formats: with a NUL they are never read by the content test.
BINARY_EXTENSIONS = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".webp", ".tif", ".tiff",
    ".zip", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar", ".tar", ".jar", ".war",
    ".woff", ".woff2", ".ttf", ".otf", ".eot", ".pdf", ".sqlite", ".sqlite3", ".db",
    ".exe", ".dll", ".so", ".dylib", ".class", ".pyc", ".wasm", ".bin", ".o", ".a",
    ".mp3", ".mp4", ".mov", ".avi", ".ogg", ".wav",
    # Data and model files, media, packages and office formats kept as fixtures or assets.
    ".npy", ".npz", ".parquet", ".feather", ".arrow", ".avro", ".orc", ".pkl",
    ".pickle", ".joblib", ".h5", ".hdf5", ".onnx", ".pt", ".safetensors", ".duckdb",
    ".mdb", ".heic", ".avif", ".icns", ".psd", ".webm", ".mkv", ".m4a", ".flac",
    ".aac", ".zst", ".lz4", ".lzma", ".whl", ".egg", ".nupkg", ".apk", ".deb", ".rpm",
    ".iso", ".dmg", ".msi", ".xlsx", ".xls", ".docx", ".doc", ".pptx", ".ppt", ".odt",
    ".ods", ".gmo",
})
# Left out although binary formats, because a text file of that name can hold code or a
# secret: .obj (Wavefront models), .mat (Unity materials are YAML), .lib (Spice and
# liberty libraries), .nc (G-code), .br, .pth (Python path files hold paths and
# `import` lines), .mo (Modelica source), .pdb (Protein Data Bank text).
_ALLOWED_CONTROL = frozenset("\t\n\r\x0c\x1b")

# Fixed so that configuration (diff.external, diff.noprefix, color.ui, ...) cannot
# change the text the gates read.
_DIFF_FLAGS = ("--no-ext-diff", "--no-textconv", "--no-color",
               "--src-prefix=a/", "--dst-prefix=b/")
_ZERO_OID = "0" * 40


@dataclass
class RangeDiff:
    """`returncode` 0 and `text`, or the failed command with its exit code and error."""

    returncode: int = 0
    text: str = ""
    stderr: str = ""
    command: str = ""
    binary_as_text: list[str] = field(default_factory=list)

    def note(self) -> str | None:
        """One line naming the files read as text although git marks them binary."""
        if not self.binary_as_text:
            return None
        shown = ", ".join(self.binary_as_text[:NOTE_MAX_FILES])
        more = len(self.binary_as_text) - NOTE_MAX_FILES
        tail = f" (and {more} more)" if more > 0 else ""
        return ("note: read as text although git marks them as binary: "
                f"{shown}{tail}")


class _Failed(Exception):
    def __init__(self, command: str, returncode: int, stderr: str):
        super().__init__(command)
        self.command = command
        self.returncode = returncode
        self.stderr = stderr


# How a caller runs git: (words placed after `git`, environment or None for the
# inherited one). The diff gates pass nothing, so their commands do not change; the
# controller's checks pass `--no-replace-objects` and a cleaned environment (#572).
_PLAIN: "tuple[tuple[str, ...], Mapping[str, str] | None]" = ((), None)


def _git(root: Path, args: list[str], run=_PLAIN) -> bytes:
    """Run git on bytes, with literal pathspecs. Raises `_Failed`."""
    proc = subprocess.run(
        ["git", *run[0], "--literal-pathspecs", *args],
        cwd=root, capture_output=True, check=False, env=run[1],
    )
    if proc.returncode != 0:
        raise _Failed("git " + " ".join(args[:6]), proc.returncode,
                      decode_diff(proc.stderr or b"").strip())
    return proc.stdout or b""


def _blocks(text: str) -> list[list[str]]:
    """The per-file blocks of diff text; each starts at a `diff --git ` line.
    Git prints no other line at the start of a line with that text (content lines
    start with `+`, `-`, space, `@` or a backslash)."""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    blocks: list[list[str]] = []
    for line in lines:
        if line.startswith("diff --git ") or not blocks:
            blocks.append([])
        blocks[-1].append(line)
    return blocks


def _is_binary_block(block: list[str]) -> bool:
    return any(ln.startswith("Binary files ") and ln.endswith(" differ")
               for ln in block[1:])


def _is_deleted_block(block: list[str]) -> bool:
    """The block of a file that is gone (the header lines come before any content)."""
    for ln in block[1:]:
        if ln.startswith("deleted file mode "):
            return True
        if ln.startswith(("--- ", "+++ ", "@@ ", "Binary files ")):
            return False
    return False


def _join(blocks: list[list[str]]) -> str:
    out = "\n".join(ln for block in blocks for ln in block)
    return out + "\n" if out else ""


def _revs(spec: "str | tuple[str, ...]") -> list[str]:
    return list(spec) if isinstance(spec, tuple) else [spec]


def _end(spec: "str | tuple[str, ...]") -> list[str]:
    """`--` after revisions given as a tuple, so that a name is never a path."""
    return ["--"] if isinstance(spec, tuple) else []


def _numstat(root: Path, spec: "str | tuple[str, ...]",
             flags: tuple[str, ...], run=_PLAIN) -> list[tuple[bool, str | None, str]]:
    """(binary, old path if renamed or copied, new path) per file, in diff order."""
    raw = _git(root, ["diff", "--numstat", "-z", *flags, *_revs(spec), *_end(spec)], run)
    tokens = raw.split(b"\0")
    out = []
    i = 0
    while i < len(tokens) and tokens[i]:
        fields = tokens[i].split(b"\t", 2)
        if len(fields) != 3:
            raise _Failed("git diff --numstat -z", 1,
                          "unexpected numstat output")
        binary = fields[0] == b"-" and fields[1] == b"-"
        if fields[2] == b"":
            old, new = tokens[i + 1], tokens[i + 2]
            i += 3
            out.append((binary, os.fsdecode(old), os.fsdecode(new)))
        else:
            i += 1
            out.append((binary, None, os.fsdecode(fields[2])))
    return out


def _raw(root: Path, spec: "str | tuple[str, ...]",
         flags: tuple[str, ...], run=_PLAIN) -> dict[str, tuple[str, str, str]]:
    """new path -> (status letter, new blob id, new mode)."""
    raw = _git(root, ["diff", "--raw", "-z", "--no-abbrev", *flags, *_revs(spec),
                      *_end(spec)], run)
    tokens = raw.split(b"\0")
    out: dict[str, tuple[str, str, str]] = {}
    i = 0
    while i < len(tokens) and tokens[i].startswith(b":"):
        meta = tokens[i][1:].decode("ascii", "replace").split(" ")
        status, new_oid, mode = meta[4][:1], meta[3], meta[1]
        if status in ("R", "C"):
            path = os.fsdecode(tokens[i + 2])
            i += 3
        else:
            path = os.fsdecode(tokens[i + 1])
            i += 2
        out[path] = (status, new_oid, mode)
    return out


def _blob_heads(root: Path, oids: list[str], run=_PLAIN) -> dict[str, bytes]:
    """The first `CONTENT_PROBE_BYTES` of each blob, streamed so that a large binary
    is never held whole."""
    if not oids:
        return {}
    proc = subprocess.Popen(
        ["git", *run[0], "cat-file", "--batch"], cwd=root, env=run[1],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    )

    def feed() -> None:
        try:
            proc.stdin.write(("\n".join(oids) + "\n").encode("ascii"))
        except OSError:
            pass
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass

    writer = threading.Thread(target=feed, daemon=True)
    writer.start()
    heads: dict[str, bytes] = {}
    ok = True
    try:
        for oid in oids:
            header = proc.stdout.readline().split()
            if len(header) != 3 or header[1] != b"blob":
                ok = False
                break
            size = int(header[2])
            keep = min(size, CONTENT_PROBE_BYTES)
            head = proc.stdout.read(keep) if keep else b""
            left = size - keep + 1  # the blob rest and the LF that ends it
            while left > 0:
                chunk = proc.stdout.read(min(left, 65536))
                if not chunk:
                    break
                left -= len(chunk)
            if len(head) != keep:
                ok = False
                break
            heads[oid] = head
    finally:
        proc.stdout.close()
        if not ok:
            proc.kill()
        proc.wait()
        writer.join()
    if not ok or proc.returncode != 0:
        raise _Failed("git cat-file --batch", proc.returncode or 1,
                      "could not read a blob of the diff")
    return heads


def _worktree_head(root: Path, path: str) -> bytes:
    try:
        if os.path.islink(root / path):  # git diffs the link target
            return os.fsencode(os.readlink(root / path))[:CONTENT_PROBE_BYTES]
        with open(root / path, "rb") as fh:
            return fh.read(CONTENT_PROBE_BYTES)
    except OSError as exc:
        raise _Failed(f"read {path}", 1, str(exc)) from exc


def _wants_text(path: str) -> bool:
    """A listed extension or a known text name: read whatever the content."""
    base = path.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return (base.endswith(tuple(TEXT_EXTENSIONS))
            or any(base == n or base.startswith(n + ".") for n in TEXT_NAMES))


def _utf16_like(head: bytes) -> bool:
    """A byte order mark, or NULs on one parity of the offsets filling at least 3/4 of
    that parity's slots (ASCII in UTF-16 without a mark). A few NULs in a small file
    are not that."""
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        return True
    nuls = [i for i, b in enumerate(head) if b == 0]
    if not nuls or len({i % 2 for i in nuls}) != 1:
        return False
    return len(nuls) * 4 >= 3 * (len(head) // 2)


def _looks_like_text(path: str, head: bytes) -> bool:
    """Decide for a binary-marked file with a NUL in its first 8000 bytes."""
    body = head.lstrip(b"\0")
    if body.startswith(b"\xef\xbb\xbf"):
        body = body[3:]
    if body.lstrip(b"\0").startswith(b"#!"):
        return True
    if path.lower().endswith(tuple(BINARY_EXTENSIONS)):
        return False
    if _utf16_like(head) or head.count(0) * 2 > len(head):  # UTF-16, zero-filled
        return False
    try:
        decoded = codecs.getincrementaldecoder("utf-8")().decode(head.replace(b"\0", b""))
    except UnicodeDecodeError:
        return False
    return not any((c < " " or c == "\x7f") and c not in _ALLOWED_CONTROL for c in decoded)


def _chunks(entries: list[tuple[str | None, str]]) -> list[list[str]]:
    """Path lists under the command line limit; a rename keeps both paths together."""
    chunks: list[list[str]] = [[]]
    size = 0
    for old, new in entries:
        paths = [p for p in (old, new) if p is not None]
        cost = sum(len(p) + 3 for p in paths)
        if chunks[-1] and size + cost > MAX_ARGV_CHARS:
            chunks.append([])
            size = 0
        chunks[-1].extend(paths)
        size += cost
    return chunks


def _read_as_text(root: Path, spec: "str | tuple[str, ...]", text: str,
                  flags: tuple[str, ...], run=_PLAIN) -> tuple[str, list[str]]:
    blocks = _blocks(text)
    binary_idx = [i for i, b in enumerate(blocks) if _is_binary_block(b)]
    if not binary_idx:
        return text, []
    stats = [e for e in _numstat(root, spec, flags, run) if e[0]]
    if len(stats) != len(binary_idx):
        raise _Failed("git diff --numstat -z", 1,
                      f"{len(stats)} binary file(s) in the numstat, "
                      f"{len(binary_idx)} in the diff")
    raw = _raw(root, spec, flags, run)

    # block index, old path, new path, blocks git prints for the path (2 for a type change)
    todo: list[tuple[int, str | None, str, int]] = []
    probe: list[tuple[int, str | None, str, str, int]] = []
    for idx, (_b, old, new) in zip(binary_idx, stats):
        status, oid, mode = raw.get(new, ("M", _ZERO_OID, "100644"))
        # A deleted side needs no text: a deleted file, or the old side of a type change
        # (file to link or submodule), whose second block holds the new side.
        if status == "D" or mode == "160000" or _is_deleted_block(blocks[idx]):
            continue
        span = 2 if status == "T" else 1
        if _wants_text(new):
            todo.append((idx, old, new, span))
        else:
            probe.append((idx, old, new, oid, span))
    heads = _blob_heads(root, sorted({o for _i, _o, _n, o, _s in probe if o != _ZERO_OID}), run)
    for idx, old, new, oid, span in probe:
        head = _worktree_head(root, new) if oid == _ZERO_OID else heads[oid]
        if b"\0" not in head[:NUL_PROBE_BYTES] or _looks_like_text(new, head):
            todo.append((idx, old, new, span))
    todo.sort()
    if not todo:
        return text, []

    replaced: list[list[str]] = []
    entries = [(old, new) for _i, old, new, _s in todo]
    for paths in _chunks(entries):
        out = _git(root, ["diff", "--text", "--unified=0", *flags, *_revs(spec),
                          "--", *paths], run)
        replaced.extend(_blocks(decode_diff(out)))
    expected = sum(span for *_x, span in todo)
    if len(replaced) != expected or any(_is_binary_block(b) for b in replaced):
        raise _Failed("git diff --text --unified=0", 1,
                      f"read {len(replaced)} block(s) for {len(todo)} file(s)")
    at = 0
    for idx, _old, _new, span in todo:
        if span == 2:
            # The old side comes first and is a text block already: it must be what the
            # first read printed, so that nothing is doubled or lost.
            if idx == 0 or blocks[idx - 1] != replaced[at]:
                raise _Failed("git diff --text --unified=0", 1,
                              f"the old side of {_new} changed between two reads")
            at += 1
        blocks[idx] = replaced[at]
        at += 1
    return _join(blocks), [new for _i, _old, new, _s in todo]


def read_range_diff(root: Path, spec: "str | tuple[str, ...]", *,
                    no_renames: bool = False, git_args: tuple[str, ...] = (),
                    env: "Mapping[str, str] | None" = None) -> RangeDiff:
    """`git diff --unified=0 <spec>`, with binary-marked text files read as text.

    `spec` is one revision argument (`A...B`, as the diff gates pass it) or a tuple
    of revisions (`("<base>", "HEAD")`), which is followed by `--`. `no_renames`
    adds `--no-renames` to every command, so a rename is a delete and an add. With
    the defaults the commands, and so the text, are those of the diff gates.
    `git_args` (words placed after `git`, e.g. `--no-replace-objects`) and `env`
    (the environment of every git process) are for callers that need a hardened git.
    """
    root = Path(root)
    run = (tuple(git_args), env)
    flags = (*_DIFF_FLAGS, "--no-renames") if no_renames else _DIFF_FLAGS
    command = "git diff --unified=0 " + " ".join(_revs(spec))
    try:
        first = subprocess.run(
            ["git", *run[0], "--literal-pathspecs", "diff", "--unified=0", *flags,
             *_revs(spec), *_end(spec)],
            cwd=root, capture_output=True, check=False, env=env,
        )
        text = decode_diff(first.stdout or b"")
        if first.returncode != 0:
            return RangeDiff(first.returncode, text,
                             decode_diff(first.stderr or b"").strip(), command)
        text, names = _read_as_text(root, spec, text, flags, run)
    except _Failed as failed:
        return RangeDiff(failed.returncode, "", failed.stderr, failed.command)
    return RangeDiff(0, text, decode_diff(first.stderr or b"").strip(), command, names)
