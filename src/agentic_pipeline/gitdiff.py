"""The diff of a range, with the text of files that git shows as binary.

`git diff --unified=0 <spec>` prints "Binary files ... differ" for a file with a
`-diff` or `binary` attribute and for a file with a NUL byte, and no gate sees an
added line of it. Both readers (`gate_entry._read_diff`, `diffsource._run_diff`)
call `read_range_diff`, which runs that same command and then reads the files
below again with `git diff --text`, so a secret, a placeholder or a database
statement in them is found as in any other file.

A binary-marked file is read as text when
  * its new version has no NUL byte in the first 8000 bytes (git's own test), or
  * its name ends in an extension the gates have rules for or a text format where
    secrets are usual (`TEXT_EXTENSIONS`), even with a NUL.
Everything else (images, archives, fonts) stays "Binary files ... differ", and so
does a deleted file, which needs no text.

User and repository configuration cannot change the text: external diff drivers,
textconv, colour and path prefixes are fixed on the command line, and paths go to
git literally. When a later git command fails, the whole read fails with that
command's exit code and error; a partial diff is never returned.

Stdlib and `g0` only: this module is vendored with the gates.
"""

from __future__ import annotations

import os
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path

from .g0 import EXTENSION_LANG, decode_diff

NUL_PROBE_BYTES = 8000
# Windows allows 32767 characters on a command line; stay well below it.
MAX_ARGV_CHARS = 8000
NOTE_MAX_FILES = 10

# Text formats where a secret or a statement is usual, next to the languages the
# gates have rules for.
TEXT_EXTENSIONS = frozenset(EXTENSION_LANG) | frozenset({
    ".sql", ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".env",
    ".properties", ".xml", ".sh", ".ps1", ".md", ".txt",
})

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


def _git(root: Path, args: list[str]) -> bytes:
    """Run git on bytes, with literal pathspecs. Raises `_Failed`."""
    proc = subprocess.run(
        ["git", "--literal-pathspecs", *args],
        cwd=root, capture_output=True, check=False,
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


def _join(blocks: list[list[str]]) -> str:
    out = "\n".join(ln for block in blocks for ln in block)
    return out + "\n" if out else ""


def _numstat(root: Path, spec: str) -> list[tuple[bool, str | None, str]]:
    """(binary, old path if renamed or copied, new path) per file, in diff order."""
    raw = _git(root, ["diff", "--numstat", "-z", *_DIFF_FLAGS, spec])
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


def _raw(root: Path, spec: str) -> dict[str, tuple[str, str]]:
    """new path -> (status letter, new blob id)."""
    raw = _git(root, ["diff", "--raw", "-z", "--no-abbrev", *_DIFF_FLAGS, spec])
    tokens = raw.split(b"\0")
    out: dict[str, tuple[str, str]] = {}
    i = 0
    while i < len(tokens) and tokens[i].startswith(b":"):
        meta = tokens[i][1:].decode("ascii", "replace").split(" ")
        status, new_oid = meta[4][:1], meta[3]
        if status in ("R", "C"):
            path = os.fsdecode(tokens[i + 2])
            i += 3
        else:
            path = os.fsdecode(tokens[i + 1])
            i += 2
        out[path] = (status, new_oid)
    return out


def _blob_heads(root: Path, oids: list[str]) -> dict[str, bytes]:
    """The first `NUL_PROBE_BYTES` of each blob, streamed so that a large binary
    is never held whole."""
    if not oids:
        return {}
    proc = subprocess.Popen(
        ["git", "cat-file", "--batch"], cwd=root,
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
            keep = min(size, NUL_PROBE_BYTES)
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
        with open(root / path, "rb") as fh:
            return fh.read(NUL_PROBE_BYTES)
    except OSError as exc:
        raise _Failed(f"read {path}", 1, str(exc)) from exc


def _wants_text(path: str) -> bool:
    return path.lower().endswith(tuple(TEXT_EXTENSIONS))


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


def _read_as_text(root: Path, spec: str, text: str) -> tuple[str, list[str]]:
    blocks = _blocks(text)
    binary_idx = [i for i, b in enumerate(blocks) if _is_binary_block(b)]
    if not binary_idx:
        return text, []
    stats = [e for e in _numstat(root, spec) if e[0]]
    if len(stats) != len(binary_idx):
        raise _Failed("git diff --numstat -z", 1,
                      f"{len(stats)} binary file(s) in the numstat, "
                      f"{len(binary_idx)} in the diff")
    raw = _raw(root, spec)

    todo: list[tuple[int, str | None, str]] = []  # block index, old path, new path
    probe: list[tuple[int, str | None, str, str]] = []
    for idx, (_b, old, new) in zip(binary_idx, stats):
        status, oid = raw.get(new, ("M", _ZERO_OID))
        if status == "D":
            continue
        if _wants_text(new):
            todo.append((idx, old, new))
        else:
            probe.append((idx, old, new, oid))
    heads = _blob_heads(root, sorted({o for *_x, o in probe if o != _ZERO_OID}))
    for idx, old, new, oid in probe:
        head = _worktree_head(root, new) if oid == _ZERO_OID else heads[oid]
        if b"\0" not in head:
            todo.append((idx, old, new))
    todo.sort()
    if not todo:
        return text, []

    replaced: list[list[str]] = []
    entries = [(old, new) for _i, old, new in todo]
    for paths in _chunks(entries):
        out = _git(root, ["diff", "--text", "--unified=0", *_DIFF_FLAGS, spec,
                          "--", *paths])
        replaced.extend(_blocks(decode_diff(out)))
    if len(replaced) != len(todo) or any(_is_binary_block(b) for b in replaced):
        raise _Failed("git diff --text --unified=0", 1,
                      f"read {len(replaced)} block(s) for {len(todo)} file(s)")
    for (idx, _old, _new), block in zip(todo, replaced):
        blocks[idx] = block
    return _join(blocks), [new for _i, _old, new in todo]


def read_range_diff(root: Path, spec: str) -> RangeDiff:
    """`git diff --unified=0 <spec>`, with binary-marked text files read as text."""
    root = Path(root)
    command = f"git diff --unified=0 {spec}"
    try:
        first = subprocess.run(
            ["git", "--literal-pathspecs", "diff", "--unified=0", *_DIFF_FLAGS, spec],
            cwd=root, capture_output=True, check=False,
        )
        text = decode_diff(first.stdout or b"")
        if first.returncode != 0:
            return RangeDiff(first.returncode, text,
                             decode_diff(first.stderr or b"").strip(), command)
        text, names = _read_as_text(root, spec, text)
    except _Failed as failed:
        return RangeDiff(failed.returncode, "", failed.stderr, failed.command)
    return RangeDiff(0, text, decode_diff(first.stderr or b"").strip(), command, names)
